#!/usr/bin/env python3
from __future__ import annotations

import argparse
import re
from typing import Any

from slr_core import load_term_lists, PHASE3_ENUMS, build_batch_jsonl, contains_any, ensure_dir, join_examples, load_jsonl, prompt_examples, save_jsonl, term_list, write_xlsx
from slr_models import Phase3RQ3Response
from slr_review import write_review_artifacts
from phase3_rq_common import (
    api_mode_common,
    cti_abbreviations_used,
    expand_cti_abbreviations,
    export_requests_common,
    filter_phase2_records,
    import_responses_common,
    load_atoms_jsonl,
    cell_evidence_schema,
    enforce_cell_evidence,
    flag_uncited_values,
    phase3_system_prompt,
    prune_cell_evidence,
    record_auto_corrections,
    record_cti_abbreviations,
    stated_only_rules,
    value_atoms_schema,
    value_citation_rules,
    variant_without_value_citations,
)

# prompt2: shared opening (RQ3, input), rules once in the system prompt, user message =
# record + atoms only. title_extracted and the source-authority fields are no longer
# model output (they come from the record and its Phase-1 source type).
# prompt3 (Codebook v4.0-rc3, L7 pilot): SoK is a secondary study; questionnaire studies are empirical.
# prompt4 (Codebook v4.0-rc4, pilot-24 review): results a paper reports from a cited study are
# evidence_origin reported_from_cited_study (00538 E002 cited Jin et al. as its own data); the
# current state of the literature is no temporal change (05955, 02092); knowledge_graph only for
# graphs of CTI entities (00359); evidence_base_count counts independent sources (04963).
# prompt5 (rc7): stated-only coding with cell evidence for the inference-prone fields; rules for
# relation_to_rq1_definition, claimed_shift, evaluation_object and longitudinal (generalised from
# the pilot-24 review, no paper-specific wording).
# prompt6 (Codebook v4.0-rc8, J7 decision D40 on the A/B run of 09.11.2026): research_method
# conceptual_argumentation and comparative_artifact_analysis, claimed_shift from_reactive_to_proactive
# (research_method other 5/31, claimed_shift other 2/31 in the unreviewed primary answers).
# prompt7 (Codebook v4.1, D46, 19.11.2026): research_method narrative_review (J7 on the S500: 22 of 24 "other" were
# non-systematic literature reviews in 7 records).
PROMPT_VERSION = "phase3_rq3_field_evolution_v4_1_prompt7"
# Fields whose coded values need cell_evidence; value used when nothing valid is left.
RQ3_CELL_GUARDED: dict[str, list[str]] = {
    "relation_to_rq1_definition": ["no_relation"], "relation_to_rq2_process": ["no_relation"],
    "claimed_shift": ["none"], "evaluation_object": ["none"],
    "evolution_direction": ["no_direction_claim"], "field_maturity_signal": [],
}
# rc7 (D33): the other list fields cite their atoms per value as well (soft: flagged, not removed)
RQ3_VALUE_CITED: list[str] = [
    "research_method", "contribution_type", "thematic_focus", "standards_platforms_communities",
    "ai_ml_llm_role", "automation_target", "method_family", "data_source_type",
]
SYSTEM_PROMPT = phase3_system_prompt("rq3", f"""
field_evolution_instances: statements about CTI research or practice that bear on RQ3. RQ3 is CTI-bound: every instance rests on atoms about CTI; generic cyber-security or ML statements are no instances.
- evidence_level: PAPER_CONTRIBUTION is what this paper proposes, evaluates, observes or reports; a paper that introduces a model, LLM, platform, standard or result is a PAPER_CONTRIBUTION, not a field trend. EXPLICIT_FIELD_CLAIM is a claim about how the CTI field evolves that rests on an explicit temporal comparison, longitudinal data, a bibliometric, mapping or review evidence base, or a clearly stated historical comparison. It needs temporal_basis and time_period_or_years or comparison_baseline, and for reviews and mappings evidence_base_count (two or more sources); otherwise it is kept as a PAPER_CONTRIBUTION.
- Temporal change needs a stated comparison over time (years, periods, an earlier study or state named as baseline). A description of the current state of the field or literature, however broad its evidence base, has temporal_orientation current_state and is no temporal change.
- evidence_origin: own_data when this paper collected or analysed the data behind the instance; reported_from_cited_study when it reports a result of a cited study (name that study in cited_study); mixed when both. study_role and research_method describe this paper's own work, never the cited study's.
- evidence_base_count: the number of independent sources, datasets or studies the claim rests on (e.g. a review's corpus); several references cited in one sentence are not an evidence base; null when not stated.
- evolution_direction and field_maturity_signal only for an EXPLICIT_FIELD_CLAIM; a PAPER_CONTRIBUTION has no_direction_claim and []. human_ai_reconfiguration needs AI/ML/LLM work (ai_ml_llm_present true). Use organizational_adoption (organisations use a CTI platform or practice), community_growth (a sharing community or platform ecosystem grows) or research_attention_growth (more research or publications), not practice_adoption.
- evaluation_object: what was evaluated. Model accuracy is model_performance, not operational CTI value; keep extracted or generated representations (extraction_quality, artifact_quality) apart from analyst, decision, operational and organizational outcomes.
- ai_ml_llm_role, automation_target, method_family and data_source_type describe AI/ML/LLM work: not_applicable when ai_ml_llm_present is false. method_family knowledge_graph is a graph of CTI entities and their relations (threats, actors, indicators, attack patterns); syntactic, dependency or similarity graphs used for text processing are nlp_information_extraction.
- evaluation_object operational_outcome, decision_quality and organizational_value need a measured or observed effect on operations, decisions or the organisation; sharing latency or volume is sharing_effectiveness, usability or analyst speed is analyst_performance.
- standards_platforms_communities: names of the standards, platforms and communities (e.g. {join_examples(prompt_examples("communities"))}) the instance concerns.
- An instance that uses other in any list needs notes saying what other stands for; otherwise it is discarded.
- paper_meta.is_secondary_study: survey, review, systematization of knowledge (SoK), mapping or bibliometric study; not a questionnaire or interview study.
- relation_to_rq1_definition: a change the atoms themselves state about what CTI is, what it consists of, what it is for or where its boundary lies. Applying, operationalising, representing or automating an existing understanding of CTI, or proposing a new artifact for it, is no_relation.
- relation_to_rq2_process: a change the atoms state in how CTI is created, shared, used, fed back, governed or evaluated; otherwise no_relation.
- claimed_shift: a shift the atoms state as a change between two states (from one to another, moving from, increasingly, replacing, no longer). Contrasting a proposed artifact with alternatives, or describing a desirable property, is no claimed shift: none. from_reactive_to_proactive: the atoms state a move from reacting to incidents to anticipating threats.
- research_method conceptual_argumentation: this paper's own work is argument, conceptual analysis or a proposed concept or framework, without collecting or analysing data. comparative_artifact_analysis: this paper compares existing tools, platforms, standards or formats on stated features or criteria. narrative_review: this paper reviews literature without a stated systematic search and selection (otherwise systematic_review, scoping_review or mapping_study).
- evaluation_object: what the paper evaluates with reported data, measurements, a study or an explicit expert or user assessment. Aims, requirements, design goals and claimed benefits are no evaluation: none.
- temporal_orientation longitudinal needs data from several points in time.

""" + stated_only_rules(list(RQ3_CELL_GUARDED), ["none", "no_relation", "no_direction_claim", "unclear", "not_applicable"])
    + value_citation_rules(RQ3_VALUE_CITED))


