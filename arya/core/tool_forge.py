# Adapted from Ultron by AbuZar-Ansarii (github.com/AbuZar-Ansarii/Ultron), MIT per its README.
"""Tools ARYA writes for itself (Ultron port, Phase 6), off unless ARYA_SELF_TOOLS=1.

Ultron's self_evolution writes model code straight into its actions folder and imports it into the running
assistant. Here, from proposal to use:

  1. write + propose: the model's tool call gives only a name and the task; the code is then asked for as
     plain text (write_tool: small models can't fit a module into a JSON tool call), with its inputs and an
     example. The code must be pure computation (maths, dates, text): `def <name>(args: dict) -> str`,
     imports only from ALLOWED_MODULES, checked on its syntax tree (check_code) for anything that reaches
     files, the network, programs or Python's internals. A failed check or test goes back to the writer once.
  2. it is saved in <data>/tools/_pending/ and each example runs in a separate process (`python -I -S`, no
     site-packages), with a timeout, a memory limit, builtins without the banned names and an import hook
     that only lets the allowed modules in (_forge_runner.py).
  3. the code is shown in the app and ARYA asks; only the user's yes (the Phase 2 gate, never the model)
     installs it: moved to <data>/tools/approved/ and registered as a "safe" tool. "Undo that" removes it.
  4. every later call runs in that same kind of separate process, never inside ARYA, after checking the file
     still has the hash the user approved.

Each step goes to the action log (proposed / approved / removed / refused). <data> is ARYA_DATA_DIR or
%LOCALAPPDATA%\\ARYA (~/ARYA elsewhere): outside the git checkout, so generated code never lands in the repo.

Limits worth knowing: a syntax-tree check on Python is not a proof of safety, which is why the code also runs
out of process with limits, and why nothing is added without the user reading it and saying yes.
"""
from __future__ import annotations

import ast
import asyncio
import hashlib
import importlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import types
from dataclasses import dataclass, field
from pathlib import Path

from arya.core.logs import get_logger

log = get_logger("tools.forge", "SelfTools")

NAME_RE = re.compile(r"^[a-z][a-z0-9_]{2,40}$")
MAX_CODE_CHARS = 12_000
MAX_CODE_LINES = 300
MAX_EXAMPLES = 5

ALLOWED_MODULES = frozenset({
    "math", "cmath", "statistics", "decimal", "fractions", "random", "datetime", "calendar", "time",
    "re", "json", "string", "textwrap", "unicodedata", "difflib",
    "collections", "itertools", "functools", "heapq", "bisect",          # not typing: get_type_hints evals text
    "hashlib", "base64", "binascii",
})
# builtins the tool's code may not name (and that the runner removes from its builtins)
BANNED_NAMES = frozenset({
    "eval", "exec", "compile", "open", "__import__", "globals", "locals", "vars", "getattr", "setattr",
    "delattr", "hasattr", "input", "breakpoint", "exit", "quit", "help", "memoryview", "dir", "type", "super",
    "object", "classmethod", "staticmethod", "copyright", "credits", "license",
})
# attributes that lead from ordinary objects to frames, code and globals, or format strings that read attributes
BANNED_ATTRS = frozenset({
    "format", "format_map", "Formatter", "mro", "gi_frame", "gi_code", "cr_frame", "cr_code", "ag_frame",
    "ag_code", "f_globals", "f_locals", "f_builtins", "f_back", "f_code", "tb_frame", "tb_next", "co_code",
    "func_globals", "func_code",
})
_TOP_LEVEL = (ast.Import, ast.ImportFrom, ast.FunctionDef, ast.ClassDef, ast.Assign, ast.AnnAssign, ast.Expr)


class ForgeError(Exception):
    """Something the user or the model should hear (never a traceback)."""


def enabled() -> bool:
    return os.getenv("ARYA_SELF_TOOLS", "0").strip().lower() in {"1", "true", "yes", "on"}


def _limits() -> tuple[float, int]:
    def num(key: str, default: float, low: float) -> float:
        try:
            return max(low, float(os.getenv(key, default)))
        except ValueError:
            return default
    return num("ARYA_SELF_TOOLS_TIMEOUT_S", 10.0, 1.0), int(num("ARYA_SELF_TOOLS_MEM_MB", 256, 64))


