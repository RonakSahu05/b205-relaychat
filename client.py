"""RelayChat command-line client.

Run: python client.py [--host HOST] [--port PORT]
Commands: /help, /users, /add USER, /contacts, /send USER MESSAGE,
          /history USER, /file USER PATH, /download FILE_ID, /quit
"""
from __future__ import annotations

import argparse
import base64
import itertools
import json
import os
import queue
import socket
import sys
import threading
import uuid
from pathlib import Path

from protocol import encode_frame, decode_frame, MAX_FILE_BYTES


class RelayClient:
    def __init__(self, host, port):
        self.sock = socket.create_connection((host, port), timeout=10)
        self.sock.settimeout(None)
        self.reader = self.sock.makefile("rb")
        self.write_lock = threading.Lock()
        self.pending = {}
        self.pending_lock = threading.Lock()
        self.running = True
        self.receiver = None

    def _send(self, payload):
        with self.write_lock:
            self.sock.sendall(encode_frame(payload))

    def _read_response(self):
        raw = self.reader.readline(8 * 1024 * 1024 + 1)
        if not raw:
            raise ConnectionError("Server closed the connection.")
        return decode_frame(raw.rstrip(b"\r\n"))

    def authenticate(self, action, username, password):
        request_id = uuid.uuid4().hex
        self._send({"action": action, "request_id": request_id,
                    "username": username, "password": password})
        response = self._read_response()
        if response.get("request_id") != request_id:
            raise ConnectionError("Unexpected authentication response.")
        return response

    def start_receiver(self):
        self.receiver = threading.Thread(target=self._receive_loop, daemon=True)
        self.receiver.start()

    def _receive_loop(self):
        try:
            while self.running:
                raw = self.reader.readline(8 * 1024 * 1024 + 1)
                if not raw:
                    break
                packet = decode_frame(raw.rstrip(b"\r\n"))
                if packet.get("type") == "response":
                    with self.pending_lock:
                        waiter = self.pending.get(packet.get("request_id"))
                    if waiter:
                        waiter.put(packet)
                elif packet.get("type") == "incoming_message":
                    prefix = "[offline] " if packet.get("offline") else ""
                    print(f"\n{prefix}<{packet.get('sender')}> {packet.get('body')}\n> ", end="", flush=True)
                elif packet.get("type") == "file_available":
                    print(f"\n[FILE] {packet.get('sender')} shared '{packet.get('name')}' "
                          f"(ID: {packet.get('file_id')}, {packet.get('size_bytes')} bytes)\n> ",
                          end="", flush=True)
                elif packet.get("type") == "error":
                    print(f"\n[SERVER ERROR] {packet.get('message')}\n> ", end="", flush=True)
        except (OSError, ConnectionError, ValueError) as exc:
            if self.running:
                print(f"\nConnection ended: {exc}")
        finally:
            self.running = False
            with self.pending_lock:
                for waiter in self.pending.values():
                    waiter.put({"ok": False, "message": "Connection closed."})

    def request(self, action, **fields):
        request_id = uuid.uuid4().hex
        waiter = queue.Queue(maxsize=1)
        with self.pending_lock:
            self.pending[request_id] = waiter
        try:
            self._send({"action": action, "request_id": request_id, **fields})
            try:
                return waiter.get(timeout=30)
            except queue.Empty:
                return {"ok": False, "message": "Request timed out."}
        finally:
            with self.pending_lock:
                self.pending.pop(request_id, None)

    def close(self):
        self.running = False
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.sock.close()


def print_help():
    print("""
Available commands:
  /users                         List registered users
  /add USER                      Add a contact
  /contacts                      Show your contacts
  /send USER MESSAGE             Send a text message
  /history USER                  Show the latest conversation messages
  /file USER PATH                Send a file (maximum 5 MB)
  /download FILE_ID              Download a file shared with you
  /help                          Show this help
  /quit                          Disconnect and exit

Anything not beginning with '/' is treated as a message only when a recipient
has been selected using /send? Use /send USER MESSAGE to send explicitly.
""")


