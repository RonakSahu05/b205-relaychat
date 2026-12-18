"""Wire-protocol helpers for RelayChat.

RelayChat uses TCP with newline-delimited JSON (NDJSON). Each frame is one
UTF-8 JSON object followed by a newline. Binary file contents are Base64
encoded in file-transfer frames.
"""
from __future__ import annotations

import json
from typing import Any

MAX_FRAME_BYTES = 8 * 1024 * 1024  # Includes room for Base64-encoded files.
MAX_FILE_BYTES = 5 * 1024 * 1024


class ProtocolError(ValueError):
    """Raised when a peer sends an invalid or oversized protocol frame."""


def encode_frame(payload: dict[str, Any]) -> bytes:
    """Serialize one protocol object into a newline-terminated frame."""
    if not isinstance(payload, dict):
        raise ProtocolError("A protocol frame must be a JSON object.")
    try:
        raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ProtocolError(f"Frame is not JSON serializable: {exc}") from exc
    if len(raw) > MAX_FRAME_BYTES:
        raise ProtocolError("Frame exceeds the maximum permitted size.")
    return raw + b"\n"


def decode_frame(raw: bytes) -> dict[str, Any]:
    """Decode a single frame, validating size and top-level structure."""
    if len(raw) > MAX_FRAME_BYTES:
        raise ProtocolError("Frame exceeds the maximum permitted size.")
    try:
        value = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ProtocolError("Frame must contain valid UTF-8 JSON.") from exc
    if not isinstance(value, dict):
        raise ProtocolError("A protocol frame must be a JSON object.")
    return value


def validate_text(value: Any, field: str, max_length: int = 4000) -> str:
    """Validate user-supplied text fields before they enter the application."""
    if not isinstance(value, str):
        raise ProtocolError(f"'{field}' must be text.")
    value = value.strip()
    if not value:
        raise ProtocolError(f"'{field}' cannot be empty.")
    if len(value) > max_length:
        raise ProtocolError(f"'{field}' is too long (maximum {max_length} characters).")
    return value
