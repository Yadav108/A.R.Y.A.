from arya.tools.registry._args import text


async def open_app(args: dict) -> str:
    from arya.tools.os_tools import open_app as launch

    return await launch(app_name=text(args, "app_name", "app"))


TOOL = {
    "name": "open_app",
    "description": "Open an application on Windows by name",
    "parameters": {
        "type": "object",
        "properties": {
            "app_name": {
                "type": "string",
                "description": "The name of the application to open",
            },
        },
        "required": ["app_name"],
    },
    "handler": open_app,
    "danger": "safe",
}
