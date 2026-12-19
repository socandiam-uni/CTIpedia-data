#!/usr/bin/env python3
from __future__ import annotations

import argparse, re
from pathlib import Path
from typing import Any

from slr_core import PHASE3_ENUMS, build_batch_jsonl, contains_any, ensure_dir, load_jsonl, model_reference_groups, process_model_types, save_jsonl, write_xlsx
from slr_models import Phase3RQ2Response
from slr_review import write_review_artifacts
from phase3_rq_common import export_requests_common, filter_phase2_records, import_responses_common, load_atoms_jsonl, api_mode_common, phase3_system_prompt
from phase3_rq_common import cell_evidence_schema, enforce_cell_evidence, flag_uncited_values, record_auto_corrections, stated_only_rules, value_atoms_schema, value_citation_rules, variant_without_value_citations

# prompt2: shared opening (RQ2, input), rules once in the system prompt, user message =
# record + atoms only; title_extracted is no longer model output.
# prompt3 (Codebook v4.0-rc3, L7 pilot): node names are copied unchanged across relations.
# prompt4 (Codebook v4.0-rc4, pilot-24 review): typed relation ends with fixed roles per
# relation (00337 "entities validates analyst", 00538 "report consumes preprocessing"); delivery
# of CTI to a consumer or defensive system is forward use, never feeds_back_to (06628, 04963);
# feedback_scope; integration and learning loops are verified on the directed information flow.
# prompt5 (rc7): stated-only coding with cell evidence for uses, actions, outcomes, triggers,
# channels and feedback; relation types follow the text (containment is no production, transfer
# needs two parties, revocation needs prior sharing, outcome relations end at a stated outcome).
# Relations whose types fit no role are removed at import (auto_corrections). Generalised from
# the pilot-24 review, no paper-specific wording.
# prompt6 (rc8, recall check 07.-09.11.2026, D34-D39): claimed_benefits keeps what a paper claims for
# its own artifact apart from observed outcomes (D34); handover to an own system is usage (D35);
# people working on CTI inside a tool are process steps, publishing is sharing (D36); performance
# figures are evaluation (D37); information requirements are consumer needs only (D38); the users
# named for the paper's own artifact are intended consumers (D39). Rules, no paper wording.
# prompt7 (rc8 tightened after the rerun of 09.11.2026): prompt6 coded the tool's own function as a
# benefit (5 of 8 claimed values automation_support) and generic security claims; a claimed benefit now
# needs a stated mechanism (D34); checking is a creation step, not a decision (D36); a demonstration or
# development-time tuning of the own system is evaluation, not outcome or feedback (D37);
# compliance_requirement is a consumer's need, legal conditions on sharing are governance (D38).
# prompt8 (Codebook v4.0-rc9, D41, preflight audit 10.11.2026): every instance names its origin - the paper's own
# process, a referenced work's process or a background description. A/B run: 11-13 of 31 instances were not the
# paper's own process (cited systems, a review's surveyed systems, generic CTI descriptions); Phase 4 counted all.
PROMPT_VERSION="phase3_rq2_process_instances_v4_prompt8_rc9"
# Fields whose coded values need cell_evidence; value used when nothing valid is left.
RQ2_CELL_GUARDED: dict[str, list[str]] = {
    "triggers": [], "sharing_mechanisms": [], "usage_contexts": [], "decisions_actions": [], "outcomes": [],
    "claimed_benefits": [], "feedback_sources": [], "feedback_mechanisms": [],
}
# rc8 (D34): claims of the paper for its own artifact or process; kept apart from outcomes, never a
# usage domain or an outcome element of the process. Responses before rc8 carry no such field.
RQ2_CLAIM_FIELDS: list[str] = ["claimed_benefits", "intended_consumers"]
# rc7 (D33): the other list fields cite their atoms per value as well (soft: flagged, not removed)
RQ2_VALUE_CITED: list[str] = [
    "actors", "artifacts", "barriers", "governance_conditions", "information_requirements", "input_sources",
    "intended_consumers", "requirement_types", "transformation_activities", "transformation_modes",
]
SYSTEM_PROMPT=phase3_system_prompt("rq2", """
process_instances: each instance is one CTI process, or one condition of such a process, described in the paper. Code what the text states: triggers, information or intelligence requirements, intended consumers, inputs, transformation activities and modes, actors, artifacts, sharing mechanisms, governance, barriers, usage contexts, decisions and actions, outcomes, feedback and the relations between them. Keep an incomplete process incomplete; do not add missing parts.
- instance_origin: where the process comes from. own_contribution: a process this paper proposes, designs, implements, observes, surveys or evaluates as its own object of study (including the organisations or cases it studies and an existing process it evaluates itself). referenced_work: the process of a cited system, model, platform, standard or study that this paper describes but does not itself propose, implement, study or evaluate; this includes the systems a review or survey describes. background_description: a general description of CTI or of a kind of process without a specific source, e.g. in the introduction or motivation. unclear only when the atoms do not tell. origin_reference: for referenced_work the name of the cited system, model or study as the paper gives it; otherwise null. Keep separate processes separate: do not merge a referenced process into the paper's own.
- A CTI feed, IoC, dataset, feature, blacklist or rule source alone is not a process instance. Governance or barriers alone do not make a sharing process.
- cti_link_evidence_atom_ids: the atoms that tie the instance to CTI; an instance without them is discarded.
- process_relations: source, relation, target, their types and atom IDs. Use the same name for the same actor, artifact or step in every relation, so that linked steps can be followed across relations: copy the name unchanged, e.g. "CTI report" in every relation, not "the report" in one and "shared CTI report" in another. Only relations whose names match are read as one pathway.
- source_type and target_type: actor (person, team, organisation), activity (a step), system (tool, platform, model, pipeline), artifact (CTI report, IoC, feed, rule, knowledge-base entry, dataset), requirement, outcome (decision, action, effect). Each relation reads "source relation target" with these roles: produces, transforms: activity/system/actor -> artifact; consumes, uses: activity/system/actor -> the artifact it takes in or uses; shares, disseminates: the sending actor/system -> the receiving actor/system; exchanges: actor/system <-> actor/system; directs, triggers, governs, constrains: requirement/actor/activity -> activity/system; supports_decision, causes_action, produces_outcome: artifact/activity -> outcome; validates: the checking actor/activity/system -> the artifact or result it checks; updates, revokes, rescores: actor/activity/system -> the artifact it changes; feeds_back_to: the outcome, actor or activity whose results go back -> the earlier activity, artifact or requirement they change.
- Feedback: feedback_sources, feedback_mechanisms, feedback_target and a returning relation (feeds_back_to, updates, validates, revokes or rescores) whose target is the feedback_target, each only as stated. Feedback is a return flow: results, evaluations, false positives or consumer needs go back to an earlier step and change it. Delivering CTI or IoCs to a consumer or a defensive system (firewall, SIEM, IDS) is forward use (uses or consumes), never feeds_back_to; collecting knowledge in iterative interviews is creation. Keep partial feedback; leave missing components empty.
- feedback_scope: what the return flow changes: artifact_correction (a CTI item or knowledge-base entry), model_or_tool_calibration (an extraction model, scoring or tool), analyst_knowledge, requirements_or_planning (intelligence requirements, collection planning), operational_tuning (detection rules, defensive configuration), governance_policy (sharing policy, trust, community rules); unspecified when the text does not say; none without feedback.
- usage_contexts, decisions_actions and outcomes: uses, decisions, actions and effects the atoms state for this process (observed, reported, measured, or an explicit step of the described workflow). Goals and expected benefits of CTI or of a proposed artifact are no outcomes; leave outcomes empty when no effect is reported.
- claimed_benefits: the benefits the paper claims for its own proposed artifact, method or process (the values of outcomes), also when the paper states them only in the abstract, introduction or conclusion or only as expected. Code a claimed benefit only when the atoms say how the contribution brings it about (the step, mechanism or use). That the contribution automates a step is what it does, not a benefit: automation_support only for a stated gain from the automation, such as less manual work or faster processing. A statement that the contribution improves security in general, a goal for future work, and benefits of CTI in general, of other work or of the field are no claimed benefits. claimed_benefits and outcomes are separate: outcomes are effects reported for the process; claimed_benefits are what the paper says its own contribution achieves or will achieve.
- Performance figures of a system, model or tool (accuracy, precision, recall, F1, detection rate, runtime, coverage), a demonstration of what the paper's own system can do, and tuning or comparing its configurations during development are evaluation results: paper_level_process_summary (evaluation_present, evaluation_scope, evaluation_object), not outcomes and not feedback. A benefit the paper draws from them for its own contribution follows the claimed_benefits rule.
- intended_consumers: the users or recipients the paper names for its own artifact or process, also when it names them only in the motivation or introduction. Users of CTI in general are not intended consumers of the instance.
- information_requirements and requirement_types: only what consumers need to know, i.e. information or intelligence needs that direct collection, analysis or use. Requirements on a platform, tool, format or exchange (privacy, interoperability, speed, machine readability) are no information requirements; code them as governance_conditions or barriers when the atoms name them as a condition or an obstacle. compliance_requirement is intelligence a consumer needs to meet a rule; legal or privacy conditions on sharing are governance_conditions (legal_privacy_constraints).
- Steps in which people work on CTI inside a tool or platform (check, correct, link, curate, approve or publish entries) are steps of the process: code the step (transformation_activities, transformation_modes), the actor and the relation (validates, updates, transforms, produces). Checking or curating is a creation step, not a decision; decisions_actions only when the step acts on the intelligence (share_further, prioritize, block). Publishing to other users of a platform or community is sharing.
- triggers and sharing_mechanisms: only the triggers and channels the atoms name for this process.
- Handing CTI or results to a system of the same organisation or pipeline (a monitoring or defensive system, a knowledge base, the next component) is usage: uses or consumes, with the usage_contexts and decisions_actions the atoms state; not shares, disseminates or a sharing mechanism. Dissemination to people or teams and transfer to other organisations or communities are sharing.
- Relation types follow the text. produces and transforms: the source creates or changes the artifact; an item held in a container or mentioned in a document is not produced by it. shares and disseminates: a transfer between two parties that the atoms describe. revokes: withdrawal of intelligence that was already shared; discarding a proposal or hiding or deleting an entry locally is updates or no relation. supports_decision, causes_action and produces_outcome end at a decision, action or effect that the atoms state, never at a goal. A relation whose source and target fit none of the roles above is not coded; such relations are removed during import.

""" + stated_only_rules(list(RQ2_CELL_GUARDED), ["unknown_or_unspecified"], RQ2_CLAIM_FIELDS) + value_citation_rules(RQ2_VALUE_CITED) + """
paper_level_process_summary
- contribution_modes and evaluation_scope are separate. Expert or user validation of the paper's own new artifact is evaluation_present=true with evaluation_scope=self_evaluation_of_proposed_artifact and the contribution mode proposes_new, not evaluates. evaluates is for a substantive evaluation of an existing CTI process, model or workflow, a comparative evaluation, or evaluation as an independent contribution.
- models_referenced: names of the process models, threat models, standards, platforms or algorithms the paper refers to.
""")

