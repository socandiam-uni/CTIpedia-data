#!/usr/bin/env python3
"""Offline selftest for the model prompts of Phase 1, Phase 2 and Phase 3 (RQ1-RQ3).

Checks:
1. Every field or value name a system prompt mentions exists in that stage's output
   schema, so a prompt cannot ask for a field that was removed or renamed.
2. The input named in each system prompt is exactly what the user message contains,
   and the user message contains nothing else (no instructions, no year, DOI or PDF data).
3. Phase 2 and Phase 3 show atoms in the one format the prompts describe.
4. No prompt repeats what the pipeline does itself: output-format reminders, derived
   fields, pipeline internals, or tasks handled before the model step (year, EX5, EX9).
5. Exclusion codes named in a prompt are the ones its schema allows.
6. Answers that follow the prompts pass the validations at the end of Phase 1 and
   Phase 2 (Phase1MasterRecord, Phase2MasterRecord). A code that contradicts the
   model's own criteria goes to manual review (MANUAL_PENDING), unchanged.
7. A flag the prompt leaves to the review (S1_superseded for EX7) is shown in the
   Phase-2 review workbook, the report and the review guide.
"""
from __future__ import annotations

import json
import re
import sys
import warnings
from argparse import Namespace
from pathlib import Path

warnings.filterwarnings("ignore")
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import phase1_screen_tka_v5_8 as p1  # noqa: E402
import phase2_fulltext_gate_v2_budgeted as p2  # noqa: E402
import phase3_extract_rq1_definitions as rq1  # noqa: E402
import phase3_extract_rq2_process_instances as rq2  # noqa: E402
import phase3_extract_rq3_field_evolution as rq3  # noqa: E402
from phase3_rq_common import build_phase3_packet  # noqa: E402
from slr_core import ATOM_LINE_FORMAT, format_atom_line  # noqa: E402

FAILURES: list[str] = []


def check(cond: bool, msg: str) -> None:
    if not cond:
        FAILURES.append(msg)


def schema_names(node, out: set[str] | None = None) -> set[str]:
    """All property names and enum values of a JSON schema."""
    out = set() if out is None else out
    if isinstance(node, dict):
        for key, value in (node.get("properties") or {}).items():
            out.add(key)
            schema_names(value, out)
        for value in node.get("enum") or []:
            if isinstance(value, str):
                out.add(value)
        for key, value in node.items():
            if key not in {"properties", "enum"}:
                schema_names(value, out)
    elif isinstance(node, list):
        for value in node:
            schema_names(value, out)
    return out


NAME_RE = re.compile(r"(?<![\w<])[A-Za-z][A-Za-z0-9]*(?:_[A-Za-z0-9]+)+(?![\w>])")
EX_RE = re.compile(r"(?<![\w])EX\d(?![\w])")
BANNED_EVERYWHERE = [
    (r"\bjson\b", "output-format reminder (the schema enforces JSON)"),
    (r"\bpython\b", "pipeline internals"),
    (r"\byear\b", "publication year (checked by the formal gate before Phase 1)"),
    (r"\bdoi\b", "DOI (an identifier, not content)"),
    (r"\bpdf\b", "PDF file details"),
    (r"\bEX5\b|\bEX9\b", "EX5/EX9 are decided before the model steps"),
    (r"SLR_DERIVED_TREND", "built later in Phase 4, never model output"),
    (r"\bphase[- ]?1 hints?\b|\bphase1_(decision|priority|include_strength|cti_role|cti_terminology)\b", "Phase-1 hints"),
    (r"track_combination|allowed_evidence_atom_ids|S0_pass|to_phase2|to_phase3", "derived fields"),
]

