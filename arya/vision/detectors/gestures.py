"""
Hand gestures -> discrete events, with debounce.

  thumbs up   -> "thumbs_up"   confirms a pending yes/no question ("Delete report.pdf? Say yes or no.")
  open palm   -> "open_palm"   stop: ARYA stops talking and stops tracking

MediaPipe's GestureRecognizer (gesture_recognizer.task) does the recognition (~60-90 ms on the laptop CPU, so the
service runs it every `gestures_every` frames and only while someone is in view). The Debouncer turns per-frame
labels into one event: the gesture must be held for `hold_s` (short gaps allowed), and the same gesture can't
fire again until it has ended and `cooldown_s` has passed, so holding a thumb up for five seconds is one "yes".
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import numpy as np

LABELS = {"Thumb_Up": "thumbs_up", "Open_Palm": "open_palm"}


@dataclass(frozen=True)
class GestureHit:
    gesture: str
    score: float


class GestureRecognizer(Protocol):
    def recognize(self, image: np.ndarray, ts: float) -> list[GestureHit]: ...


class MediaPipeGestures:
    def __init__(self, model: Path, min_score: float = 0.6) -> None:
        if not model.exists():
            raise FileNotFoundError(f"{model.name} missing: run tools\\vision_models.py")
        from mediapipe.tasks.python import BaseOptions, vision
        options = vision.GestureRecognizerOptions(
            base_options=BaseOptions(model_asset_path=str(model)), running_mode=vision.RunningMode.VIDEO,
            num_hands=2, min_hand_detection_confidence=0.5, min_tracking_confidence=0.5)
        self._rec = vision.GestureRecognizer.create_from_options(options)
        self.min_score = min_score
        self._last_ms = -1

    def recognize(self, image: np.ndarray, ts: float) -> list[GestureHit]:
        import mediapipe as mp
        ms = max(int(ts * 1000), self._last_ms + 1)          # VIDEO mode needs strictly increasing timestamps
        self._last_ms = ms
        frame = mp.Image(image_format=mp.ImageFormat.SRGB, data=np.ascontiguousarray(image[:, :, ::-1]))
        result = self._rec.recognize_for_video(frame, ms)
        hits = []
        for hand in result.gestures:
            if hand and hand[0].category_name in LABELS and hand[0].score >= self.min_score:
                hits.append(GestureHit(LABELS[hand[0].category_name], float(hand[0].score)))
        return hits

    def close(self) -> None:
        self._rec.close()


class Debouncer:
    def __init__(self, hold_s: float = 0.5, cooldown_s: float = 2.0, gap_s: float = 0.4) -> None:
        self.hold_s, self.cooldown_s, self.gap_s = hold_s, cooldown_s, gap_s
        self._since: dict[str, float] = {}       # gesture -> start of the current sighting
        self._seen: dict[str, float] = {}        # gesture -> last frame it was seen
        self._fired: dict[str, float] = {}       # gesture -> when it last fired
        self._ended: dict[str, float] = {}       # gesture -> when the fired sighting ended

    def update(self, hits: list[GestureHit], now: float) -> list[GestureHit]:
        """Feed one frame's hits; returns the gestures that fire on this frame (usually none)."""
        out: list[GestureHit] = []
        present = {h.gesture: h for h in hits}
        for g in list(self._seen):
            if g not in present and now - self._seen[g] > self.gap_s:
                if g in self._fired and self._ended.get(g, -1.0) < self._fired[g]:
                    self._ended[g] = self._seen[g]
                del self._seen[g]
                self._since.pop(g, None)
        for g, hit in present.items():
            if g not in self._since:
                self._since[g] = now
            self._seen[g] = now
            fired = self._fired.get(g)
            if fired is not None:
                ended = self._ended.get(g, -1.0)
                if ended < fired or now - ended < self.cooldown_s:
                    continue                             # still the same hold, or within the cooldown
            if now - self._since[g] >= self.hold_s:
                self._fired[g] = now
                out.append(hit)
        return out