def arr(vals: list[str]) -> dict[str, Any]:
    return {"type": "array", "items": {"type": "string", "enum": vals}}


def sarr() -> dict[str, Any]:
    return {"type": "array", "items": {"type": "string"}}


def nstr() -> dict[str, Any]:
    return {"type": ["string", "null"]}


EVIDENCE_LEVEL = ["PAPER_CONTRIBUTION", "EXPLICIT_FIELD_CLAIM"]
EVIDENCE_ORIGIN = ["own_data", "reported_from_cited_study", "mixed", "not_applicable"]
# rc4: temporal bases that state change over time; a systematic synthesis alone describes a state.
_CHANGE_BASES = {"explicit_year_comparison", "longitudinal_dataset", "bibliometric_time_series", "historical_comparison", "forecast_or_scenario", "other_explicit_comparison"}
_OPERATIONAL_OBJECTS = {"decision_quality", "operational_outcome", "organizational_value"}
_USER_OR_SHARING_OBJECTS = {"analyst_performance", "sharing_effectiveness"}
TEMPORAL_BASIS = [
    "none",
    "explicit_year_comparison",
    "longitudinal_dataset",
    "bibliometric_time_series",
    "systematic_or_mapping_synthesis",
    "historical_comparison",
    "forecast_or_scenario",
    "other_explicit_comparison",
]
STUDY_ROLE = [
    "primary_empirical", "conceptual_theoretical", "design_science", "secondary_synthesis",
    "standard_specification", "practice_report", "benchmark_evaluation", "other",
]
METHOD = [
    "qualitative_case_study", "quantitative_observational", "experiment", "simulation",
    "survey_questionnaire", "interviews_focus_groups", "mixed_methods", "design_science",
    "systematic_review", "scoping_review", "mapping_study", "bibliometric",
    "taxonomy_ontology", "formal_modeling", "benchmarking", "standard_development",
    "conceptual_argumentation", "comparative_artifact_analysis",  # rc8 D40
    "narrative_review",  # v4.1 D46
    "other", "unclear",
]
CONTRIB = [
    "descriptive_mapping", "explanatory_theory", "taxonomy_framework", "process_model",
    "technical_artifact", "dataset_benchmark", "evaluation_method", "standard_platform",
    "practice_guidance", "other",
]
THEMES = [
    "definitions_concepts", "creation_collection_analysis", "sharing_exchange",
    "usage_decision_action", "feedback_learning", "quality_actionability",
    "trust_governance_privacy", "standards_interoperability", "platforms_ecosystems",
    "human_analyst_roles", "ai_ml_automation", "llm_generative_ai",
    "knowledge_graphs_ontologies", "evaluation_benchmarking", "sector_context", "other",
]
TEMP = ["retrospective", "current_state", "longitudinal", "predictive_future", "historical_origin", "unspecified"]
DIRECTION = [
    "emergence", "growth", "diversification", "consolidation", "standardization",
    "automation", "integration", "fragmentation", "maturation", "decline",
    "no_direction_claim", "unclear",
]
MATURITY = [
    "terminological_fragmentation", "conceptual_convergence", "methodological_fragmentation",
    "methodological_maturation", "evaluation_immaturity", "benchmark_emergence",
    "standardization_maturity", "practice_adoption", "human_ai_reconfiguration",
    # rc4 (pilot 24, F37): practice_adoption bundled organisational use, community development and
    # research attention; new results use the three specific values (practice_adoption stays for old data)
    "organizational_adoption", "community_growth", "research_attention_growth", "unclear",
]
AI_ROLE = [
    "not_applicable", "data_collection", "information_extraction", "entity_relation_extraction",
    "classification_detection", "enrichment_correlation", "knowledge_representation",
    "generation_summarization", "decision_support", "sharing_automation", "quality_validation",
    "feedback_learning", "evaluation_benchmarking", "other",
]
AUTOMATION = ["not_applicable", "creation", "sharing", "usage", "feedback", "cross_phase", "other"]
METHOD_FAMILY = [
    "not_applicable", "supervised_ml", "unsupervised_ml", "deep_learning",
    "nlp_information_extraction", "large_language_model", "generative_ai", "knowledge_graph",
    "rule_based_symbolic", "hybrid_neuro_symbolic", "reinforcement_learning", "other",
]
DATA_SOURCE = [
    "not_applicable", "cti_reports", "ioc_feeds", "stix_misp_objects", "telemetry_logs",
    "malware_samples", "vulnerability_data", "dark_web_osint", "attack_knowledge_bases",
    "synthetic_data", "mixed_sources", "other",
]
EVAL_OBJECT = [
    "none", "model_performance", "extraction_quality", "artifact_quality", "interoperability",
    "sharing_effectiveness", "analyst_performance", "decision_quality", "operational_outcome",
    "organizational_value", "field_coverage", "benchmark_validity", "other",
]
EVALUATION_DEPTH_ORDER = {
    "none": 0, "technical_model": 1, "representation_artifact": 2,
    "interoperability_sharing": 3, "analyst_user": 4, "decision": 5,
    "operational_outcome": 6, "organizational_value": 7,
}

