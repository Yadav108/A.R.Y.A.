from arya.tools.registry._args import text


async def set_clipboard(args: dict) -> str:
    from arya.tools.productivity import set_clipboard as write

    return await write(text=text(args, "text", "clipboard"))


TOOL = {
    "name": "set_clipboard",
    "description": "Write or copy text to the clipboard",
    "parameters": {
        "type": "object",
        "properties": {
            "text": {
                "type": "string",
                "description": "Text to copy to clipboard",
            },
        },
        "required": ["text"],
    },
    "handler": set_clipboard,
    "danger": "reversible",    # overwrites what was on the clipboard
}
