"""Privacy mode: the lens is covered, the stream closed, nothing is processed or tracked, presence forgotten,
motion refused; it survives a restart; plain "privacy on" also switches ARYA offline; the phone can cover the
camera but not uncover it; a camera without a lens mask still stops processing."""
from __future__ import annotations

import asyncio
import time

import pytest

from arya.vision import config as C
from arya.vision import service as vision
from arya.vision import skills as S
from arya.vision.events import PrivacyChanged
from arya.vision.ptz import PTZNotSupported
from arya.vision.service import VisionError
from tests.vision.test_vision_skills import svc  # noqa: F401  (fixture)


def ask(text, remote=False):
    return asyncio.run(S.handle(text, remote=remote))


def test_privacy_stops_everything(svc):
    svc.settings.tracking.deg_per_unit_x, svc.settings.tracking.deg_per_unit_y = 50.0, 28.0
    svc.settings.tracking.log_csv = False
    svc.persons.boxes = [(100, 40, 200, 340)]
    for _ in range(20):
        svc.process(svc.cam.feed(svc.clk.t))
        svc.clk.advance(0.1)
    svc.track()
    events = []
    svc.bus.subscribe(PrivacyChanged, events.append)
    reply, _ = ask("camera privacy on")
    assert reply == "Camera privacy on: the lens is covered and I've stopped watching."
    assert svc.fake.privacy is True and svc.cam.paused and not svc.tracker.active
    assert not svc.presence.is_present() and svc.latest() is None
    assert events and events[-1].on is True
    assert C.read_overrides()["privacy"] is True
    with pytest.raises(VisionError):
        svc.look(10, 0)
    assert "privacy" in ask("who's there?")[0] and "privacy" in ask("what do you see?")[0]
    assert "privacy mode" in ask("camera status")[0]


def test_worker_processes_nothing_in_privacy(svc):
    svc._clock = time.monotonic
    seen = []
    svc.listeners.append(lambda f, r: seen.append(r))
    svc.set_privacy(True)
    for _ in range(5):
        svc.cam.feed(time.monotonic())
        time.sleep(0.05)
    time.sleep(0.3)
    assert seen == []
    svc.set_privacy(False)
    svc.cam.feed(time.monotonic())
    deadline = time.monotonic() + 2
    while not seen and time.monotonic() < deadline:
        time.sleep(0.02)
    assert seen and not svc.cam.paused and svc.fake.privacy is False


def test_privacy_survives_restart(svc, tmp_path):
    svc.set_privacy(True)
    settings = C.load_settings({"TAPO_HOST": "10.0.0.9"}, C.OVERRIDES_FILE)
    assert settings.privacy is True                          # a restarted ARYA stays private


def test_plain_privacy_also_goes_offline(svc, monkeypatch):
    calls = []
    monkeypatch.setitem(vision._hooks, "brain_offline", lambda: calls.append("offline"))
    reply, _ = ask("privacy on")
    assert calls == ["offline"] and "offline mode too" in reply
    reply, _ = ask("privacy mode off")
    assert "lens is uncovered" in reply and "Offline mode stays on" in reply and calls == ["offline"]


def test_plain_privacy_not_taken_when_camera_off(svc):
    svc.stop()
    assert not S.matches("privacy on")                       # left to the rest of ARYA
    assert S.matches("camera privacy on")                    # still covers the lens


def test_camera_privacy_works_with_the_camera_off(svc):
    svc.stop()
    reply, _ = ask("cover the camera")
    assert "lens is covered" in reply and svc.fake.privacy is True


def test_phone_can_cover_but_not_uncover(svc):
    assert "lens is covered" in ask("camera privacy on", remote=True)[0]
    reply, _ = ask("camera privacy off", remote=True)
    assert "only be uncovered at the laptop" in reply and svc.fake.privacy is True


def test_no_lens_mask_still_stops_processing(svc):
    def unsupported(on):
        raise PTZNotSupported("onvif")
    svc.fake.set_privacy = unsupported
    reply, _ = ask("camera privacy on")
    assert "couldn't cover the lens" in reply and svc.settings.privacy and svc.cam.paused
