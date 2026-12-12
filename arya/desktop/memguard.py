"""
A Stop button for when the laptop runs out of memory.

When memory is nearly gone, ARYA goes deaf: its wake-word listener fails on every audio block with MemoryError
(2,814 times in the log, up to 86 an hour on 2026-12-11), so a spoken "stop", or any other command, never
arrives. ARYA's own window and tray menu live in the same starved process, so a button there would freeze too.

This guard therefore runs in the small watchdog process (arya/desktop/supervisor.py), which stays responsive.
Every 2 s it reads two numbers from Windows (GlobalMemoryStatusEx, no extra packages):
  * free RAM, and
  * free commit: how much more memory programs may still reserve. This is the one that runs out on this
    laptop (5.9 GB RAM, ~21 GB commit limit) and makes allocations fail.
When either one stays critical for two checks (not in ARYA's first 3 minutes, while models load), a small always-on-top panel appears in the bottom-right corner:

    Memory is almost full - ARYA can't hear you.     [Stop & free memory]  [Restart ARYA]  [Hide]

  * Stop & free memory: silences ARYA and cancels what it is doing (POST /api/stop, like saying "stop"), then
    unloads the local language model from Ollama (keep_alive 0; it loads again by itself on the next question).
    The model is the biggest user of memory (2-7 GB), so ARYA can usually hear you again within seconds.
  * Restart ARYA: ends ARYA's process; the watchdog starts it again (after a short wait, so memory can recover).
  * Hide: hides the panel until memory has recovered and runs out again.
The panel hides itself once memory has clearly recovered. Nothing happens automatically: you decide.

Settings: ARYA_OOM_COMMIT_MB (default 300) and ARYA_OOM_RAM_MB (default 200) are the thresholds;
ARYA_MEMGUARD=0 turns the guard off.
"""
from __future__ import annotations

import ctypes
import json
import os
import threading
import time
import urllib.request

ENABLED = os.getenv("ARYA_MEMGUARD", "1") != "0"
SHOW_COMMIT_MB = int(os.getenv("ARYA_OOM_COMMIT_MB", "300"))
SHOW_RAM_MB = int(os.getenv("ARYA_OOM_RAM_MB", "200"))
HIDE_COMMIT_MB = SHOW_COMMIT_MB + 300      # hysteresis: well clear of the threshold before the panel goes
# 2026-12-12: ARYA running normally leaves 0.8-1.2 GB commit free; loading the model at startup dipped to 464 MB
# (no MemoryError) and showed the panel by mistake. Hence 300 MB, and no alarm while ARYA starts.
STARTUP_GRACE_S = 180                      # models load for the first minutes after ARYA (re)starts
HIDE_RAM_MB = SHOW_RAM_MB + 200
CHECK_MS = 2000
SHOW_AFTER = 2                             # critical for 2 checks in a row (4 s): not a one-off spike
HIDE_AFTER = 5                             # recovered for 10 s
OLLAMA_URL = os.getenv("OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")


def _log(text: str) -> None:
    try:
        from arya.desktop.supervisor import _log as log
        log(f"memory guard: {text}")
    except Exception:
        pass


# ── Measuring ────────────────────────────────────────────────────────────────

class _MemoryStatus(ctypes.Structure):
    _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]


def memory() -> tuple[int, int]:
    """(free RAM, free commit) in MB."""
    m = _MemoryStatus()
    m.dwLength = ctypes.sizeof(_MemoryStatus)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)):
        raise OSError("GlobalMemoryStatusEx failed")
    return m.ullAvailPhys >> 20, m.ullAvailPageFile >> 20


