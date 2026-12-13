"""Tool registry (arya/core/tool_registry.py): discovery, validation, context injection, errors."""
import asyncio
import textwrap

import pytest

from arya.core import tool_registry as tr


def _write(folder, name, body):
    (folder / name).write_text(textwrap.dedent(body), encoding="utf-8")


GOOD = '''
async def hello(args):
    return "hi " + args["who"]

TOOL = {
    "name": "hello",
    "description": "Say hi.",
    "parameters": {"type": "object", "properties": {"who": {"type": "string"}}, "required": ["who"]},
    "handler": hello,
    "danger": "safe",
}
'''


def test_valid_tool_loads_and_runs(tmp_path):
    _write(tmp_path, "hello.py", GOOD)
    reg = tr.discover_tools(tmp_path)
    assert reg.has("hello") and reg.names() == ["hello"] and reg.danger("hello") == "safe"
    assert reg.declarations() == [{"type": "function", "function": {
        "name": "hello", "description": "Say hi.",
        "parameters": {"type": "object", "properties": {"who": {"type": "string"}}, "required": ["who"]}}}]
    assert asyncio.run(reg.run("hello", {"who": "Sara"})) == "hi Sara"


def test_file_with_syntax_error_is_skipped_and_others_still_load(tmp_path):
    _write(tmp_path, "broken.py", "def oops(:\n")
    _write(tmp_path, "hello.py", GOOD)
    reg = tr.discover_tools(tmp_path)
    assert reg.names() == ["hello"]
    assert reg.rejected and reg.rejected[0][0] == "broken.py" and "SyntaxError" in reg.rejected[0][1]


def test_import_error_is_skipped(tmp_path):
    _write(tmp_path, "needs_missing.py", "import package_that_does_not_exist_xyz\nTOOL = {}\n")
    reg = tr.discover_tools(tmp_path)
    assert len(reg) == 0 and "ModuleNotFoundError" in reg.rejected[0][1]


def test_duplicate_name_is_rejected(tmp_path):
    _write(tmp_path, "a_hello.py", GOOD)
    _write(tmp_path, "b_hello.py", GOOD)
    reg = tr.discover_tools(tmp_path)
    assert len(reg) == 1 and reg.get("hello").file == "a_hello.py"
    assert reg.rejected == [("b_hello.py", "the name 'hello' is already used by a_hello.py")]


def test_missing_handler_is_rejected(tmp_path):
    _write(tmp_path, "nohandler.py", GOOD.replace('"handler": hello,', ""))
    reg = tr.discover_tools(tmp_path)
    assert len(reg) == 0 and "handler" in reg.rejected[0][1]


@pytest.mark.parametrize("tool, reason", [
    ({"name": "1bad", "description": "x", "handler": lambda a: a}, "valid identifier"),
    ({"name": "ok", "description": " ", "handler": lambda a: a}, "description"),
    ({"name": "ok", "description": "x", "parameters": {"type": "array"}, "handler": lambda a: a}, "object"),
    ({"name": "ok", "description": "x", "handler": lambda a: a, "danger": "spicy"}, "danger"),
    ({"name": "ok", "description": "x", "handler": lambda: None}, "first parameter"),
    ({"name": "ok", "description": "x", "handler": lambda args, speaker: None}, "speaker"),
    ("not a dict", "dict"),
])
def test_bad_tool_dicts_are_rejected(tool, reason):
    rec, error = tr.validate(tool, "x.py")
    assert rec is None and reason in error


def test_files_without_tool_and_underscore_files_are_ignored(tmp_path):
    _write(tmp_path, "helper.py", "X = 1\n")
    _write(tmp_path, "_private.py", "raise RuntimeError('never imported')\n")
    reg = tr.discover_tools(tmp_path)
    assert len(reg) == 0 and reg.rejected == []


def test_discovery_never_raises_on_a_missing_folder(tmp_path):
    assert len(tr.discover_tools(tmp_path / "nope")) == 0


