"""
Person tracking: keep the target centred with a move -> settle -> measure loop.

Why not a continuous control loop: pytapo's moveMotor is a relative step that takes time, commands sent mid-move
can be ignored, and the frame being looked at is 0.5-1.5 s old. A PID running on every frame would keep adding
corrections for an error the camera has already removed, overshoot and oscillate. So:

    LOCKED    collect `samples_per_cycle` fresh detections -> filtered target point -> PID -> one step
    SETTLING  wait `settle_s` (at least move time + measured latency); frames captured before that are dropped
    -> LOCKED again, with the filter reset (old pixel positions mean nothing after the camera turned)

    IDLE --start--> SEARCHING --target--> LOCKED <--> SETTLING
                                            |  no target for lost_timeout_s
                                            v
                                          LOST --target--> LOCKED (TargetReacquired)
                                            |  search_timeout_s: hold / go home / slow sweep
    any state --stop / privacy / camera offline--> IDLE (TrackingStopped)

Error: aim point = box centre horizontally, `aim_fraction` down from the top (the face). Normalised
e = (aim - centre) / (size / 2), positive = right / up, converted to degrees with the calibrated deg_per_unit_x/y.
Target choice: the named person ("track me" = the owner) if recognised, else the box that overlaps the last one
(IoU, after shifting it by the move just made), else the largest person.
"""
from __future__ import annotations

import csv
import enum
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable

from arya.vision.config import LOG_DIR, TrackingSettings
from arya.vision.detectors.base import Box, Detection, iou
from arya.vision.events import (EventBus, TargetLost, TargetReacquired, TrackingStarted, TrackingStopped)
from arya.vision.logs import get_logger
from arya.vision.pid import PID
from arya.vision.ptz import SafePTZ

log = get_logger("tracking")


ASSUMED_LATENCY_S = 1.0     # until calibration has measured it: under-settling is what makes tracking oscillate


class TrackState(enum.Enum):
    IDLE = "idle"
    SEARCHING = "searching"
    LOCKED = "locked"
    SETTLING = "settling"
    LOST = "lost"


class NotCalibrated(RuntimeError):
    pass


@dataclass(frozen=True)
class Observation:
    detections: list[Detection]       # person boxes, named where a face was recognised
    frame_ts: float                   # when the frame was decoded (monotonic clock)
    size: tuple[int, int]             # width, height


@dataclass
class CycleRecord:
    t: float
    state: str
    err_x: float = 0.0
    err_y: float = 0.0
    filt_x: float = 0.0
    filt_y: float = 0.0
    p_x: float = 0.0
    i_x: float = 0.0
    d_x: float = 0.0
    p_y: float = 0.0
    i_y: float = 0.0
    d_y: float = 0.0
    cmd_pan: float = 0.0
    cmd_tilt: float = 0.0
    accepted: bool = False
    note: str = ""


@dataclass
class TrackerView:
    """What the demo overlay draws."""
    state: TrackState
    target: Detection | None = None
    target_name: str | None = None
    raw_point: tuple[float, float] | None = None        # normalised
    filtered_point: tuple[float, float] | None = None   # normalised
    deadzone: float = 0.0
    last: CycleRecord | None = None


class PointFilter:
    """EMA on the normalised target point; a jump bigger than `outlier_jump` is ignored unless the next sample
    confirms it (then the filter restarts there: the person really moved, or it's a new box)."""

    def __init__(self, alpha: float, outlier_jump: float) -> None:
        self.alpha, self.outlier_jump = alpha, outlier_jump
        self.value: tuple[float, float] | None = None
        self._pending: tuple[float, float] | None = None
        self.rejected = 0

    def reset(self) -> None:
        self.value, self._pending = None, None

    def update(self, x: float, y: float) -> tuple[float, float]:
        if self.value is None:
            self.value = (x, y)
            return self.value
        vx, vy = self.value
        if max(abs(x - vx), abs(y - vy)) > self.outlier_jump:
            p = self._pending
            if p is not None and max(abs(x - p[0]), abs(y - p[1])) <= self.outlier_jump:
                self.value, self._pending = (x, y), None
            else:
                self._pending = (x, y)
                self.rejected += 1
            return self.value
        self._pending = None
        a = self.alpha
        self.value = (vx + a * (x - vx), vy + a * (y - vy))
        return self.value


