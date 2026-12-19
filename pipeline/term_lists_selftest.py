#!/usr/bin/env python3
"""Offline selftest for the shared term lists (term_lists.json).

Checks:
1. The file is well formed: every list has a description, used_by and terms;
   references resolve; no list repeats a term.
2. Nothing is dead: every list is referenced by another list or by code.
3. No drift: no pipeline module defines its own literal list of vocabulary terms
   (three or more vocabulary terms in one list/set/tuple literal).
4. Alignment invariants: Phase 1 screening groups contain every Phase-2 cue word
   of their buckets; Phase 2 grounding and the RQ3 filter use the same list;
   every heading type has a section score in the retrieval config; every semantic
   query family is routed somewhere.
5. Matching rule and a few behaviour examples.
6. Every change of the vocabulary has a changelog entry: the last entry names the
   current term_lists_version and the SHA-256 of the vocabulary content (everything
   except changelog, version and the file description), with change, reason,
   effect_type and measured_effect.
"""
from __future__ import annotations

import ast
import hashlib
import json
import sys
import warnings
from pathlib import Path

warnings.filterwarnings("ignore")
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import slr_core as core  # noqa: E402

FAILURES: list[str] = []


def check(cond: bool, msg: str) -> None:
    if not cond:
        FAILURES.append(msg)


raw = json.loads((HERE / "term_lists.json").read_text(encoding="utf-8"))
data = core.load_term_lists(reload=True)
lists = raw["lists"]

# 1) structure -------------------------------------------------------------------------
check(bool(raw.get("term_lists_version")), "term_lists_version missing")
for name, spec in lists.items():
    for key in ["description", "used_by", "terms"]:
        check(bool(spec.get(key)), f"list {name}: {key} missing or empty")
    terms = [str(t).casefold() for t in spec.get("terms") or []]
    dupes = sorted({t for t in terms if terms.count(t) > 1})
    check(not dupes, f"list {name}: duplicate terms {dupes}")
    check(all(t == t.strip() and t for t in terms), f"list {name}: empty or padded term")
for name in lists:
    core.term_list(name)  # raises on unresolved or circular references
for name, spec in (raw.get("combos") or {}).items():
    check(all(isinstance(c, list) and len(c) >= 2 for c in spec.get("combos") or []), f"combo list {name}: each combo needs two or more terms")
for bucket, spec in raw["weighted_cues"]["buckets"].items():
    check(spec.get("rq_group") in {"s0", "exclusion", "rq1", "rq2", "rq3"}, f"bucket {bucket}: invalid rq_group")
    check(all(float(w) > 0 for w in spec["weights"].values()), f"bucket {bucket}: weights must be > 0")
for group, spec in raw["phase1_screen_groups"]["groups"].items():
    for b in spec.get("cue_buckets") or []:
        check(b in raw["weighted_cues"]["buckets"], f"screen group {group}: unknown bucket {b}")
    for n in spec.get("lists") or []:
        check(n in lists, f"screen group {group}: unknown list {n}")

# 6) changelog (checked early so that its message comes first) ---------------------------
EFFECT_TYPES = {"recall", "precision", "source_classification", "normalization"}


