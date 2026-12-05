"""The simulator itself behaves like the camera it stands in for: projection and degrees per unit, motor delay
and speed, commands ignored mid-move, stream latency, noise and dropouts."""
from __future__ import annotations

import pytest

from arya.vision.sim import SimClock, SimConfig, SimulatedPTZPlant, static_target


def plant(**kw):
    clock = SimClock()
    cfg = SimConfig(noise_px=0.0, dropout=0.0, **kw)
    return SimulatedPTZPlant(cfg, static_target(25.0, 0.0), clock), clock


def centre_x(p, t=None):
    d = p.detections(t)
    return None if not d else d[0].center[0]


def test_projection_matches_degrees_per_unit():
    p, clock = plant(latency_s=0.0)
    w = p.cfg.width
    ux = (centre_x(p) - w / 2) / (w / 2)
    assert ux * p.cfg.deg_per_unit_x == pytest.approx(25.0, abs=0.01)
    assert p.project(80.0, 0.0, (0.0, 0.0)) is None                 # outside the 100 deg field of view
    assert p.project(-170.0, 0.0, (175.0, 0.0)) is not None          # wraps around 360


def test_motor_delay_speed_and_position():
    p, clock = plant(latency_s=0.0, motor_delay_s=0.2, motor_speed_dps=50.0)
    p.move(25.0, 0.0)
    clock.advance(0.1)
    assert p.position() == (0.0, 0.0)                                # not started yet
    clock.advance(0.35)                                              # 0.25 s into a 0.5 s move
    assert p.position()[0] == pytest.approx(12.5)
    clock.advance(1.0)
    assert p.position()[0] == pytest.approx(25.0)
    assert centre_x(p) == pytest.approx(p.cfg.width / 2)


def test_commands_mid_move_are_ignored():
    p, clock = plant(latency_s=0.0)
    p.move(30.0, 0.0)
    clock.advance(0.3)
    p.move(-30.0, 0.0)
    clock.advance(3.0)
    assert len(p.ignored) == 1 and p.position()[0] == pytest.approx(30.0)


def test_latency_shows_the_old_scene():
    p, clock = plant(latency_s=1.0)
    clock.advance(2.0)
    before = centre_x(p)
    p.move(25.0, 0.0)
    clock.advance(0.8)                                               # the move has finished...
    assert not p.moving()
    assert centre_x(p) == pytest.approx(before, abs=40)              # ...but the frame still shows the old view
    clock.advance(1.0)
    assert centre_x(p) == pytest.approx(p.cfg.width / 2)


def test_noise_and_dropouts():
    clock = SimClock()
    p = SimulatedPTZPlant(SimConfig(noise_px=5.0, dropout=0.2, latency_s=0.0, seed=3), static_target(10.0), clock)
    xs = []
    for i in range(2000):
        d = p.detections()
        if d:
            xs.append(d[0].center[0])
    assert 0.75 < len(xs) / 2000 < 0.85
    import statistics
    assert 3.5 < statistics.pstdev(xs) < 6.5


def test_true_error_and_tilt():
    clock = SimClock()
    p = SimulatedPTZPlant(SimConfig(latency_s=0.0, noise_px=0, dropout=0), static_target(10.0, 12.0), clock)
    assert p.true_error() == (10.0, 12.0)
    d = p.detections()[0]
    aim_y = d.box[1] + p.cfg.aim_fraction * d.height
    assert aim_y < p.cfg.height / 2                                  # above centre = positive elevation
