"""IsolatedProcessSandbox — L2 unit tests (non-root, no real isolation).

Every privileged operation is seamed so it runs as the dev user: the uid pool
is pure; cgroup writes target an injected `cgroup_root` tmp dir; `chown` sets the
owner only (gid left as `-1`) with the sandbox uid = the test's own uid; and the
one true system-binary boundary (`setfacl`) is asserted as an argv and stubbed.
Real privilege-drop / cgroup enforcement lives in the root-gated L3 integration
test (`test_isolated_process_integration.py`).
"""

from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path
from unittest import mock

import pytest

from sandbox_host.app import _HostController
from sandbox_host.isolated_process import (
    IsolatedProcessSandbox,
    _acl_argv,
    _CgroupManager,
    _cpu_max,
    _parse_size,
    _run_chown,
    _run_setfacl,
    _setpriv_cgroup_argv,
    _UidPool,
)
from sandbox_host.protocol import SandboxHandle, SandboxSpec


@pytest.fixture
def isolated(tmp_path):
    """A sandbox whose uid pool is exactly the test's own uid (so `chown` is a
    no-op that works non-root), whose cgroup root is a tmp tree, and whose ACL
    application is captured instead of shelling out to `setfacl`."""
    calls: list[list[str]] = []
    chowns: list[tuple[Path, int]] = []
    sb = IsolatedProcessSandbox(
        root_dir=tmp_path / "sb",
        cgroup_root=tmp_path / "cg",
        uid_min=os.getuid(),
        uid_max=os.getuid(),
        memory_max="64M",
        cpu_cores=0.5,
        pids_max=64,
        acl_runner=calls.append,
        chown_runner=lambda p, u: chowns.append((p, u)),
    )
    sb.acl_calls = calls  # ty: ignore[unresolved-attribute]
    sb.chown_calls = chowns  # ty: ignore[unresolved-attribute]
    return sb


def test_uid_pool_allocates_distinct_identities():
    pool = _UidPool(100, 102)
    a = pool.alloc()
    b = pool.alloc()
    assert a != b
    assert {a[0], b[0]} <= {100, 101, 102}


def test_uid_pool_reuses_after_free():
    pool = _UidPool(100, 100)  # a pool of exactly one
    uid, gid = pool.alloc()
    pool.free(uid, gid)
    again = pool.alloc()
    assert again == (uid, gid)


def test_uid_pool_exhaustion_raises():
    pool = _UidPool(100, 100)
    pool.alloc()
    with pytest.raises(RuntimeError, match="exhausted"):
        pool.alloc()


def test_uid_pool_free_unknown_is_noop():
    pool = _UidPool(100, 100)
    pool.free(999, 999)  # never allocated ⇒ ignored, not double-freed
    assert pool.alloc() == (100, 100)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("1024", "1024"),
        ("512K", str(512 * 1024)),
        ("512M", str(512 * 1024 * 1024)),
        ("2G", str(2 * 1024**3)),
        ("max", "max"),
    ],
)
def test_parse_size(text: str, expected: str):
    assert _parse_size(text) == expected


@pytest.mark.parametrize(
    ("cores", "expected"),
    [(1.0, "100000 100000"), (0.5, "50000 100000"), (2.0, "200000 100000")],
)
def test_cpu_max(cores: float, expected: str):
    assert _cpu_max(cores) == expected


def test_cgroup_manager_writes_limits_then_removes(tmp_path):
    mgr = _CgroupManager(tmp_path, memory_max="512M", cpu_cores=1.0, pids_max=256)
    cg = mgr.create("handle-1")
    assert (cg / "memory.max").read_text() == str(512 * 1024 * 1024)
    assert (cg / "cpu.max").read_text() == "100000 100000"
    assert (cg / "pids.max").read_text() == "256"

    mgr.remove(cg)
    # Best-effort: cgroup.kill is written so real cgroups reap their procs.
    assert (cg / "cgroup.kill").read_text() == "1"


def test_acl_argv_grants_uid_default_and_recursive_access():
    argv = _acl_argv(Path("/ws/root"), 100123)
    assert argv == [
        "setfacl",
        "-R",
        "-m",
        "u:100123:rwx",
        "-d",
        "-m",
        "u:100123:rwx",
        "/ws/root",
    ]


def test_setpriv_cgroup_argv_joins_cgroup_then_drops_privilege():
    argv = _setpriv_cgroup_argv(
        ["python3", "-c", "print(1)"], uid=100, gid=100, cgroup=Path("/cg/h1")
    )
    # A shell joins the cgroup (writes its own pid), then execs setpriv which
    # drops to the uid/gid; the command rides through `"$@"` (no re-quoting).
    assert argv[:3] == ["sh", "-c", 'echo $$ > /cg/h1/cgroup.procs; exec "$@"']
    assert "setpriv" in argv
    assert "--reuid=100" in argv and "--regid=100" in argv
    assert "--clear-groups" in argv
    assert argv[-3:] == ["python3", "-c", "print(1)"]


async def test_create_provisions_workspace_uid_cgroup_and_acl(isolated):
    h = await isolated.create(SandboxSpec())
    ws = isolated._workspace(h)
    st = ws.stat()
    assert st.st_uid == os.getuid()
    assert st.st_mode & 0o777 == 0o700
    ident = isolated._identities[h.id]
    assert ident.uid == os.getuid()
    assert (ident.cgroup / "memory.max").read_text() == str(64 * 1024 * 1024)
    assert (ident.cgroup / "pids.max").read_text() == "64"
    assert isolated.acl_calls == [_acl_argv(ws, os.getuid())]


