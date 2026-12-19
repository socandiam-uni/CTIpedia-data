#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from pipeline_contracts import is_analytic_record, own_processes, validate_phase2_contract
from slr_core import load_jsonl, save_jsonl, write_xlsx
from slr_models import CrossRQBridgeInstance
from slr_review import review_allows_continue, write_review_artifacts


def atom_ids(instance: dict[str, Any]) -> set[str]:
    return {str(x) for x in instance.get("evidence_atom_ids") or [] if x}


def instance_id(instance: dict[str, Any], fallback: str) -> str:
    return str(
        instance.get("definition_instance_id")
        or instance.get("process_instance_id")
        or instance.get("field_evolution_instance_id")
        or instance.get("instance_id")
        or fallback
    )


def relation_values(instance: dict[str, Any], key: str) -> set[str]:
    return {str(x) for x in instance.get(key) or []} - {"no_relation", "unclear", "none"}


# rc4 (pilot-24 review F32/F33): evidence strength, target level and provenance of each bridge.
#   shared_atom          - one passage supports both instances (direct evidence)
#   model_coded_relation - an RQ3 instance carries a relation code (the model's coding, not direct)
#   rule_derived         - a documented deterministic rule (e.g. explicit A6 process link)
EVIDENCE_STRENGTH = {"shared_atom_bridge": "shared_atom", "coded_relation_bridge": "model_coded_relation",
                     "deterministically_inferred_bridge": "rule_derived"}


def make_bridge(
    *, record_id: str, bridge_type: str, source_ids: list[str], target_ids: list[str],
    relation: str, evidence_type: str, direct_evidence: set[str],
    supporting_evidence: set[str], inference_rule: str | None, sequence: int,
    provenance: dict[str, Any] | None = None,
) -> dict[str, Any]:
    strength = EVIDENCE_STRENGTH[evidence_type]
    direct = sorted(direct_evidence) if strength == "shared_atom" else []
    supporting = sorted(supporting_evidence | direct_evidence)
    evidence = direct if direct else supporting
    obj = {
        "bridge_id": f"{record_id}:BR{sequence:03d}",
        "record_id": record_id,
        "bridge_type": bridge_type,
        "source_instance_ids": source_ids,
        "target_instance_ids": target_ids,
        "target_level": "construct" if any(str(t).endswith("_CONSTRUCT") for t in target_ids) else "instance",
        "relation": relation,
        "bridge_evidence_type": evidence_type,
        "evidence_strength": strength,
        "is_direct_evidence": strength == "shared_atom",
        "direct_evidence_atom_ids": direct,
        "supporting_evidence_atom_ids": supporting,
        "evidence_atom_ids": evidence,
        # record-qualified atom references for global counts (rc4, F40)
        "evidence_atom_refs": [f"{record_id}#{a}" for a in evidence],
        "inference_rule": inference_rule,
        **(provenance or {}),
    }
    return CrossRQBridgeInstance.model_validate(obj).model_dump(mode="json")


def rq3_provenance(evolution: dict[str, Any]) -> dict[str, Any]:
    temporal = str(evolution.get("temporal_orientation") or "unspecified")
    return {
        "rq3_evidence_level": evolution.get("evidence_level"),
        "rq3_field_claim_kind": evolution.get("field_claim_kind"),
        "rq3_evidence_role": evolution.get("evidence_role"),
        "rq3_temporal_orientation": temporal,
        "claim_status": "proposed_or_future" if temporal == "predictive_future" else "stated",
    }


def rq3_relation_text(evolution: dict[str, Any], target: str, codes: set[str]) -> str:
    """Wording bound to what the RQ3 instance is (rc4): a paper contribution relates to a
    construct; only an explicit field claim speaks of the field; a future proposal is a proposal."""
    level = evolution.get("evidence_level")
    temporal = str(evolution.get("temporal_orientation") or "")
    subject = ("proposed future work" if temporal == "predictive_future"
               else "field claim" if level == "EXPLICIT_FIELD_CLAIM" else "paper contribution")
    return f"{subject} coded as related to the {target} (RQ3 codes: {','.join(sorted(codes))})"


def _cell_support(definition: dict[str, Any], atoms: set[str]) -> list[str]:
    """Support statuses of the RQ1 cells whose evidence uses one of these atoms."""
    out = set()
    for cell in definition.get("cell_evidence") or []:
        if isinstance(cell, dict) and set(map(str, cell.get("evidence_atom_ids") or [])) & atoms:
            out.add(str(cell.get("support_status")))
    return sorted(out)


