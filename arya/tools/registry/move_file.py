import shutil

from arya.core.undo import push_undo


def _move_back(src, dest) -> str:
    if src.exists():
        raise RuntimeError(f"there's a new {src.name} in {src.parent.name} now, so I left both where they are")
    if not dest.exists():
        raise RuntimeError(f"{dest.name} isn't in {dest.parent.name} any more")
    shutil.move(str(dest), str(src))
    return f"{src.name} is back in {src.parent.name}."


async def move_file(args: dict) -> str:
    from arya.tools import files

    try:
        source, destination = str(args["source"]), str(args["destination"])
    except KeyError as exc:
        raise RuntimeError(f"Missing argument {exc} for move_file.") from exc

    def moved(src, dest) -> None:
        verb = "rename" if dest.parent == src.parent else "move"
        push_undo(f"{verb} {src.name} to {dest.name if verb == 'rename' else dest.parent.name}",
                  lambda: _move_back(src, dest))

    return await files.move_file(source=source, destination=destination, on_moved=moved)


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
    "danger": "reversible",    # "undo that" moves it back; policy.py still asks first (ALWAYS_CONFIRM)
}
