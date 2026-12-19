#!/usr/bin/env python3
from __future__ import annotations

import argparse, json, os, shutil, subprocess, sys, time
from pathlib import Path
from typing import Any
from batch_orchestrator_common import WorkDirLock, read_json, sha256_file, utc_now_iso

TERMINAL_SUCCESS={"completed"}; TERMINAL_FAILURE={"failed"}
# S500 13.11.2026: two Phase-1 parts ended "expired" (OpenAI finished 98/121 and 107/119 answers within the 24-h window).
# Before, that stopped the run without downloading the finished, paid answers, and a rerun found the same expired batch
# again. Now such a part is downloaded like a completed one; the merge puts its unfinished requests into the retry
# requests and the runner sends only those again (retry round), then reconciles.
TERMINAL_PARTIAL={"expired","cancelled"}
PARTIAL_FILE_WAIT_POLLS=30  # checks to wait for the result files of an expired/cancelled part before the run stops (resumable)
# 16.11.2026: the runner sends the RQ1/RQ2/RQ3 batches side by side, so the organisation's enqueued-token limit is
# shared. A part the API refuses for it waits (doubling, at most TOKEN_LIMIT_MAX_WAIT seconds) and is sent again; it
# stops the run only after --max-token-limit-resubmits refusals in a row (default: about a day of waiting).
TOKEN_LIMIT_MAX_WAIT=1800


def run_cmd(cmd:list[str],capture_json:bool=False)->dict[str,Any]|None:
    print("\n$ "+" ".join(f'"{x}"' if " " in x else x for x in cmd),flush=True)
    p=subprocess.run(cmd,text=True,capture_output=True)
    if p.stdout: print(p.stdout,end="")
    if p.stderr: print(p.stderr,end="",file=sys.stderr)
    if p.returncode!=0: raise SystemExit(f"command failed ({p.returncode}): {' '.join(cmd)}")
    if not capture_json:return None
    for line in reversed(p.stdout.splitlines()):
        line=line.strip()
        if line.startswith("{") and line.endswith("}"): return json.loads(line)
    raise RuntimeError("Expected final JSON object from helper")


def helper(name:str)->Path:
    p=Path(__file__).resolve().parent/name
    if not p.exists():raise FileNotFoundError(p)
    return p


def valid_download(part:int,pmeta:dict[str,Any],manifest:dict[str,Any],state:Path,outputs:Path)->bool:
    dpath=state/f"batch_download_part_{part:03d}.json"; spath=state/f"batch_submit_part_{part:03d}.json"
    if not dpath.exists() or not spath.exists():return False
    d=read_json(dpath); s=read_json(spath)
    if s.get("manifest_input_sha256")!=manifest.get("input_sha256") or s.get("batch_file_sha256")!=pmeta.get("sha256"):raise SystemExit(f"stale submit state for part {part:03d}")
    if d.get("manifest_input_sha256")!=manifest.get("input_sha256") or d.get("batch_file_sha256")!=pmeta.get("sha256"):raise SystemExit(f"stale download state for part {part:03d}")
    for key in ("output","error"):
        path=d.get(f"{key}_path"); h=d.get(f"{key}_sha256")
        if path:
            p=Path(path)
            if not p.exists() or not h or sha256_file(p)!=h:raise SystemExit(f"stale {key} file for part {part:03d}")
    return True


def _token_limit_failure(check:dict[str,Any])->bool:
    """The API refused the batch because the organisation's enqueued-token limit was reached."""
    text=json.dumps(check.get("errors") or {},ensure_ascii=False).lower()
    return "token_limit_exceeded" in text or "enqueued token limit" in text


_EVENTS:list[str]=[]


def note(line:str,progress_file:str|None)->None:
    """Print a line; with --progress-file also keep the latest state and events in that small file (best effort:
    a reader that holds the file open must never stop a batch, so write errors are ignored)."""
    print(line,flush=True)
    if not progress_file:return
    if not line.startswith("[progress]"):
        _EVENTS.append(time.strftime("%H:%M ")+line); del _EVENTS[:-8]
        return
    try:
        target=Path(progress_file); tmp=target.with_name(target.name+f".{os.getpid()}.tmp")
        tmp.write_text("\n".join([time.strftime("%H:%M ")+line,*_EVENTS])+"\n",encoding="utf-8"); os.replace(tmp,target)
    except OSError:
        pass


