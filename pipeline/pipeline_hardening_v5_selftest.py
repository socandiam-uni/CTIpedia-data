#!/usr/bin/env python3
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from openpyxl import load_workbook

from build_pipeline_review_bundle import MAX_CELL
from phase3_build_cross_rq_bridge import build as build_bridges
from phase3_build_shared_concept_vector import build as build_shared_vector
from phase3_extract_rq2_process_instances import postprocess as postprocess_rq2
from phase3_extract_rq3_field_evolution import postprocess as postprocess_rq3
from pipeline_contracts import derive_phase2_decision, validate_phase2_contract
from slr_review import write_review_artifacts

ROOT = Path(__file__).resolve().parent


def write_jsonl(path: Path, rows: list[dict]) -> None:
    with path.open("w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")


def phase2_row(record_id: str = "R1") -> dict:
    gate = {
        "I0_cyber_context": True, "I1_cti_centrality": True, "I2_scholarliness": True,
        "S0_pass": True, "exclude_code": None,
        "rq1_definition_substance": "eligible", "rq1_gate_level": "strong_A1",
        "rq2_process_substance": "eligible", "rq2_gate_level": "integrated_A2",
        "rq2_creation_signal": True, "rq2_sharing_signal": True,
        "rq2_usage_signal": False, "rq2_feedback_signal": False,
        "rq2_structural_elements_detected": ["activity", "artifact", "mechanism"],
        "rq3_cti_field_link": "cti_method_shift",
        "rq3_field_dimensions_detected": ["methodological_contribution", "technology_shift"],
        "evidence_support": {
            "s0_atom_ids": ["A0001"], "exclusion_atom_ids": [], "rq1_atom_ids": ["A0002"],
            "rq2_creation_atom_ids": ["A0003"], "rq2_sharing_atom_ids": ["A0004"],
            "rq2_usage_atom_ids": [], "rq2_feedback_atom_ids": [], "rq3_atom_ids": ["A0005"],
        },
    }
    gate, routing, decision, _ = derive_phase2_decision(gate)
    row = {"record_id": record_id, "title": "Synthetic CTI paper", "fulltext_gate": gate, "routing": routing, "phase2_decision": decision}
    validate_phase2_contract(row)
    return row


def rq1_result(record_id: str = "R1") -> dict:
    text = "Cyber threat intelligence refers to analyzed knowledge used for security decisions."
    return {
        "record_id": record_id, "title": "Synthetic CTI paper",
        "paper_meta": {"title_extracted": "Synthetic CTI paper", "paper_type": "conceptual", "cti_centrality": "core"},
        "definition_instances": [{
            "id": 1, "definition_instance_id": f"{record_id}:D001", "is_primary": True,
            "definition_text": text, "candidate_statement_type": "cti_definition",
            "definition_type": "author", "definition_gate_pass": True,
            "definition_gate_reason": "explicit_definition", "core_elements_present_count": 2,
            "evidence_atom_ids": ["A0002"], "evidence_quote": text,
            "A1_object": ["knowledge"], "A2_form": [], "A3_subject": [],
            "A4_purpose": ["decision_support"], "A5_consumer": [], "A6_process_link": [],
            "A7_scope": [], "A8_sources": [], "A9_quality": [],
            "A10_actionability": "explicit", "A11_temporality": "unspecified",
            "A12_level": [], "A13_boundary": [], "intelligence_meaning": {},
            "definition_explicitness": "explicit", "definition_provenance": "current_paper_statement",
            "cell_evidence": [
                {"dimension": "A1_object", "value": "knowledge", "support_status": "definition_stated", "evidence_atom_ids": ["A0002"]},
                {"dimension": "A4_purpose", "value": "decision_support", "support_status": "definition_stated", "evidence_atom_ids": ["A0002"]},
                {"dimension": "A10_actionability", "value": "explicit", "support_status": "definition_stated", "evidence_atom_ids": ["A0002"]},
                {"dimension": "A11_temporality", "value": "unspecified", "support_status": "absent", "evidence_atom_ids": []},
            ],
            "confidence": "HIGH", "notes": None, "cited_source": None,
        }],
        "intelligence_lineage_instances": [], "boundary_concept_instances": [], "rq1_notes": None,
    }


def rq2_instance(connected: bool, feedback: bool = False) -> dict:
    relations = [
        {"source": "raw telemetry", "relation": "transforms", "target": "CTI report", "evidence_atom_ids": ["A0003"]},
        {"source": "CTI report", "relation": "shares", "target": "SOC", "evidence_atom_ids": ["A0004"]},
    ]
    if connected:
        relations.append({"source": "SOC", "relation": "uses", "target": "block action", "evidence_atom_ids": ["A0006"]})
    else:
        relations.append({"source": "unrelated consumer", "relation": "uses", "target": "action", "evidence_atom_ids": ["A0006"]})
    if feedback:
        relations.append({"source": "block action", "relation": "feeds_back_to", "target": "raw telemetry", "evidence_atom_ids": ["A0007"]})
    return {
        "id": 1, "process_instance_type": "empirical_process_observation", "process_scope": "socio_technical",
        "instance_description": "A CTI production and use process.",
        "triggers": ["sensor_anomaly"], "input_sources": ["telemetry_logs"],
        "transformation_activities": ["analysis_interpretation"], "artifacts": ["threat_report"],
        "actors": ["analyst", "SOC"], "sharing_mechanisms": ["report_exchange"],
        "governance_conditions": [], "barriers": [], "usage_contexts": ["security_operations"],
        "decisions_actions": ["block"], "outcomes": ["improved_detection"],
        "feedback_sources": ["detection_results"] if feedback else [],
        "feedback_mechanisms": ["process_improvement"] if feedback else [],
        "feedback_target": "raw telemetry" if feedback else None,
        "process_relations": relations,
        "intelligence_transformation_claim": "explicit_transformation_to_intelligence",
        "transformation_modes": ["analysis_interpretation"],
        "cti_link_evidence_atom_ids": ["A0003"], "evidence_atom_ids": ["A0003", "A0004", "A0006"] + (["A0007"] if feedback else []),
        "confidence": "HIGH", "notes": None,
    }


def test_contracts() -> None:
    row = phase2_row()
    assert row["routing"]["analytic_routes"] == ["A1", "A2", "B"]
    ex8 = dict(row["fulltext_gate"])
    ex8["exclude_code"] = "EX8"
    ex8["rq3_gate_level"] = "not_relevant"; ex8["rq3_cti_field_link"] = "none"; ex8["rq3_relevance_type"] = ["none"]
    ex8["workstream_b_reason"] = "low_substance_cti_background"
    ex8["evidence_support"] = dict(ex8["evidence_support"]); ex8["evidence_support"]["rq3_atom_ids"] = []
    gate, routing, _, _ = derive_phase2_decision(ex8)
    assert routing["disposition"] == "BACKGROUND_KEEP" and not routing["analytic_routes"]
    assert not gate["rq1_keep"] and not gate["rq2_keep"]
    # Codebook v3.1 E2: a claimed A2 level that the signals do not carry is lowered, the
    # A2 route stays (integrated_A2 needs creation, sharing and usage; the loop needs feedback).
    for level in ("integrated_A2", "learning_loop_A2"):
        claim = dict(row["fulltext_gate"]); claim["rq2_gate_level"] = level
        gate, routing, _, log = derive_phase2_decision(claim)
        assert gate["rq2_gate_level"] == "deep_A2" and "A2" in routing["analytic_routes"], (level, gate["rq2_gate_level"], log)


