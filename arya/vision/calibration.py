"""
PTZ calibration: how many degrees one normalised unit of image error is, which way the motor turns, how long a
move takes and how old the frames are. tools/vision_calibrate_ptz.py runs it on the real camera with an ArUco
marker; the tests run it on the simulator.

Per axis, steps of +-5, +-10, +-20 deg (each one undone by the next). For every step:
    t_cmd          when the command was sent
    first_motion   the first frame whose marker has moved > `motion_px` from where it was
    stable         the first frame after which the marker stays within `stable_px` for `stable_frames` frames
    shift          normalised marker displacement (positive = right / up)
Then:
    deg_per_unit   least squares through the origin of shift vs command; pan right -> marker moves left
    sign           +1 if a positive command turns the view the way ARYA's convention says (right / up)
    latency        median(first_motion - t_cmd): stream latency + motor start delay (what settling must cover)
    move time      (stable - first_motion) = base + |deg| / speed, fitted by linear regression
"""
from __future__ import annotations

import statistics
from dataclasses import dataclass, field
from typing import Callable

Sample = tuple[float, "tuple[float, float] | None"]      # (frame decode time, marker centre in pixels or None)


@dataclass
class StepMeasurement:
    axis: str
    command: float
    t_cmd: float
    shift: float | None = None          # normalised, positive = right / up
    first_motion: float | None = None
    stable: float | None = None

    @property
    def latency(self) -> float | None:
        return None if self.first_motion is None else self.first_motion - self.t_cmd

    @property
    def move_time(self) -> float | None:
        if self.first_motion is None or self.stable is None:
            return None
        return self.stable - self.first_motion


@dataclass
class AxisFit:
    deg_per_unit: float
    sign: int
    r2: float
    samples: int


@dataclass
class CalibrationResult:
    x: AxisFit
    y: AxisFit | None
    latency_s: float
    move_base_s: float
    move_speed_dps: float
    steps: list[StepMeasurement] = field(default_factory=list)

    def overrides(self) -> dict:
        """What goes into vision.json."""
        tracking = {"deg_per_unit_x": round(self.x.deg_per_unit, 2), "stream_latency_s": round(self.latency_s, 2)}
        ptz = {"pan_sign": self.x.sign, "move_base_s": round(self.move_base_s, 2),
               "move_speed_dps": round(self.move_speed_dps, 1)}
        if self.y is not None:
            tracking["deg_per_unit_y"] = round(self.y.deg_per_unit, 2)
            ptz["tilt_sign"] = self.y.sign
        return {"tracking": tracking, "ptz": ptz}


def fit_axis(pairs: list[tuple[float, float]]) -> AxisFit:
    """(command deg, normalised shift) pairs -> degrees per unit and the motor's sign.

    With the conventions (positive command = view right/up when sign is +1), the marker moves the opposite way:
    shift = -command / deg_per_unit. Least squares through the origin: k = sum(c*s) / sum(c*c)."""
    pairs = [(c, s) for c, s in pairs if c]
    if len(pairs) < 2:
        raise ValueError("not enough usable steps (is the marker in view the whole time?)")
    k = sum(c * s for c, s in pairs) / sum(c * c for c, _ in pairs)
    if abs(k) < 1e-6:
        raise ValueError("the marker didn't move: is the motor working?")
    mean = statistics.fmean(s for _, s in pairs)
    ss_tot = sum((s - mean) ** 2 for _, s in pairs)
    ss_res = sum((s - k * c) ** 2 for c, s in pairs)
    r2 = 1.0 - ss_res / ss_tot if ss_tot > 0 else 1.0
    return AxisFit(deg_per_unit=1.0 / abs(k), sign=1 if k < 0 else -1, r2=r2, samples=len(pairs))


def linear_fit(xs: list[float], ys: list[float]) -> tuple[float, float]:
    """y = a + b x by least squares; returns (a, b)."""
    mx, my = statistics.fmean(xs), statistics.fmean(ys)
    sxx = sum((x - mx) ** 2 for x in xs)
    if sxx == 0:
        return my, 0.0
    b = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sxx
    return my - b * mx, b