def run_parts(a,selected:list[dict[str,Any]],manifest:dict[str,Any],parts:Path,state:Path,outputs:Path,inp:Path)->None:
    """Submit, poll and download the selected parts with at most --max-concurrent-parts in flight.

    Resumable like before: a submitted part is reused (submit_batch_part_orch checks the hashes),
    a verified download is skipped. A part that fails for the enqueued-token limit is submitted
    again once fewer parts are in flight; any other failed part stops the run after the
    parts already in flight have been polled to an end state or the poll timeout.
    An expired or cancelled part is downloaded with its partial results (13.11.2026); the merge
    lists its unfinished requests as failures, so they go into the retry requests.
    """
    common=["--api-max-retries",str(a.api_max_retries),"--api-timeout-seconds",str(a.api_timeout_seconds),"--json"]
    queue=[]
    for pmeta in selected:
        part=int(pmeta["part"])
        if valid_download(part,pmeta,manifest,state,outputs):
            print(f"[skip] part {part:03d}: verified download exists");continue
        queue.append(pmeta)
    limit=max(1,int(a.max_concurrent_parts)); resubmits:dict[int,int]={}; force_resubmit:set[int]=set()
    inflight:dict[int,dict[str,Any]]={}; failures:list[str]=[]; not_before:dict[int,float]={}
    total_parts=len(selected); done_parts=total_parts-len(queue); last_counts:dict[int,str]={}
    def est(pm:dict[str,Any])->int: return int(pm.get("estimated_input_tokens") or 0)
    while queue or inflight:
        while queue and not failures and len(inflight)<limit:
            pm=queue[0]
            if a.max_inflight_est_tokens and inflight and sum(est(x["pmeta"]) for x in inflight.values())+est(pm)>a.max_inflight_est_tokens:
                break
            if not_before.get(int(pm["part"]),0.0)>time.monotonic():
                break
            queue.pop(0); part=int(pm["part"])
            submit=[sys.executable,str(helper("submit_batch_part_orch.py")),str(part),"--parts-dir",str(parts),"--state-dir",str(state),"--stem",inp.stem,"--endpoint",a.endpoint,"--completion-window",a.completion_window,"--job-prefix",a.job_prefix,*common]
            if a.allow_resubmit or part in force_resubmit:submit.append("--allow-resubmit")
            force_resubmit.discard(part)
            run_cmd(submit,True)
            inflight[part]={"pmeta":pm,"started":time.monotonic()}
        progressed=False
        for part in sorted(inflight):
            check=run_cmd([sys.executable,str(helper("check_batch_part_orch.py")),str(part),"--state-dir",str(state),*common],True);assert check
            status=str(check.get("status"))
            rc=check.get("request_counts") or {}
            # the result files of an expired/cancelled batch may follow its status by a moment: poll again until they are there
            files_ready=(int(rc.get("completed") or 0)==0 or bool(check.get("output_file_id"))) and (int(rc.get("failed") or 0)==0 or bool(check.get("error_file_id")))
            last_counts[part]=f"{part:03d}:{int(rc.get('completed') or 0)}/{int(rc.get('total') or 0)}"
            if status in TERMINAL_SUCCESS or (status in TERMINAL_PARTIAL and files_ready):
                run_cmd([sys.executable,str(helper("download_batch_part_orch.py")),str(part),"--state-dir",str(state),"--outputs-dir",str(outputs),*common],True)
                inflight.pop(part);progressed=True;done_parts+=1;last_counts.pop(part,None)
                limit=min(max(1,int(a.max_concurrent_parts)),limit+1)  # after a token-limit refusal, back up one part per finished one
                if status in TERMINAL_PARTIAL:
                    note(f"[partial] part {part:03d}: batch {status} with {int(rc.get('completed') or 0)} of {int(rc.get('total') or 0)} answers; "
                         "the finished answers are kept, the unfinished requests go to the retry requests",a.progress_file)
            elif status in TERMINAL_FAILURE:
                pm=inflight.pop(part)["pmeta"];progressed=True
                last_counts.pop(part,None)
                if status=="failed" and _token_limit_failure(check) and resubmits.get(part,0)<a.max_token_limit_resubmits:
                    resubmits[part]=resubmits.get(part,0)+1; force_resubmit.add(part); queue.insert(0,pm)
                    limit=max(1,len(inflight))  # fewer parts side by side from now on
                    wait=min(TOKEN_LIMIT_MAX_WAIT,a.poll_seconds*(2**min(resubmits[part]-1,10)))
                    not_before[part]=time.monotonic()+(0 if inflight else wait)  # with parts in flight, a finished one frees the queue
                    note(f"[requeue] part {part:03d}: enqueued-token limit reached; resubmit {resubmits[part]}/{a.max_token_limit_resubmits}, "
                         f"max concurrent parts now {limit}" + ("" if inflight else f", next try in {wait}s"),a.progress_file)
                else:
                    failures.append(f"part {part:03d} terminal failure={status}")
            elif status in TERMINAL_PARTIAL:
                inflight[part]["file_waits"]=inflight[part].get("file_waits",0)+1
                if inflight[part]["file_waits"]>=PARTIAL_FILE_WAIT_POLLS:
                    inflight.pop(part);failures.append(f"part {part:03d} {status} without result files after {PARTIAL_FILE_WAIT_POLLS} checks; rerun to resume")
                else:
                    print(f"[wait] part {part:03d}: batch {status}, result files not yet available",flush=True)
            elif (time.monotonic()-inflight[part]["started"])>a.max_poll_hours*3600:
                inflight.pop(part);failures.append(f"poll timeout for part {part:03d}; rerun to resume")
        if failures and not inflight:
            raise SystemExit("; ".join(failures)+f"; inspect {state}")
        # one compact line per round, read by the runner for its progress display (16.11.2026)
        note(f"[progress] parts done {done_parts}/{total_parts}; in flight {' '.join(last_counts[p] for p in sorted(last_counts)) or '-'}; queued {len(queue)}",a.progress_file)
        if inflight and not progressed:
            print(f"[sleep] parts in flight {sorted(inflight)} queued {len(queue)}: {a.poll_seconds}s",flush=True);time.sleep(a.poll_seconds)
        elif queue and not inflight and not failures:
            wait=max(1.0,min(float(a.poll_seconds),not_before.get(int(queue[0]["part"]),0.0)-time.monotonic()))
            print(f"[sleep] waiting for the enqueued-token limit, queued {len(queue)}: {int(wait)}s",flush=True);time.sleep(wait)


