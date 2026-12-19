#!/usr/bin/env python3
"""Offline selftest for rc7: stated-only coding with cell evidence in RQ2/RQ3, automatic
corrections at import, and the anti-priming guard for prompts.

Pilot 24 (run l7_rc4_24_snowball_20261029_grobid): the reviewer changed most RQ2/RQ3 instances
(RQ3 59 of 67, RQ2 35 of 57, 54 of 474 relations excluded). Most changes removed values the
atoms do not state for the instance. rc7 asks the model for cell evidence for these fields and
removes values without it at import (D11: under-coding is the safer error); relations whose
types fit no role are removed as well (28 of 33 such relations were excluded by the reviewer).

The rules were derived from that review. To keep the prompts from being primed on those 24
papers, test_prompts_carry_no_pilot_material checks every API prompt against the pilot's record
IDs, distinctive title wording and paper-specific system names (selftest_fixtures/pilot24_holdout.json).

rc8 (D34-D39) came from the recall check on 10 A/B papers: test_rc8_claims_and_scope_rules checks the
new field claimed_benefits (cell evidence, never usage or outcome) and the rule texts; the
anti-priming guard also checks the 10 recall papers and the wording of the adjudicated quotes
(selftest_fixtures/recall10_holdout.json).
"""
from __future__ import annotations

import copy
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import phase3_extract_rq2_process_instances as rq2  # noqa: E402
import phase3_extract_rq3_field_evolution as rq3  # noqa: E402

PASSED: list[str] = []


def ok(name: str) -> None:
    PASSED.append(name)
    print(f"PASS {name}")


def _cell(dim: str, value: str, status: str = "context_stated", atoms: list[str] | None = None, basis: str | None = None) -> dict:
    return {"dimension": dim, "value": value, "support_status": status, "evidence_atom_ids": atoms or ["A0001"], "basis": basis}


def _rq3_instance(**kw) -> dict:
    inst = {
        "id": 1, "evidence_level": "PAPER_CONTRIBUTION", "claim": "A platform for exchanging threat intelligence objects.",
        "study_role": "design_science", "research_method": ["design_science"], "contribution_type": ["technical_artifact"],
        "thematic_focus": ["sharing_exchange"], "temporal_orientation": "current_state", "temporal_basis": "none",
        "time_period_or_years": None, "comparison_baseline": None, "evidence_base_count": None, "evidence_origin": "own_data",
        "cited_study": None, "evolution_direction": ["no_direction_claim"], "field_maturity_signal": [],
        "standards_platforms_communities": [], "ai_ml_llm_present": False, "ai_ml_llm_role": ["not_applicable"],
        "automation_target": ["not_applicable"], "method_family": ["not_applicable"], "data_source_type": ["not_applicable"],
        "evaluation_object": ["artifact_quality", "interoperability"], "claimed_shift": ["from_unstructured_to_structured"],
        "relation_to_rq1_definition": ["changes_form", "expands_boundary"], "relation_to_rq2_process": ["changes_sharing"],
        "definitional_shift_claim": None, "processual_shift_claim": None, "evidence_atom_ids": ["A0001", "A0002"],
        "cell_evidence": [
            _cell("evaluation_object", "artifact_quality", atoms=["A0002"]),
            _cell("relation_to_rq2_process", "changes_sharing", "analytically_derived"),  # no basis -> invalid
            _cell("relation_to_rq1_definition", "changes_form", "analytically_derived",
                  basis="The atom says the intelligence is kept as machine-readable objects instead of prose."),
        ],
        "value_atoms": [{"field": "research_method", "value": "design_science", "atom_ids": ["A0001"]}],
        "confidence": "MEDIUM", "notes": None,
        "evidence_quote": "The cyber threat intelligence is exchanged as structured objects between partners.",
    }
    inst.update(kw)
    return inst


