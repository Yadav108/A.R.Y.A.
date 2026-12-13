from arya.tools.registry._args import text


async def open_url(args: dict) -> str:
    from arya.tools.os_tools import open_url as browse

    return await browse(url=text(args, "url", "URL"))


TOOL = {
    "name": "open_url",
    "description": "Open a URL in the browser",
    "parameters": {
        "type": "object",
        "properties": {
            "url": {
                "type": "string",
                "description": "The URL to open in the default browser",
            },
        },
        "required": ["url"],
    },
    "handler": open_url,
    "danger": "safe",
}