def build(row: dict[str, Any]) -> list[dict[str, Any]]:
    """Build only evidence-linked or construct-level bridges.

    No all-pairs bridge is created. Pair-level bridges require a shared evidence
    atom. Coded RQ3 relations target one record-level construct, because the RQ3
    evidence supports a relation to the RQ1/RQ2 construct but does not identify
    every individual definition/process instance in the paper.
    """
    record_id = str(row.get("record_id"))
    definitions = row.get("rq1_definition_instances") or []
    # rc4 (F33): lineage and boundary instances are RQ1 sources as well (00030 kept two of each
    # after its A1 route was removed and got no RQ1 bridge)
    rq1_context = [(x, "lineage") for x in row.get("rq1_intelligence_lineage_instances") or []] + \
                  [(x, "boundary") for x in row.get("rq1_boundary_concept_instances") or []]
    processes = own_processes(row)  # rc9 (D41): no bridge to a referenced or background process
    evolutions = row.get("rq3_field_evolution_instances") or []
    bridges: list[dict[str, Any]] = []
    sequence = 1

    # Direct RQ1–RQ2 instance relations require shared evidence.
    for di, definition in enumerate(definitions, 1):
        did = instance_id(definition, f"{record_id}:D{di:03d}")
        matched = False
        for pi, process in enumerate(processes, 1):
            shared = atom_ids(definition) & atom_ids(process)
            if not shared:
                continue
            matched = True
            pid = instance_id(process, f"{record_id}:P{pi:03d}")
            bridges.append(make_bridge(
                record_id=record_id, bridge_type="rq1_rq2", source_ids=[did], target_ids=[pid],
                relation="definition and process instance are supported by the same CTI evidence atom",
                evidence_type="shared_atom_bridge", direct_evidence=shared,
                supporting_evidence=atom_ids(definition) | atom_ids(process), inference_rule=None,
                sequence=sequence,
                provenance={"rq1_source_kind": "definition", "rq1_support_status_of_shared_atoms": _cell_support(definition, shared)},
            ))
            sequence += 1
        # A definition can explicitly contain a process link without identifying a
        # particular extracted process instance. Represent this once at construct level.
        if not matched and definition.get("A6_process_link") and atom_ids(definition) and processes:
            bridges.append(make_bridge(
                record_id=record_id, bridge_type="rq1_rq2", source_ids=[did],
                target_ids=[f"{record_id}:RQ2_PROCESS_CONSTRUCT"],
                relation="definition explicitly locates CTI in an intelligence-production process",
                evidence_type="deterministically_inferred_bridge", direct_evidence=set(),
                supporting_evidence=atom_ids(definition),
                inference_rule="rq1_definition_has_explicit_A6_process_link",
                sequence=sequence,
            ))
            sequence += 1

    # RQ1 lineage/boundary <-> RQ2 or RQ3 instances that share an evidence atom (rc4).
    for ci, (ctx, kind) in enumerate(rq1_context, 1):
        cid = instance_id(ctx, f"{record_id}:{kind[0].upper()}{ci:03d}")
        for targets, btype, prefix in ((processes, "rq1_rq2", "P"), (evolutions, "rq1_rq3", "E")):
            for ti, target in enumerate(targets, 1):
                shared = atom_ids(ctx) & atom_ids(target)
                if not shared:
                    continue
                bridges.append(make_bridge(
                    record_id=record_id, bridge_type=btype, source_ids=[cid],
                    target_ids=[instance_id(target, f"{record_id}:{prefix}{ti:03d}")],
                    relation=f"RQ1 {kind} instance and {'process' if prefix == 'P' else 'field evolution'} instance are supported by the same evidence atom",
                    evidence_type="shared_atom_bridge", direct_evidence=shared,
                    supporting_evidence=atom_ids(ctx) | atom_ids(target), inference_rule=None, sequence=sequence,
                    provenance={"rq1_source_kind": kind, **(rq3_provenance(target) if prefix == "E" else {})},
                ))
                sequence += 1

    # RQ3 relation codes are evidence for a construct-level relation, not a license
    # to connect the evolution instance to every RQ1/RQ2 instance. rc4: they are model codes,
    # not direct evidence, and their wording follows the RQ3 instance (contribution, claim, proposal).
    for ei, evolution in enumerate(evolutions, 1):
        eid = instance_id(evolution, f"{record_id}:E{ei:03d}")
        ev_atoms = atom_ids(evolution)
        rq1_rel = relation_values(evolution, "relation_to_rq1_definition")
        rq2_rel = relation_values(evolution, "relation_to_rq2_process")
        if (definitions or rq1_context) and rq1_rel and ev_atoms:
            bridges.append(make_bridge(
                record_id=record_id, bridge_type="rq1_rq3", source_ids=[eid],
                target_ids=[f"{record_id}:RQ1_CONCEPT_CONSTRUCT"],
                relation=rq3_relation_text(evolution, "CTI conceptualization", rq1_rel),
                evidence_type="coded_relation_bridge", direct_evidence=set(),
                supporting_evidence=ev_atoms, inference_rule=None, sequence=sequence,
                provenance=rq3_provenance(evolution),
            ))
            sequence += 1
        if processes and rq2_rel and ev_atoms:
            bridges.append(make_bridge(
                record_id=record_id, bridge_type="rq2_rq3", source_ids=[eid],
                target_ids=[f"{record_id}:RQ2_PROCESS_CONSTRUCT"],
                relation=rq3_relation_text(evolution, "CTI production process", rq2_rel),
                evidence_type="coded_relation_bridge", direct_evidence=set(),
                supporting_evidence=ev_atoms, inference_rule=None, sequence=sequence,
                provenance=rq3_provenance(evolution),
            ))
            sequence += 1

    # At most one three-way instance bridge: it requires one atom shared by an
    # actual definition, process, and evolution instance.
    triple: tuple[dict[str, Any], dict[str, Any], dict[str, Any], set[str]] | None = None
    for definition in definitions:
        for process in processes:
            common_dp = atom_ids(definition) & atom_ids(process)
            if not common_dp:
                continue
            for evolution in evolutions:
                common = common_dp & atom_ids(evolution)
                if common:
                    triple = (definition, process, evolution, common)
                    break
            if triple:
                break
        if triple:
            break
    if triple:
        definition, process, evolution, common = triple
        bridges.append(make_bridge(
            record_id=record_id, bridge_type="rq1_rq2_rq3",
            source_ids=[instance_id(definition, f"{record_id}:D001"), instance_id(process, f"{record_id}:P001")],
            target_ids=[instance_id(evolution, f"{record_id}:E001")],
            relation="one evidence atom supports a CTI definition, a production process and an RQ3 instance",
            evidence_type="shared_atom_bridge", direct_evidence=common,
            supporting_evidence=atom_ids(definition) | atom_ids(process) | atom_ids(evolution),
            inference_rule=None, sequence=sequence,
            # 02887 BR005: the RQ1 side rested on an analytically derived cell; that status travels with the bridge
            provenance={"rq1_source_kind": "definition", "rq1_support_status_of_shared_atoms": _cell_support(definition, common), **rq3_provenance(evolution)},
        ))
    return bridges