def test_rq3_derivation() -> None:
    """Codebook v3.1 E3: the model gives dimensions and the CTI link; level, relevance
    types, workstream-B reason and the B route are derived."""
    base = dict(phase2_row()["fulltext_gate"])
    base.update({"rq1_definition_substance": "not_eligible", "rq1_gate_level": "not_eligible",
                 "rq2_process_substance": "not_eligible", "rq2_gate_level": "not_eligible",
                 "S3_standards_formats": False, "S4_secondary_study": False})
    for key in ("rq3_gate_level", "rq3_relevance_type", "workstream_b_reason"):
        base.pop(key, None)

    def run(dims, link="cti_field_evolution", **flags):
        gate, routing, _, log = derive_phase2_decision({**base, "rq3_field_dimensions_detected": dims, "rq3_cti_field_link": link, **flags})
        return gate, routing, log

    gate, routing, _ = run(["temporal_evolution"])
    assert gate["rq3_gate_level"] == "context_B" and routing["analytic_routes"] == [], gate["rq3_gate_level"]
    assert gate["workstream_b_reason"] == "low_substance_cti_background" and routing["disposition"] == "BACKGROUND_KEEP"
    gate, routing, _ = run(["thematic_field_contribution", "standards_platform_shift"])  # one codebook dimension
    assert gate["rq3_gate_level"] == "context_B" and "B" not in routing["analytic_routes"]
    gate, routing, _ = run(["temporal_evolution", "technology_shift"], link="generic_cyber_only")
    assert gate["rq3_gate_level"] == "not_relevant" and gate["rq3_relevance_type"] == ["none"] and routing["disposition"] == "MANUAL_PENDING"
    gate, routing, _ = run(["temporal_evolution", "technology_shift"], link="cti_ai_ml_llm_shift")
    assert gate["rq3_gate_level"] == "core_B" and routing["analytic_routes"] == ["B"]
    assert gate["rq3_relevance_type"] == ["trend_field_mapping", "ai_ml_llm"] and gate["workstream_b_reason"] == "rq3_mapping"
    gate, routing, _ = run(["temporal_evolution", "methodological_contribution"], S4_secondary_study=True)
    assert gate["rq3_gate_level"] == "high_priority_B" and gate["workstream_b_reason"] == "secondary_study"
    assert "secondary_synthesis" in gate["rq3_relevance_type"] and routing["analytic_routes"] == ["B"]
    gate, routing, _ = run(["temporal_evolution", "technology_shift"], exclude_code="EX8")  # EX8 keeps B
    assert routing["analytic_routes"] == ["B"]
    gate, routing, _ = run(["temporal_evolution", "technology_shift"], I1_cti_centrality=False, S0_pass=False, exclude_code="EX2")
    assert gate["workstream_b_reason"] == "excluded_or_not_applicable" and routing["disposition"] == "EXCLUDED"
    # an answer to an older prompt keeps its values in model_output_raw; the derivation decides
    gate, routing, log = run(["temporal_evolution"], rq3_gate_level="core_B", workstream_b_reason="rq3_mapping", rq3_relevance_type=["trend_field_mapping"])
    assert gate["rq3_gate_level"] == "context_B" and any("rq3_gate_level derived as 'context_B'" in x for x in log), log


def test_rq2_relations() -> None:
    base = {"record_id": "R1", "paper_level_process_summary": {"models_referenced": [], "contribution_type": "applies_existing"}}
    unlinked = postprocess_rq2({**base, "process_instances": [rq2_instance(False)]}, {})
    assert unlinked["process_instances"][0]["pathway_type"] == "co_present_csu_unlinked"
    assert not unlinked["process_instances"][0]["integrated_pathway_verified"]
    linked = postprocess_rq2({**base, "process_instances": [rq2_instance(True, True)]}, {})
    assert linked["process_instances"][0]["pathway_type"] == "learning_loop_verified"
    assert linked["process_instances"][0]["integrated_pathway_verified"]
    assert linked["process_instances"][0]["learning_loop_verified"]


def test_rq3_gating() -> None:
    raw = {
        "record_id": "R1",
        "field_evolution_instances": [{
            "id": 1, "evidence_level": "EXPLICIT_FIELD_CLAIM", "claim": "The field has matured.",
            "temporal_orientation": "current_state", "temporal_basis": "none", "time_period_or_years": None,
            "comparison_baseline": None, "evidence_base_count": None, "research_method": ["experiment"],
            "study_role": "primary_contribution", "contribution_type": ["method"], "thematic_focus": ["ai_ml_llm"],
            "evolution_direction": ["growth"], "field_maturity_signal": ["methodological_maturation"],
            "standards_platforms_communities": [], "ai_ml_llm_present": True, "ai_ml_llm_role": ["automation"],
            "automation_target": ["creation"], "method_family": ["llm"], "data_source_type": ["reports"],
            "evaluation_object": ["model_performance"], "claimed_shift": ["automation_growth"],
            "relation_to_rq1_definition": ["changes_form"], "relation_to_rq2_process": ["changes_creation"],
            "evidence_atom_ids": ["A0005"], "evidence_quote": "CTI research currently applies large language models.",
            "confidence": "HIGH", "notes": None,
        }],
    }
    result = postprocess_rq3(json.loads(json.dumps(raw)), {})
    item = result["field_evolution_instances"][0]
    assert item["evidence_level"] == "PAPER_CONTRIBUTION"
    assert item["field_maturity_signal"] == []
    assert item["confidence"] == "MEDIUM"
    # The lexical CTI check drops an instance whose cited atoms name no CTI term,
    # and records the drop for the review instead of losing it silently.
    generic = json.loads(json.dumps(raw))
    generic["field_evolution_instances"][0]["evidence_quote"] = "Security operations centers increasingly use machine learning."
    dropped = postprocess_rq3(generic, {})
    assert dropped["field_evolution_instances"] == []
    assert [d["reason"] for d in dropped["rq3_field_claim_downgrades"]] == ["no_cti_term_in_cited_atoms"]


def test_review_and_instance_apply(tmp: Path) -> None:
    tmp.mkdir(parents=True, exist_ok=True)
    source = tmp / "rq1.jsonl"; out = tmp / "review_source"
    row = rq1_result()
    row["packet_meta"] = {"evidence_atoms_by_id": {"A0002": {"atom_id": "A0002", "page": 2, "section_hint": "definition_concepts", "atom_type": "definition", "rq_hint": "rq1_definition", "semantic_query_types": ["rq1_explicit_definition"], "source_window_id": "S001", "text": row["definition_instances"][0]["evidence_quote"]}}}
    write_jsonl(source, [row])
    xlsx, _ = write_review_artifacts([row], out, step_id="phase3_rq1_extraction", next_step="phase3_merged_master")
    wb = load_workbook(xlsx)
    ws = wb["review_decisions"]
    h = {ws.cell(1, c).value: c for c in range(1, ws.max_column + 1)}
    assert ws.cell(2, h["rq1_status"]).value == "OK"
    assert ws.cell(2, h["definition_count"]).value == 1
    assert "Evidence_Atoms" in wb.sheetnames
    es = wb["Evidence_Atoms"]
    eh = {es.cell(1, c).value: c for c in range(1, es.max_column + 1)}
    assert es.cell(2, eh["atom_id"]).value == "A0002"
    assert es.cell(2, eh["atom_map_status"]).value == "FOUND"
    ws.cell(2, h["reviewer_action"], "MODIFY")
    ws.cell(2, h["reviewer_reason"], "Correct purpose code after evidence review")
    ds = wb["Definition_Instances"]
    dh = {ds.cell(1, c).value: c for c in range(1, ds.max_column + 1)}
    ds.cell(2, dh["reviewer_instance_action"], "MODIFY")
    ds.cell(2, dh["reviewer_corrected_codes"], json.dumps({
        "A4_purpose": ["situational_awareness"],
        "cell_evidence_add": [{"dimension": "A4_purpose", "value": "situational_awareness", "support_status": "definition_stated", "evidence_atom_ids": ["A0002"]}],
    }))
    ds.cell(2, dh["reviewer_reason"], "Quote supports awareness rather than a specific decision")
    wb.save(xlsx)
    applied = tmp / "applied"
    subprocess.run([
        sys.executable, str(ROOT / "slr_apply_review.py"), "--input-jsonl", str(source),
        "--review-file", str(xlsx), "--step-id", "phase3_rq1_extraction",
        "--require-all-reviewed", "--output-dir", str(applied),
    ], check=True, cwd=ROOT, capture_output=True, text=True)
    result = json.loads((applied / "rq1_CONTINUE.jsonl").read_text(encoding="utf-8").strip())
    assert result["definition_instances"][0]["A4_purpose"] == ["situational_awareness"]
    assert result["review_current"]["instance_changes"]
    # definition family must stay keyed on the record, not on an empty base
    assert result["definition_instances"][0]["family_match_method"] == "current_paper_doi_or_record_id"
    assert result["definition_instances"][0]["definition_family_id"] != "DF_e3b0c44298fc1c14"

    # a code change without cell-level evidence must fail loudly instead of silently dropping the instance
    wb = load_workbook(xlsx)
    ds = wb["Definition_Instances"]
    ds.cell(2, dh["reviewer_corrected_codes"], json.dumps({"A4_purpose": ["risk_management"]}))
    wb.save(xlsx)
    failed = subprocess.run([
        sys.executable, str(ROOT / "slr_apply_review.py"), "--input-jsonl", str(source),
        "--review-file", str(xlsx), "--step-id", "phase3_rq1_extraction",
        "--require-all-reviewed", "--output-dir", str(tmp / "applied_fail"),
    ], cwd=ROOT, capture_output=True, text=True)
    assert failed.returncode != 0 and "cell_evidence_add" in (failed.stderr + failed.stdout)


