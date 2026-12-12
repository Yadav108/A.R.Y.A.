"""Tracking in the simulator: convergence and overshoot on a static target, following a slow walker, no sustained
oscillation at 1.5 s latency, LOST -> recovery, one command in flight and the rate limit (checked against the
simulated motor), soft limits, named-target choice, one-shot "look at me", filters and the CSV log."""
from __future__ import annotations

import csv

import pytest

from arya.vision.config import PTZSettings, TrackingSettings
from arya.vision.detectors.base import Detection
from arya.vision.events import Event
from arya.vision.ptz import SafePTZ
from arya.vision.sim import (SimClock, SimConfig, SimulatedPTZPlant, leaving_target, moving_target, run_tracking,
                             static_target)
from arya.vision.tracking import (NotCalibrated, Observation, PointFilter, TargetSelector, TrackingController,
                                  TrackState)


def rig(target, latency=1.0, seed=0, ptz_kw=None, distractors=(), name=None, **track_kw):
    clock = SimClock()
    cfg = SimConfig(latency_s=latency, seed=seed)
    plant = SimulatedPTZPlant(cfg, target, clock, distractors=list(distractors), name=name)
    ptz = SafePTZ(plant, PTZSettings(move_base_s=0.4, move_speed_dps=40.0, **(ptz_kw or {})), clock=clock,
                  sleep=clock.sleep)
    settings = TrackingSettings(deg_per_unit_x=cfg.deg_per_unit_x, deg_per_unit_y=cfg.deg_per_unit_y,
                                stream_latency_s=latency, log_csv=False, **track_kw)
    tracker = TrackingController(ptz, settings, clock=clock, keep_records=True)
    events: list[Event] = []
    tracker.bus.subscribe(Event, events.append)
    return clock, plant, ptz, tracker, events


def kinds(events):
    return [type(e).__name__ for e in events]


@pytest.mark.parametrize("seed", range(3))
def test_static_target_converges_without_overshoot(seed):
    clock, plant, ptz, tracker, events = rig(static_target(35.0, 8.0), seed=seed)
    tracker.start()
    trace = run_tracking(plant, tracker, clock, 20.0)
    deadzone_deg = 0.08 * plant.cfg.deg_per_unit_x
    settled_at = next(r.t for r in trace if all(abs(x.err_pan) < deadzone_deg for x in trace if x.t >= r.t))
    assert settled_at < 8.0                                      # within a few cycles
    assert len(plant.commands) <= 5
    overshoot = max(0.0, -min(r.err_pan for r in trace))
    assert overshoot < 0.10 * 35.0                               # < 10 % of the initial error
    assert abs(trace[-1].err_tilt) < 0.08 * plant.cfg.deg_per_unit_y
    assert kinds(events)[:1] == ["TrackingStarted"]


def test_slow_walker_stays_in_view_and_near_centre():
    clock, plant, ptz, tracker, _ = rig(moving_target(-10.0, 3.0, el=5.0, t0=2.0), seed=1)
    tracker.start()
    trace = run_tracking(plant, tracker, clock, 40.0)
    errs = [abs(r.err_pan) for r in trace if r.t > 10]
    assert max(errs) < 0.5 * plant.cfg.deg_per_unit_x            # never near the edge of the frame
    assert sum(errs) / len(errs) < 12.0
    assert "lost" not in {r.state for r in trace}


def test_integral_removes_most_of_the_lag():
    def mean_lag(ki):
        clock, plant, ptz, tracker, _ = rig(moving_target(0.0, 4.0, t0=2.0), seed=2, ki=ki)
        tracker.start()
        trace = run_tracking(plant, tracker, clock, 40.0)
        errs = [abs(r.err_pan) for r in trace if r.t > 15]
        return sum(errs) / len(errs)
    assert mean_lag(0.1) < 0.7 * mean_lag(0.0)


