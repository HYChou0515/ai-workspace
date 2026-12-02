"""Real-rsync exercise of NfsArchive (#492).

Skipped unless `rsync` is on PATH; tagged `integration` so it stays out of the
unit CI (the seamed unit tests in test_nfs_archive.py cover the logic). Proves
the actual command persists + restores a tree and that `--delete` reconciles
removals — the property #492 depends on.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from sandbox_host.nfs_archive import NfsArchive

pytestmark = pytest.mark.integration

_HAS_RSYNC = shutil.which("rsync") is not None
skip_no_rsync = pytest.mark.skipif(not _HAS_RSYNC, reason="rsync not installed")


@skip_no_rsync
async def test_persist_then_restore_roundtrips_a_tree(tmp_path: Path):
    ws = tmp_path / "ws"
    (ws / "sub").mkdir(parents=True)
    (ws / "a.txt").write_bytes(b"alpha")
    (ws / "sub" / "b.txt").write_bytes(b"beta")

    archive = NfsArchive(tmp_path / "nfs")
    await archive.persist("item-1", ws, delete=True)

    out = tmp_path / "restored"
    restored = await archive.restore("item-1", out)
    assert restored is True
    assert (out / "a.txt").read_bytes() == b"alpha"
    assert (out / "sub" / "b.txt").read_bytes() == b"beta"


@skip_no_rsync
async def test_persist_with_delete_reconciles_a_removal(tmp_path: Path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "keep").write_bytes(b"k")
    (ws / "gone").write_bytes(b"g")
    archive = NfsArchive(tmp_path / "nfs")
    await archive.persist("item-1", ws, delete=True)
    assert (tmp_path / "nfs" / "item-1" / "gone").exists()

    # Remove a file locally, persist with --delete ⇒ archive drops it too.
    (ws / "gone").unlink()
    await archive.persist("item-1", ws, delete=True)
    assert (tmp_path / "nfs" / "item-1" / "keep").exists()
    assert not (tmp_path / "nfs" / "item-1" / "gone").exists()


@skip_no_rsync
async def test_upload_only_persist_does_not_delete(tmp_path: Path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "f").write_bytes(b"1")
    archive = NfsArchive(tmp_path / "nfs")
    await archive.persist("item-1", ws, delete=True)
    # A mid-turn checkpoint (delete=False): a locally-removed file stays in the
    # archive (additive-only — never wrongly drops durable data).
    (ws / "f").unlink()
    await archive.persist("item-1", ws, delete=False)
    assert (tmp_path / "nfs" / "item-1" / "f").exists()


@skip_no_rsync
async def test_a_workspace_restored_from_the_pack_costs_the_next_persist_nothing(tmp_path: Path):
    """docs/plan-archive-pack.md, with rsync as its own oracle. rsync decides
    what to send by size and mtime; if the tar round trip moved an mtime, the
    first persist after a pack restore would re-send the whole tree to NFS —
    the cost moved, not saved."""
    import os
    import subprocess

    ws = tmp_path / "ws"
    for a in range(20):
        d = ws / f"d{a}"
        d.mkdir(parents=True)
        for b in range(10):
            f = d / f"f{b}.txt"
            f.write_bytes(f"{a}-{b}".encode())
            # Years back: rsync compares mtimes to the SECOND, and this whole
            # test runs inside one — an extract that stamped "now" on every
            # file would still compare equal and the oracle would see nothing.
            os.utime(f, (1_600_000_000, 1_600_000_000))

    archive = NfsArchive(tmp_path / "nfs")
    await archive.persist("item-1", ws, delete=True)
    await archive.pack("item-1", ws)
    assert list((tmp_path / "nfs").glob("item-1.pack.*.tar")), "no pack was made"

    out = tmp_path / "restored"
    assert await archive.restore("item-1", out) is True

    sent = subprocess.run(
        ["rsync", "-rlptD", "--dry-run", "-i", f"{out}/", f"{tmp_path / 'nfs' / 'item-1'}/"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    files = [line for line in sent.splitlines() if line[:2] in (">f", "<f")]
    assert files == [], f"rsync would re-send {len(files)} files after a pack restore"


def _workspace_with_environments(ws: Path) -> None:
    """A workspace holding environments at the top and nested, and look-alikes
    that are the user's files and must stay (docs/plan-host-persist-stamp.md P8)."""
    for rel in (
        "app.py",
        "node_modules/a/index.js",
        "web/node_modules/b/index.js",
        ".venv/lib/site.py",
        "sub/.venv/bin/python",
        "docs/node_modules.md",
        "my_node_modules/keep.js",
        ".venvrc",
    ):
        (ws / rel).parent.mkdir(parents=True, exist_ok=True)
        (ws / rel).write_text("x")


