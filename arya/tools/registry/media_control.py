async def media_control(args: dict) -> str:
    from arya.tools.media import media_control as control

    # Each volume key press is 2 %, so percent -> presses ("by 15%" = 8 presses ≈ 16 %).
    if args.get("percent") is not None:
        steps = max(1, round(float(args["percent"]) / 2))
    elif args.get("steps") is not None:
        steps = int(args["steps"])
    else:
        steps = 5
    return await control(action=str(args.get("action", "")), steps=steps)


TOOL = {
    "name": "media_control",
    "description": (
        "Control music/video playback and system volume on the PC. "
        "Use for: 'pause', 'resume', 'play music', 'next song', 'skip', "
        "'previous track', 'volume up', 'turn it down', 'mute', 'unmute'."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": [
                    "play", "pause", "next", "previous", "stop",
                    "volume_up", "volume_down", "mute",
                ],
                "description": "The media action. 'mute' toggles mute on/off.",
            },
            "percent": {
                "type": "integer",
                "description": "For volume_up/volume_down: how many percent to change, as the user said "
                               "it ('by 15%' -> 15). Default 10.",
            },
        },
        "required": ["action"],
    },
    "handler": media_control,
    "danger": "reversible",
}
