"""P1 — a workspace that declares its python dependencies gets them.

`ensure_project_env(sandbox, handle)` runs beside `provision_tools`, after the
snapshot restore and before the agent's first command: if the workspace holds a
`pyproject.toml`, the sandbox's environment is made to match its `uv.lock`.

The design and its rejected alternatives are in
`docs/plan-profile-python-env.md`.
"""

from __future__ import annotations

import asyncio

import pytest

from workspace_app.agent.context import AgentToolContext
from workspace_app.agent.python_env import (
    _SYNC,
    _SYNC_RETRY,
    ProjectEnvError,
    ensure_project_env,
)
from workspace_app.sandbox.protocol import ExecResult, SandboxHandle, SandboxSpec


class _Recording:
    """Minimal Sandbox stand-in: records exec argv, answers `exists` from a
    set of paths, returns canned results."""

    def __init__(
        self,
        *,
        present: set[str] | None = None,
        results: dict[tuple[str, ...], ExecResult] | None = None,
    ) -> None:
        self.calls: list[list[str]] = []
        self.budgets: list[float | None] = []
        self.envs: list[dict[str, str]] = []
        self.sinks: list[object] = []
        self._present = present or set()
        self._results = results or {}

    async def create(
        self, spec: SandboxSpec, sandbox_id: str | None = None
    ) -> SandboxHandle:  # pragma: no cover
        return SandboxHandle(id="s1")

    async def exists(self, handle: SandboxHandle, path: str) -> bool:
        return path in self._present

    async def exec(self, handle, cmd, on_output=None, env=None, exec_timeout=None) -> ExecResult:
        self.calls.append(cmd)
        self.budgets.append(exec_timeout)
        self.envs.append(dict(env) if env else {})
        self.sinks.append(on_output)
        key = tuple(cmd)
        # The retry without the cache (P9) answers like the first sync unless a
        # test says otherwise: a failure the cache did not cause — no wheel, no
        # uv, no lock — fails the same way twice. Only the cache case differs.
        if key == tuple(_SYNC_RETRY) and key not in self._results:
            key = tuple(_SYNC)
        return self._results.get(key, ExecResult(exit_code=0, stdout=b"ok"))

    async def kill(self, handle) -> None:  # pragma: no cover
        return None


async def test_a_workspace_that_declares_dependencies_gets_them_synced() -> None:
    """The tracer: a `pyproject.toml` in the workspace means the sandbox is
    brought in line with the lock before the agent runs anything."""
    sb = _Recording(present={"pyproject.toml"})

    await ensure_project_env(sb, SandboxHandle(id="s1"))  # ty: ignore[invalid-argument-type]

    assert any(c == _SYNC for c in sb.calls), "a declared project must be synced"


async def test_a_workspace_that_declares_nothing_is_left_completely_alone() -> None:
    """Every profile that predates this ships no `pyproject.toml`, and their
    sandboxes must behave exactly as before — not "sync a project that isn't
    there and shrug at the error", but touch nothing at all."""
    sb = _Recording(present=set())

    await ensure_project_env(sb, SandboxHandle(id="s1"))  # ty: ignore[invalid-argument-type]

    assert sb.calls == [], "an undeclared workspace must not be touched"


async def test_the_lock_decides_not_the_manifest() -> None:
    """`--frozen`: install exactly what the lock says, never re-resolve.

    Without it one lock file can produce different versions on two cold
    starts — which is the whole thing a lock is for. The cost is that a hand
    edit to `pyproject.toml` does not take effect, and THAT has to be said out
    loud rather than left silent; that is a separate behaviour below.
    """
    sb = _Recording(present={"pyproject.toml"})

    await ensure_project_env(sb, SandboxHandle(id="s1"))  # ty: ignore[invalid-argument-type]

    (sync,) = [c for c in sb.calls if c == _SYNC]
    assert "--frozen" in sync