def main():
    ap=argparse.ArgumentParser(description="Generic, resumable, coverage-safe OpenAI Batch orchestrator for CTIpedia Phase 1/2/3 exports.")
    ap.add_argument("--input-jsonl",required=True); ap.add_argument("--job-prefix",required=True); ap.add_argument("--merged-output",required=True)
    ap.add_argument("--work-dir",default=None,help="Default: <input parent>/batch_orchestration_<input stem>")
    ap.add_argument("--endpoint",default="/v1/responses"); ap.add_argument("--completion-window",default="24h")
    ap.add_argument("--max-est-input-tokens",type=int,default=350000); ap.add_argument("--chars-per-token-fallback",type=float,default=3.0)
    ap.add_argument("--poll-seconds",type=int,default=60); ap.add_argument("--max-poll-hours",type=float,default=26.0)
    ap.add_argument("--start-part",type=int,default=1); ap.add_argument("--stop-part",type=int,default=None)
    ap.add_argument("--dry-run",action="store_true"); ap.add_argument("--force-resplit",action="store_true"); ap.add_argument("--reset-state-on-force-resplit",action="store_true")
    ap.add_argument("--allow-single-over-budget",action="store_true"); ap.add_argument("--allow-resubmit",action="store_true"); ap.add_argument("--allow-request-failures",action="store_true")
    ap.add_argument("--no-merge",action="store_true"); ap.add_argument("--allow-partial-merge",action="store_true")
    ap.add_argument("--api-max-retries",type=int,default=5); ap.add_argument("--api-timeout-seconds",type=float,default=120.0)
    # rc4 (G6): parts run side by side. Before, part n+1 was submitted only after part n had been
    # downloaded, so a phase with k parts took k Batch turnarounds (up to k x 24 h).
    ap.add_argument("--max-concurrent-parts",type=int,default=3,help="parts in flight at the same time (1 = one after the other)")
    ap.add_argument("--max-inflight-est-tokens",type=int,default=0,help="cap on the estimated input tokens of all parts in flight (0 = no cap; for the organisation's enqueued-token limit)")
    ap.add_argument("--progress-file",default=None,help="small text file with the latest progress line and events (the runner shows it while batches run side by side)")
    ap.add_argument("--max-token-limit-resubmits",type=int,default=60,help="resubmissions of a part the API rejected for the enqueued-token limit (waits double up to 30 min; 60 = about a day)")
    a=ap.parse_args()
    inp=Path(a.input_jsonl).resolve(); merged=Path(a.merged_output).resolve()
    if not inp.exists():raise FileNotFoundError(inp)
    if a.completion_window!="24h":raise SystemExit("OpenAI Batch currently supports completion_window=24h; use the default.")
    work=Path(a.work_dir).resolve() if a.work_dir else inp.parent/f"batch_orchestration_{inp.stem}"
    parts=work/"parts"; state=work/"state"; outputs=work/"outputs"
    if a.force_resplit:
        if state.exists() and not a.reset_state_on_force_resplit:raise SystemExit("--force-resplit requires --reset-state-on-force-resplit when state exists")
        if a.reset_state_on_force_resplit:
            for p in (parts,state,outputs):
                if p.exists():shutil.rmtree(p)
            for p in (merged,merged.with_suffix(merged.suffix+".manifest.json"),merged.with_suffix(merged.suffix+".coverage.json")):
                if p.exists():p.unlink()
    work.mkdir(parents=True,exist_ok=True)
    split=[sys.executable,str(helper("split_batch_file_by_tokens.py")),"--input",str(inp),"--out-dir",str(parts),"--stem",inp.stem,"--endpoint",a.endpoint,"--max-est-input-tokens",str(a.max_est_input_tokens),"--chars-per-token-fallback",str(a.chars_per_token_fallback),"--json"]
    if a.force_resplit:split.append("--force")
    if a.allow_single_over_budget:split.append("--allow-single-over-budget")
    manifest=run_cmd(split,True); assert manifest
    all_parts=manifest.get("parts") or []; selected=[p for p in all_parts if int(p["part"])>=a.start_part and (a.stop_part is None or int(p["part"])<=a.stop_part)]
    if not selected:raise SystemExit("No parts selected")
    print(f"[run] input={inp} sha256={sha256_file(inp)[:12]} parts={len(selected)}/{len(all_parts)} work={work}")
    if a.dry_run:
        print("[dry-run] split and manifest validation completed; no API calls.");return
    if not os.environ.get("OPENAI_API_KEY","").strip():raise SystemExit("OPENAI_API_KEY is not set")
    state.mkdir(parents=True,exist_ok=True);outputs.mkdir(parents=True,exist_ok=True)
    # one process per work folder: the runner may start this batch in the background (RQ1-RQ3 side by side) and
    # call it again for the merge; the second call waits for the first instead of touching the same parts
    with WorkDirLock(state/"orchestrator.lock",wait_seconds=min(60.0,float(a.poll_seconds))):
        run_parts(a,selected,manifest,parts,state,outputs,inp)
        selected_numbers={int(p["part"]) for p in selected}; all_numbers={int(p["part"]) for p in all_parts}; partial=selected_numbers!=all_numbers
        if a.no_merge:
            note(f"[progress] parts done {len(selected)}/{len(selected)}; in flight -; queued 0",a.progress_file)
            print("[done] downloads complete; merge disabled",flush=True);return
        if partial and not a.allow_partial_merge:raise SystemExit("Only a part range was processed. Refusing canonical merge; rerun remaining parts or use --no-merge.")
        cmd=[sys.executable,str(helper("merge_batch_outputs_orch.py")),"--input-jsonl",str(inp),"--parts-dir",str(parts),"--state-dir",str(state),"--outputs-dir",str(outputs),"--merged",str(merged),"--json"]
        if a.allow_request_failures:cmd.append("--allow-request-failures")
        if partial:cmd.append("--allow-partial")
        rec=run_cmd(cmd,True);assert rec
        print(f"[done] strict merged output={merged}",flush=True)
if __name__=="__main__":main()
