"""
Teach ARYA a face from the room camera (or from photos). Saves embeddings only, in
%LOCALAPPDATA%\\ARYA\\vision\\faces\\<Name>.npz; no picture is kept.

    .venv\\Scripts\\python.exe tools\\vision_enroll_face.py --name Aryan              15 frames from the camera
    .venv\\Scripts\\python.exe tools\\vision_enroll_face.py --name Aryan --frames 30
    .venv\\Scripts\\python.exe tools\\vision_enroll_face.py --name Sara --photos D:\\pics\\sara
    .venv\\Scripts\\python.exe tools\\vision_enroll_face.py --list | --forget Sara

Stand alone in view, about 1-3 m away, and turn your head a little while it captures (left, right, up) so ARYA
knows you from more than one angle. By voice, with ARYA running: "remember my face".
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from arya.vision.camera import CameraStream  # noqa: E402
from arya.vision.config import FACES_DIR, MODELS_DIR, load_settings  # noqa: E402
from arya.vision.detectors.faces import EnrollError, FaceDB, build_recognizer  # noqa: E402
from arya.vision.logs import get_logger  # noqa: E402

log = get_logger("enroll")


def camera_frames(cam: CameraStream, count: int, every_s: float):
    seq, got = 0, 0
    while got < count:
        frame = cam.wait_next(seq, timeout=10)
        if frame is None:
            raise SystemExit(f"no frames from the camera ({cam.last_error or 'still connecting'})")
        seq = frame.seq
        got += 1
        yield frame.image
        time.sleep(every_s)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--name")
    ap.add_argument("--frames", type=int, default=0)
    ap.add_argument("--photos", type=Path)
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--forget")
    args = ap.parse_args()
    settings = load_settings()
    if args.list:
        log.info("known faces: %s", ", ".join(FaceDB(FACES_DIR).names()) or "none")
        return 0
    if args.forget:
        log.info("forgot %s" if FaceDB(FACES_DIR).remove(args.forget) else "no face called %s", args.forget)
        return 0
    if not args.name:
        ap.error("--name is required")
    d = settings.detection
    rec = build_recognizer(MODELS_DIR, FACES_DIR, d.device, d.face_conf, d.face_match)
    count = args.frames or d.enroll_frames
    try:
        if args.photos:
            import cv2
            images = [cv2.imread(str(p)) for p in sorted(args.photos.iterdir())
                      if p.suffix.lower() in {".jpg", ".jpeg", ".png"}]
            n = rec.enroll(args.name, [i for i in images if i is not None], need=1)
        else:
            if not settings.configured:
                log.error("TAPO_HOST is not set in .env")
                return 1
            cam = CameraStream(settings.camera)
            cam.start()
            log.info("capturing %d frames: look at the camera and turn your head slowly", count)
            try:
                n = rec.enroll(args.name, camera_frames(cam, count, 0.3), need=max(3, count // 3),
                               progress=lambda k: log.info("  %d", k))
            finally:
                cam.stop()
    except EnrollError as exc:
        log.error("not enrolled: %s", exc)
        return 2
    log.info("done: %s now has %d face samples", args.name, n)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
