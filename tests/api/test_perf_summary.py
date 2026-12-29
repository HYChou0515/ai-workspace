"""docs/plan-api-cpu.md P3: one `perf-summary` line per process per minute —
the yardstick a canary is compared by without `WORKSPACE_PERF_TRACE`.

Its figures come from the requests this process answered, and measuring must
never be why a request fails."""

from __future__ import annotations

import logging

import pytest

from workspace_app.api import create_app
from workspace_app.api.perf_summary import PerfSummary
from workspace_app.api.runner import ScriptedAgentRunner
from workspace_app.filestore.memory import MemoryFileStore
from workspace_app.resources import make_spec
from workspace_app.sandbox.mock import MockSandbox

from ._client import TestClient


def _app():
    return create_app(
        spec=make_spec(default_user="u"),
        sandbox=MockSandbox(),
        filestore=MemoryFileStore(),
        runner=ScriptedAgentRunner([]),
    )


def _lines(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.getMessage().startswith("perf-summary:")]


def test_the_running_app_reports_the_requests_it_answered(monkeypatch, caplog):
    monkeypatch.setenv("WORKSPACE_PERF_SUMMARY_S", "0.000001")
    monkeypatch.setenv("WORKSPACE_PERF_TOOLS_CACHE", "1")
    monkeypatch.delenv("WORKSPACE_PERF_PROBE_COALESCE", raising=False)  # whatever the shell has
    caplog.set_level(logging.INFO, logger="workspace_app.api.perf_summary")
    with TestClient(_app()) as client:
        for _ in range(3):
            assert client.get("/apps").status_code == 200
    lines = _lines(caplog)
    assert lines, "no summary line was written"
    last = lines[-1]
    assert "tools_cache:on" in last and "probe_coalesce:off" in last
    assert "5xx=0" in last
    assert "GET /api/apps" in last
    assert "cpu_s=" in last


def test_counts_and_percentiles_come_from_what_was_observed():
    out: list[str] = []
    now = [0.0]
    cpu = [10.0]
    s = PerfSummary(interval_s=60, clock=lambda: now[0], cpu=lambda: cpu[0], emit=out.append)
    for ms in range(1, 101):  # 1..100 ms
        s.observe("GET /api/a/{slug}/items/{item_id}/tree", 200, ms / 1000)
    s.observe("POST /api/x", 503, 0.5)
    s.observe("GET /api/s", 200, None)  # a stream: counted, not timed
    now[0] = 60.0
    cpu[0] = 13.5
    s.maybe_emit()
    assert len(out) == 1
    line = out[0]
    assert "req=102" in line and "5xx=1" in line and "cpu_s=3.5" in line
    assert "GET /api/a/{slug}/items/{item_id}/tree n=100 p50=50 p95=95" in line
    # The window starts over.
    now[0] = 61.0
    s.maybe_emit()
    assert len(out) == 1


def test_a_window_with_no_requests_writes_nothing():
    out: list[str] = []
    now = [0.0]
    s = PerfSummary(interval_s=60, clock=lambda: now[0], cpu=lambda: 0.0, emit=out.append)
    now[0] = 120.0
    s.maybe_emit()
    assert out == []


def test_a_measurement_that_fails_does_not_fail_the_request(monkeypatch, caplog):
    monkeypatch.setenv("WORKSPACE_PERF_SUMMARY_S", "0.000001")

    def broken() -> float:
        raise OSError("no rusage")

    monkeypatch.setattr("workspace_app.api.perf_summary._cpu_seconds", broken)
    with TestClient(_app()) as client:
        assert client.get("/apps").status_code == 200
        assert client.get("/apps").status_code == 200
    assert "perf-summary: could not" in caplog.text


@pytest.mark.parametrize("value", ["0", "off"])
def test_it_can_be_switched_off(monkeypatch, caplog, value):
    from workspace_app.api.perf_summary import PerfSummaryMiddleware

    monkeypatch.setenv("WORKSPACE_PERF_SUMMARY_S", value)
    app = _app()
    # Off means not installed at all — not merely a window too long to close.
    assert PerfSummaryMiddleware not in [m.cls for m in app.user_middleware]


def test_a_failure_while_recording_does_not_fail_the_request(monkeypatch, caplog):
    monkeypatch.setenv("WORKSPACE_PERF_SUMMARY_S", "60")

    def broken(self, work, status, seconds):  # noqa: ANN001
        raise RuntimeError("recording broke")

    monkeypatch.setattr(PerfSummary, "observe", broken)
    with TestClient(_app()) as client:
        assert client.get("/apps").status_code == 200
    assert "perf-summary: could not record a request" in caplog.text


async def test_a_stream_is_counted_but_not_timed():
    from workspace_app.api.perf_summary import PerfSummaryMiddleware

    s = PerfSummary(interval_s=60, cpu=lambda: 0.0, emit=lambda _l: None)

    async def sse(scope, receive, send):  # noqa: ANN001
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-type", b"text/event-stream; charset=utf-8")],
            }
        )
        await send({"type": "http.response.body", "body": b"data: x\n\n"})

    async def _noop(_m):  # noqa: ANN001
        return None

    mw = PerfSummaryMiddleware(sse, summary=s)
    await mw({"type": "http", "method": "GET", "path": "/api/s", "headers": []}, None, _noop)
    assert s._requests == 1
    assert sum(len(v) for v in s._ms.values()) == 0


