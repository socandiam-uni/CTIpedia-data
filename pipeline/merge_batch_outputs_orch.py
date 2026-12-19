#!/usr/bin/env python3
from __future__ import annotations

import argparse, csv, json
from pathlib import Path
from typing import Any
from batch_orchestrator_common import (
    atomic_write_json, classify_batch_result_row, custom_id_of, read_json, read_jsonl,
    sha256_file, sorted_part_files, unusable_response_reason, utc_now_iso, validate_unique_custom_ids, write_jsonl,
)

# rc4 (G5): retry of a cut-off answer gets twice the output cap, up to this ceiling.
RETRY_MAX_OUTPUT_TOKENS_CEILING = 64000
# S500 13.11.2026: a part whose batch expired (24-h window) or was cancelled is downloaded with its partial results.
# Its unfinished requests are failures that go into the retry requests: error rows with these codes, and any request of
# the part without a result row (listed as a "not returned" failure). OpenAI counts them neither as completed nor
# (on the host) as failed, so the count check leaves them out.
PARTIAL_END_STATUSES = {"expired", "cancelled"}
NOT_RUN_ERROR_CODES = {"batch_expired", "batch_cancelled"}


def _error_code(row: dict[str, Any]) -> str:
    err = row.get("error")
    return str(err.get("code") or "") if isinstance(err, dict) else ""


