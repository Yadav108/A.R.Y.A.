async def undo_last(args: dict) -> str:
    from arya.core import undo

    return await undo.undo_last()


TOOL = {
    "name": "undo_last",
    "description": "Undo the last thing ARYA changed: a file it moved or deleted, the clipboard, a note it saved, "
                   "the volume or music, a timer it cancelled. Use for: 'undo that', 'undo', 'take that back', "
                   "'put it back'.",
    "parameters": {"type": "object", "properties": {}, "required": []},
    "handler": undo_last,
    "danger": "safe",          # puts back what ARYA just did; it can't itself be undone, and needs no yes
}
