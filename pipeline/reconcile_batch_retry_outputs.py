#!/usr/bin/env python3
from __future__ import annotations
import argparse, json
from pathlib import Path
from batch_orchestrator_common import atomic_write_json, classify_batch_result_row, custom_id_of, read_jsonl, sha256_file, utc_now_iso, validate_unique_custom_ids, write_jsonl

def main():
    ap=argparse.ArgumentParser(description="Reconcile original partial successes and one or more retry success outputs into one complete import JSONL.")
    ap.add_argument("--input-jsonl",required=True); ap.add_argument("--success-jsonl",action="append",required=True); ap.add_argument("--output",required=True); ap.add_argument("--json",action="store_true"); a=ap.parse_args()
    inp=Path(a.input_jsonl).resolve(); out=Path(a.output).resolve(); input_rows=read_jsonl(inp); errs=validate_unique_custom_ids(input_rows,label="input")
    order=[str(custom_id_of(r)) for r in input_rows]; expected=set(order); by_id={}
    source_records=[]
    for s in a.success_jsonl:
        p=Path(s).resolve(); rows=read_jsonl(p); source_records.append({'path':str(p),'sha256':sha256_file(p),'rows':len(rows)})
        for row in rows:
            cid=custom_id_of(row)
            if not cid: errs.append(f"{p}: missing custom_id"); continue
            if classify_batch_result_row(row)!="success": errs.append(f"{p}: non-success row for {cid}"); continue
            if cid in by_id: errs.append(f"duplicate custom_id across success files: {cid}")
            by_id[cid]=row
    unknown=sorted(set(by_id)-expected); missing=sorted(expected-set(by_id))
    if unknown: errs.append(f"unknown custom_ids: {len(unknown)}")
    if missing: errs.append(f"missing custom_ids: {len(missing)}")
    report={'version':'batch_retry_reconciliation_v1','created_at_utc':utc_now_iso(),'input_jsonl':str(inp),'input_sha256':sha256_file(inp),'expected':len(order),'reconciled':len(by_id),'missing_custom_ids':missing,'unknown_custom_ids':unknown,'problems':errs,'sources':source_records,'strict_pass':not errs}
    atomic_write_json(out.with_suffix(out.suffix+'.reconciliation.json'),report)
    if errs:
        write_jsonl(out.with_name(out.stem+'_INCOMPLETE.jsonl'),[by_id[cid] for cid in order if cid in by_id])
        raise SystemExit("Retry reconciliation failed; inspect reconciliation report")
    write_jsonl(out,[by_id[cid] for cid in order])
    coverage={
        'coverage_version':'batch_retry_reconciliation_coverage_v1',
        'created_at_utc':utc_now_iso(),
        'input_jsonl':str(inp),'input_sha256':sha256_file(inp),
        'expected_requests':len(order),'success_requests':len(order),
        'failed_requests':0,'unknown_result_requests':0,'missing_requests':0,
        'strict_pass':True,'reconciliation_report':str(out.with_suffix(out.suffix+'.reconciliation.json')),
        'sources':source_records,
    }
    atomic_write_json(out.with_suffix(out.suffix+'.coverage.json'),coverage)
    print(f"[reconcile] strict PASS {len(order)}/{len(order)} -> {out}")
    if a.json: print(json.dumps(report,ensure_ascii=False))
if __name__=='__main__':main()