def main() -> None:
    ap=argparse.ArgumentParser(description="Coverage-safe merge of OpenAI Batch part outputs.")
    ap.add_argument("--input-jsonl",required=True)
    ap.add_argument("--parts-dir",required=True)
    ap.add_argument("--state-dir",required=True)
    ap.add_argument("--outputs-dir",required=True)
    ap.add_argument("--merged",required=True)
    ap.add_argument("--merged-errors",default=None)
    ap.add_argument("--allow-request-failures",action="store_true")
    ap.add_argument("--allow-partial",action="store_true")
    ap.add_argument("--json",action="store_true")
    a=ap.parse_args()
    inp=Path(a.input_jsonl).resolve(); pd=Path(a.parts_dir).resolve(); sd=Path(a.state_dir).resolve(); od=Path(a.outputs_dir).resolve(); merged=Path(a.merged).resolve()
    errmerged=Path(a.merged_errors).resolve() if a.merged_errors else merged.with_name(merged.stem+"_errors.jsonl")
    manifest=read_json(pd/"batch_parts_manifest.json")
    problems=[]
    if manifest.get("input_sha256")!=sha256_file(inp): problems.append("input SHA-256 differs from split manifest")
    input_rows=read_jsonl(inp); problems += validate_unique_custom_ids(input_rows,label="input")
    input_order=[str(custom_id_of(r)) for r in input_rows]; input_by_id={str(custom_id_of(r)):r for r in input_rows}
    expected_parts=[int(p["part"]) for p in manifest.get("parts",[])]
    success_rows=[]; failure_rows=[]; unknown_rows=[]; part_records=[]; not_run_ids=set(); ended_early=[]
    for pmeta in manifest.get("parts",[]):
        part=int(pmeta["part"]); dl=sd/f"batch_download_part_{part:03d}.json"; out=od/f"batch_output_part_{part:03d}.jsonl"; err=od/f"batch_errors_part_{part:03d}.jsonl"
        if not dl.exists():
            if not a.allow_partial: problems.append(f"part {part:03d}: missing download state")
            continue
        d=read_json(dl)
        if d.get("manifest_input_sha256")!=manifest.get("input_sha256"): problems.append(f"part {part:03d}: download input hash mismatch")
        if d.get("batch_file_sha256")!=pmeta.get("sha256"): problems.append(f"part {part:03d}: download part hash mismatch")
        counts=d.get("request_counts") or {}; parsed_success=parsed_failure=parsed_unknown=parsed_unusable=0
        batch_status=str(d.get("status") or "completed"); partial_end=batch_status in PARTIAL_END_STATUSES
        not_run_rows=not_returned=0; part_seen=set()
        for path, source in [(out,"output"),(err,"error")]:
            if not path.exists(): continue
            expected_sha=d.get("output_sha256" if source=="output" else "error_sha256")
            if expected_sha and expected_sha!=sha256_file(path): problems.append(f"part {part:03d}: {source} hash mismatch")
            for row in read_jsonl(path):
                row["__part"]=part; row["__source_kind"]=source
                if custom_id_of(row): part_seen.add(str(custom_id_of(row)))
                cls=classify_batch_result_row(row)
                if source=="error" and cls=="unknown": cls="failure"
                unusable=unusable_response_reason(row) if source=="output" else None
                if unusable:
                    row["__unusable_reason"]=unusable; parsed_unusable+=1
                if partial_end and source=="error" and _error_code(row) in NOT_RUN_ERROR_CODES:
                    not_run_rows+=1; not_run_ids.add(str(custom_id_of(row)))
                if cls=="success": success_rows.append(row); parsed_success+=1
                elif cls=="failure": failure_rows.append(row); parsed_failure+=1
                else: unknown_rows.append(row); parsed_unknown+=1
        if partial_end:
            # requests of the expired/cancelled part without any result row: unfinished as well
            part_ids=[str(x) for x in (pmeta.get("custom_ids") or [])]
            if not part_ids:
                part_file=pd/str(pmeta.get("filename") or "")
                if part_file.is_file() and sha256_file(part_file)==pmeta.get("sha256"): part_ids=[str(custom_id_of(r)) for r in read_jsonl(part_file)]
                else: problems.append(f"part {part:03d}: {batch_status} batch, but its requests cannot be listed (part file missing or changed)")
            for cid in part_ids:
                if cid and cid not in part_seen:
                    failure_rows.append({"custom_id":cid,"response":None,"error":{"code":f"not_returned_{batch_status}","message":f"no result row for this request in the {batch_status} batch of part {part:03d}"},
                                         "__part":part,"__source_kind":"not_returned"})
                    parsed_failure+=1; not_returned+=1; not_run_ids.add(cid); part_seen.add(cid)
            ended_early.append({"part":part,"batch_status":batch_status,"not_run":not_run_rows+not_returned,"not_run_error_rows":not_run_rows,"not_returned":not_returned})
            print(f"[merge] part {part:03d}: batch {batch_status}; {parsed_success} answers kept, {not_run_rows+not_returned} unfinished requests go to the retry requests")
        total=int(counts.get("total",0) or 0); completed=int(counts.get("completed",0) or 0); failed=int(counts.get("failed",0) or 0)
        if total and total!=int(pmeta.get("requests",0)): problems.append(f"part {part:03d}: remote total {total} != manifest requests {pmeta.get('requests')}")
        # OpenAI counts an incomplete or refused answer as completed; the merge counts it as a failure (rc4).
        if "completed" in counts and completed!=parsed_success+parsed_unusable: problems.append(f"part {part:03d}: remote completed {completed} != parsed successes {parsed_success} + unusable answers {parsed_unusable}")
        expected_failed=parsed_failure-parsed_unusable-not_run_rows-not_returned
        # unfinished requests of an expired batch are not counted as failed (host 13.11.2026); accept it if a batch does count them
        allowed_failed={expected_failed} | ({expected_failed+not_run_rows, expected_failed+not_run_rows+not_returned} if partial_end else set())
        if "failed" in counts and failed not in allowed_failed: problems.append(f"part {part:03d}: remote failed {failed} != parsed failures {expected_failed}" + (f" (+{not_run_rows + not_returned} unfinished)" if partial_end else ""))
        part_records.append({"part":part,"expected_requests":pmeta.get("requests"),"batch_status":batch_status,"remote_counts":counts,"parsed_success":parsed_success,"parsed_failure":parsed_failure,
                             "parsed_unusable_answers":parsed_unusable,"parsed_unknown":parsed_unknown,"not_run":not_run_rows+not_returned})

    all_rows=success_rows+failure_rows+unknown_rows
    problems += validate_unique_custom_ids(all_rows,label="combined outputs/errors")
    seen_ids={str(custom_id_of(r)) for r in all_rows if custom_id_of(r)}
    success_ids={str(custom_id_of(r)) for r in success_rows if custom_id_of(r)}
    failure_ids={str(custom_id_of(r)) for r in failure_rows if custom_id_of(r)}
    unknown_ids={str(custom_id_of(r)) for r in unknown_rows if custom_id_of(r)}
    input_ids=set(input_order)
    unknown_to_input=sorted(seen_ids-input_ids); missing=sorted(input_ids-seen_ids)
    if unknown_to_input: problems.append(f"unknown custom_ids in results: {len(unknown_to_input)}")
    if missing and not a.allow_partial: problems.append(f"missing custom_ids: {len(missing)}")
    if unknown_ids: problems.append(f"unclassified result rows: {len(unknown_ids)}")

    order_index={cid:i for i,cid in enumerate(input_order)}
    success_sorted=sorted(success_rows,key=lambda r:order_index.get(str(custom_id_of(r)),10**12))
    failures_sorted=sorted(failure_rows+unknown_rows,key=lambda r:order_index.get(str(custom_id_of(r)),10**12))
    unusable_by_id={str(custom_id_of(r)):r.get("__unusable_reason") for r in failure_rows if r.get("__unusable_reason")}
    retry_rows=[]
    for cid in input_order:
        if not (cid in failure_ids or cid in unknown_ids or (a.allow_partial and cid in set(missing))):
            continue
        req=input_by_id[cid]
        if str(unusable_by_id.get(cid) or "").startswith("incomplete:max_output_tokens"):
            req=json.loads(json.dumps(req))
            body=req.get("body") or {}
            cap=int(body.get("max_output_tokens") or 0)
            if cap:
                body["max_output_tokens"]=min(RETRY_MAX_OUTPUT_TOKENS_CEILING,cap*2)
        retry_rows.append(req)
    coverage={
      "coverage_version":"batch_merge_coverage_v4","created_at_utc":utc_now_iso(),"input_jsonl":str(inp),"input_sha256":sha256_file(inp),
      "expected_requests":len(input_order),"expected_parts":expected_parts,"downloaded_parts":[r["part"] for r in part_records],
      "success_requests":len(success_ids),"failed_requests":len(failure_ids),"unknown_result_requests":len(unknown_ids),"missing_requests":len(missing),
      "duplicate_or_integrity_problems":problems,"unknown_custom_ids":unknown_to_input,"missing_custom_ids":missing,"failed_custom_ids":sorted(failure_ids),
      "unusable_answers":{cid:reason for cid,reason in sorted(unusable_by_id.items())},
      "not_run_requests":len(not_run_ids),"not_run_custom_ids":sorted(not_run_ids),"parts_ended_early":ended_early,
      "parts":part_records,"strict_pass":not problems and not failure_ids and not missing and not unknown_ids,
    }
    cov_path=merged.with_suffix(merged.suffix+".coverage.json"); atomic_write_json(cov_path,coverage)
    retry_path=merged.with_name(merged.stem+"_retry_requests.jsonl"); write_jsonl(retry_path,retry_rows)
    if problems:
        print("[merge] COVERAGE/INTEGRITY PROBLEMS:")
        for x in problems: print("  - "+x)
    if failure_ids and not a.allow_request_failures: problems.append(f"request failures present: {len(failure_ids)}")
    if problems:
        # Preserve diagnostic partial files but do not create the canonical import filename.
        write_jsonl(merged.with_name(merged.stem+"_PARTIAL.jsonl"),success_sorted)
        write_jsonl(errmerged,failures_sorted)
        raise SystemExit(f"Coverage-safe merge failed. Inspect {cov_path} and {retry_path}")
    write_jsonl(merged,success_sorted); write_jsonl(errmerged,failures_sorted)
    record={"merged_path":str(merged),"merged_bytes":merged.stat().st_size,"merged_sha256":sha256_file(merged),"lines":len(success_sorted),
            "errors_path":str(errmerged),"errors_lines":len(failures_sorted),"coverage_path":str(cov_path),"retry_requests_path":str(retry_path),"strict_pass":True}
    atomic_write_json(merged.with_suffix(merged.suffix+".manifest.json"),record)
    print(f"[merge] strict PASS: {len(success_sorted)}/{len(input_order)} requests; wrote {merged}")
    if a.json: print(json.dumps(record,ensure_ascii=False))
if __name__=="__main__": main()