# --------------------------------------------------------------------------- sample inputs
record = {
    "record_id": "R1", "entry_type": "article", "year": "2019", "doi": "10.1/x", "venue": "Computers & Security",
    "publisher": "Elsevier", "title": "A survey on threat intelligence", "keywords": ["threat intelligence"],
    "abstract": "We survey cyber threat intelligence sharing.", "pdf_path": "x.pdf",
    "source_type": {"publication_type": "journal_article", "source_authority_class": "scholarly"},
}
atoms = [
    {"atom_id": "A0001", "page": 1, "section_hint": "abstract", "text": "Cyber threat intelligence (CTI) is evidence-based knowledge.",
     "rq_hint": "rq1_definition", "support_roles": ["s0", "rq1_definition"], "semantic_query_types": ["rq1_explicit_definition"]},
    {"atom_id": "A0002", "page": 4, "section_hint": "process_lifecycle", "text": "Analysts share indicators through MISP.",
     "rq_hint": "rq2_sharing", "support_roles": ["rq2_sharing"], "semantic_query_types": ["rq2_sharing"]},
    {"atom_id": "A0003", "page": 9, "section_hint": "discussion", "text": "Research on CTI moved from IoCs to LLM-based extraction.",
     "rq_hint": "rq3_trend_mapping", "support_roles": ["rq3_field"], "semantic_query_types": ["rq3_survey_mapping"]},
    {"atom_id": "A0004", "page": None, "section_hint": None, "text": "The authors thank the reviewers.", "support_roles": []},
]
gate_args = Namespace(max_packet_chars=75000, max_atom_chars=1000, max_s0_atoms=18, max_rq1_atoms=22,
                      max_rq2_creation_atoms=12, max_rq2_sharing_atoms=12, max_rq2_usage_atoms=12,
                      max_rq2_feedback_atoms=8, max_rq3_atoms=32, max_general_atoms=10)
packet2, stats2 = p2.build_evidence_packet(record, atoms, gate_args)
p3_packets = {
    track: build_phase3_packet(record, {"R1": atoms}, track=track, max_atoms=100, max_atom_chars=1000)[0]
    for track in ["rq1", "rq2", "rq3"]
}

stages = {
    "phase1": (p1.SYSTEM_PROMPT, p1.build_user_prompt(record), p1.phase1_schema()),
    "phase2": (p2.SYSTEM_PROMPT, p2.build_user_prompt(record, packet2), p2.phase2_schema()),
    "rq1": (rq1.SYSTEM_PROMPT, rq1.build_user_prompt(record, p3_packets["rq1"]), rq1.schema()),
    "rq2": (rq2.SYSTEM_PROMPT, rq2.build_user_prompt(record, p3_packets["rq2"]), rq2.schema()),
    "rq3": (rq3.SYSTEM_PROMPT, rq3.build_user_prompt(record, p3_packets["rq3"]), rq3.schema()),
}



def input_keys(system: str) -> list[str]:
    """The keys listed after 'Input:' up to the first period or the word 'then'/'and evidence'."""
    m = re.search(r"Input: (.+?)(?:\.| from the| then|, then| and evidence)", system)
    if not m:
        return []
    return [k.strip() for k in re.split(r",| and ", m.group(1)) if k.strip()]


def message_keys(user: str) -> list[str]:
    head = user.split("\n\n", 1)[0]
    return [line.split(":", 1)[0] for line in head.splitlines() if ":" in line]


for stage, (system, user, schema) in stages.items():
    names = schema_names(schema) | set(input_keys(system))  # inputs may be named too
    # 1) every field/value name in the system prompt exists in the schema
    for token in sorted(set(NAME_RE.findall(system))):
        for part in token.split("."):
            if "_" in part and part not in names:
                FAILURES.append(f"{stage}: prompt names {part!r}, which is not in the output schema")
    for dotted in re.findall(r"\b([a-z_0-9]+)\.([a-z_0-9]+)\b", system):
        for part in dotted:
            if "_" in part:
                check(part in names, f"{stage}: prompt names {part!r}, which is not in the output schema")
    # 4) no repeated pipeline business in system prompt or user message
    for text, where in [(system, "system prompt"), (user, "user message")]:
        scrubbed = text
        if where == "user message":
            scrubbed = re.sub(r"(?m)^(title|abstract|keywords|venue):.*$", "", text)  # record content may say anything
            scrubbed = re.sub(r"(?m)^\S+ \| p\.\S+ \| section=\S+ :: .*$", "", scrubbed)
        for pattern, why in BANNED_EVERYWHERE:
            check(not re.search(pattern, scrubbed, re.I), f"{stage} {where}: matches {pattern!r} ({why})")
    # 5) exclusion codes named in the prompt are allowed by the schema
    allowed_codes = {v for v in names if re.fullmatch(r"EX\d", v)}
    for code in set(EX_RE.findall(system)):
        check(code in allowed_codes, f"{stage}: prompt names {code}, which its schema does not allow")


