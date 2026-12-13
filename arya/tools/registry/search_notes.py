from arya.tools.registry._args import text


async def search_notes(args: dict) -> str:
    from arya.tools.notes import search_notes as search

    return await search(keyword=text(args, "keyword", "search_notes"))


TOOL = {
    "name": "search_notes",
    "description": "Search through saved notes by keyword",
    "parameters": {
        "type": "object",
        "properties": {
            "keyword": {
                "type": "string",
                "description": "Keyword to search in notes",
            },
        },
        "required": ["keyword"],
    },
    "handler": search_notes,
    "danger": "safe",
}