def _derive_evaluation_depth(values: list[str]) -> str:
    values=set(values or []); categories=set()
    if values & {"model_performance","extraction_quality","benchmark_validity","field_coverage"}: categories.add("technical_model")
    if "artifact_quality" in values: categories.add("representation_artifact")
    if values & {"interoperability","sharing_effectiveness"}: categories.add("interoperability_sharing")
    if "analyst_performance" in values: categories.add("analyst_user")
    if "decision_quality" in values: categories.add("decision")
    if "operational_outcome" in values: categories.add("operational_outcome")
    if "organizational_value" in values: categories.add("organizational_value")
    return max(categories,key=lambda x:EVALUATION_DEPTH_ORDER[x]) if categories else "none"

def _derive_representation_output_type(item: dict[str, Any]) -> str:
    roles=set(item.get("ai_ml_llm_role") or [])
    if "decision_support" in roles: return "decision_support_output"
    if "quality_validation" in roles: return "quality_validation_output"
    if "generation_summarization" in roles: return "generated_representation"
    if "knowledge_representation" in roles: return "structured_knowledge_representation"
    if roles & {"information_extraction","entity_relation_extraction","classification_detection","enrichment_correlation"}: return "extracted_or_enriched_representation"
    return "not_representation_focused"

CLAIMED_SHIFT = [
    "none", "from_manual_to_automated", "from_ioc_to_contextual_knowledge",
    "from_unstructured_to_structured", "from_detection_to_decision_support",
    "from_product_to_process", "from_linear_to_feedback_driven", "from_isolated_to_ecosystem",
    "from_human_only_to_hybrid_intelligence", "from_reactive_to_proactive",  # rc8 D40
    "other",
]
RQ1REL = [
    "changes_object", "changes_form", "changes_purpose", "changes_scope_context",
    "changes_meaning_of_intelligence", "expands_boundary", "narrows_boundary",
    "creates_definition_conflict", "supports_convergence", "no_relation", "unclear",
]
RQ2REL = [
    "changes_creation", "changes_sharing", "changes_usage", "changes_feedback",
    "changes_governance", "changes_actors", "changes_artifacts", "changes_quality_requirements",
    "changes_evaluation", "creates_new_pathway", "no_relation", "unclear",
]


