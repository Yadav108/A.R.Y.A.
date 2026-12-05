"""
VisionService: the room camera's pipeline, in worker threads so ARYA's voice loop never waits on it.

  camera thread   CameraStream keeps the newest stream2 frame
  worker thread   at `detection.fps`: persons every frame, faces every `faces_every` frames -> presence (and, in
                  later stages, tracking and gestures); the latest result is kept for "who's there?" and the demo
  callers         skills.py runs the blocking methods below with asyncio.to_thread

Models load in the worker thread after start(), so starting ARYA isn't slowed down; a missing model only switches
off what needs it (logged once, and reported by "camera status").

`connect()` is how the server plugs it in: events become speech (`announce`) or app/phone notifications
(`notify`); `shutdown()` joins every thread.
"""
from __future__ import annotations

import asyncio
import threading
import time
from dataclasses import dataclass, field
from typing import Callable

import numpy as np

from arya.vision import config as C
from arya.vision.camera import CameraStream, CameraUnavailable, Frame
from arya.vision.detectors.base import Detection, PersonDetector, assign_names
from arya.vision.detectors.faces import FaceRecognizer
from arya.vision.detectors.gestures import Debouncer, GestureRecognizer
from arya.vision.events import (CameraOffline, EventBus, GestureDetected, PersonEntered, PrivacyChanged,
                                TrackingStopped, UnknownFace, on_loop)
from arya.vision.logs import get_logger
from arya.vision.presence import FaceSighting, Greeter, PresenceMonitor
from arya.vision.ptz import MoveResult, PTZError, PTZNotSupported, SafePTZ, build_ptz
from arya.vision.tracking import NotCalibrated, Observation, TrackingController

log = get_logger("service")


