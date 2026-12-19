from __future__ import annotations

import csv
import functools
import hashlib
import io
import json
import os
import re
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Iterator
from pipeline_contracts import derive_phase2_decision

try:
    import requests
except ImportError:  # pragma: no cover
    requests = None

try:
    import fitz  # PyMuPDF
    try:
        fitz.TOOLS.mupdf_display_errors(False)
        fitz.TOOLS.mupdf_display_warnings(False)
    except Exception:
        pass
except ImportError:  # pragma: no cover
    fitz = None

try:
    import pdfplumber
except ImportError:  # pragma: no cover
    pdfplumber = None

try:
    from PIL import Image
except ImportError:  # pragma: no cover
    Image = None

try:
    import pytesseract
except ImportError:  # pragma: no cover
    pytesseract = None

try:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
except ImportError:  # pragma: no cover
    Workbook = None
    Alignment = Font = PatternFill = None


# ---------------------------------------------------------------------------
# Shared term lists (pipeline/term_lists.json)
# ---------------------------------------------------------------------------
# Every word list the pipeline compares text against lives in term_lists.json.
# The file is read lazily, so modules that never match terms (for example the
# Colab semantic step) do not need it. Do not copy terms into code: add them to
# the JSON. term_lists_selftest.py fails when a list reappears in a module.

TERM_LISTS_PATH = Path(__file__).resolve().with_name("term_lists.json")
_TERM_LISTS: dict[str, Any] | None = None


def _resolve_term_refs(name: str, lists: dict[str, Any], stack: tuple[str, ...] = ()) -> list[str]:
    if name not in lists:
        raise KeyError(f"term_lists.json: unknown list {name!r} (referenced from {stack[-1] if stack else 'code'})")
    if name in stack:
        raise ValueError(f"term_lists.json: circular reference {' -> '.join(stack + (name,))}")
    out: list[str] = []
    for raw in lists[name].get("terms") or []:
        term = str(raw).strip()
        items = _resolve_term_refs(term[1:], lists, stack + (name,)) if term.startswith("@") else [term.casefold()]
        for item in items:
            if item and item not in out:
                out.append(item)
    return out


def load_term_lists(path: str | Path | None = None, *, reload: bool = False) -> dict[str, Any]:
    """Load and resolve term_lists.json once per process."""
    global _TERM_LISTS
    if _TERM_LISTS is not None and not reload and path is None:
        return _TERM_LISTS
    source = Path(path) if path else TERM_LISTS_PATH
    raw_bytes = source.read_bytes()
    data = json.loads(raw_bytes.decode("utf-8"))
    lists = data.get("lists") or {}
    data["_resolved"] = {name: _resolve_term_refs(name, lists) for name in lists}
    data["_sha256"] = hashlib.sha256(raw_bytes).hexdigest()
    data["_path"] = str(source)
    if path is None:
        _TERM_LISTS = data
    return data


def term_lists_provenance() -> dict[str, str | None]:
    """Version and SHA-256 of term_lists.json for run metadata (None if the file is absent)."""
    try:
        data = load_term_lists()
    except FileNotFoundError:
        return {"term_lists_version": None, "term_lists_sha256": None}
    return {"term_lists_version": str(data.get("term_lists_version")), "term_lists_sha256": data["_sha256"]}


def term_list(name: str) -> list[str]:
    """Return a resolved list (references expanded, lower-case, duplicates removed)."""
    resolved = load_term_lists()["_resolved"]
    if name not in resolved:
        raise KeyError(f"term_lists.json has no list {name!r}")
    return list(resolved[name])


def combo_list(name: str) -> list[tuple[str, ...]]:
    combos = (load_term_lists().get("combos") or {}).get(name)
    if combos is None:
        raise KeyError(f"term_lists.json has no combo list {name!r}")
    return [tuple(str(t).casefold() for t in combo) for combo in combos.get("combos") or []]


def cue_buckets() -> dict[str, dict[str, Any]]:
    """Weighted keyword buckets: {bucket: {"rq_group": ..., "weights": {term: weight}}}."""
    buckets = ((load_term_lists().get("weighted_cues") or {}).get("buckets")) or {}
    return {
        name: {
            "rq_group": str(spec.get("rq_group") or "general"),
            "weights": {str(t).casefold(): float(w) for t, w in (spec.get("weights") or {}).items()},
        }
        for name, spec in buckets.items()
    }


def cue_buckets_for_group(group: str) -> list[str]:
    return [name for name, spec in cue_buckets().items() if spec["rq_group"] == group]


def phase1_screen_terms() -> dict[str, list[str]]:
    """Phase-1 screening groups: cue-bucket words, referenced lists and abstract-only extras."""
    groups = ((load_term_lists().get("phase1_screen_groups") or {}).get("groups")) or {}
    buckets = cue_buckets()
    out: dict[str, list[str]] = {}
    for group, spec in groups.items():
        terms: list[str] = []
        for bucket in spec.get("cue_buckets") or []:
            terms.extend(buckets[bucket]["weights"].keys())
        for name in spec.get("lists") or []:
            terms.extend(term_list(name))
        terms.extend(str(t).casefold() for t in spec.get("extra_terms") or [])
        out[group] = list(dict.fromkeys(terms))
    return out


def section_heading_words() -> list[tuple[str, list[str]]]:
    headings = ((load_term_lists().get("section_headings") or {}).get("headings")) or {}
    return [(section, [str(w).casefold() for w in words]) for section, words in headings.items()]


def label_routing() -> dict[str, Any]:
    return load_term_lists().get("label_routing") or {}


def model_reference_groups() -> tuple[list[tuple[str, list[str]]], str]:
    """Ordered (group, terms) pairs for RQ2 models_referenced, plus the fallback group."""
    spec = load_term_lists().get("model_reference_groups") or {}
    lists = load_term_lists().get("lists") or {}
    groups: list[tuple[str, list[str]]] = []
    for group, raw_terms in (spec.get("groups") or {}).items():
        terms: list[str] = []
        for raw in raw_terms:
            raw = str(raw).strip()
            for item in (_resolve_term_refs(raw[1:], lists) if raw.startswith("@") else [raw.casefold()]):
                if item not in terms:
                    terms.append(item)
        groups.append((group, terms))
    return groups, str(spec.get("fallback") or "other")


def process_model_types() -> list[tuple[str, list[str]]]:
    """Ordered (process_model_type, terms) pairs for RQ2 (term_lists.json: model_reference_groups.process_model_types)."""
    spec = ((load_term_lists().get("model_reference_groups") or {}).get("process_model_types") or {}).get("types") or {}
    return [(str(name), [str(t).casefold() for t in terms]) for name, terms in spec.items()]


def prompt_examples(name: str) -> list[str]:
    """Examples named in a model prompt, as written there (term_lists.json: prompt_examples)."""
    spec = (load_term_lists().get("prompt_examples") or {}).get(name)
    if not isinstance(spec, dict):
        raise KeyError(f"term_lists.json has no prompt_examples entry {name!r}")
    return [str(x) for x in spec.get("examples") or []]


def join_examples(examples: Iterable[str]) -> str:
    """'a, b or c' for prompt text."""
    items = [str(x) for x in examples]
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " or " + items[-1]


# The research questions as stated in protocol/RQs.docx; the Phase-2 and Phase-3
# prompts quote them from here.
RESEARCH_QUESTIONS = {
    "rq1": 'How is CTI defined in the literature, and how do definitions differ in object, purpose, form, context and the underlying meaning of "intelligence"?',
    "rq2": "How is CTI conceptualized as a process of creation, sharing and usage, including triggers, transformation mechanisms, actors, artifacts and feedback relations?",
    "rq3": "How has the CTI field evolved over time in research trends, methodologies, thematic emphases and especially AI/ML/LLM-related developments, and how do these shifts relate to definitional and processual changes?",
}


# How an evidence atom is shown to the model in Phase 2 and Phase 3. The prompts
# describe exactly this form; retrieval labels (rq hints, roles, query families)
# are not shown because the model judges the text itself.
ATOM_LINE_FORMAT = "ID | p.<page> | section=<section> :: text"


def format_atom_line(atom_id: str, atom: dict[str, Any], text: str) -> str:
    page = atom.get("page")
    section = str(atom.get("section_hint") or "").strip() or "unknown"
    return f"{atom_id} | p.{page if page not in (None, '') else '?'} | section={section} :: {text}"


def normalize_for_matching(text: str | None) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip().casefold()


