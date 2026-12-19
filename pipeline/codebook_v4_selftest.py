#!/usr/bin/env python3
from __future__ import annotations

from phase3_extract_rq1_definitions import postprocess as rq1_post
from phase3_extract_rq2_process_instances import postprocess as rq2_post
from phase3_extract_rq3_field_evolution import _rq3_field_mapping
from slr_core import _text_sanity_metrics, compute_other_rate
from slr_models import Phase3RQ1Response, Phase3RQ2Response


def _cell(dim: str, value: str, atom: str = "A1", status: str = "definition_stated") -> dict:
    return {"dimension": dim, "value": value, "support_status": status, "evidence_atom_ids": [] if status == "absent" else [atom]}


def test_m3_m4_m5_m6() -> None:
    text = "Cyber threat intelligence is knowledge about threats used to support security decisions."
    raw = {
        "record_id": "R1",
        "paper_meta": {"title_extracted": "Test", "paper_type": "conceptual", "cti_centrality": "core"},
        "definition_instances": [{
            "id": 1, "is_primary": True, "definition_text": text,
            "candidate_statement_type": "cti_definition",
            "definition_explicitness": "explicit",
            "definition_provenance": "current_paper_statement",
            "cited_source": None, "origin_bib_key": None, "origin_doi": None, "origin_author_year": None,
            "evidence_atom_ids": ["A1"], "evidence_quote": text,
            "A1_object": ["knowledge"], "A2_form": [], "A3_subject": ["generic_threat"],
            "A4_purpose": ["decision_support"], "A5_consumer": ["security_practitioner"],
            "A6_process_link": [], "A7_scope": ["cybersecurity_domain"], "A8_sources": [],
            "A9_quality": [], "A10_actionability": "implicit", "A11_temporality": "unspecified",
            "A13_boundary": [],
            "intelligence_meaning": {
                "epistemic_status": ["knowledge"], "agency": ["unspecified"], "locus": ["product"],
                "orientation": ["decision"], "necessary_conditions": ["none_stated"], "boundary_claim": ["unclear"],
            },
            "source_reported_levels": [
                {"level": "technical", "attribution": "cited_source", "source": "Example taxonomy", "evidence_atom_ids": ["A1"]}
            ],
            "cell_evidence": [
                _cell("A1_object", "knowledge"), _cell("A3_subject", "generic_threat"),
                _cell("A4_purpose", "decision_support"), _cell("A5_consumer", "security_practitioner"),
                _cell("A7_scope", "cybersecurity_domain"), _cell("A10_actionability", "implicit"),
                _cell("A11_temporality", "unspecified", status="absent"),
                _cell("intelligence_meaning.epistemic_status", "knowledge"),
                _cell("intelligence_meaning.agency", "unspecified", status="absent"),
                _cell("intelligence_meaning.locus", "product"),
                _cell("intelligence_meaning.orientation", "decision"),
                _cell("intelligence_meaning.necessary_conditions", "none_stated", status="absent"),
                _cell("intelligence_meaning.boundary_claim", "unclear", status="absent"),
            ],
            "confidence": "HIGH", "notes": None,
        }],
        "intelligence_lineage_instances": [], "boundary_concept_instances": [], "rq1_notes": None,
    }
    out = rq1_post(raw, {"record_id": "R1", "doi": "10.1234/test"})
    assert len(out["definition_instances"]) == 1
    d = out["definition_instances"][0]
    assert d["definition_gate_reason"] == "explicit_definition"
    assert d["definition_provenance"] == "current_paper_statement"
    assert d["definition_family_id"]
    assert d["derived_level_projection"] == "not_projected"
    assert d["source_reported_levels"][0]["level"] == "technical"
    Phase3RQ1Response.model_validate(out)

    weak = {
        **raw,
        "record_id": "R2",
        "definition_instances": [{
            **raw["definition_instances"][0],
            "definition_text": "Cyber threat intelligence is a cybersecurity capability.",
            "evidence_quote": "Cyber threat intelligence is a cybersecurity capability.",
            "candidate_statement_type": "cti_definition",
            "A1_object": ["capability_service"], "A3_subject": [], "A4_purpose": [], "A5_consumer": [],
            "cell_evidence": [
                _cell("A1_object", "capability_service"), _cell("A7_scope", "cybersecurity_domain"),
                _cell("A10_actionability", "implicit"), _cell("A11_temporality", "unspecified", status="absent"),
                _cell("intelligence_meaning.epistemic_status", "knowledge"),
                _cell("intelligence_meaning.agency", "unspecified", status="absent"),
                _cell("intelligence_meaning.locus", "product"),
                _cell("intelligence_meaning.orientation", "decision"),
                _cell("intelligence_meaning.necessary_conditions", "none_stated", status="absent"),
                _cell("intelligence_meaning.boundary_claim", "unclear", status="absent"),
            ],
        }],
    }
    # Explicit definitions still pass; the anti-triviality rule targets implicit admission.
    assert len(rq1_post(weak, {"record_id": "R2"})["definition_instances"]) == 1

    # M3 regression: a merely implicit "CTI is a capability" style statement
    # with generic cybersecurity scope but no substantive form/purpose/process/
    # boundary/condition must not pass only because legacy 2-of-4 would count A7.
    implicit_text = "Cyber threat intelligence includes a capability in the cybersecurity domain."
    weak_implicit = {
        **raw,
        "record_id": "R2I",
        "definition_instances": [{
            **raw["definition_instances"][0],
            "definition_text": implicit_text,
            "evidence_quote": implicit_text,
            "candidate_statement_type": "cti_definition",
            "definition_explicitness": "strong_implicit",
            "A1_object": ["capability_service"], "A2_form": [], "A3_subject": [],
            "A4_purpose": [], "A5_consumer": [], "A6_process_link": [],
            "A7_scope": ["cybersecurity_domain"], "A13_boundary": [],
            "intelligence_meaning": {
                "epistemic_status": ["unclear"], "agency": ["unspecified"], "locus": ["capability_service"],
                "orientation": ["unspecified"], "necessary_conditions": ["none_stated"], "boundary_claim": ["unclear"],
            },
            "cell_evidence": [
                _cell("A1_object", "capability_service"), _cell("A7_scope", "cybersecurity_domain"),
                _cell("A10_actionability", "implicit"), _cell("A11_temporality", "unspecified", status="absent"),
                _cell("intelligence_meaning.epistemic_status", "unclear", status="absent"),
                _cell("intelligence_meaning.agency", "unspecified", status="absent"),
                _cell("intelligence_meaning.locus", "capability_service"),
                _cell("intelligence_meaning.orientation", "unspecified", status="absent"),
                _cell("intelligence_meaning.necessary_conditions", "none_stated", status="absent"),
                _cell("intelligence_meaning.boundary_claim", "unclear", status="absent"),
            ],
        }],
    }
    rejected = rq1_post(weak_implicit, {"record_id": "R2I"})
    assert not rejected["definition_instances"]
    assert rejected["rejected_definition_candidates"][0]["rejection_reason"] == "failed_no_substantive_characterization"