async def test_create_provisions_per_sandbox_home_writable_by_uid(isolated):
    """#393: create must provision a per-sandbox `.home` (a workspace sibling,
    in the infra area) owned by the sandbox uid + 0700 — so the dropped uid can
    write the carrier launcher's HOME/caches and a `pip --user` install there,
    isolated from other sandboxes on the pod."""
    h = await isolated.create(SandboxSpec())
    home = isolated._require(h) / ".home"
    st = home.stat()
    assert st.st_uid == os.getuid()
    assert st.st_mode & 0o777 == 0o700


async def test_kill_frees_identity_and_reaps_cgroup(isolated):
    h = await isolated.create(SandboxSpec())
    ident = isolated._identities[h.id]
    await isolated.kill(h)
    assert h.id not in isolated._identities
    assert (ident.cgroup / "cgroup.kill").read_text() == "1"
    # uid was returned to the pool ⇒ a fresh sandbox reuses it
    h2 = await isolated.create(SandboxSpec())
    assert isolated._identities[h2.id].uid == os.getuid()


async def test_exec_argv_wraps_command_with_isolation(isolated):
    h = await isolated.create(SandboxSpec())
    argv, cwd, env = isolated._exec_argv(h, ["echo", "hi"])
    assert argv[0] == "sh" and "setpriv" in argv
    assert argv[-2:] == ["echo", "hi"]
    assert env["TMPDIR"] == str(cwd)  # per-handle tmp, no shared /tmp leak
    ident = isolated._identities[h.id]
    assert f"--reuid={ident.uid}" in argv


# ---- chown-on-write: app/host-written files must be owned by the sandbox uid (#504) ----


def _uid_of(isolated, h):
    return isolated._identities[h.id].uid


async def test_upload_chowns_file_to_sandbox_uid(isolated):
    h = await isolated.create(SandboxSpec())
    isolated.chown_calls.clear()  # ignore provisioning chowns; assert only this write's
    await isolated.upload(h, b"data", "brief.md")
    assert (isolated._workspace(h) / "brief.md", _uid_of(isolated, h)) in isolated.chown_calls


async def test_upload_file_chowns_file_to_sandbox_uid(isolated, tmp_path):
    src = tmp_path / "src.bin"
    src.write_bytes(b"payload")
    h = await isolated.create(SandboxSpec())
    isolated.chown_calls.clear()
    await isolated.upload_file(h, src, "data/out.bin")
    assert (isolated._workspace(h) / "data/out.bin", _uid_of(isolated, h)) in isolated.chown_calls


async def test_mkdir_chowns_dir_to_sandbox_uid(isolated):
    h = await isolated.create(SandboxSpec())
    isolated.chown_calls.clear()
    await isolated.mkdir(h, "outputs")
    assert (isolated._workspace(h) / "outputs", _uid_of(isolated, h)) in isolated.chown_calls


async def test_rename_chowns_destination_to_sandbox_uid(isolated):
    h = await isolated.create(SandboxSpec())
    await isolated.upload(h, b"x", "a.txt")
    isolated.chown_calls.clear()
    await isolated.rename(h, "a.txt", "sub/b.txt")
    assert (isolated._workspace(h) / "sub/b.txt", _uid_of(isolated, h)) in isolated.chown_calls


async def test_own_chowns_the_whole_created_parent_chain(isolated):
    h = await isolated.create(SandboxSpec())
    isolated.chown_calls.clear()
    await isolated.upload(h, b"x", "a/b/c.txt")
    ws = isolated._workspace(h)
    owned = {p for p, _ in isolated.chown_calls}
    assert {ws / "a", ws / "a/b", ws / "a/b/c.txt"} <= owned
    assert all(p == ws or ws in p.parents for p, _ in isolated.chown_calls)


async def test_own_never_chowns_a_path_outside_the_workspace(isolated, tmp_path):
    h = await isolated.create(SandboxSpec())
    isolated.chown_calls.clear()
    isolated._own(h, tmp_path / "elsewhere")
    assert isolated.chown_calls == []


async def test_reown_recursively_chowns_the_restored_workspace(isolated):
    # The host's bulk rsync restore writes files as root, bypassing per-write
    # `_own`; `reown` must recursively re-own the whole tree to the sandbox uid.
    h = await isolated.create(SandboxSpec())
    ws = isolated._workspace(h)
    (ws / "sub").mkdir()
    (ws / "sub" / "f.txt").write_bytes(b"x")
    (ws / "top.txt").write_bytes(b"y")
    isolated.chown_calls.clear()
    await isolated.reown(h)
    uid = _uid_of(isolated, h)
    owned = {p for p, _ in isolated.chown_calls}
    assert {ws, ws / "sub", ws / "sub" / "f.txt", ws / "top.txt"} <= owned
    assert all(u == uid for _, u in isolated.chown_calls)


def test_run_chown_calls_oschown_with_uid_and_unchanged_gid(monkeypatch, tmp_path):
    calls: list[tuple[Path, int, int, bool]] = []

    def record(p, u, g, *, follow_symlinks=True):
        calls.append((p, u, g, follow_symlinks))

    monkeypatch.setattr(os, "chown", record)
    _run_chown(tmp_path / "f", 4321)
    # follow_symlinks=False: the path is inside a USER's workspace, so it may be a
    # link the user made — chowning its target as root would hand them whatever
    # it points at.
    assert calls == [(tmp_path / "f", 4321, -1, False)]


def _real_chown_sandbox(tmp_path) -> IsolatedProcessSandbox:
    """The default `_run_chown`, for real — the uid pool is the test's own uid,
    so a chown is permitted non-root."""
    return IsolatedProcessSandbox(
        root_dir=tmp_path / "sb",
        cgroup_root=tmp_path / "cg",
        uid_min=os.getuid(),
        uid_max=os.getuid(),
        acl_runner=lambda argv: None,
    )


