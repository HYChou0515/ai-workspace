"""The operator's backup checks (docs/plan-host-persist-stamp.md P4).

They run INSIDE a host pod as `python - < script`, stdlib only, so each test
runs the script itself in a subprocess — against a fake host root, a fake NFS
archive and a fake `/sandboxes` endpoint — exactly as an operator would.
"""

from __future__ import annotations

import ast
import http.server
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from sandbox_host.nfs_archive import ENVIRONMENTS, NfsArchive

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
TOKEN = "tk"

# The checks compare trees with a REAL rsync (and the host's archive makes its
# stamp and pack with one), so those tests are integration tests, like
# test_nfs_archive_integration.py; the token and summarize tests run in CI.


def _file(path: Path, text: str, mtime: float) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    os.utime(path, (mtime, mtime))


class _Host:
    """A fake `/sandboxes` that refuses a request without the token header."""

    def __init__(
        self,
        listing: list[dict[str, object]],
        raw: bytes | None = None,
        persist_status: int = 204,
    ) -> None:
        body = raw if raw is not None else json.dumps({"sandboxes": listing}).encode()
        #: Every write-back asked for: (path, JSON body).
        self.posts: list[tuple[str, dict[str, object]]] = []
        posts = self.posts

        class H(http.server.BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802 - the stdlib's name
                sent = self.rfile.read(int(self.headers.get("content-length", 0)))
                if self.headers.get("x-sandbox-host-token") != TOKEN:
                    self.send_response(401)
                    self.end_headers()
                    return
                posts.append((self.path, json.loads(sent)))
                self.send_response(persist_status)
                self.end_headers()

            def do_GET(self) -> None:  # noqa: N802 - the stdlib's name
                if self.headers.get("x-sandbox-host-token") != TOKEN:
                    self.send_response(401)
                    self.end_headers()
                    self.wfile.write(b"Invalid sandbox host token")
                    return
                self.send_response(200)
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args: object) -> None:  # noqa: A002
                pass

        self.server = http.server.HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://localhost:{self.server.server_port}"

    def close(self) -> None:
        self.server.shutdown()


@pytest.fixture
def host() -> Iterator[list[_Host]]:
    made: list[_Host] = []
    yield made
    for h in made:
        h.close()


def _a_moment_later() -> None:
    """Let the clock move past the pack. The check compares a CTIME — which
    nothing can set back, so the test cannot fake it either — against the
    pack's mtime, and filesystems keep these to the second (this one does): a
    change in the same second as the pack is not "after" it. In the field the
    hand edit comes long after the reap. Dating the pack back instead would
    make the persist that preceded it look newer than the pack, which never
    happens — and flags every item."""
    time.sleep(1.1)


def _run_raw(script: str, env: dict[str, str]) -> list[dict[str, object]]:
    out = subprocess.run(
        [sys.executable, "-"],
        input=(SCRIPTS / script).read_text(),
        capture_output=True,
        text=True,
        env={"PATH": os.environ["PATH"], **env},
        check=True,
    )
    return [json.loads(line) for line in out.stdout.splitlines() if line.startswith("{")]


def _run(script: str, env: dict[str, str]) -> list[dict[str, object]]:
    """The rows about sandboxes or errors; a completed check_live run's closing
    `{"pod", "checked"}` row is checked for and dropped."""
    rows = _run_raw(script, env)
    if script == "check_live.py" and not any("error" in r or "status" in r for r in rows):
        assert rows and rows[-1].get("checked") == len(rows) - 1, rows
        rows = rows[:-1]
    return rows


@pytest.mark.integration
@pytest.mark.skipif(shutil.which("rsync") is None, reason="rsync not installed")
def test_check_live_tells_each_sandbox_state_apart(tmp_path: Path, host: list[_Host]):
    root, nfs = tmp_path / "root", tmp_path / "nfs"
    # backed up: live == archive
    _file(root / "r1/root/a.txt", "same", 1_000)
    _file(nfs / "ok/a.txt", "same", 1_000)
    (root / "r1/.ready").touch()
    # unbacked: live is newer than the archive
    _file(root / "r2/root/a.txt", "new", 2_000)
    _file(nfs / "behind/a.txt", "old", 1_000)
    (root / "r2/.ready").touch()
    # would roll back: live is OLDER than the archive
    _file(root / "r3/root/a.txt", "old", 1_000)
    _file(nfs / "stale/a.txt", "newer", 2_000)
    (root / "r3/.ready").touch()
    # not ready: every persist of it is skipped
    _file(root / "r4/root/a.txt", "x", 1_000)
    _file(nfs / "unready/a.txt", "x", 1_000)
    listing = [
        {"remote_id": "r1", "item_id": "ok"},
        {"remote_id": "r2", "item_id": "behind"},
        {"remote_id": "r3", "item_id": "stale"},
        {"remote_id": "r4", "item_id": "unready"},
    ]
    host.append(_Host(listing))
    env = {
        "SANDBOX_HOST_ROOT": str(root),
        "SANDBOX_HOST_NFS_ROOT": str(nfs),
        "CHECK_HOST_URL": host[0].url,
        "HOST_TOKEN": TOKEN,
        # a pod's proxy must not capture the call to its own host
        "http_proxy": "http://127.0.0.1:9",
    }
    rows = {r["item"]: r for r in _run("check_live.py", env)}
    assert (rows["ok"]["unbacked"], rows["ok"]["would_roll_back"]) == (0, 0)
    assert rows["behind"]["unbacked"] == 1 and rows["behind"]["would_roll_back"] == 0
    assert rows["stale"]["would_roll_back"] == 1 and rows["stale"]["unbacked"] == 0
    assert [i for i, r in rows.items() if not r["ready"]] == ["unready"]