def test_rq1_definition_families() -> None:
    """A bare reference number is a source only inside its paper; one DOI is one family (Codebook v4 M5)."""
    import phase3_extract_rq1_definitions as rq1

    cited = {"definition_provenance": "cited_source", "origin_bib_key": None, "origin_doi": None, "origin_author_year": None}
    for marker, key in (("[1]", "1"), ("[1, 2]", "1,2"), ("(3\u20135)", "3-5"), ("Ref. [4]", "4"), ("[2, p. 5]", "2"), ("[1], [2]", "1,2")):
        assert rq1._bare_reference_marker(marker) == key, (marker, rq1._bare_reference_marker(marker))
    for not_marker in ("[2013]", "McMillan [1]", "Smith et al. (2019)", ""):
        assert rq1._bare_reference_marker(not_marker) is None, not_marker
    p1 = rq1._definition_family({**cited, "cited_source": "[1]"}, {"record_id": "R1"})
    p2 = rq1._definition_family({**cited, "cited_source": "[1]"}, {"record_id": "R2"})
    assert p1[1] == p2[1] == "record_local_citation_marker" and p1[0] != p2[0]  # every paper has its own "[1]"
    assert rq1._definition_family({**cited, "cited_source": "[12]"}, {"record_id": "R1"})[0] != rq1._definition_family({**cited, "cited_source": "[1, 2]"}, {"record_id": "R1"})[0]
    same = rq1._definition_family({**cited, "cited_source": "(1)"}, {"record_id": "R1"})
    assert same == p1  # "[1]" and "(1)" are the same reference of R1
    named = rq1._definition_family({**cited, "cited_source": "McMillan (2013)"}, {"record_id": "R1"})
    assert named[1] == "normalized_cited_source_candidate" and named == rq1._definition_family({**cited, "cited_source": "McMillan (2013)"}, {"record_id": "R2"})
    dois = {rq1._definition_family({**cited, "origin_doi": v}, {"record_id": "R1"})[0]
            for v in ("10.1145/2994539.2994542", "https://doi.org/10.1145/2994539.2994542", "doi:10.1145/2994539.2994542", "10.1145/2994539.2994542.")}
    assert len(dois) == 1


def test_instance_review_order() -> None:
    """Excluding a process instance together with its relation row applies in every process (fixed sheet order)."""
    import slr_apply_review as ar

    assert isinstance(ar.INSTANCE_SHEETS, tuple) and ar.INSTANCE_SHEETS.index("Process_Relations") < ar.INSTANCE_SHEETS.index("Process_Instances")
    item = {"record_id": "R1", "process_instances": [
        {"process_instance_id": "R1:P001", "process_relations": [{"source": "analysts", "relation": "shares", "target": "indicators"}]},
        {"process_instance_id": "R1:P002", "process_relations": []},
    ]}
    rel = {"record_id": "R1", "process_instance_id": "R1:P001", "source": "analysts", "relation": "shares", "target": "indicators",
           "reviewer_instance_action": "EXCLUDE", "reviewer_reason": "relation not supported"}
    inst = {"record_id": "R1", "process_instance_id": "R1:P001", "reviewer_instance_action": "EXCLUDE", "reviewer_reason": "not a CTI process"}
    reviews = {name: rows for name, rows in (("Process_Relations", [rel]), ("Process_Instances", [inst])) if name in ar.INSTANCE_SHEETS}
    ordered = {name: reviews[name] for name in ar.INSTANCE_SHEETS if name in reviews}
    reextract, log = ar.apply_instance_reviews(item, "R1", ordered, "phase3_rq2_extraction")  # raised "relation not found" before
    assert not reextract and [e["sheet"] for e in log] == ["Process_Relations", "Process_Instances"], log


def test_bridge_and_shared_vector() -> None:
    row = phase2_row()
    definition = rq1_result()["definition_instances"][0]
    definition["A6_process_link"] = ["creation"]
    process = postprocess_rq2({"record_id": "R1", "paper_level_process_summary": {"models_referenced": [], "contribution_type": "applies_existing"}, "process_instances": [rq2_instance(True)]}, {})["process_instances"][0]
    evolution = {
        "field_evolution_instance_id": "R1:E001", "evidence_level": "PAPER_CONTRIBUTION",
        "temporal_orientation": "current_state", "temporal_basis": "none",
        "thematic_focus": ["ai_ml_llm"], "research_method": ["experiment"],
        "contribution_type": ["method"], "standards_platforms_communities": [],
        "ai_ml_llm_role": ["automation"], "automation_target": ["creation"],
        "method_family": ["llm"], "evaluation_object": ["model_performance"],
        "claimed_shift": [], "relation_to_rq1_definition": ["changes_form"],
        "relation_to_rq2_process": ["changes_creation"], "field_maturity_signal": [],
        "evidence_atom_ids": ["A0005"],
    }
    merged = {**row, "rq1_definition_instances": [definition], "rq1_intelligence_lineage_instances": [],
              "rq1_boundary_concept_instances": [], "rq2_process_instances": [process],
              "rq3_field_evolution_instances": [evolution], "phase3_requires_adjudication": False}
    bridges = build_bridges(merged)
    # No cartesian all-pairs: one RQ1/RQ2 construct bridge plus two RQ3 construct bridges.
    assert len(bridges) <= 4
    assert all(not (b["bridge_type"] in {"rq1_rq3", "rq2_rq3"} and not any("CONSTRUCT" in x for x in b["target_instance_ids"])) for b in bridges)
    merged["cross_rq_bridge_instances"] = bridges
    vector = build_shared_vector(merged)
    assert vector["vector_status"] == "POPULATED"
    assert set(vector["source_rqs"]) == {"RQ1", "RQ2", "RQ3"}



def test_review_numeric_lists(tmp: Path) -> None:
    """Instance sheets hold lists of numbers (evidence_pages) after materialization."""
    tmp.mkdir(parents=True, exist_ok=True)
    row = rq1_result()
    row["definition_instances"][0]["evidence_pages"] = [2, 3]
    xlsx, _ = write_review_artifacts([row], tmp, step_id="phase3_rq1_extraction", next_step="phase3_merged_master")
    ws = load_workbook(xlsx)["Definition_Instances"]
    h = {ws.cell(1, c).value: c for c in range(1, ws.max_column + 1)}
    assert ws.cell(2, h["evidence_pages"]).value == "2; 3"


def test_phase3_packet_review(tmp: Path) -> None:
    """The packet review before the Phase-3 submit has no extraction status fields."""
    tmp.mkdir(parents=True, exist_ok=True)
    row = {"record_id": "R1", "title": "Synthetic CTI paper", "packet_status": "prepared_atom_bound",
           "packet_meta": {"atoms_in_packet": 1, "evidence_atoms_by_id": {}}}
    from pipeline_regression_audit import audit_review_workbook
    for track in ["rq1", "rq2", "rq3"]:
        xlsx, _ = write_review_artifacts([row], tmp / track, step_id=f"phase3_{track}_packet", next_step=f"phase3_{track}_extraction")
        assert Path(xlsx).exists(), track
        failures: list = []
        audit_review_workbook(Path(xlsx), failures)
        assert not failures, failures  # the regression audit expects status fields only in extraction reviews


