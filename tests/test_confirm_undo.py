"""Confirmation gate (arya/core/confirm.py) and undo stack (arya/core/undo.py), alone and wired into ARYA."""
import asyncio
import struct
import threading
import uuid
from pathlib import Path

import pytest

from arya.core import confirm, llm, policy, undo
from arya.core import tool_registry as tr


@pytest.fixture(autouse=True)
def _clean():
    confirm.cancel()
    undo.clear()
    yield
    confirm.cancel()
    undo.clear()


def _say(message):
    async def turn():
        return "".join([s async for s in llm.stream_with_tools(message)])
    return asyncio.run(turn())


@pytest.fixture
def folder():
    root = Path(__file__).parent / "_tmp_files" / uuid.uuid4().hex[:8]
    root.mkdir(parents=True)
    yield root
    import shutil
    shutil.rmtree(root, ignore_errors=True)


# ── confirm.py ────────────────────────────────────────────────────────────────

def test_parked_action_runs_only_after_resolve_true():
    ran = []
    question = confirm.request("shutdown_pc", "shut down the PC", "Shut down the PC? Say yes or no.",
                               lambda: ran.append(1) or "Shutting down.")
    assert question == "Shut down the PC? Say yes or no." and ran == [] and confirm.has_pending()
    assert asyncio.run(confirm.resolve(False)) == "Okay, I won't." and ran == []
    assert not confirm.has_pending()
    assert asyncio.run(confirm.resolve(True)) is None and ran == []          # nothing waiting any more

    confirm.request("shutdown_pc", "shut down the PC", "Shut down?", lambda: ran.append(1) or "Shutting down.")
    assert asyncio.run(confirm.resolve(True)) == "Shutting down." and ran == [1]