@pytest.mark.integration
@pytest.mark.skipif(shutil.which("rsync") is None, reason="rsync not installed")
def test_check_live_reads_the_persist_stamp(tmp_path: Path, host: list[_Host]):
    """How long ago the archive was last written, and whether THIS sandbox was
    the one that wrote it: a peer's rid there is two live copies of one item."""
    root, nfs = tmp_path / "root", tmp_path / "nfs"
    for rid, item in (("r1", "mine"), ("r2", "peer"), ("r3", "never")):
        _file(root / f"{rid}/root/a.txt", "x", 1_000)
        _file(nfs / f"{item}/a.txt", "x", 1_000)
        (root / f"{rid}/.ready").touch()
    stamp = {"ts": "2026-12-02T00:00:00+00:00", "pod": "p", "delete": True, "reconciled": True}
    (nfs / "mine.persisted").write_text(json.dumps({**stamp, "rid": "r1"}))
    (nfs / "peer.persisted").write_text(json.dumps({**stamp, "rid": "someone-else"}))
    host.append(
        _Host(
            [
                {"remote_id": "r1", "item_id": "mine"},
                {"remote_id": "r2", "item_id": "peer"},
                {"remote_id": "r3", "item_id": "never"},
            ]
        )
    )
    env = {
        "SANDBOX_HOST_ROOT": str(root),
        "SANDBOX_HOST_NFS_ROOT": str(nfs),
        "CHECK_HOST_URL": host[0].url,
        "HOST_TOKEN": TOKEN,
    }
    rows = {r["item"]: r for r in _run("check_live.py", env)}
    assert rows["mine"]["last_writer"] == "r1" and rows["mine"]["last_writer_is_self"] is True
    assert rows["peer"]["last_writer_is_self"] is False
    assert isinstance(rows["mine"]["persisted_age_s"], int) and rows["mine"]["persisted_age_s"] > 0
    assert rows["never"]["persisted_age_s"] is None and rows["never"]["last_writer"] is None


@pytest.mark.integration
@pytest.mark.skipif(shutil.which("rsync") is None, reason="rsync not installed")
async def test_check_live_reads_the_stamp_the_host_actually_writes(
    tmp_path: Path, host: list[_Host]
):
    """Parity: the stamp comes from the host's own NfsArchive, not a hand-written
    copy of its format, so a field renamed on one side reddens here."""
    root, nfs = tmp_path / "root", tmp_path / "nfs"
    _file(root / "r1/root/a.txt", "x", 1_000)
    (root / "r1/.ready").touch()
    await NfsArchive(nfs).persist("item-1", root / "r1/root", delete=True, writer="r1")
    host.append(_Host([{"remote_id": "r1", "item_id": "item-1"}]))
    env = {
        "SANDBOX_HOST_ROOT": str(root),
        "SANDBOX_HOST_NFS_ROOT": str(nfs),
        "CHECK_HOST_URL": host[0].url,
        "HOST_TOKEN": TOKEN,
    }
    (row,) = _run("check_live.py", env)
    assert row["last_writer"] == "r1" and row["last_writer_is_self"] is True
    age = row["persisted_age_s"]
    assert isinstance(age, int) and 0 <= age < 60
    assert (row["unbacked"], row["would_roll_back"]) == (0, 0)


@pytest.mark.integration
@pytest.mark.skipif(shutil.which("rsync") is None, reason="rsync not installed")
async def test_check_live_leaves_out_what_the_archive_leaves_out(tmp_path: Path, host: list[_Host]):
    """Parity, the host as the oracle: whatever the host's persist does not write
    (environments, P8) the check must not count as "not backed up" — or every
    sandbox with a `node_modules` reads as behind, forever."""
    root, nfs = tmp_path / "root", tmp_path / "nfs"
    ws = root / "r1" / "root"
    for rel in ("app.py", "node_modules/a/index.js", "web/node_modules/b/i.js", ".venv/x"):
        _file(ws / rel, "x", 1_000)
    (root / "r1/.ready").touch()
    await NfsArchive(nfs).persist("item-1", ws, delete=True, writer="r1")
    host.append(_Host([{"remote_id": "r1", "item_id": "item-1"}]))
    env = {
        "SANDBOX_HOST_ROOT": str(root),
        "SANDBOX_HOST_NFS_ROOT": str(nfs),
        "CHECK_HOST_URL": host[0].url,
        "HOST_TOKEN": TOKEN,
    }
    (row,) = _run("check_live.py", env)
    assert (row["unbacked"], row["would_roll_back"]) == (0, 0), row["samples"]


def test_check_lives_copy_of_the_excludes_is_the_hosts():
    """The CI half of the parity above (that one needs a real rsync): the script
    cannot import the host, so its list is a copy, held here to the host's."""
    tree = ast.parse((SCRIPTS / "check_live.py").read_text())
    (copy,) = [
        ast.literal_eval(node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Assign)
        and any(isinstance(t, ast.Name) and t.id == "EXCLUDE" for t in node.targets)
    ]
    assert copy == [f"--exclude={name}" for name in ENVIRONMENTS]


def test_check_live_without_the_token_reports_the_refusal(tmp_path: Path, host: list[_Host]):
    host.append(_Host([]))
    env = {
        "SANDBOX_HOST_ROOT": str(tmp_path),
        "SANDBOX_HOST_NFS_ROOT": str(tmp_path),
        "CHECK_HOST_URL": host[0].url,
    }
    (row,) = _run("check_live.py", env)
    assert row["status"] == 401 and "token" in str(row["body"])


