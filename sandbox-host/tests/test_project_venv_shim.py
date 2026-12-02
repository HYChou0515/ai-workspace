"""`python` must be the WORKSPACE's interpreter when it declares one (#775).

Host-side copy — the one production runs. See `tests/sandbox/` app-side for
the twin. Duplicated rather than shared because the host deliberately shares no
modules with workspace_app, and a fix that lands in only one of the two copies
is exactly the failure this shim exists to prevent.

Without this tier, `uv sync` builds a venv nobody uses: `python` still resolves
to the carrier, the workspace's own dependency is missing from it, and the
symptom is a `ModuleNotFoundError` that names the package but not the reason.
That is #581 ("installed into A, running in B") arriving through a new door.

These tests RUN the shim rather than inspecting its shape. The first version
asserted `is_symlink()` and `resolve()`, which is how the shim shipped pointing
at a venv that CPython then resolved straight past: the link was exactly what
the assertions described, and `python` still could not import the package. What
a caller gets when they run it is the only thing that was ever in question.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from sandbox_host.local_process import LocalProcessSandbox
from sandbox_host.protocol import SandboxHandle, SandboxSpec
from sandbox_host.tool_cache import BUILTIN_DIR

_FROM_VENV = "ROUTED-TO-PROJECT-VENV"
_FROM_CARRIER = "ROUTED-TO-PYTHON-STACK"


async def _sandbox(tmp_path: Path, tools: Path | None) -> tuple[LocalProcessSandbox, SandboxHandle]:
    sb = LocalProcessSandbox(root_dir=tmp_path / "sb", isolate=False, tools_dir=tools)
    return sb, await sb.create(SandboxSpec())


def _plant_venv(root: Path) -> Path:
    """A project venv where `uv sync` puts it: beside the workspace, in the
    infra area, so it is never walked, synced, or charged to the quota."""
    python = root / ".venv" / "bin" / "python"
    python.parent.mkdir(parents=True)
    python.write_text(f"#!/bin/sh\necho {_FROM_VENV}\n")
    python.chmod(0o755)
    return python


def _carrier(tools: Path) -> None:
    """The provisioned `python-stack` bundle, where the shim actually probes
    for it: `<root>/.tools/python-stack/launch`.

    ⚠️ The two backends assemble `.tools` differently — app-side it symlinks
    straight at the tools dir, host-side it points at a per-sandbox view built
    from `<tools>/builtin/` — so THIS plant path is the one line that differs
    between this file and its host twin.

    The app copy shipped with the host's layout, and nothing failed:
    `has_carrier` was simply always False, so the test claiming the venv "wins
    over the carrier" was deciding an election with one candidate, and the pip
    test passed because there had never been a pip shim to remove.
    `test_the_carrier_is_actually_reachable_from_this_fixture` is the control
    that keeps that from coming back."""
    stack = tools / BUILTIN_DIR / "python-stack"
    stack.mkdir(parents=True)
    (stack / "launch").write_text(f"#!/bin/sh\necho {_FROM_CARRIER}\n")
    (stack / "launch").chmod(0o755)


def _run(shim: Path) -> str:
    return subprocess.run([shim], capture_output=True, text=True, timeout=30).stdout.strip()


async def test_the_carrier_is_actually_reachable_from_this_fixture(tmp_path: Path) -> None:
    """The positive control for every test below.

    Each of them means "the venv beat the carrier", which says nothing unless
    the carrier could have won. Plant one with NO venv and it must answer."""
    tools = tmp_path / "prebuilt"
    _carrier(tools)
    sb, h = await _sandbox(tmp_path, tools)

    _argv, _cwd, env = sb._exec_argv(h, ["true"])

    assert _run(Path(env["SANDBOX_JAILBIN"]) / "python") == _FROM_CARRIER


async def test_the_workspaces_own_interpreter_wins_over_the_carrier(tmp_path: Path) -> None:
    """A workspace that declared its dependencies gets THEM — the carrier's
    stack is what a profile without a declaration falls back to, not something
    layered underneath one that has."""
    tools = tmp_path / "prebuilt"
    _carrier(tools)
    sb, h = await _sandbox(tmp_path, tools)
    _plant_venv(Path(sb._require(h)))

    _argv, _cwd, env = sb._exec_argv(h, ["true"])
    jailbin = Path(env["SANDBOX_JAILBIN"])

    assert _run(jailbin / "python") == _FROM_VENV
    assert _run(jailbin / "python3") == _FROM_VENV, "agents type `python3` at least as often"


async def test_the_shim_does_not_resolve_past_the_venv(tmp_path: Path) -> None:
    """The defect the shape assertions could not see.

    A symlink from `.jailbin` into the venv is what CPython resolves to find
    `pyvenv.cfg` — and from outside, it resolves straight THROUGH to the base
    interpreter, so `python` ran with none of the installed packages. The shim
    for this tier must therefore keep argv[0] inside the venv, which a wrapper
    does and a link cannot. the app repo's `test_project_env_e2e.py` proves the
    consequence against a real `uv sync`; this pins the mechanism.
    """
    sb, h = await _sandbox(tmp_path, None)
    venv_python = _plant_venv(Path(sb._require(h)))

    _argv, _cwd, env = sb._exec_argv(h, ["true"])
    shim = Path(env["SANDBOX_JAILBIN"]) / "python"

    assert not shim.is_symlink(), "a link would resolve past the venv it points into"
    assert str(venv_python) in shim.read_text(), "and it must still be the venv it runs"


async def test_a_venv_brings_no_pip_so_none_is_shimmed(tmp_path: Path) -> None:
    """A `uv` venv ships python and no pip — verified, not assumed.

    So there is nothing correct to point `pip` at. Pointing it at the venv's
    `python` would run `python install X`, which is not a command; that is the
    same "a shim that cannot work is worse than none" the no-carrier tier
    already decided, so `pip` is left to the image.

    ⚠️ The consequence is real and deliberate: in a declared workspace
    `pip install` reaches the IMAGE's interpreter, not the one `python` runs.
    The carrier tier does not have this problem (its launcher dispatches on the
    name it is called as), so declaring dependencies makes `pip` worse, not
    better. The answer is `uv add` — which the sandbox prompt says, because a
    person who types `pip` is owed a route rather than a refusal.
    """
    tools = tmp_path / "prebuilt"
    _carrier(tools)
    sb, h = await _sandbox(tmp_path, tools)
    _plant_venv(Path(sb._require(h)))

    _argv, _cwd, env = sb._exec_argv(h, ["true"])
    jailbin = Path(env["SANDBOX_JAILBIN"])

    assert _run(jailbin / "python") == _FROM_VENV, "the interpreter is still shimmed"
    assert not (jailbin / "pip").exists(), "no pip shim beats one that cannot work"


async def test_a_sandbox_that_loses_its_venv_stops_pointing_at_it(tmp_path: Path) -> None:
    """The shim is rebuilt per exec, and the two tiers are different SHAPES —
    a wrapper for the venv, a symlink for the carrier. So the rewrite has to
    replace one shape with the other, not skip because "something is already
    there".

    A failed `uv sync` removes the venv it half-built, which is exactly this
    transition, arriving on the very next command."""
    tools = tmp_path / "prebuilt"
    _carrier(tools)
    sb, h = await _sandbox(tmp_path, tools)
    root = Path(sb._require(h))
    _plant_venv(root)
    sb._exec_argv(h, ["true"])

    shutil.rmtree(root / ".venv")
    _argv, _cwd, env = sb._exec_argv(h, ["true"])

    assert _run(Path(env["SANDBOX_JAILBIN"]) / "python") == _FROM_CARRIER


async def test_uv_builds_the_env_where_the_shim_looks_for_it(tmp_path: Path) -> None:
    """The join between the sync and the shim, and the one place they can
    silently disagree.

    Left alone, uv puts the env at `.venv` beside `pyproject.toml` — inside the
    workspace, where the quota charges for it and the mirror refuses to persist
    it, and where this shim never looks. Both halves would pass their own tests
    and the feature would not work.
    """
    sb, h = await _sandbox(tmp_path, None)
    root = Path(sb._require(h))

    _argv, _cwd, env = sb._exec_argv(h, ["true"])

    built = Path(env["UV_PROJECT_ENVIRONMENT"])
    assert built == root / ".venv", "not the `.venv` beside pyproject.toml, which is the point"
    # The literal path `_install_python_shim` probes. Spelled out rather than
    # imported so the two cannot drift apart while both still pass.
    assert built / "bin" / "python" == root / ".venv" / "bin" / "python"


async def test_uv_pip_is_pointed_at_the_project_venv_too(tmp_path: Path) -> None:
    """`UV_PROJECT_ENVIRONMENT` steers `uv sync`, `uv add` and `uv run`, and
    NOTHING else — measured. `uv pip install` ignores it and answers "No
    virtual environment found; run `uv venv`", and following that builds a
    `.venv` beside `pyproject.toml` that the shim never looks at. Our own error
    message walked people into the split this feature exists to close.

    VIRTUAL_ENV is what that half of the ecosystem reads."""
    sb, h = await _sandbox(tmp_path, None)
    root = Path(sb._require(h))
    _plant_venv(root)

    _argv, _cwd, env = sb._exec_argv(h, ["true"])

    assert env["VIRTUAL_ENV"] == str(root / ".venv")


async def test_the_servers_own_virtualenv_never_reaches_a_sandbox(tmp_path: Path) -> None:
    """The exec env starts as a copy of this process's, and a service run under
    `uv run` carries a VIRTUAL_ENV naming ITS OWN venv — which would point a
    sandbox's tooling at the server's interpreter. (This test process is such a
    server: pytest runs under `uv run`, so the value really is set here.)

    Production sets neither, so this is not a live leak — it is a value that
    must never be a property of how the server happened to be launched."""
    import os

    assert "VIRTUAL_ENV" in os.environ, "the control: this process really does carry one"
    sb, h = await _sandbox(tmp_path, None)

    _argv, _cwd, env = sb._exec_argv(h, ["true"])

    assert "VIRTUAL_ENV" not in env, "a workspace with no venv must be told there is none"


async def test_the_cache_is_never_keyed_by_something_that_gets_recycled(
    tmp_path: Path,
) -> None:
    """The one property that makes a persistent cache safe.

    uv verifies a wheel's sha256 when it DOWNLOADS and then trusts its own
    unpacked archive: a tampered file in a cache is installed verbatim into a
    fresh venv with nothing raised (measured). So a cache may only ever be
    reachable by the tenant that filled it.

    That rules out keying by uid, which is what production RECYCLES —
    `_UidPool`: "Freed ids are reused", and `kill` frees them. The moment a uid
    is released is both when a sweeper would consider its cache collectable and
    when the next item is most likely to be handed it. The item id is not
    recycled; neither is the uuid a sandbox created without one gets.
    """
    sb = LocalProcessSandbox(root_dir=tmp_path / "sb", isolate=False)
    h = await sb.create(SandboxSpec(), item_id="item-a")

    _argv, _cwd, env = sb._exec_argv(h, ["true"])

    cache = Path(env["UV_CACHE_DIR"])
    assert cache.name == "item-a", "keyed by the tenant, not by anything reassignable"
    assert cache.is_dir()


async def test_the_servers_python_choice_is_not_the_sandboxes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`UV_PYTHON` inherited from this process makes uv install a MANAGED
    interpreter inside the sandbox to satisfy a version the SERVER was
    configured with. Measured: with it, `ensure_project_env` took 2.91s and the
    venv's python pointed into a freshly downloaded CPython under `.home`;
    without it, 0.63s and the machine's existing interpreter.

    Same argument as VIRTUAL_ENV: production sets neither, which is exactly why
    neither may be inherited — otherwise the sandbox's toolchain is a property
    of how the server happened to be launched.
    """
    # The variable has to be SET for the assertion to mean anything. Without
    # this the test passes on any machine that simply does not have it — which
    # it did, and a mutation probe that removed the pop stayed green.
    monkeypatch.setenv("UV_PYTHON", "3.99")
    sb, h = await _sandbox(tmp_path, None)

    _argv, _cwd, env = sb._exec_argv(h, ["true"])

    assert os.environ["UV_PYTHON"] == "3.99", "the control: this process really carries one"
    assert "UV_PYTHON" not in env


