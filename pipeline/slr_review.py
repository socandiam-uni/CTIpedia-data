from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any, Callable, Iterable

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill, Protection
from openpyxl.worksheet.datavalidation import DataValidation

from pipeline_contracts import REVIEW_ACTIONS
from review_guides import write_review_guide
from human_guides import add_human_sheet

REVIEW_SCHEMA_VERSION = "ctipedia_review_v5"
_EDITABLE = {
    "reviewer_action", "reviewer_reason", "reviewer_name", "reviewer_timestamp",
    "author_override_action", "author_override_reason", "author_name", "author_timestamp",
    "review_disposition", "review_analytic_routes", "review_repair_action",
    "review_page_ranges", "review_pdf_path", "review_child_manifest",
    "review_zero_result_action", "review_add_chunk_ids", "review_rerun_params",
    "review_rework_stage", "review_exclusion_category",
}
# rc5: gates with automatic rework (pipeline_repair.STAGES): REEXTRACT + optional review_rerun_params
REPAIRABLE_STEPS = {"phase1_master", "phase2_semantic_candidates", "phase2_evidence_atoms", "phase2_gate_master",
                    "phase3_rq1_extraction", "phase3_rq2_extraction", "phase3_rq3_extraction", "phase3_merged_master"}
# rc6: gates where a REEXTRACT can name the stage that caused the problem (pipeline_repair.REWORK_STAGES)
REWORK_STAGE_STEPS = {"phase2_gate_master", "phase3_rq1_extraction", "phase3_rq2_extraction", "phase3_rq3_extraction",
                      "phase3_merged_master", "phase3_cross_rq_bridge", "phase3_shared_concept_vector",
                      "phase4_rq1_concept_matrix", "phase4_rq2_intelligence_production_model",
                      "phase4_rq3_field_evolution_map", "phase4_cross_rq_integration"}
REWORK_STAGE_LABELS = ("Atome 11", "Phase-2-Gate 15", "RQ1 18", "RQ2 19", "RQ3 20")
RERUN_PARAM_SUGGESTIONS = ("full=true", "max_atoms=400", "max_atoms=600", "per_window=6", "protect=ALL")