def analyse_step(samples: list[Sample], t_cmd: float, size: tuple[int, int], axis: str, command: float,
                 motion_px: float = 3.0, stable_px: float = 1.5, stable_frames: int = 4) -> StepMeasurement:
    """Find first motion, the stable point and the shift in the frames recorded around one command."""
    m = StepMeasurement(axis, command, t_cmd)
    before = [xy for t, xy in samples if t <= t_cmd and xy is not None]
    after = [(t, xy) for t, xy in samples if t > t_cmd and xy is not None]
    if not before or not after:
        return m
    i = 0 if axis == "x" else 1
    ref = statistics.median(p[i] for p in before[-5:])
    for t, xy in after:
        if abs(xy[i] - ref) > motion_px:
            m.first_motion = t
            break
    if m.first_motion is None:
        return m
    moving = [(t, xy) for t, xy in after if t >= m.first_motion]
    for j in range(len(moving) - stable_frames):
        window = [xy[i] for _, xy in moving[j:j + stable_frames + 1]]
        if max(window) - min(window) <= stable_px:
            m.stable = moving[j][0]
            final = statistics.median(window)
            half = size[0] / 2 if axis == "x" else size[1] / 2
            delta = final - ref
            m.shift = delta / half if axis == "x" else -delta / half       # image y grows downwards
            break
    return m


def solve(steps: list[StepMeasurement]) -> CalibrationResult:
    xs = [(s.command, s.shift) for s in steps if s.axis == "x" and s.shift is not None]
    ys = [(s.command, s.shift) for s in steps if s.axis == "y" and s.shift is not None]
    fx = fit_axis(xs)                                  # type: ignore[arg-type]
    fy = fit_axis(ys) if len(ys) >= 2 else None        # type: ignore[arg-type]
    latencies = [s.latency for s in steps if s.latency is not None]
    timed = [(abs(s.command), s.move_time) for s in steps if s.move_time is not None]
    base, slope = linear_fit([d for d, _ in timed], [t for _, t in timed]) if len(timed) >= 2 else (0.4, 1 / 40)
    speed = 1.0 / slope if slope > 1e-4 else 200.0
    return CalibrationResult(fx, fy, statistics.median(latencies) if latencies else 1.0,
                             max(base, 0.0) + 0.15, speed, steps)       # +0.15 s margin on every move


STEPS = (5.0, -5.0, 10.0, -10.0, 20.0, -20.0)


def run_procedure(move: Callable[[float, float], None], record: Callable[[float], list[Sample]],
                  now: Callable[[], float], size: tuple[int, int], tilt: bool = True,
                  steps: tuple[float, ...] = STEPS, observe_s: float = 4.0,
                  progress: Callable[[StepMeasurement], None] | None = None) -> CalibrationResult:
    """`move(pan, tilt)` sends a raw relative command; `record(seconds)` returns the samples of that long a
    window (frame time, marker centre). Each command is recorded from 0.5 s before it."""
    measured: list[StepMeasurement] = []
    for axis in ("x", "y") if tilt else ("x",):
        for deg in steps:
            pre = record(0.5)
            t_cmd = now()
            move(deg, 0.0) if axis == "x" else move(0.0, deg)
            post = record(observe_s)
            m = analyse_step(pre + post, t_cmd, size, axis, deg)
            measured.append(m)
            if progress:
                progress(m)
    return solve(measured)


def detect_aruco(image, dictionary: str = "DICT_4X4_50") -> tuple[float, float] | None:
    """Centre of the first ArUco marker in a BGR frame, or None."""
    import cv2
    aruco = cv2.aruco
    detector = _detectors.get(dictionary)
    if detector is None:
        detector = aruco.ArucoDetector(aruco.getPredefinedDictionary(getattr(aruco, dictionary)),
                                       aruco.DetectorParameters())
        _detectors[dictionary] = detector
    corners, ids, _ = detector.detectMarkers(cv2.cvtColor(image, cv2.COLOR_BGR2GRAY))
    if ids is None or len(corners) == 0:
        return None
    c = corners[0].reshape(-1, 2)
    return float(c[:, 0].mean()), float(c[:, 1].mean())


_detectors: dict = {}
