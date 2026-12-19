#!/usr/bin/env python3
from __future__ import annotations
import argparse, json
from pathlib import Path
from batch_orchestrator_common import atomic_write_json, build_openai_client, jsonable, read_json, request_counts_dict, retry_call, utc_now_iso

def main():
    ap=argparse.ArgumentParser(description="Check one OpenAI Batch part and update hash-bound state.")
    ap.add_argument("part",type=int); ap.add_argument("--state-dir",required=True); ap.add_argument("--api-max-retries",type=int,default=5); ap.add_argument("--api-timeout-seconds",type=float,default=120.0); ap.add_argument("--json",action="store_true"); a=ap.parse_args()
    sd=Path(a.state_dir).resolve(); bidp=sd/f"batch_id_part_{a.part:03d}.txt"; subp=sd/f"batch_submit_part_{a.part:03d}.json"
    if not bidp.exists() or not subp.exists(): raise FileNotFoundError(bidp if not bidp.exists() else subp)
    submit=read_json(subp); bid=bidp.read_text(encoding="utf-8").strip()
    if bid != submit.get("batch_id"): raise SystemExit("batch_id txt and submit record differ")
    c=build_openai_client(max_retries=0, timeout_seconds=a.api_timeout_seconds)
    b=retry_call(lambda:c.batches.retrieve(bid),attempts=a.api_max_retries,label="retrieve batch")
    problems=[]
    if getattr(b,"input_file_id",None)!=submit.get("input_file_id"): problems.append("input_file_id mismatch")
    if getattr(b,"endpoint",submit.get("endpoint"))!=submit.get("endpoint"): problems.append("endpoint mismatch")
    if problems: raise SystemExit("Remote batch does not match submit state: "+"; ".join(problems))
    rec={"part":a.part,"batch_id":b.id,"status":b.status,"input_file_id":b.input_file_id,"output_file_id":b.output_file_id,"error_file_id":b.error_file_id,
         "request_counts":request_counts_dict(b),"usage":jsonable(getattr(b,"usage",None)),"errors":jsonable(getattr(b,"errors",None)),
         "manifest_input_sha256":submit.get("manifest_input_sha256"),"batch_file_sha256":submit.get("batch_file_sha256"),"checked_at_utc":utc_now_iso()}
    atomic_write_json(sd/f"batch_check_part_{a.part:03d}.json",rec)
    print(f"[check] part {a.part:03d}: status={b.status} counts={rec['request_counts']}")
    if a.json: print(json.dumps(rec,ensure_ascii=False))
if __name__=="__main__": main()
