async def set_reminder(args: dict) -> str:
    try:
        message = str(args["message"])
    except (KeyError, TypeError, ValueError) as exc:
        raise RuntimeError("Model returned incomplete reminder arguments.") from exc
    from arya.tools.productivity import set_reminder as remind

    in_minutes = args.get("in_minutes")
    return await remind(
        message=message,
        at_time=args.get("at_time"),
        in_minutes=float(in_minutes) if in_minutes not in (None, "") else None,
    )


TOOL = {
    "name": "set_reminder",
    "description": (
        "Remind the user about something at a clock time or after a delay. "
        "Use for: 'remind me at 17:30 to call mom', 'remind me in 20 minutes to check the oven'. "
        "Give exactly one of at_time or in_minutes."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "message": {
                "type": "string",
                "description": "What to remind the user about, e.g. 'call mom'",
            },
            "at_time": {
                "type": "string",
                "description": "24-hour clock time HH:MM, e.g. '17:30'. Tomorrow if already past today.",
            },
            "in_minutes": {
                "type": "number",
                "description": "Minutes from now",
            },
        },
        "required": ["message"],
    },
    "handler": set_reminder,
    "danger": "safe",
}
