"""VisionService with a fake camera, fake detectors and FakePTZ: frames -> presence, "who's there", status, look /
presets / home through SafePTZ, enrolment from the live stream, graceful errors when off / offline."""
from __future__ import annotations

import numpy as np
import pytest

from arya.vision import config as C
from arya.vision.detectors.base import Detection
from arya.vision.detectors.faces import FaceDB, FaceRecognizer
from arya.vision.events import Event
from arya.vision.ptz import SafePTZ
from arya.vision.service import VisionError, VisionService
from tests.vision.vision_fakes import FakeCamera, FakeClock, FakePTZ, ScriptedPersons


def unit(seed):
    v = np.random.default_rng(seed).normal(size=512).astype(np.float32)
    return v / np.linalg.norm(v)


class Faces:
    """Fake face detector: one face at the top of the first person box, embedded as `who`."""
    def __init__(self):
        self.who = None

    def detect(self, image):
        if self.who is None:
            return []
        return [Detection((120.0, 60.0, 180.0, 120.0), 0.9, "face", landmarks=np.zeros((5, 2)))]

    def embed(self, image, face):
        return self.who


def make(tmp_path, **settings_kw):
    settings = C.VisionSettings(camera=C.CameraSettings(host="10.0.0.9"), owner="Aryan",
                                detection=C.DetectionSettings(faces_every=1), **settings_kw)
    clock = FakeClock()
    cam = FakeCamera()
    fake_ptz = FakePTZ()
    ptz = SafePTZ(fake_ptz, settings.ptz, clock=clock, sleep=clock.sleep)
    faces = Faces()
    db = FaceDB(tmp_path / "faces")
    rec = FaceRecognizer(faces, faces, db, threshold=0.45)
    svc = VisionService(settings, camera=cam, ptz=ptz, persons=ScriptedPersons(), faces=rec, load_models=False,
                        clock=clock)
    events = []
    svc.bus.subscribe(Event, events.append)
    return svc, cam, clock, fake_ptz, faces, events


def test_frames_drive_presence_and_who_is_there(tmp_path):
    svc, cam, clock, _, faces, events = make(tmp_path)
    svc.faces.db.add("Aryan", unit(1)[None])
    svc.presence.faces_known = True
    svc.start()
    try:
        svc.persons.boxes = [(100, 40, 200, 340)]
        faces.who = unit(1)
        for i in range(25):
            svc.process(cam.feed(clock.t))
            clock.advance(0.1)
        seen = svc.who_is_there()
        assert seen.names == ["Aryan"] and seen.people == 1 and seen.fresh
        assert svc.presence.is_present("Aryan")
        assert "PersonEntered" in [type(e).__name__ for e in events]
        st = svc.status()
        assert st.running and st.present_names == ["Aryan"] and st.enrolled == ["Aryan"] and st.fps > 5
    finally:
        svc.stop()


def test_stale_result_is_not_fresh(tmp_path):
    svc, cam, clock, *_ = make(tmp_path)
    svc.start()
    try:
        svc.process(cam.feed(clock.t))
        clock.advance(10)
        assert not svc.who_is_there().fresh
    finally:
        svc.stop()


def test_errors_when_off_offline_or_private(tmp_path):
    svc, cam, clock, *_ = make(tmp_path)
    with pytest.raises(VisionError) as e:
        svc.who_is_there()
    assert e.value.code == "off"
    svc.start()
    try:
        cam.online = False
        with pytest.raises(VisionError) as e:
            svc.who_is_there()
        assert e.value.code == "offline"
        cam.online = True
        svc.settings.privacy = True
        with pytest.raises(VisionError) as e:
            svc.look(10, 0)
        assert e.value.code == "privacy"
    finally:
        svc.stop()


def test_unconfigured_service_refuses_to_start(tmp_path):
    svc = VisionService(C.VisionSettings(), camera=FakeCamera(), ptz=SafePTZ(FakePTZ(), C.PTZSettings()),
                        load_models=False)
    with pytest.raises(VisionError) as e:
        svc.start()
    assert e.value.code == "not_configured"


def test_look_presets_home(tmp_path):
    svc, cam, clock, fake_ptz, *_ = make(tmp_path)
    svc.go_home()
    svc.look(-30, 0)
    svc.look(0, 10)
    assert fake_ptz.moves == [(-30, 0), (0, 10)] and fake_ptz.homed == 1
    svc.save_preset("door")
    assert "door" in svc.presets()
    svc.goto_preset("door")
    assert fake_ptz.gotos == ["door"]


def test_look_beyond_limit(tmp_path):
    svc, cam, clock, fake_ptz, *_ = make(tmp_path)
    svc.go_home()
    r = svc.look(-500, 0)
    assert r.clipped and svc.ptz.pan == svc.settings.ptz.pan_min
    with pytest.raises(VisionError) as e:
        svc.look(-10, 0)
    assert e.value.code == "limit"


def test_enroll_from_live_stream(tmp_path):
    svc, cam, clock, _, faces, _ = make(tmp_path)
    svc.start()
    try:
        faces.who = unit(3)
        for _ in range(30):
            cam.feed(clock.t)
        n = svc.enroll("Sara", frames=6, every_s=0)
        assert n == 6 and svc.faces.db.names() == ["Sara"] and svc.presence.faces_known
        assert svc.forget_face("sara") and svc.faces.db.names() == []
    finally:
        svc.stop()


def test_still_comes_from_stream1(tmp_path):
    svc, cam, *_ = make(tmp_path)
    svc.start()
    try:
        assert svc.still().shape == (1080, 1920, 3)
    finally:
        svc.stop()


def test_worker_thread_processes_frames(tmp_path):
    import time
    svc, cam, clock, *_ = make(tmp_path)
    svc._clock = time.monotonic
    seen = []
    svc.listeners.append(lambda f, r: seen.append(r.seq))
    svc.start()
    try:
        for i in range(5):
            cam.feed(time.monotonic())
            time.sleep(0.12)
        deadline = time.monotonic() + 2
        while len(seen) < 3 and time.monotonic() < deadline:
            time.sleep(0.01)
        assert len(seen) >= 3
    finally:
        svc.stop()
    assert not svc.running
