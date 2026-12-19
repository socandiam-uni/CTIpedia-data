#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path
from typing import Any

from pipeline_contracts import canonical_routes, is_analytic_record, non_own_processes, own_processes, rq2_synthesis_status, validate_phase2_contract
from slr_core import build_pipeline_meta, ensure_dir, load_jsonl, save_jsonl, write_xlsx
from slr_models import Phase3MergedMaster
from slr_review import write_review_artifacts


def safe(path: str | None) -> list[dict[str, Any]]:
    return load_jsonl(path) if path and Path(path).exists() else []


def idx(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for row in rows:
        rid = str(row.get("record_id") or "")
        if not rid:
            continue
        if rid in out:
            raise ValueError(f"duplicate Phase-3 response for record_id={rid}")
        out[rid] = row
    return out


def invalid_ids(paths: list[str | None]) -> set[str]:
    out: set[str] = set()
    for path in paths:
        for row in safe(path):
            rid = str(row.get("record_id") or "")
            if not rid:
                custom = str(row.get("custom_id") or "")
                rid = custom.split(":", 1)[-1] if custom else ""
            if rid:
                out.add(rid)
    return out


def status(routed: bool, result: dict[str, Any] | None, invalid: bool, instances: list[Any]) -> str:
    if not routed:
        return "not_routed"
    if invalid:
        return "invalid_response"
    if result is None:
        return "missing_response"
    if result.get("review_included_in_synthesis") is False or result.get("pipeline_continue") is False:
        return "review_excluded"
    return "extracted" if instances else "routed_zero_instances"


def main() -> None:
    ap = argparse.ArgumentParser(description="Merge Phase-3 outputs for canonical analytic records only.")
    ap.add_argument("--phase2-master", required=True)
    ap.add_argument("--rq1-master")
    ap.add_argument("--rq2-master")
    ap.add_argument("--rq3-master")
    ap.add_argument("--rq1-invalid")
    ap.add_argument("--rq2-invalid")
    ap.add_argument("--rq3-invalid")
    ap.add_argument("-o", "--output-dir", default="phase3_merged_out")
    args = ap.parse_args()
    out = ensure_dir(args.output_dir)

    all_bases = load_jsonl(args.phase2_master)
    analytic_bases: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    for base in all_bases:
        validate_phase2_contract(base)
        if is_analytic_record(base):
            analytic_bases.append(base)
        else:
            skipped.append({
                "record_id": base.get("record_id"), "title": base.get("title"),
                "disposition": (base.get("routing") or {}).get("disposition"),
                "analytic_routes": canonical_routes(base), "reason": "not_in_analytic_corpus",
            })

    r1 = idx(safe(args.rq1_master))
    r2 = idx(safe(args.rq2_master))
    r3 = idx(safe(args.rq3_master))
    invalid = {
        "rq1": invalid_ids([args.rq1_invalid]),
        "rq2": invalid_ids([args.rq2_invalid]),
        "rq3": invalid_ids([args.rq3_invalid]),
    }
    expected_ids = {str(base.get("record_id")) for base in analytic_bases}
    unexpected = {
        "rq1": sorted(set(r1) - expected_ids),
        "rq2": sorted(set(r2) - expected_ids),
        "rq3": sorted(set(r3) - expected_ids),
    }
    if any(unexpected.values()):
        raise ValueError(f"Phase-3 outputs contain non-analytic or unknown records: {unexpected}")

    merged: list[dict[str, Any]] = []
    coverage: list[dict[str, Any]] = []
    zero_ledger: list[dict[str, Any]] = []
    no_own_ledger: list[dict[str, Any]] = []
    for base in analytic_bases:
        rid = str(base.get("record_id"))
        routes = set(canonical_routes(base))
        a, b, c = r1.get(rid), r2.get(rid), r3.get(rid)
        d1 = list((a or {}).get("definition_instances") or [])
        l1 = list((a or {}).get("intelligence_lineage_instances") or [])
        bc = list((a or {}).get("boundary_concept_instances") or [])
        p2 = list((b or {}).get("process_instances") or [])
        e3 = list((c or {}).get("field_evolution_instances") or [])
        st1 = status("A1" in routes, a, rid in invalid["rq1"], d1 + l1 + bc)
        st2 = status("A2" in routes, b, rid in invalid["rq2"], p2)
        st3 = status("B" in routes, c, rid in invalid["rq3"], e3)
        zero_tracks: list[str] = []
        for track, routed_flag, track_status in [
            ("A1", "A1" in routes, st1), ("A2", "A2" in routes, st2), ("B", "B" in routes, st3),
        ]:
            if routed_flag and track_status != "extracted":
                zero_tracks.append(track)
                zero_ledger.append({
                    "record_id": rid, "title": base.get("title"), "track": track,
                    "status": track_status, "required_action": "REEXTRACT_OR_REMOVE_ROUTE_OR_MANUAL_ACCEPT_ZERO",
                })
        # Codebook v4.0-rc3 (L7 pilot): A1 is the definition corpus. An A1 record whose RQ1
        # result holds only lineage or boundary instances keeps them, but its route is
        # adjudicated like a zero result (REMOVE_ROUTE, MANUAL_ACCEPT_ZERO or REEXTRACT).
        rq1_definition_status = "not_routed" if "A1" not in routes else ("definitions" if d1 else ("no_definition" if st1 == "extracted" else st1))
        if rq1_definition_status == "no_definition":
            zero_tracks.append("A1")
            zero_ledger.append({
                "record_id": rid, "title": base.get("title"), "track": "A1",
                "status": "routed_no_definition", "required_action": "REEXTRACT_OR_REMOVE_ROUTE_OR_MANUAL_ACCEPT_ZERO",
            })
        # re-audit N01/N03: the request provenance of the RQ2 answer travels with the record (an instance without
        # instance_origin in an rc9 answer is never own), and the A2 track gets a visible synthesis status
        rq2_origin_required = bool((b or {}).get("rq2_instance_origin_required"))
        row = {
            **base,
            "rq1_status": st1, "rq2_status": st2, "rq3_status": st3,
            "rq1_definition_status": rq1_definition_status,
            "rq1_definition_instances": d1 if st1 == "extracted" else [],
            "rq1_intelligence_lineage_instances": l1 if st1 == "extracted" else [],
            "rq1_boundary_concept_instances": bc if st1 == "extracted" else [],
            "rq2_process_summary": (b or {}).get("paper_level_process_summary") if st2 == "extracted" else None,
            "rq2_process_instances": p2 if st2 == "extracted" else [],
            "rq2_instance_origin_required": rq2_origin_required,
            "rq2_request_prompt_version": (b or {}).get("rq2_request_prompt_version"),
            "rq3_paper_meta": (c or {}).get("paper_meta") if st3 == "extracted" else None,
            "rq3_field_mapping": (c or {}).get("rq3_field_mapping") if "B" in routes and c is not None else None,
            "rq3_field_evolution_instances": e3 if st3 == "extracted" else [],
            "phase3_zero_result_tracks": zero_tracks,
            "phase3_requires_adjudication": bool(zero_tracks),
            "phase3_source_versions": {
                "rq1": (a or {}).get("pipeline"), "rq2": (b or {}).get("pipeline"), "rq3": (c or {}).get("pipeline"),
            },
            "phase3_reproducibility": {
                "rq1": (a or {}).get("reproducibility"),
                "rq2": (b or {}).get("reproducibility"),
                "rq3": (c or {}).get("reproducibility"),
            },
            "pipeline": build_pipeline_meta(
                "phase3", model="deterministic_merge", service_tier="auto",
                prompt_version="phase3_analytic_only_coverage_merge_v4",
            ),
        }
        row["rq2_own_process_count"] = len(own_processes(row))
        row["rq2_non_own_process_count"] = len(non_own_processes(row))
        row["rq2_synthesis_status"] = rq2_synthesis_status(row)
        if row["rq2_synthesis_status"] == "no_own_process":
            no_own_ledger.append({
                "record_id": rid, "title": base.get("title"), "analytic_routes": sorted(routes),
                "rq2_instances": len(row["rq2_process_instances"]),
                "instances_by_origin": dict(Counter(str(p.get("instance_origin") or "without_origin") for p in row["rq2_process_instances"])),
                "origin_references": sorted({str(p.get("origin_reference")) for p in row["rq2_process_instances"] if p.get("origin_reference")}),
                "consequence": ("A2 only: no RQ2 evidence and no other route - excluded from the cross-RQ integration (reason rq2_no_own_process)"
                                if routes == {"A2"} else "A2 adds no process to the synthesis; the other routes stay"),
            })
        Phase3MergedMaster.model_validate(row)
        merged.append(row)
        coverage.append({
            "record_id": rid, "title": base.get("title"), "analytic_routes": sorted(routes),
            "rq1_status": st1, "rq1_definition_status": rq1_definition_status,
            "rq1_definitions": len(row["rq1_definition_instances"]),
            "rq1_instances": len(row["rq1_definition_instances"]) + len(row["rq1_intelligence_lineage_instances"]) + len(row["rq1_boundary_concept_instances"]),
            "rq2_status": st2, "rq2_instances": len(row["rq2_process_instances"]),
            "rq2_own_instances": row["rq2_own_process_count"], "rq2_synthesis_status": row["rq2_synthesis_status"],
            "rq3_status": st3, "rq3_instances": len(row["rq3_field_evolution_instances"]),
            "phase3_requires_adjudication": bool(zero_tracks), "zero_result_tracks": zero_tracks,
        })

    save_jsonl(out / "phase3_codebook_master.jsonl", merged)
    save_jsonl(out / "phase3_nonanalytic_skipped.jsonl", skipped)
    save_jsonl(out / "phase3_zero_result_ledger.jsonl", zero_ledger)
    save_jsonl(out / "phase3_rq2_no_own_process_ledger.jsonl", no_own_ledger)
    write_xlsx(no_own_ledger, out / "phase3_rq2_no_own_process_ledger.xlsx",
               [(k, k) for k in ["record_id", "title", "analytic_routes", "rq2_instances", "instances_by_origin", "origin_references", "consequence"]],
               sheet_name="rq2_no_own_process")
    columns = [
        "record_id", "title", "analytic_routes", "rq1_status", "rq1_definition_status", "rq1_definitions", "rq1_instances",
        "rq2_status", "rq2_instances", "rq2_own_instances", "rq2_synthesis_status", "rq3_status", "rq3_instances",
        "phase3_requires_adjudication", "zero_result_tracks",
    ]
    write_xlsx(coverage, out / "phase3_coverage_matrix.xlsx", [(key, key) for key in columns], sheet_name="coverage")
    write_xlsx(zero_ledger, out / "phase3_zero_result_ledger.xlsx", [(key, key) for key in ["record_id", "title", "track", "status", "required_action"]], sheet_name="zero_results")
    write_review_artifacts(merged, out, step_id="phase3_merged_master", next_step="phase3_cross_rq_bridge")
    print(json.dumps({
        "phase2_records": len(all_bases), "analytic_records": len(merged),
        "nonanalytic_skipped": len(skipped), "zero_result_records": sum(bool(row["phase3_zero_result_tracks"]) for row in merged),
        "rq1_instances": sum(len(row["rq1_definition_instances"]) for row in merged),
        "rq2_instances": sum(len(row["rq2_process_instances"]) for row in merged),
        "rq2_own_instances": sum(row["rq2_own_process_count"] for row in merged),
        "rq2_records_no_own_process": len(no_own_ledger),
        "rq3_instances": sum(len(row["rq3_field_evolution_instances"]) for row in merged),
    }, indent=2))


if __name__ == "__main__":
    main()
