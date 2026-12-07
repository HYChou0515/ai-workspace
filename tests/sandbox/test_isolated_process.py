"""IsolatedProcessSandbox — unit tests (#345), non-root, no real isolation.

Every privileged operation is seamed so it runs as the dev user: the uid is
DERIVED from the item id, but the fixture pins ``uid_base=getuid`` + ``uid_range=1``
so the derivation collapses to the test's own uid (``chown`` to self works
non-root); cgroup writes target an injected tmp dir (identical plain-file writes);
and the one system-binary boundary (``setfacl``) is captured instead of shelled
out. Real privilege-drop / cgroup enforcement lives in the root-gated integration
test (``test_isolated_process_integration.py``).
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from workspace_app.sandbox.isolated_process import (
    IsolatedProcessSandbox,
    _acl_argv,
    _CgroupManager,
    _cpu_max,
    _derive_uid,
    _detect_cgroup_root,
    _has_cap_setuid,
    _parse_size,
    _read_cap_eff,
    _run_chown,
    _run_setfacl,
    _setpriv_cgroup_argv,
    isolation_supported,
)
from workspace_app.sandbox.protocol import (
    EnforcedLimits,
    SandboxHandle,
    SandboxNotFound,
    SandboxSpec,
)


@pytest.fixture
def isolated(tmp_path):
    """A sandbox whose derived uid collapses to the test's own uid (uid_range=1 ⇒
    hash%1==0 ⇒ uid==uid_base==getuid, so `chown` is a non-root no-op), whose
    cgroup root is a tmp tree, and whose ACL application is captured."""
    calls: list[list[str]] = []
    chowns: list[tuple[Path, int]] = []
    sb = IsolatedProcessSandbox(
        root_dir=tmp_path / "sb",
        cgroup_root=tmp_path / "cg",
        uid_base=os.getuid(),
        uid_range=1,
        memory_max="64M",
        cpu_cores=0.5,
        pids_max=64,
        acl_runner=calls.append,
        chown_runner=lambda p, u: chowns.append((p, u)),
    )
    sb.acl_calls = calls  # ty: ignore[unresolved-attribute]
    sb.chown_calls = chowns  # ty: ignore[unresolved-attribute]
    return sb


# ---- pure helpers ----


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


def test_derive_uid_is_stable_and_in_range():
    a = _derive_uid("item-1", uid_base=1_000_000, uid_range=2_000_000_000)
    again = _derive_uid("item-1", uid_base=1_000_000, uid_range=2_000_000_000)
    other = _derive_uid("item-2", uid_base=1_000_000, uid_range=2_000_000_000)
    assert a == again  # pure function of the id → same uid on every pod
    assert a != other  # different items → (almost surely) different uids
    assert 1_000_000 <= a < 1_000_000 + 2_000_000_000


def test_derive_uid_collapses_to_base_when_range_one():
    # uid_range=1 ⇒ hash % 1 == 0 ⇒ uid == uid_base (the non-root test trick).
    assert _derive_uid("anything", uid_base=4321, uid_range=1) == 4321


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
    assert argv[:3] == ["sh", "-c", 'echo $$ > /cg/h1/cgroup.procs; exec "$@"']
    assert "setpriv" in argv
    assert "--reuid=100" in argv and "--regid=100" in argv
    assert "--clear-groups" in argv
    assert argv[-3:] == ["python3", "-c", "print(1)"]


# ---- capability / support detection ----


@pytest.mark.parametrize(
    ("cap_eff", "expected"),
    [
        ("00000000000000ff", True),  # low 8 bits set ⇒ includes CAP_SETUID (bit 7)
        ("0000000000000080", True),  # exactly CAP_SETUID
        ("000000000000007f", False),  # bits 0-6 only, NOT bit 7
        ("not-hex", False),  # malformed ⇒ fail closed
    ],
)
def test_has_cap_setuid(cap_eff: str, expected: bool):
    assert _has_cap_setuid(cap_eff) is expected


def test_isolation_supported_no_cap(monkeypatch):
    monkeypatch.setattr(os, "geteuid", lambda: 1000)
    monkeypatch.setattr("workspace_app.sandbox.isolated_process._read_cap_eff", lambda: "0")
    ok, reason = isolation_supported(None)
    assert ok is False and "CAP_SETUID" in reason


def test_isolation_supported_no_cgroup_root(monkeypatch):
    monkeypatch.setattr(os, "geteuid", lambda: 0)  # root ⇒ cap check passes
    monkeypatch.setattr("workspace_app.sandbox.isolated_process._detect_cgroup_root", lambda: None)
    ok, reason = isolation_supported(None)
    assert ok is False and "cgroup" in reason


def test_isolation_supported_cgroup_not_writable(monkeypatch, tmp_path):
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    ok, reason = isolation_supported(str(tmp_path / "does-not-exist"))
    assert ok is False and "writable" in reason


def test_isolation_supported_ok(monkeypatch, tmp_path):
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    ok, reason = isolation_supported(str(tmp_path))  # a real writable dir
    assert ok is True and reason == "ok"


def test_read_cap_eff_returns_a_hex_string():
    # On Linux this reads the real CapEff; the value is host-dependent but must be
    # parseable hex (covers the found-line branch).
    assert int(_read_cap_eff(), 16) >= 0


def test_read_cap_eff_defaults_to_zero_when_unreadable(monkeypatch):
    def _boom(self, *a, **k):
        raise OSError("no /proc")

    monkeypatch.setattr(Path, "read_text", _boom)
    assert _read_cap_eff() == "0"


def test_read_cap_eff_defaults_to_zero_when_no_capeff_line(monkeypatch):
    # A status file without a CapEff: line ⇒ the loop falls through to "0".
    monkeypatch.setattr(Path, "read_text", lambda self, *a, **k: "Name:\tpython\nPid:\t1\n")
    assert _read_cap_eff() == "0"


def test_detect_cgroup_root_when_present_or_absent():
    # Either the host has a v2 root (a Path) or it doesn't (None) — both are valid
    # and exercise the predicate without assuming the test box's layout.
    result = _detect_cgroup_root()
    assert result is None or isinstance(result, Path)


# ---- cgroup manager ----


def test_cgroup_manager_writes_limits_then_removes(tmp_path):
    mgr = _CgroupManager(tmp_path, memory_max="512M", cpu_cores=1.0, pids_max=256)
    cg = mgr.create("handle-1")
    assert (cg / "memory.max").read_text() == str(512 * 1024 * 1024)
    assert (cg / "cpu.max").read_text() == "100000 100000"
    assert (cg / "pids.max").read_text() == "256"

    mgr.remove(cg)
    assert (cg / "cgroup.kill").read_text() == "1"


def test_cgroup_manager_create_is_idempotent(tmp_path):
    # #345: a re-create on the same pod (item whose local session was dropped but
    # whose shared dir stayed live) must re-attach, not raise.
    mgr = _CgroupManager(tmp_path, memory_max="64M", cpu_cores=1.0, pids_max=64)
    cg1 = mgr.create("h")
    cg2 = mgr.create("h")  # again — no FileExistsError
    assert cg1 == cg2
    assert (cg2 / "memory.max").read_text() == str(64 * 1024 * 1024)


# ---- sandbox lifecycle ----


async def test_create_provisions_workspace_uid_cgroup_and_acl(isolated):
    h = await isolated.create(SandboxSpec(), sandbox_id="item-1")
    ws = isolated._workspace(h)
    st = ws.stat()
    assert st.st_uid == os.getuid()
    assert st.st_mode & 0o777 == 0o700
    cg = isolated._cgroup_root / h.id
    assert (cg / "memory.max").read_text() == str(64 * 1024 * 1024)
    assert (cg / "pids.max").read_text() == "64"
    assert isolated.acl_calls == [_acl_argv(ws, os.getuid())]


async def test_create_provisions_per_sandbox_home_writable_by_uid(isolated):
    """#393: create must provision a per-sandbox `.home` (a workspace sibling,
    in the infra area) owned by the item uid + 0700 — so the dropped uid can
    write the carrier launcher's HOME/caches and a `pip --user` install there,
    isolated from other sandboxes on the pod."""
    h = await isolated.create(SandboxSpec(), sandbox_id="item-1")
    home = isolated._require(h) / ".home"
    st = home.stat()
    assert st.st_uid == os.getuid()
    assert st.st_mode & 0o777 == 0o700


async def test_exec_reprovisions_a_home_it_had_to_rebuild(isolated):
    """When `_ensure_home` has to make the dir at exec time (a sandbox older than
    the dir, or one an older image built), the process making it is the pod's —
    root, or whoever runs the app. The command that follows drops to the item uid
    via `setpriv`, so a plain `mkdir` hands it a HOME it cannot write: the same
    "User installation could not be completed" from the other side. Ownership
    belongs with the guarantee."""
    h = await isolated.create(SandboxSpec(), sandbox_id="item-1")
    home = isolated._require(h) / ".home"
    home.rmdir()  # the state a pre-existing sandbox is in

    isolated._exec_argv(h, ["true"])

    st = home.stat()
    assert st.st_uid == os.getuid()
    assert st.st_mode & 0o777 == 0o700


async def test_exec_takes_back_a_home_that_stopped_belonging_to_the_uid(isolated):
    """The dir can be THERE and still be unusable. Anything that recreates an
    item's tree outside `create` — a host-managed restore, an rsync, a hand fix —
    leaves `.home` owned by whoever ran it, typically root, while the command
    still drops to the sandbox uid. `soffice` then reports the very same "User
    installation could not be completed" as when the dir was missing, which is
    why ownership is reasserted at exec rather than only at create."""
    h = await isolated.create(SandboxSpec(), sandbox_id="item-1")
    home = isolated._require(h) / ".home"
    home.chmod(0o755)  # stand-in for "provisioned by someone else" (uid is the
    # test's own, so a real chown can't be staged without root)

    isolated._exec_argv(h, ["true"])

    st = home.stat()
    assert st.st_uid == os.getuid()
    assert st.st_mode & 0o777 == 0o700


async def test_create_is_idempotent_for_a_shared_item(isolated):
    # Re-creating the same item id re-attaches (no raise) — the shared-dir model.
    h1 = await isolated.create(SandboxSpec(), sandbox_id="item-1")
    h2 = await isolated.create(SandboxSpec(), sandbox_id="item-1")
    assert h1.id == h2.id


async def test_kill_reaps_cgroup_and_removes_dir(isolated):
    h = await isolated.create(SandboxSpec(), sandbox_id="item-1")
    cg = isolated._cgroup_root / h.id
    await isolated.kill(h)
    assert (cg / "cgroup.kill").read_text() == "1"  # reaped
    with pytest.raises(SandboxNotFound):
        isolated._require(h)  # dir gone


async def test_kill_unknown_handle_raises(isolated):
    with pytest.raises(SandboxNotFound):
        await isolated.kill(SandboxHandle(id="never-created"))


async def test_exec_argv_wraps_command_with_isolation(isolated):
    h = await isolated.create(SandboxSpec(), sandbox_id="item-1")
    argv, cwd, env = isolated._exec_argv(h, ["echo", "hi"])
    assert argv[0] == "sh" and "setpriv" in argv
    assert argv[-2:] == ["echo", "hi"]
    assert env["TMPDIR"] == str(cwd)  # per-item tmp, no shared /tmp leak
    assert f"--reuid={isolated._uid_for(h.id)}" in argv


# ---- chown-on-write: app/host-written files must be owned by the item uid (#504) ----


async def test_upload_chowns_file_to_item_uid(isolated):
    h = await isolated.create(SandboxSpec(), sandbox_id="item-1")
    isolated.chown_calls.clear()  # ignore provisioning chowns; assert only this write's
    await isolated.upload(h, b"data", "brief.md")
    ws = isolated._workspace(h)
    uid = isolated._uid_for(h.id)
    assert (ws / "brief.md", uid) in isolated.chown_calls


async def test_upload_file_chowns_file_to_item_uid(isolated, tmp_path):
    src = tmp_path / "src.bin"
    src.write_bytes(b"payload")  # the staged restore/upload source
    h = await isolated.create(SandboxSpec(), sandbox_id="item-1")
    isolated.chown_calls.clear()
    await isolated.upload_file(h, src, "data/out.bin")
    ws = isolated._workspace(h)
    uid = isolated._uid_for(h.id)
    assert (ws / "data/out.bin", uid) in isolated.chown_calls


async def test_mkdir_chowns_dir_to_item_uid(isolated):
    h = await isolated.create(SandboxSpec(), sandbox_id="item-1")
    isolated.chown_calls.clear()
    await isolated.mkdir(h, "outputs")
    ws = isolated._workspace(h)
    uid = isolated._uid_for(h.id)
    assert (ws / "outputs", uid) in isolated.chown_calls


async def test_rename_chowns_destination_to_item_uid(isolated):
    h = await isolated.create(SandboxSpec(), sandbox_id="item-1")
    await isolated.upload(h, b"x", "a.txt")
    isolated.chown_calls.clear()
    await isolated.rename(h, "a.txt", "sub/b.txt")
    ws = isolated._workspace(h)
    uid = isolated._uid_for(h.id)
    assert (ws / "sub/b.txt", uid) in isolated.chown_calls


async def test_own_chowns_the_whole_created_parent_chain(isolated):
    # A nested write must leave EVERY new ancestor uid-owned, not just the leaf —
    # a mid-chain root-owned dir still breaks git / rmdir.
    h = await isolated.create(SandboxSpec(), sandbox_id="item-1")
    isolated.chown_calls.clear()
    await isolated.upload(h, b"x", "a/b/c.txt")
    ws = isolated._workspace(h)
    owned = {p for p, _ in isolated.chown_calls}
    assert {ws / "a", ws / "a/b", ws / "a/b/c.txt"} <= owned
    # never chown above the workspace root (infra siblings / shared root)
    assert all(p == ws or ws in p.parents for p, _ in isolated.chown_calls)


async def test_own_never_chowns_a_path_outside_the_workspace(isolated, tmp_path):
    # Defensive: a target that isn't under the workspace (a path-escape) must
    # chown NOTHING — never the infra siblings or anything above the ws root.
    h = await isolated.create(SandboxSpec(), sandbox_id="item-1")
    isolated.chown_calls.clear()
    isolated._own(h, tmp_path / "elsewhere")
    assert isolated.chown_calls == []


# ---- the system-binary boundary ----


def test_run_setfacl_invokes_subprocess():
    _run_setfacl(["true"])
    with pytest.raises(subprocess.CalledProcessError):
        _run_setfacl(["false"])


def test_constructs_default_acl_runner(tmp_path):
    sb = IsolatedProcessSandbox(root_dir=tmp_path / "s", cgroup_root=tmp_path / "c")
    assert sb._acl_runner is _run_setfacl


def test_run_chown_calls_oschown_with_uid_and_unchanged_gid(monkeypatch, tmp_path):
    calls: list[tuple[Path, int, int, bool]] = []

    def record(p, u, g, *, follow_symlinks=True):
        calls.append((p, u, g, follow_symlinks))

    monkeypatch.setattr(os, "chown", record)
    _run_chown(tmp_path / "f", 4321)
    # gid -1 = leave as-is; follow_symlinks=False: the path is in a USER's
    # workspace, so it may be a link they made.
    assert calls == [(tmp_path / "f", 4321, -1, False)]


async def test_renaming_a_symlink_never_chowns_what_it_points_at(tmp_path, monkeypatch):
    # The chown runs with CAP_CHOWN. A user who renames `x -> /etc/passwd` must
    # not get /etc/passwd handed to their item uid.
    sb = IsolatedProcessSandbox(
        root_dir=tmp_path / "sb",
        cgroup_root=tmp_path / "cg",
        uid_base=os.getuid(),
        uid_range=1,
        acl_runner=lambda argv: None,
    )
    h = await sb.create(SandboxSpec(), sandbox_id="item-1")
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
    await sb.rename(h, "x", "y")
    assert followed == []


def test_constructs_default_chown_runner(tmp_path):
    sb = IsolatedProcessSandbox(root_dir=tmp_path / "s", cgroup_root=tmp_path / "c")
    assert sb._chown_runner is _run_chown


# ---- what this backend will actually enforce ----


async def test_it_reports_the_ceiling_it_really_applies_when_the_spec_states_nothing(isolated):
    """A spec stating nothing is NOT free.

    `None` means "the backend applies whatever it was configured with" — and
    this one does, at provision time, in `cpu.max` / `memory.max`. The
    per-person tally used to read the SPEC, so an App that declared nothing was
    charged zero for a sandbox that genuinely held a core: `/my-resources`
    showed "CPU 0" beside a live environment."""
    assert await isolated.effective_limits(SandboxSpec()) == EnforcedLimits(
        cpu_cores=0.5, memory_bytes=64 * 1024**2
    )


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
    assert venv.stat().st_uid == isolated._uid_for(h.id), "and cannot fill one it does not own"
    # The mode is what gives this test teeth. The fixture pins the derived uid
    # to the caller's own (uid_range=1), so `st_uid` is satisfied by the
    # directory's natural owner whether or not the chown ever happened —
    # deleting the whole of `_own_privately` left this file green. 0700 is the
    # observable half, and it is also the point: nobody else may read it.
    assert venv.stat().st_mode & 0o777 == 0o700, "and no other item may read it"
    assert not any(venv.iterdir()), "uv refuses a target dir holding anything else"


async def test_uvs_download_cache_is_named_for_every_exec(isolated) -> None:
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
    assert cache.stat().st_uid == isolated._uid_for(h.id), "and the filler must own it"
    assert cache.stat().st_mode & 0o777 == 0o700, "and no other item may read it"


async def test_a_dead_sandbox_does_not_de_own_this_backends_cache(isolated) -> None:
    """This backend has no next tenant to protect the cache from.

    The host's `IsolatedProcessSandbox` allocates uids from a pool and frees
    them on kill, so a cache left owned by a dead sandbox's uid is a cache the
    NEXT holder of that uid can read — and it hands ownership back for exactly
    that reason. THIS one derives the uid as `uid_base + xxhash(item_id) %
    uid_range`: a pure function of the item, the same on every pod, never freed.

    So handing it back here would buy nothing, and it is not free. On a #345
    shared root the item's dirs are siblings every replica writes to, and
    de-owning a cache another live sandbox for the same item is filling breaks
    its `uv sync` with EACCES. An override shipped here anyway, its docstring
    asserting that this backend pools uids — the opposite of what the class
    docstring says twelve methods above it.
    """
    h = await isolated.create(SandboxSpec())
    _argv, _cwd, env = isolated._exec_argv(h, ["true"])
    cache = Path(env["UV_CACHE_DIR"])
    assert cache.is_dir()

    # Through the OWNERSHIP SEAM, never `st_uid`: the fixture pins the derived
    # uid to the caller's own (uid_range=1 ⇒ hash%1==0), so the directory
    # already has that owner and `st_uid == getuid()` holds whether or not
    # anything happened. That is how the venv-ownership test in this same file
    # was vacuous one round ago.
    released: list[tuple[Path, int]] = []
    isolated._own_privately = lambda path, uid: released.append((path, uid))
    # The positive control, first: the seam IS the one a release would go
    # through, and this recorder does capture it. Without this the assertion
    # below passes just as happily against a misspelt attribute name.
    isolated._own_cache(h, cache)
    assert released == [(cache, isolated._uid_for(h.id))], released
    released.clear()

    await isolated.kill(h)

    assert cache.is_dir(), "the cache outlives the sandbox — that is the whole point"
    assert released == [], (
        f"nothing to hand back to: this backend's uid is a pure function of the item: {released}"
    )


def _handover_sandbox(tmp_path, uid: int):
    """A sandbox whose derived uid is ``uid`` (uid_range=1), recording every
    per-entry chown. `_own_privately` and `_provision` are raw `os.chown`s that
    only work non-root for the caller's own uid, so they are stubbed; the
    handover under test goes through the `chown_runner` seam."""
    chowns: list[tuple[Path, int]] = []
    sb = IsolatedProcessSandbox(
        root_dir=tmp_path / "sb",
        cgroup_root=tmp_path / "cg",
        uid_base=uid,
        uid_range=1,
        acl_runner=lambda argv: None,
        chown_runner=lambda p, u: chowns.append((p, u)),
    )
    sb._own_privately = lambda path, uid: None  # ty: ignore[invalid-assignment]
    sb._provision = lambda workspace, uid: None  # ty: ignore[invalid-assignment]
    return sb, chowns


async def test_a_cache_left_by_another_uid_is_handed_over_whole(tmp_path) -> None:
    """The host twin's P6 fix (docs/plan-host-persist-stamp.md), kept in step.
    Here the uid is a function of the item, so a cache changes owner only when
    `uid_base`/`uid_range` change — and then it is the host's bug exactly:
    owning only the top dir leaves `sdists-v9/.git` the old uid's."""
    uid = os.getuid() + 1
    sb, chowns = _handover_sandbox(tmp_path, uid)
    h = await sb.create(SandboxSpec(), sandbox_id="item-a")
    cache = Path(sb._exec_argv(h, ["true"])[2]["UV_CACHE_DIR"])
    deep = cache / "sdists-v9" / ".git" / "HEAD"
    deep.parent.mkdir(parents=True)
    deep.write_text("ref: refs/heads/main")
    chowns.clear()

    await _env_after_handover(sb, h)

    assert {(deep, uid), (deep.parent, uid), (deep.parent.parent, uid)} <= set(chowns), chowns


