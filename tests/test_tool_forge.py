"""Phase 6: tools ARYA writes for itself (arya/core/tool_forge.py). The static checks, the separate process with
its limits, the pending -> yes -> approved path through the confirmation gate, undo, the hash check, loading at
startup, and that none of it exists unless ARYA_SELF_TOOLS=1. Generated tools run in real child processes."""
from __future__ import annotations

import asyncio
import json
import shutil

import pytest

from arya.core import confirm, policy, tool_forge as F, undo
from arya.core.tool_registry import ToolRegistry
from arya.tools import registry

GOOD = '''"""UK shoe size to EU."""
import math


def shoe_size_eu(args):
    uk = float(args["uk"])
    return f"EU {math.floor((uk + 33.5) * 2) / 2}"
'''
PARAMS = {"type": "object", "properties": {"uk": {"type": "number"}}, "required": ["uk"]}


def writer_reply(code, inputs=None, example=None):
    text = f"```python\n{code}```\n"
    if inputs is not None:
        text += f"INPUTS: {json.dumps(inputs)}\n"
    if example is not None:
        text += f"EXAMPLE: {json.dumps(example)}\n"
    return text


class Writer:
    """Stands in for the model that writes the code: returns the scripted replies in turn, records the asks."""

    def __init__(self, *replies):
        self.replies, self.asked = list(replies), []

    async def __call__(self, name, task, feedback):
        self.asked.append((name, task, feedback))
        return self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]


