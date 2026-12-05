"""SafePTZ: one command in flight, rate limit, soft limits, integrated position, presets; and the Tapo / ONVIF
backends against fake clients (sign, rounding, preset lookup, privacy)."""
from __future__ import annotations

import threading

import pytest

from arya.vision.config import PTZSettings
from arya.vision.ptz import NullPTZ, OnvifPTZ, PTZError, PTZNotSupported, SafePTZ, TapoPTZ
from tests.vision.vision_fakes import FakeClock, FakePTZ


def safe(**kw):
    clock = FakeClock()
    fake = FakePTZ()
    base = dict(max_rate_hz=2.0, move_base_s=0.4, move_speed_dps=40.0, pan_min=-30, pan_max=30,
                tilt_min=-10, tilt_max=20)
    settings = PTZSettings(**{**base, **kw})
    saved = []
    ptz = SafePTZ(fake, settings, clock=clock, sleep=clock.sleep, on_presets_changed=saved.append)
    return ptz, fake, clock, saved


def test_one_command_in_flight():
    ptz, fake, clock, _ = safe()
    assert ptz.move(20, 0).accepted
    assert ptz.busy()
    r = ptz.move(5, 0)
    assert not r.accepted and r.reason == "busy"
    clock.advance(ptz.move_duration(20, 0) + 0.01)            # 0.4 + 20/40 = 0.9 s
    assert ptz.move(-5, 0).accepted
    assert fake.moves == [(20, 0), (-5, 0)]


def test_rate_limit_respected():
    ptz, fake, clock, _ = safe(move_speed_dps=10000.0, move_base_s=0.0)
    assert ptz.move(2, 0).accepted
    clock.advance(0.3)                                       # not busy any more, but < 0.5 s since last command
    r = ptz.move(2, 0)
    assert not r.accepted and r.reason == "rate"
    clock.advance(0.21)
    assert ptz.move(2, 0).accepted
    # Over a long run, never more than max_rate_hz commands per second
    times = []
    for _ in range(200):
        if ptz.move(1 if len(times) % 2 else -1, 0).accepted:
            times.append(clock.t)
        clock.advance(0.05)
    gaps = [b - a for a, b in zip(times, times[1:])]
    assert min(gaps) >= 0.5 - 1e-9


def test_wait_queues_instead_of_rejecting():
    ptz, fake, clock, _ = safe()
    ptz.move(20, 0)
    r = ptz.move(-20, 0, wait=True)
    assert r.accepted and clock.sleeps and clock.sleeps[-1] == pytest.approx(0.9)


def test_soft_limits_clip_and_reject():
    ptz, fake, clock, _ = safe()
    r = ptz.move(25, 0)
    clock.advance(5)
    r = ptz.move(25, 0)                                      # only 5 deg left before pan_max=30
    assert r.accepted and r.clipped and r.pan == pytest.approx(5)
    clock.advance(5)
    r = ptz.move(10, 0)
    assert not r.accepted and r.reason == "limit"
    assert ptz.pan == pytest.approx(30)
    clock.advance(5)
    r = ptz.move(0, -50)
    assert r.accepted and ptz.tilt == pytest.approx(-10)


def test_failed_command_does_not_move_estimate():
    ptz, fake, clock, _ = safe()
    fake.fail = True
    r = ptz.move(10, 0)
    assert not r.accepted and r.reason.startswith("error") and ptz.pan == 0
    assert ptz.move(10, 0).accepted                          # and doesn't leave it locked


def test_home_resets_position_and_presets_remember_where():
    ptz, fake, clock, saved = safe()
    ptz.move(10, 5)
    clock.advance(5)
    assert not ptz.position_known
    ptz.home()
    assert fake.homed == 1 and (ptz.pan, ptz.tilt) == (0, 0) and ptz.position_known
    clock.advance(30)
    ptz.move(20, 0)
    clock.advance(5)
    ptz.save_preset("Door")
    assert saved[-1] == {"door": [20.0, 0.0]}
    clock.advance(5)
    ptz.move(-30, 0)
    clock.advance(5)
    ptz.goto_preset("Door")
    assert fake.gotos == ["Door"] and ptz.pan == 20