def test_schema_requires_cell_evidence() -> None:
    import jsonschema
    for module, key in ((rq3, "field_evolution_instances"), (rq2, "process_instances")):
        schema = module.schema()
        item_schema = schema["properties"][key]["items"]
        assert "cell_evidence" in item_schema["required"], module.__name__
        entry = item_schema["properties"]["cell_evidence"]["items"]
        assert entry["properties"]["support_status"]["enum"] == ["context_stated", "analytically_derived"]
        assert set(entry["properties"]["dimension"]["enum"]) == set(module.RQ3_CELL_GUARDED if module is rq3 else module.RQ2_CELL_GUARDED)
    raw = {"record_id": "T", "paper_meta": {"paper_type": "design_science", "cti_centrality": "core", "is_secondary_study": False},
           "field_evolution_instances": [{k: v for k, v in _rq3_instance().items() if k != "evidence_quote"}], "rq3_notes": None}
    jsonschema.Draft202012Validator(rq3.schema()).validate(raw)
    broken = copy.deepcopy(raw)
    broken["field_evolution_instances"][0].pop("cell_evidence")
    assert list(jsonschema.Draft202012Validator(rq3.schema()).iter_errors(broken)), "schema must require cell_evidence"
    assert rq3.PROMPT_VERSION.endswith("v4_1_prompt7") and rq2.PROMPT_VERSION.endswith("prompt8_rc9")  # rc8 D40 (RQ3), rc9 D41 (RQ2)
    ok("RQ2/RQ3 schema require cell_evidence for the guarded fields (strict structured output)")


def test_rq3_values_without_cell_evidence_removed() -> None:
    result = {"record_id": "T", "paper_meta": {"is_secondary_study": False}, "field_evolution_instances": [_rq3_instance()]}
    out = rq3.postprocess(result, {})
    inst = out["field_evolution_instances"][0]
    assert inst["evaluation_object"] == ["artifact_quality"], inst["evaluation_object"]
    assert inst["claimed_shift"] == ["none"], inst["claimed_shift"]
    assert inst["relation_to_rq1_definition"] == ["changes_form"], inst["relation_to_rq1_definition"]
    assert inst["relation_to_rq2_process"] == ["no_relation"], "analytically_derived without basis is no valid evidence"
    fields = sorted(x["field"] for x in inst["auto_corrections"])
    assert fields == ["claimed_shift", "evaluation_object", "relation_to_rq1_definition", "relation_to_rq2_process"], fields
    assert {(c["dimension"], c["value"]) for c in inst["cell_evidence"]} == {("evaluation_object", "artifact_quality"), ("relation_to_rq1_definition", "changes_form")}
    # postprocess runs again after a review: no duplicate log entries, nothing else removed
    again = rq3.postprocess(copy.deepcopy(out), {})["field_evolution_instances"][0]
    assert again["auto_corrections"] == inst["auto_corrections"] and again["evaluation_object"] == ["artifact_quality"]
    ok("RQ3: values without cell evidence fall back to none/no_relation and are logged in auto_corrections; idempotent")


def test_rq3_downgrade_prunes_stale_cell_evidence() -> None:
    # An unsupported field claim (no temporal basis) is downgraded after the cell-evidence check and
    # loses evolution_direction / field_maturity_signal; their evidence entries must go at import,
    # not only when postprocess runs again after the review (pilot data: 8 stale entries).
    inst = _rq3_instance(
        evidence_level="EXPLICIT_FIELD_CLAIM", evolution_direction=["automation"],
        field_maturity_signal=["research_attention_growth"],
        cell_evidence=_rq3_instance()["cell_evidence"] + [
            _cell("evolution_direction", "automation"), _cell("field_maturity_signal", "research_attention_growth")])
    out = rq3.postprocess({"record_id": "T", "paper_meta": {"is_secondary_study": False}, "field_evolution_instances": [inst]}, {})
    got = out["field_evolution_instances"][0]
    assert got["evidence_level"] == "PAPER_CONTRIBUTION" and got["evolution_direction"] == ["no_direction_claim"], got["evolution_direction"]
    dims = {c["dimension"] for c in got["cell_evidence"]}
    assert not dims & {"evolution_direction", "field_maturity_signal"}, dims
    again = rq3.postprocess(copy.deepcopy(out), {})["field_evolution_instances"][0]
    assert again["cell_evidence"] == got["cell_evidence"] and again["auto_corrections"] == got["auto_corrections"]
    ok("RQ3: a downgraded field claim keeps no evidence entries for removed values; import = review result")