async def test_reown_survives_a_dangling_symlink(tmp_path):
    # pnpm leaves `node_modules/.pnpm/node_modules/fsevents` pointing at a
    # macOS-only package that is never installed on Linux. Following it raised
    # FileNotFoundError, so every restore of such an item failed and the item
    # could not be opened at all.
    sb = _real_chown_sandbox(tmp_path)
    h = await sb.create(SandboxSpec())
    ws = sb._workspace(h)
    pnpm = ws / "node_modules" / ".pnpm" / "node_modules"
    pnpm.mkdir(parents=True)
    (pnpm / "fsevents").symlink_to("../fsevents@2.3.3/node_modules/fsevents")
    await sb.reown(h)


async def test_reown_never_chowns_what_a_workspace_symlink_points_at(tmp_path, monkeypatch):
    # The host runs reown as root. A user who links `ws/x -> /etc/passwd` must
    # not get /etc/passwd chowned to their sandbox uid.
    sb = _real_chown_sandbox(tmp_path)
    h = await sb.create(SandboxSpec())
    ws = sb._workspace(h)
    outside = tmp_path / "not-yours"
    outside.write_bytes(b"secret")
    (ws / "x").symlink_to(outside)
    followed: list[Path] = []
    real = os.chown

    def spy(path, uid, gid, *, follow_symlinks=True):
        if follow_symlinks and Path(path).is_symlink():
            followed.append(Path(path))
        real(path, uid, gid, follow_symlinks=follow_symlinks)

    monkeypatch.setattr(os, "chown", spy)
    await sb.reown(h)
    assert followed == []


def test_constructs_default_chown_runner(tmp_path):
    sb = IsolatedProcessSandbox(
        root_dir=tmp_path / "s", cgroup_root=tmp_path / "c", uid_min=100000, uid_max=100000
    )
    assert sb._chown_runner is _run_chown


def test_run_setfacl_invokes_subprocess():
    # The real ACL runner just shells out; exercise the call boundary with a
    # harmless command so the line is covered without depending on `setfacl`.
    _run_setfacl(["true"])
    with pytest.raises(subprocess.CalledProcessError):
        _run_setfacl(["false"])


async def test_kill_unknown_handle_has_no_identity_and_raises(isolated):
    from sandbox_host.protocol import SandboxHandle, SandboxNotFound

    # No identity recorded for an uncreated handle ⇒ skip cgroup/uid teardown,
    # then the inherited kill reports the unknown handle.
    with pytest.raises(SandboxNotFound):
        await isolated.kill(SandboxHandle(id="never-created"))


def test_constructs_default_acl_runner(tmp_path):
    sb = IsolatedProcessSandbox(
        root_dir=tmp_path / "s",
        cgroup_root=tmp_path / "c",
        uid_min=100000,
        uid_max=100000,
    )
    assert sb._acl_runner is _run_setfacl


async def test_exec_reprovisions_a_home_it_had_to_rebuild(isolated):
    """A dir the exec path has to create belongs to THIS service's process; the
    command that follows drops to the sandbox uid via `setpriv`. Without the
    chown that `create` does, the rebuilt HOME is one the command cannot write."""
    h = await isolated.create(SandboxSpec())
    home = isolated._require(h) / ".home"
    home.rmdir()  # the state a sandbox from an older image is in

    isolated._exec_argv(h, ["true"])

    st = home.stat()
    assert st.st_uid == os.getuid()
    assert st.st_mode & 0o777 == 0o700


async def test_exec_takes_back_a_home_that_stopped_belonging_to_the_uid(isolated):
    """Present but not owned by the sandbox uid is as unusable as absent — and it
    is the state a host-managed restore / rsync leaves behind, outside `create`
    entirely. Ownership is therefore reasserted on every exec."""
    h = await isolated.create(SandboxSpec())
    home = isolated._require(h) / ".home"
    home.chmod(0o755)

    isolated._exec_argv(h, ["true"])

    st = home.stat()
    assert st.st_uid == os.getuid()
    assert st.st_mode & 0o777 == 0o700


async def test_the_tool_view_is_never_handed_to_the_sandboxs_own_uid(tmp_path):
    """#674: `.tools-view` is a directory of symlinks the host assembles, and
    it decides which bundle each tool name resolves to. If the sandbox's uid
    owned it, the agent could repoint `python-stack` at something it wrote and
    capture every `python` afterwards. `_own`/`reown` must stay inside the
    workspace, exactly as they already do for `.home` and `.ready`."""
    tools = tmp_path / "toolsroot"
    (tools / "builtin" / "mytool").mkdir(parents=True)
    (tools / "ext" / ("a" * 64)).mkdir(parents=True)
    chowns: list[tuple[Path, int]] = []
    sb = IsolatedProcessSandbox(
        root_dir=tmp_path / "sb",
        cgroup_root=tmp_path / "cg",
        uid_min=os.getuid(),
        uid_max=os.getuid(),
        memory_max="64M",
        cpu_cores=0.5,
        pids_max=64,
        acl_runner=lambda _argv: None,
        chown_runner=lambda p, u: chowns.append((p, u)),
        tools_dir=tools,
    )

    handle = await sb.create(SandboxSpec(tools={"wafer-history": "a" * 64}))
    view = sb._require(handle) / ".tools-view"
    assert view.is_dir(), "the view exists, so this test has something to protect"

    await sb.upload(handle, b"hello", "/note.md")
    await sb.reown(handle)

    chowned = {p for p, _uid in chowns}
    assert chowned, "the workspace itself is still chowned"
    assert not any(str(view) in str(p) for p in chowned)