def test_fill_pending_instances(tmp: Path) -> None:
    tmp.mkdir(parents=True, exist_ok=True)
    row = rq1_result()
    row["packet_meta"] = {"evidence_atoms_by_id": {"A0002": {"atom_id": "A0002", "page": 2, "section_hint": "definition_concepts", "atom_type": "definition", "rq_hint": "rq1_definition", "semantic_query_types": ["rq1_explicit_definition"], "source_window_id": "S001", "text": row["definition_instances"][0]["evidence_quote"]}}}
    xlsx, _ = write_review_artifacts([row], tmp / "review", step_id="phase3_rq1_extraction", next_step="phase3_merged_master")
    subprocess.run([sys.executable, str(ROOT / "fill_pending_review_with_auto.py"), "--review-file", str(xlsx), "--reviewer-name", "Selftest"], check=True, cwd=ROOT, capture_output=True, text=True)
    wb = load_workbook(xlsx, data_only=True)
    ws = wb["review_decisions"]; h = {ws.cell(1, c).value: c for c in range(1, ws.max_column + 1)}
    ds = wb["Definition_Instances"]; dh = {ds.cell(1, c).value: c for c in range(1, ds.max_column + 1)}
    assert ws.cell(2, h["reviewer_action"]).value == "ACCEPT"
    assert ds.cell(2, dh["reviewer_instance_action"]).value == "ACCEPT"

def _set_cells(path: Path, record_id: str, values: dict) -> None:
    wb = load_workbook(path)
    ws = wb["review_decisions"]; h = {ws.cell(1, c).value: c for c in range(1, ws.max_column + 1)}
    row = next(r for r in range(2, ws.max_row + 1) if ws.cell(r, h["record_id"]).value == record_id)
    for key, value in values.items():
        ws.cell(row, h[key], value)
    wb.save(path)


def _apply(source: Path, xlsx: Path, step: str, out: Path) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(ROOT / "slr_apply_review.py"), "--input-jsonl", str(source), "--review-file", str(xlsx),
                           "--step-id", step, "--require-all-reviewed", "--output-dir", str(out)], cwd=ROOT, capture_output=True, text=True)


def test_manual_pending_and_auto_provenance(tmp: Path) -> None:
    """A contradictory Phase-2 answer goes to MANUAL_PENDING; [A] never fills it and marks
    the rows it fills as AUTO_ACCEPTED; a person must MODIFY or EXCLUDE it."""
    from slr_models import Phase2MasterRecord
    tmp.mkdir(parents=True, exist_ok=True)
    complete = {"S1_superseded": False, "S2_hidden_cti": False, "S3_standards_formats": False, "S4_secondary_study": False,
                "confidence": "HIGH", "evidence_pages": [], "evidence_window_ids": [], "evidence_atom_ids": [], "evidence_quotes": [], "notes": None}

    def full_row(record_id: str, conflict_text: str | None = None) -> dict:
        row = phase2_row(record_id)
        gate = {**row["fulltext_gate"], **complete}
        if conflict_text:
            gate["judgment_conflict"] = conflict_text
        gate, routing, decision, log = derive_phase2_decision(gate)
        row.update({"fulltext_gate": gate, "routing": routing, "phase2_decision": decision, "normalization_log": log})
        Phase2MasterRecord.model_validate(row)
        return row

    conflict = full_row("R1", "EX3 sent with I1_cti_centrality=true")
    assert conflict["routing"]["disposition"] == "MANUAL_PENDING" and conflict["routing"]["analytic_routes"] == [], conflict["routing"]
    assert conflict["fulltext_gate"]["S0_pass"] is True and any("judgment conflict" in x for x in conflict["normalization_log"])
    rows = [conflict, full_row("R2")]
    source = tmp / "phase2_fulltext_master.jsonl"; write_jsonl(source, rows)
    subprocess.run([sys.executable, str(ROOT / "create_generic_review_bundle.py"), "--input-jsonl", str(source), "--output-dir", str(tmp),
                    "--step-id", "phase2_gate_master", "--filename-prefix", "phase2_gate_master", "--next-step", "phase3_rq_extraction",
                    "--default-auto", "YES", "--context-field", "routing.disposition", "--context-field", "fulltext_gate.judgment_conflict"],
                   check=True, cwd=ROOT, capture_output=True, text=True)
    xlsx = tmp / "review" / "phase2_gate_master_review.xlsx"
    fill = subprocess.run([sys.executable, str(ROOT / "fill_pending_review_with_auto.py"), "--review-file", str(xlsx), "--reviewer-name", "Selftest"],
                          check=True, cwd=ROOT, capture_output=True, text=True)
    assert "rows_left_for_human_decision=1" in fill.stdout, fill.stdout
    wb = load_workbook(xlsx, data_only=True); ws = wb["review_decisions"]; h = {ws.cell(1, c).value: c for c in range(1, ws.max_column + 1)}
    by_id = {ws.cell(r, h["record_id"]).value: r for r in range(2, ws.max_row + 1)}
    assert ws.cell(by_id["R1"], h["human_decision_required"]).value == "TRUE"
    assert ws.cell(by_id["R2"], h["human_decision_required"]).value == "FALSE"
    assert str(ws.cell(by_id["R1"], h["auto_reason"]).value).startswith("HUMAN DECISION REQUIRED")
    assert ws.cell(by_id["R1"], h["reviewer_action"]).value == "PENDING"
    assert ws.cell(by_id["R2"], h["reviewer_name"]).value == "AUTO_ACCEPTED"
    assert "[A] by Selftest" in ws.cell(by_id["R2"], h["reviewer_reason"]).value
    out = tmp / "applied"
    assert _apply(source, xlsx, "phase2_gate_master", out).returncode == 2  # R1 still open
    _set_cells(xlsx, "R1", {"reviewer_action": "ACCEPT", "reviewer_name": "Human", "reviewer_reason": "looks fine"})
    rejected = _apply(source, xlsx, "phase2_gate_master", out)
    assert rejected.returncode == 1 and "ACCEPT keeps MANUAL_PENDING" in rejected.stderr, rejected.stderr[-400:]
    _set_cells(xlsx, "R1", {"reviewer_action": "MODIFY", "review_disposition": "ANALYTIC_KEEP", "review_analytic_routes": "A1;B",
                            "reviewer_reason": "I1 holds: CTI is the main object; EX3 does not apply"})
    done = _apply(source, xlsx, "phase2_gate_master", out)
    assert done.returncode == 0, done.stderr[-400:]
    applied = {r["record_id"]: r for r in map(json.loads, (out / "phase2_fulltext_master_CONTINUE.jsonl").read_text(encoding="utf-8").splitlines())}
    assert applied["R1"]["routing"]["analytic_routes"] == ["A1", "B"] and applied["R1"]["review_current"]["source"] == "reviewer"
    assert applied["R2"]["review_current"]["source"] == "auto_accepted"
    for row in applied.values():
        Phase2MasterRecord.model_validate(row)

    # rc4: an RQ1 zero result is kept (ACCEPT) and adjudicated at the merged master; the
    # recommendation taken over with [A] has a reason and applies (before rc4: EXCLUDE, which
    # stopped the run at RequireNoStoppedRecords).
    empty = {"record_id": "R9", "title": "No RQ1 result", "paper_meta": {"paper_type": "empirical", "cti_centrality": "core"}, "definition_instances": []}
    zero_src = tmp / "zero.jsonl"; write_jsonl(zero_src, [empty])
    zx, _ = write_review_artifacts([empty], tmp / "zero", step_id="phase3_rq1_extraction", next_step="phase3_merged_master")
    subprocess.run([sys.executable, str(ROOT / "fill_pending_review_with_auto.py"), "--review-file", str(zx), "--reviewer-name", "Selftest"],
                   check=True, cwd=ROOT, capture_output=True, text=True)
    zero = _apply(zero_src, Path(zx), "phase3_rq1_extraction", tmp / "zero_applied")
    assert zero.returncode == 0, zero.stderr[-400:]
    kept = json.loads((tmp / "zero_applied" / "zero_CONTINUE.jsonl").read_text(encoding="utf-8").splitlines()[0])
    assert kept["review_current"]["source"] == "auto_accepted" and kept["review_current"]["action"] == "ACCEPT"

    # A review route the gate does not support (B with one RQ3 dimension) fails at the
    # review apply with a clear message, not later at the final validation.
    context = full_row("R3")
    gate3 = {**context["fulltext_gate"], "rq3_field_dimensions_detected": ["temporal_evolution"]}
    gate3, routing3, decision3, _ = derive_phase2_decision(gate3)
    assert gate3["rq3_gate_level"] == "context_B" and "B" not in routing3["analytic_routes"]
    context.update({"fulltext_gate": gate3, "routing": routing3, "phase2_decision": decision3})
    src3 = tmp / "context.jsonl"; write_jsonl(src3, [context])
    subprocess.run([sys.executable, str(ROOT / "create_generic_review_bundle.py"), "--input-jsonl", str(src3), "--output-dir", str(tmp / "ctx"),
                    "--step-id", "phase2_gate_master", "--filename-prefix", "phase2_gate_master", "--next-step", "phase3_rq_extraction", "--default-auto", "YES"],
                   check=True, cwd=ROOT, capture_output=True, text=True)
    x3 = tmp / "ctx" / "review" / "phase2_gate_master_review.xlsx"
    _set_cells(x3, "R3", {"reviewer_action": "MODIFY", "reviewer_name": "Human", "reviewer_reason": "field mapping paper",
                          "review_disposition": "ANALYTIC_KEEP", "review_analytic_routes": "A1;A2;B"})
    bad = _apply(src3, x3, "phase2_gate_master", tmp / "ctx_applied")
    assert bad.returncode == 1 and "contradict the Phase-2 gate" in bad.stderr, bad.stderr[-400:]

    # L2 replay (--all): even MANUAL_PENDING rows are filled, marked automatic.
    xlsx2 = tmp / "replay.xlsx"; xlsx2.write_bytes(xlsx.read_bytes())
    _set_cells(xlsx2, "R1", {"reviewer_action": "PENDING", "reviewer_name": "", "reviewer_reason": "", "review_disposition": "", "review_analytic_routes": ""})
    subprocess.run([sys.executable, str(ROOT / "fill_pending_review_with_auto.py"), "--review-file", str(xlsx2), "--reviewer-name", "L2", "--all"],
                   check=True, cwd=ROOT, capture_output=True, text=True)
    assert _apply(source, xlsx2, "phase2_gate_master", tmp / "replay_applied").returncode == 0