def _rq2_instance(**kw) -> dict:
    inst = {
        "id": 1, "instance_origin": "own_contribution", "origin_reference": None,  # rc9 (D41)
        "process_instance_type": "designed_workflow", "process_scope": "inter_organizational",
        "instance_description": "Analysts produce reports that partners use in incident response.",
        "triggers": [], "input_sources": [], "transformation_activities": ["analysis_interpretation"], "artifacts": [],
        "actors": ["analyst team", "partner"], "intended_consumers": [], "information_requirements": [], "requirement_types": [],
        "sharing_mechanisms": [], "governance_conditions": [], "barriers": [],
        "usage_contexts": ["incident_response", "situational_awareness"], "decisions_actions": ["investigate"],
        "outcomes": ["faster_response"], "feedback_sources": [], "feedback_mechanisms": [], "feedback_target": None,
        "feedback_scope": "none", "intelligence_transformation_claim": "no_transformation_claim", "transformation_modes": [],
        "process_relations": [
            {"source": "analyst team", "source_type": "actor", "relation": "produces", "target": "threat report", "target_type": "artifact", "evidence_atom_ids": ["A0001"]},
            {"source": "partner", "source_type": "actor", "relation": "uses", "target": "threat report", "target_type": "artifact", "evidence_atom_ids": ["A0002"]},
            {"source": "detection goal", "source_type": "outcome", "relation": "produces_outcome", "target": "fewer incidents", "target_type": "outcome", "evidence_atom_ids": ["A0002"]},
        ],
        "cti_link_evidence_atom_ids": ["A0001"], "evidence_atom_ids": ["A0001", "A0002", "A0003"],
        "cell_evidence": [_cell("usage_contexts", "incident_response", atoms=["A0002"]), _cell("decisions_actions", "investigate", atoms=["A0002"])],
        "value_atoms": [{"field": "actors", "value": "analyst team", "atom_ids": ["A0001"]},
                        {"field": "artifacts", "value": "threat report", "atom_ids": ["A0001"]}],  # not coded -> dropped
        "confidence": "MEDIUM", "notes": None,
    }
    inst.update(kw)
    return inst


def _rq2_result(inst: dict) -> dict:
    return {"record_id": "T", "paper_meta": {}, "paper_level_process_summary": {"contribution_modes": ["proposes_new"], "evaluation_present": False},
            "process_instances": [inst], "rq2_notes": None}


def _rq2_result_many(instances: list[dict]) -> dict:
    return {"record_id": "T", "paper_level_process_summary": {"models_referenced": []}, "process_instances": copy.deepcopy(instances)}


def test_rq2_values_and_role_mismatch() -> None:
    out = rq2.postprocess(_rq2_result(_rq2_instance()), {})
    inst = out["process_instances"][0]
    assert inst["usage_contexts"] == ["incident_response"] and inst["decisions_actions"] == ["investigate"] and inst["outcomes"] == []
    assert [r["relation"] for r in inst["process_relations"]] == ["produces", "uses"], inst["process_relations"]
    assert inst["relations_removed_by_rule"][0]["removed_by_rule"] == "D13_role_mismatch"
    rules = [x["rule"] for x in inst["auto_corrections"]]
    assert rules.count("value_without_cell_evidence") == 2 and "D13_role_mismatch" in rules, inst["auto_corrections"]
    # reviewer restores a removed value with cell evidence (MODIFY + cell_evidence_add): it stays
    inst["outcomes"] = ["faster_response"]
    inst["cell_evidence"].append({"dimension": "outcomes", "value": "faster_response", "support_status": "context_stated",
                                  "evidence_atom_ids": ["A0003"], "reviewer_added": True})
    log_before = list(inst["auto_corrections"])
    restored = rq2.postprocess(_rq2_result(inst), {})["process_instances"][0]
    assert restored["outcomes"] == ["faster_response"] and restored["auto_corrections"] == log_before
    assert len(restored["relations_removed_by_rule"]) == 1
    # the review row shows per record what the import removed (D30/D31)
    import slr_review
    removed_values = sum(len(e["removed"]) for e in inst["auto_corrections"] if e["rule"] == "value_without_cell_evidence")
    row = slr_review._summary_row({"record_id": "T", **out}, "phase3_rq2_extraction")
    assert row["auto_removed_value_count"] == removed_values and row["relations_removed_by_rule_count"] == 1, row
    assert row["audit_only_instance_count"] == 0
    ok("RQ2: uses/actions/outcomes without cell evidence removed; role-mismatch relations removed and kept for review; reviewer can restore; counts in the review row")


