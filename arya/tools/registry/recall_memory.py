import asyncio

from arya.tools.registry._args import text

MIN_SCORE = 0.3          # looser than the prompt's 0.45: the user asked, so a weaker match is still worth saying


async def recall_memory(args: dict) -> str:
    from arya.memory import graph

    query = text(args, "query", "recall_memory")
    hits = await asyncio.to_thread(graph.recall, query, 3, 2, MIN_SCORE)
    if not hits:
        return f"Nothing in memory about {query}."
    return "From memory: " + " | ".join(graph.describe(h) for h in hits)


TOOL = {
    "name": "recall_memory",
    "description": "Look up what the user told you earlier about a person, place, project or thing, and what it "
                   "connects to. Use for: 'what do you know about Anna?', 'who works on the KiCad board?'.",
    "parameters": {
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "Who or what to look up, e.g. 'Anna', 'the KiCad board'"},
        },
        "required": ["query"],
    },
    "handler": recall_memory,
    "danger": "safe",
}
