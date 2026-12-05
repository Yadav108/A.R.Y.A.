"""
SimulatedPTZPlant: a pan/tilt camera and a person moving around it, for tuning tracking without hardware.

It models what makes the real Tapo hard to control:
  - a relative move starts after `motor_delay_s` and takes |deg| / `motor_speed_dps`
  - a command sent while the motor is still moving is ignored (like the real camera, sometimes)
  - the frame you get at time t shows the scene at t - `latency_s` (RTSP buffering + decoding)
  - the bounding box jitters by `noise_px`, and `dropout` of frames have no detection at all
  - optional distractor people elsewhere in the room

The camera is a linear pinhole approximation: a point `fov_h_deg / 2` off-centre lands on the frame edge, so the
true degrees per normalised unit are fov / 2 (the calibration script measures exactly this on the real camera).

It implements PTZController, so SafePTZ and the tracking controller drive it exactly like the real camera:
    clock = SimClock(); plant = SimulatedPTZPlant(SimConfig(), target=moving_target(...), clock=clock)
    ptz = SafePTZ(plant, settings.ptz, clock=clock, sleep=clock.sleep)
"""
from __future__ import annotations

import math
import random
from dataclasses import dataclass, field
from typing import Callable

from arya.vision.detectors.base import Detection


class SimClock:
    def __init__(self, t: float = 0.0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t

    def advance(self, dt: float) -> None:
        self.t += dt

    def sleep(self, dt: float) -> None:
        self.t += max(dt, 0.0)


@dataclass
class SimConfig:
    width: int = 640
    height: int = 360
    fov_h_deg: float = 100.0
    fov_v_deg: float = 56.0
    motor_delay_s: float = 0.15
    motor_speed_dps: float = 60.0
    latency_s: float = 1.0
    noise_px: float = 4.0
    dropout: float = 0.05
    person_w_deg: float = 14.0
    person_h_deg: float = 40.0
    aim_fraction: float = 0.33          # the target point sits this far down from the top of its box
    ignore_while_moving: bool = True
    pan_limits: tuple[float, float] = (-175.0, 175.0)     # the hardware stops (soft limits live in SafePTZ)
    tilt_limits: tuple[float, float] = (-30.0, 80.0)
    seed: int = 0

    @property
    def deg_per_unit_x(self) -> float:
        return self.fov_h_deg / 2

    @property
    def deg_per_unit_y(self) -> float:
        return self.fov_v_deg / 2


Target = Callable[[float], "tuple[float, float] | None"]     # t -> (azimuth, elevation) in degrees, or None (gone)


def static_target(az: float, el: float = 0.0) -> Target:
    return lambda t: (az, el)


def moving_target(az0: float, speed_dps: float, el: float = 0.0, t0: float = 0.0) -> Target:
    return lambda t: (az0 + speed_dps * max(t - t0, 0.0), el)


def leaving_target(az: float, el: float, gone_from: float, back_at: float | None = None,
                   back_az: float | None = None) -> Target:
    def f(t: float):
        if t < gone_from:
            return az, el
        if back_at is not None and t >= back_at:
            return (back_az if back_az is not None else az), el
        return None
    return f


@dataclass
class _Segment:
    start: float
    end: float
    p0: tuple[float, float]
    p1: tuple[float, float]


@dataclass
class SimulatedPTZPlant:
    cfg: SimConfig
    target: Target
    clock: Callable[[], float]
    distractors: list[Target] = field(default_factory=list)
    name: str | None = None                       # the target's recognised name, if any

    def __post_init__(self) -> None:
        self._segments: list[_Segment] = []
        self._origin = (0.0, 0.0)
        self.rng = random.Random(self.cfg.seed)
        self.commands: list[tuple[float, float, float]] = []      # (t, pan, tilt) accepted by the motor
        self.ignored: list[tuple[float, float, float]] = []
        self.privacy = False
        self.presets: dict[str, tuple[float, float]] = {}

    # ── camera kinematics ────────────────────────────────────────────────────

    def position(self, t: float | None = None) -> tuple[float, float]:
        t = self.clock() if t is None else t
        pos = self._origin
        for seg in self._segments:
            if t < seg.start:
                break
            if t >= seg.end:
                pos = seg.p1
                continue
            a = (t - seg.start) / max(seg.end - seg.start, 1e-9)
            return seg.p0[0] + a * (seg.p1[0] - seg.p0[0]), seg.p0[1] + a * (seg.p1[1] - seg.p0[1])
        return pos

    def moving(self, t: float | None = None) -> bool:
        t = self.clock() if t is None else t
        return bool(self._segments) and t < self._segments[-1].end

    def _go(self, goal: tuple[float, float], delay: float | None = None) -> None:
        now = self.clock()
        start = now + (self.cfg.motor_delay_s if delay is None else delay)
        p0 = self.position(start)
        lo, hi = self.cfg.pan_limits
        tlo, thi = self.cfg.tilt_limits
        p1 = (min(max(goal[0], lo), hi), min(max(goal[1], tlo), thi))
        duration = max(abs(p1[0] - p0[0]), abs(p1[1] - p0[1])) / self.cfg.motor_speed_dps
        self._segments.append(_Segment(start, start + duration, p0, p1))

    # ── PTZController ────────────────────────────────────────────────────────

    def move(self, pan_deg: float, tilt_deg: float) -> None:
        now = self.clock()
        if self.cfg.ignore_while_moving and self.moving(now):
            self.ignored.append((now, pan_deg, tilt_deg))
            return
        base = self.position(now)
        self.commands.append((now, pan_deg, tilt_deg))
        self._go((base[0] + pan_deg, base[1] + tilt_deg))

    def list_presets(self) -> dict[str, str]:
        return {n: n for n in self.presets}

    def save_preset(self, name: str) -> None:
        self.presets[name] = self.position()

    def goto_preset(self, name: str) -> None:
        self._go(self.presets[name])

    def home(self) -> None:
        self._go((0.0, 0.0))

    def calibrate(self) -> None:
        self._go((0.0, 0.0))

    def set_privacy(self, on: bool) -> None:
        self.privacy = on

    def get_privacy(self) -> bool:
        return self.privacy

    # ── the camera's view ────────────────────────────────────────────────────

    def project(self, az: float, el: float, cam: tuple[float, float]) -> tuple[float, float] | None:
        """World angles -> pixel position of the target point, or None if outside the frame."""
        rel_az = (az - cam[0] + 180.0) % 360.0 - 180.0
        rel_el = el - cam[1]
        ux, uy = rel_az / self.cfg.deg_per_unit_x, rel_el / self.cfg.deg_per_unit_y
        if abs(ux) > 1.0 or abs(uy) > 1.0:
            return None
        w, h = self.cfg.width, self.cfg.height
        return w / 2 * (1 + ux), h / 2 * (1 - uy)

    def _box(self, px: float, py: float) -> tuple[float, float, float, float]:
        c = self.cfg
        bw = c.person_w_deg / c.fov_h_deg * c.width
        bh = c.person_h_deg / c.fov_v_deg * c.height
        top = py - c.aim_fraction * bh
        return (max(px - bw / 2, 0.0), max(top, 0.0), min(px + bw / 2, c.width), min(top + bh, c.height))

    def detections(self, t: float | None = None) -> list[Detection]:
        """What the detector reports on the frame decoded at time t (showing the scene at t - latency)."""
        t = self.clock() if t is None else t
        if self.privacy:
            return []
        scene_t = t - self.cfg.latency_s
        cam = self.position(scene_t)
        out = []
        for i, target in enumerate([self.target, *self.distractors]):
            where = target(scene_t)
            if where is None:
                continue
            pix = self.project(where[0], where[1], cam)
            if pix is None or self.rng.random() < self.cfg.dropout:
                continue
            px = pix[0] + self.rng.gauss(0.0, self.cfg.noise_px)
            py = pix[1] + self.rng.gauss(0.0, self.cfg.noise_px)
            name = self.name if i == 0 else None
            out.append(Detection(self._box(px, py), 0.9, "person", name=name, similarity=0.8 if name else 0.0))
        return out

    def true_error(self, t: float | None = None) -> tuple[float, float] | None:
        """Ground truth: the target's offset from the optical axis right now, in degrees (None if gone)."""
        t = self.clock() if t is None else t
        where = self.target(t)
        if where is None:
            return None
        cam = self.position(t)
        return (where[0] - cam[0] + 180.0) % 360.0 - 180.0, where[1] - cam[1]


def angle_wrap(deg: float) -> float:
    return (deg + 180.0) % 360.0 - 180.0


def rms(values: list[float]) -> float:
    return math.sqrt(sum(v * v for v in values) / len(values)) if values else 0.0


@dataclass
class TraceRow:
    t: float
    state: str
    err_pan: float | None          # ground truth offset of the target from the optical axis, degrees
    err_tilt: float | None
    cam_pan: float
    cam_tilt: float


def run_tracking(plant: SimulatedPTZPlant, tracker, clock: SimClock, seconds: float, fps: float = 10.0,
                 dt: float = 0.01, on_frame: Callable[[float], None] | None = None) -> list[TraceRow]:
    """Drive a TrackingController with simulated frames at `fps` for `seconds`; returns a ground-truth trace."""
    from arya.vision.tracking import Observation

    trace: list[TraceRow] = []
    next_frame = clock.t
    end = clock.t + seconds
    size = (plant.cfg.width, plant.cfg.height)
    while clock.t < end:
        if clock.t >= next_frame - 1e-9:
            if on_frame:
                on_frame(clock.t)
            tracker.update(Observation(plant.detections(clock.t), clock.t, size))
            err = plant.true_error(clock.t)
            cam = plant.position(clock.t)
            trace.append(TraceRow(clock.t, tracker.state.value, err[0] if err else None, err[1] if err else None,
                                  cam[0], cam[1]))
            next_frame += 1.0 / fps
        clock.advance(dt)
    return trace
