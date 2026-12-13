from arya.core.undo import push_undo
from arya.tools.registry._args import text


async def set_clipboard(args: dict) -> str:
    from arya.tools.productivity import set_clipboard as write

    new_text = text(args, "text", "clipboard")
    try:
        import pyperclip

        old = pyperclip.paste()
    except Exception:                       # can't read it: still copy, just without an undo
        old = None
    result = await write(text=new_text)
    if old is not None:
        def put_back() -> str:
            pyperclip.copy(old)
            return "The clipboard has its old text again."
        push_undo("copy that to the clipboard", put_back)
    return result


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
    "danger": "reversible",    # "undo that" puts the old clipboard text back
}
