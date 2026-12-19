#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from pipeline_contracts import is_analytic_record, own_processes, rq2_synthesis_status, validate_phase2_contract
from slr_core import load_jsonl, save_jsonl, write_xlsx
from slr_models import SharedConceptVector
from slr_review import review_allows_continue, write_review_artifacts

RQ1_MAP = {
    "A1_object": "concept_object", "A2_form": "concept_form", "A3_subject": "concept_subject",
    "A4_purpose": "concept_purpose", "A5_consumer": "concept_consumer",
    # rc4 (F31): the definition's own process link was missing (10 definitions, 20 cell entries)
    "A6_process_link": "concept_process_link",
    "A7_scope": "concept_scope", "A8_sources": "concept_sources", "A9_quality": "concept_quality",
    "A13_boundary": "concept_boundary",
}
RQ2_MAP = {
    "domains_present": "concept_process_domain", "transformation_modes": "concept_transformation_mode",
    "artifacts": "concept_form", "governance_conditions": "concept_governance",
    "barriers": "concept_barrier", "usage_contexts": "concept_usage_context",
    "decisions_actions": "concept_action", "outcomes": "concept_outcome",
    # rc8 (D34): claims for the paper's own contribution, never concept_outcome (cross-RQ outcome evidence)
    "claimed_benefits": "concept_claimed_benefit",
    "intended_consumers": "concept_intended_consumer", "information_requirements": "concept_information_requirement",
    "requirement_types": "concept_requirement_type",
}
RQ3_MAP = {
    "thematic_focus": "concept_field_theme", "research_method": "concept_research_method",
    "contribution_type": "concept_contribution_type", "standards_platforms_communities": "concept_standard_platform_community",
    "ai_ml_llm_role": "concept_ai_role", "automation_target": "concept_automation_target",
    "method_family": "concept_method_family", "evaluation_object": "concept_evaluation_object",
    "evaluation_depth": "concept_evaluation_depth", "representation_output_type": "concept_representation_output_type",
    "claimed_shift": "concept_claimed_shift", "relation_to_rq1_definition": "concept_rq1_change",
    "relation_to_rq2_process": "concept_rq2_change", "field_maturity_signal": "concept_field_maturity_signal",
}


def inst_id(item: dict[str, Any], fallback: str) -> str:
    return str(
        item.get("definition_instance_id") or item.get("process_instance_id")
        or item.get("field_evolution_instance_id") or item.get("instance_id") or fallback
    )


def atom_ids(item: dict[str, Any]) -> list[str]:
    return [str(value) for value in item.get("evidence_atom_ids") or [] if value]


# Fields of RQ1 lineage and boundary instances that are concepts (rc4, F31: page numbers and
# section names had become concept values, 24 entries in the pilot).
LINEAGE_CONCEPT_FIELDS = {"lineage_type": "concept_rq1_lineage_type", "term": "concept_rq1_lineage_term", "relation_to_cti": "concept_rq1_lineage_relation"}
BOUNDARY_CONCEPT_FIELDS = {"concept": "concept_rq1_boundary_concept", "boundary_relation": "concept_rq1_boundary_relation"}


def add(store: dict[tuple[str, str], dict[str, Any]], field: str, value: Any, source: str, atoms: list[str], source_rq: str,
        support_status: str | None = None, provenance: dict[str, Any] | None = None) -> None:
    value = str(value or "").strip()
    if not value or value in {"none", "unspecified", "unknown_or_unspecified", "unclear", "not_applicable", "no_relation"} or not atoms:
        return
    key = (field, value)
    item = store.setdefault(key, {
        "concept_field": field, "concept_value": value, "source_instance_ids": [],
        "evidence_atom_ids": [], "source_rqs": [], "support_statuses": [], "evidence_links": [],
    })
    # rc4 (F31): one link per source instance keeps instance, atoms, support status and provenance
    # together (the aggregated lists below lose which status belongs to which source)
    item["evidence_links"].append({"source_instance_id": source, "source_rq": source_rq, "support_status": support_status,
                                   "evidence_atom_ids": list(dict.fromkeys(atoms)), **(provenance or {})})
    if source not in item["source_instance_ids"]:
        item["source_instance_ids"].append(source)
    if source_rq not in item["source_rqs"]:
        item["source_rqs"].append(source_rq)
    if support_status and support_status not in item["support_statuses"]:
        item["support_statuses"].append(support_status)
    for atom in atoms:
        if atom not in item["evidence_atom_ids"]:
            item["evidence_atom_ids"].append(atom)