def test_lossless_bundle(tmp: Path) -> None:
    tmp.mkdir(parents=True, exist_ok=True)
    run = tmp / "run"; state = run / "_orchestrator"; (state / "steps").mkdir(parents=True)
    source = run / "source.jsonl"; run.mkdir(exist_ok=True)
    long_text = "X" * 70_123
    write_jsonl(source, [{"record_id": "R1", "title": "Long audit", "packet": long_text, "instances": [{"id": 1, "quote": "Y" * 40_111}]}])
    (state / "steps" / "01.json").write_text(json.dumps({"step_id": "01", "status": "completed"}), encoding="utf-8")
    manifest = tmp / "manifest.json"
    manifest.write_text(json.dumps({"sources": [{"name": "LongSource", "sheet_name": "LongSource", "path": str(source), "kind": "jsonl", "include_in_record_json": True}]}), encoding="utf-8")
    out_json, out_xlsx = tmp / "bundle.json", tmp / "bundle.xlsx"
    subprocess.run([
        sys.executable, str(ROOT / "build_pipeline_review_bundle.py"), "--run-dir", str(run),
        "--state-dir", str(state), "--sources-manifest", str(manifest),
        "--output-json", str(out_json), "--output-xlsx", str(out_xlsx),
    ], check=True, cwd=ROOT, capture_output=True, text=True)
    wb = load_workbook(out_xlsx, read_only=True, data_only=True)
    assert any("Long" in name for name in wb.sheetnames)
    reconstructed = []
    for name in wb.sheetnames:
        if "Long" not in name or name == "LongSource":
            continue
        ws = wb[name]
        header_row = None
        headers = []
        for candidate in range(1, min(5, ws.max_row) + 1):
            candidate_headers = [str(ws.cell(candidate, c).value or "") for c in range(1, ws.max_column + 1)]
            if "path" in candidate_headers and "value" in candidate_headers and "chunk_index" in candidate_headers:
                header_row = candidate
                headers = candidate_headers
                break
        if header_row is None:
            continue
        pc, vc, ic = headers.index("path") + 1, headers.index("value") + 1, headers.index("chunk_index") + 1
        rows = []
        for r in range(header_row + 1, ws.max_row + 1):
            if ws.cell(r, pc).value == "packet":
                rows.append((int(ws.cell(r, ic).value), str(ws.cell(r, vc).value or "")))
        reconstructed.extend(x for _, x in sorted(rows))
    wb.close()
    assert "".join(reconstructed) == long_text
    assert "lossless" in json.loads(out_json.read_text(encoding="utf-8"))["bundle_version"]
    # S500 step 35 (18.11.2026): a long form above the XLSX limit stays in the JSON only; the XLSX gets a note sheet
    env = dict(os.environ, CTIPEDIA_BUNDLE_LONG_SHEET_MAX_ROWS="2")
    out_json2, out_xlsx2 = tmp / "bundle_limited.json", tmp / "bundle_limited.xlsx"
    done = subprocess.run([
        sys.executable, str(ROOT / "build_pipeline_review_bundle.py"), "--run-dir", str(run),
        "--state-dir", str(state), "--sources-manifest", str(manifest),
        "--output-json", str(out_json2), "--output-xlsx", str(out_xlsx2),
    ], check=True, cwd=ROOT, capture_output=True, text=True, env=env)
    assert ["LongSource_Long", 6] in json.loads(done.stdout)["xlsx_long_sheets_json_only"], done.stdout
    wb = load_workbook(out_xlsx2, read_only=True, data_only=True)
    assert "XLSX_Omitted_Long" in wb.sheetnames
    note = [r for r in wb["LongSource_Long"].iter_rows(values_only=True)]
    wb.close()
    assert any("JSON bundle only" in str(c) for row in note for c in row), note
    rec = json.loads(out_json2.read_text(encoding="utf-8"))["records"][0]["LongSource"]
    assert rec["packet"] == long_text and rec["instances"][0]["quote"] == "Y" * 40_111
    # S500 step 35 (18.11.2026): review workbooks are read in one pass. The old reader used ws.cell(r, c) on a
    # read-only sheet (N^2): 500 rows x 20 columns took 353 s, the S500 workbooks hours.
    import time
    from openpyxl import Workbook
    from build_pipeline_review_bundle import read_review_xlsx
    big = Workbook(); ws = big.active; ws.title = "review_decisions"
    ws.append([f"c{i}" for i in range(20)])
    for r in range(3000):
        ws.append([f"r{r}_{i}" for i in range(20)])
    big.save(tmp / "big_review.xlsx")
    started = time.monotonic()
    rows = read_review_xlsx(tmp / "big_review.xlsx")
    assert len(rows) == 3000 and rows[-1]["c19"] == "r2999_19" and time.monotonic() - started < 30, time.monotonic() - started



def _set_review_fields(path: Path, *, s0: str = "INCLUDE", routes: str = "A1;A2;B") -> None:
    wb = load_workbook(path)
    ws = wb["Study_Routing"]
    h = {ws.cell(1, c).value: c for c in range(1, ws.max_column + 1)}
    for r in range(2, ws.max_row + 1):
        if ws.cell(r, h["record_id"]).value:
            ws.cell(r, h["reviewer_s0"], s0)
            ws.cell(r, h["reviewer_disposition"], "ANALYTIC_KEEP" if s0 == "INCLUDE" else "EXCLUDED")
            ws.cell(r, h["reviewer_routes"], routes if s0 == "INCLUDE" else "")
            ws.cell(r, h["reviewer_confidence"], "HIGH")
            ws.cell(r, h["reviewer_reason"], "Independent validation coding")
    for sheet in ["RQ1_Candidates", "RQ2_Candidates", "RQ3_Candidates", "Bridge_Candidates"]:
        if sheet not in wb.sheetnames:
            continue
        sh = wb[sheet]; hh = {sh.cell(1, c).value: c for c in range(1, sh.max_column + 1)}
        for r in range(2, sh.max_row + 1):
            if not sh.cell(r, hh.get("candidate_id", 1)).value:
                continue
            sh.cell(r, hh["reviewer_include"], "INCLUDE")
            sh.cell(r, hh["reviewer_evidence_supported"], "YES")
            sh.cell(r, hh["reviewer_confidence"], "HIGH")
            sh.cell(r, hh["reviewer_reason"], "Evidence supports candidate")
            if "reviewer_definition_type" in hh: sh.cell(r, hh["reviewer_definition_type"], "author")
            if "reviewer_process_domain" in hh: sh.cell(r, hh["reviewer_process_domain"], "mixed")
            if "reviewer_evidence_level" in hh: sh.cell(r, hh["reviewer_evidence_level"], "PAPER_CONTRIBUTION")
            if "reviewer_relation_valid" in hh: sh.cell(r, hh["reviewer_relation_valid"], "YES")
    wb.save(path)


