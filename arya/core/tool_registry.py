# Adapted from Ultron by AbuZar-Ansarii (github.com/AbuZar-Ansarii/Ultron), MIT per its README.
"""
Tool registry: the tools the model may call, found by scanning a folder instead of a hard-coded list.

Every *.py file in the folder (files starting with "_" are skipped) may define one module-level TOOL dict:

    TOOL = {
        "name": "open_app",                  # ^[a-zA-Z_][a-zA-Z0-9_]{0,63}$, unique
        "description": "Open an application on Windows by name",   # what the model reads to pick it
        "parameters": {"type": "object", "properties": {...}, "required": [...]},   # JSON schema
        "handler": open_app,                 # def / async def handler(args: dict, <context names>...)
        "danger": "safe",                    # "safe" | "reversible" | "irreversible"
        "available": camera_configured,      # optional: declared to the model only while this returns True
    }

The handler gets the model's arguments as its first parameter, plus only those context values it names in its
signature (all of them if it takes **kwargs). ARYA's context names are CONTEXT_KEYS below. Handlers may be plain
functions or coroutines; whatever they return becomes the text the model sees.

`danger` says what happens if the call was a mistake: "safe" (nothing lasting), "reversible" (can be undone),
"irreversible". The confirmation and undo rules (arya/core/policy.py) read it; the registry only stores it.

Discovery never raises: a file that fails to import, has a malformed TOOL, or reuses a name is logged and
skipped, and the other tools still load. Gemini-style schemas (Ultron's "OBJECT", "STRING" …) are accepted and
lower-cased, so a tool written for Ultron needs only a handler change.
"""
from __future__ import annotations

import hashlib
import importlib
import importlib.util
import inspect
import re
import sys
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable

from arya.core.logs import get_logger

log = get_logger("tools", "Tools")

NAME_RE = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]{0,63}$")
DANGER_LEVELS = ("safe", "reversible", "irreversible")

# What a handler may ask for by naming it in its signature (ARYA's llm._execute_tool fills these in):
#   request        str       the user's words for this turn (as policy.begin_turn saw them)
#   remote         bool      the request came from the phone
#   emit_artifact  callable  emit_artifact(kind, payload): show a picture/plot/sources in the app
#   set_spoken     callable  set_spoken(text): what ARYA says after the tool, instead of the model's wording
CONTEXT_KEYS = frozenset({"request", "remote", "emit_artifact", "set_spoken"})

# Small local models send the *string* "null"/"none" for optional arguments instead of leaving them out.
_EMPTY_STRINGS = {"", "null", "none", "undefined"}


class ToolError(RuntimeError):
    """A tool call that cannot run: unknown tool, or arguments the handler can't use."""


@dataclass(frozen=True)
class ToolRecord:
    name: str
    description: str
    parameters: dict
    handler: Callable[..., Any]
    danger: str = "safe"
    file: str = ""
    available: Callable[[], bool] | None = None    # None = always; else declared only while it returns True

    def is_available(self) -> bool:
        if self.available is None:
            return True
        try:
            return bool(self.available())
        except Exception:
            return False

    def declaration(self) -> dict:
        """OpenAI-style function declaration (what Ollama and Groq both take)."""
        return {"type": "function",
                "function": {"name": self.name, "description": self.description, "parameters": self.parameters}}


# ── Validation ────────────────────────────────────────────────────────────────

def _lower_types(schema: Any) -> Any:
    """Copy of a JSON schema with every "type" value lower-cased (Gemini writes OBJECT/STRING/…)."""
    if isinstance(schema, dict):
        return {k: (v.lower() if k == "type" and isinstance(v, str) else _lower_types(v)) for k, v in schema.items()}
    if isinstance(schema, list):
        return [_lower_types(v) for v in schema]
    return schema


