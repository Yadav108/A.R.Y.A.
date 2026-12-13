from arya.core.policy import privacy_on as _on      # one parser for the gate and the tool
from arya.core.undo import push_undo
from arya.tools.registry import _camera


async def camera_privacy(args: dict) -> str:
    from arya.vision import service as vision
    from arya.vision.service import VisionError

    on = _on(args.get("on", True))
    s = vision.get()
    was = bool(s and s.status().privacy) if s is not None else None
    try:
        _, lens = await _camera.run(vision.set_privacy, on)
    except VisionError as exc:
        return _camera.said(exc)
    from arya.core.audit import log_event
    log_event("camera_privacy", on=on, lens=lens, by="tool")
    if was is not None and was != on:
        async def back() -> str:
            if not was:                 # undoing "privacy on" uncovers the lens: that still needs the user's yes
                from arya.core import policy
                raise policy.ConfirmationRequired(policy.offer(
                    "camera_privacy", {"on": False}, policy.question_for("camera_privacy", {"on": False}, False)))
            await _camera.run(vision.set_privacy, was)
            return "Camera privacy is on again."
        push_undo("turn camera privacy " + ("on" if on else "off"), back)
    if on:
        return ("Camera privacy on: the lens is covered and I've stopped watching." if lens else
                "Camera privacy on: I've stopped watching, but I couldn't cover the lens on the camera itself.")
    return "Camera privacy off: the lens is uncovered." if lens else \
        "Camera privacy off. I couldn't change the lens setting on the camera itself."


TOOL = {
    "name": "camera_privacy",
    "description": "Turn the room camera's privacy mode on (lens covered, nothing watched) or off. Use for: 'make "
                   "the room camera private', 'stop the camera watching me'. Turning it off asks the user first.",
    "parameters": {
        "type": "object",
        "properties": {
            "on": {"type": "boolean", "description": "true = privacy on (cover the lens), false = off"},
        },
        "required": ["on"],
    },
    "handler": camera_privacy,
    "danger": "reversible",    # "undo that" restores the previous mode; uncovering asks first (policy.py)
    "available": _camera.configured,
}
