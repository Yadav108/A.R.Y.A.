"""
Voice commands for the room camera, plugged into ARYA's turn pipeline (arya/core/llm.py) like the other skills:
`matches(message)` decides, `handle(message, remote)` answers with (reply, artifacts).

  "camera on" / "camera off"                       start / stop the room camera (remembered across restarts)
  "look left" / "look up 20 degrees" / "pan right" pan/tilt (30 deg by default, "a bit" = 10)
  "save this view as door" / "look at the door"    presets
  "go home" / "calibrate camera"                    back to home / full motor recalibration
  "who's there?" / "is anyone home?" / "is Sara here?"
  "remember my face" / "remember Sara's face" / "forget Sara's face"
  "track me" / "follow me" / "track Sara" / "stop tracking"
  "what do you see?" / "describe the room"           one still: local model, or the cloud after a yes
  "look at me"                                       centre on you once, then stay still
  "camera privacy on/off" / "cover the camera"     lens mask + no processing (remembered); "privacy on" while the
                                                   camera runs = camera privacy + ARYA's offline mode
  "camera status"

Phrases that mean something else elsewhere ("look up …", "what do you see?", "look at me") are only taken while
the room camera is running, and only in the exact short forms above.
From the phone only "camera status" and "who's there?" (names, never pictures) work; everything else is refused,
like the laptop webcam.
"""
from __future__ import annotations

import asyncio
import os
import re
from typing import Callable

from arya.vision import service as vision
from arya.vision.detectors.faces import EnrollError
from arya.vision.logs import get_logger
from arya.vision.service import VisionError

log = get_logger("skills")

Reply = tuple[str, list]

_PRE = r"^\W*(?:(?:hey|ok|okay)\W+)?(?:arya\W+)?(?:please\W+)?(?:can\s+you\W+|could\s+you\W+)?"
_END = r"(?:\s+please)?\W*$"
_NUM_WORDS = {"five": 5, "ten": 10, "fifteen": 15, "twenty": 20, "thirty": 30, "forty": 40, "forty-five": 45,
              "fifty": 50, "sixty": 60, "ninety": 90}
_AMOUNT = r"(?:\s+(?:by\s+)?(?P<deg>\d{1,3}|" + "|".join(_NUM_WORDS) + r")\s*(?:degrees?|deg|°)?)?"
_SMALL = r"(?P<small>\s+(?:a\s+(?:bit|little)(?:\s+(?:more|further))?|slightly))?"

CAMERA_ON = re.compile(_PRE + r"(?:(?:turn|switch)\s+on\s+(?:the\s+)?room\s+camera|(?:room\s+)?camera\s+on|"
                       r"(?:start|enable)\s+(?:the\s+)?room\s+camera)" + _END, re.I)
CAMERA_OFF = re.compile(_PRE + r"(?:(?:turn|switch)\s+off\s+(?:the\s+)?room\s+camera|(?:room\s+)?camera\s+off|"
                        r"(?:stop|disable)\s+(?:the\s+)?room\s+camera)" + _END, re.I)
LOOK = re.compile(_PRE + r"(?:(?:camera|room\s+camera)\W+)?(?:look|turn|pan|tilt|move|point)"
                  r"(?:\s+(?:the\s+)?(?:room\s+)?camera)?" + _SMALL
                  + r"\s+(?P<dir>left|right|up|down)" + _SMALL.replace("small", "small2") + _AMOUNT + _END, re.I)
SAVE_PRESET = re.compile(_PRE + r"(?:save|remember|store)\s+(?:this|the\s+current)\s+(?:view|position|spot|angle)"
                         r"\s+as\s+(?:the\s+)?(?P<name>[a-z][a-z' \-]{0,30}?)" + _END, re.I)
LOOK_AT = re.compile(_PRE + r"(?:look|turn|point)\s+(?:the\s+camera\s+)?(?:at|towards?)\s+(?:the\s+)?"
                     r"(?P<name>[a-z][a-z' \-]{0,30}?)" + _END, re.I)
HOME = re.compile(_PRE + r"(?:(?:camera\W+)?go\s+home|(?:camera|look)\s+(?:back\s+)?home|"
                  r"(?:reset|centre|center)\s+the\s+(?:room\s+)?camera|look\s+straight\s+ahead)" + _END, re.I)
