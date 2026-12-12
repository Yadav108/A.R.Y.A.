"""PID: deadzone, output clamping and minimum step, anti-windup (clamp, conditional integration, reset), and the
derivative acting on the measurement (no kick when the setpoint jumps)."""
from __future__ import annotations

import pytest

from arya.vision.pid import PID


def test_proportional_and_sign():
    pid = PID(kp=0.5)
    assert pid.update(measurement=10.0, dt=1.0).output == pytest.approx(-5.0)
    assert pid.update(measurement=-4.0, dt=1.0).output == pytest.approx(2.0)


def test_deadzone_outputs_nothing_and_does_not_integrate():
    pid = PID(kp=1.0, ki=1.0, deadzone=2.0)
    for _ in range(50):
        out = pid.update(measurement=1.5, dt=1.0)
        assert out.output == 0.0 and out.in_deadzone
    assert pid.integral == 0.0
    assert pid.update(measurement=2.5, dt=1.0).output != 0.0


def test_output_clamped_and_small_steps_dropped():
    pid = PID(kp=1.0, out_max=25.0, out_min=1.5)
    out = pid.update(measurement=100.0, dt=1.0)
    assert out.output == -25.0 and out.saturated
    assert pid.update(measurement=1.0, dt=1.0).output == 0.0      # |-1| < 1.5: dropped
    assert pid.update(measurement=2.0, dt=1.0).output == -2.0


def test_integral_clamped_anti_windup():
    pid = PID(kp=0.0, ki=1.0, i_limit=5.0)
    for _ in range(100):
        out = pid.update(measurement=3.0, dt=1.0)
    assert out.i == pytest.approx(-5.0) and abs(pid.integral) <= 5.0 + 1e-9
    # After a long saturation, the output recovers as soon as the error changes sign (no wound-up integral)
    flips = 0
    while pid.update(measurement=-3.0, dt=1.0).output <= 0:
        flips += 1
    assert flips <= 2


def test_no_integration_while_saturated_in_same_direction():
    pid = PID(kp=1.0, ki=0.5, out_max=10.0)
    for _ in range(20):
        pid.update(measurement=50.0, dt=1.0)                  # P alone saturates: integral must not grow
    assert pid.integral == 0.0


def test_reset_on_target_change():
    pid = PID(kp=0.1, ki=1.0, kd=1.0)
    for _ in range(5):
        pid.update(measurement=2.0, dt=1.0)
    assert pid.integral != 0.0
    pid.reset()
    out = pid.update(measurement=-8.0, dt=1.0)
    assert pid.integral == pytest.approx(8.0) and out.d == 0.0     # no derivative from the old target


def test_derivative_on_measurement_not_error():
    pid = PID(kp=0.0, kd=2.0)
    pid.update(measurement=1.0, dt=1.0, setpoint=0.0)
    out = pid.update(measurement=1.0, dt=1.0, setpoint=50.0)   # setpoint jumps, measurement doesn't
    assert out.d == 0.0                                        # derivative on error would kick here
    out = pid.update(measurement=3.0, dt=0.5, setpoint=50.0)
    assert out.d == pytest.approx(-2.0 * (3.0 - 1.0) / 0.5)


def test_derivative_damps_a_falling_error():
    # Tracking convention: step = -output. A target that is coming towards the centre (measurement shrinking)
    # should get a smaller step than P alone would give.
    pid = PID(kp=0.7, kd=0.3)
    pid.update(measurement=10.0, dt=1.0)
    out = pid.update(measurement=4.0, dt=1.0)
    assert -out.output < 0.7 * 4.0
