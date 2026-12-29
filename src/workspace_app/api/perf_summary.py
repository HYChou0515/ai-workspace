"""perf-summary — one log line per process per minute (docs/plan-api-cpu.md P3).

The yardstick a canary is compared by: which `perf_flags` this process runs
with, how many CPU seconds it spent in the window, how many requests it
answered, how many were 5xx, and the p50 / p95 of the routes it answered most.
`perf_trace` answers "where did one request's time go" and is too heavy to leave
on; this answers "is this group of pods doing better than that one" and is cheap
enough to be on by default.

    perf-summary: flags=tools_cache:on,probe_coalesce:off pid=7 window_s=60
        cpu_s=41.2 req=812 5xx=3 | GET /api/a/{slug}/items/{item_id}/tree n=120
        p50=310 p95=2900 | …

(one line in the log; wrapped here)

The line is written at the end of the first request after the window closes, so
an idle process writes nothing and no background task is needed.
`WORKSPACE_PERF_SUMMARY_S` sets the window (default 60); `0` turns it off.

Measuring must never be why a request fails: every step is guarded and a
failure is a warning."""

from __future__ import annotations

import logging
import math
import os
import resource
import time
from collections.abc import Callable
from typing import Any

from .. import perf_flags
from ..capacity.middleware import _is_probe, _is_stream, _work

logger = logging.getLogger(__name__)

ENV = "WORKSPACE_PERF_SUMMARY_S"
DEFAULT_INTERVAL_S = 60.0
#: How many routes the line names — the most answered ones.
TOP_ROUTES = 6
#: Named in every line that answered them, whatever else was busier: the two a
#: canary is compared by (docs/migrations.md #pr-1045). A page open hits a dozen
#: routes about equally, so a top-N list alone named them in under half the
#: windows (review).
ALWAYS_NAMED = (
    "GET /api/a/{slug}/items/{item_id}/tree",
    "GET /api/a/{slug}/items/{item_id}/tools",
)
#: Timings kept per route per window; a window this busy is summarised from
#: its first this-many requests.
_MAX_SAMPLES = 20_000


def install_handler() -> None:
    """Give these lines their own stdout handler, as `perf_trace` does: the app
    configures logging nowhere, so INFO falls to the stdlib's last-resort
    handler, which drops everything below WARNING — the first live run printed
    not one summary. `propagate` stays on, so a test's capture still sees them."""
    from ..observability.stdout_log import install_own_handler

    install_own_handler(logger, fmt="%(asctime)s %(message)s")
    # Every time, not only when the handler is new: the helper returns early
    # once one is there, and a level someone reset would silence the line
    # again. Turning it off is `WORKSPACE_PERF_SUMMARY_S=0`.
    logger.setLevel(logging.INFO)


def interval_from_env() -> float:
    """The window, in seconds; 0 means off (also for anything unreadable)."""
    raw = os.environ.get(ENV)
    if raw is None:
        return DEFAULT_INTERVAL_S
    try:
        value = float(raw)
    except ValueError:
        return 0.0
    return value if value > 0 else 0.0


def _cpu_seconds() -> float:
    usage = resource.getrusage(resource.RUSAGE_SELF)
    return usage.ru_utime + usage.ru_stime


def _pct(sorted_ms: list[float], q: float) -> int:
    """Nearest rank."""
    return round(sorted_ms[max(0, math.ceil(q * len(sorted_ms)) - 1)])


