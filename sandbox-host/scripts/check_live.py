"""Is every live sandbox on THIS host pod backed up? Read-only.

Run inside each sandbox-host pod (docs/plan-host-persist-stamp.md):

    kubectl exec -i -n <ns> <host-pod> -- env HOST_TOKEN=<token> python - < check_live.py

For every sandbox the pod is running, compare its live working dir with the
item's NFS archive the way the host's own persist does (rsync -rlptD, dry run):

  ready            the `.ready` marker; without it every persist is skipped
  unbacked         files whose live copy is NEWER than the archive (not yet backed up)
  would_roll_back  files whose live copy is OLDER than the archive: the next
                   persist from this sandbox would overwrite the archive with them
  persisted_age_s  seconds since the archive's last SUCCESSFUL write-back
                   (`<item>.persisted`); None when no host ever stamped it
  last_writer      the sandbox that wrote it; `last_writer_is_self` False means
                   another live copy of this item is writing the same archive

One JSON line per sandbox. A request the host refuses prints one line with its
`status` and `body` instead. Stdlib only: the pod's host may be another version.
"""

import json
import os
import socket
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from datetime import datetime

# What the host's archive never holds (sandbox_host.nfs_archive.ENVIRONMENTS):
# a copy, because this runs against a host that may be another version.
# tests/test_backup_checks.py holds it to the host's own persist.
EXCLUDE = ["--exclude=node_modules", "--exclude=.venv"]

# Unset, the host uses `<tempdir>/sandbox-host` (LocalProcessSandbox's default;
# the shipped manifest sets no root), so the check must too.
# tests/test_backup_checks.py holds this to the host's own default.
root = os.environ.get("SANDBOX_HOST_ROOT") or os.path.join(tempfile.gettempdir(), "sandbox-host")
nfs = os.environ.get("SANDBOX_HOST_NFS_ROOT")
url = os.environ.get("CHECK_HOST_URL", "http://localhost:8000")
pod = socket.gethostname()
if not nfs:
    # No archive: nothing to compare a sandbox against, so this check does not
    # apply to this host at all.
    print(json.dumps({"pod": pod, "error": "SANDBOX_HOST_NFS_ROOT unset: no archive here"}))
    raise SystemExit(0)

headers = {}
if os.environ.get("HOST_TOKEN"):
    headers["x-sandbox-host-token"] = os.environ["HOST_TOKEN"]
# The pod's own host, directly: a pod with an http_proxy would otherwise send
# even localhost to the proxy, which answers 401 (seen 2026-12-02).
direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))
try:
    resp = direct.open(urllib.request.Request(f"{url}/sandboxes", headers=headers), timeout=10)
    listing = json.load(resp)["sandboxes"]
    if not isinstance(listing, list):
        raise TypeError(f"`sandboxes` is a {type(listing).__name__}, not a list")
except urllib.error.HTTPError as e:
    print(
        json.dumps(
            {
                "pod": pod,
                "status": e.code,
                "sent_headers": sorted(headers),
                "body": e.read()[:300].decode(errors="replace"),
            }
        )
    )
    raise SystemExit(0) from None
except (OSError, ValueError, KeyError, TypeError) as e:
    # Not reached (URLError is an OSError), or an answer of the wrong shape (not
    # JSON, not an object, no list of sandboxes). Said on stdout like every other
    # outcome: a pod that prints nothing is a pod the summary cannot list as
    # unchecked.
    print(json.dumps({"pod": pod, "error": f"{type(e).__name__}: {e}"}))
    raise SystemExit(0) from None

now = time.time()
for s in listing:
    rid, item = s["remote_id"], s["item_id"]
    live = f"{root}/{rid}/root"
    rec: dict[str, object] = {
        "pod": pod,
        "rid": rid,
        "item": item,
        "ready": os.path.exists(f"{root}/{rid}/.ready"),
    }
    if item:
        arch = f"{nfs}/{item}"
        r = subprocess.run(
            ["rsync", "-rlptDn", *EXCLUDE, "--out-format=%n", f"{live}/", f"{arch}/"],
            capture_output=True,
            text=True,
        )
        newer: list[tuple[str, float]] = []
        older: list[tuple[str, float]] = []
        for p in r.stdout.splitlines():
            if not p or p.endswith("/"):
                continue
            try:
                lm = os.lstat(f"{live}/{p}").st_mtime
            except OSError:
                continue
            try:
                am: float | None = os.lstat(f"{arch}/{p}").st_mtime
            except OSError:
                am = None
            (older if am is not None and am > lm else newer).append((p, lm))
        rec.update(
            unbacked=len(newer),
            unbacked_oldest_h=round((now - min(m for _, m in newer)) / 3600, 1) if newer else 0,
            would_roll_back=len(older),
            samples=[p for p, _ in (older or newer)[:3]],
            rsync_rc=r.returncode,
            rsync_err=r.stderr.strip()[:160],
        )
        try:
            with open(f"{nfs}/{item}.persisted") as f:
                stamp = json.load(f)
        except (OSError, ValueError):
            stamp = None
        if stamp is None:
            rec.update(persisted_age_s=None, last_writer=None, last_writer_is_self=None)
        else:
            ts = datetime.fromisoformat(stamp["ts"]).timestamp()
            rec.update(
                persisted_age_s=int(now - ts),
                last_writer=stamp.get("rid"),
                last_writer_is_self=stamp.get("rid") == rid,
            )
    print(json.dumps(rec, ensure_ascii=False))

# The closing row: only a pod that printed it was checked. A pod with no
# sandboxes otherwise printed nothing, exactly like one whose exec never ran.
print(json.dumps({"pod": pod, "checked": len(listing)}))