async def test_the_download_cache_is_owned_by_whoever_has_to_fill_it(isolated):
    """Named for EVERY exec, not just the sync: a user's own `uv add` has to
    land in the same place or the second copy is pure waste.

    And OWNED for every exec, which is the part this backend adds. The cache
    belongs to the item, so it outlives any one sandbox — but the uid that has
    to fill it is allocated per sandbox and freed on kill, so ownership has to
    be re-established rather than assumed. Exactly the shape `.home` already
    has, for exactly the same reason.
    """
    h = await isolated.create(SandboxSpec())

    _argv, _cwd, env = isolated._exec_argv(h, ["true"])

    cache = Path(env["UV_CACHE_DIR"])
    root = Path(isolated._require(h))
    assert root not in cache.parents, "it has to outlive the sandbox to be worth anything"
    assert cache.stat().st_uid == isolated._identities[h.id].uid, "and the filler must own it"
    assert cache.stat().st_mode & 0o777 == 0o700, "and no other item may read it"


async def test_the_project_venv_is_a_dir_the_dropped_uid_can_actually_fill(isolated) -> None:
    """`uv sync` runs as the item uid, under `setpriv`. `<root>/.venv`'s parent
    is the sandbox root, which this service created and still owns — so uv
    cannot create the directory at all:

        error: failed to create directory `…/.venv`: Permission denied (os error 13)

    That is every declared profile failing to start, in production only, which
    is why nothing here saw it: the unjailed dev path drops no uid and creates
    it happily. It is the same failure `.home` had (#393) from the same side,
    so it gets the same answer — made where it is USED, and owned.

    Empty, and only when absent: uv accepts an existing EMPTY directory as the
    target (measured) but refuses one holding anything else — "cannot be used
    because it is not a valid Python environment" — so a real venv from an
    earlier turn must survive untouched.
    """
    h = await isolated.create(SandboxSpec())

    _argv, _cwd, env = isolated._exec_argv(h, ["true"])

    venv = Path(env["UV_PROJECT_ENVIRONMENT"])
    assert venv.is_dir(), "uv cannot make this itself: it does not own the parent"
    assert venv.stat().st_uid == isolated._identities[h.id].uid, (
        "and cannot fill one it does not own"
    )
    # The mode is what gives this test teeth. The fixture pins the sandbox uid
    # to the caller's own, so `st_uid` is satisfied by the directory's natural
    # owner whether or not the chown ever happened -- deleting the whole of
    # `_own_privately` left this file green. 0700 is the observable half, and
    # it is also the point: nobody else may read it.
    assert venv.stat().st_mode & 0o777 == 0o700, "and no other item may read it"
    assert not any(venv.iterdir()), "uv refuses a target dir holding anything else"


async def test_uvs_download_cache_is_named_for_every_exec(isolated) -> None:
    """Named for EVERY exec, not just the sync: a user's own `uv add` has to
    land in the same place or the second copy is pure waste.

    Where it is named has moved twice on this branch, so what this pins is the
    PROPERTY, not the path: it must outlive the sandbox (or a cold start
    re-fetches the whole stack every time) while being reachable only by the
    tenant that filled it (or a recycled key hands one item another's
    downloads). Beside the sandboxes, keyed by the item, is what satisfies both.
    """
    h = await isolated.create(SandboxSpec())

    _argv, _cwd, env = isolated._exec_argv(h, ["true"])

    cache = Path(env["UV_CACHE_DIR"])
    root = Path(isolated._require(h))
    assert root not in cache.parents, "it has to outlive the sandbox to be worth anything"
    assert cache.stat().st_mode & 0o777 == 0o700, "and no other item may read it"


async def test_the_controller_can_create_against_the_REAL_backend(tmp_path):
    """The gate that was missing, and its absence shipped a `TypeError` into
    production.

    P25 gave `_HostController.create` an `item_id` to hand down, and every test
    that exercised it used `MockSandbox` — which had been updated. The backend
    this service actually builds (`service.build_sandbox` -> the isolated one)
    kept the old two-argument `create`, so `POST /sandboxes` raised and a hosted
    deployment could not open a single sandbox. Three gates missed it: the wire
    tests use the double, the isolated tests call `create(spec)` directly and
    never go through the controller, and this package's `ty` was excluded by the
    parent config and checking nothing at all.

    So this one wires the REAL class to the REAL controller. It is not about
    `item_id`; it is about the seam between them being exercised by something
    that cannot be updated into agreement.
    """
    sandbox = IsolatedProcessSandbox(
        root_dir=tmp_path / "sb",
        cgroup_root=tmp_path / "cg",
        uid_min=os.getuid(),
        uid_max=os.getuid(),
        acl_runner=lambda argv: None,
        chown_runner=lambda p, u: None,
    )
    controller = _HostController(sandbox, idle_ttl=0.0, clock=time.monotonic)

    handle = await controller.create(SandboxSpec(), "item-a")

    assert handle.id
    assert sandbox._item_of.get(handle.id) == "item-a", (
        "and the item id has to REACH the backend, or the cache falls back to a "
        "per-sandbox uuid — the very thing keying by item was for"
    )