CALIBRATE = re.compile(_PRE + r"(?:re)?calibrate\s+(?:the\s+)?(?:room\s+)?camera" + _END, re.I)
WHO = re.compile(_PRE + r"(?:who(?:'s|\s+is)\s+(?:there|here|in\s+(?:the|my)\s+room|at\s+home|in\s+view)|"
                 r"is\s+(?:any\s?one|some\s?one|any\s?body|some\s?body)\s+(?:there|here|home|in\s+(?:the|my)\s+room)|"
                 r"(?:do\s+you\s+)?see\s+any\s?one)" + _END, re.I)
IS_NAME_HERE = re.compile(_PRE + r"is\s+(?P<name>[a-z][a-z'\-]{1,20})\s+(?:there|here|home|in\s+(?:the|my)\s+room)"
                          + _END, re.I)
REMEMBER_FACE = re.compile(_PRE + r"(?:remember|learn|save)\s+(?:my|(?P<name>[a-z][a-z\-]{1,20})(?:'s|')?)"
                           r"\s+face" + _END, re.I)
FORGET_FACE = re.compile(_PRE + r"(?:forget|delete|remove)\s+(?:my|(?P<name>[a-z][a-z\-]{1,20})(?:'s|')?)"
                         r"\s+face" + _END, re.I)
TRACK = re.compile(_PRE + r"(?:track|follow|keep\s+(?:an\s+eye\s+on|following|tracking))\s+"
                   r"(?:me|(?P<name>[a-z][a-z'\-]{1,20}))(?:\s+(?:around|with\s+the\s+camera))?" + _END
                   + r"|" + _PRE + r"start\s+(?:tracking|following)(?:\s+me)?" + _END, re.I)
STOP_TRACK = re.compile(_PRE + r"(?:stop|quit|cancel)\s+(?:tracking|following)(?:\s+(?:me|him|her|them))?" + _END
                        + r"|" + _PRE + r"(?:don'?t|do\s+not)\s+follow\s+me" + _END, re.I)
LOOK_AT_ME = re.compile(_PRE + r"(?:look|turn)\s+(?:at|towards?)\s+me" + _END, re.I)
DESCRIBE = re.compile(_PRE + r"(?:what\s+(?:do|can)\s+you\s+see(?:\s+(?:now|in\s+the\s+room|right\s+now))?|"
                      r"what\s+does\s+the\s+(?:room\s+)?camera\s+see|describe\s+(?:the|my)\s+room|"
                      r"what(?:'s|\s+is)\s+(?:happening|going\s+on)\s+in\s+(?:the|my)\s+room|"
                      r"look\s+around\s+and\s+tell\s+me\s+what\s+you\s+see)" + _END, re.I)
CAMERA_PRIVACY = re.compile(_PRE + r"(?:(?:room\s+)?camera\s+privacy(?:\s+mode)?\s+(?P<a>on|off)|"
                            r"(?:turn|switch)\s+(?P<b>on|off)\s+(?:the\s+)?(?:room\s+)?camera(?:'s)?\s+privacy"
                            r"(?:\s+mode)?|(?P<c>enable|disable)\s+(?:the\s+)?camera\s+privacy(?:\s+mode)?|"
                            r"(?P<d>cover|uncover)\s+the\s+(?:room\s+)?camera(?:\s+lens)?)" + _END, re.I)
PLAIN_PRIVACY = re.compile(_PRE + r"(?:privacy(?:\s+mode)?\s+(?P<a>on|off)|(?:turn|switch)\s+(?P<b>on|off)\s+"
                           r"(?:the\s+)?privacy(?:\s+mode)?|(?P<c>enable|disable)\s+(?:the\s+)?privacy(?:\s+mode)?)"
                           + _END, re.I)
STATUS = re.compile(_PRE + r"(?:(?:room\s+)?camera\s+(?:status|health|check)|"
                    r"(?:is|how(?:'s|\s+is))\s+the\s+(?:room\s+)?camera(?:\s+(?:on|working|online|doing))?)" + _END,
                    re.I)

_REMOTE_OK = (STATUS, WHO, IS_NAME_HERE)
_NOT_PRESETS = {"me", "this", "that", "it", "him", "her", "them", "my screen", "the screen", "screen", "camera"}


def _svc() -> vision.VisionService | None:
    s = vision.get()
    return s if s is not None and s.running else None


def _preset_names() -> list[str]:
    s = _svc()
    if s is None:
        return []
    try:
        return s.presets()
    except Exception:
        return []