def arr(vals:list[str])->dict[str,Any]: return {"type":"array","items":{"type":"string","enum":vals}}
def sarr()->dict[str,Any]: return {"type":"array","items":{"type":"string"}}
def nstr()->dict[str,Any]: return {"type":["string","null"]}

PROCESS_INSTANCE_TYPES=["empirical_process_observation","conceptual_process_model","designed_workflow","standardized_exchange_process","platform_workflow","organizational_practice","barrier_or_governance_condition","other"]
PROCESS_SCOPES=["intra_organizational","inter_organizational","community_ecosystem","cross_sector","technical_system","socio_technical","unspecified"]
TRANSFORMATION_MODES=["collection","filtering_selection","normalization","enrichment","correlation","aggregation","validation_verification","analysis_interpretation","contextualization","prioritization_scoring","production_packaging","automation_or_ml_inference","human_analytic_judgment","human_ai_hybrid"]
RELATIONS=["directs","triggers","consumes","transforms","produces","shares","disseminates","exchanges","governs","constrains","uses","supports_decision","causes_action","produces_outcome","feeds_back_to","updates","validates","revokes","rescores"]
NODE_TYPES=["actor","activity","system","artifact","requirement","outcome","unspecified"]
# rc9 (D41): where the instance comes from; Phase 4 counts own_contribution in the process synthesis and lists the
# others apart (referenced works deduplicated by origin_reference). unclear: the atoms or the review cannot tell, or an
# invalid value; it is not counted as the paper's own process. Answers before rc9 carry no origin and count as before.
INSTANCE_ORIGINS=["own_contribution","referenced_work","background_description","unclear"]
FEEDBACK_SCOPES=["artifact_correction","model_or_tool_calibration","analyst_knowledge","requirements_or_planning","operational_tuning","governance_policy","unspecified","none"]
# Feedback scopes that change only a local artifact or tool, not the intelligence process
# (pilot 24: AZERG human corrections inside an extraction pipeline). Reported separately.
LOCAL_FEEDBACK_SCOPES={"artifact_correction","model_or_tool_calibration"}

