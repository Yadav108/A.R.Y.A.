"""Gesture debounce (hold time, one event per hold, cooldown, flicker), the service publishing GestureDetected and
an open palm stopping tracking, and the real MediaPipe model if it is downloaded."""
from __future__ import annotations

import numpy as np
import pytest

from arya.vision.detectors.gestures import Debouncer, GestureHit
from arya.vision.events import GestureDetected

UP = [GestureHit("thumbs_up", 0.9)]


def feed(d: Debouncer, pattern, dt=0.1, t0=0.0):
    fired = []
    for i, hits in enumerate(pattern):
        for h in d.update(hits, t0 + i * dt):
            fired.append((round(t0 + i * dt, 2), h.gesture))
    return fired


def test_needs_hold_time():
    d = Debouncer(hold_s=0.5, cooldown_s=2.0)
    assert feed(d, [UP] * 4) == []                          # 0.3 s: not yet
    assert feed(d, [UP] * 3, t0=0.4) == [(0.5, "thumbs_up")]


def test_one_event_per_hold():
    d = Debouncer(hold_s=0.5, cooldown_s=2.0)
    assert len(feed(d, [UP] * 60)) == 1                     # six seconds of thumb up = one "yes"


def test_cooldown_after_release():
    d = Debouncer(hold_s=0.3, cooldown_s=2.0)
    pattern = [UP] * 5 + [[]] * 10 + [UP] * 5 + [[]] * 25 + [UP] * 5
    fired = feed(d, pattern)
    assert [t for t, _ in fired] == [0.3, 4.8]      # 2nd hold (1.5 s) too soon after the 1st; 3rd (4.5 s) + 0.3 s hold


def test_flicker_never_fires():
    d = Debouncer(hold_s=0.5, cooldown_s=1.0, gap_s=0.15)
    pattern = [UP if i % 3 == 0 else [] for i in range(100)]
    assert feed(d, pattern) == []


def test_short_gaps_tolerated_and_gestures_independent():
    d = Debouncer(hold_s=0.5, cooldown_s=1.0, gap_s=0.4)
    palm = [GestureHit("open_palm", 0.8)]
    pattern = [UP, UP, [], UP, UP, UP + palm, palm, palm, palm, palm, palm]
    fired = feed(d, pattern)
    assert ("thumbs_up" in [g for _, g in fired]) and ("open_palm" in [g for _, g in fired])


def test_service_publishes_and_open_palm_stops_tracking(tmp_path):
    from tests.vision.test_vision_service import make

    class Script:
        def __init__(self):
            self.hits = []

        def recognize(self, image, ts):
            return self.hits

    svc, cam, clock, fake_ptz, faces, events = make(tmp_path)
    svc.gestures = Script()
    svc.settings.detection.gestures_every = 1
    svc.settings.tracking.deg_per_unit_x, svc.settings.tracking.deg_per_unit_y = 50.0, 28.0
    svc.settings.tracking.log_csv = False
    svc.start()
    try:
        svc.track()
        svc.persons.boxes = [(280, 40, 360, 340)]
        svc.gestures.hits = [GestureHit("open_palm", 0.9)]
        for _ in range(10):
            svc.process(cam.feed(clock.t))
            clock.advance(0.1)
        got = [e for e in events if isinstance(e, GestureDetected)]
        assert [e.gesture for e in got] == ["open_palm"]
        assert not svc.tracker.active
        svc.persons.boxes = []                                # nobody in view: gestures aren't even checked
        svc.gestures.hits = [GestureHit("thumbs_up", 0.9)]
        for _ in range(10):
            svc.process(cam.feed(clock.t))
            clock.advance(0.1)
        assert len([e for e in events if isinstance(e, GestureDetected)]) == 1
    finally:
        svc.stop()


def test_mediapipe_model_if_present():
    from arya.vision.config import MODELS_DIR
    path = MODELS_DIR / "gesture_recognizer.task"
    if not path.exists():
        pytest.skip("gesture model not downloaded")
    from arya.vision.detectors.gestures import MediaPipeGestures
    rec = MediaPipeGestures(path)
    try:
        assert rec.recognize(np.zeros((360, 640, 3), np.uint8), 0.0) == []
        assert rec.recognize(np.zeros((360, 640, 3), np.uint8), 0.0) == []     # same timestamp: no crash
    finally:
        rec.close()