def test_legacy_responses_unchanged() -> None:
    legacy = _rq2_instance()
    legacy.pop("cell_evidence"); legacy.pop("value_atoms")
    inst = rq2.postprocess(_rq2_result(legacy), {})["process_instances"][0]
    assert inst["outcomes"] == ["faster_response"] and len(inst["process_relations"]) == 3 and not inst.get("auto_corrections")
    assert any(r.get("role_mismatch") for r in inst["process_relations"])
    legacy3 = _rq3_instance()
    legacy3.pop("cell_evidence"); legacy3.pop("value_atoms")
    inst3 = rq3.postprocess({"record_id": "T", "paper_meta": {}, "field_evolution_instances": [legacy3]}, {})["field_evolution_instances"][0]
    assert inst3["claimed_shift"] == ["from_unstructured_to_structured"] and not inst3.get("auto_corrections")
    assert "uncited_values" not in inst and "uncited_values" not in inst3
    ok("responses without cell_evidence (before rc7) keep their values; the role mismatch stays a flag")


def test_value_citations_soft() -> None:
    # D33: the other list values cite their atoms; a value without a citation stays and is flagged
    import slr_apply_review
    import slr_review
    out = rq2.postprocess(_rq2_result(_rq2_instance()), {})
    inst = out["process_instances"][0]
    assert inst["actors"] == ["analyst team", "partner"], "D33 never removes a value"
    assert inst["value_atoms"] == [{"field": "actors", "value": "analyst team", "atom_ids": ["A0001"]}], inst["value_atoms"]
    assert inst["uncited_values"] == [{"field": "actors", "value": "partner"},
                                      {"field": "transformation_activities", "value": "analysis_interpretation"}], inst["uncited_values"]
    again = rq2.postprocess(copy.deepcopy(out), {})["process_instances"][0]
    assert again["uncited_values"] == inst["uncited_values"] and again["value_atoms"] == inst["value_atoms"]
    assert slr_review._summary_row({"record_id": "T", **out}, "phase3_rq2_extraction")["uncited_value_count"] == 2
    # reviewer cites a value (MODIFY with value_atoms_add): the flag goes after the re-run postprocess
    slr_apply_review._merge_value_atoms(inst, [{"field": "actors", "value": "partner", "atom_ids": ["A0002"]}], "T", "Process_Instances")
    cited = rq2.postprocess(_rq2_result(inst), {})["process_instances"][0]
    assert cited["uncited_values"] == [{"field": "transformation_activities", "value": "analysis_interpretation"}], cited["uncited_values"]
    try:
        slr_apply_review._merge_value_atoms(inst, [{"field": "actors", "value": "partner", "atom_ids": ["A0999"]}], "T", "Process_Instances")
        raise AssertionError("an atom outside the instance evidence must be refused")
    except ValueError:
        pass
    out3 = rq3.postprocess({"record_id": "T", "paper_meta": {"is_secondary_study": False}, "field_evolution_instances": [_rq3_instance()]}, {})
    inst3 = out3["field_evolution_instances"][0]
    assert inst3["research_method"] == ["design_science"] and inst3["contribution_type"] == ["technical_artifact"]
    assert inst3["uncited_values"] == [{"field": "contribution_type", "value": "technical_artifact"},
                                       {"field": "thematic_focus", "value": "sharing_exchange"}], inst3["uncited_values"]
    assert slr_review._summary_row({"record_id": "T", **out3}, "phase3_rq3_extraction")["uncited_value_count"] == 2
    ok("D33: other list values cite atoms in value_atoms; uncited values stay and are flagged and counted; reviewer can cite them")


