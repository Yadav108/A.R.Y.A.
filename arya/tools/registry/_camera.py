"""What the camera_* tools share (a "_" file: not a tool itself). The room camera itself is arya/vision/ (PR #100);
these tools are a second way in for the model, next to the voice commands in arya/vision/skills.py, and they
answer with the same short sentences when the camera is off, offline or in privacy mode."""
from __future__ import annotations

import asyncio


def configured() -> bool:
    """A room camera is set up (TAPO_HOST in .env, or a running service): only then do the tools exist for the
    model. Without one they'd only make the small local model's prompt longer."""
    try:
        from arya.vision import skills
        return skills._configured()
    except Exception:                   # vision extras not installed (av, opencv …): no camera tools
        return False


def service():
    """The running VisionService, or raise VisionError("off" / "not_configured")."""
    from arya.vision import service as vision
    from arya.vision.service import VisionError

    s = vision.get()
    if s is None or not s.running:
        raise VisionError("off" if configured() else "not_configured")
    return s


def said(exc: Exception) -> str:
    """The sentence ARYA says for a camera problem (never a traceback)."""
    from arya.vision import skills
    return skills._error_text(exc)


async def run(fn, *args):
    return await asyncio.to_thread(fn, *args)