async def test_a_venv_built_on_the_shim_is_refused_rather_than_looped(tmp_path: Path) -> None:
    """`python` must never be able to exec itself.

    `uv sync` picks its base interpreter off PATH, and `_exec_argv` puts
    `.jailbin` FIRST on PATH — so uv can build the venv on top of the shim, and
    the shim then points into that venv. Running `python` would exec the
    wrapper, which execs the venv's python, which IS the wrapper: forever, with
    no output and no exit until something kills it. A timeout with two empty
    streams is all anyone downstream would ever see.

    So a project interpreter that resolves back into the shim dir is not usable,
    and the sandbox falls back to what a profile that declared nothing gets.
    """
    tools = tmp_path / "prebuilt"
    _carrier(tools)
    sb, h = await _sandbox(tmp_path, tools)
    root = Path(sb._require(h))
    sb._exec_argv(h, ["true"])  # build the shim dir first, as a real sync would

    venv_python = root / ".venv" / "bin" / "python"
    venv_python.parent.mkdir(parents=True)
    venv_python.symlink_to(root / ".jailbin" / "python")

    _argv, _cwd, env = sb._exec_argv(h, ["true"])

    assert _run(Path(env["SANDBOX_JAILBIN"]) / "python") == _FROM_CARRIER


async def test_a_caller_can_name_its_own_wall_clock_budget(tmp_path: Path) -> None:
    """`exec` had no per-call timeout, so every command took the instance
    default. `uv sync` needs a far larger one — a cold start downloads a whole
    dependency stack, and on a slow link 60s is a KILL where a wait belongs.

    Asserted the other way round because it is cheap and unambiguous: a budget
    SHORTER than the instance default must also be honoured. The control is the
    same command with no override, which the same instance lets run.
    """
    sb = LocalProcessSandbox(root_dir=tmp_path / "sb", isolate=False, exec_timeout=30.0)
    h = await sb.create(SandboxSpec())

    quick = await sb.exec(h, ["sleep", "5"], exec_timeout=0.4)
    assert quick.exit_code == 124, "the caller's budget must be the one that applies"
    assert b"0.4s" in quick.stderr, quick.stderr

    # THE SAME command, with no override — the only difference that is being
    # tested. A shorter command instead made the control vacuous: breaking the
    # instance default outright still left this test green, because 0.1s beats
    # any budget.
    control = await sb.exec(h, ["sleep", "5"])
    assert control.exit_code == 0, "and without an override the instance default still rules"


