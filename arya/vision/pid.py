"""
A small PID for discrete, irregular control cycles (one per move -> settle -> measure, ~1-2 s apart).

  error      = setpoint - measurement
  P          = kp * error
  I          = ki * integral(error dt), the integral clamped so |I| <= i_limit (anti-windup), not accumulated while
               the output is saturated in the same direction, and reset when the target changes
  D          = -kd * d(measurement)/dt   (derivative on measurement: no kick when the setpoint or target changes)
  output     = P + I + D, clamped to +-out_max; |output| < out_min -> 0 (the motor ignores tiny steps)
  deadzone   |error| < deadzone -> output 0 and no integration (the measurement history is still updated)

Units are whatever the caller uses: tracking feeds degrees and gets a step in degrees back.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class PIDOutput:
    output: float
    p: float
    i: float
    d: float
    error: float
    in_deadzone: bool = False
    saturated: bool = False


class PID:
    def __init__(self, kp: float, ki: float = 0.0, kd: float = 0.0, out_max: float = float("inf"),
                 out_min: float = 0.0, i_limit: float = float("inf"), deadzone: float = 0.0) -> None:
        self.kp, self.ki, self.kd = kp, ki, kd
        self.out_max, self.out_min = out_max, out_min
        self.i_limit, self.deadzone = i_limit, deadzone
        self.integral = 0.0
        self._prev_measurement: float | None = None

    def reset(self) -> None:
        """New target (or tracking restarted): forget the integral and the derivative history."""
        self.integral = 0.0
        self._prev_measurement = None

    def update(self, measurement: float, dt: float, setpoint: float = 0.0) -> PIDOutput:
        error = setpoint - measurement
        d = 0.0
        if self._prev_measurement is not None and dt > 0:
            d = -self.kd * (measurement - self._prev_measurement) / dt
        self._prev_measurement = measurement

        if abs(error) < self.deadzone:
            i = self.ki * self.integral
            return PIDOutput(0.0, 0.0, i, d, error, in_deadzone=True)

        p = self.kp * error
        candidate = self.integral + error * dt if dt > 0 else self.integral
        if self.ki:
            limit = self.i_limit / abs(self.ki)
            candidate = max(-limit, min(limit, candidate))
        unsat = p + self.ki * candidate + d
        saturated = abs(unsat) > self.out_max
        # Conditional integration: don't wind further into a saturated output.
        if not (saturated and (unsat > 0) == (error > 0)):
            self.integral = candidate
        i = self.ki * self.integral
        out = p + i + d
        out = max(-self.out_max, min(self.out_max, out))
        if abs(out) < self.out_min:
            out = 0.0
        return PIDOutput(out, p, i, d, error, saturated=saturated)
