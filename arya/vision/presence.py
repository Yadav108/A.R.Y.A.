"""
Who is in the room, with hysteresis so a missed detection or someone walking past doesn't flip it.

  anyone       PRESENT after being seen for `enter_after_s` (short gaps allowed), AWAY after `leave_after_s` unseen
  each name    PRESENT when their face is recognised twice within a few seconds; AWAY when the room empties, or
               when their face hasn't been recognised for `name_forget_s` (someone else may have taken their place)
  unknown face seen for `unknown_after_s` with no known face in view -> one UnknownFace, then quiet for a cooldown

PersonEntered / PersonLeft / FaceRecognized / UnknownFace go on the event bus. The Greeter decides whether to say
hello (once per `greet_cooldown_s` per person).
"""
from __future__ import annotations

import enum
from dataclasses import dataclass
from typing import Iterable

from arya.vision.config import PresenceSettings
from arya.vision.events import EventBus, FaceRecognized, PersonEntered, PersonLeft, UnknownFace


class PresenceState(enum.Enum):
    AWAY = "away"
    PRESENT = "present"


class Hysteresis:
    """AWAY -> PRESENT after `enter_after_s` of sightings (gaps up to `gap_s`), PRESENT -> AWAY after `leave_after_s`."""

    def __init__(self, enter_after_s: float, leave_after_s: float, gap_s: float = 1.0) -> None:
        self.enter_after_s, self.leave_after_s, self.gap_s = enter_after_s, leave_after_s, gap_s
        self.state = PresenceState.AWAY
        self.streak_start: float | None = None
        self.last_seen: float | None = None

    def update(self, seen: bool, now: float) -> str | None:
        """'entered', 'left' or None."""
        if seen:
            if self.state is PresenceState.AWAY:
                if self.streak_start is None or (self.last_seen is not None and now - self.last_seen > self.gap_s):
                    self.streak_start = now
                self.last_seen = now
                if now - self.streak_start >= self.enter_after_s:
                    self.state = PresenceState.PRESENT
                    return "entered"
            else:
                self.last_seen = now
            return None
        if self.state is PresenceState.PRESENT and self.last_seen is not None \
                and now - self.last_seen >= self.leave_after_s:
            return self.force_away()
        if self.state is PresenceState.AWAY and self.last_seen is not None and now - self.last_seen > self.gap_s:
            self.streak_start = None
        return None

    def force_away(self) -> str | None:
        was = self.state
        self.state, self.streak_start = PresenceState.AWAY, None
        return "left" if was is PresenceState.PRESENT else None

    @property
    def present(self) -> bool:
        return self.state is PresenceState.PRESENT


@dataclass(frozen=True)
class FaceSighting:
    name: str | None        # None: a face that matched nobody
    similarity: float = 0.0


class PresenceMonitor:
    NAME_CONFIRM_S = 5.0

    def __init__(self, settings: PresenceSettings, bus: EventBus, faces_known: bool = True,
                 name_forget_s: float = 600.0) -> None:
        self.settings, self.bus = settings, bus
        self.faces_known = faces_known        # with nobody enrolled, every face is "unknown": don't flag them
        self.name_forget_s = name_forget_s
        self.anyone = Hysteresis(settings.enter_after_s, settings.leave_after_s)
        self.people: dict[str, PresenceState] = {}
        self._first_hit: dict[str, float] = {}
        self._last_hit: dict[str, float] = {}
        self._unknown_since: float | None = None
        self._unknown_last: float | None = None
        self._unknown_alerted_at: float | None = None

    def update(self, person_seen: bool, faces: Iterable[FaceSighting] | None, now: float) -> None:
        """`faces` is None on frames where face recognition didn't run (it runs every Nth frame)."""
        faces = list(faces) if faces is not None else None
        seen = person_seen or bool(faces)
        change = self.anyone.update(seen, now)
        if change == "entered":
            self.bus.publish(PersonEntered(name=None))
        elif change == "left":
            for name in [n for n, s in self.people.items() if s is PresenceState.PRESENT]:
                self._leave(name)
            self.bus.publish(PersonLeft(name=None))
        if faces is None:
            return
        known = [f for f in faces if f.name]
        for f in known:
            self._hit(f.name, f.similarity, now)       # type: ignore[arg-type]
        for name, state in list(self.people.items()):
            if state is PresenceState.PRESENT and now - self._last_hit.get(name, now) >= self.name_forget_s:
                self._leave(name)
        self._unknown(any(f.name is None for f in faces) and not known, now)

    def _hit(self, name: str, similarity: float, now: float) -> None:
        last = self._last_hit.get(name)
        self._last_hit[name] = now
        if self.people.get(name) is PresenceState.PRESENT:
            return
        if last is None or now - last > self.NAME_CONFIRM_S:
            self._first_hit[name] = now
            return
        self.people[name] = PresenceState.PRESENT
        self.bus.publish(FaceRecognized(name=name, score=similarity))
        self.bus.publish(PersonEntered(name=name))

    def _leave(self, name: str) -> None:
        self.people[name] = PresenceState.AWAY
        self.bus.publish(PersonLeft(name=name))

    def _unknown(self, unknown_only: bool, now: float) -> None:
        s = self.settings
        if not unknown_only:
            if self._unknown_last is None or now - self._unknown_last > 2.0:
                self._unknown_since = None
            return
        self._unknown_last = now
        if self._unknown_since is None:
            self._unknown_since = now
        if not (self.faces_known and s.unknown_alert) or now - self._unknown_since < s.unknown_after_s:
            return
        if self._unknown_alerted_at is not None and now - self._unknown_alerted_at < s.unknown_cooldown_s:
            return
        self._unknown_alerted_at = now
        self.bus.publish(UnknownFace())

    # ── queries ──────────────────────────────────────────────────────────────

    def is_present(self, name: str | None = None) -> bool:
        if name is None:
            return self.anyone.present
        return any(n.lower() == name.lower() and s is PresenceState.PRESENT for n, s in self.people.items())

    def present_names(self) -> list[str]:
        return sorted(n for n, s in self.people.items() if s is PresenceState.PRESENT)

    def reset(self) -> None:
        """Privacy / camera off: nothing is known any more (no PersonLeft events: we just stopped looking)."""
        self.anyone = Hysteresis(self.settings.enter_after_s, self.settings.leave_after_s)
        self.people.clear()
        self._first_hit.clear()
        self._last_hit.clear()
        self._unknown_since = self._unknown_last = None


class Greeter:
    """Hello once per person per cooldown, not every time they walk back into view."""

    def __init__(self, cooldown_s: float) -> None:
        self.cooldown_s = cooldown_s
        self._last: dict[str, float] = {}

    def should_greet(self, name: str, now: float) -> bool:
        last = self._last.get(name.lower())
        if last is not None and now - last < self.cooldown_s:
            return False
        self._last[name.lower()] = now
        return True