def _cache_sandbox(tmp_path):
    """A sandbox with room in the pool for TWO live uids, recording every
    ownership handover through the seam rather than through `st_uid`.

    The shared `isolated` fixture pins the pool to a single uid (the caller's),
    which cannot express the case below at all — and would also make an
    `st_uid == getuid()` assertion true before anything ran, the way an app-side
    test in this family was vacuous a round ago."""
    sandbox = IsolatedProcessSandbox(
        root_dir=tmp_path / "sb",
        cgroup_root=tmp_path / "cg",
        uid_min=os.getuid(),
        uid_max=os.getuid() + 4,
        acl_runner=lambda argv: None,
        chown_runner=lambda p, u: None,
    )
    released: list[tuple[Path, int]] = []
    sandbox._own_privately = lambda path, uid: released.append((path, uid))  # ty: ignore[invalid-assignment]
    # `_provision` is the one privileged step with no runner seam — a raw
    # `os.chown`, which only works non-root when the uid IS the caller's, which
    # is why the shared fixture can only ever hold one sandbox. Nothing below
    # asks anything of it, so it is stubbed rather than worked around; `create`,
    # `_exec_argv`, `_cache_key`, `kill` and `_release_cache` all stay real.
    sandbox._provision = lambda workspace, uid: None  # ty: ignore[invalid-assignment]
    return sandbox, released


async def test_the_items_last_sandbox_hands_its_cache_back_to_the_service(tmp_path) -> None:
    """The cache outlives the sandbox on purpose — but `_own_cache` leaves it
    owned by that sandbox's uid, and THIS host hands uids straight back to a
    pool on kill (`_UidPool.free`, "Freed ids are reused").

    Without the release, the next tenant of that uid reads and rewrites the
    previous item's cache: the inheritance keying by ITEM was chosen to prevent,
    arriving one step later.

    The fix for it shipped with no test on this side at all — the app-side twin
    had one, and this is the copy production runs. A `coverage report` over the
    whole host suite named the two lines as never executed, and the host CI step
    has no `--fail-under`, so nothing was ever going to say so.
    """
    sandbox, released = _cache_sandbox(tmp_path)
    handle = await sandbox.create(SandboxSpec(), item_id="item-a")
    _argv, _cwd, env = sandbox._exec_argv(handle, ["true"])
    cache = Path(env["UV_CACHE_DIR"])
    assert cache.is_dir()
    released.clear()  # the exec's own `_own_cache` is not what is under test

    await sandbox.kill(handle)

    assert cache.is_dir(), "the cache outlives the sandbox — that is the whole point"
    assert (cache, os.getuid()) in released, (
        "and it must go back to the SERVICE, not stay owned by a uid this host "
        f"has just returned to the pool: {released}"
    )


async def test_a_second_live_sandbox_for_one_item_keeps_its_cache(tmp_path) -> None:
    """`kill` is per-HANDLE; the cache is per-ITEM. This host mints a fresh uuid
    per create, so one item can have two live sandboxes here.

    That is not exotic — it is what the #366 rebuild race produces every time
    two app pods wake one cold item: the loser kills its orphan (`registry`:
    "lost the race — drop our orphan") while the winner is running. Releasing on
    that kill revoked the WINNER's access to the cache its `uv sync` was
    filling: EACCES, `ProjectEnvError`, and a turn dead over a download cache.
    The orphan has usually never exec'd, so it took no ownership to hand back
    and the release was pure damage.
    """
    sandbox, released = _cache_sandbox(tmp_path)
    winner = await sandbox.create(SandboxSpec(), item_id="item-a")
    orphan = await sandbox.create(SandboxSpec(), item_id="item-a")
    assert winner.id != orphan.id, "two handles, one item — that is the whole case"
    _argv, _cwd, env = sandbox._exec_argv(winner, ["true"])
    cache = Path(env["UV_CACHE_DIR"])
    released.clear()

    await sandbox.kill(orphan)

    assert released == [], (
        f"the winner is still filling {cache.name}; its access must survive: {released}"
    )

    # And the release is deferred, not dropped: the last one out still does it.
    await sandbox.kill(winner)
    assert (cache, os.getuid()) in released, (
        f"deferring it must not turn into never doing it: {released}"
    )


async def test_a_uid_is_not_reusable_before_its_cache_has_been_dealt_with(tmp_path) -> None:
    """The order matters, and the last-live guard is what made it matter.

    `kill` freed the uid to the pool BEFORE `super().kill()` reached
    `_release_cache`. That was harmless while the release was unconditional —
    the cache went back to the service on the same tick. Now it can be
    DEFERRED (another sandbox for the item is still live), and a deferred
    release leaves the cache owned, 0700, by a uid that is already back in the
    pool: whoever takes that uid next can read the surviving item's downloads
    until its own next exec re-chowns them. That is precisely the inheritance
    keying by ITEM was chosen to prevent.

    So the uid goes back only after the cache decision has been made.
    """
    sandbox, released = _cache_sandbox(tmp_path)
    winner = await sandbox.create(SandboxSpec(), item_id="item-a")
    orphan = await sandbox.create(SandboxSpec(), item_id="item-a")
    dying_uid = sandbox._identities[orphan.id].uid
    order: list[str] = []
    freed: list[int] = []
    real_free, real_release = sandbox._pool.free, sandbox._release_cache

    def _free(uid: int, gid: int) -> None:
        order.append("free")
        freed.append(uid)
        real_free(uid, gid)

    def _release(handle: SandboxHandle) -> None:
        order.append("release")
        real_release(handle)

    sandbox._pool.free = _free
    sandbox._release_cache = _release

    await sandbox.kill(orphan)

    assert freed == [dying_uid], f"the uid must still come back to the pool: {freed}"
    assert order == ["release", "free"], (
        f"but only after the cache it owns has been dealt with: {order}"
    )
    assert released == [], "and here the release is deferred — a sibling is still live"
    assert winner.id in sandbox._dirs


