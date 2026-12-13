import re

from arya.tools.registry._args import text


async def explain_concept(args: dict) -> str:
    topic = text(args, "topic", "explain_concept")
    lowered = topic.lower()
    if "simply" in lowered or "simple" in lowered:
        level = "simple"
    elif "technically" in lowered or "technical" in lowered:
        level = "technical"
    elif "exam" in lowered:
        level = "exam"
    else:
        level = "simple"
    cleaned = re.sub(r"\b(simply|simple|technically|technical|exam)\b", "", topic, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s+", " ", cleaned).strip() or topic

    from arya.tools.study import explain_concept as explain

    return await explain(topic=cleaned, level=level)


TOOL = {
    "name": "explain_concept",
    "description": (
        "Explain any concept or topic clearly, at the level the user asks for. "
        "Use for: 'explain X', 'what is X', 'describe X', 'explain X simply', "
        "'explain X technically', 'explain X for exam'. "
        "Extract the explanation level from the user message and include it "
        "in the topic parameter like: 'PID controller simply' or "
        "'state space technically' or 'transfer function for exam'."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "topic": {
                "type": "string",
                "description": "The concept or topic to explain",
            },
        },
        "required": ["topic"],
    },
    "handler": explain_concept,
    "danger": "safe",
}
