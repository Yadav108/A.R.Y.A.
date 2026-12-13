# Adapted from Ultron by AbuZar-Ansarii (github.com/AbuZar-Ansarii/Ultron), MIT per its README.
"""
The confirmation gate: one question waiting for a yes or no, which only the user can answer.

Why it exists: a tool argument such as confirmed=true is written by the model, so it proves nothing. Here the
model can only *ask*: a tool that needs a yes is parked with request(), and ARYA says the returned question.
The answer comes from outside the model:

  - the user's next turn, read by plain string checks (policy.parse_yes_no: "yes", "go ahead", "no", "cancel" …),
    whether spoken, typed, or sent by the app's "Yes, do it" / "No" buttons (they send the word "yes"/"no");
  - nothing else. No model output, tool argument or tool result can call resolve().

Rules:
  - One question at a time. A new request replaces a waiting one, and the new question says so.
  - A question expires after TTL_S (ARYA_CONFIRM_TTL_S, default 60 s: a spoken answer after a long reply can take
    more than 30 s). An expired question can't be answered; ARYA says it timed out.
  - On yes, the parked action runs off the event loop's critical path: a coroutine is awaited (ARYA's tools do
    their blocking work in threads), a plain function runs in a worker thread. Audio capture has its own thread
    (arya/core/hotword.py) and is never blocked either way.

The same slot holds ARYA's own yes/no offers ("ask the cloud?", "switch to work mode?"), which have no run
function: the turn pipeline in llm.py handles those by kind. arya/core/policy.py decides *which* tools must ask.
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

log = get_logger("confirm", "Confirm")

TTL_S = max(5.0, float(os.getenv("ARYA_CONFIRM_TTL_S", "60")))

_clock: Callable[[], float] = time.monotonic          # tests replace it


@dataclass
class Pending:
    tool: str                                  # tool name, or the kind of offer ("ask_cloud", "switch_mode" …)
    args: dict
    question: str                              # what ARYA asked
    request: str = ""                          # the user's words that led to it
    run: Callable[[], Any] | None = None       # what "yes" does (None = an offer the turn pipeline handles)
    title: str = ""                            # short name of the action, for "I dropped the question about …"
    expires: float = field(default_factory=lambda: _clock() + TTL_S)

    def expired(self) -> bool:
        return _clock() > self.expires


_lock = threading.Lock()
_pending: Pending | None = None
last_asked = 0.0                               # when a question was last asked (expired ones included)


def _title(tool: str, args: dict) -> str:
    target = next((str(args[k]) for k in ("app_name", "path", "source", "url", "command") if args.get(k)), "")
    return tool.replace("_", " ") + (f" {target}" if target else "")


def request(key: str, title: str, question: str, run: Callable[[], Any] | None = None, *,
            args: dict | None = None, request_text: str = "") -> str:
    """Park an action behind a yes/no and return the question to say. Replacing a waiting *action* adds a
    sentence saying so; replacing an offer (which has no run function) doesn't."""
    global _pending, last_asked
    with _lock:
        old = _pending if _pending is not None and not _pending.expired() else None
        _pending = Pending(tool=key, args=dict(args or {}), question=question, request=request_text, run=run,
                           title=title or _title(key, args or {}))
        last_asked = _clock()
    if old is not None and old.run is not None and (old.tool, old.args) != (key, args or {}):
        log.info("replaced the waiting question about %s with %s", old.title, _pending.title)
        return f"I've dropped the earlier question about {old.title}. {question}"
    return question


def current() -> Pending | None:
    """The waiting question, or None (an expired one is cleared)."""
    global _pending
    with _lock:
        if _pending is not None and _pending.expired():
            log.info("question about %s expired", _pending.title)
            _pending = None
        return _pending


def has_pending() -> bool:
    return current() is not None


def take() -> Pending | None:
    """Remove and return the waiting question (None if there is none or it expired)."""
    global _pending
    p = current()
    with _lock:
        _pending = None
    return p


def cancel() -> None:
    global _pending
    with _lock:
        _pending = None


def asked_recently(window_s: float = 600.0) -> bool:
    return _clock() - last_asked < window_s


async def run(p: Pending) -> str:
    """Do what a taken question's "yes" means. Coroutines are awaited, plain functions run in a worker thread."""
    if p.run is None:
        raise ValueError(f"'{p.tool}' is an offer without an action")
    if inspect.iscoroutinefunction(p.run):
        result = await p.run()
    else:
        result = await asyncio.to_thread(p.run)
        if inspect.isawaitable(result):
            result = await result
    log.info("confirmed: %s", p.title)
    return "Done." if result is None else str(result)


async def resolve(accepted: bool) -> str | None:
    """Answer the waiting question. Returns the action's result, "Okay, I won't." for no, or None when nothing
    was waiting (or it had expired). Called by ARYA's turn pipeline after parse_yes_no — never by the model."""
    p = take()
    if p is None:
        return None
    if not accepted:
        log.info("declined: %s", p.title)
        return "Okay, I won't."
    if p.run is None:
        return None
    return await run(p)


def resolve_sync(accepted: bool) -> str | None:
    """resolve() for callers that hold no event loop of their own (tests, a future hotkey thread)."""
    return asyncio.run(resolve(accepted))