def _handler_problem(handler: Callable) -> str | None:
    """Why this handler can't be called as handler(args, **context), or None if it can."""
    try:
        sig = inspect.signature(handler)
    except (TypeError, ValueError):
        return "TOOL['handler'] has no readable signature."
    params = list(sig.parameters.values())
    positional = [p for p in params if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD, p.VAR_POSITIONAL)]
    if not positional:
        return "TOOL['handler'] must take the arguments dict as its first parameter."
    for p in params[1:]:
        if p.kind in (p.VAR_POSITIONAL, p.VAR_KEYWORD) or p.default is not p.empty:
            continue
        if p.name not in CONTEXT_KEYS:
            return (f"TOOL['handler'] needs '{p.name}', which is not something ARYA can pass "
                    f"(context: {', '.join(sorted(CONTEXT_KEYS))}).")
    return None


def validate(tool: Any, file: str = "") -> tuple[ToolRecord | None, str]:
    """(record, "") for a usable TOOL dict, else (None, reason). Never raises."""
    if not isinstance(tool, dict):
        return None, "TOOL must be a dict."
    name = tool.get("name")
    if not isinstance(name, str) or not NAME_RE.match(name):
        return None, f"TOOL['name'] {name!r} is missing or not a valid identifier."
    description = tool.get("description")
    if not isinstance(description, str) or not description.strip():
        return None, f"{name}: TOOL['description'] is missing or empty."
    parameters = tool.get("parameters", {"type": "object", "properties": {}, "required": []})
    if not isinstance(parameters, dict) or str(parameters.get("type", "")).lower() != "object":
        return None, f'{name}: TOOL[\'parameters\'] must be a JSON schema with "type": "object".'
    if not isinstance(parameters.get("properties", {}), dict):
        return None, f"{name}: TOOL['parameters']['properties'] must be a dict."
    handler = tool.get("handler")
    if not callable(handler):
        return None, f"{name}: TOOL['handler'] is missing or not callable."
    problem = _handler_problem(handler)
    if problem:
        return None, f"{name}: {problem}"
    danger = tool.get("danger", "safe")
    if danger not in DANGER_LEVELS:
        return None, f"{name}: TOOL['danger'] must be one of {', '.join(DANGER_LEVELS)}, not {danger!r}."
    available = tool.get("available")
    if available is not None and not callable(available):
        return None, f"{name}: TOOL['available'] must be a function returning True/False."
    return ToolRecord(name=name, description=description.strip(), parameters=_lower_types(parameters),
                      handler=handler, danger=danger, file=file, available=available), ""


# ── Calling ───────────────────────────────────────────────────────────────────

def clean_args(args: Any) -> dict:
    """The model's arguments without the "null"/"none" strings small models send for 'not given'."""
    if not isinstance(args, dict):
        return {}
    return {k: v for k, v in args.items()
            if not (isinstance(v, str) and v.strip().lower() in _EMPTY_STRINGS) and v is not None}


def _context_kwargs(handler: Callable, ctx: dict) -> dict:
    """Only the context values the handler names (all of them if it takes **kwargs)."""
    params = inspect.signature(handler).parameters
    if any(p.kind == p.VAR_KEYWORD for p in params.values()):
        return dict(ctx)
    return {k: ctx[k] for k in params if k in ctx and k in CONTEXT_KEYS}


