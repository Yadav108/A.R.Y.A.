"""Shared fakes for the vision tests: a manual clock and a pan/tilt backend that records every call."""
from __future__ import annotations

from arya.vision.ptz import PTZError


class FakeClock:
    def __init__(self, t: float = 1000.0) -> None:
        self.t = t
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.t

    def advance(self, dt: float) -> None:
        self.t += dt

    def sleep(self, dt: float) -> None:
        self.sleeps.append(dt)
        self.t += dt


class FakePTZ:
    """PTZController that records calls; `fail` makes the next call raise PTZError."""

    def __init__(self) -> None:
        self.moves: list[tuple[float, float]] = []
        self.presets: dict[str, str] = {}
        self.privacy = False
        self.homed = 0
        self.calibrated = 0
        self.gotos: list[str] = []
        self.fail = False

    def _check(self) -> None:
        if self.fail:
            self.fail = False
            raise PTZError("camera did not answer")

    def move(self, pan_deg: float, tilt_deg: float) -> None:
        self._check()
        self.moves.append((pan_deg, tilt_deg))

    def list_presets(self) -> dict[str, str]:
        return dict(self.presets)

    def save_preset(self, name: str) -> None:
        self._check()
        self.presets[name] = str(len(self.presets) + 1)

    def goto_preset(self, name: str) -> None:
        self._check()
        if name not in self.presets:
            raise PTZError(f"no preset called {name!r}")
        self.gotos.append(name)

    def home(self) -> None:
        self._check()
        self.homed += 1

    def calibrate(self) -> None:
        self._check()
        self.calibrated += 1

    def set_privacy(self, on: bool) -> None:
        self._check()
        self.privacy = on

    def get_privacy(self) -> bool:
        return self.privacy


class FakeCamera:
    """The CameraStream API without threads: tests push frames with `feed()`."""

    def __init__(self, size: tuple[int, int] = (640, 360)) -> None:
        import numpy as np
        self.size = size
        self.frames: list = []
        self.seq = 0
        self.online = True
        self.paused = False
        self.started = 0
        self.last_error = ""
        self.still_image = np.zeros((1080, 1920, 3), np.uint8)
        self._np = np

    def feed(self, ts: float, image=None):
        from arya.vision.camera import Frame
        self.seq += 1
        img = image if image is not None else self._np.zeros((self.size[1], self.size[0], 3), self._np.uint8)
        frame = Frame(img, ts, self.seq)
        self.frames.append(frame)
        return frame

    def start(self) -> None:
        self.started += 1

    def stop(self, timeout: float = 5.0) -> None:
        pass

    def pause(self) -> None:
        self.paused = True
        self.online = False

    def resume(self) -> None:
        self.paused = False
        self.online = True

    def latest(self):
        return self.frames[-1] if self.frames else None

    def wait_next(self, after_seq: int, timeout: float):
        import time
        nxt = next((f for f in self.frames if f.seq > after_seq), None)
        if nxt is None:
            time.sleep(min(timeout, 0.01))
        return nxt

    def grab_still(self):
        from arya.vision.camera import CameraUnavailable
        if self.paused or not self.online:
            raise CameraUnavailable("offline")
        return self.still_image


class ScriptedPersons:
    """PersonDetector returning whatever `boxes` currently holds."""

    def __init__(self, boxes=None) -> None:
        self.boxes = boxes or []

    def detect(self, image):
        from arya.vision.detectors.base import Detection
        return [Detection(tuple(map(float, b)), 0.9) for b in self.boxes]
