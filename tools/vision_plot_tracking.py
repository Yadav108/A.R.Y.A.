"""
Plot tracking for gain tuning.

    .venv\\Scripts\\python.exe tools\\vision_plot_tracking.py                     newest CSV in %LOCALAPPDATA%\\ARYA\\vision\\logs
    .venv\\Scripts\\python.exe tools\\vision_plot_tracking.py path\\to\\tracking-....csv --out plot.png
    .venv\\Scripts\\python.exe tools\\vision_plot_tracking.py --sim --out sim.png  simulator: gains compared, ground truth

From a CSV (one row per control cycle): top, the normalised horizontal error, raw and filtered, with the deadzone
band; bottom, the pan step sent each cycle (hollow = rejected: busy / rate / limit). What to look for:
    error crosses zero and comes back       overshoot -> lower kp (or raise settle_s if latency is high)
    error shrinks slowly over many cycles   kp too low
    error stays on one side while you walk  lag -> add ki ~0.1
    steps alternate sign every cycle        oscillation -> settle_s too short for the real latency
"""
from __future__ import annotations

import argparse
import csv
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from arya.vision.config import LOG_DIR  # noqa: E402
from arya.vision.logs import get_logger  # noqa: E402

log = get_logger("plot")

# Categorical slots 1-3 (fixed order), text and grid inks: a light chart surface
SERIES = ["#257de0", "#f47230", "#00b894"]
TEXT, TEXT_2, GRID, BAND, SURFACE = "#191919", "#666666", "#e7e7e7", "#f1f1f1", "#ffffff"