def schema() -> dict[str, Any]:
    inst = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "id": {"type": "integer"},
            "evidence_level": {"type": "string", "enum": EVIDENCE_LEVEL},
            "claim": nstr(),
            "study_role": {"type": "string", "enum": STUDY_ROLE},
            "research_method": arr(METHOD),
            "contribution_type": arr(CONTRIB),
            "thematic_focus": arr(THEMES),
            "temporal_orientation": {"type": "string", "enum": TEMP},
            "temporal_basis": {"type": "string", "enum": TEMPORAL_BASIS},
            "time_period_or_years": nstr(),
            "comparison_baseline": nstr(),
            "evidence_base_count": {"type": ["integer", "null"], "minimum": 1},
            "evidence_origin": {"type": "string", "enum": EVIDENCE_ORIGIN},
            "cited_study": nstr(),
            "evolution_direction": arr(DIRECTION),
            "field_maturity_signal": arr(MATURITY),
            "standards_platforms_communities": sarr(),
            "ai_ml_llm_present": {"type": "boolean"},
            "ai_ml_llm_role": arr(AI_ROLE),
            "automation_target": arr(AUTOMATION),
            "method_family": arr(METHOD_FAMILY),
            "data_source_type": arr(DATA_SOURCE),
            "evaluation_object": arr(EVAL_OBJECT),
            "claimed_shift": arr(CLAIMED_SHIFT),
            "relation_to_rq1_definition": arr(RQ1REL),
            "relation_to_rq2_process": arr(RQ2REL),
            "definitional_shift_claim": nstr(),
            "processual_shift_claim": nstr(),
            "evidence_atom_ids": sarr(),
            "cell_evidence": cell_evidence_schema(list(RQ3_CELL_GUARDED)),
            "value_atoms": value_atoms_schema(RQ3_VALUE_CITED),
            "confidence": {"type": "string", "enum": PHASE3_ENUMS["confidence"]},
            "notes": nstr(),
        },
        "required": [
            "id", "evidence_level", "claim", "study_role", "research_method",
            "contribution_type", "thematic_focus", "temporal_orientation", "temporal_basis",
            "time_period_or_years", "comparison_baseline", "evidence_base_count", "evidence_origin", "cited_study",
            "evolution_direction", "field_maturity_signal", "standards_platforms_communities",
            "ai_ml_llm_present", "ai_ml_llm_role", "automation_target", "method_family",
            "data_source_type", "evaluation_object", "claimed_shift",
            "relation_to_rq1_definition", "relation_to_rq2_process",
            "definitional_shift_claim", "processual_shift_claim", "evidence_atom_ids",
            "cell_evidence", "value_atoms", "confidence", "notes",
        ],
    }
    meta = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "paper_type": {"type": "string", "enum": PHASE3_ENUMS["paper_type"]},
            "cti_centrality": {"type": "string", "enum": PHASE3_ENUMS["cti_centrality"]},
            "is_secondary_study": {"type": "boolean"},
        },
        "required": ["paper_type", "cti_centrality", "is_secondary_study"],
    }
    return {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "record_id": {"type": "string"},
            "paper_meta": meta,
            "field_evolution_instances": {"type": "array", "items": inst},
            "rq3_notes": nstr(),
        },
        "required": ["record_id", "paper_meta", "field_evolution_instances", "rq3_notes"],
    }


def build_user_prompt(record: dict[str, Any], packet: str) -> str:
    """The user message is the packet itself: record_id, title and the RQ3 atoms."""
    del record
    return packet


def _is_cti_grounded(text: str, abbreviations: list[dict[str, Any]] | None = None) -> bool:
    """RQ3 is CTI-bound: same CTI list as Phase-2 grounding (term_lists.json: cti_grounding).

    The paper's own abbreviation of a CTI name ("TI", Codebook v4.0-rc3, L7 pilot 02887)
    counts as that name; a bare "TI" never counts globally.
    """
    return contains_any(expand_cti_abbreviations(text, abbreviations or []), term_list("cti_grounding"))


_SECONDARY_METHODS = {"systematic_review", "scoping_review", "mapping_study", "bibliometric"}
_FIELD_TEMPORAL = {"retrospective", "longitudinal", "predictive_future", "historical_origin"}


def _clean(values: list[Any]) -> list[str]:
    out: list[str] = []
    for value in values or []:
        text = str(value)
        if text not in out:
            out.append(text)
    if len(out) > 1:
        out = [x for x in out if x not in {"unclear", "other", "not_applicable", "no_relation", "none"}]
    return out


def _append_note(item: dict[str, Any], message: str) -> None:
    item["notes"] = (str(item.get("notes") or "").strip() + " " + message).strip()


