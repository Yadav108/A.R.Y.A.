"""
Vision settings: secrets and switches from .env, everything tunable from vision.json.

  .env (never committed; see .env.example)
      ARYA_VISION=1                 start the room camera with ARYA (also "camera on" by voice)
      TAPO_HOST=192.168.1.50        the camera's IP (Tapo app -> camera -> Settings -> Device info)
      TAPO_USER / TAPO_PASSWORD     the "Camera Account" from the Tapo app (Advanced settings), used for RTSP/ONVIF
      TAPO_CLOUD_PASSWORD           your TP-Link account password: pytapo needs it for pan/tilt and privacy mode
      VISION_PTZ=tapo               tapo (default) | onvif | none
      VISION_FPS=10                 detector frames per second
      VISION_DEVICE=cpu             cpu | gpu (onnxruntime CUDA provider, if installed)
      VISION_OWNER=Aryan            whose face "track me" / "look at me" means (defaults to USER_NAME)
      VISION_DESCRIBE=cloud         cloud (asks first) | ollama (local vision model) | off

  %LOCALAPPDATA%\\ARYA\\vision\\vision.json  (written by calibration, presets, privacy; hand-editable)
      {"tracking": {"kp": 0.7, "deg_per_unit_x": 51.0, ...}, "ptz": {...}, "privacy": false}
      Gains, deadzone, settle time and step limits are re-read when the file changes (hot reload).

Nothing here is hard-coded per camera: degrees per pixel come from tools/vision_calibrate_ptz.py, never a guessed
field of view. Until calibration has run, tracking refuses to start and says how to calibrate.
"""
from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any, Literal, Mapping

from pydantic import BaseModel, Field, SecretStr

from arya.vision.logs import get_logger

log = get_logger("config")

DATA_DIR = Path(os.getenv("ARYA_DATA_DIR") or Path(os.getenv("LOCALAPPDATA") or Path.home()) / "ARYA")
VISION_DIR = DATA_DIR / "vision"
OVERRIDES_FILE = VISION_DIR / "vision.json"
FACES_DIR = VISION_DIR / "faces"
LOG_DIR = VISION_DIR / "logs"
MODELS_DIR = Path(__file__).resolve().parents[1] / "models" / "vision"


class CameraSettings(BaseModel):
    host: str = ""
    user: str = ""
    password: SecretStr = SecretStr("")
    rtsp_port: int = 554
    main_path: str = "stream1"          # 1080p: only for "what do you see?"
    sub_path: str = "stream2"           # low-res: everything the detectors see
    open_timeout_s: float = 6.0         # connect / read timeout: a dead camera is noticed within this
    backoff_initial_s: float = 1.0
    backoff_max_s: float = 60.0
    stale_after_s: float = 3.0          # no new frame for this long -> treat the stream as stalled

    def url(self, stream: Literal["main", "sub"] = "sub") -> str:
        path = self.main_path if stream == "main" else self.sub_path
        from urllib.parse import quote
        cred = f"{quote(self.user, safe='')}:{quote(self.password.get_secret_value(), safe='')}@" if self.user else ""
        return f"rtsp://{cred}{self.host}:{self.rtsp_port}/{path}"

    def redacted_url(self, stream: Literal["main", "sub"] = "sub") -> str:
        path = self.main_path if stream == "main" else self.sub_path
        return f"rtsp://***@{self.host}:{self.rtsp_port}/{path}"


class PTZSettings(BaseModel):
    backend: Literal["tapo", "onvif", "none"] = "tapo"
    cloud_password: SecretStr = SecretStr("")
    onvif_port: int = 2020
    onvif_deg_per_unit_pan: float = 180.0    # ONVIF RelativeMove takes -1..1; refined by calibration
    onvif_deg_per_unit_tilt: float = 57.0
    max_rate_hz: float = 2.0                 # never more than this many motor commands per second
    pan_min: float = -170.0                  # soft limits on the integrated position (0, 0 = home)
    pan_max: float = 170.0
    tilt_min: float = -20.0
    tilt_max: float = 60.0
    pan_sign: int = 1                        # +1: positive moveMotor x turns the view right (calibration sets it)
    tilt_sign: int = 1                       # +1: positive moveMotor y turns the view up
    move_base_s: float = 0.4                 # estimated move time = base + |deg| / speed (calibration sets both)
    move_speed_dps: float = 40.0
    home_s: float = 25.0                     # "go home" without a home preset recalibrates: a full sweep
    look_step_deg: float = 30.0              # "look left" without a number
    presets: dict[str, list[float]] = Field(default_factory=dict)   # name -> [pan, tilt] where it was saved


