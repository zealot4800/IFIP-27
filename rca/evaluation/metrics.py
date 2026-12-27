"""Metrics from the evaluation design.

Detection    precision, recall, F1 (positive = a fault incident); false-alarm
             rate on normal incidents; seconds from injection to detection.
Diagnosis    fault-type accuracy and macro-F1; root-layer accuracy.
Localization top-1 and top-3 accuracy for device and for interface. "strict"
             needs the injected end; "link" also accepts the other end of the
             link (or the peer device for two-device faults such as l2_loop,
             routing_loop and bgp_session_failure).

Composite incidents count a type as correct when it matches any injected
fault, and a location when it matches any injected fault's location.
Interface metrics skip faults whose label has no interface.
"""
from collections import Counter, defaultdict

from ..incident import L2_ROOT_TYPES


def _f1(p, r):
    return 2 * p * r / (p + r) if p + r else 0.0


def macro_f1(y_true, y_pred):
    labels = sorted(set(y_true) | set(y_pred))
    fs = []
    for c in labels:
        if c not in y_true:
            continue  # macro over classes present in the ground truth
        tp = sum(1 for a, b in zip(y_true, y_pred) if a == c and b == c)
        fp = sum(1 for a, b in zip(y_true, y_pred) if a != c and b == c)
        fn = sum(1 for a, b in zip(y_true, y_pred) if a == c and b != c)
        p = tp / (tp + fp) if tp + fp else 0.0
        r = tp / (tp + fn) if tp + fn else 0.0
        fs.append(_f1(p, r))
    return sum(fs) / len(fs) if fs else 0.0


def _truth_locs(truth, inv, lenient):
    devs, ifs = set(), set()
    for f in truth["faults"]:
        devs.add(f["device"])
        if f.get("interface"):
            ifs.add(f"{f['device']}:{f['interface']}")
        if lenient:
            if f.get("peer"):
                devs.add(f["peer"])
            if f.get("interface"):
                p, pi = inv.peer_of(f["device"], f["interface"])
                if p:
                    ifs.add(f"{p}:{pi}")
                    devs.add(p)
    return devs, ifs


