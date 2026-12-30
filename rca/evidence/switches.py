"""Evidence from the switches' MAC tables: moves, VLAN changes, vanished hosts."""
from collections import Counter, defaultdict

from .records import gate, split_series


def switches(inc, acc, mac_owner):
    names = inc.port_names()
    for s, series in inc.snapshots("switch").items():
        ref, win = split_series(series, inc)
        if not ref or not win:
            continue
        base = {}
        for t, d in ref:
            for e in d.get("fdb") or []:
                base[(e["mac"], e["vlan"])] = e["port"]
        base_vlans = defaultdict(set)
        for (m, v) in base:
            base_vlans[m].add(v)
        moves, vlan_chg = defaultdict(list), defaultdict(list)
        last = dict(base)
        present = defaultdict(int)
        for t, d in win:
            for e in d.get("fdb") or []:
                k = (e["mac"], e["vlan"])
                present[e["mac"]] += 1
                if k in last and last[k] != e["port"]:
                    moves[e["mac"]].append((t, last[k], e["port"]))
                last[k] = e["port"]
                if e["mac"] in base_vlans and e["vlan"] not in base_vlans[e["mac"]]:
                    vlan_chg[e["mac"]].append((t, e["vlan"], e["port"]))
        ref_moves = 0
        prev = {}
        for t, d in ref:
            for e in d.get("fdb") or []:
                k = (e["mac"], e["vlan"])
                if k in prev and prev[k] != e["port"]:
                    ref_moves += 1
                prev[k] = e["port"]
        if moves:
            ts = [x[0] for h in moves.values() for x in h]
            ports = Counter(names.get((s, str(p)), f"port{p}") for h in moves.values()
                            for _, a, b in h for p in (a, b))
            n = sum(len(h) for h in moves.values())
            acc.add("mac_move", "event", s, None, value=n, baseline=ref_moves, t_first=min(ts),
                    t_last=max(ts), count=n, severity=gate(1.0 if n >= 6 else 0.5, ref_moves > 0),
                    unstable_in_reference=ref_moves > 0 or None,
                    macs=len(moves), ports=dict(ports.most_common(4)),
                    owners=sorted({mac_owner.get(m) for m in moves if mac_owner.get(m)}))
        for m, h in vlan_chg.items():
            port = names.get((s, str(h[-1][2])), f"port{h[-1][2]}")
            acc.add("mac_vlan_changed", "state", s, port, value=h[-1][1],
                    baseline=sorted(base_vlans[m]), t_first=h[0][0], t_last=h[-1][0],
                    count=len(h), severity=0.9 if len(h) >= 2 else 0.5,
                    mac=m, mac_owner=mac_owner.get(m))
        # MACs learned on an access port in the reference that vanish from the table.
        for (m, v), p in base.items():
            if present[m] == 0 and len(win) >= 3 and mac_owner.get(m) in inc.inv.hosts():
                port = names.get((s, str(p)), f"port{p}")
                info = inc.inv.iface_info(s, port) or {}
                if info.get("role") == "access":
                    # a MAC ageing out is a symptom at most: below the detection threshold
                    acc.add("mac_missing", "state", s, port, value=None, baseline=m,
                            t_first=win[0][0], t_last=win[-1][0], count=len(win),
                            severity=0.5, mac_owner=mac_owner.get(m), vlan=v)
