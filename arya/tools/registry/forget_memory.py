import asyncio

from arya.tools.registry._args import text


async def forget_memory(args: dict) -> str:
    from arya.memory import graph

    name = text(args, "name", "forget_memory")
    if not await asyncio.to_thread(graph.forget, name):
        return f"I had nothing remembered about {name}."
    return f"Forgotten: everything I remembered about {name}, and how it connected to other things."


TOOL = {
    "name": "forget_memory",
    "description": "Forget everything remembered about one person, place, project or thing (only what "
                   "remember_fact stored). Use for: 'forget about Tom', 'delete what you know about the old flat'. "
                   "The user is asked to confirm automatically.",
    "parameters": {
        "type": "object",
        "properties": {
            "name": {"type": "string", "description": "Who or what to forget, e.g. 'Tom'"},
        },
        "required": ["name"],
    },
    "handler": forget_memory,
    "danger": "irreversible",  # gone for good, so it goes through the yes/no gate (arya/core/confirm.py)
}
