"""Phase 5: the camera_* registry tools over arya/vision (fake camera and motor, no hardware). What they do,
what "undo that" puts back, the short spoken answers when the camera is off/offline/private, the phone rule,
asking before uncovering the lens or sending a picture to the cloud, and that the model only sees them when a
room camera is set up."""
from __future__ import annotations

import asyncio

import pytest

from arya.core import policy, router, undo
from arya.tools import registry
from arya.vision import config as C
from arya.vision import describe as D
from arya.vision import service as vision
from arya.vision.detectors.faces import FaceDB, FaceRecognizer
from arya.vision.ptz import SafePTZ
from tests.vision.vision_fakes import FakeCamera, FakeClock, FakePTZ, ScriptedPersons

CAMERA_TOOLS = {"camera_look", "camera_move", "camera_preset", "camera_privacy"}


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
    fake, cam = FakePTZ(), FakeCamera()
    s = vision.VisionService(settings, camera=cam, ptz=SafePTZ(fake, settings.ptz, clock=clock, sleep=clock.sleep),
                             persons=ScriptedPersons(), faces=FaceRecognizer(NoFaces(), NoFaces(),
                                                                             FaceDB(tmp_path / "f")),
                             load_models=False, clock=clock)
    s.fake, s.cam, s.clk = fake, cam, clock
    vision.set_service(s)
    s.start()
    undo.clear()
    yield s
    s.stop()
    vision.set_service(None)
    undo.clear()
    policy.cancel_pending()


def call(name, args, **ctx):
    return asyncio.run(registry.get().call(name, args, {"request": "", "remote": False, "emit_artifact": None,
                                                        "set_spoken": None, **ctx}))


def test_tools_are_registered_with_their_danger():
    reg = registry.get()
    assert CAMERA_TOOLS <= set(reg.names()) and not reg.rejected
    assert {n: reg.danger(n) for n in CAMERA_TOOLS} == {
        "camera_look": "safe", "camera_move": "reversible", "camera_preset": "safe", "camera_privacy": "reversible"}


def test_declared_only_when_a_camera_is_set_up(monkeypatch):
    monkeypatch.delenv("TAPO_HOST", raising=False)
    vision.set_service(None)
    declared = {d["function"]["name"] for d in registry.get().declarations()}
    assert not declared & CAMERA_TOOLS
    assert "get_weather" in declared                                # the others stay
    monkeypatch.setenv("TAPO_HOST", "10.0.0.9")
    declared = {d["function"]["name"] for d in registry.get().declarations()}
    assert CAMERA_TOOLS <= declared


def test_move_and_undo_moves_back(svc):
    reply = call("camera_move", {"direction": "left", "degrees": 20})
    assert reply == "Turned the camera left by about 20 degrees."
    assert svc.fake.moves == [(-20.0, 0)]
    assert undo.peek() == "turn the camera left"
    assert asyncio.run(undo.undo_last()).startswith("Undone: turn the camera left.")
    assert svc.fake.moves == [(-20.0, 0), (20.0, 0)]


def test_move_default_step_and_bad_direction(svc):
    assert "30 degrees" in call("camera_move", {"direction": "up"})
    assert svc.fake.moves == [(0, 30.0)]
    with pytest.raises(RuntimeError, match="left, right, up or down"):
        call("camera_move", {"direction": "sideways"})


def test_move_undo_uses_the_clipped_amount(svc):
    svc.go_home()
    svc.clk.t += 10
    reply = call("camera_move", {"direction": "up", "degrees": 90})        # tilt_max is 60
    assert reply == "Turned the camera up as far as it goes."
    svc.clk.t += 10
    asyncio.run(undo.undo_last())
    assert svc.fake.moves[-1] == (0, -60.0)


def test_presets(svc):
    svc.fake.presets["door"] = "1"
    assert call("camera_preset", {"name": "Door"}) == "Looking at the door."
    assert svc.fake.gotos == ["door"]
    reply = call("camera_preset", {"name": "kitchen"})
    assert "no camera preset called 'kitchen'" in reply and "door" in reply
    assert svc.fake.gotos == ["door"]


def test_privacy_on_then_undo(svc):
    reply = call("camera_privacy", {"on": True})
    assert reply == "Camera privacy on: the lens is covered and I've stopped watching."
    assert svc.fake.privacy is True and svc.cam.paused
    assert undo.peek() == "turn camera privacy on"
    # undoing it uncovers the lens, so it asks like any other "privacy off" (review of #105)
    with pytest.raises(policy.ConfirmationRequired) as ask:
        asyncio.run(undo.undo_last())
    assert "privacy off" in ask.value.question
    assert svc.fake.privacy is True and svc.cam.paused          # nothing changed before the yes
    pending = policy.take_pending()
    assert pending.tool == "camera_privacy" and pending.args == {"on": False} and pending.run is None
    assert "lens is uncovered" in call("camera_privacy", pending.args)   # what the yes runs (_execute_tool)
    assert svc.fake.privacy is False and not svc.cam.paused


def test_privacy_off_then_undo_covers_again_without_asking(svc):
    svc.set_privacy(True)
    call("camera_privacy", {"on": False})
    assert svc.fake.privacy is False
    assert "on again" in asyncio.run(undo.undo_last())
    assert svc.fake.privacy is True and svc.cam.paused


