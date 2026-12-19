#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
from collections import defaultdict
from pathlib import Path
from typing import Any

from pipeline_contracts import is_analytic_record, validate_phase2_contract
from slr_core import compute_other_rate, load_jsonl, save_json, save_jsonl, write_xlsx, CODEBOOK_VERSION
from slr_models import Phase4RQ3RecordArtifact
from slr_review import review_allows_continue, write_review_artifacts


def atoms(item: dict[str, Any]) -> list[str]:
    return [str(value) for value in item.get("evidence_atom_ids") or [] if value]


def year_int(value: Any) -> int | None:
    try:
        year = int(str(value)[:4])
        return year if 1900 <= year <= 2100 else None
    except Exception:
        return None


def add_group(groups: dict[tuple[str, str], list[dict[str, Any]]], dimension: str, values: list[Any], row: dict[str, Any], instance: dict[str, Any]) -> None:
    for value in values or []:
        text = str(value)
        if text in {"", "none", "unclear", "other", "not_applicable", "no_direction_claim"}:
            continue
        rid = str(row.get("record_id"))
        groups[(dimension, text)].append({
            "record_id": rid, "year": year_int(row.get("year")),
            "instance_id": instance.get("field_evolution_instance_id"),
            "evidence_level": instance.get("evidence_level"),
            "field_claim_kind": instance.get("field_claim_kind"),
            "temporal_orientation": instance.get("temporal_orientation"),
            "evidence_role": instance.get("evidence_role"),
            "evidence_atom_ids": atoms(instance),
            "evidence_atom_refs": [f"{rid}#{a}" for a in atoms(instance)],
        })


# Dimensions whose values name a change (rc4). A theme, method or standard named in a claim of
# change is not itself the change: in the replay of pilot 24, 23 of 49 syntheses became
# TEMPORAL_CHANGE because every value of a temporal claim (theme "sharing_exchange", method
# "systematic_review") inherited its kind.
CHANGE_DIMENSIONS = {"claimed_shift", "evolution_direction", "field_maturity_signal"}


