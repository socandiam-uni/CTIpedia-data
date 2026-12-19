#!/usr/bin/env python3
from __future__ import annotations
import argparse, json
from collections import Counter
from pathlib import Path

TERMINAL = {"EX1", "EX2", "EX3", "EX4", "EX5", "EX6", "EX7", "EX9"}
ALLOWED_FINAL = TERMINAL | {"PROCEED"}

def load_jsonl(p):
    out = []
    with Path(p).open(encoding="utf-8-sig") as f:
        for line in f:
            if line.strip():
                out.append(json.loads(line))
    return out

def decision(r):
    return str(
        (r.get("pdf_resolution") or {}).get("final_decision")
        or (r.get("screening") or {}).get("exclude_code")
        or "PROCEED"
    ).strip().upper()

def main():
    ap = argparse.ArgumentParser(description="Build a deterministic PROCEED-only smoke-test set, with XML/NXML coverage when available and spread across the candidate corpus.")
    ap.add_argument("--master", required=True)
    ap.add_argument("--output", required=True)
    ap.add_argument("--count", type=int, default=30)
    a = ap.parse_args()
    if a.count <= 0:
        raise SystemExit("FATAL --count must be > 0")

    rows = load_jsonl(a.master)
    counts = Counter(decision(r) for r in rows)
    unexpected = {d: n for d, n in counts.items() if d not in ALLOWED_FINAL}
    if unexpected:
        raise SystemExit(f"FATAL unexpected final decisions in master: {unexpected}")

    cand = []
    for r in rows:
        if decision(r) != "PROCEED":
            continue
        path = str(r.get("pdf_path") or (r.get("local_pdf") or {}).get("pdf_path") or "")
        if not path:
            raise SystemExit(f"FATAL PROCEED record has no document path: {r.get('record_id')}")
        cand.append((str(r["record_id"]), path))

    cand = sorted(cand, key=lambda x: x[0])
    if len(cand) < a.count:
        raise SystemExit(f"FATAL requested {a.count} test IDs but only {len(cand)} PROCEED candidates are available")

    picked = []
    seen = set()
    def add(x):
        if x[0] not in seen and len(picked) < a.count:
            picked.append(x)
            seen.add(x[0])

    # Preserve document-format coverage without reopening any excluded record.
    xml_candidates = [x for x in cand if x[1].lower().endswith((".xml", ".nxml"))]
    for x in xml_candidates[:min(3, a.count)]:
        add(x)

    # Fill deterministically across the full PROCEED corpus instead of taking only the first IDs.
    remaining = [x for x in cand if x[0] not in seen]
    need = a.count - len(picked)
    if need > 0:
        n = len(remaining)
        for i in range(need):
            idx = min(n - 1, (i * n) // need)
            add(remaining[idx])

    # Defensive fill in case future selection rules create a duplicate index.
    for x in remaining:
        add(x)

    selected = picked[:a.count]
    Path(a.output).write_text("\n".join(x[0] for x in selected) + "\n", encoding="utf-8")
    print(json.dumps({
        "requested": a.count,
        "written": len(selected),
        "selection_rule": "PROCEED_only; up_to_3_XML_NXML; deterministic_spread_by_record_id",
        "available_proceed": len(cand),
        "xml": sum(1 for x in selected if x[1].lower().endswith((".xml", ".nxml"))),
        "source_decision_counts": dict(counts),
        "terminal_codes_excluded": sorted(TERMINAL),
    }, ensure_ascii=False, indent=2))

if __name__ == "__main__":
    main()