async def test_the_cache_is_keyed_by_the_item_so_it_outlives_one_sandbox(tmp_path: Path) -> None:
    """A cold start re-fetching the whole stack every time is the price P20 paid
    for safety. It does not have to be: the unsafe thing was the KEY, not the
    persistence.

    `uid` is unusable — production pools and RECYCLES it (`_UidPool`: "Freed ids
    are reused"), so `.uv-cache/{uid}` means "whoever holds that uid now", and a
    poisoned cache would be inherited by the next tenant. The item id is never
    recycled, so a cache keyed by it can only ever be reached by the tenant that
    filled it.

    Two sandboxes for the same item must therefore land on the same cache, and
    two different items must not.
    """
    sb = LocalProcessSandbox(root_dir=tmp_path / "sb", isolate=False)
    first = await sb.create(SandboxSpec(), item_id="item-a")
    again = await sb.create(SandboxSpec(), item_id="item-a")
    other = await sb.create(SandboxSpec(), item_id="item-b")

    a1 = Path(sb._exec_argv(first, ["true"])[2]["UV_CACHE_DIR"])
    a2 = Path(sb._exec_argv(again, ["true"])[2]["UV_CACHE_DIR"])
    b = Path(sb._exec_argv(other, ["true"])[2]["UV_CACHE_DIR"])

    assert a1 == a2, "the same item must reuse what it already downloaded"
    assert a1 != b, "and must never reach another item's"
    root = Path(sb._require(first))
    assert root not in a1.parents, "it has to outlive the sandbox to be worth anything"


