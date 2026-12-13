import asyncio

from arya.core.undo import push_undo
from arya.tools.registry._args import text


async def remember_fact(args: dict) -> str:
    from arya.memory import graph

    name = text(args, "name", "remember_fact").strip()
    kind = str(args.get("kind") or "").strip() or None
    fact = str(args.get("fact") or "").strip()
    other = str(args.get("related_to") or "").strip()
    relation = str(args.get("relation") or "").strip() or "related to"

    touched = [name] + ([other] if other else [])
    before = {n: await asyncio.to_thread(graph.snapshot, n) for n in touched}

    def store() -> None:
        graph.remember(name, kind, label=name, properties={"facts": [fact]} if fact else None)
        if other:
            graph.link(name, relation, other)
    await asyncio.to_thread(store)

    def put_back() -> str:
        for n in reversed(touched):
            graph.restore(before[n], n)
        return "I've forgotten it again."
    push_undo(f"remember {name}" + (f" {relation} {other}" if other else ""), put_back)
    said = f"Remembered: {name}" + (f" — {fact}" if fact else "") + (f"; {name} {relation} {other}" if other else "")
    return said + "."


TOOL = {
    "name": "remember_fact",
    "description": "Remember something the user tells you about a person, place, project or thing, and how it "
                   "connects to something else, so you can use it in later conversations. Use for: 'Anna is my "
                   "lab partner', 'my thesis is about soft robots', 'Tom works on the KiCad board with me'. "
                   "Not for notes to read later (save_note) or reminders (set_reminder).",
    "parameters": {
        "type": "object",
        "properties": {
            "name": {"type": "string", "description": "Who or what it is about, e.g. 'Anna', 'KiCad board'"},
            "kind": {"type": "string", "enum": ["person", "place", "project", "organisation", "thing", "event"],
                     "description": "What kind of thing the name is"},
            "fact": {"type": "string", "description": "What to remember about it, e.g. 'my lab partner'"},
            "related_to": {"type": "string", "description": "Optional: another person/place/project it connects to"},
            "relation": {"type": "string", "description": "Optional: how, e.g. 'works on', 'lives in', 'part of'"},
        },
        "required": ["name"],
    },
    "handler": remember_fact,
    "danger": "reversible",    # "undo that" puts the memory back as it was
}