async def test_a_cache_already_owned_by_the_uid_is_not_walked(tmp_path) -> None:
    sb, chowns = _handover_sandbox(tmp_path, os.getuid())
    h = await sb.create(SandboxSpec(), sandbox_id="item-a")
    cache = Path(sb._exec_argv(h, ["true"])[2]["UV_CACHE_DIR"])
    (cache / "sdists-v9").mkdir()
    (cache / "sdists-v9" / "x").write_text("x")
    chowns.clear()

    await _env_after_handover(sb, h)

    assert not [p for p, _ in chowns if cache in p.parents], chowns


async def test_the_handover_never_reaches_through_a_link_out_of_the_cache(tmp_path) -> None:
    uid = os.getuid() + 1
    sb, chowns = _handover_sandbox(tmp_path, uid)
    h = await sb.create(SandboxSpec(), sandbox_id="item-a")
    cache = Path(sb._exec_argv(h, ["true"])[2]["UV_CACHE_DIR"])
    outside = tmp_path / "not-the-cache"
    (outside / "secret").mkdir(parents=True)
    (outside / "secret" / "key").write_text("k")
    (cache / "planted").symlink_to(outside / "secret")
    chowns.clear()

    await _env_after_handover(sb, h)

    touched = [p for p, _ in chowns]
    assert cache / "planted" in touched, "the link itself is the cache's"
    landed = [Path(os.path.realpath(p.parent)) / p.name for p in touched]
    assert not [p for p in landed if outside in p.parents], touched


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
    sb, chowns = _handover_sandbox(tmp_path, uid)
    h = await sb.create(SandboxSpec(), sandbox_id="item-a")
    cache = Path(sb._exec_argv(h, ["true"])[2]["UV_CACHE_DIR"])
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

    await _env_after_handover(sb, h)

    assert not [p for p, _ in chowns if cache in p.parents], chowns


