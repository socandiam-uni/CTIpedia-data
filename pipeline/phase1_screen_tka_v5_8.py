#!/usr/bin/env python3
from __future__ import annotations

import argparse
import functools
import json
import re
from pathlib import Path
from typing import Any

from slr_core import (
    PHASE1_ENUMS,
    split_sentences,
    build_batch_jsonl,
    build_pipeline_meta,
    build_openai_responses_request,
    extract_text_from_openai_response,
    call_openai,
    ensure_dir,
    load_api_key,
    load_records,
    parse_model_json_file,
    save_json,
    save_jsonl,
    sleep_between_requests,
    validate_enums,
    PHASE1_SOURCE_TYPE_ENUMS,
    PHASE1_SOURCE_AUTHORITY_CLASSES,
    classify_phase1_source_type,
    write_xlsx,
    combo_list,
    combo_match,
    contains_any,
    join_examples,
    matched_terms,
    phase1_screen_terms,
    prompt_examples,
    remove_terms,
    term_list,
)

# -----------------------------------------------------------------------------
# Phase 1 update_v5.8: recall-protective TKA screen with deterministic
# metadata/abstract spans, semantic screening scores, and source-type guardrails.
# Full-text evidence windows/atoms remain Phase 2 only.
# -----------------------------------------------------------------------------

ROUTING_ENUMS = {
    "phase2_priority": ["high", "medium", "low"],
}

RQ_HINT_ENUMS = {
    "rq_value": ["likely", "possible", "unlikely", "none"],
}

CTI_ROLE_ENUMS = {
    "role": [
        "central_object",
        "substantial_component",
        "process_or_sharing_focus",
        "standard_or_format_focus",
        "data_source_only",
        "background_only",
        "none",
    ],
    "terminology": [
        "exact_cti",
        "threat_intelligence",
        "cyber_intelligence",
        "security_intelligence",
        "functional_cti_without_term",
        "none",
    ],
}

SOFT_EXCLUSION_PRESSURE = [
    "possible_EX2_no_cti_context",
    "possible_EX3_pure_tech_or_adjacent_security",
    "possible_EX4_non_scholarly",
    "possible_EX8_low_extractability",
]

EVIDENCE_SUFFICIENCY = ["strong", "moderate", "weak"]

PHASE1_ENUMS_V3 = dict(PHASE1_ENUMS)
PHASE1_ENUMS_V3["S5_study_nature_guess"] = [
    "empirical",
    "conceptual",
    "review",
    "design_science",
    "standard_spec",
    "mapping",
    "comparative_study",
    "measurement_study",
    "other",
    "unclear",
]

MANUAL_REVIEW_REASON = [
    "cross_domain",
    "ambiguous_terminology",
    "unclear_cti_centrality",
    "possible_core_cti",
    "possible_rq1_definition",
    "standard_or_format",
    "secondary_study",
    "priority_conflict",
    "low_priority_spot_check",
]

INCLUDE_STRENGTH = ["clear", "plausible", "weak", "none"]

GRANULARITY_ENUMS = {
    "analytical_unit": [
        "paper_or_article",
        "book_chapter",
        "container_only",
        "ambiguous",
    ],
    "container_issue": [
        "none",
        "possible_edited_volume",
        "possible_proceedings_volume",
        "possible_handbook",
        "possible_book_chapter",
        "unclear",
    ],
    "parent_child_action": [
        "none",
        "code_current_record_as_chapter",
        "split_parent_into_child_records",
        "locate_child_chapters",
        "manual_check",
    ],
}


SOURCE_TYPE_ENUMS = PHASE1_SOURCE_TYPE_ENUMS
SOURCE_AUTHORITY_CLASS = PHASE1_SOURCE_AUTHORITY_CLASSES

PHASE1_SCORE_KEYS = [
    "rq1_definition_score",
    "rq2_process_score",
    "rq3_mapping_score",
    "cti_centrality_score",
    "data_source_only_score",
    "background_only_score",
    "pure_tech_score",
]



# -----------------------------------------------------------------------------
# Deterministic gates and screening scores
# -----------------------------------------------------------------------------
# All word lists (cyber anchors, CTI vocabulary, non-cyber domains, screening
# groups) live in term_lists.json and are read through slr_core. The prompt only
# names a few examples; term_lists_selftest.py checks that they are in the lists.
# Design principle (v5.8.1):
# - broad words such as "threat", "security", "risk", "intelligence" are NOT enough alone.
# - broad words only protect against EX1 when combined with a cyber anchor.
# - EX1 is a hard exclude; therefore all gate lists are deliberately recall-protective.

# v5.9: one system prompt with input, rules and field definitions; the user message
# holds only the record. Year and DOI are no longer sent (the formal year gate runs
# before Phase 1). S4_document_scholarliness and routing.to_phase2 are no longer
# model output: guardrails always set them from source_type and the decision.
# v5.10: S7_hidden_cti_flag follows protocol S2 (CTI work, but the title does not name
# CTI) and is derived from the title and the model's S2/S3; the stricter "no CTI term
# anywhere" stays in cti_role.terminology=functional_cti_without_term.
PROMPT_VERSION = "phase1_v5_10"
# Codebook v4.1 (19.11.2026, D44): deterministic rules after the model answer; the prompt and schema are unchanged.
GUARDRAIL_VERSION = "phase1_guardrails_v4_1_title_only"
SCHEMA_NAME = "phase1_screen_tka_v5_10"
PROMPT_CACHE_KEY = "cti_slr_phase1_v5_10"

# Evidence limits: stated in the prompt, set as maxItems in the schema, applied by the
# guardrail (the second coder's schema has no maxItems) and checked by Phase1Screening.
EVIDENCE_LIMITS = {"evidence_title": 1, "evidence_keywords": 5, "evidence_abstract": 4}

SYSTEM_PROMPT = f"""You screen one bibliographic record for a systematic literature review on Cyber Threat Intelligence (CTI). The screen uses title, keywords and abstract and decides which records go on to full-text screening. Records in doubt go on; only records without any cyber or CTI relation are excluded.

Input: record_id, entry_type, venue, publisher, title, keywords, abstract. Judge the content only from title, keywords and abstract; entry_type, venue and publisher only show what kind of publication it is. Do not use outside knowledge about the paper, its authors or its venue.

Definitions
- Cyber context, rated in S1_cyber_context: an explicit cyber or information-security anchor such as {join_examples(prompt_examples("cyber_anchors"))}. Security, threat, intelligence, risk, military or governance alone are no anchor, nor are food, health, environmental, economic or physical security.
- CTI meaning, rated in S2_cti_signal (S3_cti_centrality_tka: how central it is): cyber threat intelligence, threat intelligence or cyber intelligence in a cyber context, or CTI work without the term (sharing of indicators or TTPs, representation or exchange of threat data). The acronym CTI counts only when it is expanded as Cyber Threat Intelligence or used together with cyber or threat-intelligence context.

Decision
- exclude with exclude_code=EX1: no cyber context and no CTI meaning, including records where CTI is unexplained or stands for something else outside cyber security. Exclude only with confidence=HIGH.
- include_candidate: CTI, CTI sharing, a CTI standard or a CTI process is clearly the main object. A title without abstract and keywords is at most maybe_fulltext with phase2_priority=medium.
- maybe_fulltext: all other records, including mixed, weak or insufficient evidence. A cyber record in which CTI stands for something else gets phase2_priority=low and possible_EX3_pure_tech_or_adjacent_security.
- exclude_code is null unless the decision is exclude. Other exclusion reasons are decided after full-text screening; record them only as soft_exclusion_pressure: possible_EX2_no_cti_context (CTI only as a buzzword), possible_EX3_pure_tech_or_adjacent_security (security technology without CTI), possible_EX4_non_scholarly (editorial, news, tutorial, marketing), possible_EX8_low_extractability (too little substance to extract).

Fields
- record_id: copy it unchanged.
- S6_secondary_study_guess: survey, review or mapping study.
- cti_role.terminology: the CTI term the record uses; functional_cti_without_term for CTI work (e.g. sharing of indicators or TTPs) without any CTI, threat-intelligence or cyber-intelligence term.
- S8_standards_format_flag: a CTI standard, format or platform such as {join_examples(prompt_examples("cti_standards"))} is a topic.
- cti_role.role: data_source_only = CTI only serves as input data for another task (then phase2_priority=low, include_strength=weak and every rq hint at most unlikely); background_only = CTI is only mentioned as context.
- phase2_priority: high = CTI clearly central; medium = substantial, cross-domain or broader-security CTI; low = data-source-only, background, weak or adjacent CTI, and every excluded record.
- include_strength: how strong the record is as a CTI candidate.
- manual_review_needed: true only when a human must check before the decision or priority can be trusted; manual_review_reason lists why, else [].
- rq_hint: what title, keywords and abstract signal for the three research questions; none for all three when the record is excluded.
  rq1_definition_hint (how CTI is defined, conceptualized or delimited): likely only with an explicit definition, conceptualization, taxonomy or ontology of CTI itself, or a "what is CTI" signal; possible with some conceptual framing; unlikely when CTI sharing, process or governance is treated without definitional framing.
  rq2_process_hint (CTI as a process): creation, collection, analysis, production, sharing, dissemination, usage, actionability, actors, artifacts, feedback or lifecycle of CTI.
  rq3_trends_hint (how the CTI field evolves): CTI surveys, reviews, mapping or longitudinal studies, research trends, method overviews, AI/ML/LLM in CTI. Generic cyber-security trends without CTI are unlikely.
- granularity: paper_or_article = one paper (container_issue=none, requires_chapter_level_screening=false, parent_child_action=none); book_chapter = one chapter of a book (parent_child_action=code_current_record_as_chapter); container_only = a whole edited volume, proceedings volume, handbook or book (requires_chapter_level_screening=true, parent_child_action=split_parent_into_child_records or locate_child_chapters); ambiguous = unclear (parent_child_action=manual_check).
- evidence_title, evidence_keywords, evidence_abstract: exact substrings of title, keywords and abstract that support the decision; at most {EVIDENCE_LIMITS["evidence_title"]}, {EVIDENCE_LIMITS["evidence_keywords"]} and {EVIDENCE_LIMITS["evidence_abstract"]} items; [] if none fits.
- phase1_evidence_sufficiency: how well title, keywords and abstract support the CTI role and priority, not paper quality.
- confidence: confidence in this screening result."""


