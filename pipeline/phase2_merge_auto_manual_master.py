#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from slr_core import save_jsonl, write_filtered_jsonl, write_xlsx
from pipeline_contracts import canonical_routes, derive_phase2_decision, is_analytic_record, phase2_human_override, validate_phase2_contract


def read_jsonl(path: str | Path | None) -> list[dict[str, Any]]:
    if not path:
        return []
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(p)
    rows: list[dict[str, Any]] = []
    with p.open('r', encoding='utf-8-sig') as f:
        for line_no, line in enumerate(f, start=1):
            raw = line.strip()
            if not raw:
                continue
            obj = json.loads(raw)
            if not isinstance(obj, dict):
                raise ValueError(f'JSONL line {line_no} is not an object: {p}')
            rows.append(obj)
    return rows


def ensure_routing(row: dict[str, Any], *, source: str) -> dict[str, Any]:
    out = dict(row)
    out.setdefault('integration_source', source)
    gate = out.get('fulltext_gate') or {}
    if not isinstance(gate, dict):
        raise ValueError(f"record {out.get('record_id')}: missing fulltext_gate")
    if not out.get('routing') or not (out.get('routing') or {}).get('disposition'):
        normalized_gate, routing, decision, log = derive_phase2_decision(gate)
        out['fulltext_gate'] = normalized_gate
        out['routing'] = routing
        out['phase2_decision'] = decision
        out['normalization_log'] = list(out.get('normalization_log') or []) + log
    validate_phase2_contract(out)
    return out