class TargetSelector:
    def __init__(self, iou_match: float) -> None:
        self.iou_match = iou_match
        self.box: Box | None = None
        self.locked_name: str | None = None

    def reset(self) -> None:
        self.box, self.locked_name = None, None

    def shift(self, dx: float, dy: float) -> None:
        """The camera moved: where the last box should now appear."""
        if self.box is not None:
            x1, y1, x2, y2 = self.box
            self.box = (x1 + dx, y1 + dy, x2 + dx, y2 + dy)

    def pick(self, detections: list[Detection], want: str | None) -> Detection | None:
        if not detections:
            return None
        chosen: Detection | None = None
        if want:
            named = [d for d in detections if d.name and d.name.lower() == want.lower()]
            if named:
                chosen = max(named, key=lambda d: (iou(d.box, self.box) if self.box else 0.0, d.area))
        if chosen is None and self.box is not None:
            best = max(detections, key=lambda d: iou(d.box, self.box))      # type: ignore[arg-type]
            if iou(best.box, self.box) >= self.iou_match:
                chosen = best
        if chosen is None:
            chosen = max(detections, key=lambda d: d.area)
        self.box = chosen.box
        if chosen.name:
            self.locked_name = chosen.name
        return chosen


class TrackingLog:
    """Per-cycle CSV for tools/vision_plot_tracking.py."""

    FIELDS = list(CycleRecord.__dataclass_fields__)

    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self._file = path.open("w", newline="", encoding="utf-8")
        self._writer = csv.DictWriter(self._file, fieldnames=self.FIELDS)
        self._writer.writeheader()

    def write(self, record: CycleRecord) -> None:
        row = asdict(record)
        self._writer.writerow({k: (round(v, 4) if isinstance(v, float) else v) for k, v in row.items()})
        self._file.flush()

    def close(self) -> None:
        self._file.close()


def default_log_path() -> Path:
    return LOG_DIR / f"tracking-{time.strftime('%Y%m%d-%H%M%S')}.csv"


@dataclass
class _Run:
    want: str | None
    one_shot: bool
    started: float
    state_since: float
    last_seen: float
    settle_until: float = 0.0
    samples: int = 0
    last_decision: float | None = None
    acquired_once: bool = False
    search_done: bool = False
    sweep_dir: int = 1
    sweeps: int = 0
    next_sweep: float = 0.0
    records: list[CycleRecord] = field(default_factory=list)


