#!/usr/bin/env python3
from __future__ import annotations
import argparse, json
from collections import Counter
from pathlib import Path
from typing import Any

def models(obj: Any):
    out=[]
    if isinstance(obj,dict):
        if isinstance(obj.get("model"),str): out.append(obj["model"])
        if isinstance(obj.get("response"),dict):
            body=obj["response"].get("body")
            if isinstance(body,dict) and isinstance(body.get("model"),str): out.append(body["model"])
        for k,v in obj.items():
            if k not in {"input","output","text","content"}:
                out.extend(models(v))
    elif isinstance(obj,list):
        for v in obj: out.extend(models(v))
    return out

def main():
    ap=argparse.ArgumentParser(description="Audit model identifiers actually returned by API responses.")
    ap.add_argument("--run-dir",required=True)
    ap.add_argument("--runtime-profile",default=str(Path(__file__).with_name("API_RUNTIME_PROFILE_v4.json")))
    args=ap.parse_args()
    run=Path(args.run_dir); counts=Counter(); sources=[]
    for fp in run.rglob("*"):
        if fp.suffix.lower() not in {".json",".jsonl"}: continue
        if not any(x in fp.name.lower() for x in ("response","result","batch")): continue
        local=Counter()
        try:
            if fp.suffix.lower()==".jsonl":
                with fp.open("r",encoding="utf-8-sig") as f:
                    for line in f:
                        if line.strip():
                            for m in models(json.loads(line)): local[m]+=1
            else:
                for m in models(json.loads(fp.read_text(encoding="utf-8-sig"))): local[m]+=1
        except Exception:
            continue
        if local:
            counts.update(local); sources.append({"path":str(fp),"models":dict(local)})
    profile=json.loads(Path(args.runtime_profile).read_text(encoding="utf-8"))
    configured=set(profile.get("models",{}).values())
    result={
      "runtime_profile":profile.get("profile_version"),
      "configured_models":sorted(configured),
      "returned_model_counts":dict(counts),
      "returned_model_ids_not_equal_to_configured_names":sorted(set(counts)-configured),
      "note":"A returned provider model ID may legitimately be a resolved snapshot/variant of the configured name. Preserve it for audit and compare it between the pilot, stability rerun, and full run; do not silently rewrite it.",
      "source_files":sources,
      "status":"PASS" if counts else "REVIEW_REQUIRED"
    }
    out=run/"API_RETURNED_MODEL_AUDIT.json"
    out.write_text(json.dumps(result,indent=2,ensure_ascii=False)+"\n",encoding="utf-8")
    print(json.dumps(result,indent=2,ensure_ascii=False))
    if not counts: raise SystemExit(2)

if __name__=="__main__": main()