def test_fulltext_rescue_review(tmp: Path) -> None:
    tmp.mkdir(parents=True, exist_ok=True)
    source = tmp / "chunks.jsonl"
    row = {
        "record_id": "RFT1", "title": "Long CTI container", "pdf_path": None, "chunks": [],
        "stats": {"coverage_status": "REVIEW_REQUIRED"}, "extraction_error": "container requires adjudication",
    }
    write_jsonl(source, [row])
    xlsx, _ = write_review_artifacts([row], tmp / "review", step_id="phase2_fulltext_chunks", next_step="phase2_semantic_candidates")
    wb = load_workbook(xlsx); ws = wb["review_decisions"]
    h = {ws.cell(1, c).value: c for c in range(1, ws.max_column + 1)}
    assert ws.cell(2, h["auto_recommendation"]).value == "REEXTRACT"
    ws.cell(2, h["reviewer_action"], "REEXTRACT")
    ws.cell(2, h["reviewer_reason"], "Container retained only as non-analytic background")
    ws.cell(2, h["review_repair_action"], "BACKGROUND_ONLY")
    wb.save(xlsx)
    applied = tmp / "applied"
    subprocess.run([sys.executable, str(ROOT / "slr_apply_review.py"), "--input-jsonl", str(source), "--review-file", str(xlsx), "--step-id", "phase2_fulltext_chunks", "--require-all-reviewed", "--output-dir", str(applied)], check=True, cwd=ROOT, capture_output=True, text=True)
    reviewed = json.loads((applied / "chunks_REVIEWED.jsonl").read_text(encoding="utf-8").strip())
    assert reviewed["rescue_decision"]["action"] == "BACKGROUND_ONLY"
    rescued = tmp / "rescued"
    subprocess.run([sys.executable, str(ROOT / "phase2_apply_fulltext_rescue.py"), "--reviewed-fulltext-jsonl", str(applied / "chunks_REVIEWED.jsonl"), "--output-dir", str(rescued)], check=True, cwd=ROOT, capture_output=True, text=True)
    ledger = json.loads((rescued / "phase2_fulltext_rescue_ledger.jsonl").read_text(encoding="utf-8").strip())
    assert ledger["status"] == "BACKGROUND_ONLY"


def test_validation_framework(tmp: Path) -> None:
    tmp.mkdir(parents=True, exist_ok=True)
    p2 = phase2_row()
    r1 = rq1_result()["definition_instances"]
    rq2 = postprocess_rq2({"record_id": "R1", "paper_level_process_summary": {"models_referenced": [], "contribution_type": "applies_existing"}, "process_instances": [rq2_instance(True)]}, {})["process_instances"]
    rq3 = postprocess_rq3({"record_id": "R1", "field_evolution_instances": [{
        "id": 1, "evidence_level": "PAPER_CONTRIBUTION", "claim": "This paper applies an LLM to CTI creation.",
        "temporal_orientation": "current_state", "temporal_basis": "none", "time_period_or_years": None,
        "comparison_baseline": None, "evidence_base_count": 1, "research_method": ["experiment"],
        "study_role": "primary_contribution", "contribution_type": ["method"], "thematic_focus": ["ai_ml_llm"],
        "evolution_direction": [], "field_maturity_signal": [], "standards_platforms_communities": [],
        "ai_ml_llm_present": True, "ai_ml_llm_role": ["automation"], "automation_target": ["creation"],
        "method_family": ["llm"], "data_source_type": ["reports"], "evaluation_object": ["model_performance"],
        "claimed_shift": [], "relation_to_rq1_definition": ["changes_form"], "relation_to_rq2_process": ["changes_creation"],
        "evidence_atom_ids": ["A0005"], "evidence_quote": "We apply a large language model to CTI reports.",
        "confidence": "MEDIUM", "notes": None,
    }]}, {})["field_evolution_instances"]
    merged = {**p2, "rq1_definition_instances": r1, "rq1_intelligence_lineage_instances": [], "rq1_boundary_concept_instances": [], "rq2_process_instances": rq2, "rq3_field_evolution_instances": rq3, "cross_rq_bridge_instances": []}
    # L1 validation v2: formal-year, Phase-1 and Phase-2 inputs plus Phase-3 instances.
    formal_rows = [
        {"record_id": "R1", "title": "Synthetic CTI paper", "year": 2024, "formal_metadata": {"year_raw": 2024, "year_verified": 2024, "formal_eligibility_status": "PASS"}},
        {"record_id": "R9", "title": "Late CTI paper", "year": 2026, "formal_metadata": {"year_raw": 2026, "year_verified": 2026, "formal_eligibility_status": "EX6_YEAR"}},
    ]
    phase1_rows = [{"record_id": "R1", "title": "Synthetic CTI paper", "abstract": "CTI abstract", "screening": {"decision": "include_candidate", "exclude_code": None}}]
    f_path, p1_path = tmp / "formal.jsonl", tmp / "p1.jsonl"
    p2_path, p3_path, atoms_path = tmp / "p2.jsonl", tmp / "p3.jsonl", tmp / "atoms.jsonl"
    write_jsonl(f_path, formal_rows); write_jsonl(p1_path, phase1_rows)
    write_jsonl(p2_path, [p2]); write_jsonl(p3_path, [merged])
    write_jsonl(atoms_path, [{"record_id": "R1", "atoms": [{"atom_id": f"A{i:04d}", "page": i, "section_hint": "results", "rq_hint": "general", "text": f"Synthetic CTI evidence atom {i} with sufficient supporting content for validation."} for i in range(1, 8)]}])
    out = tmp / "sample"
    subprocess.run([sys.executable, str(ROOT / "build_validation_sample.py"), "--formal-master", str(f_path), "--phase1-master", str(p1_path),
                    "--phase2-final", str(p2_path), "--phase3-master", str(p3_path), "--evidence-atoms", str(atoms_path),
                    "--study-sample-size", "2", "--instances-per-track", "10", "--output-dir", str(out)], check=True, cwd=ROOT, capture_output=True, text=True)
    for slot in ("A", "B"):
        wb = load_workbook(out / f"validation_reviewer_{slot}.xlsx")
        fills = {
            "Formal_Year": {"reviewer_year_eligible": lambda rid: "YES" if rid == "R1" else "NO"},
            "Phase1_TKA": {"reviewer_phase1_decision": lambda rid: "INCLUDE_CANDIDATE"},
            "Phase2_Fulltext": {"reviewer_phase2_disposition": lambda rid: "ANALYTIC_KEEP", "reviewer_routes": lambda rid: "A1;A2;B"},
            "RQ1_Candidates": {"reviewer_include": lambda rid: "INCLUDE", "reviewer_evidence_supported": lambda rid: "YES"},
            "RQ2_Candidates": {"reviewer_include": lambda rid: "INCLUDE", "reviewer_evidence_supported": lambda rid: "PARTIAL"},
            "RQ3_Candidates": {"reviewer_include": lambda rid: "INCLUDE", "reviewer_evidence_supported": lambda rid: "YES"},
        }
        for sheet, cols in fills.items():
            ws = wb[sheet]; h = {ws.cell(1, c).value: c for c in range(1, ws.max_column + 1)}
            for r in range(2, ws.max_row + 1):
                rid = ws.cell(r, h["record_id"]).value
                if not rid:
                    continue
                for col, fn in cols.items():
                    ws.cell(r, h[col], fn(rid))
        wb.save(out / f"validation_reviewer_{slot}.xlsx")
    evaluation = tmp / "evaluation"
    subprocess.run([sys.executable, str(ROOT / "evaluate_validation_agreement.py"), "--reviewer-a", str(out / "validation_reviewer_A.xlsx"),
                    "--reviewer-b", str(out / "validation_reviewer_B.xlsx"), "--auto-reference", str(out / "validation_auto_reference.jsonl"),
                    "--gold-workbook", str(out / "validation_reviewer_A.xlsx"), "--sample-manifest", str(out / "validation_study_sample_manifest.jsonl"),
                    "--output-dir", str(evaluation)], check=True, cwd=ROOT, capture_output=True, text=True)
    summary = json.loads((evaluation / "validation_agreement_summary.json").read_text(encoding="utf-8"))
    hh = summary["human_human"]
    assert hh["formal_year_eligible"]["percent_agreement"] == 1.0
    assert hh["phase1_decision"]["percent_agreement"] == 1.0
    mvg = summary["machine_vs_adjudicated_human"]
    assert mvg["formal_year_eligibility"]["unweighted"]["recall"] == 1.0
    assert mvg["formal_year_eligibility"]["unweighted"]["specificity"] == 1.0
    assert mvg["phase2_analytic_keep"]["unweighted"]["precision"] == 1.0
    assert mvg["rq1_instances"]["faithfulness"]["fully_supported_rate"] == 1.0


