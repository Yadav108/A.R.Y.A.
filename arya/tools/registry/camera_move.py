from arya.core.undo import push_undo
from arya.tools.registry import _camera

_DIRECTIONS = {"left": (-1, 0), "right": (1, 0), "up": (0, 1), "down": (0, -1)}


async def camera_move(args: dict) -> str:
    from arya.vision.service import VisionError

    direction = str(args.get("direction") or "").strip().lower()
    if direction not in _DIRECTIONS:
        raise RuntimeError("direction must be left, right, up or down.")
    try:
        s = _camera.service()
        try:
            degrees = float(args.get("degrees") or s.settings.ptz.look_step_deg)
        except (TypeError, ValueError):
            degrees = s.settings.ptz.look_step_deg
        degrees = max(1.0, min(degrees, 180.0))
        dx, dy = _DIRECTIONS[direction]
        result = await _camera.run(s.look, dx * degrees, dy * degrees)
    except VisionError as exc:
        return _camera.said(exc)

    pan, tilt = result.pan, result.tilt                   # what was really sent, after the soft limits

    async def move_back() -> str:
        try:
            await _camera.run(_camera.service().look, -pan, -tilt)
        except VisionError as exc:
            return _camera.said(exc)
        return "The camera is pointing where it was."
    push_undo(f"turn the camera {direction}", move_back)
    return f"Turned the camera {direction} as far as it goes." if result.clipped else \
        f"Turned the camera {direction} by about {round(max(abs(pan), abs(tilt)))} degrees."


TOOL = {
    "name": "camera_move",
    "description": "Turn the room camera (pan/tilt) left, right, up or down. Use for: 'point the camera a bit "
                   "more to the left', 'tilt the room camera down 20 degrees'.",
    "parameters": {
        "type": "object",
        "properties": {
            "direction": {"type": "string", "enum": ["left", "right", "up", "down"]},
            "degrees": {"type": "number", "description": "How far, in degrees (default 30; 'a bit' = 10)"},
        },
        "required": ["direction"],
    },
    "handler": camera_move,
    "danger": "reversible",    # "undo that" turns it back by what was actually sent
    "available": _camera.configured,
}