_USERS = {"app.py", "docs/node_modules.md", "my_node_modules/keep.js", ".venvrc"}


def _files(root: Path) -> set[str]:
    return {str(p.relative_to(root)) for p in root.rglob("*") if p.is_file()}


@skip_no_rsync
async def test_an_environment_never_reaches_the_archive(tmp_path: Path):
    """Environments are rebuilt from the lockfile in every new sandbox. Restored,
    a pnpm `node_modules` names a store the new sandbox does not have, and pnpm
    refuses to proceed (`ERR_PNPM_ABORTED_REMOVE_MODULES_DIR_NO_TTY`)."""
    ws = tmp_path / "ws"
    _workspace_with_environments(ws)
    archive = NfsArchive(tmp_path / "nfs")

    await archive.persist("item-1", ws, delete=False)

    assert _files(tmp_path / "nfs" / "item-1") == _USERS


@skip_no_rsync
async def test_the_first_reconcile_clears_environments_an_old_archive_holds(tmp_path: Path):
    """Archives written before P8 hold environments. The next reconcile is the
    migration: no script, no operator step."""
    ws = tmp_path / "ws"
    _workspace_with_environments(ws)
    old = tmp_path / "nfs" / "item-1"
    shutil.copytree(ws, old)  # what the host wrote before P8: everything

    await NfsArchive(tmp_path / "nfs").persist("item-1", ws, delete=True)

    assert _files(old) == _USERS


@skip_no_rsync
async def test_a_restore_from_an_old_archive_brings_no_environment_back(tmp_path: Path):
    """The first reopen after the deploy restores an archive no reconcile has
    cleaned yet. A `node_modules` coming back here is exactly the pnpm failure."""
    ws = tmp_path / "ws"
    _workspace_with_environments(ws)
    shutil.copytree(ws, tmp_path / "nfs" / "item-1")

    out = tmp_path / "new-sandbox"
    assert await NfsArchive(tmp_path / "nfs").restore("item-1", out)

    assert _files(out) == _USERS


@skip_no_rsync
async def test_a_reopen_from_the_pack_brings_no_environment_back(tmp_path: Path):
    """The pack is tarred from the LIVE dir, which has its environments. A reopen
    from it skips rsync entirely, so the tar must leave out what rsync does."""
    ws = tmp_path / "ws"
    _workspace_with_environments(ws)
    archive = NfsArchive(tmp_path / "nfs")
    await archive.persist("item-1", ws, delete=True)
    assert await archive.pack("item-1", ws)

    out = tmp_path / "new-sandbox"
    assert await archive.restore("item-1", out)

    assert _files(out) == _USERS


@skip_no_rsync
async def test_a_reopen_from_a_pack_made_before_p8_brings_no_environment_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """An item reaped BEFORE the deploy holds a pack an old host tarred with its
    environments in it, and that pack stays current until the next persist —
    which a reaped item has not had. So the first reopen after the deploy reads
    exactly that pack (review round 1)."""
    import sandbox_host.nfs_archive as nfs_archive

    ws = tmp_path / "ws"
    _workspace_with_environments(ws)
    archive = NfsArchive(tmp_path / "nfs")
    monkeypatch.setattr(nfs_archive, "_EXCLUDE", [])  # the host before P8
    await archive.persist("item-1", ws, delete=True)
    assert await archive.pack("item-1", ws)
    monkeypatch.undo()

    out = tmp_path / "new-sandbox"
    assert await archive.restore("item-1", out)

    assert _files(out) == _USERS
