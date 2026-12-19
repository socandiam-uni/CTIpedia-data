#!/usr/bin/env python3
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator

from openpyxl import load_workbook

from pydantic import ValidationError

from pipeline_contracts import (
    AI_ASSISTED_REVIEWER, ANALYTIC_ROUTES, AUTO_ACCEPT_REVIEWER, DISPOSITIONS, HUMAN_OVERRIDE_REVIEW_STATUS, HUMAN_OVERRIDE_SOURCES,
    MODIFY_REVIEW_STATUS, OVERRIDE_KEEP, RESCUE_ACTIONS, ContractError,
    derive_rq3_fields, normalize_review_action, phase2_human_override, track_combination, validate_phase2_contract,
)
from slr_models import MODEL_REGISTRY, Phase2FulltextGate
from slr_review import REVIEW_SCHEMA_VERSION, human_decision_reason
from pipeline_repair import EXCLUSION_CATEGORIES, TECHNICAL_CAUSES, parse_rerun_params, phase2_recheck_adds_nothing, rework_target

# Fixed order (a set iterated in a different order in every Python process): relation
# reviews are applied before instance reviews, so that excluding a process instance and
# reviewing its relations in the same workbook does not fail with "relation not found".
INSTANCE_SHEETS = (
    "Definition_Instances", "Rejected_Definitions", "Lineage_Instances", "Boundary_Instances",
    "Process_Relations", "Process_Instances", "Field_Evolution_Instances", "Bridges",
)
PROTECTED_INSTANCE_FIELDS = {
    "record_id", "title", "id", "definition_instance_id", "instance_id",
    "process_instance_id", "field_evolution_instance_id", "evidence_atom_ids",
    "cti_link_evidence_atom_ids", "evidence_quote", "page", "section",
}


def iter_jsonl(path: str | Path) -> Iterator[dict[str, Any]]:
    """One row at a time (28.11.2026: the full run's semantic candidates are ~3 GB, ~7.5 GB as Python objects)."""
    with Path(path).open("r", encoding="utf-8-sig") as f:
        for line in f:
            if line.strip():
                yield json.loads(line)


def read_jsonl(path: str | Path) -> list[dict[str, Any]]:
    return list(iter_jsonl(path))


def save_jsonl(path: str | Path, rows: list[dict[str, Any]]) -> None:
    with Path(path).open("w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")