# Roles per relation (rc4): (allowed source types, allowed target types). A relation whose
# types fit only the reversed orientation is turned round (direction_normalized).
_AGENT={"actor","activity","system"}
RELATION_ROLES: dict[str, tuple[set[str], set[str]]] = {
    "produces": (_AGENT, {"artifact"}), "transforms": (_AGENT, {"artifact"}),
    "consumes": (_AGENT, {"artifact"}), "uses": (_AGENT, {"artifact"}),
    "validates": (_AGENT, {"artifact", "outcome"}), "updates": (_AGENT, {"artifact"}),
    "revokes": (_AGENT, {"artifact"}), "rescores": (_AGENT, {"artifact"}),
    "supports_decision": ({"artifact", "activity"}, {"outcome"}), "causes_action": ({"artifact", "activity"}, {"outcome"}),
    "produces_outcome": ({"artifact", "activity"}, {"outcome"}),
}
# Information flow of a relation for path checks: "forward" = source -> target, "reverse" =
# target -> source (the artifact flows into the agent that consumes or uses it), "both" =
# either way (exchange between parties), None = no flow (governance, validation).
FLOW_DIRECTION={"produces":"forward","transforms":"forward","consumes":"reverse","uses":"reverse",
                "shares":"forward","disseminates":"forward","exchanges":"both","directs":"forward","triggers":"forward",
                "supports_decision":"forward","causes_action":"forward","produces_outcome":"forward",
                "feeds_back_to":"forward","updates":"forward","revokes":"forward","rescores":"forward","validates":None,
                "governs":None,"constrains":None}
CREATION_RELATIONS={"transforms","produces"}
SHARING_RELATIONS={"shares","disseminates","exchanges"}
USAGE_RELATIONS={"uses","supports_decision","causes_action","produces_outcome","consumes"}
RETURN_RELATIONS={"feeds_back_to","updates","validates","revokes","rescores"}
REQUIREMENT_TYPES=["priority_intelligence_requirement","strategic_requirement","operational_requirement","detection_requirement","incident_response_requirement","risk_requirement","compliance_requirement","consumer_requirement","unspecified_requirement"]


def schema()->dict[str,Any]:
    relation={"type":"object","additionalProperties":False,"properties":{"source":nstr(),"source_type":{"type":"string","enum":NODE_TYPES},"relation":{"type":"string","enum":RELATIONS},"target":nstr(),"target_type":{"type":"string","enum":NODE_TYPES},"evidence_atom_ids":sarr()},"required":["source","source_type","relation","target","target_type","evidence_atom_ids"]}
    inst={"type":"object","additionalProperties":False,"properties":{
        "id":{"type":"integer"},"instance_origin":{"type":"string","enum":INSTANCE_ORIGINS},"origin_reference":nstr(),"process_instance_type":{"type":"string","enum":PROCESS_INSTANCE_TYPES},"process_scope":{"type":"string","enum":PROCESS_SCOPES},"instance_description":nstr(),
        "triggers":arr(PHASE3_ENUMS["rq2_trigger"]),"input_sources":arr(PHASE3_ENUMS["rq2_input_source"]),"transformation_activities":arr(PHASE3_ENUMS["rq2_transformation_activity"]),"artifacts":arr(PHASE3_ENUMS["rq2_artifact"]),"actors":sarr(),"intended_consumers":sarr(),"information_requirements":sarr(),"requirement_types":arr(REQUIREMENT_TYPES),
        "sharing_mechanisms":arr(PHASE3_ENUMS["rq2_sharing_mechanism"]),"governance_conditions":arr(PHASE3_ENUMS["rq2_governance"]),"barriers":arr(PHASE3_ENUMS["rq2_barrier"]),
        "usage_contexts":arr(PHASE3_ENUMS["rq2_usage_context"]),"decisions_actions":arr(PHASE3_ENUMS["rq2_action"]),"outcomes":arr(PHASE3_ENUMS["rq2_outcome"]),"claimed_benefits":arr(PHASE3_ENUMS["rq2_outcome"]),
        "feedback_sources":arr(PHASE3_ENUMS["rq2_feedback_source"]),"feedback_mechanisms":arr(PHASE3_ENUMS["rq2_feedback_mechanism"]),"feedback_target":nstr(),"feedback_scope":{"type":"string","enum":FEEDBACK_SCOPES},
        "process_relations":{"type":"array","items":relation},"intelligence_transformation_claim":{"type":"string","enum":["explicit_transformation_to_intelligence","implicit_transformation_to_intelligence","cti_artifact_production_without_intelligence_claim","no_transformation_claim","unclear"]},
        "transformation_modes":{"type":"array","items":{"type":"string","enum":TRANSFORMATION_MODES}},
        "cti_link_evidence_atom_ids":sarr(),"evidence_atom_ids":sarr(),"cell_evidence":cell_evidence_schema(list(RQ2_CELL_GUARDED)),"value_atoms":value_atoms_schema(RQ2_VALUE_CITED),"confidence":{"type":"string","enum":PHASE3_ENUMS["confidence"]},"notes":nstr(),
    },"required":["id","instance_origin","origin_reference","process_instance_type","process_scope","instance_description","triggers","input_sources","transformation_activities","artifacts","actors","intended_consumers","information_requirements","requirement_types","sharing_mechanisms","governance_conditions","barriers","usage_contexts","decisions_actions","outcomes","claimed_benefits","feedback_sources","feedback_mechanisms","feedback_target","feedback_scope","process_relations","intelligence_transformation_claim","transformation_modes","cti_link_evidence_atom_ids","evidence_atom_ids","cell_evidence","value_atoms","confidence","notes"]}
    summary={"type":"object","additionalProperties":False,"properties":{
        "models_referenced":sarr(),
        "contribution_modes":arr(PHASE3_ENUMS["rq2_contribution"]),
        "evaluation_present":{"type":"boolean"},
        "evaluation_scope":{"type":"string","enum":PHASE3_ENUMS["rq2_evaluation_scope"]},
        "evaluation_object":nstr(),
        "evaluation_evidence_atom_ids":sarr(),
        "quality_dimensions":arr(PHASE3_ENUMS["rq2_quality_dimension"]),
        "quality_scope":arr(PHASE3_ENUMS["rq2_quality_scope"]),
        "confidence":{"type":"string","enum":PHASE3_ENUMS["confidence"]},"notes":nstr()
    },"required":["models_referenced","contribution_modes","evaluation_present","evaluation_scope","evaluation_object","evaluation_evidence_atom_ids","quality_dimensions","quality_scope","confidence","notes"]}
    return {"type":"object","additionalProperties":False,"properties":{"record_id":{"type":"string"},"paper_meta":{"type":"object","additionalProperties":False,"properties":{"paper_type":{"type":"string","enum":PHASE3_ENUMS["paper_type"]},"cti_centrality":{"type":"string","enum":PHASE3_ENUMS["cti_centrality"]}},"required":["paper_type","cti_centrality"]},"paper_level_process_summary":summary,"process_instances":{"type":"array","items":inst},"rq2_notes":nstr()},"required":["record_id","paper_meta","paper_level_process_summary","process_instances","rq2_notes"]}