@pytest.mark.integration
@pytest.mark.skipif(shutil.which("rsync") is None, reason="rsync not installed")
async def test_check_packs_names_the_item_whose_pack_is_older_than_its_tree(tmp_path: Path):
    """A reaped item reopens from its pack when one exists for the current
    generation. A tree written past the pack WITHOUT a persist (a hand restore,
    a manual rsync) leaves the pack current by name and stale by content: the
    reopen brings the old workspace back. Packs come from the host's NfsArchive."""
    nfs = tmp_path / "nfs"
    archive = NfsArchive(nfs)
    for item in ("fresh", "stale"):
        ws = tmp_path / f"ws-{item}"
        _file(ws / "a.txt", "x", 1_000)
        await archive.persist(item, ws, delete=True, writer="r")
        assert await archive.pack(item, ws)
    _a_moment_later()
    _file(nfs / "stale" / "edited-by-hand.txt", "y", 1_000)

    *items, summary = _run("check_packs.py", {"SANDBOX_HOST_NFS_ROOT": str(nfs)})

    assert [r["item"] for r in items] == ["stale"]
    changed = str(items[0]["changed_in_tree"])
    assert changed == "stale" or changed.startswith("stale/"), changed
    assert summary == {"items_with_current_pack": 2, "pack_older_than_tree": 1}


