"""
CameraStream: the Tapo's RTSP stream read in a background thread, keeping only the newest frame.

  - stream2 (low-res) feeds the detectors; `grab_still()` opens stream1 (1080p) just long enough for one frame.
  - The reader always decodes every frame (so the newest is really the newest); consumers take `latest()`.
  - A failed connect or a stalled stream is retried with exponential backoff (1 s, 2 s, 4 s … up to 60 s), and
    CameraOffline / CameraOnline are published once per outage, not once per retry.
  - `pause()` (privacy mode) closes the connection entirely: nothing is captured until `resume()`.

The RTSP connection is TCP (Wi-Fi drops UDP packets, which shows up as smeared frames) with a socket timeout, so
a camera that disappears mid-stream is noticed within `open_timeout_s` instead of hanging forever.
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Callable, Iterator, Literal, Protocol

import numpy as np

from arya.vision.config import CameraSettings
from arya.vision.events import CameraOffline, CameraOnline, EventBus
from arya.vision.logs import get_logger

log = get_logger("camera")

StreamName = Literal["main", "sub"]


class CameraUnavailable(RuntimeError):
    """No frame to give: offline, still connecting, or paused for privacy."""


@dataclass(frozen=True)
class Frame:
    image: np.ndarray        # H x W x 3, BGR, uint8
    ts: float                # time.monotonic() when it was decoded (the scene is older: stream latency)
    seq: int
    stream: StreamName = "sub"

    @property
    def size(self) -> tuple[int, int]:
        h, w = self.image.shape[:2]
        return w, h


class FrameSource(Protocol):
    def frames(self) -> Iterator[np.ndarray]: ...
    def close(self) -> None: ...


SourceFactory = Callable[[str, float], FrameSource]


class PyAVSource:
    """RTSP over TCP via PyAV (FFmpeg). Raises on connect failure; `frames()` raises when the stream stalls."""

    def __init__(self, url: str, timeout_s: float) -> None:
        import av
        self._container = av.open(
            url,
            options={"rtsp_transport": "tcp", "flags": "low_delay", "max_delay": "500000"},
            timeout=(timeout_s, timeout_s),
        )
        self._stream = self._container.streams.video[0]
        self._stream.thread_type = "AUTO"

    def frames(self) -> Iterator[np.ndarray]:
        for frame in self._container.decode(self._stream):
            yield frame.to_ndarray(format="bgr24")

    def close(self) -> None:
        try:
            self._container.close()
        except Exception:
            pass


def open_pyav(url: str, timeout_s: float) -> FrameSource:
    return PyAVSource(url, timeout_s)


class CameraStream:
    def __init__(self, settings: CameraSettings, bus: EventBus | None = None,
                 source_factory: SourceFactory = open_pyav, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] | None = None) -> None:
        self.settings = settings
        self.bus = bus or EventBus()
        self._factory = source_factory
        self._clock = clock
        self._sleep = sleep                   # tests inject this; default waits on the stop event
        self._stream: StreamName = "sub"
        self._frame: Frame | None = None
        self._seq = 0
        self._cond = threading.Condition()
        self._stop = threading.Event()
        self._paused = threading.Event()
        self._reconnect = threading.Event()
        self._thread: threading.Thread | None = None
        self._online = False
        self._outage_reported = False
        self.last_error = ""
        self.backoff_s = settings.backoff_initial_s

    # ── lifecycle ────────────────────────────────────────────────────────────

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="vision-camera", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        self._paused.clear()
        with self._cond:
            self._cond.notify_all()
        if self._thread:
            self._thread.join(timeout)
            if self._thread.is_alive():
                log.warning("camera thread did not stop within %.0f s (blocked in a read)", timeout)
        self._thread = None
        self._set_offline_quietly()

    def pause(self) -> None:
        """Privacy: drop the connection and the buffered frame; capture nothing until resume()."""
        self._paused.set()
        with self._cond:
            self._frame = None
            self._cond.notify_all()
        self._set_offline_quietly()
        log.info("paused (privacy): stream closed")

    def resume(self) -> None:
        if self._paused.is_set():
            self._paused.clear()
            self.backoff_s = self.settings.backoff_initial_s
            log.info("resumed")

    def set_stream(self, stream: StreamName) -> None:
        if stream != self._stream:
            self._stream = stream
            self._reconnect.set()

    # ── consumers ────────────────────────────────────────────────────────────

    @property
    def paused(self) -> bool:
        return self._paused.is_set()

    @property
    def online(self) -> bool:
        frame = self._frame
        return self._online and frame is not None and self._clock() - frame.ts < self.settings.stale_after_s

    def latest(self) -> Frame | None:
        """The newest frame, or None if there is none recent enough to trust."""
        frame = self._frame
        if frame is None or self._clock() - frame.ts > self.settings.stale_after_s:
            return None
        return frame

    def wait_next(self, after_seq: int, timeout: float) -> Frame | None:
        """Block until a frame newer than `after_seq` arrives (or timeout / stop / pause)."""
        deadline = self._clock() + timeout
        with self._cond:
            while not self._stop.is_set() and not self._paused.is_set():
                frame = self._frame
                if frame is not None and frame.seq > after_seq:
                    return frame
                remaining = deadline - self._clock()
                if remaining <= 0:
                    return None
                self._cond.wait(min(remaining, 0.25))
        return None

    def grab_still(self, skip: int = 3) -> np.ndarray:
        """One full-resolution frame from stream1 (a separate, short-lived connection)."""
        if self._paused.is_set():
            raise CameraUnavailable("privacy")
        source = None
        try:
            source = self._factory(self.settings.url("main"), self.settings.open_timeout_s)
            for i, image in enumerate(source.frames()):
                if i >= skip:                 # the first frames after connecting are often half-decoded
                    return image
        except CameraUnavailable:
            raise
        except Exception as exc:
            raise CameraUnavailable(f"stream1: {type(exc).__name__}: {exc}") from exc
        finally:
            if source is not None:
                source.close()
        raise CameraUnavailable("stream1 ended before a frame arrived")

    # ── reader thread ────────────────────────────────────────────────────────

    def _store(self, image: np.ndarray) -> None:
        with self._cond:
            self._seq += 1
            self._frame = Frame(image=image, ts=self._clock(), seq=self._seq, stream=self._stream)
            self._cond.notify_all()

    def _wait(self, seconds: float) -> None:
        if self._sleep is not None:
            self._sleep(seconds)
        else:
            self._stop.wait(seconds)

    def _set_offline_quietly(self) -> None:
        self._online = False

    def _run(self) -> None:
        while not self._stop.is_set():
            if self._paused.is_set():
                self._stop.wait(0.2)
                continue
            self._reconnect.clear()
            stream = self._stream
            url = self.settings.url(stream)
            source: FrameSource | None = None
            error = "stream ended"
            try:
                source = self._factory(url, self.settings.open_timeout_s)
                for image in source.frames():
                    if self._stop.is_set() or self._paused.is_set() or self._reconnect.is_set():
                        break
                    self._store(image)
                    if not self._online:
                        self._online = True
                        self.backoff_s = self.settings.backoff_initial_s
                        self.last_error = ""
                        if self._outage_reported:
                            log.info("back online (%s)", self.settings.redacted_url(stream))
                        else:
                            log.info("connected (%s)", self.settings.redacted_url(stream))
                        self._outage_reported = False
                        self.bus.publish(CameraOnline(stream=stream))
            except Exception as exc:
                error = f"{type(exc).__name__}: {exc}"
            finally:
                if source is not None:
                    source.close()
            if self._stop.is_set() or self._paused.is_set() or self._reconnect.is_set():
                continue
            self._online = False
            self.last_error = error
            delay = self.backoff_s
            if not self._outage_reported:
                self._outage_reported = True
                log.warning("offline (%s); retrying in %.0f s", _redact(error, self.settings), delay)
                self.bus.publish(CameraOffline(reason=_redact(error, self.settings), retry_in_s=delay))
            self._wait(delay)
            self.backoff_s = min(self.backoff_s * 2, self.settings.backoff_max_s)


def _redact(text: str, settings: CameraSettings) -> str:
    from urllib.parse import quote
    secret = settings.password.get_secret_value()
    if secret:
        text = text.replace(quote(secret, safe=""), "***").replace(secret, "***")
    return text
