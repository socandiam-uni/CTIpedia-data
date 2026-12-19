#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from openpyxl import load_workbook

from pipeline_contracts import (HARD_EXCLUDES, MODIFY_REVIEW_STATUS, canonical_routes, is_analytic_record, phase2_human_override,
                                rq2_synthesis_status, validate_phase2_contract)
from slr_core import iter_jsonl, load_jsonl, save_json, save_jsonl, write_xlsx
from slr_review import REVIEW_SCHEMA_VERSION


def rows(path: str | None) -> list[dict[str, Any]]:
    return load_jsonl(path) if path and Path(path).exists() else []


def id_rows(path: str | None) -> list[dict[str, Any]]:
    """Only the record_id of each row (28.11.2026, full run): the audit compares the record sets of the full-text and
    semantic files, nothing else of them; the semantic candidates alone are ~3 GB (~7.5 GB as objects)."""
    return [{"record_id": r.get("record_id")} for r in iter_jsonl(path)] if path and Path(path).exists() else []


def unique_index(data: list[dict[str, Any]], label: str, failures: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for row in data:
        rid = str(row.get("record_id") or "")
        if not rid:
            failures.append({"severity": "P0", "check": f"{label}_record_id", "record_id": "", "message": "missing record_id"})
            continue
        if rid in out:
            failures.append({"severity": "P0", "check": f"{label}_unique", "record_id": rid, "message": "duplicate record_id"})
        out[rid] = row
    return out


def audit_review_workbook(path: Path, failures: list[dict[str, Any]]) -> dict[str, Any]:
    wb = load_workbook(path, read_only=True, data_only=True)
    try:
        if "_review_metadata" not in wb.sheetnames or "review_decisions" not in wb.sheetnames:
            failures.append({"severity": "P0", "check": "review_schema", "record_id": "", "message": f"{path}: missing review sheets"})
            return {"path": str(path), "status": "FAIL"}
        # 18.11.2026: each sheet is read in one pass. ws.cell(r, c) on a read-only sheet parses the sheet from the top
        # on every call (N^2; the bundle builder of step 35 ran for hours that way); here it cost minutes at 475 rows
        meta = {str(r[0]): (r[1] if len(r) > 1 else None) for r in wb["_review_metadata"].iter_rows(min_row=2, values_only=True) if r and r[0]}
        if meta.get("schema_version") != REVIEW_SCHEMA_VERSION:
            failures.append({"severity": "P0", "check": "review_schema", "record_id": "", "message": f"{path}: schema={meta.get('schema_version')}"})
        table = [tuple(r) for r in wb["review_decisions"].iter_rows(values_only=True)]
        headers = [str(v or "") for v in (table[0] if table else ())]
        body = table[1:]

        def cell(row: tuple[Any, ...], col: int) -> Any:  # col is 1-based, as before
            return row[col - 1] if col - 1 < len(row) else None
        required = {"record_id", "auto_recommendation", "auto_reason", "reviewer_action", "author_override_action"}
        missing = sorted(required - set(headers))
        if missing:
            failures.append({"severity": "P0", "check": "review_columns", "record_id": "", "message": f"{path}: missing {missing}"})
        rid_col = headers.index("record_id") + 1 if "record_id" in headers else None
        ids: list[str] = []
        if rid_col:
            ids = [str(cell(r, rid_col) or "").strip() for r in body]
            if any(not rid for rid in ids) or len(ids) != len(set(ids)):
                failures.append({"severity": "P0", "check": "review_ids", "record_id": "", "message": f"{path}: empty/duplicate IDs"})
        step = str(meta.get("step_id", ""))
        # Only the extraction reviews have RQ status fields; the packet reviews before
        # the API submit (phase3_rq*_packet) do not (same rule as slr_review).
        if step.startswith("phase3_rq") and step.endswith("_extraction"):
            status_col = next((h for h in ("rq1_status", "rq2_status", "rq3_status") if h in headers), None)
            if not status_col:
                failures.append({"severity": "P0", "check": "review_auto_fields", "record_id": "", "message": f"{path}: missing RQ status field"})
            else:
                col = headers.index(status_col) + 1
                empty = [str(cell(r, rid_col)) for r in body if cell(r, col) in {None, ""}]
                if empty:
                    failures.append({"severity": "P0", "check": "review_auto_fields", "record_id": ",".join(empty[:5]), "message": f"{path}: empty {status_col} in {len(empty)} rows"})
        return {"path": str(path), "status": "PASS", "records": len(ids), "step_id": meta.get("step_id")}
    finally:
        wb.close()


def _left_analytic_corpus_at_25b(row: dict[str, Any]) -> bool:
    """The reviewed 25b master row of a record that left the analytic corpus by a documented decision."""
    if row.get("pipeline_continue") is False or is_analytic_record(row):
        return False
    if row.get("phase3_zero_result_route_removal"):
        return True
    decision = row.get("phase2_decision") or {}
    current = row.get("review_current") or {}
    return ((row.get("routing") or {}).get("disposition") == "BACKGROUND_KEEP"
            and decision.get("disposition") == "BACKGROUND_KEEP"
            and decision.get("review_status") in set(MODIFY_REVIEW_STATUS.values())
            and current.get("step_id") == "phase3_merged_master" and bool(str(current.get("reason") or "").strip()))


def main() -> None:
    ap = argparse.ArgumentParser(description="Audit CTIpedia Hardening v5 regression invariants.")
    ap.add_argument("--phase1-master")
    ap.add_argument("--fulltext-chunks")
    ap.add_argument("--fulltext-ready")
    ap.add_argument("--rescue-ledger")
    ap.add_argument("--semantic")
    ap.add_argument("--phase2-final", required=True)
    ap.add_argument("--phase3-master")
    ap.add_argument("--bridges")
    ap.add_argument("--shared-vectors")
    ap.add_argument("--integrated")
    ap.add_argument("--review-workbook", action="append", default=[])
    ap.add_argument("--expected-input-count", type=int)
    # S500 review 15.11.2026: paths no earlier run reached (pilot and A/B had no Phase-1 exclusion, no
    # route removal at 25b and no zero vector): records stopped at the Phase-1 review count as input, a record
    # whose last route was removed at 25b leaves the analytic corpus, a documented zero vector is no failure.
    ap.add_argument("--phase1-stop", help="Phase-1 review STOP jsonl: these records count towards the expected input")
    ap.add_argument("--phase3-merged-reviewed", help="25b REVIEWED jsonl: documents route removals that leave the analytic corpus")
    ap.add_argument("-o", "--output-dir", required=True)
    args = ap.parse_args()
    out = Path(args.output_dir)
    out.mkdir(parents=True, exist_ok=True)
    failures: list[dict[str, Any]] = []
    metrics: dict[str, Any] = {}

    datasets = {
        "phase1": rows(args.phase1_master), "fulltext": id_rows(args.fulltext_chunks),
        "fulltext_ready": id_rows(args.fulltext_ready), "rescue_ledger": rows(args.rescue_ledger), "semantic": id_rows(args.semantic),
        "phase2": rows(args.phase2_final), "phase3": rows(args.phase3_master),
        "bridges": rows(args.bridges), "shared": rows(args.shared_vectors),
        "integrated": rows(args.integrated),
    }
    indexes = {name: unique_index(data, name, failures) for name, data in datasets.items() if name not in {"bridges", "rescue_ledger"}}
    metrics["counts"] = {name: len(data) for name, data in datasets.items()}
    phase1_stop = rows(args.phase1_stop)
    metrics["phase1_stopped"] = len(phase1_stop)
    if phase1_stop and datasets["phase1"]:
        overlap = {str(r.get("record_id")) for r in phase1_stop} & {str(r.get("record_id")) for r in datasets["phase1"]}
        if overlap:
            failures.append({"severity": "P0", "check": "phase1_stop_overlap", "record_id": ",".join(sorted(overlap)[:5]), "message": "record both continued and stopped at Phase 1"})
    if args.expected_input_count is not None:
        source_count = len(datasets["phase1"] or datasets["fulltext"]) + len(phase1_stop)
        if source_count != args.expected_input_count:
            failures.append({"severity": "P0", "check": "expected_input_count", "record_id": "", "message": f"expected={args.expected_input_count} actual={source_count} (continued + stopped at Phase 1)"})

    # Full-text/rescue accounting is source-record based. Split containers may
    # create child IDs in READY, but every original record must have exactly one
    # ledger disposition and may never disappear silently.
    if datasets["phase1"] and datasets["fulltext"]:
        p1_ids, ft_ids = set(indexes["phase1"]), set(indexes["fulltext"])
        if p1_ids != ft_ids:
            failures.append({"severity": "P0", "check": "fulltext_source_accounting", "record_id": "", "message": f"missing={sorted(p1_ids-ft_ids)[:10]} extra={sorted(ft_ids-p1_ids)[:10]}"})
    if datasets["rescue_ledger"]:
        ledger_ids = [str(x.get("record_id") or "") for x in datasets["rescue_ledger"]]
        if any(not rid for rid in ledger_ids) or len(ledger_ids) != len(set(ledger_ids)):
            failures.append({"severity": "P0", "check": "rescue_ledger_ids", "record_id": "", "message": "empty or duplicate source record IDs in rescue ledger"})
        source_ids = set(indexes.get("fulltext", {}))
        if source_ids and set(ledger_ids) != source_ids:
            failures.append({"severity": "P0", "check": "rescue_ledger_coverage", "record_id": "", "message": f"missing={sorted(source_ids-set(ledger_ids))[:10]} extra={sorted(set(ledger_ids)-source_ids)[:10]}"})
        allowed_status = {"READY", "BACKGROUND_ONLY", "EXCLUDE", "MANUAL_PENDING"}
        for entry in datasets["rescue_ledger"]:
            if str(entry.get("status")) not in allowed_status:
                failures.append({"severity": "P0", "check": "rescue_unresolved", "record_id": str(entry.get("record_id") or ""), "message": f"status={entry.get('status')} error={entry.get('error')}"})
    if datasets["fulltext_ready"] and datasets["semantic"]:
        ready_ids, semantic_ids = set(indexes["fulltext_ready"]), set(indexes["semantic"])
        if ready_ids != semantic_ids:
            failures.append({"severity": "P0", "check": "semantic_ready_coverage", "record_id": "", "message": f"missing={sorted(ready_ids-semantic_ids)[:10]} extra={sorted(semantic_ids-ready_ids)[:10]}"})

    phase2 = datasets["phase2"]
    analytic_ids: set[str] = set()
    disposition_counts: Counter[str] = Counter()
    route_counts: Counter[str] = Counter()
    human_overrides: list[str] = []
    for row in phase2:
        rid = str(row.get("record_id") or "")
        try:
            validate_phase2_contract(row)
        except Exception as exc:
            failures.append({"severity": "P0", "check": "phase2_contract", "record_id": rid, "message": str(exc)})
            continue
        routing = row.get("routing") or {}
        disposition_counts[str(routing.get("disposition"))] += 1
        route_counts["_".join(canonical_routes(row)) or "none"] += 1
        if is_analytic_record(row):
            analytic_ids.add(rid)
            gate = row.get("fulltext_gate") or {}
            override = phase2_human_override(row)
            if override is not None:
                # a person included the record against the model's gate (gate 15, OVERRIDE_KEEP); the contract
                # above checked source, reason and routes - documented, counted, not a leak
                human_overrides.append(rid)
            elif not gate.get("S0_pass") or gate.get("exclude_code") in HARD_EXCLUDES:
                failures.append({"severity": "P0", "check": "analytic_leakage", "record_id": rid, "message": "S0 false or hard exclusion in analytic corpus"})
            if not canonical_routes(row):
                failures.append({"severity": "P0", "check": "no_track_leakage", "record_id": rid, "message": "analytic record without route"})
    metrics["phase2_dispositions"] = dict(disposition_counts)
    metrics["phase2_routes"] = dict(route_counts)
    metrics["analytic_records"] = len(analytic_ids)
    metrics["phase2_human_overrides"] = sorted(human_overrides)

    if datasets["phase3"]:
        phase3_ids = set(indexes["phase3"])
        # a record that a documented 25b decision took out of the analytic corpus: its last route removed after a zero
        # result (REMOVE_ROUTE), or moved to BACKGROUND_KEEP by a reviewer's MODIFY (S500 25b, 18.11.2026: 04754 and
        # 05047 after the 17b objections; the audit knew only the first path and stopped with P0)
        left_at_25b = {str(r.get("record_id")) for r in rows(args.phase3_merged_reviewed) if _left_analytic_corpus_at_25b(r)}
        metrics["phase3_left_analytic_corpus_at_25b"] = sorted(left_at_25b & analytic_ids)
        missing = analytic_ids - phase3_ids - left_at_25b
        if missing or phase3_ids - analytic_ids:
            failures.append({"severity": "P0", "check": "phase3_analytic_coverage", "record_id": "", "message": f"missing={sorted(missing)[:10]} extra={sorted(phase3_ids-analytic_ids)[:10]}"})
        for row in datasets["phase3"]:
            rid = str(row.get("record_id"))
            for route, status_key in [("A1", "rq1_status"), ("A2", "rq2_status"), ("B", "rq3_status")]:
                # a zero result accepted at 25b (MANUAL_ACCEPT_ZERO) is adjudicated, as for A1 below
                if (route in canonical_routes(row) and row.get(status_key) != "extracted" and not row.get("phase3_requires_adjudication")
                        and not row.get("phase3_zero_result_manual_acceptance")):
                    failures.append({"severity": "P0", "check": "zero_result_adjudication", "record_id": rid, "message": f"{route} status={row.get(status_key)} not flagged"})
            # Codebook v4.0-rc3: an A1 record without an accepted definition is adjudicated like a zero result.
            if ("A1" in canonical_routes(row) and row.get("rq1_definition_status") == "no_definition"
                    and not row.get("phase3_requires_adjudication") and not row.get("phase3_zero_result_manual_acceptance")):
                failures.append({"severity": "P0", "check": "rq1_definition_adjudication", "record_id": rid, "message": "A1 without accepted definition not flagged"})
            for process in row.get("rq2_process_instances") or []:
                # rc4 (F41): current pathway names (P7/P8 were the v3 names; the checks never fired)
                pathway = process.get("pathway_type")
                if pathway in {"integrated_csu_verified", "P7_integrated_CSU"} and not process.get("integrated_pathway_verified"):
                    failures.append({"severity": "P1", "check": "rq2_integrated_relation", "record_id": rid, "message": f"{pathway} without verified path"})
                if pathway in {"learning_loop_verified", "P8_learning_loop"} and not process.get("learning_loop_verified"):
                    failures.append({"severity": "P1", "check": "rq2_learning_loop_relation", "record_id": rid, "message": f"{pathway} without verified return edge"})
                if process.get("learning_loop_verified") and not (process.get("integrated_pathway_verified") and process.get("feedback_status") == "strict"):
                    failures.append({"severity": "P1", "check": "rq2_learning_loop_invariant", "record_id": rid, "message": "learning loop without integrated pathway and strict feedback (Codebook D1)"})
                returns = [r for r in process.get("process_relations") or [] if str(r.get("relation")) in {"feeds_back_to", "updates", "validates", "revokes", "rescores"}]
                if process.get("feedback_status") == "strict" and returns and all(r.get("forward_delivery_not_feedback") for r in returns):
                    failures.append({"severity": "P1", "check": "rq2_forward_delivery_feedback", "record_id": rid, "message": "strict feedback rests only on forward delivery to a consumer system"})
            for evolution in row.get("rq3_field_evolution_instances") or []:
                if evolution.get("evidence_level") == "PAPER_CONTRIBUTION" and evolution.get("field_maturity_signal"):
                    failures.append({"severity": "P1", "check": "rq3_maturity_level", "record_id": rid, "message": "paper contribution carries maturity signal"})
                if evolution.get("evidence_level") == "EXPLICIT_FIELD_CLAIM" and evolution.get("temporal_basis") in {None, "none"}:
                    failures.append({"severity": "P1", "check": "rq3_temporal_basis", "record_id": rid, "message": "field claim without temporal basis"})
                if evolution.get("operational_value_evidence_present") and not set(evolution.get("evaluation_object") or []) & {"decision_quality", "operational_outcome", "organizational_value"}:
                    failures.append({"severity": "P1", "check": "rq3_operational_value", "record_id": rid, "message": "operational value without an operational, decision or organisational evaluation object"})
                if not evolution.get("ai_ml_llm_present") and "human_ai_reconfiguration" in (evolution.get("field_maturity_signal") or []):
                    failures.append({"severity": "P1", "check": "rq3_human_ai_without_ai", "record_id": rid, "message": "human_ai_reconfiguration without AI/ML/LLM work"})
            mapping = row.get("rq3_field_mapping") or {}
            if mapping.get("temporal_evolutionary_claim") and "temporal_change_claims" in mapping and not mapping.get("temporal_change_claims"):
                failures.append({"severity": "P1", "check": "rq3_temporal_dimension", "record_id": rid, "message": "temporal dimension without a claim of change over time"})

    bridge_rows = datasets["bridges"]
    duplicate_bridge_keys: set[tuple[Any, ...]] = set()
    seen_bridge_keys: set[tuple[Any, ...]] = set()
    for bridge in bridge_rows:
        key = (
            bridge.get("record_id"), bridge.get("bridge_type"), tuple(bridge.get("source_instance_ids") or []),
            tuple(bridge.get("target_instance_ids") or []), bridge.get("relation"),
        )
        if key in seen_bridge_keys:
            duplicate_bridge_keys.add(key)
        seen_bridge_keys.add(key)
        if bridge.get("bridge_evidence_type") == "coded_relation_bridge":
            targets = bridge.get("target_instance_ids") or []
            if bridge.get("bridge_type") in {"rq1_rq3", "rq2_rq3"} and not any("CONSTRUCT" in str(target) for target in targets):
                failures.append({"severity": "P1", "check": "cartesian_bridge", "record_id": str(bridge.get("record_id")), "message": "coded RQ3 bridge targets individual instances"})
    if duplicate_bridge_keys:
        failures.append({"severity": "P1", "check": "duplicate_bridges", "record_id": "", "message": f"duplicate bridge relations={len(duplicate_bridge_keys)}"})

    if datasets["shared"]:
        adjudicated_phase3_ids = {
            str(row.get("record_id")) for row in datasets["phase3"] if not row.get("phase3_requires_adjudication")
        }
        shared_ids = set(indexes["shared"])
        if shared_ids != adjudicated_phase3_ids:
            failures.append({"severity": "P0", "check": "shared_vector_coverage", "record_id": "", "message": f"missing={sorted(adjudicated_phase3_ids-shared_ids)[:10]} extra={sorted(shared_ids-adjudicated_phase3_ids)[:10]}"})
        documented_zero = []
        for row in datasets["shared"]:
            if row.get("vector_status") != "POPULATED":
                # the same rule as the integration (phase4_build_cross_rq_integration): an A2 record without an own
                # process (D41, re-audit N03) or a zero result accepted at 25b is documented, not a failure
                base = indexes.get("phase3", {}).get(str(row.get("record_id"))) or {}
                if rq2_synthesis_status(base) == "no_own_process" or base.get("phase3_zero_result_manual_acceptance"):
                    documented_zero.append(str(row.get("record_id")))
                    continue
                failures.append({"severity": "P0", "check": "shared_vector_zero", "record_id": str(row.get("record_id")), "message": "zero vector requires adjudication"})
        metrics["shared_vector_zero_documented"] = sorted(documented_zero)

    for row in datasets["integrated"]:
        rid = str(row.get("record_id"))
        source_ids = ((row.get("evidence_layer") or {}).get("source_instance_ids") or [])
        atom_ids = ((row.get("evidence_layer") or {}).get("evidence_atom_ids") or [])
        if not source_ids or not atom_ids:
            failures.append({"severity": "P0", "check": "integrated_empty", "record_id": rid, "message": "missing source instances or evidence atoms"})
        if rid not in analytic_ids:
            failures.append({"severity": "P0", "check": "integrated_nonanalytic", "record_id": rid, "message": "integrated record not analytic in Phase 2"})

    review_reports = [audit_review_workbook(Path(path), failures) for path in args.review_workbook]
    metrics["review_workbooks"] = review_reports
    metrics["failure_counts"] = dict(Counter(item["severity"] for item in failures))
    status = "PASS" if not failures else "FAIL"
    summary = {"status": status, "metrics": metrics, "failures": len(failures)}
    save_json(out / "pipeline_regression_audit_summary.json", summary)
    save_jsonl(out / "pipeline_regression_audit_failures.jsonl", failures)
    write_xlsx(failures, out / "pipeline_regression_audit_failures.xlsx", [(key, key) for key in ["severity", "check", "record_id", "message"]], sheet_name="failures")
    write_xlsx([
        {"metric": key, "value": json.dumps(value, ensure_ascii=False, sort_keys=True)} for key, value in metrics.items()
    ], out / "pipeline_regression_audit_metrics.xlsx", [("metric", "metric"), ("value", "value")], sheet_name="metrics")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if failures:
        raise SystemExit(2)


if __name__ == "__main__":
    main()