def vocabulary_sha256(content: dict) -> str:
    vocab = {k: v for k, v in content.items() if k not in {"changelog", "term_lists_version", "description"}}
    return hashlib.sha256(json.dumps(vocab, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()


changelog = raw.get("changelog") or []
check(bool(changelog), "term_lists.json has no changelog")
for entry in changelog:
    for key in ("version", "date", "change", "reason", "effect_type", "measured_effect", "lists_sha256"):
        check(bool(entry.get(key)), f"changelog entry {entry.get('version')!r}: {key} missing")
    check(set(entry.get("effect_type") or []) <= EFFECT_TYPES, f"changelog entry {entry.get('version')!r}: effect_type must be from {sorted(EFFECT_TYPES)}")
if changelog:
    last, actual = changelog[-1], vocabulary_sha256(raw)
    check(str(last.get("version")) == str(raw.get("term_lists_version")),
          f"term_lists_version {raw.get('term_lists_version')!r} has no changelog entry (last entry: {last.get('version')!r})")
    check(last.get("lists_sha256") == actual,
          "term_lists.json changed since its last changelog entry: raise term_lists_version and add an entry "
          f"(version, date, change, reason, effect_type from {sorted(EFFECT_TYPES)}, measured_effect) with lists_sha256 {actual}")

# 2) nothing dead ------------------------------------------------------------------------
sources = {p.name: p.read_text(encoding="utf-8", errors="ignore") for p in HERE.glob("*.py") if p.name != Path(__file__).name}
code = "\n".join(sources.values())
referenced = {str(t)[1:] for spec in lists.values() for t in spec.get("terms") or [] if str(t).startswith("@")}
for spec in raw["phase1_screen_groups"]["groups"].values():
    referenced |= set(spec.get("lists") or [])
for name in lists:
    check(name in referenced or f'"{name}"' in code, f"list {name} is not used by any list or module")
for name in raw.get("combos") or {}:
    check(f'"{name}"' in code, f"combo list {name} is not used by any module")

# prompt examples: every example is a term of its list, and every entry is used ----------
for name, spec in (raw.get("prompt_examples") or {}).items():
    if not isinstance(spec, dict):
        continue
    member = spec.get("member_of")
    check(member in lists, f"prompt_examples {name}: unknown list {member!r}")
    terms = set(core.term_list(member)) if member in lists else set()
    for example in spec.get("examples") or []:
        check(str(example).casefold() in terms, f"prompt_examples {name}: {example!r} is not a term of {member}")
    check(bool(spec.get("examples")) and bool(spec.get("used_by")), f"prompt_examples {name}: examples or used_by missing")
    check(f'prompt_examples("{name}")' in code, f"prompt_examples {name} is not used by any prompt")

# 3) no inline vocabulary lists in modules ---------------------------------------------------
# Distinctive vocabulary: CTI, cyber and domain lists plus every multi-word phrase.
# Single generic words (collection, analysis, feedback ...) also occur as codebook
# enum labels and are not used for this check.
vocab: set[str] = set()
for name in lists:
    if name.startswith(("cti_", "cyber_", "non_cyber", "rq3_")):
        vocab |= set(core.term_list(name))
phrases: set[str] = set()
for spec in core.cue_buckets().values():
    phrases |= {t.strip("*") for t in spec["weights"]}
for terms in core.phase1_screen_terms().values():
    phrases |= {t.strip("*") for t in terms}
for _, words in core.section_heading_words():
    phrases |= set(words)
vocab |= {p for p in phrases if " " in p}
vocab = {v for v in vocab if len(v) > 2}


def _enum_context(stack: list[ast.AST]) -> bool:
    """True inside codebook enumerations (assignments to *ENUM* names or typing Literal[...])."""
    for node in stack:
        if isinstance(node, ast.Subscript) and getattr(node.value, "id", "") == "Literal":
            return True
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for tgt in targets:
                name = getattr(tgt, "id", "") or getattr(getattr(tgt, "value", None), "id", "")
                if "ENUM" in str(name).upper():
                    return True
    return False


def _walk(node: ast.AST, stack: list[ast.AST], fname: str) -> None:
    if isinstance(node, (ast.List, ast.Set, ast.Tuple)) and not _enum_context(stack):
        strings = [e.value.casefold() for e in node.elts if isinstance(e, ast.Constant) and isinstance(e.value, str)]
        hits = sorted({s for s in strings if s in vocab})
        if len(hits) >= 3:
            FAILURES.append(f"{fname}:{node.lineno}: inline vocabulary list {hits[:6]} - move it to term_lists.json")
    for child in ast.iter_child_nodes(node):
        _walk(child, stack + [node], fname)


for fname, src in sources.items():
    _walk(ast.parse(src), [], fname)

# 4) alignment invariants ---------------------------------------------------------------------
screen = core.phase1_screen_terms()
buckets = core.cue_buckets()
for group, spec in raw["phase1_screen_groups"]["groups"].items():
    for b in spec.get("cue_buckets") or []:
        missing = [t for t in buckets[b]["weights"] if t not in screen[group]]
        check(not missing, f"Phase-1 group {group} misses Phase-2 cue words of {b}: {missing}")
check(set(core.term_list("cti_grounding")) <= set(screen["cti_centrality_score"]), "Phase-1 CTI centrality must contain the grounding list")

import phase3_extract_rq3_field_evolution as rq3  # noqa: E402
import phase3_extract_rq1_definitions as rq1  # noqa: E402

samples = [
    "Organizations share IoCs and TTPs through MISP and STIX bundles.",
    "The intelligence cycle starts with intelligence requirements.",
    "We protect the abstraction layer of the network.",
    "Threat actors used spear phishing in this campaign.",
    "The analysis of data improves decisions.",
    "Cyber threat intelligence (CTI) is defined as evidence-based knowledge.",
]
for s in samples:
    check(rq3._is_cti_grounded(s) == core.phase2_has_cti_grounding(s), f"RQ3 filter and Phase-2 grounding disagree on: {s}")
check(core.phase2_has_cti_grounding(samples[0]), "grounding: IoC/MISP sentence must be grounded")
check(core.phase2_has_cti_grounding(samples[1]), "grounding: intelligence-cycle sentence must be grounded")
check(not core.phase2_has_cti_grounding(samples[2]), "grounding: 'protect'/'abstraction' must not match CTI")
check(not core.phase2_has_cti_grounding(samples[4]), "grounding: generic analysis sentence must not be grounded")

cfg = json.loads((HERE / "semantic_retrieval_config_v4.json").read_text(encoding="utf-8"))
section_scores = set((cfg.get("ranking") or {}).get("section_scores") or {})
for section, _ in core.section_heading_words():
    check(section in section_scores, f"heading type {section} has no section score in semantic_retrieval_config_v4.json")
for family in cfg["query_families"]:
    routed = core.atom_quota_group([family]) != "general" or any(core.label_in_track([family], t) for t in ["rq1", "rq2", "rq3"]) or core.gate_label_roles([family])
    check(bool(routed), f"semantic family {family} is not routed by label_routing")

# 5) matching rule and behaviour examples --------------------------------------------------------
check(core.term_present("we collected logs", "collect*"), "stem: collect* must match collected")
check(not core.term_present("resource exploitation", "exploit"), "whole word: exploit must not match exploitation")
check(core.term_present("mapped to MITRE ATT&CK", "att&ck"), "symbol term att&ck must match")
check(not core.term_present("usage statistics", "sage"), "whole word: sage must not match usage")
check(core.term_present("Data  set\nof reports", "data set*"), "phrase with whitespace normalisation")
check(rq1._is_explicit_definition("Cyber threat intelligence (CTI) is defined as evidence-based knowledge about threats."), "RQ1: expanded definition must be explicit")
check(rq1._is_explicit_definition("Threat intelligence is evidence-based knowledge about threats."), "RQ1: copula + genus must be explicit")
check(not rq1._is_explicit_definition("Cyber intelligence is evidence-based knowledge."), "RQ1: subject list must not include cyber intelligence")

import phase1_screen_tka_v5_8 as p1  # noqa: E402

rec_bare = {"title": "CTI-based learning in nursing", "abstract": "Computer-based training interventions (CTI).", "keywords": []}
rec_cyber = {"title": "IoC extraction from malware reports", "abstract": "We extract IoCs and TTPs. CTI analysts benefit.", "keywords": []}
check(not p1._has_cti_meaning_gate(rec_bare), "Phase 1: bare CTI without cyber context must not mean CTI")
check(p1._has_cti_meaning_gate(rec_cyber), "Phase 1: IoC/TTP in a cyber record must mean CTI (aligned with Phase-2 grounding)")
check(p1._ex1_allowed_by_gate(rec_bare), "Phase 1: non-cyber bare-CTI record must allow EX1")
rec_food = {"title": "Threat intelligence for food supply chain resilience", "abstract": "Threats from contamination and fraud.", "keywords": ["food security"]}
check(not p1._has_strict_cyber_domain_anchor(rec_food), "Phase 1: 'food security' must not supply 'security' to a cyber combo")
check(p1._ex1_allowed_by_gate(rec_food), "Phase 1: threat intelligence in a non-cyber domain must allow EX1")
rec_sec = {"title": "Threat intelligence and security analytics", "abstract": "", "keywords": []}
check(p1._has_strict_cyber_domain_anchor(rec_sec), "Phase 1: threat intelligence + security stays a cyber combo")

# "FIRST" the organization, not the word "first" in a title
first_look = core.classify_phase1_source_type({"title": "A first look at phishing kits", "entry_type": "misc", "venue": "", "publisher": "", "doi": ""})
check(first_look["source_authority_class"] != "primary_authoritative_grey_candidate", "source type: the word 'first' must not mark authoritative grey")
cvss = core.classify_phase1_source_type({"title": "CVSS v3.1 Specification Document", "entry_type": "techreport", "venue": "", "publisher": "FIRST.Org, Inc.", "doi": ""})
check(cvss["evidence_tier"] == "tier3_authoritative_grey", "source type: FIRST.Org publications are authoritative grey")

hyp = core.classify_phase1_source_type({"title": "Testing the hypothesis of attacker reuse", "entry_type": "article", "venue": "Computers & Security", "publisher": "", "doi": "10.1/x"})
check(hyp["publication_type"] == "journal_article", "source type: 'hypothesis' in a title must not make a thesis")
diss = core.classify_phase1_source_type({"title": "CTI sharing in practice", "entry_type": "phdthesis", "venue": "", "publisher": "", "doi": ""})
check(diss["publication_type"] == "thesis", "source type: phdthesis entries are theses")
chap = core.classify_phase1_source_type({"title": "Chapter 3: CTI", "entry_type": "book", "venue": "Springer", "publisher": "", "doi": "10.1/y"})
check(chap["publication_type"] != "edited_volume", "source type: a book record naming a chapter is not a container")
check([name for name, _ in core.process_model_types()] == ["intelligence_cycle", "pipeline"], "RQ2 process_model_types order")
import phase3_extract_rq2_process_instances as rq2  # noqa: E402
summary = rq2.postprocess({"record_id": "R", "paper_level_process_summary": {"models_referenced": ["the intelligence cycle", "STIX"]}, "process_instances": []}, {})["paper_level_process_summary"]
check(summary["process_model_type"] == "intelligence_cycle", f"RQ2 process_model_type from the shared list: {summary['process_model_type']}")
check(p1._cti_expanded_as_cyber_threat_intelligence("cyber-threat intelligence (cti) is"), "Phase 1: expansion patterns come from cti_full_names x cti_acronyms")

prov = core.term_lists_provenance()
check(len(prov["term_lists_sha256"]) == 64, "provenance hash missing")

if FAILURES:
    print("TERM LISTS SELFTEST: FAIL")
    for f in FAILURES:
        print(" -", f)
    raise SystemExit(1)
print(json.dumps({
    "status": "PASS",
    "term_lists_version": prov["term_lists_version"],
    "lists": len(lists),
    "combo_lists": len(raw.get("combos") or {}),
    "cue_buckets": len(buckets),
    "vocabulary_terms_guarded": len(vocab),
}, indent=2))