def _complete_phase2_row(record_id: str, **gate_values) -> dict:
    """phase2_row with every Phase2FulltextGate field, as the review apply validates it."""
    row = phase2_row(record_id)
    gate = {**row["fulltext_gate"], "S1_superseded": False, "S2_hidden_cti": False, "S3_standards_formats": False, "S4_secondary_study": False,
            "confidence": "HIGH", "evidence_pages": [], "evidence_window_ids": [], "evidence_atom_ids": [], "evidence_quotes": [], "notes": None,
            **gate_values}
    gate, routing, decision, _ = derive_phase2_decision(gate)
    row.update({"fulltext_gate": gate, "routing": routing, "phase2_decision": decision})
    return row


def _rq1_candidate(text: str, model_type: str = "cti_definition", *, a10_evidence: bool = True) -> dict:
    cells = [
        {"dimension": "A1_object", "value": "knowledge", "support_status": "definition_stated", "evidence_atom_ids": ["A0002"]},
        {"dimension": "A4_purpose", "value": "decision_support", "support_status": "definition_stated", "evidence_atom_ids": ["A0002"]},
        {"dimension": "A11_temporality", "value": "unspecified", "support_status": "absent", "evidence_atom_ids": []},
    ]
    if a10_evidence:
        cells.append({"dimension": "A10_actionability", "value": "explicit", "support_status": "definition_stated", "evidence_atom_ids": ["A0002"]})
    return {
        "id": 1, "is_primary": True, "definition_text": text, "candidate_statement_type": model_type,
        "definition_provenance": "current_paper_statement", "cited_source": None, "origin_bib_key": None,
        "origin_doi": None, "origin_author_year": None, "evidence_atom_ids": ["A0002"], "evidence_quote": text,
        "A1_object": ["knowledge"], "A2_form": [], "A3_subject": [], "A4_purpose": ["decision_support"], "A5_consumer": [],
        "A6_process_link": [], "A7_scope": [], "A8_sources": [], "A9_quality": [], "A10_actionability": "explicit",
        "A11_temporality": "unspecified", "A13_boundary": [], "intelligence_meaning": {}, "source_reported_levels": [],
        "cell_evidence": cells, "other_notes": [], "confidence": "HIGH", "notes": None,
    }


def test_rq1_rc3_review(tmp: Path) -> None:
    """Codebook v4.0-rc3 (L7 pilot): a model-class conflict needs a person, a rejected candidate
    is reviewable and can be completed with cell evidence, and an A1 record with only
    boundary instances is NO_DEFINITION (not OK)."""
    from phase3_extract_rq1_definitions import postprocess as postprocess_rq1
    tmp.mkdir(parents=True, exist_ok=True)
    conflict_text = "Threat intelligence is the provision of evidence-based knowledge about existing or potential threats."
    missing_text = "Cyber threat intelligence refers to analyzed knowledge that informs security decisions."
    raw = {
        "record_id": "R1", "title": "Synthetic CTI paper",
        "paper_meta": {"title_extracted": "Synthetic CTI paper", "paper_type": "conceptual", "cti_centrality": "core"},
        "definition_instances": [_rq1_candidate(conflict_text, "intelligence_definition_applied_to_cti"),
                                 {**_rq1_candidate(missing_text, a10_evidence=False), "id": 2, "is_primary": False}],
        "intelligence_lineage_instances": [], "boundary_concept_instances": [], "rq1_notes": None,
    }
    atoms = {"A0002": {"atom_id": "A0002", "page": 2, "section_hint": "definition_concepts", "text": conflict_text + " " + missing_text}}
    row = postprocess_rq1(raw, {"record_id": "R1", "packet_meta": {"evidence_atoms_by_id": atoms}})
    row["packet_meta"] = {"evidence_atoms_by_id": atoms}
    assert [x["definition_text"] for x in row["definition_instances"]] == [conflict_text]
    assert row["rejected_definition_candidates"][0]["rejected_candidate_id"] == "R1:R001"
    source = tmp / "rq1.jsonl"; write_jsonl(source, [row])
    xlsx, _ = write_review_artifacts([row], tmp, step_id="phase3_rq1_extraction", next_step="phase3_merged_master")
    fill = subprocess.run([sys.executable, str(ROOT / "fill_pending_review_with_auto.py"), "--review-file", str(xlsx), "--reviewer-name", "Selftest"],
                          check=True, cwd=ROOT, capture_output=True, text=True)
    assert "rows_left_for_human_decision=1" in fill.stdout, fill.stdout
    wb = load_workbook(xlsx)
    ds = wb["Definition_Instances"]; dh = {ds.cell(1, c).value: c for c in range(1, ds.max_column + 1)}
    assert ds.cell(2, dh["human_decision_required"]).value == "TRUE" and ds.cell(2, dh["reviewer_instance_action"]).value == "PENDING"
    rs = wb["Rejected_Definitions"]; rh = {rs.cell(1, c).value: c for c in range(1, rs.max_column + 1)}
    assert rs.cell(2, rh["rejected_candidate_id"]).value == "R1:R001" and rs.cell(2, rh["reviewer_instance_action"]).value == "ACCEPT"
    assert "cell_provenance_invalid" in str(rs.cell(2, rh["rejection_reasons"]).value)
    ws = wb["review_decisions"]; h = {ws.cell(1, c).value: c for c in range(1, ws.max_column + 1)}
    assert ws.cell(2, h["rq1_status"]).value == "OK" and ws.cell(2, h["rejected_candidate_count"]).value == 1
    assert _apply(source, xlsx, "phase3_rq1_extraction", tmp / "pending").returncode == 2  # conflict still PENDING
    ds.cell(2, dh["reviewer_instance_action"], "ACCEPT"); ds.cell(2, dh["reviewer_name"], "AI_ASSISTED:codex")
    ds.cell(2, dh["reviewer_reason"], "Gartner-type copula definition of threat intelligence (Codebook M3)")
    rs.cell(2, rh["reviewer_instance_action"], "MODIFY"); rs.cell(2, rh["reviewer_name"], "Human")
    rs.cell(2, rh["reviewer_reason"], "A10 explicit is stated in the definition itself")
    rs.cell(2, rh["reviewer_corrected_codes"], json.dumps({"cell_evidence_add": [
        {"dimension": "A10_actionability", "value": "explicit", "support_status": "definition_stated", "evidence_atom_ids": ["A0002"]}]}))
    wb.save(xlsx)
    done = _apply(source, xlsx, "phase3_rq1_extraction", tmp / "applied")
    assert done.returncode == 0, done.stderr[-600:]
    result = json.loads((tmp / "applied" / "rq1_CONTINUE.jsonl").read_text(encoding="utf-8").strip())
    assert sorted(x["definition_text"] for x in result["definition_instances"]) == sorted([conflict_text, missing_text])
    assert not result["rejected_definition_candidates"]
    sources = {x["sheet"]: x["source"] for x in result["review_current"]["instance_changes"]}
    assert sources == {"Definition_Instances": "ai_assisted", "Rejected_Definitions": "reviewer"}, sources
    # Restoring without the missing evidence fails loudly.
    rs.cell(2, rh["reviewer_corrected_codes"], json.dumps({"notes": "restore"}))
    wb.save(xlsx)
    failed = _apply(source, xlsx, "phase3_rq1_extraction", tmp / "applied_fail")
    assert failed.returncode == 1 and "still rejected" in failed.stderr, failed.stderr[-600:]

    # Only a boundary instance: NO_DEFINITION, kept for the merge (ACCEPT), not hidden as OK.
    boundary = {"record_id": "R2", "title": "Boundary only", "definition_instances": [], "rejected_definition_candidates": [],
                "intelligence_lineage_instances": [], "boundary_concept_instances": [{"id": 1, "instance_id": "R2:B001", "concept": "threat_data",
                "boundary_relation": "input_to_cti", "claim": "Threat data is an input to CTI.", "evidence_atom_ids": ["A0002"], "evidence_quote": "Threat data is an input to CTI."}]}
    bx, _ = write_review_artifacts([boundary], tmp / "boundary", step_id="phase3_rq1_extraction", next_step="phase3_merged_master")
    bwb = load_workbook(bx, data_only=True); bws = bwb["review_decisions"]; bh = {bws.cell(1, c).value: c for c in range(1, bws.max_column + 1)}
    assert bws.cell(2, bh["rq1_status"]).value == "NO_DEFINITION" and bws.cell(2, bh["auto_recommendation"]).value == "ACCEPT"


