"""
Faces: who is in the room.

  ScrfdDetector     SCRFD-500M (InsightFace det_500m.onnx): boxes + 5 landmarks, ~10 ms at 640 px on a laptop CPU
  ArcFaceEmbedder   MobileFaceNet ArcFace (w600k_mbf.onnx): aligned 112 x 112 crop -> 512-d unit vector
  FaceDB            embeddings per person in %LOCALAPPDATA%\\ARYA\\vision\\faces\\<Name>.npz (never images, never
                    the repo); photos dropped into faces\\<Name>\\*.jpg are enrolled on the next start
  FaceRecognizer    detect + embed + match; `enroll(name, frames)` for "remember my face"

Both models run through onnxruntime, so no dlib / insightface build is needed (neither has Python 3.14 wheels).
"""
from __future__ import annotations

import re
import threading
from pathlib import Path
from typing import Callable, Iterable

import numpy as np

from arya.vision.detectors.base import (Detection, FaceDetector, FaceEmbedder, iou, nms, ort_session, resize_pad)
from arya.vision.logs import get_logger

log = get_logger("faces")

# InsightFace's reference landmark positions for a 112 x 112 ArcFace crop
ARCFACE_TEMPLATE = np.array([[38.2946, 51.6963], [73.5318, 51.5014], [56.0252, 71.7366],
                             [41.5493, 92.3655], [70.7299, 92.2041]], dtype=np.float32)


class EnrollError(ValueError):
    pass