async def test_a_kill_that_fails_still_returns_the_uid_to_the_pool(tmp_path) -> None:
    """Moving `free` after `super().kill()` bought the cache ordering; without a
    `finally` it would have cost this.

    `_identities.pop` happens first, so once `super().kill()` raises there is
    nothing left that could ever free the uid — it stays allocated forever, and
    invisibly, because a leaked uid is simply never handed out again. The
    realistic trigger is a `CancelledError` during the `rmtree` (a client
    disconnect, a SIGTERM), not a bug in the teardown.

    Before the reorder the uid was freed first and this could not happen. The
    reorder must not trade one narrow hole for another.
    """
    sandbox, released = _cache_sandbox(tmp_path)
    handle = await sandbox.create(SandboxSpec(), item_id="item-a")
    sandbox._exec_argv(handle, ["true"])  # so the cache exists to be released
    uid = sandbox._identities[handle.id].uid
    free_before = len(sandbox._pool._free)
    released.clear()

    def _boom(*_a, **_k):
        raise RuntimeError("device or resource busy")

    # `rmtree`, not the whole of `kill`: patching the base method out entirely
    # would skip `_release_cache` too, and then this test could say nothing
    # about the ORDER the `finally` exists to preserve — only that a raise
    # still frees. Raising here leaves the real teardown intact up to the point
    # the cache has already been handed back.
    with (
        mock.patch("sandbox_host.local_process.shutil.rmtree", _boom),
        pytest.raises(RuntimeError, match="device or resource busy"),
    ):
        await sandbox.kill(handle)

    assert len(sandbox._pool._free) == free_before + 1, (
        "a teardown that failed must still hand the uid back"
    )
    assert uid in sandbox._pool._free
    assert released, (
        "and it must not have been freed BEFORE the cache was released — the "
        "whole reason P34 moved this call after `super().kill()`"
    )


def _handover_sandbox(tmp_path, uid: int):
    """A sandbox whose ONLY uid is ``uid``, recording every per-entry chown.

    `_own_privately` and `_provision` are raw `os.chown`s that only work non-root
    for the caller's own uid, so they are stubbed (as `_cache_sandbox` does);
    the handover under test goes through the `chown_runner` seam."""
    chowns: list[tuple[Path, int]] = []
    sandbox = IsolatedProcessSandbox(
        root_dir=tmp_path / "sb",
        cgroup_root=tmp_path / "cg",
        uid_min=uid,
        uid_max=uid,
        acl_runner=lambda argv: None,
        chown_runner=lambda p, u: chowns.append((p, u)),
    )
    sandbox._own_privately = lambda path, uid: None  # ty: ignore[invalid-assignment]
    sandbox._provision = lambda workspace, uid: None  # ty: ignore[invalid-assignment]
    return sandbox, chowns


async def test_a_cache_left_by_another_uid_is_handed_over_whole(tmp_path) -> None:
    """The item's cache outlives the sandbox; the uid that filled it went back
    to the pool. The next sandbox gets ANOTHER uid, and owning only the top dir
    left everything inside it the old uid's:

        failed to open …/.uv-cache/<item>/sdists-v9/.git: Permission denied

    which is `uv sync` failing in front of every exec of the item, until an
    administrator deleted the cache by hand (2026-12-02). The files here are the
    caller's, the sandbox's uid is not, so the cache is exactly that leftover."""
    uid = os.getuid() + 1
    sandbox, chowns = _handover_sandbox(tmp_path, uid)
    handle = await sandbox.create(SandboxSpec(), item_id="item-a")
    cache = Path(sandbox._exec_argv(handle, ["true"])[2]["UV_CACHE_DIR"])
    deep = cache / "sdists-v9" / ".git" / "HEAD"
    deep.parent.mkdir(parents=True)
    deep.write_text("ref: refs/heads/main")
    chowns.clear()

    await _env_after_handover(sandbox, handle)

    assert {(deep, uid), (deep.parent, uid), (deep.parent.parent, uid)} <= set(chowns), chowns


async def test_a_cache_already_owned_by_the_uid_is_not_walked(tmp_path) -> None:
    """The handover walks the whole tree, so it must happen only when the owner
    is wrong — not on every exec of an item that keeps its uid."""
    sandbox, chowns = _handover_sandbox(tmp_path, os.getuid())
    handle = await sandbox.create(SandboxSpec(), item_id="item-a")
    cache = Path(sandbox._exec_argv(handle, ["true"])[2]["UV_CACHE_DIR"])
    (cache / "sdists-v9").mkdir()
    (cache / "sdists-v9" / "x").write_text("x")
    chowns.clear()

    await _env_after_handover(sandbox, handle)

    assert not [p for p, _ in chowns if cache in p.parents], chowns


async def test_the_handover_never_reaches_through_a_link_out_of_the_cache(tmp_path) -> None:
    """The cache was writable by its last tenant, who could leave a link in it
    pointing anywhere. Handing the cache over runs as root: following that link
    would give the next tenant ownership of whatever it names."""
    uid = os.getuid() + 1
    sandbox, chowns = _handover_sandbox(tmp_path, uid)
    handle = await sandbox.create(SandboxSpec(), item_id="item-a")
    cache = Path(sandbox._exec_argv(handle, ["true"])[2]["UV_CACHE_DIR"])
    outside = tmp_path / "not-the-cache"
    (outside / "secret").mkdir(parents=True)
    (outside / "secret" / "key").write_text("k")
    (cache / "planted").symlink_to(outside / "secret")
    chowns.clear()

    await _env_after_handover(sandbox, handle)

    touched = [p for p, _ in chowns]
    assert cache / "planted" in touched, "the link itself is the cache's"
    # By where each path LANDS, not how it is spelled: walking through the link
    # reports `cache/planted/key`, which reads as inside the cache and resolves
    # to the file outside it — the one the chown would actually change.
    landed = [Path(os.path.realpath(p.parent)) / p.name for p in touched]
    assert not [p for p in landed if outside in p.parents], touched