class TrackingSettings(BaseModel):
    kp: float = 0.7
    ki: float = 0.0
    kd: float = 0.05
    i_limit_deg: float = 10.0                # anti-windup: |ki * integral| never exceeds this
    deadzone: float = 0.08                   # normalised error; no move inside it
    min_step_deg: float = 1.5                # smaller steps are dropped (the motor ignores them anyway)
    max_step_deg: float = 25.0
    settle_s: float = 1.0                    # after a move: move time + stream latency; frames inside are dropped
    samples_per_cycle: int = 2               # fresh detections averaged before the next move
    deg_per_unit_x: float | None = None      # degrees per normalised unit (half the frame); from calibration
    deg_per_unit_y: float | None = None
    stream_latency_s: float | None = None    # measured by calibration (information; settle_s is what's used)
    ema_alpha: float = 0.5                   # target-point smoothing
    outlier_jump: float = 0.35               # normalised jump rejected unless the next frame confirms it
    aim_fraction: float = 0.33               # aim at this fraction of the box height from its top (the face)
    iou_match: float = 0.3                   # same target if the boxes overlap this much
    lost_timeout_s: float = 2.0
    search_timeout_s: float = 10.0
    search_action: Literal["hold", "home", "sweep"] = "hold"
    sweep_step_deg: float = 20.0
    look_at_me_timeout_s: float = 10.0
    log_csv: bool = True

    @property
    def calibrated(self) -> bool:
        return bool(self.deg_per_unit_x) and bool(self.deg_per_unit_y)


class DetectionSettings(BaseModel):
    fps: float = 10.0
    device: Literal["cpu", "gpu"] = "cpu"
    person_conf: float = 0.45
    face_conf: float = 0.5
    face_match: float = 0.45                 # cosine similarity for "that's Aryan"
    faces_every: int = 2                     # run face recognition every Nth processed frame
    gestures_every: int = 3                  # MediaPipe costs ~60-90 ms: every 3rd frame (never with faces), someone in view
    enroll_frames: int = 15


class PresenceSettings(BaseModel):
    enter_after_s: float = 1.5               # seen this long (gaps under leave_after_s allowed) -> PRESENT
    leave_after_s: float = 60.0              # not seen this long -> AWAY
    greet: bool = True
    greet_cooldown_s: float = 1800.0
    unknown_alert: bool = True
    unknown_cooldown_s: float = 600.0
    unknown_after_s: float = 3.0             # an unrecognised face seen this long before it's flagged


class GestureSettings(BaseModel):
    enabled: bool = True
    min_score: float = 0.6
    hold_s: float = 0.5                      # seen this long before it counts
    cooldown_s: float = 2.0                  # and not again until this long after it ended


class DescribeSettings(BaseModel):
    provider: Literal["cloud", "ollama", "off"] = "cloud"
    ollama_model: str = "qwen2.5vl:3b"
    max_side: int = 1280                     # the still is downscaled to this before it goes anywhere


class VisionSettings(BaseModel):
    enabled: bool = False
    owner: str = ""
    privacy: bool = False
    camera: CameraSettings = Field(default_factory=CameraSettings)
    ptz: PTZSettings = Field(default_factory=PTZSettings)
    tracking: TrackingSettings = Field(default_factory=TrackingSettings)
    detection: DetectionSettings = Field(default_factory=DetectionSettings)
    presence: PresenceSettings = Field(default_factory=PresenceSettings)
    gestures: GestureSettings = Field(default_factory=GestureSettings)
    describe: DescribeSettings = Field(default_factory=DescribeSettings)

    @property
    def configured(self) -> bool:
        return bool(self.camera.host)


