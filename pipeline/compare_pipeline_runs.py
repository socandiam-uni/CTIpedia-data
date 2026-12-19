#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from pipeline_contracts import canonical_routes
from slr_core import load_jsonl, save_json, save_jsonl, write_xlsx


def idx(path: str) -> dict[str, dict[str, Any]]:
    return {str(row.get("record_id")): row for row in load_jsonl(path) if row.get("record_id")}


def count(row: dict[str, Any], *keys: str) -> int:
    for key in keys:
        if key in row:
            return len(row.get(key) or [])
    return 0


def snapshot(row: dict[str, Any] | None) -> dict[str, Any]:
    if not row:
        return {}
    gate = row.get("fulltext_gate") or {}
    routing = row.get("routing") or {}
    try:
        routes = canonical_routes(row)
    except Exception:
        routes = [key for key, flag in [("A1", gate.get("rq1_keep")), ("A2", gate.get("rq2_keep")), ("B", gate.get("rq3_keep"))] if flag]
    return {
        "phase1_decision": (row.get("screening") or {}).get("decision"),
        "phase2_disposition": routing.get("disposition"),
        "analytic_routes": routes,
        "S0_pass": gate.get("S0_pass"), "exclude_code": gate.get("exclude_code"),
        "rq1_count": count(row, "rq1_definition_instances", "definition_instances"),
        "rq2_count": count(row, "rq2_process_instances", "process_instances"),
        "rq3_count": count(row, "rq3_field_evolution_instances", "field_evolution_instances"),
        "bridge_count": count(row, "cross_rq_bridge_instances"),
        "phase3_requires_adjudication": row.get("phase3_requires_adjudication"),
        "pipeline_continue": row.get("pipeline_continue"),
    }


def main() -> None:
    ap = argparse.ArgumentParser(description="Record-level CTIpedia old-vs-new run comparison.")
    ap.add_argument("--old-jsonl", required=True)
    ap.add_argument("--new-jsonl", required=True)
    ap.add_argument("-o", "--output-dir", required=True)
    ap.add_argument("--stability-mode", action="store_true", help="Report L2 normalized agreement metrics for repeated runs.")
    args = ap.parse_args()
    out = Path(args.output_dir); out.mkdir(parents=True, exist_ok=True)
    old, new = idx(args.old_jsonl), idx(args.new_jsonl)
    diffs: list[dict[str, Any]] = []
    for rid in sorted(set(old) | set(new)):
        a, b = snapshot(old.get(rid)), snapshot(new.get(rid))
        changed = sorted(key for key in set(a) | set(b) if a.get(key) != b.get(key))
        diffs.append({
            "record_id": rid, "title_old": (old.get(rid) or {}).get("title"), "title_new": (new.get(rid) or {}).get("title"),
            "presence": "both" if rid in old and rid in new else "old_only" if rid in old else "new_only",
            "changed_fields": changed, "old_snapshot": a, "new_snapshot": b,
        })
    summary = {
        "old_records": len(old), "new_records": len(new),
        "both": len(set(old) & set(new)), "old_only": len(set(old) - set(new)), "new_only": len(set(new) - set(old)),
        "changed_records": sum(bool(row["changed_fields"]) for row in diffs),
    }
    if args.stability_mode:
        both_ids=sorted(set(old)&set(new))
        fields=["phase1_decision","phase2_disposition","S0_pass","exclude_code","rq1_count","rq2_count","rq3_count","phase3_requires_adjudication"]
        field_agreement={}
        for field in fields:
            comparable=[rid for rid in both_ids if field in snapshot(old[rid]) or field in snapshot(new[rid])]
            equal=sum(snapshot(old[rid]).get(field)==snapshot(new[rid]).get(field) for rid in comparable)
            field_agreement[field]={"n":len(comparable),"exact":equal,"exact_agreement":round(equal/len(comparable),6) if comparable else None}
        route_j=[]
        route_exact=0
        material=[]
        for rid in both_ids:
            a,b=snapshot(old[rid]),snapshot(new[rid])
            ra,rb=set(a.get("analytic_routes") or []),set(b.get("analytic_routes") or [])
            if ra or rb:
                route_j.append(len(ra&rb)/len(ra|rb) if ra|rb else 1.0)
                route_exact += ra==rb
            material_fields={"phase1_decision","phase2_disposition","analytic_routes","rq1_count","rq2_count","rq3_count","phase3_requires_adjudication"}
            changed=[f for f in material_fields if a.get(f)!=b.get(f)]
            # count changes are material only when crossing zero/non-zero; otherwise record but do not flag.
            material_changed=[]
            for f in changed:
                if f in {"rq1_count","rq2_count","rq3_count"}:
                    if bool(a.get(f)) != bool(b.get(f)): material_changed.append(f)
                else:
                    material_changed.append(f)
            if material_changed:
                material.append({"record_id":rid,"material_changed_fields":sorted(material_changed),"run_a":a,"run_b":b})
        summary["stability"]={
            "field_exact_agreement":field_agreement,
            "routes":{"n":len(route_j),"exact_agreement":round(route_exact/len(route_j),6) if route_j else None,"mean_jaccard":round(sum(route_j)/len(route_j),6) if route_j else None},
            "material_change_records":len(material),
            "material_change_ids":[x["record_id"] for x in material],
        }
        save_jsonl(out / "pipeline_stability_material_changes.jsonl", material)
    save_json(out / "pipeline_run_comparison_summary.json", summary)
    save_jsonl(out / "pipeline_run_comparison.jsonl", diffs)
    flat = [{
        "record_id": row["record_id"], "title_old": row["title_old"], "title_new": row["title_new"],
        "presence": row["presence"], "changed_fields": row["changed_fields"],
        "old_snapshot": json.dumps(row["old_snapshot"], ensure_ascii=False, sort_keys=True),
        "new_snapshot": json.dumps(row["new_snapshot"], ensure_ascii=False, sort_keys=True),
    } for row in diffs]
    write_xlsx(flat, out / "pipeline_run_comparison.xlsx", [(key, key) for key in ["record_id", "title_old", "title_new", "presence", "changed_fields", "old_snapshot", "new_snapshot"]], sheet_name="record_diff")
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
