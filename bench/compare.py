#!/usr/bin/env python3
"""Print a comparison table from bench/run.sh result files.

    python3 bench/compare.py bench/results/main.jsonl bench/results/uniffi-0.33.jsonl

The first file is the baseline; later files get a delta column against it.
"""
import json
import sys
from collections import OrderedDict


def load(path):
    rows = OrderedDict()
    label = path
    for line in open(path):
        d = json.loads(line)
        label = d.get("label", label)
        rows[(d["lang"], d["scenario"])] = d
    return label, rows


def metric(d):
    # Bandwidth for transfers, latency for rpc.
    return (d["mb_s"], "MiB/s") if "mb_s" in d and d.get("bytes") else (d["us_per_op"], "µs/op")


def fmt(d):
    v, unit = metric(d)
    return f"{v:8.1f} {unit} (cpu {d['cpu_s']:.2f}s)"


def main(paths):
    sets = [load(p) for p in paths]
    keys = list(OrderedDict.fromkeys(k for _, rows in sets for k in rows))
    head = ["lang", "scenario"] + [label for label, _ in sets]
    if len(sets) > 1:
        head += [f"Δ {label}" for label, _ in sets[1:]]
    print("| " + " | ".join(head) + " |")
    print("|" + "---|" * len(head))
    for k in keys:
        cells = [k[0], k[1]]
        base = sets[0][1].get(k)
        for _, rows in sets:
            cells.append(fmt(rows[k]) if k in rows else "–")
        for _, rows in sets[1:]:
            d = rows.get(k)
            if not (base and d):
                cells.append("–")
                continue
            b, unit = metric(base)
            v, _ = metric(d)
            better = v / b if unit == "MiB/s" else b / v  # >1 means faster
            cells.append(f"{(better - 1) * 100:+.0f}%")
        print("| " + " | ".join(cells) + " |")


if __name__ == "__main__":
    main(sys.argv[1:])