def test_rq2_self_evaluation_and_feedback() -> None:
    item = {
        "id": 1, "process_instance_type": "conceptual_process_model", "process_scope": "socio_technical",
        "instance_description": "Requirements direct creation, sharing and use; outcomes update requirements.",
        "triggers": ["intelligence_requirement"], "input_sources": ["telemetry_logs"],
        "transformation_activities": ["analysis_interpretation"], "artifacts": ["threat_report"],
        "actors": ["analyst"], "intended_consumers": ["SOC"],
        "information_requirements": ["What threat matters?"], "requirement_types": ["priority_intelligence_requirement"],
        "sharing_mechanisms": ["report_exchange"], "governance_conditions": [], "barriers": [],
        "usage_contexts": ["security_operations"], "decisions_actions": ["prioritize"],
        "outcomes": ["better_prioritization"], "feedback_sources": ["consumer_requirements"],
        "feedback_mechanisms": ["requirements_update"], "feedback_target": "requirement",
        "process_relations": [
            {"source": "requirement", "relation": "directs", "target": "raw telemetry", "evidence_atom_ids": ["A2"]},
            {"source": "raw telemetry", "relation": "transforms", "target": "CTI report", "evidence_atom_ids": ["A2"]},
            {"source": "CTI report", "relation": "shares", "target": "SOC", "evidence_atom_ids": ["A2"]},
            {"source": "SOC", "relation": "uses", "target": "decision", "evidence_atom_ids": ["A2"]},
            {"source": "decision", "relation": "feeds_back_to", "target": "requirement", "evidence_atom_ids": ["A2"]},
        ],
        "intelligence_transformation_claim": "explicit_transformation_to_intelligence",
        "transformation_modes": ["analysis_interpretation"],
        "cti_link_evidence_atom_ids": ["A2"], "evidence_atom_ids": ["A2"], "evidence_quote": "CTI process evidence.",
        "confidence": "HIGH", "notes": None,
    }
    raw = {
        "record_id": "R2",
        "paper_meta": {"title_extracted": "RQ2 test", "paper_type": "conceptual", "cti_centrality": "core"},
        "paper_level_process_summary": {
            "models_referenced": [], "contribution_modes": ["proposes_new", "evaluates"],
            "evaluation_present": True, "evaluation_scope": "self_evaluation_of_proposed_artifact",
            "evaluation_object": "new CTI model", "evaluation_evidence_atom_ids": ["A2"],
            "quality_dimensions": [], "quality_scope": [], "confidence": "HIGH", "notes": None,
        },
        "process_instances": [item], "rq2_notes": None,
    }
    out = rq2_post(raw, {})
    s = out["paper_level_process_summary"]
    assert "proposes_new" in s["contribution_modes"]
    assert "evaluates" not in s["contribution_modes"]
    p = out["process_instances"][0]
    assert p["feedback_status"] == "strict"
    assert p["learning_loop_verified"] is True
    assert p["pathway_type"] == "learning_loop_verified"
    Phase3RQ2Response.model_validate(out)

    partial = {**item, "feedback_mechanisms": [], "process_relations": item["process_relations"][:-1]}
    out2 = rq2_post({**raw, "record_id": "R3", "process_instances": [partial]}, {})
    assert out2["process_instances"][0]["feedback_status"] == "partial"
    assert out2["process_instances"][0]["learning_loop_verified"] is False
    assert out2["process_instances"][0]["feedback_sources"]


def test_j6_j7_and_ocr() -> None:
    mapping = _rq3_field_mapping([
        {
            "evidence_level": "PAPER_CONTRIBUTION", "research_method": ["experiment"],
            "thematic_focus": ["ai_ml_llm_in_cti"], "ai_ml_llm_present": True,
            "standards_platforms_communities": [], "claimed_shift": ["from_manual_to_automated"],
            "relation_to_rq1_definition": ["changes_form"], "relation_to_rq2_process": ["changes_creation"],
        }
    ], {"is_secondary_study": False, "paper_type": "empirical"})
    assert mapping["rq3_field_dimensions_count"] >= 2
    assert mapping["rq3_gate_pass"] is True

    audit = compute_other_rate([{"A3_subject": ["other"]}, {"A3_subject": ["generic_threat"]}], "A3_subject")
    assert audit["other_rate"] == 0.5 and audit["vocabulary_review_required"]

    broken = ("normal English prose about cyber threat intelligence and security decisions " * 80) + (
        r" &\EHU7KUHDW,QWHOOLJHQFH RIDZRUOG\DQDO\VLV " * 20
    )
    q = _text_sanity_metrics(broken, pages_count=2, english_ratio=0.95)
    assert "suspected_encoded_glyph_runs" in q["sanity_flags"]
    assert q["sanity_pass"] is False


