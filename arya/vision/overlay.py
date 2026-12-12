"""Debug drawing for tools/vision_demo.py: boxes and names, FPS, and the tracking overlay (target box, raw and
filtered aim point, deadzone rectangle, state, last command and error)."""
from __future__ import annotations

from typing import Sequence

import numpy as np

from arya.vision.detectors.base import Detection
from arya.vision.tracking import TrackerView, TrackState

GREEN, YELLOW, RED, CYAN, WHITE, GREY = (0, 200, 0), (0, 220, 255), (0, 0, 255), (255, 200, 0), (255, 255, 255), \
    (160, 160, 160)
STATE_COLOUR = {TrackState.IDLE: GREY, TrackState.SEARCHING: YELLOW, TrackState.LOCKED: GREEN,
                TrackState.SETTLING: CYAN, TrackState.LOST: RED}


def _to_px(point: tuple[float, float], w: int, h: int) -> tuple[int, int]:
    return int(w / 2 * (1 + point[0])), int(h / 2 * (1 - point[1]))


def draw(img: np.ndarray, persons: Sequence[Detection], faces: Sequence[Detection] | None, view: TrackerView,
         fps: float = 0.0, lines: Sequence[str] = ()) -> np.ndarray:
    import cv2
    font = cv2.FONT_HERSHEY_SIMPLEX
    h, w = img.shape[:2]
    for p in persons:
        x1, y1, x2, y2 = map(int, p.box)
        cv2.rectangle(img, (x1, y1), (x2, y2), GREY, 1)
        if p.name:
            cv2.putText(img, p.name, (x1 + 2, max(y1 - 4, 10)), font, 0.45, GREEN, 1, cv2.LINE_AA)
    for f in faces or []:
        x1, y1, x2, y2 = map(int, f.box)
        colour = GREEN if f.name else RED
        cv2.rectangle(img, (x1, y1), (x2, y2), colour, 1)
        cv2.putText(img, f"{f.name or '?'} {f.similarity:.2f}", (x1, y2 + 12), font, 0.4, colour, 1, cv2.LINE_AA)
    colour = STATE_COLOUR.get(view.state, WHITE)
    if view.state is not TrackState.IDLE:
        dz = view.deadzone
        cv2.rectangle(img, _to_px((-dz, dz), w, h), _to_px((dz, -dz), w, h), colour, 1)
        if view.target is not None:
            x1, y1, x2, y2 = map(int, view.target.box)
            cv2.rectangle(img, (x1, y1), (x2, y2), colour, 2)
        if view.raw_point is not None:
            cv2.circle(img, _to_px(view.raw_point, w, h), 3, WHITE, -1)
        if view.filtered_point is not None:
            cv2.drawMarker(img, _to_px(view.filtered_point, w, h), colour, cv2.MARKER_CROSS, 14, 2)
    cv2.drawMarker(img, (w // 2, h // 2), GREY, cv2.MARKER_TILTED_CROSS, 8, 1)
    text = [f"{fps:4.1f} FPS   {view.state.value.upper()}" + (f"  -> {view.target_name}" if view.target_name else "")]
    last = view.last
    if last is not None:
        text.append(f"err {last.filt_x:+.2f},{last.filt_y:+.2f}  P {last.p_x:+.1f} I {last.i_x:+.1f} D {last.d_x:+.1f}"
                    f"  cmd {last.cmd_pan:+.1f},{last.cmd_tilt:+.1f} {last.note}")
    text.extend(lines)
    for i, line in enumerate(text):
        y = 18 + 16 * i
        cv2.putText(img, line, (8, y), font, 0.45, (0, 0, 0), 3, cv2.LINE_AA)
        cv2.putText(img, line, (8, y), font, 0.45, colour if i == 0 else WHITE, 1, cv2.LINE_AA)
    return img


def render_sim_frame(plant, t: float) -> np.ndarray:
    """A synthetic camera image for `--sim`: grey room, the target and distractors as figures."""
    import cv2
    c = plant.cfg
    img = np.full((c.height, c.width, 3), 60, np.uint8)
    cam = plant.position(t - c.latency_s)
    for az in range(-180, 180, 30):                       # wall stripes so camera motion is visible
        px = plant.project(az, 0.0, (cam[0], 0.0))
        if px is not None:
            cv2.line(img, (int(px[0]), 0), (int(px[0]), c.height), (75, 75, 75), 1)
    for d in plant.detections(t):
        x1, y1, x2, y2 = map(int, d.box)
        cv2.rectangle(img, (x1, y1 + (y2 - y1) // 4), (x2, y2), (120, 90, 60), -1)
        cv2.circle(img, ((x1 + x2) // 2, y1 + (y2 - y1) // 8), max((x2 - x1) // 3, 4), (150, 170, 200), -1)
    return img
