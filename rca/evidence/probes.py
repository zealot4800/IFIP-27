"""Evidence from the hosts' ping mesh and the traceroutes taken on loss."""
import ipaddress
from collections import Counter, defaultdict

from .records import split_series


def probes(inc, acc):
    inv = inc.inv
    loops, stops = {}, defaultdict(list)
    for h, series in inc.snapshots("probe").items():
        ref, win = split_series(series, inc)
        if not win:
            continue
        ref_fail = Counter(tgt for _, d in ref for tgt, ok in (d.get("ok") or {}).items()
                           if not ok)
        fails = defaultdict(list)
        n_snap = len(win)
        targets = set()
        for t, d in win:
            for tgt, ok in (d.get("ok") or {}).items():
                targets.add(tgt)
                if not ok:
                    fails[tgt].append(t)
        lost = {tgt: ts for tgt, ts in fails.items()
                if len(ts) > (ref_fail[tgt] / max(1, len(ref))) * n_snap + 0.5}
        if lost:
            hn = inv.host_net(h) if inv.kind(h) == "host" else None
            gw = (inv.nodes.get(h) or {}).get("gw")
            cats = Counter()
            for tgt in lost:
                try:
                    a = ipaddress.ip_address(tgt)
                except ValueError:
                    continue
                if tgt == gw:
                    cats["gateway"] += 1
                elif hn is not None and a in hn:
                    cats["on_subnet"] += 1
                elif inv.owner(tgt) and inv.is_external(inv.owner(tgt)[0]):
                    cats["external"] += 1
                else:
                    cats["off_subnet"] += 1
            ts = sorted(t for v in lost.values() for t in v)
            n_fail = sum(len(v) for v in lost.values())
            polls = len(set(ts))
            frac = n_fail / max(1, n_snap * max(1, len(targets)))
            # loss must show in at least two polls to count; one bad poll is noise
            sev = 1.0 if (n_fail >= 3 and polls >= 2) else 0.4
            acc.add("probe_loss", "probe", h, (inv.nodes.get(h) or {}).get("iface"),
                    value=round(frac, 3), baseline=0.0, t_first=ts[0], t_last=ts[-1],
                    count=n_fail, severity=sev, node=f"dev:{h}",
                    lost={tgt: len(v) for tgt, v in sorted(lost.items())},
                    lost_owner=sorted({inv.owner(t)[0] for t in lost if inv.owner(t)}),
                    categories=dict(cats), targets=len(targets), snapshots=n_snap, polls=polls)
        # traceroutes on loss
        for t, d in win:
            tr = d.get("traceroute")
            if not tr:
                continue
            hops = [x for x in tr.get("hops", [])]
            real = [x for x in hops if x and x != "*"]
            if len(real) != len(set(real)) and len(real) >= 3:
                rep = [x for x, c in Counter(real).items() if c > 1]
                loops.setdefault(tr["dst"], (t, h, rep, hops))
            elif real:
                o = inv.owner(real[-1])
                if o and o[0] != (inv.owner(tr["dst"]) or (None,))[0]:
                    stops[o].append((t, h, tr["dst"]))
    for dst, (t, h, rep, hops) in loops.items():
        devs = sorted({inv.owner(x)[0] for x in rep if inv.owner(x)})
        acc.add("path_loop", "probe", h, None, value=dst, t_first=t, t_last=t,
                severity=1.0, node=f"dev:{h}", repeated_hops=rep, hop_devices=devs,
                hops=hops)
    for (dev, iface), hs in stops.items():
        if len(hs) < 2:
            continue
        ts = [x[0] for x in hs]
        acc.add("path_stops_at", "probe", dev, iface, value=len(hs), t_first=min(ts),
                t_last=max(ts), count=len(hs), severity=0.6,
                src_hosts=sorted({x[1] for x in hs}),
                dsts=sorted({x[2] for x in hs})[:6])
