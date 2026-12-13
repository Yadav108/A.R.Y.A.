"""
Logging for ARYA modules that use the logging module instead of print.

ARYA's log is stdout: the desktop app swaps sys.stdout for a stream that timestamps every line into arya.log, and
the rest of ARYA prints "Area: message" lines. Loggers from here write in that same style ("Tools: loaded 33
tools") to whatever sys.stdout is at the time of the call, so their lines land in the same log, after the swap
too. (arya/vision/logs.py does the same for the room camera.)

    log = get_logger("tools", "Tools")
    log.info("loaded %d tools", n)          ->  "Tools: loaded 33 tools"
    log.warning("skipped %s", f)           ->  "Tools: WARNING: skipped bad.py"
"""
from __future__ import annotations

import logging
import sys

ROOT = "arya"


class _StdoutHandler(logging.StreamHandler):
    """Looks up sys.stdout on every record: the desktop app replaces it after import."""

    @property
    def stream(self):  # type: ignore[override]
        return sys.stdout

    @stream.setter
    def stream(self, _value) -> None:
        pass


class _AreaFormatter(logging.Formatter):
    def __init__(self, area: str) -> None:
        super().__init__()
        self.area = area

    def format(self, record: logging.LogRecord) -> str:
        level = "" if record.levelno <= logging.INFO else f"{record.levelname}: "
        text = f"{self.area}: {level}{record.getMessage()}"
        if record.exc_info:
            text += "\n" + self.formatException(record.exc_info)
        return text


def get_logger(name: str, area: str | None = None) -> logging.Logger:
    """The logger "arya.<name>", printing "<area>: message" lines to stdout (area defaults to Name)."""
    log = logging.getLogger(f"{ROOT}.{name}")
    if not log.handlers:
        handler = _StdoutHandler()
        handler.setFormatter(_AreaFormatter(area or name.capitalize()))
        log.addHandler(handler)
        log.setLevel(logging.INFO)
        log.propagate = False          # one line per record, whatever the root logger is set up to do
    return log
