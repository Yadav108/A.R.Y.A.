async def get_battery(args: dict) -> str:
    from arya.tools.system_info import get_battery as read

    return await read()


TOOL = {
    "name": "get_battery",
    "description": "Get current battery percentage and charging status",
    "parameters": {"type": "object", "properties": {}, "required": []},
    "handler": get_battery,
    "danger": "safe",
}
