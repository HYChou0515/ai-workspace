"""Write every live sandbox on THIS host pod back to its archive, deletions included.

The step between restarting the API and restarting the hosts: a host does not
write back when it stops, so whatever its sandboxes hold that the archive does
not is gone with the pod. Run inside each sandbox-host pod:

    kubectl exec -i -n <ns> <host-pod> -- env HOST_TOKEN=<token> python - < backup_all.py

It asks the pod's own host for the same write-back the API asks for at the end
of a turn (`POST /sandboxes/<rid>/persist`, `delete: true`), one sandbox at a
time. A reconciling write-back makes the archive equal to the sandbox, so the
one question is: WOULD IT DESTROY ANYTHING IN THE ARCHIVE THIS SANDBOX DOES NOT
HAVE? Two things say so — the archive's stamp (`<item>.persisted`, the last
sandbox whose write-back succeeded; a host from before #1043 writes none) and
the two trees themselves:

  stamp names      the archive holds a file this
  as last writer   sandbox lacks, or a newer copy   what happens
  ---------------  -------------------------------  ---------------------------
  this sandbox     (not looked at)                  written: what the archive
                                                    has extra, it deleted since
  another          no                               written: nothing to lose (a
                                                    sandbox that restored and
                                                    has not written yet)
  another          yes                              NOT written: `other_writer`
  (no stamp)       a newer copy                     NOT written: `archive_newer`
  (no stamp)       otherwise                        written

"A file this sandbox lacks" includes one that a DIRECTORY of the same name here
would replace. A stamp that is there and cannot be read is a failure, not "(no
stamp)": that row is the permissive one.

Neither refusal is proof this sandbox is the stale one — only that writing it
could lose something. The stamp names the last WRITER, not the newest copy; and
without one, a file only the archive has cannot be told from one the user
deleted here, so that case is written (as it was before there were stamps).

Also left alone, each said on its own line:

  no_item     the host knows no item for it: there is no archive to write
  not_ready   no `.ready` marker (a restore still running): the host would skip
              it anyway, and a half-restored dir must not reach the archive
  duplicate   this pod runs MORE THAN ONE sandbox of the item: one of them is a
              stale copy and nothing here can tell which
  gone        no longer there: killed since the list was read. Nothing is left
              to write. The API's reaper writes a sandbox back before killing
              it; the host's own idle reaper does NOT — what that one held
              since its last write-back is lost, and this cannot recover it

One JSON line per sandbox, then a closing line with the counts. Exit status 1
when anything failed or a `duplicate` / `other_writer` / `archive_newer` was
left alone — those need a person before the host is restarted — and 0 otherwise.
Stdlib only.

"Persisted" means the host answered 204, which it also does for a write-back it
skipped (a sandbox killed between the check here and the request) or made
additive (an empty working dir over a non-empty archive); `check_live.py` is
what shows the result.
"""

import collections
import http.client
import json
import os
import socket
import stat
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

# Unset, the host uses `<tempdir>/sandbox-host` (see check_live.py).
root = os.environ.get("SANDBOX_HOST_ROOT") or os.path.join(tempfile.gettempdir(), "sandbox-host")
nfs = os.environ.get("SANDBOX_HOST_NFS_ROOT")
url = os.environ.get("CHECK_HOST_URL", "http://localhost:8000")
# One write-back copies a whole workspace when the archive is far behind.
timeout = float(os.environ.get("BACKUP_TIMEOUT_S", "900"))
pod = socket.gethostname()
# What the host's archive never holds (sandbox_host.nfs_archive.ENVIRONMENTS): a
# copy, as in check_live.py; tests/test_backup_checks.py holds it to the host's.
EXCLUDE = ["--exclude=node_modules", "--exclude=.venv"]

headers = {"content-type": "application/json"}
if os.environ.get("HOST_TOKEN"):
    headers["x-sandbox-host-token"] = os.environ["HOST_TOKEN"]
# The pod's own host, directly: a pod with an http_proxy would otherwise send
# even localhost to the proxy (see check_live.py).
direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def say(**row: object) -> None:
    print(json.dumps({"pod": pod, **row}, ensure_ascii=False), flush=True)


def what_it_would_lose(live: str, arch: str) -> tuple[str, str, str]:
    """What a reconciling write-back from ``live`` would destroy in ``arch``.

    The host's own comparison, as a dry run (rsync -rlptD --delete, its
    excludes): returns (a file the archive has a NEWER copy of, an entry only
    the archive has, an error) — each "" when there is none.

    Names as BYTES, unescaped (`-8`): in a C locale rsync prints a non-ASCII
    name as `\\#346…`, the stat of that fails, and the check was silently off
    for every such file (review round 4)."""
    r = subprocess.run(
        ["rsync", "-rlptDn8", "--delete", *EXCLUDE, "--out-format=%o %n", f"{live}/", f"{arch}/"],
        capture_output=True,
    )
    if r.returncode != 0:
        err = r.stderr.decode(errors="replace").strip()[:160]
        return "", "", f"rsync exit {r.returncode}: {err}"
    newer = only_there = ""
    for line in r.stdout.split(b"\n"):
        op, _, p = line.partition(b" ")
        if not p:
            continue
        if op == b"del.":
            only_there = only_there or p.decode(errors="replace")
            continue
        p = p.rstrip(b"/")
        try:
            theirs = os.lstat(os.fsencode(arch) + b"/" + p)
            mine = os.lstat(os.fsencode(live) + b"/" + p)
        except OSError:
            continue  # only on this side: nothing to be newer than
        if stat.S_ISDIR(mine.st_mode):
            if stat.S_ISDIR(theirs.st_mode):
                continue  # a directory on both sides: only its own times differ
            # A FILE there where this sandbox has a directory: rsync prints no
            # deletion for it, and the write-back replaces it.
            only_there = only_there or p.decode(errors="replace")
        if theirs.st_mtime > mine.st_mtime:
            newer = newer or p.decode(errors="replace")
    return newer, only_there, ""


