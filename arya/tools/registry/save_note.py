from arya.tools.registry._args import text


async def save_note(args: dict) -> str:
    content = text(args, "content", "note")
    tag = str(args.get("tag", "general"))
    from arya.tools.notes import save_note as save

    return await save(content=content, tag=tag)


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
