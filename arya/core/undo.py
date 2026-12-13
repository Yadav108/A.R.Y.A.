# Adapted from Ultron by AbuZar-Ansarii (github.com/AbuZar-Ansarii/Ultron), MIT per its README.
"""
One undo stack for everything ARYA changes that can be changed back ("undo that").

A tool marked "danger": "reversible" (arya/tools/registry/) does its work, then records how to reverse it:

    old = pyperclip.paste()
    pyperclip.copy(new)
    push_undo("copy to the clipboard", lambda: pyperclip.copy(old) or "The clipboard has its old text again.")

Only the tool knows what reversing it means, so each tool writes its own undo function; this module keeps the
order, the size limit and the locking. undo_last() runs the newest entry and removes it first, so an undo that
fails is not tried again on a world that has changed since. Undo functions may be plain functions (run in a
worker thread) or coroutines, and return a short sentence or None.

Undoing does not need a yes: it puts back something ARYA just did. delete and move still ask before they run
(arya/core/policy.py); undo is the second safety net, not a replacement for the first.

The stack lives in memory only. After a restart there is nothing to undo, which is the honest answer: ARYA can't
know what happened to the file in between.
"""
from __future__ import annotations

import asyncio
import inspect
import os
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from arya.core.logs import get_logger

log = get_logger("undo", "Undo")

MAX_DEPTH = max(1, int(os.getenv("ARYA_UNDO_DEPTH", "20")))


@dataclass
class _Entry:
    label: str                                  # what was done, as ARYA says it: "move report.pdf to Documents"
    undo: Callable[[], Any]
    at: float = field(default_factory=time.time)


_lock = threading.Lock()
_stack: list[_Entry] = []


def push_undo(label: str, undo_fn: Callable[[], Any]) -> None:
    """Record that `label` just happened and `undo_fn()` reverses it. Never raises: a failed registration must
    not turn the action that did succeed into an error."""
    if not callable(undo_fn):
        return
    try:
        with _lock:
            _stack.append(_Entry(label=str(label)[:120], undo=undo_fn))
            del _stack[:-MAX_DEPTH]             # the oldest go first: recent mistakes are what people undo
    except Exception as exc:                    # pragma: no cover
        log.warning("couldn't record %s: %s", label, exc)


def can_undo() -> bool:
    with _lock:
        return bool(_stack)


def peek() -> str:
    """The label undo_last() would reverse, or ''."""
    with _lock:
        return _stack[-1].label if _stack else ""


def history() -> list[str]:
    """Labels, newest first."""
    with _lock:
        return [e.label for e in reversed(_stack)]


def discard(label: str) -> bool:
    """Drop the newest entry with this label without running it (it was undone another way)."""
    label = str(label)[:120]
    with _lock:
        for i in range(len(_stack) - 1, -1, -1):
            if _stack[i].label == label:
                del _stack[i]
                return True
    return False


def clear() -> None:
    with _lock:
        _stack.clear()


async def undo_last() -> str:
    """Reverse the newest entry and say what happened."""
    with _lock:
        entry = _stack.pop() if _stack else None
    if entry is None:
        return ("There's nothing for me to undo. I can undo what I changed myself since I started: files I moved "
                "or deleted, the clipboard, notes, volume and music, and timers I cancelled.")
    try:
        if inspect.iscoroutinefunction(entry.undo):
            detail = await entry.undo()
        else:
            detail = await asyncio.to_thread(entry.undo)
            if inspect.isawaitable(detail):
                detail = await detail
    except Exception as exc:
        from arya.core.policy import ConfirmationRequired
        if isinstance(exc, ConfirmationRequired):       # this undo needs a yes first (uncovering the camera)
            log.info("undo of %s asks first", entry.label)
            raise
        log.warning("undo of %s failed: %s", entry.label, exc)
        return f"I couldn't undo {entry.label}: {exc}"
    log.info("undone: %s", entry.label)
    return f"Undone: {entry.label}." + (f" {detail}" if detail else "")
