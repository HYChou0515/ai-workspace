"""Write every live sandbox on THIS host pod back to its archive, deletions included.

The step between restarting the API and restarting the hosts: a host does not
write back when it stops, so whatever its sandboxes hold that the archive does
not is gone with the pod. Run inside each sandbox-host pod:

    kubectl exec -i -n <ns> <host-pod> -- env HOST_TOKEN=<token> python - < backup_all.py

It asks the pod's own host for the same write-back the API asks for at the end
of a turn (`POST /sandboxes/<rid>/persist`, `delete: true`), one sandbox at a
time. Five kinds of sandbox are left alone, each said on its own line:

  no_item        the host knows no item for it: there is no archive to write
  not_ready      no `.ready` marker (a restore still running): the host would
                 skip it anyway, and a half-restored dir must not reach the archive
  duplicate      this pod runs MORE THAN ONE sandbox of the item: one of them is
                 a stale copy and nothing here can tell which
  other_writer   the archive's stamp (`<item>.persisted`) names ANOTHER sandbox
                 as its last writer: this one is the stale copy, and writing it
                 back would roll the archive back and delete what the other added
  archive_newer  no stamp to go by (a host that writes none): the archive holds
                 a newer copy of a file this sandbox has. That suggests the same
                 but does not prove it — an older file copied over a newer one
                 (`unzip`, `cp -p`) reads alike — and it cannot see an archive
                 that only GAINED files. So the stamp decides wherever there is one

One JSON line per sandbox, then a closing line with the counts. Exit status 1
when anything failed or a `duplicate` / `other_writer` / `archive_newer` was
left alone — those need a person before the host is restarted — and 0 otherwise.
Stdlib only.

"Persisted" means the host answered 204. A host that writes no stamp answers 204
for a write-back it skipped too; `check_live.py` is what shows the result.
"""

import collections
import http.client
import json
import os
import socket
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

headers = {"content-type": "application/json"}
if os.environ.get("HOST_TOKEN"):
    headers["x-sandbox-host-token"] = os.environ["HOST_TOKEN"]
# The pod's own host, directly: a pod with an http_proxy would otherwise send
# even localhost to the proxy (see check_live.py).
direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def say(**row: object) -> None:
    print(json.dumps({"pod": pod, **row}, ensure_ascii=False), flush=True)


def archive_is_newer(live: str, arch: str) -> tuple[bool, str]:
    """Does the archive hold a newer copy of anything this sandbox has?

    An rsync dry run with the host's flags (-rlptD; without its excludes, which
    only costs the walk) names what differs; a differing file whose archived
    copy is the NEWER one was most likely written by another sandbox of the
    item after this one last wrote. Returns (newer, the file or the error).

    Names as BYTES, unescaped (`-8`): in a C locale rsync prints a non-ASCII
    name as `\\#346…`, the stat of that fails, and the check was silently off
    for every such file (review round 4)."""
    r = subprocess.run(
        ["rsync", "-rlptDn8", "--out-format=%n", f"{live}/", f"{arch}/"],
        capture_output=True,
    )
    if r.returncode != 0:
        err = r.stderr.decode(errors="replace").strip()[:160]
        return False, f"rsync exit {r.returncode}: {err}"
    for p in r.stdout.split(b"\n"):
        if not p or p.endswith(b"/"):
            continue
        try:
            theirs = os.lstat(os.fsencode(arch) + b"/" + p).st_mtime
            mine = os.lstat(os.fsencode(live) + b"/" + p).st_mtime
        except OSError:
            continue  # only on one side: nothing to be newer than
        if theirs > mine:
            return True, p.decode(errors="replace")
    return False, ""


def last_writer(item: str) -> str | None:
    """The sandbox the archive's stamp names as its last successful writer;
    None when there is no stamp to read (a host that writes none)."""
    try:
        with open(f"{nfs}/{item}.persisted") as f:
            rid = json.load(f).get("rid")
    except (OSError, ValueError, AttributeError):
        return None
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

per_item = collections.Counter(s["item_id"] for s in listing if s["item_id"])
counts: collections.Counter[str] = collections.Counter()
blocked = False

for s in listing:
    rid, item = s["remote_id"], s["item_id"]
    why = ""
    extra: dict[str, object] = {}
    if not os.path.isdir(f"{root}/{rid}"):
        # The host lists it and it is not here: this script is looking in
        # another root than the host uses. Every sandbox would read as not
        # ready, nothing would be written, and the pipeline would go on.
        counts["failed"] += 1
        say(rid=rid, item=item, action="failed", why=f"no {root}/{rid}: is the root the host's?")
        continue
    if not item:
        why = "no_item"
    elif not os.path.exists(f"{root}/{rid}/.ready"):
        why = "not_ready"
    elif per_item[item] > 1:
        why = "duplicate"
    elif (writer := last_writer(item)) is not None:
        # The stamp is exact, so it decides alone — no file comparison, which
        # reads an older file copied over a newer one as "stale" too.
        if writer != rid:
            why = "other_writer"
            extra = {"last_writer": writer}
    else:
        newer, detail = archive_is_newer(f"{root}/{rid}/root", f"{nfs}/{item}")
        if newer:
            why = "archive_newer"
            extra = {"file": detail}  # one file the archive has a newer copy of
        elif detail:
            counts["failed"] += 1
            say(rid=rid, item=item, action="failed", why=detail)
            continue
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