def test_rc8_claims_and_scope_rules() -> None:
    import jsonschema
    import phase3_build_shared_concept_vector as cv
    from slr_core import PHASE3_ENUMS
    item = rq2.schema()["properties"]["process_instances"]["items"]
    assert "claimed_benefits" in item["required"] and item["properties"]["claimed_benefits"]["items"]["enum"] == PHASE3_ENUMS["rq2_outcome"]
    assert "claimed_benefits" in item["properties"]["cell_evidence"]["items"]["properties"]["dimension"]["enum"]
    # a claimed benefit needs cell evidence (D30), and it never makes a usage domain or an outcome element
    inst = _rq2_instance(usage_contexts=[], decisions_actions=[], outcomes=[], claimed_benefits=["improved_detection", "faster_response"],
                         process_relations=[_rq2_instance()["process_relations"][0]],
                         cell_evidence=[_cell("claimed_benefits", "improved_detection", atoms=["A0003"])])
    raw = copy.deepcopy(_rq2_result(inst))
    raw["paper_meta"] = {"paper_type": "design_science", "cti_centrality": "core"}
    raw["paper_level_process_summary"] = {"models_referenced": [], "contribution_modes": ["proposes_new"], "evaluation_present": False,
                                          "evaluation_scope": "none", "evaluation_object": None, "evaluation_evidence_atom_ids": [],
                                          "quality_dimensions": [], "quality_scope": [], "confidence": "MEDIUM", "notes": None}
    jsonschema.Draft202012Validator(rq2.schema()).validate(raw)
    out = rq2.postprocess(_rq2_result(inst), {})
    got = out["process_instances"][0]
    assert got["claimed_benefits"] == ["improved_detection"] and got["outcomes"] == [], got
    assert {"field": "claimed_benefits", "removed": ["faster_response"]}.items() <= next(
        e for e in got["auto_corrections"] if e.get("field") == "claimed_benefits").items()
    assert got["domains_present"] == ["creation"] and "outcome" not in got["structural_elements_present"], got["domains_present"]
    assert out["paper_level_process_summary"]["claimed_benefits"] == ["improved_detection"]
    vector = cv.build({"record_id": "T", "rq2_process_instances": [got]})["concept_vector"]
    assert vector.get("concept_claimed_benefit") == ["improved_detection"] and "concept_outcome" not in vector, vector
    # the import accepts answers to requests sent before rc8 (no claimed_benefits); the request schema stays strict
    old_answer = copy.deepcopy(raw)
    old_answer["process_instances"][0].pop("claimed_benefits")
    assert list(jsonschema.Draft202012Validator(rq2.schema()).iter_errors(old_answer)), "request schema requires claimed_benefits"
    jsonschema.Draft202012Validator(rq2.import_schema(rq2.schema())).validate(old_answer)
    jsonschema.Draft202012Validator(rq2.import_schema(rq2.schema())).validate(raw)
    assert "claimed_benefits" in rq2.schema()["properties"]["process_instances"]["items"]["required"], "import_schema must not change the original"
    # responses before rc8 carry no such field and get none
    legacy = rq2.postprocess(_rq2_result(_rq2_instance()), {})
    assert "claimed_benefits" not in legacy["process_instances"][0] and "claimed_benefits" not in legacy["paper_level_process_summary"]
    # rule texts D34-D39 in the RQ2 prompt; the shared discipline names the exception only for RQ2
    sp = rq2.SYSTEM_PROMPT
    for anchor in ("- claimed_benefits: the benefits the paper claims for its own", "a goal for future work, and benefits of CTI in general, of other work or of the field are no claimed benefits",
                   "Handing CTI or results to a system of the same organisation or pipeline", "is usage: uses or consumes",
                   "Steps in which people work on CTI inside a tool or platform", "Publishing to other users of a platform or community is sharing",
                   "Performance figures of a system, model or tool", "are evaluation results", "only what consumers need to know",
                   # tightened after the rerun (prompt7): mechanism, function is no benefit, checking is no decision,
                   # demonstration and development-time tuning are evaluation, compliance_requirement is a consumer need
                   "Code a claimed benefit only when the atoms say how the contribution brings it about",
                   "That the contribution automates a step is what it does, not a benefit",
                   "Checking or curating is a creation step, not a decision", "a demonstration of what the paper's own system can do",
                   "not outcomes and not feedback", "compliance_requirement is intelligence a consumer needs to meet a rule",
                   "Requirements on a platform, tool, format or exchange", "the users or recipients the paper names for its own artifact or process",
                   "Exception: claimed_benefits and intended_consumers take what the paper claims or intends"):
        assert anchor in sp, anchor
    assert "Exception:" not in rq3.SYSTEM_PROMPT
    ok("rc8: claimed_benefits needs cell evidence, never usage/outcome, own concept; pre-rc8 answers unchanged; D34-D39 rule texts in the RQ2 prompt only")