async def test_the_handover_reaches_the_first_level_last(tmp_path) -> None:
    """Whether to hand over is read off the cache's FIRST level, so that level
    must be the last thing changed: a walk cut short — the pod dies, an entry
    vanishes under it — then leaves the first level the OLD uid's, and the next
    exec walks again. Top-down, the first level went first, a cut walk looked
    finished, and the deep entries stayed unusable for good (review round 2)."""
    uid = os.getuid() + 1
    sb, chowns = _handover_sandbox(tmp_path, uid)
    h = await sb.create(SandboxSpec(), sandbox_id="item-a")
    cache = Path(sb._exec_argv(h, ["true"])[2]["UV_CACHE_DIR"])
    (cache / "sdists-v9" / ".git" / "objects").mkdir(parents=True)
    (cache / "sdists-v9" / ".git" / "objects" / "o").write_text("x")
    (cache / "wheels-v5").mkdir()
    chowns.clear()

    await _env_after_handover(sb, h)

    walked = [p for p, _ in chowns if cache in p.parents]
    first_level = [i for i, p in enumerate(walked) if p.parent == cache]
    deeper = [i for i, p in enumerate(walked) if p.parent != cache]
    assert first_level and deeper
    assert max(deeper) < min(first_level), walked


async def test_an_entry_that_vanishes_mid_handover_does_not_stop_it(tmp_path) -> None:
    """A second live sandbox of the item can remove a temp dir while the walk is
    on it. What vanished needs no owner; the rest still does."""
    uid = os.getuid() + 1
    sb, chowns = _handover_sandbox(tmp_path, uid)
    h = await sb.create(SandboxSpec(), sandbox_id="item-a")
    cache = Path(sb._exec_argv(h, ["true"])[2]["UV_CACHE_DIR"])
    (cache / "gone").mkdir()
    (cache / "kept").write_text("x")
    seen: list[Path] = []

    def runner(path: Path, owner: int) -> None:
        if path.name == "gone":
            raise FileNotFoundError(path)
        seen.append(path)

    sb._chown_runner = runner

    await sb._before_exec(h)  # must not raise

    assert cache / "gone" not in seen
    assert cache / "kept" in seen