class ScrfdDetector:
    STRIDES = (8, 16, 32)
    ANCHORS = 2

    def __init__(self, model: Path, device: str = "cpu", threshold: float = 0.5, max_side: int = 640) -> None:
        self.session = ort_session(model, device)
        self.input = self.session.get_inputs()[0].name
        self.threshold = threshold
        self.max_side = max_side
        self._centers: dict[tuple[int, int, int], np.ndarray] = {}

    def _anchor_centers(self, fh: int, fw: int, stride: int) -> np.ndarray:
        key = (fh, fw, stride)
        if key not in self._centers:
            ys, xs = np.mgrid[:fh, :fw]
            centers = (np.stack([xs, ys], axis=-1).reshape(-1, 2) * stride).astype(np.float32)
            self._centers[key] = np.repeat(centers, self.ANCHORS, axis=0)
        return self._centers[key]

    def detect(self, image: np.ndarray) -> list[Detection]:
        h, w = image.shape[:2]
        shrink = min(1.0, self.max_side / max(h, w))           # never upscale; input dims a multiple of 32
        iw, ih = int(np.ceil(w * shrink / 32) * 32), int(np.ceil(h * shrink / 32) * 32)
        padded, scale = resize_pad(image, iw, ih)
        blob = ((padded[:, :, ::-1].astype(np.float32) - 127.5) / 128.0).transpose(2, 0, 1)[None]
        outs = self.session.run(None, {self.input: np.ascontiguousarray(blob)})
        boxes, scores, kpss = [], [], []
        n = len(self.STRIDES)
        for i, stride in enumerate(self.STRIDES):
            score = outs[i].reshape(-1)
            dist = outs[i + n].reshape(-1, 4) * stride
            kps = outs[i + 2 * n].reshape(-1, 10) * stride
            centers = self._anchor_centers(ih // stride, iw // stride, stride)
            keep = score >= self.threshold
            if not keep.any():
                continue
            c, d = centers[keep], dist[keep]
            boxes.append(np.stack([c[:, 0] - d[:, 0], c[:, 1] - d[:, 1], c[:, 0] + d[:, 2], c[:, 1] + d[:, 3]], 1))
            k = kps[keep].reshape(-1, 5, 2) + c[:, None, :]
            kpss.append(k)
            scores.append(score[keep])
        if not boxes:
            return []
        b, s, k = np.concatenate(boxes) / scale, np.concatenate(scores), np.concatenate(kpss) / scale
        return [Detection(box=tuple(float(v) for v in b[i]), score=float(s[i]), label="face", landmarks=k[i])
                for i in nms(b, s, 0.4)]


def align(image: np.ndarray, landmarks: np.ndarray, size: int = 112) -> np.ndarray:
    import cv2
    matrix, _ = cv2.estimateAffinePartial2D(landmarks.astype(np.float32), ARCFACE_TEMPLATE * (size / 112.0),
                                            method=cv2.LMEDS)
    if matrix is None:
        raise ValueError("could not align face")
    return cv2.warpAffine(image, matrix, (size, size), borderValue=0.0)


class ArcFaceEmbedder:
    def __init__(self, model: Path, device: str = "cpu") -> None:
        self.session = ort_session(model, device)
        self.input = self.session.get_inputs()[0].name

    def embed(self, image: np.ndarray, face: Detection) -> np.ndarray:
        if face.landmarks is None:
            raise ValueError("face has no landmarks")
        crop = align(image, face.landmarks)
        blob = ((crop[:, :, ::-1].astype(np.float32) - 127.5) / 127.5).transpose(2, 0, 1)[None]
        vec = self.session.run(None, {self.input: np.ascontiguousarray(blob)})[0][0]
        return (vec / (np.linalg.norm(vec) + 1e-9)).astype(np.float32)


_NAME = re.compile(r"^[A-Za-z][A-Za-z '\-]{0,39}$")


def clean_name(name: str) -> str:
    name = " ".join(name.strip().split())
    if not _NAME.match(name):
        raise EnrollError(f"{name!r} isn't a name I can save")
    return " ".join(p[:1].upper() + p[1:] for p in name.split(" "))


class FaceDB:
    """name -> N x 512 embeddings, one .npz per person."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self._people: dict[str, np.ndarray] = {}
        self._lock = threading.Lock()
        self.reload()

    def reload(self) -> None:
        people: dict[str, np.ndarray] = {}
        if self.folder.exists():
            for path in sorted(self.folder.glob("*.npz")):
                try:
                    with np.load(path) as data:
                        emb = np.asarray(data["embeddings"], dtype=np.float32)
                    if emb.ndim == 2 and len(emb):
                        people[path.stem] = emb
                except Exception as exc:
                    log.warning("skipping %s (%s)", path.name, exc)
        with self._lock:
            self._people = people

    def names(self) -> list[str]:
        return sorted(self._people)

    def __contains__(self, name: str) -> bool:
        return any(n.lower() == name.lower() for n in self._people)

    def add(self, name: str, embeddings: np.ndarray, replace: bool = False) -> int:
        name = clean_name(name)
        emb = np.asarray(embeddings, dtype=np.float32).reshape(-1, embeddings.shape[-1])
        with self._lock:
            old = None if replace else self._people.get(name)
            merged = emb if old is None else np.concatenate([old, emb])[-200:]
            self.folder.mkdir(parents=True, exist_ok=True)
            tmp = self.folder / f"{name}.tmp.npz"
            np.savez_compressed(tmp, embeddings=merged)
            tmp.replace(self.folder / f"{name}.npz")
            self._people[name] = merged
        return len(merged)

    def remove(self, name: str) -> bool:
        with self._lock:
            for n in list(self._people):
                if n.lower() == name.lower():
                    del self._people[n]
                    (self.folder / f"{n}.npz").unlink(missing_ok=True)
                    return True
        return False

    def match(self, embedding: np.ndarray) -> tuple[str | None, float]:
        """Best (name, cosine similarity) over everyone's stored embeddings; (None, 0) if the DB is empty."""
        with self._lock:
            people = list(self._people.items())
        best, best_score = None, -1.0
        for name, emb in people:
            score = float(np.max(emb @ embedding))
            if score > best_score:
                best, best_score = name, score
        return (best, best_score) if best is not None else (None, 0.0)


class FaceRecognizer:
    def __init__(self, detector: FaceDetector, embedder: FaceEmbedder, db: FaceDB, threshold: float = 0.45,
                 min_face_px: int = 24) -> None:
        self.detector, self.embedder, self.db = detector, embedder, db
        self.threshold = threshold
        self.min_face_px = min_face_px
        self.reuse_s = 1.0
        self._cache: list[tuple[float, Detection]] = []

    def recognize(self, image: np.ndarray, now: float | None = None) -> list[Detection]:
        """Every face, with `name` set where it matches someone enrolled closely enough.

        With `now` given, a face overlapping one identified within `reuse_s` keeps that identity instead of being
        embedded again (an embedding is ~11 ms per face; six people in view would otherwise cost ~70 ms a frame)."""
        out, cache = [], []
        for face in self.detector.detect(image):
            if min(face.width, face.height) < self.min_face_px or not self.db.names():
                out.append(face)
                continue
            prev = None
            if now is not None:
                prev = next((c for c in self._cache if now - c[0] < self.reuse_s and iou(c[1].box, face.box) > 0.5),
                            None)
            if prev is not None:
                named = face.named(prev[1].name, prev[1].similarity)
                out.append(named)
                cache.append((prev[0], named))
                continue
            try:
                name, score = self.db.match(self.embedder.embed(image, face))
            except ValueError:
                out.append(face)
                continue
            named = face.named(name, score) if score >= self.threshold else face.named(None, score)
            out.append(named)
            if now is not None:
                cache.append((now, named))
        self._cache = cache
        return out

    def forget_cache(self) -> None:
        self._cache = []

    def enroll(self, name: str, frames: Iterable[np.ndarray], need: int = 5,
               progress: Callable[[int], None] | None = None) -> int:
        """Embeddings from frames that show exactly one clear face. Raises EnrollError if too few did."""
        name = clean_name(name)
        embeddings, crowded = [], 0
        for image in frames:
            faces = [f for f in self.detector.detect(image) if min(f.width, f.height) >= 2 * self.min_face_px]
            if len(faces) > 1:
                crowded += 1
                continue
            if len(faces) == 1:
                try:
                    embeddings.append(self.embedder.embed(image, faces[0]))
                except ValueError:
                    continue
                if progress:
                    progress(len(embeddings))
        if len(embeddings) < need:
            if crowded > len(embeddings):
                raise EnrollError("more than one face")
            raise EnrollError("no clear face")
        self.db.add(name, np.stack(embeddings))
        self.forget_cache()                                  # identities may change now
        log.info("enrolled %s: %d embeddings", name, len(embeddings))
        return len(embeddings)

    def enroll_photo_folders(self) -> list[str]:
        """faces\\<Name>\\*.jpg|png -> embeddings (once; the photos are then left alone, never copied)."""
        import cv2
        done = []
        for folder in sorted(p for p in self.db.folder.glob("*") if p.is_dir()):
            if folder.name in self.db:
                continue
            images = [cv2.imread(str(p)) for p in sorted(folder.iterdir())
                      if p.suffix.lower() in {".jpg", ".jpeg", ".png"}]
            try:
                self.enroll(folder.name, [i for i in images if i is not None], need=1)
                done.append(folder.name)
            except EnrollError as exc:
                log.warning("photos for %s not enrolled: %s", folder.name, exc)
        return done


def build_recognizer(models_dir: Path, faces_dir: Path, device: str, face_conf: float,
                     match: float) -> FaceRecognizer:
    return FaceRecognizer(ScrfdDetector(models_dir / "det_500m.onnx", device, face_conf),
                          ArcFaceEmbedder(models_dir / "w600k_mbf.onnx", device), FaceDB(faces_dir), match)