def test_text_layer_slash_word_pairs() -> None:
    """2026-10-26: letter-only slash word pairs are prose, not broken glyphs (L7 pilot: 8 of 24 papers).

    The pairs below are the hits in the intact text layers of 06628 and 04963. Before the
    fix 12 or more of them flagged a paper as suspected_encoded_glyph_runs (OCR or REVIEW).
    """
    import re

    old_rule = re.compile(r"(?:[&\\][A-Za-z0-9]{6,}|[A-Za-z]{5,}[\\_/][A-Za-z0-9]{5,})")
    pairs = ["alerting/blocking", "information/intelligence", "receive/share", "block/alert", "build/purchase",
             "discard/forward", "matching/analysis", "import/export", "crits/crits", "product/threatstream",
             "CERTs/CSIRTs", "private/community", "Pacific/Japan", "blogs/security", "essentials/defend",
             "veriﬁcation/analysis"]
    prose = ("Threat intelligence platforms help analysts decide which indicators to share with partners. " * 60
             + " ".join(f"Teams {p} indicators every day." for p in pairs)
             + " See https://github.com/csirtgadgets/csirtg-smrt-py/blob/master/README.md for the feeds.")
    assert len(old_rule.findall(prose)) >= 12, "the fixture must reproduce the false positive of the old rule"
    q = _text_sanity_metrics(prose, pages_count=2, english_ratio=0.97)
    assert q["sanity_pass"] is True and q["sanity_flags"] == [], q
    assert q["encoded_glyph_run_count"] == 0 and q["slash_word_pairs_ignored"] >= len(pairs), q

    # A broken font map (characters shifted by 29, spaces dropped) is still detected, also where
    # its slash stands for an "L": "Machine Learning" -> "0DFKLQH/HDUQLQJ".
    def cipher(s: str) -> str:
        return "".join(chr(ord(c) - 29) if ord(c) - 29 >= 32 else "" for c in s)

    sentence = "Cyber Threat Intelligence supports Machine Learning and enterprise Learning based Analysis of Malware Logs. "
    assert "0DFKLQH/HDUQLQJ" in cipher(sentence)
    broken = "Threat intelligence platforms help analysts decide which indicators to share. " * 60 + cipher(sentence) * 20
    q = _text_sanity_metrics(broken, pages_count=2, english_ratio=0.95)
    assert "suspected_encoded_glyph_runs" in q["sanity_flags"] and q["sanity_pass"] is False, q
    # A slash join with a digit on one side is no word pair and stays counted ("Threat" -> "7KUHDW").
    assert _text_sanity_metrics("RIDZRUOG/7KUHDW and QWHOOLJHQFH/7KUHDW", english_ratio=0.9)["encoded_glyph_run_count"] == 2


def test_text_layer_mixed_case_identifiers() -> None:
    """2026-10-26 (second fix): mixed-case identifiers are prose, not broken glyphs (00359, 02878).

    After the slash-pair fix two L7 papers with intact text layers still failed: 00359 on 16
    registry paths and OpenIOC terms, 02878 on 15 hits such as "&Quality" and URL segments
    (the OCR text has the same identifiers, so OCR did not help). A broken font map turns every
    lower-case letter into an upper-case one, so only upper-case runs count.
    """
    import re

    from slr_core import _cipher_case_run

    old_rule = re.compile(r"(?:[&\\][A-Za-z0-9]{6,}|[A-Za-z]{5,}[\\_/][A-Za-z0-9]{5,})")
    identifiers = [
        r"HKCU\Software\Microsoft\Windows\CurrentVersion\Run", r"Windows\CurrentVersion\Run",
        "ServiceItem/serviceDLLmd5sum", "ServiceItem/serviceDLLsha1sum", "FileItem/Md5sum",
        "Function, Performance &Quality", "Reputation &Qualification", "files/protected_files/guidance_files",
        "attachments/189583/content", "MWR_Threat_Intelligence_whitepaper", "Portals/252628/resources",
    ]
    prose = ("Threat intelligence platforms help analysts decide which indicators to share with partners. " * 60
             + " ".join(f"The indicator {t} appears in the report." for t in identifiers))
    assert len(old_rule.findall(prose)) >= 12, "the fixture must reproduce the false positive of the first fix"
    q = _text_sanity_metrics(prose, pages_count=2, english_ratio=0.99)
    assert q["sanity_pass"] is True and q["sanity_flags"] == [], q
    assert q["encoded_glyph_run_count"] == 0 and q["mixed_case_runs_ignored"] >= 12, q

    # Cipher runs keep counting, with the shift of 00975 (29) and of the figure in 02878 (26).
    def shifted(s: str, k: int) -> str:
        return "".join(chr(ord(c) - k) if ord(c) - k >= 32 else "" for c in s)

    assert shifted("Servicemode", 26) == r"9KX\OIKSUJK" and _cipher_case_run(r"\OIKSUJK")
    assert shifted("Cyber Threat", 29) == r"&\EHU7KUHDW" and _cipher_case_run(r"&\EHU7KUHDW")
    assert not any(_cipher_case_run(t) for t in (r"\Software", "ServiceItem/serviceDLLmd5sum", "&Quality", "attachments/189583"))
    # (the shift-29 document case is covered by test_text_layer_slash_word_pairs)
    labels = "Service Data Software Hardware Servicemode Afterwards Response Data Format Relevant Dimension "
    broken = "Threat intelligence platforms help analysts decide which indicators to share. " * 60 + (shifted(labels, 26) + " ") * 20
    q = _text_sanity_metrics(broken, pages_count=2, english_ratio=0.95)
    assert "suspected_encoded_glyph_runs" in q["sanity_flags"] and q["sanity_pass"] is False, q
    # A single garbled figure label, as in 02878, does not flag a paper.
    q = _text_sanity_metrics(prose + " " + shifted(labels, 26), pages_count=2, english_ratio=0.99)
    assert q["sanity_pass"] is True and 1 <= q["encoded_glyph_run_count"] < 3, q


