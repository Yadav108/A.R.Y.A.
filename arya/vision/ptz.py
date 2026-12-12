"""
Pan/tilt for the Tapo C201: pytapo first, ONVIF (port 2020) as the fallback, and SafePTZ around either one.

The physics the rest of the package designs around:
  - pytapo's moveMotor(x, y) is a *relative step in degrees*, not a velocity. The call returns at once while the
    motor is still turning, and a command sent mid-move may simply be ignored.
  - So SafePTZ allows one command in flight (busy until the estimated move time has passed), at most
    `max_rate_hz` commands per second, and never a step that would leave the soft limits of the integrated
    position (0, 0 = home). The integrated position drifts; "go home" / "calibrate camera" resync it.

Directions everywhere in ARYA: positive pan = the view turns right, positive tilt = the view turns up. Each
backend's own sign is `pan_sign` / `tilt_sign` (tools/vision_calibrate_ptz.py measures it).
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Protocol

from arya.vision.config import PTZSettings
from arya.vision.logs import get_logger

log = get_logger("ptz")


class PTZError(RuntimeError):
    pass


class PTZNotSupported(PTZError):
    pass


class PTZController(Protocol):
    """A pan/tilt backend. All calls block until the camera has accepted the command (not until it has moved)."""

    def move(self, pan_deg: float, tilt_deg: float) -> None: ...
    def list_presets(self) -> dict[str, str]: ...          # name -> backend id
    def save_preset(self, name: str) -> None: ...
    def goto_preset(self, name: str) -> None: ...
    def home(self) -> None: ...                             # back to the reference position (0, 0)
    def calibrate(self) -> None: ...                        # full motor recalibration (resyncs the position)
    def set_privacy(self, on: bool) -> None: ...
    def get_privacy(self) -> bool: ...


# ── Tapo (pytapo) ─────────────────────────────────────────────────────────────

class TapoPTZ:
    """pytapo. The client is created on first use, so a missing camera doesn't slow ARYA's start."""

    def __init__(self, host: str, user: str, password: str, cloud_password: str = "",
                 pan_sign: int = 1, tilt_sign: int = 1, client_factory: Callable[..., Any] | None = None) -> None:
        self._args = (host, user, password, cloud_password)
        self.pan_sign, self.tilt_sign = pan_sign, tilt_sign
        self._factory = client_factory
        self._client: Any = None
        self._lock = threading.Lock()

    def _tapo(self) -> Any:
        with self._lock:
            if self._client is None:
                host, user, password, cloud = self._args
                factory = self._factory
                if factory is None:
                    from pytapo import Tapo
                    factory = Tapo
                try:
                    self._client = factory(host, user, password, cloud) if cloud else factory(host, user, password)
                except Exception as exc:
                    raise PTZError(f"Tapo login failed: {type(exc).__name__}: {exc}") from exc
            return self._client

    def _call(self, fn: Callable[[Any], Any]) -> Any:
        try:
            return fn(self._tapo())
        except PTZError:
            raise
        except Exception as exc:
            self._client = None                 # session expired / camera rebooted: log in again next time
            raise PTZError(f"{type(exc).__name__}: {exc}") from exc

    def move(self, pan_deg: float, tilt_deg: float) -> None:
        x, y = round(self.pan_sign * pan_deg), round(self.tilt_sign * tilt_deg)
        if x or y:
            self._call(lambda t: t.moveMotor(x, y))

    def list_presets(self) -> dict[str, str]:
        raw = self._call(lambda t: t.getPresets()) or {}
        return {str(name): str(pid) for pid, name in raw.items()}

    def save_preset(self, name: str) -> None:
        self._call(lambda t: t.savePreset(name))

    def goto_preset(self, name: str) -> None:
        presets = self.list_presets()
        match = next((pid for n, pid in presets.items() if n.lower() == name.lower()), None)
        if match is None:
            raise PTZError(f"no preset called {name!r}")
        self._call(lambda t: t.setPreset(match))

    def home(self) -> None:
        if any(n.lower() == "home" for n in self.list_presets()):
            self.goto_preset("home")
        else:
            self.calibrate()

    def calibrate(self) -> None:
        self._call(lambda t: t.calibrateMotor())

    def set_privacy(self, on: bool) -> None:
        self._call(lambda t: t.setPrivacyMode(on))

    def get_privacy(self) -> bool:
        data = self._call(lambda t: t.getPrivacyMode()) or {}
        return str(data.get("enabled", "off")).lower() == "on"


# ── ONVIF (fallback) ──────────────────────────────────────────────────────────

class OnvifPTZ:
    """ONVIF on port 2020 with the Camera Account. No lens privacy over ONVIF: set_privacy raises."""

    def __init__(self, host: str, port: int, user: str, password: str, deg_per_unit_pan: float,
                 deg_per_unit_tilt: float, pan_sign: int = 1, tilt_sign: int = 1,
                 camera_factory: Callable[..., Any] | None = None) -> None:
        self._args = (host, port, user, password)
        self.k_pan, self.k_tilt = deg_per_unit_pan, deg_per_unit_tilt
        self.pan_sign, self.tilt_sign = pan_sign, tilt_sign
        self._factory = camera_factory
        self._ptz: Any = None
        self._token: str = ""

    def _service(self) -> tuple[Any, str]:
        if self._ptz is None:
            factory = self._factory
            if factory is None:
                from onvif import ONVIFCamera
                factory = ONVIFCamera
            try:
                cam = factory(*self._args)
                self._token = cam.create_media_service().GetProfiles()[0].token
                self._ptz = cam.create_ptz_service()
            except Exception as exc:
                raise PTZError(f"ONVIF connect failed: {type(exc).__name__}: {exc}") from exc
        return self._ptz, self._token

    def _call(self, name: str, **request: Any) -> Any:
        ptz, token = self._service()
        try:
            return getattr(ptz, name)({"ProfileToken": token, **request})
        except Exception as exc:
            self._ptz = None
            raise PTZError(f"ONVIF {name}: {type(exc).__name__}: {exc}") from exc

    def move(self, pan_deg: float, tilt_deg: float) -> None:
        x = max(-1.0, min(1.0, self.pan_sign * pan_deg / self.k_pan))
        y = max(-1.0, min(1.0, self.tilt_sign * tilt_deg / self.k_tilt))
        self._call("RelativeMove", Translation={"PanTilt": {"x": x, "y": y}})

    def list_presets(self) -> dict[str, str]:
        return {str(p.Name): str(p.token) for p in (self._call("GetPresets") or []) if getattr(p, "Name", None)}

    def save_preset(self, name: str) -> None:
        self._call("SetPreset", PresetName=name)

    def goto_preset(self, name: str) -> None:
        match = next((tok for n, tok in self.list_presets().items() if n.lower() == name.lower()), None)
        if match is None:
            raise PTZError(f"no preset called {name!r}")
        self._call("GotoPreset", PresetToken=match)

    def home(self) -> None:
        try:
            self._call("GotoHomePosition")
        except PTZError:
            self.goto_preset("home")

    def calibrate(self) -> None:
        self._call("GotoHomePosition")

    def set_privacy(self, on: bool) -> None:
        raise PTZNotSupported("lens privacy mode needs pytapo (VISION_PTZ=tapo)")

    def get_privacy(self) -> bool:
        return False


class NullPTZ:
    """VISION_PTZ=none: a fixed camera. Every motion command raises PTZNotSupported."""

    def move(self, pan_deg: float, tilt_deg: float) -> None:
        raise PTZNotSupported("this camera has no pan/tilt configured")

    def list_presets(self) -> dict[str, str]:
        return {}

    def save_preset(self, name: str) -> None:
        raise PTZNotSupported("no pan/tilt")

    def goto_preset(self, name: str) -> None:
        raise PTZNotSupported("no pan/tilt")

    def home(self) -> None:
        raise PTZNotSupported("no pan/tilt")

    def calibrate(self) -> None:
        raise PTZNotSupported("no pan/tilt")

    def set_privacy(self, on: bool) -> None:
        raise PTZNotSupported("no camera control")

    def get_privacy(self) -> bool:
        return False


# ── SafePTZ ───────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class MoveResult:
    accepted: bool
    pan: float = 0.0              # what was actually sent (after soft-limit clipping)
    tilt: float = 0.0
    reason: str = ""              # "", "busy", "rate", "limit", "error: …"
    clipped: bool = False
    duration_s: float = 0.0


class SafePTZ:
    """The only way ARYA moves the camera: one command in flight, rate limit, soft limits, position estimate."""

    def __init__(self, inner: PTZController, settings: PTZSettings, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep,
                 on_presets_changed: Callable[[dict[str, list[float]]], None] | None = None) -> None:
        self.inner = inner
        self.settings = settings
        self._clock, self._sleep = clock, sleep
        self._on_presets_changed = on_presets_changed
        self._lock = threading.Lock()
        self.pan, self.tilt = 0.0, 0.0
        self.position_known = False            # unknown until "go home" / calibration
        self._busy_until = 0.0
        self._last_cmd = -1e9
        self.commands_sent = 0

    @property
    def min_interval_s(self) -> float:
        return 1.0 / self.settings.max_rate_hz if self.settings.max_rate_hz > 0 else 0.0

    def busy(self) -> bool:
        return self._clock() < self._busy_until

    def move_duration(self, pan: float, tilt: float) -> float:
        return self.settings.move_base_s + max(abs(pan), abs(tilt)) / max(self.settings.move_speed_dps, 1e-6)

    def _clip(self, pan: float, tilt: float) -> tuple[float, float, bool]:
        s = self.settings
        new_pan = min(max(self.pan + pan, s.pan_min), s.pan_max)
        new_tilt = min(max(self.tilt + tilt, s.tilt_min), s.tilt_max)
        p, t = new_pan - self.pan, new_tilt - self.tilt
        return p, t, (abs(p - pan) > 1e-9 or abs(t - tilt) > 1e-9)

    def _ready_in(self) -> float:
        now = self._clock()
        return max(self._busy_until - now, self._last_cmd + self.min_interval_s - now, 0.0)

    def _wait_ready(self, wait: bool) -> str:
        delay = self._ready_in()
        if delay <= 0:
            return ""
        if not wait:
            return "busy" if self.busy() else "rate"
        self._sleep(delay)
        return ""

    def move(self, pan: float, tilt: float, wait: bool = False) -> MoveResult:
        """A relative step. With wait=False (tracking) a busy/rate-limited camera rejects instead of queueing."""
        if not self._lock.acquire(blocking=wait):
            return MoveResult(False, reason="busy")
        try:
            why = self._wait_ready(wait)
            if why:
                return MoveResult(False, reason=why)
            p, t, clipped = self._clip(pan, tilt)
            if abs(p) < 0.5 and abs(t) < 0.5:
                return MoveResult(False, reason="limit" if (pan or tilt) else "zero", clipped=clipped)
            try:
                self.inner.move(p, t)
            except PTZError as exc:
                log.warning("move (%.1f, %.1f) failed: %s", p, t, exc)
                return MoveResult(False, reason=f"error: {exc}")
            now = self._clock()
            duration = self.move_duration(p, t)
            self.pan, self.tilt = self.pan + p, self.tilt + t
            self._last_cmd, self._busy_until = now, now + duration
            self.commands_sent += 1
            return MoveResult(True, p, t, clipped=clipped, duration_s=duration)
        finally:
            self._lock.release()

    def _exclusive(self, fn: Callable[[], None], duration: float) -> None:
        with self._lock:
            self._wait_ready(True)
            fn()
            now = self._clock()
            self._last_cmd, self._busy_until = now, now + duration

    def goto_preset(self, name: str) -> None:
        target = self.settings.presets.get(name.lower())
        distance = (max(abs(target[0] - self.pan), abs(target[1] - self.tilt)) if target and self.position_known
                    else 180.0)
        self._exclusive(lambda: self.inner.goto_preset(name), self.move_duration(distance, 0))
        if target:
            self.pan, self.tilt = target
        else:
            self.position_known = False

    def save_preset(self, name: str) -> None:
        with self._lock:
            self.inner.save_preset(name)
            if self.position_known:
                self.settings.presets[name.lower()] = [round(self.pan, 1), round(self.tilt, 1)]
                if self._on_presets_changed:
                    self._on_presets_changed(dict(self.settings.presets))

    def list_presets(self) -> list[str]:
        return sorted(self.inner.list_presets())

    def home(self) -> None:
        """Back to the reference position; resets the integrated position to (0, 0)."""
        self._exclusive(self.inner.home, self.settings.home_s)
        self.pan, self.tilt = 0.0, 0.0
        self.position_known = True

    def calibrate(self) -> None:
        """Full motor recalibration (a sweep end to end); the position is (0, 0) afterwards."""
        self._exclusive(self.inner.calibrate, self.settings.home_s)
        self.pan, self.tilt = 0.0, 0.0
        self.position_known = True

    def set_privacy(self, on: bool) -> None:
        with self._lock:
            self.inner.set_privacy(on)

    def get_privacy(self) -> bool:
        return self.inner.get_privacy()


def build_ptz(settings: "VisionSettingsLike", on_presets_changed=None) -> SafePTZ:
    """The configured backend wrapped in SafePTZ."""
    p, c = settings.ptz, settings.camera
    inner: PTZController
    if p.backend == "tapo":
        inner = TapoPTZ(c.host, c.user, c.password.get_secret_value(), p.cloud_password.get_secret_value(),
                        p.pan_sign, p.tilt_sign)
    elif p.backend == "onvif":
        inner = OnvifPTZ(c.host, p.onvif_port, c.user, c.password.get_secret_value(), p.onvif_deg_per_unit_pan,
                         p.onvif_deg_per_unit_tilt, p.pan_sign, p.tilt_sign)
    else:
        inner = NullPTZ()
    return SafePTZ(inner, p, on_presets_changed=on_presets_changed)


class VisionSettingsLike(Protocol):
    ptz: PTZSettings
    camera: Any