def derive_trends(groups: dict[tuple[str, str], list[dict[str, Any]]]) -> list[dict[str, Any]]:
    """Corpus syntheses of RQ3 (rc4, pilot-24 review F37), three kinds kept apart:

    CORPUS_PREVALENCE      - the value occurs in at least three records (frequency only);
    RECURRING_FIELD_CLAIM  - at least two records make an explicit field claim with this value;
    TEMPORAL_CHANGE        - at least two records state a change over time (field_claim_kind
                             temporal_change, proposals for future work excluded), only for
                             dimensions that name a change (CHANGE_DIMENSIONS).
    Before rc4 every value with three records from two publication years became an
    "SLR_DERIVED_TREND" with temporal_support=True (46 of 46 in the pilot); publication years
    are now reported as publication_year_span and are no temporal evidence.
    """
    out: list[dict[str, Any]] = []
    sequence = 1
    for (dimension, value), supports in sorted(groups.items()):
        records = sorted({item["record_id"] for item in supports})
        years = sorted({item["year"] for item in supports if item["year"] is not None})
        claims = [x for x in supports if x.get("evidence_level") == "EXPLICIT_FIELD_CLAIM"]
        claim_records = sorted({x["record_id"] for x in claims})
        change = [x for x in claims if x.get("field_claim_kind") == "temporal_change" and x.get("temporal_orientation") != "predictive_future"]
        change_records = sorted({x["record_id"] for x in change})
        proposal_records = sorted({x["record_id"] for x in supports if x.get("temporal_orientation") == "predictive_future"})
        reported_records = sorted({x["record_id"] for x in supports if x.get("evidence_role") == "reported_secondary"})
        if len(change_records) >= 2 and dimension in CHANGE_DIMENSIONS:
            kind = "TEMPORAL_CHANGE"
        elif len(claim_records) >= 2:
            kind = "RECURRING_FIELD_CLAIM"
        elif len(records) >= 3:
            kind = "CORPUS_PREVALENCE"
        else:
            continue
        confidence = "HIGH" if kind == "TEMPORAL_CHANGE" and len(change_records) >= 3 else "MEDIUM" if kind != "CORPUS_PREVALENCE" else "DESCRIPTIVE"
        out.append({
            "derived_trend_id": f"SLR_T{sequence:03d}",
            "evidence_level": "SLR_DERIVED_" + kind,
            "synthesis_kind": kind,
            "dimension": dimension, "value": value,
            "supporting_record_ids": records,
            "supporting_instance_ids": sorted({str(item.get("instance_id")) for item in supports if item.get("instance_id")}),
            "supporting_record_count": len(records),
            "explicit_field_claim_record_count": len(claim_records),
            "temporal_change_record_ids": change_records,
            "temporal_change_record_count": len(change_records),
            "future_proposal_record_ids": proposal_records,
            "reported_from_cited_study_record_ids": reported_records,
            "publication_year_span": [years[0], years[-1]] if years else None,
            "temporal_support": kind == "TEMPORAL_CHANGE",
            "field_claim_support": len(claim_records) >= 2,
            "source_independence": "unchecked: claims may rest on the same cited studies",
            "evidence_atom_refs": sorted({ref for item in supports for ref in item.get("evidence_atom_refs") or []}),
            "confidence": confidence,
            "review_status": "pending_author_adjudication",
            "interpretation_limit": {
                "CORPUS_PREVALENCE": "frequency in the included corpus; no change over time",
                "RECURRING_FIELD_CLAIM": "explicit field claims of at least two papers involve this value (for a theme, method or standard: the claims concern it, they do not state it changed); their sources may overlap",
                "TEMPORAL_CHANGE": "change over time stated by at least two papers; not a measured trend of the whole field",
            }[kind],
        })
        sequence += 1
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description="Build RQ3 CTI field map and evidence-gated SLR-derived trends.")
    ap.add_argument("--phase3-master", required=True)
    ap.add_argument("-o", "--output-dir", required=True)
    args = ap.parse_args()
    out = Path(args.output_dir)
    out.mkdir(parents=True, exist_ok=True)

    records: list[dict[str, Any]] = []
    all_rows: list[dict[str, Any]] = []
    paper_contributions: list[dict[str, Any]] = []
    field_claims: list[dict[str, Any]] = []
    ai_rows: list[dict[str, Any]] = []
    standard_rows: list[dict[str, Any]] = []
    evaluation_rows: list[dict[str, Any]] = []
    representation_evaluation_rows: list[dict[str, Any]] = []
    temporal_rows: list[dict[str, Any]] = []
    field_mapping_rows: list[dict[str, Any]] = []
    groups: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)

    for row in load_jsonl(args.phase3_master):
        if not review_allows_continue(row):
            continue
        validate_phase2_contract(row)
        if not is_analytic_record(row) or row.get("phase3_requires_adjudication"):
            continue
        instances = row.get("rq3_field_evolution_instances") or []
        mapping = row.get("rq3_field_mapping") or {}
        field_mapping_rows.append({
            "record_id": row.get("record_id"), "title": row.get("title"), "year": row.get("year"),
            **mapping,
        })
        evidence: list[str] = []
        for instance in instances:
            evidence.extend(atoms(instance))
            flat = {
                "record_id": row.get("record_id"), "title": row.get("title"),
                "year": row.get("year"), "doi": row.get("doi"), **instance,
            }
            all_rows.append(flat)
            if instance.get("evidence_level") == "EXPLICIT_FIELD_CLAIM":
                field_claims.append(flat)
            else:
                paper_contributions.append(flat)
            temporal_rows.append({
                "record_id": row.get("record_id"), "year": row.get("year"),
                "instance_id": instance.get("field_evolution_instance_id"),
                "evidence_level": instance.get("evidence_level"),
                "temporal_orientation": instance.get("temporal_orientation"),
                "temporal_basis": instance.get("temporal_basis"),
                "time_period_or_years": instance.get("time_period_or_years"),
                "comparison_baseline": instance.get("comparison_baseline"),
                "evolution_direction": instance.get("evolution_direction"),
            })
            add_group(groups, "theme", instance.get("thematic_focus") or [], row, instance)
            add_group(groups, "method", instance.get("research_method") or [], row, instance)
            add_group(groups, "claimed_shift", instance.get("claimed_shift") or [], row, instance)
            add_group(groups, "standard_platform_community", instance.get("standards_platforms_communities") or [], row, instance)
            if instance.get("ai_ml_llm_present"):
                ai_rows.append(flat)
                add_group(groups, "ai_role", instance.get("ai_ml_llm_role") or [], row, instance)
            if instance.get("standards_platforms_communities"):
                standard_rows.append(flat)
            if set(instance.get("evaluation_object") or []) - {"none"}:  # rc4: "none" is no evaluation
                evaluation_rows.append(flat)
            if instance.get("ai_ml_llm_present") or instance.get("representation_output_type") != "not_representation_focused":
                representation_evaluation_rows.append(flat)
            if instance.get("evidence_level") == "EXPLICIT_FIELD_CLAIM":
                add_group(groups, "field_maturity_signal", instance.get("field_maturity_signal") or [], row, instance)
                add_group(groups, "evolution_direction", instance.get("evolution_direction") or [], row, instance)

        maturity = sorted({
            value for instance in instances if instance.get("evidence_level") == "EXPLICIT_FIELD_CLAIM"
            for value in instance.get("field_maturity_signal") or []
        })
        artifact = Phase4RQ3RecordArtifact.model_validate({
            "record_id": str(row.get("record_id")), "title": row.get("title"),
            "evolution_instance_ids": [instance.get("field_evolution_instance_id") for instance in instances if instance.get("field_evolution_instance_id")],
            "maturity_signals": maturity,
            "evaluation_depths": sorted(set(str(x.get("evaluation_depth")) for x in instances if x.get("evaluation_depth") and x.get("evaluation_depth") != "none")),
            "representation_output_types": sorted(set(str(x.get("representation_output_type")) for x in instances if x.get("representation_output_type") and x.get("representation_output_type") != "not_representation_focused")),
            "evidence_atom_ids": sorted(set(evidence)),
        }).model_dump(mode="json")
        records.append(artifact)

    trends = derive_trends(groups)
    # rc4: the syntheses are reviewed one by one by the author (review_status); this workbook is
    # the place for that decision (decision ACCEPT/EXCLUDE/MODIFY, reason), read by no gate.
    write_xlsx([{**{k: t[k] for k in ("derived_trend_id", "synthesis_kind", "dimension", "value", "supporting_record_count",
                                      "explicit_field_claim_record_count", "temporal_change_record_count", "confidence",
                                      "supporting_instance_ids", "future_proposal_record_ids", "reported_from_cited_study_record_ids", "interpretation_limit")},
                 "author_decision": "", "author_reason": "", "author_name": "", "author_timestamp": ""} for t in trends],
               out / "rq3_synthesis_author_review.xlsx",
               [(k, k) for k in ["derived_trend_id", "synthesis_kind", "dimension", "value", "supporting_record_count", "explicit_field_claim_record_count",
                                 "temporal_change_record_count", "confidence", "supporting_instance_ids", "future_proposal_record_ids",
                                 "reported_from_cited_study_record_ids", "interpretation_limit", "author_decision", "author_reason", "author_name", "author_timestamp"]],
               sheet_name="syntheses")
    save_jsonl(out / "rq3_record_artifacts.jsonl", records)
    save_jsonl(out / "rq3_paper_contributions.jsonl", paper_contributions)
    save_jsonl(out / "rq3_explicit_field_claims.jsonl", field_claims)
    save_jsonl(out / "rq3_slr_derived_trends.jsonl", trends)

    def export(name: str, rows: list[dict[str, Any]], sheet: str) -> None:
        keys = sorted(set().union(*(row.keys() for row in rows))) if rows else ["record_id"]
        write_xlsx(rows, out / name, [(key, key) for key in keys if key != "paper_meta"], sheet_name=sheet)

    export("rq3_field_evolution_map.xlsx", all_rows, "field_evolution")
    export("rq3_field_mapping_gate.xlsx", field_mapping_rows, "field_gate")
    export("rq3_paper_contributions.xlsx", paper_contributions, "paper_contrib")
    export("rq3_explicit_field_claims.xlsx", field_claims, "field_claims")
    export("rq3_slr_derived_trends.xlsx", trends, "slr_trends")
    export("rq3_temporal_evolution_matrix.xlsx", temporal_rows, "temporal")
    export("rq3_ai_ml_llm_shift_matrix.xlsx", ai_rows, "ai_shift")
    export("rq3_standards_platforms_communities_matrix.xlsx", standard_rows, "standards")
    export("rq3_evaluation_maturity_matrix.xlsx", evaluation_rows, "evaluation")
    export("rq3_representation_evaluation_depth_matrix.xlsx", representation_evaluation_rows, "representation_eval")
    # J7 (rc2): audit exactly the RQ3 axes whose vocabulary contains the escape value
    # "other"; an axis without it would always report 0 and is listed separately.
    import phase3_extract_rq3_field_evolution as rq3x
    rq3_vocab = {
        "study_role": rq3x.STUDY_ROLE, "research_method": rq3x.METHOD, "contribution_type": rq3x.CONTRIB,
        "thematic_focus": rq3x.THEMES, "ai_ml_llm_role": rq3x.AI_ROLE, "automation_target": rq3x.AUTOMATION,
        "method_family": rq3x.METHOD_FAMILY, "data_source_type": rq3x.DATA_SOURCE,
        "evaluation_object": rq3x.EVAL_OBJECT, "claimed_shift": rq3x.CLAIMED_SHIFT,
        "relation_to_rq1_definition": rq3x.RQ1REL, "relation_to_rq2_process": rq3x.RQ2REL,
    }
    rq3_other_fields = [field for field, vocab in rq3_vocab.items() if "other" in vocab]
    other_audit = [compute_other_rate(all_rows, field) for field in rq3_other_fields]
    save_json(out / "rq3_other_rate_audit.json", {
        "codebook_version": CODEBOOK_VERSION, "axes": other_audit,
        "axes_without_escape_value": sorted(field for field, vocab in rq3_vocab.items() if "other" not in vocab),
    })
    export("rq3_other_rate_audit.xlsx", other_audit, "other_rate")

    model = {
        "artifact_name": "CTI Field Evolution and Maturity Model",
        "rq": "RQ3",
        "codebook_version": CODEBOOK_VERSION,
        "field_mapping_gate": {
            "records": len(field_mapping_rows),
            "passes": sum(bool(x.get("rq3_gate_pass")) for x in field_mapping_rows),
            "reasons": {
                reason: sum(x.get("rq3_gate_reason") == reason for x in field_mapping_rows)
                for reason in ["no_cti_field_contribution","one_context_dimension","two_of_six_core","high_priority_secondary_or_standard"]
            },
        },
        "evidence_levels": {
            "paper_contributions": len(paper_contributions),
            "explicit_field_claims": len(field_claims),
            "slr_derived_trends": len(trends),
        },
        "derived_trends": trends,
        "synthesis_counts": {kind: sum(t["synthesis_kind"] == kind for t in trends) for kind in ["CORPUS_PREVALENCE", "RECURRING_FIELD_CLAIM", "TEMPORAL_CHANGE"]},
        "maturity_rule": "maturity signals enter the field model only from explicit field claims; a maturity signal counts as change over time only as TEMPORAL_CHANGE",
        "trend_rule": "rc4: CORPUS_PREVALENCE = value in >= 3 records (frequency only); RECURRING_FIELD_CLAIM = >= 2 records with an explicit field claim; TEMPORAL_CHANGE = >= 2 records stating a change over time (future proposals excluded). Publication years are no temporal evidence.",
        "evaluation_depth_rule": "evaluation depth is derived deterministically from the coded evaluation object; technical model performance is separated from artefact, user, decision, outcome, and organizational-value evidence; self-evaluation of a newly proposed artifact is not by itself field-level CTI evaluation",
        "evidence_base": {"records": len(records), "instances": len(all_rows)},
    }
    save_json(out / "rq3_cti_evolution_and_maturity_model.json", model)
    write_review_artifacts(records, out, step_id="phase4_rq3_field_evolution_map", next_step="phase4_cross_rq_integration")
    print(json.dumps({
        "records": len(records), "instances": len(all_rows), "paper_contributions": len(paper_contributions),
        "explicit_field_claims": len(field_claims), "slr_derived_trends": len(trends),
    }, indent=2))


if __name__ == "__main__":
    main()
