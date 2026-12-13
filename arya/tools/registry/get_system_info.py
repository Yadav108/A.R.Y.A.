async def get_system_info(args: dict) -> str:
    from arya.tools.system_info import get_system_info as read

    return await read()


TOOL = {
    "name": "get_system_info",
    "description": "Get current CPU usage and RAM usage of the computer",
    "parameters": {"type": "object", "properties": {}, "required": []},
    "handler": get_system_info,
    "danger": "safe",
}
