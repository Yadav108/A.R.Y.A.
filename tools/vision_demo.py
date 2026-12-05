"""
Debug window for the room camera: boxes and names, FPS, and the tracking overlay.

    .venv\\Scripts\\python.exe tools\\vision_demo.py                 the real camera (TAPO_* in .env; ARYA stopped)
    .venv\\Scripts\\python.exe tools\\vision_demo.py --sim           simulated camera + walking person, no hardware
    .venv\\Scripts\\python.exe tools\\vision_demo.py --sim --latency 1.5 --speed 4 --kp 0.8 --ki 0.1

Keys: arrows / WASD = pan/tilt 10 deg, t = track (you, else the nearest person), l = look at me, x = stop
tracking, h = go home, q / Esc = quit.
Overlay: grey boxes = people, green/red = known/unknown faces, thick box = tracking target, white dot = raw aim
point, cross = filtered point, rectangle = deadzone; the second line shows error, P/I/D terms and the last command.
Every tracking run writes a CSV to %LOCALAPPDATA%\\ARYA\\vision\\logs (plot it with tools\\vision_plot_tracking.py).
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import cv2  # noqa: E402

from arya.vision.config import load_settings  # noqa: E402
from arya.vision.logs import get_logger  # noqa: E402
from arya.vision.overlay import draw, render_sim_frame  # noqa: E402

log = get_logger("demo")

KEYS = {  # waitKeyEx codes on Windows, and WASD
    2424832: (-10, 0), 2555904: (10, 0), 2490368: (0, 10), 2621440: (0, -10),
    ord("a"): (-10, 0), ord("d"): (10, 0), ord("w"): (0, 10), ord("s"): (0, -10),
}


def handle_key(key: int, svc_track, svc_stop, ptz, owner: str | None) -> str:
    if key in KEYS:
        r = ptz.move(*KEYS[key])
        return "moved" if r.accepted else r.reason
    if key == ord("t"):
        svc_track(owner, False)
        return "tracking"
    if key == ord("l"):
        svc_track(owner, True)
        return "look at me"
    if key == ord("x"):
        svc_stop()
        return "stopped"
    if key == ord("h"):
        ptz.home()
        return "home"
    return ""


def run_camera() -> int:
    from arya.vision.service import VisionError, VisionService
    settings = load_settings()
    if not settings.configured:
        log.error("TAPO_HOST is not set in .env (see .env.example)")
        return 1
    svc = VisionService(settings)
    latest: dict = {}
    svc.listeners.append(lambda frame, result: latest.update(frame=frame, result=result))
    svc.start()
    note, shown = "", 0
    try:
        while True:
            frame, result = latest.get("frame"), latest.get("result")
            if frame is not None and frame.seq != shown:
                shown = frame.seq
                img = draw(frame.image.copy(), result.persons, result.faces, svc.tracker.view, svc.status().fps,
                           [f"pan {svc.ptz.pan:+.0f} tilt {svc.ptz.tilt:+.0f}  {note}"])
                cv2.imshow("ARYA vision", img)
            elif not svc.camera.online:
                time.sleep(0.2)
            key = cv2.waitKeyEx(15)
            if key in (ord("q"), 27):
                break
            try:
                note = handle_key(key, svc.track, svc.stop_tracking, svc.ptz, settings.owner or None) or note
            except VisionError as exc:
                note = exc.code
    except KeyboardInterrupt:
        pass
    finally:
        svc.stop()
        cv2.destroyAllWindows()
    return 0


def run_sim(args: argparse.Namespace) -> int:
    from arya.vision.config import PTZSettings, TrackingSettings
    from arya.vision.ptz import SafePTZ
    from arya.vision.sim import SimClock, SimConfig, SimulatedPTZPlant, moving_target, static_target
    from arya.vision.tracking import Observation, TrackingController

    clock = SimClock()
    cfg = SimConfig(latency_s=args.latency, noise_px=args.noise, dropout=args.dropout)
    walker = moving_target(30.0, args.speed, el=5.0) if args.speed else static_target(35.0, 8.0)
    plant = SimulatedPTZPlant(cfg, walker, clock, distractors=[static_target(-40.0, 0.0)], name="You")
    ptz = SafePTZ(plant, PTZSettings(move_base_s=0.4, move_speed_dps=40.0), clock=clock, sleep=clock.sleep)
    settings = TrackingSettings(deg_per_unit_x=cfg.deg_per_unit_x, deg_per_unit_y=cfg.deg_per_unit_y,
                                stream_latency_s=args.latency, kp=args.kp, ki=args.ki, kd=args.kd)
    tracker = TrackingController(ptz, settings, clock=clock)
    tracker.start("You")
    fps, note = 10.0, "tracking"
    try:
        while True:
            t0 = time.monotonic()
            clock.advance(1.0 / fps)
            dets = plant.detections(clock.t)
            tracker.update(Observation(dets, clock.t, (cfg.width, cfg.height)))
            err = plant.true_error()
            img = draw(render_sim_frame(plant, clock.t), dets, None, tracker.view, fps,
                       [f"t {clock.t:5.1f}s  true error {err[0]:+.1f} deg" if err else "target gone", note])
            cv2.imshow("ARYA vision (simulated)", img)
            key = cv2.waitKeyEx(max(1, int(1000 / fps - (time.monotonic() - t0) * 1000)))
            if key in (ord("q"), 27):
                break
            note = handle_key(key, lambda n, o: tracker.start("You", one_shot=o), tracker.stop, ptz, "You") or note
    except KeyboardInterrupt:
        pass
    finally:
        tracker.stop()
        cv2.destroyAllWindows()
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--sim", action="store_true")
    ap.add_argument("--latency", type=float, default=1.0)
    ap.add_argument("--speed", type=float, default=3.0, help="walker speed in deg/s (0 = standing still)")
    ap.add_argument("--noise", type=float, default=4.0)
    ap.add_argument("--dropout", type=float, default=0.05)
    ap.add_argument("--kp", type=float, default=0.7)
    ap.add_argument("--ki", type=float, default=0.0)
    ap.add_argument("--kd", type=float, default=0.05)
    args = ap.parse_args()
    return run_sim(args) if args.sim else run_camera()


if __name__ == "__main__":
    raise SystemExit(main())