def _configured() -> bool:
    """A room camera exists at all (TAPO_HOST in .env, loaded by arya.core.llm at import)."""
    return vision.get() is not None or bool(os.getenv("TAPO_HOST"))


def _enrolled(name: str) -> bool:
    s = vision.get()
    return bool(s and s.faces and name in s.faces.db)


def matches(message: str) -> bool:
    text = (message or "").strip()
    if not text or len(text) > 120:
        return False
    if CAMERA_ON.match(text) or CAMERA_OFF.match(text) or STATUS.match(text):
        return True
    if not _configured():                  # no room camera: leave every other phrase to the rest of ARYA
        return False
    if CAMERA_PRIVACY.match(text):
        return True
    if REMEMBER_FACE.match(text) or FORGET_FACE.match(text) or CALIBRATE.match(text):
        return True
    if SAVE_PRESET.match(text) or WHO.match(text) or STOP_TRACK.match(text):
        return True
    m = TRACK.match(text)
    if m and (not m.group("name") or _enrolled(m.group("name"))):      # "track Amazon" isn't a person here
        return True
    if _svc() is None:                     # the ambiguous ones only while the camera runs
        return False
    if LOOK.match(text) or HOME.match(text) or LOOK_AT_ME.match(text) or DESCRIBE.match(text) \
            or PLAIN_PRIVACY.match(text):
        return True
    m = IS_NAME_HERE.match(text)
    if m and vision.get() and vision.get().faces and m.group("name") in vision.get().faces.db:
        return True
    m = LOOK_AT.match(text)
    if m and m.group("name").strip().lower() not in _NOT_PRESETS:
        return m.group("name").strip().lower() in _preset_names()
    return False


_ERRORS: dict[str, str] = {
    "off": "The room camera is off. Say \"camera on\" to start it.",
    "not_configured": "The room camera isn't set up yet: add TAPO_HOST, TAPO_USER and TAPO_PASSWORD to the .env "
                      "file, then say \"camera on\".",
    "privacy": "The camera is in privacy mode, so I can't see anything. Say \"camera privacy off\" first.",
    "offline": "My camera is offline. I'll keep trying to reconnect.",
    "no_ptz": "This camera can't pan or tilt the way it's set up.",
    "ptz_failed": "The camera didn't respond to that move.",
    "limit": "That's as far as I can turn that way.",
    "no_models": "I don't have the {detail} model yet. Run tools\\vision_models.py on the laptop.",
    "not_calibrated": "I need calibrating before I can follow anyone. Run tools\\vision_calibrate_ptz.py once.",
}


def _error_text(exc: VisionError) -> str:
    return _ERRORS.get(exc.code, "Something went wrong with the camera.").format(detail=exc.detail or "")


def _owner() -> str:
    s = vision.get()
    return (s.settings.owner if s else "") or os.getenv("USER_NAME", "")


def _list(names: list[str]) -> str:
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


async def _run(fn: Callable, *args):
    return await asyncio.to_thread(fn, *args)


async def handle(message: str, remote: bool = False) -> Reply | None:
    if not matches(message):
        return None
    text = message.strip()
    privacy = _privacy_request(text)
    if privacy is not None:
        on, plain = privacy
        if remote and not on:
            return ("For privacy, the room camera can only be uncovered at the laptop. Say \"camera privacy off\" "
                    "there."), []
        return await _privacy(on, plain), []
    if remote and not any(p.match(text) for p in _REMOTE_OK):
        return ("For privacy I only move or use the room camera when you ask at the laptop. From here I can tell "
                "you the camera status, or who's in the room."), []
    try:
        return await _dispatch(text)
    except VisionError as exc:
        log.info("%s -> %s", text, exc)
        return _error_text(exc), []


def _privacy_request(text: str) -> tuple[bool, bool] | None:
    """(on, plain) for a privacy command, else None. Plain "privacy on" only while the room camera runs."""
    m = CAMERA_PRIVACY.match(text)
    plain = False
    if m is None and _svc() is not None:
        m, plain = PLAIN_PRIVACY.match(text), True
    if m is None:
        return None
    word = next(g for g in m.groups() if g).lower()
    return word in {"on", "enable", "cover"}, plain


