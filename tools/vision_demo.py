"""
Debug window for the room camera: live stream2, FPS, and pan/tilt from the keyboard.

    .venv\\Scripts\\python.exe tools\\vision_demo.py            the real camera (TAPO_* in .env)

Keys: arrows / WASD = pan and tilt 10 deg, h = go home, q / Esc = quit.
Run it with ARYA stopped, or ARYA and this window will both talk to the camera.
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import cv2  # noqa: E402

from arya.vision.camera import CameraStream  # noqa: E402
from arya.vision.config import load_settings  # noqa: E402
from arya.vision.logs import get_logger  # noqa: E402
from arya.vision.ptz import build_ptz  # noqa: E402

log = get_logger("demo")

KEYS = {  # waitKeyEx codes on Windows, and WASD
    2424832: (-10, 0), 2555904: (10, 0), 2490368: (0, 10), 2621440: (0, -10),
    ord("a"): (-10, 0), ord("d"): (10, 0), ord("w"): (0, 10), ord("s"): (0, -10),
}


def main() -> int:
    settings = load_settings()
    if not settings.configured:
        log.error("TAPO_HOST is not set in .env (see .env.example)")
        return 1
    cam = CameraStream(settings.camera)
    ptz = build_ptz(settings)
    cam.start()
    last_seq, shown, t0, fps, note = 0, 0, time.monotonic(), 0.0, ""
    try:
        while True:
            frame = cam.wait_next(last_seq, timeout=0.5)
            if frame is not None:
                last_seq = frame.seq
                shown += 1
                if time.monotonic() - t0 >= 1.0:
                    fps, shown, t0 = shown / (time.monotonic() - t0), 0, time.monotonic()
                img = frame.image.copy()
                cv2.putText(img, f"{fps:4.1f} FPS  pan {ptz.pan:+.0f}  tilt {ptz.tilt:+.0f}  {note}", (8, 20),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 255, 0), 1, cv2.LINE_AA)
                cv2.imshow("ARYA vision", img)
            elif not cam.online:
                log.info("waiting for the camera... (%s)", cam.last_error or "connecting")
            key = cv2.waitKeyEx(1)
            if key in (ord("q"), 27):
                break
            if key in KEYS:
                r = ptz.move(*KEYS[key])
                note = "moved" if r.accepted else r.reason
            elif key == ord("h"):
                ptz.home()
                note = "home"
    except KeyboardInterrupt:
        pass
    finally:
        cam.stop()
        cv2.destroyAllWindows()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