def test_ai_assisted_phase2_provenance(tmp: Path) -> None:
    """rc3 (L7 pilot): an AI-assisted routing MODIFY is AI_ASSISTED_MODIFIED, never HUMAN_MODIFIED,
    and a row marked AUTO_ACCEPTED cannot carry a MODIFY."""
    tmp.mkdir(parents=True, exist_ok=True)
    row = _complete_phase2_row("R1", S4_secondary_study=True)
    source = tmp / "phase2.jsonl"; write_jsonl(source, [row])
    subprocess.run([sys.executable, str(ROOT / "create_generic_review_bundle.py"), "--input-jsonl", str(source), "--output-dir", str(tmp),
                    "--step-id", "phase2_gate_master", "--filename-prefix", "phase2_gate_master", "--next-step", "phase3_rq_extraction", "--default-auto", "YES"],
                   check=True, cwd=ROOT, capture_output=True, text=True)
    xlsx = tmp / "review" / "phase2_gate_master_review.xlsx"
    wb = load_workbook(xlsx, data_only=True); ws = wb["review_decisions"]; h = {ws.cell(1, c).value: c for c in range(1, ws.max_column + 1)}
    assert "protocol S4" in str(ws.cell(2, h["review_flags"]).value)  # S4 secondary study routed to A1 is flagged
    change = {"reviewer_action": "MODIFY", "review_disposition": "ANALYTIC_KEEP", "review_analytic_routes": "A2;B",
              "reviewer_reason": "S4: no own new definition, A1 removed"}
    _set_cells(xlsx, "R1", {**change, "reviewer_name": "AUTO_ACCEPTED"})
    bad = _apply(source, xlsx, "phase2_gate_master", tmp / "bad")
    assert bad.returncode == 1 and "AI_ASSISTED" in bad.stderr, bad.stderr[-400:]
    _set_cells(xlsx, "R1", {**change, "reviewer_name": "AI_ASSISTED:codex"})
    done = _apply(source, xlsx, "phase2_gate_master", tmp / "ok")
    assert done.returncode == 0, done.stderr[-400:]
    applied = json.loads((tmp / "ok" / "phase2_CONTINUE.jsonl").read_text(encoding="utf-8").strip())
    assert applied["phase2_decision"]["review_status"] == "AI_ASSISTED_MODIFIED" and applied["phase2_decision"]["review_source"] == "ai_assisted"
    assert applied["review_current"]["source"] == "ai_assisted" and applied["routing"]["analytic_routes"] == ["A2", "B"]


def test_merge_no_definition_and_remove_route(tmp: Path) -> None:
    """rc3: an A1 record without a definition is adjudicated at the merge (routed_no_definition),
    and REMOVE_ROUTE keeps the zero tracks whose route the reviewer did not remove."""
    tmp.mkdir(parents=True, exist_ok=True)
    base = _complete_phase2_row("R1")
    p2 = tmp / "phase2.jsonl"; write_jsonl(p2, [base])
    rq1 = {"record_id": "R1", "title": "Synthetic CTI paper", "definition_instances": [], "intelligence_lineage_instances": [],
           "boundary_concept_instances": [{"id": 1, "instance_id": "R1:B001", "concept": "threat_data", "boundary_relation": "input_to_cti",
                                           "claim": "Threat data is an input to CTI.", "evidence_atom_ids": ["A0002"]}], "pipeline_continue": True}
    r1 = tmp / "rq1.jsonl"; write_jsonl(r1, [rq1])
    out = tmp / "merge"
    subprocess.run([sys.executable, str(ROOT / "phase3_merge_codebook_master.py"), "--phase2-master", str(p2), "--rq1-master", str(r1), "--output-dir", str(out)],
                   check=True, cwd=ROOT, capture_output=True, text=True)
    merged = json.loads((out / "phase3_codebook_master.jsonl").read_text(encoding="utf-8").strip())
    assert merged["rq1_definition_status"] == "no_definition" and merged["rq1_boundary_concept_instances"]
    assert "A1" in merged["phase3_zero_result_tracks"] and "A2" in merged["phase3_zero_result_tracks"], merged["phase3_zero_result_tracks"]
    ledger = [json.loads(x) for x in (out / "phase3_zero_result_ledger.jsonl").read_text(encoding="utf-8").splitlines()]
    assert {"track": "A1", "status": "routed_no_definition"}.items() <= next(x for x in ledger if x["track"] == "A1" and x["status"] == "routed_no_definition").items()
    src = out / "phase3_codebook_master.jsonl"
    xlsx = out / "review" / "phase3_merged_master_review.xlsx"
    _set_cells(xlsx, "R1", {"reviewer_action": "MODIFY", "reviewer_name": "Human", "reviewer_reason": "no CTI definition in the paper; A1 removed",
                            "review_zero_result_action": "REMOVE_ROUTE", "review_disposition": "ANALYTIC_KEEP", "review_analytic_routes": "A2;B"})
    done = _apply(src, xlsx, "phase3_merged_master", tmp / "applied")
    assert done.returncode == 0, done.stderr[-600:]
    applied = json.loads((tmp / "applied" / "phase3_codebook_master_CONTINUE.jsonl").read_text(encoding="utf-8").strip())
    # A2 and B were not extracted in this test, so their zero tracks stay open (rc2 cleared them all).
    assert "A1" not in applied["phase3_zero_result_tracks"] and "A2" in applied["phase3_zero_result_tracks"], applied["phase3_zero_result_tracks"]
    assert applied["phase3_requires_adjudication"] is True


def main() -> None:
    tests = [test_contracts, test_rq3_derivation, test_rq2_relations, test_rq3_gating, test_rq1_definition_families, test_instance_review_order, test_bridge_and_shared_vector]
    for test in tests:
        test()
    with tempfile.TemporaryDirectory(prefix="ctipedia_v5_test_") as td:
        tmp = Path(td)
        test_review_and_instance_apply(tmp / "review")
        test_phase3_packet_review(tmp / "packet")
        test_review_numeric_lists(tmp / "numeric")
        test_fill_pending_instances(tmp / "fill")
        test_manual_pending_and_auto_provenance(tmp / "manual_pending")
        test_lossless_bundle(tmp / "bundle")
        test_fulltext_rescue_review(tmp / "fulltext")
        test_validation_framework(tmp / "validation")
        test_rq1_rc3_review(tmp / "rq1_rc3")
        test_ai_assisted_phase2_provenance(tmp / "ai_assisted")
        test_merge_no_definition_and_remove_route(tmp / "merge_rc3")
    print(json.dumps({"status": "PASS", "tests": [t.__name__ for t in tests] + ["test_review_and_instance_apply", "test_phase3_packet_review", "test_review_numeric_lists", "test_fill_pending_instances", "test_manual_pending_and_auto_provenance", "test_lossless_bundle", "test_fulltext_rescue_review", "test_validation_framework", "test_rq1_rc3_review", "test_ai_assisted_phase2_provenance", "test_merge_no_definition_and_remove_route"]}, indent=2))


if __name__ == "__main__":
    main()
