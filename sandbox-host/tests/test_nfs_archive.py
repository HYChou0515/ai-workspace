"""NfsArchive — the #492 host-side rsync bridge between a sandbox's local
working dir and the durable NFS archive.

The whole point of doing this host-side is that the bulk copy is local-disk↔NFS
and never touches the app↔host network (so it can't hang the way the old
per-file HTTP mirror did). These unit tests pin the rsync command construction
and the archive semantics with an injected runner; a real-rsync exercise lives
in the integration test.
"""

from __future__ import annotations

import json
import socket
from datetime import UTC, datetime
from pathlib import Path

import pytest

from sandbox_host.nfs_archive import NfsArchive, RsyncError


class _FakeRunner:
    """Captures the argv each call would run; returns success by default."""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []
        self.rc = 0
        self.stderr = b""

    async def __call__(self, argv: list[str]) -> tuple[int, bytes]:
        self.calls.append(argv)
        return self.rc, self.stderr


@pytest.fixture
def runner() -> _FakeRunner:
    return _FakeRunner()


@pytest.fixture
def archive(tmp_path: Path, runner: _FakeRunner) -> NfsArchive:
    return NfsArchive(tmp_path / "nfs", runner=runner)


async def test_persist_builds_upload_only_rsync(
    archive: NfsArchive, runner: _FakeRunner, tmp_path: Path
):
    ws = tmp_path / "ws"
    ws.mkdir()
    await archive.persist("item-1", ws, delete=False)
    (argv,) = runner.calls
    assert argv[0] == "rsync"
    assert "-rlptD" in argv  # perms/times but NOT owner/group (root_squash-safe)
    assert "--delete" not in argv
    # trailing slashes: copy the CONTENTS of ws into the item dir
    assert argv[-2].endswith("/") and argv[-1].endswith("/")
    assert argv[-2] == f"{ws}/"


async def test_persist_with_delete_reconciles(
    archive: NfsArchive, runner: _FakeRunner, tmp_path: Path
):
    ws = tmp_path / "ws"
    ws.mkdir()
    await archive.persist("item-1", ws, delete=True)
    (argv,) = runner.calls
    assert "--delete" in argv


async def test_persist_delete_refuses_to_wipe_archive_from_an_empty_source(
    archive: NfsArchive, runner: _FakeRunner, tmp_path: Path
):
    """#492 safety valve: an EMPTY source over a NON-empty archive must NOT run
    `--delete` (that would wipe durable data — a silently-failed / half restore is
    indistinguishable from a real empty here). Downgrade to additive."""
    archived = tmp_path / "nfs" / "item-1"
    archived.mkdir(parents=True)
    (archived / "precious.txt").write_text("hours of work")  # non-empty archive
    empty_ws = tmp_path / "ws"
    empty_ws.mkdir()  # empty source (e.g. a restore that copied nothing)
    await archive.persist("item-1", empty_ws, delete=True)
    (argv,) = runner.calls
    assert "--delete" not in argv  # the destructive reconcile was refused


async def test_a_refused_reconcile_says_so(archive: NfsArchive, tmp_path: Path, caplog):
    """The valve keeps the archive, so the user's deletions never reach it — and
    the write-back still succeeds. Without a line, "I deleted that file and it
    came back" has nothing to point at."""
    archived = tmp_path / "nfs" / "item-1"
    archived.mkdir(parents=True)
    (archived / "precious.txt").write_text("hours of work")
    empty_ws = tmp_path / "ws"
    empty_ws.mkdir()
    with caplog.at_level("WARNING"):
        await archive.persist("item-1", empty_ws, delete=True, writer="rid-1")
    (line,) = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    assert "item-1" in line and "rid-1" in line and "empty" in line


@pytest.mark.parametrize("delete", [True, False])
async def test_an_ordinary_persist_says_nothing(
    archive: NfsArchive, tmp_path: Path, caplog, delete: bool
):
    (tmp_path / "nfs" / "item-1").mkdir(parents=True)
    (tmp_path / "nfs" / "item-1" / "old.txt").write_text("x")
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "new.txt").write_text("y")
    with caplog.at_level("WARNING"):
        await archive.persist("item-1", ws, delete=delete, writer="rid-1")
    assert [r for r in caplog.records if r.levelname == "WARNING"] == []