def test_audit_only_survives_review_apply() -> None:
    """A/B run 07.11.2026: applying the RQ2 review (gate 23) ran postprocess again on the reviewed instances, which
    no longer contain the import's audit-only candidates, and overwrote rq2_audit_only_instances with []."""
    import slr_apply_review as ar
    input_only = _rq2_instance(transformation_activities=[], sharing_mechanisms=[], usage_contexts=[], decisions_actions=[],
                               outcomes=[], feedback_sources=[], feedback_mechanisms=[], process_relations=[],
                               input_sources=["osint"], instance_description="Feeds are collected.", cell_evidence=[])
    out = rq2.postprocess(_rq2_result_many([_rq2_instance(), input_only]), {})
    assert len(out["process_instances"]) == 1 and len(out["rq2_audit_only_instances"]) == 1, out["rq2_audit_only_instances"]
    item = copy.deepcopy(out)
    pid = item["process_instances"][0]["process_instance_id"]
    review = {"Process_Instances": [{"record_id": "T", "process_instance_id": pid, "reviewer_instance_action": "ACCEPT", "reviewer_reason": ""}]}
    reextract, _log = ar.apply_instance_reviews(item, "T", review, "phase3_rq2_extraction")
    assert not reextract
    applied = rq2.postprocess(item, {})  # what the apply does after the instance decisions
    assert applied["rq2_audit_only_instances"] == out["rq2_audit_only_instances"], applied["rq2_audit_only_instances"]
    again = rq2.postprocess(copy.deepcopy(applied), {})
    assert len(again["rq2_audit_only_instances"]) == 1, "applying twice must not duplicate the audit entry"
    ok("RQ2: audit-only candidates of the import survive the review apply and are not duplicated")


def test_d41_origin_review_modify() -> None:
    """rc9 (D41): the reviewer corrects an instance's origin at gate 23 with MODIFY
    {"instance_origin": ..., "origin_reference": ...}; the apply keeps it, an invalid value becomes unclear."""
    import slr_apply_review as ar
    out = rq2.postprocess(_rq2_result_many([_rq2_instance()]), {})
    assert out["process_instances"][0]["instance_origin"] == "own_contribution"
    for corr, want in (({"instance_origin": "referenced_work", "origin_reference": "Tool Y"}, ("referenced_work", "Tool Y")),
                       ({"instance_origin": "own"}, ("unclear", None))):
        item = copy.deepcopy(out)
        pid = item["process_instances"][0]["process_instance_id"]
        review = {"Process_Instances": [{"record_id": "T", "process_instance_id": pid, "reviewer_instance_action": "MODIFY",
                                         "reviewer_corrected_codes": json.dumps(corr), "reviewer_reason": "origin"}]}
        reextract, _log = ar.apply_instance_reviews(item, "T", review, "phase3_rq2_extraction")
        assert not reextract
        applied = rq2.postprocess(item, {})
        got = applied["process_instances"][0]
        assert (got["instance_origin"], got.get("origin_reference")) == want, (corr, got["instance_origin"], got.get("origin_reference"))
    ok("D41: the origin is corrected in the RQ2 review (MODIFY); an invalid value becomes unclear and stops counting as own")


# --------------------------------------------------------------------------------------------
# anti-priming guard
# --------------------------------------------------------------------------------------------
_GENERIC = set("""a an and of the for in on to with by from at as or its their our is are be via toward towards
cyber threat threats intelligence cti information sharing share platform platforms security data analysis quality
approach approaches model models framework frameworks system systems study survey research directions future current
challenges evaluation exchange technologies technology using based automatic discovery open source sources formats
languages comparative what how it evolving perspective user users method methods collaborative design implementation
trust computation novel modular solution all objects repositories role companies public authorities practices analysts
develop exploratory use germany mixed experience identification modeling heterogeneous information network
cycle""".split())


