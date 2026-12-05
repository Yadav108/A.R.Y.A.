""""What do you see?": the still is shown and kept in memory only, the cloud is asked about first (yes/no pending,
nothing sent yet), a local Ollama model answers directly, and the phone can't trigger it."""
from __future__ import annotations

import asyncio

import numpy as np
import pytest

from arya.core import policy, router
from arya.vision import describe as D
from arya.vision import skills as S
from tests.vision.test_vision_skills import svc  # noqa: F401  (fixture)


@pytest.fixture(autouse=True)
def clean():
    policy.cancel_pending()
    yield
    policy.cancel_pending()


def ask(text, remote=False):
    return asyncio.run(S.handle(text, remote=remote))


def test_matches_only_while_running(svc):
    for text in ("what do you see?", "what can you see right now", "describe the room",
                 "what's happening in the room?", "what does the room camera see?"):
        assert S.matches(text), text
    assert not S.matches("what do you see on my screen?")
    svc.stop()
    assert not S.matches("what do you see?")                 # the laptop webcam handles it then


def test_cloud_is_asked_first(svc, monkeypatch):
    monkeypatch.setattr(router, "cloud_available", lambda: True)
    reply, artifacts = ask("what do you see?")
    assert "send this one picture to the cloud" in reply and reply.endswith("Say yes or no.")
    kind, payload = artifacts[0]
    assert kind == "VISUAL" and "memory only" in payload["caption"]
    pending = policy.take_pending()
    assert pending.tool == "screen_vision" and pending.args["title"] == D.TITLE
    from arya.knowledge import visuals
    png = visuals.image(pending.args["image_id"])
    assert png[:8] == b"\x89PNG\r\n\x1a\n"


def test_no_cloud_configured(svc, monkeypatch):
    monkeypatch.setattr(router, "cloud_available", lambda: False)
    reply, artifacts = ask("what do you see?")
    assert "VISION_DESCRIBE=ollama" in reply and artifacts and not policy.has_pending()


def test_local_ollama_describer(svc, monkeypatch):
    svc.settings.describe.provider = "ollama"
    sent = {}

    def fake_describe(self, jpeg, question):
        sent["jpeg"] = jpeg
        return "You're at your desk with the lamp on."
    monkeypatch.setattr(D.OllamaDescriber, "describe", fake_describe)
    reply, artifacts = ask("what do you see?")
    assert reply == "You're at your desk with the lamp on." and sent["jpeg"][:2] == b"\xff\xd8"
    assert not policy.has_pending()


def test_local_model_failure_is_explained(svc, monkeypatch):
    svc.settings.describe.provider = "ollama"
    monkeypatch.setattr(D.OllamaDescriber, "describe", lambda self, j, q: (_ for _ in ()).throw(OSError("down")))
    reply, _ = ask("describe the room")
    assert "didn't answer" in reply


def test_off_and_phone_and_offline(svc):
    svc.settings.describe.provider = "off"
    assert ask("what do you see?")[0] == "Here's what the room camera sees; it's on the screen."
    assert "laptop" in ask("what do you see?", remote=True)[0]
    svc.cam.online = False
    assert "offline" in ask("what do you see?")[0]


def test_ollama_request_shape(monkeypatch):
    import httpx
    seen = {}

    class R:
        def raise_for_status(self):
            pass

        def json(self):
            return {"response": " A person at a desk. "}

    def post(url, timeout, json):
        seen.update(url=url, body=json)
        return R()
    monkeypatch.setattr(httpx, "post", post)
    out = D.OllamaDescriber("qwen2.5vl:3b", host="http://127.0.0.1:11434").describe(b"\xff\xd8jpeg", "")
    assert out == "A person at a desk." and seen["url"].endswith("/api/generate")
    assert seen["body"]["model"] == "qwen2.5vl:3b" and seen["body"]["images"] and not seen["body"]["stream"]


def test_downscale_keeps_aspect():
    img = np.zeros((1080, 1920, 3), np.uint8)
    assert D.downscale(img, 1280).shape == (720, 1280, 3)
    assert D.downscale(np.zeros((100, 200, 3), np.uint8), 1280).shape == (100, 200, 3)
