#!/usr/bin/env python3
from __future__ import annotations

import argparse, json, math, re
from pathlib import Path
from typing import Any, Iterable, Literal
from pydantic import BaseModel, ConfigDict, ValidationError, model_validator

from slr_models import (
    Confidence, ExcludeCode, Phase2Response, RQ1GateLevel, RQ1Substance,
    RQ2Element, RQ2GateLevel, RQ2Substance, RQ3CTIFieldLink,
    RQ3FieldDimension, RQ3GateLevel, RQ3RelevanceType, WorkstreamBReason,
    validation_errors_as_strings,
)
from pipeline_contracts import HARD_EXCLUDES, derive_phase2_decision, validate_phase2_contract
from slr_core import (
    ATOM_LINE_FORMAT, PHASE2_ENUMS, RESEARCH_QUESTIONS, build_batch_jsonl, build_pipeline_meta, build_openai_responses_request,
    call_openai, compute_phase2_routing, ensure_dir, extract_text_from_openai_response, format_atom_line,
    gate_label_roles, guess_pdf_matches, join_examples, load_api_key, iter_jsonl, load_jsonl, parse_model_json_file,
    prompt_examples, save_json, save_jsonl, sleep_between_requests, validate_enums, write_filtered_jsonl,
    write_link_report, write_xlsx,
)

# v9: one system prompt with the research questions, the input, the judgment rules and
# the evidence rule; the user message holds only the record metadata and the atoms.
# Removed from the input: year, DOI, PDF file matching and the Phase-1 hints (the gate
# judges the full text on its own). Atom lines no longer show retrieval labels.
# v10: A1 rule and the gate levels of A1, A2 and B follow Codebook v3.1 section E
# (routing) with the v4 definition gate (M3): a definition the paper states, adopts or
# cites passes the gate; secondary studies need their own definition (protocol S4).
# v11: for RQ3 the model gives only rq3_field_dimensions_detected and rq3_cti_field_link;
# rq3_gate_level, rq3_relevance_type and workstream_b_reason are derived by Codebook E3
# (pipeline_contracts.derive_rq3_fields).
# v12 (Codebook v4.0-rc3, L7 pilot): S4 includes systematization-of-knowledge papers; a
# secondary study's cited or adopted definitions do not open A1; a level typology alone is
# not definition substance.
# v13 (Codebook v4.0-rc4, pilot-24 review): group headings are hints, an atom may be cited in
# every list its text supports (Phase 3 reads the cited atoms of its track); rq1_atom_ids must
# hold the definitional statement itself (00030: typology and intelligence cycle opened A1);
# S4 also covers comparative evaluations of existing taxonomies, standards, ontologies,
# formats or platforms without new primary data (01786); rq2_feedback_signal needs a stated
# return flow, not the name of a phase or platform function (00820).
# v4.1 D43 (19.11.2026): EX2/EX3 told apart by whether threat intelligence appears at all; inclusion (I1) unchanged
PROMPT_VERSION = "phase2_v14_v4_1_ex2_ex3"
SCHEMA_NAME = "phase2_fulltext_judgment_v11"
PROMPT_CACHE_KEY = "cti_slr_phase2_v14_judgment"
HARD_PHASE2_EXCLUDES = {"EX1", "EX2", "EX3", "EX4", "EX5", "EX6", "EX7", "EX9"}
RQ2_SIGNAL_KEYS = ["rq2_creation_signal", "rq2_sharing_signal", "rq2_usage_signal", "rq2_feedback_signal"]

# Packet groups: heading (the evidence lists its atoms may be cited in), atom roles, quota.
PACKET_GROUPS = [
    ("s0_atom_ids, exclusion_atom_ids", {"s0", "exclusion"}, "max_s0_atoms"),
    ("rq1_atom_ids", {"rq1_definition"}, "max_rq1_atoms"),
    ("rq2_creation_atom_ids", {"rq2_creation"}, "max_rq2_creation_atoms"),
    ("rq2_sharing_atom_ids", {"rq2_sharing"}, "max_rq2_sharing_atoms"),
    ("rq2_usage_atom_ids", {"rq2_usage"}, "max_rq2_usage_atoms"),
    ("rq2_feedback_atom_ids", {"rq2_feedback"}, "max_rq2_feedback_atoms"),
    ("rq3_atom_ids", {"rq3_field"}, "max_rq3_atoms"),
    ("context", {"general"}, "max_general_atoms"),
]

SYSTEM_PROMPT = f"""You check the full text of one paper for a systematic literature review on Cyber Threat Intelligence (CTI): does it meet the inclusion criteria, and for which research questions does it hold enough substance? The routes A1 (RQ1), A2 (RQ2) and B (RQ3) are computed from your judgments; a paper can take several routes.

RQ1: {RESEARCH_QUESTIONS["rq1"]}
RQ2: {RESEARCH_QUESTIONS["rq2"]}
RQ3: {RESEARCH_QUESTIONS["rq3"]}

Input: record_id, title, venue, publication_type and source_authority_class from the bibliographic metadata, then evidence atoms, one per line as "{ATOM_LINE_FORMAT}". The atoms are passages selected from the full text, not the whole paper: a missing topic is no proof that the paper lacks it. Each group heading names the evidence lists the retrieval expected its atoms in; this is a hint, not a limit. [context] atoms are background. An atom's text appears once, in the first group that holds it; a later group that also holds it lists its ID after "also:". Use only this input, no outside knowledge.

Inclusion: S0 holds when I0, I1 and I2 are all true; an exclusion code EX1-EX4 means the criterion named with it is false.
- I0_cyber_context: an explicit cyber or information-security context, e.g. {join_examples(prompt_examples("cyber_anchors"))}.
- I1_cti_centrality: CTI is the main object or an essential part of the solution. False when threat intelligence is only a buzzword or background, or when a CTI feed, dataset or IoC list is only a replaceable input of another system. The acronyms CTI, TIP, IOC and TTP count only when the text expands them or grounds them in cyber threat intelligence.
- I2_scholarliness: scholarly work (journal, conference, workshop, thesis) or authoritative grey literature (e.g. NIST, MITRE, OASIS, ENISA, CISA, FIRST, major APT reports); not marketing, news or blogs without evidence.
- exclude_code: EX1 non-cyber domain (I0 false); EX2 threat intelligence is present but not central: only a buzzword or background, or a CTI feed, dataset or IoC list used as a replaceable input of another system (I1 false); EX3 security technology or study without any threat-intelligence reference (I1 false); EX4 no scholarly contribution (I2 false); EX8 S0 holds but there is too little extractable substance for deep RQ1/RQ2 coding (route B stays possible); null when none applies.
- S1_superseded: the text shows that a later extended version replaces this one. S2_hidden_cti: CTI work such as sharing of IoCs or TTPs although the title does not name threat intelligence. S3_standards_formats: a CTI standard or format such as {join_examples(prompt_examples("cti_standards"))} is a topic. S4_secondary_study: survey, review, mapping study or systematization of knowledge (SoK), including a paper whose main contribution is a comparative evaluation of existing taxonomies, standards, ontologies, formats or platforms without new primary data. A questionnaire, interview or measurement study is primary evidence, not S4.

RQ1. A1 needs rq1_definition_substance=eligible, rq1_gate_level deep_A1 or strong_A1, and rq1_atom_ids.
- rq1_atom_ids hold the definitional statement itself. A level typology, a description of the intelligence cycle, of platform functions or of CTI use is no rq1 evidence.
- rq1_definition_substance: eligible when at least one statement passes the RQ1 definition gate: an explicit definition of CTI (CTI as grammatical subject with a definitional verb such as "is defined as", "refers to" or "means", or with "is" and a genus such as knowledge, information or process) or a strong implicit conceptualization (CTI as object plus its form, purpose, process link, boundary or a necessary condition). A definition the paper states, adopts or cites counts; a mere mention of CTI or a generic cyber-security scope does not. A typology of CTI levels or types (strategic, operational, tactical, technical) on its own is not a definition. A survey, review, mapping study or SoK is eligible only with its own new definition; definitions it cites or adopts do not count.
- rq1_gate_level: not_eligible = no definitional material; weak = definitional material, but no statement passes the gate; deep_A1 = at least one statement passes the gate; strong_A1 = the paper states its own definition, builds on one definition as its working definition, or gives an implicit or cited definition with at least three of object, form, purpose and scope.

RQ2. A2 needs rq2_process_substance=eligible, an A2 level, rq2_structural_elements_detected and atoms in the rq2 lists.
- rq2_process_substance: eligible for substantive evidence on how CTI is created, shared, used or fed back. A CTI feed, dataset or IoC list used as a replaceable input is not enough.
- rq2_creation_signal, rq2_sharing_signal, rq2_usage_signal, rq2_feedback_signal and rq2_structural_elements_detected: only what the text states; do not infer missing phases. rq2_feedback_signal needs a stated return flow: outcomes, evaluations, false positives, consumer needs or incident results go back and change CTI creation, sharing, quality control, governance or use. The name of a phase or platform function ("Evaluation & Feedback") or a model evaluation is not enough.
- rq2_gate_level: not_eligible; weak = one process domain with one structural element; deep_A2 = at least two process domains, one domain with at least three structural elements, or an explicit process model, workflow, pipeline, standard-mediated exchange, platform workflow or empirical practice account; integrated_A2 = creation, sharing and usage are explicitly coupled; learning_loop_A2 = creation, sharing, usage and feedback are explicit, or outcomes, validation, false positives, consumer requirements or incident results explicitly flow back into CTI creation, sharing, quality control, governance or use (needs rq2_feedback_signal and rq2_feedback_atom_ids).

RQ3. B is computed by the codebook rule from your RQ3 judgments: at least two of the dimensions below, bound to CTI, with rq3_atom_ids; one dimension keeps the paper as CTI field context.
- rq3_cti_field_link: how the paper's RQ3 relevance is bound to CTI: field evolution, method shift, AI/ML/LLM shift, standard or practice shift, or a relation to CTI definitions or processes. generic_cyber_only for generic cyber-security or ML trends without CTI; none without RQ3 relevance.
- rq3_field_dimensions_detected: the RQ3 dimensions the text makes explicit for CTI: temporal_evolution (trends, historical shift, research agenda, maturation), methodological_contribution (survey, review, SoK, mapping, bibliometric or measurement study, dataset, method comparison), thematic_field_contribution (taxonomy, ontology, framework, platform class, quality or governance model), technology_shift (AI, ML, NLP, LLM, knowledge graphs, automation of CTI work), community_practice_shift (ISACs, CERTs, SOC practice, practitioner surveys, adoption, trust), relation_to_rq1_rq2 (developments that change what CTI is or how it is created, shared or used). standards_platform_shift counts with the thematic, evaluation_benchmark_shift with the methodological dimension.

Evidence
- evidence_support: per list, the atom IDs whose text supports the judgment; s0_atom_ids for I0, I1 and I2, exclusion_atom_ids for an exclusion code. Cite an atom in every list whose judgment its text supports, also outside the lists its group heading names; [] when nothing does.
- confidence: confidence in these judgments. notes: one short sentence on a borderline judgment, else null.
- record_id: copy it unchanged."""