def main():
    parser = argparse.ArgumentParser(description="RelayChat messaging client")
    parser.add_argument("--host", default=os.getenv("RELAY_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.getenv("RELAY_PORT", "5050")))
    args = parser.parse_args()

    try:
        client = RelayClient(args.host, args.port)
    except OSError as exc:
        print(f"Could not connect to {args.host}:{args.port}: {exc}")
        return 1

    print("RelayChat — register or log in")
    action = input("Choose [r]egister or [l]ogin: ").strip().lower()
    action = "register" if action == "r" else "login"
    username = input("Username: ").strip()
    import getpass
    password = getpass.getpass("Password: ")
    try:
        result = client.authenticate(action, username, password)
    except Exception as exc:
        print(f"Authentication failed: {exc}")
        client.close()
        return 1
    if not result.get("ok"):
        print(result.get("message", "Authentication failed."))
        client.close()
        return 1

    print(f"Welcome, {result.get('username')}! Type /help for commands.")
    client.start_receiver()

    try:
        while client.running:
            try:
                line = input("> ").strip()
            except EOFError:
                break
            if not line:
                continue
            if line == "/help":
                print_help()
            elif line == "/users":
                r = client.request("users")
                print("\n".join(r.get("users", [])) if r.get("ok") else r.get("message"))
            elif line == "/contacts":
                r = client.request("contacts")
                print("\n".join(r.get("contacts", [])) if r.get("ok") else r.get("message"))
            elif line.startswith("/add "):
                r = client.request("add_contact", contact=line.split(maxsplit=1)[1])
                print(r.get("message"))
            elif line.startswith("/send "):
                parts = line.split(maxsplit=2)
                if len(parts) != 3:
                    print("Usage: /send USER MESSAGE")
                    continue
                r = client.request("send_message", recipient=parts[1], body=parts[2])
                print(r.get("message"), "(recipient online)" if r.get("online") else "(stored for later)"
                      if r.get("ok") else "")
            elif line.startswith("/history "):
                parts = line.split(maxsplit=1)
                if len(parts) != 2:
                    print("Usage: /history USER")
                    continue
                r = client.request("history", **{"with": parts[1]})
                if r.get("ok"):
                    for m in r.get("messages", []):
                        print(f"{m['sender']} -> {m['recipient']}: {m['body']}")
                else:
                    print(r.get("message"))
            elif line.startswith("/file "):
                parts = line.split(maxsplit=2)
                if len(parts) != 3:
                    print("Usage: /file USER PATH")
                    continue
                path = Path(parts[2]).expanduser()
                try:
                    data = path.read_bytes()
                    if not data or len(data) > MAX_FILE_BYTES:
                        raise ValueError("File must be between 1 byte and 5 MB.")
                    r = client.request("upload_file", recipient=parts[1], name=path.name,
                                       data=base64.b64encode(data).decode("ascii"))
                    print(f"{r.get('message')} File ID: {r.get('file_id', '-')}")
                except (OSError, ValueError) as exc:
                    print(f"Could not send file: {exc}")
            elif line.startswith("/download "):
                parts = line.split(maxsplit=1)
                if len(parts) != 2:
                    print("Usage: /download FILE_ID")
                    continue
                r = client.request("download_file", file_id=parts[1])
                if r.get("ok"):
                    try:
                        data = base64.b64decode(r["data"], validate=True)
                        name = Path(r["name"]).name
                        target = Path("downloads")
                        target.mkdir(exist_ok=True)
                        destination = target / name
                        if destination.exists():
                            destination = target / f"{destination.stem}_{uuid.uuid4().hex[:6]}{destination.suffix}"
                        destination.write_bytes(data)
                        print(f"Downloaded to {destination.resolve()}")
                    except (KeyError, ValueError, OSError) as exc:
                        print(f"Download failed: {exc}")
                else:
                    print(r.get("message"))
            elif line == "/quit":
                client.request("logout")
                break
            elif line.startswith("/"):
                print("Unknown command. Type /help.")
            else:
                print("Use /send USER MESSAGE to send a message.")
    except KeyboardInterrupt:
        print("\nDisconnecting...")
    finally:
        client.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
