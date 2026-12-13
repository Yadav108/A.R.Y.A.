from arya.core.undo import push_undo
from arya.tools.registry._args import text


async def save_note(args: dict) -> str:
    content = text(args, "content", "note")
    tag = str(args.get("tag", "general"))
    from arya.tools import notes

    def saved(note_id: int) -> None:
        async def remove() -> str:
            result = await notes.delete_note(note_id)
            return "The note was already gone." if result == "Note not found." else "The note is gone."
        push_undo(f"save the note \"{content[:40]}\"", remove)

    return await notes.save_note(content=content, tag=tag, on_saved=saved)


TOOL = {
    "name": "save_note",
    "description": (
        "Save a research note or study note. Extract the actual note content "
        "from phrases like 'take a note:', 'note this:', 'remember this:', "
        "'save this:'. The content parameter should contain only the note text, "
        "not the trigger phrase."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "content": {
                "type": "string",
                "description": "The note content to save",
            },
            "tag": {
                "type": "string",
                "description": "Category tag like 'thesis', 'exam', 'idea', 'general'",
            },
        },
        "required": ["content"],
    },
    "handler": save_note,
    "danger": "reversible",
}
