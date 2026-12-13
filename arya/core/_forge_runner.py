"""Runs ONE call of a tool ARYA wrote, in its own process (started by arya/core/tool_forge.py as
`python -I -S _forge_runner.py`). Standalone on purpose: it imports nothing from ARYA or site-packages.

stdin:  {"path": ..., "func": ..., "args": {...}, "allowed": [...], "banned": [...], "mem_mb": N, "cpu_s": N}
stdout: {"ok": true, "result": "..."} or {"ok": false, "error": "..."} (one JSON line, at most ~8 KB)

On top of the static checks in tool_forge: the tool's module gets builtins without the banned names and an
__import__ that only lets the allowed modules in; on Linux the process also gets memory and CPU limits (the
parent kills it on a timeout or, on Windows, when its memory passes the limit)."""
import builtins
import importlib.util
import json
import sys

MAX_OUT = 4000


class _Capped:
    """Where the tool's print() goes: kept small, never written to our stdout (that's the JSON channel)."""

    def __init__(self) -> None:
        self.size = 0

    def write(self, text) -> int:
        self.size += len(text)
        return len(text)

    def flush(self) -> None:
        pass


def _limit(mem_mb: int, cpu_s: int) -> None:
    try:
        import resource                                  # Linux / macOS only
    except ImportError:
        return
    limit = mem_mb * 1024 * 1024
    for which, value in ((resource.RLIMIT_AS, limit), (resource.RLIMIT_CPU, cpu_s)):
        try:
            resource.setrlimit(which, (value, value))
        except (ValueError, OSError):
            pass


def _guarded_import(allowed: set):
    real = builtins.__import__

    def guarded(name, globals=None, locals=None, fromlist=(), level=0):
        if level != 0 or name not in allowed:
            raise ImportError(f"importing {name!r} isn't allowed in ARYA's own tools")
        return real(name, globals, locals, fromlist, level)
    return guarded


def run(request: dict) -> dict:
    _limit(int(request.get("mem_mb", 256)), int(request.get("cpu_s", 10)))
    allowed, banned = set(request["allowed"]), set(request["banned"])
    safe = {k: v for k, v in vars(builtins).items() if k not in banned}
    safe["__import__"] = _guarded_import(allowed)
    spec = importlib.util.spec_from_file_location("arya_own_tool", request["path"])
    module = importlib.util.module_from_spec(spec)
    module.__dict__["__builtins__"] = safe
    real_out = sys.stdout
    sys.stdout = sys.stderr = _Capped()
    try:
        source = open(request["path"], encoding="utf-8").read()
        exec(compile(source, request["path"], "exec"), module.__dict__)
        func = module.__dict__.get(request["func"])
        if not callable(func):
            return {"ok": False, "error": f"the code doesn't define {request['func']}()"}
        result = func(dict(request.get("args") or {}))
    except BaseException as exc:                         # noqa: BLE001 — report everything, including SystemExit
        return {"ok": False, "error": f"{type(exc).__name__}: {str(exc)[:300]}"}
    finally:
        sys.stdout = sys.stderr = real_out
    text = "Done." if result is None else str(result)
    return {"ok": True, "result": text[:MAX_OUT]}


def main() -> None:
    out = sys.stdout
    try:
        reply = run(json.loads(sys.stdin.read()))
    except BaseException as exc:                         # noqa: BLE001
        reply = {"ok": False, "error": f"runner: {type(exc).__name__}: {str(exc)[:300]}"}
    out.write(json.dumps(reply, ensure_ascii=True))
    out.flush()


if __name__ == "__main__":
    main()