async def test_persist_delete_still_reconciles_from_a_non_empty_source(
    archive: NfsArchive, runner: _FakeRunner, tmp_path: Path
):
    """The guard only fires on an EMPTY source — a normal non-empty workspace
    still reconciles deletions (removing one file among many is legitimate)."""
    (tmp_path / "nfs" / "item-1").mkdir(parents=True)
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "keep.txt").write_text("x")  # non-empty source
    await archive.persist("item-1", ws, delete=True)
    (argv,) = runner.calls
    assert "--delete" in argv


async def test_a_successful_persist_leaves_a_stamp_beside_the_tree(
    archive: NfsArchive, tmp_path: Path
):
    """What an operator reads to tell WHEN the archive was last written and BY
    WHOM — the host logs nothing on success, so without it a stale archive and a
    current one look the same. Beside the tree, never in it: a file in the tree
    would be restored into the user's workspace and deleted by the next
    reconcile."""
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "a.txt").write_text("x")
    before = datetime.now(UTC)
    await archive.persist("item-1", ws, delete=True, writer="rid-1")
    stamp = json.loads((tmp_path / "nfs" / "item-1.persisted").read_text())
    assert stamp["rid"] == "rid-1"
    assert stamp["pod"] == socket.gethostname()
    assert stamp["delete"] is True
    assert stamp["reconciled"] is True
    assert stamp["gen"] == (tmp_path / "nfs" / "item-1.gen").read_text().strip()
    assert before <= datetime.fromisoformat(stamp["ts"]) <= datetime.now(UTC)
    assert not (tmp_path / "nfs" / "item-1" / "item-1.persisted").exists()


async def test_a_failed_persist_leaves_the_last_successful_stamp(
    archive: NfsArchive, runner: _FakeRunner, tmp_path: Path
):
    """The stamp answers "when did a write-back last SUCCEED". A failed rsync
    moved the generation already, so a stamp written on attempt would report a
    current archive that is not."""
    ws = tmp_path / "ws"
    ws.mkdir()
    await archive.persist("item-1", ws, delete=False, writer="rid-1")
    stamp_path = tmp_path / "nfs" / "item-1.persisted"
    first = stamp_path.read_text()
    runner.rc = 23
    with pytest.raises(RsyncError):
        await archive.persist("item-1", ws, delete=False, writer="rid-2")
    assert stamp_path.read_text() == first


async def test_persist_delete_reconciles_a_fresh_empty_item(
    archive: NfsArchive, runner: _FakeRunner, tmp_path: Path
):
    """Empty source AND empty/absent archive ⇒ nothing to protect, so `--delete`
    still passes (a genuinely brand-new empty item)."""
    ws = tmp_path / "ws"
    ws.mkdir()  # empty source, archive dir does not exist yet
    await archive.persist("fresh", ws, delete=True)
    (argv,) = runner.calls
    assert "--delete" in argv


async def test_persist_creates_the_item_dir(archive: NfsArchive, tmp_path: Path):
    ws = tmp_path / "ws"
    ws.mkdir()
    await archive.persist("item-1", ws, delete=False)
    assert (tmp_path / "nfs" / "item-1").is_dir()


async def test_persist_never_preserves_ownership(
    archive: NfsArchive, runner: _FakeRunner, tmp_path: Path
):
    ws = tmp_path / "ws"
    ws.mkdir()
    await archive.persist("item-1", ws, delete=True)
    (argv,) = runner.calls
    # -o / -g (or -a which implies them) would fail under NFS root_squash — must
    # be absent (Q3: archive is ownership-free; the host chowns on restore).
    assert "-a" not in argv
    assert "-o" not in argv
    assert "-g" not in argv


async def test_restore_builds_download_rsync_when_archive_exists(
    archive: NfsArchive, runner: _FakeRunner, tmp_path: Path
):
    (tmp_path / "nfs" / "item-1").mkdir(parents=True)
    ws = tmp_path / "ws"
    restored = await archive.restore("item-1", ws)
    assert restored is True
    (argv,) = runner.calls
    assert argv[0] == "rsync"
    assert argv[-2] == f"{tmp_path / 'nfs' / 'item-1'}/"
    assert argv[-1] == f"{ws}/"
    assert ws.is_dir()  # target created


# P8 at the argv level, for CI: the real-rsync tests that prove these flags DO
# what they claim are integration tests (test_nfs_archive_integration.py).
_EXCLUDES = {"--exclude=node_modules", "--exclude=.venv"}


