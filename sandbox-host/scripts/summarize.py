"""Fold every host pod's `check_live.py` output into one report. Read-only.

Run on your own machine over what the pods printed (docs/plan-host-persist-stamp.md):

    for p in $PODS; do
      kubectl exec -i -n <ns> $p -- env HOST_TOKEN=<token> python - < check_live.py
    done > live.jsonl
    python3 summarize.py live.jsonl

Every heading prints even when nothing is under it, so an empty section reads
"checked, nothing found" — and a pod that could not be asked is its own section:
counted as nothing wrong, a fleet where no pod answered would read as healthy.
A pod whose `kubectl exec` never ran prints nothing at all, so the first section
lists the pods that FINISHED: hold its count against the number of host pods.
"""

import collections
import json
import sys


def _items(rows: list[dict]) -> dict[str, list[dict]]:
    by_item: dict[str, list[dict]] = collections.defaultdict(list)
    for r in rows:
        if r.get("item"):
            by_item[r["item"]].append(r)
    return by_item


def _sandbox(r: dict) -> str:
    return f"{r['pod']} {r['rid']}"


def main(path: str) -> None:
    with open(path) as f:
        rows = [json.loads(line) for line in f if line.strip().startswith("{")]
    failed = [r for r in rows if "status" in r or "error" in r]
    sandboxes = [r for r in rows if "rid" in r]
    finished = {r["pod"]: r["checked"] for r in rows if "checked" in r}
    by_item = _items(sandboxes)
    single = {item: rs[0] for item, rs in by_item.items() if len(rs) == 1}

    # Hold this list against the number of host pods: a pod whose exec never ran
    # printed nothing at all, so it can only show up as missing here.
    print("== pods that finished the check ==")
    for pod, n in finished.items():
        print(f"{pod} {n} sandboxes")

    print("== pods that could not be checked ==")
    for r in failed:
        why = r.get("error") or f"HTTP {r['status']}: {r.get('body', '')}"
        print(f"{r.get('pod')} {why}")
    # Printed sandboxes and then stopped (a crash partway): the rest are unknown.
    for pod in dict.fromkeys(r["pod"] for r in sandboxes):
        if pod not in finished:
            print(f"{pod} stopped before finishing")

    print("== the comparison itself failed ==")
    for r in sandboxes:
        if r.get("rsync_rc"):
            print(f"{r.get('item')} {_sandbox(r)} rsync exit {r['rsync_rc']}: {r.get('rsync_err')}")

    print("== more than one live sandbox for an item ==")
    for item, rs in by_item.items():
        if len(rs) > 1:
            print(item)
            for r in rs:
                print(
                    f"   {_sandbox(r)} ready={r.get('ready')} unbacked={r.get('unbacked')}"
                    f" would_roll_back={r.get('would_roll_back')} {r.get('samples')}"
                )

    print("== would roll the archive back ==")
    for item, r in single.items():
        if r.get("would_roll_back"):
            print(f"{item} {_sandbox(r)} would_roll_back={r['would_roll_back']} {r.get('samples')}")

    print("== not ready ==")
    for item, r in single.items():
        if not r.get("ready"):
            print(f"{item} {_sandbox(r)}")

    print("== changes not backed up ==")
    behind = sorted(
        (r for r in single.values() if r.get("unbacked")),
        key=lambda r: -r.get("unbacked_oldest_h", 0),
    )
    for r in behind:
        print(
            f"{r['item']} {_sandbox(r)} unbacked={r['unbacked']}"
            f" oldest={r.get('unbacked_oldest_h')}h {r.get('samples')}"
        )

    print("== archive last written by another sandbox ==")
    for item, r in single.items():
        if r.get("last_writer_is_self") is False:
            print(f"{item} {_sandbox(r)} last_writer={r.get('last_writer')}")

    print("== sandboxes with no item ==")
    for r in sandboxes:
        if not r.get("item"):
            print(_sandbox(r))


if __name__ == "__main__":
    main(sys.argv[1])
