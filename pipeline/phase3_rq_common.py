from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any, Callable

from pydantic import ValidationError

from pipeline_contracts import ContractError, canonical_routes, phase2_human_override, validate_phase2_contract
from slr_core import (
    ATOM_LINE_FORMAT,
    term_lists_provenance,
    CODEBOOK_RELEASE_CANDIDATE,
    CODEBOOK_STATUS,
    CODEBOOK_VERSION,
    build_batch_jsonl,
    build_openai_responses_request,
    call_openai,
    ensure_dir,
    extract_text_from_openai_response,
    format_atom_line,
    label_in_track,
    load_api_key,
    load_jsonl,
    parse_model_json_file,
    RESEARCH_QUESTIONS,
    save_json,
    save_jsonl,
    sleep_between_requests,
    term_list,
    write_xlsx,
)
from slr_review import review_allows_continue, write_review_artifacts


def normalize_text(text: str | None) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _file_sha256(path: Path) -> str | None:
    try:
        return _sha256_bytes(path.read_bytes())
    except Exception:
        return None


def _pipeline_commit() -> str | None:
    repo_root = Path(__file__).resolve().parents[1]
    try:
        return subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=repo_root, text=True, stderr=subprocess.DEVNULL
        ).strip() or None
    except Exception:
        return os.getenv("CTIPEDIA_PIPELINE_COMMIT") or None


