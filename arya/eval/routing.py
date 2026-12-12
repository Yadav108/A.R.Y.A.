"""
Routing benchmark (roadmap C1): does each spoken command reach the right part of ARYA?

    python -m arya.eval --routes          # just the routes (a few seconds, no model needed)
    python -m arya.eval                   # golden questions, then the routes

Each entry in routes.yaml says what you'd say and which handler must answer it ("browser",
"calendar", "study mode", … or "model" for questions that must NOT be caught by a handler). Optional:
`reply` (a piece of the answer), `action` (what ARYA must have done) and `addressed: true` (ARYA's
"is this for me?" rules must accept it without asking the model).

Everything with side effects is replaced by a recorder: no keys are pressed, no tabs or links opened,
no windows moved, no timers started, no mail fetched, no screenshot taken. History, exams, events and
study sessions go to a throwaway database (set up by arya.eval before ARYA is imported).
"""
from __future__ import annotations

import asyncio
import contextlib
import io
import os
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent


class Recorder:
    def __init__(self) -> None:
        self.actions: list[str] = []

    def add(self, kind: str, *args):
        self.actions.append(kind)
        return args


def _sandbox(rec: Recorder) -> None:
    """Replace every side effect with the recorder (module attributes, for the whole run)."""
    import arya.core.llm as llm
    import arya.core.llm_local as llm_local
    import arya.tools.os_tools as os_tools
    from arya.core import audit
    from arya.study import session
    from arya.tools import agenda, browser, file_agent, media, music, productivity, screen, windows

    tmp = Path(tempfile.mkdtemp(prefix="arya_routes_"))
    audit.LOG_DIR, audit.LOG_FILE = tmp, tmp / "actions.log"
    from arya.core import modes
    from arya.tools import tasks
    modes.use_memory("default")                      # mode switches stay in memory; your saved mode is untouched
    tasks.DB_OVERRIDE = tmp / "tasks.db"             # to-dos go to a scratch database
    from arya.core import activity
    activity.DB_OVERRIDE = tmp / "activity.db"       # "remind me when I'm back" too
    from arya.server import phone
    phone.EVENTS_FILE = tmp / "phone_events.jsonl"   # "ring my phone" must not reach the real phone app
    phone._state = phone._State()
    from arya.core import capture
    capture.DB_OVERRIDE = tmp / "inbox.db"           # captures and voice notes: a scratch inbox
    from arya.memory import lessons
    lessons.DB_OVERRIDE = tmp / "lessons.db"         # "when I say X I mean Y" must not teach your real ARYA
    from arya.tools import notes as _notes

    async def fake_note(content, tag="general"):
        rec.add("save_note")
        return "Saved."
    _notes.save_note = fake_note                     # nothing lands in your real notes

    class FakeMic:                                   # "record a voice note": no real microphone
        _on = False

        def start_note(self):
            FakeMic._on = True

        def recording_note(self):
            return FakeMic._on

        def stop_note(self):
            FakeMic._on = False
            return None
    capture.set_engine(FakeMic())
    agenda.ICS_DIR = tmp / "calendar"
    file_agent._undo_file = lambda: tmp / "tidy-undo.json"
    for key in ("ARYA_MAIL_HOST", "ARYA_MAIL_USER", "ARYA_MAIL_PASSWORD", "ARYA_FOCUS_MUSIC_URL"):
        os.environ.pop(key, None)

    browser._chrome_window = lambda: 1
    browser._focus = lambda hwnd: True
    browser._press = lambda *keys: rec.add("keys")
    browser._type = lambda text: None                  # typing into Chrome's tab search: never for real
    browser._foreground = lambda: 2                     # the tab-search popup "is open" (never the real screen)
    browser._is_chrome = lambda hwnd: True
    browser._wait_for = lambda test, seconds: 2
    from arya.tools import remote
    remote._lock = lambda: rec.add("lock")             # never lock or sleep the laptop during a benchmark
    remote._suspend = lambda: rec.add("sleep")
    remote.schedule_sleep = lambda seconds: rec.add("sleep")

    async def first_video(q):
        return "VIDEOID0000"
    browser.first_video = first_video

    async def open_url(url):
        rec.add("open_url")
        return f"Opened {url}"

    async def open_app(name):
        rec.add("open_app")
        return f"Opened {name}"
    os_tools.open_url, os_tools.open_app = open_url, open_app
    os.startfile = lambda *a, **k: rec.add("startfile")
    session.open_folder = lambda path: rec.add("open_folder")

    windows._app_windows = lambda app: [1]
    windows._foreground = lambda: 1
    windows._show = lambda hwnds, mode: rec.add("window")
    windows._show_desktop = lambda: rec.add("desktop")
    media._press = lambda vk, times=1: rec.add("media_key")

    async def no_media():
        raise RuntimeError("no media session in the routing run")
    music._manager = no_media

    async def pomodoro(sessions=1, label="Study"):
        rec.add("pomodoro")
        return "Pomodoro started"

    async def cancel_timer(label=None):
        rec.add("cancel_timer")
        return "Cancelled"
    productivity.pomodoro, productivity.cancel_timer = pomodoro, cancel_timer

    def register(kind, label, seconds, coro, row_id=None):          # the mock-exam clock: recorded, not run
        coro.close()
        rec.add("set_timer")
        import types
        return types.SimpleNamespace(task=types.SimpleNamespace(cancel=lambda: None))
    productivity._register = register
    screen.capture = lambda: None
    from arya.eda import kicad, projects as eda
    kicad.projects_dir = lambda: tmp / "kicad"      # board projects in a scratch folder
    kicad._new_board = lambda path: path.write_text("(kicad_pcb)", encoding="utf-8")

    def fake_cli(*args):                               # never run KiCad during a benchmark
        rec.add("kicad")
        out = Path(args[args.index("-o") + 1]) if "-o" in args else None
        if out is not None and out.suffix == ".json":
            out.write_text('{"sheets": [], "violations": []}', encoding="utf-8")
    kicad._cli = fake_cli
    eda._state.update(active=None, loaded=True)
    from arya.tools import webcam

    def fake_grab():                                 # never switch the real camera on
        rec.add("webcam")
        raise RuntimeError("busy")
    webcam.grab = fake_grab

    # The model is not under test here: a stub that answers instantly, so a mis-route shows up as "model".
    async def stream_tokens(model, messages, max_tokens=None):
        yield "Model answer."

    async def tool_pipeline(*a, **k):
        return "Tool answer."

    async def complete(*a, **k):
        import types
        return types.SimpleNamespace(content="Model answer.", tool_calls=None)

    async def chat_local(*a, **k):
        return {"content": "Model answer."}
    llm._stream_tokens, llm._tool_pipeline, llm._complete = stream_tokens, tool_pipeline, complete
    llm_local.chat_local = chat_local
    llm.set_artifact_sink(lambda kind, payload: None)