def base_dir() -> Path:
    root = Path(os.getenv("ARYA_DATA_DIR") or Path(os.getenv("LOCALAPPDATA") or Path.home()) / "ARYA")
    return root / "tools"


def _dir(kind: str) -> Path:
    d = base_dir() / kind
    d.mkdir(parents=True, exist_ok=True)
    return d


def pending_dir() -> Path:
    return _dir("_pending")


def approved_dir() -> Path:
    return _dir("approved")


def _removed_dir() -> Path:
    return _dir("_removed")


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# ── 1. Static checks ──────────────────────────────────────────────────────────

def _private(name: str | None) -> bool:
    return bool(name) and name != "_" and name.startswith("_")


def _module(name: str) -> types.ModuleType | None:
    try:
        return importlib.import_module(name)
    except ImportError:
        return None


def check_code(name: str, code: str) -> list[str]:
    """Problems that keep this code from becoming a tool; [] = it may be tested."""
    if not NAME_RE.match(name or ""):
        return [f"the name must be lower_snake_case, 3-41 characters (got {name!r})"]
    if len(code) > MAX_CODE_CHARS or code.count("\n") > MAX_CODE_LINES:
        return [f"the code is too long (at most {MAX_CODE_LINES} lines)"]
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        return [f"syntax error on line {exc.lineno}: {exc.msg}"]

    problems: list[str] = []

    def bad(node: ast.AST, text: str) -> None:
        where = f"line {getattr(node, 'lineno', '?')}: "
        if where + text not in problems:
            problems.append(where + text)

    aliases: dict[str, types.ModuleType] = {}                # local name -> the module it is bound to
    for stmt in tree.body:
        if not isinstance(stmt, _TOP_LEVEL):
            bad(stmt, "only imports, functions, classes and constants may be at the top level")
        elif isinstance(stmt, ast.Expr) and not (isinstance(stmt.value, ast.Constant)
                                                 and isinstance(stmt.value.value, str)):
            bad(stmt, "nothing may run at the top level (only a docstring)")
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                if a.name not in ALLOWED_MODULES:
                    bad(node, f"importing {a.name} isn't allowed")
                elif (mod := _module(a.name)) is not None:
                    aliases[(a.asname or a.name).split(".")[0]] = mod
        elif isinstance(node, ast.ImportFrom):
            if node.level or node.module not in ALLOWED_MODULES:
                bad(node, f"importing from {node.module or '.'} isn't allowed")
                continue
            mod = _module(node.module)
            for a in node.names:
                if a.name == "*":
                    bad(node, "'import *' isn't allowed")
                    continue
                if _private(a.name):
                    bad(node, f"importing {a.name} isn't allowed")
                obj = getattr(mod, a.name, None)
                if isinstance(obj, types.ModuleType):
                    if obj.__name__ not in ALLOWED_MODULES:
                        bad(node, f"importing {obj.__name__} isn't allowed")
                    else:
                        aliases[a.asname or a.name] = obj
        elif isinstance(node, (ast.AsyncFunctionDef, ast.Await, ast.AsyncFor, ast.AsyncWith)):
            bad(node, "async code isn't allowed")
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            bad(node, "global/nonlocal isn't allowed")

    attr_bases = {id(n.value) for n in ast.walk(tree) if isinstance(n, ast.Attribute)}

    def resolve(node: ast.AST):
        if isinstance(node, ast.Name):
            return aliases.get(node.id)
        if isinstance(node, ast.Attribute):
            base = resolve(node.value)
            return getattr(base, node.attr, None) if isinstance(base, types.ModuleType) else None
        return None

    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            if node.id in BANNED_NAMES:
                bad(node, f"{node.id} isn't allowed")
            elif _private(node.id):
                bad(node, f"names starting with _ aren't allowed ({node.id})")
            elif node.id in aliases and id(node) not in attr_bases and isinstance(node.ctx, ast.Load):
                bad(node, f"use {node.id}.something, not the module {node.id} itself")
        elif isinstance(node, ast.Attribute):
            if _private(node.attr) or node.attr in BANNED_ATTRS:
                bad(node, f".{node.attr} isn't allowed")
            base = resolve(node.value)
            if isinstance(base, types.ModuleType):
                obj = getattr(base, node.attr, None)
                if isinstance(obj, types.ModuleType) and obj.__name__ not in ALLOWED_MODULES:
                    bad(node, f"{obj.__name__} (reached through {base.__name__}) isn't allowed")
        elif isinstance(node, (ast.FunctionDef, ast.ClassDef)) and _private(node.name):
            bad(node, f"names starting with _ aren't allowed ({node.name})")
        elif isinstance(node, ast.arg) and _private(node.arg):
            bad(node, f"names starting with _ aren't allowed ({node.arg})")
        elif isinstance(node, ast.keyword) and _private(node.arg):
            bad(node, f"names starting with _ aren't allowed ({node.arg})")
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and "__" in node.value:
            bad(node, "text containing '__' isn't allowed")

    func = next((s for s in tree.body if isinstance(s, ast.FunctionDef) and s.name == name), None)
    if func is None:
        problems.append(f"the code must define def {name}(args: dict) -> str at the top level")
    else:
        a = func.args
        positional = a.posonlyargs + a.args
        if not positional:
            problems.append(f"{name}() must take the arguments dict as its first parameter")
        elif len(positional) - len(a.defaults) > 1 or any(d is None for d in a.kw_defaults):
            problems.append(f"{name}() may only require one parameter, the arguments dict")
    return problems


