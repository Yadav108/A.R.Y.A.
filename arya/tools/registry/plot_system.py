import asyncio

from arya.tools.registry._visual import show


async def plot_system(args: dict, emit_artifact=None, set_spoken=None) -> str:
    from arya.knowledge import visuals

    result = await asyncio.to_thread(
        visuals.plot_system, str(args.get("kind") or "step"), args.get("numerator"), args.get("denominator"),
        args.get("natural_frequency"), args.get("damping_ratio"), args.get("time_constant"), args.get("gain"))
    return show(result, emit_artifact, set_spoken)


TOOL = {
    "name": "plot_system",
    "description": "Plot the step, impulse or Bode response of a control system on screen and compute "
                   "overshoot, rise/settling time, bandwidth and stability. Give a transfer function "
                   "(numerator/denominator coefficients, highest power of s first), or a second-order "
                   "system (natural_frequency + damping_ratio), or a first-order one (time_constant).",
    "parameters": {
        "type": "object",
        "properties": {
            "kind": {"type": "string", "enum": ["step", "impulse", "bode"]},
            "numerator": {"type": "array", "items": {"type": "number"},
                          "description": "e.g. [10] for 10"},
            "denominator": {"type": "array", "items": {"type": "number"},
                            "description": "e.g. [1, 2, 10] for s^2 + 2s + 10"},
            "natural_frequency": {"type": "number", "description": "ωn in rad/s"},
            "damping_ratio": {"type": "number", "description": "ζ"},
            "time_constant": {"type": "number", "description": "τ in seconds (first-order system)"},
            "gain": {"type": "number", "description": "static gain K (default 1)"},
        },
        "required": ["kind"],
    },
    "handler": plot_system,
    "danger": "safe",
}
