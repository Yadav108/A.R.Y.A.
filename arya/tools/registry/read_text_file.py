async def read_text_file(args: dict) -> str:
    from arya.tools import files

    try:
        path = str(args["path"])
    except KeyError as exc:
        raise RuntimeError(f"Missing argument {exc} for read_text_file.") from exc
    return await files.read_text_file(path=path)


TOOL = {
    "name": "read_text_file",
    "description": "Read a plain-text file (txt, md, csv, code…) aloud or to answer questions about it.",
    "parameters": {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "File path, e.g. 'Desktop/todo.txt'"},
        },
        "required": ["path"],
    },
    "handler": read_text_file,
    "danger": "safe",
}
