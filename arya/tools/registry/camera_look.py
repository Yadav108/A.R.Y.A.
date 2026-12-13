from arya.tools.registry import _camera

_DEFAULT = "Describe briefly what this photo shows."


async def camera_look(args: dict, emit_artifact=None) -> str:
    """One still from the room camera, shown in the app (memory only), then answered with the user's question:
    by a local vision model (VISION_DESCRIBE=ollama), or by the cloud after a yes (cloud, the default).
    ARYA's own model (qwen2.5:3b) can't see images, so the picture never goes into its prompt."""
    from arya.core import policy, router
    from arya.knowledge import visuals
    from arya.vision import describe as D
    from arya.vision.service import VisionError

    question = str(args.get("question") or "").strip() or _DEFAULT
    try:
        s = _camera.service()
        cfg = s.settings.describe
        image = D.downscale(await _camera.run(s.still), cfg.max_side)
    except VisionError as exc:
        return _camera.said(exc)
    image_id = visuals._store(D.encode(image))
    if emit_artifact is not None:
        emit_artifact("VISUAL", {"type": "image", "id": image_id, "caption": "Room camera (kept in memory only)"})
    from arya.core.audit import log_event
    log_event("room_camera_still", size=f"{image.shape[1]}x{image.shape[0]}", provider=cfg.provider, by="tool")

    if cfg.provider == "off":
        return "The room camera picture is on the screen. Describing pictures is switched off (VISION_DESCRIBE=off)."
    if cfg.provider == "ollama":
        try:
            return await _camera.run(D.OllamaDescriber(cfg.ollama_model).describe, D.encode(image, "jpeg"),
                                     "" if question == _DEFAULT else question)
        except Exception as exc:
            return (f"The picture is on the screen, but the local vision model didn't answer ({type(exc).__name__}; "
                    f"is {cfg.ollama_model} pulled in Ollama?).")
    if not router.cloud_available():
        return ("The picture is on the screen. Answering questions about it needs a vision model: the cloud one "
                "isn't set up; set VISION_DESCRIBE=ollama for a local one.")
    ask = policy.offer("screen_vision", {"image_id": image_id, "question": question, "title": D.TITLE},
                       "I've taken a picture with the room camera; it's on the screen. Want me to send this one "
                       "picture to the cloud to answer that? Say yes or no.")
    raise policy.ConfirmationRequired(ask)     # the user's yes sends it (screen_vision in llm._turn_pipeline)


TOOL = {
    "name": "camera_look",
    "description": "Take one picture with the room camera and answer a question about it. Use for: 'can you see "
                   "my keys on the table with the room camera?', 'is the window open? check the camera'.",
    "parameters": {
        "type": "object",
        "properties": {
            "question": {"type": "string", "description": "What the user wants to know about the picture"},
        },
        "required": [],
    },
    "handler": camera_look,
    "danger": "safe",          # a picture in memory only; sending it to the cloud asks first
    "available": _camera.configured,
}
