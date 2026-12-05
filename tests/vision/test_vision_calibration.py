"""Calibration recovers the simulated camera's true degrees per unit, motor direction, latency and move timing;
the fits and the ArUco detector on their own."""
from __future__ import annotations

import numpy as np
import pytest

from arya.vision.calibration import analyse_step, detect_aruco, fit_axis, linear_fit, run_procedure
from arya.vision.sim import SimClock, SimConfig, SimulatedPTZPlant, static_target


def simulated(latency=0.8, pan_sign=1, tilt_sign=1, noise=0.5, seed=0, fps=15.0):
    clock = SimClock()
    cfg = SimConfig(latency_s=latency, noise_px=0, dropout=0, seed=seed)
    plant = SimulatedPTZPlant(cfg, static_target(0, 0), clock)
    marker = (4.0, 3.0)                                       # a marker on the wall, near the centre
    rng = np.random.default_rng(seed)

    def move(pan, tilt):                                      # a camera whose motor may be wired the other way
        plant.move(pan_sign * pan, tilt_sign * tilt)

    def record(seconds):
        out, end = [], clock.t + seconds
        while clock.t < end:
            clock.advance(1.0 / fps)
            cam = plant.position(clock.t - latency)
            px = plant.project(*marker, cam)
            out.append((clock.t, None if px is None else (px[0] + rng.normal(0, noise), px[1] + rng.normal(0, noise))))
        return out

    return plant, move, record, clock


@pytest.mark.parametrize("pan_sign,tilt_sign", [(1, 1), (-1, 1), (1, -1)])
def test_recovers_camera_parameters(pan_sign, tilt_sign):
    plant, move, record, clock = simulated(pan_sign=pan_sign, tilt_sign=tilt_sign)
    result = run_procedure(move, record, clock, (640, 360))
    assert result.x.deg_per_unit == pytest.approx(plant.cfg.deg_per_unit_x, rel=0.05)
    assert result.y.deg_per_unit == pytest.approx(plant.cfg.deg_per_unit_y, rel=0.05)
    assert (result.x.sign, result.y.sign) == (pan_sign, tilt_sign)
    assert result.x.r2 > 0.99
    true_latency = 0.8 + plant.cfg.motor_delay_s
    assert result.latency_s == pytest.approx(true_latency, abs=0.15)
    assert result.move_speed_dps == pytest.approx(plant.cfg.motor_speed_dps, rel=0.35)
    o = result.overrides()
    assert o["ptz"]["pan_sign"] == pan_sign and o["tracking"]["deg_per_unit_x"] > 0


def test_fit_axis_and_errors():
    fit = fit_axis([(10, -0.2), (-10, 0.2), (20, -0.4)])
    assert fit.deg_per_unit == pytest.approx(50) and fit.sign == 1 and fit.r2 == pytest.approx(1)
    assert fit_axis([(10, 0.2), (-10, -0.2)]).sign == -1
    with pytest.raises(ValueError):
        fit_axis([(10, 0.0), (-10, 0.0)])
    with pytest.raises(ValueError):
        fit_axis([(10, 0.1)])


def test_linear_fit():
    a, b = linear_fit([5, 10, 20], [0.5, 0.6, 0.8])
    assert a == pytest.approx(0.4) and b == pytest.approx(0.02)


def test_step_without_marker_is_unusable():
    m = analyse_step([(0.0, None), (1.0, None)], 0.5, (640, 360), "x", 10)
    assert m.shift is None and m.latency is None


def test_aruco_detection_on_a_rendered_marker():
    import cv2
    tag = cv2.aruco.generateImageMarker(cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_4X4_50), 7, 120)
    frame = np.full((360, 640, 3), 255, np.uint8)
    frame[100:220, 300:420] = tag[:, :, None]
    x, y = detect_aruco(frame)
    assert x == pytest.approx(360, abs=1.5) and y == pytest.approx(160, abs=1.5)
    assert detect_aruco(np.full((360, 640, 3), 255, np.uint8)) is None
