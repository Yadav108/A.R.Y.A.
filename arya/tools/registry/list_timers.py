async def list_timers(args: dict) -> str:
    from arya.tools.productivity import list_timers as listing

    return await listing()


TOOL = {
    "name": "list_timers",
    "description": "List active timers, reminders and pomodoros with the time remaining on each",
    "parameters": {"type": "object", "properties": {}, "required": []},
    "handler": list_timers,
    "danger": "safe",
}
