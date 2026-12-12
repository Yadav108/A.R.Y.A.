"""
People in view: YOLOv8n (COCO "person") exported to ONNX at 416 px and run on onnxruntime.

Not the ultralytics package: it would pull in a newer torch than the one ARYA's other models use. Export steps
are in tools/vision_models.py. Input: letterboxed RGB / 255; output 1 x 84 x N (cx, cy, w, h, 80 class scores).
"""
from __future__ import annotations

from pathlib import Path

import numpy as np

from arya.vision.detectors.base import Detection, nms, ort_session, resize_pad

PERSON = 0


class YoloPersonDetector:
    def __init__(self, model: Path, device: str = "cpu", conf: float = 0.45, iou: float = 0.45) -> None:
        self.session = ort_session(model, device)
        inp = self.session.get_inputs()[0]
        self.input = inp.name
        h, w = inp.shape[2], inp.shape[3]
        self.size = (int(w) if isinstance(w, int) else 416, int(h) if isinstance(h, int) else 416)
        self.conf, self.iou = conf, iou

    def detect(self, image: np.ndarray) -> list[Detection]:
        padded, scale = resize_pad(image, *self.size, value=114)
        blob = (padded[:, :, ::-1].astype(np.float32) / 255.0).transpose(2, 0, 1)[None]
        out = self.session.run(None, {self.input: np.ascontiguousarray(blob)})[0][0]     # 84 x N
        scores = out[4 + PERSON]
        keep = scores >= self.conf
        if not keep.any():
            return []
        cx, cy, w, h = out[0][keep], out[1][keep], out[2][keep], out[3][keep]
        boxes = np.stack([cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2], axis=1) / scale
        s = scores[keep]
        ih, iw = image.shape[:2]
        boxes[:, [0, 2]] = boxes[:, [0, 2]].clip(0, iw)
        boxes[:, [1, 3]] = boxes[:, [1, 3]].clip(0, ih)
        return [Detection(box=tuple(float(v) for v in boxes[i]), score=float(s[i]), label="person")
                for i in nms(boxes, s, self.iou)]