def test_undo_that_route_says_the_question(svc, monkeypatch):
    from arya.core import llm
    monkeypatch.setattr(llm, "save_message", lambda *a, **k: None)
    call("camera_privacy", {"on": True})

    async def run():
        return [s async for s in llm._turn_pipeline("undo that")]

    said = " ".join(asyncio.run(run()))
    assert "privacy off" in said and svc.fake.privacy is True
    policy.cancel_pending()


def test_privacy_already_on_leaves_nothing_to_undo(svc):
    svc.set_privacy(True)
    call("camera_privacy", {"on": True})
    assert not undo.can_undo()


def test_uncovering_asks_first_covering_does_not():
    assert policy.needs_confirmation("camera_privacy", {"on": False}, cloud_mode=False)
    assert policy.needs_confirmation("camera_privacy", {"on": "false"}, cloud_mode=False)
    assert not policy.needs_confirmation("camera_privacy", {"on": True}, cloud_mode=False)
    assert not policy.needs_confirmation("camera_move", {"direction": "left"}, cloud_mode=False)
    # anything the tool reads as "off" asks too: gate and tool use one parser (review of #105)
    for off in ("disable", "disabled", "uncover", "uncovered", "", "maybe", None):
        assert policy.needs_confirmation("camera_privacy", {"on": off}, cloud_mode=False), off
    for on in ("on", "true", "1", "yes", "enable", "Cover"):
        assert not policy.needs_confirmation("camera_privacy", {"on": on}, cloud_mode=False), on
    assert "privacy off" in policy.question_for("camera_privacy", {"on": False}, False)


@pytest.mark.parametrize("tool", sorted(CAMERA_TOOLS))
def test_phone_cannot_use_the_camera(tool):
    assert tool in policy.REMOTE_BLOCKED


def test_short_answers_when_off_offline_or_private(svc, monkeypatch):
    svc.cam.online = False
    assert call("camera_look", {"question": "is the window open?"}) == \
        "My camera is offline. I'll keep trying to reconnect."
    svc.cam.online = True
    svc.settings.privacy = True
    assert "privacy" in call("camera_move", {"direction": "left"})
    svc.settings.privacy = False
    svc.fake.fail = True
    assert call("camera_move", {"direction": "left"}) == "The camera didn't respond to that move."
    assert not undo.can_undo()                                     # a failed move leaves nothing to undo
    svc.stop()
    assert call("camera_preset", {"name": "door"}) == "The room camera is off. Say \"camera on\" to start it."
    vision.set_service(None)
    monkeypatch.delenv("TAPO_HOST")
    assert "TAPO_HOST" in call("camera_move", {"direction": "left"})


def test_look_asks_before_the_cloud(svc, monkeypatch):
    monkeypatch.setattr(router, "cloud_available", lambda: True)
    shown = []
    with pytest.raises(policy.ConfirmationRequired) as ask:
        call("camera_look", {"question": "are my keys on the table?"},
             emit_artifact=lambda kind, payload: shown.append((kind, payload)))
    assert "send this one picture to the cloud" in ask.value.question
    assert shown and shown[0][0] == "VISUAL" and "memory only" in shown[0][1]["caption"]
    pending = policy.take_pending()
    assert pending.tool == "screen_vision" and pending.args["question"] == "are my keys on the table?"


def test_look_local_model(svc, monkeypatch):
    svc.settings.describe.provider = "ollama"
    seen = {}

    def fake_describe(self, jpeg, question):
        seen["q"], seen["jpeg"] = question, jpeg[:2]
        return "The window is closed."
    monkeypatch.setattr(D.OllamaDescriber, "describe", fake_describe)
    assert call("camera_look", {"question": "is the window open?"}) == "The window is closed."
    assert seen == {"q": "is the window open?", "jpeg": b"\xff\xd8"}
    assert not policy.has_pending()


def test_look_with_describing_off_or_no_cloud(svc, monkeypatch):
    svc.settings.describe.provider = "off"
    assert "VISION_DESCRIBE=off" in call("camera_look", {})
    svc.settings.describe.provider = "cloud"
    monkeypatch.setattr(router, "cloud_available", lambda: False)
    assert "VISION_DESCRIBE=ollama" in call("camera_look", {})
    assert not policy.has_pending()


@pytest.mark.parametrize("text", [
    "point the camera a bit more to the left", "tilt the room camera down 20 degrees",
    "make the room camera private", "show me the door with the room camera",
    "can you see my keys on the table with the camera?",
])
def test_offline_mode_offers_tools_for_camera_requests(text):
    from arya.core import llm
    assert llm._TOOL_KEYWORDS.search(text)


def test_execute_tool_passes_the_question_through(svc, monkeypatch):
    """camera_look's own question reaches the user instead of becoming "Not allowed: ..." (ConfirmationRequired
    is a PolicyError)."""
    from arya.core import llm
    monkeypatch.setattr(router, "cloud_available", lambda: True)
    with pytest.raises(policy.ConfirmationRequired):
        asyncio.run(llm._execute_tool("camera_look", {"question": "what's on the desk?"}))