def canonical_rows_hash(rows: Iterable[dict[str, Any]]) -> str:
    """Same value as slr_review._canonical_rows_hash, computed row by row (28.11.2026: the joined text of the
    full run's ~3 GB semantic candidates was another ~6 GB in memory)."""
    h = hashlib.sha256()
    for i, r in enumerate(rows):
        if i:
            h.update(b"\n")
        h.update(json.dumps(r, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8"))
    return h.hexdigest()


def _metadata(wb) -> dict[str, Any]:
    if "_review_metadata" not in wb.sheetnames:
        raise ValueError("review workbook lacks _review_metadata; regenerate it with Pipeline Hardening v5")
    ws = wb["_review_metadata"]
    return {str(ws.cell(r, 1).value): ws.cell(r, 2).value for r in range(2, ws.max_row + 1) if ws.cell(r, 1).value}


# Column headers per sheet of the loaded workbook, for cell references in messages (rc4, F24).
_SHEET_HEADERS: dict[str, list[str]] = {}
EXCEL_ROW_KEY = "_excel_row"


def _sheet_rows(ws) -> list[dict[str, Any]]:
    headers = [str(ws.cell(1, c).value or "") for c in range(1, ws.max_column + 1)]
    _SHEET_HEADERS[ws.title] = headers
    rows = []
    for r in range(2, ws.max_row + 1):
        row = {headers[c - 1]: ws.cell(r, c).value for c in range(1, ws.max_column + 1)}
        if any(v not in {None, ""} for v in row.values()):
            row[EXCEL_ROW_KEY] = r
            rows.append(row)
    return rows


def _reject_excel_dates(row: dict[str, Any], sheet: str = "review_decisions") -> None:
    """rc4 (G8): a range typed into a cell without text format comes back as a date ("1-20" ->
    20 January). Such a value would be applied as a wrong page or chunk range; refuse it."""
    from datetime import date  # noqa: PLC0415
    for key in ("review_page_ranges", "review_add_chunk_ids", "review_analytic_routes", "review_rerun_params", "review_rework_stage"):
        value = row.get(key)
        if isinstance(value, (datetime, date)):
            raise ValueError(
                f"{_cell_ref(sheet, row, key)}: Excel stored the entry as a date ({value}); type the range as text, "
                f"e.g. '1-20 (with a leading apostrophe) or 1-20;45-60, and save again")


def _cell_ref(sheet: str, row: dict[str, Any], column: str) -> str:
    """'Sheet!BB5 (column)' for a row loaded from the workbook; the column name alone otherwise."""
    from openpyxl.utils import get_column_letter  # noqa: PLC0415
    headers = _SHEET_HEADERS.get(sheet) or []
    excel_row = row.get(EXCEL_ROW_KEY)
    if column in headers and excel_row:
        return f"{sheet}!{get_column_letter(headers.index(column) + 1)}{excel_row} ({column})"
    return f"{sheet}: {column}"


def write_open_items(out: Path, stem: str, review_file: str, items: list[str]) -> Path:
    """What keeps a review gate open, with sheet, cell and the column to edit (rc4, F24: in the
    pilot the workbook reopened without saying that two Definition_Instances rows were still
    PENDING, and an author override EXCLUDE stopped the run without naming its cell)."""
    path = out / f"{stem}_review_open_items.txt"
    lines = [f"Review-Datei: {review_file}", ""]
    lines += items or ["Keine offenen Punkte."]
    lines += ["", "Vorrang: author_override_action > reviewer_action > auto_recommendation. Ein gesetzter Author-Override",
              "gilt, bis er wieder auf PENDING steht (Begruendung/Name/Zeitpunkt des Overrides dann leeren)."]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def load_review(
    path: str | Path, source_rows: Iterable[dict[str, Any]], expected_step: str,
) -> tuple[dict[str, dict[str, Any]], dict[str, list[dict[str, Any]]]]:
    p = Path(path)
    instance_rows: dict[str, list[dict[str, Any]]] = {}
    if p.suffix.lower() == ".jsonl":
        rows = read_jsonl(p)
    else:
        wb = load_workbook(p, data_only=True)
        meta = _metadata(wb)
        if meta.get("schema_version") != REVIEW_SCHEMA_VERSION:
            raise ValueError(f"review schema mismatch: {meta.get('schema_version')!r}")
        if str(meta.get("step_id")) != expected_step:
            raise ValueError(f"review step mismatch: workbook={meta.get('step_id')!r} expected={expected_step!r}")
        actual_hash = canonical_rows_hash(source_rows)
        if str(meta.get("source_content_sha256")) != actual_hash:
            raise ValueError("review workbook was generated from a different/stale JSONL input")
        if "review_decisions" not in wb.sheetnames:
            raise ValueError("review workbook lacks review_decisions")
        rows = [r for r in _sheet_rows(wb["review_decisions"]) if r.get("record_id")]
        for name in INSTANCE_SHEETS:
            if name in wb.sheetnames:
                instance_rows[name] = [r for r in _sheet_rows(wb[name]) if r.get("record_id")]
    out: dict[str, dict[str, Any]] = {}
    for row in rows:
        rid = str(row.get("record_id") or "").strip()
        if not rid:
            raise ValueError("empty record_id in review workbook")
        if rid in out:
            raise ValueError(f"duplicate record_id in review workbook: {rid}")
        _reject_excel_dates(row)
        out[rid] = row
    return out, instance_rows


def review_origin(row: dict[str, Any]) -> str:
    """reviewer for a person's decision, ai_assisted for a decision an AI assistant prepared
    (reviewer_name AI_ASSISTED or AI_ASSISTED:<tool>), auto_accepted for a row that [A] filled."""
    name = str(row.get("reviewer_name") or "").strip().upper()
    if name == AUTO_ACCEPT_REVIEWER:
        return "auto_accepted"
    if name == AI_ASSISTED_REVIEWER or name.startswith(AI_ASSISTED_REVIEWER + ":"):
        return "ai_assisted"
    return "reviewer"


def final_action(row: dict[str, Any]) -> tuple[str, str, str]:
    """Return (action, reason, source); source is author_override, reviewer,
    auto_accepted (filled by [A], not a human review) or automatic (still pending)."""
    author = normalize_review_action(row.get("author_override_action"))
    reviewer = normalize_review_action(row.get("reviewer_action"))
    auto = normalize_review_action(row.get("auto_recommendation"))
    if author != "PENDING":
        return author, str(row.get("author_override_reason") or "").strip(), "author_override"
    if reviewer != "PENDING":
        return reviewer, str(row.get("reviewer_reason") or "").strip(), review_origin(row)
    return auto, str(row.get("auto_reason") or "").strip(), "automatic"


def _is_auto_zero_route_removal(item: dict[str, Any], rr: dict[str, Any], routes: list[str]) -> bool:
    """True when an [A]-filled MODIFY is exactly the automatic zero-result recommendation."""
    from slr_review import merged_master_zero_result_decision  # noqa: PLC0415
    keep, _reason, extras = merged_master_zero_result_decision(item)
    return bool(
        not keep and extras.get("action") == "MODIFY"
        and str(rr.get("review_zero_result_action") or "").strip().upper() == "REMOVE_ROUTE"
        and str(rr.get("review_disposition") or "").strip().upper() == "ANALYTIC_KEEP"
        and routes == list(extras.get("analytic_routes") or [])
    )


def _apply_phase2_modification(item: dict[str, Any], rr: dict[str, Any], action: str, step_id: str, source: str = "reviewer") -> None:
    disposition = str(rr.get("review_disposition") or "").strip().upper()
    routes = [x.strip().upper() for x in str(rr.get("review_analytic_routes") or "").replace(",", ";").split(";") if x.strip()]
    repair = str(rr.get("review_repair_action") or "").strip().upper() or None
    rid = item.get("record_id")
    # S500 gate 15 (16.11.2026): OVERRIDE_KEEP = a person includes the record on these routes even where the
    # model's Phase-2 gate does not support them (S0 false, EX2/EX3, EX8, B with one dimension, ...).
    override_requested = disposition == OVERRIDE_KEEP
    if override_requested:
        if step_id != "phase2_gate_master":
            raise ValueError(f"record {rid}: review_disposition {OVERRIDE_KEEP} gibt es nur am Phase-2-Gate (15)")
        disposition = "ANALYTIC_KEEP"

    # Corpus disposition and A1/A2/B routing are editable only through MODIFY.
    if disposition or routes:
        if action != "MODIFY":
            raise ValueError("review_disposition/review_analytic_routes require reviewer_action=MODIFY")
        if disposition not in DISPOSITIONS:
            raise ValueError(f"invalid review_disposition={disposition!r}")
        if any(x not in ANALYTIC_ROUTES for x in routes):
            raise ValueError(f"invalid review_analytic_routes={routes!r}")
        if disposition == "ANALYTIC_KEEP" and not routes:
            raise ValueError("ANALYTIC_KEEP modification requires A1/A2/B routes")
        review_status = MODIFY_REVIEW_STATUS.get(source)
        if review_status is None and source == "auto_accepted" and step_id == "phase3_merged_master" and _is_auto_zero_route_removal(item, rr, ordered := [r for r in ANALYTIC_ROUTES if r in routes]):
            # rc4 (G3, Codebook D12): [A] applies the deterministic consequence of a zero result -
            # the empty route goes, the other routes stay. Recorded as automatic, never as human review.
            review_status = "AUTO_ZERO_RESULT_ROUTE_REMOVED"
        if review_status is None:
            raise ValueError(
                f"record {item.get('record_id')}: a routing MODIFY needs the reviewer's name, or AI_ASSISTED:<tool> for a "
                f"decision prepared by an AI assistant; {AUTO_ACCEPT_REVIEWER} marks rows that [A] filled (source={source})"
            )
        if routes and disposition != "ANALYTIC_KEEP":
            raise ValueError("routes are allowed only with ANALYTIC_KEEP")
        if override_requested and source not in HUMAN_OVERRIDE_SOURCES:
            raise ValueError(
                f"record {rid}: {OVERRIDE_KEEP} (Aufnahme gegen die Modellbewertung) entscheidet nur eine Person: reviewer_name "
                f"einer Person oder author_override_action MODIFY mit author_name und author_override_reason (Quelle hier: {source})")
        ordered_routes = [r for r in ANALYTIC_ROUTES if r in routes]
        model_routing = dict(item.get("routing") or {})
        model_gate = dict(item.get("fulltext_gate") or {})
        model_log = list(item.get("normalization_log") or [])
        routing = dict(item.get("routing") or {})
        routing.update({
            "disposition": disposition, "analytic_routes": ordered_routes,
            "workflow_status": "PENDING_REPAIR" if disposition == "REPAIR_PENDING" else "READY" if disposition in {"ANALYTIC_KEEP", "BACKGROUND_KEEP"} else "STOPPED" if disposition == "EXCLUDED" else "PENDING_REVIEW",
            "to_phase3": bool(ordered_routes), "to_rq1_corpus": "A1" in ordered_routes, "to_a1_rq1_definition_corpus": "A1" in ordered_routes,
            "to_rq2_corpus": "A2" in ordered_routes, "to_a2_rq2_process_corpus": "A2" in ordered_routes,
            "to_rq3_corpus": "B" in ordered_routes, "to_b_rq3_field_mapping_corpus": "B" in ordered_routes,
            "to_workstream_a_core": bool(set(ordered_routes) & {"A1", "A2"}), "to_workstream_b_mapping": "B" in ordered_routes,
            "to_excluded_background": disposition in {"BACKGROUND_KEEP", "EXCLUDED"}, "track_combination": track_combination(ordered_routes),
        })
        item["routing"] = routing
        gate = dict(item.get("fulltext_gate") or {})
        if not gate:
            raise ValueError("corpus disposition/routing modification requires a Phase-2 fulltext_gate")
        gate.update({
            "rq1_keep": "A1" in ordered_routes, "to_a1_rq1_definition_corpus": "A1" in ordered_routes,
            "rq2_keep": "A2" in ordered_routes, "to_a2_rq2_process_corpus": "A2" in ordered_routes,
            "rq3_keep": "B" in ordered_routes, "to_b_rq3_field_mapping_corpus": "B" in ordered_routes,
            "workstream_a_keep": bool(set(ordered_routes) & {"A1", "A2"}), "workstream_b_keep": "B" in ordered_routes,
            "track_combination": track_combination(ordered_routes),
        })
        # The reviewer's disposition decides eligibility; the RQ3 fields follow Codebook E3 again.
        review_log = derive_rq3_fields(gate, eligible=disposition in {"ANALYTIC_KEEP", "BACKGROUND_KEEP"})
        if review_log:
            item["normalization_log"] = model_log + [f"review: {x}" for x in review_log]
        decision = {
            "disposition": disposition, "analytic_routes": ordered_routes,
            "workflow_status": routing["workflow_status"], "repair_action": repair,
            "review_status": review_status, "review_source": source,
        }
        conflict = None
        try:
            Phase2FulltextGate.model_validate(gate)
            validate_phase2_contract({"fulltext_gate": gate, "routing": routing, "phase2_decision": decision})
        except (ValidationError, ContractError) as exc:
            conflict = (exc.errors()[0].get("msg", str(exc)) if exc.errors() else str(exc)) if isinstance(exc, ValidationError) else str(exc)
        earlier_override = phase2_human_override(item)
        if conflict and not override_requested and earlier_override is not None and set(ordered_routes) <= set(earlier_override.get("routes") or []):
            # A record a person included at gate 15 keeps that decision when a later gate (25b: zero result,
            # REMOVE_ROUTE) takes routes away; the model gate stays, the change is recorded in the override.
            override = dict(earlier_override)
            override["route_changes"] = list(override.get("route_changes") or []) + [{
                "step_id": step_id, "routes_before": list(override.get("routes") or []), "routes_after": ordered_routes,
                "source": source, "review_status": review_status, "applied_at_utc": datetime.now(timezone.utc).isoformat()}]
            override["routes"] = ordered_routes
            previous = item.get("phase2_decision") or {}
            item["fulltext_gate"] = model_gate
            item["normalization_log"] = model_log + [f"review: routes of the person's inclusion reduced at {step_id} to {ordered_routes}"]
            item["phase2_decision"] = {**decision, "review_status": HUMAN_OVERRIDE_REVIEW_STATUS,
                                       "review_source": previous.get("review_source"), "human_override": override}
            validate_phase2_contract(item)
            return
        if conflict and not override_requested:
            raise ValueError(
                f"record {rid}: routes {ordered_routes} contradict the Phase-2 gate ({conflict}). The review sets disposition "
                f"and routes only; the model's gate does not support these routes. To include the record anyway, a person "
                f"chooses review_disposition {OVERRIDE_KEEP} with a reason (Phase-2 gate 15 only; recorded as HUMAN_OVERRIDE). "
                "If evidence is missing: REEXTRACT with review_rework_stage Atome 11."
            )
        if conflict:
            # The model's assessment stays as it was; the person's decision is recorded beside it.
            reason = str((rr.get("author_override_reason") if source == "author_override" else rr.get("reviewer_reason")) or "").strip()
            if not reason:
                raise ValueError(f"record {rid}: {OVERRIDE_KEEP} needs the person's reason")
            item["fulltext_gate"] = model_gate
            item["normalization_log"] = model_log + [f"review: {OVERRIDE_KEEP} by a person; model gate kept unchanged ({conflict})"]
            decision["review_status"] = HUMAN_OVERRIDE_REVIEW_STATUS
            decision["human_override"] = {
                "routes": ordered_routes, "reason": reason, "source": source,
                "decided_by": str((rr.get("author_name") if source == "author_override" else rr.get("reviewer_name")) or "").strip() or None,
                "model_disposition": model_routing.get("disposition"),
                "model_routes": [r for r in ANALYTIC_ROUTES if r in (model_routing.get("analytic_routes") or [])],
                "model_S0_pass": model_gate.get("S0_pass"), "model_exclude_code": model_gate.get("exclude_code"),
                "model_I0_cyber_context": model_gate.get("I0_cyber_context"), "model_I1_cti_centrality": model_gate.get("I1_cti_centrality"),
                "model_I2_scholarliness": model_gate.get("I2_scholarliness"),
                "model_gate_conflict": conflict,
                "applied_at_utc": datetime.now(timezone.utc).isoformat(),
            }
        else:
            if override_requested:
                item["normalization_log"] = list(item.get("normalization_log") or []) + [
                    f"review: {OVERRIDE_KEEP} not needed, the Phase-2 gate supports {ordered_routes}; applied as ANALYTIC_KEEP"]
            if earlier_override is not None:
                # the record leaves the person's inclusion (e.g. EXCLUDED/BACKGROUND_KEEP at 25b); keep it traceable
                decision["previous_human_override"] = earlier_override
            item["fulltext_gate"] = gate
        item["phase2_decision"] = decision
        validate_phase2_contract(item)

    # Full-text rescue is a technical action and is independent of analytic routing.
    if repair and repair not in RESCUE_ACTIONS:
        raise ValueError(f"invalid review_repair_action={repair!r}")
    if step_id == "phase2_fulltext_chunks":
        ready = bool(item.get("chunks")) and (item.get("stats") or {}).get("coverage_status") == "PASS"
        if action == "ACCEPT" and not ready:
            raise ValueError(f"record {item.get('record_id')}: non-ready fulltext cannot be ACCEPTed; choose MODIFY/REEXTRACT and a rescue action")
        if action in {"MODIFY", "REEXTRACT"} and not repair:
            raise ValueError(f"record {item.get('record_id')}: {action} requires review_repair_action for fulltext rescue")
        if action == "EXCLUDE" and not repair:
            repair = "EXCLUDE"
    if repair:
        item["rescue_decision"] = {
            "action": repair,
            "page_ranges": str(rr.get("review_page_ranges") or "").strip() or None,
            "pdf_path": str(rr.get("review_pdf_path") or "").strip() or None,
            "child_manifest": str(rr.get("review_child_manifest") or "").strip() or None,
        }


def _parse_corrections(value: Any, rid: str, sheet: str) -> dict[str, Any]:
    if value in {None, ""}:
        raise ValueError(f"{rid}/{sheet}: MODIFY requires reviewer_corrected_codes JSON object")
    if isinstance(value, dict):
        obj = value
    else:
        try:
            obj = json.loads(str(value))
        except Exception as exc:
            raise ValueError(f"{rid}/{sheet}: reviewer_corrected_codes is not valid JSON: {exc}") from exc
    if not isinstance(obj, dict):
        raise ValueError(f"{rid}/{sheet}: reviewer_corrected_codes must be a JSON object")
    bad = sorted(set(obj) & PROTECTED_INSTANCE_FIELDS)
    if bad:
        raise ValueError(f"{rid}/{sheet}: protected fields may not be modified: {bad}; use REEXTRACT for evidence/identity changes")
    return obj


CELL_SUPPORT_STATUSES = {"definition_stated", "context_stated", "analytically_derived", "absent"}


def _merge_cell_evidence(instance: dict[str, Any], additions: Any, rid: str, sheet: str) -> None:
    """Add/replace v4 cell-level evidence entries supplied by a reviewer for changed codes."""
    if not isinstance(additions, list):
        raise ValueError(f"{rid}/{sheet}: cell_evidence_add must be a JSON list")
    existing = [x for x in instance.get("cell_evidence") or [] if isinstance(x, dict)]
    by_key = {(str(x.get("dimension")), str(x.get("value"))): x for x in existing}
    for entry in additions:
        if not isinstance(entry, dict) or not entry.get("dimension") or entry.get("value") in {None, ""}:
            raise ValueError(f"{rid}/{sheet}: each cell_evidence_add entry needs dimension and value")
        status = str(entry.get("support_status") or "")
        if status not in CELL_SUPPORT_STATUSES:
            raise ValueError(f"{rid}/{sheet}: invalid support_status {status!r}; allowed {sorted(CELL_SUPPORT_STATUSES)}")
        atoms = [str(a) for a in entry.get("evidence_atom_ids") or []]
        if status != "absent" and not atoms:
            raise ValueError(f"{rid}/{sheet}: cell evidence for {entry['dimension']}={entry['value']} requires evidence_atom_ids")
        allowed_atoms = {str(a) for a in instance.get("evidence_atom_ids") or []}
        if allowed_atoms and not set(atoms) <= allowed_atoms:
            raise ValueError(f"{rid}/{sheet}: cell evidence atoms {sorted(set(atoms) - allowed_atoms)} are not evidence atoms of this instance; use REEXTRACT")
        by_key[(str(entry["dimension"]), str(entry["value"]))] = {
            "dimension": str(entry["dimension"]), "value": entry["value"], "support_status": status,
            "evidence_atom_ids": atoms, "reviewer_added": True,
        }
    instance["cell_evidence"] = list(by_key.values())


def _merge_value_atoms(instance: dict[str, Any], additions: Any, rid: str, sheet: str) -> None:
    """rc7 (D33): a reviewer cites the atoms of a coded RQ2/RQ3 value (MODIFY, value_atoms_add)."""
    if not isinstance(additions, list):
        raise ValueError(f"{rid}/{sheet}: value_atoms_add must be a JSON list")
    by_key = {(str(x.get("field")), str(x.get("value"))): x for x in instance.get("value_atoms") or [] if isinstance(x, dict)}
    allowed_atoms = {str(a) for a in instance.get("evidence_atom_ids") or []}
    for entry in additions:
        if not isinstance(entry, dict) or not entry.get("field") or entry.get("value") in {None, ""}:
            raise ValueError(f"{rid}/{sheet}: each value_atoms_add entry needs field, value and atom_ids")
        atoms = [str(a) for a in entry.get("atom_ids") or [] if str(a).strip()]
        if not atoms:
            raise ValueError(f"{rid}/{sheet}: value_atoms_add for {entry['field']}={entry['value']} needs atom_ids")
        if allowed_atoms and not set(atoms) <= allowed_atoms:
            raise ValueError(f"{rid}/{sheet}: atoms {sorted(set(atoms) - allowed_atoms)} are not evidence atoms of this instance")
        by_key[(str(entry["field"]), str(entry["value"]))] = {"field": str(entry["field"]), "value": entry["value"],
                                                               "atom_ids": atoms, "reviewer_added": True}
    instance["value_atoms"] = list(by_key.values())


def _instance_id(item: dict[str, Any], sheet: str) -> str:
    keys = {
        "Definition_Instances": ("definition_instance_id", "id"),
        "Lineage_Instances": ("instance_id", "id"),
        "Boundary_Instances": ("instance_id", "id"),
        "Process_Instances": ("process_instance_id", "id"),
        "Field_Evolution_Instances": ("field_evolution_instance_id", "instance_id", "id"),
    }.get(sheet, ("instance_id", "id"))
    for key in keys:
        if item.get(key) not in {None, ""}:
            return str(item.get(key))
    return ""


def _container(item: dict[str, Any], sheet: str) -> tuple[str, list[dict[str, Any]]]:
    candidates = {
        "Definition_Instances": ("definition_instances", "rq1_definition_instances"),
        "Lineage_Instances": ("intelligence_lineage_instances", "rq1_intelligence_lineage_instances"),
        "Boundary_Instances": ("boundary_concept_instances", "rq1_boundary_concept_instances"),
        "Process_Instances": ("process_instances", "rq2_process_instances"),
        "Field_Evolution_Instances": ("field_evolution_instances", "rq3_field_evolution_instances"),
    }[sheet]
    for key in candidates:
        if key in item:
            return key, list(item.get(key) or [])
    return candidates[0], []


def _relation_key(row: dict[str, Any]) -> tuple[str, str, str, str]:
    return (
        str(row.get("process_instance_id") or ""),
        str(row.get("source") or ""), str(row.get("relation") or ""), str(row.get("target") or ""),
    )


def apply_instance_reviews(
    item: dict[str, Any], rid: str, instance_reviews: dict[str, list[dict[str, Any]]], step_id: str,
) -> tuple[bool, list[dict[str, Any]]]:
    reextract = False
    log: list[dict[str, Any]] = []
    restored: list[str] = []
    for sheet, all_rows in instance_reviews.items():
        rows = [r for r in all_rows if str(r.get("record_id") or "") == rid]
        if not rows:
            continue
        if sheet == "Process_Relations":
            pkey, processes = _container(item, "Process_Instances")
            relation_index: dict[tuple[str, str, str, str], tuple[dict[str, Any], int]] = {}
            for process in processes:
                pid = _instance_id(process, "Process_Instances")
                for idx, relation in enumerate(process.get("process_relations") or []):
                    relation_index[(pid, str(relation.get("source") or ""), str(relation.get("relation") or ""), str(relation.get("target") or ""))] = (process, idx)
            removals: list[tuple[dict[str, Any], int]] = []
            for rr in rows:
                action = normalize_review_action(rr.get("reviewer_instance_action"))
                reason = str(rr.get("reviewer_reason") or "").strip()
                if action == "PENDING":
                    continue
                key = _relation_key(rr)
                if key not in relation_index:
                    raise ValueError(f"{rid}/{sheet}: relation not found: {key}")
                if action in {"EXCLUDE", "REEXTRACT"} and not reason:
                    raise ValueError(f"{rid}/{sheet}: {action} requires reviewer_reason")
                if action == "MODIFY":
                    raise ValueError(f"{rid}/{sheet}: relation MODIFY is not allowed; EXCLUDE or REEXTRACT so pathway flags are deterministically recomputed")
                if action == "REEXTRACT":
                    reextract = True
                elif action == "EXCLUDE":
                    removals.append(relation_index[key])
                log.append({"sheet": sheet, "key": key, "action": action, "reason": reason, "source": review_origin(rr)})
            for process, idx in sorted(removals, key=lambda x: x[1], reverse=True):
                rels = list(process.get("process_relations") or [])
                if idx < len(rels):
                    rels.pop(idx)
                    process["process_relations"] = rels
            item[pkey] = processes
            continue

        if sheet == "Bridges":
            # rc4: ACCEPT keeps a bridge, EXCLUDE removes it (reason required); MODIFY is not
            # offered - the bridge builder derives bridges, a wrong one is removed, not edited.
            bridges = list(item.get("cross_rq_bridge_instances") or [])
            by_id = {str(b.get("bridge_id")): b for b in bridges}
            removed: set[str] = set()
            for rr in rows:
                action = normalize_review_action(rr.get("reviewer_instance_action"))
                reason = str(rr.get("reviewer_reason") or "").strip()
                bid = str(rr.get("bridge_id") or "").strip()
                if action == "PENDING":
                    continue
                if bid not in by_id:
                    raise ValueError(f"{rid}/{sheet}: bridge not found: {bid!r}")
                if action == "MODIFY":
                    raise ValueError(f"{rid}/{sheet}: bridge MODIFY is not allowed; EXCLUDE the bridge with a reason")
                if action in {"EXCLUDE", "REEXTRACT"} and not reason:
                    raise ValueError(f"{rid}/{sheet}: {action} requires reviewer_reason")
                if action == "EXCLUDE":
                    removed.add(bid)
                elif action == "REEXTRACT":
                    reextract = True
                log.append({"sheet": sheet, "bridge_id": bid, "action": action, "reason": reason, "source": review_origin(rr)})
            if removed:
                item["cross_rq_bridge_instances"] = [b for b in bridges if str(b.get("bridge_id")) not in removed]
                item["cross_rq_bridge_count"] = len(item["cross_rq_bridge_instances"])
                item["cross_rq_bridges_excluded_in_review"] = sorted(removed)
            continue

        if sheet == "Rejected_Definitions":
            # rc3: rejected RQ1 definition candidates are reviewable. MODIFY completes the stored
            # candidate (reviewer_corrected_codes, normally cell_evidence_add) and lets it pass
            # the deterministic gate again in postprocess; ACCEPT/EXCLUDE keep it rejected.
            candidates = [x for x in item.get("rejected_definition_candidates") or [] if isinstance(x, dict)]
            by_id = {str(x.get("rejected_candidate_id") or ""): x for x in candidates}
            for rr in rows:
                action = normalize_review_action(rr.get("reviewer_instance_action"))
                reason = str(rr.get("reviewer_reason") or "").strip()
                cid = str(rr.get("rejected_candidate_id") or "").strip()
                if action == "PENDING":
                    continue
                if cid not in by_id:
                    raise ValueError(f"{rid}/{sheet}: rejected candidate not found: {cid!r}")
                if action in {"MODIFY", "EXCLUDE", "REEXTRACT"} and not reason:
                    raise ValueError(f"{rid}/{sheet}: {action} requires reviewer_reason")
                if action == "MODIFY":
                    candidate = by_id[cid].get("candidate")
                    if not isinstance(candidate, dict):
                        raise ValueError(f"{rid}/{sheet}: {cid} has no stored candidate (record imported before rc3); use REEXTRACT")
                    corrections = _parse_corrections(rr.get("reviewer_corrected_codes"), rid, sheet)
                    cell_additions = corrections.pop("cell_evidence_add", None)
                    candidate.update(corrections)
                    if cell_additions is not None:
                        _merge_cell_evidence(candidate, cell_additions, rid, sheet)
                    candidate["reviewer_restored"] = True
                    restored.append(str(candidate.get("definition_text") or ""))
                elif action == "REEXTRACT":
                    reextract = True
                log.append({"sheet": sheet, "instance_id": cid, "action": action, "reason": reason, "source": review_origin(rr)})
            item["rejected_definition_candidates"] = candidates
            continue

        key, instances = _container(item, sheet)
        index = {_instance_id(x, sheet): x for x in instances}
        remove_ids: set[str] = set()
        for rr in rows:
            action = normalize_review_action(rr.get("reviewer_instance_action"))
            reason = str(rr.get("reviewer_reason") or "").strip()
            iid = _instance_id(rr, sheet)
            if action == "PENDING":
                continue
            if not iid or iid not in index:
                raise ValueError(f"{rid}/{sheet}: reviewed instance not found: {iid!r}")
            if action in {"MODIFY", "EXCLUDE", "REEXTRACT"} and not reason:
                raise ValueError(f"{rid}/{sheet}: {action} requires reviewer_reason")
            if action == "MODIFY":
                corrections = _parse_corrections(rr.get("reviewer_corrected_codes"), rid, sheet)
                cell_additions = corrections.pop("cell_evidence_add", None)
                value_additions = corrections.pop("value_atoms_add", None)
                index[iid].update(corrections)
                if cell_additions is not None:
                    _merge_cell_evidence(index[iid], cell_additions, rid, sheet)
                if value_additions is not None:
                    _merge_value_atoms(index[iid], value_additions, rid, sheet)
            elif action == "EXCLUDE":
                remove_ids.add(iid)
            elif action == "REEXTRACT":
                reextract = True
            log.append({"sheet": sheet, "instance_id": iid, "action": action, "reason": reason, "source": review_origin(rr)})
        item[key] = [x for x in instances if _instance_id(x, sheet) not in remove_ids]

    if log and not reextract:
        if step_id == "phase3_rq1_extraction":
            from phase3_extract_rq1_definitions import postprocess

            def _key(value: Any) -> str:
                return " ".join(str(value or "").split())

            n_before = len(item.get("definition_instances") or [])
            before = {_key(x.get("definition_text")) for x in item.get("definition_instances") or []}
            wanted = {_key(t) for t in restored}
            # The full record is the correct postprocess base: definition families of
            # current-paper statements are keyed on the record DOI/record_id.  With an
            # empty base every reviewed current-paper definition collapsed into one
            # family (sha256("") prefix).
            item = postprocess(item, item)
            after = {_key(x.get("definition_text")) for x in item.get("definition_instances") or []}
            rejected_now = [x for x in item.get("rejected_definition_candidates") or [] if isinstance(x, dict)]
            still_rejected = [x for x in rejected_now if _key(x.get("definition_text")) in wanted - after]
            if still_rejected:
                raise ValueError(
                    f"record {item.get('record_id')}: restored definition candidate(s) are still rejected "
                    f"({[x.get('rejection_reasons') for x in still_rejected]}; {[x.get('cell_provenance_errors') for x in still_rejected]}). "
                    'Supply the missing cell-level evidence via "cell_evidence_add", keep the candidate rejected (ACCEPT/EXCLUDE) or use REEXTRACT.'
                )
            n_lost = n_before + len(wanted & after) - len(item.get("definition_instances") or [])
            if n_lost > 0:
                lost = [x for x in rejected_now if _key(x.get("definition_text")) in before - after] or rejected_now[:n_lost]
                raise ValueError(
                    f"record {item.get('record_id')}: reviewer changes invalidated {n_lost} definition instance(s) "
                    f"({[x.get('rejection_reason') for x in lost]}; {[x.get('cell_provenance_errors') for x in lost]}). "
                    "Every new or changed coded value needs cell-level evidence: add it in reviewer_corrected_codes via "
                    '"cell_evidence_add": [{"dimension": ..., "value": ..., "support_status": ..., "evidence_atom_ids": [...]}], '
                    "or use EXCLUDE/REEXTRACT deliberately."
                )
        elif step_id == "phase3_rq2_extraction":
            from phase3_extract_rq2_process_instances import postprocess
            item = postprocess(item, {})
        elif step_id == "phase3_rq3_extraction":
            from phase3_extract_rq3_field_evolution import postprocess
            item = postprocess(item, {})
    return reextract, log


def _validate_after_review(item: dict[str, Any], step_id: str) -> None:
    model_name = {
        "phase3_rq1_extraction": "phase3_rq1_response",
        "phase3_rq2_extraction": "phase3_rq2_response",
        "phase3_rq3_extraction": "phase3_rq3_response",
        "phase3_merged_master": "phase3_merged_master",
    }.get(step_id)
    if model_name:
        MODEL_REGISTRY[model_name].model_validate(item)


_CHUNK_ID_RE = re.compile(r"^C(\d{5})$")


def parse_chunk_id_list(value: Any) -> list[str]:
    """'C00025-C00034; C00040' -> ['C00025', ..., 'C00034', 'C00040'] (order kept, no duplicates)."""
    out: list[str] = []
    for part in re.split(r"[;,\s]+", str(value or "").strip()):
        if not part:
            continue
        if part.upper() == "ALL":
            # rc5: every READY chunk of the record (expanded by the atom step from the READY chunks)
            if "ALL" not in out:
                out.append("ALL")
            continue
        if "-" in part:
            a, b = part.split("-", 1)
            ma, mb = _CHUNK_ID_RE.match(a.strip().upper()), _CHUNK_ID_RE.match(b.strip().upper())
            if not ma or not mb or int(ma.group(1)) > int(mb.group(1)):
                raise ValueError(f"invalid chunk range {part!r} (expected e.g. C00025-C00034)")
            ids = [f"C{n:05d}" for n in range(int(ma.group(1)), int(mb.group(1)) + 1)]
        else:
            if not _CHUNK_ID_RE.match(part.upper()):
                raise ValueError(f"invalid chunk id {part!r} (expected e.g. C00040)")
            ids = [part.upper()]
        out.extend(x for x in ids if x not in out)
    return out


def _apply_semantic_additions(item: dict[str, Any], rr: dict[str, Any], action: str, reason: str, step_id: str) -> None:
    """rc4 (pilot 24, 00348/02092): at the semantic review a reviewer adds chunks that the
    retrieval missed: MODIFY + review_add_chunk_ids + reason. The atom step (10) turns them
    into windows from the READY chunks; nothing else changes and the run goes on (before,
    the only way was REEXTRACT, which stopped the whole run)."""
    raw = str(rr.get("review_add_chunk_ids") or "").strip()
    if not raw:
        return
    if step_id != "phase2_semantic_candidates":
        raise ValueError("review_add_chunk_ids is only used at the semantic review (phase2_semantic_candidates)")
    if action != "MODIFY":
        raise ValueError(f"record {item.get('record_id')}: review_add_chunk_ids requires reviewer_action=MODIFY")
    if not reason:
        raise ValueError(f"record {item.get('record_id')}: review_add_chunk_ids requires a reason")
    ids = parse_chunk_id_list(raw)
    present = {str(w.get("source_chunk_id")) for w in item.get("windows") or []}
    item["review_added_chunk_ids"] = [x for x in ids if x not in present]
    item["review_added_chunk_reason"] = reason


def _rerun_params(rr: dict[str, Any], action: str, step_id: str, rid: str) -> dict[str, Any]:
    """rc5: settings for the automatic rework of a REEXTRACT record (pipeline_repair.py)."""
    raw = str(rr.get("review_rerun_params") or "").strip()
    if not raw:
        return {}
    if action != "REEXTRACT":
        raise ValueError(f"record {rid}: review_rerun_params only with REEXTRACT (Nacharbeit), not {action}")
    try:
        return parse_rerun_params(step_id, raw)
    except ValueError as exc:
        raise ValueError(f"record {rid}: {exc}") from None


def _rework_stage(rr: dict[str, Any], action: str, rid: str) -> str | None:
    """rc6: 'the cause lies in stage ...' (only with REEXTRACT)."""
    try:
        target = rework_target(rr.get("review_rework_stage"))
    except ValueError as exc:
        raise ValueError(f"record {rid}: {exc}") from None
    if target and action != "REEXTRACT":
        raise ValueError(f"record {rid}: review_rework_stage only with REEXTRACT (Nacharbeit), not {action}")
    return target


def _exclusion_category(rr: dict[str, Any], action: str, rid: str) -> str | None:
    """rc6: EXCLUDE as a scientific exclusion (default) or only for this test run."""
    raw = str(rr.get("review_exclusion_category") or "").strip().upper()
    if raw and raw not in EXCLUSION_CATEGORIES:
        raise ValueError(f"record {rid}: review_exclusion_category {raw!r} (erlaubt: {', '.join(EXCLUSION_CATEGORIES)})")
    if raw and action != "EXCLUDE":
        raise ValueError(f"record {rid}: review_exclusion_category only with EXCLUDE, not {action}")
    return (raw or "WISSENSCHAFTLICH") if action == "EXCLUDE" else None


def _apply_zero_result_action(item: dict[str, Any], rr: dict[str, Any], action: str, reason: str) -> None:
    if not item.get("phase3_requires_adjudication"):
        return
    zero_action = str(rr.get("review_zero_result_action") or "").strip().upper()
    if action == "ACCEPT":
        raise ValueError(f"record {item.get('record_id')}: zero-result record cannot be ACCEPTed without explicit adjudication")
    if action == "MODIFY":
        if zero_action not in {"REMOVE_ROUTE", "MANUAL_ACCEPT_ZERO"}:
            raise ValueError(f"record {item.get('record_id')}: MODIFY on zero-result record requires review_zero_result_action")
        if not reason:
            raise ValueError(f"record {item.get('record_id')}: zero-result adjudication requires reason")
        if zero_action == "REMOVE_ROUTE":
            if not str(rr.get("review_disposition") or "").strip():
                raise ValueError("REMOVE_ROUTE requires review_disposition and review_analytic_routes")
            current_routes = set((item.get("routing") or {}).get("analytic_routes") or [])
            # Zero-result tracks carry the route names (A1, A2, B; phase3_merge_codebook_master).
            # rc3: they were compared with RQ1/RQ2/RQ3, so REMOVE_ROUTE also cleared the zero
            # tracks whose route the reviewer kept.
            remaining_tracks = [
                track for track in (item.get("phase3_zero_result_tracks") or [])
                if track in current_routes
            ]
            item["phase3_zero_result_tracks"] = remaining_tracks
            item["phase3_requires_adjudication"] = bool(remaining_tracks)
            item["phase3_zero_result_route_removal"] = {
                "removed_tracks": sorted(set(item.get("phase3_zero_result_tracks_before_review") or []) - set(remaining_tracks)),
                "remaining_tracks": remaining_tracks,
                "reason": reason,
                "applied_at_utc": datetime.now(timezone.utc).isoformat(),
            }
        else:
            item["phase3_requires_adjudication"] = False
            item["phase3_zero_result_manual_acceptance"] = {
                "accepted": True, "tracks": item.get("phase3_zero_result_tracks") or [],
                "reason": reason, "accepted_at_utc": datetime.now(timezone.utc).isoformat(),
            }
    elif action == "REEXTRACT":
        if zero_action and zero_action != "REEXTRACT":
            raise ValueError("REEXTRACT action conflicts with review_zero_result_action")


def main() -> None:
    ap = argparse.ArgumentParser(description="Strictly apply CTIpedia v5 review actions and instance decisions to a JSONL master.")
    ap.add_argument("--input-jsonl", required=True)
    ap.add_argument("--review-file", required=True)
    ap.add_argument("--step-id", required=True)
    ap.add_argument("--require-all-reviewed", action="store_true")
    ap.add_argument("-o", "--output-dir", required=True)
    args = ap.parse_args()
    out = Path(args.output_dir); out.mkdir(parents=True, exist_ok=True)
    # 28.11.2026 (full run): the input is read as a stream, twice (checksum and record IDs, then the decisions);
    # the outputs are written row by row to temporary files that replace the old ones only when everything is
    # applied, so a refused decision still leaves no output behind. Same files as before, with ~3 GB inputs.
    source_ids: set[str] = set()

    def _scan() -> Iterator[dict[str, Any]]:
        for r in iter_jsonl(args.input_jsonl):
            source_ids.add(str(r.get("record_id")))
            yield r

    scan = _scan()
    reviews, instance_reviews = load_review(args.review_file, scan, args.step_id)
    for _ in scan:  # a JSONL review file needs no checksum; the IDs are still read
        pass
    unmatched: list[dict[str, Any]] = []
    extra = sorted(set(reviews) - source_ids)
    if extra:
        raise ValueError(f"review workbook contains unknown record IDs: {extra[:10]}")
    pending_instances: dict[str, list[str]] = {}
    for sheet, irows in instance_reviews.items():
        unknown = sorted({str(r.get("record_id")) for r in irows} - source_ids)
        if unknown:
            raise ValueError(f"{sheet} contains unknown record IDs: {unknown[:10]}")
        if args.require_all_reviewed:
            for r in irows:
                if normalize_review_action(r.get("reviewer_instance_action")) == "PENDING":
                    iid = str(r.get("rejected_candidate_id") or "") if sheet == "Rejected_Definitions" else str(r.get("bridge_id") or "") if sheet == "Bridges" else _instance_id(r, sheet)
                    pending_instances.setdefault(str(r.get("record_id")), []).append(f"{sheet}:{iid}")
    open_items: list[str] = []
    same_request: list[tuple[str, dict[str, Any]]] = []
    if args.require_all_reviewed:
        for sheet, irows in instance_reviews.items():
            for r in irows:
                if normalize_review_action(r.get("reviewer_instance_action")) != "PENDING":
                    continue
                iid = str(r.get("rejected_candidate_id") or "") if sheet == "Rejected_Definitions" else str(r.get("bridge_id") or "") if sheet == "Bridges" else _instance_id(r, sheet)
                human = str(r.get("human_decision_required") or "").strip().upper() in {"TRUE", "1", "YES"}
                open_items.append(f"OFFEN  {_cell_ref(sheet, r, 'reviewer_instance_action')}: {r.get('record_id')} {iid} steht auf PENDING"
                                  + (" (human_decision_required: [A] fuellt diese Zeile nie aus)" if human else "")
                                  + "; Aktion, reviewer_reason und reviewer_name eintragen")
    if pending_instances:
        # Like a PENDING record row (exit 2): the runner reopens the workbook. Instance rows that
        # [A] leaves open (human_decision_required, e.g. an RQ1 model-class conflict) end here.
        sample = [f"{rid}:{x}" for rid, ids in pending_instances.items() for x in ids][:10]
        print(f"unresolved instance decisions in {len(pending_instances)} record(s): {sample}", file=sys.stderr)
    stem = Path(args.input_jsonl).stem
    final_paths = {k: out / f"{stem}_{k}.jsonl" for k in ("REVIEWED", "CONTINUE", "STOP")}
    tmp_paths = {k: p.with_name(f".{p.name}.{os.getpid()}.tmp") for k, p in final_paths.items()}
    handles = {k: p.open("w", encoding="utf-8") for k, p in tmp_paths.items()}
    counts = {"input": 0, "REVIEWED": 0, "CONTINUE": 0, "STOP": 0}
    applied = False
    try:
        _apply_rows(args, reviews, instance_reviews, pending_instances, open_items, same_request, unmatched, handles, counts)
        for h in handles.values():
            h.close()
        if same_request:
            # S500 gate 15 (16.11.2026): since F06 round 1 sends every atom, so a full recheck would be the same
            # request again; all such rows are named at once, the runner reopens the workbook
            cells = ", ".join(f"{rid} ({_cell_ref('review_decisions', rr, 'reviewer_action')})" for rid, rr in same_request[:40])
            raise ValueError(
                f"REEXTRACT an Gate 15 ohne neue Information fuer {len(same_request)} Record(s): {cells}. Runde 1 hatte schon alle Atome; "
                "REEXTRACT schickt dieselbe Anfrage noch einmal (die Begruendung erreicht das Modell nicht). Stattdessen: MODIFY mit "
                f"review_disposition ANALYTIC_KEEP (Routen, die das Gate stuetzt) oder {OVERRIDE_KEEP} (Aufnahme gegen die Modellbewertung, "
                "nur durch eine Person, mit Begruendung), oder EXCLUDE. Fehlen Belegstellen: review_rework_stage Atome 11. "
                "Nur bei technischem Mangel: review_rerun_params cause=" + "|".join(TECHNICAL_CAUSES) + ".")
        report = write_open_items(out, stem, str(args.review_file), open_items)
        if open_items:
            print(report.read_text(encoding="utf-8"), file=sys.stderr)
        for k in ("REVIEWED", "CONTINUE", "STOP"):
            os.replace(tmp_paths[k], final_paths[k])
        applied = True
    finally:
        for h in handles.values():
            h.close()
        if not applied:
            for p in tmp_paths.values():
                p.unlink(missing_ok=True)
    save_jsonl(out / f"{stem}_review_unmatched.jsonl", unmatched)
    print(json.dumps({
        "input": counts["input"], "reviewed": counts["REVIEWED"], "continue": counts["CONTINUE"],
        "stop": counts["STOP"], "unmatched_or_pending": len(unmatched),
        "instance_review_rows": sum(len(v) for v in instance_reviews.values()),
    }, indent=2))
    if unmatched:
        raise SystemExit(2)


def _apply_rows(args: argparse.Namespace, reviews: dict[str, dict[str, Any]], instance_reviews: dict[str, list[dict[str, Any]]],
                pending_instances: dict[str, list[str]], open_items: list[str], same_request: list[tuple[str, dict[str, Any]]],
                unmatched: list[dict[str, Any]], handles: dict[str, Any], counts: dict[str, int]) -> None:
    """The per-record part of main(), one input row at a time; kept rows go to REVIEWED and CONTINUE, stopped ones
    to REVIEWED and STOP (same order and content as the former lists)."""
    for row in iter_jsonl(args.input_jsonl):
        counts["input"] += 1
        rid = str(row.get("record_id") or "")
        rr = reviews.get(rid)
        if rid in pending_instances:
            unmatched.append({"record_id": rid, "reason": "pending_instance_review", "instances": pending_instances[rid]}); continue
        if rr is None:
            unmatched.append({"record_id": rid, "reason": "missing_review_row"}); continue
        action, reason, source = final_action(rr)
        if args.require_all_reviewed and source == "automatic":
            human = human_decision_reason(row)
            open_items.append(f"OFFEN  {_cell_ref('review_decisions', rr, 'reviewer_action')}: {rid} steht auf PENDING"
                              + (f" (Entscheidung durch eine Person: {human})" if human else " ([A] uebernimmt die Empfehlung "
                                 + str(rr.get('auto_recommendation') or '') + ")"))
            unmatched.append({"record_id": rid, "reason": "pending_review"}); continue
        reviewer_action = normalize_review_action(rr.get("reviewer_action"))
        if source == "author_override" and reviewer_action not in {"PENDING", action}:
            open_items.append(f"HINWEIS {_cell_ref('review_decisions', rr, 'author_override_action')}: {rid} author_override_action={action} "
                              f"ueberschreibt reviewer_action={reviewer_action}")
        if source != "automatic" and action != str(rr.get("auto_recommendation") or "").strip().upper() and not reason:
            raise ValueError(f"record {rid}: reviewer/author deviation requires a reason")
        if action in {"MODIFY", "REEXTRACT", "EXCLUDE"} and not reason:
            raise ValueError(f"record {rid}: action {action} requires a reason")
        human_reason = human_decision_reason(row)
        if human_reason and action == "ACCEPT" and source in {"reviewer", "author_override", "ai_assisted"}:
            raise ValueError(f"record {rid}: ACCEPT keeps MANUAL_PENDING without a decision; {human_reason}")
        item = dict(row)
        if item.get("phase3_requires_adjudication"):
            item["phase3_zero_result_tracks_before_review"] = list(item.get("phase3_zero_result_tracks") or [])
        _apply_phase2_modification(item, rr, action, args.step_id, source)
        _apply_semantic_additions(item, rr, action, reason, args.step_id)
        rework_stage = _rework_stage(rr, action, rid)
        repair_params = _rerun_params(rr, action, rework_stage or args.step_id, rid)
        exclusion_category = _exclusion_category(rr, action, rid)
        _apply_zero_result_action(item, rr, action, reason)
        instance_reextract, instance_log = apply_instance_reviews(item, rid, instance_reviews, args.step_id)
        if instance_reextract:
            action = "REEXTRACT"
            reason = reason or "one or more instance-level reviews require re-extraction"
            source = "instance_review"
        keep = action in {"ACCEPT", "MODIFY"}
        if keep:
            _validate_after_review(item, args.step_id)
        if (action == "REEXTRACT" and (rework_stage or args.step_id) == "phase2_gate_master"
                and not repair_params.get("cause") and phase2_recheck_adds_nothing(item)):
            same_request.append((rid, rr))
        entry = {
            "step_id": args.step_id, "action": action, "continue_to_next_step": keep,
            "reason": reason, "source": source, "reviewer": rr.get("reviewer_name"),
            "author": rr.get("author_name"), "instance_changes": instance_log,
            **({"repair_params": repair_params} if action == "REEXTRACT" else {}),
            **({"rework_stage": rework_stage} if rework_stage else {}),
            **({"exclusion_category": exclusion_category} if exclusion_category else {}),
            "applied_at_utc": datetime.now(timezone.utc).isoformat(),
        }
        item.update({
            "pipeline_continue": keep, "pipeline_stop_reason": None if keep else reason,
            "manual_override_source": source, "review_current": entry,
            "review_history": list(row.get("review_history") or []) + [entry],
        })
        line = json.dumps(item, ensure_ascii=False) + "\n"
        handles["REVIEWED"].write(line); counts["REVIEWED"] += 1
        target = "CONTINUE" if keep else "STOP"
        handles[target].write(line); counts[target] += 1
        if not keep:
            column = "author_override_action" if source == "author_override" else "reviewer_action"
            where = (_cell_ref("review_decisions", rr, column) if source in {"author_override", "reviewer", "ai_assisted", "auto_accepted"}
                     else "Instanzblaetter" if source == "instance_review" else "review_decisions")
            open_items.append(f"STOPP  {where}: {rid} -> {action} (Quelle {source}; Begruendung: {reason or '-'})"
                              + ("; ein Author-Override hat Vorrang, zum Zuruecknehmen auf PENDING setzen" if source == "author_override" else ""))


if __name__ == "__main__":
    main()
