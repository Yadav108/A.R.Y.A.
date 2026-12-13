from arya.core.undo import push_undo

# What reverses what. next/previous/stop have no reverse that's worth pretending about.
_INVERSE = {"pause": "play", "play": "pause", "play_music": "pause", "volume_up": "volume_down",
            "volume_down": "volume_up", "mute": "mute"}
_LABEL = {"pause": "pause the music", "play": "start the music", "play_music": "start the music",
          "volume_up": "turn the volume up", "volume_down": "turn the volume down", "mute": "mute"}


async def media_control(args: dict) -> str:
    from arya.tools import media

    # Each volume key press is 2 %, so percent -> presses ("by 15%" = 8 presses ≈ 16 %).
    if args.get("percent") is not None:
        steps = max(1, round(float(args["percent"]) / 2))
    elif args.get("steps") is not None:
        steps = int(args["steps"])
    else:
        steps = 5
    action = str(args.get("action", ""))
    result = await media.media_control(action=action, steps=steps)

    key = action.strip().lower().replace(" ", "_").replace("-", "_")
    key = media._ALIASES.get(key, key)
    changed = not result.startswith(("It's already", "Unknown media action"))
    if key in _INVERSE and changed:
        inverse = _INVERSE[key]

        async def reverse() -> str:
            return await media.media_control(action=inverse, steps=steps)
        push_undo(_LABEL[key], reverse)
    return result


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
    "danger": "reversible",    # pause/play, volume and mute can be undone; next/previous can't
}