async def test_an_environment_that_cannot_be_prepared_stops_the_turn() -> None:
    """No degrading. These failures — a package index down, a wheel with no
    build for this platform — are almost always fixable only by whoever runs
    the deployment, and falling back to the image's own interpreter would hand
    the user an environment that looks plausible and is wrong: pandas still
    there, the profile's own dependency missing.

    So it raises, and it carries what an operator needs: uv's own words.
    """
    sb = _Recording(
        present={"pyproject.toml"},
        results={
            tuple(_SYNC): ExecResult(
                exit_code=2,
                stderr=b"error: Distribution `pandas==2.2.3` has no wheel for this platform",
            )
        },
    )

    with pytest.raises(ProjectEnvError) as caught:
        await ensure_project_env(sb, SandboxHandle(id="s1"))  # ty: ignore[invalid-argument-type]

    assert "no wheel for this platform" in str(caught.value), "uv's own words must survive"


_RETRY = tuple(_SYNC_RETRY)


def _syncs(sb: _Recording) -> list[tuple[str, ...]]:
    """Every `uv sync` the sandbox was asked to run, first try or retry."""
    return [tuple(c) for c in sb.calls if "sync" in c]


async def test_a_sync_the_cache_broke_is_retried_without_it(caplog) -> None:
    """The cache outlives the sandbox, so anything wrong with it — an owner the
    new uid cannot use, a half-written entry — failed every exec of the item,
    with nothing short of an administrator deleting it (2026-12-02). A cache is
    only there to be fast: a broken one costs one slow sync, not the item
    (docs/plan-host-persist-stamp.md P9). Measured (V5): an unreadable cache
    fails `uv sync --frozen --inexact` with exit 2; not reading it then succeeds.
    """
    sb = _Recording(
        present={"pyproject.toml"},
        results={
            tuple(_SYNC): ExecResult(
                exit_code=2,
                stderr=b"error: failed to open file `/c/sdists-v9/.git`: Permission denied",
            ),
            _RETRY: ExecResult(exit_code=0),
        },
    )

    with caplog.at_level("WARNING"):
        await ensure_project_env(sb, SandboxHandle(id="s1"))  # ty: ignore[invalid-argument-type]

    assert _syncs(sb) == [tuple(_SYNC), _RETRY]
    (line,) = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    assert "Permission denied" in line, "the operator must still learn the cache is broken"


async def test_a_sync_that_works_is_run_once(caplog) -> None:
    """The retry is the failure path's alone: a working sync is not run twice,
    and says nothing."""
    sb = _Recording(present={"pyproject.toml"})

    with caplog.at_level("WARNING"):
        await ensure_project_env(sb, SandboxHandle(id="s1"))  # ty: ignore[invalid-argument-type]

    assert _syncs(sb) == [tuple(_SYNC)]
    assert [r for r in caplog.records if r.levelname == "WARNING"] == []


async def test_when_both_attempts_fail_both_reasons_are_reported() -> None:
    """Either can be the one that matters: where the package index cannot be
    reached, the retry (which must re-download) fails on a fetch, and that
    alone would hide the first run's real reason — a build error, say
    (review round 1)."""
    sb = _Recording(
        present={"pyproject.toml"},
        results={
            tuple(_SYNC): ExecResult(exit_code=2, stderr=b"error: sdist build failed"),
            _RETRY: ExecResult(exit_code=2, stderr=b"error: index unreachable"),
        },
    )

    with pytest.raises(ProjectEnvError) as caught:
        await ensure_project_env(sb, SandboxHandle(id="s1"))  # ty: ignore[invalid-argument-type]

    assert "sdist build failed" in str(caught.value)
    assert "index unreachable" in str(caught.value)


@pytest.mark.parametrize(
    ("code", "why"),
    [(124, "the sync ran out of its own budget"), (127, "there is no uv to run")],
)
async def test_a_failure_no_cache_can_cause_is_not_retried(code: int, why: str) -> None:
    """A retry without the cache cannot fix these, and one of them costs: a sync
    that timed out at `_SYNC_BUDGET` retried would hold the turn — and the
    item's env lock — for twice that (review round 1)."""
    sb = _Recording(
        present={"pyproject.toml"},
        results={tuple(_SYNC): ExecResult(exit_code=code, stderr=why.encode())},
    )

    with pytest.raises(ProjectEnvError):
        await ensure_project_env(sb, SandboxHandle(id="s1"))  # ty: ignore[invalid-argument-type]

    assert _syncs(sb) == [tuple(_SYNC)], why


