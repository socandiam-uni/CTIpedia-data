#!/usr/bin/env python3
"""Phase 4 RQ2: CTI Intelligence Production Meta-Model.

rc4 (pilot-24 review, F36):
- the actor-artifact-activity matrix is built from the typed process relations (who produces,
  transforms, shares, uses or validates which artifact) and deduplicated; actors and artifacts
  that only co-occur in an instance are listed separately as co-occurrence, never as a relation
  (before: every actor x every artifact of an instance, 936 rows, 181 exact duplicates);
- the matrices keep process_instance_type, intelligence_transformation_claim and the feedback
  scope, so a proposed workflow and an observed practice do not look alike;
- the evaluation table separates the evaluation object (scope) from the comparison design;
- the meta-model edges carry the supporting records and relation counts observed in the data
  (before only the fixed canonical flow and pathway frequencies).

rc9 (D41, preflight audit 10.11.2026): only the paper's own processes (instance_origin = own_contribution)
enter matrices, pathways, edges and counts. Processes of referenced works, background descriptions and
unclear origins are listed in rq2_non_own_process_instances.xlsx; referenced works are grouped by name in
rq2_referenced_works.xlsx (how many papers describe each), so a cited process never counts as a paper's own.
"""
from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from pipeline_contracts import is_analytic_record, is_own_process, rq2_origin_required, rq2_synthesis_status, validate_phase2_contract
from slr_core import load_jsonl, save_json, save_jsonl, write_xlsx, CODEBOOK_VERSION
from slr_models import Phase4RQ2RecordArtifact
from slr_review import review_allows_continue, write_review_artifacts

# Role of the agent in a relation, by relation type (the relation reads "agent relation artifact").
AGENT_ROLE = {
    "produces": "produces", "transforms": "transforms", "consumes": "consumes", "uses": "uses",
    "validates": "validates", "updates": "updates", "revokes": "revokes", "rescores": "rescores",
    "shares": "shares", "disseminates": "disseminates", "exchanges": "exchanges",
}
# Candidate relation types. A type alone never verifies a stage transition.
STAGE_EDGES = {
    ("requirements_direction", "creation_transformation"): {"directs", "triggers", "governs", "constrains"},
    ("creation_transformation", "cti_artifact"): {"produces", "transforms"},
    ("cti_artifact", "circulation_sharing"): {"shares", "disseminates", "exchanges"},
    ("circulation_sharing", "situated_use_judgment"): {"uses", "consumes"},
    ("situated_use_judgment", "action_decision"): {"supports_decision", "causes_action"},
    ("action_decision", "outcome"): {"produces_outcome"},
    ("outcome", "feedback_learning"): {"feeds_back_to", "updates", "validates", "revokes", "rescores"},
}


def atoms(x: dict[str, Any]) -> list[str]:
    return [str(v) for v in x.get("evidence_atom_ids") or []]


def norm(value: Any) -> str:
    return " ".join(str(value or "").split())


def scoped_evidence(row: dict[str, Any]) -> dict[str, Any]:
    """Rebuild qualified references after selecting/merging this row's direct atoms."""
    return {**row, "evidence_atom_refs": [f"{row['record_id']}#{a}" for a in atoms(row)]}