def _deep_merge(base: dict, extra: Mapping[str, Any]) -> dict:
    out = dict(base)
    for key, value in extra.items():
        if isinstance(value, Mapping) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = value
    return out


def _from_env(env: Mapping[str, str]) -> dict:
    def flag(name: str, default: str = "0") -> bool:
        return env.get(name, default).strip().lower() in {"1", "true", "yes", "on"}

    data: dict[str, Any] = {
        "enabled": flag("ARYA_VISION"),
        "owner": env.get("VISION_OWNER") or env.get("USER_NAME") or "",
        "camera": {"host": env.get("TAPO_HOST", ""), "user": env.get("TAPO_USER", ""),
                   "password": env.get("TAPO_PASSWORD", "")},
        "ptz": {"backend": env.get("VISION_PTZ", "tapo"), "cloud_password": env.get("TAPO_CLOUD_PASSWORD", "")},
        "detection": {},
        "describe": {"provider": env.get("VISION_DESCRIBE", "cloud")},
    }
    if env.get("TAPO_ONVIF_PORT"):
        data["ptz"]["onvif_port"] = int(env["TAPO_ONVIF_PORT"])
    if env.get("VISION_FPS"):
        data["detection"]["fps"] = float(env["VISION_FPS"])
    if env.get("VISION_DEVICE"):
        data["detection"]["device"] = env["VISION_DEVICE"]
    if env.get("VISION_OLLAMA_MODEL"):
        data["describe"]["ollama_model"] = env["VISION_OLLAMA_MODEL"]
    return data


_SECRET_KEYS = {("camera", "host"), ("camera", "user"), ("camera", "password"), ("ptz", "cloud_password")}


def read_overrides(path: Path | None = None) -> dict:
    path = path or OVERRIDES_FILE
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        log.warning("ignoring %s (%s)", path.name, exc)
        return {}
    if not isinstance(data, dict):
        return {}
    for section, key in _SECRET_KEYS:              # secrets only ever come from .env
        if isinstance(data.get(section), dict):
            data[section].pop(key, None)
    return data


def load_settings(env: Mapping[str, str] | None = None, overrides_path: Path | None = None) -> VisionSettings:
    """.env values, then vision.json on top (minus secrets). Invalid json values fall back to the defaults."""
    if env is None:
        try:
            from dotenv import load_dotenv
            load_dotenv()
        except ImportError:
            pass
        env = os.environ
    base = _from_env(env)
    merged = _deep_merge(base, read_overrides(overrides_path))
    try:
        return VisionSettings.model_validate(merged)
    except Exception as exc:
        log.warning("vision.json has invalid values (%s); using .env and defaults", exc)
        return VisionSettings.model_validate(base)


_write_lock = threading.Lock()


def save_overrides(update: Mapping[str, Any], path: Path | None = None) -> None:
    """Merge `update` into vision.json (atomic write). Secrets are never written."""
    path = path or OVERRIDES_FILE
    with _write_lock:
        current = read_overrides(path)
        merged = _deep_merge(current, update)
        for section, key in _SECRET_KEYS:
            if isinstance(merged.get(section), dict):
                merged[section].pop(key, None)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(merged, indent=2, sort_keys=True), encoding="utf-8")
        os.replace(tmp, path)


class SettingsWatcher:
    """Hot reload: `current()` returns fresh settings whenever vision.json's modification time changes."""

    def __init__(self, env: Mapping[str, str] | None = None, path: Path | None = None) -> None:
        self._env = env
        self._path = path or OVERRIDES_FILE
        self._mtime = self._stat()
        self._settings = load_settings(env, self._path)

    def _stat(self) -> float:
        try:
            return self._path.stat().st_mtime
        except OSError:
            return 0.0

    def current(self) -> VisionSettings:
        mtime = self._stat()
        if mtime != self._mtime:
            self._mtime = mtime
            self._settings = load_settings(self._env, self._path)
            log.info("settings reloaded from %s", self._path.name)
        return self._settings