async def test_preparing_the_environment_is_visible_while_it_happens() -> None:
    """This runs inside the agent's first `exec`, before its command. Without
    the output going anywhere the user watches a tool card sit still for as
    long as the install takes, with nothing saying why."""
    seen: list[bytes] = []
    sb = _Recording(present={"pyproject.toml"})

    await ensure_project_env(
        sb,  # ty: ignore[invalid-argument-type]
        SandboxHandle(id="s1"),
        on_output=seen.append,
    )

    (sink,) = [k for c, k in zip(sb.calls, sb.sinks, strict=True) if c == _SYNC]
    assert sink is not None, "the sync's progress must have somewhere to go"


async def test_a_lock_that_no_longer_matches_the_manifest_is_said_out_loud() -> None:
    """`--frozen` means an edit to `pyproject.toml` does not take effect. That
    is the right trade (see the module docstring) but it is SILENT, and silent
    is the failure mode this whole feature is otherwise built to avoid.

    So the staleness is checked and reported — reported, not refused: failing
    here would land on the cold-start path, where the person watching can do
    nothing about it.
    """
    said: list[bytes] = []
    sb = _Recording(
        present={"pyproject.toml"},
        results={("uv", "lock", "--check"): ExecResult(exit_code=1, stderr=b"stale")},
    )

    await ensure_project_env(
        sb,  # ty: ignore[invalid-argument-type]
        SandboxHandle(id="s1"),
        on_output=said.append,
    )

    told = b"".join(said).decode()
    assert "uv add" in told, "the person needs the route, not just the diagnosis"
    assert _SYNC in sb.calls, "and the sync still happens"


async def test_a_missing_uv_is_not_reported_as_a_stale_lock() -> None:
    """The staleness check cannot tell "uv says the lock moved on" from "uv did
    not run at all" — a missing binary exits 127 like any other failure.

    Reading every non-zero as staleness told the person the one thing that was
    NOT true: that their `pyproject.toml` had changed. A false diagnosis ahead
    of the real error is worse than no diagnosis, and it is the exact failure
    this feature exists to avoid.

    So the notice comes only after a sync that WORKED, by which point uv
    demonstrably exists.
    """
    said: list[bytes] = []
    sb = _Recording(
        present={"pyproject.toml"},
        results={
            ("uv", "lock", "--check"): ExecResult(exit_code=127, stderr=b"uv: not found"),
            tuple(_SYNC): ExecResult(exit_code=127, stderr=b"uv: not found"),
        },
    )

    with pytest.raises(ProjectEnvError) as caught:
        await ensure_project_env(
            sb,  # ty: ignore[invalid-argument-type]
            SandboxHandle(id="s1"),
            on_output=said.append,
        )

    assert "not found" in str(caught.value), "the real reason must reach the operator"
    assert b"uv.lock" not in b"".join(said), "and must not be preceded by a false one"


async def test_a_failed_sync_takes_its_half_built_venv_with_it() -> None:
    """`uv sync` creates the environment BEFORE it fails — measured with uv
    0.7.5 on a project whose lock is missing. Left behind, that directory is
    exactly what the `python` shim probes, so the sandbox would adopt an
    interpreter with none of the packages anyone asked for AND lose the
    carrier's stack and its `pip` shims with it.

    The invariant: `python` points at the project env only if we actually
    prepared one. So a failure removes what it made.
    """
    sb = _Recording(
        present={"pyproject.toml"},
        results={
            tuple(_SYNC): ExecResult(
                exit_code=2, stderr=b"error: Unable to find lockfile at `uv.lock`"
            )
        },
    )

    with pytest.raises(ProjectEnvError):
        await ensure_project_env(sb, SandboxHandle(id="s1"))  # ty: ignore[invalid-argument-type]

    removals = [c for c in sb.calls if any("UV_PROJECT_ENVIRONMENT" in part for part in c)]
    assert removals, "a failed sync must not leave a venv for the shim to adopt"


