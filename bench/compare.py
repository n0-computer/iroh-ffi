#!/usr/bin/env python3
"""Compare bench/run.sh result files.

Side by side (first file is the baseline):

    python3 bench/compare.py a.jsonl b.jsonl [c.jsonl ...]

Paired A/B rounds, as bench/ci-compare.sh produces them. Round i of base is
compared with round i of head, which ran right after it on the same machine,
and the median of those per-round changes is reported:

    python3 bench/compare.py --base base-1.jsonl base-2.jsonl \
        --head head-1.jsonl head-2.jsonl [--warn-below 7] [--fail-below 15]

With --fail-below, exits 1 if any (lang, scenario) got slower by more than that
many percent. Bandwidth scenarios compare MiB/s, rpc compares µs/op; in both
cases a negative change means slower.
"""
import argparse
import json
import statistics
import sys
from collections import OrderedDict


def load(path):
    rows = OrderedDict()
    label = path
    for line in open(path):
        line = line.strip()
        if not line:
            continue
        d = json.loads(line)
        label = d.get("label", label)
        rows[(d["lang"], d["scenario"])] = d
    return label, rows


def metric(d):
    """(value, unit, higher_is_better)"""
    if d.get("bytes"):
        return d["mb_s"], "MiB/s", True
    return d["us_per_op"], "µs/op", False


def change(base, head):
    """Percent change of head vs base; positive means faster."""
    b, _, up = metric(base)
    h, _, _ = metric(head)
    ratio = h / b if up else b / h
    return (ratio - 1) * 100


def fmt(d):
    v, unit, _ = metric(d)
    return f"{v:.1f} {unit} (cpu {d['cpu_s']:.2f}s)"


def side_by_side(paths):
    sets = [load(p) for p in paths]
    keys = list(OrderedDict.fromkeys(k for _, rows in sets for k in rows))
    head = ["lang", "scenario"] + [label for label, _ in sets]
    head += [f"Δ {label}" for label, _ in sets[1:]]
    print("| " + " | ".join(head) + " |")
    print("|" + "---|" * len(head))
    for k in keys:
        base = sets[0][1].get(k)
        cells = [k[0], k[1]] + [fmt(rows[k]) if k in rows else "–" for _, rows in sets]
        for _, rows in sets[1:]:
            d = rows.get(k)
            cells.append(f"{change(base, d):+.0f}%" if base and d else "–")
        print("| " + " | ".join(cells) + " |")
    return 0


def paired(base_paths, head_paths, warn, fail):
    if len(base_paths) != len(head_paths):
        sys.exit("--base and --head need the same number of rounds")
    rounds = [(load(b)[1], load(h)[1]) for b, h in zip(base_paths, head_paths)]
    keys = list(OrderedDict.fromkeys(k for b, h in rounds for k in list(b) + list(h)))

    print(f"| lang | scenario | base | head | Δ (median of {len(rounds)} rounds) | per round | cpu Δ | |")
    print("|---|---|---|---|---|---|---|---|")
    failed, warned = [], []
    for k in keys:
        pairs = [(b[k], h[k]) for b, h in rounds if k in b and k in h]
        if not pairs:
            side = "head" if any(k in h for _, h in rounds) else "base"
            print(f"| {k[0]} | {k[1]} | | | only in {side} | | | |")
            continue
        deltas = [change(b, h) for b, h in pairs]
        med = statistics.median(deltas)
        bv = statistics.median(metric(b)[0] for b, _ in pairs)
        hv = statistics.median(metric(h)[0] for _, h in pairs)
        unit = metric(pairs[0][0])[1]
        # CPU per run; positive means head used less CPU.
        cpus = [(b["cpu_s"] / h["cpu_s"] - 1) * 100 for b, h in pairs if b["cpu_s"] > 0 and h["cpu_s"] > 0]
        cpu = f"{statistics.median(cpus):+.0f}%" if cpus else "–"  # 0 where not measured (Windows)
        if fail is not None and med < -fail:
            status = "❌"
            failed.append(k)
        elif warn is not None and med < -warn:
            status = "⚠️"
            warned.append(k)
        else:
            status = "✅"
        per = " ".join(f"{d:+.0f}%" for d in deltas)
        print(f"| {k[0]} | {k[1]} | {bv:.1f} {unit} | {hv:.1f} {unit} | **{med:+.1f}%** | {per} | {cpu} | {status} |")

    print()
    print("Positive Δ means the head is faster (higher MiB/s, lower µs/op). "
          "cpu Δ is positive when the head used less CPU.")
    thresholds = []
    if warn is not None:
        thresholds.append(f"⚠️ slower than −{warn:g}%")
    if fail is not None:
        thresholds.append(f"❌ slower than −{fail:g}% (fails the check)")
    else:
        thresholds.append("report only: this check never fails")
    print("Thresholds: " + "; ".join(thresholds) + ".")
    if failed:
        print()
        print("Regressions: " + ", ".join(f"{l}/{s}" for l, s in failed))
        return 1
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("files", nargs="*")
    ap.add_argument("--base", nargs="+")
    ap.add_argument("--head", nargs="+")
    ap.add_argument("--warn-below", type=float)
    ap.add_argument("--fail-below", type=float)
    a = ap.parse_args()
    if a.base or a.head:
        return paired(a.base or [], a.head or [], a.warn_below, a.fail_below)
    if not a.files:
        ap.error("give result files, or --base/--head rounds")
    return side_by_side(a.files)


if __name__ == "__main__":
    sys.exit(main())