def phase1_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "record_id": {"type": "string"},
            "screening": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "S1_cyber_context": {"type": "string", "enum": PHASE1_ENUMS_V3["S1_cyber_context"]},
                    "S2_cti_signal": {"type": "string", "enum": PHASE1_ENUMS_V3["S2_cti_signal"]},
                    "S3_cti_centrality_tka": {"type": "string", "enum": PHASE1_ENUMS_V3["S3_cti_centrality_tka"]},
                    "S5_study_nature_guess": {"type": "string", "enum": PHASE1_ENUMS_V3["S5_study_nature_guess"]},
                    "S6_secondary_study_guess": {"type": "boolean"},
                    "S8_standards_format_flag": {"type": "boolean"},
                    "decision": {"type": "string", "enum": PHASE1_ENUMS_V3["decision"]},
                    "exclude_code": {"type": ["string", "null"], "enum": ["EX1", None]},
                    "confidence": {"type": "string", "enum": PHASE1_ENUMS_V3["confidence"]},
                    "evidence_title": {"type": "array", "maxItems": EVIDENCE_LIMITS["evidence_title"], "items": {"type": "string"}},
                    "evidence_keywords": {"type": "array", "maxItems": EVIDENCE_LIMITS["evidence_keywords"], "items": {"type": "string"}},
                    "evidence_abstract": {"type": "array", "maxItems": EVIDENCE_LIMITS["evidence_abstract"], "items": {"type": "string"}},
                },
                "required": [
                    "S1_cyber_context", "S2_cti_signal", "S3_cti_centrality_tka", "S5_study_nature_guess",
                    "S6_secondary_study_guess", "S8_standards_format_flag",
                    "decision", "exclude_code", "confidence",
                    "evidence_title", "evidence_keywords", "evidence_abstract",
                ],
            },
            "routing": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "phase2_priority": {"type": "string", "enum": ROUTING_ENUMS["phase2_priority"]},
                    "manual_review_needed": {"type": "boolean"},
                    "manual_review_reason": {"type": "array", "maxItems": 3, "items": {"type": "string", "enum": MANUAL_REVIEW_REASON}},
                    "include_strength": {"type": "string", "enum": INCLUDE_STRENGTH},
                },
                "required": ["phase2_priority", "manual_review_needed", "manual_review_reason", "include_strength"],
            },
            "rq_hint": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "rq1_definition_hint": {"type": "string", "enum": RQ_HINT_ENUMS["rq_value"]},
                    "rq2_process_hint": {"type": "string", "enum": RQ_HINT_ENUMS["rq_value"]},
                    "rq3_trends_hint": {"type": "string", "enum": RQ_HINT_ENUMS["rq_value"]},
                },
                "required": ["rq1_definition_hint", "rq2_process_hint", "rq3_trends_hint"],
            },
            "cti_role": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "role": {"type": "string", "enum": CTI_ROLE_ENUMS["role"]},
                    "terminology": {"type": "string", "enum": CTI_ROLE_ENUMS["terminology"]},
                },
                "required": ["role", "terminology"],
            },
            "granularity": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "analytical_unit": {"type": "string", "enum": GRANULARITY_ENUMS["analytical_unit"]},
                    "container_issue": {"type": "string", "enum": GRANULARITY_ENUMS["container_issue"]},
                    "requires_chapter_level_screening": {"type": "boolean"},
                    "parent_child_action": {"type": "string", "enum": GRANULARITY_ENUMS["parent_child_action"]},
                },
                "required": [
                    "analytical_unit",
                    "container_issue",
                    "requires_chapter_level_screening",
                    "parent_child_action",
                ],
            },
            "soft_exclusion_pressure": {
                "type": "array",
                "maxItems": 3,
                "items": {"type": "string", "enum": SOFT_EXCLUSION_PRESSURE},
            },
            "phase1_evidence_sufficiency": {"type": "string", "enum": EVIDENCE_SUFFICIENCY},
        },
        "required": [
            "record_id", "screening", "routing", "rq_hint", "cti_role", "granularity",
            "soft_exclusion_pressure", "phase1_evidence_sufficiency",
        ],
    }


# The user message holds only the record. The abstract stays last: the import basis
# check (load_records_from_batch_input_jsonl) reads it up to the end of the message.
USER_TEMPLATE = """record_id: {record_id}
entry_type: {entry_type}
venue: {venue}
publisher: {publisher}
title: {title}
keywords: {keywords}
abstract: {abstract}"""


def build_user_prompt(record: dict[str, Any]) -> str:
    return USER_TEMPLATE.format(
        record_id=record["record_id"],
        entry_type=record.get("entry_type") or "",
        venue=record.get("venue") or "",
        publisher=record.get("publisher") or "",
        title=record.get("title") or "",
        keywords="; ".join(record.get("keywords") or []),
        abstract=record.get("abstract") or "",
    )


def _assert_formal_year_gate_pass(records: list[dict[str, Any]]) -> None:
    bad = []
    for record in records:
        meta = record.get("formal_metadata") or {}
        status = meta.get("formal_eligibility_status")
        if status != "PASS":
            bad.append((record.get("record_id"), status, meta.get("year_verified"), meta.get("year_raw")))
    if bad:
        raise ValueError(
            "Phase-1 API export requires formal_metadata.formal_eligibility_status=PASS for every record. "
            "Run formal_metadata_gate.py first and resolve MANUAL_REVIEW_YEAR cases. "
            f"invalid_count={len(bad)} sample={bad[:20]}"
        )


def export_requests(records: list[dict[str, Any]], output_dir: Path, model: str, service_tier: str, max_output_tokens: int = 1600) -> list[tuple[str, dict[str, Any]]]:
    _assert_formal_year_gate_pass(records)
    prompts_dir = ensure_dir(output_dir / "prompts")
    requests_dir = ensure_dir(output_dir / "api_requests")
    batch_entries: list[tuple[str, dict[str, Any]]] = []
    schema = phase1_schema()
    for record in records:
        rid = record["record_id"]
        user_prompt = build_user_prompt(record)
        body = build_openai_responses_request(
            system_prompt=SYSTEM_PROMPT,
            user_prompt=user_prompt,
            schema_name=SCHEMA_NAME,
            schema=schema,
            model=model,
            max_output_tokens=max_output_tokens,
            service_tier=(None if service_tier == "auto" else service_tier),
            prompt_cache_key=PROMPT_CACHE_KEY,
        )
        prompt_path = prompts_dir / f"prompt_{rid}.txt"
        req_path = requests_dir / f"request_{rid}.json"
        prompt_path.write_text(f"SYSTEM\n{'='*70}\n{SYSTEM_PROMPT}\n\nUSER\n{'='*70}\n{user_prompt}\n", encoding="utf-8")
        save_json(req_path, body)
        batch_entries.append((rid, body))
    return batch_entries


def _append_note(screening: dict[str, Any], note: str) -> None:
    existing = screening.get("notes")
    if existing:
        screening["notes"] = f"{existing} | {note}"
    else:
        screening["notes"] = note


def _default_routing_for_decision(decision: str | None) -> dict[str, Any]:
    return {
        "to_phase2": decision in {"include_candidate", "maybe_fulltext"},
        "phase2_priority": "high" if decision == "include_candidate" else ("low" if decision == "exclude" else "medium"),
        "manual_review_needed": decision == "maybe_fulltext",
        "manual_review_reason": ["unclear_cti_centrality"] if decision == "maybe_fulltext" else [],
        "include_strength": "clear" if decision == "include_candidate" else ("none" if decision == "exclude" else "plausible"),
    }



def _default_granularity() -> dict[str, Any]:
    return {
        "analytical_unit": "paper_or_article",
        "container_issue": "none",
        "requires_chapter_level_screening": False,
        "parent_child_action": "none",
    }


def _default_source_type() -> dict[str, Any]:
    return {
        "publication_type": "unknown",
        "peer_review_status": "unclear",
        "evidence_tier": "unknown",
        "source_type_confidence": "LOW",
        "source_type_evidence": [],
        "source_type_notes": "No reliable source-type signal available from Phase-1 metadata.",
        "source_authority_class": "unknown",
        "needs_authority_review": True,
    }



