"""Lessons: ARYA learns from its own mistakes (arya/memory/lessons.py). A bag-of-words embedder stands in for
MiniLM, so these run without loading a model; the thresholds are the real ones."""
import asyncio
import hashlib
import re
import time

import numpy as np
import pytest

from arya.memory import lessons as L


def _bow(text: str) -> np.ndarray:
    v = np.zeros(256, np.float32)
    for w in re.findall(r"[a-z0-9']+", text.lower()):
        v[int(hashlib.md5(w.encode()).hexdigest(), 16) % 256] += 1.0
    n = np.linalg.norm(v)
    return v / n if n else v


@pytest.fixture(autouse=True)
def fresh(tmp_path, monkeypatch):
    monkeypatch.setattr(L, "DB_OVERRIDE", tmp_path / "lessons.db")
    monkeypatch.setattr(L, "ENABLED", True)
    monkeypatch.setattr(L, "embed", _bow)
    L._cache.clear()
    L._bench.update(items=None, vecs=None)
    monkeypatch.setattr(L, "_bench_sentences", lambda: [("open a new tab", "browser"), ("play chess with me", "model")])
    from arya.core import addressee
    monkeypatch.setattr(addressee, "origin", {"source": "wake", "p": None})
    yield


class Clock:
    def __init__(self):
        self.t = time.time() - 5 * 86400        # recent: "the last 30 days" covers it

    def __call__(self, step=5.0):
        self.t += step
        return self.t


def turn(clock, said, route, reply="Done.", understood=None, pending=False, step=5.0):
    """One turn as stream_with_tools runs it: observe at the start, record at the end."""
    now = clock(step)
    obs = L.observe(said, pending=pending, now=now)
    msg = obs.redo or said
    applied = L.rewrite(msg, now=now)
    lesson_id = applied[0] if applied else None
    if applied:
        msg = applied[1]
    L.record(said, understood or msg, route, (obs.ack + " " + reply).strip(), 100, lesson_id, now=now + 1)
    return obs, msg, lesson_id


def lessons_rows():
    with L._db() as c:
        return [dict(r) for r in c.execute("SELECT * FROM lessons ORDER BY id")]


# ── Outcome of a turn, from the next move ────────────────────────────────────

def _prev(said="put on something relaxing", asked=0, at=0.0):
    return {"at": at, "said": said, "understood": said, "asked": asked}


@pytest.mark.parametrize("message,asked,expected", [
    ("No.", 1, "ok"),                                   # an answer to ARYA's question, never a correction
    ("No, the Gmail one.", 1, "ok"),
    ("No, I meant play lofi beats", 0, "corrected"),
    ("that's wrong", 0, "corrected"),
    ("No.", 0, "corrected"),
    ("It didn't work.", 1, "complained"),
    ("That wasn't for you.", 0, "not_for_me"),
    ("What's the weather in Berlin?", 0, "ok"),
    ("put on something relaxing please", 0, "rephrased"),
])
def test_outcome(message, asked, expected):
    assert L.outcome(_prev(asked=asked), message, now=10.0)[0] == expected


def test_outcome_after_a_long_pause_is_fine():
    assert L.outcome(_prev(), "No.", now=L.RECENT_S + 1)[0] == "ok"


def test_pending_confirmation_answer_is_not_a_correction():
    assert L.outcome(_prev(), "No.", now=5.0, pending=True)[0] == "ok"


# ── Meaning lessons ──────────────────────────────────────────────────────────

def test_meaning_from_correction_needs_matching_initials():
    assert L.meaning_from_correction("MCP.", "No, I'm speaking of model context protocol.") == \
        ("MCP", "model context protocol")
    assert L.meaning_from_correction("the MCP and it's integrated.", "No, I mean the Model Context Protocol") == \
        ("MCP", "Model Context Protocol")
    assert L.meaning_from_correction("MCP.", "No, I'm speaking of the master plan.") is None
    assert L.meaning_from_correction("open the PDF", "No, I meant the other one") is None


@pytest.mark.parametrize("message,term,meaning", [
    ("When I say NICOS I mean the neutron instrument control system", "NICOS",
     "neutron instrument control system"),
    ("By FZJ I mean Forschungszentrum Jülich.", "FZJ", "Forschungszentrum Jülich"),
    ("Remember that PTZ stands for pan tilt zoom", "PTZ", "pan tilt zoom"),
    ("JCNS stands for Jülich Centre for Neutron Science", "JCNS", "Jülich Centre for Neutron Science"),
])
def test_definition(message, term, meaning):
    assert L.definition(message) == (term, meaning)