def test_rc2_definition_form_and_other_escape() -> None:
    """v4.0-rc2: N8 copula operationalization, abbreviation form, J7 escape value, A9 addition."""
    import json
    from pathlib import Path

    from phase3_extract_rq1_definitions import _is_explicit_definition, schema as rq1_schema
    from slr_core import PHASE3_ENUMS

    explicit = [
        "Threat intelligence is evidence-based knowledge, including context, mechanisms, indicators and actionable advice.",
        "Cyber threat intelligence (CTI) is information that has been analyzed and refined.",
        "Cyber Threat Intelligence (CTI) is defined as knowledge about threats.",
        "CTI is the process of collecting and analysing threat data.",
        "CTI can be seen as actionable knowledge about adversaries.",
    ]
    not_explicit = [
        "CTI is important for organizations.",
        "CTI is used to produce knowledge about attackers.",
        "CTI is not merely data but contextualized knowledge.",
        "CTI comprises information about threat actors.",
        "CTI is a growing area of research.",
        "CTI platforms are systems that store information.",
    ]
    assert all(_is_explicit_definition(t) for t in explicit)
    assert not any(_is_explicit_definition(t) for t in not_explicit)

    # J7 must be observable: every multi-valued RQ1 axis and every meaning dimension carries "other".
    props = rq1_schema()["properties"]["definition_instances"]["items"]["properties"]
    for axis in ["A1_object", "A2_form", "A3_subject", "A4_purpose", "A5_consumer", "A6_process_link",
                 "A7_scope", "A8_sources", "A9_quality", "A13_boundary"]:
        assert "other" in props[axis]["items"]["enum"], axis
    for dim, spec in props["intelligence_meaning"]["properties"].items():
        assert "other" in spec["items"]["enum"], dim
    assert "other" not in PHASE3_ENUMS["A10_actionability"] and "other" not in PHASE3_ENUMS["A11_temporality"]
    assert "confidence_uncertainty" in PHASE3_ENUMS["A9_quality"]
    assert "other_notes" in props and "other_notes" in rq1_schema()["properties"]["definition_instances"]["items"]["required"]

    # Codebook JSON and code use one vocabulary (M1 version contract).
    cb = json.loads((Path(__file__).resolve().parents[1] / "protocol" / "CTIpedia_Codebook_v4_0.json").read_text(encoding="utf-8"))
    for axis, values in cb["rq1"]["axes"].items():
        if axis in PHASE3_ENUMS:
            assert values == PHASE3_ENUMS[axis], axis
    for dim, spec in props["intelligence_meaning"]["properties"].items():
        assert cb["rq1"]["intelligence_meaning"][dim] == spec["items"]["enum"], dim

    text = "Cyber threat intelligence is knowledge about threats used to support security decisions."
    base_def = {
        "id": 1, "is_primary": True, "definition_text": text, "candidate_statement_type": "cti_definition",
        "definition_explicitness": "explicit", "definition_provenance": "current_paper_statement",
        "cited_source": None, "origin_bib_key": None, "origin_doi": None, "origin_author_year": None,
        "evidence_atom_ids": ["A1"], "evidence_quote": text,
        "A1_object": ["knowledge"], "A2_form": [], "A3_subject": [], "A4_purpose": ["decision_support"],
        "A5_consumer": [], "A6_process_link": [], "A7_scope": [], "A8_sources": [],
        "A9_quality": ["other"], "A10_actionability": "implicit", "A11_temporality": "unspecified", "A13_boundary": [],
        "intelligence_meaning": {"epistemic_status": ["knowledge"], "agency": ["unspecified"], "locus": ["product"],
                                 "orientation": ["decision"], "necessary_conditions": ["none_stated"], "boundary_claim": ["unclear"]},
        "source_reported_levels": [],
        "cell_evidence": [
            _cell("A1_object", "knowledge"), _cell("A4_purpose", "decision_support"), _cell("A9_quality", "other"),
            _cell("A10_actionability", "implicit"), _cell("A11_temporality", "unspecified", status="absent"),
            _cell("intelligence_meaning.epistemic_status", "knowledge"),
            _cell("intelligence_meaning.agency", "unspecified", status="absent"),
            _cell("intelligence_meaning.locus", "product"), _cell("intelligence_meaning.orientation", "decision"),
            _cell("intelligence_meaning.necessary_conditions", "none_stated", status="absent"),
            _cell("intelligence_meaning.boundary_claim", "unclear", status="absent"),
        ],
        "other_notes": [], "confidence": "HIGH", "notes": None,
    }
    raw = {"record_id": "R9", "paper_meta": {"title_extracted": "T", "paper_type": "conceptual", "cti_centrality": "core"},
           "definition_instances": [base_def], "intelligence_lineage_instances": [], "boundary_concept_instances": [], "rq1_notes": None}
    out = rq1_post(json.loads(json.dumps(raw)), {"record_id": "R9"})
    d = out["definition_instances"][0]
    assert d["definition_gate_reason"] == "explicit_definition"
    assert d["other_audit_flags"] == ["other_without_note:A9_quality"]
    assert out["rq1_v4_audit"]["other_coded_axes"] == 1
    noted = json.loads(json.dumps(raw))
    noted["definition_instances"][0]["other_notes"] = [{"axis": "A9_quality", "note": "clarity", "evidence_atom_ids": ["A1"]}]
    d2 = rq1_post(noted, {"record_id": "R9"})["definition_instances"][0]
    assert not d2.get("other_audit_flags")
    rows = [{"A9_quality": d["A9_quality"]}, {"A9_quality": ["timely"]}]
    assert compute_other_rate(rows, "A9_quality")["instances_with_other"] == 1

    # An un-noted "other" never supplies implicit-gate substance.
    implicit_text = "Cyber threat intelligence comprises knowledge."
    weak = json.loads(json.dumps(raw))
    weak["definition_instances"][0].update({
        "definition_text": implicit_text, "evidence_quote": implicit_text, "definition_explicitness": "strong_implicit",
        "A4_purpose": [], "A2_form": ["other"], "A9_quality": [],
        "cell_evidence": [c for c in base_def["cell_evidence"] if c["dimension"] not in {"A4_purpose", "A9_quality"}] + [_cell("A2_form", "other")],
    })
    rejected = rq1_post(weak, {"record_id": "R9"})
    assert not rejected["definition_instances"]
    assert rejected["rejected_definition_candidates"][0]["rejection_reason"] == "failed_no_substantive_characterization"


