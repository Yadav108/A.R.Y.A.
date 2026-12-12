"""Shared detector types: a Detection, box geometry, ONNX sessions and image preprocessing."""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Literal, Protocol, Sequence

import numpy as np

Box = tuple[float, float, float, float]          # x1, y1, x2, y2 in pixels


@dataclass(frozen=True)
class Detection:
    box: Box
    score: float
    label: Literal["person", "face"] = "person"
    name: str | None = None                       # a recognised person ("Aryan"), if known
    similarity: float = 0.0                       # face match score behind `name`
    landmarks: np.ndarray | None = field(default=None, compare=False, repr=False)   # 5 x 2 for faces

    @property
    def width(self) -> float:
        return self.box[2] - self.box[0]

    @property
    def height(self) -> float:
        return self.box[3] - self.box[1]

    @property
    def area(self) -> float:
        return max(self.width, 0.0) * max(self.height, 0.0)

    @property
    def center(self) -> tuple[float, float]:
        return (self.box[0] + self.box[2]) / 2, (self.box[1] + self.box[3]) / 2

    def named(self, name: str | None, similarity: float = 0.0) -> "Detection":
        return replace(self, name=name, similarity=similarity)


class PersonDetector(Protocol):
    def detect(self, image: np.ndarray) -> list[Detection]: ...


class FaceDetector(Protocol):
    def detect(self, image: np.ndarray) -> list[Detection]: ...      # label="face", with landmarks


class FaceEmbedder(Protocol):
    def embed(self, image: np.ndarray, face: Detection) -> np.ndarray: ...   # L2-normalised vector


def iou(a: Box, b: Box) -> float:
    x1, y1 = max(a[0], b[0]), max(a[1], b[1])
    x2, y2 = min(a[2], b[2]), min(a[3], b[3])
    inter = max(0.0, x2 - x1) * max(0.0, y2 - y1)
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


def assign_names(persons: Sequence[Detection], faces: Sequence[Detection]) -> list[Detection]:
    """Give each person box the name of the recognised face inside its upper half (best match wins)."""
    out = list(persons)
    taken: set[int] = set()
    for face in sorted((f for f in faces if f.name), key=lambda f: -f.similarity):
        fx, fy = face.center
        best, best_area = None, float("inf")
        for i, p in enumerate(out):
            x1, y1, x2, y2 = p.box
            if i not in taken and x1 <= fx <= x2 and y1 <= fy <= y1 + 0.6 * (y2 - y1) and p.area < best_area:
                best, best_area = i, p.area
        if best is not None:
            out[best] = out[best].named(face.name, face.similarity)
            taken.add(best)
    return out


def nms(boxes: np.ndarray, scores: np.ndarray, threshold: float) -> list[int]:
    """Plain non-maximum suppression; boxes N x 4 (x1, y1, x2, y2)."""
    if len(boxes) == 0:
        return []
    x1, y1, x2, y2 = boxes.T
    areas = (x2 - x1) * (y2 - y1)
    order = scores.argsort()[::-1]
    keep: list[int] = []
    while order.size:
        i = int(order[0])
        keep.append(i)
        xx1, yy1 = np.maximum(x1[i], x1[order[1:]]), np.maximum(y1[i], y1[order[1:]])
        xx2, yy2 = np.minimum(x2[i], x2[order[1:]]), np.minimum(y2[i], y2[order[1:]])
        inter = np.maximum(0, xx2 - xx1) * np.maximum(0, yy2 - yy1)
        overlap = inter / (areas[i] + areas[order[1:]] - inter + 1e-9)
        order = order[1:][overlap <= threshold]
    return keep


def resize_pad(image: np.ndarray, width: int, height: int, value: int = 0) -> tuple[np.ndarray, float]:
    """Scale to fit width x height keeping the aspect ratio, pad bottom/right. Returns (image, scale)."""
    import cv2
    h, w = image.shape[:2]
    scale = min(width / w, height / h)
    nw, nh = max(1, round(w * scale)), max(1, round(h * scale))
    resized = cv2.resize(image, (nw, nh), interpolation=cv2.INTER_LINEAR)
    out = np.full((height, width, 3), value, dtype=np.uint8)
    out[:nh, :nw] = resized
    return out, scale


def ort_session(path: Path, device: str = "cpu"):
    """An onnxruntime session; GPU only when asked for and the CUDA provider is installed."""
    import onnxruntime as ort
    if not path.exists():
        raise FileNotFoundError(f"{path.name} missing: run tools\\vision_models.py")
    providers = ["CPUExecutionProvider"]
    if device == "gpu" and "CUDAExecutionProvider" in ort.get_available_providers():
        providers.insert(0, "CUDAExecutionProvider")
    options = ort.SessionOptions()
    options.intra_op_num_threads = 3            # of 16: leave the rest for Whisper and the local model
    options.log_severity_level = 3
    return ort.InferenceSession(str(path), sess_options=options, providers=providers)