async def test_a_failure_is_not_forgotten_by_the_next_call() -> None:
    """`ensure_sandbox` used to prepare the env only when it created the
    handle. The pre-warm in `turns.py` calls it inside
    `contextlib.suppress(Exception)`, so the raise was swallowed, the handle
    stayed set, and the agent's own exec — the one whose error the USER would
    have seen — never tried again. The turn then ran against an environment
    nobody had prepared, and neither the person nor the operator was told.

    So preparation is remembered by whether it SUCCEEDED, not by whether a
    handle exists: a failure is raised again for the next caller.
    """
    ctx = AgentToolContext(
        sandbox=_Recording(  # ty: ignore[invalid-argument-type]
            present={"pyproject.toml"},
            results={
                tuple(_SYNC): ExecResult(exit_code=2, stderr=b"boom"),
            },
        ),
    )

    with pytest.raises(ProjectEnvError):
        await ctx.ensure_sandbox()
    with pytest.raises(ProjectEnvError):
        await ctx.ensure_sandbox()  # the swallowed first one must not count as done


async def test_the_operators_reason_comes_from_the_stream_uv_actually_uses() -> None:
    """uv writes its errors — and its progress — to **stderr**, and nothing at
    all to stdout. Reading `stdout` gave the operator a header with an empty
    body: "`uv sync` failed (exit 2):" and not one word about why, for the one
    failure class this feature deliberately refuses to degrade around.

    Nine tests in this file missed it because their doubles put uv's words on
    stdout, so the stand-in agreed with the code under test. They now put them
    where the real thing does. This one pins the choice on its own, and covers
    the case a different backend could produce: something on both streams.
    """
    sb = _Recording(
        present={"pyproject.toml"},
        results={
            tuple(_SYNC): ExecResult(
                exit_code=2,
                stderr=b"error: no wheel for this platform",
                stdout=b"trailing note",
            )
        },
    )

    with pytest.raises(ProjectEnvError) as caught:
        await ensure_project_env(sb, SandboxHandle(id="s1"))  # ty: ignore[invalid-argument-type]

    said = str(caught.value)
    assert "no wheel for this platform" in said, "stderr is where uv puts the reason"
    assert "trailing note" in said, "and nothing a backend did say may be dropped"


async def test_a_resync_does_not_delete_what_the_person_installed() -> None:
    """`uv sync` makes the environment match the lock EXACTLY, which means it
    uninstalls anything the person added themselves — measured:

        uv pip install idna   ->  idna OK
        uv sync --frozen      ->  Uninstalled 1 package  - idna==3.19

    Preparation is keyed to the `AgentToolContext`, which is built once per
    TURN, so without `--inexact` a hand-installed package vanishes one turn
    later and nothing says why. The settled policy is that people may install
    what they like — `uv add` is the route we recommend, not a rule we enforce
    by deleting the alternative behind their back.
    """
    sb = _Recording(present={"pyproject.toml"})

    await ensure_project_env(sb, SandboxHandle(id="s1"))  # ty: ignore[invalid-argument-type]

    (sync,) = [c for c in sb.calls if c == _SYNC]
    assert "--inexact" in sync, "the lock says what must be THERE, not what must be gone"


async def test_the_sync_does_not_see_the_python_shim() -> None:
    """`uv sync` picks its base interpreter off PATH, and the backend puts the
    `python` shim FIRST there so the agent's `python` beats the host's own venv
    (#350). So uv built the project environment ON the shim and recorded it as
    the base — measured on CI, uv 0.12.9:

        venv/bin/python -> <root>/.jailbin/python3
        pyvenv.cfg:       home = <root>/.jailbin

    The shim then points into that venv, so `python` execs itself: no output,
    no exit, killed at the exec timeout. `_usable_project_python` refuses such a
    venv, which stops the hang — but a refused venv is a profile with none of
    its packages, so the environment must not be built that way at all.

    Stripping is pure POSIX parameter expansion against the name the backend
    exports, so there is no tool to be missing and no path for this side to know.
    """
    sb = _Recording(present={"pyproject.toml"})

    await ensure_project_env(sb, SandboxHandle(id="s1"))  # ty: ignore[invalid-argument-type]

    (sync,) = [c for c in sb.calls if c == _SYNC]
    assert sync[0] == "sh", "the strip needs a shell"
    assert "SANDBOX_JAILBIN" in sync[2], "and it strips the dir the backend names"
    assert sync[-4:] == ["uv", "sync", "--frozen", "--inexact"], (
        "what actually runs must stay readable, not be pasted into a shell string"
    )