# ---------------------------------------------------------------------------
# Sentence boundaries: one rule for the Phase-1 abstract units, the full-text chunks
# and the evidence atoms. A boundary is whitespace after . ! ? that is followed by an
# uppercase letter, a digit, a quote or an opening bracket - but not after an
# abbreviation or an initial ("Gupta et al. (2020) suggest", "e.g. [3]", "Fig. 2",
# "J. Smith", "U.S. agencies"): a split there cuts a sentence, and its citation, in two.
# Text segmentation, not vocabulary: words that often end a sentence ("app", "art",
# "etc") are deliberately not listed, because a missed boundary only joins two
# sentences while a false one breaks one.
# ---------------------------------------------------------------------------
SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+(?=(?:[A-Z0-9\"'\(\[]|[A-Z][a-z]))")
NON_FINAL_ABBREVIATIONS = frozenset({
    "al", "e.g", "i.e", "cf", "vs", "viz", "resp", "approx", "ca",
    "fig", "figs", "eq", "eqs", "eqn", "tab", "tabs", "sec", "sect", "secs", "ch", "chap",
    "def", "alg", "thm", "lem", "prop", "ref", "refs", "no", "nos", "vol", "vols", "pp", "ed", "eds",
    "ibid", "op", "para", "dr", "mr", "mrs", "ms", "prof", "jr", "sr", "st", "inc", "ltd", "corp", "co",
})
_INITIALISM_RE = re.compile(r"(?:[a-z]\.)*[a-z]")  # "j" (J. Smith), "u.s" (U.S.), "w.r.t"
_LAST_TOKEN_RE = re.compile(r"(\S+)$")
_NEXT_WORD_RE = re.compile(r"([A-Za-z]+)(?=[\s,;:]|$)")
# After "et al.", a company suffix or an initial (not after "e.g.", "Fig.", "No." ...), a
# capitalised function word still starts a new sentence: "... proposed by Smith et al. The
# authors ...", "... and the U.S. It ...", "... by FireEye Inc. It mentions ...".
_SENTENCE_FINAL_ABBREVIATIONS = frozenset({"al", "inc", "ltd", "corp", "co"})
SENTENCE_STARTERS = frozenset({
    "The", "This", "These", "That", "Those", "It", "Its", "We", "Our", "They", "Their", "There", "Such",
    "In", "A", "An", "As", "For", "To", "On", "At", "By", "With", "While", "When", "If", "Although", "Since",
    "However", "Moreover", "Furthermore", "Therefore", "Thus", "Hence", "Here", "Finally", "Also", "Overall",
    "Both", "Each", "All", "Most", "Many", "Some", "One", "Another",
})


def sentence_boundaries(text: str) -> list[re.Match[str]]:
    """The matches of SENTENCE_SPLIT_RE in ``text`` that end a sentence (none after an abbreviation or initial)."""
    out: list[re.Match[str]] = []
    for m in SENTENCE_SPLIT_RE.finditer(text):
        last = _LAST_TOKEN_RE.search(text[max(0, m.start() - 40):m.start()])
        word = last.group(1) if last else ""
        if word.endswith("."):
            core = word[:-1].lstrip("([{\"'").lower()
            listed = core in NON_FINAL_ABBREVIATIONS
            if listed or _INITIALISM_RE.fullmatch(core):
                nxt = _NEXT_WORD_RE.match(text, m.end())
                starter = nxt is not None and nxt.group(1) in SENTENCE_STARTERS
                if not (starter and (core in _SENTENCE_FINAL_ABBREVIATIONS or not listed)):
                    continue
        out.append(m)
    return out


def split_at_boundaries(text: str, max_chars: int) -> list[str]:
    """Split a text longer than max_chars at a clause boundary (; : , dash) or a space, never
    inside a word; one token longer than max_chars (a URL) is the only hard cut. Shared by
    the chunker (sentences longer than a chunk) and the atomizer (rc4)."""
    pieces: list[str] = []
    rest = (text or "").strip()
    while len(rest) > max_chars:
        window = rest[:max_chars + 1]
        cut = -1
        for pat in (r"[;:]\s", r",\s", r"\s[-\u2013\u2014]\s", r"\s"):
            ends = [m.end() for m in re.finditer(pat, window) if m.end() >= max_chars * 0.5]
            if ends:
                cut = ends[-1]
                break
        if cut <= 0:
            cut = max_chars
        pieces.append(rest[:cut].strip())
        rest = rest[cut:].strip()
    if rest:
        pieces.append(rest)
    return pieces


def split_sentences(text: str) -> list[str]:
    """``SENTENCE_SPLIT_RE.split(text)`` without the splits after abbreviations and initials.

    For text without such a period the result is identical to the plain split.
    """
    parts: list[str] = []
    start = 0
    for m in sentence_boundaries(text):
        parts.append(text[start:m.start()])
        start = m.end()
    parts.append(text[start:])
    return parts


@functools.lru_cache(maxsize=None)
def _term_matcher(term: str) -> re.Pattern[str] | str:
    """Compile one term according to the matching rule in term_lists.json.

    Letters/digits only: whole word. Trailing *: word starts with the term.
    Leading *: word ends with the term. Anything else: phrase anywhere.
    """
    norm = normalize_for_matching(term)
    head = norm.startswith("*")
    tail = norm.endswith("*") and len(norm) > 1
    core_term = norm.strip("*")
    if not core_term:
        return ""
    if not re.fullmatch(r"[a-z0-9]+", core_term):
        return core_term
    left = "" if head else r"(?<![a-z0-9])"
    right = "" if tail else r"(?![a-z0-9])"
    return re.compile(left + re.escape(core_term) + right)


def term_present(text: str | None, term: str, *, normalized: bool = False) -> bool:
    """True when term occurs in text under the shared matching rule."""
    hay = text if normalized else normalize_for_matching(text)
    if not hay or not term:
        return False
    matcher = _term_matcher(term)
    if isinstance(matcher, str):
        return bool(matcher) and matcher in hay
    return matcher.search(hay) is not None


def matched_terms(text: str | None, terms: Iterable[str], max_terms: int | None = None) -> list[str]:
    hay = normalize_for_matching(text)
    hits: list[str] = []
    for term in terms:
        if term not in hits and term_present(hay, term, normalized=True):
            hits.append(term)
            if max_terms is not None and len(hits) >= max_terms:
                break
    return hits


def contains_any(text: str | None, terms: Iterable[str]) -> bool:
    hay = normalize_for_matching(text)
    return any(term_present(hay, term, normalized=True) for term in terms)


def remove_terms(text: str | None, terms: Iterable[str]) -> str:
    """Normalized text with every occurrence of the terms replaced by a separator."""
    hay = normalize_for_matching(text)
    for term in terms:
        matcher = _term_matcher(term)
        if isinstance(matcher, str):
            if matcher:
                hay = hay.replace(matcher, " | ")
        else:
            hay = matcher.sub(" | ", hay)
    return hay


def combo_match(text: str | None, combos: Iterable[tuple[str, ...]]) -> bool:
    hay = normalize_for_matching(text)
    return any(all(term_present(hay, term, normalized=True) for term in combo) for combo in combos)


def _label_rule_matches(rule: dict[str, Any], label: str) -> bool:
    value = str(label or "").casefold()
    if any(value == str(x).casefold() for x in rule.get("equals") or []):
        return True
    return any(str(x).casefold() in value for x in rule.get("contains") or [])


def gate_label_roles(labels: Iterable[str]) -> set[str]:
    """Phase-2 gate: packet roles implied by semantic families and keyword buckets."""
    rules = (label_routing().get("gate_sections") or {}).get("rules") or []
    roles: set[str] = set()
    for label in labels:
        for rule in rules:
            if _label_rule_matches(rule, label):
                roles.add(str(rule["role"]))
    return roles


def atom_quota_group(labels: Iterable[str]) -> str:
    """Evidence atoms: the first matching rule decides the quota group."""
    labels = list(labels)
    for rule in (label_routing().get("atom_quota_groups") or {}).get("rules") or []:
        if any(_label_rule_matches(rule, label) for label in labels):
            return str(rule["group"])
    return "general"


def label_in_track(labels: Iterable[str], track: str) -> bool:
    """Phase 3: True when any label belongs to the RQ track packet."""
    rule = ((label_routing().get("phase3_tracks") or {}).get("tracks") or {}).get(track)
    if rule is None:
        return True
    return any(_label_rule_matches(rule, label) for label in labels)


PHASE1_ENUMS = {
    "S1_cyber_context": ["explicit", "probable", "absent"],
    "S2_cti_signal": [
        "explicit_cti",
        "explicit_ti_in_cyber_context",
        "indicator_sharing_only",
        "intel_adjacent",
        "absent",
    ],
    "S3_cti_centrality_tka": ["core", "substantial", "peripheral", "buzzword_only", "unclear"],
    "S4_document_scholarliness": ["scholarly", "authoritative_grey", "non_scholarly", "unclear"],
    "S5_study_nature_guess": [
        "empirical", "conceptual", "review", "design_science", "standard_spec", "mapping", "other", "unclear"
    ],
    "decision": ["include_candidate", "maybe_fulltext", "exclude"],
    # Keep the full EX set here so model outputs can be parsed and then downgraded by guardrails.
    "exclude_code": [None, "EX1", "EX2", "EX3", "EX4", "EX5", "EX6", "EX7", "EX8", "EX9"],
    "confidence": ["HIGH", "MEDIUM", "LOW"],
}

PHASE2_ENUMS = {
    "rq1_definition_substance": ["eligible", "not_eligible", "unclear"],
    "rq2_process_substance": ["eligible", "not_eligible", "unclear"],
    "rq2_structural_elements_detected": [
        "trigger", "input", "activity", "artifact", "actor", "mechanism",
        "governance", "barrier", "outcome", "feedback"
    ],
    "workstream_b_reason": [
        "rq3_mapping", "secondary_study", "standards_or_format_context",
        "ai_ml_llm_trend", "methodology_mapping", "thematic_shift",
        "community_practice_context", "low_substance_cti_background",
        "excluded_or_not_applicable"
    ],
    "rq3_relevance_type": [
        "trend_field_mapping", "methodology", "thematic_shift", "ai_ml_llm",
        "community_practice", "standards_formats", "secondary_synthesis", "none"
    ],
    "exclude_code": [None, "EX1", "EX2", "EX3", "EX4", "EX5", "EX6", "EX7", "EX8", "EX9"],
    "confidence": ["HIGH", "MEDIUM", "LOW"],
}

CODEBOOK_VERSION = "4.1"
CODEBOOK_STATUS = "frozen"
# rc8 (09.11.2026): M2, L7 (rc3, rc4), stated-only D30-D33 (rc7, A/B test), RQ2 scope D34-D39 (recall check), RQ3
# vocabulary D40 (J7 on the A/B run) applied; frozen for the S500 and full-corpus runs
# (protocol/Codebook_v4_rc8_freeze_2026-11-09.md). A later change needs version 4.1.
# rc9 (10.11.2026): rc8 plus D41 (RQ2 instance origin, preflight audit), re-frozen before the S500 start
# (protocol/Codebook_v4_rc9_freeze_2026-11-10.md)
# 4.1 (19.11.2026): S500 findings D42-D47 for the full-corpus run (protocol/Codebook_v4_1_freeze_2026-11-19.md)
CODEBOOK_RELEASE_CANDIDATE = "4.1"

A6_LEGACY_ALIASES = {
    "creation": "collection",
    "sharing": "dissemination_sharing",
    "usage": "application_use",
}

PHASE3_ENUMS = {
    # Legacy definition_type remains readable at compatibility boundaries only.
    "definition_type": ["DT1_author", "DT2_cited", "DT3_implicit"],
    "definition_explicitness": ["explicit", "strong_implicit"],
    "definition_provenance": ["current_paper_statement", "cited_source", "composite_synthesis", "unresolved"],
    "definition_cell_support": ["definition_stated", "context_stated", "analytically_derived"],
    "A1_object": [
        "data", "information", "knowledge", "intelligence_product", "process",
        "capability_service", "system_platform", "collection", "analysis", "representation", "other"
    ],
    "A2_form": [
        "ioc", "ttp", "report", "feed", "signature_rule", "score_rating",
        "graph_relationship", "structured_object", "taxonomy_ontology", "playbook", "other"
    ],
    "A3_subject": [
        "generic_threat", "threat_actor", "campaign_operation", "malware_tooling", "vulnerability",
        "infrastructure", "incident_breach", "tactics_behavior", "risk_impact", "other"
    ],
    "A4_purpose": [
        "detection", "prevention_hardening", "response_mitigation", "hunting",
        "attribution", "prioritization", "decision_support", "risk_management",
        "situational_awareness", "forecasting", "other"
    ],
    "A5_consumer": [
        "security_practitioner", "business_stakeholder", "soc_analyst", "incident_response",
        "threat_hunting", "management_executive", "risk_compliance", "devsecops_engineering",
        "mssp", "government_cert_csirt", "community_consortium", "other"
    ],
    "A6_process_link": [
        "collection", "processing", "analysis", "production",
        "dissemination_sharing", "application_use", "feedback_learning", "other"
    ],
    "A7_scope": [
        "cybersecurity_domain", "organizational_internal", "inter_organizational",
        "sector_specific", "strategic_level", "operational_level", "tactical_level",
        "trust_governance_context", "other"
    ],
    "A8_sources": [
        "telemetry_logs", "network_sensor", "endpoint_edr", "malware_samples", "osint",
        "vendor_feeds", "community_sharing", "human_sources_humint", "incident_reports",
        "vuln_databases", "other"
    ],
    "A9_quality": [
        "timely", "relevant", "accurate", "validated_verifiable", "contextualized",
        "complete", "consistent", "trusted", "provenance", "ingestible", "tailored", "usable",
        "confidence_uncertainty", "other"
    ],
    "A10_actionability": ["explicit", "implicit", "none"],
    "A11_temporality": ["predictive", "current_near_real_time", "retrospective", "unspecified"],
    # A12_level is the analytical T/O/S projection. Source labels are stored losslessly elsewhere.
    "A12_level": ["tactical", "operational", "strategic", "mixed", "not_projected"],
    "source_reported_level": ["technical", "tactical", "operational", "strategic", "other"],
    "A13_boundary": [
        "vs_threat_data", "vs_security_analytics", "vs_competitive_intelligence",
        "vs_osint_only", "vs_indicators_only", "other"
    ],
    "paper_type": [
        "empirical", "conceptual", "design_science", "survey", "sok", "case_study",
        "experiment", "simulation", "mixed_methods", "other"
    ],
    "cti_centrality": ["core", "substantial", "peripheral"],
    "rq2_contribution": ["applies_existing", "extends", "proposes_new", "critiques", "evaluates", "none"],
    "rq2_evaluation_scope": [
        "none", "self_evaluation_of_proposed_artifact", "evaluation_of_existing_cti_process_or_model",
        "comparative_evaluation", "field_level_evaluation", "unclear"
    ],
    "rq2_presence": ["present", "absent", "unclear"],
    "rq2_trigger": [
        "incident",
        "campaign_observation",
        "vulnerability_disclosure",
        "malware_discovery",
        "sensor_anomaly",
        "strategic_requirement",
        "intelligence_requirement",
        "risk_assessment_need",
        "regulatory_or_compliance_need",
        "community_or_partner_request",
        "unknown_or_unspecified",
    ],

    "rq2_input_source": [
        "telemetry_logs",
        "network_sensor",
        "endpoint_edr",
        "malware_samples",
        "osint",
        "vendor_feeds",
        "community_sharing",
        "incident_reports",
        "vuln_databases",
        "dark_web_sources",
        "honeypots",
        "sandbox_analysis",
        "human_expert_analysis",
        "third_party_reports",
        "unknown_or_unspecified",
    ],

    "rq2_transformation_activity": [
        "collection",
        "filtering_selection",
        "normalization",
        "enrichment",
        "correlation",
        "aggregation",
        "validation_verification",
        "analysis_interpretation",
        "contextualization",
        "prioritization_scoring",
        "production_packaging",
        "automation_or_ml_inference",
        "human_analytic_judgment",
        "unknown_or_unspecified",
    ],

    "rq2_artifact": [
        "ioc",
        "ttp",
        "threat_report",
        "feed",
        "signature_rule",
        "score_rating",
        "graph_relationship",
        "structured_object",
        "taxonomy_ontology",
        "playbook",
        "threat_actor_profile",
        "campaign_profile",
        "vulnerability_advisory",
        "malware_analysis_report",
        "detection_content",
        "unknown_or_unspecified",
    ],

    "rq2_sharing_mechanism": [
        "stix_taxii",
        "misp",
        "openioc",
        "cybox",
        "api_platform",
        "tip_platform",
        "isac_isao",
        "cert_csirt_channel",
        "report_exchange",
        "feed_subscription",
        "email_or_mailing_list",
        "repository_or_portal",
        "bilateral_exchange",
        "community_forum",
        "unknown_or_unspecified",
    ],

    "rq2_governance": [
        "trust",
        "access_control",
        "anonymization",
        "tlp",
        "legal_privacy_constraints",
        "sharing_agreement",
        "reciprocity",
        "provenance",
        "confidence_signaling",
        "quality_control",
        "standardization",
        "incentive_alignment",
        "unknown_or_unspecified",
    ],

    "rq2_barrier": [
        "lack_of_trust",
        "poor_data_quality",
        "lack_of_context",
        "interoperability_problem",
        "legal_privacy_constraint",
        "confidentiality_sensitivity",
        "lack_of_incentives",
        "free_riding",
        "information_overload",
        "false_positives",
        "timeliness_problem",
        "resource_or_skill_gap",
        "standard_adoption_problem",
        "unknown_or_unspecified",
    ],

    "rq2_usage_context": [
        "detection_engineering",
        "threat_hunting",
        "incident_response",
        "vulnerability_management",
        "risk_management",
        "security_operations",
        "strategic_decision_support",
        "situational_awareness",
        "attribution_analysis",
        "prioritization_triage",
        "security_awareness",
        "policy_or_governance",
        "unknown_or_unspecified",
    ],

    "rq2_action": [
        "detect",
        "block",
        "hunt",
        "patch",
        "prioritize",
        "investigate",
        "attribute",
        "mitigate",
        "respond",
        "alert",
        "tune_controls",
        "generate_rule",
        "share_further",
        "brief_decision_makers",
        "unknown_or_unspecified",
    ],

    "rq2_outcome": [
        "improved_detection",
        "faster_response",
        "better_prioritization",
        "improved_situational_awareness",
        "risk_reduction",
        "improved_prevention",
        "improved_hunting",
        "improved_attribution",
        "improved_decision_making",
        "improved_collaboration",
        "reduced_false_positives",
        "automation_support",
        "unknown_or_unspecified",
    ],

    "rq2_feedback_source": [
        "detection_results",
        "false_positive_feedback",
        "incident_outcomes",
        "analyst_validation",
        "response_effectiveness",
        "consumer_requirements",
        "new_sightings",
        "partner_feedback",
        "rule_performance",
        "post_incident_review",
        "unknown_or_unspecified",
    ],

    "rq2_feedback_mechanism": [
        "enrichment",
        "correction",
        "revocation",
        "rescoring",
        "revalidation",
        "resharing",
        "rule_update",
        "model_update",
        "process_improvement",
        "requirements_update",
        "unknown_or_unspecified",
    ],

    "rq2_process_model_type": [
        "linear",
        "cyclical",
        "lifecycle",
        "pipeline",
        "socio_technical",
        "platform_workflow",
        "intelligence_cycle",
        "sharing_network",
        "implicit",
        "none",
    ],

    "rq2_process_completeness": [
        "creation_only",
        "sharing_only",
        "usage_only",
        "creation_sharing",
        "sharing_usage",
        "creation_usage",
        "creation_sharing_usage",
        "creation_sharing_usage_feedback",
        "partial_or_unclear",
        "none",
    ],

    "rq2_quality_dimension": [
        "relevance",
        "timeliness",
        "accuracy",
        "completeness",
        "contextualization",
        "actionability",
        "ingestibility",
        "trust_provenance",
        "validity_verifiability",
        "consistency",
        "confidence",
        "unknown_or_unspecified",
    ],

    "rq2_quality_scope": [
        "artifact_quality",
        "report_quality",
        "source_quality",
        "sharing_quality",
        "use_quality",
        "consumer_fit",
        "process_quality",
        "unknown_or_unspecified",
    ],
    "confidence": ["HIGH", "MEDIUM", "LOW"],
}


def canonicalize_a6_process_links(values: Iterable[str] | None) -> list[str]:
    """Normalize legacy A6 aliases into the v4 canonical vocabulary."""
    out: list[str] = []
    allowed = set(PHASE3_ENUMS["A6_process_link"])
    for raw in values or []:
        value = A6_LEGACY_ALIASES.get(str(raw), str(raw))
        if value in allowed and value not in out:
            out.append(value)
    return out


def compute_other_rate(rows: Iterable[dict[str, Any]], field: str) -> dict[str, Any]:
    """J7 v4 audit: other-bearing instances divided by non-empty instances."""
    numerator = 0
    denominator = 0
    for row in rows:
        raw = row.get(field)
        values = raw if isinstance(raw, list) else ([] if raw in {None, ""} else [raw])
        values = [str(v) for v in values if str(v).strip()]
        if not values:
            continue
        denominator += 1
        if "other" in values:
            numerator += 1
    rate = numerator / denominator if denominator else 0.0
    return {
        "field": field, "instances_with_other": numerator,
        "instances_with_nonempty_axis": denominator, "other_rate": round(rate, 6),
        "threshold": 0.05, "vocabulary_review_required": bool(denominator and rate > 0.05),
    }


def ensure_dir(path: str | Path) -> Path:
    p = Path(path)
    p.mkdir(parents=True, exist_ok=True)
    return p


def normalize_whitespace(text: str | None) -> str | None:
    if text is None:
        return None
    return re.sub(r"\s+", " ", text).strip()


# ---------------------------------------------------------------------------
# Central document extraction sanitation and probing
# ---------------------------------------------------------------------------
# This is the single productively used extraction sanitation layer for PDF/XML
# evidence building. Do not duplicate PDF extraction code in phase scripts.

_PDF_NOISE_CHARS = (
    "\u200b",  # zero width space
    "\u200c",  # zero width non-joiner
    "\u200d",  # zero width joiner
    "\ufeff",  # BOM / zero width no-break space
    "\u00ad",  # soft hyphen
    "\x00", "\x01", "\x02", "\x03", "\x04", "\x05", "\x06", "\x07", "\x08",
    "\x0b", "\x0c", "\x0e", "\x0f",
)

_DEFAULT_PROTECTED_COMPOUNDS = {
    "threat-sharing", "information-sharing", "real-time", "machine-learning", "deep-learning",
    "open-source", "state-of-the-art", "rule-based", "fine-grained", "command-and-control",
    "defense-in-depth", "defence-in-depth", "end-to-end", "socio-technical", "cyber-physical",
}


def dehyphenate_text(
    text: str | None,
    *,
    keep_hyphen_before_upper: bool = True,
    protected_compounds: set[str] | None = None,
) -> str | None:
    """Repair PDF line-break hyphenation without paraphrasing content.

    This only joins extraction artefacts such as ``intelli-\n gence``. It preserves
    selected technical compounds and keeps hyphens before uppercase/digit starts,
    which reduces accidental damage to IDs, acronyms and version-like tokens.
    """
    if text is None:
        return None
    if not text:
        return text

    for ch in _PDF_NOISE_CHARS:
        text = text.replace(ch, "")

    protected = protected_compounds if protected_compounds is not None else _DEFAULT_PROTECTED_COMPOUNDS

    def _join(m: re.Match[str]) -> str:
        left, right = m.group(1), m.group(2)
        compound = f"{left}-{right}".lower()
        if compound in protected:
            return f"{left}-{right}"
        if keep_hyphen_before_upper and (right[:1].isupper() or right[:1].isdigit()):
            return f"{left}-{right}"
        return f"{left}{right}"

    return re.sub(r"([A-Za-z]{2,})-\s*\n\s*([A-Za-z0-9][\w-]*)", _join, text)


# Typographic ligatures of the Latin presentation-forms block. PDF text layers keep them
# ("deﬁned", "reﬁnement"); every regex, embedding and prompt downstream expects the
# letters (L7 rc4: the explicit-definition rule missed "is deﬁned as" in 00359).
_LIGATURES = {
    "ﬀ": "ff", "ﬁ": "fi", "ﬂ": "fl", "ﬃ": "ffi", "ﬄ": "ffl",
    "ﬅ": "st", "ﬆ": "st",
}
_LIGATURE_RE = re.compile("[" + "".join(_LIGATURES) + "]")

# Math fonts without a usable ToUnicode map put glyph numbers of italic variables into
# unrelated scripts (Oriya, Tamil, Telugu, Kannada, Arabic, NKo, unassigned code points):
# 02878 p. 4-5 "Let ܦ= {݀ଵ, ݀ଶ, … , ݀௦}". A token that mixes such characters with Latin
# letters, digits, math symbols or a second such script is a garbled formula; a token
# written entirely in one script (real Arabic or Indic text) is kept.
_FORMULA_PLACEHOLDER = "[formula]"
_GARBLE_SCRIPTS = (
    (0x0590, 0x05FF), (0x0600, 0x06FF), (0x0700, 0x074F), (0x0750, 0x077F), (0x0780, 0x07BF),
    (0x07C0, 0x07FF), (0x0800, 0x08FF), (0x0900, 0x0DFF), (0x0E00, 0x0FFF), (0x1000, 0x109F),
)


def _garble_script(ch: str) -> int | None:
    cp = ord(ch)
    for index, (lo, hi) in enumerate(_GARBLE_SCRIPTS):
        if lo <= cp <= hi:
            return index
    return None


def _is_garbled_formula_token(token: str) -> bool:
    import unicodedata  # noqa: PLC0415

    core = token.strip(".,;:!?\"'()[]{}<>«»“”‘’")
    if not core:
        return False
    scripts: set[int] = set()
    unassigned = other = 0
    for ch in core:
        script = _garble_script(ch)
        if script is not None:
            scripts.add(script)
            if unicodedata.category(ch) == "Cn":
                unassigned += 1
        elif unicodedata.category(ch) == "Cn":
            unassigned += 1
        elif ch.isascii() or unicodedata.category(ch) in {"Sm", "So", "Po", "Ps", "Pe", "Nd", "No"}:
            other += 1
    if not scripts and not unassigned:
        return False
    # one or two letters of such a script standing alone are formula variables, not words
    return bool(unassigned or len(scripts) >= 2 or other or len(core) <= 2)


def expand_ligatures(text: str) -> str:
    """Typographic ligatures (\ufb00-\ufb06) as letters; also applied by sanitize_extracted_text."""
    return _LIGATURE_RE.sub(lambda m: _LIGATURES[m.group(0)], text) if text else text


def replace_garbled_formula_tokens(text: str) -> tuple[str, int]:
    """Replace garbled formula tokens (see _GARBLE_SCRIPTS) by one ``[formula]`` per run.

    Whitespace and line breaks are kept, so section detection still sees the lines.
    Returns (text, number of replaced runs).
    """
    import unicodedata  # noqa: PLC0415

    if not text or not any(ord(ch) > 0x7F and (_garble_script(ch) is not None or unicodedata.category(ch) == "Cn") for ch in text):
        return text, 0
    parts = re.split(r"(\s+)", text)
    out: list[str] = []
    runs = 0
    previous_placeholder = False
    for part in parts:
        if not part or part.isspace():
            out.append(part)
            continue
        if _is_garbled_formula_token(part):
            core = part.strip(".,;:!?\"'()[]{}<>«»“”‘’")
            head = part[:part.find(core)] if core else ""
            tail = part[part.find(core) + len(core):] if core else ""
            if previous_placeholder and not head:
                # collapse "[formula] [formula]" into one placeholder, keep line breaks
                k = len(out)
                while k and out[k - 1].isspace() and "\n" not in out[k - 1]:
                    k -= 1
                if k and out[k - 1].endswith(_FORMULA_PLACEHOLDER):
                    del out[k:]
                    if tail:
                        out[-1] = out[-1] + tail
                        previous_placeholder = False
                    continue
            out.append(head + _FORMULA_PLACEHOLDER + tail)
            runs += 1
            previous_placeholder = not tail
            continue
        previous_placeholder = False
        out.append(part)
    return "".join(out), runs


def sanitize_extracted_text(text: str | None) -> str | None:
    """Single central entry point for extracted-text fidelity repair.

    Keep this function deliberately conservative. It removes extraction noise,
    expands typographic ligatures, replaces garbled formula glyphs by ``[formula]``
    and repairs line-break hyphenation, but does not normalize whitespace globally;
    the caller decides whether line breaks are useful for section detection.
    """
    if text is None:
        return None
    if _LIGATURE_RE.search(text):
        text = _LIGATURE_RE.sub(lambda m: _LIGATURES[m.group(0)], text)
    text = dehyphenate_text(text) or ""
    cleaned: list[str] = []
    for ch in text:
        cp = ord(ch)
        if cp in (0x09, 0x0A, 0x0D) or cp >= 0x20:
            cleaned.append(ch)
        else:
            cleaned.append(" ")
    text, _ = replace_garbled_formula_tokens("".join(cleaned))
    return text


def _selected_page_indices(total_pages: int, max_pages_to_scan: int | None = None) -> list[int]:
    """Return 0-based page indices for bounded extraction.

    Default semantics are intentionally conservative: first N pages only. This
    preserves existing Phase-2 behaviour. Long-document review should be handled
    by the quality checker / manual decision, not by silently scanning hundreds of
    pages into Phase-2 packets.
    """
    if total_pages <= 0:
        return []
    if max_pages_to_scan is None or max_pages_to_scan <= 0 or max_pages_to_scan >= total_pages:
        return list(range(total_pages))
    return list(range(max_pages_to_scan))


def document_basic_metadata(path: str | Path, backend: str = "auto") -> dict[str, Any]:
    """Cheap document metadata used by the PDF quality checker.

    Returns page counts without extracting full text. This function is central so
    check scripts and production scripts classify big/book-like files identically.
    """
    p = Path(path)
    meta: dict[str, Any] = {
        "path": str(p),
        "exists": p.exists(),
        "suffix": p.suffix.lower(),
        "size_bytes": p.stat().st_size if p.exists() else 0,
        "size_mb": round((p.stat().st_size / (1024 * 1024)), 3) if p.exists() else 0.0,
        "pages_total": None,
        "metadata_backend": "",
        "metadata_error": "",
    }
    if not p.exists():
        meta["metadata_error"] = "path_not_found"
        return meta
    if p.suffix.lower() in {".xml", ".nxml"}:
        try:
            pages = extract_pages_from_xml(p)
            meta["pages_total"] = len(pages)
            meta["metadata_backend"] = "xml"
            return meta
        except Exception as exc:
            meta["metadata_backend"] = "xml"
            meta["metadata_error"] = f"xml_metadata_error: {exc}"
            return meta
    if p.suffix.lower() != ".pdf":
        meta["metadata_error"] = f"unsupported_extension:{p.suffix.lower()}"
        return meta
    if backend in {"auto", "pymupdf", "ocr"} and fitz is not None:
        try:
            with fitz.open(str(p)) as doc:
                meta["pages_total"] = len(doc)
                meta["metadata_backend"] = "pymupdf"
                return meta
        except Exception as exc:
            meta["metadata_error"] = f"pymupdf_metadata_error: {exc}"
    if backend in {"auto", "pdfplumber"} and pdfplumber is not None:
        try:
            with pdfplumber.open(str(p)) as pdf:
                meta["pages_total"] = len(pdf.pages)
                meta["metadata_backend"] = "pdfplumber"
                return meta
        except Exception as exc:
            prev = meta.get("metadata_error") or ""
            meta["metadata_error"] = (prev + " | " if prev else "") + f"pdfplumber_metadata_error: {exc}"
    if not meta.get("metadata_error"):
        meta["metadata_error"] = "no_pdf_backend_available"
    return meta


# ---------------------------------------------------------------------------
# Phase-2 document-length / large-file policy
# ---------------------------------------------------------------------------
# Standard automatic Phase-2 extraction is intended for article-like papers.
# Long documents are not automatically excluded; they are routed to a separate
# manual review path so the screening report does not pretend that a bounded
# first-N-page extraction is equivalent to full-text screening.

PHASE2_STANDARD_PAPER_MAX_PAGES = 80
PHASE2_LONG_DOCUMENT_PAGE_THRESHOLD = 120
PHASE2_BOOK_LIKE_PAGE_THRESHOLD = 500
PHASE2_HUGE_FILE_MB = 300.0
PHASE2_MIN_EXTRACTED_CHARS = 1000
PHASE2_MIN_CHARS_PER_CHECKED_PAGE = 80.0






def slugify(text: str, max_len: int = 80) -> str:
    text = normalize_whitespace(text or "") or ""
    text = text.lower()
    text = re.sub(r"[^a-z0-9]+", "_", text).strip("_")
    return (text[:max_len] or "untitled")


def split_keywords(raw: str | list[str] | None) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, list):
        vals = raw
    else:
        vals = re.split(r";|,|\||\n", raw)
    return [normalize_whitespace(v) for v in vals if normalize_whitespace(v)]


def canonical_title(text: str | None) -> str:
    text = (text or "").lower()
    text = re.sub(r"[^a-z0-9 ]+", " ", text)
    text = re.sub(r"\b(a|an|the)\b", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def token_set(text: str | None) -> set[str]:
    return {tok for tok in canonical_title(text).split() if len(tok) > 2}


def jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def doi_norm(doi: str | None) -> str | None:
    if not doi:
        return None
    doi = doi.strip()
    doi = re.sub(r"^https?://(dx\.)?doi\.org/", "", doi, flags=re.I)
    doi = doi.lower().strip()
    return doi or None


@dataclass
class NormalizedRecord:
    record_id: str
    source_file: str
    source_format: str
    raw_id: str | None
    entry_type: str | None
    title: str | None
    abstract: str | None
    keywords: list[str]
    authors: list[str]
    year: str | None
    venue: str | None
    doi: str | None
    url: str | None
    publisher: str | None
    notes: str | None
    normalized_title: str
    dedupe_key: str

    def to_dict(self) -> dict[str, Any]:
        row = self.__dict__.copy()
        row.setdefault("record_id", self.record_id)
        row.setdefault("title", self.title)
        row.setdefault("year", self.year)
        row.setdefault("doi", self.doi)
        row.setdefault("venue", self.venue)
        row.setdefault("source_file", self.source_file)
        row.setdefault("source_format", self.source_format)
        return row


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def build_pipeline_meta(
    phase: str,
    model: str | None = None,
    service_tier: str | None = None,
    prompt_version: str | None = None,
    timestamp_utc: str | None = None,
    reasoning_effort: str | None = None,
) -> dict[str, Any]:
    if reasoning_effort is None and model:
        reasoning_effort = os.getenv("CTIPEDIA_REASONING_EFFORT", "medium")
    runtime_profile = Path(__file__).resolve().with_name("API_RUNTIME_PROFILE_v4.json")
    runtime_hash = hashlib.sha256(runtime_profile.read_bytes()).hexdigest() if runtime_profile.exists() else None
    return {
        "phase": phase,
        "model": model,
        "service_tier": service_tier,
        "prompt_version": prompt_version,
        "api_runtime_profile": "ctipedia_api_runtime_v4_0" if model else None,
        "api_runtime_profile_sha256": runtime_hash if model else None,
        "reasoning_effort": reasoning_effort,
        "temperature": None,
        "top_p": None,
        "seed": None,
        **term_lists_provenance(),
        "timestamp_utc": timestamp_utc or utc_now_iso(),
    }


def build_routing_flags(**kwargs: bool) -> dict[str, bool]:
    return {k: bool(v) for k, v in kwargs.items()}


def _balanced_block(text: str, start: int, open_char: str, close_char: str) -> tuple[str, int]:
    depth = 0
    buf: list[str] = []
    i = start
    while i < len(text):
        ch = text[i]
        if ch == open_char:
            depth += 1
            if depth > 1:
                buf.append(ch)
        elif ch == close_char:
            depth -= 1
            if depth == 0:
                return "".join(buf), i + 1
            buf.append(ch)
        else:
            buf.append(ch)
        i += 1
    return "".join(buf), i


def parse_bibtex_file(path: str | Path) -> list[dict[str, Any]]:
    text = Path(path).read_text(encoding="utf-8", errors="ignore")
    text = re.sub(r"(?m)^\s*%.*$", "", text)
    entries: list[dict[str, Any]] = []
    i = 0
    while True:
        m = re.search(r"@([A-Za-z]+)\s*\{", text[i:])
        if not m:
            break
        entry_type = m.group(1).lower()
        start = i + m.end() - 1
        block, next_i = _balanced_block(text, start, "{", "}")
        i = next_i
        if entry_type == "comment":
            continue
        parts = block.split(",", 1)
        raw_id = parts[0].strip() if parts else None
        fields_text = parts[1] if len(parts) > 1 else ""
        entry: dict[str, Any] = {"ENTRYTYPE": entry_type, "ID": raw_id}
        j = 0
        while j < len(fields_text):
            fm = re.search(r"([A-Za-z_][A-Za-z0-9_-]*)\s*=\s*", fields_text[j:])
            if not fm:
                break
            key = fm.group(1).lower()
            val_start = j + fm.end()
            if val_start >= len(fields_text):
                break
            opener = fields_text[val_start]
            if opener == "{":
                val, val_end = _balanced_block(fields_text, val_start, "{", "}")
            elif opener == '"':
                val, val_end = _balanced_block(fields_text, val_start, '"', '"')
            else:
                tail = fields_text[val_start:]
                cm = re.search(r",\s*[A-Za-z_][A-Za-z0-9_-]*\s*=", tail)
                if cm:
                    val = tail[:cm.start()].strip().rstrip(",")
                    val_end = val_start + cm.start() + 1
                else:
                    val = tail.strip().rstrip(",")
                    val_end = len(fields_text)
            entry[key] = normalize_whitespace(val)
            j = max(val_end, val_start + 1)
            while j < len(fields_text) and fields_text[j] in ", \n\r\t":
                j += 1
        entries.append(entry)
    return entries


def parse_ris_file(path: str | Path) -> list[dict[str, Any]]:
    text = Path(path).read_text(encoding="utf-8", errors="ignore")
    records: list[dict[str, Any]] = []
    current: dict[str, Any] = {}
    for line in text.splitlines():
        if not line.strip():
            continue
        if len(line) < 6 or line[2:6] != "  - ":
            continue
        tag = line[:2]
        value = normalize_whitespace(line[6:])
        if tag == "TY":
            current = {"ENTRYTYPE": value}
        elif tag == "ER":
            if current:
                records.append(current)
                current = {}
        else:
            current.setdefault(tag, [])
            current[tag].append(value)
    return records


def normalize_record(raw: dict[str, Any], source_file: str, source_format: str, idx: int) -> NormalizedRecord:
    if source_format == "bib":
        title = raw.get("title")
        abstract = raw.get("abstract")
        keywords = split_keywords(raw.get("keywords") or raw.get("keyword"))
        authors = split_keywords((raw.get("author") or "").replace(" and ", ";"))
        year = raw.get("year")
        venue = raw.get("journal") or raw.get("booktitle") or raw.get("publisher")
        doi = doi_norm(raw.get("doi"))
        url = raw.get("url")
        publisher = raw.get("publisher")
        notes = raw.get("note")
        raw_id = raw.get("ID")
        entry_type = raw.get("ENTRYTYPE")
    else:
        title = next(iter(raw.get("TI", []) or raw.get("T1", []) or raw.get("CT", [])), None)
        abstract = next(iter(raw.get("AB", []) or raw.get("N2", [])), None)
        keywords = raw.get("KW", [])
        authors = raw.get("AU", []) or raw.get("A1", [])
        year = next(iter(raw.get("PY", []) or raw.get("Y1", [])), None)
        venue = next(iter(raw.get("JO", []) or raw.get("JF", []) or raw.get("T2", [])), None)
        doi = doi_norm(next(iter(raw.get("DO", [])), None))
        url = next(iter(raw.get("UR", [])), None)
        publisher = next(iter(raw.get("PB", [])), None)
        notes = next(iter(raw.get("N1", []) or raw.get("M3", [])), None)
        raw_id = next(iter(raw.get("ID", [])), None)
        entry_type = raw.get("ENTRYTYPE")
    normalized_title = canonical_title(title)
    dedupe_key = doi or normalized_title or f"{source_file}:{idx}"
    return NormalizedRecord(
        record_id=f"{idx:05d}_{slugify(title or raw_id or f'record_{idx}')}",
        source_file=source_file,
        source_format=source_format,
        raw_id=raw_id,
        entry_type=entry_type,
        title=normalize_whitespace(title),
        abstract=normalize_whitespace(abstract),
        keywords=split_keywords(keywords),
        authors=split_keywords(authors),
        year=normalize_whitespace(year),
        venue=normalize_whitespace(venue),
        doi=doi,
        url=normalize_whitespace(url),
        publisher=normalize_whitespace(publisher),
        notes=normalize_whitespace(notes),
        normalized_title=normalized_title,
        dedupe_key=dedupe_key,
    )


def load_records(inputs: list[str | Path]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    all_records: list[NormalizedRecord] = []
    duplicates: list[dict[str, Any]] = []
    seen: dict[str, NormalizedRecord] = {}
    idx = 0
    paths: list[Path] = []
    for item in inputs:
        p = Path(item)
        if p.is_dir():
            paths.extend(sorted([x for x in p.iterdir() if x.suffix.lower() in {'.bib', '.ris'}]))
        else:
            paths.append(p)
    for path in paths:
        suffix = path.suffix.lower()
        if suffix == '.bib':
            raws = parse_bibtex_file(path)
            fmt = 'bib'
        elif suffix == '.ris':
            raws = parse_ris_file(path)
            fmt = 'ris'
        else:
            continue
        for raw in raws:
            idx += 1
            rec = normalize_record(raw, path.name, fmt, idx)
            if rec.doi and rec.dedupe_key in seen:
                duplicates.append({
                    'kept_record_id': seen[rec.dedupe_key].record_id,
                    'duplicate_record_id': rec.record_id,
                    'reason': 'same_doi',
                    'title': rec.title,
                })
                continue
            if not rec.doi:
                matched = None
                for old in seen.values():
                    if old.doi:
                        continue
                    if jaccard(token_set(old.title), token_set(rec.title)) >= 0.92:
                        matched = old
                        break
                if matched:
                    duplicates.append({
                        'kept_record_id': matched.record_id,
                        'duplicate_record_id': rec.record_id,
                        'reason': 'near_identical_title',
                        'title': rec.title,
                    })
                    continue
            seen[rec.dedupe_key] = rec
            all_records.append(rec)
    return [r.to_dict() for r in all_records], duplicates


def save_json(path: str | Path, data: Any) -> None:
    Path(path).write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding='utf-8')


def save_jsonl(path: str | Path, records: Iterable[dict[str, Any]]) -> None:
    with Path(path).open('w', encoding='utf-8') as f:
        for record in records:
            f.write(json.dumps(record, ensure_ascii=False) + '\n')


def iter_jsonl(path: str | Path) -> Iterator[dict[str, Any]]:
    """load_jsonl one row at a time (28.11.2026, full run: inputs of several GB)."""
    with Path(path).open('r', encoding='utf-8') as f:
        for line in f:
            line = line.strip()
            if line:
                yield json.loads(line)


def load_jsonl(path: str | Path) -> list[dict[str, Any]]:
    return list(iter_jsonl(path))


def _nested_get(row: dict[str, Any], path: str) -> Any:
    val: Any = row
    for part in path.split('.'):
        if isinstance(val, dict):
            val = val.get(part)
        else:
            return None
    return val


def _flatten(value: Any) -> str:
    if value is None:
        return ''
    if isinstance(value, list):
        return '; '.join(_flatten(v) for v in value if v is not None)
    if isinstance(value, dict):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


_EXCEL_ILLEGAL_CHARS_RE = re.compile(r'[\x00-\x08\x0B\x0C\x0E-\x1F]')


def _xml10_safe_text(text: str) -> str:
    # XML 1.0 valid chars: #x9, #xA, #xD, #x20-#xD7FF, #xE000-#xFFFD, #x10000-#x10FFFF.
    # PDF/XML extraction can surface NULL bytes, C0 controls, or surrogate code points that
    # openpyxl/lxml reject during XLSX serialization. JSONL stays unchanged; this only
    # sanitizes the human-review XLSX views.
    out = []
    for ch in text:
        cp = ord(ch)
        if cp in (0x09, 0x0A, 0x0D) or 0x20 <= cp <= 0xD7FF or 0xE000 <= cp <= 0xFFFD or 0x10000 <= cp <= 0x10FFFF:
            out.append(ch)
        else:
            out.append(' ')
    return ''.join(out)


def _xlsx_safe(value: Any) -> str:
    text = _flatten(value)
    if not text:
        return ''
    # Excel XML cannot contain XML-invalid characters and cells are limited to 32,767 chars.
    text = _EXCEL_ILLEGAL_CHARS_RE.sub(' ', text)
    text = _xml10_safe_text(text)
    if len(text) > 32767:
        # rc4 (F17): say how much is shown; the JSONL keeps the full value
        marker = f' [TRUNCATED: 32,000 of {len(text):,} characters shown; full value in the JSONL]'
        text = text[:32000] + marker
    return text


XLSX_MAX_DATA_ROWS = 1_048_575  # Excel: 1,048,576 rows per sheet, one is the header


def write_xlsx(rows: list[dict[str, Any]], path: str | Path, columns: list[tuple[str, str]], sheet_name: str = 'data') -> None:
    """Report workbook: header, one row per dict, wrapped text, frozen header, filter.

    19.11.2026 (full run, register 20.28): written in openpyxl's streaming mode. The old version held every cell
    in memory (about 9 KB per row: ~3 GB for the ~350,000 chunk or candidate rows of the full run); the output is
    the same (values, widths, styles, freeze, filter). Rows beyond Excel's limit are left out with a note sheet;
    the JSONL next to each report keeps them all.
    """
    if Workbook is None:
        raise RuntimeError('openpyxl is required for XLSX export')
    from openpyxl.cell import WriteOnlyCell
    from openpyxl.utils import get_column_letter
    shown = rows[:XLSX_MAX_DATA_ROWS]
    wb = Workbook(write_only=True)
    ws = wb.create_sheet(sheet_name)
    for col_idx, (key, title) in enumerate(columns, start=1):
        vals = [_xlsx_safe(_nested_get(r, key)) for r in rows[:300]]
        ws.column_dimensions[get_column_letter(col_idx)].width = min(max([len(title)] + [len(v) for v in vals] + [10]), 60)
    ws.freeze_panes = 'A2'
    ws.auto_filter.ref = f"A1:{get_column_letter(max(len(columns), 1))}{len(shown) + 1}"
    header_fill = PatternFill(fill_type='solid', fgColor='D9EAF7')
    bold = Font(bold=True)
    wrap = Alignment(wrap_text=True, vertical='top')
    header = []
    for _, title in columns:
        cell = WriteOnlyCell(ws, value=title)
        cell.font = bold
        cell.fill = header_fill
        header.append(cell)
    ws.append(header)
    for row in shown:
        out = []
        for key, _ in columns:
            cell = WriteOnlyCell(ws, value=_xlsx_safe(_nested_get(row, key)))
            cell.alignment = wrap
            out.append(cell)
        ws.append(out)
    if len(rows) > len(shown):
        note = wb.create_sheet('XLSX_TRUNCATED')
        note.append([f'{len(rows):,} rows; the first {len(shown):,} are shown (Excel limit). All rows are in the JSONL next to this file.'])
    wb.save(path)


DOCUMENT_EXTENSIONS = {'.pdf', '.xml', '.nxml'}


def _xml_local_name(tag: str) -> str:
    return tag.split('}', 1)[-1] if '}' in tag else tag


def _xml_direct_child_text(elem: ET.Element, names: set[str]) -> str:
    vals: list[str] = []
    for child in list(elem):
        if _xml_local_name(child.tag) in names:
            txt = normalize_whitespace(''.join(child.itertext())) or ''
            if txt:
                vals.append(txt)
    return ' '.join(vals).strip()


def _xml_text(elem: ET.Element) -> str:
    return normalize_whitespace(''.join(elem.itertext())) or ''


def _infer_xml_section_hint(label: str = '', heading: str = '', role: str = '') -> str:
    """Section type of an XML section; same heading words as the PDF chunker (term_lists.json)."""
    text = f'{role} {label} {heading}'
    for section, words in section_heading_words():
        if contains_any(text, words):
            return section
    return 'unknown'


def extract_pages_from_xml(xml_path: str | Path, max_chars: int | None = None) -> list[dict[str, Any]]:
    """Extract pseudo-pages from scholarly XML/JATS/Elsevier XML.

    XML normally has no rendered page numbers. For Phase 2 we represent title,
    abstract and each article section as deterministic pseudo-pages so that the
    downstream evidence-window code can keep using the existing page/window API.
    Headings are preserved explicitly, which is usually better than PDF text.
    """
    path = Path(xml_path)
    root = ET.parse(path).getroot()
    pages: list[dict[str, Any]] = []

    # Metadata / title / abstract block.
    title_candidates: list[str] = []
    abstract_candidates: list[str] = []
    keyword_candidates: list[str] = []
    for elem in root.iter():
        lname = _xml_local_name(elem.tag)
        if lname in {'title', 'article-title'}:
            txt = _xml_text(elem)
            if txt and len(txt) <= 500 and txt not in title_candidates:
                title_candidates.append(txt)
        elif lname in {'description', 'abstract'}:
            txt = _xml_text(elem)
            if txt and len(txt) >= 80 and txt not in abstract_candidates:
                abstract_candidates.append(txt)
        elif lname in {'keyword', 'subject'}:
            txt = _xml_text(elem)
            if txt and len(txt) <= 120 and txt not in keyword_candidates:
                keyword_candidates.append(txt)

    front_parts: list[str] = []
    if title_candidates:
        front_parts.append('Title\n' + title_candidates[0])
    if abstract_candidates:
        front_parts.append('Abstract\n' + abstract_candidates[0])
    if keyword_candidates:
        front_parts.append('Keywords\n' + '; '.join(keyword_candidates[:30]))
    if front_parts:
        pages.append({'page': 1, 'text': '\n\n'.join(front_parts), 'xml_section_id': 'front', 'xml_section_title': 'front', 'section_hint': 'abstract'})

    # Main sections. Use direct paragraphs to avoid duplicating nested section text.
    sections = [e for e in root.iter() if _xml_local_name(e.tag) in {'section', 'sec'}]
    page_no = len(pages) + 1
    seen_blocks: set[str] = set()
    for sec in sections:
        label = _xml_direct_child_text(sec, {'label'})
        heading = _xml_direct_child_text(sec, {'section-title', 'title'})
        role = sec.attrib.get('role', '')
        sec_id = sec.attrib.get('id', '')
        if (heading or role).lower() in {'references', 'bibliography'}:
            continue

        paras: list[str] = []
        for child in list(sec):
            lname = _xml_local_name(child.tag)
            if lname in {'label', 'section-title', 'title'}:
                continue
            if lname in {'para', 'p', 'simple-para'}:
                txt = _xml_text(child)
                if txt and len(txt) >= 20:
                    paras.append(txt)
            elif lname in {'table', 'figure', 'fig', 'box'}:
                caption = _xml_direct_child_text(child, {'caption', 'title'}) or _xml_text(child)
                if caption and len(caption) >= 20:
                    paras.append('[TABLE/FIGURE] ' + caption[:2500])

        if not paras:
            continue
        header = ' '.join(x for x in [label, heading] if x).strip() or role or sec_id or f'Section {page_no}'
        block = header + '\n' + '\n\n'.join(paras)
        key = re.sub(r'\W+', ' ', block.lower())[:260]
        if len(block) < 80 or key in seen_blocks:
            continue
        seen_blocks.add(key)
        pages.append({'page': page_no, 'text': block, 'xml_section_id': sec_id, 'xml_section_title': heading or header, 'section_hint': _infer_xml_section_hint(label, heading, role)})
        page_no += 1

    # Fallback for XML formats without section elements.
    if not pages:
        full = _xml_text(root)
        if full:
            chunk_size = 6000
            for i in range(0, len(full), chunk_size):
                chunk = full[i:i + chunk_size]
                if len(chunk.strip()) >= 80:
                    pages.append({'page': len(pages) + 1, 'text': chunk, 'xml_section_id': 'xml_fallback', 'xml_section_title': 'xml_fallback', 'section_hint': 'unknown'})

    if max_chars is not None:
        total = 0
        trimmed: list[dict[str, Any]] = []
        for pg in pages:
            txt = pg.get('text') or ''
            remaining = max_chars - total
            if remaining <= 0:
                break
            if len(txt) > remaining:
                txt = txt[:remaining]
            trimmed.append({**pg, 'text': txt})
            total += len(txt)
        pages = trimmed
    return pages


def extract_text_from_xml(xml_path: str | Path, max_chars: int = 80000) -> str | None:
    try:
        parts = []
        for pg in extract_pages_from_xml(xml_path, max_chars=max_chars):
            text = normalize_whitespace(pg.get('text') or '') or ''
            if text:
                label = pg.get('xml_section_title') or f"SECTION {pg.get('page')}"
                parts.append(f"--- XML SECTION {pg.get('page')} :: {label} ---\n{text}")
        combined = '\n\n'.join(parts)
        if len(combined) < 100:
            return None
        return combined[:max_chars]
    except Exception:
        return None


def _extract_text_pymupdf(pdf_path: str | Path, max_chars: int) -> str | None:
    if fitz is None:
        return None
    parts: list[str] = []
    try:
        with fitz.open(str(pdf_path)) as doc:
            for i, page in enumerate(doc):
                text = page.get_text("text") or ""
                text = normalize_whitespace(text) or ""
                if text:
                    parts.append(f"--- PAGE {i+1} ---\n{text}")
        combined = "\n\n".join(parts)
        if len(combined) < 100:
            return None
        return combined[:max_chars]
    except Exception:
        return None


def _extract_text_pdfplumber(pdf_path: str | Path, max_chars: int) -> str | None:
    if pdfplumber is None:
        return None
    parts: list[str] = []
    try:
        with pdfplumber.open(str(pdf_path)) as pdf:
            for i, page in enumerate(pdf.pages):
                text = page.extract_text() or ""
                text = normalize_whitespace(text) or ""
                if text:
                    parts.append(f"--- PAGE {i+1} ---\n{text}")
        combined = "\n\n".join(parts)
        if len(combined) < 100:
            return None
        return combined[:max_chars]
    except Exception:
        return None


def extract_text_from_document(path: str | Path, max_chars: int = 80000) -> str | None:
    p = Path(path)
    if p.suffix.lower() in {'.xml', '.nxml'}:
        return extract_text_from_xml(p, max_chars=max_chars)
    try:
        pages, _, _ = extract_document_pages_for_evidence(p, max_pages_to_scan=80, backend="auto")
        parts: list[str] = []
        total = 0
        for pg in pages:
            text = normalize_whitespace(pg.get("text") or "") or ""
            if not text:
                continue
            block = f"--- PAGE {pg.get('page')} ---\n{text}"
            remaining = max_chars - total
            if remaining <= 0:
                break
            parts.append(block[:remaining])
            total += min(len(block), remaining)
        combined = "\n\n".join(parts)
        return combined if len(combined) >= 100 else None
    except Exception:
        # Backward-compatible last resort when the unified extractor itself fails.
        text = _extract_text_pymupdf(p, max_chars)
        if text:
            return text
        return _extract_text_pdfplumber(p, max_chars)


def extract_text_from_pdf(pdf_path: str | Path, max_chars: int = 80000) -> str | None:
    # Backwards-compatible name: now supports PDF and scholarly XML.
    return extract_text_from_document(pdf_path, max_chars=max_chars)


def validate_enums(data: dict[str, Any], enum_map: dict[str, list[Any]], field_paths: list[str]) -> list[str]:
    warnings: list[str] = []
    for path in field_paths:
        leaf = path.split('.')[-1]
        allowed = enum_map.get(leaf) or enum_map.get(path)
        if allowed is None:
            continue
        value = _nested_get(data, path)
        if isinstance(value, list):
            for item in value:
                if item not in allowed:
                    warnings.append(f"{path}: invalid value '{item}'")
        else:
            if value not in allowed:
                warnings.append(f"{path}: invalid value '{value}'")
    return warnings


def build_openai_responses_request(
    system_prompt: str,
    user_prompt: str,
    schema_name: str,
    schema: dict[str, Any],
    model: str,
    max_output_tokens: int = 3000,
    service_tier: str | None = None,
    prompt_cache_key: str | None = None,
    reasoning_effort: str | None = None,
) -> dict[str, Any]:
    # L2 reproducibility: reasoning effort is an explicit part of the scientific
    # run configuration. Unsupported/undocumented sampling controls are not
    # invented; temperature, top_p and seed therefore remain unset.
    effort = reasoning_effort or os.getenv("CTIPEDIA_REASONING_EFFORT", "medium")
    allowed_efforts = {"none", "low", "medium", "high", "xhigh", "max"}
    if effort not in allowed_efforts:
        raise ValueError(f"Unsupported CTIPEDIA_REASONING_EFFORT={effort!r}; allowed={sorted(allowed_efforts)}")
    low_model = str(model or "").lower()
    if "latest" in low_model:
        raise ValueError("Unpinned 'latest' model aliases are forbidden for CTIpedia analytical runs")
    body: dict[str, Any] = {
        'model': model,
        'store': False,
        'reasoning': {'effort': effort},
        'input': [
            {'role': 'system', 'content': [{'type': 'input_text', 'text': system_prompt}]},
            {'role': 'user', 'content': [{'type': 'input_text', 'text': user_prompt}]},
        ],
        'text': {
            'format': {
                'type': 'json_schema',
                'name': schema_name,
                'schema': schema,
                'strict': True,
            }
        },
        'max_output_tokens': max_output_tokens,
    }
    if service_tier:
        body['service_tier'] = service_tier
    if prompt_cache_key:
        body['prompt_cache_key'] = prompt_cache_key
    return body


def extract_text_from_openai_response(payload: dict[str, Any]) -> str:
    if isinstance(payload.get('output_text'), str) and payload['output_text'].strip():
        return payload['output_text'].strip()
    texts: list[str] = []
    for item in payload.get('output', []):
        for content in item.get('content', []):
            if isinstance(content, dict) and content.get('type') in {'output_text', 'text'} and content.get('text'):
                texts.append(content['text'])
    return '\n'.join(texts).strip()


def parse_model_json_file(path: str | Path) -> dict[str, Any]:
    text = Path(path).read_text(encoding='utf-8', errors='ignore').strip()
    if not text:
        raise ValueError(f'Empty response file: {path}')
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        data = None
    if isinstance(data, dict):
        if any(k in data for k in ['record_id', 'screening', 'fulltext_gate', 'definitions']):
            return data
        extracted = extract_text_from_openai_response(data)
        if extracted:
            return json.loads(extracted)
    if text.startswith('```'):
        text = re.sub(r'^```(?:json)?\s*', '', text)
        text = re.sub(r'\s*```$', '', text)
    return json.loads(text)


def call_openai(body: dict[str, Any], api_key: str, timeout: int = 180) -> dict[str, Any]:
    if requests is None:
        raise RuntimeError('requests is required for API mode')
    resp = requests.post(
        'https://api.openai.com/v1/responses',
        headers={
            'Authorization': f'Bearer {api_key}',
            'Content-Type': 'application/json',
        },
        json=body,
        timeout=timeout,
    )
    if resp.status_code >= 400:
        raise RuntimeError(f'OpenAI API error {resp.status_code}: {resp.text[:1200]}')
    return resp.json()


def build_batch_jsonl(entries: list[tuple[str, dict[str, Any]]], output_path: str | Path) -> None:
    with Path(output_path).open('w', encoding='utf-8') as f:
        for custom_id, body in entries:
            f.write(json.dumps({
                'custom_id': custom_id,
                'method': 'POST',
                'url': '/v1/responses',
                'body': body,
            }, ensure_ascii=False) + '\n')


def load_api_key(env_var: str = 'OPENAI_API_KEY') -> str:
    key = os.getenv(env_var, '').strip()
    if not key:
        raise RuntimeError(f'Missing {env_var} environment variable')
    return key


def sleep_between_requests(seconds: float) -> None:
    if seconds > 0:
        time.sleep(seconds)


def _normalize_manual_map_header(value: str | None) -> str:
    header = (value or '').lstrip('\ufeff').strip().strip(';').strip().lower()
    header = header.replace(' ', '_').replace('-', '_')
    if header in {'recordid', 'record_id', 'id'}:
        return 'record_id'
    if header in {'pdf_path', 'path', 'file_path', 'document_path', 'pdf'}:
        return 'pdf_path'
    return header


def _clean_manual_map_cell(value: Any) -> str:
    return str(value or '').strip().rstrip(';').strip()


def load_manual_pdf_map(manual_map_path: str | Path | None) -> dict[str, str]:
    """Load record_id -> document path maps robustly.

    Handles:
    - UTF-8 BOM headers
    - accidental trailing delimiter fragments such as `pdf_path;;`
    - accidental trailing `;;` at the end of values
    - JSONL and CSV maps

    The canonical CSV format remains: record_id,pdf_path
    """
    manual_map: dict[str, str] = {}
    if not manual_map_path or not Path(manual_map_path).exists():
        return manual_map

    mp = Path(manual_map_path)
    if mp.suffix.lower() == '.jsonl':
        for row in load_jsonl(mp):
            rid = _clean_manual_map_cell(row.get('record_id'))
            pdf_path = _clean_manual_map_cell(row.get('pdf_path'))
            if rid and pdf_path:
                manual_map[rid] = pdf_path
        return manual_map

    if mp.suffix.lower() == '.csv':
        with mp.open('r', encoding='utf-8-sig', newline='') as f:
            reader = csv.DictReader(f, delimiter=',')
            raw_headers = reader.fieldnames or []
            canonical_headers = [_normalize_manual_map_header(h) for h in raw_headers]
            for row in reader:
                norm: dict[str, str] = {}
                for old, new in zip(raw_headers, canonical_headers):
                    norm[new] = _clean_manual_map_cell(row.get(old))
                rid = norm.get('record_id', '')
                pdf_path = norm.get('pdf_path', '')
                if rid and pdf_path:
                    manual_map[rid] = pdf_path
    return manual_map


def guess_pdf_matches(records: list[dict[str, Any]], pdf_dir: str | Path, manual_map_path: str | Path | None = None) -> list[dict[str, Any]]:
    pdf_dir = Path(pdf_dir)
    documents = sorted(p for p in pdf_dir.iterdir() if p.is_file() and p.suffix.lower() in DOCUMENT_EXTENSIONS) if pdf_dir.exists() else []
    pdfs = documents  # backwards-compatible local variable name
    pdf_index = {slugify(p.stem): p for p in documents}
    manual_map = load_manual_pdf_map(manual_map_path)

    out: list[dict[str, Any]] = []
    for rec in records:
        rid = rec['record_id']
        title = rec.get('title') or ''
        slug = slugify(title)
        match = None
        method = None
        score = None
        if rid in manual_map:
            match = Path(manual_map[rid])
            method = 'manual_map'
            score = 1.0
        elif slug in pdf_index:
            match = pdf_index[slug]
            method = 'exact_slug'
            score = 1.0
        else:
            best_pdf = None
            best_score = 0.0
            tt = token_set(title)
            for pdf in pdfs:
                s = jaccard(tt, token_set(pdf.stem))
                if s > best_score:
                    best_score = s
                    best_pdf = pdf
            if best_pdf is not None and best_score >= 0.55:
                match = best_pdf
                method = 'fuzzy_title'
                score = round(best_score, 3)
        out.append({
            **rec,
            'pdf_path': str(match) if match else None,
            'pdf_match_method': method,
            'pdf_match_score': score,
        })
    return out


def write_link_report(rows: list[dict[str, Any]], output_path: str | Path) -> None:
    write_xlsx(rows, output_path, [
        ('record_id', 'record_id'),
        ('title', 'title'),
        ('year', 'year'),
        ('doi', 'doi'),
        ('pdf_path', 'pdf_path'),
        ('pdf_match_method', 'pdf_match_method'),
        ('pdf_match_score', 'pdf_match_score'),
    ], sheet_name='pdf_link_report')


def deterministic_gate_2of4(defn: dict[str, Any]) -> dict[str, bool]:
    has_object = bool(defn.get('A1_object'))
    has_purpose = bool(defn.get('A4_purpose'))
    has_scope = bool(defn.get('A7_scope'))
    has_form = bool(defn.get('A2_form'))
    return {
        'has_object': has_object,
        'has_purpose': has_purpose,
        'has_scope': has_scope,
        'has_form': has_form,
        'passes_2of4': sum([has_object, has_purpose, has_scope, has_form]) >= 2,
    }


def phase3_postprocess(result: dict[str, Any]) -> dict[str, Any]:
    defs = result.get('definitions', []) or []
    for defn in defs:
        defn['gate_check'] = deterministic_gate_2of4(defn)
        if 'actionable' in (defn.get('A9_quality') or []):
            defn['A9_quality'] = [x for x in defn.get('A9_quality', []) if x != 'actionable']
            if defn.get('A10_actionability') in (None, '', 'none'):
                defn['A10_actionability'] = 'explicit'
    result['definitions'] = defs
    return result


def write_filtered_jsonl(
    records: list[dict[str, Any]],
    predicate,
    output_path: str | Path,
) -> None:
    selected = [r for r in records if predicate(r)]
    save_jsonl(output_path, selected)


def flatten_phase3_definitions(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for row in rows:
        rid = row.get("record_id")
        title = (row.get("paper_meta") or {}).get("title_extracted") or row.get("title")
        year = row.get("year")
        doi = row.get("doi")
        venue = row.get("venue")
        for defn in row.get("definitions", []) or []:
            gate = deterministic_gate_2of4(defn)
            out.append({
                "record_id": rid,
                "title": title,
                "year": year,
                "doi": doi,
                "venue": venue,
                "definition_id": defn.get("id"),
                "is_primary": defn.get("is_primary"),
                "definition_text": defn.get("definition_text"),
                "page": defn.get("page"),
                "section": defn.get("section"),
                "type": defn.get("type"),
                "cited_source": defn.get("cited_source"),
                "gate_passes_2of4": gate["passes_2of4"],
                "A1_object": defn.get("A1_object"),
                "A2_form": defn.get("A2_form"),
                "A3_subject": defn.get("A3_subject"),
                "A4_purpose": defn.get("A4_purpose"),
                "A5_consumer": defn.get("A5_consumer"),
                "A6_process_link": defn.get("A6_process_link"),
                "A7_scope": defn.get("A7_scope"),
                "A8_sources": defn.get("A8_sources"),
                "A9_quality": defn.get("A9_quality"),
                "A10_actionability": defn.get("A10_actionability"),
                "A11_temporality": defn.get("A11_temporality"),
                "A12_level": defn.get("A12_level"),
                "A13_boundary": defn.get("A13_boundary"),
                "confidence": defn.get("confidence"),
                "evidence_quote": defn.get("evidence_quote"),
                "notes": defn.get("notes"),
            })
    return out


def flatten_phase3_process(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for row in rows:
        proc = row.get("rq2_process") or {}
        out.append({
            "record_id": row.get("record_id"),
            "title": (row.get("paper_meta") or {}).get("title_extracted") or row.get("title"),
            "year": row.get("year"),
            "doi": row.get("doi"),
            "venue": row.get("venue"),
            "models_referenced": proc.get("models_referenced"),
            "phases_described": proc.get("phases_described"),
            "contribution_type": proc.get("contribution_type"),
            "actors_roles": proc.get("actors_roles"),
            "tools_standards": proc.get("tools_standards"),
            "evidence_quotes": proc.get("evidence_quotes"),
            "confidence": proc.get("confidence"),
            "notes": proc.get("notes"),
        })
    return out


# ---------------------------------------------------------------------------
# RQ-balanced Phase-2 configuration and routing overrides (Codebook v3)
# ---------------------------------------------------------------------------
# This block is intentionally late in the module so it overrides older helper
# definitions without deleting backwards-compatible code above.

PHASE2_ENUMS.update({
    "rq1_gate_level": ["not_eligible", "weak", "deep_A1", "strong_A1"],
    "rq2_gate_level": ["not_eligible", "weak", "deep_A2", "integrated_A2", "learning_loop_A2"],
    "rq3_gate_level": ["not_relevant", "context_B", "core_B", "high_priority_B"],
    "rq3_field_dimensions_detected": [
        "temporal_evolution", "methodological_contribution", "thematic_field_contribution",
        "technology_shift", "community_practice_shift", "standards_platform_shift",
        "evaluation_benchmark_shift", "relation_to_rq1_rq2",
    ],
    "rq3_cti_field_link": [
        "cti_field_evolution", "cti_method_shift", "cti_ai_ml_llm_shift",
        "cti_standard_practice_shift", "cti_definition_process_relation",
        "generic_cyber_only", "none",
    ],
    "track_combination": ["none", "A1", "A2", "B", "A1_A2", "A1_B", "A2_B", "A1_A2_B"],
})

PHASE2_ATOM_QUOTAS = {"rq1": 22, "rq2": 42, "rq3": 32, "audit": 14}
# Fallback only; the active quotas come from semantic_retrieval_config_v4.json
# (ranking.atom_selection.quotas).


def phase2_has_cti_grounding(text: str) -> bool:
    """Return true only when the passage itself contains CTI/functional-CTI grounding.

    Uses the shared list cti_grounding (term_lists.json), which Phase 1 also uses
    for CTI centrality and Phase 3 for the RQ3 CTI-bound filter. The list is
    broader than the literal acronym CTI but narrower than generic words such as
    analysis, sharing, decision, information or feedback. The Phase-2 LLM remains
    the authoritative semantic gate.
    """
    return contains_any(text, term_list("cti_grounding"))


def _bucket_role(bucket: str, rq_group: str) -> str | None:
    if rq_group == "rq1":
        return "rq1_definition"
    if rq_group == "rq2":
        return bucket
    if rq_group == "rq3":
        return "rq3_field"
    return None


def phase2_support_roles_for_text(text: str, section_hint: str = "unknown") -> list[str]:
    roles: list[str] = []
    hay = normalize_for_matching(text)
    cti_grounded = phase2_has_cti_grounding(hay)
    if cti_grounded:
        roles.append("s0")

    buckets = cue_buckets()
    # Exclusion/audit cues are allowed without CTI grounding because their purpose
    # is precisely to detect generic/background/input-only material. RQ roles, in
    # contrast, require local CTI or functional-CTI grounding.
    if any(contains_any(hay, spec["weights"]) for spec in buckets.values() if spec["rq_group"] == "exclusion"):
        roles.append("exclusion")

    if cti_grounded:
        for bucket, spec in buckets.items():
            role = _bucket_role(bucket, spec["rq_group"])
            if role and role not in roles and contains_any(hay, spec["weights"]):
                roles.append(role)

    if not roles:
        roles.append("general")
    # Keep the historical role order: s0, exclusion, rq1, rq2 phases, rq3.
    order = ["s0", "exclusion", "rq1_definition", "rq2_creation", "rq2_sharing", "rq2_usage", "rq2_feedback", "rq3_field", "general"]
    return sorted(dict.fromkeys(roles), key=lambda r: order.index(r) if r in order else len(order))


def phase2_classify_evidence_text(text: str, section_hint: str = "unknown") -> dict[str, Any]:
    scores: dict[str, float] = {}
    hay = normalize_for_matching(text)
    cti_grounded = phase2_has_cti_grounding(hay)
    buckets = cue_buckets()
    for bucket, spec in buckets.items():
        group = spec["rq_group"]
        # Generic definition/process/trend vocabulary must not become RQ evidence
        # unless the same passage is grounded in CTI/functional CTI. Audit cues are
        # retained because they are used to detect background/input-only material.
        if group in {"rq1", "rq2", "rq3"} and not cti_grounded:
            continue
        label = "exclusion_audit" if group == "exclusion" else bucket
        for term, weight in spec["weights"].items():
            if term_present(hay, term, normalized=True):
                scores[label] = scores.get(label, 0.0) + weight

    # Structural section information is only a nudge after CTI grounding has been
    # established; section position alone must never manufacture RQ relevance.
    if cti_grounded and section_hint == "definition_concepts":
        scores["rq1_definition"] = scores.get("rq1_definition", 0.0) + 2.0
    elif cti_grounded and section_hint == "process_lifecycle":
        for b in cue_buckets_for_group("rq2"):
            scores[b] = scores.get(b, 0.0) + 1.0
    elif cti_grounded and section_hint in {"discussion", "conclusion"}:
        scores["rq3_trend_mapping"] = scores.get("rq3_trend_mapping", 0.0) + 0.5

    rq_hint = max(scores.items(), key=lambda kv: kv[1])[0] if scores else "general"
    return {
        "rq_hint": rq_hint,
        "scores": scores,
        "cti_grounded": cti_grounded,
        "support_roles": phase2_support_roles_for_text(text, section_hint),
    }


def _track_combination(a1: bool, a2: bool, b: bool) -> str:
    return "_".join([x for x, keep in [("A1", a1), ("A2", a2), ("B", b)] if keep]) or "none"


def compute_phase2_routing(fulltext_gate: dict[str, Any]) -> dict[str, Any]:
    """Return canonical Phase-2 routing derived by pipeline_contracts.

    This is the only routing entry point in the pipeline.  All A1/A2/B aliases,
    disposition and workflow status are derived together and validated.
    """
    _gate, routing, _decision, _log = derive_phase2_decision(fulltext_gate)
    return routing



# ---------------------------------------------------------------------------
# Central source-type, English-threshold, and quality-cascade PDF extraction
# ---------------------------------------------------------------------------
# These definitions are the single extraction/checking contract for Phase 2.

PHASE2_MIN_ENGLISH_RATIO = 0.65

@functools.lru_cache(maxsize=1)
def _english_marker_words() -> frozenset[str]:
    return frozenset(term_list("english_marker_words"))


def estimate_english_ratio(text: str | None) -> float:
    """Return a conservative 0..1 estimate for whether extracted body text is English.

    This is not a language classifier. It is a gate for noisy PDF extraction. It deliberately
    accepts mixed extraction artefacts when the recoverable body is mostly English. The Phase-2
    default threshold is 0.65.
    """
    text = text or ""
    words = re.findall(r"[A-Za-z][A-Za-z'\-]{1,}", text)
    if not words:
        return 0.0
    sample = words[:5000]
    markers = _english_marker_words()
    common = sum(1 for w in sample if w.strip("'-").lower() in markers)
    alpha_chars = [ch for ch in text[:200000] if ch.isalpha()]
    ascii_alpha = sum(1 for ch in alpha_chars if "a" <= ch.lower() <= "z")
    ascii_ratio = ascii_alpha / max(1, len(alpha_chars))
    common_ratio = common / max(1, len(sample))
    # Common English words saturate around 0.18 in academic prose; ASCII ratio guards PDF noise.
    ratio = (0.45 * ascii_ratio) + (0.55 * min(1.0, common_ratio / 0.18))
    return round(max(0.0, min(1.0, ratio)), 4)


def language_label_from_ratio(ratio: float, *, min_english_ratio: float = PHASE2_MIN_ENGLISH_RATIO) -> str:
    if ratio >= min_english_ratio:
        return "en"
    if ratio >= 0.40:
        return "mixed_or_uncertain"
    return "non_english_or_unusable"




# A slash between two letter-only words ("import/export", "veriﬁcation/analysis" with
# a ligature); the right word is only looked ahead at, so chains such as
# "github.com/mitre/cti/blob/master" are covered.  Digits or "_" make it no pair.
_SLASH_WORD_PAIR_RE = re.compile(r"\b([^\W\d_]+)/(?=[^\W\d_]+\b)")
_ENCODED_RUN_CANDIDATE_RE = re.compile(r"(?:[&\\][A-Za-z0-9]{6,}|[A-Za-z]{5,}[\\_/][A-Za-z0-9]{5,})")


def _cipher_case_run(run: str) -> bool:
    """True when the letters of a candidate run are (almost) all upper case.

    A font without a usable ToUnicode map extracts glyph numbers instead of characters,
    shifted by a constant (29 in 00975: "Cyber Threat" -> "&\\EHU7KUHDW"; 26 in a figure of
    02878: "Service" -> "9KX\\OIK"). Such a shift turns every lower-case letter into an
    upper-case one, and upper-case letters into digits or punctuation, so cipher runs carry
    no lower-case letters. Identifiers in intact prose are mixed case: registry paths
    ("HKCU\\Software\\Microsoft"), OpenIOC terms ("ServiceItem/serviceDLLmd5sum"), URL
    segments ("attachments/189583"), "Performance &Quality".
    """
    letters = [c for c in run if c.isalpha()]
    return bool(letters) and sum(1 for c in letters if c.isupper()) >= 0.9 * len(letters)


# rc4 (2026-10-27): upper-case Windows paths and registry keys of IOC tables
# ("HKEY_LOCAL_MACHINE\\SOFTWARE\\MICROSOFT\\WINDOWS\\CURRENTVERSION\\RUN",
# "C:\\WINDOWS\\SYSTEM32\\DRIVERS\\...") and upper-case identifiers made of words
# ("THREAT_ACTOR") are not cipher runs. Two registry keys in a 5,000-word paper were
# enough to flag an intact text layer.
_PATH_ROOT_TOKEN_RE = re.compile(
    r"^[\"'(\[<]*(?:[A-Za-z]:\\|\\\\|%[A-Za-z_][A-Za-z0-9_]*%\\|HKEY_[A-Za-z_]+(?:\\|$)|HK(?:LM|CU|CR|U|CC)\\)"
)
_VOCAB_WORD_RE = re.compile(r"\b(?:[a-z]{3,}|[A-Z][a-z]{2,})\b")


def _document_vocabulary(text: str) -> set[str]:
    """Lower-cased words that the document writes in lower or title case (its prose)."""
    return {w.lower() for w in _VOCAB_WORD_RE.findall(text or "")}


def _identifier_run_reason(text: str, match: re.Match[str], vocabulary: set[str]) -> str | None:
    """Why a cipher-case candidate run is an identifier of intact text, or None."""
    start = text.rfind(" ", 0, match.start()) + 1
    nl = text.rfind("\n", 0, match.start()) + 1
    start = max(start, nl)
    token = text[start:match.end()]
    if _PATH_ROOT_TOKEN_RE.match(token):
        return "path_or_registry"
    segments = re.findall(r"[A-Za-z]{3,}", match.group(0))
    if segments and sum(1 for s in segments if s.lower() in vocabulary) >= 0.5 * len(segments):
        return "document_words"
    return None


def _text_sanity_metrics(text: str | None, *, pages_count: int = 1, english_ratio: float | None = None) -> dict[str, Any]:
    """Detect unusable PDF text layers before applying language gates.

    The gate targets extraction pathologies observed in the corpus: unresolved
    ``(cid:NN)`` placeholders, implausible text bloat, and broken font encodings
    that render correctly but extract as long cipher-like alpha runs.  It is
    intentionally not a content-quality gate and must not be mapped to EX8.
    """
    text = text or ""
    chars = len(text)
    cpage = chars / max(1, int(pages_count or 1))
    cid_count = len(re.findall(r"\(cid:\d+\)", text, flags=re.I))
    alpha_words = re.findall(r"[A-Za-z]{2,}", text)
    long_alpha = sum(1 for w in alpha_words if len(w) >= 20)
    very_long_alpha = sum(1 for w in alpha_words if len(w) >= 35)
    long_alpha_ratio = long_alpha / max(1, len(alpha_words))
    very_long_alpha_ratio = very_long_alpha / max(1, len(alpha_words))
    # v4: some broken ToUnicode maps still look mostly ASCII/English at document
    # level.  They expose cipher-like runs such as "&\\EHU7KUHDW,QWHOOLJHQFH".
    # Detect those independently of the English-ratio heuristic.
    # 2026-10-26: word pairs with only letters on both sides of a slash
    # ("receive/share", "CERTs/CSIRTs", URL segments such as "csirtgadgets/csirtg")
    # are normal prose and are not counted.  In the first L7 pilot run 8 of 24
    # papers failed on this flag; the three of them checked here (06628, 04963,
    # 00027) have an intact text layer.  Cipher runs keep matching: "&\\..." and
    # "\\..." runs, backslash/underscore joins and slash joins with digits.
    # 2026-10-26 (second fix): a candidate run counts only when its letters are upper
    # case (_cipher_case_run).  00359 (16 hits: registry paths and OpenIOC terms) and
    # 02878 (15 hits: "&Quality", URL segments) have intact text layers and failed on
    # mixed-case identifiers; the OCR text carries the same identifiers, so OCR did not help.
    slash_word_pairs = len(_SLASH_WORD_PAIR_RE.findall(text))
    scan_text = _SLASH_WORD_PAIR_RE.sub(r"\1 ", text) if slash_word_pairs else text
    run_matches = list(_ENCODED_RUN_CANDIDATE_RE.finditer(scan_text))
    run_candidates = [m.group(0) for m in run_matches]
    vocabulary = _document_vocabulary(text) if run_matches else set()
    encoded_runs: list[str] = []
    identifier_runs = {"path_or_registry": 0, "document_words": 0}
    for m in run_matches:
        if not _cipher_case_run(m.group(0)):
            continue
        reason = _identifier_run_reason(scan_text, m, vocabulary)
        if reason:
            identifier_runs[reason] += 1
            continue
        encoded_runs.append(m.group(0))
    replacement_chars = text.count("\ufffd") + text.count("\ufffe") + text.count("\uffff")
    encoded_run_ratio = len(encoded_runs) / max(1, len(alpha_words))
    space_ratio = text.count(" ") / max(1, chars)
    if english_ratio is None:
        english_ratio = estimate_english_ratio(text)

    flags: list[str] = []
    if cid_count >= 5:
        flags.append("cid_placeholders")
    if cpage > 12000:
        flags.append("implausibly_high_chars_per_page")
    # Broken ToUnicode/font mappings often look like &\\EHU7KUHDW,QWHOOLJHQFH.
    # The old detector required a poor English score and therefore missed documents
    # containing enough normal prose to mask corrupt pages.  v4 adds an orthogonal
    # cipher-run detector and replacement-character check.
    if float(english_ratio or 0.0) < 0.60 and long_alpha_ratio >= 0.06:
        flags.append("suspected_broken_font_encoding")
    if len(encoded_runs) >= 3 and (encoded_run_ratio >= 0.002 or len(encoded_runs) >= 12):
        flags.append("suspected_encoded_glyph_runs")
    if replacement_chars >= 8:
        flags.append("many_unicode_replacement_chars")
    if very_long_alpha_ratio >= 0.03:
        flags.append("many_very_long_alpha_tokens")
    if cid_count >= 5 and space_ratio < 0.03:
        flags.append("cid_dense_low_space_text")

    return {
        "sanity_pass": not flags,
        "sanity_flags": flags,
        "cid_placeholder_count": cid_count,
        "long_alpha_token_ratio": round(long_alpha_ratio, 4),
        "very_long_alpha_token_ratio": round(very_long_alpha_ratio, 4),
        "encoded_glyph_run_count": len(encoded_runs),
        "encoded_glyph_run_ratio": round(encoded_run_ratio, 6),
        "slash_word_pairs_ignored": slash_word_pairs,
        "mixed_case_runs_ignored": sum(1 for r in run_candidates if not _cipher_case_run(r)),
        "path_or_registry_runs_ignored": identifier_runs["path_or_registry"],
        "word_identifier_runs_ignored": identifier_runs["document_words"],
        "unicode_replacement_char_count": replacement_chars,
        "space_ratio": round(space_ratio, 4),
        "chars_per_page": round(cpage, 2),
    }


def _pages_text_and_quality(pages: list[dict[str, Any]], *, min_english_ratio: float = PHASE2_MIN_ENGLISH_RATIO) -> dict[str, Any]:
    text = "\n".join(str(p.get("text") or "") for p in pages)
    chars = sum(len(str(p.get("text") or "")) for p in pages)
    nonempty = sum(1 for p in pages if str(p.get("text") or "").strip())
    image_heavy_pages = sum(1 for p in pages if int(p.get("image_count") or 0) >= 4 and len(str(p.get("text") or "")) < 800)
    table_heavy_pages = sum(1 for p in pages if int(p.get("table_count") or 0) > 0)
    english_ratio = estimate_english_ratio(text)
    sanity = _text_sanity_metrics(text, pages_count=len(pages), english_ratio=english_ratio)
    return {
        "chars": chars,
        "nonempty_pages": nonempty,
        "english_ratio": english_ratio,
        "language": language_label_from_ratio(english_ratio, min_english_ratio=min_english_ratio),
        "image_heavy_pages": image_heavy_pages,
        "table_heavy_pages": table_heavy_pages,
        **sanity,
    }


def _extract_pages_pymupdf_quality(path: Path, max_pages_to_scan: int | None) -> tuple[list[dict[str, Any]], str | None]:
    pages: list[dict[str, Any]] = []
    with fitz.open(str(path)) as doc:  # type: ignore[union-attr]
        for i in _selected_page_indices(len(doc), max_pages_to_scan):
            page = doc[i]
            text = sanitize_extracted_text(page.get_text("text") or "") or ""
            image_count = 0
            try:
                image_count = len(page.get_images(full=True))
            except Exception:
                image_count = 0
            pages.append({"page": i + 1, "text": text, "image_count": image_count, "table_count": 0, "extractor": "pymupdf"})
    return pages, None


def _extract_pages_pdfplumber_quality(path: Path, max_pages_to_scan: int | None) -> tuple[list[dict[str, Any]], str | None]:
    pages: list[dict[str, Any]] = []
    with pdfplumber.open(str(path)) as pdf:  # type: ignore[union-attr]
        for i in _selected_page_indices(len(pdf.pages), max_pages_to_scan):
            page = pdf.pages[i]
            base_text = sanitize_extracted_text(page.extract_text() or "") or ""
            table_count = 0
            table_lines: list[str] = []
            try:
                tables = page.extract_tables() or []
                table_count = len(tables)
                for table in tables[:10]:
                    for row in table[:80]:
                        line = " | ".join("" if c is None else str(c) for c in row)
                        if line.strip() and line.strip() not in base_text:
                            table_lines.append(line)
            except Exception:
                table_count = 0
            # Table text is supplemental only.  Cap it so a table parser cannot
            # turn one page into tens of thousands of duplicate characters.
            supplemental = "\n".join(dict.fromkeys(table_lines))[:4000]
            text = base_text
            if supplemental:
                text = text + "\n[TABLE_TEXT]\n" + supplemental
            pages.append({"page": i + 1, "text": text, "image_count": 0, "table_count": table_count, "extractor": "pdfplumber"})
    return pages, None


_OCR_AVAILABILITY_CACHE: tuple[bool, str] | None = None
_DOCUMENT_EXTRACTION_CACHE: dict[tuple[str, int | None, str, int, float, bool, int, str], tuple[list[dict[str, Any]], str | None, str | None]] = {}


def _ocr_runtime_status() -> tuple[bool, str]:
    global _OCR_AVAILABILITY_CACHE
    if _OCR_AVAILABILITY_CACHE is not None:
        return _OCR_AVAILABILITY_CACHE
    if fitz is None:
        _OCR_AVAILABILITY_CACHE = (False, "pymupdf_missing")
        return _OCR_AVAILABILITY_CACHE
    if Image is None:
        _OCR_AVAILABILITY_CACHE = (False, "pillow_missing")
        return _OCR_AVAILABILITY_CACHE
    if pytesseract is None:
        _OCR_AVAILABILITY_CACHE = (False, "pytesseract_missing")
        return _OCR_AVAILABILITY_CACHE
    try:
        _ = pytesseract.get_tesseract_version()
        _OCR_AVAILABILITY_CACHE = (True, "tesseract_available")
    except Exception as exc:
        _OCR_AVAILABILITY_CACHE = (False, f"tesseract_unavailable:{exc}")
    return _OCR_AVAILABILITY_CACHE


def _extract_pages_ocr_quality(
    path: Path,
    max_pages_to_scan: int | None,
    *,
    ocr_dpi: int = 180,
    ocr_lang: str = "eng",
) -> tuple[list[dict[str, Any]], str | None]:
    available, reason = _ocr_runtime_status()
    if not available:
        return [], f"ocr_unavailable:{reason}"
    pages: list[dict[str, Any]] = []
    zoom = max(1.0, float(ocr_dpi) / 72.0)
    try:
        with fitz.open(str(path)) as doc:  # type: ignore[union-attr]
            for i in _selected_page_indices(len(doc), max_pages_to_scan):
                page = doc[i]
                pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
                image = Image.open(io.BytesIO(pix.tobytes("png")))  # type: ignore[union-attr]
                text = pytesseract.image_to_string(image, lang=ocr_lang, config="--psm 3")  # type: ignore[union-attr]
                text = sanitize_extracted_text(text) or ""
                pages.append({
                    "page": i + 1,
                    "text": text,
                    "image_count": 1,
                    "table_count": 0,
                    "extractor": "ocr_tesseract",
                    "ocr_dpi": ocr_dpi,
                    "ocr_lang": ocr_lang,
                })
        return pages, None
    except Exception as exc:
        return pages, f"ocr_error:{exc}"


def _quality_score(pages: list[dict[str, Any]], *, min_english_ratio: float = PHASE2_MIN_ENGLISH_RATIO) -> float:
    q = _pages_text_and_quality(pages, min_english_ratio=min_english_ratio)
    chars = float(q["chars"])
    cpage = chars / max(1, len(pages))
    english = float(q["english_ratio"])
    # Character volume saturates quickly.  More text is not automatically better:
    # a CID-expanded page can be 10x larger than the real article text.
    score = min(chars / 30000.0, 1.0) * 25.0 + min(cpage / 1800.0, 1.0) * 20.0 + english * 45.0
    if english < min_english_ratio:
        score -= 25.0
    if not bool(q.get("sanity_pass")):
        score -= 140.0
    return score


def _native_extraction_needs_ocr(q: dict[str, Any], *, min_chars: int, min_english_ratio: float) -> bool:
    chars = int(q.get("chars") or 0)
    cpage = float(q.get("chars_per_page") or 0.0)
    if chars < min_chars or cpage < PHASE2_MIN_CHARS_PER_CHECKED_PAGE:
        return True
    if not bool(q.get("sanity_pass")):
        return True
    # A low English score alone is not an OCR trigger: the document may genuinely
    # be non-English.  OCR is triggered when low English co-occurs with a broken-
    # encoding signal, which is already represented by sanity_pass=False.
    return False


def extract_document_pages_for_evidence(
    pdf_path: str | Path,
    max_pages_to_scan: int | None = None,
    backend: str = "auto",
    *,
    min_chars: int = PHASE2_MIN_EXTRACTED_CHARS,
    min_english_ratio: float = PHASE2_MIN_ENGLISH_RATIO,
    allow_ocr_fallback: bool = True,
    ocr_dpi: int = 180,
    ocr_lang: str = "eng",
) -> tuple[list[dict[str, Any]], str | None, str | None]:
    """Unified PDF/XML extraction with sanity-gated parser selection and OCR fallback.

    Order for ``backend=auto``:
      1. PyMuPDF native text
      2. pdfplumber when native text is weak/suspicious or language is uncertain
      3. OCR only when native text is technically unusable (low text, image scan,
         CID placeholders, broken font encoding, or implausible text bloat)

    Language classification is applied only after the extraction sanity gate.
    """
    path = Path(pdf_path)
    suffix = path.suffix.lower()
    if not path.exists():
        return [], None, "path_not_found"
    if suffix not in DOCUMENT_EXTENSIONS:
        return [], None, f"unsupported_extension:{suffix}"

    if suffix in {".xml", ".nxml"}:
        try:
            # XML pseudo-pages are the sections of one article, not printed pages: the page limit for PDFs
            # (max_pages_to_scan, 80 in the runner) does not apply. S500 host 12.11.2026: an Elsevier XML with
            # 85 sections (02208, 117k characters) was cut to 80 and then sent to manual review as truncated.
            pages = extract_pages_from_xml(path)
            return pages, "xml", None
        except Exception as exc:
            return [], "xml", f"xml_error: {exc}"

    cache_key = (
        str(path.resolve()), max_pages_to_scan, backend, int(min_chars), float(min_english_ratio),
        bool(allow_ocr_fallback), int(ocr_dpi), str(ocr_lang),
    )
    cached = _DOCUMENT_EXTRACTION_CACHE.get(cache_key)
    if cached is not None:
        return cached

    attempts: list[tuple[str, list[dict[str, Any]], str | None]] = []
    errors: list[str] = []

    def _run(name: str) -> None:
        try:
            if name == "pymupdf" and fitz is not None:
                pages, err = _extract_pages_pymupdf_quality(path, max_pages_to_scan)
                attempts.append((name, pages, err))
            elif name == "pdfplumber" and pdfplumber is not None:
                pages, err = _extract_pages_pdfplumber_quality(path, max_pages_to_scan)
                attempts.append((name, pages, err))
            elif name == "ocr":
                pages, err = _extract_pages_ocr_quality(path, max_pages_to_scan, ocr_dpi=ocr_dpi, ocr_lang=ocr_lang)
                attempts.append(("ocr_tesseract", pages, err))
        except (NameError, AttributeError):
            raise
        except Exception as exc:
            errors.append(f"{name}_error: {exc}")

    if backend == "pymupdf":
        _run("pymupdf")
    elif backend == "pdfplumber":
        _run("pdfplumber")
    elif backend == "ocr":
        _run("ocr")
    else:
        _run("pymupdf")
        py_q = _pages_text_and_quality(attempts[-1][1], min_english_ratio=min_english_ratio) if attempts else {}
        needs_pdfplumber = bool(
            not attempts
            or int(py_q.get("chars") or 0) < min_chars
            or float(py_q.get("chars_per_page") or 0.0) < PHASE2_MIN_CHARS_PER_CHECKED_PAGE
            or float(py_q.get("english_ratio") or 0.0) < min_english_ratio
            or not bool(py_q.get("sanity_pass", True))
            or int(py_q.get("image_heavy_pages") or 0) > 0
        )
        if needs_pdfplumber:
            _run("pdfplumber")

        native_attempts = [a for a in attempts if a[0] in {"pymupdf", "pdfplumber"} and a[1]]
        if native_attempts:
            native_best = max(native_attempts, key=lambda item: _quality_score(item[1], min_english_ratio=min_english_ratio))
            native_q = _pages_text_and_quality(native_best[1], min_english_ratio=min_english_ratio)
        else:
            native_q = {"chars": 0, "chars_per_page": 0.0, "sanity_pass": False}

        if allow_ocr_fallback and _native_extraction_needs_ocr(native_q, min_chars=min_chars, min_english_ratio=min_english_ratio):
            _run("ocr")

    usable_attempts = [a for a in attempts if a[1]]
    if not usable_attempts:
        all_errors = [e for _, _, e in attempts if e] + errors
        result = ([], None, " | ".join(all_errors) if all_errors else "no_pdf_backend_available")
        _DOCUMENT_EXTRACTION_CACHE[cache_key] = result
        return result

    ranked = sorted(usable_attempts, key=lambda item: _quality_score(item[1], min_english_ratio=min_english_ratio), reverse=True)
    best_name, best_pages, best_err = ranked[0]
    best_q = _pages_text_and_quality(best_pages, min_english_ratio=min_english_ratio)
    attempted_names = "+".join(a[0] for a in attempts)
    backend_label = best_name if len(attempts) == 1 else f"{best_name}_best_of_{attempted_names}"
    for page_obj in best_pages:
        page_obj.setdefault("quality_backend", backend_label)
    all_errors = [e for _, _, e in attempts if e] + errors
    info_parts = list(all_errors)
    if any(a[0] == "ocr_tesseract" for a in attempts):
        info_parts.append("ocr_attempted")
        if best_name == "ocr_tesseract":
            info_parts.append("ocr_selected")
    if not bool(best_q.get("sanity_pass")):
        info_parts.append("extraction_sanity_failed:" + ",".join(best_q.get("sanity_flags") or []))
    if best_q["image_heavy_pages"] > 0 and best_q["chars"] < min_chars:
        info_parts.append("ocr_recommended_image_heavy_low_text")
    info = " | ".join(dict.fromkeys(x for x in info_parts if x)) or None
    result = (best_pages, backend_label, info)
    _DOCUMENT_EXTRACTION_CACHE[cache_key] = result
    return result

def classify_document_for_phase2(
    metadata: dict[str, Any],
    *,
    pages_checked: int = 0,
    chars: int = 0,
    english_ratio: float = 0.0,
    max_pages_to_check: int = 80,
    min_chars: int = PHASE2_MIN_EXTRACTED_CHARS,
    min_chars_per_checked_page: float = PHASE2_MIN_CHARS_PER_CHECKED_PAGE,
    min_english_ratio: float = PHASE2_MIN_ENGLISH_RATIO,
    standard_paper_max_pages: int = PHASE2_STANDARD_PAPER_MAX_PAGES,
    long_document_page_threshold: int = PHASE2_LONG_DOCUMENT_PAGE_THRESHOLD,
    book_page_threshold: int = PHASE2_BOOK_LIKE_PAGE_THRESHOLD,
    huge_file_mb: float = PHASE2_HUGE_FILE_MB,
    extraction_sanity_pass: bool = True,
    extraction_sanity_flags: list[str] | None = None,
) -> dict[str, Any]:
    suffix = str(metadata.get("suffix") or "").lower()
    exists = bool(metadata.get("exists"))
    try:
        pages_total = int(metadata.get("pages_total") or 0)
    except Exception:
        pages_total = 0
    try:
        size_mb = float(metadata.get("size_mb") or 0.0)
    except Exception:
        size_mb = 0.0
    chars_per_checked_page = round(chars / pages_checked, 2) if pages_checked else 0.0
    flags: list[str] = []
    review_reasons: list[str] = []
    operational_warnings: list[str] = []
    extraction_sanity_flags = list(extraction_sanity_flags or [])

    if not extraction_sanity_pass:
        flags.append("unusable_text_layer")
        review_reasons.append("extraction_sanity_failed")
        for sanity_flag in extraction_sanity_flags:
            flags.append(str(sanity_flag))

    if not exists:
        flags.append("path_not_found"); review_reasons.append("path_not_found")
    if suffix and suffix not in DOCUMENT_EXTENSIONS:
        flags.append(f"unsupported_extension:{suffix}"); review_reasons.append("unsupported_extension")
    if size_mb >= huge_file_mb:
        # Binary PDF size is an operational concern, not an SLR eligibility or
        # extraction-quality criterion. A large but normally extractable 51-page
        # PDF must not be diverted to manual review solely because it is 800 MB.
        flags.append("large_binary_file")
        operational_warnings.append(f"large_binary_file_over_{int(huge_file_mb)}mb")
    if pages_checked == 0:
        flags.append("no_pages_extracted"); review_reasons.append("no_pages_extracted")
    if chars < min_chars:
        flags.append("weak_text"); review_reasons.append(f"chars_below_{min_chars}")
    if pages_checked and chars_per_checked_page < min_chars_per_checked_page:
        flags.append("low_chars_per_page"); review_reasons.append(f"chars_per_page_below_{int(min_chars_per_checked_page)}")
    if extraction_sanity_pass and english_ratio and english_ratio < min_english_ratio:
        flags.append("language_below_threshold"); review_reasons.append(f"english_ratio_below_{min_english_ratio}")
    if pages_total and max_pages_to_check and pages_total > max_pages_to_check and suffix not in {".xml", ".nxml"}:
        # (XML: pseudo-pages are sections and are read in full, see extract_document_pages_for_evidence)
        flags.append("truncated_scan"); review_reasons.append(f"extraction_limited_to_first_{max_pages_to_check}_pages")

    language_ok = bool(extraction_sanity_pass and english_ratio >= min_english_ratio)
    ok_extractable = bool(exists and suffix in DOCUMENT_EXTENSIONS and pages_checked > 0 and chars >= min_chars and extraction_sanity_pass and language_ok)

    if suffix in {".xml", ".nxml"}:
        doc_length_class = "xml_structured_article"
        standard_auto_eligible = bool(ok_extractable and "truncated_scan" not in flags)
        recommended_action = "process_auto_xml_structured_fulltext" if standard_auto_eligible else "manual_review_or_repair_xml"
    elif suffix == ".pdf" and pages_total > 0:
        if pages_total <= standard_paper_max_pages:
            doc_length_class = "standard_paper"
            standard_auto_eligible = bool(ok_extractable)
            if standard_auto_eligible:
                recommended_action = "process_standard_auto"
            elif not extraction_sanity_pass:
                recommended_action = "ocr_or_replace_bad_text_layer"
            else:
                recommended_action = "repair_or_exclude_no_extractable_or_nonenglish_text"
        elif pages_total <= long_document_page_threshold:
            doc_length_class = "long_document_review"
            flags.append(f"length_over_{standard_paper_max_pages}_pages"); review_reasons.append(f"length_over_{standard_paper_max_pages}_pages")
            standard_auto_eligible = False
            recommended_action = "manual_long_document_review_then_process_full_if_article_like_or_selected_sections"
        else:
            doc_length_class = "very_long_document_review"
            flags.append(f"length_over_{long_document_page_threshold}_pages"); review_reasons.append(f"length_over_{long_document_page_threshold}_pages")
            if pages_total >= book_page_threshold:
                flags.append("book_like"); review_reasons.append(f"book_like_over_{book_page_threshold}_pages")
            standard_auto_eligible = False
            recommended_action = "manual_document_type_review_split_chapter_or_exclude_collection"
    elif suffix == ".pdf":
        doc_length_class = "unknown_pdf_length"
        standard_auto_eligible = False
        review_reasons.append("unknown_pdf_length")
        recommended_action = "manual_review_unknown_pdf_length" if ok_extractable else "repair_or_exclude_no_extractable_text"
    else:
        doc_length_class = "unsupported_or_missing"
        standard_auto_eligible = False
        recommended_action = "fix_path_or_exclude_unsupported_document"

    pages_not_checked_due_to_max = max(0, pages_total - pages_checked) if pages_total else 0
    pages_beyond_standard_limit = max(0, pages_total - standard_paper_max_pages) if suffix == ".pdf" and pages_total else 0
    extraction_scope = (
        "no_pages" if pages_checked == 0 else
        "all_pages_checked" if pages_total and pages_checked >= pages_total else
        f"first_{pages_checked}_of_{pages_total}_pages" if pages_total else
        f"{pages_checked}_pages_checked_unknown_total"
    )
    needs_manual_review = bool((not standard_auto_eligible) or (not extraction_sanity_pass) or any(x in flags for x in ["book_like", "weak_text", "low_chars_per_page", "no_pages_extracted", "language_below_threshold", "unusable_text_layer"]))
    flags = list(dict.fromkeys(flags))
    review_reasons = list(dict.fromkeys(review_reasons))
    operational_warnings = list(dict.fromkeys(operational_warnings))
    return {
        "doc_length_class": doc_length_class,
        "standard_auto_eligible": bool(standard_auto_eligible),
        "needs_manual_review": bool(needs_manual_review),
        "ok_extractable": bool(ok_extractable),
        "language_ok": bool(language_ok),
        "extraction_sanity_pass": bool(extraction_sanity_pass),
        "extraction_sanity_flags": ";".join(extraction_sanity_flags),
        "recommended_action": recommended_action,
        "manual_review_reason": ";".join(review_reasons),
        "operational_warnings": ";".join(operational_warnings),
        "flags": ";".join(flags),
        "pages_total": pages_total,
        "pages_checked": pages_checked,
        "pages_not_checked_due_to_max": pages_not_checked_due_to_max,
        "pages_beyond_standard_limit": pages_beyond_standard_limit,
        "size_mb": size_mb,
        "chars": int(chars),
        "chars_per_checked_page": chars_per_checked_page,
        "english_ratio": round(float(english_ratio or 0.0), 4),
        "language": language_label_from_ratio(float(english_ratio or 0.0), min_english_ratio=min_english_ratio),
        "min_english_ratio": min_english_ratio,
        "extraction_scope": extraction_scope,
        "standard_paper_max_pages": standard_paper_max_pages,
        "max_pages_to_check": max_pages_to_check,
    }


def check_document_for_phase2(
    path: str | Path | None,
    *,
    record: dict[str, Any] | None = None,
    backend: str = "auto",
    max_pages_to_check: int = 80,
    min_chars: int = PHASE2_MIN_EXTRACTED_CHARS,
    min_chars_per_checked_page: float = PHASE2_MIN_CHARS_PER_CHECKED_PAGE,
    min_english_ratio: float = PHASE2_MIN_ENGLISH_RATIO,
    standard_paper_max_pages: int = PHASE2_STANDARD_PAPER_MAX_PAGES,
    long_document_page_threshold: int = PHASE2_LONG_DOCUMENT_PAGE_THRESHOLD,
    book_page_threshold: int = PHASE2_BOOK_LIKE_PAGE_THRESHOLD,
    huge_file_mb: float = PHASE2_HUGE_FILE_MB,
    allow_ocr_fallback: bool = True,
    ocr_dpi: int = 180,
    ocr_lang: str = "eng",
) -> dict[str, Any]:
    if not path:
        meta = {"path": "", "exists": False, "suffix": "", "size_bytes": 0, "size_mb": 0.0, "pages_total": 0, "metadata_backend": "", "metadata_error": "missing_pdf_path"}
        source = classify_source_profile(record)
        cls = classify_document_for_phase2(meta, pages_checked=0, chars=0, english_ratio=0.0, max_pages_to_check=max_pages_to_check, min_chars=min_chars, min_chars_per_checked_page=min_chars_per_checked_page, min_english_ratio=min_english_ratio, standard_paper_max_pages=standard_paper_max_pages, long_document_page_threshold=long_document_page_threshold, book_page_threshold=book_page_threshold, huge_file_mb=huge_file_mb)
        return {**meta, **source, **cls, "backend": "", "error": "missing_pdf_path", "image_heavy_pages": 0, "table_heavy_pages": 0}

    meta = document_basic_metadata(path, backend=backend)
    pages, used_backend, err = extract_document_pages_for_evidence(
        path, max_pages_to_scan=max_pages_to_check, backend=backend, min_chars=min_chars,
        min_english_ratio=min_english_ratio, allow_ocr_fallback=allow_ocr_fallback,
        ocr_dpi=ocr_dpi, ocr_lang=ocr_lang,
    )
    q = _pages_text_and_quality(pages, min_english_ratio=min_english_ratio)
    source = classify_source_profile(record, text_sample="\n".join(str(p.get("text") or "") for p in pages[:2]))
    cls = classify_document_for_phase2(
        meta, pages_checked=len(pages), chars=int(q["chars"]), english_ratio=float(q["english_ratio"]),
        max_pages_to_check=max_pages_to_check, min_chars=min_chars,
        min_chars_per_checked_page=min_chars_per_checked_page, min_english_ratio=min_english_ratio,
        standard_paper_max_pages=standard_paper_max_pages,
        long_document_page_threshold=long_document_page_threshold,
        book_page_threshold=book_page_threshold, huge_file_mb=huge_file_mb,
        extraction_sanity_pass=bool(q.get("sanity_pass", True)),
        extraction_sanity_flags=list(q.get("sanity_flags") or []),
    )
    return {
        **meta,
        **source,
        **cls,
        "backend": used_backend or "",
        "error": err or meta.get("metadata_error") or "",
        "image_heavy_pages": int(q.get("image_heavy_pages") or 0),
        "table_heavy_pages": int(q.get("table_heavy_pages") or 0),
        "cid_placeholder_count": int(q.get("cid_placeholder_count") or 0),
        "long_alpha_token_ratio": float(q.get("long_alpha_token_ratio") or 0.0),
        "very_long_alpha_token_ratio": float(q.get("very_long_alpha_token_ratio") or 0.0),
        "encoded_glyph_run_count": int(q.get("encoded_glyph_run_count") or 0),
        "encoded_glyph_run_ratio": float(q.get("encoded_glyph_run_ratio") or 0.0),
        "slash_word_pairs_ignored": int(q.get("slash_word_pairs_ignored") or 0),
        "mixed_case_runs_ignored": int(q.get("mixed_case_runs_ignored") or 0),
        "unicode_replacement_char_count": int(q.get("unicode_replacement_char_count") or 0),
        "space_ratio": float(q.get("space_ratio") or 0.0),
        "ocr_available": bool(_ocr_runtime_status()[0]),
        "ocr_runtime_status": _ocr_runtime_status()[1],
        "ocr_used": bool((used_backend or "").startswith("ocr_tesseract")),
        "text_layer_status": (
            "repaired_by_ocr" if (used_backend or "").startswith("ocr_tesseract") and bool(q.get("sanity_pass"))
            else "good_native_text" if bool(q.get("sanity_pass"))
            else "bad_native_text"
        ),
    }

# Authoritative source profile: body-text mentions of blogs do not classify a scholarly paper as news/marketing.
def classify_source_profile(record: dict[str, Any] | None = None, *, text_sample: str = "") -> dict[str, Any]:
    record = record or {}
    screening = record.get("screening") if isinstance(record.get("screening"), dict) else {}
    entry_type = str(record.get("entry_type") or record.get("item_type") or record.get("publication_type") or "").strip().lower()
    title = str(record.get("title") or "")
    venue = str(record.get("venue") or record.get("journal") or record.get("booktitle") or record.get("publicationTitle") or "")
    publisher = str(record.get("publisher") or "")
    doi = str(record.get("doi") or "")
    url = str(record.get("url") or "")
    source_file = str(record.get("source_file") or "")
    s4 = str(screening.get("S4_document_scholarliness") or record.get("S4_document_scholarliness") or "").lower()
    meta_blob = " ".join([entry_type, title, venue, publisher, doi, url, source_file]).lower()
    body_hint = (text_sample or "")[:3000].lower()

    # Same signal lists as classify_phase1_source_type (term_lists.json, source_*).
    is_news_marketing = contains_any(meta_blob, term_list("source_news_signals") + term_list("source_marketing_signals"))
    is_authoritative_grey = contains_any(meta_blob, term_list("source_authoritative_grey_signals")) or s4 == "authoritative_grey"
    is_standard = contains_any(meta_blob, term_list("source_standard_signals"))
    is_preprint = contains_any(meta_blob, term_list("source_preprint_signals")) or entry_type in set(term_list("source_preprint_entry_types"))
    has_scholarly_signal = contains_any(meta_blob, term_list("source_scholarly_signals")) or bool(doi)
    # If metadata is sparse, use very narrow paper-like body hints, not generic content words.
    body_has_academic_header = contains_any(body_hint, term_list("source_academic_body_markers"))
    is_scholarly_entry = entry_type in set(term_list("source_scholarly_entry_types"))

    if is_news_marketing and not is_authoritative_grey and not has_scholarly_signal:
        publication_type = "news_blog_or_vendor_marketing"
        peer_review_status = "not_peer_reviewed_likely"
        evidence_tier = "tier5_non_scholarly"
        source_authority_class = "non_authoritative_or_marketing"
        document_profile = "news_or_marketing"
        needs_authority_review = True
    elif is_scholarly_entry or has_scholarly_signal or s4 == "scholarly" or body_has_academic_header:
        is_conference = contains_any(meta_blob, term_list("source_conference_signals"))
        if entry_type == "article" or contains_any(meta_blob, term_list("source_journal_signals")):
            publication_type = "journal_article" if not is_conference else "conference_paper"
        elif entry_type in set(term_list("source_conference_entry_types")) or is_conference:
            publication_type = "conference_paper"
        elif entry_type in set(term_list("source_thesis_entry_types")) or contains_any(meta_blob, term_list("source_thesis_signals")):
            publication_type = "thesis"
        elif is_preprint:
            publication_type = "preprint_or_working_paper"
        else:
            publication_type = "scholarly_unknown_subtype"
        peer_review_status = "unclear" if is_preprint or publication_type == "scholarly_unknown_subtype" else "peer_reviewed_likely"
        evidence_tier = "tier4_non_peer_reviewed_preprint" if is_preprint else "tier1_peer_reviewed"
        source_authority_class = "scholarly"
        document_profile = "scholarly_article_like"
        needs_authority_review = bool(peer_review_status == "unclear")
    elif is_authoritative_grey or is_standard:
        publication_type = "standard_spec" if is_standard else "report_or_whitepaper"
        peer_review_status = "not_peer_reviewed_likely"
        evidence_tier = "tier3_authoritative_grey"
        source_authority_class = "authoritative_grey_candidate"
        document_profile = "authoritative_grey"
        needs_authority_review = True
    else:
        publication_type = "unknown"
        peer_review_status = "unclear"
        evidence_tier = "unknown"
        source_authority_class = "unknown"
        document_profile = "unknown"
        needs_authority_review = True
    return {
        "publication_type": publication_type,
        "peer_review_status": peer_review_status,
        "evidence_tier": evidence_tier,
        "source_authority_class": source_authority_class,
        "document_profile": document_profile,
        "needs_authority_review": bool(needs_authority_review),
    }

# ---------------------------------------------------------------------------
# PATCH 2026-07-01: Phase-1 v5.8 central source-type logic and enums
# ---------------------------------------------------------------------------
# Phase 1 and Phase 2 must not maintain diverging source-type heuristics.  The
# following Phase-1 metadata classifier is the authoritative TKA-level source
# classifier. Phase 2 can still re-check source authority with full-text/PDF QA,
# but should not default scholarly records to grey literature.

PHASE1_ENUMS["S5_study_nature_guess"] = [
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

PHASE1_SOURCE_TYPE_ENUMS = {
    "publication_type": [
        "journal_article", "conference_paper", "workshop_paper", "book_chapter",
        "edited_volume", "preprint", "working_paper", "thesis", "report",
        "standard_spec", "whitepaper", "news_blog", "vendor_marketing",
        "dataset", "unknown",
    ],
    "peer_review_status": ["peer_reviewed_likely", "not_peer_reviewed_likely", "unclear"],
    "evidence_tier": [
        "tier1_peer_reviewed", "tier2_scholarly_unclear",
        "tier3_authoritative_grey", "tier4_non_peer_reviewed_preprint",
        "tier5_non_scholarly", "unknown",
    ],
    "source_type_confidence": ["HIGH", "MEDIUM", "LOW"],
}

PHASE1_SOURCE_AUTHORITY_CLASSES = [
    "scholarly",
    "scholarly_unclear",
    "primary_authoritative_grey_candidate",
    "contextual_grey_or_source_review",
    "non_authoritative_or_marketing",
    "dataset_or_artifact",
    "unknown",
]

# Signal lists live in term_lists.json (source_*); classify_source_profile uses the same lists.


def _phase1_low_meta(record: dict[str, Any] | None) -> dict[str, str]:
    record = record or {}
    return {
        "entry_type": str(record.get("entry_type") or record.get("item_type") or record.get("publication_type") or "").strip().lower(),
        "title": str(record.get("title") or "").strip(),
        "venue": str(record.get("venue") or record.get("journal") or record.get("booktitle") or record.get("publicationTitle") or "").strip(),
        "publisher": str(record.get("publisher") or "").strip(),
        "doi": str(record.get("doi") or "").strip(),
        "url": str(record.get("url") or "").strip(),
        "source_file": str(record.get("source_file") or "").strip(),
        "notes": str(record.get("notes") or record.get("note") or "").strip(),
    }


def _phase1_source_blob(record: dict[str, Any] | None) -> str:
    m = _phase1_low_meta(record)
    return " ".join(m.values()).lower()


def _phase1_evidence(record: dict[str, Any] | None, terms: Iterable[str], max_items: int = 6) -> list[str]:
    meta = _phase1_low_meta(record)
    terms = [t for t in terms if t]
    out: list[str] = []
    for key in ["entry_type", "venue", "publisher", "doi", "url", "source_file", "notes", "title"]:
        val = meta.get(key) or ""
        if val and contains_any(val, terms):
            item = f"{key}: {val}"
            if item not in out:
                out.append(item[:400])
        if len(out) >= max_items:
            break
    return out


def _phase1_source_authority_from_labels(publication_type: str, evidence_tier: str, confidence: str) -> tuple[str, bool]:
    if publication_type in {"journal_article", "conference_paper", "workshop_paper"} and evidence_tier == "tier1_peer_reviewed":
        return "scholarly", False
    if publication_type in {"book_chapter", "edited_volume", "thesis", "preprint", "working_paper"} or evidence_tier in {"tier2_scholarly_unclear", "tier4_non_peer_reviewed_preprint"}:
        return "scholarly_unclear", True
    if evidence_tier == "tier3_authoritative_grey" and publication_type in {"standard_spec", "report", "whitepaper"}:
        return "primary_authoritative_grey_candidate", True
    if publication_type in {"news_blog", "vendor_marketing"} or evidence_tier == "tier5_non_scholarly":
        return "non_authoritative_or_marketing", True
    if publication_type == "dataset":
        return "dataset_or_artifact", True
    return "unknown", confidence != "HIGH"


def _phase1_source_obj(
    publication_type: str,
    peer_review_status: str,
    evidence_tier: str,
    confidence: str,
    evidence: list[str] | None = None,
    notes: str | None = None,
) -> dict[str, Any]:
    authority, needs_review = _phase1_source_authority_from_labels(publication_type, evidence_tier, confidence)
    return {
        "publication_type": publication_type,
        "peer_review_status": peer_review_status,
        "evidence_tier": evidence_tier,
        "source_type_confidence": confidence,
        "source_type_evidence": evidence or [],
        "source_type_notes": notes,
        "source_authority_class": authority,
        "needs_authority_review": bool(needs_review),
    }


def classify_phase1_source_type(record: dict[str, Any] | None = None) -> dict[str, Any]:
    """Deterministic source-type classification for Phase 1 TKA metadata.

    This function uses bibliographic metadata only. It intentionally does not read
    PDFs and does not treat body-text mentions of blogs/news as source type. The
    goal is a conservative TKA classifier that distinguishes scholarly records
    from authoritative grey literature instead of using `grey` as a default.
    """
    record = record or {}
    meta = _phase1_low_meta(record)
    entry = meta["entry_type"]
    blob = _phase1_source_blob(record)
    has_doi = bool(meta["doi"])
    preprint_signals = term_list("source_preprint_signals")
    dataset_signals = term_list("source_dataset_signals")
    authority_signals = term_list("source_authoritative_grey_signals")
    standard_signals = term_list("source_standard_signals")
    news_signals = term_list("source_news_signals")
    marketing_signals = term_list("source_marketing_signals")
    scholarly_signals = term_list("source_scholarly_signals")
    is_preprint = entry in set(term_list("source_preprint_entry_types")) or contains_any(blob, preprint_signals)
    is_dataset = entry in set(term_list("source_dataset_entry_types")) or contains_any(blob, dataset_signals)
    is_authoritative = contains_any(blob, authority_signals)
    is_standard = contains_any(blob, standard_signals)
    is_news = contains_any(blob, news_signals)
    is_marketing = contains_any(blob, marketing_signals)
    is_scholarly_entry = entry in set(term_list("source_scholarly_entry_types"))
    has_scholarly_signal = contains_any(blob, scholarly_signals) or has_doi

    if is_dataset and not (is_scholarly_entry or has_scholarly_signal):
        return _phase1_source_obj(
            "dataset", "not_peer_reviewed_likely", "tier5_non_scholarly", "MEDIUM",
            _phase1_evidence(record, dataset_signals),
            "Dataset/artifact metadata signal without clear scholarly venue.",
        )

    # Scholarly metadata wins over topical mentions of standards or CTI tools.
    if is_scholarly_entry or has_scholarly_signal:
        if is_preprint and not contains_any(blob, term_list("source_peer_review_venue_signals")):
            return _phase1_source_obj(
                "preprint" if entry != "working_paper" else "working_paper",
                "not_peer_reviewed_likely", "tier4_non_peer_reviewed_preprint", "MEDIUM",
                _phase1_evidence(record, preprint_signals + [entry]),
                "Preprint/working-paper signal; scholarly but peer-review status unclear.",
            )
        if entry in set(term_list("source_conference_entry_types")) or contains_any(blob, term_list("source_conference_signals")):
            pub = "workshop_paper" if contains_any(blob, term_list("source_workshop_signals")) else "conference_paper"
            return _phase1_source_obj(pub, "peer_reviewed_likely", "tier1_peer_reviewed", "HIGH", _phase1_evidence(record, scholarly_signals + [entry]), None)
        if entry in set(term_list("source_chapter_entry_types")):
            return _phase1_source_obj("book_chapter", "unclear", "tier2_scholarly_unclear", "MEDIUM", _phase1_evidence(record, scholarly_signals + [entry]), "Book chapter; review status usually unclear in Phase 1.")
        if entry in set(term_list("source_thesis_entry_types")) or contains_any(blob, term_list("source_thesis_signals")):
            return _phase1_source_obj("thesis", "not_peer_reviewed_likely", "tier2_scholarly_unclear", "MEDIUM", _phase1_evidence(record, term_list("source_thesis_signals") + [entry]), "Thesis/dissertation; scholarly but not peer-reviewed article.")
        if entry in set(term_list("source_container_entry_types")) and not contains_any(blob, term_list("source_chapter_signals")):
            return _phase1_source_obj("edited_volume", "unclear", "tier2_scholarly_unclear", "MEDIUM", _phase1_evidence(record, scholarly_signals + [entry]), "Possible container volume; check granularity.")
        return _phase1_source_obj("journal_article", "peer_reviewed_likely", "tier1_peer_reviewed", "HIGH" if has_doi or contains_any(blob, term_list("source_journal_signals")) else "MEDIUM", _phase1_evidence(record, scholarly_signals + [entry]), None)

    if is_authoritative or is_standard:
        if is_standard:
            pub = "standard_spec"
            notes = "Authoritative standard/specification candidate."
        elif contains_any(blob, term_list("source_whitepaper_signals")):
            pub = "whitepaper"
            notes = "Authoritative grey-literature whitepaper candidate."
        else:
            pub = "report"
            notes = "Authoritative grey-literature report candidate."
        return _phase1_source_obj(pub, "not_peer_reviewed_likely", "tier3_authoritative_grey", "MEDIUM", _phase1_evidence(record, authority_signals + standard_signals), notes)

    if is_marketing:
        return _phase1_source_obj("vendor_marketing", "not_peer_reviewed_likely", "tier5_non_scholarly", "HIGH", _phase1_evidence(record, marketing_signals), "Vendor/marketing source signal.")
    if is_news:
        return _phase1_source_obj("news_blog", "not_peer_reviewed_likely", "tier5_non_scholarly", "HIGH", _phase1_evidence(record, news_signals), "News/blog/editorial source signal.")

    return _phase1_source_obj("unknown", "unclear", "unknown", "LOW", [], "No reliable source-type signal available from Phase-1 metadata.")
