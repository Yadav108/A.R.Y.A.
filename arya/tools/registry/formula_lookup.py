from arya.tools.registry._args import text


async def formula_lookup(args: dict) -> str:
    from arya.tools.study import formula_lookup as lookup

    return await lookup(topic=text(args, "topic", "formula_lookup"))


TOOL = {
    "name": "formula_lookup",
    "description": (
        "Look up engineering or math formulas with variables, "
        "units and examples. Use for questions like 'what is the formula for X', "
        "'give me the equation for X'"
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "topic": {
                "type": "string",
                "description": "The formula topic to look up",
            },
        },
        "required": ["topic"],
    },
    "handler": formula_lookup,
    "danger": "safe",
}