class ToolRegistry:
    def __init__(self, records: Iterable[ToolRecord] = (), rejected: Iterable[tuple[str, str]] = ()) -> None:
        self._records: dict[str, ToolRecord] = {r.name: r for r in records}
        self.rejected: list[tuple[str, str]] = list(rejected)        # (file, reason) for each skipped file

    def __len__(self) -> int:
        return len(self._records)

    def declarations(self) -> list[dict]:
        """What the model sees: every tool whose `available` check passes (asked fresh each time)."""
        return [r.declaration() for r in list(self._records.values()) if r.is_available()]

    def add(self, record: ToolRecord, replace: bool = False) -> None:
        """Register a tool at run time (tools ARYA wrote, arya/core/tool_forge.py)."""
        if record.name in self._records and not replace:
            raise ValueError(f"the name {record.name!r} is already used")
        self._records = {**self._records, record.name: record}      # new dict: readers never see it change

    def remove(self, name: str) -> bool:
        if name not in self._records:
            return False
        self._records = {k: v for k, v in self._records.items() if k != name}
        return True

    def has(self, name: str) -> bool:
        return name in self._records

    def names(self) -> list[str]:
        return list(self._records)

    def get(self, name: str) -> ToolRecord | None:
        return self._records.get(name)

    def danger(self, name: str) -> str | None:
        rec = self._records.get(name)
        return rec.danger if rec else None

    def with_danger(self, *levels: str) -> set[str]:
        return {r.name for r in self._records.values() if r.danger in levels}

    async def call(self, name: str, args: Any, ctx: dict | None = None) -> str:
        """Run a tool and return its text. Raises what the handler raises (ToolError for an unknown tool) —
        for callers that tell failures apart (ARYA's _execute_tool: policy blocks vs. errors, the audit log)."""
        rec = self._records.get(name)
        if rec is None:
            raise ToolError(f"Unsupported tool requested by model: {name}")
        result = rec.handler(clean_args(args), **_context_kwargs(rec.handler, ctx or {}))
        if inspect.isawaitable(result):
            result = await result
        return "Done." if result is None else str(result)

    async def run(self, name: str, args: Any, ctx: dict | None = None) -> str:
        """Like call(), but a failure comes back as text for the model instead of an exception."""
        try:
            return await self.call(name, args, ctx)
        except Exception as exc:
            log.warning("%s failed: %s", name, exc)
            return f"Tool '{name}' failed: {exc}"


# ── Discovery ─────────────────────────────────────────────────────────────────

def _import(path: Path, package: str | None):
    """Import one tool file: as package.<stem> when the folder is a package, else under a private name."""
    if package:
        return importlib.import_module(f"{package}.{path.stem}")
    digest = hashlib.sha1(str(path.parent.resolve()).encode()).hexdigest()[:8]
    module_name = f"_arya_tool_{digest}_{path.stem}"
    if module_name in sys.modules:
        return sys.modules[module_name]
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot import {path.name}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop(module_name, None)
        raise
    return module


def discover_tools(folder: str | Path, order: Iterable[str] = (), package: str | None = None) -> ToolRegistry:
    """Load every tool in `folder`. Tools named in `order` come first, in that order (the declaration order is
    part of the model's prompt); the rest follow by file name. Never raises."""
    folder = Path(folder)
    found: list[ToolRecord] = []
    rejected: list[tuple[str, str]] = []
    try:
        files = sorted(p for p in folder.glob("*.py") if not p.name.startswith("_"))
    except OSError as exc:
        log.warning("can't read the tools folder %s: %s", folder, exc)
        return ToolRegistry()
    names: dict[str, str] = {}
    for path in files:
        try:
            module = _import(path, package)
        except BaseException as exc:          # SyntaxError, ImportError, even a SystemExit at import time
            if isinstance(exc, KeyboardInterrupt):
                raise
            rejected.append((path.name, f"failed to import: {type(exc).__name__}: {exc}"))
            log.warning("skipped %s — failed to import: %s: %s", path.name, type(exc).__name__, exc)
            continue
        if not hasattr(module, "TOOL"):
            continue                           # a helper module, not a tool
        rec, error = validate(getattr(module, "TOOL"), path.name)
        if rec is not None and rec.name in names:
            rec, error = None, f"the name '{rec.name}' is already used by {names[rec.name]}"
        if rec is None:
            rejected.append((path.name, error))
            log.warning("skipped %s — %s", path.name, error)
            continue
        names[rec.name] = path.name
        found.append(rec)
    rank = {name: i for i, name in enumerate(order)}
    found.sort(key=lambda r: (rank.get(r.name, len(rank)), r.file))
    registry = ToolRegistry(found, rejected)
    log.info("%d tools loaded%s", len(registry), f", {len(rejected)} skipped" if rejected else "")
    return registry


_lock = threading.Lock()
_cache: dict[str, ToolRegistry] = {}


def cached(folder: str | Path, order: Iterable[str] = (), package: str | None = None) -> ToolRegistry:
    """discover_tools() once per folder (thread-safe); later calls return the same registry."""
    key = str(Path(folder).resolve())
    with _lock:
        if key not in _cache:
            _cache[key] = discover_tools(folder, order, package)
        return _cache[key]
