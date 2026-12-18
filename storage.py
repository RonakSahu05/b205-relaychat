"""SQLite persistence layer for RelayChat."""
from __future__ import annotations

import hashlib
import hmac
import os
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Optional


class Storage:
    """Small repository layer; each operation opens its own SQLite connection."""

    def __init__(self, database_path: str = "data/relaychat.sqlite3",
                 upload_dir: str = "data/uploads"):
        self.database_path = Path(database_path)
        self.upload_dir = Path(upload_dir)
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        self.upload_dir.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def _connect(self):
        connection = sqlite3.connect(self.database_path, timeout=15)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    def _initialize(self):
        with self._connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS users (
                    username TEXT PRIMARY KEY COLLATE NOCASE,
                    password_hash BLOB NOT NULL,
                    password_salt BLOB NOT NULL,
                    created_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS contacts (
                    owner TEXT NOT NULL REFERENCES users(username) ON DELETE CASCADE,
                    contact TEXT NOT NULL REFERENCES users(username) ON DELETE CASCADE,
                    created_at REAL NOT NULL,
                    PRIMARY KEY(owner, contact),
                    CHECK(owner <> contact)
                );
                CREATE TABLE IF NOT EXISTS messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    sender TEXT NOT NULL REFERENCES users(username),
                    recipient TEXT NOT NULL REFERENCES users(username),
                    body TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    delivered INTEGER NOT NULL DEFAULT 0
                );
                CREATE INDEX IF NOT EXISTS idx_messages_pair
                    ON messages(sender, recipient, id);
                CREATE TABLE IF NOT EXISTS shared_files (
                    file_id TEXT PRIMARY KEY,
                    sender TEXT NOT NULL REFERENCES users(username),
                    recipient TEXT NOT NULL REFERENCES users(username),
                    original_name TEXT NOT NULL,
                    stored_name TEXT NOT NULL,
                    size_bytes INTEGER NOT NULL,
                    created_at REAL NOT NULL
                );
            """)

    @staticmethod
    def _password_hash(password: str, salt: bytes) -> bytes:
        return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 310_000)

    def register(self, username: str, password: str):
        """Create a user using a salted PBKDF2 password hash."""
        if not (3 <= len(username) <= 24) or not username.replace("_", "").isalnum():
            return False, "Username must be 3-24 letters, numbers, or underscores."
        if len(password) < 8:
            return False, "Password must contain at least 8 characters."
        salt = os.urandom(16)
        digest = self._password_hash(password, salt)
        try:
            with self._connect() as db:
                db.execute(
                    "INSERT INTO users(username,password_hash,password_salt,created_at) VALUES(?,?,?,?)",
                    (username, digest, salt, time.time())
                )
            return True, "Account created."
        except sqlite3.IntegrityError:
            return False, "That username is already registered."

    def authenticate(self, username: str, password: str) -> bool:
        with self._connect() as db:
            row = db.execute(
                "SELECT password_hash,password_salt FROM users WHERE username=?",
                (username,)
            ).fetchone()
        if row is None:
            return False
        candidate = self._password_hash(password, row["password_salt"])
        return hmac.compare_digest(candidate, row["password_hash"])

    def user_exists(self, username: str) -> bool:
        with self._connect() as db:
            return db.execute("SELECT 1 FROM users WHERE username=?", (username,)).fetchone() is not None

    def list_users(self, exclude: str):
        with self._connect() as db:
            rows = db.execute("SELECT username FROM users WHERE username<>? ORDER BY username", (exclude,)).fetchall()
        return [row["username"] for row in rows]

    def add_contact(self, owner: str, contact: str):
        if owner.casefold() == contact.casefold():
            return False, "You cannot add yourself."
        if not self.user_exists(contact):
            return False, "No account exists with that username."
        try:
            with self._connect() as db:
                db.execute("INSERT INTO contacts(owner,contact,created_at) VALUES(?,?,?)",
                           (owner, contact, time.time()))
            return True, f"{contact} added to contacts."
        except sqlite3.IntegrityError:
            return False, "That contact is already in your list."

    def contacts(self, owner: str):
        with self._connect() as db:
            rows = db.execute("SELECT contact FROM contacts WHERE owner=? ORDER BY contact", (owner,)).fetchall()
        return [row["contact"] for row in rows]

    def save_message(self, sender: str, recipient: str, body: str) -> int:
        with self._connect() as db:
            cursor = db.execute(
                "INSERT INTO messages(sender,recipient,body,created_at,delivered) VALUES(?,?,?,?,0)",
                (sender, recipient, body, time.time())
            )
            return int(cursor.lastrowid)

    def mark_delivered(self, message_id: int):
        with self._connect() as db:
            db.execute("UPDATE messages SET delivered=1 WHERE id=?", (message_id,))

    def pending_messages(self, recipient: str):
        with self._connect() as db:
            rows = db.execute(
                "SELECT id,sender,body,created_at FROM messages WHERE recipient=? AND delivered=0 ORDER BY id",
                (recipient,)
            ).fetchall()
            ids = [row["id"] for row in rows]
            if ids:
                db.executemany("UPDATE messages SET delivered=1 WHERE id=?", [(i,) for i in ids])
        return [dict(row) for row in rows]

    def history(self, user_a: str, user_b: str, limit: int = 50):
        with self._connect() as db:
            rows = db.execute("""
                SELECT id,sender,recipient,body,created_at FROM messages
                WHERE (sender=? AND recipient=?) OR (sender=? AND recipient=?)
                ORDER BY id DESC LIMIT ?
            """, (user_a, user_b, user_b, user_a, limit)).fetchall()
        return [dict(row) for row in reversed(rows)]

    def save_file(self, sender: str, recipient: str, original_name: str, data: bytes):
        file_id = uuid.uuid4().hex
        stored_name = file_id + ".bin"
        path = self.upload_dir / stored_name
        path.write_bytes(data)
        try:
            with self._connect() as db:
                db.execute("""
                    INSERT INTO shared_files(file_id,sender,recipient,original_name,stored_name,size_bytes,created_at)
                    VALUES(?,?,?,?,?,?,?)
                """, (file_id, sender, recipient, original_name, stored_name, len(data), time.time()))
        except Exception:
            path.unlink(missing_ok=True)
            raise
        return file_id

    def get_file(self, file_id: str, requester: str) -> Optional[dict]:
        with self._connect() as db:
            row = db.execute("""
                SELECT * FROM shared_files WHERE file_id=? AND (sender=? OR recipient=?)
            """, (file_id, requester, requester)).fetchone()
        if row is None:
            return None
        result = dict(row)
        result["data"] = (self.upload_dir / result["stored_name"]).read_bytes()
        return result