# 2) the input the prompt names is exactly what the user message holds
check(input_keys(stages["phase1"][0]) == message_keys(stages["phase1"][1]),
      f"phase1: prompt input {input_keys(stages['phase1'][0])} != message keys {message_keys(stages['phase1'][1])}")
check(input_keys(stages["phase2"][0]) == message_keys(stages["phase2"][1]),
      f"phase2: prompt input {input_keys(stages['phase2'][0])} != message keys {message_keys(stages['phase2'][1])}")
for track in ["rq1", "rq2", "rq3"]:
    check(input_keys(stages[track][0]) == message_keys(stages[track][1]),
          f"{track}: prompt input {input_keys(stages[track][0])} != packet keys {message_keys(stages[track][1])}")
user1 = stages["phase1"][1]
check(all(re.match(r"^[a-z_]+: ", line) for line in user1.splitlines()), "phase1: user message must be key: value lines only")

# 3) atoms appear in one format, the one the prompts describe
line_re = re.compile(r"^\S+ \| p\.(\d+|\?) \| section=\S+ :: .+$")
check(line_re.match(format_atom_line("A1", {"page": 3, "section_hint": "abstract"}, "t")) is not None, "format_atom_line output")
check(format_atom_line("A1", {}, "t") == "A1 | p.? | section=unknown :: t", "format_atom_line defaults")
for stage in ["phase2", "rq1", "rq2", "rq3"]:
    system, user, _ = stages[stage]
    check(ATOM_LINE_FORMAT in system, f"{stage}: prompt does not describe the atom line format")
    atom_lines = [line for line in user.splitlines() if " :: " in line]
    check(bool(atom_lines), f"{stage}: sample message has no atoms")
    for line in atom_lines:
        check(bool(line_re.match(line)), f"{stage}: atom line not in the described format: {line[:80]}")
# Phase-2 group headings name the evidence lists of the schema (or the context group)
support_lists = set(p2.Phase2LLMEvidenceSupport.model_fields)
for heading, _roles, _quota in p2.PACKET_GROUPS:
    parts = [h.strip() for h in heading.split(",")]
    check(parts == ["context"] or all(h in support_lists for h in parts), f"phase2: group heading {heading!r} names no evidence list")
check(f"\nA0002 | " in "\n" + packet2 and "[rq2_sharing_atom_ids]" in packet2, "phase2: packet groups")
# each atom's text appears once; later groups list it after "also:"
text_ids = [line.split(" | ")[0] for line in packet2.splitlines() if " :: " in line]
check(len(text_ids) == len(set(text_ids)), f"phase2: an atom's text appears more than once: {text_ids}")
check("[rq1_atom_ids]\nalso: A0001" in packet2, "phase2: A0001 (s0 and rq1) must be listed under rq1 after also:")
for line in packet2.splitlines():
    if line.startswith("also: "):
        for aid in line[6:].split(", "):
            check(aid in text_ids and packet2.index(f"\n{aid} | ") < packet2.index(line), f"phase2: also-ID {aid} has no text line above it")
check("[context]" in packet2 and "A0004 | p.? | section=unknown :: " in packet2, "phase2: context atoms")

# The Phase-2 model may choose only codes it can judge from the full text; imports accept all.
gate_codes = p2.phase2_schema()["$defs"]["Phase2LLMRequestJudgment"]["properties"]["exclude_code"]["anyOf"][0]["enum"]
check(set(gate_codes) == {"EX1", "EX2", "EX3", "EX4", "EX8"}, f"phase2: model exclusion codes {gate_codes}")
check(set(p2.CODE_IMPLIES_FALSE) == set(gate_codes) - {"EX8"}, "phase2: every hard code the model may send must name the criterion it makes false")
# RQ3: the model gives dimensions and the CTI link; the codebook rule derives the rest.
from pipeline_contracts import RQ3_DERIVED_FIELDS  # noqa: E402
gate_props = p2.phase2_schema()["$defs"]["Phase2LLMRequestJudgment"]["properties"]
check(not set(RQ3_DERIVED_FIELDS) & set(gate_props), f"phase2: derived RQ3 fields in the model schema: {sorted(set(RQ3_DERIVED_FIELDS) & set(gate_props))}")
check({"rq3_field_dimensions_detected", "rq3_cti_field_link"} <= set(gate_props), "phase2: the model must give rq3_field_dimensions_detected and rq3_cti_field_link")