def _summarize(tmp_path: Path, rows: list[dict[str, object]]) -> dict[str, list[str]]:
    """Run summarize.py over ``rows``; its output as {section title: lines}."""
    (tmp_path / "live.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    out = subprocess.run(
        [sys.executable, str(SCRIPTS / "summarize.py"), str(tmp_path / "live.jsonl")],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    sections: dict[str, list[str]] = {}
    for line in out.splitlines():
        if line.startswith("== "):
            sections[line.strip("= ")] = []
        elif line.strip():
            sections[list(sections)[-1]].append(line)
    return sections


def _row(pod: str, rid: str, item: str | None, **over: object) -> dict[str, object]:
    base: dict[str, object] = {
        "pod": pod,
        "rid": rid,
        "item": item,
        "ready": True,
        "unbacked": 0,
        "unbacked_oldest_h": 0,
        "would_roll_back": 0,
        "samples": [],
        "persisted_age_s": 3,
        "last_writer": rid,
        "last_writer_is_self": True,
    }
    return {**base, **over}


def test_summarize_puts_each_problem_under_its_own_heading(tmp_path: Path):
    sections = _summarize(
        tmp_path,
        [
            _row("pod-a", "r1", "fine"),
            _row("pod-a", "r2", "twice", would_roll_back=2),
            _row("pod-b", "r3", "twice"),  # the same item, live on another pod
            _row("pod-a", "r4", "older", would_roll_back=1),
            _row("pod-a", "r5", "unready", ready=False),
            _row("pod-a", "r6", "behind", unbacked=4, unbacked_oldest_h=9.5),
            _row("pod-a", "r7", "other-writer", last_writer="rX", last_writer_is_self=False),
            {"pod": "pod-a", "rid": "r8", "item": None, "ready": False},
            {"pod": "pod-a", "checked": 7},
            {"pod": "pod-b", "checked": 1},
        ],
    )

    def items(title: str) -> list[str]:
        return [line.split()[0] for line in sections[title] if not line.startswith(" ")]

    assert items("more than one live sandbox for an item") == ["twice"]
    assert items("would roll the archive back") == ["older"]
    assert items("not ready") == ["unready"]
    assert items("changes not backed up") == ["behind"]
    assert items("archive last written by another sandbox") == ["other-writer"]
    assert items("sandboxes with no item") == ["pod-a"]
    assert sections["pods that could not be checked"] == []
    assert not any("fine" in line for lines in sections.values() for line in lines)


def test_summarize_names_a_pod_whose_check_failed(tmp_path: Path):
    """A pod that answered 401 printed a row with no sandboxes in it. Counted as
    "nothing wrong", a fleet where no pod could be asked reads as a healthy one."""
    sections = _summarize(
        tmp_path,
        [
            {"pod": "pod-a", "status": 401, "body": "Invalid sandbox host token"},
            {"pod": "pod-b", "error": "SANDBOX_HOST_ROOT=None SANDBOX_HOST_NFS_ROOT=None"},
            _row("pod-c", "r1", "fine"),
            {"pod": "pod-c", "checked": 1},
        ],
    )
    failed = sections["pods that could not be checked"]
    assert [line.split()[0] for line in failed] == ["pod-a", "pod-b"]
    assert "401" in failed[0] and "SANDBOX_HOST_ROOT" in failed[1]


def test_check_live_that_cannot_reach_its_host_still_says_so(tmp_path: Path):
    """A connection that fails (not an HTTP status) used to escape as a
    traceback on stderr with NOTHING on stdout — and `> live.jsonl` then held no
    trace of that pod, so `summarize.py` could not list it as unchecked: a fleet
    where no host answered read as healthy (review round 1)."""
    env = {
        "SANDBOX_HOST_ROOT": str(tmp_path),
        "SANDBOX_HOST_NFS_ROOT": str(tmp_path),
        "CHECK_HOST_URL": "http://127.0.0.1:1",  # nothing listens here
    }
    (row,) = _run("check_live.py", env)
    assert "error" in row and row["pod"], row

    sections = _summarize(tmp_path, [row])
    assert [line.split()[0] for line in sections["pods that could not be checked"]] == [row["pod"]]


@pytest.mark.integration
@pytest.mark.skipif(shutil.which("rsync") is None, reason="rsync not installed")
@pytest.mark.parametrize("change", ["restored_with_old_mtimes", "a_file_deleted"])
async def test_check_packs_sees_a_change_that_left_no_newer_mtime(tmp_path: Path, change: str):
    """The two changes the script's own header names, neither of which leaves a
    file with a NEWER mtime: a restore from backup (`rsync -a`, `cp -p` keep
    mtimes) and a deletion. ctime is what any write moves and no user can set
    back, and a deletion moves its directory's (review round 1)."""
    nfs = tmp_path / "nfs"
    archive = NfsArchive(nfs)
    ws = tmp_path / "ws"
    _file(ws / "a.txt", "x", 1_000)
    _file(ws / "b.txt", "y", 1_000)
    await archive.persist("item-1", ws, delete=True, writer="r")
    assert await archive.pack("item-1", ws)
    _a_moment_later()
    tree = nfs / "item-1"
    if change == "restored_with_old_mtimes":
        _file(tree / "a.txt", "from the backup", 500)  # older than the pack
    else:
        (tree / "b.txt").unlink()

    *items, summary = _run("check_packs.py", {"SANDBOX_HOST_NFS_ROOT": str(nfs)})

    assert [r["item"] for r in items] == ["item-1"], (change, items)
    assert summary["pack_older_than_tree"] == 1


@pytest.mark.parametrize("raw", [b"[]", b'"busy"', b"not json", b'{"other": 1}'])
def test_check_live_given_an_answer_it_cannot_read_still_says_so(
    tmp_path: Path, host: list[_Host], raw: bytes
):
    """Valid JSON of the wrong shape raised a TypeError the catch did not name,
    and the pod printed nothing again (review round 2). Every shape the host
    could send gets a row naming what went wrong."""
    host.append(_Host([], raw=raw))
    env = {
        "SANDBOX_HOST_ROOT": str(tmp_path),
        "SANDBOX_HOST_NFS_ROOT": str(tmp_path),
        "CHECK_HOST_URL": host[0].url,
        "HOST_TOKEN": TOKEN,
    }
    (row,) = _run("check_live.py", env)
    assert "error" in row, row


def test_check_live_finds_the_hosts_default_root_when_none_is_set(
    tmp_path: Path, host: list[_Host], monkeypatch
):
    """`SANDBOX_HOST_ROOT` is optional and the shipped manifest does not set it:
    the host then uses `<tempdir>/sandbox-host`. Without the same default the
    check errored on every such pod, so "clean" could never be reached (review
    round 2). Parity, the host as the oracle: the root the host computes is the
    root the script reads."""
    import tempfile

    from sandbox_host.local_process import LocalProcessSandbox

    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    root = Path(LocalProcessSandbox(root_dir=None)._root)
    (root / "r1").mkdir(parents=True)
    (root / "r1" / ".ready").touch()
    host.append(_Host([{"remote_id": "r1", "item_id": None}]))
    env = {
        "TMPDIR": str(tmp_path),
        "SANDBOX_HOST_NFS_ROOT": str(tmp_path / "nfs"),
        "CHECK_HOST_URL": host[0].url,
        "HOST_TOKEN": TOKEN,
    }

    (row,) = _run("check_live.py", env)

    assert "error" not in row, row
    assert row["ready"] is True, row


def test_check_live_says_it_finished_even_with_no_sandboxes(tmp_path: Path, host: list[_Host]):
    """A pod with no sandboxes printed nothing, exactly like a pod whose
    `kubectl exec` never ran — so a missing pod read as a clean one (review
    round 3). Every pod that finishes says so, with how many it checked."""
    host.append(_Host([]))
    env = {
        "SANDBOX_HOST_ROOT": str(tmp_path),
        "SANDBOX_HOST_NFS_ROOT": str(tmp_path),
        "CHECK_HOST_URL": host[0].url,
        "HOST_TOKEN": TOKEN,
    }
    rows = _run_raw("check_live.py", env)
    assert rows == [{"pod": rows[0]["pod"], "checked": 0}], rows


def test_summarize_lists_the_pods_that_finished_and_those_that_stopped(tmp_path: Path):
    """Only a pod that printed its closing row was checked: the list is what the
    operator holds against the number of host pods, and a pod that printed
    sandboxes but never finished (a crash partway) could not be checked."""
    sections = _summarize(
        tmp_path,
        [
            _row("pod-a", "r1", "fine"),
            {"pod": "pod-a", "checked": 1},
            {"pod": "pod-b", "checked": 0},
            _row("pod-c", "r2", "cut"),  # no closing row
        ],
    )
    assert [line.split()[0] for line in sections["pods that finished the check"]] == [
        "pod-a",
        "pod-b",
    ]
    assert [line.split()[0] for line in sections["pods that could not be checked"]] == ["pod-c"]


def test_summarize_names_a_sandbox_whose_dry_run_failed(tmp_path: Path):
    """A failed rsync dry run lists nothing, which read as "nothing unbacked"."""
    sections = _summarize(
        tmp_path,
        [
            _row("pod-a", "r1", "broken", rsync_rc=23, rsync_err="rsync: link_stat failed"),
            _row("pod-a", "r2", "fine", rsync_rc=0),
            {"pod": "pod-a", "checked": 2},
        ],
    )
    lines = sections["the comparison itself failed"]
    assert [line.split()[0] for line in lines] == ["broken"]
    assert "link_stat" in lines[0]


@pytest.mark.integration
@pytest.mark.skipif(shutil.which("rsync") is None, reason="rsync not installed")
async def test_check_live_reports_the_dry_runs_exit_code(tmp_path: Path, host: list[_Host]):
    """The exit code is what `summarize.py` judges a failed comparison by."""
    (tmp_path / "r1").mkdir()  # no root/ under it: the dry run cannot read it
    (tmp_path / "r1" / ".ready").touch()
    host.append(_Host([{"remote_id": "r1", "item_id": "it"}]))
    env = {
        "SANDBOX_HOST_ROOT": str(tmp_path),
        "SANDBOX_HOST_NFS_ROOT": str(tmp_path / "nfs"),
        "CHECK_HOST_URL": host[0].url,
        "HOST_TOKEN": TOKEN,
    }
    (row,) = _run("check_live.py", env)
    assert row["rsync_rc"] not in (None, 0), row


# --- backup_all.py: the write-back between restarting the API and the hosts ---


def _backup(env: dict[str, str]) -> tuple[list[dict[str, object]], int]:
    """Run backup_all.py the way an operator does; its rows and its exit status."""
    out = subprocess.run(
        [sys.executable, "-"],
        input=(SCRIPTS / "backup_all.py").read_text(),
        capture_output=True,
        text=True,
        env={"PATH": os.environ["PATH"], **env},
    )
    rows = [json.loads(line) for line in out.stdout.splitlines() if line.startswith("{")]
    return rows, out.returncode


def _backup_env(tmp_path: Path, h: _Host) -> dict[str, str]:
    return {
        "SANDBOX_HOST_ROOT": str(tmp_path / "live"),
        "SANDBOX_HOST_NFS_ROOT": str(tmp_path / "nfs"),
        "CHECK_HOST_URL": h.url,
        "HOST_TOKEN": TOKEN,
    }


def _sandbox_dir(tmp_path: Path, rid: str, *, ready: bool = True) -> Path:
    root = tmp_path / "live" / rid / "root"
    root.mkdir(parents=True)
    if ready:
        (tmp_path / "live" / rid / ".ready").touch()
    return root


@pytest.mark.integration
@pytest.mark.skipif(shutil.which("rsync") is None, reason="rsync not installed")
def test_backup_all_asks_for_a_reconciling_write_back_of_each_sandbox(
    tmp_path: Path, host: list[_Host]
):
    """The same write-back a turn's end asks for — deletions included: an
    additive copy would bring back what the user deleted."""
    _file(_sandbox_dir(tmp_path, "r1") / "a.txt", "new", 2_000)
    _file(tmp_path / "nfs" / "it-1" / "a.txt", "old", 1_000)
    _sandbox_dir(tmp_path, "r2")  # an item never archived yet
    host.append(
        _Host([{"remote_id": "r1", "item_id": "it-1"}, {"remote_id": "r2", "item_id": "it-2"}])
    )

    rows, code = _backup(_backup_env(tmp_path, host[0]))

    assert host[0].posts == [
        ("/sandboxes/r1/persist", {"delete": True}),
        ("/sandboxes/r2/persist", {"delete": True}),
    ]
    assert [r.get("action") for r in rows[:-1]] == ["persisted", "persisted"]
    assert rows[-1] == {
        "pod": rows[-1]["pod"],
        "done": True,
        "persisted": 2,
        "skipped": 0,
        "failed": 0,
    }
    assert code == 0


def test_backup_all_leaves_alone_what_has_no_archive_or_is_not_ready(
    tmp_path: Path, host: list[_Host]
):
    """Neither is a reason to stop a restart: the first has nothing to write,
    the second is a restore still running — the archive already has it all."""
    _sandbox_dir(tmp_path, "anon")
    _sandbox_dir(tmp_path, "restoring", ready=False)
    host.append(
        _Host(
            [
                {"remote_id": "anon", "item_id": None},
                {"remote_id": "restoring", "item_id": "it-1"},
            ]
        )
    )
    (tmp_path / "nfs").mkdir()

    rows, code = _backup(_backup_env(tmp_path, host[0]))

    assert host[0].posts == []
    assert [(r["rid"], r["action"], r["why"]) for r in rows[:-1]] == [
        ("anon", "skipped", "no_item"),
        ("restoring", "skipped", "not_ready"),
    ]
    assert rows[-1]["skipped"] == 2
    assert code == 0


def test_backup_all_writes_neither_of_two_sandboxes_of_one_item(tmp_path: Path, host: list[_Host]):
    """One of them is a stale copy and nothing on the pod says which: writing
    the wrong one replaces the archive with old files and deletes the new."""
    _sandbox_dir(tmp_path, "r1")
    _sandbox_dir(tmp_path, "r2")
    host.append(
        _Host([{"remote_id": "r1", "item_id": "it-1"}, {"remote_id": "r2", "item_id": "it-1"}])
    )
    (tmp_path / "nfs").mkdir()

    rows, code = _backup(_backup_env(tmp_path, host[0]))

    assert host[0].posts == []
    assert [(r["action"], r["why"]) for r in rows[:-1]] == [("skipped", "duplicate")] * 2
    assert code == 1, "a person has to look before the host is restarted"


@pytest.mark.integration
@pytest.mark.skipif(shutil.which("rsync") is None, reason="rsync not installed")
def test_backup_all_does_not_write_a_sandbox_the_archive_has_moved_past(
    tmp_path: Path, host: list[_Host]
):
    """The archive holds a NEWER copy of a file this sandbox has: another
    sandbox of the item wrote after it. This one is the stale one."""
    _file(_sandbox_dir(tmp_path, "old") / "a.txt", "stale", 1_000)
    _file(tmp_path / "nfs" / "it-1" / "a.txt", "current", 2_000)
    _file(_sandbox_dir(tmp_path, "fine") / "b.txt", "new", 2_000)
    _file(tmp_path / "nfs" / "it-2" / "b.txt", "old", 1_000)
    host.append(
        _Host([{"remote_id": "old", "item_id": "it-1"}, {"remote_id": "fine", "item_id": "it-2"}])
    )

    rows, code = _backup(_backup_env(tmp_path, host[0]))

    assert host[0].posts == [("/sandboxes/fine/persist", {"delete": True})]
    assert (rows[0]["action"], rows[0]["why"]) == ("skipped", "archive_newer")
    assert rows[1]["action"] == "persisted", "one stale sandbox does not stop the others"
    assert code == 1


@pytest.mark.integration
@pytest.mark.skipif(shutil.which("rsync") is None, reason="rsync not installed")
def test_backup_all_says_which_write_back_the_host_refused_and_goes_on(
    tmp_path: Path, host: list[_Host]
):
    _sandbox_dir(tmp_path, "r1")
    _sandbox_dir(tmp_path, "r2")
    host.append(
        _Host(
            [{"remote_id": "r1", "item_id": "it-1"}, {"remote_id": "r2", "item_id": "it-2"}],
            persist_status=500,
        )
    )
    (tmp_path / "nfs").mkdir()

    rows, code = _backup(_backup_env(tmp_path, host[0]))

    assert [p for p, _ in host[0].posts] == ["/sandboxes/r1/persist", "/sandboxes/r2/persist"]
    assert [r["action"] for r in rows[:-1]] == ["failed", "failed"]
    assert "500" in str(rows[0]["why"])
    assert rows[-1]["failed"] == 2
    assert code == 1


def test_backup_all_that_cannot_reach_its_host_says_so_and_fails(tmp_path: Path):
    """Printing nothing and exiting 0 would let the pipeline restart the host."""
    env = {
        "SANDBOX_HOST_ROOT": str(tmp_path),
        "SANDBOX_HOST_NFS_ROOT": str(tmp_path),
        "CHECK_HOST_URL": "http://localhost:1",
    }
    rows, code = _backup(env)
    assert len(rows) == 1 and "error" in rows[0], rows
    assert code == 1


def test_backup_all_sends_the_token_and_goes_past_the_pods_proxy(tmp_path: Path, host: list[_Host]):
    """Without the token the fake host answers 401; through the pod's proxy the
    request never reaches it at all (both seen on 2026-12-02)."""
    host.append(_Host([]))
    (tmp_path / "nfs").mkdir()
    env = {**_backup_env(tmp_path, host[0]), "http_proxy": "http://localhost:1"}

    rows, code = _backup(env)
    assert rows[-1].get("done") is True and code == 0, rows

    del env["HOST_TOKEN"]
    rows, code = _backup(env)
    assert rows[0].get("status") == 401 and code == 1, rows


def _stamp(tmp_path: Path, item: str, rid: str) -> None:
    (tmp_path / "nfs").mkdir(exist_ok=True)
    (tmp_path / "nfs" / f"{item}.persisted").write_text(json.dumps({"rid": rid, "ts": "x"}))


@pytest.mark.integration
@pytest.mark.skipif(shutil.which("rsync") is None, reason="rsync not installed")
def test_backup_all_does_not_write_a_sandbox_the_stamp_says_is_not_the_last_writer(
    tmp_path: Path, host: list[_Host]
):
    """The case the file comparison cannot see (review round 4): the archive only
    GAINED a file from the other sandbox — nothing this one has is older — and
    a reconciling write-back from here would delete it. The stamp names the
    last writer exactly."""
    _file(_sandbox_dir(tmp_path, "stale") / "a.txt", "same", 1_000)
    _file(tmp_path / "nfs" / "it-1" / "a.txt", "same", 1_000)
    _file(tmp_path / "nfs" / "it-1" / "report-by-the-other.md", "new", 2_000)
    _stamp(tmp_path, "it-1", "the-other")
    host.append(_Host([{"remote_id": "stale", "item_id": "it-1"}]))

    rows, code = _backup(_backup_env(tmp_path, host[0]))

    assert host[0].posts == []
    assert (rows[0]["action"], rows[0]["why"], rows[0]["last_writer"]) == (
        "skipped",
        "other_writer",
        "the-other",
    )
    assert code == 1


def test_backup_all_trusts_the_stamp_over_file_times(tmp_path: Path, host: list[_Host]):
    """An older file put over a newer archived one (`unzip`, `cp -p`) reads as
    stale to the file comparison — on the item's only sandbox, where the advice
    to delete "the stale copy" would throw its work away. The stamp says this
    sandbox IS the last writer, and that is exact."""
    _file(_sandbox_dir(tmp_path, "r1") / "a.txt", "unzipped", 1_000)
    _file(tmp_path / "nfs" / "it-1" / "a.txt", "before", 2_000)
    _stamp(tmp_path, "it-1", "r1")
    host.append(_Host([{"remote_id": "r1", "item_id": "it-1"}]))

    rows, code = _backup(_backup_env(tmp_path, host[0]))

    assert host[0].posts == [("/sandboxes/r1/persist", {"delete": True})]
    assert rows[0]["action"] == "persisted" and code == 0


@pytest.mark.integration
@pytest.mark.skipif(shutil.which("rsync") is None, reason="rsync not installed")
@pytest.mark.parametrize("locale", ["C", "C.UTF-8"])
def test_backup_all_compares_a_non_ascii_name_in_any_locale(
    tmp_path: Path, host: list[_Host], locale: str
):
    """In a C locale rsync printed `報告.txt` escaped, the stat of the escaped
    name failed, and the stale sandbox was written back (review round 4)."""
    _file(_sandbox_dir(tmp_path, "old") / "報告.txt", "stale", 1_000)
    _file(tmp_path / "nfs" / "it-1" / "報告.txt", "current", 2_000)
    host.append(_Host([{"remote_id": "old", "item_id": "it-1"}]))

    rows, code = _backup({**_backup_env(tmp_path, host[0]), "LC_ALL": locale})

    assert host[0].posts == []
    assert (rows[0]["action"], rows[0]["why"]) == ("skipped", "archive_newer")
    assert code == 1


@pytest.mark.integration
@pytest.mark.skipif(shutil.which("rsync") is None, reason="rsync not installed")
def test_backup_all_writes_a_sandbox_whose_files_the_archive_does_not_have_yet(
    tmp_path: Path, host: list[_Host]
):
    """The ordinary case: a file only this sandbox has is not "the archive is
    newer" — it is what the write-back is for."""
    _file(_sandbox_dir(tmp_path, "r1") / "sub" / "new.txt", "x", 2_000)
    (tmp_path / "nfs" / "it-1").mkdir(parents=True)
    host.append(_Host([{"remote_id": "r1", "item_id": "it-1"}]))

    rows, code = _backup(_backup_env(tmp_path, host[0]))

    assert rows[0]["action"] == "persisted" and code == 0, rows


@pytest.mark.integration
@pytest.mark.skipif(shutil.which("rsync") is None, reason="rsync not installed")
def test_backup_all_does_not_write_what_it_could_not_compare(tmp_path: Path, host: list[_Host]):
    """A comparison that failed says nothing about staleness; writing anyway
    is `delete: true` from a sandbox nobody checked."""
    (tmp_path / "live" / "r1").mkdir(parents=True)  # no root/ under it: rsync cannot read it
    (tmp_path / "live" / "r1" / ".ready").touch()
    (tmp_path / "nfs").mkdir()
    host.append(_Host([{"remote_id": "r1", "item_id": "it-1"}]))

    rows, code = _backup(_backup_env(tmp_path, host[0]))

    assert host[0].posts == []
    assert rows[0]["action"] == "failed" and "rsync" in str(rows[0]["why"])
    assert code == 1


def test_backup_all_fails_when_the_hosts_sandbox_is_not_under_its_root(
    tmp_path: Path, host: list[_Host]
):
    """The script looking in another root than the host uses: every sandbox
    would read as not ready, nothing would be written, and exit 0 would let the
    pipeline restart the host."""
    (tmp_path / "live").mkdir()
    (tmp_path / "nfs").mkdir()
    host.append(_Host([{"remote_id": "r1", "item_id": "it-1"}]))

    rows, code = _backup(_backup_env(tmp_path, host[0]))

    assert host[0].posts == []
    assert len(rows) == 1 and "root" in str(rows[0]["error"]), rows
    assert code == 1


@pytest.mark.parametrize("raw", [b"[]", b'{"sandboxes": {}}'])
def test_backup_all_given_an_answer_it_cannot_read_fails(
    tmp_path: Path, host: list[_Host], raw: bytes
):
    host.append(_Host([], raw=raw))
    rows, code = _backup(_backup_env(tmp_path, host[0]))
    assert len(rows) == 1 and "error" in rows[0], rows
    assert code == 1


def test_backup_all_with_no_archive_configured_fails(tmp_path: Path, host: list[_Host]):
    host.append(_Host([]))
    env = _backup_env(tmp_path, host[0])
    del env["SANDBOX_HOST_NFS_ROOT"]
    rows, code = _backup(env)
    assert len(rows) == 1 and "SANDBOX_HOST_NFS_ROOT" in str(rows[0]["error"])
    assert code == 1


# The question backup_all.py asks of each sandbox: "would my reconciling
# write-back destroy anything in the archive that I do not have?" — one test
# per row of the table in its header.


@pytest.mark.integration
@pytest.mark.skipif(shutil.which("rsync") is None, reason="rsync not installed")
def test_backup_all_writes_a_sandbox_that_restored_and_has_not_written_yet(
    tmp_path: Path, host: list[_Host]
):
    """The stamp still names the sandbox BEFORE this one — reaped after its last
    write-back; a restore writes no stamp. This one is the item's only sandbox,
    and nothing in the archive is missing from it or newer than it: writing it
    back loses nothing. Refusing it blocked every restart that met a freshly
    reopened item (review of round 4's fix)."""
    live = _sandbox_dir(tmp_path, "r2")
    _file(live / "kept.txt", "same", 1_000)
    _file(live / "edited.txt", "after", 2_000)
    _file(live / "new.txt", "x", 2_000)
    _file(tmp_path / "nfs" / "it-1" / "kept.txt", "same", 1_000)
    _file(tmp_path / "nfs" / "it-1" / "edited.txt", "before", 1_000)
    _stamp(tmp_path, "it-1", "r1-reaped")
    host.append(_Host([{"remote_id": "r2", "item_id": "it-1"}]))

    rows, code = _backup(_backup_env(tmp_path, host[0]))

    assert host[0].posts == [("/sandboxes/r2/persist", {"delete": True})]
    assert rows[0]["action"] == "persisted" and code == 0, rows


@pytest.mark.integration
@pytest.mark.skipif(shutil.which("rsync") is None, reason="rsync not installed")
def test_backup_all_does_not_write_over_a_newer_copy_another_sandbox_stamped(
    tmp_path: Path, host: list[_Host]
):
    """Another sandbox wrote last AND the archive holds a newer copy of a file."""
    _file(_sandbox_dir(tmp_path, "stale") / "a.txt", "old", 1_000)
    _file(tmp_path / "nfs" / "it-1" / "a.txt", "theirs", 2_000)
    _stamp(tmp_path, "it-1", "the-other")
    host.append(_Host([{"remote_id": "stale", "item_id": "it-1"}]))

    rows, code = _backup(_backup_env(tmp_path, host[0]))

    assert host[0].posts == []
    assert (rows[0]["action"], rows[0]["why"]) == ("skipped", "other_writer")
    assert code == 1


@pytest.mark.integration
@pytest.mark.skipif(shutil.which("rsync") is None, reason="rsync not installed")
def test_backup_all_with_no_stamp_writes_when_only_the_archive_has_extra_files(
    tmp_path: Path, host: list[_Host]
):
    """Without a stamp, a file only the archive has is far more often one the
    user deleted here than one another sandbox added, and nothing can tell
    them apart: the write-back goes on, as it did before there were stamps."""
    _file(_sandbox_dir(tmp_path, "r1") / "a.txt", "same", 1_000)
    _file(tmp_path / "nfs" / "it-1" / "a.txt", "same", 1_000)
    _file(tmp_path / "nfs" / "it-1" / "deleted-here.txt", "x", 1_000)
    host.append(_Host([{"remote_id": "r1", "item_id": "it-1"}]))

    rows, code = _backup(_backup_env(tmp_path, host[0]))

    assert rows[0]["action"] == "persisted" and code == 0, rows


@pytest.mark.integration
@pytest.mark.skipif(shutil.which("rsync") is None, reason="rsync not installed")
def test_backup_all_passes_over_a_sandbox_reaped_since_it_was_listed(
    tmp_path: Path, host: list[_Host]
):
    """The list is read once and the loop can run long: a sandbox is killed in
    between. Nothing is left to write, so it is passed over — holding the
    restart for it would hold it forever — and the others are still written."""
    _sandbox_dir(tmp_path, "still-here")
    (tmp_path / "nfs").mkdir()
    host.append(
        _Host(
            [
                {"remote_id": "reaped", "item_id": "it-1"},
                {"remote_id": "still-here", "item_id": "it-2"},
            ]
        )
    )

    rows, code = _backup(_backup_env(tmp_path, host[0]))

    assert (rows[0]["rid"], rows[0]["action"], rows[0]["why"]) == ("reaped", "skipped", "gone")
    assert rows[1]["action"] == "persisted"
    assert code == 0


def test_backup_alls_copy_of_the_excludes_is_the_hosts():
    """Parity, the host as the oracle: what the comparison leaves out is what
    the archive never holds."""
    tree = ast.parse((SCRIPTS / "backup_all.py").read_text())
    (copy,) = [
        ast.literal_eval(node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Assign)
        and any(isinstance(t, ast.Name) and t.id == "EXCLUDE" for t in node.targets)
    ]
    assert copy == [f"--exclude={name}" for name in ENVIRONMENTS]


@pytest.mark.parametrize("kind", ["not-json", "a-directory", "a-list"])
def test_backup_all_does_not_guess_past_a_stamp_it_cannot_read(
    tmp_path: Path, host: list[_Host], kind: str
):
    """A stamp that is THERE and cannot be read is not "no stamp": that row is
    the most permissive one, so a read error turned "another sandbox wrote
    last" into a write-back (final review). Only a stamp that does not exist
    says a host wrote none."""
    _sandbox_dir(tmp_path, "r1")
    (tmp_path / "nfs").mkdir()
    stamp = tmp_path / "nfs" / "it-1.persisted"
    if kind == "a-directory":
        stamp.mkdir()
    else:
        stamp.write_text("{oops" if kind == "not-json" else '["the-other"]')
    host.append(_Host([{"remote_id": "r1", "item_id": "it-1"}]))

    rows, code = _backup(_backup_env(tmp_path, host[0]))

    assert host[0].posts == []
    assert rows[0]["action"] == "failed" and "persisted" in str(rows[0]["why"]), rows
    assert code == 1


@pytest.mark.integration
@pytest.mark.skipif(shutil.which("rsync") is None, reason="rsync not installed")
@pytest.mark.parametrize(("stamp", "why"), [("the-other", "other_writer"), (None, "archive_newer")])
def test_backup_all_sees_an_archived_file_a_directory_here_would_replace(
    tmp_path: Path, host: list[_Host], stamp: str | None, why: str
):
    """The archive has a FILE where this sandbox has a DIRECTORY of that name.
    rsync lists the directory as something to send and prints no deletion, so
    the file the write-back replaces went unseen (final review)."""
    _file(_sandbox_dir(tmp_path, "r1") / "report" / "part.txt", "x", 1_000)
    os.utime(tmp_path / "live" / "r1" / "root" / "report", (1_000, 1_000))
    _file(tmp_path / "nfs" / "it-1" / "report", "precious", 2_000)
    if stamp:
        _stamp(tmp_path, "it-1", stamp)
    host.append(_Host([{"remote_id": "r1", "item_id": "it-1"}]))

    rows, code = _backup(_backup_env(tmp_path, host[0]))

    assert host[0].posts == []
    assert (rows[0]["action"], rows[0]["why"]) == ("skipped", why), rows
    assert code == 1