class Gauge:
    """When to show and hide the panel: critical for SHOW_AFTER checks, recovered for HIDE_AFTER checks."""

    def __init__(self) -> None:
        self.shown = False
        self.dismissed = False             # "Hide" pressed: stay hidden until memory recovers
        self._bad = self._good = 0

    def update(self, ram_mb: int, commit_mb: int, starting: bool = False) -> str | None:
        """'show' / 'hide' when the panel should change, else None. While ARYA starts, low memory is expected."""
        critical = (ram_mb < SHOW_RAM_MB or commit_mb < SHOW_COMMIT_MB) and not starting
        recovered = ram_mb >= HIDE_RAM_MB and commit_mb >= HIDE_COMMIT_MB
        self._bad = self._bad + 1 if critical else 0
        self._good = self._good + 1 if recovered else 0
        if not self.shown and not self.dismissed and self._bad >= SHOW_AFTER:
            self.shown = True
            return "show"
        if self._good >= HIDE_AFTER:
            self.dismissed = False
            if self.shown:
                self.shown = False
                return "hide"
        return None

    def dismiss(self) -> None:
        self.shown, self.dismissed = False, True


# ── Acting ───────────────────────────────────────────────────────────────────

def _request(url: str, body: dict | None = None, headers: dict | None = None, timeout: float = 5.0) -> dict:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json", **(headers or {})},
                                 method="POST" if data is not None else "GET")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read()
    return json.loads(raw) if raw else {}


def stop_arya(port: int) -> bool:
    """Silence ARYA and cancel the current turn. False when ARYA doesn't answer (too starved)."""
    try:
        from arya.server import security
        _request(f"http://127.0.0.1:{port}/api/stop", {}, {"x-arya-token": security.TOKEN}, timeout=4.0)
        return True
    except Exception as exc:
        _log(f"stop not answered ({type(exc).__name__})")
        return False


def unload_models() -> list[str]:
    """Unload every model Ollama holds in memory (they load again on the next question)."""
    try:
        loaded = [m.get("name") or m.get("model") for m in _request(f"{OLLAMA_URL}/api/ps", timeout=4.0)
                  .get("models", [])]
    except Exception as exc:
        _log(f"Ollama not reachable ({type(exc).__name__})")
        return []
    done = []
    for name in filter(None, loaded):
        try:
            _request(f"{OLLAMA_URL}/api/generate", {"model": name, "keep_alive": 0}, timeout=15.0)
            done.append(name)
        except Exception as exc:
            _log(f"could not unload {name} ({type(exc).__name__})")
    return done


def emergency_stop(port: int, measure=memory, settle_s: float = 2.0) -> str:
    """The Stop button: silence ARYA, unload the model, and say what it freed."""
    before = measure()[1]
    stopped = stop_arya(port)
    unloaded = unload_models()
    time.sleep(settle_s)
    ram, commit = measure()
    freed = max(0, commit - before)
    parts = ["Stopped ARYA." if stopped else "ARYA didn't answer (too short of memory)."]
    if unloaded:
        parts.append(f"Unloaded {', '.join(unloaded)}, freed {freed / 1024:.1f} GB.")
    else:
        parts.append("No language model was loaded.")
    if ram < SHOW_RAM_MB or commit < SHOW_COMMIT_MB:
        parts.append("Still short of memory: close an app, or restart ARYA.")
    text = " ".join(parts)
    _log(text)
    return text


# ── The panel ────────────────────────────────────────────────────────────────