def add_mapped(store: dict[tuple[str, str], dict[str, Any]], item: dict[str, Any], mapping: dict[str, str], source: str, atoms: list[str], source_rq: str) -> None:
    for src, dst in mapping.items():
        values = item.get(src)
        if not isinstance(values, list):
            values = [values]
        for value in values:
            add(store, dst, value, source, atoms, source_rq)


def build(row: dict[str, Any]) -> dict[str, Any]:
    rid = str(row.get("record_id"))
    store: dict[tuple[str, str], dict[str, Any]] = {}
    source_rqs: set[str] = set()

    for index, definition in enumerate(row.get("rq1_definition_instances") or [], 1):
        source = inst_id(definition, f"{rid}:D{index:03d}")
        atoms = atom_ids(definition)
        # 00964: actionability "explicit" came from the cited Gartner definition, the paper's own
        # characterisation had "none" - the provenance keeps them apart
        prov = {"definition_provenance": definition.get("definition_provenance"), "is_primary_definition": bool(definition.get("is_primary")),
                "definition_family_id": definition.get("definition_family_id")}
        cell_index = {
            (str(x.get("dimension")), str(x.get("value"))): x
            for x in definition.get("cell_evidence") or [] if isinstance(x, dict)
        }
        # v4 M4: carry value-level evidence instead of assigning the entire
        # definition evidence bundle to every concept cell.
        for src, dst in RQ1_MAP.items():
            values = definition.get(src)
            if not isinstance(values, list):
                values = [values] if values not in {None, ""} else []
            for value in values:
                ev = cell_index.get((src, str(value))) or {}
                status = str(ev.get("support_status") or "")
                if status == "absent":
                    continue
                add(store, dst, value, source, [str(a) for a in ev.get("evidence_atom_ids") or []], "RQ1", status or None, prov)
        for src, dst in [("A10_actionability","concept_actionability"),("A11_temporality","concept_temporality")]:
            value = definition.get(src)
            if value not in {None, ""}:
                ev = cell_index.get((src, str(value))) or {}
                status = str(ev.get("support_status") or "")
                if status != "absent":
                    add(store, dst, value, source, [str(a) for a in ev.get("evidence_atom_ids") or []], "RQ1", status or None, prov)
        meaning = definition.get("intelligence_meaning") or {}
        for subfield in ["epistemic_status", "agency", "locus", "orientation", "necessary_conditions", "boundary_claim"]:
            for value in meaning.get(subfield) or []:
                dim = f"intelligence_meaning.{subfield}"
                ev = cell_index.get((dim, str(value))) or {}
                status = str(ev.get("support_status") or "")
                if status != "absent":
                    add(store, f"concept_intelligence_{subfield}", value, source, [str(a) for a in ev.get("evidence_atom_ids") or []], "RQ1", status or None, prov)
        for level in definition.get("source_reported_levels") or []:
            if not isinstance(level, dict):
                continue
            add(store, "concept_source_reported_level", level.get("level"), source, [str(a) for a in level.get("evidence_atom_ids") or []], "RQ1", "context_stated")
        projection = definition.get("derived_level_projection")
        if projection and projection != "not_projected":
            # Analytical projections are deliberately segregated from source-reported labels.
            add(store, "concept_derived_level_projection", projection, source, atoms, "RQ1", "analytically_derived")
        if atoms:
            source_rqs.add("RQ1")

    # RQ1 boundary and lineage evidence belongs to the shared layer even when no
    # formal definition instance survived the definition gate.
    for prefix, collection, fields in [
        ("L", row.get("rq1_intelligence_lineage_instances") or [], LINEAGE_CONCEPT_FIELDS),
        ("B", row.get("rq1_boundary_concept_instances") or [], BOUNDARY_CONCEPT_FIELDS),
    ]:
        for index, item in enumerate(collection, 1):
            source = inst_id(item, f"{rid}:{prefix}{index:03d}")
            atoms = atom_ids(item)
            for key, dst in fields.items():
                value = item.get(key)
                values = value if isinstance(value, list) else [value]
                for entry in values:
                    add(store, dst, entry, source, atoms, "RQ1", None, {"rq1_source_kind": "lineage" if prefix == "L" else "boundary"})
            if atoms:
                source_rqs.add("RQ1")

    for index, process in enumerate(own_processes(row), 1):  # rc9 (D41): the paper's own processes only
        source = inst_id(process, f"{rid}:P{index:03d}")
        atoms = atom_ids(process)
        add_mapped(store, process, RQ2_MAP, source, atoms, "RQ2")
        prov2 = {"process_instance_type": process.get("process_instance_type")}
        add(store, "concept_process_pathway", process.get("pathway_type"), source, atoms, "RQ2", None, prov2)
        add(store, "concept_process_instance_type", process.get("process_instance_type"), source, atoms, "RQ2", None, prov2)
        add(store, "concept_intelligence_transformation_claim", process.get("intelligence_transformation_claim"), source, atoms, "RQ2", None, prov2)
        if process.get("integrated_pathway_verified"):
            add(store, "concept_process_integration", "verified_CSU", source, atoms, "RQ2", None, prov2)
        # rc4 (F31): feedback is kept with its status, source, mechanism and scope; the learning
        # loop is a separate value (before only verified_learning_loop reached the vector)
        status = str(process.get("feedback_status") or "absent")
        if status != "absent":
            fb = {**prov2, "feedback_status": status, "feedback_scope": process.get("feedback_scope"),
                  "feedback_target": process.get("feedback_target")}
            add(store, "concept_feedback_status", status, source, atoms, "RQ2", None, fb)
            for value in process.get("feedback_sources") or []:
                add(store, "concept_feedback_source", value, source, atoms, "RQ2", None, fb)
            for value in process.get("feedback_mechanisms") or []:
                add(store, "concept_feedback_mechanism", value, source, atoms, "RQ2", None, fb)
            add(store, "concept_feedback_scope", process.get("feedback_scope"), source, atoms, "RQ2", None, fb)
        if process.get("learning_loop_verified"):
            add(store, "concept_feedback_structure", "verified_learning_loop", source, atoms, "RQ2", None,
                {**prov2, "learning_loop_scope_class": process.get("learning_loop_scope_class")})
        if atoms:
            source_rqs.add("RQ2")

    for index, evolution in enumerate(row.get("rq3_field_evolution_instances") or [], 1):
        source = inst_id(evolution, f"{rid}:E{index:03d}")
        atoms = atom_ids(evolution)
        prov3 = {"rq3_evidence_level": evolution.get("evidence_level"), "rq3_field_claim_kind": evolution.get("field_claim_kind"),
                 "rq3_evidence_role": evolution.get("evidence_role"), "rq3_temporal_orientation": evolution.get("temporal_orientation")}
        for src, dst in RQ3_MAP.items():
            values = evolution.get(src)
            for value in (values if isinstance(values, list) else [values]):
                add(store, dst, value, source, atoms, "RQ3", None, prov3)
        add(store, "concept_rq3_evidence_level", evolution.get("evidence_level"), source, atoms, "RQ3", None, prov3)
        add(store, "concept_rq3_field_claim_kind", evolution.get("field_claim_kind"), source, atoms, "RQ3", None, prov3)
        add(store, "concept_temporal_orientation", evolution.get("temporal_orientation"), source, atoms, "RQ3", None, prov3)
        add(store, "concept_temporal_basis", evolution.get("temporal_basis"), source, atoms, "RQ3", None, prov3)
        if atoms:
            source_rqs.add("RQ3")

    evidence = sorted(store.values(), key=lambda item: (item["concept_field"], item["concept_value"]))
    vector: dict[str, list[str]] = {}
    for item in evidence:
        vector.setdefault(item["concept_field"], []).append(item["concept_value"])
    for key in vector:
        vector[key] = sorted(set(vector[key]))
    status = "POPULATED" if evidence else "SHARED_VECTOR_ZERO_RESULT"
    obj = {
        "record_id": rid,
        "title": row.get("title"),
        "vector_status": status,
        "source_rqs": sorted(source_rqs),
        "concept_vector": vector,
        "concept_evidence": evidence,
        "source_bridge_ids": [bridge.get("bridge_id") for bridge in row.get("cross_rq_bridge_instances") or []],
        # re-audit N03: an A2 record without an own process contributes no RQ2 concept; visible, not a silent 0
        "rq2_synthesis_status": rq2_synthesis_status(row),
    }
    return SharedConceptVector.model_validate(obj).model_dump(mode="json")


