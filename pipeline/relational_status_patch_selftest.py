#!/usr/bin/env python3
from __future__ import annotations

from phase3_extract_rq1_definitions import schema as rq1_schema
from phase3_extract_rq2_process_instances import postprocess as rq2_post
from phase3_extract_rq3_field_evolution import postprocess as rq3_post
from phase3_build_shared_concept_vector import build as build_vector
from phase4_build_cross_rq_integration import derive_relational_intelligence_profile
from slr_models import Phase3RQ2Response, Phase3RQ3Response


def main() -> None:
    meaning = rq1_schema()["properties"]["definition_instances"]["items"]["properties"]["intelligence_meaning"]["properties"]
    assert "consumer_context_relation" in meaning["locus"]["items"]["enum"]
    assert "consumer_context_relation_required" in meaning["boundary_claim"]["items"]["enum"]

    rq2 = {
        "record_id": "00001_test",
        "paper_meta": {"title_extracted": "Test", "paper_type": "empirical", "cti_centrality": "core"},
        "paper_level_process_summary": {"models_referenced": [], "contribution_type": "applies_existing", "quality_dimensions": [], "quality_scope": [], "confidence": "HIGH", "notes": None},
        "process_instances": [{
            "id": 1, "process_instance_type": "organizational_practice", "process_scope": "intra_organizational",
            "instance_description": "Analysts answer a priority intelligence requirement for the SOC.",
            "triggers": [], "input_sources": ["telemetry_logs"], "transformation_activities": ["analysis_interpretation"],
            "artifacts": ["threat_report"], "actors": ["cti_analyst"], "intended_consumers": ["soc_analyst"],
            "information_requirements": ["Which campaign currently targets the organization?"],
            "requirement_types": ["priority_intelligence_requirement"], "sharing_mechanisms": [],
            "governance_conditions": [], "barriers": [], "usage_contexts": ["security_operations"],
            "decisions_actions": ["prioritize"], "outcomes": ["better_prioritization"],
            "feedback_sources": [], "feedback_mechanisms": [], "feedback_target": None, "process_relations": [],
            "intelligence_transformation_claim": "explicit_transformation_to_intelligence",
            "transformation_modes": ["analysis_interpretation", "human_analytic_judgment"],
            "cti_link_evidence_atom_ids": ["A0001"], "evidence_atom_ids": ["A0001"], "confidence": "HIGH", "notes": None,
        }],
        "rq2_notes": None,
    }
    rq2p = rq2_post(rq2, {})
    assert rq2p["process_instances"][0]["triggers"] == []
    assert "trigger" in rq2p["process_instances"][0]["structural_elements_present"]
    Phase3RQ2Response.model_validate(rq2p)

    rq3 = {
        "record_id": "00001_test",
        "paper_meta": {"title_extracted": "Test", "paper_type": "empirical", "cti_centrality": "core", "is_secondary_study": False, "source_authority_class": "peer_reviewed", "source_authority_needs_human_review": False},
        "field_evolution_instances": [{
            "id": 1, "evidence_level": "PAPER_CONTRIBUTION", "claim": "An LLM generates structured CTI objects.",
            "study_role": "primary_empirical", "research_method": ["experiment"], "contribution_type": ["artifact_system"],
            "thematic_focus": ["ai_ml_llm_in_cti"], "temporal_orientation": "current_state", "temporal_basis": "none",
            "time_period_or_years": None, "comparison_baseline": None, "evidence_base_count": None,
            "evolution_direction": ["no_direction_claim"], "field_maturity_signal": [],
            "standards_platforms_communities": ["STIX"], "ai_ml_llm_present": True,
            "ai_ml_llm_role": ["generation_summarization"], "automation_target": ["creation"],
            "method_family": ["large_language_model"], "data_source_type": ["cti_reports"],
            "evaluation_object": ["model_performance", "artifact_quality"], "claimed_shift": ["automation_of_creation"],
            "relation_to_rq1_definition": ["changes_form"], "relation_to_rq2_process": ["changes_creation"],
            "definitional_shift_claim": None, "processual_shift_claim": None, "evidence_atom_ids": ["A0002"],
            "evidence_quote": "Cyber threat intelligence (CTI) is generated as structured STIX objects by the LLM.",
            "confidence": "HIGH", "notes": None,
        }],
        "rq3_notes": None,
    }
    rq3p = rq3_post(rq3, {})
    item = rq3p["field_evolution_instances"][0]
    assert item["evaluation_depth"] == "representation_artifact"
    assert item["representation_output_type"] == "generated_representation"
    Phase3RQ3Response.model_validate(rq3p)

    merged = {
        "record_id": "00001_test", "title": "Test",
        "rq1_definition_instances": [{
            "definition_instance_id": "00001_test:D001", "A1_object": ["representation"], "A2_form": ["structured_object"],
            "A3_subject": [], "A4_purpose": ["decision_support"], "A5_consumer": ["soc_analyst"],
            "A7_scope": ["organizational_internal"], "A8_sources": [], "A9_quality": ["contextualized"],
            "A10_actionability": "explicit", "A11_temporality": "current_near_real_time", "A12_level": ["operational"],
            "A13_boundary": ["vs_threat_data"], "intelligence_meaning": {
                "epistemic_status": ["representation"], "agency": ["human_ai_hybrid"],
                "locus": ["consumer_context_relation"], "orientation": ["decision"],
                "necessary_conditions": ["context", "consumer_fit"],
                "boundary_claim": ["consumer_context_relation_required"],
            }, "evidence_atom_ids": ["A0001"],
            "cell_evidence": [
                {"dimension": d, "value": v, "support_status": "definition_stated", "evidence_atom_ids": ["A0001"]}
                for d, v in [("A1_object", "representation"), ("A2_form", "structured_object"), ("A4_purpose", "decision_support"),
                             ("A5_consumer", "soc_analyst"), ("A7_scope", "organizational_internal"), ("A9_quality", "contextualized"),
                             ("A10_actionability", "explicit"), ("A11_temporality", "current_near_real_time"), ("A13_boundary", "vs_threat_data"),
                             ("intelligence_meaning.epistemic_status", "representation"), ("intelligence_meaning.agency", "human_ai_hybrid"),
                             ("intelligence_meaning.locus", "consumer_context_relation"), ("intelligence_meaning.orientation", "decision"),
                             ("intelligence_meaning.necessary_conditions", "context"), ("intelligence_meaning.necessary_conditions", "consumer_fit"),
                             ("intelligence_meaning.boundary_claim", "consumer_context_relation_required")]
            ],
        }],
        "rq1_intelligence_lineage_instances": [], "rq1_boundary_concept_instances": [],
        "rq2_process_instances": rq2p["process_instances"], "rq3_field_evolution_instances": rq3p["field_evolution_instances"],
        "cross_rq_bridge_instances": [],
    }
    vector = build_vector(merged)
    assert vector["concept_vector"]["concept_scope"] == ["organizational_internal"]
    profile = derive_relational_intelligence_profile(merged, vector)
    # rc4: values that only co-occur in one instance are not a relation.
    assert "relationally_evidenced" not in profile["profile_labels"], profile["profile_labels"]
    assert "relational_dimensions_co_present" in profile["profile_labels"], profile["profile_labels"]
    assert profile["operational_outcome_evaluation_evidence"] is False
    # An evidenced usage relation of the intended consumer links requirement, consumer and use.
    linked = dict(merged)
    inst = dict(rq2p["process_instances"][0])
    inst["process_instance_id"] = "00001_test:P001"
    inst["process_relations"] = [{"source": "soc_analyst", "source_type": "actor", "relation": "uses", "target": "threat_report", "target_type": "artifact", "evidence_atom_ids": ["A0001"]}]
    linked["rq2_process_instances"] = [inst]
    profile_linked = derive_relational_intelligence_profile(linked, build_vector(linked))
    assert "relationally_evidenced" in profile_linked["profile_labels"], profile_linked["profile_labels"]
    assert "outcome_linked" in profile_linked["profile_labels"], profile_linked["profile_labels"]

    # D18 (S500 gate 31b, 18.11.2026): an action is no outcome. Consumer use plus only causes_action, or only
    # outcomes = unknown_or_unspecified, is not outcome_linked; produces_outcome in the same instance is.
    def profile_with(**changes):
        variant = dict(merged)
        one = dict(inst)
        one.update(changes)
        variant["rq2_process_instances"] = [one]
        return derive_relational_intelligence_profile(variant, build_vector(variant))["profile_labels"]
    use_rel = {"source": "soc_analyst", "source_type": "actor", "relation": "uses", "target": "threat_report", "target_type": "artifact", "evidence_atom_ids": ["A0001"]}
    action_rel = {"source": "threat_report", "source_type": "artifact", "relation": "causes_action", "target": "block ip", "target_type": "action", "evidence_atom_ids": ["A0001"]}
    outcome_rel = {"source": "block ip", "source_type": "action", "relation": "produces_outcome", "target": "fewer intrusions", "target_type": "outcome", "evidence_atom_ids": ["A0001"]}
    labels = profile_with(outcomes=[], process_relations=[use_rel, action_rel])
    assert "outcome_linked" not in labels, labels
    labels = profile_with(outcomes=["unknown_or_unspecified"], process_relations=[use_rel, action_rel])
    assert "outcome_linked" not in labels, labels
    labels = profile_with(outcomes=[], process_relations=[use_rel, action_rel, outcome_rel])
    assert "outcome_linked" in labels, labels

    # D18: learning_linked needs the verified process-level loop and the outcome in the same instance (03221: loop
    # in P001, outcomes only in other instances of the record).
    loop = {"learning_loop_verified": True, "learning_loop_scope_class": "process_level"}
    loop_inst = dict(inst); loop_inst.update(loop); loop_inst.update({"process_instance_id": "00001_test:P001", "outcomes": [], "process_relations": [use_rel]})
    other = dict(inst); other.update({"process_instance_id": "00001_test:P002", "outcomes": ["improved_detection"], "process_relations": [use_rel]})
    split = dict(merged); split["rq2_process_instances"] = [loop_inst, other]
    labels = derive_relational_intelligence_profile(split, build_vector(split))["profile_labels"]
    assert "learning_linked" not in labels and "local_correction_loop" in labels, labels
    joined_inst = dict(loop_inst); joined_inst["outcomes"] = ["improved_detection"]
    joined = dict(merged); joined["rq2_process_instances"] = [joined_inst]
    labels = derive_relational_intelligence_profile(joined, build_vector(joined))["profile_labels"]
    assert "learning_linked" in labels, labels
    print({"status": "PASS", "evaluation_depth": item["evaluation_depth"], "representation_output_type": item["representation_output_type"], "profile_labels": profile["profile_labels"], "profile_labels_linked": profile_linked["profile_labels"]})


if __name__ == "__main__":
    main()