async def test_the_cache_is_swept_oldest_first_and_never_out_from_under_a_live_item(
    tmp_path: Path,
) -> None:
    """A cache that outlives its sandbox has to be bounded by something, and
    the policy is the one the tool cache already settled (#674):

    * no ceiling means NO eviction — "unset" means "no limit" here as it does
      everywhere else in this repo, and the tool cache learned the hard way
      that the opposite default empties the cache minutes after each reap;
    * `in_use` is ABSOLUTE. An over-full cache is a capacity problem; deleting
      one out from under a running sync is a correctness one;
    * oldest first, and `_exec_argv` stamps the directory on every exec so
      "oldest" means least recently USED. Read hits never move mtime on their
      own, so without the stamp the sweep would evict exactly the caches that
      are working.
    """
    sb = LocalProcessSandbox(root_dir=tmp_path / "sb", isolate=False)
    live = await sb.create(SandboxSpec(), item_id="live-item")
    sb._exec_argv(live, ["true"])

    root = tmp_path / "sb" / ".uv-cache"
    # The live item's cache is the OLDEST and is NOT empty. Both matter: a
    # first version made it newest and empty, so the eviction loop hit the
    # ceiling and broke before ever considering it — deleting the `in_use`
    # guard entirely left the test green. It has to be the first candidate the
    # loop reaches, and big enough that skipping it costs the sweep something.
    for name, age in (("live-item", 300), ("old", 100), ("new", 10)):
        d = root / name
        d.mkdir(parents=True, exist_ok=True)
        (d / "blob").write_bytes(b"x" * 4096)
        os.utime(d, (time.time() - age, time.time() - age))

    assert sb.sweep_uv_cache(in_use=sb.cache_keys_in_use(), max_bytes=None) == [], (
        "no ceiling must mean no eviction"
    )

    removed = sb.sweep_uv_cache(in_use=sb.cache_keys_in_use(), max_bytes=4096)
    assert "live-item" not in removed, "a live item's cache is never collectable"
    assert (root / "live-item").is_dir()
    assert removed == ["old", "new"], (
        f"and everything else goes oldest-first until the ceiling is met: {removed}"
    )


