#!/usr/bin/env python3
from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
from typing import Any

from pipeline_contracts import is_analytic_record, own_processes, rq2_synthesis_status, validate_phase2_contract
from slr_core import load_jsonl, save_json, save_jsonl, write_xlsx
from slr_review import review_allows_continue, write_review_artifacts

INTEGRATION_RULES_VERSION = "typed_consumer_usage_v2_d18_instance_outcome"

# D18: an outcome is a stated outcome of the instance (outcomes, produces_outcome). causes_action is a usage
# relation in D18 (an action: block an IP, quarantine, tune alerts), and "unknown_or_unspecified" states no
# outcome. S500 gate 31b (18.11.2026): five outcome_linked labels rested only on causes_action.
NON_OUTCOME_VALUES = {"unknown_or_unspecified"}


def _instance_outcome(p: dict[str, Any], rels: list[dict[str, Any]]) -> bool:
    """The process instance states an outcome itself (D18)."""
    stated = [o for o in p.get("outcomes") or [] if str(o).strip() and str(o) not in NON_OUTCOME_VALUES]
    return bool(stated) or any(str(r.get("relation")) == "produces_outcome" for r in rels)


def idx(path: str | None) -> dict[str, dict[str, Any]]:
    if not path or not Path(path).exists():
        return {}
    out: dict[str, dict[str, Any]] = {}
    for row in load_jsonl(path):
        rid = str(row.get("record_id") or "")
        if not rid or not review_allows_continue(row) or row.get("review_included_in_final_artifact") is False:
            continue
        if rid in out:
            raise ValueError(f"duplicate reviewed record artifact: {rid}")
        out[rid] = row
    return out


def _concept_values(vector: dict[str, Any], field: str) -> set[str]:
    return {str(value) for value in (vector.get("concept_vector") or {}).get(field, []) if value}


def _dimension_evidence(vector: dict[str, Any], fields: set[str]) -> list[str]:
    return sorted({str(atom) for item in vector.get("concept_evidence") or [] if str(item.get("concept_field")) in fields for atom in item.get("evidence_atom_ids") or [] if atom})


def _instance_links(base: dict[str, Any]) -> dict[str, list[str]]:
    """Process instances in which relational dimensions are linked (rc4).

    Co-presence in the record vector is not a relation (pilot 24: four unconnected values were
    enough for relationally_evidenced, even with empty evidence lists). A link needs one RQ2
    process instance whose intended consumer is the actor/system source of an evidenced
    uses/consumes relation to an artifact, plus a stated requirement (or outcome).
    Names match exactly after case/whitespace normalization; an artifact, action description,
    or partial name is not a consumer identity. This is an instance-level association, not
    proof of a causal requirement-to-use-to-outcome chain or measured operational benefit.
    """
    links: dict[str, list[str]] = {"requirement_consumer_use": [], "consumer_use_outcome": []}
    for p in own_processes(base):
        if not p.get("evidence_atom_ids"):
            continue
        pid = str(p.get("process_instance_id") or "")
        if not pid:
            continue
        consumers = {" ".join(str(c).split()).casefold() for c in p.get("intended_consumers") or [] if str(c).strip()}
        rels = [r for r in p.get("process_relations") or [] if r.get("source") and r.get("target") and r.get("evidence_atom_ids") and not r.get("role_mismatch")]
        consumer_use = any(
            r.get("relation") in {"uses", "consumes"}
            and r.get("source_type") in {"actor", "system"}
            and r.get("target_type") == "artifact"
            and " ".join(str(r["source"]).split()).casefold() in consumers
            for r in rels
        )
        requirement = bool(p.get("information_requirements") or p.get("requirement_types"))
        if requirement and consumer_use:
            links["requirement_consumer_use"].append(pid)
        if consumer_use and _instance_outcome(p, rels):
            links["consumer_use_outcome"].append(pid)
    return links