def _field_claim_supported(item: dict[str, Any]) -> tuple[bool, list[str]]:
    reasons: list[str] = []
    methods = set(item.get("research_method") or [])
    basis = str(item.get("temporal_basis") or "none")
    temporal = str(item.get("temporal_orientation") or "unspecified")
    period = str(item.get("time_period_or_years") or "").strip()
    baseline = str(item.get("comparison_baseline") or "").strip()
    count = item.get("evidence_base_count")
    secondary = item.get("study_role") == "secondary_synthesis" or bool(methods & _SECONDARY_METHODS)
    comparative = basis != "none" and (period or baseline)
    # rc4 (00820 E002): an explicit comparison with an earlier study or year is a temporal design
    # also when the paper describes today's state
    explicit_comparison = bool(baseline) and basis in _CHANGE_BASES
    if not (secondary or temporal in _FIELD_TEMPORAL or explicit_comparison):
        reasons.append("no_secondary_or_temporal_field_design")
    if not comparative:
        reasons.append("no_explicit_temporal_or_comparison_basis")
    if secondary and (count is None or int(count) < 2):
        reasons.append("secondary_claim_without_multi_source_evidence_count")
    return not reasons, reasons


# Release dates of CTI standards (term_lists.json standard_release_dates): a year in a claim
# that differs from the official date is annotated, never changed (01791 "STIX 2.1 ... 2017").
def _standard_date_notes(text: str) -> list[str]:
    notes = []
    for entry in (load_term_lists().get("standard_release_dates") or {}).get("standards") or []:
        name = str(entry.get("name") or "")
        if not name or not re.search(rf"\b{re.escape(name)}\b", text, re.I):
            continue
        official = str(entry.get("date") or "")[:4]
        window = " ".join(m.group(0) for m in re.finditer(rf"{re.escape(name)}[^.;]{{0,80}}", text, re.I))
        years = set(re.findall(r"\b(?:19|20)\d{2}\b", window))
        if official and years and official not in years:
            notes.append(f"{name}: text gives {sorted(years)}, {entry.get('status')} {entry.get('date')} ({entry.get('source')})")
    return notes


def _rc4_rq3_rules(item: dict[str, Any]) -> list[str]:
    """Deterministic rc4 rules on one RQ3 instance; every change is logged."""
    log: list[str] = []
    origin = str(item.get("evidence_origin") or "not_applicable")
    if origin == "reported_from_cited_study" and item.get("study_role") == "primary_empirical":
        item["study_role_model"] = item.get("study_role")
        item["study_role"] = "secondary_synthesis"
        log.append("study_role primary_empirical -> secondary_synthesis: the result is reported from a cited study")
    if origin in {"reported_from_cited_study", "mixed"}:
        item["evidence_role"] = "reported_secondary"
    elif origin == "own_data":
        item["evidence_role"] = "own_primary"
    if not item.get("ai_ml_llm_present") and "human_ai_reconfiguration" in (item.get("field_maturity_signal") or []):
        item["field_maturity_signal"] = [x for x in item["field_maturity_signal"] if x != "human_ai_reconfiguration"]
        log.append("human_ai_reconfiguration removed: ai_ml_llm_present is false")
    if item.get("evidence_level") == "EXPLICIT_FIELD_CLAIM":
        basis = str(item.get("temporal_basis") or "none")
        temporal = str(item.get("temporal_orientation") or "unspecified")
        baseline = str(item.get("comparison_baseline") or "").strip()
        period = str(item.get("time_period_or_years") or "").strip()
        if temporal in _FIELD_TEMPORAL and basis != "none":
            kind = "temporal_change"
        elif baseline and basis in _CHANGE_BASES:
            kind = "temporal_change"  # explicit comparison with an earlier study, year or state
        elif period and basis in {"longitudinal_dataset", "bibliometric_time_series", "explicit_year_comparison"}:
            kind = "temporal_change"
        else:
            kind = "field_state"
        item["field_claim_kind"] = kind
    text = " ".join(str(item.get(k) or "") for k in ("claim", "evidence_quote", "time_period_or_years"))
    notes = _standard_date_notes(text)
    if notes:
        item["standard_date_notes"] = notes
    if "knowledge_graph" in (item.get("method_family") or []) and not re.search(r"knowledge[- ]graph|ontolog|knowledge base", str(item.get("evidence_quote") or ""), re.I):
        item.setdefault("review_checks", []).append("method_family_knowledge_graph_not_in_evidence")
    count = item.get("evidence_base_count")
    if (item.get("evidence_level") == "EXPLICIT_FIELD_CLAIM" and isinstance(count, int) and count >= 2
            and item.get("study_role") != "secondary_synthesis" and not (set(item.get("research_method") or []) & _SECONDARY_METHODS)):
        # 04963 E001: eight neighbouring references counted as an evidence base of a trend
        item.setdefault("review_checks", []).append("evidence_base_count_without_secondary_design")
    return log