def test_context_is_passed_only_when_the_handler_names_it():
    seen = {}

    def plain(args):
        seen["plain"] = args
        return "ok"

    def wants_request(args, request, emit_artifact=None):
        seen["wants"] = (request, emit_artifact)
        return "ok"

    def takes_all(args, **ctx):
        seen["all"] = sorted(ctx)
        return "ok"

    reg = tr.ToolRegistry([rec for rec, _ in (
        tr.validate({"name": "plain", "description": "x", "handler": plain}),
        tr.validate({"name": "wants", "description": "x", "handler": wants_request}),
        tr.validate({"name": "all", "description": "x", "handler": takes_all}))])
    ctx = {"request": "set a timer", "remote": False, "emit_artifact": print, "set_spoken": None}
    for name in ("plain", "wants", "all"):
        assert asyncio.run(reg.run(name, {"a": 1}, ctx)) == "ok"
    assert seen["plain"] == {"a": 1}
    assert seen["wants"] == ("set a timer", print)
    assert seen["all"] == ["emit_artifact", "remote", "request", "set_spoken"]


def test_handler_that_raises_returns_an_error_string():
    def boom(args):
        raise ValueError("no such city")

    reg = tr.ToolRegistry([tr.validate({"name": "boom", "description": "x", "handler": boom})[0]])
    assert asyncio.run(reg.run("boom", {})) == "Tool 'boom' failed: no such city"
    with pytest.raises(ValueError):                    # call() lets the caller tell errors apart
        asyncio.run(reg.call("boom", {}))
    assert "Unsupported tool" in asyncio.run(reg.run("nope", {}))


def test_null_strings_from_small_models_are_dropped_and_sync_handlers_work():
    rec, _ = tr.validate({"name": "echo", "description": "x", "handler": lambda args: sorted(args)})
    reg = tr.ToolRegistry([rec])
    assert asyncio.run(reg.run("echo", {"a": "null", "b": "None", "c": "", "d": None, "e": "x"})) == "['e']"


def test_gemini_style_schemas_are_lower_cased():
    rec, error = tr.validate({"name": "g", "description": "x", "handler": lambda a: a,
                              "parameters": {"type": "OBJECT", "properties": {"q": {"type": "STRING"}}}})
    assert error == "" and rec.parameters == {"type": "object", "properties": {"q": {"type": "string"}}}


def test_order_puts_listed_tools_first(tmp_path):
    for name in ("alpha", "beta", "gamma"):
        _write(tmp_path, f"{name}.py", GOOD.replace('"hello"', f'"{name}"'))
    assert tr.discover_tools(tmp_path, order=["gamma", "alpha"]).names() == ["gamma", "alpha", "beta"]


# ── ARYA's own tools ──────────────────────────────────────────────────────────

def test_arya_tools_all_load_in_the_old_order():
    from arya.tools import registry

    reg = registry.get()
    assert reg.rejected == []
    names = reg.names()
    assert names[:len(registry.ORDER)] == registry.ORDER  # the original tools keep their order; new ones follow
    assert "undo_last" in names[len(registry.ORDER):]
    assert reg.with_danger("irreversible") == {"close_app", "forget_memory"}
    for decl in reg.declarations():
        assert decl["type"] == "function" and decl["function"]["parameters"]["type"] == "object"


def test_template_is_a_valid_tool():
    from arya.tools.registry import _template

    rec, error = tr.validate(_template.TOOL, "_template.py")
    assert error == "" and rec.name == "say_hello"


def test_plot_tool_gets_the_artifact_and_spoken_hooks(monkeypatch):
    from arya.core import llm

    shown = []
    monkeypatch.setattr(llm, "emit_artifact", lambda kind, payload: shown.append(kind))

    async def go():
        llm._visual_spoken.set(None)
        text = await llm._dispatch_tool("draw_diagram", {"connections": ["A -> B"], "title": "t"})
        return text, llm._visual_spoken.get()

    text, spoken = asyncio.run(go())
    assert text.startswith("Shown on screen") and shown == ["VISUAL"] and spoken
