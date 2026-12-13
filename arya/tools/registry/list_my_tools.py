# Adapted from Ultron by AbuZar-Ansarii (github.com/AbuZar-Ansarii/Ultron), MIT per its README.
from arya.core import tool_forge


def list_my_tools(args: dict) -> str:
    approved, pending = tool_forge.listing()
    if not approved and not pending:
        return "I haven't written any tools of my own yet."
    parts = []
    if approved:
        parts.append("Tools I wrote: " + "; ".join(f"{n} ({d})" for n, d in approved.items()) + ".")
    if pending:
        parts.append("Written but not added (you didn't say yes): " + ", ".join(pending) + ".")
    return " ".join(parts)


TOOL = {
    "name": "list_my_tools",
    "description": "List the tools ARYA wrote for itself (added ones and ones still waiting for a yes).",
    "parameters": {"type": "object", "properties": {}, "required": []},
    "handler": list_my_tools,
    "danger": "safe",
    "available": tool_forge.enabled,
}