# rc6 Phase-2 loop (author decision 31.10.2026): round 1 judges on the evidence sample; a
# record that stays (S0 holds, no exclusion other than EX8) gets the atoms round 1 did not
# show in round 2, together with its round-1 assessment, and the model returns the complete
# assessment again. A record a reviewer sends back at the Phase-2 review (REEXTRACT) gets a
# full recheck with all atoms and without the earlier assessment.
PROMPT_VERSION_ROUND2 = PROMPT_VERSION + "_round2_supplement"
ROUND2_ADDENDUM = """

Round 2 (supplement). You assessed this paper before on a sample of its evidence atoms; that assessment is given below the metadata. Now you receive the atoms that were not shown then. Return the complete assessment of the paper in the same schema: keep every judgment the additional atoms do not change, and add routes, signals and atom IDs that the additional atoms support. Atom IDs cited in the earlier assessment stay valid and may be cited again; do not drop a judgment only because its atoms are not repeated here. Change a judgment to the paper's disadvantage (an exclusion code, S0 false, a lower gate level) only when an additional atom shows it; say so in notes."""

USER_TEMPLATE = """record_id: {record_id}
title: {title}
venue: {venue}
publication_type: {publication_type}
source_authority_class: {source_authority_class}

{evidence_packet}"""


def nested_get(obj: dict[str, Any], path: str, default: Any = None) -> Any:
    cur: Any = obj
    for part in path.split('.'):
        if not isinstance(cur, dict):
            return default
        cur = cur.get(part)
        if cur is None:
            return default
    return cur


def approx_tokens(text: str | None) -> int:
    return int(math.ceil(len(text or "") / 4.0))


def normalize_text(text: str | None) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def load_atoms_jsonl(path: str | Path | None) -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = {}
    if not path:
        return out
    with Path(path).open('r', encoding='utf-8-sig') as f:
        for line_no, line in enumerate(f, start=1):
            raw=line.strip()
            if not raw: continue
            obj=json.loads(raw)
            rid=obj.get('record_id')
            if not rid: raise ValueError(f'Missing record_id in evidence atoms JSONL line {line_no}: {path}')
            atoms=obj.get('atoms') or []
            if not isinstance(atoms, list): raise ValueError(f'atoms must be a list in line {line_no}: {path}')
            out.setdefault(rid, []).extend(atoms)
    return out


def build_user_prompt(record: dict[str, Any], evidence_packet: str) -> str:
    source_type = record.get('source_type') if isinstance(record.get('source_type'), dict) else {}
    return USER_TEMPLATE.format(
        record_id=record.get('record_id'), title=normalize_text(record.get('title')),
        venue=normalize_text(record.get('venue')),
        publication_type=source_type.get('publication_type') or 'unknown',
        source_authority_class=source_type.get('source_authority_class') or 'unknown',
        evidence_packet=evidence_packet,
    )


def atom_roles(atom: dict[str, Any]) -> set[str]:
    """Packet roles: keyword roles of the atom plus roles implied by its labels (term_lists.json)."""
    roles = set(str(x) for x in (atom.get('support_roles') or atom.get('atom_groups') or []))
    labels = [str(atom.get('rq_hint') or ''), *[str(x) for x in (atom.get('semantic_query_types') or [])]]
    roles |= gate_label_roles(labels)
    if not roles: roles.add('general')
    return roles


def atom_id_for(atom: dict[str, Any], idx: int) -> str:
    raw = str(atom.get('atom_id') or atom.get('id') or '').strip()
    return re.sub(r'[^A-Za-z0-9_\-]', '', raw)[:40] if raw else f'A{idx:04d}'


def atom_relevance(atom: dict[str, Any]) -> float:
    """Selection score of an atom: atom_score from the atomizer (rc4), else its best semantic
    score; atoms without scores rank last (document order decides among them)."""
    try:
        if atom.get('atom_score') is not None:
            return float(atom['atom_score'])
        scores = [float(x) for x in atom.get('semantic_scores') or []]
        return 100.0 * max(scores) if scores else 0.0
    except Exception:
        return 0.0