def main() -> None:
    ap = argparse.ArgumentParser(description="Build cross-RQ, evidence-bound Shared CTI Concept Vectors.")
    ap.add_argument("--phase3-master", required=True)
    ap.add_argument("-o", "--output-dir", required=True)
    args = ap.parse_args()
    out = Path(args.output_dir)
    out.mkdir(parents=True, exist_ok=True)
    rows: list[dict[str, Any]] = []
    flat: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    for row in load_jsonl(args.phase3_master):
        if not review_allows_continue(row):
            continue
        validate_phase2_contract(row)
        if not is_analytic_record(row):
            skipped.append({"record_id": row.get("record_id"), "reason": "not_analytic"})
            continue
        if row.get("phase3_requires_adjudication"):
            skipped.append({"record_id": row.get("record_id"), "reason": "phase3_zero_result_requires_adjudication"})
            continue
        vector = build(row)
        rows.append(vector)
        for evidence in vector["concept_evidence"]:
            flat.append({"record_id": vector["record_id"], "title": vector.get("title"), **evidence})
    save_jsonl(out / "phase3_shared_cti_concept_vectors.jsonl", rows)
    save_jsonl(out / "phase3_shared_cti_concept_vectors_flat.jsonl", flat)
    save_jsonl(out / "phase3_shared_cti_concept_vectors_skipped.jsonl", skipped)
    columns = ["record_id", "title", "concept_field", "concept_value", "support_statuses", "source_rqs", "source_instance_ids", "evidence_atom_ids", "evidence_links"]
    write_xlsx(flat, out / "phase3_shared_cti_concept_vectors.xlsx", [(key, key) for key in columns], sheet_name="shared_vector")
    write_review_artifacts(rows, out, step_id="phase3_shared_concept_vector", next_step="phase4_rq_synthesis")
    print(json.dumps({
        "records": len(rows), "concept_values": len(flat),
        "zero_results": sum(row.get("vector_status") == "SHARED_VECTOR_ZERO_RESULT" for row in rows),
        "zero_results_rq2_no_own_process": sum(row.get("vector_status") == "SHARED_VECTOR_ZERO_RESULT"
                                               and row.get("rq2_synthesis_status") == "no_own_process" for row in rows),
        "records_rq2_no_own_process": sum(row.get("rq2_synthesis_status") == "no_own_process" for row in rows),
        "skipped": len(skipped),
    }, indent=2))


if __name__ == "__main__":
    main()
