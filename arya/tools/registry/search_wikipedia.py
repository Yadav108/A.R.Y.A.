from arya.tools.registry._args import text


async def search_wikipedia(args: dict) -> str:
    from arya.tools.knowledge import search_wikipedia as search

    return await search(query=text(args, "query", "Wikipedia"))


TOOL = {
    "name": "search_wikipedia",
    "description": "Search Wikipedia and return a short summary of a topic",
    "parameters": {
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": "The topic to search on Wikipedia",
            },
        },
        "required": ["query"],
    },
    "handler": search_wikipedia,
    "danger": "safe",
}