def select_group_members(atoms: list[dict[str, Any]], candidates: list[int], quota: int) -> list[int]:
    """rc4 (pilot 24, F11): choose a group's atoms by relevance, spread over the document,
    then present them in document order. Before, a group took its first atoms in document
    order (2,390 atoms -> 1,170 in the packets; 00964 lost A0058/A0059, 02092 and 02887 kept
    only pages 1-5). Pass 1 takes the best atoms with at most max(2, quota // 4) per page;
    pass 2 fills the quota by relevance."""
    if not candidates:
        return []
    # rc6: atoms of reviewer-added or repair-protected chunks are always in their groups and do
    # not use the quota (pilot 24, audit 05: 21 repaired passages and 80 of 86 reviewer additions
    # of 02092 never reached the prompt).
    chosen: list[int] = [i for i in candidates if atoms[i].get('protected')]
    if quota <= 0:
        return sorted(chosen)
    quota = quota + len(chosen)
    ranked = sorted(candidates, key=lambda i: (-atom_relevance(atoms[i]), i))
    per_page_cap = max(2, quota // 4)
    per_page: dict[Any, int] = {}
    for i in chosen:
        per_page[atoms[i].get('page')] = per_page.get(atoms[i].get('page'), 0) + 1
    for i in ranked:
        if len(chosen) >= quota:
            break
        page = atoms[i].get('page')
        if i in chosen or per_page.get(page, 0) >= per_page_cap:
            continue
        chosen.append(i); per_page[page] = per_page.get(page, 0) + 1
    for i in ranked:
        if len(chosen) >= quota:
            break
        if i not in chosen:
            chosen.append(i)
    return sorted(chosen)


GROUP_ROLES = set().union(*[roles for _, roles, _ in PACKET_GROUPS])


def _packet_roles(atom: dict[str, Any]) -> set[str]:
    """rc6: an atom whose roles match no packet group (e.g. only 'audit' or 'support') goes to
    [context]; before, it could never reach the packet."""
    roles = atom_roles(atom)
    return roles if roles & GROUP_ROLES else {'general'}


def _render_packet(atoms: list[dict[str, Any]], members_by_group: list[tuple[str, list[int]]], ids_by_position: list[str],
                   max_atom_chars: int) -> tuple[str, dict[str, dict[str, Any]], list[str]]:
    shown: set[str] = set(); sections = []; all_ids = []; atom_map: dict[str, dict[str, Any]] = {}
    for title, members in members_by_group:
        also: list[str] = []; lines: list[str] = []
        for i in members:
            aid = ids_by_position[i]
            all_ids.append(aid)
            if aid in shown:
                if aid not in also:
                    also.append(aid)
                continue
            text = normalize_text(atoms[i].get('text'))
            if len(text) > max_atom_chars:
                text = text[:max_atom_chars].rstrip() + ' [ATOM_TRUNCATED]'
            lines.append(format_atom_line(aid, atoms[i], text))
            atom_map[aid] = {**atoms[i], 'atom_id': aid, 'text': text, 'packet_groups': []}
            shown.add(aid)
        if title != 'context':
            for i in members:
                entry = atom_map.get(ids_by_position[i])
                if entry is not None:
                    entry['packet_groups'] = list(dict.fromkeys(entry['packet_groups'] + [x.strip() for x in title.split(',')]))
        if title == 'context':
            also = []  # context atoms are not cited; an atom shown earlier keeps its own lists
        if not lines and not also:
            continue
        head = [f'[{title}]'] + ([f'also: {", ".join(also)}'] if also else [])
        sections.append('\n'.join(head + lines))
    return '\n\n'.join(sections), atom_map, all_ids


def build_evidence_packet(record: dict[str, Any], atoms: list[dict[str, Any]], args: argparse.Namespace,
                          *, take_all: bool = False, max_chars: int | None = None, allow_drop: bool = True) -> tuple[str, dict[str, Any]]:
    """Grouped atom packet. Each group heading names the evidence lists its atoms are
    expected in; each group takes up to its quota of atoms, chosen by relevance and spread
    over the document (select_group_members), shown in document order. An atom's text is
    shown once, in the first group that holds it; later groups list its ID after "also:".

    rc6: protected atoms (reviewer additions, repair targets) are always in the packet. The
    character budget is applied to whole atoms: the least relevant unprotected atoms leave
    until the packet fits; text is never cut (before: [PACKET_TRUNCATED] after the atom map
    was built, so the reported atoms did not match the text sent). take_all = every atom
    (round 2 and full rechecks). allow_drop=False (rc8, audit 10.11.2026): no atom ever leaves; a packet above
    the limit is reported as packet_over_budget and the caller stops before the API. The record is not used:
    its metadata goes into the user message."""
    del record
    limit = int(max_chars if max_chars is not None else args.max_packet_chars)
    ids_by_position = [atom_id_for(atom, i) for i, atom in enumerate(atoms, start=1)]
    group_available: dict[str, int] = {}
    members_by_group: list[tuple[str, list[int]]] = []
    for title, roles, quota_key in PACKET_GROUPS:
        candidates = [i for i, atom in enumerate(atoms) if _packet_roles(atom) & roles]
        quota = 10**6 if take_all else int(getattr(args, quota_key))
        members = select_group_members(atoms, candidates, quota)
        group_available[title] = len(candidates)
        members_by_group.append((title, members))
    packet, atom_map, all_ids = _render_packet(atoms, members_by_group, ids_by_position, args.max_atom_chars)
    dropped: list[str] = []
    if allow_drop and len(packet) > limit:
        # whole-atom budget: drop the least relevant unprotected atoms, never cut text
        selected = sorted({i for _, m in members_by_group for i in m}, key=lambda i: (atom_relevance(atoms[i]), -i))
        removable = [i for i in selected if not atoms[i].get('protected')]
        removed: set[int] = set()
        while len(packet) > limit and removable:
            step = max(1, len(removable) // 20)
            for i in removable[:step]:
                removed.add(i); dropped.append(ids_by_position[i])
            removable = removable[step:]
            members_by_group = [(t, [i for i in m if i not in removed]) for t, m in members_by_group]
            packet, atom_map, all_ids = _render_packet(atoms, members_by_group, ids_by_position, args.max_atom_chars)
    group_in_packet = {t: len(m) for t, m in members_by_group}
    in_packet = set(atom_map)
    protected_ids = {ids_by_position[i] for i, a in enumerate(atoms) if a.get('protected')}
    stats={
        'packet_chars': len(packet), 'packet_est_tokens': approx_tokens(packet), 'evidence_atoms': len(atoms),
        # rc4 (F12): available vs. transmitted, per group
        'atoms_available': len(atoms), 'atoms_in_packet': len(in_packet),
        'atoms_not_in_packet': len(atoms) - len(in_packet),
        'pages_in_packet': len({a.get('page') for a in atom_map.values()}),
        'pages_with_atoms': len({a.get('page') for a in atoms}),
        'group_atoms_available': group_available, 'group_atoms_in_packet': group_in_packet,
        'packet_selection': 'relevance_spread_protected_v2_rc6' + ('_all' if take_all else ''),
        'numbered_atom_ids': all_ids, 'evidence_atoms_by_id': atom_map,
        # rc6: never cut; over budget only when protected atoms alone exceed it: they are sent in full
        # (the budget limits the sample of unprotected atoms, not what a review released)
        'packet_truncated_to_max_chars': False,
        'atoms_dropped_for_budget': len(dropped),
        'atoms_protected': len(protected_ids), 'protected_in_packet': len(protected_ids & in_packet),
        'packet_over_budget': len(packet) > limit,
    }
    return packet, stats


def prepare_records(records: list[dict[str, Any]], output_dir: Path, args: argparse.Namespace) -> list[dict[str, Any]]:
    prepared=[]; report=[]
    for rec in records:
        rid=rec['record_id']; atoms=(args.external_evidence_atoms or {}).get(rid, [])
        if not atoms:
            # rc6 (audit 05, P1): a deliberate earlier exclusion is told apart from an unexpected gap
            why = (getattr(args, 'stage_exclusions', None) or {}).get(rid)
            report.append({**rec, 'phase2_packet_status': ('excluded_earlier' if why else 'missing_atoms_unexpected'),
                           'missing_reason': why or 'no evidence atoms and no recorded exclusion', 'evidence_atoms': 0})
            continue
        # rc8 (F06, decision 09.11.2026): with --round1-all-atoms round 1 judges on every released atom (up to the
        # round-2 ceiling, never cut silently), so a full-text exclusion never rests on a sample; round 2 then only
        # runs for full rechecks requested in the review.
        if getattr(args, 'round1_all_atoms', False):
            # audit 10.11.2026: every atom, never dropped; an over-long packet stops the export below
            packet, stats = build_evidence_packet(rec, atoms, args, take_all=True, allow_drop=False,
                                                  max_chars=int(getattr(args, 'round2_max_packet_chars', 0) or 300000))
        else:
            packet, stats = build_evidence_packet(rec, atoms, args)
        # re-audit 10.11.2026: the all-atom invariant is on atom IDs; an atom text longer than --max-atom-chars is
        # shortened in the packet ([ATOM_TRUNCATED]). Counted per record, so "every atom" never hides a cut text.
        stats['atoms_text_truncated'] = packet.count('[ATOM_TRUNCATED]')
        row={**rec, 'phase2_packet': {'evidence_packet': packet, 'status': 'prepared_grouped_atoms', **stats}}
        prepared.append(row)
        report.append({**rec, 'phase2_packet_status': 'prepared_grouped_atoms', **stats})
    save_jsonl(output_dir/'phase2_prepared_records.jsonl', prepared)
    write_xlsx(report, output_dir/'phase2_packet_report.xlsx', [
        ('record_id','record_id'),('title','title'),('pdf_path','pdf_path'),('phase2_packet_status','phase2_packet_status'),
        ('packet_chars','packet_chars'),('packet_est_tokens','packet_est_tokens'),('atoms_available','atoms_available'),('atoms_in_packet','atoms_in_packet'),
        ('atoms_not_in_packet','atoms_not_in_packet'),('pages_with_atoms','pages_with_atoms'),('pages_in_packet','pages_in_packet'),
        ('group_atoms_available','group_atoms_available'),('group_atoms_in_packet','group_atoms_in_packet'),
        ('atoms_protected','atoms_protected'),('protected_in_packet','protected_in_packet'),('atoms_dropped_for_budget','atoms_dropped_for_budget'),
        ('packet_over_budget','packet_over_budget'),('atoms_text_truncated','atoms_text_truncated'),('missing_reason','missing_reason')
    ], sheet_name='phase2_packets')
    if getattr(args, 'round1_all_atoms', False):
        # rc8 invariant (F06, audit 10.11.2026): round 1 holds every released atom of every record, or nothing is sent
        ceiling = int(getattr(args, 'round2_max_packet_chars', 0) or 300000)
        broken = [r['record_id'] for r in prepared if r.get('phase2_packet', {}).get('status') == 'prepared_grouped_atoms'
                  and (r['phase2_packet']['atoms_in_packet'] != r['phase2_packet']['atoms_available'] or r['phase2_packet']['atoms_dropped_for_budget'])]
        if broken:
            raise SystemExit(f"rc8 F06: round-1 packets miss atoms for {broken[:10]} (program error); nothing was sent")
        too_long = [(r['record_id'], r['phase2_packet']['packet_chars']) for r in prepared if (r.get('phase2_packet') or {}).get('packet_over_budget')]
        if too_long:
            raise SystemExit(
                f"rc8 F06: every atom of {len(too_long)} record(s) does not fit the ceiling of {ceiling:,} characters: "
                + ", ".join(f"{rid[:5]} ({n:,})" for rid, n in too_long[:10])
                + ". Nothing was cut and nothing was sent. Raise the ceiling: in START_S500_RUN.ps1 set $PHASE2_MAX_PACKET_CHARS "
                f"(e.g. \"{max(n for _, n in too_long) // 50000 * 50000 + 50000}\") or the variable CTIPEDIA_PHASE2_MAX_PACKET_CHARS, then start again.")
        cut = [(r['record_id'], r['phase2_packet'].get('atoms_text_truncated', 0)) for r in prepared if (r.get('phase2_packet') or {}).get('atoms_text_truncated')]
        if cut:
            print(f"NOTE rc8 F06: {sum(n for _, n in cut)} atom text(s) longer than --max-atom-chars were shortened in {len(cut)} packet(s) "
                  f"(marked [ATOM_TRUNCATED]; column atoms_text_truncated): " + ", ".join(f"{rid[:5]} ({n})" for rid, n in cut[:10]))
        return prepared
    # rc6 (pilot 24, 02.11.): a full atom rework protects every atom of a record (02092: 189,844 characters).
    # Those atoms go to the API in full; only the unprotected sample is limited by --max-packet-chars.
    # Hard ceiling = the round-2 limit: above it the export stops with the record named (nothing is cut).
    over = [(r['record_id'], r['phase2_packet']['packet_chars']) for r in prepared if (r.get('phase2_packet') or {}).get('packet_over_budget')]
    if over:
        print(f"rc6: {len(over)} record(s) above --max-packet-chars {args.max_packet_chars} only because of protected atoms; "
              f"sent in full (packet_over_budget in phase2_packet_report.xlsx): " + ", ".join(f"{rid[:5]} ({n:,})" for rid, n in over))
    ceiling = int(getattr(args, 'round2_max_packet_chars', 0) or 0)
    too_big = [rid for rid, n in over if ceiling and n > ceiling]
    if too_big:
        raise SystemExit(f"rc6: protected atoms exceed --round2-max-packet-chars {ceiling} for {too_big[:10]}; raise it (nothing is cut silently)")
    return prepared


def load_stage_exclusions(paths: list[str] | None) -> dict[str, str]:
    """record_id -> 'step ACTION (category): reason' for records an earlier review stopped."""
    out: dict[str, str] = {}
    for path in paths or []:
        if not path or not Path(path).exists():
            continue
        for row in iter_jsonl(path):  # 28.11.2026: one row at a time; the semantic REVIEWED file is ~3 GB in the full run
            cur = row.get('review_current') or {}
            if row.get('pipeline_continue') is False or str(cur.get('action') or '').upper() in {'EXCLUDE', 'REEXTRACT'}:
                cat = cur.get('exclusion_category') or ('NUR_TESTLAUF' if 'test' in str(cur.get('reason') or '').lower() else 'WISSENSCHAFTLICH')
                out[str(row.get('record_id'))] = f"{cur.get('step_id') or Path(path).stem}: {cur.get('action')} ({cat}): {str(cur.get('reason') or '')[:200]}"
    return out


def _round1_view(row: dict[str, Any]) -> dict[str, Any]:
    gate = row.get('fulltext_gate') or {}
    return {'S0_pass': bool(gate.get('S0_pass')), 'exclude_code': gate.get('exclude_code') or None,
            'routes': list((row.get('routing') or {}).get('analytic_routes') or [])}


def round2_kept(row: dict[str, Any]) -> bool:
    """A record 'stays' after round 1: S0 holds and no exclusion other than EX8 (EX8 keeps route B
    open and is exactly where more evidence can change the decision)."""
    v = _round1_view(row)
    return v['S0_pass'] and v['exclude_code'] in (None, '', 'EX8')


def read_id_file(path: str | None) -> set[str]:
    if not path or not Path(path).exists():
        return set()
    return {x.strip() for x in Path(path).read_text(encoding='utf-8-sig').splitlines() if x.strip()}


def prepare_round2(round1_rows: list[dict[str, Any]], round1_prepared: Iterable[dict[str, Any]], args: argparse.Namespace) -> list[dict[str, Any]]:
    """Round-2 packets. Deterministic, so export and import build the same packets.

    28.11.2026 (full run): round1_prepared may be a stream. Of each round-1 packet only the shown atom IDs are kept,
    and its atom map only for a record that gets a supplement (kept after round 1, not forced, with atoms round 1 did
    not show); that is the only place the map is read. The full run's round-1 packets are ~1.1 GB (~2.8 GB as rows).
    """
    forced = read_id_file(getattr(args, 'force_round2_ids', None))
    supplement = {str(r['record_id']) for r in round1_rows if str(r['record_id']) not in forced and round2_kept(r)}
    ext = args.external_evidence_atoms or {}
    shown_by_rid: dict[str, set[str]] = {}
    map_by_rid: dict[str, dict[str, Any]] = {}
    for r in round1_prepared:
        rid = str(r['record_id'])
        amap = (r.get('phase2_packet') or {}).get('evidence_atoms_by_id') or {}
        shown_by_rid[rid] = shown = set(amap.keys())
        if rid in supplement and any(atom_id_for(a, i) not in shown for i, a in enumerate(ext.get(rid, []), start=1)):
            map_by_rid[rid] = amap
    prepared = []
    for row in round1_rows:
        rid = str(row['record_id'])
        atoms = (args.external_evidence_atoms or {}).get(rid, [])
        if not atoms:
            continue
        ids = [atom_id_for(a, i) for i, a in enumerate(atoms, start=1)]
        full = rid in forced
        if full:
            delta = atoms
        elif round2_kept(row):
            delta = [a for a, aid in zip(atoms, ids) if aid not in shown_by_rid.get(rid, set())]
        else:
            continue
        if not delta:
            continue
        # keep the record's own atom IDs (A0001...) for the delta atoms
        pos = {id(a): i for i, a in enumerate(atoms, start=1)}
        delta = [{**a, 'atom_id': atom_id_for(a, pos[id(a)])} for a in delta]
        # audit 10.11.2026: round 2 never drops an atom either; above the ceiling the existing stop below applies
        packet, stats = build_evidence_packet(row, delta, args, take_all=True, max_chars=args.round2_max_packet_chars, allow_drop=False)
        if stats['packet_over_budget']:
            raise SystemExit(f"rc6 round 2: {rid} needs {stats['packet_chars']} characters for {len(delta)} atoms, more than "
                             f"--round2-max-packet-chars {args.round2_max_packet_chars}; raise it (nothing is cut silently)")
        union = {} if full else dict(map_by_rid.get(rid, {}))
        union.update(stats['evidence_atoms_by_id'])
        stats['evidence_atoms_by_id'] = union
        mode = 'full_recheck' if full else 'supplement'
        prepared.append({**row, 'phase2_round1_model_output_raw': row.get('model_output_raw'),
                         'phase2_packet': {'evidence_packet': packet, 'status': f'round2_{mode}', **stats},
                         'phase2_round2_meta': {'mode': mode, 'atoms_added': len(delta), 'round1': _round1_view(row)}})
    return prepared


def round2_user_prompt(rec: dict[str, Any]) -> tuple[str, str]:
    meta = rec.get('phase2_round2_meta') or {}
    packet = (rec.get('phase2_packet') or {}).get('evidence_packet') or ''
    if meta.get('mode') == 'full_recheck':
        return SYSTEM_PROMPT, build_user_prompt(rec, packet)
    earlier = json.dumps(rec.get('model_output_raw') or {}, ensure_ascii=False, sort_keys=True)
    body = ("EARLIER ASSESSMENT (round 1, from the atoms shown then; its atom IDs stay valid):\n" + earlier
            + "\n\nADDITIONAL EVIDENCE ATOMS (not shown in round 1):\n" + packet)
    return SYSTEM_PROMPT + ROUND2_ADDENDUM, build_user_prompt(rec, body)


def export_round2(prepared: list[dict[str, Any]], output_dir: Path, model: str, service_tier: str, max_output_tokens: int) -> list[tuple[str, dict[str, Any]]]:
    prompts_dir=ensure_dir(output_dir/'prompts'); requests_dir=ensure_dir(output_dir/'api_requests')
    schema=phase2_schema(); entries=[]
    for rec in prepared:
        rid=rec['record_id']; system, user = round2_user_prompt(rec)
        body=build_openai_responses_request(system, user, SCHEMA_NAME, schema, model, max_output_tokens=max_output_tokens, service_tier=service_tier, prompt_cache_key=PROMPT_CACHE_KEY + '_r2')
        (prompts_dir/f'prompt_{rid}.txt').write_text(system+'\n\n'+user, encoding='utf-8')
        save_json(requests_dir/f'request_{rid}.json', body)
        entries.append((f'phase2:{rid}', body))
    return entries


def round2_report(prepared: list[dict[str, Any]], round1_rows: list[dict[str, Any]], output_dir: Path) -> None:
    rows = []
    sent = {r['record_id']: r for r in prepared}
    for row in round1_rows:
        rid = row['record_id']; r = sent.get(rid); st = (r or {}).get('phase2_packet') or {}
        rows.append({'record_id': rid, 'title': row.get('title'), 'round1': json.dumps(_round1_view(row), ensure_ascii=False),
                     'round2': (r or {}).get('phase2_round2_meta', {}).get('mode') or ('not_needed_all_atoms_shown' if round2_kept(row) else 'not_needed_excluded'),
                     'atoms_added': (r or {}).get('phase2_round2_meta', {}).get('atoms_added') or 0, 'packet_chars': st.get('packet_chars') or 0,
                     'packet_est_tokens': st.get('packet_est_tokens') or 0})
    write_xlsx(rows, output_dir/'phase2_round2_report.xlsx', [(k,k) for k in ['record_id','title','round1','round2','atoms_added','packet_chars','packet_est_tokens']], sheet_name='round2')
    save_jsonl(output_dir/'phase2_round2_prepared_records.jsonl', prepared)


def import_round2(round1_rows: list[dict[str, Any]], prepared: list[dict[str, Any]], responses: Path | None, model: str, service_tier: str) -> list[dict[str, Any]]:
    by_rid = {r['record_id']: r for r in prepared}
    updated: dict[str, dict[str, Any]] = {}
    if responses and responses.exists() and responses.stat().st_size > 0:
        for row in import_responses_jsonl(prepared, responses, model, service_tier):
            meta = by_rid[row['record_id']].get('phase2_round2_meta') or {}
            before, after = meta.get('round1') or {}, _round1_view(row)
            conflicts = []
            if before.get('S0_pass') and not after['S0_pass']:
                conflicts.append('S0 true -> false')
            if after['exclude_code'] and after['exclude_code'] != before.get('exclude_code'):
                conflicts.append(f"exclusion added: {after['exclude_code']}")
            lost = [x for x in before.get('routes') or [] if x not in after['routes']]
            if lost:
                conflicts.append('route(s) removed: ' + ', '.join(lost))
            row['phase2_round2'] = {**meta, 'prompt_version': PROMPT_VERSION_ROUND2 if meta.get('mode') == 'supplement' else PROMPT_VERSION,
                                    'routes_after': after['routes'], 'conflicts': conflicts}
            updated[row['record_id']] = row
    missing = sorted(set(by_rid) - set(updated))
    if responses and missing:
        raise ValueError(f'round 2: no response for {missing[:10]} ({len(missing)} records)')
    return [updated.get(r['record_id'], r) for r in round1_rows]


class Phase2LLMStrictModel(BaseModel):
    """Strict API-only model. No derived routing fields are requested from the LLM."""

    model_config = ConfigDict(extra="forbid")


class Phase2LLMEvidenceSupport(Phase2LLMStrictModel):
    s0_atom_ids: list[str]
    exclusion_atom_ids: list[str]
    rq1_atom_ids: list[str]
    rq2_creation_atom_ids: list[str]
    rq2_sharing_atom_ids: list[str]
    rq2_usage_atom_ids: list[str]
    rq2_feedback_atom_ids: list[str]
    rq3_atom_ids: list[str]

    @model_validator(mode="after")
    def validate_atom_ids(self) -> "Phase2LLMEvidenceSupport":
        for field_name, values in self.model_dump().items():
            seen: set[str] = set()
            for atom_id in values:
                if not isinstance(atom_id, str) or not atom_id.strip():
                    raise ValueError(f"{field_name} must contain non-empty atom IDs")
                if len(atom_id) > 40:
                    raise ValueError(f"{field_name} contains atom ID longer than 40 characters: {atom_id}")
                if atom_id in seen:
                    raise ValueError(f"{field_name} contains duplicate atom ID: {atom_id}")
                seen.add(atom_id)
        return self


class Phase2LLMFulltextJudgment(Phase2LLMStrictModel):
    # S0 input judgments; S0_pass itself is derived in Python.
    I0_cyber_context: bool
    I1_cti_centrality: bool
    I2_scholarliness: bool

    # Full-text flags judged from evidence.
    S1_superseded: bool
    S2_hidden_cti: bool
    S3_standards_formats: bool
    S4_secondary_study: bool

    # RQ1/RQ2 substance and RQ2 facets.
    rq1_definition_substance: RQ1Substance
    rq2_process_substance: RQ2Substance
    rq2_creation_signal: bool
    rq2_sharing_signal: bool
    rq2_usage_signal: bool
    rq2_feedback_signal: bool
    rq2_structural_elements_detected: list[RQ2Element]

    # Primary A1/A2 gate judgments and the RQ3 judgments. Routing booleans and the RQ3
    # gate level, relevance types and workstream-B reason are derived in Python.
    rq1_gate_level: RQ1GateLevel
    rq2_gate_level: RQ2GateLevel
    rq3_field_dimensions_detected: list[RQ3FieldDimension]
    rq3_cti_field_link: RQ3CTIFieldLink

    evidence_support: Phase2LLMEvidenceSupport
    exclude_code: ExcludeCode | None
    confidence: Confidence
    notes: str | None


class Phase2LLMImportJudgment(Phase2LLMFulltextJudgment):
    """What the import accepts: answers to older prompts may still carry the RQ3 fields
    that are now derived; they are kept in model_output_raw and replaced by the
    Codebook-E3 derivation."""
    workstream_b_reason: WorkstreamBReason | None = None
    rq3_relevance_type: list[RQ3RelevanceType] | None = None
    rq3_gate_level: RQ3GateLevel | None = None


class Phase2LLMResponse(Phase2LLMStrictModel):
    record_id: str
    fulltext_gate: Phase2LLMImportJudgment


# Exclusion codes the model can judge from the full text. Each of EX1-EX4 means one
# inclusion criterion is false (CODE_IMPLIES_FALSE); EX8 keeps S0. EX5 (duplicate),
# EX6 (formal: year gate, language check) and EX9 (not accessible) are decided before
# the gate. EX7 needs the later version linked, so the model only flags S1_superseded;
# the flag is shown in the Phase-2 review, where the reviewer excludes with reason EX7. The Phase2FulltextGate contract forbids S0_pass=true with
# any of EX1-EX7/EX9, so a paper meeting I0-I2 has no valid output with EX6 or EX7.
# Imports still accept every code.
Phase2ModelExcludeCode = Literal["EX1", "EX2", "EX3", "EX4", "EX8"]
CODE_IMPLIES_FALSE = {"EX1": "I0_cyber_context", "EX2": "I1_cti_centrality", "EX3": "I1_cti_centrality", "EX4": "I2_scholarliness"}


class Phase2LLMRequestJudgment(Phase2LLMFulltextJudgment):
    exclude_code: Phase2ModelExcludeCode | None


class Phase2LLMRequestResponse(Phase2LLMStrictModel):
    """The output schema sent to the model."""
    record_id: str
    fulltext_gate: Phase2LLMRequestJudgment


# Resolve postponed annotations explicitly so schema generation also works when
# this script is loaded through importlib-based preflight tools.
Phase2LLMResponse.model_rebuild(_types_namespace=globals())
Phase2LLMRequestJudgment.model_rebuild(_types_namespace=globals())
Phase2LLMRequestResponse.model_rebuild(_types_namespace=globals())


def _openai_strict_schema(node: Any) -> Any:
    """Normalize Pydantic JSON Schema to the OpenAI strict-output subset."""
    if isinstance(node, dict):
        node.pop("default", None)
        for value in node.values():
            _openai_strict_schema(value)
        properties = node.get("properties")
        if isinstance(properties, dict):
            node["additionalProperties"] = False
            node["required"] = list(properties.keys())
    elif isinstance(node, list):
        for value in node:
            _openai_strict_schema(value)
    return node


def _validate_openai_strict_schema(schema: dict[str, Any]) -> None:
    """Fail locally before export if the API schema is not strict-compatible."""
    errors: list[str] = []

    def walk(node: Any, path: str = "$") -> None:
        if isinstance(node, dict):
            properties = node.get("properties")
            if isinstance(properties, dict):
                property_keys = set(properties)
                required_keys = set(node.get("required") or [])
                missing = sorted(property_keys - required_keys)
                extra = sorted(required_keys - property_keys)
                if missing:
                    errors.append(f"{path}: required missing {missing}")
                if extra:
                    errors.append(f"{path}: required contains unknown keys {extra}")
                if node.get("additionalProperties") is not False:
                    errors.append(f"{path}: additionalProperties must be false")
            if "default" in node:
                errors.append(f"{path}: default is unsupported in strict API schema")
            for key, value in node.items():
                walk(value, f"{path}/{key}")
        elif isinstance(node, list):
            for index, value in enumerate(node):
                walk(value, f"{path}/{index}")

    walk(schema)
    if errors:
        raise ValueError("OpenAI strict schema preflight failed:\n- " + "\n- ".join(errors))


def phase2_schema() -> dict[str, Any]:
    """Return the reduced LLM judgment schema, not the final Phase-2 master schema."""
    schema = _openai_strict_schema(Phase2LLMRequestResponse.model_json_schema())
    _validate_openai_strict_schema(schema)
    return schema


def _default_gate_values(gate: dict[str, Any]) -> dict[str, Any]:
    gate.setdefault('rq1_gate_level', 'deep_A1' if gate.get('rq1_keep') else 'not_eligible')
    gate.setdefault('rq2_gate_level', 'deep_A2' if gate.get('rq2_keep') else 'not_eligible')
    gate.setdefault('rq3_field_dimensions_detected', [])
    gate.setdefault('rq3_cti_field_link', 'cti_field_evolution' if gate.get('rq3_keep') else 'none')
    gate.setdefault('evidence_support', {})
    gate.setdefault('evidence_quotes', [])
    return gate


def _normalize_s0_derived_field(gate: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """Normalize S0 as the deterministic conjunction of I0, I1 and I2.

    The model judges the three inclusion criteria. ``S0_pass`` is a derived
    convenience field and must not be treated as a fourth independent model
    decision. Normalizing it here preserves the substantive I0/I1/I2 judgments
    while preventing a redundant Boolean inconsistency from aborting the batch
    import. Any correction is retained in ``validation_warnings``.

    When the normalized S0 result is false and the model supplied no terminal
    exclusion code (or only EX8), assign the narrow protocol default implied by
    the first failed S0 criterion: EX1 for I0, EX2 for I1, EX4 for I2. Existing
    hard exclusion codes are preserved because they may encode a more specific
    full-text judgment such as EX3 or EX6.

    The reverse also holds (prompt and Phase2FulltextGate contract): EX1 means I0
    is false, EX2 and EX3 mean I1 is false, EX4 means I2 is false, and no hard
    code (EX1-EX7, EX9) goes with S0 met. When an answer has a hard code while all
    three criteria are true, it contradicts itself. Neither judgment is
    overwritten: the criteria stay as reported, the code is moved into
    judgment_conflict (the full answer stays in model_output_raw), and the record
    goes to manual review (MANUAL_PENDING) instead of being excluded, routed or
    aborting the batch import. The current model schema allows only EX1-EX4 and
    EX8; EX5-EX7 and EX9 can come from older or edited responses.
    """
    warnings: list[str] = []
    code = str(gate.get("exclude_code") or "")
    if code in HARD_EXCLUDES and all(bool(gate.get(k)) for k in ("I0_cyber_context", "I1_cti_centrality", "I2_scholarliness")):
        implied = CODE_IMPLIES_FALSE.get(code)
        gate["judgment_conflict"] = f"{code} sent with {implied}=true" if implied else f"{code} sent although I0-I2 are true"
        gate["exclude_code"] = None
        warnings.append(
            (f"{code} means {implied}=false, but the model reported {implied}=true." if implied
             else f"{code} cannot go with I0-I2 all true.")
            + " Both are kept (model_output_raw, judgment_conflict); the record goes to manual review instead of being excluded."
        )
    i0 = bool(gate.get("I0_cyber_context"))
    i1 = bool(gate.get("I1_cti_centrality"))
    i2 = bool(gate.get("I2_scholarliness"))
    expected_s0 = bool(i0 and i1 and i2)
    reported_s0 = gate.get("S0_pass")

    if reported_s0 is not expected_s0:
        gate["S0_pass"] = expected_s0
        warnings.append(
            "Normalized derived S0_pass "
            f"from {reported_s0!r} to {expected_s0} "
            f"because S0 = I0({i0}) AND I1({i1}) AND I2({i2})."
        )

    if not expected_s0 and gate.get("exclude_code") in {None, "EX8"}:
        if not i0:
            derived_code = "EX1"
        elif not i1:
            derived_code = "EX2"
        else:
            derived_code = "EX4"
        previous_code = gate.get("exclude_code")
        gate["exclude_code"] = derived_code
        warnings.append(
            f"Assigned {derived_code} because normalized S0_pass=false and "
            f"exclude_code was {previous_code!r}."
        )

    return gate, warnings


def _sync_support_and_routing(gate: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], list[str]]:
    """Normalize evidence support and derive one canonical disposition/routing state."""
    gate = _default_gate_values(dict(gate or {}))
    support = gate.get("evidence_support") or {}
    for key in [
        "s0_atom_ids", "exclusion_atom_ids", "rq1_atom_ids", "rq2_creation_atom_ids",
        "rq2_sharing_atom_ids", "rq2_usage_atom_ids", "rq2_feedback_atom_ids", "rq3_atom_ids",
    ]:
        support.setdefault(key, [])
    flat_ids: list[str] = []
    for values in support.values():
        if isinstance(values, list):
            for value in values:
                value = str(value)
                if value and value not in flat_ids:
                    flat_ids.append(value)
    gate["evidence_support"] = support
    gate["evidence_atom_ids"] = list(dict.fromkeys(flat_ids or gate.get("evidence_atom_ids") or []))
    normalized, routing, decision, log = derive_phase2_decision(gate)
    return normalized, routing, decision, log

def _atom_map_from_record(record_context: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    raw = ((record_context or {}).get('phase2_packet') or {}).get('evidence_atoms_by_id') or {}
    return {str(k): v for k,v in raw.items() if isinstance(v, dict)}


def _filter_atom_ids(ids: Any, atom_map: dict[str, dict[str, Any]]) -> list[str]:
    allowed=set(atom_map)
    out=[]
    if isinstance(ids, list):
        for x in ids:
            s=str(x or '').strip()
            if s and (not allowed or s in allowed) and s not in out: out.append(s)
    return out


def _materialize_quotes(ids: list[str], atom_map: dict[str, dict[str, Any]]) -> tuple[list[str], list[int], list[str]]:
    quotes=[]; pages=[]; wins=[]
    for aid in ids:
        a=atom_map.get(aid) or {}
        txt=normalize_text(a.get('text'))
        if txt and txt not in quotes: quotes.append(txt)
        try:
            p=int(a.get('page'))
            if p>0 and p not in pages: pages.append(p)
        except Exception: pass
        src=str(a.get('source_window_id') or '').strip()
        if src and src not in wins: wins.append(src)
    return quotes, sorted(pages), wins


def _is_legacy_full_phase2_response(result: dict[str, Any]) -> bool:
    """Recognize older full-schema model outputs for import compatibility."""
    gate = result.get("fulltext_gate") or {}
    return "S0_pass" in gate and "evidence_pages" in gate and "evidence_atom_ids" in gate


EVIDENCE_SUPPORT_KEYS = [
    "s0_atom_ids",
    "exclusion_atom_ids",
    "rq1_atom_ids",
    "rq2_creation_atom_ids",
    "rq2_sharing_atom_ids",
    "rq2_usage_atom_ids",
    "rq2_feedback_atom_ids",
    "rq3_atom_ids",
]


def _normalize_llm_evidence_support_placeholders(
    result: dict[str, Any],
) -> tuple[dict[str, Any], list[str]]:
    """Normalize non-evidence placeholders before strict Pydantic validation.

    Structured output guarantees the JSON shape, but a string item may still be
    empty. An empty/whitespace-only item is not an atom ID and carries no
    evidence. It is therefore converted to absence (``[]``), never to invented
    evidence. Duplicates are removed while preserving order. Every repair is
    recorded as a validation warning for the audit trail.
    """
    normalized = dict(result)
    gate = dict(normalized.get("fulltext_gate") or {})
    support = dict(gate.get("evidence_support") or {})
    warnings: list[str] = []

    for field_name in EVIDENCE_SUPPORT_KEYS:
        raw_values = support.get(field_name, [])

        if raw_values is None:
            raw_values = []
            warnings.append(
                f"Normalized null evidence-support field {field_name} to []."
            )
        elif not isinstance(raw_values, list):
            raw_values = [raw_values]
            warnings.append(
                f"Normalized scalar evidence-support field {field_name} to a list."
            )

        cleaned: list[str] = []
        blank_count = 0
        duplicate_count = 0

        for raw_atom_id in raw_values:
            atom_id = str(raw_atom_id or "").strip()
            if not atom_id:
                blank_count += 1
                continue
            if atom_id in cleaned:
                duplicate_count += 1
                continue
            cleaned.append(atom_id)

        support[field_name] = cleaned

        if blank_count:
            warnings.append(
                f"Removed {blank_count} blank atom-ID placeholder(s) from "
                f"{field_name}; interpreted as no evidence for that slot."
            )
        if duplicate_count:
            warnings.append(
                f"Removed {duplicate_count} duplicate atom ID(s) from {field_name}."
            )

    gate["evidence_support"] = support
    normalized["fulltext_gate"] = gate
    return normalized, warnings


def _validate_llm_judgment_or_raise(result: dict[str, Any]) -> dict[str, Any]:
    try:
        return Phase2LLMResponse.model_validate(result).model_dump(mode="json")
    except ValidationError as exc:
        raise ValueError(
            "Pydantic Phase-2 LLM judgment validation failed: "
            + " | ".join(validation_errors_as_strings(exc))
        ) from exc


def materialize_phase2_response_from_llm(
    result: dict[str, Any],
) -> tuple[dict[str, Any], list[str]]:
    """Build the complete Phase2Response deterministically from LLM judgments."""
    normalized_input, normalization_warnings = (
        _normalize_llm_evidence_support_placeholders(result)
    )
    judgment = _validate_llm_judgment_or_raise(normalized_input)
    gate = dict(judgment["fulltext_gate"])
    warnings: list[str] = list(normalization_warnings)

    # S0 is a deterministic conjunction; no redundant LLM Boolean is accepted.
    gate["S0_pass"] = bool(
        gate.get("I0_cyber_context")
        and gate.get("I1_cti_centrality")
        and gate.get("I2_scholarliness")
    )
    gate, s0_warnings = _normalize_s0_derived_field(gate)
    warnings.extend(s0_warnings)

    # These fields are always derived from selected evidence-support atom IDs.
    gate["evidence_pages"] = []
    gate["evidence_window_ids"] = []
    gate["evidence_atom_ids"] = []
    gate["evidence_quotes"] = []

    # A1/A2/B, legacy aliases and track combination are computed from the
    # codebook-aligned gate levels and substance judgments in slr_core.
    gate, routing, decision, routing_warnings = _sync_support_and_routing(gate)
    warnings.extend(routing_warnings)

    return {
        "record_id": judgment["record_id"],
        "fulltext_gate": gate,
        "routing": routing,
        "phase2_decision": decision,
    }, warnings


def enforce_phase2_evidence_binding(result: dict[str, Any], record_context: dict[str, Any] | None) -> tuple[dict[str, Any], list[str]]:
    warnings=[]; gate=result.get('fulltext_gate') or {}; atom_map=_atom_map_from_record(record_context)
    gate, s0_warnings = _normalize_s0_derived_field(gate)
    warnings.extend(s0_warnings)
    gate, _routing, _decision, sync_warnings = _sync_support_and_routing(gate)
    warnings.extend(sync_warnings)
    support=gate.get('evidence_support') or {}
    cross_group: list[str] = []
    for k,v in list(support.items()):
        raw_ids = [str(x or '').strip() for x in (v or []) if str(x or '').strip()]
        filtered_ids = _filter_atom_ids(raw_ids, atom_map)
        dropped_ids = [x for x in raw_ids if x not in filtered_ids]
        support[k] = filtered_ids
        if dropped_ids:
            warnings.append(
                f"Dropped unknown atom ID(s) from {k}: {', '.join(dropped_ids)}"
            )
        # rc4 (F16): a citation outside the atom's packet groups is kept - the model judged the
        # text to support this list, and Phase 3 reads the cited atoms of its track - but counted.
        for aid in filtered_ids:
            groups = (atom_map.get(aid) or {}).get('packet_groups')
            if groups is not None and k not in groups:
                cross_group.append(f"{aid}->{k}")
    if cross_group:
        warnings.append(f"cross_group_citations: {', '.join(cross_group)}")
    gate['cross_group_citations'] = cross_group
    all_ids=[]
    for vals in support.values():
        for aid in vals:
            if aid not in all_ids: all_ids.append(aid)
    if not all_ids:
        all_ids=_filter_atom_ids(gate.get('evidence_atom_ids'), atom_map)
    gate['evidence_support']=support
    gate['evidence_atom_ids']=all_ids
    quotes,pages,wins=_materialize_quotes(all_ids, atom_map)
    gate['evidence_quotes']=quotes
    gate['evidence_pages']=pages or gate.get('evidence_pages') or []
    gate['evidence_window_ids']=list(dict.fromkeys((gate.get('evidence_window_ids') or []) + wins))
    if not all_ids and gate.get('confidence') == 'HIGH':
        gate['confidence']='MEDIUM'; warnings.append('Downgraded HIGH->MEDIUM because no valid atom IDs remained.')
    gate, routing, decision, sync_warnings = _sync_support_and_routing(gate)
    warnings.extend(sync_warnings)
    result['fulltext_gate']=gate
    result['routing']=routing
    result['phase2_decision']=decision
    return result,warnings


def validate_phase2_pydantic_or_raise(result: dict[str, Any]) -> dict[str, Any]:
    gate, routing, decision, _warnings = _sync_support_and_routing(result.get('fulltext_gate') or {})
    result['fulltext_gate'] = gate
    result['routing'] = routing
    result['phase2_decision'] = decision
    try:
        validated = Phase2Response.model_validate({'record_id': result.get('record_id'), 'fulltext_gate': result.get('fulltext_gate')}).model_dump(mode='json')
        return {**result, **validated}
    except ValidationError as exc:
        raise ValueError('Pydantic Phase-2 response validation failed: ' + ' | '.join(validation_errors_as_strings(exc))) from exc


def validate_phase2_result(result: dict[str, Any]) -> list[str]:
    warnings=[]
    if 'record_id' not in result: warnings.append('missing record_id')
    warnings.extend(validate_enums(result, PHASE2_ENUMS, [
        'fulltext_gate.rq1_definition_substance','fulltext_gate.rq2_process_substance','fulltext_gate.rq2_structural_elements_detected',
        'fulltext_gate.workstream_b_reason','fulltext_gate.rq3_relevance_type','fulltext_gate.rq1_gate_level','fulltext_gate.rq2_gate_level',
        'fulltext_gate.rq3_gate_level','fulltext_gate.rq3_field_dimensions_detected','fulltext_gate.rq3_cti_field_link',
        'fulltext_gate.track_combination','fulltext_gate.exclude_code','fulltext_gate.confidence'
    ]))
    return warnings


def parse_model_json_object(payload: dict[str, Any]) -> dict[str, Any]:
    if any(k in payload for k in ['record_id','fulltext_gate']): return payload
    if 'response' in payload and isinstance(payload['response'], dict):
        body=payload['response'].get('body') or payload['response']; text=extract_text_from_openai_response(body)
    else:
        text=extract_text_from_openai_response(payload)
    if not text: raise ValueError('Could not extract model output text from payload')
    return json.loads(text)


def export_requests(prepared: list[dict[str, Any]], output_dir: Path, model: str, service_tier: str, max_output_tokens: int) -> list[tuple[str, dict[str, Any]]]:
    prompts_dir=ensure_dir(output_dir/'prompts'); requests_dir=ensure_dir(output_dir/'api_requests')
    schema=phase2_schema(); ensure_dir(output_dir/'schemas')
    # Keep the legacy filename for orchestration compatibility, while making the
    # API/master distinction explicit for auditability.
    save_json(output_dir/'schemas'/'phase2_response_schema.json', schema)
    save_json(output_dir/'schemas'/'phase2_llm_judgment_schema.json', schema)
    save_json(output_dir/'schemas'/'phase2_full_master_schema.json', Phase2Response.model_json_schema())
    entries=[]
    for rec in prepared:
        packet=(rec.get('phase2_packet') or {}).get('evidence_packet') or ''
        if not packet: continue
        rid=rec['record_id']; user_prompt=build_user_prompt(rec, packet)
        body=build_openai_responses_request(SYSTEM_PROMPT, user_prompt, SCHEMA_NAME, schema, model, max_output_tokens=max_output_tokens, service_tier=service_tier, prompt_cache_key=PROMPT_CACHE_KEY)
        (prompts_dir/f'prompt_{rid}.txt').write_text(SYSTEM_PROMPT+'\n\n'+user_prompt, encoding='utf-8')
        save_json(requests_dir/f'request_{rid}.json', body)
        entries.append((f'phase2:{rid}', body))
    return entries


def _merge_result(base: dict[str, Any], result: dict[str, Any], model: str, service_tier: str) -> dict[str, Any]:
    raw_model_result = json.loads(json.dumps(result, ensure_ascii=False))
    warnings: list[str] = []
    reported_record_id = str(result.get('record_id') or '').strip()

    if _is_legacy_full_phase2_response(result):
        normalized = {**result, 'record_id': base['record_id']}
        warnings.append('Imported legacy full Phase-2 model response; deterministic v8 responses are preferred.')
    else:
        decision = {**result, 'record_id': base['record_id']}
        normalized, materialization_warnings = materialize_phase2_response_from_llm(decision)
        warnings.extend(materialization_warnings)

    if reported_record_id and reported_record_id != base['record_id']:
        warnings.append(
            f"Normalized model record_id from {reported_record_id!r} to envelope/master ID {base['record_id']!r}."
        )

    normalized,w1=enforce_phase2_evidence_binding(normalized, base)
    normalized=validate_phase2_pydantic_or_raise(normalized)
    warnings=validate_phase2_result(normalized)+warnings+w1
    result=normalized
    merged={**base, **result, 'validation_warnings': warnings}
    merged['model_output_raw'] = raw_model_result
    merged['phase1_routing']=base.get('routing'); merged['phase1_rq_hint']=base.get('rq_hint'); merged['phase1_cti_role']=base.get('cti_role')
    gate, routing, decision, normalization_log = _sync_support_and_routing(merged.get('fulltext_gate') or {})
    merged['fulltext_gate'] = gate
    merged['routing'] = routing
    merged['phase2_decision'] = decision
    merged['normalization_log'] = normalization_log
    validate_phase2_contract(merged)
    merged['pipeline']=build_pipeline_meta(phase='phase2', model=model, service_tier=service_tier, prompt_version=PROMPT_VERSION)
    return merged


def import_responses_jsonl(records: list[dict[str, Any]], responses_jsonl: Path, model: str, service_tier: str) -> list[dict[str, Any]]:
    """Import all responses; a response that cannot be parsed or validated is collected, not
    fatal on the spot (rc4): the import writes phase2_import_quarantine.jsonl next to the
    responses with every failing record and its error, then stops with one message that lists
    them all (before, the first bad response ended the import and hid the others)."""
    master={r['record_id']:{**r} for r in records}; imported=[]; seen=set(); failures=[]
    with responses_jsonl.open('r', encoding='utf-8') as f:
        for line_no,line in enumerate(f,start=1):
            raw=line.strip()
            if not raw: continue
            data=json.loads(raw)
            envelope=str(data.get('custom_id') or '').replace('phase2:','').replace('record:','').strip()
            try:
                result=parse_model_json_object(data)
            except Exception as exc:
                failures.append({'record_id': envelope or None, 'line': line_no, 'error': f'parse: {exc}'[:500]}); continue
            rid=envelope or str(result.get('record_id') or '').strip()
            if rid in seen: raise ValueError(f'Duplicate record_id in JSONL import: {rid}')
            seen.add(rid)
            if rid not in master: raise KeyError(f'Unknown record_id in response line {line_no}: {rid}')
            try:
                imported.append(_merge_result(master[rid], result, model, service_tier))
            except Exception as exc:
                failures.append({'record_id': rid, 'line': line_no, 'error': f'{type(exc).__name__}: {exc}'[:1500]})
    if failures:
        save_jsonl(responses_jsonl.with_name('phase2_import_quarantine.jsonl'), failures)
        raise ValueError(f'{len(failures)} Phase-2 response(s) could not be imported (see {responses_jsonl.with_name("phase2_import_quarantine.jsonl")}): '
                         + '; '.join(f"{x['record_id']}: {x['error'][:160]}" for x in failures[:10]))
    return imported


def import_responses(records: list[dict[str, Any]], responses_dir: Path, model: str, service_tier: str) -> list[dict[str, Any]]:
    master={r['record_id']:{**r} for r in records}; imported=[]
    for resp_file in sorted(responses_dir.glob('response_*.json')):
        result=parse_model_json_file(resp_file); rid=result.get('record_id')
        if rid not in master: raise KeyError(f'Unknown record_id in response: {rid}')
        imported.append(_merge_result(master[rid], result, model, service_tier))
    return imported


def api_mode(prepared: list[dict[str, Any]], output_dir: Path, model: str, service_tier: str, sleep_s: float, max_output_tokens: int) -> list[dict[str, Any]]:
    raw_dir=ensure_dir(output_dir/'raw_api_responses'); reqs=export_requests(prepared, output_dir, model, service_tier, max_output_tokens); api_key=load_api_key(); out=[]
    byid={r['record_id']: r for r in prepared}
    for cid, body in reqs:
        rid=cid.replace('phase2:','')
        payload=call_openai(body, api_key); save_json(raw_dir/f'response_{rid}.json', payload)
        result=parse_model_json_file(raw_dir/f'response_{rid}.json')
        out.append(_merge_result(byid[rid], result, model, service_tier)); sleep_between_requests(sleep_s)
    return out


def export_master(results: list[dict[str, Any]], output_dir: Path) -> None:
    save_jsonl(output_dir/'phase2_fulltext_master.jsonl', results)
    columns=[
        ('record_id','record_id'),('title','title'),('year','year'),('venue','venue'),('doi','doi'),('pdf_path','pdf_path'),
        ('fulltext_gate.S0_pass','S0_pass'),('fulltext_gate.exclude_code','exclude_code'),('fulltext_gate.S1_superseded','S1_superseded'),('fulltext_gate.confidence','confidence'),
        ('fulltext_gate.rq1_gate_level','rq1_gate_level'),('fulltext_gate.rq2_gate_level','rq2_gate_level'),('fulltext_gate.rq3_gate_level','rq3_gate_level'),
        ('fulltext_gate.rq3_cti_field_link','rq3_cti_field_link'),('fulltext_gate.rq3_field_dimensions_detected','rq3_field_dimensions_detected'),
        ('fulltext_gate.to_a1_rq1_definition_corpus','to_a1'),('fulltext_gate.to_a2_rq2_process_corpus','to_a2'),('fulltext_gate.to_b_rq3_field_mapping_corpus','to_b'),
        ('fulltext_gate.track_combination','track_combination'),('fulltext_gate.evidence_support.s0_atom_ids','s0_atom_ids'),
        ('fulltext_gate.evidence_support.exclusion_atom_ids','exclusion_atom_ids'),('fulltext_gate.evidence_support.rq1_atom_ids','rq1_atom_ids'),
        ('fulltext_gate.evidence_support.rq2_creation_atom_ids','rq2_creation_atom_ids'),('fulltext_gate.evidence_support.rq2_sharing_atom_ids','rq2_sharing_atom_ids'),
        ('fulltext_gate.evidence_support.rq2_usage_atom_ids','rq2_usage_atom_ids'),('fulltext_gate.evidence_support.rq2_feedback_atom_ids','rq2_feedback_atom_ids'),
        ('fulltext_gate.evidence_support.rq3_atom_ids','rq3_atom_ids'),('fulltext_gate.evidence_quotes','evidence_quotes'),
        ('routing.to_phase3','to_phase3'),('routing.to_a1_rq1_definition_corpus','routing_to_a1'),('routing.to_a2_rq2_process_corpus','routing_to_a2'),('routing.to_b_rq3_field_mapping_corpus','routing_to_b'),('routing.track_combination','routing_track_combination'),('validation_warnings','validation_warnings')]
    write_xlsx(results, output_dir/'phase2_fulltext_master.xlsx', columns, sheet_name='phase2')
    routing_end=columns.index(('fulltext_gate.track_combination','track_combination'))+1
    write_xlsx(results, output_dir/'phase2_routing_matrix.xlsx', columns[:routing_end]+columns[-5:], sheet_name='routing')
    derived=ensure_dir(output_dir.parent/'derived')
    write_filtered_jsonl(results, lambda r: (r.get('routing') or {}).get('to_workstream_a_core') is True, derived/'workstream_a_core.jsonl')
    write_filtered_jsonl(results, lambda r: (r.get('routing') or {}).get('to_workstream_b_mapping') is True, derived/'workstream_b_mapping.jsonl')
    write_filtered_jsonl(results, lambda r: (r.get('routing') or {}).get('to_a1_rq1_definition_corpus') is True, derived/'a1_rq1_definition_corpus.jsonl')
    write_filtered_jsonl(results, lambda r: (r.get('routing') or {}).get('to_a2_rq2_process_corpus') is True, derived/'a2_rq2_process_corpus.jsonl')
    write_filtered_jsonl(results, lambda r: (r.get('routing') or {}).get('to_b_rq3_field_mapping_corpus') is True, derived/'b_rq3_field_mapping_corpus.jsonl')
    # legacy names
    write_filtered_jsonl(results, lambda r: (r.get('routing') or {}).get('to_rq1_corpus') is True, derived/'rq1_definition_corpus.jsonl')
    write_filtered_jsonl(results, lambda r: (r.get('routing') or {}).get('to_rq2_corpus') is True, derived/'rq2_process_corpus.jsonl')
    write_filtered_jsonl(results, lambda r: (r.get('routing') or {}).get('to_rq3_corpus') is True, derived/'rq3_mapping_corpus.jsonl')
    write_filtered_jsonl(results, lambda r: (r.get('routing') or {}).get('to_excluded_background') is True, derived/'excluded_background.jsonl')


def filter_records_for_phase2(rows: list[dict[str, Any]], include_maybes: bool, priorities: set[str] | None, ignore_phase1_routing: bool) -> list[dict[str, Any]]:
    out=[]
    for row in rows:
        decision=nested_get(row,'screening.decision'); to_phase2=nested_get(row,'routing.to_phase2'); priority=nested_get(row,'routing.phase2_priority')
        reviewed=row.get('pipeline_continue')
        if reviewed is False: continue
        # S500 15.11.2026: an applied Phase-1 review decides, not the automatic routing. A reviewer ACCEPT of an
        # automatic EX1 keeps routing.to_phase2=false (the model's answer); such records were dropped here silently.
        if reviewed is True: keep=True
        else: keep=bool(to_phase2) if (not ignore_phase1_routing and to_phase2 is not None) else (decision=='include_candidate' or (include_maybes and decision=='maybe_fulltext'))
        if keep and (not priorities or not priority or priority in priorities): out.append(row)
    return out


def parse_priorities(raw: str | None) -> set[str] | None:
    return {x.strip() for x in raw.split(',') if x.strip()} if raw else None


def choose_single_candidate(rows: list[dict[str, Any]], record_id: str) -> list[dict[str, Any]]:
    chosen=[r for r in rows if r.get('record_id') == record_id]
    if not chosen: raise KeyError(f'record_id not found in phase1 master: {record_id}')
    return chosen


def _assert_no_formal_ex6_year(records: list[dict[str, Any]]) -> None:
    bad = []
    for record in records:
        meta = record.get("formal_metadata") or {}
        status = meta.get("formal_eligibility_status")
        if status != "PASS":
            bad.append((record.get("record_id"), status, meta.get("year_verified"), meta.get("year_raw")))
    if bad:
        raise ValueError(
            "Phase 2 requires a completed deterministic formal publication-year gate. "
            "Every incoming record must have formal_metadata.formal_eligibility_status=PASS. "
            f"invalid_count={len(bad)} sample={bad[:20]}"
        )


def main() -> None:
    ap=argparse.ArgumentParser(description='Phase 2 v8: LLM judgments plus deterministic grouped-atom A1/A2/B routing')
    ap.add_argument('--phase1-master', required=True)
    ap.add_argument('--pdf-dir', help='Directory with PDFs for linking; optional if master already has pdf_path')
    ap.add_argument('--manual-pdf-map')
    ap.add_argument('--evidence-atoms-jsonl', required=True, help='Grouped atomic evidence snippets from phase2_build_evidence_atoms.py')
    ap.add_argument('--evidence-windows-jsonl', help='Accepted for CLI compatibility; not used by v7 gate')
    ap.add_argument('--semantic-windows-jsonl', help='Accepted for CLI compatibility; not used by v7 gate')
    ap.add_argument('--single-record-id')
    ap.add_argument('-o','--output-dir', default='phase2_out')
    ap.add_argument('--mode', choices=['export','api','import-responses'], default='export')
    ap.add_argument('--responses-dir')
    ap.add_argument('--responses-jsonl')
    ap.add_argument('--model', default='gpt-5.6-terra')
    ap.add_argument('--service-tier', choices=['auto','flex'], default='auto')
    ap.add_argument('--sleep', type=float, default=0.0)
    ap.add_argument('--write-batch-jsonl', action='store_true')
    ap.add_argument('--exclude-maybes', action='store_true')
    ap.add_argument('--ignore-phase1-routing', action='store_true')
    ap.add_argument('--phase2-priorities')
    ap.add_argument('--max-output-tokens', type=int, default=1800)
    # Packet caps: the defaults are the run configuration; export and import must use the
    # same caps, because the import rebuilds the packet to resolve the cited atom IDs.
    ap.add_argument('--max-packet-chars', type=int, default=90000)
    ap.add_argument('--max-atom-chars', type=int, default=1000)
    ap.add_argument('--max-s0-atoms', type=int, default=30)
    ap.add_argument('--max-rq1-atoms', type=int, default=40)
    ap.add_argument('--max-rq2-creation-atoms', type=int, default=30)
    ap.add_argument('--max-rq2-sharing-atoms', type=int, default=30)
    ap.add_argument('--max-rq2-usage-atoms', type=int, default=30)
    ap.add_argument('--max-rq2-feedback-atoms', type=int, default=20)
    ap.add_argument('--max-rq3-atoms', type=int, default=60)
    ap.add_argument('--max-general-atoms', type=int, default=20)
    # rc6 Phase-2 loop
    ap.add_argument('--round', type=int, choices=[1, 2], default=1)
    ap.add_argument('--round1-master', help='round 2: imported round-1 master (phase2_fulltext_master.jsonl)')
    ap.add_argument('--round1-prepared', help='round 2: round-1 phase2_prepared_records.jsonl (what round 1 showed)')
    ap.add_argument('--force-round2-ids', help='round 2: record IDs for a full recheck with all atoms (REEXTRACT at the Phase-2 review)')
    ap.add_argument('--round2-max-packet-chars', type=int, default=300000)
    ap.add_argument('--round1-all-atoms', action='store_true',
                    help='rc8 (F06): round 1 gets every released atom instead of the quota sample (round-2 ceiling applies)')
    ap.add_argument('--stage-exclusions-jsonl', action='append', help='*_REVIEWED.jsonl of earlier gates: tells deliberate exclusions from unexpected gaps')
    args=ap.parse_args()
    args.stage_exclusions=load_stage_exclusions(args.stage_exclusions_jsonl)
    args.external_evidence_atoms=load_atoms_jsonl(args.evidence_atoms_jsonl)
    out=ensure_dir(args.output_dir)
    if args.round == 2:
        if not args.round1_master or not args.round1_prepared:
            ap.error('--round 2 needs --round1-master and --round1-prepared')
        r1=load_jsonl(args.round1_master); prepared=prepare_round2(r1, iter_jsonl(args.round1_prepared), args)
        if args.mode == 'export':
            round2_report(prepared, r1, out)
            entries=export_round2(prepared, out, args.model, args.service_tier, args.max_output_tokens)
            build_batch_jsonl(entries, out/'phase2_openai_batch.jsonl')
            print(json.dumps({'round2_requests': len(entries), 'supplement': sum(1 for p in prepared if p['phase2_round2_meta']['mode']=='supplement'),
                              'full_recheck': sum(1 for p in prepared if p['phase2_round2_meta']['mode']=='full_recheck')}))
            return
        if args.mode != 'import-responses':
            ap.error('--round 2 supports export and import-responses')
        results=import_round2(r1, prepared, Path(args.responses_jsonl) if args.responses_jsonl else None, args.model, args.service_tier)
        export_master(results, out); print(f'Round 2 merged into {out}'); return
    rows=load_jsonl(args.phase1_master)
    _assert_no_formal_ex6_year(rows)
    candidates=filter_records_for_phase2(rows, include_maybes=not args.exclude_maybes, priorities=parse_priorities(args.phase2_priorities), ignore_phase1_routing=args.ignore_phase1_routing)
    if args.single_record_id: candidates=choose_single_candidate(candidates, args.single_record_id)
    linked = guess_pdf_matches(candidates, args.pdf_dir, args.manual_pdf_map) if args.pdf_dir else candidates
    save_jsonl(out/'phase2_linked_candidates.jsonl', linked)
    if args.pdf_dir: write_link_report(linked, out/'phase2_pdf_link_report.xlsx')
    prepared=prepare_records(linked, out, args)
    if args.mode == 'export':
        entries=export_requests(prepared, out, args.model, args.service_tier, args.max_output_tokens)
        if args.write_batch_jsonl: build_batch_jsonl(entries, out/'phase2_openai_batch.jsonl')
        print(f'Wrote grouped Phase-2 prompts/API request files to {out}')
        return
    if args.mode == 'api':
        results=api_mode(prepared, out, args.model, args.service_tier, args.sleep, args.max_output_tokens); export_master(results, out); print(f'Wrote API results to {out}'); return
    results=import_responses_jsonl(prepared, Path(args.responses_jsonl), args.model, args.service_tier) if args.responses_jsonl else import_responses(prepared, Path(args.responses_dir or out/'raw_api_responses'), args.model, args.service_tier)
    export_master(results, out); print(f'Imported responses and wrote master outputs to {out}')

if __name__ == '__main__':
    main()