def import_schema(request_schema:dict[str,Any])->dict[str,Any]:
    """Schema the import validates answers against. The request schema (strict) requires claimed_benefits;
    answers to requests sent before rc8 (A/B base run, second coder on rc7 requests) have no such field and
    are imported unchanged. A/B run 09.11.2026: all 6 Claude RQ2 answers to the rc7 requests were
    quarantined at import ("'claimed_benefits' is a required property").
    rc9 (D41): instance_origin/origin_reference are not required by this schema either; whether an answer
    must carry them is decided per record by the request it answers (origin_required, re-audit N01), and
    postprocess quarantines an answer to an rc9 request without them."""
    import copy
    sch=copy.deepcopy(request_schema)
    item=sch.get("schema",sch)["properties"]["process_instances"]["items"]
    item["required"]=[k for k in item["required"] if k not in {"claimed_benefits","instance_origin","origin_reference"}]
    return sch


ORIGIN_REQUIRED_FROM_RC=9  # D41 entered with prompt8_rc9


def origin_required(prompt_version:str|None)->bool:
    """Re-audit N01 (10.11.2026): does an answer to a request with this prompt version have to carry
    instance_origin? Decided by the request, not by whether the answer happens to have the field.
    A version from rc9 on: yes. An older version (rc8, rc7, rc4 ...): no, legacy (counted as before D41).
    No version known: yes (the import re-exports the requests with the current code, i.e. rc9)."""
    if not prompt_version:
        return True
    m=re.search(r"_rc(\d+)",str(prompt_version))
    return bool(m) and int(m.group(1))>=ORIGIN_REQUIRED_FROM_RC


def request_prompt_versions(requests_jsonl:str|Path|None)->dict[str,str|None]:
    """custom_id -> prompt version of the request that was sent (from prompt_cache_key "ctipedia:<version>").
    A request line without prompt_cache_key comes from a code version before that key existed (legacy)."""
    import json
    out:dict[str,str|None]={}
    if not requests_jsonl or not Path(requests_jsonl).exists():
        return out
    with Path(requests_jsonl).open("r",encoding="utf-8-sig") as f:
        for line in f:
            if not line.strip():
                continue
            data=json.loads(line)
            cid=str(data.get("custom_id") or "")
            key=str((data.get("body") or {}).get("prompt_cache_key") or "")
            out[cid]=key.split(":",1)[1] if key.startswith("ctipedia:") else (key or "legacy_without_prompt_cache_key")
    return out


def annotate_request_provenance(prepared:list[dict[str,Any]],versions:dict[str,str|None],current_version:str,fixed_version:str|None=None)->dict[str,int]:
    """Writes onto every prepared record which request it answers (re-audit N01): rq2_request_prompt_version and
    rq2_instance_origin_required. fixed_version (CLI) wins; else the request file; else the current version."""
    counts={"origin_required":0,"legacy":0}
    for row in prepared:
        rid=str(row.get("record_id"))
        ver=fixed_version or versions.get(f"rq2:{rid}") or versions.get(rid) or current_version
        row["rq2_request_prompt_version"]=ver
        row["rq2_instance_origin_required"]=origin_required(ver)
        counts["origin_required" if row["rq2_instance_origin_required"] else "legacy"]+=1
    return counts


def build_user_prompt(record:dict[str,Any],packet:str)->str:
    """The user message is the packet itself: record_id, title and the RQ2 atoms."""
    del record
    return packet


def _clean(values:list[Any])->list[str]:
    out=[]
    for v in values or []:
        s=str(v)
        if s and s not in out: out.append(s)
    if len(out)>1:
        out=[x for x in out if x!="unknown_or_unspecified"]
    return out


def _has_relation(item:dict[str,Any],rels:set[str])->bool:
    return any(str(r.get("relation")) in rels and r.get("source") and r.get("target") for r in item.get("process_relations") or [])


def _derive_domains(item:dict[str,Any])->list[str]:
    creation=bool(item.get("transformation_activities") or _has_relation(item,{"transforms","produces"}))
    sharing=bool(item.get("sharing_mechanisms") or _has_relation(item,{"shares","disseminates","exchanges"}))
    usage=bool(item.get("usage_contexts") or item.get("decisions_actions") or item.get("outcomes") or _has_relation(item,{"uses","supports_decision","causes_action","produces_outcome"}))
    # 01.12.2026 (full run, 3 RQ2 records quarantined): the feedback domain needs strict feedback, so it counts the same
    # returning relations as _feedback_status - feeds_back_to from an artifact to a system or actor is forward delivery
    # (rc4, D14) and no longer makes a domain whose status is only partial (the model validator rejected that record).
    feedback=bool(item.get("feedback_sources") and item.get("feedback_mechanisms") and str(item.get("feedback_target") or "").strip() and _feedback_relations(item))
    governance=bool(item.get("governance_conditions") or item.get("barriers"))
    return (["creation"] if creation else [])+(["sharing"] if sharing else [])+(["usage"] if usage else [])+(["feedback"] if feedback else [])+(["governance_barrier"] if governance else [])