def test_goto_unknown_preset_marks_position_unknown():
    ptz, fake, clock, _ = safe()
    ptz.home()
    fake.presets["desk"] = "1"
    clock.advance(30)
    ptz.goto_preset("desk")
    assert not ptz.position_known


def test_concurrent_callers_never_overlap():
    ptz, fake, clock, _ = safe(move_speed_dps=1e6, move_base_s=0.0, max_rate_hz=0)
    inflight, worst = [0], [0]
    orig = fake.move

    def slow_move(p, t):
        inflight[0] += 1
        worst[0] = max(worst[0], inflight[0])
        threading.Event().wait(0.002)
        orig(p, t)
        inflight[0] -= 1

    fake.move = slow_move
    threads = [threading.Thread(target=lambda: [ptz.move(1, 0, wait=True) for _ in range(10)]) for _ in range(4)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert worst[0] == 1


class FakeTapo:
    def __init__(self, *args):
        self.args, self.calls = args, []

    def moveMotor(self, x, y):
        self.calls.append(("move", x, y))

    def getPresets(self):
        return {"1": "Door", "2": "home"}

    def setPreset(self, pid):
        self.calls.append(("preset", pid))

    def savePreset(self, name):
        self.calls.append(("save", name))

    def calibrateMotor(self):
        self.calls.append(("calibrate",))

    def setPrivacyMode(self, on):
        self.calls.append(("privacy", on))

    def getPrivacyMode(self):
        return {"enabled": "on"}


def test_tapo_backend_signs_rounding_presets():
    made = []
    tapo = TapoPTZ("10.0.0.9", "cam", "pw", "cloudpw", pan_sign=-1, tilt_sign=1,
                   client_factory=lambda *a: made.append(FakeTapo(*a)) or made[-1])
    tapo.move(10.4, -3.6)
    tapo.move(0.2, 0.3)                                      # rounds to nothing: not sent
    tapo.goto_preset("door")
    tapo.home()                                              # a "home" preset exists -> goes there
    tapo.set_privacy(True)
    assert made[0].args == ("10.0.0.9", "cam", "pw", "cloudpw")
    assert made[0].calls == [("move", -10, -4), ("preset", "1"), ("preset", "2"), ("privacy", True)]
    assert tapo.get_privacy() is True
    with pytest.raises(PTZError):
        tapo.goto_preset("kitchen")


def test_tapo_errors_become_ptz_error_and_relogin():
    attempts = []

    class Broken(FakeTapo):
        def moveMotor(self, x, y):
            raise ConnectionError("timed out")

    tapo = TapoPTZ("h", "u", "p", client_factory=lambda *a: attempts.append(1) or Broken(*a))
    with pytest.raises(PTZError):
        tapo.move(10, 0)
    with pytest.raises(PTZError):
        tapo.move(10, 0)
    assert len(attempts) == 2


def test_onvif_normalises_and_has_no_privacy():
    calls = []

    class Svc:
        def RelativeMove(self, req):
            calls.append(req)

    class Cam:
        def __init__(self, *a):
            pass

        def create_media_service(self):
            class M:
                def GetProfiles(self):
                    return [type("P", (), {"token": "prof0"})()]
            return M()

        def create_ptz_service(self):
            return Svc()

    onvif = OnvifPTZ("h", 2020, "u", "p", 180.0, 60.0, camera_factory=Cam)
    onvif.move(90, -30)
    assert calls[0]["ProfileToken"] == "prof0"
    assert calls[0]["Translation"]["PanTilt"] == {"x": 0.5, "y": -0.5}
    with pytest.raises(PTZNotSupported):
        onvif.set_privacy(True)


def test_null_ptz_refuses_motion():
    with pytest.raises(PTZNotSupported):
        NullPTZ().move(1, 0)
