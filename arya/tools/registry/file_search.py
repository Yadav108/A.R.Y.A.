from arya.tools.registry._args import text


async def file_search(args: dict) -> str:
    from arya.tools.os_tools import file_search as search

    filename = text(args, "filename", "file search")
    search_path = str(args.get("search_path", "C:\\Users"))
    return await search(filename=filename, search_path=search_path)


TOOL = {
    "name": "file_search",
    "description": "Search for a file by name on Windows",
    "parameters": {
        "type": "object",
        "properties": {
            "filename": {
                "type": "string",
                "description": "The filename or partial filename to search for",
            },
            "search_path": {
                "type": "string",
                "description": "Root directory where search should start",
                "default": "C:\\Users",
            },
        },
        "required": ["filename"],
    },
    "handler": file_search,
    "danger": "safe",
}
