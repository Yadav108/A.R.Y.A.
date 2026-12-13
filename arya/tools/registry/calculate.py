from arya.tools.registry._args import text


async def calculate(args: dict) -> str:
    from arya.tools.knowledge import calculate as compute

    return await compute(expression=text(args, "expression", "calculation"))


TOOL = {
    "name": "calculate",
    "description": "Exact maths — use it for EVERY number you give instead of calculating yourself: "
                   "arithmetic, sqrt, exp, log, sin/cos/tan, pi, percentages, solving equations, "
                   "derivatives, integrals and unit conversions.",
    "parameters": {
        "type": "object",
        "properties": {
            "expression": {
                "type": "string",
                "description": "e.g. '100*exp(-0.3*pi/sqrt(1-0.3^2))', '15 percent of 240', "
                               "'solve x^2 - 5x + 6 = 0', 'derivative of x^3*sin(x)', "
                               "'integral of x^2 from 0 to 3', '90 km/h to m/s'",
            },
        },
        "required": ["expression"],
    },
    "handler": calculate,
    "danger": "safe",
}
