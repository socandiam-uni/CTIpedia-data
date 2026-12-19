#!/usr/bin/env python3
"""Deterministic, stage-aware Claude record sample. Only primary request IDs are sampled.

Pilot: --pilot-all below threshold; scale: seeded uniform random sample across records
within each stage, independent of primary labels. Each stage has a separate frame;
no inference is made about agreement for records outside that frame.
"""
import argparse, csv, hashlib, json, math, random
from pathlib import Path

def record_id(row):
    custom = str(row.get("custom_id") or "")
    # Use the same primary request parser as the Claude adapter.
    from claude_second_coder import parse_openai_request_line
    return str(parse_openai_request_line(row)["record_id"])

def run(argv=None):
    ap=argparse.ArgumentParser()
    ap.add_argument("--request-jsonl",required=True)
    ap.add_argument("--output-dir",required=True)
    ap.add_argument("--stage",required=True)
    ap.add_argument("--fraction",type=float,default=0.20)
    ap.add_argument("--minimum",type=int,default=150)
    ap.add_argument("--pilot-all-if-at-most",type=int,default=30)
    ap.add_argument("--seed",type=int,default=20261029)
    # protocol section 4 (Phase 3 a): every record of the L1 instance validation sample is coded as well
    ap.add_argument("--l1-reference-jsonl",help="validation_auto_reference.jsonl of step 32: records of the stage's RQ unit are added")
    a=ap.parse_args(argv)
    if not 0<a.fraction<=1 or a.minimum<0 or a.pilot_all_if_at_most<0: ap.error("invalid fraction/minimum/pilot threshold")
    path=Path(a.request_jsonl)
    records={}
    with path.open(encoding="utf-8-sig") as f:
        for line in f:
            if line.strip():
                obj=json.loads(line); rid=record_id(obj)
                if rid: records[rid]=records.get(rid,0)+1
    ids=sorted(records)
    N=len(ids)
    n=N if N<=a.pilot_all_if_at_most else min(N,max(a.minimum,math.ceil(N*a.fraction)))
    rng=random.Random(f"{a.seed}:{a.stage}")
    chosen=sorted(rng.sample(ids,n))
    l1_ids=[]
    unit={"phase3_rq1":"RQ1","phase3_rq2":"RQ2","phase3_rq3":"RQ3"}.get(a.stage)
    if a.l1_reference_jsonl and unit and Path(a.l1_reference_jsonl).exists():
        with Path(a.l1_reference_jsonl).open(encoding="utf-8-sig") as f:
            l1=sorted({str(json.loads(x).get("record_id")) for x in f if x.strip() and json.loads(x).get("unit")==unit})
        l1_ids=[x for x in l1 if x in records]
        chosen=sorted(set(chosen)|set(l1_ids))
        n=len(chosen)
    out=Path(a.output_dir);out.mkdir(parents=True,exist_ok=True)
    (out/"selected_ids.txt").write_text("".join(x+"\n" for x in chosen),encoding="utf-8")
    src=hashlib.sha256(path.read_bytes()).hexdigest()
    info=dict(stage=a.stage,seed=a.seed,fraction=a.fraction,minimum=a.minimum,pilot_all_if_at_most=a.pilot_all_if_at_most,population_records=N,selected_records=n,selection_fraction=n/N if N else None,source_sha256=src,request_counts={rid:records[rid] for rid in chosen},sampling_design="SRS without replacement of unique record IDs per stage; no primary prediction enters selection"+("; plus every record of the L1 instance validation sample of this RQ" if l1_ids else ""),l1_records_added=len(l1_ids),l1_reference=str(a.l1_reference_jsonl) if l1_ids else None,caveat="stage-conditional selection, not independent end-to-end pipeline")
    (out/"sample_manifest.json").write_text(json.dumps(info,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    with (out/"selected_records.csv").open("w",newline="",encoding="utf-8") as f:
        w=csv.writer(f);w.writerow(["record_id","request_count"]);w.writerows((rid,records[rid]) for rid in chosen)
    print(json.dumps({k:info[k] for k in ("stage","population_records","selected_records","selection_fraction","source_sha256")}))
    return 0
if __name__=="__main__": raise SystemExit(run())
