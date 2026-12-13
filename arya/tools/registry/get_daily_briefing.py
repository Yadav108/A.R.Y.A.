async def get_daily_briefing(args: dict) -> str:
    from arya.core import llm         # the briefing lives in llm.py (proactive.py's morning briefing uses it too)

    return await llm.get_daily_briefing()


TOOL = {
    "name": "get_daily_briefing",
    "description": "Get a morning briefing with current time, weather, recent notes and system status",
    "parameters": {"type": "object", "properties": {}, "required": []},
    "handler": get_daily_briefing,
    "danger": "safe",
}