def _pathway(domains:list[str])->str:
    d=set(domains)-{"governance_barrier","feedback"}
    mapping={
        frozenset({"creation"}):"creation_only",
        frozenset({"sharing"}):"sharing_only",
        frozenset({"usage"}):"usage_only",
        frozenset({"creation","sharing"}):"creation_sharing",
        frozenset({"sharing","usage"}):"sharing_usage",
        frozenset({"creation","usage"}):"creation_usage",
    }
    return mapping.get(frozenset(d),"partial_or_other")


def _completeness(domains:list[str])->str:
    d=set(domains)
    if {"creation","sharing","usage","feedback"}<=d:return "creation_sharing_usage_feedback"
    if {"creation","sharing","usage"}<=d:return "creation_sharing_usage"
    if {"creation","sharing"}<=d:return "creation_sharing"
    if {"sharing","usage"}<=d:return "sharing_usage"
    if {"creation","usage"}<=d:return "creation_usage"
    if "creation" in d:return "creation_only"
    if "sharing" in d:return "sharing_only"
    if "usage" in d:return "usage_only"
    return "partial_or_unclear"


def _node(value: Any) -> str:
    return str(value or "").strip().casefold()


def normalize_relation(rel: dict[str, Any]) -> list[str]:
    """Turn a relation round when its node types fit only the reversed roles (rc4).
    Returns log entries. Relations without types (pre-rc4 responses) stay as they are."""
    log: list[str] = []
    kind = str(rel.get("relation") or "")
    st, tt = str(rel.get("source_type") or "unspecified"), str(rel.get("target_type") or "unspecified")
    roles = RELATION_ROLES.get(kind)
    if roles and "unspecified" not in {st, tt}:
        src_ok, tgt_ok = st in roles[0], tt in roles[1]
        rev_ok = tt in roles[0] and st in roles[1]
        if not (src_ok and tgt_ok) and rev_ok:
            rel["source"], rel["target"] = rel.get("target"), rel.get("source")
            rel["source_type"], rel["target_type"] = tt, st
            rel["direction_normalized"] = True
            log.append(f"direction_normalized:{kind}:{rel.get('target')}->{rel.get('source')}")
        elif not (src_ok and tgt_ok):
            rel["role_mismatch"] = True
            log.append(f"role_mismatch:{kind}:{st}->{tt}")
    if kind == "feeds_back_to" and st == "artifact" and tt in {"system", "actor"}:
        # delivery of CTI to a consumer or defensive system is forward use (rc4, 06628/04963)
        rel["forward_delivery_not_feedback"] = True
        log.append(f"forward_delivery_not_feedback:{rel.get('source')}->{rel.get('target')}")
    return log


def _relations(item: dict[str, Any], kinds: set[str]) -> list[dict[str, Any]]:
    out = []
    for rel in item.get("process_relations") or []:
        if str(rel.get("relation")) in kinds and rel.get("source") and rel.get("target"):
            out.append(rel)
    return out


def _relation_nodes(item: dict[str, Any], relations: set[str]) -> list[tuple[str, str]]:
    return [(_node(r["source"]), _node(r["target"])) for r in _relations(item, relations)]


def _connected(left: list[tuple[str, str]], right: list[tuple[str, str]]) -> bool:
    left_nodes={n for edge in left for n in edge}
    right_nodes={n for edge in right for n in edge}
    return bool(left_nodes & right_nodes)


def _flow_graph(item: dict[str, Any]) -> dict[str, set[str]]:
    graph: dict[str, set[str]] = {}
    for rel in item.get("process_relations") or []:
        if not rel.get("source") or not rel.get("target"):
            continue
        a, b = _node(rel["source"]), _node(rel["target"])
        flow = FLOW_DIRECTION.get(str(rel.get("relation")))
        if rel.get("forward_delivery_not_feedback"):
            flow = "forward"
        if flow in {"forward", "both"}:
            graph.setdefault(a, set()).add(b)
        if flow in {"reverse", "both"}:
            graph.setdefault(b, set()).add(a)
    return graph


def _reachable(graph: dict[str, set[str]], start: str) -> set[str]:
    seen = {start}; stack = [start]
    while stack:
        for nxt in graph.get(stack.pop(), ()):
            if nxt not in seen:
                seen.add(nxt); stack.append(nxt)
    return seen


def _verify_integrated_pathway(item: dict[str, Any]) -> bool:
    """Creation -> sharing -> usage on the directed information flow (rc4).

    Before rc4 any shared node name between a creation, a sharing and a usage relation was
    enough, whatever the direction. Now the artifact a creation relation produces (its
    target) must reach a node of a sharing relation along the information flow, and from the
    sharing relation's target (the recipient, or the shared artifact) a node of a usage
    relation must be reachable. Flow edges: produces/transforms source -> target,
    consumes/uses artifact -> agent, shares/disseminates/exchanges both ways.
    """
    creation=_relations(item,CREATION_RELATIONS)
    sharing=_relations(item,SHARING_RELATIONS)
    usage=_relations(item,USAGE_RELATIONS)
    if not (creation and sharing and usage):
        return False
    graph=_flow_graph(item)
    usage_nodes=[{_node(u["source"]), _node(u["target"])} for u in usage]
    artifacts={_node(r["target"]) for r in _relations(item, CREATION_RELATIONS)}
    artifacts|={_node(r[k]) for r in item.get("process_relations") or [] for k, t in (("source","source_type"),("target","target_type")) if r.get(k) and r.get(t) == "artifact"}
    for c in creation:
        reach=_reachable(graph, _node(c["target"]))
        for sh in sharing:
            ends={_node(sh["source"]), _node(sh["target"])}
            if not (ends & reach):
                continue
            # what travels on: the recipient, and the shared artifact when the relation names it
            start={_node(sh["target"])} | ({_node(sh["source"])} & artifacts)
            reach2=set().union(*(_reachable(graph, n) for n in start))
            if any(nodes & reach2 for nodes in usage_nodes):
                return True
    return False


def _feedback_relations(item: dict[str, Any]) -> list[dict[str, Any]]:
    return [r for r in _relations(item, RETURN_RELATIONS) if not r.get("forward_delivery_not_feedback")]


def _feedback_coherent(item: dict[str, Any]) -> bool:
    """A returning relation whose target is the coded feedback_target (rc4): source,
    mechanism, target and relation describe one return flow, not unrelated fields."""
    target = _node(item.get("feedback_target"))
    if not target:
        return False
    for rel in _feedback_relations(item):
        t = _node(rel.get("target"))
        if t and (t == target or t in target or target in t):
            return True
    return False