# ---------------------------------------------------------------------------
# Codebook v4.0-rc3: regression cases from the 24-paper L7 pilot (2026-10-23)
# ---------------------------------------------------------------------------
_MEANING = {
    "epistemic_status": ["knowledge"], "agency": ["unspecified"], "locus": ["product"],
    "orientation": ["decision"], "necessary_conditions": ["none_stated"], "boundary_claim": ["unclear"],
}


def _candidate(text: str, model_type: str = "cti_definition", *, form: list[str] | None = None,
               a10: str = "implicit", a10_evidence: bool = True, a11_evidence: bool = True) -> dict:
    """A complete RQ1 candidate whose cell evidence covers every coded value (atom A1)."""
    cells = [_cell("A1_object", "knowledge"), _cell("A4_purpose", "decision_support"),
             _cell("intelligence_meaning.epistemic_status", "knowledge"),
             _cell("intelligence_meaning.agency", "unspecified", status="absent"),
             _cell("intelligence_meaning.locus", "product"), _cell("intelligence_meaning.orientation", "decision"),
             _cell("intelligence_meaning.necessary_conditions", "none_stated", status="absent"),
             _cell("intelligence_meaning.boundary_claim", "unclear", status="absent")]
    cells += [_cell("A2_form", v) for v in form or []]
    if a10_evidence:
        cells.append(_cell("A10_actionability", a10))
    if a11_evidence:
        cells.append(_cell("A11_temporality", "unspecified", status="absent"))
    return {
        "id": 1, "is_primary": True, "definition_text": text, "candidate_statement_type": model_type,
        "definition_provenance": "current_paper_statement", "cited_source": None, "origin_bib_key": None,
        "origin_doi": None, "origin_author_year": None, "evidence_atom_ids": ["A1"], "evidence_quote": text,
        "A1_object": ["knowledge"], "A2_form": list(form or []), "A3_subject": [], "A4_purpose": ["decision_support"],
        "A5_consumer": [], "A6_process_link": [], "A7_scope": [], "A8_sources": [], "A9_quality": [],
        "A10_actionability": a10, "A11_temporality": "unspecified", "A13_boundary": [],
        "intelligence_meaning": dict(_MEANING), "source_reported_levels": [], "cell_evidence": cells,
        "other_notes": [], "confidence": "HIGH", "notes": None,
    }


def _run(candidate: dict, base: dict | None = None, record_id: str = "L7") -> dict:
    import json
    raw = {"record_id": record_id, "paper_meta": {"paper_type": "empirical", "cti_centrality": "core"},
           "definition_instances": [json.loads(json.dumps(candidate))],
           "intelligence_lineage_instances": [], "boundary_concept_instances": [], "rq1_notes": None}
    return rq1_post(raw, {"record_id": record_id, **(base or {})})


