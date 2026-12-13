from arya.tools.registry._visual import show


async def draw_diagram(args: dict, emit_artifact=None, set_spoken=None) -> str:
    from arya.knowledge import visuals

    title = str(args.get("title") or "")
    result = visuals.diagram(visuals.close_loop(args.get("connections") or [], title), title,
                             str(args.get("direction") or "LR"))
    return show(result, emit_artifact, set_spoken)


TOOL = {
    "name": "draw_diagram",
    "description": "Draw a block diagram or flowchart on screen, e.g. a control loop, signal chain or "
                   "process. Describe it as connections 'From -> To' (optionally 'From -> To : signal'). "
                   "For control loops include the feedback path from the sensor back to the controller "
                   "or summing point.",
    "parameters": {
        "type": "object",
        "properties": {
            "connections": {"type": "array", "items": {"type": "string"},
                            "description": "e.g. ['Setpoint -> Controller', 'Controller -> Motor : voltage', "
                                           "'Motor -> Encoder', 'Encoder -> Controller : feedback']"},
            "title": {"type": "string"},
            "direction": {"type": "string", "enum": ["LR", "TD"],
                          "description": "LR = left to right (block diagrams), TD = top down (flowcharts)"},
        },
        "required": ["connections"],
    },
    "handler": draw_diagram,
    "danger": "safe",
}