# ── 2. Running out of process ─────────────────────────────────────────────────

_RUNNER = Path(__file__).with_name("_forge_runner.py")


def _python() -> str:
    """python.exe next to pythonw.exe when ARYA runs windowless (pipes are more reliable with it)."""
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe" and (exe.parent / "python.exe").exists():
        return str(exe.parent / "python.exe")
    return str(exe)


def run_isolated(path: Path, func: str, args: dict, timeout_s: float | None = None,
                 mem_mb: int | None = None) -> str:
    """One call of a generated tool in a fresh `python -I -S` process. Returns its text; ForgeError otherwise."""
    default_timeout, default_mem = _limits()
    timeout_s, mem_mb = timeout_s or default_timeout, mem_mb or default_mem
    request = json.dumps({"path": str(path), "func": func, "args": args, "allowed": sorted(ALLOWED_MODULES),
                          "banned": sorted(BANNED_NAMES), "mem_mb": mem_mb, "cpu_s": int(timeout_s) + 1})
    env = {k: v for k, v in os.environ.items() if k.upper() in {"SYSTEMROOT", "WINDIR", "TEMP", "TMP"}}
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
    sandbox = _dir("_sandbox")
    proc = subprocess.Popen([_python(), "-I", "-S", str(_RUNNER)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, cwd=str(sandbox), env=env, creationflags=flags)
    try:
        import psutil
        watch = psutil.Process(proc.pid)
    except Exception:                                    # psutil missing or the process already gone
        watch = None
    out: list[bytes] = []

    def drain() -> None:
        # read to the end, so a long reply (non-ASCII text is \uXXXX-escaped, 6-12 bytes a character) never
        # blocks the child on a full pipe; keep at most 1 MB
        kept = 0
        while chunk := proc.stdout.read(65_536):
            if kept < 1_048_576:
                out.append(chunk)
                kept += len(chunk)

    reader = threading.Thread(target=drain, daemon=True)
    reader.start()
    proc.stdin.write(request.encode("utf-8"))
    proc.stdin.close()
    deadline = time.monotonic() + timeout_s
    why = ""
    while proc.poll() is None:
        if time.monotonic() > deadline:
            why = f"it took longer than {timeout_s:.0f} s"
        elif watch is not None:
            try:
                if watch.memory_info().rss > mem_mb * 1024 * 1024:
                    why = f"it used more than {mem_mb} MB of memory"
            except Exception:
                pass
        if why:
            proc.kill()
            proc.wait(5)
            raise ForgeError(f"stopped: {why}")
        time.sleep(0.02)
    reader.join(2)
    raw = b"".join(out).decode("utf-8", "replace").strip()
    try:
        reply = json.loads(raw)
    except ValueError:
        raise ForgeError(f"the test process ended without an answer (exit code {proc.returncode})") from None
    if not reply.get("ok"):
        raise ForgeError(str(reply.get("error") or "failed"))
    return str(reply.get("result", ""))


# ── 3. Proposals, approval, removal ───────────────────────────────────────────

@dataclass
class Proposal:
    name: str
    description: str
    parameters: dict
    code: str
    sha: str
    tests: list[tuple[dict, str]] = field(default_factory=list)


def _file_text(name: str, description: str, code: str) -> str:
    header = (f"# Tool written by ARYA (Ultron port, Phase 6): {name}\n"
              f"# {description[:200].replace(chr(10), ' ')}\n"
              "# Runs in its own process with limits; changing this file means it won't load (hash check).\n")
    return header + code.rstrip() + "\n"


def _normalise_parameters(parameters) -> dict:
    if isinstance(parameters, str):
        try:
            parameters = json.loads(parameters) if parameters.strip() else {}
        except ValueError:
            raise ForgeError("the parameters must be a JSON object schema") from None
    parameters = dict(parameters or {})
    if "properties" not in parameters:                  # given as {"x": {"type": "number"}} — wrap it
        parameters = {"type": "object", "properties": parameters} if parameters else \
            {"type": "object", "properties": {}}
    parameters.setdefault("type", "object")
    if not isinstance(parameters.get("properties"), dict):
        raise ForgeError("the parameters' properties must be an object")
    return parameters


def propose(name: str, description: str, parameters, code: str, examples, request: str = "") -> Proposal:
    """Check, save to _pending and test. Raises ForgeError (with every problem) when it can't be offered."""
    from arya.core.audit import log_event
    from arya.tools import registry

    name = (name or "").strip().lower()
    description = " ".join((description or "").split())
    if not description:
        raise ForgeError("the tool needs a description")
    if (approved_dir() / f"{name}.py").exists():   # replacing it would lose the approved version for good
        raise ForgeError(f"I already have a tool called {name}. Say \"remove the {name} tool\" first if you want "
                         "a new version")
    if registry.get().has(name):
        raise ForgeError(f"there is already a built-in tool called {name}; pick another name")
    parameters = _normalise_parameters(parameters)
    if isinstance(examples, str):
        try:
            examples = json.loads(examples)
        except ValueError:
            raise ForgeError("examples must be a list of argument objects") from None
    if isinstance(examples, dict):
        examples = [examples]
    examples = [e for e in (examples or []) if isinstance(e, dict)][:MAX_EXAMPLES]
    if not examples:
        raise ForgeError("give at least one example call (the arguments to test it with)")

    problems = check_code(name, code or "")
    if problems:
        log_event("self_tool_refused", name=name, problems=problems[:5])
        log.info("refused %s: %s", name, "; ".join(problems[:3]))
        raise ForgeError("; ".join(problems[:5]))

    text = _file_text(name, description, code)
    path = pending_dir() / f"{name}.py"
    path.write_text(text, encoding="utf-8")
    p = Proposal(name, description, parameters, code, _sha(text))
    for args in examples:
        try:
            p.tests.append((args, run_isolated(path, name, args)))
        except ForgeError as exc:
            log_event("self_tool_refused", name=name, test_args=args, error=str(exc))
            log.info("%s failed its test %s: %s", name, args, exc)
            raise ForgeError(f"the test with {json.dumps(args)} failed: {exc}") from None
    meta = {"name": name, "description": description, "parameters": parameters, "sha256": p.sha,
            "created": time.strftime("%Y-%m-%dT%H:%M:%S"), "request": request[:300],
            "tests": [{"args": a, "result": r[:300]} for a, r in p.tests]}
    path.with_suffix(".json").write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
    log_event("self_tool_proposed", name=name, sha256=p.sha, tests=len(p.tests))
    log.info("proposed %s (%d test(s) passed), waiting for the user's yes", name, len(p.tests))
    return p


# ── Writing the code (a separate plain-text request) ──────────────────────────
# A small local model can't fit a whole Python module inside a JSON tool call (Ollama gets nothing it can
# parse), so the model's tool call carries only a name and the task, and the code is asked for as plain text,
# from the model of the current mode (local when offline; the cloud only in cloud mode). Check and test
# failures go back to it once.

MAX_WRITES = 2
WRITER_PROMPT = """You write one small Python tool for a voice assistant.
Rules: define def NAME(args) where args is a dict of inputs, and return one short sentence (a str).
Pure calculation or text work only. Import every module you use; allowed: MODULES.
No names starting with _, no eval, exec, open, getattr, type; use f-strings, never .format. Get the facts and
formulas right: the user will check the result.
Name the inputs after what THIS tool needs (e.g. "uk_size", "text", "weight_kg"); never copy the names below.

The form, shown for a different tool (temperature conversion):
```python
def celsius_to_fahrenheit(args):
    celsius = float(args["celsius"])
    fahrenheit = celsius * 9 / 5 + 32
    return f"{celsius:g} degrees Celsius is {fahrenheit:.1f} degrees Fahrenheit."
```
INPUTS: {"celsius": "number"}
EXAMPLE: {"celsius": 21}

Reply in exactly that form for the tool you are asked for: code block, INPUTS line, EXAMPLE line with realistic
values, nothing else."""


_STOP = {"the", "a", "an", "of", "to", "in", "on", "for", "and", "or", "my", "is", "it", "what", "how", "use",
         "your", "tool", "convert", "work", "out", "tell", "count", "give", "make"}


def mentions_own_tool(message: str) -> bool:
    """Does a message talk about what one of ARYA's own tools does? (offline mode offers tools only then)"""
    if not enabled():
        return False
    try:
        approved = listing()[0]
    except OSError:
        return False
    said = {w.rstrip("s") for w in re.findall(r"[a-z]+", message.lower())} - _STOP
    for name, description in approved.items():
        words = {w.rstrip("s") for w in re.findall(r"[a-z]+", f"{name} {description}".lower())
                 if len(w) > 2} - _STOP
        if len(said & words) >= min(2, len(words)):
            return True
    return False


@dataclass
class Draft:
    code: str
    parameters: dict
    example: dict


def _json_line(text: str, label: str) -> dict | None:
    m = re.search(rf"^\s*{label}\s*:\s*(\{{.*\}})\s*$", text, re.M | re.I)
    if not m:
        return None
    try:
        value = json.loads(m.group(1))
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def _used_inputs(code: str) -> dict[str, str]:
    """{input: "number"|"string"} from how the code reads args: args["x"] / args.get("x"), number when it goes
    through float()/int()."""
    found: dict[str, str] = {}
    for m in re.finditer(r"""(float\(|int\()?\s*args(?:\[\s*|\.get\(\s*)["']([A-Za-z]\w*)["']""", code):
        kind = "number" if m.group(1) else "string"
        if found.get(m.group(2)) != "number":
            found[m.group(2)] = kind
    return found


_NUMBER_EXAMPLES = (("kg", 70), ("weight", 70), ("cm", 175), ("height", 175), ("age", 30), ("year", 2026),
                    ("percent", 20), ("price", 25), ("km", 10), ("mile", 10), ("size", 9), ("temp", 21))


def _example_value(name: str, kind: str):
    lower = name.lower()
    if kind == "number":
        return next((v for key, v in _NUMBER_EXAMPLES if key in lower), 10)
    if "date" in lower or "day" in lower:
        return (time.strftime("%Y") + "-12-31")
    if "time" in lower:
        return "14:30"
    if "text" in lower or "sentence" in lower or "word" in lower:
        return "The quick brown fox jumps. It lands."
    return "hello world"


def parse_draft(name: str, reply: str) -> Draft:
    """The writer's reply -> code, parameter schema, one example call. Lenient: small models drop parts."""
    fence = re.search(r"```(?:python|py)?\s*\n(.*?)```", reply, re.S)
    code = fence.group(1) if fence else re.split(r"^\s*INPUTS\s*:", reply, flags=re.M | re.I)[0]
    lines = code.strip("\n").splitlines()
    while lines and lines[0].strip() in {name, "python", "py"}:     # a stray name/language line before the code
        lines.pop(0)
    code = "\n".join(lines).strip() + "\n"
    declared = _json_line(reply, "INPUTS") or {}
    used = _used_inputs(code) or {k: str(v) for k, v in declared.items()}
    properties = {}
    for key, kind in used.items():
        said = str(declared.get(key, kind)).lower()
        properties[key] = {"type": "number" if said in {"number", "float", "int", "integer"} else "string"}
    example = _json_line(reply, "EXAMPLE") or {}
    example = {k: v for k, v in example.items() if k in properties}
    for key, spec in properties.items():
        example.setdefault(key, _example_value(key, spec["type"]))
    return Draft(code, {"type": "object", "properties": properties, "required": list(properties)}, example)


async def _ask_writer(name: str, task: str, feedback: str) -> str:
    from arya.core import llm
    messages = [
        {"role": "system", "content": WRITER_PROMPT.replace("NAME", name)
            .replace("MODULES", ", ".join(sorted(ALLOWED_MODULES)))},
        {"role": "user", "content": f"Tool name: {name}. What it should do: {task}."},
    ]
    if feedback:
        messages.append({"role": "user", "content": feedback})
    try:
        reply = await llm._complete(llm.MODEL_NAME, messages, temperature=0.2 if feedback else 0)
    except Exception as exc:
        raise ForgeError(f"I couldn't reach the model to write it ({type(exc).__name__})") from None
    return reply.content or ""


async def write_tool(name: str, task: str, request: str = "") -> Proposal:
    """Have the model write the code for `task`, then check and test it (propose); one retry with the errors."""
    name = re.sub(r"[^a-z0-9_]+", "_", (name or "").strip().lower()).strip("_")
    task = " ".join((task or "").split()).rstrip(".")
    if not task:
        raise ForgeError("say what the tool should do")
    description = task[0].upper() + task[1:] + "."
    if (approved_dir() / f"{name}.py").exists():         # say so before the model spends time writing code
        raise ForgeError(f"I already have a tool called {name}. Say \"remove the {name} tool\" first if you want "
                         "a new version")
    feedback, last = "", ""
    for attempt in range(1, MAX_WRITES + 1):
        draft = parse_draft(name, await _ask_writer(name, task, feedback))
        try:
            return await asyncio.to_thread(propose, name, description, draft.parameters, draft.code,
                                           [draft.example], request)
        except ForgeError as exc:
            last = str(exc)
            if "built-in tool" in last or "lower_snake_case" in last or "already have a tool" in last:
                raise                                    # rewriting the code won't fix the name
            log.info("draft %d of %s failed: %s", attempt, name, last)
            feedback = (f"Your code:\n```python\n{draft.code}```\nwas tested with {json.dumps(draft.example)} and "
                        f"failed: {last}. Write it again, fixing that, in the same form.")
    raise ForgeError(last)


def _load_meta(folder: Path, name: str) -> tuple[dict, Path]:
    path = folder / f"{name}.py"
    meta_path = path.with_suffix(".json")
    if not path.exists() or not meta_path.exists():
        raise ForgeError(f"I can't find the tool {name}")
    return json.loads(meta_path.read_text(encoding="utf-8")), path


def _verified(meta: dict, path: Path) -> str:
    """The file's text if it's exactly what was tested/approved and still passes the checks."""
    text = path.read_text(encoding="utf-8")
    if _sha(text) != meta.get("sha256"):
        raise ForgeError(f"{path.name} was changed after it was checked, so I won't run it")
    code = text.split("\n", 3)[3] if text.startswith("# Tool written by ARYA") else text
    problems = check_code(meta["name"], code)
    if problems:
        raise ForgeError(f"{path.name} no longer passes the checks: {problems[0]}")
    return text


def _record(meta: dict, path: Path):
    from arya.core.tool_registry import ToolRecord
    name = meta["name"]

    async def handler(args: dict) -> str:
        def call() -> str:
            _verified(meta, path)
            return run_isolated(path, name, args)
        try:
            return await asyncio.to_thread(call)
        except ForgeError as exc:
            raise RuntimeError(f"my own tool {name} didn't work: {exc}") from None

    return ToolRecord(name=name, description=f"{meta['description']} (a tool ARYA wrote)",
                      parameters=meta["parameters"], handler=handler, danger="safe", file=str(path),
                      available=enabled)


def install(name: str, expected_sha: str | None = None, push_undo: bool = True) -> str:
    """The user said yes: move the pending tool to approved/ and register it."""
    from arya.core.audit import log_event
    from arya.tools import registry

    meta, path = _load_meta(pending_dir(), name)
    if expected_sha and meta.get("sha256") != expected_sha:
        raise ForgeError(f"the tool {name} changed after you were asked, so I didn't add it")
    _verified(meta, path)
    target = approved_dir() / path.name
    if target.exists():
        raise ForgeError(f"I already have a tool called {name}, so I didn't replace it")
    meta["approved"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    shutil.move(str(path), target)
    path.with_suffix(".json").unlink(missing_ok=True)
    target.with_suffix(".json").write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
    registry.get().add(_record(meta, target), replace=True)
    log_event("self_tool_approved", name=name, sha256=meta["sha256"])
    log.info("added %s (approved by the user)", name)
    if push_undo:
        from arya.core import undo
        undo.push_undo(f"add the tool {name}", lambda: remove(name, push_undo=False))
    return f"Added my new tool {name}. Say \"undo that\" if you change your mind."


def remove(name: str, push_undo: bool = True) -> str:
    """Take an approved tool away (kept in _removed so undo can bring it back)."""
    from arya.core.audit import log_event
    from arya.tools import registry

    name = (name or "").strip().lower()
    src = approved_dir() / f"{name}.py"
    if not src.exists():
        mine = ", ".join(listing()[0]) or "none yet"
        raise ForgeError(f"{name} isn't one of the tools I wrote (those are: {mine})")
    for suffix in (".py", ".json"):
        shutil.move(str(src.with_suffix(suffix)), _removed_dir() / f"{name}{suffix}")
    registry.get().remove(name)
    log_event("self_tool_removed", name=name)
    log.info("removed %s", name)
    if push_undo:
        from arya.core import undo
        undo.push_undo(f"remove the tool {name}", lambda: restore(name))
    return f"Removed my tool {name}."


def restore(name: str) -> str:
    from arya.core.audit import log_event
    from arya.tools import registry

    meta, path = _load_meta(_removed_dir(), name)
    _verified(meta, path)
    if (approved_dir() / f"{name}.py").exists():
        raise ForgeError(f"there's a newer tool called {name} now, so I left the old one out")
    for suffix in (".py", ".json"):
        shutil.move(str(path.with_suffix(suffix)), approved_dir() / f"{name}{suffix}")
    registry.get().add(_record(meta, approved_dir() / f"{name}.py"), replace=True)
    log_event("self_tool_restored", name=name)
    return f"The tool {name} is back."


def listing() -> tuple[dict[str, str], dict[str, str]]:
    """({approved name: description}, {pending name: description})."""
    def read(folder: Path) -> dict[str, str]:
        found = {}
        for meta_path in sorted(folder.glob("*.json")):
            try:
                found[meta_path.stem] = json.loads(meta_path.read_text(encoding="utf-8")).get("description", "")
            except (OSError, ValueError):
                continue
        return found
    return read(approved_dir()), read(pending_dir())


def load_approved(reg) -> list[str]:
    """At startup: register every approved tool that still matches its hash and passes the checks."""
    if not enabled():
        return []
    loaded = []
    for meta_path in sorted(approved_dir().glob("*.json")):
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            path = meta_path.with_suffix(".py")
            _verified(meta, path)
            if reg.has(meta["name"]):
                raise ForgeError(f"the name {meta['name']} is taken by a built-in tool")
            reg.add(_record(meta, path))
            loaded.append(meta["name"])
        except Exception as exc:
            log.warning("skipped %s: %s", meta_path.stem, exc)
    if loaded:
        log.info("%d tool(s) I wrote loaded: %s", len(loaded), ", ".join(loaded))
    return loaded
