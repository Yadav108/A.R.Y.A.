from arya.core.logs import get_logger

log = get_logger("tools.timer", "Timer")


async def set_timer(args: dict, request: str = "") -> str:
    try:
        duration_seconds = round(float(args.get("hours") or 0) * 3600 + float(args.get("minutes") or 0) * 60
                                 + float(args.get("seconds") or 0) + float(args.get("duration_seconds") or 0))
        label = str(args.get("label", "Timer"))
    except (TypeError, ValueError) as exc:
        raise RuntimeError("Model returned invalid timer arguments.") from exc
    # The user's own words win over the model's arithmetic (from the log: "a timer of one hour" -> minutes=1,
    # and the timer rang a minute later).
    from arya.tools import alarms, productivity

    said = alarms.duration_seconds(request or "")
    if said and round(said) != duration_seconds:
        log.info("model said %ss, the request says %ss — using the request", duration_seconds, round(said))
        duration_seconds = round(said)
    if duration_seconds <= 0:
        raise RuntimeError("Timer needs a duration — ask the user how long.")
    return await productivity.set_timer(duration_seconds=duration_seconds, label=label)


TOOL = {
    "name": "set_timer",
    "description": "Start a countdown timer. Give the duration as hours, minutes and/or seconds, "
                   "exactly as the user said it (10 minutes -> minutes=10; one hour -> hours=1).",
    "parameters": {
        "type": "object",
        "properties": {
            "hours": {
                "type": "number",
                "description": "Hours part of the duration",
            },
            "minutes": {
                "type": "number",
                "description": "Minutes part of the duration",
            },
            "seconds": {
                "type": "integer",
                "description": "Seconds part of the duration",
            },
            "label": {
                "type": "string",
                "description": "Label or name for the timer",
            },
        },
        "required": [],
    },
    "handler": set_timer,
    "danger": "safe",
}