def _norm_for_match(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip().casefold()


def _is_exact_substring(snippet: Any, source_text: Any) -> bool:
    snip = _norm_for_match(snippet)
    source = _norm_for_match(source_text)
    return bool(snip) and snip in source


def _keywords_text(record_context: dict[str, Any] | None) -> str:
    if not record_context:
        return ""
    keywords = record_context.get("keywords") or ""
    if isinstance(keywords, list):
        return "; ".join(str(k) for k in keywords if k)
    return str(keywords or "")


def _filter_exact_list(values: Any, source_text: str) -> tuple[list[str], int]:
    if not isinstance(values, list):
        return [], 0
    kept: list[str] = []
    removed = 0
    for value in values:
        if isinstance(value, str) and _is_exact_substring(value, source_text):
            if value not in kept:
                kept.append(value)
        else:
            removed += 1
    return kept, removed


def _enforce_exact_evidence(result: dict[str, Any], record_context: dict[str, Any] | None, warnings: list[str]) -> None:
    screening = result.get("screening") or {}
    if not record_context:
        warnings.append("No record context available; exact evidence validation skipped.")
    else:
        sources = {
            "evidence_title": record_context.get("title") or "",
            "evidence_keywords": _keywords_text(record_context),
            "evidence_abstract": record_context.get("abstract") or "",
        }
        for field, source in sources.items():
            kept, removed = _filter_exact_list(screening.get(field), source)
            screening[field] = kept
            if removed:
                warnings.append(f"Removed {removed} hallucinated/non-exact screening.{field} snippet(s).")
    for field, limit in EVIDENCE_LIMITS.items():
        values = screening.get(field) if isinstance(screening.get(field), list) else []
        if len(values) > limit:
            warnings.append(f"screening.{field} cut to the first {limit} of {len(values)} snippets.")
        screening[field] = values[:limit]
    result["screening"] = screening


def _split_abstract_sentences(text: Any) -> list[str]:
    clean = re.sub(r"\s+", " ", str(text or "")).strip()
    if not clean:
        return []
    parts = split_sentences(clean)  # shared rule (slr_core): no break after "et al.", "e.g.", initials
    out: list[str] = []
    for part in parts:
        p = part.strip()
        if len(p) >= 30:
            out.append(p)
    return out[:80]


def _record_tka_units(record_context: dict[str, Any] | None) -> list[dict[str, Any]]:
    if not record_context:
        return []
    units: list[dict[str, Any]] = []
    title = re.sub(r"\s+", " ", str(record_context.get("title") or "")).strip()
    if title:
        units.append({"source": "title", "text": title})
    keywords = record_context.get("keywords") or []
    if isinstance(keywords, list):
        for kw in keywords:
            txt = re.sub(r"\s+", " ", str(kw or "")).strip()
            if txt:
                units.append({"source": "keywords", "text": txt})
    else:
        for kw in re.split(r"\s*;\s*", str(keywords or "")):
            txt = re.sub(r"\s+", " ", kw).strip()
            if txt:
                units.append({"source": "keywords", "text": txt})
    for sent in _split_abstract_sentences(record_context.get("abstract") or ""):
        units.append({"source": "abstract", "text": sent})
    return units


def _matched_terms(text: str, terms: list[str]) -> list[str]:
    return matched_terms(text, terms)


def _span_role_for_group(group: str) -> str:
    return {
        "rq1_definition_score": "positive_rq1_definition_signal",
        "rq2_process_score": "positive_rq2_process_signal",
        "rq3_mapping_score": "positive_rq3_mapping_signal",
        "cti_centrality_score": "positive_cti_centrality_signal",
        "data_source_only_score": "caution_data_source_only_signal",
        "background_only_score": "caution_background_only_signal",
        "pure_tech_score": "caution_pure_tech_signal",
    }.get(group, "screening_signal")


def _rq_hint_for_group(group: str) -> list[str]:
    if group.startswith("rq1"):
        return ["rq1"]
    if group.startswith("rq2"):
        return ["rq2"]
    if group.startswith("rq3"):
        return ["rq3"]
    if group == "cti_centrality_score":
        return ["rq1", "rq2", "rq3"]
    return ["exclusion_audit"]


def _build_phase1_screening_spans(record_context: dict[str, Any] | None, max_spans: int = 16) -> list[dict[str, Any]]:
    spans: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    for unit in _record_tka_units(record_context):
        unit_text = unit.get("text") or ""
        for group, terms in phase1_screen_terms().items():
            mt = _matched_terms(unit_text, terms)
            if group == "cti_centrality_score" and not _has_cti_meaning_gate(record_context):
                acronyms = set(term_list("cti_acronyms"))
                mt = [x for x in mt if x not in acronyms]
            if not mt:
                continue
            key = (unit.get("source") or "unknown", unit_text, group)
            if key in seen:
                continue
            seen.add(key)
            spans.append({
                "span_id": f"P1S{len(spans)+1:03d}",
                "source": unit.get("source") or "unknown",
                "text": unit_text,
                "matched_terms": mt[:10],
                "rq_hint": _rq_hint_for_group(group),
                "screening_role": _span_role_for_group(group),
            })
            if len(spans) >= max_spans:
                return spans
    return spans


def _weighted_units_text(record_context: dict[str, Any] | None) -> list[tuple[str, str, float]]:
    units = []
    for unit in _record_tka_units(record_context):
        src = unit.get("source") or "unknown"
        w = 2.0 if src == "title" else (1.5 if src == "keywords" else 1.0)
        units.append((src, unit.get("text") or "", w))
    return units


def _score_term_group(record_context: dict[str, Any] | None, terms: list[str]) -> tuple[float, list[str]]:
    raw = 0.0
    matched: list[str] = []
    for _src, txt, weight in _weighted_units_text(record_context):
        mt = _matched_terms(txt, terms)
        if mt:
            raw += weight * min(3.0, len(mt))
            for t in mt:
                if t not in matched:
                    matched.append(t)
    # 6.0 is reached by strong title/keyword + abstract support; cap at 1.0.
    return round(min(1.0, raw / 6.0), 4), matched[:15]


def _build_phase1_semantic_scores(record_context: dict[str, Any] | None) -> dict[str, Any]:
    scores: dict[str, Any] = {}
    matched_terms_by_score: dict[str, list[str]] = {}
    for key, terms in phase1_screen_terms().items():
        score, matched = _score_term_group(record_context, terms)
        scores[key] = score
        matched_terms_by_score[key] = matched
    # CTI centrality should protect RQ hints: RQ hints without CTI signal are weaker.
    cti = float(scores.get("cti_centrality_score") or 0.0)
    # v5.8.1: bare CTI acronyms do not create CTI centrality by themselves.
    if _has_bare_cti_token(record_context) and not _has_cti_meaning_gate(record_context):
        scores["cti_centrality_score"] = min(float(scores.get("cti_centrality_score") or 0.0), 0.10)
        cti = float(scores.get("cti_centrality_score") or 0.0)
    if not _has_cyber_positive_gate(record_context) and not _has_cti_positive_gate(record_context):
        for k in ["rq1_definition_score", "rq2_process_score", "rq3_mapping_score"]:
            scores[k] = min(float(scores.get(k) or 0.0), 0.15)
    for key in ["rq1_definition_score", "rq2_process_score", "rq3_mapping_score"]:
        if cti < 0.12 and scores.get(key, 0.0) > 0.35:
            scores[key] = round(float(scores[key]) * 0.65, 4)
    scores["matched_terms_by_score"] = matched_terms_by_score
    scores["score_basis"] = "deterministic_title_keywords_abstract_lexical_semantic_screening_v5_8_1_strict_domain_acronym_guardrails"
    return scores


def _source_authority_from_source_type(source_type: dict[str, Any]) -> tuple[str, bool]:
    pub = source_type.get("publication_type")
    tier = source_type.get("evidence_tier")
    conf = source_type.get("source_type_confidence")
    if pub in {"journal_article", "conference_paper", "workshop_paper"} and tier == "tier1_peer_reviewed":
        return "scholarly", False
    if pub in {"book_chapter", "edited_volume", "thesis"} or tier == "tier2_scholarly_unclear":
        return "scholarly_unclear", True
    if tier == "tier3_authoritative_grey" and pub in {"standard_spec", "report", "whitepaper"}:
        return "primary_authoritative_grey_candidate", True
    if pub in {"news_blog", "vendor_marketing"} or tier == "tier5_non_scholarly":
        return "non_authoritative_or_marketing", True
    if pub == "dataset":
        return "dataset_or_artifact", True
    if pub in {"preprint", "working_paper"}:
        return "scholarly_unclear", True
    return "unknown", conf != "HIGH"


def _augment_source_type_authority(source_type: dict[str, Any]) -> dict[str, Any]:
    authority_class, needs_review = _source_authority_from_source_type(source_type)
    source_type["source_authority_class"] = authority_class
    source_type["needs_authority_review"] = bool(needs_review)
    return source_type


def _attach_phase1_deterministic_features(result: dict[str, Any], record_context: dict[str, Any] | None, warnings: list[str]) -> None:
    scores = _build_phase1_semantic_scores(record_context)
    spans = _build_phase1_screening_spans(record_context)
    result["phase1_semantic_scores"] = scores
    result["phase1_screening_spans"] = spans
    result["phase1_guardrails"] = {
        "hard_exclude_allowed": ["EX1"],
        "soft_exclusion_only": ["possible_EX2_no_cti_context", "possible_EX3_pure_tech_or_adjacent_security", "possible_EX4_non_scholarly", "possible_EX8_low_extractability"],
        "phase1_scope": "title_keywords_abstract_metadata_only",
        "fulltext_evidence_windows_allowed": False,
        "fulltext_evidence_atoms_allowed": False,
        "rq_hints_are_nonbinding": True,
    }
    source_type = _augment_source_type_authority(result.get("source_type") or _default_source_type())
    result["source_type"] = source_type

    routing = result.get("routing") or {}
    rq_hint = result.get("rq_hint") or {}
    cti_role = result.get("cti_role") or {}
    # Conservative deterministic nudges based on TKA scores. These never create a hard exclude
    # and do not touch excluded records (EX1 keeps low priority and no RQ hints).
    retained = routing.get("to_phase2") is True
    if retained and scores.get("cti_centrality_score", 0.0) >= 0.50 and routing.get("phase2_priority") == "low":
        routing["phase2_priority"] = "medium"
        routing["include_strength"] = "plausible" if routing.get("include_strength") in {"weak", "none", None} else routing.get("include_strength")
        warnings.append("phase2_priority raised from low to medium because deterministic CTI centrality score is high.")
    if retained and scores.get("rq1_definition_score", 0.0) >= 0.45 and rq_hint.get("rq1_definition_hint") in {"unlikely", "none", None}:
        rq_hint["rq1_definition_hint"] = "possible"
        warnings.append("rq1_definition_hint raised to possible by deterministic TKA definition score.")
    if retained and scores.get("rq2_process_score", 0.0) >= 0.45 and rq_hint.get("rq2_process_hint") in {"unlikely", "none", None}:
        rq_hint["rq2_process_hint"] = "possible"
        warnings.append("rq2_process_hint raised to possible by deterministic TKA process score.")
    if retained and scores.get("rq3_mapping_score", 0.0) >= 0.45 and scores.get("cti_centrality_score", 0.0) >= 0.20 and rq_hint.get("rq3_trends_hint") in {"unlikely", "none", None}:
        rq_hint["rq3_trends_hint"] = "possible"
        warnings.append("rq3_trends_hint raised to possible by deterministic CTI-bound TKA mapping score.")

    if scores.get("data_source_only_score", 0.0) >= 0.45 and scores.get("cti_centrality_score", 0.0) < 0.35:
        if cti_role.get("role") in {None, "central_object", "substantial_component"}:
            cti_role["role"] = "data_source_only"
            warnings.append("cti_role.role set to data_source_only by deterministic TKA data-source-only score.")
        routing["phase2_priority"] = "low"
        routing["include_strength"] = "weak"
    if source_type.get("needs_authority_review") and routing.get("to_phase2") is True:
        reasons = routing.get("manual_review_reason") if isinstance(routing.get("manual_review_reason"), list) else []
        reason = "secondary_study" if source_type.get("source_authority_class") == "scholarly_unclear" else "unclear_cti_centrality"
        if reason not in reasons and len(reasons) < 3:
            reasons.append(reason)
        # Only force manual review for source classes that can affect inclusion/exclusion.
        if source_type.get("source_authority_class") in {"primary_authoritative_grey_candidate", "contextual_grey_or_source_review", "non_authoritative_or_marketing", "unknown"}:
            routing["manual_review_needed"] = True
            routing["manual_review_reason"] = reasons
            warnings.append("manual_review_needed set because source authority/classification requires human review.")

    result["routing"] = routing
    result["rq_hint"] = rq_hint
    result["cti_role"] = cti_role


def _deterministic_source_type(record_context: dict[str, Any] | None) -> dict[str, Any]:
    """Centralized deterministic Phase-1 source-type classifier.

    The implementation lives in slr_core.classify_phase1_source_type so Phase 1
    and downstream QA do not diverge on scholarly vs authoritative grey vs
    non-scholarly source classification.
    """
    return classify_phase1_source_type(record_context or {})


def _enforce_source_type_no_hallucination(result: dict[str, Any], record_context: dict[str, Any] | None, warnings: list[str]) -> None:
    # v5.5: source_type is never accepted from the model. It is derived locally
    # from supplied metadata only to remove model hallucination and reduce token cost.
    # No warning is emitted here because v5.3+ may have inserted a local/default
    # source_type before this function is called; warning on every row made QA noisy.
    result["source_type"] = _deterministic_source_type(record_context)

def _downgrade_hint(value: Any, max_value: str) -> str:
    order = {"none": 0, "unlikely": 1, "possible": 2, "likely": 3}
    if value not in order:
        return max_value
    return value if order[value] <= order[max_value] else max_value


def _enforce_cti_consistency(result: dict[str, Any], record_context: dict[str, Any] | None, warnings: list[str]) -> None:
    screening = result.get("screening") or {}
    cti_role = result.get("cti_role") or {}
    rq_hint = result.get("rq_hint") or {}
    routing = result.get("routing") or {}

    if cti_role.get("role") == "data_source_only":
        for key in ["rq1_definition_hint", "rq2_process_hint", "rq3_trends_hint"]:
            old = rq_hint.get(key)
            new = _downgrade_hint(old, "unlikely")
            if new != old:
                rq_hint[key] = new
                warnings.append(f"{key} downgraded to {new} because cti_role.role=data_source_only.")
        if routing.get("phase2_priority") != "low":
            routing["phase2_priority"] = "low"
            warnings.append("phase2_priority forced to low because cti_role.role=data_source_only.")
        if routing.get("include_strength") not in {"weak", "none"}:
            routing["include_strength"] = "weak"
            warnings.append("include_strength forced to weak because cti_role.role=data_source_only.")
        if routing.get("manual_review_needed") is True and not routing.get("manual_review_reason"):
            routing["manual_review_needed"] = False
            warnings.append("manual_review_needed forced false for clear data_source_only case without manual_review_reason.")

    title = record_context.get("title") if record_context else ""
    abstract = record_context.get("abstract") if record_context else ""
    keywords = _keywords_text(record_context)
    # v5.8.1: a bare CTI token in the title is not exact CTI. Only phrase or
    # expansion as Cyber Threat Intelligence receives title-only protection.
    title_context = {"title": title, "abstract": "", "keywords": []}
    title_exact_cti = _has_cti_meaning_gate(title_context)
    no_abstract = not _norm_for_match(abstract)
    no_keywords = not _norm_for_match(keywords)
    if title_exact_cti and no_abstract and no_keywords:
        if cti_role.get("role") == "none":
            cti_role["role"] = "central_object"
            warnings.append("Title-only exact CTI case: cti_role.role changed from none to central_object.")
        if cti_role.get("terminology") in {"none", None}:
            cti_role["terminology"] = "exact_cti"
            warnings.append("Title-only exact CTI case: cti_role.terminology set to exact_cti.")
        if screening.get("decision") == "include_candidate":
            screening["decision"] = "maybe_fulltext"
            screening["exclude_code"] = None
            warnings.append("Title-only exact CTI case: decision downgraded to maybe_fulltext due to missing abstract/keywords.")
        routing["to_phase2"] = True
        routing["phase2_priority"] = "medium"
        routing["manual_review_needed"] = True
        reasons = routing.get("manual_review_reason") if isinstance(routing.get("manual_review_reason"), list) else []
        for reason in ["unclear_cti_centrality", "possible_core_cti"]:
            if reason not in reasons and len(reasons) < 3:
                reasons.append(reason)
        routing["manual_review_reason"] = reasons
        routing["include_strength"] = "plausible"
        result["phase1_evidence_sufficiency"] = "weak"

    result["screening"] = screening
    result["cti_role"] = cti_role
    result["rq_hint"] = rq_hint
    result["routing"] = routing


def _record_text_for_ex1_check(record_context: dict[str, Any] | None) -> str:
    if not record_context:
        return ""
    vals = [
        record_context.get("title") or "",
        _keywords_text(record_context),
        record_context.get("abstract") or "",
    ]
    return _norm_for_match(" | ".join(vals))


def _has_strict_cyber_domain_anchor(record_context: dict[str, Any] | None) -> bool:
    """True only for explicit cyber / information-security domain evidence.

    Generic words such as security, threat, risk, intelligence or military are
    deliberately insufficient. This is the central v5.8.1 fix for false CTI
    acronym/domain positives.
    """
    text = _record_text_for_ex1_check(record_context)
    if contains_any(text, term_list("cyber_domain_anchors")):
        return True
    # The combos join generic words (threat, security, intelligence ...). A non-cyber
    # domain phrase such as "food security" or "military intelligence" must not supply
    # them, as the prompt states ("nor are food, health ... security").
    return combo_match(remove_terms(text, term_list("non_cyber_domains")), combo_list("cyber_anchor_combos"))


@functools.lru_cache(maxsize=1)
def _cti_expansion_patterns() -> tuple[re.Pattern[str], ...]:
    """'Cyber Threat Intelligence (CTI)', '(CTI) Cyber ...' and 'CTI (Cyber ...)' for every
    full name and acronym in term_lists.json (cti_full_names, cti_acronyms)."""
    patterns = []
    for full in term_list("cti_full_names"):
        name = r"[\s\-]+".join(re.escape(word) for word in re.split(r"[\s\-]+", full) if word)
        for acronym in term_list("cti_acronyms"):
            short = re.escape(acronym)
            patterns += [rf"{name}\s*\(\s*{short}\s*\)", rf"\(\s*{short}\s*\)\s*{name}", rf"{short}\s*\(\s*{name}\s*\)"]
    return tuple(re.compile(pattern, re.I) for pattern in patterns)


def _cti_expanded_as_cyber_threat_intelligence(text: str) -> bool:
    if not text:
        return False
    return any(pattern.search(text) for pattern in _cti_expansion_patterns())


def _has_bare_cti_token(record_context: dict[str, Any] | None) -> bool:
    return contains_any(_record_text_for_ex1_check(record_context), term_list("cti_acronyms"))


def _has_cti_meaning_gate(record_context: dict[str, Any] | None) -> bool:
    """True when supplied TKA supports Cyber Threat Intelligence semantics.

    This does not count a bare CTI acronym. Bare CTI is only accepted when it is
    expanded as Cyber Threat Intelligence or accompanied by a clear CTI concept.
    """
    text = _record_text_for_ex1_check(record_context)
    if _cti_expanded_as_cyber_threat_intelligence(text):
        return True
    if contains_any(text, term_list("cti_meaning_explicit")):
        return True
    # Standalone threat intelligence, cyber intelligence, IoC/TTP or threat-actor
    # wording is CTI only when the record also has a cyber/security anchor.
    if _has_strict_cyber_domain_anchor(record_context):
        if contains_any(text, term_list("cti_meaning_with_cyber_anchor")):
            return True
        if combo_match(text, combo_list("cti_functional_combos")):
            return True
    return False


def _has_cti_ambiguous_protective_gate(record_context: dict[str, Any] | None) -> bool:
    text = _record_text_for_ex1_check(record_context)
    return contains_any(text, term_list("cti_ambiguous_protective"))


def _has_cyber_positive_gate(record_context: dict[str, Any] | None) -> bool:
    return _has_strict_cyber_domain_anchor(record_context)


def _has_cti_positive_gate(record_context: dict[str, Any] | None) -> bool:
    return _has_cti_meaning_gate(record_context)


def _has_non_cyber_negative_gate(record_context: dict[str, Any] | None) -> bool:
    text = _record_text_for_ex1_check(record_context)
    if combo_match(text, combo_list("non_cyber_exceptions")):
        return False
    return contains_any(text, term_list("non_cyber_domains"))


def _ex1_allowed_by_gate(record_context: dict[str, Any] | None, result: dict[str, Any] | None = None) -> bool:
    # v5.8.1: EX1 does not require a named non-cyber domain term. If TKA has
    # no cyber/information-security anchor and no credible CTI meaning, EX1 is
    # permitted. Ambiguous standalone “threat intelligence” protects recall and
    # should remain maybe_fulltext unless the model has high-confidence EX1.
    if _has_cyber_positive_gate(record_context) or _has_cti_positive_gate(record_context):
        return False
    if _has_cti_ambiguous_protective_gate(record_context):
        return _has_non_cyber_negative_gate(record_context)
    return True


def _enforce_ex1_noncyber_guardrail(result: dict[str, Any], record_context: dict[str, Any] | None, warnings: list[str]) -> None:
    """Prevent false EX1 hard excludes for cyber/cybersecurity-adjacent records.

    EX1 is reserved for genuinely non-cyber domains. Cybersecurity-adjacent but non-CTI
    papers (CVSS, IDS, malware detection, Tor measurement, risk scoring, etc.) should be
    kept as maybe_fulltext/low with possible_EX3 pressure, not hard-excluded as EX1.
    """
    screening = result.get("screening") or {}
    routing = result.get("routing") or {}
    cti_role = result.get("cti_role") or {}
    rq_hint = result.get("rq_hint") or {}

    if screening.get("decision") == "exclude" and screening.get("exclude_code") == "EX1" and not _ex1_allowed_by_gate(record_context, result):
        screening["decision"] = "maybe_fulltext"
        screening["exclude_code"] = None
        if screening.get("S1_cyber_context") == "absent":
            screening["S1_cyber_context"] = "probable"
        if screening.get("S2_cti_signal") not in {"explicit_cti", "explicit_ti_in_cyber_context", "indicator_sharing_only", "intel_adjacent", "absent"}:
            screening["S2_cti_signal"] = "absent"
        if screening.get("S3_cti_centrality_tka") not in {"peripheral", "buzzword_only", "unclear", "substantial", "core"}:
            screening["S3_cti_centrality_tka"] = "unclear"

        routing["to_phase2"] = True
        routing["phase2_priority"] = "low"
        routing["include_strength"] = "weak"
        routing["manual_review_needed"] = False
        routing["manual_review_reason"] = []

        cti_role.setdefault("role", "none")
        cti_role.setdefault("terminology", "none")

        for key in ["rq1_definition_hint", "rq2_process_hint", "rq3_trends_hint"]:
            if rq_hint.get(key) not in {"none", "unlikely"}:
                rq_hint[key] = "unlikely"

        soft = result.get("soft_exclusion_pressure") or []
        if "possible_EX3_pure_tech_or_adjacent_security" not in soft:
            soft.append("possible_EX3_pure_tech_or_adjacent_security")
        result["soft_exclusion_pressure"] = [x for x in soft if x in SOFT_EXCLUSION_PRESSURE][:3]
        result["phase1_evidence_sufficiency"] = result.get("phase1_evidence_sufficiency") or "moderate"
        warnings.append("EX1 downgraded to maybe_fulltext/low because v5.6 EX1 gate was not satisfied: no safe non-cyber hard-exclude after cyber/CTI trigger-combo checks.")

    result["screening"] = screening
    result["routing"] = routing
    result["cti_role"] = cti_role
    result["rq_hint"] = rq_hint



def _force_ex1_noncyber(result: dict[str, Any], warnings: list[str], reason: str) -> None:
    screening = result.get("screening") or {}
    routing = result.get("routing") or {}
    cti_role = result.get("cti_role") or {}
    rq_hint = result.get("rq_hint") or {}

    screening["S1_cyber_context"] = "absent"
    screening["S2_cti_signal"] = "absent"
    screening["S3_cti_centrality_tka"] = "unclear"
    screening["decision"] = "exclude"
    screening["exclude_code"] = "EX1"
    screening["confidence"] = "HIGH"

    routing["to_phase2"] = False
    routing["phase2_priority"] = "low"
    routing["manual_review_needed"] = False
    routing["manual_review_reason"] = []
    routing["include_strength"] = "none"

    cti_role["role"] = "none"
    cti_role["terminology"] = "none"

    rq_hint["rq1_definition_hint"] = "none"
    rq_hint["rq2_process_hint"] = "none"
    rq_hint["rq3_trends_hint"] = "none"

    result["screening"] = screening
    result["routing"] = routing
    result["cti_role"] = cti_role
    result["rq_hint"] = rq_hint
    result["phase1_evidence_sufficiency"] = "strong"
    warnings.append(reason)


def _enforce_rigorous_noncyber_and_acronym_guardrail(result: dict[str, Any], record_context: dict[str, Any] | None, warnings: list[str]) -> None:
    """Generic v5.8.1 rigor guardrail for EX1 and false CTI acronyms.

    It does not encode sample-specific examples. It enforces two general rules:
    (1) generic security/threat/intelligence/risk language is not a cyber anchor;
    (2) bare CTI is not Cyber Threat Intelligence unless expanded or supported by
    cyber/threat-intelligence context.
    """
    screening = result.get("screening") or {}
    routing = result.get("routing") or {}
    cti_role = result.get("cti_role") or {}
    rq_hint = result.get("rq_hint") or {}

    has_cyber = _has_cyber_positive_gate(record_context)
    has_cti_meaning = _has_cti_positive_gate(record_context)
    has_ambiguous_ti = _has_cti_ambiguous_protective_gate(record_context)
    has_bare_cti = _has_bare_cti_token(record_context)

    # Non-cyber domain: no cyber anchor, no credible CTI meaning. If there is no
    # standalone threat-intelligence phrase to protect recall, hard EX1 is allowed
    # and should be used, even if the model over-read an acronym or generic security.
    if not has_cyber and not has_cti_meaning and not has_ambiguous_ti:
        if screening.get("decision") != "exclude" or screening.get("exclude_code") != "EX1":
            _force_ex1_noncyber(
                result,
                warnings,
                "v5.8.1 rigorous EX1: no explicit cyber/information-security anchor and no credible Cyber Threat Intelligence meaning in title/keywords/abstract; generic security/threat/intelligence or bare acronym evidence is insufficient.",
            )
        return

    # Cyber-related but false/ambiguous CTI acronym: do not let bare CTI create
    # exact_cti, central_object, or include_candidate. Keep for Phase 2 because the
    # cyber domain exists, but demote to low-priority maybe.
    if has_cyber and has_bare_cti and not has_cti_meaning:
        changed = False
        if cti_role.get("terminology") == "exact_cti":
            cti_role["terminology"] = "none"
            changed = True
        if cti_role.get("role") in {"central_object", "substantial_component", "process_or_sharing_focus", "standard_or_format_focus"}:
            cti_role["role"] = "none"
            changed = True
        if screening.get("S2_cti_signal") in {"explicit_cti", "explicit_ti_in_cyber_context", "indicator_sharing_only"}:
            screening["S2_cti_signal"] = "absent"
            changed = True
        if screening.get("S3_cti_centrality_tka") in {"core", "substantial", "peripheral"}:
            screening["S3_cti_centrality_tka"] = "unclear"
            changed = True
        if screening.get("decision") == "include_candidate":
            screening["decision"] = "maybe_fulltext"
            screening["exclude_code"] = None
            changed = True
        routing["to_phase2"] = True
        routing["phase2_priority"] = "low"
        routing["include_strength"] = "weak"
        routing["manual_review_needed"] = False
        routing["manual_review_reason"] = []
        for key in ["rq1_definition_hint", "rq2_process_hint", "rq3_trends_hint"]:
            if rq_hint.get(key) not in {"none", "unlikely"}:
                rq_hint[key] = "unlikely"
                changed = True
        soft = result.get("soft_exclusion_pressure") or []
        if "possible_EX3_pure_tech_or_adjacent_security" not in soft:
            soft.append("possible_EX3_pure_tech_or_adjacent_security")
        result["soft_exclusion_pressure"] = [x for x in soft if x in SOFT_EXCLUSION_PRESSURE][:3]
        result["screening"] = screening
        result["routing"] = routing
        result["cti_role"] = cti_role
        result["rq_hint"] = rq_hint
        if changed:
            warnings.append("v5.8.1 false-acronym guardrail: bare CTI in a cyber record was not expanded/supported as Cyber Threat Intelligence; demoted to maybe_fulltext/low with soft EX3 pressure.")

def _downgrade_hard_exclude_to_maybe(
    result: dict[str, Any],
    warnings: list[str],
    reason: str,
    soft_codes: list[str] | None = None,
) -> None:
    screening = result.get("screening") or {}
    routing = result.get("routing") or {}
    cti_role = result.get("cti_role") or {}
    rq_hint = result.get("rq_hint") or {}

    screening["decision"] = "maybe_fulltext"
    screening["exclude_code"] = None

    routing["to_phase2"] = True
    if cti_role.get("role") in {"central_object", "substantial_component", "process_or_sharing_focus", "standard_or_format_focus"}:
        routing["phase2_priority"] = "medium"
        routing["include_strength"] = "plausible"
    else:
        routing["phase2_priority"] = "low"
        routing["include_strength"] = "weak"
    routing["manual_review_needed"] = False
    routing["manual_review_reason"] = []

    if cti_role.get("role") in {"none", "background_only", "data_source_only", None}:
        for key in ["rq1_definition_hint", "rq2_process_hint", "rq3_trends_hint"]:
            if rq_hint.get(key) not in {"none", "unlikely"}:
                rq_hint[key] = "unlikely"

    soft = result.get("soft_exclusion_pressure") or []
    for code in soft_codes or []:
        if code in SOFT_EXCLUSION_PRESSURE and code not in soft:
            soft.append(code)
    result["soft_exclusion_pressure"] = [x for x in soft if x in SOFT_EXCLUSION_PRESSURE][:3]

    result["screening"] = screening
    result["routing"] = routing
    result["cti_role"] = cti_role
    result["rq_hint"] = rq_hint
    warnings.append(reason)


def _enforce_low_confidence_exclude_guardrail(result: dict[str, Any], warnings: list[str]) -> None:
    """Phase 1 excludes must be high-confidence. Otherwise retain for review."""
    screening = result.get("screening") or {}
    if screening.get("decision") == "exclude":
        if screening.get("confidence") != "HIGH" or result.get("phase1_evidence_sufficiency") == "weak":
            _downgrade_hard_exclude_to_maybe(
                result,
                warnings,
                "Low-confidence/weak-evidence hard exclude downgraded to maybe_fulltext for conservative Phase-1 recall.",
                ["possible_EX2_no_cti_context"],
            )


def _is_title_only(record_context: dict[str, Any] | None) -> bool:
    """No usable abstract (fewer than 5 words) and no keywords: Phase 1 sees the title alone."""
    ctx = record_context or {}
    abstract = normalize_text(str(ctx.get("abstract") or ""))
    keywords = ctx.get("keywords") or []
    if isinstance(keywords, str):
        keywords = [k for k in re.split(r"\s*[;,]\s*", keywords) if k.strip()]
    return len(abstract.split()) < 5 and not [k for k in keywords if normalize_text(str(k))]


def _enforce_title_only_fulltext_guardrail(result: dict[str, Any], record_context: dict[str, Any] | None, warnings: list[str]) -> None:
    """v4.1 D44: a record with only a title always goes to the full-text check.

    A title alone cannot carry the cyber anchor the strict EX1 rule asks for; the S500 showed relevant title-only
    records excluded that way (06397, rescued by the review; 00518 and 00896 in the model comparison).
    """
    screening = result.get("screening") or {}
    if screening.get("decision") == "exclude" and _is_title_only(record_context):
        _downgrade_hard_exclude_to_maybe(
            result,
            warnings,
            "v4.1 D44: title-only record (no abstract, no keywords) goes to the full-text check; Phase-1 exclusion withdrawn.",
            ["possible_EX2_no_cti_context"],
        )


def _enforce_include_candidate_consistency(result: dict[str, Any], warnings: list[str]) -> None:
    """Prevent impossible include_candidate combinations."""
    screening = result.get("screening") or {}
    cti_role = result.get("cti_role") or {}
    routing = result.get("routing") or {}
    if screening.get("decision") == "include_candidate":
        weak_role = cti_role.get("role") in {"none", "background_only", "data_source_only"}
        absent_signal = screening.get("S2_cti_signal") == "absent"
        if weak_role or absent_signal:
            screening["decision"] = "maybe_fulltext"
            screening["exclude_code"] = None
            routing["to_phase2"] = True
            routing["phase2_priority"] = "low"
            routing["include_strength"] = "weak"
            routing["manual_review_needed"] = False
            routing["manual_review_reason"] = []
            warnings.append("include_candidate downgraded to maybe_fulltext/low because CTI role/signal is weak or absent.")
    result["screening"] = screening
    result["routing"] = routing


def _deterministic_s4_from_source_type(source_type: dict[str, Any] | None) -> str:
    tier = (source_type or {}).get("evidence_tier")
    pub = (source_type or {}).get("publication_type")
    if tier == "tier1_peer_reviewed":
        return "scholarly"
    if tier == "tier2_scholarly_unclear":
        return "scholarly"
    if tier == "tier3_authoritative_grey":
        return "authoritative_grey"
    if tier == "tier4_non_peer_reviewed_preprint":
        return "scholarly"
    if tier == "tier5_non_scholarly":
        return "non_scholarly"
    if pub in {"journal_article", "conference_paper", "workshop_paper", "book_chapter", "preprint", "working_paper", "thesis"}:
        return "scholarly"
    if pub in {"standard_spec", "whitepaper", "report"}:
        return "authoritative_grey"
    if pub in {"news_blog", "vendor_marketing"}:
        return "non_scholarly"
    return "unclear"


def _enforce_s4_from_source_type(result: dict[str, Any], warnings: list[str]) -> None:
    """S4 is not model output (v5.9); it is always derived from source_type."""
    del warnings  # nothing to report: an S4 in an older response is simply replaced
    screening = result.get("screening") or {}
    source_type = result.get("source_type") or _default_source_type()
    screening["S4_document_scholarliness"] = _deterministic_s4_from_source_type(source_type)
    result["screening"] = screening


def enforce_phase1_guardrails(result: dict[str, Any], record_context: dict[str, Any] | None = None) -> tuple[dict[str, Any], list[str]]:
    """Apply deterministic Phase-1 guardrails after model output.

    Formal EX6 decisions are made before Phase 1. The model may hard-exclude only
    with EX1. Routing is kept conservative: include_candidate/maybe_fulltext ->
    to_phase2=true; exclude -> to_phase2=false.
    """
    warnings: list[str] = []
    screening = result.get("screening") or {}
    # v5.3: model-generated free-text notes are not accepted. Guardrails may add deterministic notes later.
    if "notes" in screening and screening.get("notes") not in {None, ""}:
        warnings.append("Model-generated screening.notes ignored; decision_rationale_auto is the authoritative short rationale.")
    screening["notes"] = None
    decision = screening.get("decision")
    exclude_code = screening.get("exclude_code")

    if decision == "exclude" and exclude_code == "EX6":
        raise ValueError("Model-generated EX6 is forbidden: formal year eligibility must be resolved by formal_metadata_gate.py before Phase 1.")
    if decision == "exclude" and exclude_code != "EX1":
        screening["decision"] = "maybe_fulltext"
        screening["exclude_code"] = None
        decision = "maybe_fulltext"
        note = "Phase 1 model hard excludes are restricted to EX1; downgraded to maybe_fulltext."
        warnings.append(note)
        _append_note(screening, note)
        result["screening"] = screening

    if decision in {"include_candidate", "maybe_fulltext"} and exclude_code is not None:
        screening["exclude_code"] = None
        note = "Non-exclude Phase-1 decisions must have exclude_code=null; reset exclude_code."
        warnings.append(note)
        _append_note(screening, note)
        result["screening"] = screening

    _enforce_rigorous_noncyber_and_acronym_guardrail(result, record_context, warnings)
    _enforce_ex1_noncyber_guardrail(result, record_context, warnings)
    _enforce_low_confidence_exclude_guardrail(result, warnings)
    _enforce_title_only_fulltext_guardrail(result, record_context, warnings)
    _enforce_include_candidate_consistency(result, warnings)
    screening = result.get("screening") or {}
    decision = screening.get("decision")

    routing = result.get("routing") or _default_routing_for_decision(decision)
    # to_phase2 is not model output (v5.9); it always follows the decision.
    routing["to_phase2"] = decision in {"include_candidate", "maybe_fulltext"}

    if routing.get("phase2_priority") not in ROUTING_ENUMS["phase2_priority"]:
        routing["phase2_priority"] = _default_routing_for_decision(decision).get("phase2_priority", "medium")
        warnings.append("routing.phase2_priority missing/invalid; filled deterministic default.")

    if "manual_review_needed" not in routing or not isinstance(routing.get("manual_review_needed"), bool):
        routing["manual_review_needed"] = decision == "maybe_fulltext"
        warnings.append("routing.manual_review_needed missing/invalid; filled deterministic default.")

    if not isinstance(routing.get("manual_review_reason"), list):
        routing["manual_review_reason"] = _default_routing_for_decision(decision).get("manual_review_reason", [])
        warnings.append("routing.manual_review_reason missing/invalid; filled deterministic default.")

    if routing.get("include_strength") not in INCLUDE_STRENGTH:
        routing["include_strength"] = _default_routing_for_decision(decision).get("include_strength", "plausible")
        warnings.append("routing.include_strength missing/invalid; filled deterministic default.")

    cti_role = result.get("cti_role") or {}
    rq_hint = result.get("rq_hint") or {}
    weak_low = (
        routing.get("phase2_priority") == "low"
        and cti_role.get("role") in {"data_source_only", "background_only", "none"}
        and all(rq_hint.get(k) in {"unlikely", "none"} for k in ["rq1_definition_hint", "rq2_process_hint", "rq3_trends_hint"])
    )
    if weak_low and routing.get("manual_review_needed") is True and not routing.get("manual_review_reason"):
        routing["manual_review_needed"] = False
        warnings.append("Clear low-priority record without manual_review_reason; manual_review_needed forced to false.")

    # Excluded records do not need full-text priority; keep low for sorting consistency.
    if decision == "exclude" and routing.get("phase2_priority") != "low":
        routing["phase2_priority"] = "low"
        warnings.append("Excluded record priority forced to low.")

    granularity = result.get("granularity") or _default_granularity()
    if granularity.get("analytical_unit") not in GRANULARITY_ENUMS["analytical_unit"]:
        granularity["analytical_unit"] = "ambiguous"
        warnings.append("granularity.analytical_unit missing/invalid; set to ambiguous.")
    if granularity.get("container_issue") not in GRANULARITY_ENUMS["container_issue"]:
        granularity["container_issue"] = "unclear"
        warnings.append("granularity.container_issue missing/invalid; set to unclear.")
    if not isinstance(granularity.get("requires_chapter_level_screening"), bool):
        granularity["requires_chapter_level_screening"] = granularity.get("analytical_unit") == "container_only"
        warnings.append("granularity.requires_chapter_level_screening missing/invalid; filled deterministic default.")
    if granularity.get("parent_child_action") not in GRANULARITY_ENUMS["parent_child_action"]:
        granularity["parent_child_action"] = "manual_check"
        warnings.append("granularity.parent_child_action missing/invalid; set to manual_check.")

    if granularity.get("analytical_unit") == "container_only":
        if granularity.get("requires_chapter_level_screening") is not True:
            granularity["requires_chapter_level_screening"] = True
            warnings.append("container_only requires chapter-level screening; forced true.")
        if granularity.get("parent_child_action") == "none":
            granularity["parent_child_action"] = "split_parent_into_child_records"
            warnings.append("container_only cannot have parent_child_action=none; forced split_parent_into_child_records.")
    elif granularity.get("analytical_unit") == "book_chapter":
        if granularity.get("parent_child_action") in {"none", "split_parent_into_child_records", "locate_child_chapters"}:
            granularity["parent_child_action"] = "code_current_record_as_chapter"
            warnings.append("book_chapter action adjusted to code_current_record_as_chapter.")
        if granularity.get("requires_chapter_level_screening") is True:
            granularity["requires_chapter_level_screening"] = False
            warnings.append("book_chapter is already the analytical unit; requires_chapter_level_screening forced false.")
    elif granularity.get("analytical_unit") == "paper_or_article":
        if granularity.get("container_issue") == "none":
            granularity["requires_chapter_level_screening"] = False
            granularity["parent_child_action"] = "none"

    source_type = result.get("source_type") or _default_source_type()
    if source_type.get("publication_type") not in SOURCE_TYPE_ENUMS["publication_type"]:
        source_type["publication_type"] = "unknown"
        warnings.append("source_type.publication_type missing/invalid; set to unknown.")
    if source_type.get("peer_review_status") not in SOURCE_TYPE_ENUMS["peer_review_status"]:
        source_type["peer_review_status"] = "unclear"
        warnings.append("source_type.peer_review_status missing/invalid; set to unclear.")
    if source_type.get("evidence_tier") not in SOURCE_TYPE_ENUMS["evidence_tier"]:
        source_type["evidence_tier"] = "unknown"
        warnings.append("source_type.evidence_tier missing/invalid; set to unknown.")
    if source_type.get("source_type_confidence") not in SOURCE_TYPE_ENUMS["source_type_confidence"]:
        source_type["source_type_confidence"] = "LOW"
        warnings.append("source_type.source_type_confidence missing/invalid; set to LOW.")
    if "source_type_notes" not in source_type or not isinstance(source_type.get("source_type_notes"), (str, type(None))):
        source_type["source_type_notes"] = None
        warnings.append("source_type.source_type_notes missing/invalid; set to null.")

    publication_type = source_type.get("publication_type")
    if publication_type in {"news_blog", "vendor_marketing"}:
        if source_type.get("peer_review_status") != "not_peer_reviewed_likely":
            source_type["peer_review_status"] = "not_peer_reviewed_likely"
            warnings.append("news_blog/vendor_marketing forced peer_review_status=not_peer_reviewed_likely.")
        if source_type.get("evidence_tier") != "tier5_non_scholarly":
            source_type["evidence_tier"] = "tier5_non_scholarly"
            warnings.append("news_blog/vendor_marketing forced evidence_tier=tier5_non_scholarly.")
    elif publication_type in {"preprint", "working_paper"}:
        if source_type.get("peer_review_status") == "peer_reviewed_likely":
            source_type["peer_review_status"] = "not_peer_reviewed_likely"
            warnings.append("preprint/working_paper forced peer_review_status=not_peer_reviewed_likely.")
        if source_type.get("evidence_tier") not in {"tier4_non_peer_reviewed_preprint", "unknown"}:
            source_type["evidence_tier"] = "tier4_non_peer_reviewed_preprint"
            warnings.append("preprint/working_paper forced evidence_tier=tier4_non_peer_reviewed_preprint.")
    elif publication_type == "standard_spec":
        if source_type.get("evidence_tier") not in {"tier3_authoritative_grey", "unknown"}:
            source_type["evidence_tier"] = "tier3_authoritative_grey"
            warnings.append("standard_spec forced evidence_tier=tier3_authoritative_grey.")
        if source_type.get("peer_review_status") == "peer_reviewed_likely":
            source_type["peer_review_status"] = "not_peer_reviewed_likely"
            warnings.append("standard_spec forced peer_review_status=not_peer_reviewed_likely.")
    elif publication_type in {"journal_article", "conference_paper", "workshop_paper"}:
        if source_type.get("peer_review_status") == "peer_reviewed_likely" and source_type.get("evidence_tier") in {"unknown", "tier2_scholarly_unclear"}:
            source_type["evidence_tier"] = "tier1_peer_reviewed"
            warnings.append("likely peer-reviewed scholarly source upgraded to tier1_peer_reviewed.")
    elif publication_type in {"book_chapter", "edited_volume"}:
        if source_type.get("evidence_tier") == "tier1_peer_reviewed":
            source_type["evidence_tier"] = "tier2_scholarly_unclear"
            source_type["peer_review_status"] = "unclear"
            warnings.append("book_chapter/edited_volume downgraded to tier2_scholarly_unclear in Phase 1.")
    elif publication_type == "thesis":
        if source_type.get("evidence_tier") not in {"tier2_scholarly_unclear", "unknown"}:
            source_type["evidence_tier"] = "tier2_scholarly_unclear"
            warnings.append("thesis forced evidence_tier=tier2_scholarly_unclear.")
        if source_type.get("peer_review_status") == "peer_reviewed_likely":
            source_type["peer_review_status"] = "not_peer_reviewed_likely"
            warnings.append("thesis forced peer_review_status=not_peer_reviewed_likely.")

    result["source_type"] = source_type
    result["granularity"] = granularity
    result["routing"] = routing

    _enforce_exact_evidence(result, record_context, warnings)
    _enforce_source_type_no_hallucination(result, record_context, warnings)
    result["source_type"] = _augment_source_type_authority(result.get("source_type") or _default_source_type())
    _enforce_s4_from_source_type(result, warnings)
    _enforce_cti_consistency(result, record_context, warnings)
    _derive_s7_hidden_cti(result, record_context)
    _attach_phase1_deterministic_features(result, record_context, warnings)
    return result, warnings


HIDDEN_CTI_SIGNALS = {"explicit_cti", "explicit_ti_in_cyber_context", "indicator_sharing_only"}


def _derive_s7_hidden_cti(result: dict[str, Any], record_context: dict[str, Any] | None) -> None:
    """Protocol S2 (hidden CTI): the record describes CTI work, but its title does not
    name CTI. CTI work = a CTI signal (S2_cti_signal) that is core or substantial
    (S3_cti_centrality_tka) in a record that is not excluded. Not model output."""
    screening = result.get("screening") or {}
    title = (record_context or {}).get("title") or ""
    cti_work = (
        screening.get("S2_cti_signal") in HIDDEN_CTI_SIGNALS
        and screening.get("S3_cti_centrality_tka") in {"core", "substantial"}
        and screening.get("decision") != "exclude"
    )
    screening["S7_hidden_cti_flag"] = bool(cti_work and not contains_any(title, term_list("cti_names_in_title")))
    result["screening"] = screening


def _validate_value(path: str, value: Any, allowed: list[str], warnings: list[str]) -> None:
    if value not in allowed:
        warnings.append(f"invalid {path}: {value!r}")


def validate_phase1_result(result: dict[str, Any]) -> list[str]:
    warnings: list[str] = []
    if "record_id" not in result:
        warnings.append("missing record_id")

    warnings.extend(validate_enums(
        result,
        PHASE1_ENUMS_V3,
        [
            "screening.S1_cyber_context",
            "screening.S2_cti_signal",
            "screening.S3_cti_centrality_tka",
            "screening.S4_document_scholarliness",
            "screening.S5_study_nature_guess",
            "screening.decision",
            "screening.exclude_code",
            "screening.confidence",
        ],
    ))

    screening = result.get("screening") or {}
    if screening.get("decision") == "exclude" and screening.get("exclude_code") != "EX1":
        warnings.append("Phase 1 model hard excludes are restricted to EX1; EX6 must come from the deterministic formal metadata gate.")
    if screening.get("decision") in {"include_candidate", "maybe_fulltext"} and screening.get("exclude_code") is not None:
        warnings.append("include_candidate/maybe_fulltext must have exclude_code=null.")

    routing = result.get("routing") or {}
    _validate_value("routing.phase2_priority", routing.get("phase2_priority"), ROUTING_ENUMS["phase2_priority"], warnings)
    if not isinstance(routing.get("to_phase2"), bool):
        warnings.append("routing.to_phase2 must be boolean")
    if not isinstance(routing.get("manual_review_needed"), bool):
        warnings.append("routing.manual_review_needed must be boolean")
    for item in routing.get("manual_review_reason") or []:
        if item not in MANUAL_REVIEW_REASON:
            warnings.append(f"invalid routing.manual_review_reason item: {item!r}")
    _validate_value("routing.include_strength", routing.get("include_strength"), INCLUDE_STRENGTH, warnings)

    rq_hint = result.get("rq_hint") or {}
    for key in ["rq1_definition_hint", "rq2_process_hint", "rq3_trends_hint"]:
        _validate_value(f"rq_hint.{key}", rq_hint.get(key), RQ_HINT_ENUMS["rq_value"], warnings)

    cti_role = result.get("cti_role") or {}
    _validate_value("cti_role.role", cti_role.get("role"), CTI_ROLE_ENUMS["role"], warnings)
    _validate_value("cti_role.terminology", cti_role.get("terminology"), CTI_ROLE_ENUMS["terminology"], warnings)

    granularity = result.get("granularity") or {}
    _validate_value("granularity.analytical_unit", granularity.get("analytical_unit"), GRANULARITY_ENUMS["analytical_unit"], warnings)
    _validate_value("granularity.container_issue", granularity.get("container_issue"), GRANULARITY_ENUMS["container_issue"], warnings)
    if not isinstance(granularity.get("requires_chapter_level_screening"), bool):
        warnings.append("granularity.requires_chapter_level_screening must be boolean")
    _validate_value("granularity.parent_child_action", granularity.get("parent_child_action"), GRANULARITY_ENUMS["parent_child_action"], warnings)

    source_type = result.get("source_type") or {}
    _validate_value("source_type.publication_type", source_type.get("publication_type"), SOURCE_TYPE_ENUMS["publication_type"], warnings)
    _validate_value("source_type.peer_review_status", source_type.get("peer_review_status"), SOURCE_TYPE_ENUMS["peer_review_status"], warnings)
    _validate_value("source_type.evidence_tier", source_type.get("evidence_tier"), SOURCE_TYPE_ENUMS["evidence_tier"], warnings)
    _validate_value("source_type.source_type_confidence", source_type.get("source_type_confidence"), SOURCE_TYPE_ENUMS["source_type_confidence"], warnings)
    if not isinstance(source_type.get("source_type_evidence"), list):
        warnings.append("source_type.source_type_evidence must be an array")
    if "source_type_notes" not in source_type or not isinstance(source_type.get("source_type_notes"), (str, type(None))):
        warnings.append("source_type.source_type_notes must be string or null")
    if source_type.get("source_authority_class") not in SOURCE_AUTHORITY_CLASS:
        warnings.append(f"invalid source_type.source_authority_class: {source_type.get('source_authority_class')!r}")
    if not isinstance(source_type.get("needs_authority_review"), bool):
        warnings.append("source_type.needs_authority_review must be boolean")

    scores = result.get("phase1_semantic_scores") or {}
    for key in PHASE1_SCORE_KEYS:
        val = scores.get(key)
        if not isinstance(val, (int, float)) or float(val) < 0 or float(val) > 1:
            warnings.append(f"phase1_semantic_scores.{key} must be a number in [0,1]")
    if not isinstance(result.get("phase1_screening_spans"), list):
        warnings.append("phase1_screening_spans must be an array")
    if not isinstance(result.get("phase1_guardrails"), dict):
        warnings.append("phase1_guardrails must be an object")

    for item in result.get("soft_exclusion_pressure") or []:
        if item not in SOFT_EXCLUSION_PRESSURE:
            warnings.append(f"invalid soft_exclusion_pressure item: {item!r}")
    _validate_value("phase1_evidence_sufficiency", result.get("phase1_evidence_sufficiency"), EVIDENCE_SUFFICIENCY, warnings)
    return warnings



def build_decision_rationale_auto(result: dict[str, Any]) -> str:
    """Build a short deterministic review rationale from validated labels only.

    This field is not model-generated evidence. It summarizes structured labels after
    guardrails have run, so it cannot introduce new source/content claims.
    """
    screening = result.get("screening") or {}
    routing = result.get("routing") or {}
    rq_hint = result.get("rq_hint") or {}
    cti_role = result.get("cti_role") or {}
    source_type = result.get("source_type") or {}
    granularity = result.get("granularity") or {}

    parts: list[str] = []
    decision = screening.get("decision") or "unknown_decision"
    priority = routing.get("phase2_priority") or "unknown_priority"
    parts.append(f"{decision}/{priority}")

    exclude_code = screening.get("exclude_code")
    if exclude_code:
        parts.append(f"exclude={exclude_code}")

    cyber = screening.get("S1_cyber_context")
    cti_signal = screening.get("S2_cti_signal")
    centrality = screening.get("S3_cti_centrality_tka")
    if cyber:
        parts.append(f"cyber={cyber}")
    if cti_signal:
        parts.append(f"cti_signal={cti_signal}")
    if centrality:
        parts.append(f"centrality={centrality}")

    role = cti_role.get("role")
    terminology = cti_role.get("terminology")
    if role:
        parts.append(f"role={role}")
    if terminology and terminology != "none":
        parts.append(f"term={terminology}")

    rq_bits = []
    for label, key in [("RQ1", "rq1_definition_hint"), ("RQ2", "rq2_process_hint"), ("RQ3", "rq3_trends_hint")]:
        val = rq_hint.get(key)
        if val in {"likely", "possible"}:
            rq_bits.append(f"{label}={val}")
    if rq_bits:
        parts.append(";".join(rq_bits))

    soft = result.get("soft_exclusion_pressure") or []
    if soft:
        parts.append("soft=" + ",".join(str(x) for x in soft[:3]))

    evidence_tier = source_type.get("evidence_tier")
    pub_type = source_type.get("publication_type")
    authority = source_type.get("source_authority_class")
    if evidence_tier:
        parts.append(f"tier={evidence_tier}")
    if pub_type and pub_type != "unknown":
        parts.append(f"pub={pub_type}")
    if authority and authority != "unknown":
        parts.append(f"authority={authority}")

    scores = result.get("phase1_semantic_scores") or {}
    score_bits = []
    for label, key in [("cti", "cti_centrality_score"), ("rq1", "rq1_definition_score"), ("rq2", "rq2_process_score"), ("rq3", "rq3_mapping_score")]:
        val = scores.get(key)
        if isinstance(val, (int, float)) and float(val) >= 0.35:
            score_bits.append(f"{label}={float(val):.2f}")
    if score_bits:
        parts.append("scores=" + ",".join(score_bits))

    analytical_unit = granularity.get("analytical_unit")
    parent_action = granularity.get("parent_child_action")
    if analytical_unit and analytical_unit != "paper_or_article":
        parts.append(f"unit={analytical_unit}")
    if parent_action and parent_action != "none":
        parts.append(f"granularity_action={parent_action}")

    if routing.get("manual_review_needed"):
        reasons = routing.get("manual_review_reason") or []
        reason_txt = ",".join(str(x) for x in reasons[:3]) if reasons else "unspecified"
        parts.append(f"manual_review={reason_txt}")

    return " | ".join(parts)



def _parse_model_json_object(data: Any) -> dict[str, Any]:
    """Parse a pure model JSON object, raw OpenAI Responses payload, or Batch result line."""
    if not isinstance(data, dict):
        raise ValueError("JSONL line must be a JSON object")
    if any(k in data for k in ["record_id", "screening", "fulltext_gate", "definitions"]):
        return data

    # OpenAI Batch API output lines usually wrap the API response under response.body.
    body = data.get("response", {}).get("body") if isinstance(data.get("response"), dict) else None
    if isinstance(body, dict):
        if any(k in body for k in ["record_id", "screening", "fulltext_gate", "definitions"]):
            return body
        extracted = extract_text_from_openai_response(body)
        if extracted:
            return json.loads(extracted)

    extracted = extract_text_from_openai_response(data)
    if extracted:
        return json.loads(extracted)

    raise ValueError("Could not parse JSONL object as model response")


def import_responses_jsonl(records: list[dict[str, Any]], responses_jsonl: Path) -> list[dict[str, Any]]:
    master = {r["record_id"]: {**r} for r in records}
    imported = []
    seen: set[str] = set()
    with responses_jsonl.open("r", encoding="utf-8") as f:
        for line_no, line in enumerate(f, start=1):
            raw = line.strip()
            if not raw:
                continue
            try:
                data = json.loads(raw)
                result = _parse_model_json_object(data)
            except Exception as exc:
                raise ValueError(f"Failed to parse JSONL line {line_no} in {responses_jsonl}: {exc}") from exc

            # v5.7.3: In OpenAI Batch output, custom_id is the authoritative join key.
            # The model sometimes modifies record_id inside the JSON text; never use that
            # modified value for joining when batch custom_id is available.
            batch_custom_id = None
            if isinstance(data, dict) and isinstance(data.get("custom_id"), str):
                batch_custom_id = data["custom_id"].strip() or None

            id_warnings: list[str] = []
            model_rid = result.get("record_id")
            if batch_custom_id:
                rid = batch_custom_id
                if model_rid != batch_custom_id:
                    result["record_id"] = batch_custom_id
                    id_warnings.append(
                        f"Model record_id {model_rid!r} overridden with OpenAI Batch custom_id {batch_custom_id!r}."
                    )
            else:
                rid = model_rid

            if rid in seen:
                raise ValueError(f"Duplicate record_id in JSONL import: {rid}")
            seen.add(rid)
            if rid not in master:
                raise KeyError(f"Unknown record_id in JSONL response line {line_no}: {rid}")
            result, guardrail_warnings = enforce_phase1_guardrails(result, master[rid])
            warnings = id_warnings + validate_phase1_result(result) + guardrail_warnings
            merged = {**master[rid], **result}
            merged["validation_warnings"] = warnings
            merged["decision_rationale_auto"] = build_decision_rationale_auto(merged)
            imported.append(merged)
    return imported

def import_responses(records: list[dict[str, Any]], responses_dir: Path) -> list[dict[str, Any]]:
    master = {r["record_id"]: {**r} for r in records}
    imported = []
    for resp_file in sorted(responses_dir.glob("response_*.json")):
        result = parse_model_json_file(resp_file)
        rid = result.get("record_id")
        if rid not in master:
            raise KeyError(f"Unknown record_id in response: {rid}")
        result, guardrail_warnings = enforce_phase1_guardrails(result, master[rid])
        warnings = validate_phase1_result(result) + guardrail_warnings
        merged = {**master[rid], **result}
        merged["validation_warnings"] = warnings
        merged["decision_rationale_auto"] = build_decision_rationale_auto(merged)
        imported.append(merged)
    return imported


def api_mode(records: list[dict[str, Any]], output_dir: Path, model: str, service_tier: str, sleep_s: float, max_output_tokens: int = 1600) -> list[dict[str, Any]]:
    raw_dir = ensure_dir(output_dir / "raw_api_responses")
    reqs = export_requests(records, output_dir, model, service_tier, max_output_tokens=max_output_tokens)
    api_key = load_api_key()
    results = []
    for rid, body in reqs:
        payload = call_openai(body, api_key)
        save_json(raw_dir / f"response_{rid}.json", payload)
        result = parse_model_json_file(raw_dir / f"response_{rid}.json")
        base = next(r for r in records if r["record_id"] == rid)
        result, guardrail_warnings = enforce_phase1_guardrails(result, base)
        warnings = validate_phase1_result(result) + guardrail_warnings
        merged = {**base, **result, "validation_warnings": warnings}
        merged["decision_rationale_auto"] = build_decision_rationale_auto(merged)
        merged["pipeline"] = build_pipeline_meta(
            phase="phase1",
            model=model,
            service_tier=service_tier,
            prompt_version=PROMPT_VERSION,
        )
        merged["pipeline"]["phase1_guardrail_version"] = GUARDRAIL_VERSION
        results.append(merged)
        sleep_between_requests(sleep_s)
    return results


def export_master(results: list[dict[str, Any]], output_dir: Path) -> None:
    save_jsonl(output_dir / "phase1_screening_master.jsonl", results)
    columns = [
        ("record_id", "record_id"),
        ("title", "title"),
        ("year", "year"),
        ("formal_metadata.year_raw", "year_raw"),
        ("formal_metadata.year_verified", "year_verified"),
        ("formal_metadata.year_source", "year_source"),
        ("formal_metadata.year_verification_status", "year_verification_status"),
        ("formal_metadata.formal_eligibility_status", "formal_eligibility_status"),
        ("venue", "venue"),
        ("doi", "doi"),
        ("screening.S1_cyber_context", "S1_cyber_context"),
        ("screening.S2_cti_signal", "S2_cti_signal"),
        ("screening.S3_cti_centrality_tka", "S3_cti_centrality_tka"),
        ("screening.S4_document_scholarliness", "S4_document_scholarliness"),
        ("screening.S5_study_nature_guess", "S5_study_nature_guess"),
        ("screening.S6_secondary_study_guess", "S6_secondary_study_guess"),
        ("screening.S7_hidden_cti_flag", "S7_hidden_cti_flag"),
        ("screening.S8_standards_format_flag", "S8_standards_format_flag"),
        ("screening.decision", "decision"),
        ("screening.exclude_code", "exclude_code"),
        ("screening.confidence", "confidence"),
        ("routing.to_phase2", "to_phase2"),
        ("routing.phase2_priority", "phase2_priority"),
        ("routing.manual_review_needed", "manual_review_needed"),
        ("routing.manual_review_reason", "manual_review_reason"),
        ("routing.include_strength", "include_strength"),
        ("rq_hint.rq1_definition_hint", "rq1_definition_hint"),
        ("rq_hint.rq2_process_hint", "rq2_process_hint"),
        ("rq_hint.rq3_trends_hint", "rq3_trends_hint"),
        ("cti_role.role", "cti_role"),
        ("cti_role.terminology", "cti_terminology"),
        ("granularity.analytical_unit", "analytical_unit"),
        ("granularity.container_issue", "container_issue"),
        ("granularity.requires_chapter_level_screening", "requires_chapter_level_screening"),
        ("granularity.parent_child_action", "parent_child_action"),
        ("source_type.publication_type", "publication_type"),
        ("source_type.peer_review_status", "peer_review_status"),
        ("source_type.evidence_tier", "evidence_tier"),
        ("source_type.source_authority_class", "source_authority_class"),
        ("source_type.needs_authority_review", "needs_authority_review"),
        ("source_type.source_type_confidence", "source_type_confidence"),
        ("source_type.source_type_evidence", "source_type_evidence"),
        ("source_type.source_type_notes", "source_type_notes"),
        ("phase1_semantic_scores.cti_centrality_score", "cti_centrality_score"),
        ("phase1_semantic_scores.rq1_definition_score", "rq1_definition_score"),
        ("phase1_semantic_scores.rq2_process_score", "rq2_process_score"),
        ("phase1_semantic_scores.rq3_mapping_score", "rq3_mapping_score"),
        ("phase1_semantic_scores.data_source_only_score", "data_source_only_score"),
        ("phase1_semantic_scores.background_only_score", "background_only_score"),
        ("phase1_semantic_scores.pure_tech_score", "pure_tech_score"),
        ("phase1_screening_spans", "phase1_screening_spans"),
        ("phase1_guardrails.phase1_scope", "phase1_scope"),
        ("soft_exclusion_pressure", "soft_exclusion_pressure"),
        ("phase1_evidence_sufficiency", "phase1_evidence_sufficiency"),
        ("screening.evidence_title", "evidence_title"),
        ("screening.evidence_keywords", "evidence_keywords"),
        ("screening.evidence_abstract", "evidence_abstract"),
        ("screening.notes", "notes"),
        ("decision_rationale_auto", "decision_rationale_auto"),
        ("pipeline.model", "phase1_model"),
        ("pipeline.service_tier", "phase1_service_tier"),
        ("pipeline.prompt_version", "phase1_prompt_version"),
        ("pipeline.timestamp_utc", "phase1_timestamp_utc"),
        ("validation_warnings", "validation_warnings"),
    ]
    write_xlsx(results, output_dir / "phase1_screening_master.xlsx", columns, sheet_name="phase1")



def _read_jsonl_records(path: str | Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    with Path(path).open("r", encoding="utf-8") as f:
        for line_no, line in enumerate(f, 1):
            if not line.strip():
                continue
            try:
                rows.append(json.loads(line))
            except Exception as exc:
                raise ValueError(f"Invalid JSONL in {path} line {line_no}: {exc}") from exc
    return rows


def load_phase1_input_records(inputs: list[str | Path]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Load Phase-1 records from the exact export basis.

    v5.7.1 addition: import-responses can use the already exported
    phase1_normalized_records.jsonl as the stable record_id source. This avoids
    record_id drift when the .bib changed after the batch export or when parser /
    dedupe behaviour differs between runs.
    """
    paths = [Path(p) for p in inputs]
    if paths and all(p.suffix.lower() == ".jsonl" for p in paths):
        records: list[dict[str, Any]] = []
        for p in paths:
            rows = _read_jsonl_records(p)
            for row in rows:
                if "record_id" not in row:
                    raise ValueError(f"JSONL input {p} contains a row without record_id.")
            records.extend(rows)
        return records, []
    return load_records(inputs)


def normalize_text(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _extract_user_prompt_from_batch_request_obj(obj: dict[str, Any]) -> str:
    body = obj.get("body") or {}
    inputs = body.get("input") or []
    for item in inputs:
        if item.get("role") != "user":
            continue
        for content in item.get("content") or []:
            if isinstance(content, dict) and content.get("type") in {"input_text", "text"}:
                txt = content.get("text")
                if isinstance(txt, str):
                    return txt
    return ""


def _line_value(prompt: str, key: str) -> str:
    if key == "abstract":
        m = re.search(r"(?ms)^abstract:\s*(.*?)(?:\n\s*\nReturn only JSON|\Z)", prompt)
        return normalize_text(m.group(1)) if m else ""
    m = re.search(rf"(?m)^{re.escape(key)}:\s*(.*)$", prompt)
    return normalize_text(m.group(1)) if m else ""


def canonicalish_title(text: str | None) -> str:
    text = (text or "").lower()
    text = re.sub(r"[^a-z0-9 ]+", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def doi_or_title_key(doi: str | None, title: str | None) -> str:
    d = (doi or "").strip().lower()
    return f"doi:{d}" if d else f"title:{canonicalish_title(title)}"


def load_records_from_batch_input_jsonl(path: str | Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Reconstruct exact Phase-1 record context from phase1_openai_batch.jsonl."""
    records: list[dict[str, Any]] = []
    seen: set[str] = set()
    with Path(path).open("r", encoding="utf-8") as f:
        for line_no, line in enumerate(f, 1):
            if not line.strip():
                continue
            try:
                obj = json.loads(line)
            except Exception as exc:
                raise ValueError(f"Invalid batch input JSONL in {path} line {line_no}: {exc}") from exc
            prompt = _extract_user_prompt_from_batch_request_obj(obj)
            rid = _line_value(prompt, "record_id") or str(obj.get("custom_id") or "").strip()
            if not rid:
                raise ValueError(f"Could not reconstruct record_id from batch input line {line_no}.")
            if rid in seen:
                raise ValueError(f"Duplicate record_id in batch input line {line_no}: {rid}")
            seen.add(rid)
            keywords_raw = _line_value(prompt, "keywords")
            keywords = [normalize_text(k) for k in re.split(r"\s*;\s*", keywords_raw) if normalize_text(k)]
            title = _line_value(prompt, "title")
            doi = _line_value(prompt, "doi")
            records.append({
                "record_id": rid,
                "source_file": str(path),
                "source_format": "openai_batch_input_jsonl",
                "raw_id": None,
                "entry_type": _line_value(prompt, "entry_type") or None,
                "title": title or None,
                "abstract": _line_value(prompt, "abstract") or None,
                "keywords": keywords,
                "authors": [],
                "year": _line_value(prompt, "year") or None,
                "venue": _line_value(prompt, "venue") or None,
                "doi": doi or None,
                "url": None,
                "publisher": _line_value(prompt, "publisher") or None,
                "notes": None,
                "normalized_title": canonicalish_title(title),
                "dedupe_key": doi_or_title_key(doi, title),
            })
    return records, []
def load_phase1_import_basis(
    inputs: list[str | Path], request_jsonl: str | Path
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    """Use the exported normalized JSONL as the authoritative import basis.

    The request JSONL remains an independent identity check. This preserves
    Phase-0 identity, manual-adjudication, and PDF provenance while still
    preventing record-ID drift between export and import.
    """
    input_records, duplicates = load_phase1_input_records(inputs)
    request_records, _ = load_records_from_batch_input_jsonl(request_jsonl)
    input_ids = [str(r.get("record_id") or "") for r in input_records]
    request_ids = [str(r.get("record_id") or "") for r in request_records]
    if input_ids != request_ids:
        missing_from_input = [rid for rid in request_ids if rid not in set(input_ids)]
        missing_from_requests = [rid for rid in input_ids if rid not in set(request_ids)]
        raise ValueError(
            "Phase-1 import basis mismatch between normalized input and request JSONL. "
            f"input_rows={len(input_ids)} request_rows={len(request_ids)} "
            f"missing_from_input={missing_from_input[:20]} "
            f"missing_from_requests={missing_from_requests[:20]}"
        )
    return input_records, duplicates, {
        "basis": "normalized_input_jsonl_with_request_id_crosscheck",
        "records": len(input_records),
        "request_records": len(request_records),
        "ids_exact_order_match": True,
        "phase0_context_records": sum(
            1 for r in input_records if any(k in r for k in ["phase0", "identity", "manual_adjudication", "current_pdf"])
        ),
    }


def main() -> None:
    ap = argparse.ArgumentParser(description="Phase 1: CTI SLR Title/Keyword/Abstract screening")
    ap.add_argument("-i", "--input", nargs="+", required=True, help=".bib/.ris file(s), directories, or stable-ID .jsonl records from Phase 0")
    ap.add_argument("-o", "--output-dir", default="phase1_out")
    ap.add_argument("--mode", choices=["export", "api", "import-responses"], default="export")
    ap.add_argument("--responses-dir", help="Directory with response_*.json files for import-responses")
    ap.add_argument("--responses-jsonl", help="JSONL file with one model response or OpenAI batch result per line for import-responses")
    ap.add_argument("--request-jsonl", help="Original phase1_openai_batch.jsonl used to create the batch; safest import basis if record_id drift occurs")
    ap.add_argument("--model", default="gpt-5.6-luna")
    ap.add_argument("--service-tier", choices=["auto", "flex"], default="auto")
    ap.add_argument("--sleep", type=float, default=0.0)
    ap.add_argument("--write-batch-jsonl", action="store_true")
    ap.add_argument("--max-output-tokens", type=int, default=1800, help="Max output tokens per API call/request; billing uses actual output, this is a cap.")
    args = ap.parse_args()

    out = ensure_dir(args.output_dir)
    import_basis_meta: dict[str, Any] | None = None
    if args.mode == "import-responses" and args.request_jsonl:
        records, duplicates, import_basis_meta = load_phase1_import_basis(args.input, Path(args.request_jsonl))
    else:
        records, duplicates = load_phase1_input_records(args.input)
    save_jsonl(out / "phase1_normalized_records.jsonl", records)
    if import_basis_meta is not None:
        save_json(out / "phase1_import_basis.json", import_basis_meta)
    save_json(out / "phase1_duplicates.json", duplicates)
    write_xlsx(records, out / "phase1_normalized_records.xlsx", [
        ("record_id", "record_id"), ("source_file", "source_file"), ("source_format", "source_format"),
        ("entry_type", "entry_type"), ("title", "title"), ("year", "year"), ("venue", "venue"),
        ("doi", "doi"), ("keywords", "keywords"), ("abstract", "abstract"), ("dedupe_key", "dedupe_key"),
    ], sheet_name="normalized")

    if args.mode == "export":
        batch_entries = export_requests(records, out, args.model, args.service_tier, max_output_tokens=args.max_output_tokens)
        if args.write_batch_jsonl:
            build_batch_jsonl(batch_entries, out / "phase1_openai_batch.jsonl")
        print(f"Wrote normalized records, prompts, and API request files to {out}")
        return

    if args.mode == "api":
        results = api_mode(records, out, args.model, args.service_tier, args.sleep, max_output_tokens=args.max_output_tokens)
        export_master(results, out)
        print(f"Wrote API results to {out}")
        return

    if args.responses_jsonl:
        results = import_responses_jsonl(records, Path(args.responses_jsonl))
    else:
        responses_dir = Path(args.responses_dir or out / "raw_api_responses")
        results = import_responses(records, responses_dir)
    for row in results:
        row["pipeline"] = build_pipeline_meta(
            phase="phase1",
            model=args.model,
            service_tier=args.service_tier,
            prompt_version=PROMPT_VERSION,
        )
        row["pipeline"]["phase1_guardrail_version"] = GUARDRAIL_VERSION
    export_master(results, out)
    print(f"Imported responses and wrote master outputs to {out}")


if __name__ == "__main__":
    main()
