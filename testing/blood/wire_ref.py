"""Minimal stdlib-only Wire v1 framing helpers for offline Blood probe tests."""

from __future__ import annotations

import json
import os
import time
from typing import Any

MAX_FRAME = 16 * 1024 * 1024


class WireError(ValueError):
    """Raised when a Wire v1 frame header or payload is malformed."""


def encode_frame(frame: Any) -> bytes:
    """Encode a JSON object as a big-endian length-prefixed UTF-8 Wire v1 frame."""
    payload = json.dumps(frame, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    if not payload or len(payload) > MAX_FRAME:
        raise WireError(f"invalid frame length: {len(payload)}")
    return len(payload).to_bytes(4, "big") + payload


class FrameReader:
    """Incremental Wire v1 frame decoder."""

    def __init__(self) -> None:
        self._buf = bytearray()

    def push(self, chunk: bytes) -> list[dict[str, Any]]:
        self._buf.extend(chunk)
        frames: list[dict[str, Any]] = []
        while len(self._buf) >= 4:
            size = int.from_bytes(self._buf[:4], "big")
            if size == 0 or size > MAX_FRAME:
                raise WireError(f"invalid frame length: {size}")
            if len(self._buf) < 4 + size:
                break
            raw = bytes(self._buf[4 : 4 + size])
            del self._buf[: 4 + size]
            try:
                text = raw.decode("utf-8")
                obj = json.loads(text)
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise WireError(f"malformed frame payload: {exc}") from exc
            if not isinstance(obj, dict):
                raise WireError("frame payload must be a JSON object")
            frames.append(obj)
        return frames


def command_id(now_ms: int | None = None) -> str:
    """Generate a random UUIDv7 string for Wire v1 commands."""
    ms = int(time.time() * 1000) if now_ms is None else now_ms
    rand = os.urandom(10)
    raw = bytearray(16)
    raw[0:6] = (ms & 0xFFFFFFFFFFFF).to_bytes(6, "big")
    raw[6] = 0x70 | (rand[0] & 0x0F)
    raw[7] = rand[1]
    raw[8] = 0x80 | (rand[2] & 0x3F)
    raw[9:16] = rand[3:10]
    h = raw.hex()
    return f"{h[0:8]}-{h[8:12]}-{h[12:16]}-{h[16:20]}-{h[20:32]}"