class PerfSummary:
    def __init__(
        self,
        *,
        interval_s: float,
        clock: Callable[[], float] = time.monotonic,
        cpu: Callable[[], float] | None = None,
        emit: Callable[[str], None] | None = None,
    ) -> None:
        self._interval = interval_s
        self._clock = clock
        self._cpu = cpu
        self._emit = emit or logger.info
        # The first window opens at the first request, not when the app is
        # built: built-time CPU (boot, seeding) is no request's (review).
        self._start = 0.0
        self._cpu_start = 0.0
        self._open = False
        self._requests = 0
        self._errors = 0
        self._ms: dict[str, list[float]] = {}
        self._count: dict[str, int] = {}

    def _read_cpu(self) -> float:
        """Never raises: it also runs while the app is being built, where a
        failure would stop the API from starting at all."""
        try:
            return (self._cpu or _cpu_seconds)()
        except Exception:  # measuring must never fail anything
            logger.warning("perf-summary: could not read this process's CPU time", exc_info=True)
            return 0.0

    def observe(self, work: str, status: int, seconds: float | None) -> None:
        """One finished request. ``seconds`` is None for a stream: it counts,
        but its duration is how long someone watched, not a latency."""
        if not self._open:
            self._start, self._cpu_start, self._open = self._clock(), self._read_cpu(), True
        self._requests += 1
        if status >= 500:
            self._errors += 1
        self._count[work] = self._count.get(work, 0) + 1
        if seconds is not None:
            samples = self._ms.setdefault(work, [])
            if len(samples) < _MAX_SAMPLES:
                samples.append(seconds * 1000)

    def maybe_emit(self) -> None:
        if not self._open:
            return
        now = self._clock()
        if now - self._start < self._interval:
            return
        if self._requests:
            cpu_now = self._read_cpu()
            self._emit(self._line(now - self._start, cpu_now - self._cpu_start))
        else:
            cpu_now = self._read_cpu()
        self._start, self._cpu_start = now, cpu_now
        self._requests = self._errors = 0
        self._ms, self._count = {}, {}

    def _line(self, window_s: float, cpu_s: float) -> str:
        parts = [
            f"perf-summary: flags={perf_flags.describe()} pid={os.getpid()} "
            f"window_s={window_s:.0f} cpu_s={cpu_s:.1f} req={self._requests} 5xx={self._errors}"
        ]
        named = [(w, self._count[w]) for w in ALWAYS_NAMED if w in self._count]
        rest = sorted(
            ((w, n) for w, n in self._count.items() if w not in ALWAYS_NAMED),
            key=lambda kv: (-kv[1], kv[0]),
        )[:TOP_ROUTES]
        for work, n in (*named, *rest):
            ms = sorted(self._ms.get(work, ()))
            if ms:
                parts.append(f"{work} n={n} p50={_pct(ms, 0.5)} p95={_pct(ms, 0.95)}")
            else:
                parts.append(f"{work} n={n}")
        return " | ".join(parts)


class PerfSummaryMiddleware:
    """Times each HTTP request into a `PerfSummary`. Outside the routes, so a
    request's time includes waiting for the event loop — which is the part a
    saturated process makes people wait for."""

    def __init__(self, app: Any, *, summary: PerfSummary) -> None:
        self.app = app
        self._summary = summary

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        # A kubelet's probe is not a person waiting: `/readyz` answers 503 on a
        # fresh pod until its backfill is done, which would read as the new
        # version failing (review).
        if scope["type"] != "http" or _is_probe(scope):
            await self.app(scope, receive, send)
            return
        started = time.monotonic()
        status = 0
        stream = False
        crashed = False

        async def watching_send(message: Any) -> None:
            nonlocal status, stream
            if message["type"] == "http.response.start":
                status = int(message.get("status", 0))
                stream = _is_stream(message)
            await send(message)

        try:
            await self.app(scope, receive, watching_send)
        except Exception:
            # The route raised: the 500 is sent further out, so no status
            # reached here — and it is the server error that matters most.
            crashed = True
            raise
        finally:
            try:
                seconds = None if stream else time.monotonic() - started
                # No status and no exception = the answer never started (a
                # disconnect, shutdown): a request, not a server error (review).
                answered = status or (500 if crashed else 0)
                self._summary.observe(_work(scope), answered, seconds)
                self._summary.maybe_emit()
            except Exception:  # measuring must never fail a request
                logger.warning("perf-summary: could not record a request", exc_info=True)