@pytest.fixture
def forge(tmp_path, monkeypatch):
    monkeypatch.setenv("ARYA_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("ARYA_SELF_TOOLS", "1")
    monkeypatch.setattr(F, "_ask_writer", Writer(writer_reply(GOOD, {"uk": "number"}, {"uk": 9})))
    undo.clear()
    policy.cancel_pending()
    yield tmp_path
    for name in ("shoe_size_eu", "word_count"):
        registry.get().remove(name)
    undo.clear()
    policy.cancel_pending()


def call(name, args, **ctx):
    return asyncio.run(registry.get().call(name, args, {"request": "make yourself a shoe size tool", "remote": False,
                                                        "emit_artifact": None, "set_spoken": None, **ctx}))


def propose_and_accept():
    shown = []
    with pytest.raises(policy.ConfirmationRequired) as ask:
        call("propose_tool", {"name": "shoe_size_eu", "task": "convert a UK shoe size to EU"},
             emit_artifact=lambda kind, payload: shown.append(payload))
    pending = policy.take_pending()
    return ask.value.question, shown, pending, asyncio.run(confirm.run(pending))


# ── static checks ─────────────────────────────────────────────────────────────

def test_good_code_passes():
    assert F.check_code("shoe_size_eu", GOOD) == []


@pytest.mark.parametrize("code, why", [
    ("import os\ndef t_x(a): return 1", "importing os"),
    ("import subprocess\ndef t_x(a): return 1", "importing subprocess"),
    ("from pathlib import Path\ndef t_x(a): return 1", "importing from pathlib"),
    ("import re\ndef t_x(a): return re.enum.sys", "isn't allowed"),
    ("import calendar\ndef t_x(a): return calendar.sys.modules", "sys (reached through calendar)"),
    ("from calendar import sys\ndef t_x(a): return 1", "importing sys"),
    ("from json import *\ndef t_x(a): return 1", "import *"),
    ("def t_x(a): return ().__class__", ".__class__"),
    ("def t_x(a): return (lambda: 0).__globals__", ".__globals__"),
    ("def t_x(a):\n    g = (i for i in [])\n    return g.gi_frame.f_globals", ".gi_frame"),
    ("def t_x(a): return '{0.x}'.format(a)", ".format"),
    ("def t_x(a): return getattr(a, 'x')", "getattr"),
    ("def t_x(a): return eval('1+1')", "eval"),
    ("def t_x(a): return open('f').read()", "open"),
    ("def t_x(a): return type(a)", "type"),
    ("def t_x(a): return a['__builtins__']", "'__'"),
    ("def t_x(a): return _x", "names starting with _"),
    ("import json\ndef t_x(a):\n    j = json\n    return j", "not the module json itself"),
    ("async def t_x(a): return 1", "async"),
    ("print('hi')\ndef t_x(a): return 1", "nothing may run at the top level"),
    ("import typing\ndef t_x(a): return 1", "importing typing"),
    ("def other(a): return 1", "must define def t_x"),
    ("def t_x(a, b): return 1", "only require one parameter"),
    ("def t_x(: return 1", "syntax error"),
])
def test_bad_code_is_refused(code, why):
    problems = F.check_code("t_x", code)
    assert problems and any(why in p for p in problems), problems


def test_bad_names_and_size():
    assert "lower_snake_case" in F.check_code("Bad Name", GOOD)[0]
    assert "too long" in F.check_code("t_x", "x = 1\n" * 400 + "def t_x(a): return 1")[0]


def test_every_module_an_allowed_module_exposes_is_allowed_or_caught():
    """No public attribute of an allowed module leads to a module the check wouldn't catch."""
    import importlib
    import types
    for m in F.ALLOWED_MODULES:
        mod = importlib.import_module(m)
        for n in dir(mod):
            obj = getattr(mod, n, None)
            if n.startswith("_") or isinstance(obj, types.ModuleType):
                continue                                       # private: refused; modules: checked by name
            for n2 in dir(obj):
                if not n2.startswith("_") and n2 not in F.BANNED_ATTRS:
                    try:
                        inner = getattr(obj, n2)
                    except Exception:
                        continue
                    assert not isinstance(inner, types.ModuleType) or inner.__name__ in F.ALLOWED_MODULES, \
                        f"{m}.{n}.{n2}"


# ── the separate process ──────────────────────────────────────────────────────

def write(tmp_path, name, code):
    path = tmp_path / f"{name}.py"
    path.write_text(code, encoding="utf-8")
    return path


def test_runs_out_of_process(tmp_path):
    assert F.run_isolated(write(tmp_path, "shoe_size_eu", GOOD), "shoe_size_eu", {"uk": 9}) == "EU 42.5"


def test_timeout_kills_it(tmp_path):
    path = write(tmp_path, "t_loop", "def t_loop(a):\n    while True:\n        pass\n")
    with pytest.raises(F.ForgeError, match="longer than 2 s"):
        F.run_isolated(path, "t_loop", {}, timeout_s=2)


@pytest.mark.parametrize("char", ["é", "\U0001F600"])
def test_long_non_ascii_answer_comes_back_whole(tmp_path, char):
    # 3000 characters escaped as \\uXXXX are 18-36 KB, more than one pipe read (review of #105)
    path = write(tmp_path, "t_long", f"def t_long(a):\n    return {char!r} * 3000\n")
    assert F.run_isolated(path, "t_long", {}) == char * 3000


def test_errors_come_back_as_text(tmp_path):
    path = write(tmp_path, "t_err", "def t_err(a):\n    return 1 / 0\n")
    with pytest.raises(F.ForgeError, match="ZeroDivisionError"):
        F.run_isolated(path, "t_err", {})


def test_runtime_guards_even_without_the_static_check(tmp_path):
    """If code got past the checks, the child still has no open() and can't import os."""
    path = write(tmp_path, "t_raw", "def t_raw(a):\n    return open('x').read()\n")
    with pytest.raises(F.ForgeError, match="NameError"):
        F.run_isolated(path, "t_raw", {})
    path = write(tmp_path, "t_imp", "def t_imp(a):\n    import os\n    return os.getcwd()\n")
    with pytest.raises(F.ForgeError, match="importing 'os' isn't allowed"):
        F.run_isolated(path, "t_imp", {})


def test_print_does_not_break_the_answer(tmp_path):
    path = write(tmp_path, "t_print", "def t_print(a):\n    print('noise ' * 1000)\n    return 'ok'\n")
    assert F.run_isolated(path, "t_print", {}) == "ok"


# ── propose, yes, use, undo ───────────────────────────────────────────────────

def test_off_by_default(monkeypatch):
    monkeypatch.delenv("ARYA_SELF_TOOLS", raising=False)
    declared = {d["function"]["name"] for d in registry.get().declarations()}
    assert not declared & {"propose_tool", "list_my_tools", "remove_tool"}
    monkeypatch.setenv("ARYA_SELF_TOOLS", "1")
    declared = {d["function"]["name"] for d in registry.get().declarations()}
    assert {"propose_tool", "list_my_tools", "remove_tool"} <= declared


def test_propose_asks_then_yes_adds_it(forge):
    question, shown, pending, said = propose_and_accept()
    assert "shoe_size_eu" in question and question.endswith("Say yes or no.") and "EU 42.5" in question
    assert shown[0]["type"] == "code" and "def shoe_size_eu" in shown[0]["code"]
    assert pending.tool == "propose_tool" and pending.run is not None
    assert said.startswith("Added my new tool shoe_size_eu.")
    assert (forge / "tools" / "approved" / "shoe_size_eu.py").exists()
    assert not (forge / "tools" / "_pending" / "shoe_size_eu.py").exists()
    rec = registry.get().get("shoe_size_eu")
    assert rec.danger == "safe" and "(a tool ARYA wrote)" in rec.description
    assert "shoe_size_eu" in {d["function"]["name"] for d in registry.get().declarations()}
    assert call("shoe_size_eu", {"uk": 7}) == "EU 40.5"
    assert "shoe_size_eu" in call("list_my_tools", {})


def test_nothing_is_added_before_the_yes(forge):
    with pytest.raises(policy.ConfirmationRequired):
        call("propose_tool", {"name": "shoe_size_eu", "task": "convert a UK shoe size to EU"})
    assert not registry.get().has("shoe_size_eu")
    assert (forge / "tools" / "_pending" / "shoe_size_eu.py").exists()
    assert "not added" in call("list_my_tools", {})
    assert asyncio.run(confirm.resolve(False)) == "Okay, I won't."
    assert not registry.get().has("shoe_size_eu")


def test_undo_removes_the_new_tool(forge):
    propose_and_accept()
    assert undo.peek() == "add the tool shoe_size_eu"
    asyncio.run(undo.undo_last())
    assert not registry.get().has("shoe_size_eu")
    assert not (forge / "tools" / "approved" / "shoe_size_eu.py").exists()


def test_remove_and_undo_brings_it_back(forge):
    propose_and_accept()
    assert call("remove_tool", {"name": "shoe_size_eu"}) == "Removed my tool shoe_size_eu."
    assert not registry.get().has("shoe_size_eu")
    asyncio.run(undo.undo_last())
    assert call("shoe_size_eu", {"uk": 9}) == "EU 42.5"
    assert "isn't one of the tools I wrote" in call("remove_tool", {"name": "get_weather"})
    assert registry.get().has("get_weather")


def test_an_approved_name_is_not_replaced(forge, monkeypatch):
    # proposing the same name again would overwrite the approved file, and undo would then lose both (review)
    propose_and_accept()
    writer = Writer(writer_reply(GOOD.replace("33.5", "30"), {"uk": "number"}, {"uk": 9}))
    monkeypatch.setattr(F, "_ask_writer", writer)
    reply = call("propose_tool", {"name": "shoe_size_eu", "task": "convert a UK shoe size to EU"})
    assert "already have a tool called shoe_size_eu" in reply and not writer.asked and not policy.has_pending()
    with pytest.raises(F.ForgeError, match="already have a tool"):
        F.propose("shoe_size_eu", "x", PARAMS, GOOD, [{"uk": 9}])
    assert call("shoe_size_eu", {"uk": 9}) == "EU 42.5"


def test_removed_tool_is_not_restored_over_a_newer_one(forge):
    propose_and_accept()
    F.remove("shoe_size_eu", push_undo=False)
    propose_and_accept()                                  # a new version under the same name
    with pytest.raises(F.ForgeError, match="newer tool"):
        F.restore("shoe_size_eu")
    assert (forge / "tools" / "approved" / "shoe_size_eu.py").exists()


def test_a_yes_from_the_phone_does_not_add_a_tool(forge, monkeypatch):
    from arya.core import llm
    monkeypatch.setattr(llm, "save_message", lambda *a, **k: None)
    with pytest.raises(policy.ConfirmationRequired):
        call("propose_tool", {"name": "shoe_size_eu", "task": "convert a UK shoe size to EU"})
    token = policy.remote_turn.set(True)
    try:
        async def run():
            return [s async for s in llm._turn_pipeline("yes")]
        said = " ".join(asyncio.run(run()))
    finally:
        policy.remote_turn.reset(token)
    assert "at the laptop" in said
    assert not registry.get().has("shoe_size_eu") and not policy.has_pending()
    assert not (forge / "tools" / "approved" / "shoe_size_eu.py").exists()


def test_a_changed_file_is_not_run(forge):
    propose_and_accept()
    path = forge / "tools" / "approved" / "shoe_size_eu.py"
    path.write_text(path.read_text(encoding="utf-8").replace("33.5", "0"), encoding="utf-8")
    with pytest.raises(RuntimeError, match="changed after it was checked"):
        call("shoe_size_eu", {"uk": 9})


def test_changed_between_question_and_yes(forge):
    with pytest.raises(policy.ConfirmationRequired):
        call("propose_tool", {"name": "shoe_size_eu", "task": "convert a UK shoe size to EU"})
    pending_file = forge / "tools" / "_pending" / "shoe_size_eu.py"
    pending_file.write_text(pending_file.read_text(encoding="utf-8") + "\n# edited\n", encoding="utf-8")
    said = asyncio.run(confirm.run(policy.take_pending()))
    assert said.startswith("I didn't add the tool") and not registry.get().has("shoe_size_eu")


@pytest.mark.parametrize("args, why", [
    (("get_weather", "x", {}, "def get_weather(a): return 1", [{}]), "built-in tool"),
    (("word_count", "Counts words.", {}, "import os\ndef word_count(a): return 1", [{}]), "importing os"),
    (("word_count", "Counts words.", {}, "def word_count(a): return len(a['text'].split())", []),
     "at least one example"),
    (("word_count", "Counts words.", {}, "def word_count(a): return len(a['text'].split())", [{"txt": "a b"}]),
     "failed: KeyError"),
])
def test_propose_refuses_with_reasons(forge, args, why):
    with pytest.raises(F.ForgeError, match=why):
        F.propose(*args)
    assert not registry.get().has("word_count")


def test_parameters_and_examples_as_json_text(forge):
    p = F.propose("word_count", "Counts words.", json.dumps({"text": {"type": "string"}}),
                  "def word_count(a):\n    return str(len(a['text'].split()))\n",
                  json.dumps([{"text": "one two three"}]))
    meta = json.loads((forge / "tools" / "_pending" / "word_count.json").read_text(encoding="utf-8"))
    assert meta["parameters"]["properties"] == {"text": {"type": "string"}}
    assert meta["tests"] == [{"args": {"text": "one two three"}, "result": "3"}] and p.sha == meta["sha256"]


# ── writing the code ──────────────────────────────────────────────────────────

def test_parse_draft_full_reply():
    d = F.parse_draft("shoe_size_eu", writer_reply(GOOD, {"uk": "number"}, {"uk": 7}))
    assert d.code.startswith('"""UK shoe size') and d.example == {"uk": 7}
    assert d.parameters == {"type": "object", "properties": {"uk": {"type": "number"}}, "required": ["uk"]}


def test_parse_draft_lenient_with_small_model_replies():
    """No fence, a stray name line, no INPUTS/EXAMPLE, INPUTS naming something the code never reads."""
    reply = ("word_count\ndef word_count(args):\n    text = args['text']\n    n = int(args.get('limit', 0))\n"
             "    return str(len(text.split()))\nINPUTS: {\"input_name\": \"string\"}\n")
    d = F.parse_draft("word_count", reply)
    assert d.code.startswith("def word_count")
    assert d.parameters["properties"] == {"text": {"type": "string"}, "limit": {"type": "number"}}
    assert d.example == {"text": "The quick brown fox jumps. It lands.", "limit": 10}


def test_example_values_by_name():
    d = F.parse_draft("bmi", "def bmi(args):\n    return str(float(args['weight_kg']) / float(args['height_cm']))\n")
    assert d.example == {"weight_kg": 70, "height_cm": 175}


def test_writer_gets_the_error_and_tries_again(forge, monkeypatch):
    broken = "def shoe_size_eu(args):\n    return str(math.floor(float(args['uk'])))\n"     # forgot import math
    writer = Writer(writer_reply(broken, {"uk": "number"}, {"uk": 9}), writer_reply(GOOD, {"uk": "number"}, {"uk": 9}))
    monkeypatch.setattr(F, "_ask_writer", writer)
    p = asyncio.run(F.write_tool("shoe_size_eu", "convert a UK shoe size to EU"))
    assert p.tests == [({"uk": 9}, "EU 42.5")] and p.description == "Convert a UK shoe size to EU."
    assert writer.asked[0][2] == "" and "NameError" in writer.asked[1][2] and "import math" not in writer.asked[1][2]


def test_writer_gives_up_after_two_tries(forge, monkeypatch):
    monkeypatch.setattr(F, "_ask_writer", Writer(writer_reply("import os\ndef shoe_size_eu(a): return 1\n")))
    reply = call("propose_tool", {"name": "shoe_size_eu", "task": "convert shoe sizes"})
    assert reply.startswith("I tried to write the tool shoe_size_eu") and "importing os" in reply
    assert len(F._ask_writer.asked) == F.MAX_WRITES and not policy.has_pending()


def test_a_wrong_name_is_not_retried(forge, monkeypatch):
    writer = Writer(writer_reply("def get_weather(a): return 1\n"))
    monkeypatch.setattr(F, "_ask_writer", writer)
    with pytest.raises(F.ForgeError, match="built-in tool"):
        asyncio.run(F.write_tool("get_weather", "say the weather"))
    assert len(writer.asked) == 1


def test_own_tools_count_as_tool_requests(forge):
    from arya.core import llm
    assert not llm._keyword_needs_tool("what is UK size 8 in EU?")
    propose_and_accept()
    assert llm._keyword_needs_tool("what is UK shoe size 8 in EU?")
    assert not llm._keyword_needs_tool("tell me a joke")


@pytest.mark.parametrize("text, expected", [
    ("make yourself a tool that converts a UK shoe size to an EU shoe size",
     ("convert_uk_shoe_size", "converts a UK shoe size to an EU shoe size")),
    ("Hey ARYA, can you write a tool to count the words in a text?", ("count_word_text", "count the words in a text")),
    ("build me a skill for converting miles to km", ("converting_mile_km", "converting miles to km")),
    ("make a tool", None),
    ("how do I make a tool in Python?", None),
    ("what tools do you have", None),
])
def test_direct_route_for_tool_requests(forge, text, expected):
    from arya.core import llm
    assert llm.quick_tool_request(text) == expected


def test_direct_route_off_without_the_setting(monkeypatch):
    from arya.core import llm
    monkeypatch.delenv("ARYA_SELF_TOOLS", raising=False)
    assert llm.quick_tool_request("make yourself a tool that converts shoe sizes") is None


def test_loaded_at_startup_unless_changed_or_off(forge, monkeypatch):
    propose_and_accept()
    registry.get().remove("shoe_size_eu")
    fresh = ToolRegistry()
    assert F.load_approved(fresh) == ["shoe_size_eu"]
    monkeypatch.setenv("ARYA_SELF_TOOLS", "0")
    assert F.load_approved(ToolRegistry()) == []
    monkeypatch.setenv("ARYA_SELF_TOOLS", "1")
    path = forge / "tools" / "approved" / "shoe_size_eu.py"
    shutil.copy(path, forge / "backup.py")
    path.write_text("def shoe_size_eu(a): return 'x'\n", encoding="utf-8")
    assert F.load_approved(ToolRegistry()) == []


def test_every_step_is_logged(forge):
    from arya.core import audit
    propose_and_accept()
    call("remove_tool", {"name": "shoe_size_eu"})
    kinds = [json.loads(line)["kind"] for line in
             (audit.LOG_DIR / "actions.log").read_text(encoding="utf-8").splitlines()[-20:]]
    for kind in ("self_tool_proposed", "self_tool_approved", "self_tool_removed"):
        assert kind in kinds


def test_phone_cannot_write_or_remove_tools():
    assert {"propose_tool", "remove_tool"} <= policy.REMOTE_BLOCKED
    assert "list_my_tools" not in policy.REMOTE_BLOCKED


@pytest.mark.parametrize("text", ["make yourself a tool that converts shoe sizes",
                                  "can you write a tool to count words", "what are your own tools?",
                                  "remove the shoe tool"])
def test_offline_mode_offers_tools_for_these_requests(text):
    from arya.core import llm
    assert llm._TOOL_KEYWORDS.search(text)
