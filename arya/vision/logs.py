"""
Logging for the vision package.

The rest of ARYA prints "Area: message" lines that the desktop app sends, with timestamps, to arya.log (it swaps
sys.stdout). Vision uses the logging module instead, with one handler that writes to whatever sys.stdout is at the
time of the call, in the same style, so its lines end up in the same log.
"""
from __future__ import annotations

import logging
import sys

ROOT = "arya.vision"


class _StdoutHandler(logging.StreamHandler):
    """Looks up sys.stdout on every record: the desktop app replaces it after import."""

    @property
    def stream(self):  # type: ignore[override]
        return sys.stdout

    @stream.setter
    def stream(self, _value) -> None:
        pass


def get_logger(name: str = "") -> logging.Logger:
    """A child of the "arya.vision" logger, e.g. get_logger("camera") -> "Vision/camera: …" lines."""
    root = logging.getLogger(ROOT)
    if not root.handlers:
        handler = _StdoutHandler()
        handler.setFormatter(_Formatter())
        root.addHandler(handler)
        root.setLevel(logging.INFO)
        root.propagate = False
    return logging.getLogger(f"{ROOT}.{name}") if name else root


class _Formatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        area = record.name[len(ROOT) + 1:] if record.name.startswith(ROOT + ".") else ""
        prefix = f"Vision/{area}" if area else "Vision"
        level = "" if record.levelno <= logging.INFO else f"{record.levelname}: "
        text = f"{prefix}: {level}{record.getMessage()}"
        if record.exc_info:
            text += "\n" + self.formatException(record.exc_info)
        return text
