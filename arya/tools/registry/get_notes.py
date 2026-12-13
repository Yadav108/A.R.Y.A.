async def get_notes(args: dict) -> str:
    from arya.tools.notes import get_notes as read

    return await read(tag=args.get("tag"), limit=args.get("limit", 10))


TOOL = {
    "name": "get_notes",
    "description": "Retrieve saved research or study notes, optionally filtered by tag",
    "parameters": {
        "type": "object",
        "properties": {
            "tag": {
                "type": "string",
                "description": "Filter notes by tag",
            },
            "limit": {
                "type": "integer",
                "description": "Max number of notes to return, default 10",
            },
        },
        "required": [],
    },
    "handler": get_notes,
    "danger": "safe",
}
