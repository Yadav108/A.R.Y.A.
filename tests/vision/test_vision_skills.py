"""Room-camera voice commands: what they catch (and what they must leave alone), replies, the phone rule, and
graceful answers when the camera is off, offline or not set up. Uses a VisionService with fakes."""
from __future__ import annotations

import asyncio

import numpy as np
import pytest

from arya.vision import config as C
from arya.vision import service as vision
from arya.vision import skills as S
from arya.vision.detectors.faces import FaceDB, FaceRecognizer
from arya.vision.ptz import SafePTZ
from tests.vision.vision_fakes import FakeCamera, FakeClock, FakePTZ, ScriptedPersons


class NoFaces:
    def detect(self, image):
        return []

    def embed(self, image, face):
        raise ValueError


@pytest.fixture
def svc(tmp_path, monkeypatch):
    monkeypatch.setenv("TAPO_HOST", "10.0.0.9")
    monkeypatch.setattr(C, "OVERRIDES_FILE", tmp_path / "vision.json")
    settings = C.VisionSettings(camera=C.CameraSettings(host="10.0.0.9"), owner="Aryan")
    clock = FakeClock()
    fake = FakePTZ()
    cam = FakeCamera()
    s = vision.VisionService(settings, camera=cam, ptz=SafePTZ(fake, settings.ptz, clock=clock, sleep=clock.sleep),
                             persons=ScriptedPersons(), faces=FaceRecognizer(NoFaces(), NoFaces(),
                                                                             FaceDB(tmp_path / "f")),
                             load_models=False, clock=clock)
    s.fake, s.cam, s.clk = fake, cam, clock
    vision.set_service(s)
    s.start()
    yield s
    s.stop()
    vision.set_service(None)


def ask(text, remote=False):
    return asyncio.run(S.handle(text, remote=remote))


@pytest.mark.parametrize("text", [
    "look left", "Look right 20 degrees", "look up", "tilt down a bit", "pan left by forty degrees",
    "ARYA, turn the camera right", "camera look left please", "go home", "camera home", "calibrate the camera",
    "save this view as door", "who's there?", "is anyone home?", "who is in the room", "remember my face",
    "remember James' face", "forget Sara's face", "camera status", "is the camera working?", "camera on",
    "turn off the room camera",
])
def test_matches_while_running(svc, text):
    assert S.matches(text)


@pytest.mark.parametrize("text", [
    "look up the weather in Munich", "I'm going home", "go home and rest", "look at this",
    "look at my screen", "remember to buy milk", "what do you see on my screen?", "who is Albert Einstein?",
    "turn left at the next junction", "look left and right before crossing", "take a photo with the webcam",
    "save this as a note", "is it raining there?", "camera settings",
])
def test_leaves_other_requests_alone(svc, text):
    assert not S.matches(text)


def test_ambiguous_phrases_only_while_running(svc):
    svc.stop()
    assert not S.matches("look left") and not S.matches("go home")
    assert S.matches("camera on") and S.matches("camera status")


def test_nothing_but_on_status_without_a_camera(monkeypatch):
    monkeypatch.delenv("TAPO_HOST", raising=False)
    vision.set_service(None)
    assert not S.matches("who's there?") and not S.matches("remember my face")
    assert S.matches("camera status")
    reply, _ = ask("camera status")
    assert "isn't set up" in reply


def test_look_commands_move_the_camera(svc):
    assert ask("look left")[0] == "Okay."
    assert ask("look up 15 degrees")[0] == "Okay."
    assert ask("look right a bit")[0] == "Okay."
    assert svc.fake.moves == [(-30.0, 0), (0, 15.0), (10.0, 0)]


def test_presets_by_voice(svc):
    svc.go_home()
    reply, _ = ask("save this view as the door")
    assert '"door"' in reply
    assert S.matches("look at the door") and not S.matches("look at the kitchen")
    assert ask("look at the door")[0] == "Looking at the door."
    assert svc.fake.gotos == ["door"]


def test_who_is_there_replies(svc):
    svc.persons.boxes = []
    svc.process(svc.cam.feed(svc.clk.t))
    assert ask("who's there?")[0] == "I don't see anyone right now."
    svc.persons.boxes = [(0, 0, 100, 300), (200, 0, 300, 300)]
    svc.process(svc.cam.feed(svc.clk.t))
    assert "2 people" in ask("who's there?")[0]


def test_phone_gets_status_and_who_only(svc):
    svc.process(svc.cam.feed(svc.clk.t))
    assert "laptop" in ask("look left", remote=True)[0] and svc.fake.moves == []
    assert "laptop" in ask("remember my face", remote=True)[0]
    assert "laptop" in ask("camera on", remote=True)[0] and not svc.fake.moves
    assert "online" in ask("camera status", remote=True)[0]
    assert "anyone" in ask("who's there?", remote=True)[0]


def test_offline_and_privacy_answers(svc):
    svc.cam.online = False
    assert ask("who's there?")[0] == "My camera is offline. I'll keep trying to reconnect."
    assert "offline" in ask("camera status")[0]
    svc.cam.online = True
    svc.settings.privacy = True
    assert "privacy" in ask("look left")[0]


def test_enroll_failure_is_explained(svc):
    for _ in range(40):
        svc.cam.feed(svc.clk.t)
    svc._stop.wait = lambda s: None
    reply, _ = ask("remember my face")
    assert "couldn't see a face" in reply


def test_camera_off_and_on(svc, monkeypatch):
    assert ask("camera off")[0].startswith("Room camera off")
    assert not svc.running
    assert ask("camera on")[0].startswith("Room camera on")
    assert svc.running
    assert ask("camera on")[0] == "The room camera is already on."
    assert C.read_overrides()["enabled"] is True


def test_numbers_in_words(svc):
    ask("pan left by forty degrees")
    assert svc.fake.moves[-1] == (-40.0, 0)


@pytest.mark.parametrize("text", ["track me", "follow me", "ARYA, follow me around", "start tracking",
                                  "stop tracking", "stop following me", "don't follow me", "look at me"])
def test_tracking_phrases(svc, text):
    assert S.matches(text)


@pytest.mark.parametrize("text", ["track my order", "track Amazon", "stop tracking my parcel",
                                  "follow me on instagram", "follow the recipe", "look at me when I talk"])
def test_tracking_lookalikes_left_alone(svc, text):
    assert not S.matches(text)


def test_track_me_needs_calibration_then_follows(svc):
    assert "calibrat" in ask("track me")[0]
    svc.settings.tracking.deg_per_unit_x, svc.settings.tracking.deg_per_unit_y = 50.0, 28.0
    svc.settings.tracking.log_csv = False
    assert ask("track me")[0] == 'Following you. Say "stop tracking" when you\'re done.'
    assert svc.tracker.active and svc.tracker._run.want == "Aryan"
    assert ask("stop tracking")[0] == "Okay, I've stopped following."
    assert ask("stop tracking")[0] == "I wasn't following anyone."
    assert ask("look at me")[0] == "Looking for you." and svc.tracker._run.one_shot


def test_track_named_only_if_enrolled(svc):
    import numpy as np
    assert not S.matches("track Sara")
    svc.faces.db.add("Sara", np.ones((1, 512), np.float32) / np.sqrt(512))
    assert S.matches("track Sara") and S.matches("follow Sara")