def test_the_line_is_written_even_though_nothing_configures_logging(monkeypatch):
    """The app configures Python logging nowhere, so an INFO line falls to the
    stdlib's last-resort handler, which drops everything below WARNING — the
    first live run printed not one summary. Its own stdout handler (the
    `perf_trace` route) is what makes it reach the log."""
    from workspace_app.api import perf_summary
    from workspace_app.observability.stdout_log import OWN_HANDLER

    monkeypatch.setenv("WORKSPACE_PERF_SUMMARY_S", "60")
    _app()
    log = logging.getLogger(perf_summary.__name__)
    assert any(getattr(h, OWN_HANDLER, False) for h in log.handlers)
    assert log.getEffectiveLevel() <= logging.INFO


async def test_an_answer_never_started_is_not_counted_as_a_server_error():
    """Review: a request cut off before any response (a disconnect, shutdown)
    has no status — it happened, but no server error was answered."""
    from workspace_app.api.perf_summary import PerfSummaryMiddleware

    out: list[str] = []
    now = [0.0]
    s = PerfSummary(interval_s=60, clock=lambda: now[0], cpu=lambda: 0.0, emit=out.append)

    async def says_nothing(scope, receive, send):  # noqa: ANN001
        return None

    async def _noop(_m):  # noqa: ANN001
        return None

    mw = PerfSummaryMiddleware(says_nothing, summary=s)
    await mw({"type": "http", "method": "GET", "path": "/api/x", "headers": []}, None, _noop)
    now[0] = 60.0
    s.maybe_emit()
    assert "req=1" in out[0] and "5xx=0" in out[0]


def test_kubernetes_probes_are_not_counted(monkeypatch, caplog):
    """Review: a pod's readiness probe answers 503 until its backfill is done —
    counted, it would read as the new version failing on every fresh pod."""
    monkeypatch.setenv("WORKSPACE_PERF_SUMMARY_S", "0.000001")
    caplog.set_level(logging.INFO, logger="workspace_app.api.perf_summary")
    with TestClient(_app()) as client:
        for _ in range(3):
            client.get("/readyz", headers={"user-agent": "kube-probe/1.30"})
        client.get("/apps")
        client.get("/apps")
    assert _lines(caplog), "no summary line was written"
    assert all("readyz" not in line for line in _lines(caplog))


async def test_a_request_that_crashed_is_a_server_error():
    """Review round 1 went too far: a route that raises reaches this middleware
    with no status too (the 500 is sent further out), and it is the 5xx that
    matters most."""
    from workspace_app.api.perf_summary import PerfSummaryMiddleware

    out: list[str] = []
    now = [0.0]
    s = PerfSummary(interval_s=60, clock=lambda: now[0], cpu=lambda: 0.0, emit=out.append)

    async def crashes(scope, receive, send):  # noqa: ANN001
        raise RuntimeError("boom")

    async def _noop(_m):  # noqa: ANN001
        return None

    mw = PerfSummaryMiddleware(crashes, summary=s)
    with pytest.raises(RuntimeError):
        await mw({"type": "http", "method": "GET", "path": "/api/x", "headers": []}, None, _noop)
    now[0] = 60.0
    s.maybe_emit()
    assert "5xx=1" in out[0]


def test_the_file_tree_and_tools_are_always_named_when_answered():
    """Review: a page open hits a dozen routes about equally, so a top-six list
    named /tree or /tools in under half the windows — the two the runbook says
    to compare."""
    from workspace_app.api import perf_summary

    out: list[str] = []
    now = [0.0]
    s = PerfSummary(interval_s=60, clock=lambda: now[0], cpu=lambda: 0.0, emit=out.append)
    for i in range(10):
        for _ in range(5):
            s.observe(f"GET /api/a/{{slug}}/items/{{item_id}}/r{i}", 200, 0.1)
    for route in perf_summary.ALWAYS_NAMED:
        s.observe(route, 200, 0.1)
    now[0] = 60.0
    s.maybe_emit()
    for route in perf_summary.ALWAYS_NAMED:
        assert f"{route} n=1 " in out[0]


def test_the_first_window_does_not_count_the_cpu_spent_starting_up():
    """Review: the window began when the app was built, so every pod's first
    line carried its boot CPU (and here, the seeding)."""
    out: list[str] = []
    now = [0.0]
    cpu = [0.0]
    s = PerfSummary(interval_s=60, clock=lambda: now[0], cpu=lambda: cpu[0], emit=out.append)
    cpu[0] = 30.0  # booting
    now[0] = 100.0
    s.observe("GET /api/x", 200, 0.1)  # the first request
    cpu[0] = 31.0
    now[0] = 160.0
    s.maybe_emit()
    assert "cpu_s=1.0" in out[0] and "window_s=60" in out[0]


def test_the_always_named_routes_are_routes_the_app_really_has():
    """Pinned against the app, not against the constant: a typo, or an empty
    list, would otherwise name nothing and pass (review round 2)."""
    from fastapi.routing import APIRoute

    from workspace_app.api import perf_summary

    templates = {
        f"{method} {r.path}"
        for r in _app().routes
        if isinstance(r, APIRoute)
        for method in r.methods
    }
    assert "GET /api/a/{slug}/items/{item_id}/tree" in perf_summary.ALWAYS_NAMED
    assert "GET /api/a/{slug}/items/{item_id}/tools" in perf_summary.ALWAYS_NAMED
    assert set(perf_summary.ALWAYS_NAMED) <= templates