# 6) answers that follow the prompt pass the validations at the end of each phase -----------------
from slr_models import Phase1MasterRecord, Phase1Screening, Phase2MasterRecord  # noqa: E402

for field, limit in p1.EVIDENCE_LIMITS.items():
    max_len = next((m.max_length for m in Phase1Screening.model_fields[field].metadata if hasattr(m, "max_length")), None)
    check(max_len == limit, f"phase1: {field} limit {limit} differs from Phase1Screening max_length {max_len}")

p1_answer = {
    "record_id": "R1",
    "screening": {"S1_cyber_context": "explicit", "S2_cti_signal": "explicit_cti", "S3_cti_centrality_tka": "core",
                  "S5_study_nature_guess": "review", "S6_secondary_study_guess": True,
                  "S8_standards_format_flag": False, "decision": "include_candidate", "exclude_code": None, "confidence": "HIGH",
                  "evidence_title": ["A survey on threat intelligence", "threat intelligence"],  # one too many (second coder)
                  "evidence_keywords": ["threat intelligence"], "evidence_abstract": ["We survey cyber threat intelligence sharing."]},
    "routing": {"phase2_priority": "high", "manual_review_needed": False, "manual_review_reason": [], "include_strength": "clear"},
    "rq_hint": {"rq1_definition_hint": "possible", "rq2_process_hint": "likely", "rq3_trends_hint": "likely"},
    "cti_role": {"role": "central_object", "terminology": "exact_cti"},
    "granularity": {"analytical_unit": "paper_or_article", "container_issue": "none", "requires_chapter_level_screening": False, "parent_child_action": "none"},
    "soft_exclusion_pressure": [], "phase1_evidence_sufficiency": "strong",
}
p1_result, p1_warnings = p1.enforce_phase1_guardrails(json.loads(json.dumps(p1_answer)), record)
check(p1_result["screening"]["evidence_title"] == ["A survey on threat intelligence"], "phase1: evidence lists are cut to the schema limits")
check(not p1.validate_phase1_result(p1_result), f"phase1: validate_phase1_result {p1.validate_phase1_result(p1_result)}")
try:
    Phase1MasterRecord.model_validate({**record, **p1_result})
except Exception as exc:  # noqa: BLE001
    FAILURES.append(f"phase1: Phase1MasterRecord rejects a prompt-conforming answer: {exc}")

# S7 (protocol S2, hidden CTI) is derived: CTI work whose title does not name CTI.
for title, expected in [("Sharing indicators of compromise across sectors", True), ("A survey on threat intelligence sharing", False)]:
    s7, _ = p1.enforce_phase1_guardrails(json.loads(json.dumps(p1_answer)), {**record, "title": title})
    check(s7["screening"]["S7_hidden_cti_flag"] is expected, f"phase1: S7_hidden_cti_flag for title {title!r} should be {expected}")

base2 = {**record, "phase2_packet": {"evidence_atoms_by_id": stats2["evidence_atoms_by_id"]}}


def gate_answer(exclude_code=None, i=(True, True, True)):
    return {"record_id": "R1", "fulltext_gate": {
        "I0_cyber_context": i[0], "I1_cti_centrality": i[1], "I2_scholarliness": i[2],
        "S1_superseded": False, "S2_hidden_cti": False, "S3_standards_formats": True, "S4_secondary_study": True,
        "rq1_definition_substance": "eligible", "rq2_process_substance": "eligible",
        "rq2_creation_signal": False, "rq2_sharing_signal": True, "rq2_usage_signal": False, "rq2_feedback_signal": False,
        "rq2_structural_elements_detected": ["mechanism"],
        "rq1_gate_level": "deep_A1", "rq2_gate_level": "deep_A2", "rq3_field_dimensions_detected": ["temporal_evolution", "technology_shift"],
        "rq3_cti_field_link": "cti_field_evolution",
        "evidence_support": {"s0_atom_ids": ["A0001"], "exclusion_atom_ids": [], "rq1_atom_ids": ["A0001"], "rq2_creation_atom_ids": [],
                             "rq2_sharing_atom_ids": ["A0002"], "rq2_usage_atom_ids": [], "rq2_feedback_atom_ids": [], "rq3_atom_ids": ["A0003"]},
        "exclude_code": exclude_code, "confidence": "HIGH", "notes": None}}