def test_rc3_rq1_l7_cases() -> None:
    from phase3_extract_rq1_definitions import _cti_predication, _is_explicit_definition

    # 01786: a Gartner-type statement that the model typed as a general intelligence definition.
    # rc2 rejected it on the model class; rc3 keeps it and flags the disagreement for the review.
    out = _run(_candidate("Threat intelligence is the provision of evidence-based knowledge about existing or potential threats.",
                          "intelligence_definition_applied_to_cti"))
    d = out["definition_instances"][0]
    assert d["definition_explicitness"] == "explicit" and d["model_class_conflict"] == "intelligence_definition_applied_to_cti"
    assert d["model_candidate_statement_type"] == "intelligence_definition_applied_to_cti" and d["candidate_statement_type"] == "cti_definition"
    assert out["rq1_v4_audit"]["model_class_conflicts"] == 1
    Phase3RQ1Response.model_validate(out)
    again = rq1_post(out, {"record_id": "L7"})  # review re-run keeps the model class and the flag
    assert again["definition_instances"][0]["model_class_conflict"] == "intelligence_definition_applied_to_cti"
    assert _is_explicit_definition("Threat intelligence is referred to as the task of gathering evidence-based knowledge about threats.")

    # 00382: a definition of a sharing platform is no CTI definition, whatever the grammar says.
    out = _run(_candidate("We define threat intelligence sharing platforms as interorganizational systems that enable the provision, "
                          "management, and exchange of threat intelligence among multiple organizations.", "tool_platform_description"))
    assert not out["definition_instances"]
    assert out["rejected_definition_candidates"][0]["rejection_reason"] == "tool_or_platform_is_definition_target"
    assert not _cti_predication("Threat intelligence sharing includes the systematic collection and sharing of threat intelligence.")

    # 00445: relative clause with a compositional verb -> strong-implicit path (never explicit).
    text445 = ("Cyber Threat Intelligence (CTI), which involves the collection, analysis, and dissemination of information about "
               "potential or current threats to an organization's cyber systems, can provide insights to help organizations defend.")
    out = _run(_candidate(text445))
    assert out["definition_instances"][0]["definition_explicitness"] == "strong_implicit"
    # ... with A10 coded but its cell evidence missing it stays rejected; the payload is kept and
    # every reason is listed. A11=unspecified without its entry is a coded absence and derived.
    out = _run(_candidate(text445, a10_evidence=False, a11_evidence=False))
    rej = out["rejected_definition_candidates"][0]
    assert rej["rejection_reasons"] == ["cell_provenance_invalid"], rej["rejection_reasons"]
    assert rej["cell_provenance_errors"] == ["missing_cell_evidence:A10_actionability=implicit"], rej["cell_provenance_errors"]
    assert rej["candidate"]["definition_text"] == text445 and rej["rejected_candidate_id"] == "L7:R001"
    # A reviewer completes the stored candidate; the next postprocess run admits it.
    rej["candidate"]["cell_evidence"].append(_cell("A10_actionability", "implicit"))
    restored = rq1_post(out, {"record_id": "L7"})
    assert len(restored["definition_instances"]) == 1 and not restored["rejected_definition_candidates"]
    assert restored["definition_instances"][0]["cell_evidence_derived"] == ["A11_temporality=unspecified"]

    # 01791: "CTI focuses on ..." characterizes CTI's object; "examples of CTI include" does not make
    # CTI the subject of a general intelligence definition.
    assert _run(_candidate("Cyber-threat intelligence (CTI) focuses on the capabilities, motivations and goals of an adversary "
                           "and how these could be achieved."))["definition_instances"]
    out = _run(_candidate("Intelligence is the information and knowledge gained about an adversary through observation and analysis. "
                          "Amongst others, examples of CTI include indicators, security alerts and incident reports.", "cti_boundary_definition"))
    assert out["rejected_definition_candidates"][0]["rejection_reason"] == "no_cti_definition_predication"

    # 02887: the paper's own abbreviation TI counts only with the passage that introduces it.
    text2887 = ("This leads to what is commonly referred to as TI, which can be defined as evidence-based knowledge including "
                "context, mechanisms, indicators, implications and actionable advice that can be used to inform decisions.")
    abbreviation = {"abbreviation": "TI", "expansion": "threat intelligence", "source": "atom:A0011", "page": 1,
                    "quote": "transformation of threat information into actionable threat intelligence (TI)"}
    out = _run(_candidate(text2887), {"packet_meta": {"document_cti_abbreviations": [abbreviation]}})
    d = out["definition_instances"][0]
    assert d["definition_explicitness"] == "explicit" and d["definition_text"] == text2887
    assert d["cti_abbreviation_resolution"][0]["abbreviation"] == "TI"
    out = _run(_candidate(text2887), {"packet_meta": {"document_cti_abbreviations": []}})
    assert out["rejected_definition_candidates"][0]["rejection_reason"] == "no_explicit_cti_link"

    # 00964: a definition of one unit of CTI is a strong-implicit candidate, not explicit.
    out = _run(_candidate("A piece of CTI generally refers to cyber-attack-related evidence, involving different types of threat "
                          "infrastructures such as malicious IP addresses and malware hashes.", form=["ioc"]))
    assert out["definition_instances"][0]["definition_explicitness"] == "strong_implicit"
    assert out["definition_instances"][0]["definition_gate_reason"] == "implicit_object_purpose"

    # 00030 / 02878: a level typology is level information, not a CTI definition ...
    for text in [
        "Strategic cyber threat intelligence provides high-level information on changing risks, tactical cyber threat intelligence "
        "outlines attackers' methodologies and operational CTI describes specific attacks against an organization.",
        "Threat intelligence can be divided into three classes: strategic, tactical and operational. Strategic threat intelligence "
        "means that the threat intelligence is used to provide guidance for leaders.",
    ]:
        out = _run(_candidate(text, "cti_boundary_definition"))
        assert out["rejected_definition_candidates"][0]["rejection_reason"] == "level_typology_not_cti_definition", text
    # ... while a definition that mentions levels stays a definition (00359).
    assert _run(_candidate("CTI is a collection of information that details the current and emerging security threats, which "
                           "enables an organization to determine its responses at the strategic, operational and tactical levels."))[
        "definition_instances"][0]["definition_explicitness"] == "explicit"

    # A CTI name after a preposition is not the subject.
    assert not _cti_predication("The use of CTI is growing in many organizations.")
    assert not _is_explicit_definition("The adoption of threat intelligence is a process that takes time.")