def _learning_outcome_instances(base: dict[str, Any]) -> list[str]:
    """Verified process-level learning loops whose own instance states an outcome (D18: one instance links the
    dimensions). S500 gate 31b (18.11.2026): 03221 had the loop in P001 and outcomes only in P003/P004, and the
    record-level check made it learning_linked."""
    out: list[str] = []
    for p in own_processes(base):
        if not (p.get("learning_loop_verified") and p.get("learning_loop_scope_class") == "process_level"):
            continue
        rels = [r for r in p.get("process_relations") or [] if r.get("source") and r.get("target") and r.get("evidence_atom_ids") and not r.get("role_mismatch")]
        if p.get("evidence_atom_ids") and _instance_outcome(p, rels):
            out.append(str(p.get("process_instance_id") or ""))
    return out


def derive_relational_intelligence_profile(base: dict[str, Any], vector: dict[str, Any]) -> dict[str, Any]:
    representation = bool(_concept_values(vector,"concept_object") & {"representation","intelligence_product","collection","system_platform"} or _concept_values(vector,"concept_form") & {"ioc","ttp","report","feed","graph_relationship","structured_object","taxonomy_ontology","playbook","detection_content"} or _concept_values(vector,"concept_intelligence_locus") & {"product","representation","collection","system_platform"} or _concept_values(vector,"concept_representation_output_type") - {"not_representation_focused"})
    transformation = bool(_concept_values(vector,"concept_transformation_mode") or _concept_values(vector,"concept_intelligence_transformation_claim") & {"explicit_transformation_to_intelligence","implicit_transformation_to_intelligence"})
    requirement = bool(_concept_values(vector,"concept_requirement_type") or _concept_values(vector,"concept_information_requirement"))
    # rc4 (F40): context from the definition (RQ1) and from the use situation (RQ2) - before, only
    # RQ1 counted, so exactly the nine papers with a concept layer had context (01195 had none)
    context_rq1 = bool(_concept_values(vector,"concept_intelligence_necessary_conditions") & {"context","relevance","consumer_fit","integration"} or _concept_values(vector,"concept_scope"))
    context_rq2 = bool(_concept_values(vector,"concept_usage_context") or _concept_values(vector,"concept_information_requirement"))
    context = context_rq1 or context_rq2
    consumer = bool(_concept_values(vector,"concept_consumer") or _concept_values(vector,"concept_intended_consumer"))
    use = bool(_concept_values(vector,"concept_usage_context") or _concept_values(vector,"concept_action") or _concept_values(vector,"concept_intelligence_orientation") & {"action","decision","situational_awareness"})
    # rc4: evaluation as coded by RQ2 (paper summary) and by RQ3 (evaluation objects); a disagreement is shown
    rq2_summary = base.get("rq2_process_summary") or {}
    evaluation_rq2 = bool(rq2_summary.get("evaluation_present"))
    evaluation_rq3 = bool(_concept_values(vector,"concept_evaluation_object") - {"none"})
    evaluation = evaluation_rq2 or evaluation_rq3
    evaluation_depths = _concept_values(vector,"concept_evaluation_depth")
    outcome = bool(_concept_values(vector,"concept_outcome") or evaluation_depths & {"operational_outcome","organizational_value"})
    operational_outcome_evaluation = bool(evaluation_depths & {"operational_outcome","organizational_value"})
    # rc4 (F31/F40): feedback in its kinds - before only a verified learning loop counted
    statuses = _concept_values(vector,"concept_feedback_status")
    scopes = _concept_values(vector,"concept_feedback_scope")
    loops = [p for p in own_processes(base) if p.get("learning_loop_verified")]
    feedback_strict = "strict" in statuses
    feedback_local = bool(scopes & {"artifact_correction","model_or_tool_calibration"})
    feedback_process = bool(scopes - {"artifact_correction","model_or_tool_calibration","unspecified","none"})
    learning_loop = bool(loops)
    process_level_loop = any(p.get("learning_loop_scope_class") == "process_level" for p in loops)
    feedback = feedback_strict or bool(statuses & {"partial"})
    links = _instance_links(base)
    flags={"representation_evidence":representation,"transformation_evidence":transformation,"requirement_evidence":requirement,"context_evidence":context,"consumer_evidence":consumer,"situated_use_evidence":use,"evaluation_evidence":evaluation,"outcome_evidence":outcome,"feedback_evidence":feedback}
    labels=[]
    if representation and not (consumer and use): labels.append("representation_centred")
    if transformation and not (consumer and use): labels.append("transformation_centred")
    if context and consumer and use: labels.append("consumer_situated")
    if links["consumer_use_outcome"]: labels.append("outcome_linked")
    elif consumer and use and outcome: labels.append("outcome_co_present")
    if _learning_outcome_instances(base): labels.append("learning_linked")
    elif learning_loop: labels.append("local_correction_loop")
    if links["requirement_consumer_use"] and context: labels.append("relationally_evidenced")
    elif requirement and context and consumer and use: labels.append("relational_dimensions_co_present")
    if not labels: labels.append("partial_relational_evidence")
    actionability=_concept_values(vector,"concept_actionability"); actions=_concept_values(vector,"concept_action"); quality=_concept_values(vector,"concept_quality")
    basis="operational_outcome_evaluation" if operational_outcome_evaluation else "outcome_claim" if outcome else "consumer_situated_action" if actions and consumer and context else "concrete_action" if actions else "quality_only" if actionability and quality else "label_only" if actionability else "not_claimed"
    evidence_fields={"representation":{"concept_object","concept_form","concept_intelligence_locus","concept_representation_output_type"},"transformation":{"concept_transformation_mode","concept_intelligence_transformation_claim"},"requirement":{"concept_requirement_type","concept_information_requirement"},"context":{"concept_intelligence_necessary_conditions","concept_scope","concept_usage_context"},"consumer":{"concept_consumer","concept_intended_consumer"},"use":{"concept_usage_context","concept_action","concept_intelligence_orientation"},"evaluation":{"concept_evaluation_object","concept_evaluation_depth"},"outcome":{"concept_outcome","concept_evaluation_depth"},"feedback":{"concept_feedback_status","concept_feedback_structure","concept_feedback_scope"}}
    return {**flags,
            "context_evidence_rq1_definition": context_rq1, "context_evidence_rq2_use_situation": context_rq2,
            "evaluation_evidence_rq2": evaluation_rq2, "evaluation_evidence_rq3": evaluation_rq3,
            "evaluation_sources_disagree": evaluation_rq2 != evaluation_rq3,
            "feedback_strict_evidence": feedback_strict, "feedback_local_correction_evidence": feedback_local,
            "feedback_process_level_evidence": feedback_process, "learning_loop_evidence": learning_loop,
            "process_level_learning_loop_evidence": process_level_loop,
            "linked_process_instances": links,
            "operational_outcome_evaluation_evidence":operational_outcome_evaluation,"relational_dimensions_present_count":sum(flags.values()),"profile_labels":labels,"actionability_evidence_basis":basis,"dimension_evidence_atom_ids":{k:_dimension_evidence(vector,v) for k,v in evidence_fields.items()},"interpretation_limit":"Descriptive instance-level evidence profile only. *_linked/relationally_evidenced require an intended consumer as the actor/system source of an atom-evidenced uses/consumes relation to an artifact, in the same process instance as the stated requirement/outcome. This is not a verified causal requirement-to-use-to-outcome path or measured operational benefit. Co_present labels mean record-level co-presence. It does not declare intelligence status beyond the included literature's explicit evidence."}


