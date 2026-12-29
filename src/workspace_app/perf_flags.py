"""The switches of docs/plan-api-cpu.md: work the API can skip without the
answer changing. Each is OFF unless its environment variable is ``1``, so a new
image behaves exactly like the old one until an operator turns one on — on a
few pods first (a canary), which is why they are environment variables and not
config keys: a canary differs from the rest by an `env:` line, and taking it
away and restarting is the whole rollback.

Read on every call, not once at import: a test sets one with `monkeypatch`, and
the cost is one dict lookup."""

from __future__ import annotations

import os

#: Build the built-in tools' descriptions once and reuse them (P1).
TOOLS_CACHE = "WORKSPACE_PERF_TOOLS_CACHE"
#: Operations on one item that ask "is its sandbox alive?" at the same moment
#: share the one question in flight (P2).
PROBE_COALESCE = "WORKSPACE_PERF_PROBE_COALESCE"

ALL = (TOOLS_CACHE, PROBE_COALESCE)


def on(name: str) -> bool:
    return os.environ.get(name, "0") == "1"


def describe() -> str:
    """Which switches this process runs with, for the per-minute summary (P3):
    the line that lets a canary be told apart from the rest in the logs."""
    return ",".join(
        f"{n.removeprefix('WORKSPACE_PERF_').lower()}:{'on' if on(n) else 'off'}" for n in ALL
    )