async def test_a_cache_it_cannot_prepare_does_not_take_the_turn_down(tmp_path: Path) -> None:
    """`_exec_argv` runs BEFORE the try/except that turns a command's problems
    into an exit code, so anything raising there escapes `exec` and breaks its
    contract — "a non-zero exit is a normal result, not an error".

    Preparing a cache is best-effort by nature: failing to means a re-download,
    which is a cost. Raising means the turn dies over a cache.
    """
    sb = LocalProcessSandbox(root_dir=tmp_path / "sb", isolate=False)
    h = await sb.create(SandboxSpec(), item_id="item-a")
    # A FILE where the cache dir belongs: mkdir cannot proceed, exactly as an
    # unwritable or already-occupied path would behave in the field.
    cache_root = tmp_path / "sb" / ".uv-cache"
    cache_root.mkdir(parents=True, exist_ok=True)
    (cache_root / "item-a").write_text("in the way")

    res = await sb.exec(h, ["echo", "still ran"])

    assert res.exit_code == 0, res.stderr.decode()
    assert b"still ran" in res.stdout
    _argv, _cwd, env = sb._exec_argv(h, ["true"])
    assert env["UV_CACHE_DIR"].endswith("/.home/.cache/uv"), (
        "and it falls back to the in-sandbox cache rather than naming one it could not make"
    )


