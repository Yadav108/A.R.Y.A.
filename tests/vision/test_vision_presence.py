"""Presence hysteresis: flicker doesn't flip it, short gaps don't end it, names need two sightings, the room
emptying clears names, unknown faces flagged once per cooldown (and never with nobody enrolled), greetings once
per cooldown."""
from __future__ import annotations

from arya.vision.config import PresenceSettings
from arya.vision.events import EventBus, Event
from arya.vision.presence import FaceSighting, Greeter, Hysteresis, PresenceMonitor


def run(h: Hysteresis, pattern: list[tuple[float, bool]]) -> list[tuple[float, str]]:
    out = []
    for t, seen in pattern:
        r = h.update(seen, t)
        if r:
            out.append((t, r))
    return out


def frames(t0: float, t1: float, seen: bool, dt: float = 0.1):
    n = round((t1 - t0) / dt)
    return [(round(t0 + i * dt, 3), seen) for i in range(n)]


def test_enter_needs_sustained_sighting():
    h = Hysteresis(enter_after_s=1.5, leave_after_s=60, gap_s=1.0)
    # 1 s seen, 2 s gap, 1 s seen: never 1.5 s in a row -> stays away
    assert run(h, frames(0, 1, True) + frames(1, 3, False) + frames(3, 4, True)) == []
    assert run(h, frames(4, 6, True)) == [(4.5, "entered")]


def test_short_gaps_tolerated_and_leave_after_timeout():
    h = Hysteresis(enter_after_s=1.0, leave_after_s=10, gap_s=1.0)
    pattern = frames(0, 1.5, True) + frames(1.5, 1.9, False) + frames(1.9, 3, True)
    assert [r for _, r in run(h, pattern)] == ["entered"]
    pattern = frames(3, 12, False) + frames(12, 12.5, True) + frames(12.5, 22.4, False)   # a blip resets the clock
    assert run(h, pattern) == []
    assert run(h, frames(22.4, 23, False)) == [(22.5, "left")]


def test_flicker_never_flips_state():
    h = Hysteresis(enter_after_s=1.5, leave_after_s=5, gap_s=0.3)
    pattern = [(i * 0.1, i % 7 == 0) for i in range(300)]           # one detection every 0.7 s: noise
    assert run(h, pattern) == []


def monitor(**kw) -> tuple[PresenceMonitor, list[Event]]:
    bus, events = EventBus(), []
    bus.subscribe(Event, events.append)
    s = PresenceSettings(enter_after_s=1.0, leave_after_s=5.0, unknown_after_s=2.0, unknown_cooldown_s=60, **kw)
    return PresenceMonitor(s, bus, name_forget_s=30), events


def names(events):
    return [(type(e).__name__, getattr(e, "name", None)) for e in events]


def test_named_presence_and_room_emptying():
    m, events = monitor()
    aryan = [FaceSighting("Aryan", 0.8)]
    m.update(True, aryan, 0.0)
    assert not m.is_present("aryan")                                 # one sighting isn't enough
    m.update(True, None, 0.5)
    m.update(True, aryan, 1.0)
    m.update(True, aryan, 1.2)
    assert m.is_present("Aryan") and m.is_present()
    assert ("FaceRecognized", "Aryan") in names(events) and ("PersonEntered", None) in names(events)
    for i in range(70):                                              # facing away: person box only
        m.update(True, [] if i % 2 else None, 1.2 + i * 0.1)
    assert m.is_present("Aryan")
    t = 8.2
    while t < 15:
        m.update(False, None, t)
        t += 0.1
    assert not m.is_present() and not m.is_present("Aryan")
    assert names(events)[-2:] == [("PersonLeft", "Aryan"), ("PersonLeft", None)]


def test_name_forgotten_when_not_recognised_for_long():
    m, events = monitor()
    for t in (0.0, 1.0, 2.0):
        m.update(True, [FaceSighting("Aryan", 0.8)], t)
    for i in range(40):
        m.update(True, [FaceSighting("Sara", 0.7)], 3.0 + i)
    assert not m.is_present("Aryan") and m.is_present("Sara")


def test_unknown_face_flagged_once_per_cooldown():
    m, events = monitor()
    stranger = [FaceSighting(None, 0.1)]
    t = 0.0
    while t < 10:
        m.update(True, stranger, t)
        t += 0.2
    assert names(events).count(("UnknownFace", None)) == 1
    while t < 80:
        m.update(True, stranger, t)
        t += 0.5
    assert names(events).count(("UnknownFace", None)) == 2


def test_unknown_not_flagged_with_known_face_present_or_nobody_enrolled():
    m, events = monitor()
    for i in range(50):
        m.update(True, [FaceSighting(None, 0.1), FaceSighting("Aryan", 0.8)], i * 0.2)
    assert ("UnknownFace", None) not in names(events)
    m, events = monitor()
    m.faces_known = False
    for i in range(50):
        m.update(True, [FaceSighting(None, 0.1)], i * 0.2)
    assert ("UnknownFace", None) not in names(events)


def test_greeter_cooldown():
    g = Greeter(cooldown_s=1800)
    assert g.should_greet("Aryan", 0)
    assert not g.should_greet("aryan", 600)
    assert g.should_greet("Sara", 600)
    assert g.should_greet("Aryan", 1801)