def main() -> None:
    ap = argparse.ArgumentParser(description="Build non-cartesian, evidence-typed cross-RQ bridges.")
    ap.add_argument("--phase3-master", required=True)
    ap.add_argument("-o", "--output-dir", required=True)
    args = ap.parse_args()
    out = Path(args.output_dir)
    out.mkdir(parents=True, exist_ok=True)
    rows: list[dict[str, Any]] = []
    flat: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    for row in load_jsonl(args.phase3_master):
        if not review_allows_continue(row):
            continue
        validate_phase2_contract(row)
        if not is_analytic_record(row):
            skipped.append({"record_id": row.get("record_id"), "reason": "not_analytic"})
            continue
        if row.get("phase3_requires_adjudication"):
            skipped.append({"record_id": row.get("record_id"), "reason": "phase3_zero_result_requires_adjudication"})
            continue
        bridges = build(row)
        item = {**row, "cross_rq_bridge_instances": bridges, "cross_rq_bridge_count": len(bridges)}
        rows.append(item)
        flat.extend(bridges)
    save_jsonl(out / "phase3_codebook_master_with_cross_rq_bridge.jsonl", rows)
    save_jsonl(out / "phase3_cross_rq_bridges.jsonl", flat)
    save_jsonl(out / "phase3_cross_rq_bridge_skipped.jsonl", skipped)
    columns = [
        "bridge_id", "record_id", "bridge_type", "source_instance_ids", "target_instance_ids", "target_level",
        "relation", "bridge_evidence_type", "evidence_strength", "is_direct_evidence", "claim_status",
        "rq1_source_kind", "rq1_support_status_of_shared_atoms", "rq3_evidence_level", "rq3_field_claim_kind", "rq3_evidence_role",
        "direct_evidence_atom_ids", "supporting_evidence_atom_ids", "evidence_atom_ids", "inference_rule",
    ]
    write_xlsx(flat, out / "phase3_cross_rq_bridges.xlsx", [(key, key) for key in columns], sheet_name="bridges")
    write_review_artifacts(rows, out, step_id="phase3_cross_rq_bridge", next_step="phase3_shared_concept_vector")
    print(json.dumps({"records": len(rows), "bridges": len(flat), "skipped": len(skipped)}, indent=2))


if __name__ == "__main__":
    main()
