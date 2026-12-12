"""
Download the room camera's models into arya/models/vision/ (git-ignored, ~30 MB in total).

    .venv\\Scripts\\python.exe tools\\vision_models.py

  det_500m.onnx         SCRFD-500M face detector        InsightFace buffalo_s pack (non-commercial licence)
  w600k_mbf.onnx        MobileFaceNet ArcFace embedder   InsightFace buffalo_s pack (non-commercial licence)
  gesture_recognizer.task  MediaPipe hand gestures       Google (Apache 2.0)
  yolov8n.onnx          person detector                  Ultralytics (AGPL-3.0): exported, see below

YOLOv8n has no ready-made ONNX download. Export it once, in a throwaway environment so ARYA's own torch is left
alone (ultralytics would upgrade it):
    py -m venv %TEMP%\\yolo_env && %TEMP%\\yolo_env\\Scripts\\pip install ultralytics onnx onnxslim
    %TEMP%\\yolo_env\\Scripts\\yolo export model=yolov8n.pt format=onnx imgsz=416 opset=12 simplify=True
    copy yolov8n.onnx arya\\models\\vision\\
"""
from __future__ import annotations

import io
import sys
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from arya.vision.config import MODELS_DIR  # noqa: E402
from arya.vision.logs import get_logger  # noqa: E402

log = get_logger("models")

BUFFALO = "https://github.com/deepinsight/insightface/releases/download/v0.7/buffalo_s.zip"
FILES = {
    "gesture_recognizer.task": "https://storage.googleapis.com/mediapipe-models/gesture_recognizer/"
                               "gesture_recognizer/float16/latest/gesture_recognizer.task",
}
FROM_BUFFALO = ("det_500m.onnx", "w600k_mbf.onnx")


def _get(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "arya-vision-setup"})
    with urllib.request.urlopen(req, timeout=120) as r:
        return r.read()


def main() -> int:
    MODELS_DIR.mkdir(parents=True, exist_ok=True)
    if not all((MODELS_DIR / f).exists() for f in FROM_BUFFALO):
        log.info("downloading the InsightFace buffalo_s pack (~120 MB, keeping 2 files)...")
        with zipfile.ZipFile(io.BytesIO(_get(BUFFALO))) as z:
            for name in z.namelist():
                if Path(name).name in FROM_BUFFALO:
                    (MODELS_DIR / Path(name).name).write_bytes(z.read(name))
    for name, url in FILES.items():
        if not (MODELS_DIR / name).exists():
            log.info("downloading %s...", name)
            (MODELS_DIR / name).write_bytes(_get(url))
    for name in (*FROM_BUFFALO, *FILES, "yolov8n.onnx"):
        path = MODELS_DIR / name
        log.info("%-24s %s", name, f"{path.stat().st_size / 1e6:.1f} MB" if path.exists() else "MISSING")
    if not (MODELS_DIR / "yolov8n.onnx").exists():
        log.warning("yolov8n.onnx missing: person detection and tracking need it (export steps: see this file)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