async def test_the_sync_gets_a_budget_of_its_own_not_the_default_one() -> None:
    """A cold start of a heavy profile downloads the whole stack, and `exec`
    has no per-call timeout — so the sync inherited the backend's 60s TOTAL
    cap and a slow link killed it as exit 124 before it could finish.

    That is a failure where a wait belongs. The sync therefore names its own,
    far larger budget; the idle cap still applies, so a download that actually
    STOPS is still killed promptly rather than waiting the whole budget out.
    """
    sb = _Recording(present={"pyproject.toml"})

    await ensure_project_env(sb, SandboxHandle(id="s1"))  # ty: ignore[invalid-argument-type]

    budget = next(b for c, b in zip(sb.calls, sb.budgets, strict=True) if c == _SYNC)
    assert budget is not None and budget > 60, "the default cap is what kills a cold start"


async def test_the_prewarm_wakes_the_sandbox_without_preparing_the_env() -> None:
    """Two named deliverables died here, and the same line killed both.

    `turns.py` pre-warms `ensure_sandbox()` BEFORE `_run_once` attaches
    `ctx.on_exec_output`, so at that moment the sink is None — and because a
    successful preparation sets `_project_env_ready`, it never runs again that
    turn. The consequences:

    * the `ToolLog` progress the design promised ("準備過程串進當下那張工具卡")
      goes nowhere, so a cold start is an invisible stall;
    * `uv lock --check` is guarded by `if on_output is None: return`, so it is
      NEVER RUN — and that advisory is the entire thing `--frozen` was accepted
      in exchange for ("不擋他,但不騙他").

    The pre-warm still wakes the sandbox: that is what it is for, and it is
    worth doing early. Preparing the environment is not, because there is
    nobody to tell. It moves to the agent's first exec, where a tool card is on
    screen and a failure lands on the call whose error the user would see.
    """
    sb = _Recording(present={"pyproject.toml"})
    ctx = AgentToolContext(sandbox=sb)  # ty: ignore[invalid-argument-type]

    await ctx.ensure_sandbox(prepare_env=False)
    assert sb.calls == [], "the pre-warm has nowhere to report; it must not sync"

    seen: list[bytes] = []
    ctx.on_exec_output = seen.append
    await ctx.ensure_sandbox()

    assert _SYNC in sb.calls, "the first exec prepares it, with somewhere to report"
    assert ["uv", "lock", "--check"] in sb.calls, (
        "and the staleness advisory finally runs — it is what `--frozen` was traded for"
    )


class _Slow(_Recording):
    """A double whose slow operations actually YIELD.

    Without this the test above it is vacuous: `asyncio.gather` over two
    coroutines that never suspend runs them one after the other, so the second
    caller arrives to find the work already done and any assertion about
    overlap passes with no guard in place at all. A real `create` restores a
    snapshot and a real `uv sync` downloads a dependency stack; both suspend
    many times, and the window is the whole of that.
    """

    def __init__(self, **kw: object) -> None:
        super().__init__(**kw)  # ty: ignore[invalid-argument-type]
        self.creates = 0

    async def create(self, spec: SandboxSpec, sandbox_id: str | None = None) -> SandboxHandle:
        self.creates += 1
        await asyncio.sleep(0)
        return SandboxHandle(id="s1")

    async def exec(self, handle, cmd, on_output=None, env=None, exec_timeout=None) -> ExecResult:
        self.calls.append(cmd)
        await asyncio.sleep(0)
        return ExecResult(exit_code=0, stdout=b"ok")