# EX7 is no longer a model code but can come from older or edited responses; the import accepts every code.
for code, i, routes in [(None, (True, True, True), ["A1", "A2", "B"]), ("EX3", (True, True, True), []), ("EX7", (True, True, True), []),
                        ("EX8", (True, True, True), ["B"]), (None, (True, False, True), [])]:
    try:
        merged = p2._merge_result(json.loads(json.dumps(base2)), gate_answer(code, i), "test-model", "auto")
        Phase2MasterRecord.model_validate(merged)
        check(merged["routing"]["analytic_routes"] == routes, f"phase2: code={code} I={i} routes {merged['routing']['analytic_routes']} != {routes}")
        if code in {"EX3", "EX7"}:
            gate3 = merged["fulltext_gate"]
            check(gate3["I1_cti_centrality"] is True and gate3["exclude_code"] is None and gate3["judgment_conflict"]
                  and merged["routing"]["disposition"] == "MANUAL_PENDING" and merged["model_output_raw"]["fulltext_gate"]["exclude_code"] == code,
                  f"phase2: {code} with I0-I2 true must keep both judgments and go to manual review, not be excluded or abort the import")
    except Exception as exc:  # noqa: BLE001
        FAILURES.append(f"phase2: answer code={code} I={i} does not pass the phase validations: {exc}")

# 7) what the prompt leaves to the review reaches the reviewer ------------------------------------
# EX7 is not a model code; the model flags S1_superseded and the reviewer excludes with reason EX7.
import inspect  # noqa: E402

import review_guides  # noqa: E402

check("'fulltext_gate.S1_superseded'" in inspect.getsource(p2.export_master), "phase2: S1_superseded missing from the Phase-2 report")
for runner in ("RUN_CTIpedia_30_ONECLICK_EX569.ps1", "RUN_CTIpedia_FULL_ONECLICK_EX569.ps1"):
    review_create = next((line for line in (HERE / runner).read_text(encoding="ascii").splitlines()
                          if '"--context-field","fulltext_gate.S0_pass"' in line), "")
    check('"fulltext_gate.S1_superseded"' in review_create, f"phase2: {runner} does not show S1_superseded in the Phase-2 review workbook")
    # Codebook v4.0-rc3: protocol S4 (secondary studies enter A1 only with their own definition) is checked in the review.
    check('"fulltext_gate.S4_secondary_study"' in review_create and '"fulltext_gate.rq1_gate_level"' in review_create,
          f"phase2: {runner} does not show S4_secondary_study and rq1_gate_level in the Phase-2 review workbook")
check("EX7" in review_guides.column_description("fulltext_gate__S1_superseded"), "phase2: review guide does not explain S1_superseded")
check(any("S1_superseded" in q for q in review_guides.STEP_GUIDES["phase2_gate_master"]["questions"]), "phase2: Phase-2 review questions do not ask about S1_superseded")
check("SoK" in review_guides.column_description("fulltext_gate__S4_secondary_study"), "phase2: review guide does not explain S4_secondary_study")
check(any("S4_secondary_study" in q for q in review_guides.STEP_GUIDES["phase2_gate_master"]["questions"]), "phase2: Phase-2 review questions do not ask about S4")
check("SoK" in p2.SYSTEM_PROMPT and "typology" in p2.SYSTEM_PROMPT, "phase2: prompt lacks the rc3 S4/SoK and level-typology rules")
check("A10_actionability" in rq1.SYSTEM_PROMPT.split("cell_evidence:", 1)[-1], "rq1: prompt does not require cell evidence for A10/A11")
check("copy the name unchanged" in rq2.SYSTEM_PROMPT, "rq2: prompt does not require identical node names across relations")

if FAILURES:
    print("PROMPT SELFTEST: FAIL")
    for f in FAILURES:
        print(" -", f)
    raise SystemExit(1)
print(json.dumps({
    "status": "PASS",
    "prompts": {stage: {"system_chars": len(system), "sample_user_chars": len(user)} for stage, (system, user, _) in stages.items()},
}, indent=2))
