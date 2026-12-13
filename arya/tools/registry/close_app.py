async def close_app(args: dict) -> str:
    from arya.tools import files

    try:
        app_name = str(args["app_name"])
    except KeyError as exc:
        raise RuntimeError(f"Missing argument {exc} for close_app.") from exc
    return await files.close_app(app_name=app_name)


TOOL = {
    "name": "close_app",
    "description": "Close a running application's windows. The user is asked to confirm automatically.",
    "parameters": {
        "type": "object",
        "properties": {
            "app_name": {"type": "string", "description": "e.g. 'Spotify', 'Chrome', 'Word'"},
        },
        "required": ["app_name"],
    },
    "handler": close_app,
    "danger": "irreversible",  # unsaved work in that app is lost
}