def _rq3_field_mapping(instances: list[dict[str, Any]], paper_meta: dict[str, Any]) -> dict[str, Any]:
    """Derive the v4/J6 field-mapping gate without asking the model to self-score."""
    explicit = [x for x in instances if x.get("evidence_level") == "EXPLICIT_FIELD_CLAIM"]
    # rc4 (05955, 02092): only a claim of change over time is temporal; a field-state claim
    # (current state of the literature) is not
    temporal = any(x.get("field_claim_kind") == "temporal_change" for x in explicit)
    methodological = any(x.get("research_method") for x in instances)
    thematic = any(x.get("thematic_focus") for x in instances)
    technology = any(
        x.get("ai_ml_llm_present")
        or x.get("standards_platforms_communities")
        or set(x.get("claimed_shift") or []) - {"none"}
        for x in instances
    )
    community = any(
        contains_any(str(v), term_list("rq3_community_markers"))
        for x in instances for v in (x.get("standards_platforms_communities") or [])
    )
    relation = any(
        (set(x.get("relation_to_rq1_definition") or []) - {"no_relation","unclear"})
        or (set(x.get("relation_to_rq2_process") or []) - {"no_relation","unclear"})
        for x in instances
    )
    dims = {
        "temporal_evolutionary_claim": temporal,
        "methodological_contribution": methodological,
        "thematic_field_contribution": thematic,
        "technology_shift": technology,
        "community_practice_shift": community,
        "relation_to_rq1_or_rq2": relation,
    }
    count = sum(bool(v) for v in dims.values())
    # rc3 (L7 pilot): only the secondary-study judgment counts; paper_type "survey" was also
    # given to questionnaire studies (00382, 00820).
    high_priority = bool(paper_meta.get("is_secondary_study"))
    if high_priority and instances:
        reason = "high_priority_secondary_or_standard"
        passed = True
    elif count >= 2:
        reason = "two_of_six_core"
        passed = True
    elif count == 1:
        reason = "one_context_dimension"
        passed = False
    else:
        reason = "no_cti_field_contribution"
        passed = False
    return {
        **dims,
        "field_state_claims": sum(1 for x in explicit if x.get("field_claim_kind") == "field_state"),
        "temporal_change_claims": sum(1 for x in explicit if x.get("field_claim_kind") == "temporal_change"),
        "rq3_field_dimensions_count": count,
        "rq3_gate_pass": passed,
        "rq3_gate_reason": reason,
        "instance_count": len(instances),
    }