def last_writer(item: str) -> str | None:
    """The sandbox the archive's stamp names as its last successful writer;
    None when there is NO stamp (a host that writes none, or an item not written
    back since the upgrade) or the stamp names nobody.

    A stamp that is there and cannot be read raises: "no stamp" is the most
    permissive row of the table, and a read error must not land a sandbox in it."""
    try:
        with open(f"{nfs}/{item}.persisted") as f:
            stamp = json.load(f)
    except FileNotFoundError:
        return None
    if not isinstance(stamp, dict):
        raise ValueError(f"a {type(stamp).__name__}, not an object")
    rid = stamp.get("rid")
    return rid if isinstance(rid, str) and rid else None


if not nfs:
    say(error="SANDBOX_HOST_NFS_ROOT unset: no archive here")
    sys.exit(1)

try:
    resp = direct.open(urllib.request.Request(f"{url}/sandboxes", headers=headers), timeout=10)
    listing = json.load(resp)["sandboxes"]
    if not isinstance(listing, list):
        raise TypeError(f"`sandboxes` is a {type(listing).__name__}, not a list")
except urllib.error.HTTPError as e:
    say(status=e.code, body=e.read()[:300].decode(errors="replace"))
    sys.exit(1)
except (OSError, ValueError, KeyError, TypeError) as e:
    say(error=f"{type(e).__name__}: {e}")
    sys.exit(1)

if listing and not any(os.path.isdir(f"{root}/{s['remote_id']}") for s in listing):
    # The host lists sandboxes and NONE is under this root: the script is
    # looking somewhere else than the host. Each would read as gone, nothing
    # would be written, and exit 0 would let the pipeline restart the host.
    say(error=f"none of the host's {len(listing)} sandboxes is under {root}: wrong root?")
    sys.exit(1)

per_item = collections.Counter(s["item_id"] for s in listing if s["item_id"])
counts: collections.Counter[str] = collections.Counter()
blocked = False

for s in listing:
    rid, item = s["remote_id"], s["item_id"]
    why = ""
    extra: dict[str, object] = {}
    if not os.path.isdir(f"{root}/{rid}"):
        why = "gone"  # killed since the list was read: nothing left to write
    elif not item:
        why = "no_item"
    elif not os.path.exists(f"{root}/{rid}/.ready"):
        why = "not_ready"
    elif per_item[item] > 1:
        why = "duplicate"
    else:
        try:
            writer = last_writer(item)
        except (OSError, ValueError) as e:
            counts["failed"] += 1
            unread = f"cannot read {item}.persisted: {type(e).__name__}: {e}"
            say(rid=rid, item=item, action="failed", why=unread)
            continue
        if writer != rid:
            # Not the stamped last writer (or no stamp): the trees decide. The
            # stamped writer itself is not compared — what the archive has
            # extra, it deleted since.
            live, arch = f"{root}/{rid}/root", f"{nfs}/{item}"
            newer, only_there, error = what_it_would_lose(live, arch)
            if error:
                counts["failed"] += 1
                say(rid=rid, item=item, action="failed", why=error)
                continue
            if writer is not None and (newer or only_there):
                why = "other_writer"
                extra = {"last_writer": writer, "file": newer or only_there}
            elif writer is None and newer:
                why = "archive_newer"
                extra = {"file": newer}
    if why:
        counts["skipped"] += 1
        blocked = blocked or why in ("duplicate", "other_writer", "archive_newer")
        say(rid=rid, item=item, action="skipped", why=why, **extra)
        continue

    started = time.time()
    req = urllib.request.Request(
        f"{url}/sandboxes/{rid}/persist",
        data=json.dumps({"delete": True}).encode(),
        headers=headers,
        method="POST",
    )
    try:
        direct.open(req, timeout=timeout).read()
    except urllib.error.HTTPError as e:
        counts["failed"] += 1
        body = e.read()[:200].decode(errors="replace")
        say(rid=rid, item=item, action="failed", why=f"HTTP {e.code}: {body}")
        continue
    except (OSError, http.client.HTTPException) as e:
        counts["failed"] += 1
        say(rid=rid, item=item, action="failed", why=f"{type(e).__name__}: {e}")
        continue
    counts["persisted"] += 1
    say(rid=rid, item=item, action="persisted", seconds=round(time.time() - started, 1))

# The closing row: only a pod that printed it finished.
say(
    done=True,
    persisted=counts["persisted"],
    skipped=counts["skipped"],
    failed=counts["failed"],
)
sys.exit(1 if counts["failed"] or blocked else 0)
