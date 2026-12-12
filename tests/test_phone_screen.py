"""'What does this say?' over another app on the phone (arya/tools/screen.py, arya/server/phone.py /api/screen):
the phone names the app; the laptop asks for the screen's text only when the question is about it."""
import asyncio

import numpy as np
import pytest
from fastapi.testclient import TestClient

from arya.server import phone as P
from arya.tools import screen as S

AUTH = {"X-ARYA": "1"}


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(P, "TOKEN_FILE", tmp_path / "phone_token")
    P._state.hosts = {"testserver"}
    monkeypatch.setattr(P, "client_ok", lambda host: True)
    AUTH["Authorization"] = f"Bearer {P.token()}"
    S._context.update(text="", title="", image_id="", until=0.0, kind="screen")
    P._screen_wait["future"] = None

    def no_laptop_screen():
        raise AssertionError("the laptop's screen must not be captured for a phone question")
    monkeypatch.setattr(S, "capture", no_laptop_screen)
    yield


WHATSAPP = "Mom\nAre you coming for dinner on Sunday?\nType a message"


@pytest.mark.parametrize("text, yes", [
    ("what does this say?", True), ("summarise this", True), ("who sent this message?", True),
    ("what's on my screen", True), ("translate it", True), ("read this to me", True), ("explain this to me", True),
    ("is it raining today?", False), ("what time is it", False), ("what is it like in Berlin?", False),
    ("set a timer for 5 minutes", False), ("what's that song", False),
])
def test_which_questions_are_about_the_screen(text, yes):
    assert S.wants_phone_screen(text) is yes


def run(coro):
    return asyncio.run(coro)


def test_phone_question_without_a_screen_explains_how(monkeypatch):
    reply, _ = run(S.handle("what's on my screen?", remote=True))
    assert reply.startswith("I can't see your phone's screen yet.")
    assert run(S.handle("what does this say?", remote=True)) is None       # "this" alone: not without a screen


def test_phone_screen_is_answered_from_its_text(monkeypatch):
    seen = {}

    async def answer(question, text, title, phone=False):
        seen.update(question=question, text=text, title=title, phone=phone)
        return "Your mom asks if you're coming for dinner on Sunday.", []
    monkeypatch.setattr(S, "answer", answer)
    S.add_phone_screen(WHATSAPP, "WhatsApp")
    reply, _ = run(S.handle("what does this say?", remote=True))
    assert reply == "Your mom asks if you're coming for dinner on Sunday."
    assert seen == {"question": "what does this say?", "text": WHATSAPP, "title": "WhatsApp", "phone": True}
    assert run(S.handle("is it raining today?", remote=True)) is None


def test_read_this_reads_the_words_themselves():
    S.add_phone_screen(WHATSAPP, "WhatsApp")
    reply, _ = run(S.handle("read this to me", remote=True))
    assert reply == "Mom. Are you coming for dinner on Sunday? Type a message."


def test_apps_that_hide_their_screen():
    S.add_phone_screen("", "Bank")
    reply, _ = run(S.handle("what's on my screen?", remote=True))
    assert reply.startswith("Bank doesn't share its text with assistants")


def test_the_laptop_screen_is_still_reachable_by_name(monkeypatch):
    monkeypatch.setattr(S, "capture", lambda: None)
    reply, _ = run(S.handle("explain what's on the screen of my laptop", remote=True))
    assert reply.startswith("I couldn't find a window")


def test_laptop_screen_questions_are_unchanged(monkeypatch):
    monkeypatch.setattr(S, "capture", lambda: None)
    reply, _ = run(S.handle("what's on my screen?"))
    assert reply.startswith("I couldn't find a window")


# ── /api/screen: only when asked ─────────────────────────────────────────────

def test_screen_is_refused_unless_the_laptop_asked():
    c = TestClient(P.app)
    assert c.post("/api/screen", json={"text": WHATSAPP, "app": "WhatsApp"}, headers=AUTH).status_code == 409
    assert not S.context_fresh()
    assert c.post("/api/screen", json={"text": "x"}, headers={"X-ARYA": "1"}).status_code == 401


def test_voice_turn_asks_for_the_screen_and_answers_from_it(monkeypatch):
    import arya.server.websocket as ws
    from arya.core import stt
    monkeypatch.setattr(stt, "transcribe_array", lambda audio: "What does this say?")
    heard = {}

    async def stream(text):
        heard["context"] = S._context["text"] if S.context_fresh() else None
        yield "Your mom asks about Sunday."

    async def synth(sentence):
        return b"RIFF"
    monkeypatch.setattr(ws, "stream_with_tools", stream)
    monkeypatch.setattr(ws, "_synthesize", synth)
    c = TestClient(P.app)

    async def go():
        events = []
        async for e in ws.phone_voice_turn(np.zeros(16000, np.float32), screen_app="WhatsApp"):
            events.append(e)
            if e["type"] == "screen":                      # the phone answers the request
                await asyncio.to_thread(lambda: c.post("/api/screen", json={"text": WHATSAPP, "app": "WhatsApp"},
                                                       headers=AUTH))
        return events
    # The TestClient runs the app in its own loop; hand the future over through the module state.
    real_expect = P.expect_screen
    monkeypatch.setattr(P, "expect_screen", lambda: _ThreadSafeFuture(real_expect()))
    events = run(go())
    assert [e["type"] for e in events] == ["heard", "screen", "say", "done"]
    assert heard["context"] == WHATSAPP


class _ThreadSafeFuture:
    """The endpoint (another thread's loop) resolves the voice turn's future through call_soon_threadsafe."""

    def __init__(self, fut):
        self.fut, self.loop = fut, fut.get_loop()
        P._screen_wait["future"] = self

    def done(self):
        return self.fut.done()

    def set_result(self, value):
        self.loop.call_soon_threadsafe(self.fut.set_result, value)

    def __await__(self):
        return self.fut.__await__()


def test_voice_turn_never_asks_for_the_screen_otherwise(monkeypatch):
    import arya.server.websocket as ws
    from arya.core import stt
    monkeypatch.setattr(stt, "transcribe_array", lambda audio: "Is it raining today?")

    async def stream(text):
        yield "No rain today."

    async def synth(sentence):
        return b"RIFF"
    monkeypatch.setattr(ws, "stream_with_tools", stream)
    monkeypatch.setattr(ws, "_synthesize", synth)

    async def go():
        return [e async for e in ws.phone_voice_turn(np.zeros(16000, np.float32), screen_app="WhatsApp")]
    assert [e["type"] for e in run(go())] == ["heard", "say", "done"]


def test_voice_endpoint_passes_the_app_name(monkeypatch):
    import io
    import wave
    got = {}

    async def fake(audio, screen_app=""):
        got["app"] = screen_app
        yield {"type": "done", "confirm": False}
    monkeypatch.setattr(P, "_voice", fake)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000)
        w.writeframes(np.zeros(16000, "<i2").tobytes())
    TestClient(P.app).post("/api/voice", content=buf.getvalue(), headers={**AUTH, "X-ARYA-Screen": "WhatsApp"})
    assert got["app"] == "WhatsApp"