async def test_parallel_tool_calls_do_not_start_two_syncs_in_one_workspace() -> None:
    """One preparation per context, however many tool calls arrive at once.

    The turn's pre-warm used to prepare the environment, so by the time any
    tool ran the flag was already set and this could not happen. Moving the
    preparation onto the agent's first exec — right, for the reasons above —
    put it back inside the window, and the model may call several tools in ONE
    assistant message: the SDK runs each in its own task with no bound, and
    production serves a backend that does emit parallel calls.

    Two `uv sync --frozen --inexact` in one project directory is at best the
    whole cold-start install done twice; the flag is set only after the await
    returns, so nothing stopped it.
    """
    sb = _Slow(present={"pyproject.toml"})
    ctx = AgentToolContext(sandbox=sb, on_exec_output=lambda _b: None)  # ty: ignore[invalid-argument-type]

    await asyncio.gather(ctx.ensure_sandbox(), ctx.ensure_sandbox())

    assert sb.calls.count(_SYNC) == 1, (
        f"the second caller must wait for the first, not start its own: {sb.calls}"
    )


async def test_parallel_tool_calls_do_not_wake_two_sandboxes() -> None:
    """The same window, one step earlier — and this one predates this branch.

    `self.handle` is likewise assigned only after `create` returns, so two tool
    calls racing a cold sandbox each build one, and the loser's is orphaned
    with the tools it provisioned. The guard is the same guard, so it is worth
    saying that it covers both rather than leaving the older half to be
    rediscovered.
    """
    sb = _Slow()
    ctx = AgentToolContext(sandbox=sb)  # ty: ignore[invalid-argument-type]

    await asyncio.gather(ctx.ensure_sandbox(), ctx.ensure_sandbox())

    assert sb.creates == 1, (
        f"one sandbox per context, not one per concurrent tool call: {sb.creates}"
    )


# --- where the retry downloads (review round 3) ---
#
# The retry is a shell line, so these run it: a real `sh`, and a stand-in `uv`
# that records what it was given and writes into the cache it was pointed at.

_FAKE_UV = """#!/bin/sh
printf '%s\\n' "$@" > "$OUT/args"
while [ $# -gt 0 ]; do
  if [ "$1" = --cache-dir ]; then cache=$2; fi
  shift
done
ls -A "$cache" 2>/dev/null > "$OUT/cache-at-start"
mkdir -p "$cache" && echo wheel > "$cache/downloaded"
exit "${UV_EXIT:-0}"
"""


def _run_retry(tmp_path, *, home: bool = True, uv_exit: int = 0):
    import os
    import subprocess

    from workspace_app.agent.python_env import _SYNC_RETRY

    ws, out, bindir = tmp_path / "ws", tmp_path / "out", tmp_path / "bin"
    for d in (ws, out, bindir):
        d.mkdir(exist_ok=True)
    (bindir / "uv").write_text(_FAKE_UV)
    (bindir / "uv").chmod(0o755)
    env = {
        "PATH": f"{bindir}:{os.environ['PATH']}",
        "OUT": str(out),
        "TMPDIR": str(ws),  # what both isolated backends set: the workspace
        "UV_EXIT": str(uv_exit),
    }
    if home:
        (tmp_path / "home").mkdir(exist_ok=True)
        env["SANDBOX_HOME"] = str(tmp_path / "home")
    done = subprocess.run(list(_SYNC_RETRY), cwd=ws, env=env, capture_output=True, text=True)
    return done, (out / "args").read_text().split("\n")[:-1], ws, out


def test_the_retry_downloads_outside_the_workspace(tmp_path) -> None:
    """`--no-cache` put uv's temporary cache under `$TMPDIR`, which the isolated
    backends set to the WORKSPACE: a retry cut short left the whole download
    there as `.tmpXXXX` — in the file tree, in the quota and in the archive for
    good (measured with a real uv: 20 MB after a SIGTERM). A cache of its own
    beside the workspace instead, in the per-sandbox home."""
    done, args, ws, _out = _run_retry(tmp_path)

    assert done.returncode == 0, done.stderr
    assert args == ["sync", "--frozen", "--inexact", "--cache-dir", f"{tmp_path}/home/.uv-retry"]
    assert list(ws.iterdir()) == [], "nothing of the retry is in the workspace"


