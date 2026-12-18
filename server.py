"""RelayChat TCP server.

Run: python server.py
Optional environment variables: RELAY_HOST, RELAY_PORT, RELAY_DB, RELAY_UPLOADS.
"""
from __future__ import annotations

import base64
import binascii
import json
import logging
import os
import re
import socketserver
import time
from pathlib import Path

from protocol import encode_frame, decode_frame, validate_text, ProtocolError, MAX_FILE_BYTES
from storage import Storage

HOST = os.getenv("RELAY_HOST", "0.0.0.0")
PORT = int(os.getenv("RELAY_PORT", "5050"))
DB_PATH = os.getenv("RELAY_DB", "data/relaychat.sqlite3")
UPLOAD_DIR = os.getenv("RELAY_UPLOADS", "data/uploads")

logging.basicConfig(
    level=os.getenv("RELAY_LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s %(threadName)s %(message)s"
)
log = logging.getLogger("relaychat.server")


class RelayServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, address, handler):
        self.storage = Storage(DB_PATH, UPLOAD_DIR)
        self.sessions = {}  # username -> connected request handler
        self.sessions_lock = __import__("threading").RLock()
        super().__init__(address, handler)

    def add_session(self, username, handler):
        with self.sessions_lock:
            self.sessions[username.casefold()] = handler

    def remove_session(self, username, handler):
        with self.sessions_lock:
            key = username.casefold()
            if self.sessions.get(key) is handler:
                del self.sessions[key]

    def online_session(self, username):
        with self.sessions_lock:
            return self.sessions.get(username.casefold())

    def deliver(self, username, payload):
        session = self.online_session(username)
        if session is None:
            return False
        try:
            session.send(payload)
            return True
        except (OSError, ConnectionError):
            return False


class ClientHandler(socketserver.StreamRequestHandler):
    username = None

    def setup(self):
        super().setup()
        self.write_lock = __import__("threading").Lock()
        self.request.settimeout(300)

    def send(self, payload):
        frame = encode_frame(payload)
        with self.write_lock:
            self.wfile.write(frame)
            self.wfile.flush()

    def reply(self, request_id, ok, message="", **extra):
        payload = {"type": "response", "request_id": request_id, "ok": ok, "message": message}
        payload.update(extra)
        self.send(payload)

    def handle(self):
        log.info("Connection from %s", self.client_address)
        try:
            while True:
                raw = self.rfile.readline(8 * 1024 * 1024 + 1)
                if not raw:
                    break
                if len(raw) > 8 * 1024 * 1024:
                    self.send({"type": "error", "message": "Frame too large."})
                    break
                try:
                    request = decode_frame(raw.rstrip(b"\r\n"))
                    self.process(request)
                except ProtocolError as exc:
                    self.send({"type": "error", "message": str(exc)})
                except (KeyError, TypeError, ValueError) as exc:
                    self.send({"type": "error", "message": f"Invalid request: {exc}"})
                except Exception:
                    log.exception("Unexpected request failure")
                    self.send({"type": "error", "message": "Internal server error."})
        except (ConnectionError, OSError):
            pass
        finally:
            if self.username:
                self.server.remove_session(self.username, self)
                log.info("User %s disconnected", self.username)

    def process(self, req):
        action = req.get("action")
        request_id = req.get("request_id")

        # Authentication is the only operation allowed before login.
        if self.username is None:
            if action not in ("register", "login"):
                self.reply(request_id, False, "Please register or log in first.")
                return
            username = validate_text(req.get("username"), "username", 24)
            password = req.get("password")
            if not isinstance(password, str):
                raise ProtocolError("'password' must be text.")
            if action == "register":
                ok, message = self.server.storage.register(username, password)
                if not ok:
                    self.reply(request_id, False, message)
                    return
            if not self.server.storage.authenticate(username, password):
                self.reply(request_id, False, "Invalid username or password.")
                return
            self.username = username
            self.server.add_session(username, self)
            self.reply(request_id, True, "Authenticated.", username=username)
            for item in self.server.storage.pending_messages(username):
                self.send({"type": "incoming_message", **item, "offline": True})
            return

        if action == "logout":
            self.reply(request_id, True, "Logged out.")
            self.server.remove_session(self.username, self)
            self.username = None
        elif action == "users":
            self.reply(request_id, True, "User list.", users=self.server.storage.list_users(self.username))
        elif action == "add_contact":
            contact = validate_text(req.get("contact"), "contact", 24)
            ok, message = self.server.storage.add_contact(self.username, contact)
            self.reply(request_id, ok, message)
        elif action == "contacts":
            self.reply(request_id, True, "Contact list.", contacts=self.server.storage.contacts(self.username))
        elif action == "send_message":
            recipient = validate_text(req.get("recipient"), "recipient", 24)
            body = validate_text(req.get("body"), "body", 4000)
            if not self.server.storage.user_exists(recipient):
                self.reply(request_id, False, "Recipient does not exist.")
                return
            message_id = self.server.storage.save_message(self.username, recipient, body)
            delivered = self.server.deliver(recipient, {
                "type": "incoming_message", "id": message_id, "sender": self.username,
                "body": body, "created_at": time.time(), "offline": False
            })
            if delivered:
                self.server.storage.mark_delivered(message_id)
            self.reply(request_id, True, "Message stored and sent.", message_id=message_id,
                       online=delivered)
        elif action == "history":
            other = validate_text(req.get("with"), "with", 24)
            self.reply(request_id, True, "Conversation history.",
                       messages=self.server.storage.history(self.username, other))
        elif action == "upload_file":
            recipient = validate_text(req.get("recipient"), "recipient", 24)
            name = validate_text(req.get("name"), "name", 180)
            encoded = req.get("data")
            if not self.server.storage.user_exists(recipient):
                self.reply(request_id, False, "Recipient does not exist.")
                return
            if not isinstance(encoded, str):
                raise ProtocolError("File data must be Base64 text.")
            try:
                data = base64.b64decode(encoded, validate=True)
            except (binascii.Error, ValueError) as exc:
                raise ProtocolError("File data is not valid Base64.") from exc
            if not data or len(data) > MAX_FILE_BYTES:
                self.reply(request_id, False, f"File must be between 1 byte and {MAX_FILE_BYTES // (1024*1024)} MB.")
                return
            file_id = self.server.storage.save_file(self.username, recipient, Path(name).name, data)
            self.server.deliver(recipient, {
                "type": "file_available", "file_id": file_id, "sender": self.username,
                "name": Path(name).name, "size_bytes": len(data)
            })
            self.reply(request_id, True, "File uploaded.", file_id=file_id, size_bytes=len(data))
        elif action == "download_file":
            file_id = validate_text(req.get("file_id"), "file_id", 64)
            item = self.server.storage.get_file(file_id, self.username)
            if item is None:
                self.reply(request_id, False, "File not found or you are not allowed to access it.")
                return
            self.reply(request_id, True, "File downloaded.", name=item["original_name"],
                       data=base64.b64encode(item["data"]).decode("ascii"),
                       size_bytes=item["size_bytes"])
        else:
            self.reply(request_id, False, "Unknown action.")


if __name__ == "__main__":
    try:
        with RelayServer((HOST, PORT), ClientHandler) as server:
            log.info("RelayChat server listening on %s:%s", HOST, PORT)
            server.serve_forever()
    except KeyboardInterrupt:
        print("\nServer stopped.")