def stage_witnesses(process: dict[str, Any]) -> dict[tuple[str, str], list[dict[str, Any]]]:
    """Conservative, instance-local joins; unresolved node identities stay unmapped.

    Indexes are 1-based positions in the reviewed process_relations, never new coding.
    Sharing between two agents needs an unambiguous common artifact handled by the
    sender and used by the receiver; actor co-presence is insufficient.
    """
    agent = {"actor", "activity", "system"}
    rels = {i: r for i, r in enumerate(process.get("process_relations") or [], 1)
            if r.get("source") and r.get("target") and atoms(r) and not r.get("role_mismatch")}
    domains = set(process.get("domains_present") or [])
    out: dict[tuple[str, str], list[dict[str, Any]]] = {}
    def node(value: Any) -> str:
        return norm(value).casefold()
    def add(edge: tuple[str, str], indexes: list[int], rule: str) -> None:
        indexes = sorted(set(indexes))
        witness = {"rule": rule, "relation_indices": indexes,
                   "evidence_atom_ids": sorted({a for i in indexes for a in atoms(rels[i])})}
        bucket = out.setdefault(edge, [])
        if witness not in bucket:
            bucket.append(witness)
    creation = {i:r for i,r in rels.items() if r.get("relation") in {"produces", "transforms"}
                and r.get("source_type") in agent and r.get("target_type") == "artifact"}
    usage = {i:r for i,r in rels.items() if r.get("relation") in {"uses", "consumes"}
             and r.get("source_type") in agent and r.get("target_type") == "artifact"}
    decisions = {i:r for i,r in rels.items() if r.get("relation") in {"supports_decision", "causes_action"}
                 and r.get("source_type") in {"artifact", "activity"} and r.get("target_type") == "outcome"}
    outcomes = {i:r for i,r in rels.items() if r.get("relation") == "produces_outcome"
                and r.get("source_type") in {"artifact", "activity"} and r.get("target_type") == "outcome"}
    if "creation" in domains:
        for i in creation:
            add(("creation_transformation", "cti_artifact"), [i], "typed_creation_to_artifact")
        for i,r in rels.items():
            if r.get("relation") not in STAGE_EDGES[("requirements_direction", "creation_transformation")] or r.get("source_type") != "requirement":
                continue
            for j,c in creation.items():
                if r.get("target_type") in agent and node(r["target"]) == node(c["source"]):
                    add(("requirements_direction", "creation_transformation"), [i,j], "requirement_directly_targets_creator")
    if "usage" in domains:
        for i in decisions:
            add(("situated_use_judgment", "action_decision"), [i], "typed_decision_relation")
        for i,r in outcomes.items():
            for j,d in decisions.items():
                if node(r["source"]) == node(d["target"]):
                    add(("action_decision", "outcome"), [j,i], "decision_target_is_outcome_producer")
    if "sharing" in domains:
        handling = {**creation, **usage}
        for i,s in rels.items():
            if s.get("relation") not in {"shares", "disseminates", "exchanges"}:
                continue
            directions = [(s["source"], s.get("source_type"), s["target"], s.get("target_type"))]
            if s.get("relation") == "exchanges":
                directions.append((s["target"], s.get("target_type"), s["source"], s.get("source_type")))
            for sender,st,receiver,tt in directions:
                if st == "artifact" and tt in agent:
                    add(("cti_artifact", "circulation_sharing"), [i], "explicit_shared_artifact")
                    for j,u in usage.items():
                        if "usage" in domains and node(u["target"]) == node(sender) and node(u["source"]) == node(receiver):
                            add(("circulation_sharing", "situated_use_judgment"), [i,j], "recipient_uses_explicit_shared_artifact")
                elif st in agent and tt == "artifact":
                    add(("cti_artifact", "circulation_sharing"), [i], "explicit_shared_artifact")
                elif st in agent and tt in agent:
                    left = {node(r["target"]) for r in handling.values() if node(r["source"]) == node(sender)}
                    right = {node(u["target"]) for u in usage.values() if node(u["source"]) == node(receiver)}
                    common = left & right
                    if len(common) != 1 or node(sender) == node(receiver):
                        continue
                    artifact = next(iter(common))
                    for j,h in handling.items():
                        if node(h["source"]) != node(sender) or node(h["target"]) != artifact:
                            continue
                        for k,u in usage.items():
                            if node(u["source"]) == node(receiver) and node(u["target"]) == artifact:
                                add(("cti_artifact", "circulation_sharing"), [j,i,k], "unique_common_artifact_across_sharing")
                                if "usage" in domains:
                                    add(("circulation_sharing", "situated_use_judgment"), [j,i,k], "unique_common_artifact_across_sharing")
    # A validation or local correction alone is not an outcome-originating return.
    if process.get("feedback_status") == "strict" and process.get("feedback_sources") and process.get("feedback_mechanisms"):
        target = node(process.get("feedback_target"))
        earlier = {node(r[k]) for r in {**creation, **usage}.values() for k in ["source", "target"]}
        for i,r in rels.items():
            if r.get("relation") not in STAGE_EDGES[("outcome", "feedback_learning")] or r.get("forward_delivery_not_feedback"):
                continue
            if r.get("source_type") != "outcome" or not target or node(r["target"]) != target or target not in earlier:
                continue
            for j,o in outcomes.items():
                if node(o["target"]) == node(r["source"]):
                    for k,prior in {**creation, **usage}.items():
                        if target in {node(prior['source']), node(prior['target'])}:
                            add(("outcome", "feedback_learning"), [j,i,k], "explicit_outcome_returns_to_earlier_process_node")
    return out


