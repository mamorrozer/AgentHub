"""Strict, incremental framing for STDIO protocols used by Worker clients."""

from __future__ import annotations

import json
from pathlib import Path


class StreamProtocolError(ValueError):
    def __init__(self, code, detail):
        super().__init__(detail)
        self.code = code
        self.detail = detail


def _reject_constant(value):
    raise ValueError("non-finite JSON number: %s" % value)


def strict_json_loads(text):
    return json.loads(text, parse_constant=_reject_constant)


class JsonlDecoder:
    """Incremental newline-delimited JSON decoder.

    A physical message may arrive in arbitrary chunks.  A line is emitted only
    when its terminating newline is observed; a non-empty trailing buffer at EOF
    is surfaced as ``INCOMPLETE_MESSAGE`` rather than silently accepted.
    """

    def __init__(self, max_line_bytes=8 * 1024 * 1024):
        self.buffer = ""
        self.max_line_bytes = max_line_bytes
        self.line_number = 0

    def feed(self, chunk):
        if not isinstance(chunk, str):
            chunk = chunk.decode("utf-8")
        self.buffer += chunk
        if len(self.buffer) > self.max_line_bytes and "\n" not in self.buffer:
            raise StreamProtocolError("LINE_TOO_LARGE", "unterminated JSON line is too large")
        messages = []
        while "\n" in self.buffer:
            line, self.buffer = self.buffer.split("\n", 1)
            self.line_number += 1
            line = line.rstrip("\r")
            if not line.strip():
                continue
            if line_number_is_bom(line):
                line = line.lstrip("\ufeff")
            try:
                value = strict_json_loads(line)
            except ValueError as exc:
                raise StreamProtocolError("INVALID_JSON",
                                          "line %d: %s" % (self.line_number, exc)) from exc
            if not isinstance(value, dict):
                raise StreamProtocolError("INVALID_EVENT",
                                          "line %d is not a JSON object" % self.line_number)
            messages.append(value)
        return messages

    def finish(self):
        value = self.buffer.strip()
        self.buffer = ""
        if value:
            raise StreamProtocolError("INCOMPLETE_MESSAGE", "EOF before message newline")
        return []


def line_number_is_bom(line):
    return line.startswith("\ufeff")


def decode_jsonl_text(text, max_line_bytes=8 * 1024 * 1024):
    decoder = JsonlDecoder(max_line_bytes=max_line_bytes)
    messages = decoder.feed(text)
    decoder.finish()
    return messages


def extract_json_objects(text):
    """Yield JSON objects embedded in mixed log text (Doubao CLI logs)."""
    decoder = json.JSONDecoder(parse_constant=_reject_constant)
    cursor = 0
    while True:
        start = text.find("{", cursor)
        if start < 0:
            return
        try:
            value, end = decoder.raw_decode(text[start:])
        except ValueError:
            cursor = start + 1
            continue
        if isinstance(value, dict):
            yield value
        cursor = start + max(1, end)


def read_text(path):
    path = Path(path)
    if not path.is_file():
        return ""
    return path.read_text(encoding="utf-8", errors="replace")