def _style(ax, ylabel: str) -> None:
    ax.set_facecolor(SURFACE)
    ax.grid(axis="y", color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    for side in ("left", "bottom"):
        ax.spines[side].set_color(GRID)
    ax.tick_params(colors=TEXT_2, labelsize=9, length=0)
    ax.set_ylabel(ylabel, color=TEXT_2, fontsize=9)


def plot_csv(path: Path, out: Path, deadzone: float = 0.08) -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    rows = list(csv.DictReader(path.open(encoding="utf-8")))
    if not rows:
        raise SystemExit(f"{path.name} has no cycles")
    t0 = float(rows[0]["t"])
    t = [float(r["t"]) - t0 for r in rows]
    fig, (top, bottom) = plt.subplots(2, 1, figsize=(9, 5.5), sharex=True, gridspec_kw={"height_ratios": [3, 2]})
    fig.patch.set_facecolor(SURFACE)
    top.axhspan(-deadzone, deadzone, color=BAND, zorder=0)
    top.plot(t, [float(r["err_x"]) for r in rows], color=SERIES[0], linewidth=2, label="raw error")
    top.plot(t, [float(r["filt_x"]) for r in rows], color=SERIES[1], linewidth=2, label="filtered error")
    top.axhline(0, color=TEXT_2, linewidth=0.8)
    _style(top, "horizontal error (normalised)")
    top.legend(frameon=False, fontsize=9, labelcolor=TEXT, loc="lower right")
    top.set_title(f"Tracking: {path.name}", color=TEXT, fontsize=11, loc="left")
    ok = [(ti, float(r["cmd_pan"])) for ti, r in zip(t, rows) if r["accepted"] == "True"]
    rejected = [ti for ti, r in zip(t, rows) if r["accepted"] != "True" and r["note"] not in ("deadzone",
                                                                                               "below min step")]
    if ok:
        bottom.vlines([a for a, _ in ok], 0, [b for _, b in ok], color=SERIES[0], linewidth=2)
        bottom.scatter([a for a, _ in ok], [b for _, b in ok], s=36, color=SERIES[0], edgecolors=SURFACE,
                       linewidths=2, zorder=3)
    if rejected:
        bottom.scatter(rejected, [0] * len(rejected), s=36, facecolors="none", edgecolors=TEXT_2, zorder=3)
    bottom.axhline(0, color=TEXT_2, linewidth=0.8)
    _style(bottom, "pan step sent (deg)")
    bottom.set_xlabel("seconds", color=TEXT_2, fontsize=9)
    fig.tight_layout()
    fig.savefig(out, dpi=130, facecolor=SURFACE)
    log.info("wrote %s (%d cycles)", out, len(rows))


def plot_sim(out: Path, latency: float = 1.0) -> None:
    """The convergence plot: ground-truth error after a 35 deg step, for three gain sets, in the simulator."""
    import logging

    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    from arya.vision.config import PTZSettings, TrackingSettings
    from arya.vision.ptz import SafePTZ
    from arya.vision.sim import SimClock, SimConfig, SimulatedPTZPlant, moving_target, run_tracking, static_target
    from arya.vision.tracking import TrackingController

    logging.getLogger("arya.vision").setLevel(logging.WARNING)
    gains = [("Kp 0.7, Kd 0.05 (default)", dict(kp=0.7, kd=0.05)),
             ("Kp 0.7, Ki 0.1, Kd 0.05", dict(kp=0.7, ki=0.1, kd=0.05)),
             ("Kp 1.0 (aggressive)", dict(kp=1.0, kd=0.0))]

    def run(target, kw, seconds):
        clock = SimClock()
        cfg = SimConfig(latency_s=latency, seed=1)
        plant = SimulatedPTZPlant(cfg, target, clock)
        ptz = SafePTZ(plant, PTZSettings(move_base_s=0.4, move_speed_dps=40.0), clock=clock, sleep=clock.sleep)
        settings = TrackingSettings(deg_per_unit_x=cfg.deg_per_unit_x * 1.15, deg_per_unit_y=cfg.deg_per_unit_y,
                                    stream_latency_s=latency, log_csv=False, **kw)     # calibration 15 % off
        tracker = TrackingController(ptz, settings, clock=clock)
        tracker.start()
        return run_tracking(plant, tracker, clock, seconds), cfg

    fig, (a, b) = plt.subplots(2, 1, figsize=(9, 6.5))
    fig.patch.set_facecolor(SURFACE)
    for ax, target, seconds, title in (
            (a, static_target(35.0, 8.0), 15.0, "Person standing 35 deg off-centre"),
            (b, moving_target(0.0, 4.0, el=5.0, t0=2.0), 40.0, "Person walking at 4 deg/s from t = 2 s")):
        cfg = None
        for colour, (label, kw) in zip(SERIES, gains):
            trace, cfg = run(target, kw, seconds)
            ax.plot([r.t for r in trace], [r.err_pan for r in trace], color=colour, linewidth=2, label=label)
        dz = 0.08 * cfg.deg_per_unit_x
        ax.axhspan(-dz, dz, color=BAND, zorder=0)
        ax.axhline(0, color=TEXT_2, linewidth=0.8)
        _style(ax, "true pan error (deg)")
        ax.set_title(title, color=TEXT, fontsize=10, loc="left")
    a.legend(frameon=False, fontsize=9, labelcolor=TEXT, loc="upper right")
    b.set_xlabel("seconds", color=TEXT_2, fontsize=9)
    fig.suptitle(f"Simulated tracking: {latency:.1f} s stream latency, noisy detections, calibration 15 % off "
                 "(simulated data)", color=TEXT, fontsize=11, x=0.01, ha="left")
    fig.tight_layout()
    fig.savefig(out, dpi=130, facecolor=SURFACE)
    log.info("wrote %s", out)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("csv", nargs="?", type=Path)
    ap.add_argument("--out", type=Path)
    ap.add_argument("--sim", action="store_true")
    ap.add_argument("--latency", type=float, default=1.0)
    ap.add_argument("--deadzone", type=float, default=0.08)
    args = ap.parse_args()
    if args.sim:
        plot_sim(args.out or Path("tracking_sim.png"), args.latency)
        return 0
    path = args.csv
    if path is None:
        logs = sorted(LOG_DIR.glob("tracking-*.csv"))
        if not logs:
            log.error("no tracking logs in %s yet: say \"track me\" first", LOG_DIR)
            return 1
        path = logs[-1]
    plot_csv(path, args.out or path.with_suffix(".png"), args.deadzone)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