def _feedback_status(item: dict[str, Any]) -> str:
    """strict: source, mechanism, target and a returning relation that is not forward delivery
    (rc4: IoCs fed into a firewall or SIEM no longer count as a returning relation)."""
    source=bool(item.get("feedback_sources"))
    mechanism=bool(item.get("feedback_mechanisms"))
    target=bool(str(item.get("feedback_target") or "").strip())
    relation=bool(_feedback_relations(item))
    components=sum([source,mechanism,target])
    if source and mechanism and target and relation:
        return "strict"
    if components >= 2:
        return "partial"
    if components >= 1 or relation:
        return "mention_only"
    return "absent"


def _verify_learning_loop(item: dict[str, Any]) -> bool:
    """A learning loop is strict feedback whose return relation leads back into a verified
    integrated Create-Share-Use pathway of the same instance (rc3), checked on the directed
    information flow (rc4): the feedback target must be a node from which the pathway's
    sharing or usage can be reached again.
    """
    if not _verify_integrated_pathway(item) or _feedback_status(item) != "strict":
        return False
    graph=_flow_graph(item)
    forward_nodes={n for r in _relations(item, CREATION_RELATIONS | SHARING_RELATIONS | USAGE_RELATIONS) for n in (_node(r["source"]), _node(r["target"]))}
    for rel in _feedback_relations(item):
        if _reachable(graph, _node(rel["target"])) & forward_nodes:
            return True
    return False


def relation_integrity(item: dict[str, Any]) -> str:
    """COMPLETE: every relation has both ends and atom IDs and every domain present has a
    relation of its kind; PARTIAL otherwise; MISSING without relations (rc4; before COMPLETE
    meant only "at least one relation")."""
    rels = item.get("process_relations") or []
    if not rels:
        return "MISSING"
    if any(not r.get("source") or not r.get("target") or not r.get("evidence_atom_ids") for r in rels):
        return "PARTIAL"
    kinds = {str(r.get("relation")) for r in rels}
    need = {"creation": CREATION_RELATIONS, "sharing": SHARING_RELATIONS, "usage": USAGE_RELATIONS, "feedback": RETURN_RELATIONS}
    for domain in item.get("domains_present") or []:
        if domain in need and not (kinds & need[domain]):
            return "PARTIAL"
    return "COMPLETE"


def _classify_models(values: list[str]) -> dict[str, list[str]]:
    """Sort models_referenced into groups; the word lists live in term_lists.json."""
    ordered, fallback = model_reference_groups()
    groups={name:[] for name,_ in ordered}
    groups.setdefault(fallback, [])
    for raw in values or []:
        value=str(raw)
        key=next((name for name,terms in ordered if contains_any(value, terms)), fallback)
        if value not in groups[key]: groups[key].append(value)
    return groups


