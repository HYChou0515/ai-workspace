"""Would a reaped item reopen from a pack OLDER than its archive? Read-only.

Run inside ONE sandbox-host pod — the archive is shared, once is enough
(docs/plan-host-persist-stamp.md):

    kubectl exec -i -n <ns> <host-pod> -- python - < check_packs.py

A reopen extracts `<item>.pack.<gen>-<bytes>.tar` when one exists for the item's
CURRENT generation, instead of walking the tree. Every persist moves the
generation, so a pack is normally stale by NAME the moment the tree changes. A
tree changed WITHOUT a persist (a restore from backup, a manual rsync, a
`find -delete`) leaves the pack current by name and old by content: the reopen
brings the old workspace back, and the next reconcile writes it over the tree.

One JSON line per such item, then a summary line. Walks only items that have a
current pack and stops at the first newer file. Stdlib only.
"""

import json
import os
import re
import subprocess
import time

nfs = os.environ.get("SANDBOX_HOST_NFS_ROOT")
if not nfs:
    print(json.dumps({"error": "SANDBOX_HOST_NFS_ROOT unset"}))
    raise SystemExit(0)

names = sorted(os.listdir(nfs))
gen_re = re.compile(r"[0-9a-f]{32}")
checked = stale = 0
for name in names:
    if not name.endswith(".gen"):
        continue
    item = name[: -len(".gen")]
    try:
        with open(os.path.join(nfs, name)) as f:
            gen = f.read().strip()
    except OSError:
        continue
    if not gen_re.fullmatch(gen):
        continue
    prefix = f"{item}.pack.{gen}-"
    packs = [p for p in names if p.startswith(prefix) and p.endswith(".tar")]
    if not packs:
        continue
    checked += 1
    pack = os.path.join(nfs, packs[0])
    found = subprocess.run(
        ["find", os.path.join(nfs, item), "-newer", pack, "-type", "f", "-print", "-quit"],
        capture_output=True,
        text=True,
    ).stdout.strip()
    if found:
        stale += 1
        print(
            json.dumps(
                {
                    "item": item,
                    "pack": packs[0],
                    "pack_age_h": round((time.time() - os.path.getmtime(pack)) / 3600, 1),
                    "newer_file_in_tree": os.path.relpath(found, nfs),
                },
                ensure_ascii=False,
            )
        )
print(json.dumps({"items_with_current_pack": checked, "pack_older_than_tree": stale}))