async def test_the_pnpm_store_is_handed_over_like_the_uv_cache(tmp_path) -> None:
    """The item's pnpm store (P7) outlives the sandbox the same way its uv cache
    does, so a new uid meets the old one's files there too."""
    uid = os.getuid() + 1
    sandbox, chowns = _handover_sandbox(tmp_path, uid)
    handle = await sandbox.create(SandboxSpec(), item_id="item-a")
    store = Path(sandbox._exec_argv(handle, ["true"])[2]["npm_config_store_dir"])
    deep = store / "v10" / "files" / "00" / "blob"
    deep.parent.mkdir(parents=True)
    deep.write_text("x")
    chowns.clear()

    await _env_after_handover(sandbox, handle)

    assert (deep, uid) in chowns, chowns


async def test_the_items_last_sandbox_hands_its_pnpm_store_back_too(tmp_path) -> None:
    """The release exists because this host recycles uids: left owned by the
    dying sandbox's uid, the item's store would be readable and writable by the
    next item to get that uid. The store (P7) is the same kind of thing."""
    sandbox, released = _cache_sandbox(tmp_path)
    handle = await sandbox.create(SandboxSpec(), item_id="item-a")
    store = Path(sandbox._exec_argv(handle, ["true"])[2]["npm_config_store_dir"])
    released.clear()

    await sandbox.kill(handle)

    assert store.is_dir()
    assert (store, os.getuid()) in released, released


async def test_a_cache_handed_back_to_the_service_is_not_walked_when_its_contents_fit(
    tmp_path, monkeypatch
) -> None:
    """`_release_cache` gives the TOP of an item's cache back to the service on
    its last kill, so the top's owner is wrong on EVERY reopen — judged by it,
    the handover walked the whole tree each time (1.5 s for a 372k-entry cache,
    on the event loop; review round 1). What says whether the contents fit is
    the contents: when the first level already belongs to this uid (the pool
    handed the same one back), only the top is re-owned.

    Non-root, the top cannot really be another owner's, so its `lstat` alone is
    made to say so; everything under it is real and the caller's."""
    uid = os.getuid()
    sandbox, chowns = _handover_sandbox(tmp_path, uid)
    handle = await sandbox.create(SandboxSpec(), item_id="item-a")
    cache = Path(sandbox._exec_argv(handle, ["true"])[2]["UV_CACHE_DIR"])
    (cache / "sdists-v9").mkdir()
    (cache / "sdists-v9" / "x").write_text("x")
    real_lstat = Path.lstat

    def top_is_the_services(self, *a, **k):
        st = real_lstat(self, *a, **k)
        if self == cache:
            return os.stat_result((st.st_mode, st.st_ino, st.st_dev, st.st_nlink, 0, *st[5:10]))
        return st

    monkeypatch.setattr(Path, "lstat", top_is_the_services)
    chowns.clear()

    await _env_after_handover(sandbox, handle)

    assert not [p for p, _ in chowns if cache in p.parents], chowns


async def test_the_handover_reaches_the_first_level_last(tmp_path) -> None:
    """Whether to hand over is read off the cache's FIRST level, so that level
    must be the last thing changed: a walk cut short — the pod dies, an entry
    vanishes under it — then leaves the first level the OLD uid's, and the next
    exec walks again. Top-down, the first level went first, a cut walk looked
    finished, and the deep entries stayed unusable for good (review round 2)."""
    uid = os.getuid() + 1
    sandbox, chowns = _handover_sandbox(tmp_path, uid)
    handle = await sandbox.create(SandboxSpec(), item_id="item-a")
    cache = Path(sandbox._exec_argv(handle, ["true"])[2]["UV_CACHE_DIR"])
    (cache / "sdists-v9" / ".git" / "objects").mkdir(parents=True)
    (cache / "sdists-v9" / ".git" / "objects" / "o").write_text("x")
    (cache / "wheels-v5").mkdir()
    chowns.clear()

    await _env_after_handover(sandbox, handle)

    walked = [p for p, _ in chowns if cache in p.parents]
    first_level = [i for i, p in enumerate(walked) if p.parent == cache]
    deeper = [i for i, p in enumerate(walked) if p.parent != cache]
    assert first_level and deeper
    assert max(deeper) < min(first_level), walked


async def test_an_entry_that_vanishes_mid_handover_does_not_stop_it(tmp_path) -> None:
    """A second live sandbox of the item can remove a temp dir while the walk is
    on it. What vanished needs no owner; the rest still does."""
    uid = os.getuid() + 1
    sandbox, chowns = _handover_sandbox(tmp_path, uid)
    handle = await sandbox.create(SandboxSpec(), item_id="item-a")
    cache = Path(sandbox._exec_argv(handle, ["true"])[2]["UV_CACHE_DIR"])
    (cache / "gone").mkdir()
    (cache / "kept").write_text("x")
    seen: list[Path] = []

    def runner(path: Path, owner: int) -> None:
        if path.name == "gone":
            raise FileNotFoundError(path)
        seen.append(path)

    sandbox._chown_runner = runner

    await sandbox._before_exec(handle)  # must not raise

    assert cache / "gone" not in seen
    assert cache / "kept" in seen


# --- the hand-over runs off the event loop (review round 3) ---


async def _env_after_handover(sandbox, handle) -> dict[str, str]:
    """What an exec does, in its order: caches handed over, then the command built."""
    await sandbox._before_exec(handle)
    return sandbox._exec_argv(handle, ["true"])[2]


