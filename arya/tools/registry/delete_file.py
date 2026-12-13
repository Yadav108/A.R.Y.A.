from arya.core.undo import push_undo


async def delete_file(args: dict) -> str:
    from arya.tools import files

    try:
        path = str(args["path"])
    except KeyError as exc:
        raise RuntimeError(f"Missing argument {exc} for delete_file.") from exc

    def recycled(file) -> None:
        push_undo(f"delete {file.name}", lambda: files.restore_from_recycle_bin(file))

    return await files.delete_file(path=path, on_deleted=recycled)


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
    "danger": "reversible",    # Recycle Bin + "undo that"; policy.py still asks first (ALWAYS_CONFIRM)
}
