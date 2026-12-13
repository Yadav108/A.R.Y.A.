# Adapted from Ultron by AbuZar-Ansarii (github.com/AbuZar-Ansarii/Ultron), MIT per its README.
"""
Template for a new tool. Copy this file to a name without the leading underscore (files starting with "_" are
never loaded), then fill in TOOL and the handler. ARYA picks it up at the next start.

Rules (checked by arya/core/tool_registry.py; a broken file is logged and skipped, never fatal):
  - name: letters, digits, underscore; must not start with a digit; unique across the folder.
  - description: written for the model. Say when to use the tool, and give an example phrasing.
  - parameters: a JSON schema object (OpenAI style, lower-case types).
  - handler: def or async def; first parameter = the model's arguments as a dict (strings like "null" already
    removed). Name any of these after it to receive them: request, remote, emit_artifact, set_spoken.
    Return the text the model should see. Raise on bad arguments: the model gets "Tool '<name>' failed: …".
  - danger: "safe" (nothing lasting), "reversible" (can be undone), "irreversible". The confirmation rules in
    arya/core/policy.py decide what needs a "yes".
  - Import heavy or optional packages inside the handler, inside try/except ImportError, so a missing package
    turns off this tool only.
"""
from __future__ import annotations


async def say_hello(args: dict, request: str = "") -> str:
    name = str(args.get("name") or "there")
    return f"Hello, {name}! (You said: {request!r})"


TOOL = {
    "name": "say_hello",
    "description": "Greet someone by name. Use for: 'say hello to Sara'.",
    "parameters": {
        "type": "object",
        "properties": {
            "name": {"type": "string", "description": "Who to greet"},
        },
        "required": ["name"],
    },
    "handler": say_hello,
    "danger": "safe",
}