async def test_the_handover_runs_off_the_event_loop(tmp_path) -> None:
    """It walks the item's whole cache. Inside `_exec_argv` that walk ran ON the
    loop, so every sandbox on the pod stood still for it — and with a pooled,
    last-freed-first uid a reopen usually draws another uid, so it was the
    common case, not the rare one (review round 3: 0.4 s for 20k entries)."""
    import threading

    uid = os.getuid() + 1
    sandbox, chowns = _handover_sandbox(tmp_path, uid)
    handle = await sandbox.create(SandboxSpec(), item_id="item-a")
    cache = Path(sandbox._exec_argv(handle, ["true"])[2]["UV_CACHE_DIR"])
    (cache / "sdists-v9").mkdir()
    (cache / "sdists-v9" / "x").write_text("x")
    threads: list[int] = []
    sandbox._chown_runner = lambda p, u: threads.append(threading.get_ident())

    await sandbox._before_exec(handle)

    assert threads, "the cache was another uid's, so it is handed over"
    assert threading.get_ident() not in threads, "and not on the loop's thread"


async def test_building_the_command_never_walks_a_cache(tmp_path, caplog) -> None:
    """`_exec_argv` is synchronous: whatever it does, the loop waits for. A cache
    that is still another uid's when it gets there is NOT walked — this sandbox
    falls back to a cache of its own (slower, as for any cache it cannot
    prepare) and says so."""
    uid = os.getuid() + 1
    sandbox, chowns = _handover_sandbox(tmp_path, uid)
    handle = await sandbox.create(SandboxSpec(), item_id="item-a")
    cache = Path(sandbox._exec_argv(handle, ["true"])[2]["UV_CACHE_DIR"])
    (cache / "sdists-v9").mkdir()
    (cache / "sdists-v9" / "x").write_text("x")
    chowns.clear()

    with caplog.at_level("WARNING"):
        env = sandbox._exec_argv(handle, ["true"])[2]

    assert not [p for p, _ in chowns if cache in p.parents], chowns
    assert Path(env["UV_CACHE_DIR"]) != cache, "it must not be pointed at files it cannot read"
    assert any("cannot prepare the uv cache" in r.getMessage() for r in caplog.records)


async def test_exec_hands_caches_over_before_it_builds_the_command(tmp_path) -> None:
    """The line that applies it: without the step in `exec`, every cache another
    uid left behind is simply never handed over."""
    from sandbox_host.local_process import LocalProcessSandbox

    order: list[str] = []

    class _Stop(Exception):
        pass

    class _Traced(LocalProcessSandbox):
        async def _before_exec(self, handle) -> None:
            order.append("before")

        def _exec_argv(self, handle, cmd, as_tool=None):
            order.append("argv")
            raise _Stop

    sandbox = _Traced(root_dir=tmp_path / "sb")
    handle = await sandbox.create(SandboxSpec())

    with pytest.raises(_Stop):
        await sandbox.exec(handle, ["true"])

    assert order == ["before", "argv"]


async def test_a_handover_that_fails_costs_that_cache_not_the_exec(tmp_path, caplog) -> None:
    """One cache that cannot be handed over is said and skipped: the other is
    still tried, and nothing is raised into `exec` — `_own_cache` then refuses
    the one that failed and the command runs without it."""
    uid = os.getuid() + 1
    sandbox, _chowns = _handover_sandbox(tmp_path, uid)
    handle = await sandbox.create(SandboxSpec(), item_id="item-a")
    tried: list[str] = []

    def failing(cache: Path, owner: int) -> None:
        tried.append(cache.parent.name)
        if cache.parent.name == ".uv-cache":
            raise PermissionError(cache)

    sandbox._hand_over_if_anothers = failing

    with caplog.at_level("WARNING"):
        await sandbox._before_exec(handle)

    assert tried == [".uv-cache", ".pnpm-store"]
    (line,) = [r.getMessage() for r in caplog.records if "cannot hand the cache" in r.getMessage()]
    assert ".uv-cache" in line


async def test_the_step_before_exec_leaves_an_unknown_sandbox_to_exec(tmp_path) -> None:
    """Saying "no such sandbox" is `_exec_argv`'s; this step must not raise a
    KeyError in front of it."""
    sandbox, chowns = _handover_sandbox(tmp_path, os.getuid() + 1)

    await sandbox._before_exec(SandboxHandle(id="never-created"))

    assert chowns == []


async def test_two_handovers_of_one_cache_do_not_run_at_once(tmp_path) -> None:
    """Off the loop, two hand-overs of ONE cache can overlap — two sandboxes of
    an item, or a walk still running for a sandbox that was just killed. Each
    chowns to its own uid, and whichever finishes last leaves the first level
    its own over deeper entries that are the other's: exactly what the
    first-level check cannot see (review round 4: 38 of 40 concurrent trials
    ended mixed, 0 of 40 serial). So one at a time per cache, as it was when
    the loop itself serialized them."""
    import threading

    sandbox, _chowns = _handover_sandbox(tmp_path, os.getuid() + 1)
    cache = tmp_path / "sb" / ".uv-cache" / "item-a"
    (cache / "d").mkdir(parents=True)
    (cache / "d" / "x").write_text("x")
    first_inside, release = threading.Event(), threading.Event()
    seen: list[int] = []

    def runner(path: Path, owner: int) -> None:
        seen.append(owner)
        if owner == 1:
            first_inside.set()
            assert release.wait(5)

    sandbox._chown_runner = runner
    one = threading.Thread(target=sandbox._hand_over_if_anothers, args=(cache, 1))
    two = threading.Thread(target=sandbox._hand_over_if_anothers, args=(cache, 2))
    one.start()
    assert first_inside.wait(5)
    two.start()
    two.join(0.3)  # long enough for an unserialized walk to have run

    overlapped = 2 in seen
    release.set()
    one.join(5)
    two.join(5)

    assert not overlapped, "the second walk ran while the first was inside the cache"
    assert seen == sorted(seen), f"and afterwards it runs whole: {seen}"
    assert 2 in seen
