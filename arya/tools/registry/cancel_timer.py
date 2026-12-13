from arya.core.undo import push_undo


async def cancel_timer(args: dict) -> str:
    from arya.tools import productivity

    def cancelled(items) -> None:
        again = [(kind, label, left) for kind, label, left in items if kind in ("timer", "reminder") and left > 1]
        if not again:
            return                              # a pomodoro's cycle can't be picked up in the middle

        async def restart() -> str:
            for kind, label, left in again:
                if kind == "timer":
                    await productivity.set_timer(duration_seconds=round(left), label=label)
                else:
                    await productivity.set_reminder(message=label, in_minutes=left / 60)
            return "It's running again with the time it had left."
        names = ", ".join(f"{kind} '{label}'" for kind, label, _ in again)
        push_undo(f"cancel the {names}", restart)

    return await productivity.cancel_timer(label=args.get("label"), on_cancelled=cancelled)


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
    "danger": "reversible",    # timers and reminders restart with the time they had left (not pomodoros)
}