def postprocess(result: dict[str, Any], base: dict[str, Any]) -> dict[str, Any]:
    base = base or {}
    abbreviations = record_cti_abbreviations(base, result)
    clean: list[dict[str, Any]] = []
    downgraded: list[dict[str, Any]] = []
    list_fields = [
        "research_method", "contribution_type", "thematic_focus", "evolution_direction",
        "field_maturity_signal", "standards_platforms_communities", "ai_ml_llm_role",
        "automation_target", "method_family", "data_source_type", "evaluation_object",
        "claimed_shift", "relation_to_rq1_definition", "relation_to_rq2_process",
    ]
    for item in result.get("field_evolution_instances") or []:
        quote = str(item.get("evidence_quote") or "")
        if not _is_cti_grounded(quote, abbreviations):
            # Lexical check (term_lists.json: cti_grounding) on the cited atoms. It is a
            # filter, not a substantive judgment, so every drop is recorded for review.
            downgraded.append({
                "original_id": item.get("id"),
                "reason": "no_cti_term_in_cited_atoms",
                "claim": item.get("claim"),
                "evidence_atom_ids": item.get("evidence_atom_ids") or [],
            })
            continue
        used = cti_abbreviations_used(quote, abbreviations)
        if used and not _is_cti_grounded(quote):
            item["cti_abbreviation_resolution"] = used
        for field in list_fields:
            item[field] = _clean(item.get(field) or [])
        if not item.get("ai_ml_llm_present"):
            item["ai_ml_llm_role"] = ["not_applicable"]
            item["automation_target"] = ["not_applicable"]
            item["method_family"] = ["not_applicable"]
            item["data_source_type"] = ["not_applicable"]
        # rc7: a coded value of a guarded field needs cell evidence, otherwise it is removed
        record_auto_corrections(item, enforce_cell_evidence(item, RQ3_CELL_GUARDED))

        supported, reasons = _field_claim_supported(item)
        requested_level = str(item.get("evidence_level") or "PAPER_CONTRIBUTION")
        if requested_level == "EXPLICIT_FIELD_CLAIM" and not supported:
            downgraded.append({
                "claim": item.get("claim"),
                "evidence_atom_ids": item.get("evidence_atom_ids") or [],
                "reasons": reasons,
            })
            item["evidence_level"] = "PAPER_CONTRIBUTION"
            item["evolution_direction"] = ["no_direction_claim"]
            item["field_maturity_signal"] = []
            if item.get("confidence") == "HIGH":
                item["confidence"] = "MEDIUM"
            _append_note(item, "Field-level claim downgraded: " + "; ".join(reasons) + ".")
        elif requested_level == "PAPER_CONTRIBUTION":
            item["evidence_level"] = "PAPER_CONTRIBUTION"
            item["field_maturity_signal"] = []
            if item.get("evolution_direction") not in ([], ["no_direction_claim"]):
                item["evolution_direction"] = ["no_direction_claim"]
            if item.get("confidence") == "HIGH":
                item["confidence"] = "MEDIUM"
        else:
            item["evidence_level"] = "EXPLICIT_FIELD_CLAIM"
        rc4_log = _rc4_rq3_rules(item)
        # rc6 (pilot 24, 01195/00382): the rule above turns study_role into secondary_synthesis when the
        # result is reported from a cited study. A field claim must then pass the check again (a secondary
        # claim needs two or more sources); before, it kept EXPLICIT_FIELD_CLAIM, failed the model invariant
        # and the whole record went to the import quarantine.
        if item.get("evidence_level") == "EXPLICIT_FIELD_CLAIM":
            supported_after, reasons_after = _field_claim_supported(item)
            if not supported_after:
                downgraded.append({
                    "claim": item.get("claim"),
                    "evidence_atom_ids": item.get("evidence_atom_ids") or [],
                    "reasons": reasons_after,
                    "after_rule": "study_role_secondary_reported_from_cited_study",
                })
                item["evidence_level"] = "PAPER_CONTRIBUTION"
                item["evolution_direction"] = ["no_direction_claim"]
                item["field_maturity_signal"] = []
                item.pop("field_claim_kind", None)
                if item.get("confidence") == "HIGH":
                    item["confidence"] = "MEDIUM"
                _append_note(item, "Field-level claim downgraded after the study-role rule: " + "; ".join(reasons_after) + ".")
                rc4_log.append("field claim downgraded after study_role change: " + "; ".join(reasons_after))
        if rc4_log:
            item["rc4_rule_log"] = rc4_log

        # rc4 (01791 E003, 00445 E001, 00538 E002): operational value needs an effect on
        # operations, decisions or the organisation; analyst and sharing evaluations are kept apart
        objects = set(item.get("evaluation_object") or [])
        operational = bool(objects & _OPERATIONAL_OBJECTS)
        item["user_or_sharing_evaluation_present"] = bool(objects & _USER_OR_SHARING_OBJECTS)
        item["evaluation_depth"] = _derive_evaluation_depth(item.get("evaluation_object") or [])
        item["representation_output_type"] = _derive_representation_output_type(item)
        item["operational_value_evidence_present"] = operational
        if item.get("ai_ml_llm_present") and set(item.get("evaluation_object") or []) <= {"model_performance", "extraction_quality"}:
            item["operational_value_evidence_present"] = False
            _append_note(item, "Technical performance only; no direct operational CTI value evidence.")
        other_fields = []
        for field in ["research_method","contribution_type","thematic_focus","method_family","data_source_type","evaluation_object","claimed_shift","relation_to_rq1_definition","relation_to_rq2_process"]:
            value = item.get(field)
            values = value if isinstance(value, list) else [value] if value not in {None, ""} else []
            if "other" in values:
                other_fields.append(field)
        if other_fields and not str(item.get("notes") or "").strip():
            downgraded.append({
                "original_id": item.get("id"),
                "reason": "other_requires_note_v4",
                "other_fields": other_fields,
                "evidence_atom_ids": item.get("evidence_atom_ids") or [],
            })
            continue
        # rc7: the rules above may clear guarded values (a downgraded field claim loses
        # evolution_direction and field_maturity_signal); their evidence entries go as well
        prune_cell_evidence(item, RQ3_CELL_GUARDED)
        flag_uncited_values(item, RQ3_VALUE_CITED)  # rc7 (D33): soft, values stay
        clean.append(item)

    for index, item in enumerate(clean, 1):
        item["id"] = index
        item["field_evolution_instance_id"] = f"{result.get('record_id')}:E{index:03d}"
    result["field_evolution_instances"] = clean
    result["rq3_field_claim_downgrades"] = downgraded
    # Every B-routed paper receives a dedicated field-mapping object, including
    # explicit null/failed mappings. Paper-level self-evaluation is not promoted
    # to a field-level evaluation or maturity claim.
    result["rq3_field_mapping"] = _rq3_field_mapping(clean, result.get("paper_meta") or {})
    # Two model calls judge whether the paper is a secondary study: Phase 2 (S4, which
    # restricts A1) and RQ3 (is_secondary_study). A disagreement is shown in the review
    # (rc3, L7 pilot 01786: SoK, S4 false in Phase 2, secondary in RQ3).
    s4 = (base.get("fulltext_gate") or result.get("fulltext_gate") or {}).get("S4_secondary_study")
    secondary = (result.get("paper_meta") or {}).get("is_secondary_study")
    if isinstance(s4, bool) and isinstance(secondary, bool) and s4 != secondary:
        result["secondary_study_flag_conflict"] = {"phase2_S4_secondary_study": s4, "rq3_is_secondary_study": secondary}
    else:
        result.pop("secondary_study_flag_conflict", None)
    return result


