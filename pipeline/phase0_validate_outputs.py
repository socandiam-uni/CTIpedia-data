#!/usr/bin/env python3
from __future__ import annotations

import argparse
import csv
import json
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8-sig").splitlines() if x.strip()]


def load_ids(path: Path) -> list[str]:
    return [x.strip() for x in path.read_text(encoding="utf-8-sig").splitlines() if x.strip()]


def main() -> None:
    ap = argparse.ArgumentParser(
        description="Validate CTIpedia Phase-0 selected-corpus outputs and optional Phase-1 export compatibility."
    )
    ap.add_argument("--output-dir", required=True)
    ap.add_argument("--expected-selected-count", type=int)
    ap.add_argument("--expected-candidate-count", type=int)
    ap.add_argument("--phase1-script")
    ap.add_argument("--phase1-workdir")
    args = ap.parse_args()

    out = Path(args.output_dir).resolve()
    problems: list[str] = []

    base = load_jsonl(out / "phase1_base_master_selected.jsonl")
    cand = load_jsonl(out / "phase1_api_candidates_selected.jsonl")
    terminal = load_jsonl(out / "phase1_terminal_manual_exclusions_selected.jsonl")
    held = load_jsonl(out / "phase1_held_for_manual_review_selected.jsonl")
    all_ids = load_ids(out / "IDs_selected_all_canonical.txt")
    candidate_ids = load_ids(out / "IDs_selected_phase1_candidates.txt")
    summary = json.loads((out / "PHASE0_REVIEW_SUMMARY.json").read_text(encoding="utf-8-sig"))

    if args.expected_selected_count is not None and len(base) != args.expected_selected_count:
        problems.append(f"selected base count {len(base)} != {args.expected_selected_count}")
    if args.expected_candidate_count is not None and len(cand) != args.expected_candidate_count:
        problems.append(f"candidate count {len(cand)} != {args.expected_candidate_count}")
    if len(all_ids) != len(base):
        problems.append(f"all-ID count {len(all_ids)} != selected base count {len(base)}")
    if len(candidate_ids) != len(cand):
        problems.append(f"candidate-ID count {len(candidate_ids)} != candidate count {len(cand)}")
    if len(set(all_ids)) != len(all_ids):
        problems.append("duplicate canonical IDs in all-selected ID file")
    if len(set(candidate_ids)) != len(candidate_ids):
        problems.append("duplicate canonical IDs in candidate ID file")
    if [r["record_id"] for r in base] != all_ids:
        problems.append("selected base order differs from all-selected canonical ID file")
    if [r["record_id"] for r in cand] != candidate_ids:
        problems.append("candidate order differs from candidate canonical ID file")
    if len(cand) + len(terminal) + len(held) != len(base):
        problems.append("candidate/terminal/held partition does not equal selected base")
    if not set(candidate_ids).issubset(set(all_ids)):
        problems.append("candidate IDs are not a subset of selected IDs")

    map_ids: list[str] = []
    with (out / "phase2_manual_pdf_map_selected.csv").open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            map_ids.append(str(row.get("record_id") or "").strip())
    if len(map_ids) != len(set(map_ids)):
        problems.append("duplicate record IDs in selected manual PDF map")
    if not set(map_ids).issubset(set(candidate_ids)):
        problems.append("selected manual PDF map contains IDs outside Phase-1 candidates")
    if set(map_ids) != set(candidate_ids):
        missing_map = sorted(set(candidate_ids) - set(map_ids))
        extra_map = sorted(set(map_ids) - set(candidate_ids))
        problems.append(
            f"final PDF handoff must map every Phase-1 candidate exactly once; "
            f"missing={len(missing_map)} extra={len(extra_map)} "
            f"sample_missing={missing_map[:10]} sample_extra={extra_map[:10]}"
        )

    pdf_audit_path = out / "current_pdf_mapping_audit.jsonl"
    if pdf_audit_path.exists():
        pdf_audit = load_jsonl(pdf_audit_path)
        candidate_set = set(candidate_ids)
        nonexistent = [
            r for r in pdf_audit
            if r.get("record_id") in candidate_set and r.get("pdf_path") and r.get("pdf_exists") is False
        ]
        if nonexistent:
            problems.append(
                f"{len(nonexistent)} final candidate document paths do not exist; "
                f"sample={[r.get('record_id') for r in nonexistent[:10]]}"
            )

    phase1_export = None
    if args.phase1_script:
        script = Path(args.phase1_script).resolve()
        workdir = Path(args.phase1_workdir).resolve() if args.phase1_workdir else script.parent
        with tempfile.TemporaryDirectory(prefix="ctipedia_phase0_phase1_") as td:
            cmd = [
                sys.executable,
                str(script),
                "-i",
                str(out / "phase1_api_candidates_selected.jsonl"),
                "-o",
                td,
                "--mode",
                "export",
                "--model",
                "gpt-5.6-luna",
                "--write-batch-jsonl",
                "--max-output-tokens",
                "1800",
            ]
            proc = subprocess.run(cmd, cwd=workdir, text=True, capture_output=True)
            if proc.returncode != 0:
                problems.append("Phase-1 export compatibility failed: " + (proc.stderr or proc.stdout)[-1000:])
            else:
                norm = load_jsonl(Path(td) / "phase1_normalized_records.jsonl")
                batch = load_jsonl(Path(td) / "phase1_openai_batch.jsonl")
                phase1_export = {
                    "normalized_records": len(norm),
                    "batch_requests": len(batch),
                    "ids_preserved": candidate_ids == [r["record_id"] for r in norm],
                    "custom_ids_match": candidate_ids == [r["custom_id"] for r in batch],
                    "phase0_context_preserved_in_normalized_records": all(
                        "phase0" in r and "identity" in r and "manual_adjudication" in r and "current_pdf" in r
                        for r in norm
                    ),
                }
                if not phase1_export["ids_preserved"]:
                    problems.append("Phase-1 normalized record IDs drifted")
                if not phase1_export["custom_ids_match"]:
                    problems.append("Phase-1 batch custom_ids drifted")
                if not phase1_export["phase0_context_preserved_in_normalized_records"]:
                    problems.append("Phase-0 provenance was lost during Phase-1 export normalization")

    result = {
        "status": "PASS" if not problems else "FAIL",
        "selection_status": summary.get("selection_status"),
        "selection_mode": summary.get("selection_mode"),
        "selected_records": len(base),
        "api_candidates": len(cand),
        "terminal": len(terminal),
        "held": len(held),
        "candidate_pdf_mappings": len(map_ids),
        "phase1_export_compatibility": phase1_export,
        "problems": problems,
    }
    (out / "PHASE0_VALIDATION.json").write_text(
        json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    print(json.dumps(result, indent=2, ensure_ascii=False))
    raise SystemExit(0 if not problems else 1)


if __name__ == "__main__":
    main()