RELATIONAL_COLUMNS = [
    "representation_evidence", "transformation_evidence", "requirement_evidence", "context_evidence",
    "context_evidence_rq1_definition", "context_evidence_rq2_use_situation", "consumer_evidence", "situated_use_evidence",
    "evaluation_evidence", "evaluation_evidence_rq2", "evaluation_evidence_rq3", "evaluation_sources_disagree",
    "outcome_evidence", "feedback_evidence", "feedback_strict_evidence", "feedback_local_correction_evidence",
    "feedback_process_level_evidence", "learning_loop_evidence", "process_level_learning_loop_evidence",
    "operational_outcome_evaluation_evidence", "relational_dimensions_present_count", "profile_labels", "actionability_evidence_basis",
]


def main() -> None:
    ap = argparse.ArgumentParser(description="Integrate only adjudicated analytic RQ artifacts into CTIpedia.")
    ap.add_argument("--phase3-master-with-bridge", required=True)
    ap.add_argument("--shared-concept-vectors", required=True)
    ap.add_argument("--rq1-record-artifacts-reviewed")
    ap.add_argument("--rq2-record-artifacts-reviewed")
    ap.add_argument("--rq3-record-artifacts-reviewed")
    ap.add_argument("--rq3-syntheses", help="rq3_slr_derived_trends.jsonl (Phase 4 RQ3): the synthesis IDs a record supports are linked (rc4)")
    ap.add_argument("--rq1-families", help="rq1 definition family file (Phase 4 RQ1, optional): family IDs are linked")
    ap.add_argument("-o", "--output-dir", required=True)
    args = ap.parse_args()
    out = Path(args.output_dir)
    out.mkdir(parents=True, exist_ok=True)

    shared = idx(args.shared_concept_vectors)
    r1 = idx(args.rq1_record_artifacts_reviewed)
    r2 = idx(args.rq2_record_artifacts_reviewed)
    r3 = idx(args.rq3_record_artifacts_reviewed)
    rows: list[dict[str, Any]] = []
    matrix: list[dict[str, Any]] = []
    excluded: list[dict[str, Any]] = []
    all_atoms: set[str] = set()  # record-qualified "record_id#atom_id" (rc4: atom IDs repeat across papers)
    all_bridges: list[dict[str, Any]] = []
    syntheses_by_record: dict[str, list[str]] = {}
    syntheses = load_jsonl(args.rq3_syntheses) if args.rq3_syntheses and Path(args.rq3_syntheses).exists() else []
    for t in syntheses:
        for rid in t.get("supporting_record_ids") or []:
            syntheses_by_record.setdefault(str(rid), []).append(str(t.get("derived_trend_id")))

    for base in load_jsonl(args.phase3_master_with_bridge):
        if not review_allows_continue(base):
            continue
        validate_phase2_contract(base)
        rid = str(base.get("record_id"))
        if not is_analytic_record(base):
            excluded.append({"record_id": rid, "reason": "not_analytic"})
            continue
        if base.get("phase3_requires_adjudication"):
            excluded.append({"record_id": rid, "reason": "phase3_zero_result_not_adjudicated"})
            continue
        vector = shared.get(rid)
        if vector is None:
            raise ValueError(f"missing shared concept vector for analytic record {rid}")
        if vector.get("vector_status") == "SHARED_VECTOR_ZERO_RESULT":
            # re-audit N03 (10.11.2026): an A2 record whose extracted processes are all referenced works, background
            # or unclear (D41) has no RQ2 evidence for the synthesis; it is listed with its own reason (and in
            # phase3_rq2_no_own_process_ledger.xlsx), not silently dropped and not counted as an RQ2 product.
            # A zero result accepted in review (MANUAL_ACCEPT_ZERO) is adjudicated, too.
            if rq2_synthesis_status(base) == "no_own_process":
                excluded.append({"record_id": rid, "reason": "rq2_no_own_process"})
                continue
            if base.get("phase3_zero_result_manual_acceptance"):
                excluded.append({"record_id": rid, "reason": "zero_result_manually_accepted_no_evidence"})
                continue
            raise ValueError(f"shared concept vector zero result must be adjudicated before Phase 4: {rid}")

        concept = r1.get(rid) if r1 else {
            "record_id": rid,
            "definition_instance_ids": [x.get("definition_instance_id") for x in base.get("rq1_definition_instances") or []],
            "lineage_instance_ids": [x.get("instance_id") for x in base.get("rq1_intelligence_lineage_instances") or []],
            "boundary_concept_instance_ids": [x.get("instance_id") for x in base.get("rq1_boundary_concept_instances") or []],
            "concept_vector": vector.get("concept_vector", {}),
            "evidence_atom_ids": sorted({a for x in (base.get("rq1_definition_instances") or []) + (base.get("rq1_intelligence_lineage_instances") or []) + (base.get("rq1_boundary_concept_instances") or []) for a in x.get("evidence_atom_ids") or []}),
        }
        production = r2.get(rid) if r2 else {
            "record_id": rid,
            "process_instance_ids": [x.get("process_instance_id") for x in own_processes(base)],
            "pathway_types": sorted({x.get("pathway_type") for x in own_processes(base) if x.get("pathway_type")}),
            "evidence_atom_ids": sorted({a for x in own_processes(base) for a in x.get("evidence_atom_ids") or []}),
        }
        evolution = r3.get(rid) if r3 else {
            "record_id": rid,
            "evolution_instance_ids": [x.get("field_evolution_instance_id") for x in base.get("rq3_field_evolution_instances") or []],
            "maturity_signals": sorted({v for x in base.get("rq3_field_evolution_instances") or [] if x.get("evidence_level") == "EXPLICIT_FIELD_CLAIM" for v in x.get("field_maturity_signal") or []}),
            "evidence_atom_ids": sorted({a for x in base.get("rq3_field_evolution_instances") or [] for a in x.get("evidence_atom_ids") or []}),
        }
        rq1_ids = (concept or {}).get("definition_instance_ids", []) + (concept or {}).get("lineage_instance_ids", []) + (concept or {}).get("boundary_concept_instance_ids", [])
        # rc4 (00030): lineage and boundary instances stay indexed when the A1 route (definition
        # corpus) was removed; they are RQ1 context, not definitions
        rq1_context_ids = [str(x.get("instance_id")) for x in (base.get("rq1_intelligence_lineage_instances") or []) + (base.get("rq1_boundary_concept_instances") or []) if x.get("instance_id")]
        rq1_ids = list(dict.fromkeys([str(x) for x in rq1_ids if x] + rq1_context_ids))
        rq2_ids = (production or {}).get("process_instance_ids", [])
        rq3_ids = (evolution or {}).get("evolution_instance_ids", [])
        if not (rq1_ids or rq2_ids or rq3_ids):
            excluded.append({"record_id": rid, "reason": "no_source_instances"})
            continue

        bridges = base.get("cross_rq_bridge_instances") or []
        all_bridges.extend(bridges)
        evidence = sorted(set(
            (concept or {}).get("evidence_atom_ids", [])
            + (production or {}).get("evidence_atom_ids", [])
            + (evolution or {}).get("evidence_atom_ids", [])
            + [atom for bridge in bridges for atom in bridge.get("evidence_atom_ids") or []]
            + [atom for item in vector.get("concept_evidence") or [] for atom in item.get("evidence_atom_ids") or []]
        ))
        if not evidence:
            raise ValueError(f"analytic integrated artifact lacks evidence atoms: {rid}")
        all_atoms.update(f"{rid}#{a}" for a in evidence)
        relational_profile = derive_relational_intelligence_profile(base, vector)
        item = {
            "record_id": rid, "title": base.get("title"), "year": base.get("year"),
            "analytic_routes": (base.get("routing") or {}).get("analytic_routes") or [],
            "concept_layer": concept, "production_layer": production, "evolution_layer": evolution,
            "shared_concept_vector": vector, "cross_rq_bridges": bridges,
            "relational_intelligence_evidence_profile": relational_profile,
            "evidence_layer": {
                "evidence_atom_ids": evidence,
                "evidence_atom_refs": [f"{rid}#{a}" for a in evidence],
                "source_instance_ids": sorted(set(rq1_ids + rq2_ids + rq3_ids)),
                "bridge_ids": [bridge.get("bridge_id") for bridge in bridges],
                "bridge_evidence_strength": {k: sum(1 for b in bridges if b.get("evidence_strength") == k) for k in ("shared_atom", "model_coded_relation", "rule_derived")},
                "rq3_synthesis_ids": syntheses_by_record.get(rid, []),
            },
            "dsr_components": {
                "constructs": "RQ1 CTI Conceptualization Framework",
                "model": "RQ2 Intelligence Production Meta-Model + RQ3 evidence-level Field Evolution Model",
                "method": "canonical routing, exact atom-bound extraction, relation verification, multi-paper trend aggregation",
                "instantiation": "machine-readable CTIpedia record artifact",
            },
        }
        rows.append(item)
        matrix.append({
            "record_id": rid, "title": base.get("title"),
            "concept_layer_present": bool((concept or {}).get("definition_instance_ids")), "rq1_context_instances": len(rq1_context_ids),
            "production_layer_present": bool(rq2_ids), "rq2_synthesis_status": rq2_synthesis_status(base),
            "evolution_layer_present": bool(rq3_ids), "shared_vector_status": vector.get("vector_status"),
            "bridge_count": len(bridges), "bridges_shared_atom": item["evidence_layer"]["bridge_evidence_strength"]["shared_atom"],
            "bridges_model_coded": item["evidence_layer"]["bridge_evidence_strength"]["model_coded_relation"],
            "rq3_synthesis_ids": syntheses_by_record.get(rid, []), "evidence_atom_count": len(evidence),
            **{k: relational_profile[k] for k in RELATIONAL_COLUMNS},
            "linked_process_instances": relational_profile["linked_process_instances"],
            "dimension_evidence_atom_ids": relational_profile["dimension_evidence_atom_ids"],
        })

    save_jsonl(out / "ctipedia_integrated_record_artifacts.jsonl", rows)
    save_jsonl(out / "ctipedia_integration_excluded.jsonl", excluded)
    # rc4 (F40): two different tables (before both held the same columns): layers and links, and the
    # relational evidence profile with its evidence references
    layer_columns = [
        "record_id", "title", "concept_layer_present", "rq1_context_instances", "production_layer_present", "rq2_synthesis_status",
        "evolution_layer_present", "shared_vector_status", "bridge_count", "bridges_shared_atom", "bridges_model_coded",
        "rq3_synthesis_ids", "evidence_atom_count",
    ]
    profile_columns = ["record_id", "title", *RELATIONAL_COLUMNS, "linked_process_instances", "dimension_evidence_atom_ids"]
    write_xlsx(matrix, out / "ctipedia_rq1_rq2_rq3_integration_matrix.xlsx", [(key, key) for key in layer_columns], sheet_name="integration")
    write_xlsx(matrix, out / "ctipedia_relational_intelligence_evidence_matrix.xlsx", [(key, key) for key in profile_columns], sheet_name="relational_evidence")
    artifact = {
        "artifact_name": "CTIpedia: Evidence-Based CTI Knowledge and Intelligence Production Model",
        "research_question": "What makes intelligence in Cyber Threat Intelligence?",
        "layers": {
            "concept": "RQ1: what CTI is and what intelligence means",
            "production": "RQ2: verified create-share-use-feedback relations",
            "evolution": "RQ3: paper contributions, explicit field claims, and separately aggregated SLR trends",
            "evidence": "record, instance, relation, and atom provenance",
            "relational_status": "descriptive evidence profile across representation, transformation, requirement, context, consumer, use, evaluation, outcome, and feedback",
        },
        "record_artifacts": len(rows), "excluded_before_integration": len(excluded),
        "excluded_by_reason": dict(sorted(Counter(str(x.get("reason")) for x in excluded).items())),
        "records_rq2_no_own_process": sum(1 for x in matrix if x.get("rq2_synthesis_status") == "no_own_process")
                                      + sum(1 for x in excluded if x.get("reason") == "rq2_no_own_process"),
        "cross_rq_bridges": len(all_bridges), "evidence_atoms": len(all_atoms),
        "evidence_atom_count_unit": "distinct record_id#atom_id pairs (rc4; before: atom IDs, which repeat across papers)",
        "cross_rq_bridges_by_evidence_strength": {k: sum(1 for b in all_bridges if b.get("evidence_strength") == k) for k in ("shared_atom", "model_coded_relation", "rule_derived")},
        "rq3_syntheses": {"file": args.rq3_syntheses, "count": len(syntheses),
                          "by_kind": {k: sum(1 for t in syntheses if t.get("synthesis_kind") == k) for k in ("CORPUS_PREVALENCE", "RECURRING_FIELD_CLAIM", "TEMPORAL_CHANGE")},
                          "review_status": "pending_author_adjudication (rq3_synthesis_author_review.xlsx)"},
        "quality_principles": [
            "no non-analytic or no-track records", "no unadjudicated zero-result records",
            "no cartesian bridge generation", "verified RQ2 relation paths",
            "RQ3 evidence-level separation", "complete source-instance and atom provenance",
            "no intelligence status inferred from artefact type alone", "relational profile is descriptive rather than a maturity score",
        ],
    }
    save_json(out / "ctipedia_integrated_dsr_artifact.json", artifact)
    write_review_artifacts(rows, out, step_id="phase4_cross_rq_integration", next_step="final_ctipedia_artifact")
    print(json.dumps({
        "records": len(rows), "excluded": len(excluded), "excluded_by_reason": artifact["excluded_by_reason"],
        "bridges": len(all_bridges), "evidence_atoms": len(all_atoms),
    }, indent=2))


if __name__ == "__main__":
    main()