def build_reproducibility_metadata(
    *,
    system_prompt: str,
    prompt_version: str,
    schema: dict[str, Any],
    model: str,
) -> dict[str, Any]:
    """v4 M1 provenance contract for every Phase-3 prepared record."""
    repo_root = Path(__file__).resolve().parents[1]
    codebook = repo_root / "protocol" / "CTIpedia_Codebook_v4_0.json"
    retrieval = Path(__file__).resolve().parent / "semantic_retrieval_config_v4.json"
    runtime_profile = Path(__file__).resolve().parent / "API_RUNTIME_PROFILE_v4.json"
    schema_bytes = json.dumps(schema, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return {
        "codebook_version": CODEBOOK_VERSION,
        "codebook_status": CODEBOOK_STATUS,
        "codebook_release_candidate": CODEBOOK_RELEASE_CANDIDATE,
        "codebook_sha256": _file_sha256(codebook),
        "schema_sha256": _sha256_bytes(schema_bytes),
        "prompt_version": prompt_version,
        "prompt_sha256": _sha256_bytes(system_prompt.encode("utf-8")),
        "retrieval_config_version": json.loads(retrieval.read_text(encoding="utf-8")).get("config_version") if retrieval.exists() else None,
        "retrieval_config_sha256": _file_sha256(retrieval),
        **term_lists_provenance(),
        "api_runtime_profile": "ctipedia_api_runtime_v4_0",
        "api_runtime_profile_sha256": _file_sha256(runtime_profile),
        "reasoning_effort": os.getenv("CTIPEDIA_REASONING_EFFORT", "medium"),
        "temperature": None,
        "top_p": None,
        "seed": None,
        "pipeline_commit": _pipeline_commit(),
        "model": model,
    }


# ---------------------------------------------------------------------------
# rc7: stated-only coding and cell-level evidence for RQ2 and RQ3
# ---------------------------------------------------------------------------
# Pilot 24 (generalised, no paper-specific content): most reviewer corrections in RQ2 and RQ3
# removed values the atoms do not state for the instance - typical uses and benefits of CTI,
# conceptual consequences and shifts the authors never claim, evaluations that are only aims.
# RQ1 already binds every coded value to cell evidence and needed the fewest corrections. The
# same contract now holds for the inference-prone fields of RQ2 and RQ3: a value needs a
# cell_evidence entry, otherwise it is removed at import and logged in auto_corrections (D11:
# under-coding is the safer error). The rules are written as codebook rules; names and wording
# of the pilot papers must not appear in prompts (prompt_holdout_selftest.py).
NEUTRAL_CODE_VALUES = {"none", "no_relation", "no_direction_claim", "unclear", "not_applicable", "unknown_or_unspecified"}
MODEL_CELL_SUPPORT_STATUSES = ["context_stated", "analytically_derived"]
_ACCEPTED_CELL_SUPPORT_STATUSES = {"definition_stated", "context_stated", "analytically_derived"}


def stated_only_rules(guarded_fields: list[str], neutral_values: list[str], claim_fields: list[str] | None = None) -> str:
    """Shared coding discipline for RQ2/RQ3 prompts; names the fields that need cell evidence and
    the track's neutral values (only values of the track's own schema, see prompt_selftest).

    claim_fields (rc8, D34/D39): fields that take what the paper claims or intends for its own
    artifact or process; they are named as the one exception to the general-claims sentence.
    Without them the text is the rc7 text unchanged (RQ3)."""
    neutral = ", ".join(neutral_values)
    exception = ("" if not claim_fields else
                 " Exception: " + " and ".join(claim_fields) + " take what the paper claims or intends for its own artifact or process, "
                 "wherever the paper states it.")
    return (
        "Coding discipline:\n"
        "- Code what the atoms state for this instance, not what is typical, plausible, intended or generally true of CTI. "
        "A benefit or effect claimed in general terms (motivation, introduction, conclusion, future work) is not a value of this instance."
        + exception + "\n"
        "- " + (neutral + " or an empty list" if neutral else "An empty list") + " is a complete answer whenever the atoms do not state a value. "
        "Under-coding is the safer error: a missing value can be added in review, a wrong one distorts the synthesis.\n"
        "- cell_evidence: one entry for every coded value of " + ", ".join(guarded_fields) + ", with dimension (the field name), "
        "value, support_status, evidence_atom_ids and basis. context_stated: an atom states the value for this instance (basis null). "
        "analytically_derived: the value follows from the cited atoms in one step that basis names in one sentence. "
        + (f"Neutral values ({neutral}) need no entry. " if neutral else "")
        + "A value without a valid entry is removed during import.\n"
    )


def cell_evidence_schema(dimensions: list[str]) -> dict[str, Any]:
    entry = {
        "type": "object", "additionalProperties": False,
        "properties": {
            "dimension": {"type": "string", "enum": list(dimensions)},
            "value": {"type": "string"},
            "support_status": {"type": "string", "enum": MODEL_CELL_SUPPORT_STATUSES},
            "evidence_atom_ids": {"type": "array", "items": {"type": "string"}},
            "basis": {"type": ["string", "null"]},
        },
        "required": ["dimension", "value", "support_status", "evidence_atom_ids", "basis"],
    }
    return {"type": "array", "items": entry}


def _valid_cell_keys(item: dict[str, Any]) -> set[tuple[str, str]]:
    allowed_atoms = {str(a) for a in item.get("evidence_atom_ids") or []}
    keys: set[tuple[str, str]] = set()
    for entry in item.get("cell_evidence") or []:
        if not isinstance(entry, dict):
            continue
        status = str(entry.get("support_status") or "")
        atoms = [str(a) for a in entry.get("evidence_atom_ids") or [] if str(a).strip()]
        if status not in _ACCEPTED_CELL_SUPPORT_STATUSES or not atoms:
            continue
        if allowed_atoms and not set(atoms) <= allowed_atoms:
            continue
        if status == "analytically_derived" and not entry.get("reviewer_added") and not str(entry.get("basis") or "").strip():
            continue
        keys.add((str(entry.get("dimension")), str(entry.get("value"))))
    return keys


def enforce_cell_evidence(item: dict[str, Any], guarded: dict[str, list[str]]) -> list[dict[str, Any]]:
    """Remove coded values of the guarded fields that have no valid cell_evidence entry.

    guarded: field -> value used when nothing is left (e.g. ["no_relation"] or []). Applies only
    to responses under the rc7 contract (the instance carries cell_evidence; legacy responses
    are left as they are). Returns the auto-correction log entries; the item is changed in place.
    """
    if "cell_evidence" not in item:
        return []
    valid = _valid_cell_keys(item)
    log: list[dict[str, Any]] = []
    for field, default in guarded.items():
        values = item.get(field)
        if not isinstance(values, list):
            continue
        keep = [v for v in values if str(v) in NEUTRAL_CODE_VALUES or (field, str(v)) in valid]
        removed = [v for v in values if v not in keep]
        if not removed:
            continue
        concrete = [v for v in keep if str(v) not in NEUTRAL_CODE_VALUES]
        item[field] = concrete or (keep if keep else list(default))
        log.append({"rule": "value_without_cell_evidence", "field": field, "removed": removed, "now": item[field]})
    prune_cell_evidence(item, guarded)
    return log


def prune_cell_evidence(item: dict[str, Any], guarded: dict[str, list[str]]) -> None:
    """Drop cell_evidence entries of guarded fields whose value is no longer coded.

    Called by enforce_cell_evidence and again after later import rules have changed a guarded
    field (e.g. an RQ3 field claim downgraded to a paper contribution loses evolution_direction):
    the reviewer sees no evidence for a value that is gone, and import and review give the same
    result (postprocess runs again after the review)."""
    if "cell_evidence" not in item:
        return
    coded = {(f, str(v)) for f in guarded for v in (item.get(f) or [])}
    item["cell_evidence"] = [e for e in item.get("cell_evidence") or []
                             if isinstance(e, dict) and ((str(e.get("dimension")), str(e.get("value"))) in coded
                                                         or str(e.get("dimension")) not in guarded)]


# rc7 (D33): every other coded list value of RQ2/RQ3 cites its atoms as well, in a compact entry
# (field, value, atom_ids; about 20 output tokens instead of about 38 for a cell_evidence entry,
# which repeats support_status and basis). The rule is soft: a value without a valid entry stays
# and is flagged in uncited_values for the review. These fields are descriptive (actors, artifacts,
# methods); deleting them would thin out the Phase-4 matrices, and the pilot corrections were in
# the guarded fields of D30.
def value_citation_rules(fields: list[str]) -> str:
    return (
        "- value_atoms: one entry for every other coded value of " + ", ".join(fields) + ": field, value "
        "(exactly as coded) and the IDs of the atoms that state it. Neutral values need no entry. "
        "A value without an entry stays but is flagged for review.\n"
    )


def value_atoms_schema(fields: list[str]) -> dict[str, Any]:
    entry = {
        "type": "object", "additionalProperties": False,
        "properties": {
            "field": {"type": "string", "enum": list(fields)},
            "value": {"type": "string"},
            "atom_ids": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["field", "value", "atom_ids"],
    }
    return {"type": "array", "items": entry}


def variant_without_value_citations(system_prompt: str, schema: dict[str, Any], prompt_version: str,
                                    fields: list[str], collection: str) -> tuple[str, dict[str, Any], str]:
    """The rc7 prompt and schema without D33 (value_atoms): A/B variant D, and the runner with
    CTIPEDIA_VALUE_CITATIONS=0 (decision R2). The prompt version ends in _noD33."""
    import copy
    rule = value_citation_rules(fields)
    if rule not in system_prompt:
        rule = rule.rstrip("\n")  # the rule closes the track rules, which phase3_system_prompt strips
    if rule not in system_prompt:
        raise ValueError("value citation rule not found in the system prompt")
    variant = copy.deepcopy(schema)
    item = variant.get("schema", variant)["properties"][collection]["items"]
    item["properties"].pop("value_atoms", None)
    item["required"] = [k for k in item["required"] if k != "value_atoms"]
    return system_prompt.replace(rule, ""), variant, prompt_version + "_noD33"


_SOFT_NEUTRAL_VALUES = NEUTRAL_CODE_VALUES | {"unspecified", "not_stated"}


def flag_uncited_values(item: dict[str, Any], fields: list[str]) -> None:
    """D33: keep only value_atoms entries of values still coded and list the coded values without a
    valid entry in uncited_values. Values are never removed. Legacy responses (no value_atoms) stay
    as they are. Run after every rule that changes these fields (postprocess runs again after a
    review, so the result is idempotent)."""
    if "value_atoms" not in item:
        return
    coded = {(f, str(v)) for f in fields for v in (item.get(f) or [])}
    kept: list[dict[str, Any]] = []
    cited: set[tuple[str, str]] = set()
    for entry in item.get("value_atoms") or []:
        if not isinstance(entry, dict):
            continue
        key = (str(entry.get("field")), str(entry.get("value")))
        if key not in coded:
            continue
        kept.append(entry)
        if [a for a in entry.get("atom_ids") or [] if str(a).strip()]:
            cited.add(key)
    item["value_atoms"] = kept
    item["uncited_values"] = [{"field": f, "value": v} for f in fields for v in (item.get(f) or [])
                              if str(v) not in _SOFT_NEUTRAL_VALUES and (f, str(v)) not in cited]


def record_auto_corrections(item: dict[str, Any], entries: list[dict[str, Any]]) -> None:
    """Append auto-correction log entries once (postprocess also runs again after a review)."""
    if not entries:
        return
    existing = [x for x in item.get("auto_corrections") or [] if isinstance(x, dict)]
    seen = {json.dumps(x, sort_keys=True, ensure_ascii=False) for x in existing}
    for e in entries:
        key = json.dumps(e, sort_keys=True, ensure_ascii=False)
        if key not in seen:
            existing.append(e)
            seen.add(key)
    item["auto_corrections"] = existing


def phase3_system_prompt(track: str, rules: str) -> str:
    """System prompt of a Phase-3 extractor: the shared opening (task, research
    question, input) followed by the track's own rules."""
    n = track[-1]
    return (
        f"You code evidence for RQ{n} of a systematic literature review on Cyber Threat Intelligence (CTI).\n"
        f"RQ{n}: {RESEARCH_QUESTIONS[track]}\n\n"
        f'Input: record_id, title and evidence atoms, one per line as "{ATOM_LINE_FORMAT}": passages selected '
        "from the paper's full text. Use only these atoms, no outside knowledge, and cite them by their IDs exactly "
        "as given; an instance without valid atom IDs is discarded.\n"
        # rc3 (L7 pilot): questionnaire studies were typed "survey" and then counted as secondary studies.
        "paper_meta.paper_type: survey and sok are literature-based secondary studies (survey, review, mapping, "
        "systematization of knowledge); a questionnaire or interview study is empirical.\n\n"
        + rules.strip()
    )


# ---------------------------------------------------------------------------
# The paper's own abbreviation of a CTI name (Codebook v4.0-rc3, L7 pilot: 02887)
# ---------------------------------------------------------------------------
# A paper may introduce its own short form, e.g. "actionable threat intelligence (TI)",
# and then define or discuss "TI". A bare "TI" is never read as CTI globally (it is
# ambiguous); it counts only in the paper that introduces it, and only when the
# introducing passage is on record. The original wording is never replaced: the
# expansion is used for matching only.
_ABBREVIATION_TOKEN = r"[A-Z]{2,6}"


def _cti_expansion_names() -> list[str]:
    names = list(term_list("cti_full_names")) + list(term_list("cti_short_names"))
    return sorted(dict.fromkeys(n.lower() for n in names if n), key=len, reverse=True)


def _initials(name: str) -> str:
    return "".join(word[0] for word in re.split(r"[\s-]+", name.strip()) if word).upper()


def document_cti_abbreviations(record: dict[str, Any], atoms: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Abbreviations the paper itself introduces for a CTI name, with the introducing passage.

    Accepted: "<CTI name> (<ABBR>)" or "<ABBR> (<CTI name>)" in the title, the abstract or an
    evidence atom, where ABBR spells the initials of the name ("threat intelligence (TI)").
    Abbreviations that already are CTI acronyms (term_lists.json: cti_acronyms) are skipped.
    """
    names = _cti_expansion_names()
    if not names:
        return []
    name_re = "(?i:" + "|".join(re.escape(n) for n in names) + ")"
    forward = re.compile(rf"(?<![A-Za-z0-9])({name_re})\s*\(\s*({_ABBREVIATION_TOKEN})\s*\)")
    reverse = re.compile(rf"(?<![A-Za-z0-9])({_ABBREVIATION_TOKEN})\s*\(\s*({name_re})\s*\)")
    known = {str(t).upper() for t in term_list("cti_acronyms")}
    sources: list[tuple[str, Any, str]] = [("title", None, str(record.get("title") or "")), ("abstract", None, str(record.get("abstract") or ""))]
    for atom in atoms or []:
        if isinstance(atom, dict):
            sources.append((f"atom:{atom.get('atom_id') or atom.get('id') or ''}", atom.get("page"), str(atom.get("text") or "")))
    found: dict[str, dict[str, Any]] = {}
    for source, page, text in sources:
        text = normalize_text(text)
        for regex, name_group, abbr_group in ((forward, 1, 2), (reverse, 2, 1)):
            for m in regex.finditer(text):
                name, abbr = m.group(name_group).lower(), m.group(abbr_group)
                if abbr.upper() in known or abbr.upper() != _initials(name) or abbr in found:
                    continue
                start = max(0, m.start() - 80)
                found[abbr] = {
                    "abbreviation": abbr, "expansion": name, "source": source, "page": page,
                    "quote": text[start:m.end() + 40],
                }
    return list(found.values())


def record_cti_abbreviations(*rows: dict[str, Any] | None) -> list[dict[str, Any]]:
    """The paper's own CTI abbreviations: from packet_meta (export since rc3); for a record
    prepared earlier they are detected again from its packet atoms, title and abstract.
    None when the Phase-2 gate denies the cyber context (I0)."""
    rows = tuple(r for r in rows if isinstance(r, dict))
    for row in rows:
        if (row.get("fulltext_gate") or {}).get("I0_cyber_context") is False and phase2_human_override(row) is None:
            return []
    for row in rows:
        meta = row.get("packet_meta") or {}
        if "document_cti_abbreviations" in meta:
            return [x for x in meta.get("document_cti_abbreviations") or [] if isinstance(x, dict)]
    for row in rows:
        meta = row.get("packet_meta") or {}
        atoms = list((meta.get("evidence_atoms_by_id") or {}).values())
        if atoms or row.get("title"):
            return document_cti_abbreviations(row, atoms)
    return []


def _abbreviation_re(abbr: str) -> re.Pattern[str]:
    return re.compile(rf"(?<![A-Za-z0-9]){re.escape(abbr)}(?![A-Za-z0-9])")


def expand_cti_abbreviations(text: str | None, abbreviations: list[dict[str, Any]]) -> str:
    """Text for matching only: the paper's own abbreviation replaced by its CTI name."""
    out = str(text or "")
    for entry in abbreviations or []:
        abbr = str(entry.get("abbreviation") or "")
        if abbr:
            out = _abbreviation_re(abbr).sub(str(entry.get("expansion") or abbr), out)
    return out


def cti_abbreviations_used(text: str | None, abbreviations: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The entries of ``abbreviations`` that occur in ``text`` (provenance for an instance)."""
    value = str(text or "")
    return [
        {k: entry.get(k) for k in ("abbreviation", "expansion", "source", "page")}
        for entry in abbreviations or []
        if entry.get("abbreviation") and _abbreviation_re(str(entry["abbreviation"])).search(value)
    ]


def filter_phase2_records(rows: list[dict[str, Any]], track: str) -> list[dict[str, Any]]:
    """Filter exclusively by the canonical A1/A2/B route.

    Legacy aliases are validated but never used as alternate admission paths.
    A mismatch is fatal because silently accepting a stale alias reproduces the
    no-track leakage observed in the 150-record run.
    """
    route = {"rq1": "A1", "rq2": "A2", "rq3": "B"}.get(track)
    if route is None:
        raise ValueError(f"unknown Phase-3 track: {track}")
    out: list[dict[str, Any]] = []
    for row in rows:
        if not review_allows_continue(row):
            continue
        try:
            validate_phase2_contract(row)
        except ContractError as exc:
            raise ValueError(f"FATAL_ROUTING_INCONSISTENCY record_id={row.get('record_id')}: {exc}") from exc
        if route in canonical_routes(row):
            out.append(row)
    return out

def read_jsonl(path: str | Path) -> list[dict[str, Any]]:
    return load_jsonl(path)


def load_atoms_jsonl(path: str | Path | None) -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = {}
    if not path:
        return out
    for row in load_jsonl(path):
        rid = str(row.get("record_id") or "")
        if rid:
            out[rid] = list(row.get("atoms") or [])
    return out


def atom_relevant_for_track(atom: dict[str, Any], track: str) -> bool:
    """Track filter; the label rules live in term_lists.json (label_routing.phase3_tracks)."""
    roles = {str(x).lower() for x in atom.get("support_roles") or atom.get("atom_groups") or []}
    typ = str(atom.get("atom_type") or "").lower()
    rq = str(atom.get("rq_hint") or "").lower()
    sem = {str(x).lower() for x in atom.get("semantic_query_types") or []}
    return label_in_track(roles | sem | {typ, rq}, track)


def _atom_id(atom: dict[str, Any], idx: int) -> str:
    raw = str(atom.get("atom_id") or atom.get("id") or f"A{idx:04d}")
    return re.sub(r"[^A-Za-z0-9_-]", "", raw)[:40] or f"A{idx:04d}"


# Phase-2 evidence lists whose atoms belong to a Phase-3 track (rc4).
TRACK_GATE_LISTS = {
    "rq1": ("rq1_atom_ids",),
    "rq2": ("rq2_creation_atom_ids", "rq2_sharing_atom_ids", "rq2_usage_atom_ids", "rq2_feedback_atom_ids"),
    "rq3": ("rq3_atom_ids",),
}


def gate_cited_atom_ids(record: dict[str, Any] | None, track: str) -> set[str]:
    """Atom IDs the Phase-2 gate cited as evidence for this track (fulltext_gate.evidence_support)."""
    support = ((record or {}).get("fulltext_gate") or {}).get("evidence_support") or {}
    return {str(x) for key in TRACK_GATE_LISTS.get(track, ()) for x in support.get(key) or []}


def _atom_is_unlabelled(atom: dict[str, Any]) -> bool:
    groups = [str(x) for x in atom.get("quota_groups") or []]
    if groups:
        return groups == ["general"]
    labels = [str(x) for x in (atom.get("semantic_query_types") or [])] + [str(x) for x in (atom.get("support_roles") or []) if str(x) != "general"]
    return not labels and str(atom.get("rq_hint") or "general") in {"general", "support", ""}


def _atom_relevance(atom: dict[str, Any]) -> float:
    try:
        if atom.get("atom_score") is not None:
            return float(atom["atom_score"])
        scores = [float(x) for x in atom.get("semantic_scores") or []]
        return 100.0 * max(scores) if scores else 0.0
    except Exception:
        return 0.0


def select_track_atoms(atoms: list[dict[str, Any]], *, track: str, max_atoms: int, gate_cited: set[str] | None = None) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Atoms of a Phase-3 packet (rc4, pilot 24 F25/F11).

    Tier 1: atoms the Phase-2 gate cited for this track; tier 2: atoms whose labels belong to
    the track (term_lists.json phase3_tracks); tier 3: unlabelled atoms ("general"), which
    before rc4 never reached a packet (00348 A0036 feedback mechanism, 02887 A0080-A0082);
    tier 4: atoms labelled for another track (00348 A0047/A0048, the platform's usage over
    time, carried RQ2 labels and never reached RQ3).
    Audit 27.11.2026 (register 21.1 #3): tier 4 now applies to RQ1 as well. Before, RQ1 left
    out atoms with only RQ2/RQ3 labels although max_atoms <= 0 promises every released atom
    (A/B data: RQ1 packets held 869 of 1,369 released atoms of the 14 A1 records). The labels
    come from the retrieval queries, so the filter tied what RQ1 sees to how the queries
    phrase definitions. The tiers still order the atoms when a cap is set.
    Within a tier the atom score decides; the packet shows the chosen atoms in document order.
    """
    gate_cited = gate_cited or set()
    tiers: list[tuple[int, int, dict[str, Any]]] = []
    counts = {"gate_cited": 0, "track_labelled": 0, "unlabelled": 0, "other_track": 0}
    for idx, atom in enumerate(atoms):
        aid = str(atom.get("atom_id") or "")
        if (aid and aid in gate_cited) or atom.get("protected"):
            # rc6: reviewer-added / repair-protected atoms go to every track like gate-cited ones
            tier = 0; counts["gate_cited"] += 1
        elif atom_relevant_for_track(atom, track):
            tier = 1; counts["track_labelled"] += 1
        elif _atom_is_unlabelled(atom):
            tier = 2; counts["unlabelled"] += 1
        else:
            tier = 3; counts["other_track"] += 1
        tiers.append((tier, idx, atom))
    ranked = sorted(tiers, key=lambda t: (t[0], -_atom_relevance(t[2]), t[1]))
    # rc6: max_atoms <= 0 = every eligible atom (runner default; a later step does not cut what
    # the atom review released)
    chosen = sorted(ranked if max_atoms <= 0 else ranked[:max_atoms], key=lambda t: t[1])
    counts["eligible"] = len(tiers)
    counts["omitted_by_max_atoms"] = max(0, len(tiers) - len(chosen))
    return [t[2] for t in chosen], counts


def format_atoms(atoms: list[dict[str, Any]], *, track: str, max_atoms: int, max_atom_chars: int, gate_cited: set[str] | None = None) -> tuple[str, dict[str, dict[str, Any]]]:
    selected, _ = select_track_atoms(atoms, track=track, max_atoms=max_atoms, gate_cited=gate_cited)
    lines = ["[EVIDENCE ATOMS]"]
    amap: dict[str, dict[str, Any]] = {}
    for i, atom in enumerate(selected, 1):
        aid = _atom_id(atom, i)
        text = normalize_text(atom.get("text"))
        if len(text) > max_atom_chars:
            text = text[:max_atom_chars].rstrip() + " [ATOM_TRUNCATED]"
        if not text:
            continue
        item = {**atom, "atom_id": aid, "text": text}
        amap[aid] = item
        lines.append(format_atom_line(aid, atom, text))
    return "\n".join(lines), amap


def build_phase3_packet(record: dict[str, Any], atoms_by_record: dict[str, list[dict[str, Any]]], *, track: str, max_atoms: int, max_atom_chars: int) -> tuple[str, dict[str, Any]]:
    rid = str(record.get("record_id") or "")
    atoms = atoms_by_record.get(rid, [])
    gate_cited = gate_cited_atom_ids(record, track)
    track_atoms = [a for a in atoms if atom_relevant_for_track(a, track) or str(a.get("atom_id") or "") in gate_cited or a.get("protected")]
    if not atoms:
        return "", {"record_id": rid, "packet_status": "missing_evidence_atoms", "atoms_available": 0, "atoms_in_packet": 0, "evidence_atoms_by_id": {}}
    if not track_atoms:
        return "", {"record_id": rid, "packet_status": "missing_track_evidence_atoms", "atoms_available": len(atoms), "atoms_in_packet": 0, "evidence_atoms_by_id": {}}

    _, tier_counts = select_track_atoms(atoms, track=track, max_atoms=max_atoms, gate_cited=gate_cited)
    atom_text, amap = format_atoms(atoms, track=track, max_atoms=max_atoms, max_atom_chars=max_atom_chars, gate_cited=gate_cited)
    # The packet is the whole user message: the record and its atoms, nothing else.
    # Phase-2 routing and gate judgments are not shown, so the extraction does not
    # lean on them.
    packet = f"record_id: {rid}\ntitle: {normalize_text(record.get('title'))}\n\n" + atom_text
    return packet, {
        "record_id": rid,
        "packet_status": "prepared_atom_bound",
        "packet_source": "evidence_atoms",
        "atoms_available": len(atoms),
        "track_atoms_available": len(track_atoms),
        "atoms_in_packet": len(amap),
        "gate_cited_atoms": tier_counts["gate_cited"],
        "unlabelled_atoms_eligible": tier_counts["unlabelled"],
        "atoms_omitted_by_max_atoms": tier_counts["omitted_by_max_atoms"],
        "packet_selection": "gate_cited_labelled_unlabelled_other_v2_audit20261127",
        "other_track_atoms_eligible": tier_counts["other_track"],
        "evidence_atoms_by_id": amap,
        "packet_chars": len(packet),
        # Read from all atoms of the record, not only the packet: the passage that
        # introduces an abbreviation is often not an RQ atom itself.
        "document_cti_abbreviations": document_cti_abbreviations(record, atoms),
    }


def export_requests_common(
    *,
    records: list[dict[str, Any]],
    output_dir: Path,
    atoms_by_record: dict[str, list[dict[str, Any]]],
    track: str,
    system_prompt: str,
    user_builder: Callable[[dict[str, Any], str], str],
    schema_name: str,
    schema: dict[str, Any],
    model: str,
    service_tier: str,
    prompt_version: str,
    max_output_tokens: int,
    max_atoms: int,
    max_atom_chars: int,
    max_fulltext_chars: int = 0,
) -> list[tuple[str, dict[str, Any]]]:
    del max_fulltext_chars  # Fulltext fallback is intentionally disabled.
    prompts_dir = ensure_dir(output_dir / "prompts")
    requests_dir = ensure_dir(output_dir / "api_requests")
    ensure_dir(output_dir / "schemas")
    save_json(output_dir / "schemas" / f"{schema_name}.json", schema)
    reproducibility = build_reproducibility_metadata(
        system_prompt=system_prompt, prompt_version=prompt_version, schema=schema, model=model
    )
    save_json(output_dir / f"phase3_{track}_reproducibility.json", reproducibility)
    prepared: list[dict[str, Any]] = []
    quarantine: list[dict[str, Any]] = []
    entries: list[tuple[str, dict[str, Any]]] = []
    report: list[dict[str, Any]] = []
    prefix = f"phase3_{track}"
    for record in records:
        packet, stats = build_phase3_packet(record, atoms_by_record, track=track, max_atoms=max_atoms, max_atom_chars=max_atom_chars)
        row = {
            **record,
            "packet_status": stats.get("packet_status"),
            "packet_meta": stats,
            "reproducibility": reproducibility,
        }
        report.append({"record_id": record.get("record_id"), "title": record.get("title"), **{k:v for k,v in stats.items() if k != "evidence_atoms_by_id"}})
        if not packet:
            quarantine.append(row)
            continue
        row["phase3_packet"] = packet
        prepared.append(row)
        rid = str(record["record_id"])
        user_prompt = user_builder(record, packet)
        body = build_openai_responses_request(system_prompt, user_prompt, schema_name, schema, model, max_output_tokens=max_output_tokens, service_tier=service_tier, prompt_cache_key=f"ctipedia:{prompt_version}")
        (prompts_dir / f"{rid}.txt").write_text(user_prompt, encoding="utf-8")
        save_json(requests_dir / f"{rid}.json", body)
        entries.append((f"{track}:{rid}", body))
    save_jsonl(output_dir / f"{prefix}_prepared_records.jsonl", prepared)
    save_jsonl(output_dir / f"{prefix}_packet_quarantine.jsonl", quarantine)
    write_xlsx(report, output_dir / f"{prefix}_packet_report.xlsx", [(k,k) for k in ["record_id","title","packet_status","atoms_available","track_atoms_available","gate_cited_atoms","unlabelled_atoms_eligible","atoms_in_packet","atoms_omitted_by_max_atoms","packet_chars"]], sheet_name="packets")
    write_review_artifacts(prepared, output_dir, step_id=f"phase3_{track}_packet", next_step=f"phase3_{track}_extraction")
    return entries


def _response_payloads(path: str | Path | None, response_dir: str | Path | None) -> list[tuple[str | None, dict[str, Any], str]]:
    out: list[tuple[str | None, dict[str, Any], str]] = []
    if path:
        with Path(path).open("r", encoding="utf-8-sig") as f:
            for line_no, line in enumerate(f, 1):
                if not line.strip():
                    continue
                data = json.loads(line)
                custom = str(data.get("custom_id") or "") or None
                payload = data.get("response", {}).get("body") if isinstance(data.get("response"), dict) else data
                if not isinstance(payload, dict):
                    payload = data
                out.append((custom, payload, f"{path}:{line_no}"))
    elif response_dir:
        for fp in sorted(Path(response_dir).glob("response_*.json")):
            out.append((None, json.loads(fp.read_text(encoding="utf-8")), str(fp)))
    return out


def _parse_payload(payload: dict[str, Any]) -> dict[str, Any]:
    if any(k in payload for k in ["record_id", "definition_instances", "process_instances", "field_evolution_instances"]):
        return payload
    text = extract_text_from_openai_response(payload)
    if not text:
        raise ValueError("Could not extract JSON text from response")
    return json.loads(text)


def _iter_instances(result: dict[str, Any]) -> list[dict[str, Any]]:
    for key in ["definition_instances", "intelligence_lineage_instances", "boundary_concept_instances", "process_instances", "field_evolution_instances"]:
        for item in result.get(key) or []:
            if isinstance(item, dict):
                yield item


def _collect_atom_ids(obj: Any) -> list[str]:
    ids: list[str] = []
    if isinstance(obj, dict):
        for k,v in obj.items():
            if k.endswith("atom_ids") and isinstance(v,list):
                for x in v:
                    s=str(x or "").strip()
                    if s and s not in ids:
                        ids.append(s)
            else:
                for x in _collect_atom_ids(v):
                    if x not in ids: ids.append(x)
    elif isinstance(obj,list):
        for v in obj:
            for x in _collect_atom_ids(v):
                if x not in ids: ids.append(x)
    return ids


def _sanitize_atom_id_fields(
    obj: Any,
    amap: dict[str, dict[str, Any]],
    *,
    path: str = "instance",
) -> list[str]:
    """Recursively validate and normalize every ``*atom_ids`` list.

    Unknown IDs are removed in place at any nesting depth. The returned warnings
    include the exact object path, making quarantine and manual audit reproducible.
    """
    warnings: list[str] = []
    if isinstance(obj, dict):
        for key, value in list(obj.items()):
            child_path = f"{path}.{key}"
            if key.endswith("atom_ids"):
                if not isinstance(value, list):
                    warnings.append(f"invalid_atom_id_field_type:{child_path}:{type(value).__name__}")
                    obj[key] = []
                    continue
                valid: list[str] = []
                removed: list[str] = []
                for raw in value:
                    aid = str(raw).strip()
                    if aid in amap:
                        if aid not in valid:
                            valid.append(aid)
                    elif aid:
                        removed.append(aid)
                obj[key] = valid
                if removed:
                    warnings.append(f"removed_unknown_atom_ids:{child_path}={','.join(dict.fromkeys(removed))}")
            else:
                warnings.extend(_sanitize_atom_id_fields(value, amap, path=child_path))
    elif isinstance(obj, list):
        for index, value in enumerate(obj):
            warnings.extend(_sanitize_atom_id_fields(value, amap, path=f"{path}[{index}]"))
    return warnings


def _materialize_nested_evidence(obj: Any, amap: dict[str, dict[str, Any]]) -> None:
    """Materialize exact evidence for nested relation/claim objects independently."""
    if isinstance(obj, dict):
        local_ids: list[str] = []
        for key, value in obj.items():
            if key.endswith("atom_ids") and isinstance(value, list):
                for aid in value:
                    if aid in amap and aid not in local_ids:
                        local_ids.append(aid)
        if local_ids:
            quotes: list[str] = []
            pages: list[int] = []
            sections: list[str] = []
            for aid in local_ids:
                atom = amap[aid]
                text = normalize_text(atom.get("text"))
                if text and text not in quotes:
                    quotes.append(text)
                try:
                    page = int(atom.get("page"))
                    if page > 0 and page not in pages:
                        pages.append(page)
                except Exception:
                    pass
                section = str(atom.get("section_hint") or "").strip()
                if section and section not in sections:
                    sections.append(section)
            obj["evidence_quote"] = " \n".join(quotes) if quotes else None
            obj["evidence_pages"] = sorted(pages)
            obj["evidence_sections"] = sections
        for key, value in list(obj.items()):
            if key not in {"evidence_quote", "evidence_pages", "evidence_sections"}:
                _materialize_nested_evidence(value, amap)
    elif isinstance(obj, list):
        for value in obj:
            _materialize_nested_evidence(value, amap)


def _materialize_instance(instance: dict[str, Any], amap: dict[str, dict[str, Any]], *, require_evidence: bool = True) -> tuple[dict[str, Any], list[str]]:
    warnings = _sanitize_atom_id_fields(instance, amap)
    valid = _collect_atom_ids(instance)
    if require_evidence and not valid:
        raise ValueError("instance has no valid evidence atom IDs")
    quotes: list[str] = []
    pages: list[int] = []
    sections: list[str] = []
    for aid in valid:
        atom = amap[aid]
        text = normalize_text(atom.get("text"))
        if text and text not in quotes:
            quotes.append(text)
        try:
            page = int(atom.get("page"))
            if page > 0 and page not in pages:
                pages.append(page)
        except Exception:
            pass
        sec = str(atom.get("section_hint") or "").strip()
        if sec and sec not in sections:
            sections.append(sec)
    instance["evidence_atom_ids"] = valid
    instance["evidence_quote"] = " \n".join(quotes) if quotes else None
    if "page" in instance:
        instance["page"] = min(pages) if pages else None
    if "section" in instance:
        instance["section"] = "; ".join(sections) if sections else None
    instance["evidence_pages"] = sorted(pages)
    instance["evidence_sections"] = sections
    _materialize_nested_evidence(instance, amap)
    return instance, warnings


def _materialize_result_instances(
    result: dict[str, Any],
    amap: dict[str, dict[str, Any]],
    *,
    record_id: str,
    source: str,
) -> tuple[list[str], list[dict[str, Any]]]:
    """Materialize valid instances and quarantine only unsupported instances.

    A single model-generated instance that cites no atom from the actual
    track-specific packet must not invalidate other evidence-bound instances
    from the same record.
    """
    warnings: list[str] = []
    dropped: list[dict[str, Any]] = []
    collections = [
        "definition_instances",
        "intelligence_lineage_instances",
        "boundary_concept_instances",
        "process_instances",
        "field_evolution_instances",
    ]

    for collection in collections:
        raw_items = result.get(collection)
        if raw_items is None:
            continue

        kept: list[dict[str, Any]] = []
        for index, instance in enumerate(raw_items or []):
            if not isinstance(instance, dict):
                warnings.append(
                    f"dropped_non_object_instance:{collection}[{index}]"
                )
                dropped.append({
                    "record_id": record_id,
                    "source": source,
                    "collection": collection,
                    "index": index,
                    "instance_id": None,
                    "raw_atom_ids": [],
                    "reason": "instance_is_not_an_object",
                    "raw_instance": instance,
                })
                continue

            raw_atom_ids = _collect_atom_ids(instance)
            try:
                _, local_warnings = _materialize_instance(
                    instance,
                    amap,
                    require_evidence=True,
                )
                warnings.extend(local_warnings)
                kept.append(instance)
            except ValueError as exc:
                if str(exc) != "instance has no valid evidence atom IDs":
                    raise

                instance_id = instance.get("instance_id") or instance.get("id")
                warnings.append(
                    "dropped_instance_without_valid_track_evidence:"
                    f"{collection}[{index}]:id={instance_id}:"
                    f"raw_atom_ids={','.join(raw_atom_ids) or '<none>'}"
                )
                dropped.append({
                    "record_id": record_id,
                    "source": source,
                    "collection": collection,
                    "index": index,
                    "instance_id": instance_id,
                    "raw_atom_ids": raw_atom_ids,
                    "reason": "no_valid_track_evidence_atom_ids",
                    "raw_instance": instance,
                })

        result[collection] = kept

    return warnings, dropped


def _validate_json_schema(result: dict[str, Any], schema: dict[str, Any]) -> None:
    try:
        import jsonschema
    except Exception:
        return
    jsonschema.Draft202012Validator(schema).validate(result)


def _canonical_meta(base: dict[str, Any], model_meta: dict[str, Any] | None = None) -> dict[str, Any]:
    """Return canonical paper metadata.

    paper_type and cti_centrality come from the model when it gives a specific value;
    otherwise paper_type falls back to the Phase-1 study-nature guess. Title and source
    authority are inputs, not model output: they come from the record and its
    deterministic Phase-1 source type.
    """
    model_meta = dict(model_meta or {})
    screening = base.get("screening") or {}
    nature = str(screening.get("S5_study_nature_guess") or "").strip().lower()
    nature_map = {
        "empirical": "empirical",
        "conceptual": "conceptual",
        "design_science": "design_science",
        "review": "survey",
        "mapping": "survey",
        "comparative_study": "empirical",
        "measurement_study": "empirical",
        "standard_spec": "other",
    }
    model_type = str(model_meta.get("paper_type") or "").strip()
    fallback_type = str(((base.get("paper_meta") or {}).get("paper_type") or nature_map.get(nature) or "other"))
    centrality = str(model_meta.get("cti_centrality") or ((base.get("paper_meta") or {}).get("cti_centrality") or "substantial"))
    source_type = base.get("source_type") or {}
    source_authority = str(source_type.get("source_authority_class") or "unknown")
    publication_type = str(source_type.get("publication_type") or "")
    authority_map = {
        "scholarly": "peer_reviewed",
        "peer_reviewed_scholarly": "peer_reviewed",
        "scholarly_unclear": "unclear",
        "primary_authoritative_grey_candidate": "primary_authoritative_grey",
        "contextual_grey_or_source_review": "contextual_authoritative_grey",
        "non_authoritative_or_marketing": "news_or_blog" if publication_type == "news_blog" else "vendor_marketing",
        "dataset_or_artifact": "unclear",
        "unknown": "unclear",
    }
    canonical_authority = authority_map.get(source_authority, "unclear")
    peer_review_status = str(source_type.get("peer_review_status") or "unclear")
    needs_authority_review = bool(
        source_type.get("needs_authority_review")
        or canonical_authority in {"unclear", "news_or_blog", "vendor_marketing"}
        or peer_review_status == "unclear"
    )
    for key in ("title_extracted", "source_authority_class", "source_authority_needs_human_review"):
        model_meta.pop(key, None)  # older responses carried these; inputs win
    return {
        **model_meta,
        "title_extracted": base.get("title"),
        "paper_type": model_type if model_type and model_type != "other" else fallback_type,
        "cti_centrality": centrality,
        "publication_status": publication_type or base.get("entry_type") or "unclear",
        "peer_review_status": peer_review_status,
        "source_authority_class": canonical_authority,
        "source_authority_needs_human_review": needs_authority_review,
        "evidence_tier": source_type.get("evidence_tier") or "unknown",
    }


def import_responses_common(
    *,
    records: list[dict[str, Any]],
    output_dir: Path,
    track: str,
    responses_jsonl: str | Path | None,
    responses_dir: str | Path | None,
    schema: dict[str, Any],
    postprocessor: Callable[[dict[str, Any], dict[str, Any]], dict[str, Any]] | None = None,
    pydantic_model: Any | None = None,
) -> list[dict[str, Any]]:
    by_id={str(r.get("record_id")):r for r in records}
    seen: set[str] = set(); results=[]; quarantine=[]; instance_quarantine=[]
    payloads=_response_payloads(responses_jsonl,responses_dir)
    for custom,payload,source in payloads:
        try:
            obj=_parse_payload(payload)
            custom_rid=(custom.split(":",1)[1] if custom and ":" in custom else custom) or ""
            rid=custom_rid or str(obj.get("record_id") or "")
            if not rid or rid not in by_id:
                raise ValueError(f"unknown_record_id:{rid}")
            if rid in seen:
                raise ValueError(f"duplicate_response:{rid}")
            seen.add(rid)
            base=by_id[rid]
            amap=((base.get("packet_meta") or {}).get("evidence_atoms_by_id") or {})
            if not amap:
                raise ValueError("missing_packet_atom_map")
            _validate_json_schema(obj,schema)
            obj["record_id"]=rid
            obj["paper_meta"]=_canonical_meta(base, obj.get("paper_meta") or {})
            warnings, dropped_instances = _materialize_result_instances(
                obj,
                amap,
                record_id=rid,
                source=source,
            )
            instance_quarantine.extend(dropped_instances)
            if postprocessor:
                obj=postprocessor(obj,base)
            if pydantic_model is not None:
                obj=pydantic_model.model_validate(obj).model_dump(mode="json")
            merged={**base,**obj,"phase3_extraction_status":"extracted","validation_warnings":list(dict.fromkeys(warnings))}
            results.append(merged)
        except Exception as exc:
            quarantine.append({"source":source,"custom_id":custom,"error":str(exc),"payload":payload})
    for rid,base in by_id.items():
        if rid not in seen:
            quarantine.append({"record_id":rid,"error":"missing_response","title":base.get("title")})
    prefix=f"phase3_{track}"
    save_jsonl(output_dir/f"{prefix}_invalid_quarantine.jsonl",quarantine)
    save_jsonl(output_dir/f"{prefix}_invalid_instance_quarantine.jsonl",instance_quarantine)
    if quarantine:
        write_xlsx(quarantine,output_dir/f"{prefix}_invalid_quarantine.xlsx",[(k,k) for k in ["record_id","custom_id","source","error","title"]],sheet_name="quarantine")
    if instance_quarantine:
        write_xlsx(
            instance_quarantine,
            output_dir/f"{prefix}_invalid_instance_quarantine.xlsx",
            [(k,k) for k in ["record_id","source","collection","index","instance_id","raw_atom_ids","reason"]],
            sheet_name="invalid_instances",
        )
    return results


def api_mode_common(
    *,
    records: list[dict[str, Any]],
    output_dir: Path,
    entries: list[tuple[str, dict[str, Any]]],
    track: str,
    sleep_s: float,
    schema: dict[str, Any],
    postprocessor: Callable[[dict[str, Any], dict[str, Any]], dict[str, Any]] | None = None,
    pydantic_model: Any | None = None,
) -> list[dict[str, Any]]:
    raw=ensure_dir(output_dir/"raw_api_responses")
    key=load_api_key()
    response_lines=[]
    for custom,body in entries:
        payload=call_openai(body,key)
        rid=custom.split(":",1)[-1]
        save_json(raw/f"response_{rid}.json",payload)
        response_lines.append({"custom_id":custom,"response":{"body":payload}})
        sleep_between_requests(sleep_s)
    temp=output_dir/f"phase3_{track}_api_responses.jsonl"
    save_jsonl(temp,response_lines)
    return import_responses_common(records=records,output_dir=output_dir,track=track,responses_jsonl=temp,responses_dir=None,schema=schema,postprocessor=postprocessor,pydantic_model=pydantic_model)