def merge_by_record_id(auto_rows: list[dict[str, Any]], manual_rows: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    merged: dict[str, dict[str, Any]] = {}
    conflicts: list[dict[str, Any]] = []
    for row in auto_rows:
        rid = row.get('record_id')
        if not rid:
            conflicts.append({'record_id': '', 'issue': 'auto_row_missing_record_id', 'title': row.get('title')})
            continue
        merged[str(rid)] = ensure_routing(row, source='auto_phase2_api')
    for row in manual_rows:
        rid = row.get('record_id')
        if not rid:
            conflicts.append({'record_id': '', 'issue': 'manual_row_missing_record_id', 'title': row.get('title')})
            continue
        rid = str(rid)
        if rid in merged:
            conflicts.append({'record_id': rid, 'issue': 'manual_overrides_auto_duplicate', 'title': row.get('title') or merged[rid].get('title')})
        merged[rid] = ensure_routing(row, source='manual_phase2_review')
    return list(merged.values()), conflicts


def flat_report(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for r in rows:
        gate = r.get('fulltext_gate') or {}
        routing = r.get('routing') or {}
        out.append({
            'record_id': r.get('record_id'),
            'title': r.get('title'),
            'integration_source': r.get('integration_source'),
            'S0_pass': gate.get('S0_pass'),
            'exclude_code': gate.get('exclude_code'),
            'confidence': gate.get('confidence'),
            'workstream_a_keep': gate.get('workstream_a_keep'),
            'workstream_b_keep': gate.get('workstream_b_keep'),
            'rq1_keep': gate.get('rq1_keep'),
            'rq2_keep': gate.get('rq2_keep'),
            'rq3_keep': gate.get('rq3_keep'),
            'to_phase3': routing.get('to_phase3'),
            'to_rq1_corpus': routing.get('to_rq1_corpus'),
            'to_rq2_corpus': routing.get('to_rq2_corpus'),
            'to_rq3_corpus': routing.get('to_rq3_corpus'),
            'to_excluded_background': routing.get('to_excluded_background'),
            'disposition': routing.get('disposition'),
            'analytic_routes': canonical_routes(r),
            'workflow_status': routing.get('workflow_status'),
            'review_status': (r.get('phase2_decision') or {}).get('review_status'),
            'human_override': phase2_human_override(r) is not None,
        })
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description='Merge auto Phase-2 API master with manually reviewed Phase-2 decisions and create final derived corpora.')
    ap.add_argument('--auto-phase2-master', required=True, help='Imported auto/API Phase-2 master, e.g. 04_phase2_gate/phase2_fulltext_master.jsonl')
    ap.add_argument('--manual-phase2-master', action='append', help='Optional manual Phase-2 decisions JSONL with the same record_id/fulltext_gate/routing schema. Can be repeated.')
    ap.add_argument('-o', '--output-dir', required=True)
    args = ap.parse_args()

    out = Path(args.output_dir)
    out.mkdir(parents=True, exist_ok=True)
    auto_rows = read_jsonl(args.auto_phase2_master)
    manual_rows: list[dict[str, Any]] = []
    for p in args.manual_phase2_master or []:
        manual_rows.extend(read_jsonl(p))
    merged, conflicts = merge_by_record_id(auto_rows, manual_rows)

    save_jsonl(out / 'phase2_fulltext_master_FINAL.jsonl', merged)
    save_jsonl(out / 'phase2_merge_conflicts.jsonl', conflicts)
    report = flat_report(merged)
    write_xlsx(report, out / 'phase2_fulltext_master_FINAL.xlsx', [
        ('record_id', 'record_id'), ('title', 'title'), ('integration_source', 'integration_source'),
        ('S0_pass', 'S0_pass'), ('exclude_code', 'exclude_code'), ('confidence', 'confidence'),
        ('workstream_a_keep', 'workstream_a_keep'), ('workstream_b_keep', 'workstream_b_keep'),
        ('rq1_keep', 'rq1_keep'), ('rq2_keep', 'rq2_keep'), ('rq3_keep', 'rq3_keep'),
        ('to_phase3', 'to_phase3'), ('to_rq1_corpus', 'to_rq1_corpus'),
        ('to_rq2_corpus', 'to_rq2_corpus'), ('to_rq3_corpus', 'to_rq3_corpus'),
        ('to_excluded_background', 'to_excluded_background'), ('disposition','disposition'),
        ('analytic_routes','analytic_routes'), ('workflow_status','workflow_status'),
        ('review_status','review_status'), ('human_override','human_override'),
    ], sheet_name='phase2_final')
    if conflicts:
        write_xlsx(conflicts, out / 'phase2_merge_conflicts.xlsx', [
            ('record_id', 'record_id'), ('issue', 'issue'), ('title', 'title')
        ], sheet_name='conflicts')

    derived = out / 'derived'
    derived.mkdir(parents=True, exist_ok=True)
    write_filtered_jsonl(
        records=merged,
        predicate=lambda r: is_analytic_record(r) and bool(set(canonical_routes(r)) & {'A1','A2'}),
        output_path=derived / 'workstream_a_core.jsonl',
    )
    write_filtered_jsonl(
        records=merged,
        predicate=lambda r: is_analytic_record(r) and 'B' in canonical_routes(r),
        output_path=derived / 'workstream_b_mapping.jsonl',
    )
    write_filtered_jsonl(
        records=merged,
        predicate=lambda r: is_analytic_record(r) and 'A1' in canonical_routes(r),
        output_path=derived / 'rq1_definition_corpus.jsonl',
    )
    write_filtered_jsonl(
        records=merged,
        predicate=lambda r: is_analytic_record(r) and 'A2' in canonical_routes(r),
        output_path=derived / 'rq2_process_corpus.jsonl',
    )
    write_filtered_jsonl(
        records=merged,
        predicate=lambda r: is_analytic_record(r) and 'B' in canonical_routes(r),
        output_path=derived / 'rq3_mapping_corpus.jsonl',
    )
    write_filtered_jsonl(
        records=merged,
        predicate=lambda r: bool((r.get('routing') or {}).get('to_excluded_background')),
        output_path=derived / 'excluded_background.jsonl',
    )

    summary = {
        'auto_rows': len(auto_rows),
        'manual_rows': len(manual_rows),
        'final_rows': len(merged),
        'conflicts': len(conflicts),
        'human_overrides': sorted(str(r.get('record_id')) for r in merged if phase2_human_override(r) is not None),
        'output': str(out / 'phase2_fulltext_master_FINAL.jsonl'),
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
