"""
"What do you see?": one full-resolution still from the room camera -> a short spoken description.

The still is downscaled to `max_side`, shown in the app and kept in memory only (ARYA's visuals store, like the
laptop webcam's photos); it's never written to disk. Who describes it is pluggable (VISION_DESCRIBE):

  cloud   (default) ARYA's existing ask-first flow: "Want me to send this one picture to the cloud?" Only on "yes"
          does that single image go to Groq's vision model (arya/tools/screen.read_with_cloud). No = it stays here.
  ollama  a local vision model through Ollama (e.g. qwen2.5vl:3b): nothing leaves the laptop, no question asked,
          but it needs the RAM for a second model
  off     the picture is shown, not described
"""
from __future__ import annotations

import base64
import io
from typing import Protocol

import numpy as np

from arya.vision.logs import get_logger

log = get_logger("describe")

TITLE = "Photo: room camera"
PROMPT = ("This is a still from a home room camera. In at most two short, plain sentences, say what it shows: "
          "people and what they're doing, notable objects, whether the light is on. No lists, no guessing about "
          "anything not visible.")


def downscale(image: np.ndarray, max_side: int) -> np.ndarray:
    import cv2
    h, w = image.shape[:2]
    scale = min(1.0, max_side / max(h, w))
    if scale >= 1.0:
        return image
    return cv2.resize(image, (round(w * scale), round(h * scale)), interpolation=cv2.INTER_AREA)


def encode(image: np.ndarray, fmt: str = "png", quality: int = 85) -> bytes:
    """BGR array -> PNG (what the app and the cloud path expect) or JPEG bytes."""
    from PIL import Image
    buf = io.BytesIO()
    pil = Image.fromarray(np.ascontiguousarray(image[:, :, ::-1]))
    if fmt == "jpeg":
        pil.save(buf, format="JPEG", quality=quality)
    else:
        pil.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


class Describer(Protocol):
    def describe(self, jpeg: bytes, question: str) -> str: ...


class OllamaDescriber:
    """A local vision model via Ollama's /api/generate (blocking; call it in a thread)."""

    def __init__(self, model: str, host: str | None = None, timeout_s: float = 90.0) -> None:
        from arya.core.llm_local import OLLAMA_HOST
        self.model, self.host, self.timeout_s = model, (host or OLLAMA_HOST), timeout_s

    def describe(self, jpeg: bytes, question: str) -> str:
        import httpx
        prompt = PROMPT if not question else f"{PROMPT} The user asked: \"{question}\"."
        r = httpx.post(f"{self.host}/api/generate", timeout=self.timeout_s, json={
            "model": self.model, "prompt": prompt, "stream": False, "keep_alive": "2m",
            "images": [base64.b64encode(jpeg).decode()], "options": {"num_predict": 120, "temperature": 0.2}})
        r.raise_for_status()
        text = (r.json().get("response") or "").strip()
        if not text:
            raise RuntimeError("empty answer from the local vision model")
        return text