def flat_rows(results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {"record_id": row.get("record_id"), "title": row.get("title"), "year": row.get("year"), "doi": row.get("doi"), **item}
        for row in results
        for item in row.get("field_evolution_instances") or []
    ]


def main() -> None:
    ap = argparse.ArgumentParser(description="Phase 3 RQ3: evidence-level and temporally gated CTI field extraction")
    ap.add_argument("--phase2-master", required=True)
    ap.add_argument("--evidence-atoms-jsonl", required=True)
    ap.add_argument("-o", "--output-dir", default="phase3_rq3_out")
    ap.add_argument("--mode", choices=["export", "api", "import-responses"], default="export")
    ap.add_argument("--responses-dir")
    ap.add_argument("--responses-jsonl")
    ap.add_argument("--model", default="gpt-5.6-terra")
    ap.add_argument("--service-tier", choices=["auto", "flex"], default="auto")
    ap.add_argument("--sleep", type=float, default=0.0)
    ap.add_argument("--write-batch-jsonl", action="store_true")
    ap.add_argument("--max-atoms", type=int, default=130)
    ap.add_argument("--max-atom-chars", type=int, default=1000)
    ap.add_argument("--max-output-tokens", type=int, default=12000)
    ap.add_argument("--no-value-citations", action="store_true", help="rc7 without D33 value_atoms (A/B variant D; runner: CTIPEDIA_VALUE_CITATIONS=0)")
    args = ap.parse_args()
    system_prompt, sch, prompt_version = SYSTEM_PROMPT, schema(), PROMPT_VERSION
    if args.no_value_citations:  # rc7 without D33 (A/B variant D; runner: CTIPEDIA_VALUE_CITATIONS=0)
        system_prompt, sch, prompt_version = variant_without_value_citations(
            SYSTEM_PROMPT, schema(), PROMPT_VERSION, RQ3_VALUE_CITED, "field_evolution_instances")

    out = ensure_dir(args.output_dir)
    records = filter_phase2_records(load_jsonl(args.phase2_master), "rq3")
    atoms = load_atoms_jsonl(args.evidence_atoms_jsonl)
    entries = export_requests_common(
        records=records,
        output_dir=out,
        atoms_by_record=atoms,
        track="rq3",
        system_prompt=system_prompt,
        user_builder=build_user_prompt,
        schema_name="phase3_rq3_response",
        schema=sch,
        model=args.model,
        service_tier=args.service_tier,
        prompt_version=prompt_version,
        max_output_tokens=args.max_output_tokens,
        max_atoms=args.max_atoms,
        max_atom_chars=args.max_atom_chars,
    )
    if args.write_batch_jsonl:
        build_batch_jsonl(entries, out / "phase3_rq3_openai_batch.jsonl")
    if args.mode == "export":
        return
    prepared = load_jsonl(out / "phase3_rq3_prepared_records.jsonl")
    if args.mode == "api":
        results = api_mode_common(
            records=prepared, output_dir=out, entries=entries, track="rq3", sleep_s=args.sleep,
            schema=sch, postprocessor=postprocess, pydantic_model=Phase3RQ3Response,
        )
    else:
        results = import_responses_common(
            records=prepared, output_dir=out, track="rq3", responses_jsonl=args.responses_jsonl,
            responses_dir=args.responses_dir or out / "raw_api_responses", schema=sch,
            postprocessor=postprocess, pydantic_model=Phase3RQ3Response,
        )
    save_jsonl(out / "phase3_rq3_field_evolution_master.jsonl", results)
    columns = [
        "record_id", "title", "year", "doi", "field_evolution_instance_id", "evidence_level",
        "claim", "study_role", "research_method", "contribution_type", "thematic_focus",
        "temporal_orientation", "temporal_basis", "time_period_or_years", "comparison_baseline",
        "evidence_base_count", "evidence_origin", "cited_study", "evidence_role", "field_claim_kind", "evolution_direction", "field_maturity_signal",
        "standards_platforms_communities", "ai_ml_llm_present", "ai_ml_llm_role",
        "automation_target", "method_family", "data_source_type", "evaluation_object", "evaluation_depth", "representation_output_type",
        "claimed_shift", "relation_to_rq1_definition", "relation_to_rq2_process",
        "definitional_shift_claim", "processual_shift_claim", "operational_value_evidence_present", "user_or_sharing_evaluation_present",
        "standard_date_notes", "review_checks", "rc4_rule_log",
        "evidence_atom_ids", "evidence_quote", "confidence", "notes",
    ]
    write_xlsx(flat_rows(results), out / "phase3_rq3_field_evolution.xlsx", [(key, key) for key in columns], sheet_name="rq3_evolution")
    write_review_artifacts(results, out, step_id="phase3_rq3_extraction", next_step="phase3_merged_master")


if __name__ == "__main__":
    main()