class TrackingController:
    MAX_SWEEPS = 12

    def __init__(self, ptz: SafePTZ, settings: TrackingSettings, bus: EventBus | None = None,
                 clock: Callable[[], float] = time.monotonic, log_path: Callable[[], Path | None] | None = None,
                 keep_records: bool = False) -> None:
        self.ptz = ptz
        self.settings = settings
        self.bus = bus or EventBus()
        self.clock = clock
        self._log_path = log_path if log_path is not None else default_log_path
        self.keep_records = keep_records
        self.state = TrackState.IDLE
        self.filter = PointFilter(settings.ema_alpha, settings.outlier_jump)
        self.selector = TargetSelector(settings.iou_match)
        self.pid_x = PID(0, 0, 0)
        self.pid_y = PID(0, 0, 0)
        self._run: _Run | None = None
        self._log: TrackingLog | None = None
        self._lock = threading.RLock()
        self.view = TrackerView(TrackState.IDLE)
        self.on_done: Callable[[str], None] | None = None     # one-shot "look at me" finished: reason

    # ── control ──────────────────────────────────────────────────────────────

    @property
    def active(self) -> bool:
        return self.state is not TrackState.IDLE

    @property
    def records(self) -> list[CycleRecord]:
        return self._run.records if self._run else []

    def start(self, target_name: str | None = None, one_shot: bool = False) -> None:
        s = self.settings
        if not s.calibrated:
            raise NotCalibrated("deg_per_unit_x/y not set: run tools/vision_calibrate_ptz.py")
        with self._lock:
            if self.active:
                self._stop_locked("restarted", publish=False)
            now = self.clock()
            self._run = _Run(want=target_name, one_shot=one_shot, started=now, state_since=now, last_seen=now)
            self.filter = PointFilter(s.ema_alpha, s.outlier_jump)
            self.selector = TargetSelector(s.iou_match)
            self._sync_gains(reset=True)
            self._set_state(TrackState.SEARCHING, now)
            if s.log_csv:
                path = self._log_path()
                if path is not None:
                    try:
                        self._log = TrackingLog(path)
                    except OSError as exc:
                        log.warning("no tracking log (%s)", exc)
            log.info("tracking %s%s", target_name or "the nearest person", " (one shot)" if one_shot else "")

    def stop(self, reason: str = "stopped") -> None:
        with self._lock:
            if self.active:
                self._stop_locked(reason)

    def _stop_locked(self, reason: str, publish: bool = True) -> None:
        run = self._run
        self._set_state(TrackState.IDLE, self.clock())
        if self._log is not None:
            self._log.close()
            self._log = None
        log.info("tracking stopped: %s", reason)
        if publish:
            self.bus.publish(TrackingStopped(reason=reason))
        if run is not None and run.one_shot and self.on_done:
            self.on_done(reason)

    def _sync_gains(self, reset: bool = False) -> None:
        s = self.settings
        for pid, dpu in ((self.pid_x, s.deg_per_unit_x or 1.0), (self.pid_y, s.deg_per_unit_y or 1.0)):
            pid.kp, pid.ki, pid.kd = s.kp, s.ki, s.kd
            pid.out_max, pid.out_min, pid.i_limit = s.max_step_deg, s.min_step_deg, s.i_limit_deg
            pid.deadzone = s.deadzone * abs(dpu)
            if reset:
                pid.reset()
        self.filter.alpha, self.filter.outlier_jump = s.ema_alpha, s.outlier_jump
        self.selector.iou_match = s.iou_match

    def _set_state(self, state: TrackState, now: float) -> None:
        self.state = state
        if self._run is not None:
            self._run.state_since = now
        self.view = TrackerView(state, deadzone=self.settings.deadzone, last=self.view.last,
                                target_name=self._run.want if self._run else None)

    def _record(self, rec: CycleRecord) -> None:
        self.view.last = rec
        if self._log is not None:
            self._log.write(rec)
        if self.keep_records and self._run is not None:
            self._run.records.append(rec)

    # ── the loop: called once per processed frame ────────────────────────────

    def update(self, obs: Observation) -> None:
        with self._lock:
            if not self.active or self._run is None:
                return
            run, s = self._run, self.settings
            now = self.clock()
            if self.state is TrackState.SETTLING:
                if obs.frame_ts < run.settle_until:
                    return                                     # old frame: shows the scene before/while moving
                self._set_state(TrackState.LOCKED, now)
                run.last_seen = now                            # we were blind while settling: grace period
                run.samples = 0
            target = self.selector.pick(obs.detections, run.want)
            if target is None:
                self._no_target(run, now)
                return
            if self.state in (TrackState.SEARCHING, TrackState.LOST):
                event = TargetReacquired if run.acquired_once else TrackingStarted
                run.acquired_once, run.search_done, run.sweeps = True, False, 0
                self.filter.reset()
                self.pid_x.reset()
                self.pid_y.reset()
                run.samples = 0
                self._set_state(TrackState.LOCKED, now)
                self.bus.publish(event(target=target.name or run.want))
            run.last_seen = now
            self._measure_and_act(run, s, target, obs, now)

    def _no_target(self, run: _Run, now: float) -> None:
        s = self.settings
        if self.state is TrackState.LOCKED and now - run.last_seen >= s.lost_timeout_s:
            self._set_state(TrackState.LOST, now)
            self.pid_x.reset()
            self.pid_y.reset()
            self.bus.publish(TargetLost(target=self.selector.locked_name or run.want))
            log.info("target lost; holding position")
            return
        if self.state not in (TrackState.SEARCHING, TrackState.LOST):
            return
        if now - run.state_since < s.search_timeout_s:
            return
        if run.one_shot:
            self._stop_locked("not found")
            return
        if s.search_action == "home" and not run.search_done:
            run.search_done = True
            try:
                self.ptz.home()
                self.selector.reset()
            except Exception as exc:
                log.warning("going home failed: %s", exc)
        elif s.search_action == "sweep" and run.sweeps < self.MAX_SWEEPS and now >= run.next_sweep \
                and not self.ptz.busy():
            r = self.ptz.move(run.sweep_dir * s.sweep_step_deg, 0.0)
            if not r.accepted and r.reason == "limit":
                run.sweep_dir = -run.sweep_dir
                r = self.ptz.move(run.sweep_dir * s.sweep_step_deg, 0.0)
            if r.accepted:
                run.sweeps += 1
                self.selector.reset()
                run.next_sweep = now + r.duration_s + s.settle_s

    def _measure_and_act(self, run: _Run, s: TrackingSettings, target: Detection, obs: Observation,
                         now: float) -> None:
        w, h = obs.size
        cx = (target.box[0] + target.box[2]) / 2
        cy = target.box[1] + s.aim_fraction * target.height
        ex, ey = (cx - w / 2) / (w / 2), (h / 2 - cy) / (h / 2)
        fx, fy = self.filter.update(ex, ey)
        self.view.target, self.view.raw_point, self.view.filtered_point = target, (ex, ey), (fx, fy)
        run.samples += 1
        if run.samples < max(s.samples_per_cycle, 1):
            return
        run.samples = 0
        self._sync_gains()
        dpu_x, dpu_y = float(s.deg_per_unit_x or 1.0), float(s.deg_per_unit_y or 1.0)
        dt = min(max(now - run.last_decision, 0.1), 5.0) if run.last_decision is not None else 1.0
        run.last_decision = now
        ox = self.pid_x.update(measurement=fx * dpu_x, dt=dt)
        oy = self.pid_y.update(measurement=fy * dpu_y, dt=dt)
        pan, tilt = -ox.output, -oy.output                 # output drives the offset to 0: step = -output
        rec = CycleRecord(now, self.state.value, ex, ey, fx, fy, ox.p, ox.i, ox.d, oy.p, oy.i, oy.d)
        if pan == 0.0 and tilt == 0.0:
            rec.note = "deadzone" if (ox.in_deadzone and oy.in_deadzone) else "below min step"
            self._record(rec)
            if run.one_shot and ox.in_deadzone and oy.in_deadzone:
                self._stop_locked("centred")
            return
        result = self.ptz.move(pan, tilt, wait=False)
        rec.cmd_pan, rec.cmd_tilt, rec.accepted, rec.note = result.pan, result.tilt, result.accepted, result.reason
        self._record(rec)
        if not result.accepted:
            return                                         # busy / rate limit: try again with the next frame
        latency = s.stream_latency_s if s.stream_latency_s is not None else ASSUMED_LATENCY_S
        run.settle_until = now + max(s.settle_s, result.duration_s + latency)
        self.filter.reset()
        self.selector.shift(-result.pan / dpu_x * w / 2, result.tilt / dpu_y * h / 2)
        self._set_state(TrackState.SETTLING, now)
        self.view.target = target
