#!/usr/bin/env python3
from __future__ import annotations
import argparse, json
from pathlib import Path

REQUIRED_STEP_PREFIXES=[
 "00_phase0_identity","00a_formal_year_gate",
 "01_","02_","03_","04_","05_","06_","07_","08_","09_","10_",
 "11_","12_","13_","14_","15_","16_","17_","18_","19_","20_",
 "21_","22_","23_","24_","25_","26_","27_","28_","29_","30_","31_"
]

def main():
    ap=argparse.ArgumentParser(description="Verify that an L7 pilot exercised the complete intended pipeline path.")
    ap.add_argument("--run-dir",required=True)
    ap.add_argument("--expected-records",type=int,default=24)
    args=ap.parse_args()
    run=Path(args.run_dir)
    steps=run/"_orchestrator"/"steps"
    if not steps.exists(): raise FileNotFoundError(steps)
    snapshots={}
    for fp in steps.glob("*.json"):
        try: snapshots[fp.stem]=json.loads(fp.read_text(encoding="utf-8-sig"))
        except Exception: pass
    statuses={k:str(v.get("status") or "") for k,v in snapshots.items()}
    failures=[k for k,v in statuses.items() if v not in {"completed","waiting"}]
    waiting=[k for k,v in statuses.items() if v=="waiting"]
    missing_prefixes=[p for p in REQUIRED_STEP_PREFIXES if not any(k.startswith(p) for k in snapshots)]
    phase0_selected=run/"00_phase0_identity"/"phase1_base_master_selected.jsonl"
    phase0_selected_count=0
    if phase0_selected.exists():
        with phase0_selected.open("r",encoding="utf-8-sig") as f:
            phase0_selected_count=sum(1 for line in f if line.strip())
    input_count_ok=phase0_selected_count==args.expected_records
    api_files=list(run.rglob("*openai_batch.jsonl"))+list(run.rglob("*batch_results.jsonl"))+list(run.rglob("*api_responses.jsonl"))
    final_candidates=list(run.rglob("ctipedia_integrated_record_artifacts*.jsonl"))
    final_rows=0
    if final_candidates:
        with final_candidates[-1].open("r",encoding="utf-8-sig") as f:
            final_rows=sum(1 for line in f if line.strip())
    result={
      "status":"PASS" if not failures and not waiting and not missing_prefixes and input_count_ok and bool(api_files) and bool(final_candidates) else "REVIEW_REQUIRED",
      "run_dir":str(run.resolve()),"step_snapshots":len(snapshots),
      "expected_input_records":args.expected_records,"phase0_selected_count":phase0_selected_count,"input_count_ok":input_count_ok,
      "failed_steps":failures,"waiting_steps":waiting,"missing_step_prefixes":missing_prefixes,
      "api_artifact_count":len(api_files),"final_artifact_files":[str(x) for x in final_candidates],
      "final_record_count":final_rows,
      "note":"Final record count may be below pilot input count because valid exclusions/routing nulls are expected; record loss must be distinguished from documented exclusions."
    }
    out=run/"L7_E2E_PILOT_REPORT.json"
    out.write_text(json.dumps(result,indent=2,ensure_ascii=False)+"\n",encoding="utf-8")
    print(json.dumps(result,indent=2,ensure_ascii=False))
    if result["status"]!="PASS": raise SystemExit(2)

if __name__=="__main__": main()