async def _privacy(on: bool, plain: bool) -> str:
    from arya.core.audit import log_event
    _, lens = await _run(vision.set_privacy, on)
    log_event("camera_privacy", on=on, lens=lens)
    if on:
        if plain:
            await _run(vision.brain_offline)
        text = ("Camera privacy on: the lens is covered and I've stopped watching." if lens else
                "Camera privacy on: I've stopped watching, but I couldn't cover the lens on the camera itself.")
        return text + (" My brain is in offline mode too." if plain else "")
    text = ("Camera privacy off: the lens is uncovered." if lens else
            "Camera privacy off. I couldn't change the lens setting on the camera itself.")
    if plain:
        text += " Offline mode stays on; switch back to Cloud in the app if you want it."
    return text


async def _dispatch(text: str) -> Reply:
    from arya.core.audit import log_event

    if CAMERA_ON.match(text):
        s = vision.get()
        if s is not None and s.running:
            return "The room camera is already on.", []
        try:
            await _run(vision.set_enabled, True)
        except VisionError as exc:
            return _error_text(exc), []
        log_event("room_camera", on=True)
        return "Room camera on. Everything it sees stays on this laptop.", []
    if CAMERA_OFF.match(text):
        await _run(vision.set_enabled, False)
        log_event("room_camera", on=False)
        return "Room camera off. I've stopped watching.", []

    if STATUS.match(text):
        return _status_text(), []

    s = vision.get()
    if s is None or not s.running:
        raise VisionError("off" if _configured() else "not_configured")

    if WHO.match(text):
        seen = await _run(s.who_is_there)
        return _who_text(seen), []
    m = IS_NAME_HERE.match(text)
    if m:
        name = m.group("name").strip()
        seen = await _run(s.who_is_there)
        if any(n.lower() == name.lower() for n in seen.names):
            return f"Yes, {name.title()} is here.", []
        if s.presence.is_present(name):
            return f"{name.title()} was here a moment ago, but I can't see their face right now.", []
        return f"I don't see {name.title()} right now.", []

    m = REMEMBER_FACE.match(text)
    if m:
        name = (m.group("name") or "").strip() or _owner()
        if not name:
            return "Whose face should I remember? Say \"remember Sara's face\", or set USER_NAME for yours.", []
        try:
            n = await _run(s.enroll, name)
        except EnrollError as exc:
            if "more than one" in str(exc):
                return "I can see more than one face. Please be alone in view and ask again.", []
            if "isn't a name" in str(exc):
                return "I can't save that as a name.", []
            return "I couldn't see a face clearly. Face the camera, a metre or two away, and ask again.", []
        log_event("face_enrolled", samples=n)                # never the name: the action log has no personal data
        who = "your" if name.lower() == _owner().lower() else f"{name.title()}'s"
        return f"Got it. I'll recognise {who} face from now on.", []
    m = FORGET_FACE.match(text)
    if m:
        name = (m.group("name") or "").strip() or _owner()
        gone = await _run(s.forget_face, name)
        log_event("face_forgotten", found=gone)
        return (f"Done. I've deleted {name.title()}'s face data." if gone
                else f"I didn't have {name.title()}'s face saved."), []

    if DESCRIBE.match(text):
        return await _describe(s, text)
    if STOP_TRACK.match(text):
        was = await _run(s.stop_tracking)
        return ("Okay, I've stopped following." if was else "I wasn't following anyone."), []
    m = TRACK.match(text)
    if m:
        name = (m.group("name") or "").strip() or _owner() or None
        await _run(s.track, name)
        log_event("tracking_started")
        who = "you" if not name or name.lower() == _owner().lower() else name.title()
        return f"Following {who}. Say \"stop tracking\" when you're done.", []
    if LOOK_AT_ME.match(text):
        await _run(s.track, _owner() or None, True)
        return "Looking for you.", []

    m = SAVE_PRESET.match(text)
    if m:
        name = m.group("name").strip().lower()
        await _run(s.save_preset, name)
        return f"Saved this view as \"{name}\". Say \"look at the {name}\" to come back here.", []
    if CALIBRATE.match(text):
        await _run(s.calibrate_motor)
        return "Calibrated. The camera swept end to end and is centred again.", []
    if HOME.match(text):
        await _run(s.go_home)
        return "Back to the home position.", []
    m = LOOK.match(text)
    if m:
        return await _look(s, m), []
    m = LOOK_AT.match(text)
    if m:
        name = m.group("name").strip().lower()
        await _run(s.goto_preset, name)
        return f"Looking at the {name}.", []
    return "I'm not sure what to do with the camera there.", []


