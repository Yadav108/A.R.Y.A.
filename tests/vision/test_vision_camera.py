"""CameraStream with a fake RTSP source: newest frame wins, backoff on failures, one offline event per outage,
privacy pause closes the stream, stream1 stills, settings and redaction. No camera, no network."""
from __future__ import annotations

import threading
import time

import numpy as np
import pytest

from arya.vision import config as C
from arya.vision.camera import CameraStream, CameraUnavailable
from arya.vision.events import CameraOffline, CameraOnline, EventBus


def img(v: int = 0) -> np.ndarray:
    return np.full((36, 64, 3), v % 256, dtype=np.uint8)


class FakeSource:
    def __init__(self, n: int | None, gate: threading.Event | None = None, fail_after: int | None = None):
        self.n, self.gate, self.fail_after = n, gate, fail_after
        self.closed = False

    def frames(self):
        i = 0
        while self.n is None or i < self.n:
            if self.gate is not None:
                self.gate.wait(0.01)
            if self.fail_after is not None and i >= self.fail_after:
                raise TimeoutError("read timed out")
            yield img(i)
            i += 1
            time.sleep(0.002)

    def close(self):
        self.closed = True


def settings(**kw) -> C.CameraSettings:
    return C.CameraSettings(host="10.0.0.9", user="cam", password="s3cr/t", backoff_initial_s=1, backoff_max_s=8, **kw)


def wait_until(cond, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.005)
    return False


def test_reconnect_with_exponential_backoff_and_one_offline_event():
    attempts, sleeps, events = [], [], []
    bus = EventBus()
    bus.subscribe(CameraOffline, events.append)
    bus.subscribe(CameraOnline, events.append)

    def factory(url, timeout):
        attempts.append(url)
        if len(attempts) <= 5:
            raise ConnectionRefusedError("connection refused")
        return FakeSource(None)

    cam = CameraStream(settings(), bus=bus, source_factory=factory, sleep=sleeps.append)
    cam.start()
    try:
        assert wait_until(lambda: cam.online)
        assert sleeps[:5] == [1, 2, 4, 8, 8]                 # doubles, capped at backoff_max_s
        assert [type(e).__name__ for e in events] == ["CameraOffline", "CameraOnline"]
        assert cam.backoff_s == 1                            # reset after a good connection
        assert cam.latest() is not None
    finally:
        cam.stop()
    assert not cam.online


def test_stalled_stream_reconnects():
    sources, sleeps = [], []

    def factory(url, timeout):
        s = FakeSource(None, fail_after=3 if not sources else None)
        sources.append(s)
        return s

    cam = CameraStream(settings(), source_factory=factory, sleep=sleeps.append)
    cam.start()
    try:
        assert wait_until(lambda: len(sources) >= 2 and cam.online)
        assert sources[0].closed and sleeps == [1]
        assert "read timed out" not in cam.last_error or cam.online
    finally:
        cam.stop()


def test_latest_keeps_only_newest_and_goes_stale():
    now = [100.0]
    cam = CameraStream(settings(stale_after_s=2.0), clock=lambda: now[0])
    cam._store(img(1))
    cam._store(img(2))
    assert cam.latest().seq == 2 and cam.latest().image[0, 0, 0] == 2
    now[0] += 2.5
    assert cam.latest() is None


def test_wait_next_returns_newer_frame():
    cam = CameraStream(settings())
    cam._store(img(1))
    seq = cam.latest().seq
    threading.Timer(0.05, lambda: cam._store(img(2))).start()
    frame = cam.wait_next(seq, timeout=2)
    assert frame is not None and frame.seq == seq + 1
    assert cam.wait_next(frame.seq, timeout=0.05) is None


def test_pause_closes_stream_and_captures_nothing():
    sources = []

    def factory(url, timeout):
        s = FakeSource(None)
        sources.append(s)
        return s

    cam = CameraStream(settings(), source_factory=factory, sleep=lambda s: None)
    cam.start()
    try:
        assert wait_until(lambda: cam.online)
        cam.pause()
        assert wait_until(lambda: sources[0].closed)
        assert cam.latest() is None and not cam.online
        opened = len(sources)
        time.sleep(0.3)
        assert len(sources) == opened                       # no reconnect attempts while paused
        with pytest.raises(CameraUnavailable):
            cam.grab_still()
        cam.resume()
        assert wait_until(lambda: cam.online)
    finally:
        cam.stop()


def test_grab_still_uses_stream1_and_closes_it():
    seen = []

    def factory(url, timeout):
        seen.append(url)
        s = FakeSource(10)
        seen.append(s)
        return s

    cam = CameraStream(settings(), source_factory=factory)
    still = cam.grab_still(skip=3)
    assert still[0, 0, 0] == 3
    assert seen[0].endswith("/stream1") and seen[1].closed


def test_grab_still_failure_is_camera_unavailable():
    def factory(url, timeout):
        raise OSError("no route to host")

    with pytest.raises(CameraUnavailable):
        CameraStream(settings(), source_factory=factory).grab_still()


def test_set_stream_reconnects_to_other_path():
    urls = []

    def factory(url, timeout):
        urls.append(url)
        return FakeSource(None)

    cam = CameraStream(settings(), source_factory=factory, sleep=lambda s: None)
    cam.start()
    try:
        assert wait_until(lambda: cam.online)
        cam.set_stream("main")
        assert wait_until(lambda: any(u.endswith("/stream1") for u in urls))
    finally:
        cam.stop()


def test_password_never_in_logs_or_events():
    s = settings()
    assert "s3cr" not in s.redacted_url()
    assert s.url().startswith("rtsp://cam:s3cr%2Ft@10.0.0.9:554/stream2")
    events = []
    bus = EventBus()
    bus.subscribe(CameraOffline, events.append)

    def factory(url, timeout):
        raise OSError(f"401 Unauthorized for {url}")

    cam = CameraStream(s, bus=bus, source_factory=factory, sleep=lambda d: cam._stop.set())
    cam.start()
    assert wait_until(lambda: events)
    cam.stop()
    assert "s3cr" not in events[0].reason and "***" in events[0].reason


def test_settings_env_and_overrides(tmp_path):
    path = tmp_path / "vision.json"
    C.save_overrides({"tracking": {"kp": 0.5, "deg_per_unit_x": 50.0}, "camera": {"password": "leak"}}, path)
    assert "leak" not in path.read_text()                   # secrets are never written to vision.json
    env = {"ARYA_VISION": "1", "TAPO_HOST": "10.0.0.9", "TAPO_USER": "u", "TAPO_PASSWORD": "p", "USER_NAME": "Aryan"}
    s = C.load_settings(env, path)
    assert s.enabled and s.configured and s.owner == "Aryan"
    assert s.tracking.kp == 0.5 and not s.tracking.calibrated
    assert s.camera.password.get_secret_value() == "p"
    path.write_text('{"tracking": {"kp": "not a number"}}')
    assert C.load_settings(env, path).tracking.kp == C.TrackingSettings().kp      # bad file -> defaults


def test_hot_reload(tmp_path):
    path = tmp_path / "vision.json"
    watcher = C.SettingsWatcher({}, path)
    assert watcher.current().tracking.kp == C.TrackingSettings().kp
    C.save_overrides({"tracking": {"kp": 0.42}}, path)
    import os
    os.utime(path, (time.time() + 5, time.time() + 5))
    assert watcher.current().tracking.kp == 0.42
