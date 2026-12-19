#!/usr/bin/env python3
from __future__ import annotations
import argparse, json
from pathlib import Path
from batch_orchestrator_common import atomic_write_json, build_openai_client, read_json, read_jsonl, request_counts_dict, retry_call, sha256_file, utc_now_iso

# S500 13.11.2026: a batch OpenAI does not finish within the 24-h window ends "expired" (a cancelled one "cancelled").
# Its finished answers are in the output file and are paid; the unfinished requests are in the error file
# (code batch_expired). Such a part is downloaded like a completed one; the merge puts the unfinished requests
# into the retry requests, so only they are sent again.
DOWNLOADABLE_STATUSES = {"completed", "expired", "cancelled"}

def safe_existing(path:Path, marker:dict, file_id:str|None, sha_key:str)->bool:
    return path.exists() and marker.get("output_file_id" if "output" in path.name else "error_file_id")==file_id and marker.get(sha_key)==sha256_file(path)

def main():
    ap=argparse.ArgumentParser(description="Download output/error files of an OpenAI Batch part that has ended (completed, or expired/cancelled with partial results) with safe reuse.")
    ap.add_argument("part",type=int); ap.add_argument("--state-dir",required=True); ap.add_argument("--outputs-dir",required=True); ap.add_argument("--force-redownload",action="store_true"); ap.add_argument("--api-max-retries",type=int,default=5); ap.add_argument("--api-timeout-seconds",type=float,default=120.0); ap.add_argument("--json",action="store_true"); a=ap.parse_args()
    sd=Path(a.state_dir).resolve(); od=Path(a.outputs_dir).resolve(); od.mkdir(parents=True,exist_ok=True)
    submit=read_json(sd/f"batch_submit_part_{a.part:03d}.json"); bid=(sd/f"batch_id_part_{a.part:03d}.txt").read_text(encoding="utf-8").strip()
    client=build_openai_client(max_retries=0,timeout_seconds=a.api_timeout_seconds); b=retry_call(lambda:client.batches.retrieve(bid),attempts=a.api_max_retries,label="retrieve ended batch")
    if b.status not in DOWNLOADABLE_STATUSES: raise SystemExit(f"part {a.part:03d} has not ended with result files; status={b.status}")
    counts=request_counts_dict(b); marker_path=sd/f"batch_download_part_{a.part:03d}.json"; marker=read_json(marker_path) if marker_path.exists() else {}
    out=od/f"batch_output_part_{a.part:03d}.jsonl"; err=od/f"batch_errors_part_{a.part:03d}.jsonl"
    def download(fid,path,label):
        content=retry_call(lambda:client.files.content(fid),attempts=a.api_max_retries,label=f"download {label}"); content.write_to_file(path)
    if b.output_file_id:
        if a.force_redownload or not safe_existing(out,marker,b.output_file_id,"output_sha256"):
            if out.exists() and not a.force_redownload and marker: raise SystemExit(f"Unsafe existing output file: {out}; use --force-redownload")
            if out.exists(): out.unlink()
            download(b.output_file_id,out,"output")
    elif counts["completed"]>0: raise SystemExit("completed requests > 0 but no output_file_id")
    if b.error_file_id:
        if a.force_redownload or not safe_existing(err,marker,b.error_file_id,"error_sha256"):
            if err.exists() and not a.force_redownload and marker: raise SystemExit(f"Unsafe existing error file: {err}; use --force-redownload")
            if err.exists(): err.unlink()
            download(b.error_file_id,err,"errors")
    elif counts["failed"]>0: raise SystemExit("failed requests > 0 but no error_file_id")
    rec={"part":a.part,"batch_id":b.id,"status":b.status,"request_counts":counts,"output_file_id":b.output_file_id,"error_file_id":b.error_file_id,
         "output_path":str(out) if out.exists() else None,"output_sha256":sha256_file(out) if out.exists() else None,"output_lines":len(read_jsonl(out)) if out.exists() else 0,
         "error_path":str(err) if err.exists() else None,"error_sha256":sha256_file(err) if err.exists() else None,"error_lines":len(read_jsonl(err)) if err.exists() else 0,
         "manifest_input_sha256":submit.get("manifest_input_sha256"),"batch_file_sha256":submit.get("batch_file_sha256"),"batch_file_name":submit.get("batch_file_name"),"downloaded_at_utc":utc_now_iso()}
    atomic_write_json(marker_path,rec)
    if b.status=="completed": print(f"[download] part {a.part:03d}: output={rec['output_lines']} errors={rec['error_lines']}")
    else: print(f"[download] part {a.part:03d} ({b.status}, partial): output={rec['output_lines']} errors={rec['error_lines']} of {counts['total']} requests; the unfinished ones go to the retry requests")
    if a.json: print(json.dumps(rec,ensure_ascii=False))
if __name__=="__main__": main()