@pytest.mark.parametrize("message", ["what does MCP stand for?", "The red light means stop", "I mean it"])
def test_not_a_definition(message):
    assert L.definition(message) is None


def test_corrected_meaning_is_kept_and_reaches_the_model():
    clock = Clock()
    turn(clock, "MCP.", "model", "Let's brainstorm your Master of Computer Programming phase. What's the goal?")
    obs, _, _ = turn(clock, "No, I'm speaking of model context protocol.", "model")
    assert obs.ack == "Got it, MCP means model context protocol. I'll remember that."
    block = L.prompt_block("how do I write an mcp server?")
    assert '"MCP" means model context protocol' in block
    assert L.prompt_block("how do I write an MCPX server?") == ""
    assert L.prompt_block("what's the weather?") == ""


def test_taught_meaning_by_voice_and_forgotten():
    assert L.handle("When I say NICOS I mean the neutron instrument control system") == \
        "Got it: when you say NICOS, you mean neutron instrument control system."
    assert "neutron instrument control system" in L.prompt_block("restart nicos please")
    assert L.handle("forget what NICOS means") == "Okay, I've forgotten what NICOS means."
    assert L.prompt_block("restart nicos please") == ""


# ── Redo lessons ─────────────────────────────────────────────────────────────

@pytest.fixture
def commands(monkeypatch):
    from arya.core import addressee
    monkeypatch.setattr(addressee, "quick_verdict", lambda text, pending_confirmation=False: text.startswith("play"))


def test_fix_after_a_correction_becomes_a_lesson_and_is_used(commands):
    clock = Clock()
    turn(clock, "put on something relaxing", "model", "Maybe a walk would help.")
    obs, msg, _ = turn(clock, "No, I meant play lofi beats on YouTube Music", "browser", "Opening lofi beats.")
    assert obs.redo == msg == "play lofi beats on YouTube Music"          # run the command right away
    turn(clock, "thanks", "model", "You're welcome.")                     # the fix worked: the pair becomes a lesson
    rows = lessons_rows()
    assert [(r["kind"], r["trig"], r["target"], r["route"], r["status"]) for r in rows] == [
        ("redo", "put on something relaxing", "play lofi beats on YouTube Music", "browser", "active")]
    _, msg, lesson_id = turn(clock, "put on something relaxing", "browser", step=3600)    # the next evening
    assert (msg, lesson_id) == ("play lofi beats on YouTube Music", rows[0]["id"])
    turn(clock, "what's the time?", "time")
    assert lessons_rows()[0]["worked"] == 1 and lessons_rows()[0]["applied"] == 1


def test_a_failed_fix_teaches_nothing(commands):
    clock = Clock()
    turn(clock, "put on something relaxing", "model")
    turn(clock, "No, I meant play lofi beats on YouTube Music", "browser")
    turn(clock, "it didn't work", "retried after 'it didn't work'")
    assert lessons_rows() == []


def test_numbers_must_match():
    clock = Clock()
    turn(clock, "start a focus block of one hour", "model")
    turn(clock, "it didn't work", "model")
    turn(clock, "set a timer for one hour", "alarms", "Timer set for one hour.")
    turn(clock, "thanks", "model")
    assert lessons_rows() == []                       # the complaint itself is not a fix
    clock2 = Clock()
    clock2.t = clock.t + 3600
    turn(clock2, "start a focus block of one hour", "model")
    turn(clock2, "No. Set a timer for one hour", "alarms", "Timer set for one hour.")
    turn(clock2, "thanks", "model")
    rows = lessons_rows()
    assert len(rows) == 1 and rows[0]["route"] == "alarms"
    assert L.rewrite("start a focus block of two hours") is None             # other numbers: not this lesson
    assert L.rewrite("start a focus block of one hour")[1] == "No. Set a timer for one hour"


def test_unsafe_routes_are_never_learned():
    clock = Clock()
    turn(clock, "clean up my desktop now", "model")
    turn(clock, "No, move the files on my desktop into folders", "file agent")
    turn(clock, "thanks", "model")
    assert lessons_rows() == []


def test_a_lesson_may_not_steal_a_benchmark_sentence(monkeypatch):
    monkeypatch.setattr(L, "_bench_sentences", lambda: [("put on something relaxing", "model")])
    clock = Clock()
    turn(clock, "put on something relaxing", "model")
    turn(clock, "No, play lofi beats on YouTube Music", "browser")
    turn(clock, "thanks", "model")
    assert lessons_rows() == []


