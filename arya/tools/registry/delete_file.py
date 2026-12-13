async def delete_file(args: dict) -> str:
    from arya.tools import files

    try:
        path = str(args["path"])
    except KeyError as exc:
        raise RuntimeError(f"Missing argument {exc} for delete_file.") from exc
    return await files.delete_file(path=path)


TOOL = {
    "name": "delete_file",
    "description": "Move a file to the Recycle Bin. The user is asked to confirm automatically.",
    "parameters": {
        "type": "object",
        "properties": {
            "path": {"type": "string",
                     "description": "The file the user named, with its folder, e.g. 'Downloads/<name>'. "
                                    "Never guess a file name."},
        },
        "required": ["path"],
    },
    "handler": delete_file,
    "danger": "reversible",    # goes to the Recycle Bin; policy.py still asks first (ALWAYS_CONFIRM)
}