def test_long_latency_no_sustained_oscillation():
    clock, plant, ptz, tracker, _ = rig(static_target(-30.0, -5.0), latency=1.5, seed=4)
    tracker.start()
    run_tracking(plant, tracker, clock, 40.0)
    late = [c for c in plant.commands if c[0] > 15.0]
    assert len(late) <= 1                                        # it has come to rest
    signs = [1 if c[1] > 0 else -1 for c in plant.commands if c[1]]
    reversals = sum(1 for a, b in zip(signs, signs[1:]) if a != b)
    assert reversals <= 1


def test_underestimated_latency_still_stable_with_default_assumption():
    clock, plant, ptz, tracker, _ = rig(static_target(30.0), latency=1.2, seed=5)
    tracker.settings.stream_latency_s = None                     # not calibrated: assumes 1.0 s
    tracker.start()
    run_tracking(plant, tracker, clock, 30.0)
    assert len([c for c in plant.commands if c[0] > 15.0]) <= 1


def test_lost_then_reacquired():
    target = leaving_target(20.0, 0.0, gone_from=8.0, back_at=14.0, back_az=30.0)
    clock, plant, ptz, tracker, events = rig(target)
    tracker.start()
    trace = run_tracking(plant, tracker, clock, 25.0)
    states = [r.state for r in trace]
    lost_at = next(r.t for r in trace if r.state == "lost")
    assert 8.0 + plant.cfg.latency_s < lost_at < 8.0 + plant.cfg.latency_s + 3.5
    commands_while_lost = [c for c in plant.commands if lost_at <= c[0] < 14.0]
    assert commands_while_lost == []                             # holds position
    assert states[-1] in ("locked", "settling")
    assert kinds(events) .count("TargetLost") == 1 and "TargetReacquired" in kinds(events)
    assert abs(trace[-1].err_pan) < 6.0


def test_search_timeout_goes_home():
    target = leaving_target(20.0, 0.0, gone_from=6.0)
    clock, plant, ptz, tracker, _ = rig(target, search_action="home", search_timeout_s=4.0)
    tracker.start()
    run_tracking(plant, tracker, clock, 25.0)
    assert plant.position() == pytest.approx((0.0, 0.0), abs=0.01)


def test_search_sweep_finds_target_behind():
    clock, plant, ptz, tracker, events = rig(static_target(120.0), search_action="sweep", search_timeout_s=2.0,
                                             sweep_step_deg=30.0)
    tracker.start()
    trace = run_tracking(plant, tracker, clock, 40.0)
    assert "TrackingStarted" in kinds(events) and abs(trace[-1].err_pan) < 6.0


def test_one_command_in_flight_and_rate_limit():
    clock, plant, ptz, tracker, _ = rig(moving_target(-20.0, 4.0, t0=1.0), latency=0.5, seed=6, max_step_deg=40.0)
    tracker.start()
    run_tracking(plant, tracker, clock, 40.0)
    assert plant.ignored == []                                   # never sent while the motor was moving
    times = [c[0] for c in plant.commands]
    assert len(times) > 5
    assert min(b - a for a, b in zip(times, times[1:])) >= 1.0 / ptz.settings.max_rate_hz - 1e-9


def test_soft_limits_respected():
    clock, plant, ptz, tracker, _ = rig(moving_target(100.0, 6.0, t0=0.0), ptz_kw={"pan_max": 120.0})
    ptz.position_known = True
    tracker.start()
    trace = run_tracking(plant, tracker, clock, 40.0)
    assert max(r.cam_pan for r in trace) <= 120.0 + 1e-6
    assert ptz.pan <= 120.0 + 1e-6


def test_prefers_named_person_and_keeps_them():
    me = static_target(-25.0, 0.0)
    clock, plant, ptz, tracker, _ = rig(me, distractors=[static_target(10.0, 0.0)], name="Aryan")
    tracker.start("Aryan")
    trace = run_tracking(plant, tracker, clock, 15.0)
    assert abs(trace[-1].err_pan) < 4.0                          # centred on Aryan, not the other person


