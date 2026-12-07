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
pack_re = re.compile(r"(.+)\.pack\.([0-9a-f]{32})-[0-9]+\.tar")
# One pass, not a scan of the whole root per item: the root holds every item.
packs_of: dict[tuple[str, str], str] = {}
for name in names:
    if m := pack_re.fullmatch(name):
        packs_of.setdefault((m.group(1), m.group(2)), name)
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
    if not gen_re.fullmatch(gen) or (item, gen) not in packs_of:
        continue
    checked += 1
    pack = os.path.join(nfs, packs_of[(item, gen)])
    # By ctime, and dirs too. A restore from backup (`rsync -a`, `cp -p`) keeps
    # the OLD mtimes, and a deletion leaves no file at all — but any write moves
    # a ctime no user can set back, and a deletion moves its directory's.
    found = subprocess.run(
        ["find", os.path.join(nfs, item), "-cnewer", pack, "-print", "-quit"],
        capture_output=True,
        text=True,
    ).stdout.strip()
    if found:
        stale += 1
        print(
            json.dumps(
                {
                    "item": item,
                    "pack": packs_of[(item, gen)],
                    "pack_age_h": round((time.time() - os.path.getmtime(pack)) / 3600, 1),
                    # A file, or the dir a file was added to / deleted from.
                    "changed_in_tree": os.path.relpath(found, nfs),
                },
                ensure_ascii=False,
            )
        )
print(json.dumps({"items_with_current_pack": checked, "pack_older_than_tree": stale}))
