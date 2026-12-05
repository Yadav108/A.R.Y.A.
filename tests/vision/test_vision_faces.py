"""Faces without models: the face DB (match, threshold, persistence, names), recognition and enrolment rules with
fake detector/embedder, naming person boxes from faces, NMS/IoU. A real-model check runs only if the models and
a sample photo are present."""
from __future__ import annotations

import numpy as np
import pytest

from arya.vision.detectors.base import Detection, assign_names, iou, nms
from arya.vision.detectors.faces import EnrollError, FaceDB, FaceRecognizer, clean_name


def unit(seed: int, dim: int = 512) -> np.ndarray:
    v = np.random.default_rng(seed).normal(size=dim).astype(np.float32)
    return v / np.linalg.norm(v)


def noisy(v: np.ndarray, seed: int, amount: float = 0.3) -> np.ndarray:
    w = v + amount * unit(seed + 1000)
    return (w / np.linalg.norm(w)).astype(np.float32)


def face(x: float = 10, y: float = 10, s: float = 60) -> Detection:
    return Detection((x, y, x + s, y + s), 0.9, "face", landmarks=np.zeros((5, 2)))


class FakeDetector:
    def __init__(self, per_frame):
        self.per_frame = per_frame
        self.i = 0

    def detect(self, image):
        faces = self.per_frame[self.i % len(self.per_frame)]
        self.i += 1
        return faces


class FakeEmbedder:
    """Embeds by the face's x position: x=10 -> Aryan's vector, x=200 -> a stranger's."""
    def __init__(self, table):
        self.table = table

    def embed(self, image, f):
        return self.table[int(f.box[0])]


def test_db_match_persist_and_reload(tmp_path):
    db = FaceDB(tmp_path)
    aryan, sara = unit(1), unit(2)
    db.add("aryan", np.stack([noisy(aryan, s) for s in range(5)]))
    db.add("sara  o'neil", np.stack([sara]))
    assert db.names() == ["Aryan", "Sara O'neil"]
    name, score = db.match(noisy(aryan, 99))
    assert name == "Aryan" and score > 0.7
    assert db.match(unit(3))[1] < 0.2                       # a stranger is far from everyone
    again = FaceDB(tmp_path)                                # survives a restart
    assert again.names() == db.names() and "aryan" in again
    assert again.remove("ARYAN") and "Aryan" not in FaceDB(tmp_path)
    assert list(tmp_path.glob("*.jpg")) == []               # embeddings only, never pictures


def test_db_empty_and_bad_names(tmp_path):
    assert FaceDB(tmp_path / "none").match(unit(1)) == (None, 0.0)
    for bad in ["", "../etc", "a" * 50, "x\\y", "1234"]:
        with pytest.raises(EnrollError):
            clean_name(bad)


def test_recognize_threshold(tmp_path):
    db = FaceDB(tmp_path)
    aryan = unit(1)
    db.add("Aryan", aryan[None])
    rec = FaceRecognizer(FakeDetector([[face(10), face(200)]]), FakeEmbedder({10: noisy(aryan, 5), 200: unit(7)}),
                         db, threshold=0.45)
    faces = rec.recognize(np.zeros((360, 640, 3), np.uint8))
    assert [f.name for f in faces] == ["Aryan", None]
    assert faces[1].similarity < 0.45


def test_tiny_faces_are_not_named(tmp_path):
    db = FaceDB(tmp_path)
    db.add("Aryan", unit(1)[None])
    rec = FaceRecognizer(FakeDetector([[face(10, s=12)]]), FakeEmbedder({10: unit(1)}), db, min_face_px=24)
    assert rec.recognize(np.zeros((10, 10, 3), np.uint8))[0].name is None


def test_enroll_needs_exactly_one_face(tmp_path):
    db = FaceDB(tmp_path)
    aryan = unit(1)
    emb = FakeEmbedder({10: aryan, 200: unit(2)})
    frames = [np.zeros((4, 4, 3), np.uint8)] * 8
    seen = []
    n = FaceRecognizer(FakeDetector([[face(10)], [], [face(10), face(200)]]), emb, db).enroll(
        "Aryan", frames, need=2, progress=seen.append)
    assert n == 3 and seen == [1, 2, 3] and db.names() == ["Aryan"]
    with pytest.raises(EnrollError, match="more than one"):
        FaceRecognizer(FakeDetector([[face(10), face(200)]]), emb, db).enroll("Sara", frames)
    with pytest.raises(EnrollError, match="no clear face"):
        FaceRecognizer(FakeDetector([[]]), emb, db).enroll("Sara", frames)
    assert db.names() == ["Aryan"]


def test_assign_names_to_person_boxes():
    persons = [Detection((0, 0, 100, 300), 0.9), Detection((300, 0, 400, 300), 0.8)]
    faces = [face(320, 20, 40).named("Aryan", 0.8), face(30, 20, 40).named(None, 0.1)]
    named = assign_names(persons, faces)
    assert [p.name for p in named] == [None, "Aryan"]
    feet = [face(330, 260, 20).named("Sara", 0.9)]              # a face at someone's feet isn't theirs
    assert assign_names(persons, feet)[1].name is None


def test_iou_and_nms():
    assert iou((0, 0, 10, 10), (0, 0, 10, 10)) == pytest.approx(1)
    assert iou((0, 0, 10, 10), (5, 0, 15, 10)) == pytest.approx(1 / 3)
    assert iou((0, 0, 1, 1), (2, 2, 3, 3)) == 0
    boxes = np.array([[0, 0, 10, 10], [1, 1, 11, 11], [50, 50, 60, 60]], float)
    assert sorted(nms(boxes, np.array([0.9, 0.8, 0.7]), 0.4)) == [0, 2]


def test_real_models_if_present():
    from pathlib import Path
    from arya.vision.config import MODELS_DIR
    import cv2
    if not (MODELS_DIR / "det_500m.onnx").exists():
        pytest.skip("face models not downloaded (tools/vision_models.py)")
    from arya.vision.detectors.faces import ScrfdDetector
    det = ScrfdDetector(MODELS_DIR / "det_500m.onnx")
    blank = np.full((360, 640, 3), 127, np.uint8)
    assert det.detect(blank) == []                           # no faces in a grey frame, and no crash
    cv2.circle(blank, (320, 180), 40, (200, 200, 200), -1)
    assert isinstance(det.detect(blank), list)


def test_identity_reused_for_a_second(tmp_path):
    db = FaceDB(tmp_path)
    db.add("Aryan", unit(1)[None])
    calls = []

    class CountingEmbedder:
        def embed(self, image, f):
            calls.append(1)
            return unit(1)

    rec = FaceRecognizer(FakeDetector([[face(10)]]), CountingEmbedder(), db)
    img = np.zeros((4, 4, 3), np.uint8)
    assert rec.recognize(img, now=0.0)[0].name == "Aryan"
    assert rec.recognize(img, now=0.5)[0].name == "Aryan" and len(calls) == 1      # reused
    rec.recognize(img, now=1.6)
    assert len(calls) == 2                                                          # re-checked after 1 s