def test_rc3_document_abbreviations() -> None:
    from phase3_rq_common import cti_abbreviations_used, document_cti_abbreviations, expand_cti_abbreviations

    atoms = [
        {"atom_id": "A0011", "page": 1, "text": "Existing work understands the transformation of threat information into actionable threat intelligence (TI) as a practice."},
        {"atom_id": "A0012", "page": 2, "text": "Cyber threat intelligence (CTI) is shared. Threat intelligence platforms (TIP) store it."},
    ]
    found = document_cti_abbreviations({"title": "Collaborative practices", "abstract": ""}, atoms)
    assert [x["abbreviation"] for x in found] == ["TI"] and found[0]["source"] == "atom:A0011" and found[0]["page"] == 1
    assert expand_cti_abbreviations("Various platforms pool cyber TI.", found) == "Various platforms pool cyber threat intelligence."
    assert expand_cti_abbreviations("TIME and TIs are no abbreviations of TI here", found).startswith("TIME and TIs")
    assert cti_abbreviations_used("A TI report", found)[0]["expansion"] == "threat intelligence"


def test_rc3_rq2_learning_loop_requires_integration() -> None:
    """L7 pilot 00337: strict feedback that touches a forward relation, without an integrated
    Create-Share-Use pathway, is strict feedback but no learning loop."""
    item = {
        "id": 1, "process_instance_type": "designed_workflow", "process_scope": "technical_system",
        "instance_description": "Analysts validate extracted entities and update the knowledge base.",
        "triggers": [], "input_sources": ["third_party_reports"], "transformation_activities": ["analysis_interpretation"],
        "artifacts": ["structured_object"], "actors": ["analyst"], "intended_consumers": [], "information_requirements": [],
        "requirement_types": [], "sharing_mechanisms": ["stix_taxii"], "governance_conditions": [], "barriers": [],
        "usage_contexts": ["security_operations"], "decisions_actions": [], "outcomes": [],
        "feedback_sources": ["analyst_validation"], "feedback_mechanisms": ["model_update"], "feedback_target": "knowledge base",
        "process_relations": [
            {"source": "Text extraction module", "relation": "transforms", "target": "raw text", "evidence_atom_ids": ["A1"]},
            {"source": "MITRE ATT&CK", "relation": "shares", "target": "STIXnet Knowledge Base", "evidence_atom_ids": ["A1"]},
            {"source": "Knowledge Base", "relation": "supports_decision", "target": "Entity extraction module", "evidence_atom_ids": ["A1"]},
            {"source": "CTI analysts", "relation": "updates", "target": "Knowledge Base", "evidence_atom_ids": ["A1"]},
        ],
        "intelligence_transformation_claim": "cti_artifact_production_without_intelligence_claim", "transformation_modes": [],
        "cti_link_evidence_atom_ids": ["A1"], "evidence_atom_ids": ["A1"], "confidence": "MEDIUM", "notes": None,
    }
    raw = {"record_id": "L7R2", "paper_meta": {"paper_type": "design_science", "cti_centrality": "core"},
           "paper_level_process_summary": {"models_referenced": [], "contribution_modes": ["proposes_new"], "evaluation_present": False,
                                           "evaluation_scope": "none", "evaluation_object": None, "evaluation_evidence_atom_ids": [],
                                           "quality_dimensions": [], "quality_scope": [], "confidence": "MEDIUM", "notes": None},
           "process_instances": [item], "rq2_notes": None}
    out = rq2_post(raw, {})
    p = out["process_instances"][0]
    assert p["feedback_status"] == "strict" and not p["integrated_pathway_verified"]
    assert p["learning_loop_verified"] is False and p["pathway_type"] != "learning_loop_verified", p["pathway_type"]
    Phase3RQ2Response.model_validate(out)  # rc2 failed here: "learning loop requires a verified forward integration path"


def test_rc3_rq3_abbreviation_and_secondary_study() -> None:
    from phase3_extract_rq3_field_evolution import postprocess as rq3_post

    instance = {
        "id": 1, "evidence_level": "PAPER_CONTRIBUTION", "claim": "Platforms pool cyber TI and support collaboration.",
        "temporal_orientation": "current_state", "temporal_basis": "none", "time_period_or_years": None,
        "comparison_baseline": None, "evidence_base_count": None, "evolution_direction": ["no_direction_claim"],
        "field_maturity_signal": [], "research_method": ["interviews_focus_groups"], "study_role": "primary_empirical",
        "ai_ml_llm_present": False, "ai_ml_llm_role": ["not_applicable"], "automation_target": ["not_applicable"],
        "method_family": ["not_applicable"], "data_source_type": ["not_applicable"], "evaluation_object": [],
        "contribution_type": ["descriptive_mapping"], "thematic_focus": ["platforms_ecosystems"],
        "standards_platforms_communities": [], "claimed_shift": ["none"], "relation_to_rq1_definition": ["no_relation"],
        "relation_to_rq2_process": ["no_relation"], "definitional_shift_claim": None, "processual_shift_claim": None,
        "evidence_atom_ids": ["A1"], "evidence_quote": "Various general purpose platforms exist that pool cyber TI.",
        "confidence": "MEDIUM", "notes": None,
    }
    abbreviation = [{"abbreviation": "TI", "expansion": "threat intelligence", "source": "atom:A0011", "page": 1}]
    meta = {"paper_type": "survey", "cti_centrality": "core", "is_secondary_study": False}

    def run(abbreviations: list[dict], s4: bool) -> dict:
        import json
        raw = {"record_id": "L7R3", "paper_meta": dict(meta), "field_evolution_instances": [json.loads(json.dumps(instance))], "rq3_notes": None}
        base = {"packet_meta": {"document_cti_abbreviations": abbreviations}, "fulltext_gate": {"S4_secondary_study": s4}}
        return rq3_post(raw, base)

    kept = run(abbreviation, False)
    assert len(kept["field_evolution_instances"]) == 1 and kept["field_evolution_instances"][0]["cti_abbreviation_resolution"]
    assert not kept.get("secondary_study_flag_conflict")
    # rc3: a questionnaire study typed "survey" is not a high-priority secondary study.
    assert kept["rq3_field_mapping"]["rq3_gate_reason"] != "high_priority_secondary_or_standard"
    dropped = run([], True)
    assert not dropped["field_evolution_instances"] and dropped["rq3_field_claim_downgrades"][0]["reason"] == "no_cti_term_in_cited_atoms"
    assert dropped["secondary_study_flag_conflict"] == {"phase2_S4_secondary_study": True, "rq3_is_secondary_study": False}



