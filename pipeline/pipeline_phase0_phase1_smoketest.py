#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any


def run(cmd: list[str], *, cwd: Path, log: Path) -> None:
    proc = subprocess.run(cmd, cwd=cwd, text=True, capture_output=True)
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text(
        "$ " + " ".join(cmd) + "\n\nSTDOUT\n" + proc.stdout + "\nSTDERR\n" + proc.stderr,
        encoding="utf-8",
    )
    if proc.returncode != 0:
        raise RuntimeError(f"Command failed ({proc.returncode}); see {log}")


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8-sig").splitlines() if x.strip()]


def simulated_phase1_result(record: dict[str, Any]) -> dict[str, Any]:
    rid = record["record_id"]
    title = record.get("title") or ""
    return {
        "custom_id": rid,
        "record_id": rid,
        "screening": {
            "S1_cyber_context": "explicit",
            "S2_cti_signal": "explicit_cti",
            "S3_cti_centrality_tka": "core",
            "S4_document_scholarliness": "scholarly",
            "S5_study_nature_guess": "empirical",
            "S6_secondary_study_guess": False,
            "S7_hidden_cti_flag": False,
            "S8_standards_format_flag": False,
            "decision": "include_candidate",
            "exclude_code": None,
            "confidence": "HIGH",
            "evidence_title": [title] if title else [],
            "evidence_keywords": [],
            "evidence_abstract": [],
        },
        "routing": {
            "to_phase2": True,
            "phase2_priority": "high",
            "manual_review_needed": False,
            "manual_review_reason": [],
            "include_strength": "clear",
        },
        "rq_hint": {
            "rq1_definition_hint": "possible",
            "rq2_process_hint": "likely",
            "rq3_trends_hint": "possible",
        },
        "cti_role": {"role": "central_object", "terminology": "exact_cti"},
        "granularity": {
            "analytical_unit": "paper_or_article",
            "container_issue": "none",
            "requires_chapter_level_screening": False,
            "parent_child_action": "none",
        },
        "soft_exclusion_pressure": [],
        "phase1_evidence_sufficiency": "strong",
    }


def main() -> None:
    ap = argparse.ArgumentParser(description="Offline Phase-0 -> Phase-1 stable-ID/provenance smoke test")
    ap.add_argument("--legacy-master", required=True)
    ap.add_argument("--todo-xlsx", required=True)
    ap.add_argument("--manual-pdf-map", required=True)
    ap.add_argument("--bib")
    ap.add_argument("--work-dir", required=True)
    args = ap.parse_args()

    package = Path(__file__).resolve().parent
    bib = Path(args.bib).resolve() if args.bib else package / "test_data" / "example_phase0_identity_sample.bib"
    work = Path(args.work_dir).resolve()
    if work.exists():
        shutil.rmtree(work)
    phase0 = work / "00_phase0"
    export = work / "01_phase1_export"
    imported = work / "02_phase1_import"
    logs = work / "logs"
    work.mkdir(parents=True, exist_ok=True)

    run(
        [
            sys.executable,
            str(package / "phase0_prepare_corpus.py"),
            "--bib",
            str(bib),
            "--legacy-master",
            str(Path(args.legacy_master).resolve()),
            "--todo-xlsx",
            str(Path(args.todo_xlsx).resolve()),
            "--manual-pdf-map",
            str(Path(args.manual_pdf_map).resolve()),
            "--output-dir",
            str(phase0),
            "--no-check-pdf-exists",
        ],
        cwd=package,
        log=logs / "phase0.log",
    )
    summary = json.loads((phase0 / "PHASE0_REVIEW_SUMMARY.json").read_text(encoding="utf-8"))
    if summary.get("selection_status") != "PASS":
        raise RuntimeError("Sample selection did not pass Phase 0")
    selected = int(summary["counts"]["selected_records"])
    candidates = int(summary["counts"]["selected_api_candidates"])

    run(
        [
            sys.executable,
            str(package / "phase0_validate_outputs.py"),
            "--output-dir",
            str(phase0),
            "--expected-selected-count",
            str(selected),
            "--expected-candidate-count",
            str(candidates),
            "--phase1-script",
            str(package / "phase1_screen_tka_v5_8.py"),
            "--phase1-workdir",
            str(package),
        ],
        cwd=package,
        log=logs / "phase0_validate.log",
    )

    run(
        [
            sys.executable,
            str(package / "phase1_screen_tka_v5_8.py"),
            "--input",
            str(phase0 / "phase1_api_candidates_selected.jsonl"),
            "--output-dir",
            str(export),
            "--mode",
            "export",
            "--write-batch-jsonl",
            "--model",
            "gpt-5.6-luna",
            "--max-output-tokens",
            "1800",
        ],
        cwd=package,
        log=logs / "phase1_export.log",
    )
    records = read_jsonl(export / "phase1_normalized_records.jsonl")
    simulated = export / "phase1_openai_batch_results_simulated.jsonl"
    with simulated.open("w", encoding="utf-8") as f:
        for record in records:
            f.write(json.dumps(simulated_phase1_result(record), ensure_ascii=False) + "\n")

    run(
        [
            sys.executable,
            str(package / "phase1_screen_tka_v5_8.py"),
            "--input",
            str(export / "phase1_normalized_records.jsonl"),
            "--output-dir",
            str(imported),
            "--mode",
            "import-responses",
            "--responses-jsonl",
            str(simulated),
            "--request-jsonl",
            str(export / "phase1_openai_batch.jsonl"),
            "--model",
            "gpt-5.6-luna",
            "--max-output-tokens",
            "1800",
        ],
        cwd=package,
        log=logs / "phase1_import.log",
    )
    run(
        [
            sys.executable,
            str(package / "slr_validate.py"),
            "--input",
            str(imported / "phase1_screening_master.jsonl"),
            "--model",
            "phase1_master",
            "--output-dir",
            str(imported / "validation"),
            "--prefix",
            "phase1_smoketest",
        ],
        cwd=package,
        log=logs / "phase1_validate.log",
    )

    final_rows = read_jsonl(imported / "phase1_screening_master.jsonl")
    candidate_ids = [x.strip() for x in (phase0 / "IDs_selected_phase1_candidates.txt").read_text(encoding="utf-8").splitlines() if x.strip()]
    final_ids = [r["record_id"] for r in final_rows]
    context_ok = all(
        all(k in r for k in ["phase0", "identity", "manual_adjudication", "current_pdf"])
        for r in final_rows
    )
    result = {
        "status": "PASS" if final_ids == candidate_ids and context_ok else "FAIL",
        "sample_bib_entries": int(summary["counts"]["bib_entries"]),
        "canonical_records": selected,
        "phase1_candidates": candidates,
        "terminal_manual_exclusions": int(summary["counts"]["selected_terminal_manual_exclusions"]),
        "identity_match_methods": summary.get("identity_match_methods"),
        "candidate_ids_preserved_phase0_to_phase1_import": final_ids == candidate_ids,
        "phase0_context_preserved_in_phase1_master": context_ok,
        "phase1_schema_validation": json.loads(
            (imported / "validation" / "phase1_smoketest_validation_summary.json").read_text(encoding="utf-8")
        ),
    }
    (work / "PHASE0_PHASE1_SMOKETEST_RESULT.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    raise SystemExit(0 if result["status"] == "PASS" else 1)


if __name__ == "__main__":
    main()
