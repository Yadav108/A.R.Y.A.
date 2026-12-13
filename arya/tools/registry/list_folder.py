async def list_folder(args: dict) -> str:
    from arya.tools import files

    return await files.list_folder(path=str(args.get("path", "Downloads")), limit=int(args.get("limit") or 15))


TOOL = {
    "name": "list_folder",
    "description": "List the most recent files in a folder, e.g. 'what's in my Downloads'.",
    "parameters": {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "Folder, e.g. 'Downloads', 'Desktop', 'Documents/Thesis'"},
            "limit": {"type": "integer", "description": "How many items to list (default 15)"},
        },
        "required": ["path"],
    },
    "handler": list_folder,
    "danger": "safe",
}