def test_rc4_codebook_matches_code() -> None:
    """rc4: the RQ2 node roles, flow, feedback scopes and the RQ3 evidence origin of the codebook JSON are the code's."""
    import json
    from pathlib import Path
    import phase3_extract_rq2_process_instances as rq2x
    import phase3_extract_rq3_field_evolution as rq3x
    from slr_core import CODEBOOK_RELEASE_CANDIDATE
    cb = json.loads((Path(__file__).resolve().parents[1] / "protocol" / "CTIpedia_Codebook_v4_0.json").read_text(encoding="utf-8"))
    assert cb["release_candidate"] == CODEBOOK_RELEASE_CANDIDATE == "4.1"  # 4.1 (19.11.2026) for the full-corpus run
    assert cb["rq2"]["relations"] == rq2x.RELATIONS
    assert cb["rq2"]["node_types"] == rq2x.NODE_TYPES and cb["rq2"]["feedback_scopes"] == rq2x.FEEDBACK_SCOPES
    assert cb["rq2"]["flow_direction"] == rq2x.FLOW_DIRECTION
    assert {k: (set(v["source_types"]), set(v["target_types"])) for k, v in cb["rq2"]["relation_roles"].items()} == \
           {k: (set(a), set(b)) for k, (a, b) in rq2x.RELATION_ROLES.items()}
    assert set(cb["rq2"]["local_feedback_scopes"]) == rq2x.LOCAL_FEEDBACK_SCOPES
    assert cb["rq3"]["evidence_origin"] == rq3x.EVIDENCE_ORIGIN


def test_rc8_freeze_codebook_matches_code() -> None:
    """rc8 freeze (09.11.2026): status and version agree in codebook, code and version file; the RQ3 vocabularies
    of the codebook are the extractor's (D40 values present); claimed_benefits is a cell-guarded RQ2 field (D34)."""
    import json
    from pathlib import Path
    import phase3_extract_rq2_process_instances as rq2x
    import phase3_extract_rq3_field_evolution as rq3x
    from slr_core import CODEBOOK_STATUS
    root = Path(__file__).resolve().parents[1]
    cb = json.loads((root / "protocol" / "CTIpedia_Codebook_v4_0.json").read_text(encoding="utf-8"))
    ver = json.loads((root / "pipeline" / "PIPELINE_VERSION_CURRENT.json").read_text(encoding="utf-8"))
    assert cb["status"] == CODEBOOK_STATUS == ver["codebook_status"] == "frozen"
    assert cb["release_candidate"] == ver["codebook_release_candidate"] == "4.1"
    assert cb["codebook_version"] == "4.1" and "freeze_record_previous" in cb and set(cb["decisions_4_1"]) == {"D42", "D43", "D44", "D45", "D46", "D47"}
    assert (root / cb["freeze_record"]).exists()
    assert cb["rq3"]["research_methods"] == rq3x.METHOD and cb["rq3"]["claimed_shifts"] == rq3x.CLAIMED_SHIFT
    assert {"conceptual_argumentation", "comparative_artifact_analysis", "narrative_review"} <= set(rq3x.METHOD)  # D40, D46
    assert "from_reactive_to_proactive" in rq3x.CLAIMED_SHIFT
    assert "claimed_benefits" in rq2x.RQ2_CELL_GUARDED and set(cb["rq2"]["scope_rules_rc8"]) == {"D35", "D36", "D37", "D38", "D39"}
    assert ver["prompt_versions"]["phase3_rq2"] == rq2x.PROMPT_VERSION and ver["prompt_versions"]["phase3_rq3"] == rq3x.PROMPT_VERSION
    md = (root / "protocol" / "CTIpedia_Codebook_v4_0.md").read_text(encoding="utf-8")
    assert "4.0-rc9" in md and "D40" in md and "D41" in md and "D46" in md and "4.1" in md.split("\n", 3)[2] and "frozen" in md.split("\n", 3)[2]
    # rc9 (D41): RQ2 instance origin in codebook and code
    assert cb["rq2"]["instance_origins"] == rq2x.INSTANCE_ORIGINS == ["own_contribution", "referenced_work", "background_description", "unclear"]


def main() -> None:
    test_m3_m4_m5_m6()
    test_rq2_self_evaluation_and_feedback()
    test_j6_j7_and_ocr()
    test_text_layer_slash_word_pairs()
    test_text_layer_mixed_case_identifiers()
    test_rc2_definition_form_and_other_escape()
    test_rc3_rq1_l7_cases()
    test_rc3_document_abbreviations()
    test_rc3_rq2_learning_loop_requires_integration()
    test_rc3_rq3_abbreviation_and_secondary_study()
    test_rc4_codebook_matches_code()
    test_rc8_freeze_codebook_matches_code()
    print({"status": "PASS", "codebook_version": "4.1", "release_candidate": "4.1", "tests": 12})


if __name__ == "__main__":
    main()