@pytest.mark.parametrize("delete", [True, False])
async def test_no_persist_writes_an_environment(
    archive: NfsArchive, runner: _FakeRunner, tmp_path: Path, delete: bool
):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "a.txt").write_text("x")
    await archive.persist("item-1", ws, delete=delete)
    (argv,) = runner.calls
    assert set(argv) >= _EXCLUDES
    # Only a reconcile clears what an old archive holds: `--delete-excluded`
    # implies `--delete`, so an additive checkpoint must never carry it.
    assert ("--delete-excluded" in argv) is delete


async def test_a_refused_reconcile_clears_nothing(
    archive: NfsArchive, runner: _FakeRunner, tmp_path: Path
):
    """The empty-source valve keeps the archive whole; `--delete-excluded` would
    take part of it anyway."""
    (tmp_path / "nfs" / "item-1").mkdir(parents=True)
    (tmp_path / "nfs" / "item-1" / "precious.txt").write_text("x")
    empty = tmp_path / "ws"
    empty.mkdir()
    await archive.persist("item-1", empty, delete=True)
    (argv,) = runner.calls
    assert "--delete" not in argv and "--delete-excluded" not in argv


async def test_a_restore_brings_no_environment_back(
    archive: NfsArchive, runner: _FakeRunner, tmp_path: Path
):
    (tmp_path / "nfs" / "item-1").mkdir(parents=True)
    await archive.restore("item-1", tmp_path / "ws")
    (argv,) = runner.calls
    assert set(argv) >= _EXCLUDES


async def test_restore_is_a_noop_when_nothing_archived(
    archive: NfsArchive, runner: _FakeRunner, tmp_path: Path
):
    """A brand-new item with no archive yet ⇒ nothing to restore, no rsync."""
    restored = await archive.restore("fresh-item", tmp_path / "ws")
    assert restored is False
    assert runner.calls == []


async def test_rsync_failure_raises(archive: NfsArchive, runner: _FakeRunner, tmp_path: Path):
    ws = tmp_path / "ws"
    ws.mkdir()
    runner.rc = 23
    runner.stderr = b"rsync: permission denied"
    with pytest.raises(RsyncError) as ei:
        await archive.persist("item-1", ws, delete=False)
    assert "23" in str(ei.value)


@pytest.mark.parametrize("bad", ["../evil", "a/b", "..", "", "/abs"])
async def test_rejects_unsafe_item_id(archive: NfsArchive, tmp_path: Path, bad: str):
    ws = tmp_path / "ws"
    ws.mkdir()
    with pytest.raises(ValueError):
        await archive.persist(bad, ws, delete=False)


async def test_default_runner_runs_real_subprocess(tmp_path: Path):
    """The unseamed archive shells out for real — cover the default runner with a
    trivially-succeeding command by pointing `rsync` at `true`."""
    ws = tmp_path / "ws"
    ws.mkdir()
    archive = NfsArchive(tmp_path / "nfs", rsync="true")
    await archive.persist("item-1", ws, delete=False)  # `true` ignores args, rc 0


async def test_default_runner_raises_on_failure(tmp_path: Path):
    ws = tmp_path / "ws"
    ws.mkdir()
    archive = NfsArchive(tmp_path / "nfs", rsync="false")  # always rc 1
    with pytest.raises(RsyncError):
        await archive.persist("item-1", ws, delete=False)


@pytest.mark.parametrize("env", ["node_modules", ".venv"])
async def test_a_source_holding_only_an_environment_is_empty_to_the_valve(
    archive: NfsArchive, runner: _FakeRunner, tmp_path: Path, env: str
):
    """The archive never takes the environments (P8), so a working dir holding
    only `.venv` transfers nothing — and `--delete` would then empty the archive.
    To the #492 valve that source is as empty as an empty one (review round 3:
    a silently-empty restore followed by `uv venv` wiped the archive)."""
    archived = tmp_path / "nfs" / "item-1"
    archived.mkdir(parents=True)
    (archived / "precious.txt").write_text("hours of work")
    ws = tmp_path / "ws"
    (ws / env / "bin").mkdir(parents=True)
    await archive.persist("item-1", ws, delete=True)
    (argv,) = runner.calls
    assert "--delete" not in argv