def _canonical_rows_hash(rows: Iterable[dict[str, Any]]) -> str:
    """SHA-256 of the rows' canonical JSON joined by newlines, computed row by row.

    28.11.2026 (full run): the old version built the joined text as one string and then its UTF-8 bytes; for the
    ~3 GB semantic candidates that is ~6 GB on top of the rows (the T4 finalization was killed). The value is the
    same: UTF-8 encodes piece by piece exactly as it encodes the whole.
    """
    h = hashlib.sha256()
    for i, r in enumerate(rows):
        if i:
            h.update(b"\n")
        h.update(json.dumps(r, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8"))
    return h.hexdigest()


def _flat(value: Any) -> Any:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, (list, tuple, set)):
        # Lists can hold numbers, e.g. the evidence_pages of a Phase-3 instance.
        return "; ".join(str(_flat(x)) for x in value)
    if isinstance(value, dict):
        # Review workbooks must not depend on oversized nested JSON cells.
        return "; ".join(f"{k}={_flat(v)}" for k, v in value.items())
    return value


def _ids(items: list[dict[str, Any]], *keys: str) -> list[str]:
    out: list[str] = []
    for index, item in enumerate(items, 1):
        value = next((item.get(k) for k in keys if item.get(k)), None) or str(index)
        value = str(value)
        if value not in out:
            out.append(value)
    return out


def _atoms(obj: Any) -> list[str]:
    out: list[str] = []
    if isinstance(obj, dict):
        for key, value in obj.items():
            if key in {"evidence_atom_ids", "cti_link_evidence_atom_ids", "direct_evidence_atom_ids", "supporting_evidence_atom_ids"}:
                for atom in value or []:
                    atom = str(atom)
                    if atom and atom not in out:
                        out.append(atom)
            else:
                for atom in _atoms(value):
                    if atom not in out:
                        out.append(atom)
    elif isinstance(obj, list):
        for value in obj:
            for atom in _atoms(value):
                if atom not in out:
                    out.append(atom)
    return out


def _auto_removed_values(instances: list[dict[str, Any]]) -> int:
    """Values the rc7 import removed because they had no cell evidence (auto_corrections)."""
    return sum(len(e.get("removed") or []) for x in instances for e in x.get("auto_corrections") or []
               if isinstance(e, dict) and e.get("rule") == "value_without_cell_evidence")


def _summary_row(row: dict[str, Any], step_id: str) -> dict[str, Any]:
    base = {"record_id": row.get("record_id"), "title": row.get("title")}
    if step_id == "phase3_rq1_extraction":
        defs = row.get("definition_instances") or row.get("rq1_definition_instances") or []
        lineage = row.get("intelligence_lineage_instances") or row.get("rq1_intelligence_lineage_instances") or []
        boundary = row.get("boundary_concept_instances") or row.get("rq1_boundary_concept_instances") or []
        rejected = [x for x in row.get("rejected_definition_candidates") or [] if isinstance(x, dict)]
        return {**base,
            # rc3 (L7 pilot): OK only with an accepted definition. Lineage or boundary instances
            # alone (NO_DEFINITION) no longer hide a definition-less A1 record.
            "rq1_status": "OK" if defs else ("NO_DEFINITION" if (lineage or boundary) else "ZERO"),
            "definition_count": len(defs), "primary_definition_count": sum(bool(x.get("is_primary")) for x in defs),
            "rejected_candidate_count": len(rejected),
            "rejected_candidate_reasons": sorted({r for x in rejected for r in x.get("rejection_reasons") or [x.get("rejection_reason")] if r}),
            "model_class_conflict_count": sum(bool(x.get("model_class_conflict")) for x in defs),
            "explicit_definition_count": sum(x.get("definition_explicitness") == "explicit" for x in defs),
            "strong_implicit_definition_count": sum(x.get("definition_explicitness") == "strong_implicit" for x in defs),
            "current_paper_definition_count": sum(x.get("definition_provenance") == "current_paper_statement" for x in defs),
            "cited_definition_count": sum(x.get("definition_provenance") == "cited_source" for x in defs),
            "composite_synthesis_count": sum(x.get("definition_provenance") == "composite_synthesis" for x in defs),
            "unresolved_definition_provenance_count": sum(x.get("definition_provenance") == "unresolved" for x in defs),
            "definition_instance_ids": _ids(defs, "definition_instance_id", "id"),
            "lineage_count": len(lineage), "lineage_instance_ids": _ids(lineage, "instance_id", "id"),
            "boundary_count": len(boundary), "boundary_concept_instance_ids": _ids(boundary, "instance_id", "id"),
            "unique_evidence_atom_count": len(_atoms([defs, lineage, boundary])),
            "evidence_atom_ids": _atoms([defs, lineage, boundary]),
        }
    if step_id == "phase3_rq2_extraction":
        inst = row.get("process_instances") or row.get("rq2_process_instances") or []
        domains = [d for x in inst for d in x.get("domains_present") or []]
        from pipeline_contracts import is_own_process  # noqa: PLC0415
        own_n = sum(1 for x in inst if isinstance(x, dict) and is_own_process(x, bool(row.get("rq2_instance_origin_required"))))
        return {**base, "rq2_status": "ZERO" if not inst else "OK", "process_instance_count": len(inst),
            "own_process_instance_count": own_n,  # rc9 (D41) / re-audit N03: only these reach the synthesis
            "rq2_synthesis_status": ("no_own_process" if inst and not own_n else ("own_process" if own_n else "")),
            "process_instance_ids": _ids(inst, "process_instance_id", "id"),
            "creation_count": domains.count("creation"), "sharing_count": domains.count("sharing"),
            "usage_count": domains.count("usage"), "feedback_count": domains.count("feedback"),
            "governance_barrier_count": domains.count("governance_barrier"),
            "integrated_pathway_candidate": any(x.get("integrated_pathway_verified") or x.get("pathway_type") in {"integrated_csu_verified", "P7_integrated_CSU"} for x in inst),
            "learning_loop_candidate": any(x.get("learning_loop_verified") or x.get("pathway_type") in {"learning_loop_verified", "P8_learning_loop"} for x in inst),
            "strict_feedback_count": sum(x.get("feedback_status") == "strict" for x in inst),
            "partial_feedback_count": sum(x.get("feedback_status") == "partial" for x in inst),
            "mention_only_feedback_count": sum(x.get("feedback_status") == "mention_only" for x in inst),
            # rc4: per instance (phase3_extract_rq2.relation_integrity); the record takes the weakest
            "relation_integrity_status": (min((x.get("relation_integrity_status") or ("COMPLETE" if x.get("process_relations") else "MISSING") for x in inst),
                                              key=lambda v: {"MISSING": 0, "PARTIAL": 1, "COMPLETE": 2}.get(v, 0)) if inst else "MISSING"),
            "direction_normalized_relations": sum(1 for x in inst for r in x.get("process_relations") or [] if r.get("direction_normalized")),
            "forward_delivery_not_feedback": sum(1 for x in inst for r in x.get("process_relations") or [] if r.get("forward_delivery_not_feedback")),
            "process_level_learning_loops": sum(1 for x in inst if x.get("learning_loop_scope_class") == "process_level"),
            "local_correction_loops": sum(1 for x in inst if x.get("learning_loop_scope_class") == "local_correction"),
            # rc7: what the import removed automatically (D30/D31) and what left the coding, per record
            "auto_removed_value_count": _auto_removed_values(inst),
            "relations_removed_by_rule_count": sum(len(x.get("relations_removed_by_rule") or []) for x in inst),
            "audit_only_instance_count": len(row.get("rq2_audit_only_instances") or []),
            "uncited_value_count": sum(len(x.get("uncited_values") or []) for x in inst),
            "evidence_atom_ids": _atoms(inst),
        }
    if step_id == "phase2_gate_master":
        flags, _blocking = phase2_review_flags(row)
        gate = row.get("fulltext_gate") or {}
        return {**base, "review_flags": flags, "cross_group_citations": len(gate.get("cross_group_citations") or [])}
    if step_id == "phase3_merged_master":
        zero_tracks = row.get("phase3_zero_result_tracks") or []
        return {**base,
            "phase3_status": "REQUIRES_ADJUDICATION" if zero_tracks else "OK",
            "analytic_routes": (row.get("routing") or {}).get("analytic_routes") or [],
            "rq1_status": row.get("rq1_status"), "rq2_status": row.get("rq2_status"), "rq3_status": row.get("rq3_status"),
            "zero_result_tracks": zero_tracks,
            "definition_count": len(row.get("rq1_definition_instances") or []),
            "rq1_definition_status": row.get("rq1_definition_status"),
            "lineage_count": len(row.get("rq1_intelligence_lineage_instances") or []),
            "boundary_count": len(row.get("rq1_boundary_concept_instances") or []),
            "process_instance_count": len(row.get("rq2_process_instances") or []),
            "rq2_own_process_count": row.get("rq2_own_process_count"),
            "rq2_synthesis_status": row.get("rq2_synthesis_status"),
            "field_instance_count": len(row.get("rq3_field_evolution_instances") or []),
            "evidence_atom_ids": _atoms([row.get("rq1_definition_instances") or [], row.get("rq1_intelligence_lineage_instances") or [], row.get("rq1_boundary_concept_instances") or [], row.get("rq2_process_instances") or [], row.get("rq3_field_evolution_instances") or []]),
        }
    if step_id == "phase3_rq3_extraction":
        inst = row.get("field_evolution_instances") or row.get("rq3_field_evolution_instances") or []
        levels = [x.get("evidence_level") for x in inst]
        temporal = [x.get("temporal_orientation") for x in inst]
        meta = row.get("paper_meta") or row.get("rq3_paper_meta") or {}
        # Instances the post-processing dropped (no CTI term in the cited atoms, other without note).
        drops = [d for d in (row.get("rq3_field_claim_downgrades") or []) if isinstance(d, dict) and d.get("reason")]
        return {**base, "rq3_status": "ZERO" if not inst else "OK", "field_instance_count": len(inst),
            "dropped_instance_count": len(drops), "dropped_instance_reasons": sorted({str(d["reason"]) for d in drops}),
            "auto_removed_value_count": _auto_removed_values(inst),
            "uncited_value_count": sum(len(x.get("uncited_values") or []) for x in inst),
            "paper_contribution_count": levels.count("PAPER_CONTRIBUTION"),
            "field_claim_count": levels.count("EXPLICIT_FIELD_CLAIM"),
            "slr_derived_trend_count": levels.count("SLR_DERIVED_TREND"),
            "temporal_evidence_count": sum(x not in {None, "", "unspecified", "current_state"} for x in temporal),
            "longitudinal_count": temporal.count("longitudinal"), "current_state_count": temporal.count("current_state"),
            "paper_type": meta.get("paper_type"), "source_authority_class": meta.get("source_authority_class"),
            "secondary_study_flag_conflict": bool(row.get("secondary_study_flag_conflict")),
            "evidence_atom_ids": _atoms(inst),
        }
    return base


def _instance_sheets(rows: list[dict[str, Any]], step_id: str) -> dict[str, list[dict[str, Any]]]:
    sheets: dict[str, list[dict[str, Any]]] = {}
    if step_id == "phase3_rq1_extraction":
        mapping = {
            "Definition_Instances": ("definition_instances", "rq1_definition_instances"),
            "Lineage_Instances": ("intelligence_lineage_instances", "rq1_intelligence_lineage_instances"),
            "Boundary_Instances": ("boundary_concept_instances", "rq1_boundary_concept_instances"),
        }
    elif step_id == "phase3_rq2_extraction":
        mapping = {"Process_Instances": ("process_instances", "rq2_process_instances")}
    elif step_id == "phase3_rq3_extraction":
        mapping = {"Field_Evolution_Instances": ("field_evolution_instances", "rq3_field_evolution_instances")}
    elif step_id == "phase3_cross_rq_bridge":
        # rc4 (F32): single bridges are reviewable; EXCLUDE removes one bridge, not the paper
        bridges = []
        for row in rows:
            for bridge in row.get("cross_rq_bridge_instances") or []:
                bridges.append({"record_id": row.get("record_id"), "title": row.get("title"), **bridge,
                                "reviewer_instance_action": "PENDING", "reviewer_reason": "",
                                "reviewer_name": "", "reviewer_timestamp": ""})
        sheets["Bridges"] = bridges
        return sheets
    else:
        return sheets
    for sheet, keys in mapping.items():
        flat: list[dict[str, Any]] = []
        for row in rows:
            values = next((row.get(k) for k in keys if row.get(k) is not None), []) or []
            for item in values:
                review_item = dict(item)
                # Relations are reviewed in their own normalized sheet. Keeping the
                # nested list here would recreate Excel's 32,767-character cell limit.
                relations = review_item.pop("process_relations", None)
                if relations is not None:
                    review_item["process_relation_count"] = len(relations or [])
                if sheet == "Definition_Instances":
                    # rc3: the model called this accepted statement a non-definition; a person decides.
                    # rc4 (00445): the paper's "own" definition cites another work in the same sentence
                    review_item["human_decision_required"] = bool(item.get("model_class_conflict")) or any(
                        str(f).startswith("provenance_review:current_paper_statement_with_citation") for f in item.get("origin_review_flags") or [])
                flat.append({"record_id": row.get("record_id"), "title": row.get("title"), **review_item,
                    "reviewer_instance_action": "PENDING", "reviewer_corrected_codes": "", "reviewer_reason": "",
                    "reviewer_name": "", "reviewer_timestamp": ""})
        sheets[sheet] = flat
    if step_id == "phase3_rq1_extraction":
        # rc3 (L7 pilot): every rejected definition candidate with all its rejection reasons.
        # ACCEPT keeps it rejected; MODIFY with reviewer_corrected_codes (normally
        # cell_evidence_add) lets it pass the deterministic gate again.
        rejected_rows: list[dict[str, Any]] = []
        for row in rows:
            for item in row.get("rejected_definition_candidates") or []:
                if not isinstance(item, dict):
                    continue
                candidate = item.get("candidate") if isinstance(item.get("candidate"), dict) else {}
                rejected_rows.append({
                    "record_id": row.get("record_id"), "title": row.get("title"),
                    "rejected_candidate_id": item.get("rejected_candidate_id"),
                    "definition_text": item.get("definition_text"),
                    "model_candidate_statement_type": item.get("model_candidate_statement_type"),
                    "candidate_statement_type_deterministic": item.get("candidate_statement_type_deterministic"),
                    "rejection_reason": item.get("rejection_reason"),
                    "rejection_reasons": item.get("rejection_reasons") or [item.get("rejection_reason")],
                    "cell_provenance_errors": item.get("cell_provenance_errors") or [],
                    "definition_provenance": candidate.get("definition_provenance"),
                    "A1_object": candidate.get("A1_object"), "A2_form": candidate.get("A2_form"),
                    "A4_purpose": candidate.get("A4_purpose"), "A6_process_link": candidate.get("A6_process_link"),
                    "A10_actionability": candidate.get("A10_actionability"), "A11_temporality": candidate.get("A11_temporality"),
                    "evidence_atom_ids": item.get("evidence_atom_ids") or [],
                    "evidence_quote": item.get("evidence_quote"),
                    "reviewer_instance_action": "PENDING", "reviewer_corrected_codes": "", "reviewer_reason": "",
                    "reviewer_name": "", "reviewer_timestamp": "",
                })
        sheets["Rejected_Definitions"] = rejected_rows
    # Relations receive their own sheet so integrated pathways can be reviewed independently.
    if step_id == "phase3_rq2_extraction":
        rels: list[dict[str, Any]] = []
        for row in rows:
            for item in row.get("process_instances") or row.get("rq2_process_instances") or []:
                iid = item.get("process_instance_id") or item.get("id")
                for rel in item.get("process_relations") or []:
                    rels.append({"record_id": row.get("record_id"), "process_instance_id": iid, **rel,
                        "reviewer_instance_action": "PENDING", "reviewer_reason": "",
                        "reviewer_name": "", "reviewer_timestamp": ""})
        sheets["Process_Relations"] = rels

    # Every referenced atom is exported as a separate read-only row. The atom map
    # is carried in packet_meta by the phase-3 importer, so review never depends
    # on truncated nested JSON cells or a second workbook.
    evidence_rows: list[dict[str, Any]] = []
    for row in rows:
        referenced: list[str] = []
        for sheet_rows in sheets.values():
            for item in sheet_rows:
                if str(item.get("record_id") or "") != str(row.get("record_id") or ""):
                    continue
                for aid in _atoms(item):
                    if aid not in referenced:
                        referenced.append(aid)
        atom_map = ((row.get("packet_meta") or {}).get("evidence_atoms_by_id") or {})
        for aid in referenced:
            atom = atom_map.get(aid) or {}
            evidence_rows.append({
                "record_id": row.get("record_id"), "title": row.get("title"),
                "atom_id": aid, "page": atom.get("page"),
                "section_hint": atom.get("section_hint"), "atom_type": atom.get("atom_type"),
                "rq_hint": atom.get("rq_hint"), "semantic_query_types": atom.get("semantic_query_types") or [],
                "source_window_id": atom.get("source_window_id"), "text": atom.get("text"),
                "atom_map_status": "FOUND" if atom else "MISSING_FROM_PACKET_MAP",
            })
    sheets["Evidence_Atoms"] = evidence_rows
    return sheets


def _write_sheet(wb: Workbook, title: str, rows: list[dict[str, Any]], editable: set[str] | None = None) -> None:
    ws = wb.create_sheet(title[:31])
    editable = editable or set()
    headers: list[str] = []
    for row in rows:
        for key in row:
            if key not in headers:
                headers.append(key)
    if not headers:
        headers = ["status"]
        rows = [{"status": "NO_ROWS"}]
    ws.freeze_panes = "A2"
    for c, key in enumerate(headers, 1):
        cell = ws.cell(1, c, key)
        cell.font = Font(bold=True)
        cell.fill = PatternFill("solid", fgColor="D9EAF7")
        cell.alignment = Alignment(wrap_text=True, vertical="top")
        cell.protection = Protection(locked=True)
    for r, row in enumerate(rows, 2):
        for c, key in enumerate(headers, 1):
            cell = ws.cell(r, c, _flat(row.get(key)))
            cell.alignment = Alignment(wrap_text=True, vertical="top")
            cell.protection = Protection(locked=key not in editable)
            if key in editable:
                cell.fill = PatternFill("solid", fgColor="FFF2CC")
    for c, key in enumerate(headers, 1):
        width = 55 if key in {"title", "definition_text", "evidence_quote", "claim", "instance_description", "reviewer_reason", "author_override_reason"} else 24
        ws.column_dimensions[ws.cell(1, c).column_letter].width = width
    if editable:
        ws.protection.sheet = True
        ws.protection.password = "ctipedia"


def write_review_bundle(
    rows: list[dict[str, Any]], output_dir: str | Path, *, step_id: str, next_step: str,
    auto_decision: Callable[[dict[str, Any]], tuple[Any, ...]], context_fields: list[str],
    filename_prefix: str | None = None,
) -> tuple[Path, Path]:
    materialized = list(rows)
    ids = [str(r.get("record_id") or "") for r in materialized]
    if any(not x for x in ids) or len(ids) != len(set(ids)):
        raise ValueError("review export requires unique non-empty record_id values")
    out = Path(output_dir) / "review"
    out.mkdir(parents=True, exist_ok=True)
    prefix = filename_prefix or step_id
    xlsx = out / f"{prefix}_review.xlsx"
    jsonl = out / f"{prefix}_review_template.jsonl"
    source_hash = _canonical_rows_hash(materialized)

    decisions: list[dict[str, Any]] = []
    for row in materialized:
        # auto_decision returns (keep, reason) or (keep, reason, extras). extras may name
        # "action" (recommendation other than ACCEPT/REEXTRACT/EXCLUDE default, e.g. MODIFY),
        # "repair_action" (08b rescue action that [A] writes with REEXTRACT),
        # "zero_result_action" (25b zero-result adjudication that [A] writes with MODIFY), and
        # "human_reason" (row that [A] leaves to a person).
        decided = auto_decision(row)
        keep, reason = decided[0], decided[1]
        extras = dict(decided[2]) if len(decided) > 2 and decided[2] else {}
        technical_repair_steps = {"phase2_fulltext_chunks", "phase2_semantic_candidates", "phase2_evidence_atoms"}
        recommendation = "ACCEPT" if keep else (
            "REEXTRACT" if step_id in technical_repair_steps or (step_id == "phase3_merged_master" and row.get("phase3_requires_adjudication"))
            else "EXCLUDE"
        )
        if extras.get("action"):
            recommendation = str(extras["action"]).upper()
        summary = _summary_row(row, step_id)
        context = {f.replace(".", "__"): _nested(row, f) for f in context_fields}
        if step_id == "phase2_gate_master" and keep:
            _flags, blocking = phase2_review_flags(row)
            if blocking and not extras.get("human_reason"):
                extras["human_reason"] = ";".join(blocking)
                reason = f"{reason}; review flags: {'; '.join(blocking)} (see review_flags)"
        human_reason = human_decision_reason(row) or extras.get("human_reason")
        if human_reason:
            reason = f"HUMAN DECISION REQUIRED: {reason}" if extras.get("human_reason") and not human_decision_reason(row) else f"HUMAN DECISION REQUIRED: {human_reason}"
        decisions.append({
            **summary, "step_id": step_id, "next_step": next_step,
            "auto_recommendation": recommendation, "auto_reason": reason,
            "auto_repair_action": extras.get("repair_action") or "",
            "auto_zero_result_action": extras.get("zero_result_action") or "",
            "auto_disposition": extras.get("disposition") or "",
            "auto_analytic_routes": ";".join(extras.get("analytic_routes") or []),
            "human_decision_required": bool(human_reason), **context,
            "reviewer_action": "PENDING", "reviewer_reason": "", "reviewer_name": "", "reviewer_timestamp": "",
            "author_override_action": "PENDING", "author_override_reason": "", "author_name": "", "author_timestamp": "",
            "review_disposition": "", "review_analytic_routes": "", "review_repair_action": "",
            "review_page_ranges": "", "review_pdf_path": "", "review_child_manifest": "",
            "review_zero_result_action": "",
            # rc4: semantic review only - chunks to add as candidates (MODIFY), e.g. "C00025-C00034; C00040"
            **({"review_add_chunk_ids": ""} if step_id == "phase2_semantic_candidates" else {}),
            # rc5: REEXTRACT = automatic rework of this record; settings e.g. "max_atoms=400; protect=C00049,C00053"
            **({"review_rerun_params": ""} if step_id in REPAIRABLE_STEPS | REWORK_STAGE_STEPS else {}),
            # rc6: REEXTRACT at a later gate can send the rework to the stage that caused the problem
            **({"review_rework_stage": ""} if step_id in REWORK_STAGE_STEPS else {}),
            # rc6: EXCLUDE says whether the record leaves the review (scientific) or only this test run
            "review_exclusion_category": "",
        })

    # Fail early when a Phase-3 extraction workbook would again contain empty automatic
    # fields. Only extraction steps have these status fields; the packet review before
    # the API submit (phase3_rq*_packet) does not.
    if step_id.startswith("phase3_rq") and step_id.endswith("_extraction"):
        for item in decisions:
            required = "rq1_status" if "rq1" in step_id else "rq2_status" if "rq2" in step_id else "rq3_status"
            if not item.get(required):
                raise ValueError(f"required automatic review field is empty: {required}")

    wb = Workbook()
    wb.remove(wb.active)
    _write_sheet(wb, "review_decisions", decisions, _EDITABLE)
    ws = wb["review_decisions"]
    headers = [ws.cell(1, c).value for c in range(1, ws.max_column + 1)]
    dv = DataValidation(type="list", formula1='"ACCEPT,MODIFY,REEXTRACT,EXCLUDE,PENDING"', allow_blank=False)
    ws.add_data_validation(dv)
    for key in ("reviewer_action", "author_override_action"):
        # an empty result (e.g. every second-coder answer rejected by the API) gives a sheet without
        # these columns; the bundle is still written so the run can show the empty stage
        if key not in headers or not decisions:
            continue
        col = headers.index(key) + 1
        letter = ws.cell(1, col).column_letter
        dv.add(f"{letter}2:{letter}{len(decisions)+1}")

    # rc4 (G8): Excel turns a typed range such as "1-20" or "3-5" into a date. Columns that take
    # ranges or ID lists are formatted as text, so the entry stays what the reviewer typed.
    def _dropdown(key: str, values: tuple[str, ...], strict: bool = True) -> None:
        if key not in headers or not decisions:
            return
        v = DataValidation(type="list", formula1='"' + ",".join(values) + '"', allow_blank=True)
        v.showErrorMessage = strict  # False: the list suggests values, free text stays possible
        ws.add_data_validation(v)
        letter = ws.cell(1, headers.index(key) + 1).column_letter
        v.add(f"{letter}2:{letter}{len(decisions)+1}")

    _dropdown("review_rework_stage", REWORK_STAGE_LABELS)
    _dropdown("review_exclusion_category", ("WISSENSCHAFTLICH", "NUR_TESTLAUF"))
    _dropdown("review_rerun_params", RERUN_PARAM_SUGGESTIONS, strict=False)
    for key in ("review_page_ranges", "review_add_chunk_ids", "review_analytic_routes", "review_rerun_params"):
        if key in headers and decisions:
            col = headers.index(key) + 1
            for r in range(2, len(decisions) + 2):
                ws.cell(r, col).number_format = "@"

    if "review_zero_result_action" in headers:
        zdv = DataValidation(type="list", formula1='"REEXTRACT,REMOVE_ROUTE,MANUAL_ACCEPT_ZERO"', allow_blank=True)
        ws.add_data_validation(zdv)
        zcol = headers.index("review_zero_result_action") + 1
        if decisions:
            zletter = ws.cell(1, zcol).column_letter
            zdv.add(f"{zletter}2:{zletter}{len(decisions)+1}")

    if "review_disposition" in headers:
        # S500 gate 15 (16.11.2026): OVERRIDE_KEEP = inclusion by a person against the model's Phase-2 gate
        dvals = "ANALYTIC_KEEP,OVERRIDE_KEEP,BACKGROUND_KEEP,MANUAL_PENDING,REPAIR_PENDING,EXCLUDED" if step_id == "phase2_gate_master" else "ANALYTIC_KEEP,BACKGROUND_KEEP,MANUAL_PENDING,REPAIR_PENDING,EXCLUDED"
        ddv = DataValidation(type="list", formula1=f'"{dvals}"', allow_blank=True)
        ws.add_data_validation(ddv)
        dcol = headers.index("review_disposition") + 1
        if decisions:
            dletter = ws.cell(1, dcol).column_letter
            ddv.add(f"{dletter}2:{dletter}{len(decisions)+1}")
    if "review_repair_action" in headers:
        rdv = DataValidation(type="list", formula1='"PROCESS_STANDARD,PROCESS_FULL_DOCUMENT,PROCESS_SELECTED_PAGES,PROCESS_PAGES_NO_FILTER,SPLIT_CONTAINER,OCR_RETRY,REMAP_PDF,BACKGROUND_ONLY,EXCLUDE,MANUAL_PENDING"', allow_blank=True)
        ws.add_data_validation(rdv)
        rcol = headers.index("review_repair_action") + 1
        if decisions:
            rletter = ws.cell(1, rcol).column_letter
            rdv.add(f"{rletter}2:{rletter}{len(decisions)+1}")

    for sheet, instance_rows in _instance_sheets(materialized, step_id).items():
        _write_sheet(wb, sheet, instance_rows, {"reviewer_instance_action", "reviewer_corrected_codes", "reviewer_reason", "reviewer_name", "reviewer_timestamp"})
        iws = wb[sheet[:31]]
        iheaders = [iws.cell(1, c).value for c in range(1, iws.max_column + 1)]
        if "reviewer_instance_action" in iheaders and instance_rows:
            idv = DataValidation(type="list", formula1='"ACCEPT,MODIFY,REEXTRACT,EXCLUDE,PENDING"', allow_blank=False)
            iws.add_data_validation(idv)
            icol = iheaders.index("reviewer_instance_action") + 1
            iletter = iws.cell(1, icol).column_letter
            idv.add(f"{iletter}2:{iletter}{len(instance_rows)+1}")

    metadata = [
        {"key": "schema_version", "value": REVIEW_SCHEMA_VERSION},
        {"key": "step_id", "value": step_id},
        {"key": "source_content_sha256", "value": source_hash},
        {"key": "record_count", "value": len(materialized)},
    ]
    _write_sheet(wb, "_review_metadata", metadata)
    wb["_review_metadata"].sheet_state = "hidden"
    add_human_sheet(wb, step_id)  # rc6: plain-language first sheet for people
    wb.save(xlsx)

    with jsonl.open("w", encoding="utf-8") as f:
        for row in decisions:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    write_review_guide(xlsx, step_id=step_id, next_step=next_step, context_fields=context_fields, force=True)
    return xlsx, jsonl


def _nested(row: dict[str, Any], path: str) -> Any:
    cur: Any = row
    for part in path.split("."):
        if not isinstance(cur, dict):
            return None
        cur = cur.get(part)
    return cur


# Phase-2 review flags (rc4, pilot-24 F13-F15). Deterministic text checks on the atoms the gate
# cited; they never change a judgment, they route the row to a person.
_DEFINITION_CUE = re.compile(
    r"\b(?:is|are|can be|could be|has been|have been)\s+(?:commonly\s+|generally\s+|often\s+)?(?:defined|described|understood|referred to|regarded|seen|viewed|considered)\s+as\b"
    r"|\brefers?\s+to\b|\bmeans\b|\bdenotes?\b|\bwe define\b|\bdefinition of\b"
    r"|\b(?:is|are)\s+(?:the|a|an)\s+(?:[a-z\-]+\s+){0,4}(?:knowledge|information|process|data|product|evidence|intelligence|discipline|practice|activity)\b", re.I)
_TYPOLOGY_CUE = re.compile(r"\b(?:strategic|operational|tactical|technical)\b[^.]{0,120}\b(?:strategic|operational|tactical|technical)\b", re.I)
_SECONDARY_CUE = re.compile(
    r"\b(?:survey|review|systematic|systemati[sz]ation|SoK|state[ -]of[ -]the[ -]art|overview|mapping study|literature|"
    r"comparative (?:analysis|study|evaluation)|an evaluation of (?:\w+[ ,]+){0,3}(?:taxonomies|standards|ontologies|formats|frameworks|platforms))\b", re.I)
_SECONDARY_ABSTRACT_CUE = re.compile(
    r"\b(?:this|our|the present)\s+(?:paper|article|work|study)?\s*(?:is a\s+)?(?:survey|review|systemati[sz]ation)s?\b|\bwe\s+(?:survey|review|systemati[sz]e|compare existing)\b"
    r"|\bsystematic (?:literature )?review\b|\bliterature (?:survey|review)\b|\bmapping study\b|\bSoK\b", re.I)
_RETURN_FLOW_CUE = re.compile(
    r"\bfe(?:e|d)d?(?:s|ing)?\s+back\b|\bfed back\b|\bfeedback loop\b|\bloops?\s+back\b|\bback\s+(?:to|into)\b|\bin return\b"
    r"|\b(?:refin|revis|updat|improv|adjust|correct|re-?prioriti[sz]|steer)\w*\b[^.]{0,80}\b(?:intelligence|requirements?|process|cycle|collection|analysis|indicators?|rules?|knowledge|feeds?)\b"
    r"|\blessons learned\b", re.I)
_NO_FEEDBACK_NOTE = re.compile(r"\b(?:no|not|without|lacks?)\b[^.]{0,80}\bfeedback\b", re.I)


def _cited_texts(row: dict[str, Any], key: str) -> list[str]:
    gate = row.get("fulltext_gate") or {}
    amap = ((row.get("phase2_packet") or {}).get("evidence_atoms_by_id")) or {}
    return [str((amap.get(a) or {}).get("text") or "") for a in ((gate.get("evidence_support") or {}).get(key) or [])]


def phase2_review_flags(row: dict[str, Any]) -> tuple[list[str], list[str]]:
    """(flags, blocking flags) of a Phase-2 gate row; blocking flags need a human decision."""
    gate = row.get("fulltext_gate") or {}
    routes = (row.get("routing") or {}).get("analytic_routes") or []
    flags: list[str] = []
    blocking: list[str] = []
    if gate.get("S4_secondary_study") and "A1" in routes:
        # Protocol S4: a survey, review, mapping study or SoK enters A1 only with its own new definition.
        flags.append("S4_secondary_study_in_A1: keep A1 only with the paper's own new CTI definition (protocol S4)")
        blocking.append("S4_secondary_study_in_A1")
    if not gate.get("S4_secondary_study") and "A1" in routes and _SECONDARY_CUE.search(str(row.get("title") or "")):
        flags.append("S4_signal_conflict: the title reads like a survey/review/SoK or a comparative evaluation, S4 is false and A1 is open; "
                     "if secondary, MODIFY without A1 unless the paper gives its own new definition (Codebook D9)")
        blocking.append("S4_signal_conflict")
    elif not gate.get("S4_secondary_study") and (_SECONDARY_CUE.search(str(row.get("title") or "")) or _SECONDARY_ABSTRACT_CUE.search(str(row.get("abstract") or ""))):
        flags.append("S4_signal_info: title or abstract use survey/review/comparative wording; S4 is false (check)")
    if "A1" in routes:
        texts = _cited_texts(row, "rq1_atom_ids")
        # a level typology is no definition (Codebook D5), also when it says "can be described as"
        definitional = [t for t in texts if _DEFINITION_CUE.search(t) and not _TYPOLOGY_CUE.search(t)]
        if texts and not definitional:
            typ = sum(1 for t in texts if _TYPOLOGY_CUE.search(t))
            # Not blocking: RQ1 extraction then finds no definition and the merged-master review
            # (25b) recommends REMOVE_ROUTE for A1 (Codebook D8).
            flags.append(f"A1_without_definitional_statement: none of the {len(texts)} rq1 atoms has a definitional verb"
                         + (f" ({typ} hold a level typology)" if typ else "") + "; MODIFY without A1 unless an atom defines CTI (Codebook D5, D8)")
    if gate.get("rq2_feedback_signal"):
        texts = _cited_texts(row, "rq2_feedback_atom_ids")
        notes = str(gate.get("notes") or "")
        if not any(_RETURN_FLOW_CUE.search(t) for t in texts) or _NO_FEEDBACK_NOTE.search(notes):
            why = "no cited feedback atom states a return flow" if not any(_RETURN_FLOW_CUE.search(t) for t in texts) else "the model's note denies a feedback flow"
            flags.append(f"feedback_signal_unsupported: {why}; check rq2_feedback_signal")
            if gate.get("rq2_gate_level") == "learning_loop_A2":
                blocking.append("feedback_signal_unsupported")
    conflicts = (row.get("phase2_round2") or {}).get("conflicts") or []
    if conflicts:
        # rc6: round 2 (all atoms) turned a round-1 decision against the paper; a person decides
        flags.append("round2_conflict: " + "; ".join(conflicts) + " (round 1 on the sample, round 2 with all atoms)")
        blocking.append("round2_conflict")
    if gate.get("cross_group_citations"):
        flags.append(f"cross_group_citations: {len(gate['cross_group_citations'])} atom citation(s) outside the atom's packet groups (kept)")
    excluded = not gate.get("S0_pass") or gate.get("exclude_code") not in (None, "", "EX8")
    if excluded and not (gate.get("evidence_atom_ids") or []):
        # Audit 27.11.2026 (register 21.1 #1): the import keeps such an exclusion and only lowers
        # HIGH to MEDIUM. Not blocking (the rule is unchanged); the flag makes the rows findable.
        flags.append("exclusion_without_cited_evidence: the model excluded the paper but no cited atom ID survived the import; "
                     "the exclusion rests on no shown passage - read the paper before confirming")
    return flags, blocking


def human_decision_reason(row: dict[str, Any]) -> str | None:
    """Why a record cannot take the automatic recommendation, or None.

    MANUAL_PENDING means the pipeline could not decide: a Phase-2 answer whose
    exclusion code contradicts its own criteria, or a paper that meets S0 but fits
    no route. Such rows are never filled automatically ([A]); the reviewer sets
    MODIFY (disposition and routes) or EXCLUDE.
    """
    routing = row.get("routing") or {}
    if routing.get("disposition") != "MANUAL_PENDING":
        return None
    conflict = (row.get("fulltext_gate") or {}).get("judgment_conflict")
    if conflict:
        return (f"the model's answer contradicts itself ({conflict}); decide inclusion and routes: "
                "MODIFY with review_disposition/review_analytic_routes, or EXCLUDE with the code as reason")
    return ("S0 is met but no route applies; MODIFY to ANALYTIC_KEEP with routes or to BACKGROUND_KEEP, "
            "or EXCLUDE with reason")


def review_allows_continue(row: dict[str, Any]) -> bool:
    return row.get("pipeline_continue") is not False


def _automatic_step_decision(row: dict[str, Any], step_id: str) -> tuple[bool, str]:
    if row.get("pipeline_continue") is False:
        return False, str(row.get("pipeline_stop_reason") or "stopped by prior reviewed step")
    if step_id == "phase2_fulltext_chunks":
        stats = row.get("stats") or {}
        ready = bool(row.get("chunks")) and stats.get("coverage_status") == "PASS"
        return ready, (
            "fulltext chunks and page coverage passed" if ready
            else "fulltext is not ready; select a materializing rescue action or exclude/background disposition"
        )
    if step_id == "phase2_semantic_candidates":
        stats = row.get("stats") or {}
        status = str(stats.get("coverage_status") or row.get("coverage_status") or "")
        candidates = row.get("candidates") or row.get("windows") or []
        ready = bool(candidates) and status in {"PASS", "RETRIEVAL_DEGRADED"}
        return ready, (
            f"semantic retrieval retained with coverage_status={status}" if ready
            else "semantic evidence is missing or requires manual evidence/retrieval fallback; do not exclude solely for retrieval failure"
        )
    if step_id == "phase2_evidence_atoms":
        atoms = row.get("atoms") or []
        ready = bool(atoms)
        return ready, ("evidence atoms available" if ready else "no evidence atoms; re-extract or add manual evidence")
    if step_id == "phase3_rq1_extraction":
        summary = _summary_row(row, step_id)
        status = summary.get("rq1_status")
        if status == "OK":
            return True, "RQ1 definitions available"
        if status == "NO_DEFINITION":
            return True, ("no accepted CTI definition: lineage/boundary instances are kept, the A1 route is adjudicated "
                          "in the merged-master review (routed_no_definition); check Rejected_Definitions")
        # rc4 (pilot 24, 00538): a zero result is kept and adjudicated at the merged master (25b);
        # before, the recommendation EXCLUDE stopped the run (RequireNoStoppedRecords).
        return True, "RQ1 zero result: record kept; the A1 route is adjudicated in the merged-master review (25b)"
    if step_id == "phase3_rq2_extraction":
        summary = _summary_row(row, step_id)
        ok = summary.get("rq2_status") == "OK"
        return True, "RQ2 process instances available" if ok else "RQ2 zero result: record kept; the A2 route is adjudicated in the merged-master review (25b)"
    if step_id == "phase3_rq3_extraction":
        summary = _summary_row(row, step_id)
        ok = summary.get("rq3_status") == "OK"
        return True, "RQ3 instances available" if ok else "RQ3 zero result: record kept; the B route is adjudicated in the merged-master review (25b)"
    if step_id == "phase3_merged_master" and row.get("phase3_requires_adjudication"):
        return merged_master_zero_result_decision(row)
    return True, "retained for evidence-bound manual review"


# Zero results that the merge may resolve automatically (rc4, G3): the track was extracted and
# gave no instance (or, for A1, no definition). Missing or invalid responses stay REEXTRACT.
_AUTO_REMOVABLE_ZERO = {"routed_zero_instances", "routed_no_definition", "no_definition"}


def merged_master_zero_result_decision(row: dict[str, Any]) -> tuple[bool, str, dict[str, Any]]:
    """Recommendation for a merged-master row with zero-result tracks.

    Extracted-but-empty tracks: MODIFY + REMOVE_ROUTE, keep the other routes (Codebook D8,
    rc4 D12) - [A] may apply this deterministic consequence. Missing or invalid responses:
    REEXTRACT. A row whose every route would go: a person decides (BACKGROUND_KEEP or
    MANUAL_ACCEPT_ZERO)."""
    routes = [r for r in ("A1", "A2", "B") if r in ((row.get("routing") or {}).get("analytic_routes") or [])]
    zero = list(dict.fromkeys(row.get("phase3_zero_result_tracks") or []))
    status_by_track = {"A1": row.get("rq1_status"), "A2": row.get("rq2_status"), "B": row.get("rq3_status")}
    if row.get("rq1_definition_status") == "no_definition":
        status_by_track["A1"] = "routed_no_definition"
    technical = [t for t in zero if status_by_track.get(t) not in _AUTO_REMOVABLE_ZERO]
    if technical:
        return False, (f"track(s) {technical} have no usable extraction ({[status_by_track.get(t) for t in technical]}): "
                       "REEXTRACT with review_rerun_params cause=missing_response or cause=invalid_response (resends the request; "
                       "a record without a packet has no request: then review_rework_stage Atome 11), "
                       "or MODIFY with REMOVE_ROUTE / MANUAL_ACCEPT_ZERO and a reason"), {}
    remaining = [r for r in routes if r not in zero]
    if not remaining:
        return False, (f"every route {routes} has a zero result: MODIFY with REMOVE_ROUTE and BACKGROUND_KEEP, "
                       "or MANUAL_ACCEPT_ZERO with a reason"), {"human_reason": "all_routes_zero"}
    return False, (f"zero result on {zero} ({[status_by_track.get(t) for t in zero]}): remove the route(s), keep {remaining} "
                   "(MODIFY, REMOVE_ROUTE; Codebook D8)"), {
        "action": "MODIFY", "zero_result_action": "REMOVE_ROUTE", "disposition": "ANALYTIC_KEEP", "analytic_routes": remaining}


def write_review_artifacts(rows, output_dir: str | Path, *, step_id: str, next_step: str, filename_prefix: str | None = None):
    materialized = list(rows)
    def decision(row: dict[str, Any]) -> tuple[Any, ...]:
        return _automatic_step_decision(row, step_id)
    return write_review_bundle(
        materialized, output_dir, step_id=step_id, next_step=next_step,
        filename_prefix=filename_prefix, auto_decision=decision, context_fields=[],
    )
