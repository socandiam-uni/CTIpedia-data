#!/usr/bin/env python3
"""J7 Other-rate gate for the v4.0 codebook freeze (CTIpedia, rc2).

The Other-rate of an axis is instances_with_other / instances_with_nonempty_axis
(``slr_core.compute_other_rate``).  A rate above the threshold (default 5 %) on any
audited axis requires a documented vocabulary review before v4.0 is frozen.

Inputs (any combination; each source is reported separately):

* ``--rq1-master`` / ``--rq3-master``: unreviewed Phase-3 masters
  (``phase3_rq1_definitions_master.jsonl`` / ``phase3_rq3_field_evolution_master.jsonl``).
  The pre-specified freeze basis is the **unreviewed primary-model output**: it shows
  how the coder actually used the vocabulary before any human correction.
* ``--rq1-audit`` / ``--rq3-audit``: the Phase-4 audit JSON files
  (``rq1_other_rate_audit.json`` / ``rq3_other_rate_audit.json``), i.e. after review.
* ``--label`` names the source (e.g. ``primary_gpt``, ``secondary_claude``).

Counts are always reported with the rate.  On sparsely populated axes one ``other``
can exceed 5 %; such axes are marked ``small_denominator`` so the review can judge
the evidence instead of the percentage alone.  No API call is made.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from slr_core import compute_other_rate, load_jsonl, save_json, write_xlsx

TOOL_VERSION = "ctipedia_j7_other_rate_gate_v1"
RQ1_AXES = ["A1_object", "A2_form", "A3_subject", "A4_purpose", "A5_consumer", "A6_process_link",
            "A7_scope", "A8_sources", "A9_quality", "A13_boundary"]
RQ1_MEANING = ["epistemic_status", "agency", "locus", "orientation", "necessary_conditions", "boundary_claim"]


def _rq3_axes() -> list[str]:
    import phase3_extract_rq3_field_evolution as rq3x
    vocab = {
        "study_role": rq3x.STUDY_ROLE, "research_method": rq3x.METHOD, "contribution_type": rq3x.CONTRIB,
        "thematic_focus": rq3x.THEMES, "ai_ml_llm_role": rq3x.AI_ROLE, "automation_target": rq3x.AUTOMATION,
        "method_family": rq3x.METHOD_FAMILY, "data_source_type": rq3x.DATA_SOURCE,
        "evaluation_object": rq3x.EVAL_OBJECT, "claimed_shift": rq3x.CLAIMED_SHIFT,
    }
    return [axis for axis, values in vocab.items() if "other" in values]


def rq1_rows_from_master(path: str | Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    rows: list[dict[str, Any]] = []
    notes: list[dict[str, Any]] = []
    flags: list[dict[str, Any]] = []
    for record in load_jsonl(path):
        rid = record.get("record_id")
        for d in record.get("definition_instances") or record.get("rq1_definition_instances") or []:
            row = {axis: d.get(axis) for axis in RQ1_AXES}
            for dim in RQ1_MEANING:
                row[f"intelligence_meaning.{dim}"] = (d.get("intelligence_meaning") or {}).get(dim)
            rows.append(row)
            iid = d.get("definition_instance_id")
            notes += [{"record_id": rid, "definition_instance_id": iid, **n} for n in d.get("other_notes") or [] if isinstance(n, dict)]
            flags += [{"record_id": rid, "definition_instance_id": iid, "flag": f} for f in d.get("other_audit_flags") or []]
    return rows, notes, flags


def rq3_rows_from_master(path: str | Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for record in load_jsonl(path):
        for key in ["field_evolution_instances", "rq3_field_evolution_instances", "rq3_instances"]:
            if record.get(key):
                rows += [x for x in record[key] if isinstance(x, dict)]
                break
    return rows


def _decorate(entry: dict[str, Any], rq: str, source: str, threshold: float, min_n: int) -> dict[str, Any]:
    n = int(entry.get("instances_with_nonempty_axis") or 0)
    k = int(entry.get("instances_with_other") or 0)
    rate = k / n if n else 0.0
    return {
        "source": source, "rq": rq, "field": entry.get("field"),
        "instances_with_other": k, "instances_with_nonempty_axis": n, "other_rate": round(rate, 6),
        "threshold": threshold, "exceeds_threshold": bool(n and rate > threshold),
        "small_denominator": n < min_n,
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--rq1-master")
    ap.add_argument("--rq3-master")
    ap.add_argument("--rq1-audit")
    ap.add_argument("--rq3-audit")
    ap.add_argument("--label", default="primary")
    ap.add_argument("--threshold", type=float, default=0.05)
    ap.add_argument("--min-denominator", type=int, default=20)
    ap.add_argument("--output-dir", required=True)
    ap.add_argument("--fail-on-review", action="store_true", help="exit 2 when vocabulary review is required")
    args = ap.parse_args()
    if not any([args.rq1_master, args.rq3_master, args.rq1_audit, args.rq3_audit]):
        raise SystemExit("give at least one of --rq1-master, --rq3-master, --rq1-audit, --rq3-audit")
    out = Path(args.output_dir)
    out.mkdir(parents=True, exist_ok=True)

    table: list[dict[str, Any]] = []
    notes: list[dict[str, Any]] = []
    flags: list[dict[str, Any]] = []
    sources: dict[str, str] = {}
    if args.rq1_master:
        rows, notes1, flags1 = rq1_rows_from_master(args.rq1_master)
        axes = RQ1_AXES + [f"intelligence_meaning.{d}" for d in RQ1_MEANING]
        table += [_decorate(compute_other_rate(rows, axis), "RQ1", f"{args.label}:phase3_unreviewed", args.threshold, args.min_denominator) for axis in axes]
        notes += notes1; flags += flags1; sources["rq1_master"] = str(args.rq1_master)
    if args.rq3_master:
        rows = rq3_rows_from_master(args.rq3_master)
        table += [_decorate(compute_other_rate(rows, axis), "RQ3", f"{args.label}:phase3_unreviewed", args.threshold, args.min_denominator) for axis in _rq3_axes()]
        sources["rq3_master"] = str(args.rq3_master)
    for rq, path in [("RQ1", args.rq1_audit), ("RQ3", args.rq3_audit)]:
        if not path:
            continue
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
        table += [_decorate(a, rq, f"{args.label}:phase4_reviewed", args.threshold, args.min_denominator) for a in payload.get("axes") or []]
        if rq == "RQ1" and not args.rq1_master:
            notes += payload.get("other_notes") or []
            flags += payload.get("other_audit_flags") or []
        sources[f"{rq.lower()}_audit"] = str(path)

    exceeded = [r for r in table if r["exceeds_threshold"]]
    status = "VOCABULARY_REVIEW_REQUIRED" if exceeded else "PASS"
    result = {
        "tool_version": TOOL_VERSION,
        "label": args.label,
        "status": status,
        "threshold": args.threshold,
        "min_denominator": args.min_denominator,
        "axes_audited": len(table),
        "axes_exceeding_threshold": [{k: r[k] for k in ["source", "rq", "field", "instances_with_other", "instances_with_nonempty_axis", "other_rate", "small_denominator"]} for r in exceeded],
        "other_notes": notes,
        "other_audit_flags": flags,
        "sources": sources,
        "decision_rule": "PASS when no audited axis exceeds the threshold. Otherwise each listed axis needs a documented vocabulary decision (add value / decision rule / keep 'other' with justification) before v4.0 is frozen; a changed vocabulary requires re-running the affected Phase-3 stage.",
    }
    save_json(out / f"j7_other_rate_gate_{args.label}.json", result)
    write_xlsx(table, out / f"j7_other_rate_gate_{args.label}.xlsx", [(k, k) for k in ["source", "rq", "field", "instances_with_other", "instances_with_nonempty_axis", "other_rate", "threshold", "exceeds_threshold", "small_denominator"]], sheet_name="j7_other_rate")
    if notes:
        write_xlsx(notes, out / f"j7_other_notes_{args.label}.xlsx", [(k, k) for k in ["record_id", "definition_instance_id", "axis", "note", "evidence_atom_ids"]], sheet_name="other_notes")
    print(json.dumps({k: result[k] for k in ["label", "status", "axes_audited", "axes_exceeding_threshold"]}, indent=2, ensure_ascii=False))
    if exceeded and args.fail_on_review:
        raise SystemExit(2)


if __name__ == "__main__":
    main()
