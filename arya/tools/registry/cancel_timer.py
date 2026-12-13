async def cancel_timer(args: dict) -> str:
    from arya.tools.productivity import cancel_timer as cancel

    return await cancel(label=args.get("label"))


TOOL = {
    "name": "cancel_timer",
    "description": "Cancel an active timer, reminder or pomodoro by its label, or all of them if no label is given",
    "parameters": {
        "type": "object",
        "properties": {
            "label": {
                "type": "string",
                "description": "Label (or part of it) of the timer to cancel; omit to cancel all",
            },
        },
        "required": [],
    },
    "handler": cancel_timer,
    "danger": "reversible",
}
