"""
Check the Tapo C201 setup on its own, without starting ARYA: does the video stream open, does pan/tilt answer?

    .venv\\Scripts\\python.exe tools\\camera_check.py           stream + pan/tilt read-only checks
    .venv\\Scripts\\python.exe tools\\camera_check.py --move    also turns the camera 10 degrees right and back

Reads TAPO_HOST, TAPO_USER, TAPO_PASSWORD (the "Camera Account" from the Tapo app: camera -> Settings -> Advanced
settings -> Camera Account, not your TP-Link login) and TAPO_CLOUD_PASSWORD (your TP-Link account password, which
pytapo needs for pan/tilt) from .env. Passwords are never printed.

The camera allows only a couple of RTSP viewers at once; if the stream check fails while ARYA's room camera is
running, stop ARYA (or say "camera off") and try again. Exit code 0 = everything that was checked works.
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def _line(ok: bool | None, what: str, detail: str = "") -> None:
    mark = {True: "OK  ", False: "FAIL", None: "SKIP"}[ok]
    print(f"[{mark}] {what}" + (f" - {detail}" if detail else ""))


def check_settings():
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env")
    from arya.vision.config import load_settings

    s = load_settings()
    c = s.camera
    missing = [n for n, v in (("TAPO_HOST", c.host), ("TAPO_USER", c.user),
                              ("TAPO_PASSWORD", c.password.get_secret_value())) if not v]
    _line(not missing, "settings in .env", f"missing {', '.join(missing)}" if missing else
          f"camera {c.host}, pan/tilt backend '{s.ptz.backend}'")
    return s if not missing else None


def check_stream(s, stream: str) -> bool:
    try:
        from arya.vision.camera import open_pyav
    except ImportError as exc:
        _line(False, f"RTSP {stream}", f"PyAV isn't installed ({exc}); pip install av")
        return False
    url = s.camera.url(stream)
    started = time.monotonic()
    try:
        source = open_pyav(url, s.camera.open_timeout_s)
        try:
            frame = next(iter(source.frames()))
        finally:
            source.close()
    except StopIteration:
        _line(False, f"RTSP {s.camera.redacted_url(stream)}", "opened, but no frame arrived")
        return False
    except Exception as exc:
        hint = ""
        text = str(exc).lower()
        if "401" in text or "unauthorized" in text:
            hint = " (wrong Camera Account user/password? It's set in the Tapo app, not your TP-Link login)"
        elif "timed out" in text or "timeout" in text or "connection refused" in text:
            hint = " (is the camera on, on the same network, and is TAPO_HOST its current IP?)"
        _line(False, f"RTSP {s.camera.redacted_url(stream)}", f"{type(exc).__name__}: {exc}{hint}")
        return False
    h, w = frame.shape[:2]
    _line(True, f"RTSP {s.camera.redacted_url(stream)}", f"{w}x{h} frame in {time.monotonic() - started:.1f} s")
    return True


def check_ptz(s, move: bool) -> bool:
    if s.ptz.backend == "none":
        _line(None, "pan/tilt", "VISION_PTZ=none")
        return True
    from arya.vision.ptz import PTZError, PTZNotSupported, build_ptz

    ptz = build_ptz(s)
    ok = True
    try:
        presets = ptz.list_presets()
        _line(True, f"pan/tilt answers ({s.ptz.backend})", f"presets: {', '.join(presets) or 'none saved'}")
    except (PTZError, PTZNotSupported) as exc:
        hint = " (TAPO_CLOUD_PASSWORD set? pytapo logs in with your TP-Link account password)" \
            if s.ptz.backend == "tapo" else ""
        _line(False, f"pan/tilt answers ({s.ptz.backend})", f"{exc}{hint}")
        return False
    try:
        _line(True, "privacy mode", "on (lens covered)" if ptz.get_privacy() else "off")
    except (PTZError, PTZNotSupported) as exc:
        _line(None, "privacy mode", str(exc))
    if move:
        there = ptz.move(10, 0, wait=True)
        if there.accepted:
            time.sleep(there.duration_s + 0.5)
            back = ptz.move(-10, 0, wait=True)
            ok = back.accepted
            _line(ok, "move 10 deg right and back", "" if ok else back.reason)
        else:
            ok = False
            _line(False, "move 10 deg right", there.reason)
    return ok


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--move", action="store_true", help="also turn the camera 10 degrees and back")
    args = ap.parse_args()
    s = check_settings()
    if s is None:
        return 1
    results = [check_stream(s, "sub"), check_stream(s, "main"), check_ptz(s, args.move)]
    print("All checks passed." if all(results) else "Some checks failed; see above.")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