def _reset() -> None:
    import arya.core.llm as llm
    from arya.core import policy
    from arya.study import practice, tutor
    from arya.tools import screen

    from arya.tools import browser

    from arya.study import mock_exam

    from arya.tools import alarms

    policy.cancel_pending()
    from arya.core import quiet
    quiet.end()                                        # one test sentence's meeting mode doesn't carry over
    browser._awaiting_song_until = 0.0
    alarms._slot = None
    mock_exam._exam = None
    practice._quiz = None
    tutor._session = None
    llm._last_exercise["until"] = 0.0
    screen._context.update(text="", until=0.0)


def route_of(output: str) -> str:
    from arya.report import _ROUTES

    for line in output.splitlines():
        for pattern, name in _ROUTES:
            m = pattern.match(line.strip())
            if m:
                return name(m)
    return "(none)"


async def _turn(text: str) -> tuple[str, str]:
    import arya.core.llm as llm

    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        reply = "".join([s async for s in llm.stream_with_tools(text)])
    return route_of(buf.getvalue()), reply


def run(verbose: bool = False) -> tuple[int, int, list[str]]:
    import yaml

    from arya.core import addressee

    from arya.core.embedder import load_embedder
    from arya.knowledge import library

    load_embedder()                                    # warm like the running app: a cold library lookup
    library.relevant("warm up")                        # takes ~12 s and would hit the handlers' timeouts
    rec = Recorder()
    _sandbox(rec)
    items = yaml.safe_load((HERE / "routes.yaml").read_text(encoding="utf-8"))["routes"]
    passed, failures = 0, []
    for i, item in enumerate(items, 1):
        _reset()
        rec.actions.clear()
        say = item["say"]
        try:
            route, reply = asyncio.run(_turn(say))
        except Exception as exc:
            route, reply = "(error)", f"{type(exc).__name__}: {exc}"
        problems = []
        expected = item["route"]
        if expected == "model" and route in ("model", "model + tools"):
            expected = route                                   # "not a handler": either model path is right
        if route != expected:
            problems.append(f"went to {route!r}, expected {item['route']!r}")
        if item.get("reply") and item["reply"].lower() not in reply.lower():
            problems.append(f"reply lacks {item['reply']!r}")
        if item.get("action") and item["action"] not in rec.actions:
            problems.append(f"no {item['action']} action (did: {rec.actions or 'nothing'})")
        if item.get("addressed") and addressee.quick_verdict(say) is not True:
            problems.append("ARYA's rules don't treat it as a command for ARYA")
        ok = not problems
        passed += ok
        line = f"{i:3}. {'PASS' if ok else 'FAIL'}  {say[:55]:55}  → {route}"
        if not ok:
            failures.append(f"{say!r}: " + "; ".join(problems))
            line += "  — " + "; ".join(problems)
        if verbose or not ok:
            print(line + (f"\n        {reply[:150]}" if verbose else ""))
    _reset()
    return passed, len(items), failures


