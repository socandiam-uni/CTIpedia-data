#!/usr/bin/env python3
from __future__ import annotations

import argparse, json, shutil
from pathlib import Path
from batch_orchestrator_common import atomic_write_json, build_openai_client, read_json, retry_call, sha256_file, utc_now_iso


def main() -> None:
    ap = argparse.ArgumentParser(description="Submit one hash-bound OpenAI Batch part.")
    ap.add_argument("part", type=int)
    ap.add_argument("--parts-dir", required=True)
    ap.add_argument("--state-dir", required=True)
    ap.add_argument("--stem", required=True)
    ap.add_argument("--endpoint", default="/v1/responses")
    ap.add_argument("--completion-window", default="24h")
    ap.add_argument("--job-prefix", required=True)
    ap.add_argument("--allow-resubmit", action="store_true")
    ap.add_argument("--api-max-retries", type=int, default=5)
    ap.add_argument("--api-timeout-seconds", type=float, default=120.0)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    parts_dir = Path(args.parts_dir).resolve(); state_dir = Path(args.state_dir).resolve(); state_dir.mkdir(parents=True, exist_ok=True)
    manifest = read_json(parts_dir / "batch_parts_manifest.json")
    part_meta = next((p for p in manifest.get("parts", []) if int(p.get("part", -1)) == args.part), None)
    if not part_meta: raise SystemExit(f"part {args.part:03d} not in manifest")
    part_file = parts_dir / str(part_meta["filename"])
    if not part_file.exists(): raise FileNotFoundError(part_file)
    part_sha = sha256_file(part_file)
    if part_sha != part_meta.get("sha256"): raise SystemExit("Part hash differs from manifest")
    if manifest.get("endpoint") != args.endpoint: raise SystemExit("Endpoint differs from split manifest")

    bid_path = state_dir / f"batch_id_part_{args.part:03d}.txt"
    rec_path = state_dir / f"batch_submit_part_{args.part:03d}.json"
    if bid_path.exists() and not args.allow_resubmit:
        if not rec_path.exists(): raise SystemExit(f"Existing batch id without submit record: {bid_path}")
        rec = read_json(rec_path)
        problems=[]
        for key, exp in [("batch_file_sha256",part_sha),("manifest_input_sha256",manifest.get("input_sha256")),("endpoint",args.endpoint)]:
            if rec.get(key)!=exp: problems.append(f"{key} mismatch")
        if problems: raise SystemExit("Stale submit state: " + "; ".join(problems))
        print(f"[submit] reuse verified batch_id={rec.get('batch_id')} part={args.part:03d}")
        if args.json: print(json.dumps(rec, ensure_ascii=False))
        return
    if bid_path.exists() and args.allow_resubmit:
        hist = state_dir / "history" / utc_now_iso().replace(":", "-")
        hist.mkdir(parents=True, exist_ok=True)
        for p in state_dir.glob(f"*part_{args.part:03d}.*"):
            shutil.copy2(p, hist / p.name)

    client = build_openai_client(max_retries=0, timeout_seconds=args.api_timeout_seconds)
    def upload_part():
        # Reopen for every retry so a failed attempt cannot leave the file pointer at EOF.
        with part_file.open("rb") as f:
            return client.files.create(file=f, purpose="batch")
    uploaded = retry_call(upload_part, attempts=args.api_max_retries, label="upload batch part")
    batch = retry_call(lambda: client.batches.create(
        input_file_id=uploaded.id, endpoint=args.endpoint, completion_window=args.completion_window,
        metadata={"job":f"{args.job_prefix}_part_{args.part:03d}","part":str(args.part),"source_sha256":part_sha[:32],"input_sha256":str(manifest.get('input_sha256',''))[:32]},
    ), attempts=args.api_max_retries, label="create batch")
    rec={"part":args.part,"batch_file":str(part_file),"batch_file_name":part_file.name,"batch_file_bytes":part_file.stat().st_size,
         "batch_file_sha256":part_sha,"manifest_input_file":manifest.get("input_file"),"manifest_input_sha256":manifest.get("input_sha256"),
         "manifest_version":manifest.get("manifest_version"),"requests":part_meta.get("requests"),"estimated_input_tokens":part_meta.get("estimated_input_tokens"),
         "input_file_id":uploaded.id,"batch_id":batch.id,"status":batch.status,"submitted_at_utc":utc_now_iso(),"endpoint":args.endpoint,
         "completion_window":args.completion_window,"job_prefix":args.job_prefix}
    (state_dir / f"input_file_id_part_{args.part:03d}.txt").write_text(uploaded.id, encoding="utf-8")
    bid_path.write_text(batch.id, encoding="utf-8"); atomic_write_json(rec_path, rec)
    print(f"[submit] part {args.part:03d}: batch_id={batch.id} status={batch.status}")
    if args.json: print(json.dumps(rec, ensure_ascii=False))
if __name__ == "__main__": main()
