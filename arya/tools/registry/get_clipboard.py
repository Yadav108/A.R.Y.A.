async def get_clipboard(args: dict) -> str:
    from arya.tools.productivity import get_clipboard as read

    return await read()


TOOL = {
    "name": "get_clipboard",
    "description": "Read the current content of the clipboard",
    "parameters": {"type": "object", "properties": {}, "required": []},
    "handler": get_clipboard,
    "danger": "safe",
}