# --- the hand-over runs off the event loop (review round 3) ---


async def _env_after_handover(sandbox, handle) -> dict[str, str]:
    """What an exec does, in its order: caches handed over, then the command built."""
    await sandbox._before_exec(handle)
    return sandbox._exec_argv(handle, ["true"])[2]


async def test_the_handover_runs_off_the_event_loop(tmp_path) -> None:
    """It walks the item's whole cache. Inside `_exec_argv` that walk ran ON the
    loop, so every turn on the pod stood still for it (review round 3: 0.4 s
    for 20k entries). Rare here — this backend's uid is a function of the
    item, so it takes a `uid_base` / `uid_range` change — and kept in step
    with the host twin, where a pooled uid makes it the common case."""
    import threading

    uid = os.getuid() + 1
    sb, chowns = _handover_sandbox(tmp_path, uid)
    h = await sb.create(SandboxSpec(), sandbox_id="item-a")
    cache = Path(sb._exec_argv(h, ["true"])[2]["UV_CACHE_DIR"])
    (cache / "sdists-v9").mkdir()
    (cache / "sdists-v9" / "x").write_text("x")
    threads: list[int] = []
    sb._chown_runner = lambda p, u: threads.append(threading.get_ident())

    await sb._before_exec(h)

    assert threads, "the cache was another uid's, so it is handed over"
    assert threading.get_ident() not in threads, "and not on the loop's thread"


