"""
Calibrate the room camera's pan/tilt for tracking (run once, and again if you move the camera).

    .venv\\Scripts\\python.exe tools\\vision_calibrate_ptz.py --marker marker.png     print this, A5 or bigger
    .venv\\Scripts\\python.exe tools\\vision_calibrate_ptz.py                         calibrate (ARYA stopped)
    .venv\\Scripts\\python.exe tools\\vision_calibrate_ptz.py --no-tilt --dry-run

Stick the printed ArUco marker (4x4, id 7) on a wall 2-4 m away, roughly in the middle of the camera's view, with
nothing moving in front of it. The camera goes home first, then makes +-5, +-10 and +-20 degree moves on each
axis (~1.5 minutes). It measures:
    degrees per normalised unit (x, y)   linear regression of marker shift vs command
    motor direction                      sets pan_sign / tilt_sign so "look left" really looks left
    stream latency                       command -> first frame showing motion (includes the motor's start delay)
    move time                            base + |deg| / speed
and saves them to %LOCALAPPDATA%\\ARYA\\vision\\vision.json. ARYA picks them up without a restart.
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from arya.vision.calibration import StepMeasurement, detect_aruco, run_procedure  # noqa: E402
from arya.vision.camera import CameraStream  # noqa: E402
from arya.vision.config import load_settings, save_overrides  # noqa: E402
from arya.vision.logs import get_logger  # noqa: E402
from arya.vision.ptz import build_ptz  # noqa: E402

log = get_logger("calibrate")


def write_marker(path: Path) -> None:
    import cv2
    tag = cv2.aruco.generateImageMarker(cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_4X4_50), 7, 800)
    page = cv2.copyMakeBorder(tag, 100, 100, 100, 100, cv2.BORDER_CONSTANT, value=255)
    cv2.imwrite(str(path), page)
    log.info("marker written to %s: print it with a white border, at least 12 cm wide", path)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--marker", type=Path, help="write a printable marker PNG and exit")
    ap.add_argument("--no-tilt", action="store_true")
    ap.add_argument("--no-home", action="store_true", help="skip the initial motor recalibration")
    ap.add_argument("--dry-run", action="store_true", help="print the result without saving it")
    args = ap.parse_args()
    if args.marker:
        write_marker(args.marker)
        return 0
    settings = load_settings()
    if not settings.configured:
        log.error("TAPO_HOST is not set in .env")
        return 1
    cam = CameraStream(settings.camera)
    ptz = build_ptz(settings)
    raw = ptz.inner
    for attr in ("pan_sign", "tilt_sign"):          # measure the motor's own direction
        if hasattr(raw, attr):
            setattr(raw, attr, 1)
    cam.start()
    try:
        first = cam.wait_next(0, timeout=15)
        if first is None:
            log.error("no video from the camera (%s)", cam.last_error or "timeout")
            return 1
        if not args.no_home:
            log.info("recalibrating the motor (full sweep, ~25 s)...")
            raw.calibrate()
            time.sleep(settings.ptz.home_s)
        seq, misses = first.seq, 0
        for _ in range(30):
            f = cam.wait_next(seq, timeout=2)
            if f is None:
                continue
            seq = f.seq
            if detect_aruco(f.image) is None:
                misses += 1
        if misses > 10:
            log.error("can't see the marker reliably (%d/30 frames missed). Print it bigger or add light.", misses)
            return 2
        size = first.size
        state = {"seq": seq}

        def record(seconds: float):
            out, end = [], time.monotonic() + seconds
            while time.monotonic() < end:
                f = cam.wait_next(state["seq"], timeout=1)
                if f is None:
                    continue
                state["seq"] = f.seq
                out.append((f.ts, detect_aruco(f.image)))
            return out

        def show(m: StepMeasurement) -> None:
            log.info("  %s %+5.0f deg: shift %s, latency %s, move %s", m.axis, m.command,
                     "n/a" if m.shift is None else f"{m.shift:+.3f}",
                     "n/a" if m.latency is None else f"{m.latency:.2f} s",
                     "n/a" if m.move_time is None else f"{m.move_time:.2f} s")

        log.info("measuring (keep the marker clear)...")
        result = run_procedure(raw.move, record, time.monotonic, size, tilt=not args.no_tilt, progress=show)
    except ValueError as exc:
        log.error("calibration failed: %s", exc)
        return 3
    finally:
        cam.stop()
    log.info("result:")
    log.info("  deg per unit x  %.1f  (field of view ~%.0f deg, fit r2 %.3f, pan_sign %+d)",
             result.x.deg_per_unit, 2 * result.x.deg_per_unit, result.x.r2, result.x.sign)
    if result.y:
        log.info("  deg per unit y  %.1f  (field of view ~%.0f deg, fit r2 %.3f, tilt_sign %+d)",
                 result.y.deg_per_unit, 2 * result.y.deg_per_unit, result.y.r2, result.y.sign)
    log.info("  latency         %.2f s (stream + motor start)", result.latency_s)
    log.info("  move time       %.2f s + |deg| / %.0f deg/s", result.move_base_s, result.move_speed_dps)
    if result.x.r2 < 0.95:
        log.warning("the fit is poor (r2 < 0.95): something moved in front of the marker? Run it again.")
    if args.dry_run:
        return 0
    save_overrides(result.overrides())
    log.info("saved. Say \"track me\" to try it; tune with tools\\vision_plot_tracking.py.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