def test_answering_arya_question_teaches_nothing():
    clock = Clock()
    turn(clock, "switch to the tab", "browser", "Which tab?")
    turn(clock, "No, the Gmail one", "browser", "Switched to Gmail.")
    turn(clock, "thanks", "model")
    assert lessons_rows() == []


def test_a_silent_rephrase_must_happen_twice():
    clock = Clock()
    for _ in range(2):
        turn(clock, "put some music on for me", "model", "What kind of music?.", step=3600)
        turn(clock, "put some music on for me now please play", "music", "Playing.")
        turn(clock, "thanks", "model")
        if _ == 0:
            assert [r["status"] for r in lessons_rows()] == ["candidate"]
    assert [(r["status"], r["seen"]) for r in lessons_rows()] == [("active", 2)]


def test_a_misfiring_lesson_retires_itself(commands):
    clock = Clock()
    turn(clock, "put on something relaxing", "model")
    turn(clock, "No, I meant play lofi beats on YouTube Music", "browser")
    turn(clock, "thanks", "model")
    for _ in range(2):
        turn(clock, "put on something relaxing", "browser", step=3600)
        turn(clock, "No, that's wrong", "model")
    assert lessons_rows()[0]["status"] == "retired"
    assert L.rewrite("put on something relaxing") is None


def test_side_talk_turns_teach_nothing(commands, monkeypatch):
    from arya.core import addressee
    clock = Clock()
    turn(clock, "put on something relaxing", "model")
    monkeypatch.setattr(addressee, "origin", {"source": "follow:model", "p": None})    # the 3B judge let it in
    turn(clock, "No, I meant play lofi beats on YouTube Music", "browser")
    turn(clock, "thanks", "model")
    assert lessons_rows() == []


# ── Voice and report ─────────────────────────────────────────────────────────

def test_voice_list_and_forget(commands):
    assert L.handle("what have you learned from your mistakes?").startswith("Nothing yet.")
    L.handle("When I say NICOS I mean the neutron instrument control system")
    clock = Clock()
    turn(clock, "put on something relaxing", "model")
    turn(clock, "No, I meant play lofi beats on YouTube Music", "browser")
    turn(clock, "thanks", "model")
    listing = L.handle("What have you learned from your mistakes?")
    assert listing.startswith("I've learned 2 lessons from my mistakes: 1, when you say NICOS")
    assert '2, "put on something relaxing" means: play lofi beats' in listing
    assert L.handle("forget lesson 2").startswith('Forgotten: "put on something relaxing"')
    assert L.handle("forget lesson 7") == "I only have 1 lessons."
    assert L.handle("forget that lesson").startswith("Forgotten: when you say NICOS")
    assert L.handle("show me your lessons").startswith("Nothing yet.")


def test_stats_count_repeat_mistakes():
    clock = Clock()
    for _ in range(2):
        turn(clock, "open the lab calendar", "model", step=3600)
        turn(clock, "it didn't work", "model")
    s = L.stats(now=clock.t + 10)
    assert (s["failures"], s["repeats"]) == (2, 1)
    assert "1 of them repeated an earlier mistake" in L.handle("how often do you repeat mistakes?")


def test_off_switch():
    L.ENABLED = False
    assert L.observe("No, I meant play music") == L.Observation()
    assert L.rewrite("put on something relaxing") is None
    assert L.prompt_block("tell me about MCP") == ""


# ── Wired into the turn (arya/core/llm.py) ───────────────────────────────────

def test_turn_wrapper_acknowledges_and_records(monkeypatch):
    import arya.core.llm as llm
    seen = []

    async def pipeline(message):
        seen.append(message)
        llm._instant("model" if "MCP" in message or "protocol" in message else "browser")
        yield "Answer."
    monkeypatch.setattr(llm, "_turn_pipeline", pipeline)

    async def say(text):
        return " ".join([s async for s in llm.stream_with_tools(text)])
    asyncio.run(say("MCP."))
    out = asyncio.run(say("No, I'm speaking of model context protocol."))
    assert out == "Got it, MCP means model context protocol. I'll remember that. Answer."
    with L._db() as c:
        assert [r["said"] for r in c.execute("SELECT said FROM turns ORDER BY id")] == \
            ["MCP.", "No, I'm speaking of model context protocol."]
