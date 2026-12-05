"""
Typed events from the vision pipeline, and a small thread-safe bus.

Publishers are worker threads; handlers run in the publisher's thread and must be quick. A handler that needs the
asyncio loop (speaking, the app) hands off with `on_loop(loop, fn)`. A handler that raises is logged and skipped;
it never stops the pipeline.
"""
from __future__ import annotations

import asyncio
import threading
import time
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Callable, TypeVar

from arya.vision.logs import get_logger

log = get_logger("events")


@dataclass(frozen=True)
class Event:
    ts: float = field(default_factory=time.time, kw_only=True)


@dataclass(frozen=True)
class CameraOnline(Event):
    stream: str = "sub"


@dataclass(frozen=True)
class CameraOffline(Event):
    reason: str = ""
    retry_in_s: float = 0.0


@dataclass(frozen=True)
class FaceRecognized(Event):
    name: str
    score: float


@dataclass(frozen=True)
class UnknownFace(Event):
    score: float = 0.0


@dataclass(frozen=True)
class PersonEntered(Event):
    name: str | None = None        # None: someone (anyone) is now in the room


@dataclass(frozen=True)
class PersonLeft(Event):
    name: str | None = None


@dataclass(frozen=True)
class GestureDetected(Event):
    gesture: str                   # "thumbs_up" | "open_palm" | ...
    score: float = 0.0


@dataclass(frozen=True)
class TrackingStarted(Event):
    target: str | None = None


@dataclass(frozen=True)
class TargetLost(Event):
    target: str | None = None


@dataclass(frozen=True)
class TargetReacquired(Event):
    target: str | None = None


@dataclass(frozen=True)
class TrackingStopped(Event):
    reason: str = ""


@dataclass(frozen=True)
class PrivacyChanged(Event):
    on: bool


E = TypeVar("E", bound=Event)
Handler = Callable[[Event], None]


class EventBus:
    def __init__(self) -> None:
        self._handlers: dict[type, list[Handler]] = defaultdict(list)
        self._lock = threading.Lock()

    def subscribe(self, kind: type[E], handler: Callable[[E], None]) -> Callable[[], None]:
        """Call `handler` for every event of `kind` (or a subclass; `Event` = everything). Returns unsubscribe."""
        with self._lock:
            self._handlers[kind].append(handler)  # type: ignore[arg-type]

        def unsubscribe() -> None:
            with self._lock:
                if handler in self._handlers[kind]:
                    self._handlers[kind].remove(handler)  # type: ignore[arg-type]
        return unsubscribe

    def publish(self, event: Event) -> None:
        with self._lock:
            handlers = [h for kind, hs in self._handlers.items() if isinstance(event, kind) for h in hs]
        for handler in handlers:
            try:
                handler(event)
            except Exception:
                log.exception("event handler failed for %s", type(event).__name__)


def on_loop(loop: asyncio.AbstractEventLoop, fn: Callable[[E], object]) -> Callable[[E], None]:
    """Wrap a handler so it runs on the asyncio loop; if it returns a coroutine, that is scheduled too."""
    def handler(event: E) -> None:
        def run() -> None:
            result = fn(event)
            if asyncio.iscoroutine(result):
                loop.create_task(result)
        if not loop.is_closed():
            loop.call_soon_threadsafe(run)
    return handler
