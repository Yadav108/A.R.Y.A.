"""The Stop button for when memory runs out (arya/desktop/memguard.py) and its /api/stop endpoint."""
import asyncio
import io
import json
import sys

import pytest

from arya.desktop import memguard as M

OK = (2000, 3000)                      # (free RAM MB, free commit MB)
LOW_COMMIT = (900, 150)                # what makes the wake-word listener fail on this laptop
LOW_RAM = (120, 3000)


def run(gauge, readings):
    return [gauge.update(*r) for r in readings]


def test_panel_shows_after_two_critical_checks_and_hides_after_recovery():
    g = M.Gauge()
    assert run(g, [OK, LOW_COMMIT]) == [None, None]          # one spike: nothing
    assert run(g, [LOW_COMMIT]) == ["show"]
    assert run(g, [LOW_RAM, LOW_COMMIT]) == [None, None]     # shown once, not again
    assert run(g, [OK] * 4) == [None] * 4
    assert run(g, [OK]) == ["hide"]                          # recovered for 10 s


def test_low_ram_alone_also_counts():
    assert run(M.Gauge(), [LOW_RAM, LOW_RAM]) == [None, "show"]


def test_borderline_memory_keeps_the_panel():
    g = M.Gauge()
    run(g, [LOW_COMMIT, LOW_COMMIT])
    between = (M.SHOW_RAM_MB + 50, M.SHOW_COMMIT_MB + 100)    # above the threshold, below "clearly recovered"
    assert run(g, [between] * 10) == [None] * 10 and g.shown


def test_hide_keeps_it_hidden_until_memory_recovers():
    g = M.Gauge()
    run(g, [LOW_COMMIT, LOW_COMMIT])
    g.dismiss()
    assert run(g, [LOW_COMMIT] * 5) == [None] * 5            # still low: stays hidden
    assert run(g, [OK] * 5) == [None] * 5                    # recovered: dismissal resets
    assert run(g, [LOW_COMMIT, LOW_COMMIT]) == [None, "show"]


class FakeHTTP:
    def __init__(self, ps=None, fail=()):
        self.calls, self.ps, self.fail = [], ps or [], set(fail)

    def __call__(self, req, timeout=None):
        url = req.full_url
        body = json.loads(req.data) if req.data else None
        self.calls.append((url, body, dict(req.header_items())))
        if any(f in url for f in self.fail):
            raise OSError("starved")
        payload = {"models": [{"name": n} for n in self.ps]} if url.endswith("/api/ps") else {"ok": True}
        return _Resp(json.dumps(payload).encode())


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_emergency_stop_silences_arya_and_unloads_the_model(monkeypatch):
    http = FakeHTTP(ps=["qwen2.5:3b"])
    monkeypatch.setattr(M.urllib.request, "urlopen", http)
    readings = iter([LOW_COMMIT, (2500, 2700)])
    text = M.emergency_stop(8000, measure=lambda: next(readings), settle_s=0)
    urls = [(u.split("//")[1], b) for u, b, _ in http.calls]
    assert urls == [("127.0.0.1:8000/api/stop", {}), ("127.0.0.1:11434/api/ps", None),
                    ("127.0.0.1:11434/api/generate", {"model": "qwen2.5:3b", "keep_alive": 0})]
    from arya.server import security
    assert http.calls[0][2].get("X-arya-token") == security.TOKEN
    assert text == "Stopped ARYA. Unloaded qwen2.5:3b, freed 2.5 GB."


def test_emergency_stop_still_frees_memory_when_arya_is_too_starved_to_answer(monkeypatch):
    http = FakeHTTP(ps=["qwen2.5:3b"], fail=[":8000/"])
    monkeypatch.setattr(M.urllib.request, "urlopen", http)
    readings = iter([LOW_COMMIT, LOW_COMMIT])
    text = M.emergency_stop(8000, measure=lambda: next(readings), settle_s=0)
    assert text.startswith("ARYA didn't answer (too short of memory). Unloaded qwen2.5:3b")
    assert text.endswith("Still short of memory: close an app, or restart ARYA.")


def test_nothing_loaded(monkeypatch):
    monkeypatch.setattr(M.urllib.request, "urlopen", FakeHTTP(ps=[]))
    readings = iter([OK, OK])
    assert M.emergency_stop(8000, measure=lambda: next(readings), settle_s=0) == \
        "Stopped ARYA. No language model was loaded."


def test_restart_kills_the_running_child_only():
    class Child:
        def __init__(self, code=None):
            self.code, self.killed = code, False

        def poll(self):
            return self.code

        def kill(self):
            self.killed = True
    M.set_child(None)
    assert M.restart_child() is False
    done = Child(code=0)
    M.set_child(done)
    assert M.restart_child() is False and not done.killed
    live = Child()
    M.set_child(live)
    assert M.restart_child() is True and live.killed


def test_watchdog_reports_each_new_child():
    from arya.desktop import supervisor as S
    seen = []

    class Child:
        pid = 1

        def poll(self):
            return 0
    assert S.supervise([], spawn=lambda cmd, cwd=None: Child(), check=lambda p: True, sleep=lambda s: None,
                       clock=lambda: 0.0, port=8000, on_start=seen.append) == 0
    assert len(seen) == 1


@pytest.mark.skipif(sys.platform != "win32", reason="Windows memory API")
def test_memory_reads_real_numbers():
    ram, commit = M.memory()
    assert ram > 0 and commit > 0


def test_stop_endpoint_cancels_and_needs_the_token(monkeypatch):
    ws = pytest.importorskip("arya.server.websocket")
    from fastapi.testclient import TestClient
    from arya.server import security
    events = []
    monkeypatch.setattr(ws.speaker, "stop", lambda: events.append("speaker.stop"))

    async def interrupt():
        events.append("interrupt")
    monkeypatch.setattr(ws, "interrupt", interrupt)
    client = TestClient(ws.app, base_url="http://127.0.0.1")
    assert client.post("/api/stop").status_code == 401
    assert events == []
    r = client.post("/api/stop", headers={"x-arya-token": security.TOKEN})
    assert r.status_code == 200 and r.json() == {"ok": True}
    assert events == ["speaker.stop", "interrupt"]


def test_no_alarm_while_arya_starts():
    g = M.Gauge()
    assert [g.update(*LOW_COMMIT, starting=True) for _ in range(5)] == [None] * 5
    assert run(g, [LOW_COMMIT, LOW_COMMIT]) == [None, "show"]  # after the grace: two checks again


def test_startup_grace_follows_the_child(monkeypatch):
    monkeypatch.setattr(M.time, "monotonic", lambda: 1000.0)
    M.set_child(object())
    assert M.starting(1000.0 + M.STARTUP_GRACE_S - 1) and not M.starting(1000.0 + M.STARTUP_GRACE_S + 1)


def test_normal_running_memory_never_alarms_and_clears_the_panel():
    normal = (576, 796)                                         # measured with ARYA running, 2026-12-12
    g = M.Gauge()
    assert run(g, [normal] * 10) == [None] * 10
    run(g, [LOW_COMMIT, LOW_COMMIT])
    assert run(g, [normal] * 5)[-1] == "hide"
