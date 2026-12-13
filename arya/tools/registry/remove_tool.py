# Adapted from Ultron by AbuZar-Ansarii (github.com/AbuZar-Ansarii/Ultron), MIT per its README.
from arya.core import tool_forge


def remove_tool(args: dict) -> str:
    try:
        return tool_forge.remove(str(args.get("name") or ""))
    except tool_forge.ForgeError as exc:
        return f"I can't remove that: {exc}."


TOOL = {
    "name": "remove_tool",
    "description": "Remove one of the tools ARYA wrote for itself (never a built-in tool).",
    "parameters": {
        "type": "object",
        "properties": {"name": {"type": "string", "description": "The tool's name, e.g. shoe_size_eu"}},
        "required": ["name"],
    },
    "handler": remove_tool,
    "danger": "reversible",    # "undo that" brings it back
    "available": tool_forge.enabled,
}