async def _look(s: vision.VisionService, m: re.Match) -> str:
    deg_text = m.group("deg")
    if deg_text:
        deg = float(_NUM_WORDS.get(deg_text.lower(), deg_text) if not deg_text.isdigit() else deg_text)
    elif m.group("small") or m.group("small2"):
        deg = 10.0
    else:
        deg = s.settings.ptz.look_step_deg
    deg = max(1.0, min(deg, 180.0))
    direction = m.group("dir").lower()
    pan, tilt = {"left": (-deg, 0), "right": (deg, 0), "up": (0, deg), "down": (0, -deg)}[direction]
    result = await _run(s.look, pan, tilt)
    if result.clipped:
        return f"Turned {direction} as far as I can."
    return "Okay."


async def _describe(s: vision.VisionService, text: str) -> Reply:
    """One stream1 still: shown in the app (memory only), then described locally or, after asking, by the cloud."""
    from arya.core.audit import log_event
    from arya.knowledge import visuals
    from arya.vision import describe as D

    cfg = s.settings.describe
    image = D.downscale(await _run(s.still), cfg.max_side)
    image_id = visuals._store(D.encode(image))
    shown = ("VISUAL", {"type": "image", "id": image_id, "caption": "Room camera (kept in memory only)"})
    log_event("room_camera_still", size=f"{image.shape[1]}x{image.shape[0]}", provider=cfg.provider)
    if cfg.provider == "off":
        return "Here's what the room camera sees; it's on the screen.", [shown]
    if cfg.provider == "ollama":
        try:
            reply = await _run(D.OllamaDescriber(cfg.ollama_model).describe, D.encode(image, "jpeg"), "")
        except Exception as exc:
            log.warning("local vision model failed: %s", exc)
            return ("Here's what the room camera sees; it's on the screen. The local vision model didn't answer "
                    f"(is {cfg.ollama_model} pulled in Ollama?)."), [shown]
        return reply, [shown]
    from arya.core import policy, router
    if not router.cloud_available():
        return ("Here's what the room camera sees; it's on the screen. Describing a picture needs a vision model: "
                "the cloud one isn't set up, or set VISION_DESCRIBE=ollama for a local one."), [shown]
    return policy.offer("screen_vision", {"image_id": image_id, "question": "Describe briefly what this photo shows.",
                                          "title": D.TITLE},
                        "I've taken a picture with the room camera; it's on the screen. Want me to send this one "
                        "picture to the cloud to describe it? Say yes or no."), [shown]


def _who_text(seen: vision.Seen) -> str:
    if not seen.fresh:
        return "I can't see the room right now; the camera is still connecting."
    if seen.people == 0:
        return "I don't see anyone right now."
    owner = _owner().lower()
    names = ["you" if n.lower() == owner else n for n in seen.names]
    others = seen.people - len(seen.names)
    if names:
        base = f"I can see {_list(names)}"
        return base + (f", and {others} other {'person' if others == 1 else 'people'}." if others > 0 else ".")
    if seen.unknown_faces:
        return (f"I can see {seen.people} {'person' if seen.people == 1 else 'people'}, but I don't recognise "
                f"{'them' if seen.people > 1 else 'their face'}.")
    return f"I can see {seen.people} {'person' if seen.people == 1 else 'people'}, but not their faces."


def _status_text() -> str:
    s = vision.get()
    if s is None or not s.running:
        if not _configured():
            return _ERRORS["not_configured"]
        return "The room camera is off. Say \"camera on\" to start it."
    st = s.status()
    if st.privacy:
        return "The room camera is in privacy mode: the lens is covered and I'm not processing anything."
    if not st.online:
        return "The room camera is on but offline right now. I'll keep trying to reconnect."
    parts = [f"The room camera is online, checking about {st.fps:.0f} frames a second"]
    if st.present_names:
        parts.append(f"{_list(st.present_names)} {'is' if len(st.present_names) == 1 else 'are'} in the room")
    elif st.present:
        parts.append("someone is in the room")
    if st.missing:
        parts.append(f"{_list(st.missing)} {'is' if len(st.missing) == 1 else 'are'} off (missing model)")
    if not st.enrolled:
        parts.append("no faces are saved yet; say \"remember my face\"")
    return ". ".join(p[0].upper() + p[1:] for p in parts) + "."