def test_expired_request_cannot_be_resolved(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(confirm, "_clock", lambda: now[0])
    ran = []
    confirm.request("shutdown_pc", "shut down", "Shut down?", lambda: ran.append(1))
    now[0] += confirm.TTL_S + 1
    assert not confirm.has_pending()
    assert asyncio.run(confirm.resolve(True)) is None and ran == []
    assert confirm.asked_recently()                     # so ARYA can say "that timed out" instead of nothing


def test_a_new_request_replaces_the_old_one_and_says_so():
    ran = []
    confirm.request("close_app", "close Spotify", "Close Spotify?", lambda: ran.append("spotify"))
    second = confirm.request("delete_file", "delete notes.txt", "Delete notes.txt?", lambda: ran.append("notes"))
    assert second == "I've dropped the earlier question about close Spotify. Delete notes.txt?"
    asyncio.run(confirm.resolve(True))
    assert ran == ["notes"]                             # the replaced action never runs


def test_replacing_an_offer_needs_no_note():
    confirm.request("ask_cloud", "", "Ask the cloud?", None)
    assert confirm.request("close_app", "close Spotify", "Close Spotify?", lambda: None) == "Close Spotify?"


def test_plain_function_runs_in_a_worker_thread_not_the_event_loop():
    seen = []
    confirm.request("x", "x", "X?", lambda: seen.append(threading.current_thread().name) or "ok")
    main = threading.current_thread().name
    assert asyncio.run(confirm.resolve(True)) == "ok" and seen and seen[0] != main


def test_policy_reads_and_clears_the_same_slot():
    policy.offer("ask_cloud", {"question": "q"}, "Ask the cloud?")
    assert policy.has_pending() and policy._state.pending.tool == "ask_cloud"
    policy._state.pending = None
    assert not confirm.has_pending()
    with pytest.raises(ValueError):
        policy._state.pending = confirm.Pending("x", {}, "?")


# ── The gate inside ARYA ──────────────────────────────────────────────────────

@pytest.fixture
def shutdown_tool(monkeypatch):
    """A registry with one irreversible tool that only its danger tier (not policy's own lists) marks."""
    ran = []

    def shutdown_pc(args):
        ran.append(dict(args))
        return "Shutting down."
    rec, _ = tr.validate({"name": "shutdown_pc", "description": "Shut down the PC.", "handler": shutdown_pc,
                          "danger": "irreversible"})
    from arya.tools import registry
    monkeypatch.setattr(registry, "get", lambda: tr.ToolRegistry([rec]))
    return ran


def test_irreversible_tool_never_runs_on_the_models_say_so(shutdown_tool):
    async def model_calls():
        policy.begin_turn("shut it down")
        return await llm._execute_tool("shutdown_pc", {"confirmed": True, "user_said_yes": "yes"})
    with pytest.raises(policy.ConfirmationRequired):
        asyncio.run(model_calls())
    assert shutdown_tool == [] and confirm.has_pending()
    assert asyncio.run(confirm.resolve(False)) == "Okay, I won't." and shutdown_tool == []


def test_irreversible_tool_runs_after_the_users_yes(shutdown_tool):
    async def model_calls():
        policy.begin_turn("shut it down")
        await llm._execute_tool("shutdown_pc", {})
    with pytest.raises(policy.ConfirmationRequired):
        asyncio.run(model_calls())
    p = confirm.take()
    assert asyncio.run(confirm.run(p)) == "Shutting down." and len(shutdown_tool) == 1


def test_spoken_yes_and_no_go_through_the_turn_pipeline(monkeypatch):
    closed = []

    async def fake_close(app_name):
        closed.append(app_name)
        return f"Closed {app_name}."
    from arya.tools import files
    monkeypatch.setattr(files, "close_app", fake_close)

    async def ask():
        policy.begin_turn("close notepad")
        await llm._execute_tool("close_app", {"app_name": "Notepad"})
    with pytest.raises(policy.ConfirmationRequired):
        asyncio.run(ask())
    assert _say("no") == "Okay, I won't." and closed == []

    with pytest.raises(policy.ConfirmationRequired):
        asyncio.run(ask())
    assert "Closed Notepad" in _say("yes") and closed == ["Notepad"]


@pytest.mark.parametrize("tool", ["delete_file", "move_file", "close_app"])
def test_delete_move_and_close_still_ask(tool):
    assert policy.needs_confirmation(tool, {}, cloud_mode=False)


def test_every_irreversible_tool_asks_and_reversible_ones_do_not_unless_listed():
    from arya.tools import registry

    reg = registry.get()
    for name in reg.with_danger("irreversible"):
        assert policy.needs_confirmation(name, {}, cloud_mode=False), name
    for name in reg.with_danger("reversible") - policy.ALWAYS_CONFIRM - policy.SIDE_EFFECTS:
        assert not policy.needs_confirmation(name, {}, cloud_mode=False), name


# ── undo.py ───────────────────────────────────────────────────────────────────

def test_undo_runs_entries_newest_first():
    done = []
    for n in (1, 2, 3):
        undo.push_undo(f"step {n}", lambda n=n: done.append(n))
    assert undo.history() == ["step 3", "step 2", "step 1"]
    replies = [asyncio.run(undo.undo_last()) for _ in range(3)]
    assert done == [3, 2, 1] and replies[0] == "Undone: step 3."
    assert asyncio.run(undo.undo_last()).startswith("There's nothing for me to undo")


def test_undo_keeps_the_last_twenty():
    for n in range(25):
        undo.push_undo(f"step {n}", lambda: None)
    assert len(undo.history()) == undo.MAX_DEPTH == 20 and undo.history()[-1] == "step 5"


def test_failed_undo_is_reported_and_not_retried():
    def broken():
        raise RuntimeError("the file is gone")
    undo.push_undo("first", lambda: "ok")
    undo.push_undo("second", broken)
    assert asyncio.run(undo.undo_last()) == "I couldn't undo second: the file is gone"
    assert undo.peek() == "first"


def test_async_undo_functions_work():
    async def back():
        return "It's back."
    undo.push_undo("thing", back)
    assert asyncio.run(undo.undo_last()) == "Undone: thing. It's back."


def test_undo_that_is_answered_without_the_model():
    undo.push_undo("turn the volume up", lambda: "Volume is down again.")
    assert _say("undo that") == "Undone: turn the volume up. Volume is down again."


# ── Undo hooks in the tools ──────────────────────────────────────────────────

def test_moved_file_can_be_moved_back(folder):
    (folder / "report.txt").write_text("x")
    (folder / "Archive").mkdir()

    async def go():
        return await llm._dispatch_tool("move_file", {"source": str(folder / "report.txt"),
                                                      "destination": str(folder / "Archive")})
    assert asyncio.run(go()).startswith("Moved report.txt")
    assert undo.peek() == "move report.txt to Archive"
    assert asyncio.run(undo.undo_last()) == "Undone: move report.txt to Archive. report.txt is back in " + folder.name + "."
    assert (folder / "report.txt").exists() and not (folder / "Archive" / "report.txt").exists()


def test_deleted_file_is_restored_from_the_recycle_bin(folder, monkeypatch):
    """The Recycle Bin is faked: recycling moves the file to $R…/$I… in a scratch bin folder (Windows format)."""
    from arya.tools import files

    bin_root = folder / "$Recycle.Bin"
    sid = bin_root / "S-1-5-21-test"
    sid.mkdir(parents=True)

    def fake_recycle(path):
        name = "ABC123" + path.suffix
        raw = (str(path) + "\x00").encode("utf-16-le")
        (sid / f"$I{name}").write_bytes(struct.pack("<qqqi", 2, path.stat().st_size, 133_000_000_000_000_000,
                                                    len(raw) // 2) + raw)
        path.replace(sid / f"$R{name}")
    monkeypatch.setattr(files, "_recycle", fake_recycle)
    real_restore = files.restore_from_recycle_bin
    monkeypatch.setattr(files, "restore_from_recycle_bin", lambda p: real_restore(p, bin_root=bin_root))

    target = folder / "old_setup.exe"
    target.write_bytes(b"MZ")
    reply = asyncio.run(llm._dispatch_tool("delete_file", {"path": str(target)}))
    assert reply.startswith("Moved old_setup.exe to the Recycle Bin") and not target.exists()
    assert asyncio.run(undo.undo_last()).startswith("Undone: delete old_setup.exe. old_setup.exe is back")
    assert target.read_bytes() == b"MZ" and not list(sid.iterdir())


def test_recycle_bin_record_reads_both_formats(tmp_path):
    from arya.tools import files

    path = "C:\\Users\\me\\Downloads\\a.pdf"
    v2 = (path + "\x00").encode("utf-16-le")
    (tmp_path / "v2").write_bytes(struct.pack("<qqqi", 2, 10, 7, len(v2) // 2) + v2)
    (tmp_path / "v1").write_bytes(struct.pack("<qqq", 1, 10, 8) + path.encode("utf-16-le").ljust(520, b"\0"))
    assert files._recycle_bin_record(tmp_path / "v2") == (path, 7)
    assert files._recycle_bin_record(tmp_path / "v1") == (path, 8)
    (tmp_path / "junk").write_bytes(b"xx")
    assert files._recycle_bin_record(tmp_path / "junk") is None


def test_clipboard_undo_puts_the_old_text_back(monkeypatch):
    import pyperclip
    board = ["old text"]
    monkeypatch.setattr(pyperclip, "paste", lambda: board[0])
    monkeypatch.setattr(pyperclip, "copy", lambda t: board.__setitem__(0, t))
    asyncio.run(llm._dispatch_tool("set_clipboard", {"text": "new text"}))
    assert board == ["new text"]
    asyncio.run(undo.undo_last())
    assert board == ["old text"]


@pytest.mark.parametrize("action, args, inverse", [
    ("volume_up", {"percent": 20}, ("volume_down", 10)),
    ("pause", {}, ("play", 5)),
    ("mute", {}, ("mute", 5)),
])
def test_media_undo_does_the_opposite(monkeypatch, action, args, inverse):
    from arya.tools import media
    calls = []

    async def fake(action, steps=5):
        calls.append((action, steps))
        return "ok"
    monkeypatch.setattr(media, "media_control", fake)
    asyncio.run(llm._dispatch_tool("media_control", {"action": action, **args}))
    asyncio.run(undo.undo_last())
    assert calls[-1] == inverse


def test_next_track_has_no_undo(monkeypatch):
    from arya.tools import media

    async def fake(action, steps=5):
        return "Next track."
    monkeypatch.setattr(media, "media_control", fake)
    asyncio.run(llm._dispatch_tool("media_control", {"action": "next"}))
    assert not undo.can_undo()


def test_cancelled_timer_comes_back_with_its_time_left():
    from arya.tools import productivity

    async def go():
        await productivity.set_timer(duration_seconds=600, label="tea")
        await llm._dispatch_tool("cancel_timer", {"label": "tea"})
        gone = not productivity._SCHEDULED
        said = await undo.undo_last()
        back = [(i.kind, i.label, round(i.ends_at - __import__("time").time())) for i in productivity._SCHEDULED]
        await productivity.cancel_timer()
        return gone, said, back
    gone, said, back = asyncio.run(go())
    assert gone and said.startswith("Undone: cancel the timer 'tea'")
    assert back and back[0][:2] == ("timer", "tea") and 590 <= back[0][2] <= 600


def test_saved_note_can_be_unsaved(monkeypatch):
    from arya.tools import notes
    monkeypatch.setattr(notes, "_embed_and_store_note", lambda *a: asyncio.sleep(0))

    async def go():
        await llm._dispatch_tool("save_note", {"content": "undo test note xyz"})
        before = await notes.search_notes("undo test note xyz")
        await undo.undo_last()
        after = await notes.search_notes("undo test note xyz")
        return before, after
    before, after = asyncio.run(go())
    assert "undo test note xyz" in before and after.startswith("No notes matching")


def _note_vectors(note_id):
    from arya.memory import database as db
    with db._get_connection() as conn:
        return conn.execute("SELECT COUNT(*) FROM memory_vectors WHERE source_kind = 'note' AND source_id = ?",
                            (note_id,)).fetchone()[0]


def test_unsaving_a_note_forgets_its_vector(monkeypatch):
    # semantic memory must not keep quoting a note "undo that" removed (review of #105)
    import numpy as np
    from arya.core import embedder
    from arya.tools import notes

    async def fake_embed(text):
        return np.ones(384, np.float32) / np.sqrt(384)
    monkeypatch.setattr(embedder, "embed", fake_embed)
    ids = []

    async def go():
        await notes.save_note("vector undo note", on_saved=ids.append)
        for _ in range(5):
            await asyncio.sleep(0)                              # let the background embed finish
        stored = _note_vectors(ids[0])
        return stored, await notes.delete_note(ids[0])        # what the save_note undo calls
    stored, deleted = asyncio.run(go())
    assert stored == 1 and deleted == f"Note {ids[0]} deleted." and _note_vectors(ids[0]) == 0
    # undone while still being embedded: the vector written afterwards is dropped again
    asyncio.run(notes._embed_and_store_note(ids[0], "vector undo note", "general"))
    assert _note_vectors(ids[0]) == 0


def test_undo_of_a_note_that_is_already_gone(monkeypatch):
    from arya.tools import notes
    monkeypatch.setattr(notes, "_embed_and_store_note", lambda *a: asyncio.sleep(0))

    async def go():
        await llm._dispatch_tool("save_note", {"content": "gone already note"})
        await notes.delete_note(int(await _last_note_id()))
        return await undo.undo_last()
    undo.clear()
    assert asyncio.run(go()).endswith("The note was already gone.")


async def _last_note_id():
    from arya.tools import notes
    with notes._get_connection() as conn:
        return conn.execute("SELECT MAX(id) FROM research_notes").fetchone()[0]


def test_undo_is_blocked_from_the_phone():
    assert "undo_last" in policy.REMOTE_BLOCKED