async def test_building_the_command_never_walks_a_cache(tmp_path, caplog) -> None:
    """`_exec_argv` is synchronous: whatever it does, the loop waits for. A cache
    that is still another uid's when it gets there is NOT walked — this sandbox
    falls back to a cache of its own (slower, as for any cache it cannot
    prepare) and says so."""
    uid = os.getuid() + 1
    sb, chowns = _handover_sandbox(tmp_path, uid)
    h = await sb.create(SandboxSpec(), sandbox_id="item-a")
    cache = Path(sb._exec_argv(h, ["true"])[2]["UV_CACHE_DIR"])
    (cache / "sdists-v9").mkdir()
    (cache / "sdists-v9" / "x").write_text("x")
    chowns.clear()

    with caplog.at_level("WARNING"):
        env = sb._exec_argv(h, ["true"])[2]

    assert not [p for p, _ in chowns if cache in p.parents], chowns
    assert Path(env["UV_CACHE_DIR"]) != cache, "it must not be pointed at files it cannot read"
    assert any("cannot prepare the shared uv cache" in r.getMessage() for r in caplog.records)


async def test_exec_hands_caches_over_before_it_builds_the_command(tmp_path) -> None:
    """The line that applies it: without the step in `exec`, every cache another
    uid left behind is simply never handed over."""
    from workspace_app.sandbox.local_process import LocalProcessSandbox

    order: list[str] = []

    class _Stop(Exception):
        pass

    class _Traced(LocalProcessSandbox):
        async def _before_exec(self, handle) -> None:
            order.append("before")

        def _exec_argv(self, handle, cmd):
            order.append("argv")
            raise _Stop

    sandbox = _Traced(root_dir=tmp_path / "sb")
    handle = await sandbox.create(SandboxSpec())

    with pytest.raises(_Stop):
        await sandbox.exec(handle, ["true"])

    assert order == ["before", "argv"]


