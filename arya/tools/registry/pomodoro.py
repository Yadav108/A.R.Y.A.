async def pomodoro(args: dict) -> str:
    try:
        sessions = int(args.get("sessions", 1))
        label = str(args.get("label", "Study"))
    except (TypeError, ValueError) as exc:
        raise RuntimeError("Model returned incomplete or invalid pomodoro arguments.") from exc
    from arya.tools.productivity import pomodoro as start

    return await start(sessions=sessions, label=label)


TOOL = {
    "name": "pomodoro",
    "description": "Start a pomodoro study session with focus and break intervals",
    "parameters": {
        "type": "object",
        "properties": {
            "sessions": {
                "type": "integer",
                "description": "Number of pomodoro sessions, default 1",
            },
            "label": {
                "type": "string",
                "description": "Topic or subject being studied",
            },
        },
        "required": [],
    },
    "handler": pomodoro,
    "danger": "safe",
}