def postprocess(result:dict[str,Any],base:dict[str,Any])->dict[str,Any]:
    cleaned=[]
    audit_only=[]
    list_fields=["triggers","input_sources","transformation_activities","artifacts","actors","intended_consumers","information_requirements","requirement_types","sharing_mechanisms","governance_conditions","barriers","usage_contexts","decisions_actions","outcomes","claimed_benefits","feedback_sources","feedback_mechanisms","transformation_modes"]
    # Re-audit N01: at import the prepared record (base) says whether the request it answers is an rc9 request;
    # in the review re-run (base empty) the imported record itself carries the flag.
    origin_required_import=bool((base or {}).get("rq2_instance_origin_required"))
    origin_required_record=origin_required_import or bool(result.get("rq2_instance_origin_required"))
    for item in result.get("process_instances") or []:
        # rc9 (D41): origin of the instance; an invalid value (e.g. a review edit) -> unclear (not counted as own).
        # Answers to requests before rc9 have no such field and stay as they were (legacy, counted as before).
        missing=[k for k in ("instance_origin","origin_reference") if k not in item]
        if missing and origin_required_import:
            raise ValueError(f"D41 (re-audit N01): answer to an rc9 request ({(base or {}).get('rq2_request_prompt_version')}) "
                             f"without {', '.join(missing)} in process instance {item.get('id')}; quarantined, never counted as own")
        if "instance_origin" not in item and origin_required_record:
            item["instance_origin"]="unclear"  # review re-run of an rc9 record: a removed origin is not own
        if "instance_origin" in item:
            origin=str(item.get("instance_origin") or "").strip()
            item["instance_origin"]=origin if origin in INSTANCE_ORIGINS else "unclear"
            ref=item.get("origin_reference")
            item["origin_reference"]=(str(ref).strip() or None) if ref not in (None,"") else None
        # claimed_benefits exists from rc8 on; older responses stay as they were (no empty field added)
        for f in list_fields:
            if f=="claimed_benefits" and f not in item: continue
            item[f]=_clean(item.get(f) or [])
        if not item.get("cti_link_evidence_atom_ids"):
            continue
        auto=enforce_cell_evidence(item, RQ2_CELL_GUARDED)
        relation_log=[]
        for rel in item.get("process_relations") or []:
            relation_log.extend(normalize_relation(rel))
        item["relation_normalization_log"]=relation_log
        # rc7: a relation whose node types fit neither orientation of its role (D13) is removed from
        # the counted graph; it stays visible in relations_removed_by_rule and can be restored in
        # review by correcting the types (MODIFY process_relations). Pilot 24: 33 such relations,
        # the reviewer excluded 28 and re-typed 5.
        mismatched=[r for r in item.get("process_relations") or [] if r.get("role_mismatch")]
        if mismatched and "cell_evidence" in item:  # rc7 responses only; legacy data keep the flag
            item["process_relations"]=[r for r in item.get("process_relations") or [] if not r.get("role_mismatch")]
            removed_before=[x for x in item.get("relations_removed_by_rule") or [] if isinstance(x,dict)]
            item["relations_removed_by_rule"]=removed_before+[{**r,"removed_by_rule":"D13_role_mismatch"} for r in mismatched]
            auto.append({"rule":"D13_role_mismatch","removed_relations":[f"{r.get('source')} {r.get('relation')} {r.get('target')} ({r.get('source_type')}->{r.get('target_type')})" for r in mismatched]})
        record_auto_corrections(item, auto)
        domains=_derive_domains(item)
        # Input/artifact-only candidates are retained in an audit ledger but are
        # not admitted as deep RQ2 process instances.
        if not (set(domains)&{"creation","sharing","usage","feedback"}):
            audit_path = "input_only" if (item.get("triggers") or item.get("input_sources") or item.get("artifacts")) else "partial_or_other"
            audit_only.append({
                "id": item.get("id"), "pathway_type": audit_path,
                "instance_origin": item.get("instance_origin"), "origin_reference": item.get("origin_reference"),
                "process_instance_type": item.get("process_instance_type"),
                "instance_description": item.get("instance_description"),
                "cti_link_evidence_atom_ids": item.get("cti_link_evidence_atom_ids") or [],
                "evidence_atom_ids": item.get("evidence_atom_ids") or [],
                "evidence_quote": item.get("evidence_quote"),
                "audit_reason": "insufficient_deep_rq2_process_substance",
            })
            continue
        feedback_status=_feedback_status(item)
        # v4 preserves partial/mention-only feedback evidence. Only strict feedback
        # enters the feedback domain or can establish a learning loop.
        item["feedback_status"]=feedback_status
        structural=[]
        checks=[("input","input_sources"),("activity","transformation_activities"),("artifact","artifacts"),("mechanism","sharing_mechanisms"),("governance","governance_conditions"),("barrier","barriers"),("outcome","outcomes")]
        if item.get("triggers") or item.get("information_requirements") or item.get("requirement_types"):
            structural.append("trigger")
        if item.get("actors") or item.get("intended_consumers"):
            structural.append("actor")
        for label,f in checks:
            if item.get(f):structural.append(label)
        if feedback_status!="absent":structural.append("feedback")
        integrated=_verify_integrated_pathway(item)
        loop=_verify_learning_loop(item)
        pathway="learning_loop_verified" if loop else "integrated_csu_verified" if integrated else _pathway(domains)
        if set(domains) >= {"creation","sharing","usage"} and not integrated:
            pathway="co_present_csu_unlinked"
        scope=str(item.get("feedback_scope") or ("unspecified" if feedback_status!="absent" else "none"))
        if feedback_status=="absent":
            scope="none"
        item["feedback_scope"]=scope
        item["domains_present"]=domains;item["structural_elements_present"]=structural;item["pathway_type"]=pathway;item["process_completeness"]=_completeness(domains)
        item["integrated_pathway_verified"]=integrated;item["learning_loop_verified"]=loop;item["learning_loop_present"]=loop
        # rc4: three separate results - integrated pathway, feedback (with scope), both in one process
        item["learning_loop_scope_class"]=("local_correction" if scope in LOCAL_FEEDBACK_SCOPES else "process_level") if loop else None
        item["relation_integrity_status"]=relation_integrity(item)
        item["feedback_target_matches_relation"]=_feedback_coherent(item) if feedback_status!="absent" else None
        flag_uncited_values(item, RQ2_VALUE_CITED)  # rc7 (D33): soft, values stay
        cleaned.append(item)
    for i,item in enumerate(cleaned,1):item["id"]=i;item["process_instance_id"]=f"{result.get('record_id')}:P{i:03d}"
    result["process_instances"]=cleaned
    # The review apply runs postprocess again on the reviewed process_instances, which no longer contain the
    # audit-only candidates of the import. A/B run 07.11.2026: gate 23 dropped them. Earlier entries are kept;
    # a candidate that is audit-only again (same description and CTI link atoms) is not added twice.
    def _audit_key(x:dict[str,Any])->tuple[str,tuple[str,...]]:
        return (str(x.get("instance_description") or ""), tuple(sorted(str(a) for a in x.get("cti_link_evidence_atom_ids") or [])))
    prior=[x for x in result.get("rq2_audit_only_instances") or [] if isinstance(x,dict)]
    seen={_audit_key(x) for x in prior}
    result["rq2_audit_only_instances"]=prior+[x for x in audit_only if _audit_key(x) not in seen]
    summary=result.get("paper_level_process_summary") or {}
    modes=_clean(summary.get("contribution_modes") or [])
    scope=str(summary.get("evaluation_scope") or "none")
    evaluation_present=bool(summary.get("evaluation_present"))
    if scope=="self_evaluation_of_proposed_artifact" and "evaluates" in modes:
        modes=[x for x in modes if x!="evaluates"]
        if "proposes_new" not in modes:
            modes.append("proposes_new")
        note=str(summary.get("notes") or "").strip()
        guard="Self-evaluation of the paper's own proposed artifact was not coded as an independent CTI-evaluation contribution."
        summary["notes"]=(note+" "+guard).strip()
    if not evaluation_present:
        summary["evaluation_scope"]="none"
        summary["evaluation_object"]=None
        summary["evaluation_evidence_atom_ids"]=[]
    summary["contribution_modes"]=modes
    phases=[]
    for d in ["creation","sharing","usage","feedback"]:
        if any(d in x.get("domains_present",[]) for x in cleaned):phases.append(d)
    summary.update({"phases_described":phases,"process_completeness":_completeness(phases),"learning_loop_present":any(x.get("learning_loop_verified") for x in cleaned),"integrated_pathway_present":any(x.get("integrated_pathway_verified") for x in cleaned),
        "process_level_learning_loop_present":any(x.get("learning_loop_scope_class")=="process_level" for x in cleaned),
        "feedback_scopes":sorted({str(x.get("feedback_scope")) for x in cleaned if x.get("feedback_scope") not in {None,"none"}}),"process_instance_count":len(cleaned),"structural_element_counts":{k:sum(k in x.get("structural_elements_present",[]) for x in cleaned) for k in ["trigger","input","activity","artifact","actor","mechanism","governance","barrier","outcome","feedback"]}})
    if any("claimed_benefits" in x for x in cleaned):  # rc8 (D34): paper-level union, kept apart from outcomes
        summary["claimed_benefits"]=sorted({str(v) for x in cleaned for v in x.get("claimed_benefits") or [] if str(v)!="unknown_or_unspecified"})
    summary.update(_classify_models(summary.get("models_referenced") or []))
    # rc9 (D41): how many instances are the paper's own process, a referenced work or background
    if any("instance_origin" in x for x in cleaned):
        summary["instances_by_origin"]={o:sum(1 for x in cleaned if x.get("instance_origin")==o) for o in INSTANCE_ORIGINS}
        # re-audit (10.11.2026): process_instance_count/phases_described count every instance (raw); the
        # synthesis counts own processes only - both denominators side by side
        own=[x for x in cleaned if x.get("instance_origin")=="own_contribution"]
        summary["own_process_instance_count"]=len(own)
        summary["phases_described_own"]=[d for d in ["creation","sharing","usage","feedback"] if any(d in x.get("domains_present",[]) for x in own)]
    if not cleaned:
        summary["contribution_modes"]=["none"]
    elif not summary.get("contribution_modes"):
        summary["contribution_modes"]=["none"]
    explicit_process_models=summary.get("process_models") or []
    named_type=next((name for name,terms in process_model_types() if any(contains_any(x,terms) for x in explicit_process_models)),None)
    summary["process_model_type"]=named_type or ("implicit" if phases else "none")
    result["paper_level_process_summary"]=summary
    return result


