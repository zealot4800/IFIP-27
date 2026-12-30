"""How far the recording of the full dataset is."""
import os
import time
from collections import Counter

from .guards import is_running
from .plan import load_manifest


def report(data):
    topologies = sorted(d for d in (os.listdir(data) if os.path.isdir(data) else ())
                        if os.path.exists(os.path.join(data, d, "manifest.jsonl")))
    if not topologies:
        print(f"nothing recorded yet under {data}")
        return
    recorded = planned = 0
    for topology in topologies:
        done, total = _one_lab(data, topology)
        recorded, planned = recorded + done, planned + total
    print(f"total {recorded}/{planned}")


def _one_lab(data, topology):
    root, (_, entries) = os.path.join(data, topology), load_manifest(data, topology)
    total = Counter(e["split"] for e in entries)
    done = Counter(e["split"] for e in entries if os.path.exists(os.path.join(root, e["id"], "label.json")))
    attic = os.path.join(root, ".attic")
    aside = Counter(why for name in (os.listdir(attic) if os.path.isdir(attic) else ())
                    for why in ("failed", "partial") if f"-{why}-" in name)
    log = _last_lines(os.path.join(root, "progress.log"))
    running, rate, left = is_running(root), _per_hour(log), len(entries) - sum(done.values())
    print(f"{topology} ({'running' if running else 'stopped'}): {sum(done.values())}/{len(entries)} done, "
          f"{aside['failed']} failed injections, {aside['partial']} interrupted"
          + (f", about {left / rate:.1f} h left at {rate:.1f}/h" if running and rate and left else ""))
    for split, n in total.items():
        print(f"  {split:18} {done[split]:4}/{n}")
    if log:
        print(f"  last: {log[-1]}")
    return sum(done.values()), len(entries)


def _last_lines(path, size=20_000):
    if not os.path.exists(path):
        return []
    with open(path, "rb") as f:
        f.seek(max(0, os.path.getsize(path) - size))
        return [line for line in f.read().decode(errors="replace").splitlines() if line]


def _per_hour(log, hours=3):
    """Incidents per hour over the last hours, from the lines '<time> [t1] <incident> done (...)'."""
    times = [time.mktime(time.strptime(line[:19], "%Y-%m-%d %H:%M:%S")) for line in log[1:]
             if " done (" in line]  # log[0] may be cut
    times = [t for t in times if t > time.time() - hours * 3600]
    return (len(times) - 1) / max(1e-6, (times[-1] - times[0]) / 3600) if len(times) >= 3 else None
