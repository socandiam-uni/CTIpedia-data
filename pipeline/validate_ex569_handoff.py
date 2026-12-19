#!/usr/bin/env python3
import argparse, csv, json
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

def dec(r):
    return str(
        (r.get("pdf_resolution") or {}).get("final_decision")
        or (r.get("screening") or {}).get("exclude_code")
        or "PROCEED"
    ).strip().upper()

def main():
    ap = argparse.ArgumentParser(description="Validate final handoff: only PROCEED records may have active document mappings; accepted prefilled EX1-7 (except EX8) and EX9 remain terminal.")
    ap.add_argument("--master", required=True)
    ap.add_argument("--mapping", required=True)
    ap.add_argument("--skip-path-existence-check", action="store_true")
    a = ap.parse_args()

    rows = load_jsonl(a.master)
    by = {r["record_id"]: r for r in rows}
    problems = []
    if len(by) != len(rows):
        problems.append("duplicate master record_id")

    with Path(a.mapping).open(encoding="utf-8-sig", newline="") as f:
        maps = list(csv.DictReader(f))
    mids = [r.get("record_id", "").strip() for r in maps]
    paths = [r.get("pdf_path", "").strip() for r in maps]

    if len(mids) != len(set(mids)):
        problems.append("duplicate mapping record_id")
    if len([p.casefold() for p in paths]) != len(set(p.casefold() for p in paths)):
        problems.append("duplicate mapping path")

    decisions = {rid: dec(r) for rid, r in by.items()}
    unexpected = {rid: d for rid, d in decisions.items() if d not in ALLOWED_FINAL}
    if unexpected:
        problems.append(f"forbidden final decisions: {Counter(unexpected.values())}")

    candidates = {rid for rid, d in decisions.items() if d == "PROCEED"}
    terminal = {rid for rid, d in decisions.items() if d in TERMINAL}

    if set(mids) != candidates:
        problems.append(f"mapping != PROCEED candidate set missing={len(candidates-set(mids))} extra={len(set(mids)-candidates)}")

    if not a.skip_path_existence_check:
        missing = [p for p in paths if not Path(p).exists()]
        if missing:
            problems.append(f"{len(missing)} mapped paths do not exist; sample={missing[:10]}")

    terminal_paths = [
        rid for rid in terminal
        if (by[rid].get("pdf_path") or (by[rid].get("local_pdf") or {}).get("pdf_path"))
    ]
    if terminal_paths:
        problems.append(f"{len(terminal_paths)} terminal EX1-EX7/EX9 records still carry active paths")

    result = {
        "status": "PASS" if not problems else "FAIL",
        "records": len(rows),
        "decision_counts": dict(Counter(dec(r) for r in rows)),
        "candidate_records": len(candidates),
        "terminal_records": len(terminal),
        "terminal_codes": sorted(TERMINAL),
        "mapping_rows": len(maps),
        "problems": problems,
    }
    print(json.dumps(result, ensure_ascii=False, indent=2))
    raise SystemExit(0 if not problems else 1)

if __name__ == "__main__":
    main()