async def test_a_handover_that_fails_costs_the_cache_not_the_exec(tmp_path, caplog) -> None:
    """A cache that cannot be handed over is said, and nothing is raised into
    `exec` — `_own_cache` then refuses it and the command runs without."""
    sb, _chowns = _handover_sandbox(tmp_path, os.getuid() + 1)
    h = await sb.create(SandboxSpec(), sandbox_id="item-a")

    def failing(cache: Path, owner: int) -> None:
        raise PermissionError(cache)

    sb._hand_over_if_anothers = failing

    with caplog.at_level("WARNING"):
        await sb._before_exec(h)

    assert any("cannot hand the uv cache" in r.getMessage() for r in caplog.records)


async def test_two_handovers_of_one_cache_do_not_run_at_once(tmp_path) -> None:
    """Off the loop, two hand-overs of ONE cache can overlap — two sandboxes of
    an item, or a walk still running for a sandbox that was just killed. Each
    chowns to its own uid, and whichever finishes last leaves the first level
    its own over deeper entries that are the other's: exactly what the
    first-level check cannot see (review round 4: 38 of 40 concurrent trials
    ended mixed, 0 of 40 serial). So one at a time per cache, as it was when
    the loop itself serialized them."""
    import threading

    sb, _chowns = _handover_sandbox(tmp_path, os.getuid() + 1)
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

    sb._chown_runner = runner
    one = threading.Thread(target=sb._hand_over_if_anothers, args=(cache, 1))
    two = threading.Thread(target=sb._hand_over_if_anothers, args=(cache, 2))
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


async def test_the_step_before_exec_leaves_an_unusable_id_to_exec(tmp_path, caplog) -> None:
    """An id that is not a usable cache name is refused with a ValueError by
    `_cache_key`; `_exec_argv` already degrades on that, so this step must not
    turn it into an exception in front of it."""
    from workspace_app.sandbox.protocol import SandboxHandle

    sb, chowns = _handover_sandbox(tmp_path, os.getuid() + 1)

    with caplog.at_level("WARNING"):
        await sb._before_exec(SandboxHandle(id="../escape"))

    assert chowns == []
    assert any("cannot hand the uv cache" in r.getMessage() for r in caplog.records)
