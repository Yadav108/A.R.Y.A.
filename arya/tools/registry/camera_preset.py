from arya.tools.registry import _camera


async def camera_preset(args: dict) -> str:
    from arya.vision.service import VisionError

    name = str(args.get("name") or "").strip().lower()
    try:
        s = _camera.service()
        names = await _camera.run(s.presets)
        if not name or name not in names:
            known = ", ".join(names) if names else "none saved yet (say \"save this view as door\")"
            return f"There's no camera preset called '{name}'. Presets: {known}."
        await _camera.run(s.goto_preset, name)
    except VisionError as exc:
        return _camera.said(exc)
    return f"Looking at the {name}."


TOOL = {
    "name": "camera_preset",
    "description": "Point the room camera at a saved view (preset) by name. Use for: 'show me the door with the "
                   "room camera', 'camera to the desk view'.",
    "parameters": {
        "type": "object",
        "properties": {
            "name": {"type": "string", "description": "The preset's name, e.g. 'door', 'desk'"},
        },
        "required": ["name"],
    },
    "handler": camera_preset,
    "danger": "safe",          # only where the camera points; another preset or "go home" moves it back
    "available": _camera.configured,
}