def flat_rows(results:list[dict[str,Any]])->list[dict[str,Any]]:
    return [{"record_id":r.get("record_id"),"title":r.get("title"),"year":r.get("year"),"doi":r.get("doi"),**i} for r in results for i in r.get("process_instances") or []]


def main()->None:
    ap=argparse.ArgumentParser(description="Phase 3 RQ2: atom-bound CTI intelligence-production process extraction")
    ap.add_argument("--phase2-master",required=True);ap.add_argument("--evidence-atoms-jsonl",required=True);ap.add_argument("-o","--output-dir",default="phase3_rq2_out")
    ap.add_argument("--mode",choices=["export","api","import-responses"],default="export");ap.add_argument("--responses-dir");ap.add_argument("--responses-jsonl")
    ap.add_argument("--model",default="gpt-5.6-terra");ap.add_argument("--service-tier",choices=["auto","flex"],default="auto");ap.add_argument("--sleep",type=float,default=0.0);ap.add_argument("--write-batch-jsonl",action="store_true")
    ap.add_argument("--max-atoms",type=int,default=130);ap.add_argument("--max-atom-chars",type=int,default=1000);ap.add_argument("--max-output-tokens",type=int,default=12000)
    ap.add_argument("--no-value-citations",action="store_true",help="rc7 without D33 value_atoms (A/B variant D; runner: CTIPEDIA_VALUE_CITATIONS=0)")
    ap.add_argument("--requests-jsonl",help="re-audit N01: batch request file the answers belong to (default: phase3_rq2_openai_batch.jsonl in the output folder); "
                    "its prompt version decides whether instance_origin is required")
    ap.add_argument("--request-prompt-version",help="re-audit N01: prompt version of the requests, when no request file exists "
                    "(e.g. phase3_rq2_process_instances_v4_prompt7_rc8 for answers to rc8 requests: legacy import without D41)")
    args=ap.parse_args();out=ensure_dir(args.output_dir);records=filter_phase2_records(load_jsonl(args.phase2_master),"rq2");atoms=load_atoms_jsonl(args.evidence_atoms_jsonl)
    system_prompt,sch,prompt_version=SYSTEM_PROMPT,schema(),PROMPT_VERSION
    if args.no_value_citations:  # rc7 without D33 (A/B variant D; runner: CTIPEDIA_VALUE_CITATIONS=0)
        system_prompt,sch,prompt_version=variant_without_value_citations(SYSTEM_PROMPT,schema(),PROMPT_VERSION,RQ2_VALUE_CITED,"process_instances")
    entries=export_requests_common(records=records,output_dir=out,atoms_by_record=atoms,track="rq2",system_prompt=system_prompt,user_builder=build_user_prompt,schema_name="phase3_rq2_response",schema=sch,model=args.model,service_tier=args.service_tier,prompt_version=prompt_version,max_output_tokens=args.max_output_tokens,max_atoms=args.max_atoms,max_atom_chars=args.max_atom_chars)
    if args.write_batch_jsonl:build_batch_jsonl(entries,out/"phase3_rq2_openai_batch.jsonl")
    if args.mode=="export":return
    prepared=load_jsonl(out/"phase3_rq2_prepared_records.jsonl")
    if args.mode=="api":  # the requests are the ones just built
        provenance=annotate_request_provenance(prepared,{},prompt_version)
    else:
        req_file=Path(args.requests_jsonl) if args.requests_jsonl else out/"phase3_rq2_openai_batch.jsonl"
        if args.requests_jsonl and not req_file.exists():
            raise SystemExit(f"--requests-jsonl not found: {req_file}")
        provenance=annotate_request_provenance(prepared,request_prompt_versions(req_file),prompt_version,args.request_prompt_version)
    print(f"RQ2 request provenance (re-audit N01): {provenance['origin_required']} record(s) with D41 instance_origin required, "
          f"{provenance['legacy']} legacy record(s) (requests before rc9)")
    results=api_mode_common(records=prepared,output_dir=out,entries=entries,track="rq2",sleep_s=args.sleep,schema=sch,postprocessor=postprocess,pydantic_model=Phase3RQ2Response) if args.mode=="api" else import_responses_common(records=prepared,output_dir=out,track="rq2",responses_jsonl=args.responses_jsonl,responses_dir=args.responses_dir or out/"raw_api_responses",schema=import_schema(sch),postprocessor=postprocess,pydantic_model=Phase3RQ2Response)
    save_jsonl(out/"phase3_rq2_process_master.jsonl",results)
    write_xlsx(flat_rows(results),out/"phase3_rq2_process_instances.xlsx",[(k,k) for k in ["record_id","title","year","doi","process_instance_id","instance_origin","origin_reference","process_instance_type","process_scope","domains_present","pathway_type","integrated_pathway_verified","learning_loop_verified","feedback_status","process_completeness","intelligence_transformation_claim","transformation_modes","structural_elements_present","triggers","input_sources","transformation_activities","artifacts","actors","intended_consumers","information_requirements","requirement_types","sharing_mechanisms","governance_conditions","barriers","usage_contexts","decisions_actions","outcomes","claimed_benefits","feedback_sources","feedback_mechanisms","feedback_target","feedback_scope","learning_loop_scope_class","relation_integrity_status","relation_normalization_log","process_relations","cti_link_evidence_atom_ids","evidence_atom_ids","evidence_quote","confidence","notes"]],sheet_name="rq2_instances")
    write_review_artifacts(results,out,step_id="phase3_rq2_extraction",next_step="phase3_merged_master")
if __name__=="__main__":main()