def test_a_jailed_sandbox_says_its_uv_cache_is_not_sweepable(tmp_path: Path) -> None:
    """`keeps_item_uv_caches` is what the factory asks before warning that
    `sandbox.uv_cache_max_bytes` reaches nothing on this backend.

    In the twin because the predicate lives in both copies of
    `local_process.py` and only one of them had a caller — a predicate tested
    on one side only is exactly how these two files drift, which is the failure
    they exist to prevent. It reads the RESOLVED flag, so no userns support is
    needed to run it.
    """
    jailed = LocalProcessSandbox(root_dir=tmp_path / "a", isolate=True)
    plain = LocalProcessSandbox(root_dir=tmp_path / "b", isolate=False)

    assert plain.keeps_item_uv_caches, "unjailed keeps `{root}/.uv-cache`, which a sweep can walk"
    assert not jailed.keeps_item_uv_caches, (
        "jailed keeps it inside the sandbox, where no cross-sandbox sweep can reach it"
    )


async def test_every_sandbox_of_an_item_names_the_same_pnpm_store(tmp_path):
    """pnpm writes its store's ABSOLUTE path into `node_modules/.modules.yaml`
    and refuses to go on when the next install names another one
    (`ERR_PNPM_ABORTED_REMOVE_MODULES_DIR_NO_TTY`, 2026-12-02). Its default is
    under HOME, and HOME here is `<root>/<sandbox id>/.home` — a new path in
    every sandbox. So the store is the item's, like the uv cache, and every
    sandbox of the item spells it the same (docs/plan-host-persist-stamp.md P7).
    An env var beats a project `.npmrc` (measured, V1b), so a `store-dir` an
    agent wrote there cannot move it either."""
    sb = LocalProcessSandbox(root_dir=tmp_path / "sb", isolate=False)
    first = await sb.create(SandboxSpec(), item_id="item-a")
    second = await sb.create(SandboxSpec(), item_id="item-a")

    stores = {sb._exec_argv(h, ["true"])[2]["npm_config_store_dir"] for h in (first, second)}

    (store,) = stores
    assert Path(store) == tmp_path / "sb" / ".pnpm-store" / "item-a"
    assert Path(store).is_dir()


def test_the_sweep_bounds_the_pnpm_stores_too(tmp_path):
    """The per-item store (P7) grows without bound like the uv cache, so the same
    ceiling, policy and in-use rule apply to it: oldest idle first, never a live
    item's. And an item with only a store is still a cache key, or the app's
    cross-pod in-use question never gets asked about it."""
    sb = LocalProcessSandbox(root_dir=tmp_path / "sb", isolate=False)
    for item in ("idle", "busy"):
        store = tmp_path / "sb" / ".pnpm-store" / item
        store.mkdir(parents=True)
        (store / "blob").write_bytes(b"x" * 8192)

    assert {"idle", "busy"} <= sb.cache_keys_present()
    removed = sb.sweep_uv_cache(in_use={"busy"}, max_bytes=1)

    assert removed == ["idle"]
    assert not (tmp_path / "sb" / ".pnpm-store" / "idle").exists()
    assert (tmp_path / "sb" / ".pnpm-store" / "busy").is_dir()


async def test_a_pnpm_store_it_cannot_prepare_does_not_take_the_turn_down(
    tmp_path: Path, caplog
) -> None:
    """The pnpm store (P7) is best-effort like the uv cache: one that cannot be
    made costs pnpm's own per-sandbox default, never the exec — and it is not
    named, since pnpm would then record a store that does not exist. And it is
    SAID: pnpm then falls back to a per-sandbox path, which is exactly how the
    item breaks again on its next sandbox."""
    import logging

    sb = LocalProcessSandbox(root_dir=tmp_path / "sb", isolate=False)
    h = await sb.create(SandboxSpec(), item_id="item-a")
    store_root = tmp_path / "sb" / ".pnpm-store"
    store_root.mkdir(parents=True, exist_ok=True)
    (store_root / "item-a").write_text("in the way")

    res = await sb.exec(h, ["echo", "still ran"])

    assert res.exit_code == 0, res.stderr.decode()
    assert b"still ran" in res.stdout
    with caplog.at_level(logging.WARNING):
        _argv, _cwd, env = sb._exec_argv(h, ["true"])
    assert "npm_config_store_dir" not in env, env.get("npm_config_store_dir")
    assert [r for r in caplog.records if "pnpm store" in r.getMessage()], [
        r.getMessage() for r in caplog.records
    ]
