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

    def set_privacy(self, on: bool) -> None:
        self._check()
        self.privacy = on

    def get_privacy(self) -> bool:
        return self.privacy
