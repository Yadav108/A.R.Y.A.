import asyncio

from arya.tools.registry._visual import show


async def plot_function(args: dict, emit_artifact=None, set_spoken=None) -> str:
    from arya.knowledge import visuals

    exprs = args.get("expressions") or args.get("expression") or []
    result = await asyncio.to_thread(visuals.plot_function, exprs if isinstance(exprs, list) else [exprs],
                                     args.get("x_min", -10), args.get("x_max", 10), str(args.get("title") or ""))
    return show(result, emit_artifact, set_spoken)


TOOL = {
    "name": "plot_function",
    "description": "Draw a graph of one or more maths functions on screen, e.g. 'plot sin x and cos x', "
                   "'graph e^(-t) times cos(3t)'. Use x (or t) as the variable.",
    "parameters": {
        "type": "object",
        "properties": {
            "expressions": {"type": "array", "items": {"type": "string"},
                            "description": "Expressions like 'sin(x)', 'exp(-0.5*t)*cos(3*t)', 'x^2 - 4'"},
            "x_min": {"type": "number", "description": "Start of the x range as a plain decimal number "
                                                       "(e.g. 0, -3.1416); default -10"},
            "x_max": {"type": "number", "description": "End of the x range as a plain decimal number "
                                                       "(e.g. 6.2832 for 2 pi); default 10"},
            "title": {"type": "string"},
        },
        "required": ["expressions"],
    },
    "handler": plot_function,
    "danger": "safe",
}