def _sandbox_files() -> None:
    """Downloads / Desktop / Documents for the dialogue benchmark: a scratch tree with known files."""
    from arya.tools import file_agent
    tmp = Path(tempfile.mkdtemp(prefix="arya_dialogue_files_"))
    folders = {name: tmp / name.capitalize() for name in ("downloads", "desktop", "documents")}
    for p in folders.values():
        p.mkdir()
    (folders["downloads"] / "NICOS_MCP_Phase1_Plan.docx").write_text("plan", encoding="utf-8")
    (folders["downloads"] / "Dynamics Ex Solutions.pdf").write_text("pdf", encoding="utf-8")
    (folders["documents"] / "Lab report draft.docx").write_text("draft", encoding="utf-8")
    file_agent._folders = lambda: folders
    # The scratch tree is in %TEMP% (under AppData, which the policy rightly refuses): allow only this tree.
    from arya.core import policy
    real_check = policy.check_path

    def check_path(p, *a, **k):
        return Path(p) if tmp in Path(p).resolve().parents or Path(p).resolve() == tmp else real_check(p, *a, **k)
    policy.check_path = check_path


def run_dialogues(verbose: bool = False) -> tuple[int, int, list[str]]:
    """Each dialogue in dialogues.yaml in order, without a reset between its turns. A turn passes when the right
    part of ARYA answered, did the right thing and said the right piece."""
    import yaml

    from arya.core.embedder import load_embedder

    load_embedder()
    rec = Recorder()
    _sandbox(rec)
    _sandbox_files()
    items = yaml.safe_load((HERE / "dialogues.yaml").read_text(encoding="utf-8"))["dialogues"]
    passed = total = 0
    failures: list[str] = []
    for d in items:
        _reset()
        try:
            from arya.core import dialogue
            dialogue.reset()
        except ImportError:
            pass
        print(f"  {d['name']}")
        for turn in d["turns"]:
            rec.actions.clear()
            say = turn["say"]
            try:
                route, reply = asyncio.run(_turn(say))
            except Exception as exc:
                route, reply = "(error)", f"{type(exc).__name__}: {exc}"
            problems = []
            expected = turn.get("route")
            if expected == "model" and route in ("model", "model + tools"):
                expected = route
            if expected and route != expected:
                problems.append(f"went to {route!r}, expected {turn['route']!r}")
            if turn.get("reply") and turn["reply"].lower() not in reply.lower():
                problems.append(f"reply lacks {turn['reply']!r}")
            if turn.get("action") and turn["action"] not in rec.actions:
                problems.append(f"no {turn['action']} (did: {rec.actions or 'nothing'})")
            total += 1
            passed += not problems
            mark = "PASS" if not problems else "FAIL"
            print(f"    {mark}  {say[:50]:50} → {route}" + ("  — " + "; ".join(problems) if problems else "")
                  + (f"\n          {reply[:140]}" if verbose else ""))
            if problems:
                failures.append(f"{d['name']}: {say!r}: " + "; ".join(problems))
    _reset()
    return passed, total, failures


def run_lessons(db, verbose: bool = False) -> tuple[int, int, list[str]]:
    """Every active lesson in your lessons.db (a copy; the real one is never written) as a test: a redo lesson's
    trigger must now reach the route that fixed it, and a meaning must reach the model's instructions."""
    import shutil
    import sqlite3

    from arya.core.embedder import load_embedder
    from arya.memory import lessons

    if db is None or not Path(db).exists():
        return 0, 0, []
    copy = Path(tempfile.mkdtemp(prefix="arya_lessons_")) / "lessons.db"
    shutil.copy(db, copy)
    with sqlite3.connect(copy) as c:
        c.row_factory = sqlite3.Row
        rows = c.execute("SELECT * FROM lessons WHERE status='active' ORDER BY id").fetchall()
    if not rows:
        return 0, 0, []
    load_embedder()
    rec = Recorder()
    _sandbox(rec)
    lessons.DB_OVERRIDE, lessons.ENABLED = copy, True
    passed, failures = 0, []
    try:
        for r in rows:
            _reset()
            if r["kind"] == "meaning":
                ok = r["target"] in lessons.prompt_block(f"tell me about {r['trig']}")
                got = "in the instructions" if ok else "missing from the instructions"
            else:
                try:
                    got, _ = asyncio.run(_turn(r["trig"]))
                except Exception as exc:
                    got = f"(error) {type(exc).__name__}"
                ok = got == r["route"]
            passed += ok
            line = f"{r['id']:4}. {'PASS' if ok else 'FAIL'}  {r['trig'][:50]:50} → {got}"
            if not ok:
                failures.append(f"lesson {r['id']} {r['trig']!r}: {got}, expected {r['route'] or r['target']}")
            if verbose or not ok:
                print(line)
    finally:
        lessons.ENABLED = False
        _reset()
    return passed, len(rows), failures