def score(rows):
    """rows: [{"truth": inc.truth, "pred": {...}, "inv": Inventory}] -> dict."""
    out = {"n": len(rows)}
    if not rows:
        return out
    # detection
    tp = sum(1 for r in rows if r["truth"]["type"] != "normal" and r["pred"]["detected"])
    fp = sum(1 for r in rows if r["truth"]["type"] == "normal" and r["pred"]["detected"])
    fn = sum(1 for r in rows if r["truth"]["type"] != "normal" and not r["pred"]["detected"])
    n_norm = sum(1 for r in rows if r["truth"]["type"] == "normal")
    p = tp / (tp + fp) if tp + fp else 0.0
    rc = tp / (tp + fn) if tp + fn else 0.0
    out["detection"] = {"precision": p, "recall": rc, "f1": _f1(p, rc),
                        "false_alarm_rate": (fp / n_norm) if n_norm else None,
                        "n_normal": n_norm}
    delays = [r["pred"]["t_detect"] - r["truth"]["t_inject"] for r in rows
              if r["truth"]["type"] != "normal" and r["pred"]["detected"]
              and r["pred"].get("t_detect")]
    out["detection"]["delay_s_median"] = sorted(delays)[len(delays) // 2] if delays else None
    out["detection"]["delay_s_mean"] = sum(delays) / len(delays) if delays else None
    out["detection"]["detected_before_inject"] = sum(1 for d in delays if d < 0)

    # diagnosis
    yt, yp = [], []
    layer_ok = []
    for r in rows:
        types = r["truth"]["types"]
        pt = r["pred"]["type"]
        yt.append(pt if pt in types else types[0])
        yp.append(pt)
        if r["truth"]["type"] != "normal":
            layer_ok.append(r["pred"]["layer"] == r["truth"]["root_layer"])
    out["type_accuracy"] = sum(a == b for a, b in zip(yt, yp)) / len(rows)
    out["type_macro_f1"] = macro_f1(yt, yp)
    out["layer_accuracy"] = sum(layer_ok) / len(layer_ok) if layer_ok else None

    # localization
    for mode in ("strict", "link"):
        acc = defaultdict(list)
        for r in rows:
            if r["truth"]["type"] == "normal":
                continue
            devs, ifs = _truth_locs(r["truth"], r["inv"], mode == "link")
            pd, pi = r["pred"]["devices"], r["pred"]["ifaces"]
            acc["device_top1"].append(bool(pd[:1]) and pd[0] in devs)
            acc["device_top3"].append(any(d in devs for d in pd[:3]))
            if ifs:
                acc["iface_top1"].append(bool(pi[:1]) and pi[0] in ifs)
                acc["iface_top3"].append(any(i in ifs for i in pi[:3]))
        out[f"loc_{mode}"] = {k: (sum(v) / len(v) if v else None) for k, v in acc.items()}
        out[f"loc_{mode}"]["n_iface"] = len(acc["iface_top1"])

    # per type and groups (RQ3)
    per = defaultdict(lambda: [0, 0])
    for a, b, r in zip(yt, yp, rows):
        per[r["truth"]["type"]][0] += a == b
        per[r["truth"]["type"]][1] += 1
    out["per_type"] = {k: {"acc": v[0] / v[1], "n": v[1]} for k, v in sorted(per.items())}
    groups = {
        "L2->L3 types": [i for i, r in enumerate(rows) if r["truth"]["type"] in L2_ROOT_TYPES],
        "transient": [i for i, r in enumerate(rows) if r["truth"]["transient"]],
        "composite": [i for i, r in enumerate(rows) if r["truth"]["composite"]],
    }
    out["groups"] = {g: {"acc": sum(yt[i] == yp[i] for i in ix) / len(ix), "n": len(ix)}
                     for g, ix in groups.items() if ix}
    out["confusion"] = dict(Counter(f"{a}->{b}" for a, b in zip(yt, yp) if a != b).most_common(20))
    return out


def fmt(name, s):
    def pc(x):
        return "  n/a" if x is None else f"{100 * x:5.1f}"
    d = s.get("detection", {})
    ls, ll = s.get("loc_strict", {}), s.get("loc_link", {})
    lines = [
        f"== {name}  ({s['n']} incidents, {d.get('n_normal', 0)} normal)",
        f"  detection   P {pc(d.get('precision'))}  R {pc(d.get('recall'))}  "
        f"F1 {pc(d.get('f1'))}  false-alarm {pc(d.get('false_alarm_rate'))}  "
        f"median delay {d['delay_s_median']:.1f} s" if d.get("delay_s_median") is not None else
        f"  detection   P {pc(d.get('precision'))}  R {pc(d.get('recall'))}  "
        f"F1 {pc(d.get('f1'))}  false-alarm {pc(d.get('false_alarm_rate'))}  delay n/a",
        f"  diagnosis   type acc {pc(s.get('type_accuracy'))}  macro-F1 "
        f"{pc(s.get('type_macro_f1'))}  layer acc {pc(s.get('layer_accuracy'))}",
        f"  location    device top1 {pc(ls.get('device_top1'))} top3 {pc(ls.get('device_top3'))}"
        f"  iface top1 {pc(ls.get('iface_top1'))} top3 {pc(ls.get('iface_top3'))}  (strict)",
        f"              device top1 {pc(ll.get('device_top1'))} top3 {pc(ll.get('device_top3'))}"
        f"  iface top1 {pc(ll.get('iface_top1'))} top3 {pc(ll.get('iface_top3'))}  (either link end)",
    ]
    if s.get("groups"):
        lines.append("  groups      " + "  ".join(f"{g}: {pc(v['acc'])} (n={v['n']})"
                                                 for g, v in s["groups"].items()))
    return "\n".join(lines)
