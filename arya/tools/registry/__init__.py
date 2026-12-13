"""
The tools the model may call, one file each (see _template.py for the format, arya/core/tool_registry.py for
the rules). To add a tool, drop a file with a TOOL dict in this folder; nothing else needs to change.

The implementations stay in arya/tools/*.py and are imported inside each handler, so loading this folder at
startup imports nothing heavy.
"""
from __future__ import annotations

import threading
from pathlib import Path

from arya.core.tool_registry import ToolRegistry, cached

# Declaration order is part of the model's prompt: these keep the order of the old hard-coded list, so moving
# to the registry didn't change what the model sees. New tools follow, by file name.
ORDER = [
    "get_weather", "open_app", "open_url", "file_search", "run_command", "get_system_info", "get_battery",
    "set_timer", "pomodoro", "get_clipboard", "set_clipboard", "calculate", "search_wikipedia",
    "explain_concept", "formula_lookup", "flashcard_quiz", "save_note", "get_notes", "search_notes",
    "get_daily_briefing", "media_control", "set_reminder", "list_timers", "cancel_timer", "plot_function",
    "plot_system", "draw_diagram", "list_folder", "read_text_file", "move_file", "delete_file", "close_app",
]


_forged: set[int] = set()
_forge_lock = threading.Lock()


def get() -> ToolRegistry:
    """ARYA's tool registry (discovered on first use, then cached), plus the tools ARYA wrote itself and the
    user approved (arya/core/tool_forge.py; only with ARYA_SELF_TOOLS=1)."""
    reg = cached(Path(__file__).parent, ORDER, package=__name__)
    if id(reg) not in _forged:
        with _forge_lock:
            if id(reg) not in _forged:
                _forged.add(id(reg))
                try:
                    from arya.core import tool_forge
                    tool_forge.load_approved(reg)
                except Exception as exc:                 # never let generated tools stop ARYA starting
                    print(f"SelfTools: could not load the tools I wrote: {exc}")
    return reg