class _Panel:
    """Built once at start (hidden), so showing it needs no new memory when memory is gone."""

    BG, FG, RED, GREY = "#1b1b1f", "#f2f2f2", "#e5484d", "#3a3a40"

    def __init__(self, port: int, restart) -> None:
        import tkinter as tk
        self.port, self.restart_cb, self.gauge, self.busy = port, restart, Gauge(), False
        self.root = root = tk.Tk()
        root.withdraw()
        root.overrideredirect(True)
        root.attributes("-topmost", True)
        root.configure(bg=self.BG, highlightthickness=2, highlightbackground=self.RED)
        self.title = tk.Label(root, text="Memory is almost full", font=("Segoe UI", 11, "bold"), bg=self.BG,
                              fg=self.FG, anchor="w")
        self.title.pack(fill="x", padx=14, pady=(10, 0))
        self.info = tk.Label(root, text="ARYA can't hear you right now.", font=("Segoe UI", 9), bg=self.BG,
                             fg="#c8c8cc", anchor="w", justify="left", wraplength=330)
        self.info.pack(fill="x", padx=14, pady=(2, 8))
        row = tk.Frame(root, bg=self.BG)
        row.pack(fill="x", padx=14, pady=(0, 12))

        def button(text, colour, command):
            b = tk.Button(row, text=text, command=command, font=("Segoe UI", 9, "bold"), bg=colour, fg="white",
                          activebackground=colour, activeforeground="white", relief="flat", bd=0, padx=10, pady=5,
                          cursor="hand2")
            b.pack(side="left", padx=(0, 6))
            return b
        self.stop_btn = button("Stop & free memory", self.RED, self._stop)
        button("Restart ARYA", self.GREY, self._restart)
        button("Hide", self.GREY, self._hide)
        root.after(CHECK_MS, self._tick)

    def _place(self) -> None:
        self.root.update_idletasks()
        w, h = self.root.winfo_reqwidth(), self.root.winfo_reqheight()
        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        self.root.geometry(f"+{sw - w - 16}+{sh - h - 64}")

    def show(self, ram: int, commit: int) -> None:
        self.title.config(text="Memory is almost full")
        self.info.config(text=f"ARYA can't hear you right now ({ram} MB RAM, {commit} MB commit left). "
                              "Stop it and free memory?")
        self.stop_btn.config(state="normal")
        self._place()
        self.root.deiconify()
        self.root.lift()

    def _tick(self) -> None:
        try:
            ram, commit = memory()
            change = self.gauge.update(ram, commit, starting=starting())
            if change == "show":
                _log(f"critical ({ram} MB RAM, {commit} MB commit free) — showing the Stop button")
                self.show(ram, commit)
            elif change == "hide" and not self.busy:
                _log(f"recovered ({ram} MB RAM, {commit} MB commit free)")
                self.root.withdraw()
        except Exception as exc:
            _log(f"check failed ({type(exc).__name__}: {exc})")
        self.root.after(CHECK_MS, self._tick)

    def _work(self, label: str, job) -> None:
        if self.busy:
            return
        self.busy = True
        self.stop_btn.config(state="disabled")
        self.title.config(text=label)

        def run():
            try:
                text = job()
            except Exception as exc:
                text = f"That didn't work ({type(exc).__name__})."
            self.root.after(0, lambda: self._done(text))
        threading.Thread(target=run, daemon=True, name="memguard-action").start()

    def _done(self, text: str) -> None:
        self.busy = False
        self.title.config(text="Done")
        self.info.config(text=text)
        self.stop_btn.config(state="normal")
        self._place()

    def _stop(self) -> None:
        self._work("Stopping ARYA and freeing memory…", lambda: emergency_stop(self.port))

    def _restart(self) -> None:
        def job():
            ok = self.restart_cb()
            _log("restart requested" + ("" if ok else " — ARYA isn't running"))
            return "Restarting ARYA — it will be back in about a minute." if ok else "ARYA isn't running."
        self._work("Restarting ARYA…", job)

    def _hide(self) -> None:
        self.gauge.dismiss()
        self.root.withdraw()


_child: dict = {"proc": None, "since": float("-inf")}


def set_child(proc) -> None:
    """The watchdog's current ARYA process (for "Restart ARYA"); its start begins the startup grace."""
    _child["proc"], _child["since"] = proc, time.monotonic()


def starting(now: float | None = None) -> bool:
    return (now if now is not None else time.monotonic()) - _child["since"] < STARTUP_GRACE_S


def restart_child() -> bool:
    proc = _child["proc"]
    if proc is None or proc.poll() is not None:
        return False
    proc.kill()                            # the watchdog notices the exit and starts ARYA again
    return True


def start(port: int) -> threading.Thread | None:
    """Run the guard in a thread of the watchdog process (its panel has its own Tk loop there)."""
    if not ENABLED or os.name != "nt":
        return None

    def run():
        try:
            panel = _Panel(port, restart_child)
        except Exception as exc:
            _log(f"panel unavailable ({type(exc).__name__}: {exc})")
            return
        _log(f"watching memory (Stop button below {SHOW_RAM_MB} MB RAM or {SHOW_COMMIT_MB} MB commit)")
        panel.root.mainloop()
    t = threading.Thread(target=run, daemon=True, name="memguard")
    t.start()
    return t