def _api_prompts() -> dict[str, str]:
    import phase1_screen_tka_v5_8 as p1
    import phase2_fulltext_gate_v2_budgeted as p2
    import phase3_extract_rq1_definitions as rq1
    prompts = {"phase1": p1.SYSTEM_PROMPT, "phase2": p2.SYSTEM_PROMPT, "rq1": rq1.SYSTEM_PROMPT, "rq2": rq2.SYSTEM_PROMPT, "rq3": rq3.SYSTEM_PROMPT}
    for name in dir(p2):
        if name.startswith("SYSTEM_PROMPT") and isinstance(getattr(p2, name), str):
            prompts[f"phase2.{name}"] = getattr(p2, name)
    return prompts


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", text.lower())


def _holdout_problems(prompts: dict[str, str], fx: dict) -> tuple[list[str], int]:
    shingles: set[tuple[str, ...]] = set()
    for title in fx["titles"] + fx.get("quotes", []):
        w = _words(title)
        for i in range(len(w) - 3):
            gram = tuple(w[i:i + 4])
            if not set(gram) <= _GENERIC:
                shingles.add(gram)
    problems = []
    for label, prompt in prompts.items():
        for rid in fx["record_ids"]:
            if re.search(rf"(?<!\d){re.escape(rid[:5])}(?!\d)", prompt):
                problems.append(f"{label}: record id {rid[:5]}")
        for name in fx["names"]:
            if re.search(rf"(?<![A-Za-z0-9]){re.escape(name)}(?![A-Za-z0-9])", prompt):
                problems.append(f"{label}: paper-specific name {name}")
        w = _words(prompt)
        grams = {tuple(w[i:i + 4]) for i in range(len(w) - 3)}
        for gram in sorted(grams & shingles):
            problems.append(f"{label}: title wording {' '.join(gram)!r}")
    return problems, len(shingles)


def test_prompts_carry_no_pilot_material() -> None:
    prompts = _api_prompts()
    counts = []
    for fixture, n_ids in (("pilot24_holdout.json", 24), ("recall10_holdout.json", 10)):
        fx = json.loads((HERE / "selftest_fixtures" / fixture).read_text(encoding="utf-8"))
        assert len(fx["record_ids"]) == n_ids and fx["names"], fixture
        problems, n_shingles = _holdout_problems(prompts, fx)
        assert not problems, (fixture, problems)
        # the guard itself finds planted material (name, record id, title wording, quote wording)
        title_words = " ".join(_words(fx["titles"][0]))
        planted = {"planted": f"Code like {fx['names'][0]} in record {fx['record_ids'][0][:5]}: {title_words}."}
        found, _ = _holdout_problems(planted, fx)
        assert any("name" in p for p in found) and any("record id" in p for p in found) and any("title wording" in p for p in found), found
        if fx.get("quotes"):
            found_q, _ = _holdout_problems({"planted": fx["quotes"][0]}, {**fx, "titles": []})
            assert found_q, "planted quote wording must be found"
        counts.append(f"{fixture.split('_')[0]} {n_shingles}")
    ok(f"anti-priming: {len(prompts)} API prompts carry no record IDs, paper names, title or quote wording of the pilot-24 and recall-10 papers "
       f"(4-grams: {', '.join(counts)}); planted material is found")


def main() -> None:
    for t in (test_schema_requires_cell_evidence, test_rq3_values_without_cell_evidence_removed, test_rq3_downgrade_prunes_stale_cell_evidence,
              test_rq2_values_and_role_mismatch, test_value_citations_soft,
              test_legacy_responses_unchanged, test_rc8_claims_and_scope_rules, test_audit_only_survives_review_apply, test_d41_origin_review_modify,
              test_prompts_carry_no_pilot_material):
        t()
    print(json.dumps({"suite": "phase3_stated_only_selftest", "passed": len(PASSED), "status": "PASS"}))


if __name__ == "__main__":
    main()