class VisionError(RuntimeError):
    """A user-facing failure; `code` picks the spoken sentence in skills.py."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code, self.detail = code, detail


@dataclass(frozen=True)
class FrameResult:
    seq: int
    ts: float
    size: tuple[int, int]
    persons: list[Detection]
    faces: list[Detection] | None            # None: face recognition didn't run on this frame
    duration_s: float


@dataclass(frozen=True)
class Seen:
    """What "who's there?" answers from."""
    names: list[str]
    people: int
    unknown_faces: int
    fresh: bool


@dataclass
class VisionStatus:
    running: bool
    configured: bool
    online: bool
    privacy: bool
    ptz_backend: str
    fps: float
    present: bool
    present_names: list[str]
    enrolled: list[str]
    missing: list[str] = field(default_factory=list)
    last_error: str = ""
    tracking: str = "idle"
    calibrated: bool = False


class VisionService:
    def __init__(self, settings: C.VisionSettings, *, camera: CameraStream | None = None,
                 ptz: SafePTZ | None = None, persons: PersonDetector | None = None,
                 faces: FaceRecognizer | None = None, gestures: GestureRecognizer | None = None,
                 bus: EventBus | None = None,
                 load_models: bool = True, clock: Callable[[], float] = time.monotonic,
                 watcher: C.SettingsWatcher | None = None) -> None:
        self.settings = settings
        self.bus = bus or EventBus()
        self.camera = camera or CameraStream(settings.camera, self.bus)
        self.ptz = ptz or build_ptz(settings, on_presets_changed=lambda p: C.save_overrides({"ptz": {"presets": p}}))
        self.persons = persons
        self.faces = faces
        self.gestures = gestures
        self.debouncer = Debouncer(settings.gestures.hold_s, settings.gestures.cooldown_s)
        self._load_models = load_models
        self._clock = clock
        self._watcher = watcher
        self.presence = PresenceMonitor(settings.presence, self.bus, faces_known=bool(faces and faces.db.names()))
        self.greeter = Greeter(settings.presence.greet_cooldown_s)
        self.missing: list[str] = []
        self._result: FrameResult | None = None
        self._result_lock = threading.Lock()
        self._stop = threading.Event()
        self._worker: threading.Thread | None = None
        self._frames_done = 0
        self._fps = 0.0
        self._fps_window: list[float] = []
        self.listeners: list[Callable[[Frame, FrameResult], None]] = []    # the demo overlay, tests
        self.tracker = TrackingController(self.ptz, settings.tracking, self.bus, clock=clock)
        self.bus.subscribe(CameraOffline, lambda e: self.tracker.stop("camera offline"))
        self.bus.subscribe(GestureDetected, self._on_gesture)

    # ── lifecycle ────────────────────────────────────────────────────────────

    @property
    def running(self) -> bool:
        return self._worker is not None and self._worker.is_alive()

    def start(self) -> None:
        if self.running:
            return
        if not self.settings.configured:
            raise VisionError("not_configured")
        self._stop.clear()
        if not self.settings.privacy:
            self.camera.start()
        self._worker = threading.Thread(target=self._run, name="vision-worker", daemon=True)
        self._worker.start()
        log.info("started (%s, %.0f fps)", self.settings.camera.redacted_url(), self.settings.detection.fps)

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        self.tracker.stop("camera off")
        if self._worker is not None:
            self._worker.join(timeout)
        self._worker = None
        self.camera.stop(timeout)
        self.presence.reset()
        with self._result_lock:
            self._result = None
        log.info("stopped")

    def _ensure_models(self) -> None:
        if not self._load_models:
            return
        self._load_models = False
        d = self.settings.detection
        if self.persons is None:
            try:
                from arya.vision.detectors.persons import YoloPersonDetector
                self.persons = YoloPersonDetector(C.MODELS_DIR / "yolov8n.onnx", d.device, d.person_conf)
            except Exception as exc:
                self.missing.append("person detection")
                log.warning("person detection off: %s", exc)
        if self.faces is None:
            try:
                from arya.vision.detectors.faces import build_recognizer
                self.faces = build_recognizer(C.MODELS_DIR, C.FACES_DIR, d.device, d.face_conf, d.face_match)
                self.faces.enroll_photo_folders()
                self.presence.faces_known = bool(self.faces.db.names())
            except Exception as exc:
                self.missing.append("face recognition")
                log.warning("face recognition off: %s", exc)
        if self.gestures is None and self.settings.gestures.enabled:
            try:
                from arya.vision.detectors.gestures import MediaPipeGestures
                self.gestures = MediaPipeGestures(C.MODELS_DIR / "gesture_recognizer.task",
                                                  self.settings.gestures.min_score)
            except Exception as exc:
                self.missing.append("gestures")
                log.warning("gestures off: %s", exc)

    # ── worker ───────────────────────────────────────────────────────────────

    def _refresh_settings(self) -> None:
        if self._watcher is None:
            return
        fresh = self._watcher.current()
        if fresh is not self.settings:
            # Tunables only; secrets and the camera address need a restart.
            for name in ("tracking", "detection", "presence", "gestures", "describe"):
                setattr(self.settings, name, getattr(fresh, name))
            self.tracker.settings = self.settings.tracking

    def _run(self) -> None:
        try:
            self._ensure_models()
        except Exception:
            log.exception("model loading failed")
        last_seq, last_done, ticks = 0, 0.0, 0
        while not self._stop.is_set():
            if self.settings.privacy:
                self._stop.wait(0.25)
                continue
            frame = self.camera.wait_next(last_seq, timeout=1.0)
            if frame is None:
                continue
            last_seq = frame.seq
            interval = 1.0 / max(self.settings.detection.fps, 0.1)
            now = self._clock()
            if now - last_done < interval * 0.95:
                continue
            last_done = now
            ticks += 1
            if ticks % 50 == 0:
                self._refresh_settings()
            try:
                result = self.process(frame)
            except Exception:
                log.exception("frame processing failed")
                continue
            for listener in list(self.listeners):
                try:
                    listener(frame, result)
                except Exception:
                    log.exception("listener failed")

    def process(self, frame: Frame) -> FrameResult:
        """One frame through the detectors and the state machines. Public for tests and the demo."""
        t0 = time.perf_counter()
        img = frame.image
        persons = self.persons.detect(img) if self.persons else []
        faces: list[Detection] | None = None
        self._frames_done += 1
        if self.faces and self._frames_done % max(self.settings.detection.faces_every, 1) == 0:
            faces = self.faces.recognize(img, frame.ts)
            persons = assign_names(persons, faces)
        sightings = None if faces is None else [FaceSighting(f.name, f.similarity) for f in faces]
        self.presence.update(bool(persons), sightings, frame.ts)
        if self.tracker.active:
            self.tracker.update(Observation(persons, frame.ts, frame.size))
        g = self.settings.gestures
        every = max(self.settings.detection.gestures_every, 1)
        # Faces run on frames where frames_done % faces_every == 0; gestures on the next one, so the two expensive
        # models never share a frame (with every == 1 they do, by request).
        due = every == 1 or (faces is None and self._frames_done % every == 1)
        if self.gestures and g.enabled and due and (persons or self._result is not None and self._result.faces):
            self.debouncer.hold_s, self.debouncer.cooldown_s = g.hold_s, g.cooldown_s
            for hit in self.debouncer.update(self.gestures.recognize(img, frame.ts), frame.ts):
                log.info("gesture: %s (%.2f)", hit.gesture, hit.score)
                self.bus.publish(GestureDetected(gesture=hit.gesture, score=hit.score))
        result = FrameResult(frame.seq, frame.ts, frame.size, persons, faces, time.perf_counter() - t0)
        with self._result_lock:
            if faces is None and self._result is not None and self._result.faces is not None:
                result = FrameResult(result.seq, result.ts, result.size, persons, self._result.faces,
                                     result.duration_s)          # keep the last faces for "who's there?"
            self._result = result
        self._tick_fps(frame.ts)
        return result

    def _tick_fps(self, ts: float) -> None:
        self._fps_window = [t for t in self._fps_window if ts - t < 5.0] + [ts]
        if len(self._fps_window) > 1:
            self._fps = (len(self._fps_window) - 1) / max(self._fps_window[-1] - self._fps_window[0], 1e-6)

    # ── queries ──────────────────────────────────────────────────────────────

    def _require_view(self) -> None:
        if not self.running:
            raise VisionError("off")
        if self.settings.privacy:
            raise VisionError("privacy")
        if not self.camera.online:
            raise VisionError("offline", self.camera.last_error)

    def latest(self) -> FrameResult | None:
        with self._result_lock:
            return self._result

    def who_is_there(self) -> Seen:
        self._require_view()
        r = self.latest()
        fresh = r is not None and self._clock() - r.ts < 3.0
        if r is None or not fresh:
            return Seen([], 0, 0, False)
        faces = r.faces or []
        names = sorted({f.name for f in faces if f.name} | {p.name for p in r.persons if p.name})
        unknown = sum(1 for f in faces if not f.name)
        return Seen(names, max(len(r.persons), len(faces)), unknown, True)

    def status(self) -> VisionStatus:
        return VisionStatus(
            running=self.running, configured=self.settings.configured, online=self.camera.online,
            privacy=self.settings.privacy, ptz_backend=self.settings.ptz.backend, fps=round(self._fps, 1),
            present=self.presence.is_present(), present_names=self.presence.present_names(),
            enrolled=self.faces.db.names() if self.faces else [], missing=list(self.missing),
            last_error=self.camera.last_error, calibrated=self.settings.tracking.calibrated,
            tracking=self.tracker.state.value)

    # ── pan / tilt ───────────────────────────────────────────────────────────

    def _ptz(self, fn: Callable[[], object]) -> object:
        if self.settings.privacy:
            raise VisionError("privacy")
        try:
            return fn()
        except PTZNotSupported as exc:
            raise VisionError("no_ptz", str(exc)) from exc
        except PTZError as exc:
            raise VisionError("ptz_failed", str(exc)) from exc

    def look(self, pan: float, tilt: float) -> MoveResult:
        self.tracker.stop("manual move")                 # a spoken "look left" overrides tracking
        result = self._ptz(lambda: self.ptz.move(pan, tilt, wait=True))
        assert isinstance(result, MoveResult)
        if not result.accepted:
            raise VisionError("limit" if result.reason == "limit" else "ptz_failed", result.reason)
        return result

    def goto_preset(self, name: str) -> None:
        self.tracker.stop("manual move")
        self._ptz(lambda: self.ptz.goto_preset(name))

    def save_preset(self, name: str) -> None:
        self._ptz(lambda: self.ptz.save_preset(name))

    def presets(self) -> list[str]:
        known = set(self.settings.ptz.presets)
        try:
            known |= {p.lower() for p in self.ptz.list_presets()}
        except (PTZError, PTZNotSupported):
            pass
        return sorted(known)

    def go_home(self) -> None:
        self.tracker.stop("manual move")
        self._ptz(self.ptz.home)

    def calibrate_motor(self) -> None:
        self.tracker.stop("manual move")
        self._ptz(self.ptz.calibrate)

    # ── privacy ──────────────────────────────────────────────────────────────

    def set_privacy(self, on: bool) -> bool:
        """Privacy on: stop tracking, cover the lens, close the stream, forget who was here; off: the reverse.
        Remembered across restarts. Returns whether the camera's own lens mask followed (False over ONVIF or if the
        camera didn't answer: processing stops either way)."""
        lens = True
        if on:
            self.tracker.stop("privacy mode")
            self.settings.privacy = True                     # first: the worker stops looking at once
            self.camera.pause()
            self.presence.reset()
            with self._result_lock:
                self._result = None
        try:
            self.ptz.set_privacy(on)
        except (PTZError, PTZNotSupported) as exc:
            lens = False
            log.warning("lens privacy %s not set on the camera: %s", "on" if on else "off", exc)
        if not on:
            self.settings.privacy = False
            self.camera.resume()
            if self.running:
                self.camera.start()
        C.save_overrides({"privacy": on})
        self.bus.publish(PrivacyChanged(on=on))
        log.info("privacy %s (lens mask %s)", "on" if on else "off", "set" if lens else "not available")
        return lens

    def _on_gesture(self, event: GestureDetected) -> None:
        if event.gesture == "open_palm":
            self.tracker.stop("open palm")

    # ── tracking ─────────────────────────────────────────────────────────────

    def track(self, name: str | None = None, one_shot: bool = False) -> None:
        """Follow `name` (or the nearest person); one_shot: centre once and stop ("look at me")."""
        self._require_view()
        if self.persons is None:
            raise VisionError("no_models", "person detection")
        if self.settings.ptz.backend == "none":
            raise VisionError("no_ptz")
        try:
            self.tracker.start(name, one_shot=one_shot)
        except NotCalibrated as exc:
            raise VisionError("not_calibrated") from exc

    def stop_tracking(self, reason: str = "asked to stop") -> bool:
        was = self.tracker.active
        self.tracker.stop(reason)
        return was

    # ── faces ────────────────────────────────────────────────────────────────

    def enroll(self, name: str, frames: int | None = None, every_s: float = 0.3) -> int:
        """Capture frames from the live stream and enrol `name`. Raises EnrollError / VisionError."""
        self._require_view()
        if self.faces is None:
            raise VisionError("no_models", "face recognition")
        count = frames or self.settings.detection.enroll_frames

        def grab():
            seq = 0
            for _ in range(count):
                frame = self.camera.wait_next(seq, timeout=5.0)
                if frame is None:
                    raise VisionError("offline", self.camera.last_error)
                seq = frame.seq
                yield frame.image
                self._stop.wait(every_s)

        n = self.faces.enroll(name, grab(), need=max(3, count // 3))
        self.presence.faces_known = True
        return n

    def forget_face(self, name: str) -> bool:
        if self.faces is None:
            raise VisionError("no_models", "face recognition")
        return self.faces.db.remove(name)

    def still(self) -> np.ndarray:
        """One full-resolution frame from stream1."""
        self._require_view()
        try:
            return self.camera.grab_still()
        except CameraUnavailable as exc:
            raise VisionError("offline", str(exc)) from exc


# ── the server's side ─────────────────────────────────────────────────────────

_service: VisionService | None = None
_hooks: dict[str, Callable] = {}


def get() -> VisionService | None:
    return _service


def set_service(service: VisionService | None) -> None:
    """Tests and the demo install their own service here."""
    global _service
    _service = service


def _wire(service: VisionService) -> None:
    loop = _hooks.get("loop")
    announce, notify = _hooks.get("announce"), _hooks.get("notify")
    if loop is None:
        return
    s = service.settings.presence

    def greet(event: PersonEntered):
        if event.name and s.greet and service.greeter.should_greet(event.name, time.monotonic()) and announce:
            return announce(f"Hi {event.name}.")
        return None

    def unknown(_event: UnknownFace):
        if notify:
            notify("Someone I don't recognise is in the room.")

    def stopped(event: TrackingStopped):
        if notify and event.reason in ("camera offline", "privacy mode"):
            notify(f"Stopped tracking: {event.reason}.")

    service.bus.subscribe(PersonEntered, on_loop(loop, greet))
    service.bus.subscribe(UnknownFace, on_loop(loop, unknown))
    service.bus.subscribe(TrackingStopped, on_loop(loop, stopped))
    if _hooks.get("status"):
        service.bus.subscribe(PrivacyChanged, on_loop(loop, lambda e: _hooks["status"](
            f"ARYA_CAMERA_PRIVACY:{'on' if e.on else 'off'}")))
    for extra in _hooks.get("extra", []):
        extra(service, loop)


def create(settings: C.VisionSettings | None = None) -> VisionService:
    """Build (not start) the service from the current settings and connect it to ARYA's voice and app."""
    global _service
    watcher = C.SettingsWatcher()
    service = VisionService(settings or watcher.current(), watcher=watcher)
    _wire(service)
    _service = service
    return service


def connect(loop: asyncio.AbstractEventLoop, announce: Callable[[str], object],
            notify: Callable[[str], None]) -> None:
    """Called once at server startup. Starts the camera if ARYA_VISION=1 or it was left on ("camera on")."""
    _hooks.update(loop=loop, announce=announce, notify=notify)
    settings = C.load_settings()
    if not (settings.enabled and settings.configured):
        if settings.enabled:
            log.warning("ARYA_VISION is on but TAPO_HOST isn't set: the room camera stays off")
        return
    try:
        create(settings).start()
    except Exception:
        log.exception("could not start the room camera")


def add_hook(fn: Callable[[VisionService, asyncio.AbstractEventLoop], None]) -> None:
    """More event wiring (gestures, tracking notices) registered by the server."""
    _hooks.setdefault("extra", []).append(fn)


def set_enabled(on: bool) -> VisionService | None:
    """"camera on" / "camera off": start or stop, and remember it across restarts."""
    service = _service
    C.save_overrides({"enabled": on})
    if on:
        if service is None:
            service = create()
        service.settings.enabled = True
        service.start()
        return service
    if service is not None:
        service.stop()
        service.settings.enabled = False
    return service


def set_privacy(on: bool) -> tuple[VisionService, bool]:
    """Privacy by voice, whether or not the room camera is running (the Tapo may still stream to TP-Link's cloud,
    so covering the lens matters even with ARYA's camera off)."""
    service = _service or create()
    return service, service.set_privacy(on)


def brain_offline() -> None:
    """Plain "privacy on": also ARYA's offline mode (the server installs the real switch, which tells the app)."""
    switch = _hooks.get("brain_offline")
    if switch is not None:
        switch()
        return
    import arya.core.llm as llm
    llm.ARYA_MODE = "offline"


def set_hooks(**hooks: Callable) -> None:
    _hooks.update(hooks)


def shutdown() -> None:
    if _service is not None and _service.running:
        _service.stop()