def test_the_retry_takes_its_cache_away_again(tmp_path) -> None:
    """It exists to be read once; left behind it is a second cache nobody bounds."""
    _run_retry(tmp_path)
    assert not (tmp_path / "home" / ".uv-retry").exists()


def test_the_retry_starts_from_an_empty_cache(tmp_path) -> None:
    """A retry that was itself cut short leaves its cache half-written — and the
    whole point of the retry is to read nothing that could be broken."""
    stale = tmp_path / "home" / ".uv-retry"
    stale.mkdir(parents=True)
    (stale / "half-written").write_text("x")

    _done, _args, _ws, out = _run_retry(tmp_path)

    assert (out / "cache-at-start").read_text() == ""


def test_the_retry_reports_uvs_own_exit_code(tmp_path) -> None:
    """The clean-up after it must not turn a failed sync into a success."""
    done, _args, _ws, _out = _run_retry(tmp_path, uv_exit=2)
    assert done.returncode == 2
    assert not (tmp_path / "home" / ".uv-retry").exists(), "and it still cleans up"


def test_a_retry_with_no_sandbox_home_still_stays_out_of_the_workspace(tmp_path) -> None:
    """A backend that names no home must not make the workspace the fallback."""
    done, args, ws, _out = _run_retry(tmp_path, home=False)

    assert done.returncode == 0, done.stderr
    cache = args[args.index("--cache-dir") + 1]
    assert cache and not cache.startswith(str(ws)), cache
    assert list(ws.iterdir()) == []
    import os

    assert not os.path.exists(cache), "a private dir, removed afterwards"


def _retry_with(tmp_path, env_extra: dict[str, str], *, fake_mktemp: str | None = None):
    """The retry line under a real `sh`, with a `uv` that records `$PATH`."""
    import os
    import subprocess

    from workspace_app.agent.python_env import _SYNC_RETRY

    ws, out, bindir = tmp_path / "ws", tmp_path / "out", tmp_path / "bin"
    for d in (ws, out, bindir):
        d.mkdir(exist_ok=True)
    (bindir / "uv").write_text('#!/bin/sh\nprintf %s "$PATH" > "$OUT/path"\n')
    (bindir / "uv").chmod(0o755)
    if fake_mktemp is not None:
        (bindir / "mktemp").write_text(fake_mktemp)
        (bindir / "mktemp").chmod(0o755)
    env = {"PATH": f"{bindir}:{os.environ['PATH']}", "OUT": str(out), "TMPDIR": str(ws)}
    env.update(env_extra)
    done = subprocess.run(list(_SYNC_RETRY), cwd=ws, env=env, capture_output=True, text=True)
    return done, out


def test_the_retry_does_not_see_the_python_shim_either(tmp_path) -> None:
    """The first sync strips the shim dir from PATH so uv builds the venv on the
    real interpreter, not on the shim that routes INTO that venv (#350). The
    retry is its own shell line, so it has to do the same itself."""
    import os

    jail = tmp_path / "jailbin"
    jail.mkdir()
    home = tmp_path / "home"
    home.mkdir()
    path = f"{jail}:{tmp_path / 'bin'}:{os.environ['PATH']}"

    done, out = _retry_with(
        tmp_path, {"SANDBOX_JAILBIN": str(jail), "SANDBOX_HOME": str(home), "PATH": path}
    )

    assert done.returncode == 0, done.stderr
    assert str(jail) not in (out / "path").read_text().split(":")


def test_a_retry_that_cannot_make_its_cache_dir_does_not_run_uv_on_nothing(tmp_path) -> None:
    """No home and no temp dir to be had: an empty `--cache-dir ""` would send
    uv somewhere of its own choosing — the workspace again, for all we know."""
    done, out = _retry_with(tmp_path, {}, fake_mktemp="#!/bin/sh\nexit 1\n")

    assert done.returncode == 1
    assert not (out / "path").exists(), "uv was not run"
