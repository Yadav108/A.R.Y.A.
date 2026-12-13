"""What plot_function / plot_system / draw_diagram do with a finished visual (a "_" file: not a tool itself)."""
from __future__ import annotations

from typing import Callable


def show(result: dict, emit_artifact: Callable | None, set_spoken: Callable | None) -> str:
    """Put the visual in the app, set what ARYA says about it, and return the model's tool text."""
    from arya.knowledge import visuals

    if set_spoken is not None:
        set_spoken(visuals.spoken_summary(result))
    facts = "; ".join(result.get("facts") or [])
    if emit_artifact is not None:
        emit_artifact("VISUAL", {**{k: v for k, v in result.items() if k != "facts"},
                                 "caption": result["caption"] + (f" — {facts}" if facts and result["type"] == "image"
                                                                 else "")})
    return (f"Shown on screen: {result['caption']}." + (f" Computed: {facts}." if facts else "")
            + " Don't repeat the diagram, data or code in your reply — just say it's on screen and"
              " mention at most two key numbers.")