def test_without_names_follows_the_largest_then_sticks_by_overlap():
    sel = TargetSelector(iou_match=0.3)
    small, big = Detection((0, 0, 50, 100), 0.9), Detection((300, 0, 400, 300), 0.9)
    assert sel.pick([small, big], None) is big
    bigger_elsewhere = Detection((0, 0, 200, 360), 0.9)
    moved = Detection((310, 5, 410, 305), 0.9)
    assert sel.pick([bigger_elsewhere, moved], None) is moved   # same person by IoU, despite a bigger box
    sel.shift(-200, 0)                                          # the camera turned right by ~half a frame
    assert sel.pick([Detection((110, 5, 210, 305), 0.9), bigger_elsewhere], None).box[0] == 110


def test_look_at_me_stops_when_centred():
    clock, plant, ptz, tracker, events = rig(static_target(25.0, 5.0), name="Aryan")
    done = []
    tracker.on_done = done.append
    tracker.start("Aryan", one_shot=True)
    run_tracking(plant, tracker, clock, 20.0)
    assert tracker.state is TrackState.IDLE and done == ["centred"]
    assert abs(plant.true_error()[0]) < 0.08 * plant.cfg.deg_per_unit_x


def test_look_at_me_gives_up_when_nobody_there():
    clock, plant, ptz, tracker, events = rig(leaving_target(0, 0, gone_from=-5.0), search_timeout_s=3.0)
    done = []
    tracker.on_done = done.append
    tracker.start("Aryan", one_shot=True)
    run_tracking(plant, tracker, clock, 10.0)
    assert done == ["not found"] and plant.commands == []


def test_needs_calibration():
    clock, plant, ptz, tracker, _ = rig(static_target(0))
    tracker.settings.deg_per_unit_x = None
    with pytest.raises(NotCalibrated):
        tracker.start()


def test_stop_publishes_and_ignores_frames():
    clock, plant, ptz, tracker, events = rig(static_target(30.0))
    tracker.start()
    run_tracking(plant, tracker, clock, 3.0)
    tracker.stop("privacy mode")
    n = len(plant.commands)
    run_tracking(plant, tracker, clock, 5.0)
    assert len(plant.commands) == n and kinds(events)[-1] == "TrackingStopped"
    assert events[-1].reason == "privacy mode"


def test_frames_from_before_settling_are_discarded():
    clock, plant, ptz, tracker, _ = rig(static_target(30.0), latency=1.0)
    tracker.start()
    run_tracking(plant, tracker, clock, 0.5)
    assert tracker.state is TrackState.SETTLING
    settle_until = tracker._run.settle_until
    before = len(tracker.records)
    tracker.update(Observation(plant.detections(), settle_until - 0.01, (640, 360)))
    assert tracker.state is TrackState.SETTLING and len(tracker.records) == before


def test_point_filter_rejects_single_outlier():
    f = PointFilter(alpha=0.5, outlier_jump=0.3)
    f.update(0.1, 0.0)
    assert f.update(0.9, 0.0) == (0.1, 0.0)                     # one wild jump: ignored
    assert f.update(0.12, 0.0)[0] == pytest.approx(0.11)
    f.update(0.8, 0.0)
    assert f.update(0.82, 0.0) == (0.82, 0.0)                   # confirmed by the next frame: accepted


def test_csv_log_written(tmp_path):
    clock, plant, ptz, tracker, _ = rig(static_target(30.0))
    tracker.settings.log_csv = True
    tracker._log_path = lambda: tmp_path / "t.csv"
    tracker.start()
    run_tracking(plant, tracker, clock, 10.0)
    tracker.stop()
    rows = list(csv.DictReader((tmp_path / "t.csv").open()))
    assert rows and {"t", "err_x", "filt_x", "p_x", "i_x", "d_x", "cmd_pan", "state"} <= set(rows[0])
    assert any(float(r["cmd_pan"]) > 0 for r in rows)
