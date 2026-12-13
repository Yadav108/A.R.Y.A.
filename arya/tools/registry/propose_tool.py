# Adapted from Ultron by AbuZar-Ansarii (github.com/AbuZar-Ansarii/Ultron), MIT per its README.
"""Ultron's self_evolution "synthesize" step, rebuilt around ARYA's checks and the user's yes
(arya/core/tool_forge.py has the whole story)."""
from arya.core import tool_forge


async def propose_tool(args: dict, request: str = "", emit_artifact=None) -> str:
    import json

    from arya.core import policy

    name = str(args.get("name") or "").strip().lower()
    try:
        p = await tool_forge.write_tool(name, str(args.get("task") or args.get("description") or ""), request)
    except tool_forge.ForgeError as exc:
        return (f"I tried to write the tool {name or '(no name)'} but it didn't pass my checks: {exc}. "
                "Tell the user it didn't work and why, briefly.")
    if emit_artifact is not None:
        emit_artifact("VISUAL", {"type": "code", "code": p.code,
                                 "caption": f"New tool '{p.name}', written by ARYA; not added until you say yes"})
    first_args, first_result = p.tests[0]
    question = (f"I've written a tool called {p.name}. Tested with {json.dumps(first_args)}, it said: "
                f"\"{first_result[:120]}\" The code is on the screen. Check that's right: shall I add it to my "
                "tools? Say yes or no.")

    def add_it() -> str:                                 # runs on the user's yes, never before
        try:
            return tool_forge.install(p.name, expected_sha=p.sha)
        except tool_forge.ForgeError as exc:
            return f"I didn't add the tool: {exc}."

    question = policy.offer("propose_tool", {"name": p.name, "sha256": p.sha}, question, run=add_it,
                            title=f"the tool {p.name}")
    raise policy.ConfirmationRequired(question)


TOOL = {
    "name": "propose_tool",
    "description": ("Write a NEW tool for yourself, only when the user asks you to make or teach yourself one "
                    "(e.g. 'make yourself a tool that converts shoe sizes'). Only for calculations or text work, "
                    "never files, internet, programs or settings. You give the name and the task; the code is "
                    "written and tested next, and the user must say yes before it's added."),
    "parameters": {
        "type": "object",
        "properties": {
            "name": {"type": "string", "description": "lower_snake_case, e.g. shoe_size_eu"},
            "task": {"type": "string",
                     "description": "What the tool should do, with its inputs, e.g. 'convert a UK shoe size to EU'"},
        },
        "required": ["name", "task"],
    },
    "handler": propose_tool,
    "danger": "reversible",    # asks the user itself after the checks; "undo that" removes an added tool
    "available": tool_forge.enabled,
}
