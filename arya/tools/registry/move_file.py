async def move_file(args: dict) -> str:
    from arya.tools import files

    try:
        source, destination = str(args["source"]), str(args["destination"])
    except KeyError as exc:
        raise RuntimeError(f"Missing argument {exc} for move_file.") from exc
    return await files.move_file(source=source, destination=destination)


TOOL = {
    "name": "move_file",
    "description": "Move or rename a file. The user is asked to confirm automatically.",
    "parameters": {
        "type": "object",
        "properties": {
            "source": {"type": "string", "description": "The file to move, e.g. 'Downloads/report.pdf'"},
            "destination": {"type": "string",
                            "description": "Target folder (e.g. 'Documents') or new file name to rename"},
        },
        "required": ["source", "destination"],
    },
    "handler": move_file,
    "danger": "reversible",    # can be moved back; policy.py still asks first (ALWAYS_CONFIRM)
}