def actor_artifact_rows(base: dict[str, Any], process: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """(relation-backed actor-artifact rows, co-occurrence rows) of one process instance."""
    rows: dict[tuple[str, str, str], dict[str, Any]] = {}
    linked_actors: set[str] = set()
    for rel in process.get("process_relations") or []:
        kind = str(rel.get("relation") or "")
        role = AGENT_ROLE.get(kind)
        if not role or not rel.get("source") or not rel.get("target"):
            continue
        agent, obj = norm(rel["source"]), norm(rel["target"])
        st, tt = str(rel.get("source_type") or ""), str(rel.get("target_type") or "")
        if kind in {"shares", "disseminates", "exchanges"} and st == "artifact":
            agent, obj = obj, agent  # "CTI report shares partner": the artifact travels to the partner
        key = (agent.casefold(), obj.casefold(), role)
        row = rows.setdefault(key, {**base, "actor_or_system": agent, "artifact_or_counterpart": obj, "role": role,
                                     "relation_types": [], "evidence_atom_ids": [], "basis": "process_relation"})
        if kind not in row["relation_types"]:
            row["relation_types"].append(kind)
        for a in rel.get("evidence_atom_ids") or []:
            if a not in row["evidence_atom_ids"]:
                row["evidence_atom_ids"].append(a)
        linked_actors.add(agent.casefold())
    co: list[dict[str, Any]] = []
    actors = list(dict.fromkeys(norm(a) for a in (process.get("actors") or []) + (process.get("intended_consumers") or []) if norm(a)))
    for actor in actors:
        if actor.casefold() not in linked_actors:
            co.append({**base, "actor": actor, "instance_artifacts": process.get("artifacts") or [],
                       "basis": "co_occurrence_in_instance_only", "evidence_atom_ids": atoms(process)})
    return [scoped_evidence(row) for row in rows.values()], co


def main() -> None:
    ap = argparse.ArgumentParser(description="Build RQ2 CTI Intelligence Production Meta-Model.")
    ap.add_argument("--phase3-master", required=True)
    ap.add_argument("-o", "--output-dir", required=True)
    args = ap.parse_args()
    out = Path(args.output_dir)
    out.mkdir(parents=True, exist_ok=True)
    records: list[dict[str, Any]] = []
    csuf, aaa, cooc, requirements_consumers, gov, feed, rels, paths, paper_eval = [], [], [], [], [], [], [], [], []
    pathfreq: Counter = Counter()
    type_by_pathway: dict[str, Counter] = defaultdict(Counter)
    edge_support: dict[tuple[str, str], dict[str, Any]] = {}
    relation_occurrences: dict[str, dict[str, Any]] = {}
    non_own: list[dict[str, Any]] = []  # rc9 (D41)
    origin_counts: Counter = Counter()
    synthesis_status_counts: Counter = Counter()
    no_own_records: list[str] = []
    for row in load_jsonl(args.phase3_master):
        if not review_allows_continue(row):
            continue
        validate_phase2_contract(row)
        if not is_analytic_record(row) or row.get("phase3_requires_adjudication"):
            continue
        rid = str(row.get("record_id"))
        inst_all = [p for p in row.get("rq2_process_instances") or [] if isinstance(p, dict)]
        required = rq2_origin_required(row)  # re-audit N01: rc9 answer -> an instance without origin is not own
        inst = [p for p in inst_all if is_own_process(p, required)]
        synthesis_status = rq2_synthesis_status(row)  # re-audit N03
        synthesis_status_counts[synthesis_status] += 1
        if synthesis_status == "no_own_process":
            no_own_records.append(rid)
        for p in inst_all:
            origin_counts[str(p.get("instance_origin") or ("missing_in_rc9_answer" if required else "legacy_without_origin"))] += 1
            if not is_own_process(p, required):
                non_own.append({"record_id": rid, "title": row.get("title"), "process_instance_id": p.get("process_instance_id"),
                                "instance_origin": p.get("instance_origin"), "origin_reference": p.get("origin_reference"),
                                "process_instance_type": p.get("process_instance_type"), "pathway_type": p.get("pathway_type"),
                                "instance_description": p.get("instance_description"), "evidence_atom_ids": atoms(p),
                                "evidence_atom_refs": [f"{rid}#{a}" for a in atoms(p)]})
        ev: list[str] = []
        for p in inst:
            ev.extend(atoms(p))
            base = {"record_id": rid, "title": row.get("title"), "process_instance_id": p.get("process_instance_id"),
                    "instance_origin": p.get("instance_origin"),
                    "process_instance_type": p.get("process_instance_type"), "process_scope": p.get("process_scope"),
                    "intelligence_transformation_claim": p.get("intelligence_transformation_claim"),
                    "domains_present": p.get("domains_present"), "pathway_type": p.get("pathway_type"),
                    "process_completeness": p.get("process_completeness"), "evidence_atom_ids": atoms(p),
                    "evidence_atom_refs": [f"{rid}#{a}" for a in atoms(p)]}
            csuf.append({**base, "instance_description": p.get("instance_description"), "triggers": p.get("triggers"),
                         "input_sources": p.get("input_sources"), "transformation_activities": p.get("transformation_activities"),
                         "artifacts": p.get("artifacts"), "sharing_mechanisms": p.get("sharing_mechanisms"),
                         "usage_contexts": p.get("usage_contexts"), "decisions_actions": p.get("decisions_actions"),
                         "outcomes": p.get("outcomes"), "claimed_benefits": p.get("claimed_benefits"), "feedback_status": p.get("feedback_status"),
                         "feedback_scope": p.get("feedback_scope"), "feedback_sources": p.get("feedback_sources"),
                         "feedback_mechanisms": p.get("feedback_mechanisms"), "feedback_target": p.get("feedback_target"),
                         "relation_integrity_status": p.get("relation_integrity_status")})
            linked, co = actor_artifact_rows(base, p)
            aaa.extend(linked)
            cooc.extend(co)
            requirements_consumers.append({**base, "requirement_types": p.get("requirement_types"), "information_requirements": p.get("information_requirements"),
                                           "intended_consumers": p.get("intended_consumers"), "usage_contexts": p.get("usage_contexts"),
                                           "decisions_actions": p.get("decisions_actions"), "outcomes": p.get("outcomes"),
                                           "claimed_benefits": p.get("claimed_benefits")})
            if p.get("governance_conditions") or p.get("barriers"):
                gov.append({**base, "governance_conditions": p.get("governance_conditions"), "barriers": p.get("barriers")})
            if p.get("feedback_status") not in {None, "absent"}:
                feed.append({**base, "feedback_status": p.get("feedback_status"), "feedback_scope": p.get("feedback_scope"),
                             "learning_loop_verified": p.get("learning_loop_verified"), "learning_loop_scope_class": p.get("learning_loop_scope_class"),
                             "feedback_sources": p.get("feedback_sources"), "feedback_mechanisms": p.get("feedback_mechanisms"),
                             "feedback_target": p.get("feedback_target"), "feedback_target_matches_relation": p.get("feedback_target_matches_relation")})
            for r in p.get("process_relations") or []:
                rels.append(scoped_evidence({**base, **r}))
                kind = str(r.get("relation"))
                occurrence = relation_occurrences.setdefault(kind, {"relation_type": kind, "relation_count": 0,
                                                                     "instances": set(), "records": set()})
                occurrence["relation_count"] += 1
                occurrence["instances"].add(str(p.get("process_instance_id")))
                occurrence["records"].add(rid)
            for edge, witnesses in stage_witnesses(p).items():
                entry = edge_support.setdefault(edge, {"from": edge[0], "to": edge[1], "relation_types": sorted(STAGE_EDGES[edge]),
                                                       "records": set(), "process_instances": 0, "by_instance_type": Counter(),
                                                       "supporting_process_instances": []})
                entry["records"].add(rid)
                entry["process_instances"] += 1
                entry["by_instance_type"][str(p.get("process_instance_type"))] += 1
                entry["supporting_process_instances"].append({"record_id": rid, "process_instance_id": p.get("process_instance_id"),
                    "witnesses": [{**w, "evidence_atom_refs": [f"{rid}#{a}" for a in w["evidence_atom_ids"]]} for w in witnesses]})
            paths.append(base)
            pathfreq[str(p.get("pathway_type"))] += 1
            type_by_pathway[str(p.get("pathway_type"))][str(p.get("process_instance_type"))] += 1
        summary = row.get("rq2_process_summary") or {}
        scope = summary.get("evaluation_scope")
        paper_eval.append({"record_id": rid, "title": row.get("title"), "contribution_modes": summary.get("contribution_modes"),
                           "evaluation_present": summary.get("evaluation_present"),
                           # rc4: object and design apart (00855 evaluates its own method against baselines)
                           "evaluation_object_scope": "own_proposed_artifact" if scope in {"self_evaluation_of_proposed_artifact", "comparative_evaluation"} and "proposes_new" in (summary.get("contribution_modes") or []) else scope,
                           "comparison_design": "comparative" if scope == "comparative_evaluation" else ("none" if not summary.get("evaluation_present") else "non_comparative"),
                           "evaluation_scope": scope, "evaluation_object": summary.get("evaluation_object"),
                           "evaluation_evidence_atom_ids": summary.get("evaluation_evidence_atom_ids"), "notes": summary.get("notes")})
        art = Phase4RQ2RecordArtifact.model_validate({
            "record_id": rid, "title": row.get("title"),
            "process_instance_ids": [p.get("process_instance_id") for p in inst if p.get("process_instance_id")],
            "non_own_process_instance_ids": [p.get("process_instance_id") for p in inst_all if not is_own_process(p, required) and p.get("process_instance_id")],
            "rq2_synthesis_status": synthesis_status,
            "pathway_types": sorted(set(str(p.get("pathway_type")) for p in inst if p.get("pathway_type")
                                        and (p.get("pathway_type") != "integrated_csu_verified" or p.get("integrated_pathway_verified"))
                                        and (p.get("pathway_type") != "learning_loop_verified" or p.get("learning_loop_verified")))),
            "process_instance_types": sorted(set(str(p.get("process_instance_type")) for p in inst if p.get("process_instance_type"))),
            "feedback_statuses": sorted(set(str(p.get("feedback_status")) for p in inst if p.get("feedback_status") not in {None, "absent"})),
            "intended_consumers": sorted(set(v for p in inst for v in p.get("intended_consumers") or [])),
            "information_requirements": sorted(set(v for p in inst for v in p.get("information_requirements") or [])),
            "requirement_types": sorted(set(v for p in inst for v in p.get("requirement_types") or [])),
            "evidence_atom_ids": sorted(set(ev)),
        }).model_dump(mode="json")
        records.append(art)
    save_jsonl(out / "rq2_record_artifacts.jsonl", records)
    specs = [
        ("rq2_creation_sharing_usage_feedback_matrix.xlsx", csuf, "csuf"),
        ("rq2_actor_artifact_activity_matrix.xlsx", aaa, "actor_artifact"),
        ("rq2_actor_cooccurrence_only.xlsx", cooc, "cooccurrence_only"),
        ("rq2_requirements_consumers_use_matrix.xlsx", requirements_consumers, "requirements_consumers"),
        ("rq2_governance_barrier_matrix.xlsx", gov, "governance"),
        ("rq2_feedback_evidence_matrix.xlsx", feed, "feedback"),
        ("rq2_paper_contribution_evaluation_matrix.xlsx", paper_eval, "paper_evaluation"),
        ("rq2_process_relations.xlsx", rels, "relations"),
        ("rq2_pathway_typology.xlsx", paths, "pathways"),
    ]
    # rc9 (D41): referenced works grouped by name - how many papers describe the same cited process.
    # Re-audit N02 (10.11.2026): a referenced work without a name is never merged with another one (it was the
    # pseudo-work "(name not given)" across papers); each stays its own row with name_missing = True. The grouping
    # is by normalized name (case and whitespace), not by DOI: a descriptive list, not a bibliometric count.
    referenced: dict[str, dict[str, Any]] = {}
    for x in non_own:
        if x.get("instance_origin") != "referenced_work":
            continue
        name = norm(x.get("origin_reference") or "")
        key = name.casefold() if name else f"__unnamed__::{x['record_id']}::{x.get('process_instance_id')}"
        entry = referenced.setdefault(key, {"origin_reference": name or "(name not given)", "name_missing": not name,
                                            "records": set(), "process_instance_ids": [], "descriptions": []})
        entry["records"].add(x["record_id"])
        entry["process_instance_ids"].append(x.get("process_instance_id"))
        entry["descriptions"].append(x.get("instance_description"))
    referenced_rows = [{"origin_reference": v["origin_reference"], "name_missing": v["name_missing"],
                        "review_hint": "name the work (origin_reference) at gate 23 if the atoms give it" if v["name_missing"] else "",
                        "citing_record_count": len(v["records"]),
                        "citing_records": sorted(v["records"]), "process_instance_ids": v["process_instance_ids"],
                        "descriptions": v["descriptions"]} for v in sorted(referenced.values(), key=lambda v: (v["name_missing"], -len(v["records"]), v["origin_reference"]))]
    specs += [("rq2_non_own_process_instances.xlsx", non_own, "non_own_instances"),
              ("rq2_referenced_works.xlsx", referenced_rows, "referenced_works")]
    for fn, rows, sheet in specs:
        keys = sorted(set().union(*(r.keys() for r in rows))) if rows else ["record_id"]
        write_xlsx(rows, out / fn, [(k, k) for k in keys], sheet_name=sheet)
    observed_edges = [
        {**{k: v for k, v in e.items() if k not in {"records", "by_instance_type"}}, "supporting_records": sorted(e["records"]),
         "supporting_record_count": len(e["records"]), "by_process_instance_type": dict(e["by_instance_type"])}
        for e in edge_support.values()
    ]
    model = {
        "artifact_name": "CTI Intelligence Production Meta-Model", "rq": "RQ2", "codebook_version": CODEBOOK_VERSION, "builder_version": "rq2_meta_model_v3_evidence_scoped",
        "canonical_flow": ["threat_material", "requirements_direction", "creation_transformation", "cti_artifact", "circulation_sharing",
                           "situated_use_judgment", "action_decision", "outcome", "feedback_learning"],
        "canonical_flow_status": "theoretical ordering scheme; observed_edges contain instance-local, relation-backed stage mappings, not an empirical full-chain or efficacy claim",
        "observed_edges": observed_edges,
        "relation_type_occurrences": [{"relation_type": k, "relation_count": v["relation_count"],
            "process_instances": len(v["instances"]), "supporting_records": sorted(v["records"])} for k,v in sorted(relation_occurrences.items())],
        "stage_mapping_rule": "A relation type alone is insufficient. Each mapping carries 1-based process_relations indices and only their atoms. Requirements must target a creator; actor sharing must join an unambiguous common artifact at sender and recipient; decision-outcome and outcome-feedback mappings require matching nodes. Node names are matched by case and whitespace normalization only. Missing mappings mean insufficient explicit linkage, not absence of the activity. Raw relation counts remain separately available.",
        "stage_mapping_feedback_rule": "An outcome-originating return additionally requires strict coherent feedback to an earlier process node. Local correction/validation is retained in the feedback matrix and raw relation counts; a mapped return alone does not establish a verified learning loop.",
        "pathway_typology": {"input_only": "CTI appears only as an input", "creation_only": "creation dominant", "sharing_only": "sharing dominant",
                             "usage_only": "usage dominant", "creation_sharing": "creation-sharing", "sharing_usage": "sharing-use",
                             "creation_usage": "creation-use", "co_present_csu_unlinked": "creation, sharing and use co-present but not relation-verified",
                             "integrated_csu_verified": "verified creation-sharing-use chain on the directed information flow",
                             "learning_loop_verified": "verified integrated CSU with a strict return relation into it",
                             "partial_or_other": "partial or other process evidence"},
        "observed_pathway_counts": dict(pathfreq),
        "pathway_counts_by_process_instance_type": {k: dict(v) for k, v in type_by_pathway.items()},
        "learning_loops_by_scope_class": dict(Counter(str(x.get("learning_loop_scope_class")) for x in feed if x.get("learning_loop_verified"))),
        "pathway_validity_rule": "integrated_csu_verified requires a creation -> sharing -> usage chain on the directed information flow (rc4); learning_loop_verified additionally requires strict feedback whose return relation leads back into that chain. Requirements may direct or trigger forward relations without becoming a fifth CSU domain.",
        "feedback_gate": "strict = source + mechanism + return target + a returning relation that is not forward delivery to a consumer system; partial and mention-only evidence are retained separately; feedback_scope separates local corrections (artifact, model/tool) from process-level loops",
        "evaluation_rule": "Validation of a paper's own proposed artifact is self_evaluation_of_proposed_artifact and does not by itself make evaluates an independent CTI contribution; evaluation object and comparison design are separate columns.",
        "interpretive_rule": "The model reconstructs observed relations; it does not assume that every CTI artefact or pathway attains intelligence status. Actor-artifact rows rest on typed relations; co-occurrence is reported separately.",
        "evidence_base": {"records": len(records), "process_instances": len(csuf), "actor_artifact_relations": len(aaa), "actor_cooccurrence_only": len(cooc),
                          "process_instances_not_own": len(non_own),
                          "referenced_works": sum(1 for r in referenced_rows if not r["name_missing"]),
                          "referenced_work_instances_without_name": sum(1 for r in referenced_rows if r["name_missing"]),
                          "records_with_own_process": synthesis_status_counts.get("own_process", 0),
                          "records_rq2_no_own_process": len(no_own_records)},
        "instances_by_origin": dict(origin_counts),
        "records_by_rq2_synthesis_status": dict(synthesis_status_counts),
        "records_rq2_no_own_process": sorted(no_own_records),
        "denominator_rule": "evidence_base.records counts every analytic record; records_with_own_process is the denominator of the "
                            "RQ2 synthesis. records_rq2_no_own_process: RQ2 instances extracted, all referenced/background/unclear "
                            "(D41) - no own process contribution, not a technical zero result (phase3_rq2_no_own_process_ledger.xlsx).",
        "counting_rule_d41": "Only own_contribution instances (and legacy instances without instance_origin) enter matrices, pathways, edges and counts. "
                             "referenced_work, background_description and unclear instances are listed in rq2_non_own_process_instances.xlsx; referenced works "
                             "grouped by normalized name in rq2_referenced_works.xlsx (unnamed works never merged, name_missing = True). "
                             "An instance without instance_origin in an answer to an rc9 request is never own (re-audit N01). "
                             "A review can change instance_origin at gate 23.",
    }
    save_json(out / "rq2_cti_intelligence_production_meta_model.json", model)
    write_review_artifacts(records, out, step_id="phase4_rq2_intelligence_production_model", next_step="phase4_cross_rq_integration")
    print(json.dumps({"records": len(records), "process_instances": len(csuf), "process_instances_not_own": len(non_own), "actor_artifact_relations": len(aaa),
                      "learning_loops": sum(bool(x.get("learning_loop_verified")) for x in feed), "feedback_evidence_rows": len(feed)}, indent=2))


if __name__ == "__main__":
    main()
