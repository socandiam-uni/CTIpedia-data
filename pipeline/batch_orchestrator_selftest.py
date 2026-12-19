#!/usr/bin/env python3
from __future__ import annotations
import hashlib, json, subprocess, sys, tempfile, time
from pathlib import Path

ROOT=Path(__file__).resolve().parent

def run(args, expect=0):
    p=subprocess.run([sys.executable,*map(str,args)],text=True,capture_output=True,timeout=600)
    if p.returncode!=expect:
        raise AssertionError(f"return {p.returncode} != {expect}\nSTDOUT\n{p.stdout}\nSTDERR\n{p.stderr}")
    return p

def sha(p): return hashlib.sha256(p.read_bytes()).hexdigest()

def _jsonl(p):
    p=Path(p)
    return [json.loads(x) for x in p.read_text(encoding='utf-8').splitlines() if x.strip()] if p.exists() else []


def expiry_checks(t,checks,fake_env):
    """S500 13.11.2026: two Phase-1 parts ended "expired" (98/121 and 107/119 answers within the 24-h window). Before,
    the run stopped without the finished answers and a rerun found the same expired batch again."""
    import os, shutil
    inp=t/'exp_input.jsonl'
    reqs=[{'custom_id':f'e-{i:02d}','method':'POST','url':'/v1/responses','body':{'model':'gpt-5.6-terra','input':'request number '+str(i)*20}} for i in range(1,10)]
    inp.write_text(''.join(json.dumps(x)+'\n' for x in reqs))
    # Three requests per part on every machine: the split counts tokens with tiktoken where its encoding can be loaded
    # (host, 14.11.2026: parts of 2 with a fixed budget of 150) and chars/3 otherwise (sandbox: parts of 3). The budget
    # is set from the same estimator the split uses, so the expected rounds do not depend on it.
    from split_batch_file_by_tokens import DEFAULT_CHARS_PER_TOKEN_FALLBACK, estimate_tokens, load_encoder
    enc=load_encoder('gpt-5.6-terra')
    est=[estimate_tokens(json.dumps(x)+'\n',enc,DEFAULT_CHARS_PER_TOKEN_FALLBACK) for x in reqs]
    budget=3*max(est)+min(est)//2
    layout_ok=4*min(est)>budget
    def orch(work,merged,env,src=None):
        return subprocess.run([sys.executable,str(ROOT/'run_openai_batch_parts_orchestrator.py'),'--input-jsonl',str(src or inp),'--job-prefix','exp',
                               '--merged-output',str(merged),'--work-dir',str(work),'--max-est-input-tokens',str(budget),'--poll-seconds','0',
                               '--max-concurrent-parts','3'],capture_output=True,text=True,env=env,timeout=600)
    def stats(d): return json.loads((d/'stats.json').read_text()) if (d/'stats.json').exists() else {}
    for variant,extra in (('error_rows',{}),('no_error_rows',{'CTIPEDIA_FAKE_EXPIRE_ERROR_ROWS':'0'}),('counted_failed',{'CTIPEDIA_FAKE_EXPIRE_COUNT_FAILED':'1'}),
                          ('cancelled',{'CTIPEDIA_FAKE_EXPIRE_STATUS':'cancelled'})):
        v=t/f'exp_{variant}'; v.mkdir(); api=v/'api'; work=v/'work'; merged=v/'merged.jsonl'
        env=dict(fake_env,CTIPEDIA_FAKE_OPENAI_DIR=str(api),CTIPEDIA_FAKE_EXPIRE_BATCHES='1',CTIPEDIA_FAKE_EXPIRE_KEEP='1',**extra)
        p=orch(work,merged,env)
        man=json.loads((work/'parts'/'batch_parts_manifest.json').read_text()); first=man['parts'][0]
        if variant=='error_rows':
            sizes=[pm['requests'] for pm in man['parts']]
            checks.append(('expiry_test_layout_three_parts_of_three',layout_ok and sizes==[3,3,3]))
            if sizes!=[3,3,3]: print('layout',man.get('estimator'),est,budget,sizes)
        cov=json.loads(Path(str(merged)+'.coverage.json').read_text()) if Path(str(merged)+'.coverage.json').exists() else {}
        retry=[r['custom_id'] for r in _jsonl(v/'merged_retry_requests.jsonl')]
        partial=[r['custom_id'] for r in _jsonl(v/'merged_PARTIAL.jsonl')]
        dl=json.loads((work/'state'/'batch_download_part_001.json').read_text()) if (work/'state'/'batch_download_part_001.json').exists() else {}
        unfinished=first['custom_ids'][1:]
        ok=(p.returncode!=0 and not merged.exists() and len(man['parts'])>=2 and first['requests']>=2 and retry==unfinished
            and sorted(partial)==sorted(set(r['custom_id'] for r in reqs)-set(unfinished)) and cov.get('duplicate_or_integrity_problems')==[]
            and cov.get('not_run_custom_ids')==sorted(unfinished) and stats(api).get('created')==len(man['parts']) and stats(api).get('expired')==1
            and dl.get('status')==(extra.get('CTIPEDIA_FAKE_EXPIRE_STATUS') or 'expired') and '[partial] part 001' in p.stdout)
        if not ok: print(variant,p.returncode,retry,unfinished,cov.get('duplicate_or_integrity_problems'),stats(api),p.stdout[-1500:],p.stderr[-1500:])
        checks.append((f'expired_part_kept_partial_and_retries_only_unfinished[{variant}]',ok))
        if variant!='error_rows': continue
        # the state the old code left on the host: batch id of the expired part, no download -> a rerun reuses the
        # expired batch (no new batch, nothing paid twice) and downloads its finished answers
        retry_before=(v/'merged_retry_requests.jsonl').read_bytes()
        (work/'state'/'batch_download_part_001.json').unlink()
        for f in ('batch_output_part_001.jsonl','batch_errors_part_001.jsonl'): (work/'outputs'/f).unlink(missing_ok=True)
        for f in ('merged_PARTIAL.jsonl','merged_retry_requests.jsonl'): (v/f).unlink()
        p2=orch(work,merged,env)
        checks.append(('expired_batch_of_old_run_reused_not_resubmitted',p2.returncode!=0 and stats(api).get('created')==len(man['parts'])
                       and '[submit] reuse verified' in p2.stdout and (v/'merged_retry_requests.jsonl').read_bytes()==retry_before))
        # the runner's retry round: only the unfinished requests, then reconcile with the kept answers
        rmerged=v/'merged_retry_01_results.jsonl'
        p3=orch(v/'retry_work',rmerged,env,src=v/'merged_retry_requests.jsonl')
        out=v/'final.jsonl'
        p4=subprocess.run([sys.executable,str(ROOT/'reconcile_batch_retry_outputs.py'),'--input-jsonl',str(inp),'--success-jsonl',str(v/'merged_PARTIAL.jsonl'),
                           '--success-jsonl',str(rmerged),'--output',str(out)],capture_output=True,text=True,timeout=600)
        sent=sum(int(json.loads(b.read_text())['request_counts']['total']) for b in (api/'batches').glob('*.json'))
        checks.append(('expired_retry_round_reconciles_all',p3.returncode==0 and p4.returncode==0 and [r['custom_id'] for r in _jsonl(out)]==[r['custom_id'] for r in reqs]
                       and sent==len(reqs)+len(unfinished)))
    runner_expiry_check(t,checks,fake_env,inp,reqs,budget)


def runner_expiry_check(t,checks,fake_env,inp,reqs,budget):
    """Invoke-CTIBatchCore of the runner (pwsh): an expired part, and an expired retry batch, end in a strict merge."""
    import os, re, shutil
    pwsh=shutil.which('pwsh')
    if not pwsh:
        checks.append(('runner_batch_core_expiry (pwsh missing: SKIP)',True)); print('SKIP runner_batch_core_expiry: pwsh not on PATH'); return
    text=(ROOT/'RUN_CTIpedia_FULL_ONECLICK_EX569.ps1').read_text(encoding='ascii')
    funcs=''.join(re.search(rf'function {fn}\b.*?\n}}\r?\n',text,re.S).group(0) for fn in ('Count-Jsonl','Show-BatchProgressLine','Invoke-PythonLogged','Invoke-CTIBatchCore'))
    funcs="$script:BATCH_LAST_PROGRESS = @{}\n"+funcs
    n_parts=len(json.loads((t/'exp_error_rows'/'work'/'parts'/'batch_parts_manifest.json').read_text())['parts'])
    for case,expire_at in (('main_part','1'),('main_and_retry',f'1,{n_parts+1}')):
        expire=len(expire_at.split(','))
        d=t/f'runner_{case}'; d.mkdir(); (d/'logs').mkdir()
        shutil.copy(inp,d/'phase1_batch.jsonl')
        env=dict(fake_env,CTIPEDIA_FAKE_OPENAI_DIR=str(d/'api'),CTIPEDIA_FAKE_EXPIRE_AT=expire_at,CTIPEDIA_FAKE_EXPIRE_KEEP='1')
        head=(f"$ErrorActionPreference='Stop'\n$PYTHON='{sys.executable}'\n$PIPE='{ROOT}'\n$LOG_DIR='{d/'logs'}'\n"
              f"$BATCH_MAX_EST_TOKENS={budget}; $BATCH_POLL_SECONDS=0;"
              " $BATCH_MAX_POLL_HOURS=25; $BATCH_MAX_RETRY_ROUNDS=3; $BATCH_MAX_CONCURRENT_PARTS=3; $BATCH_MAX_INFLIGHT_EST_TOKENS=0\n")
        body=(f"$cov = Invoke-CTIBatchCore -StepId 'p1' -InputJsonl '{d/'phase1_batch.jsonl'}' -MergedOutput '{d/'phase1_merged.jsonl'}' -JobPrefix 'p1'\n"
              "'RESULT ' + $cov.strict_pass + ' ' + $cov.expected_requests + ' ' + $cov.success_requests\n")
        (d/'case.ps1').write_text(head+funcs+body,encoding='ascii')
        p=subprocess.run([pwsh,'-NoProfile','-File',str(d/'case.ps1')],capture_output=True,text=True,env=env,timeout=600)
        last=[x for x in p.stdout.splitlines() if x.startswith('RESULT ')]
        merged=_jsonl(d/'phase1_merged.jsonl')
        st=json.loads((d/'api'/'stats.json').read_text()) if (d/'api'/'stats.json').exists() else {}
        ok=(p.returncode==0 and last==[f'RESULT True {len(reqs)} {len(reqs)}'] and [r['custom_id'] for r in merged]==[r['custom_id'] for r in reqs]
            and st.get('expired')==expire and (d/'phase1_merged_retry_01_results.jsonl').exists()==(expire==1)
            and (d/'phase1_merged_retry_02_results.jsonl').exists()==(expire==2))
        if not ok: print(case,p.returncode,last,st,p.stdout[-2500:],p.stderr[-2500:])
        checks.append((f'runner_batch_core_expiry[{case}]',ok))
    # 21.11.2026 (full run): the retry rounds of one start are used up (here 1) and the last one expired again. A restart
    # must send the rest in a new round; before, it resumed the finished round, sent nothing and stopped again.
    d=t/'runner_rounds_exhausted'; d.mkdir(); (d/'logs').mkdir()
    shutil.copy(inp,d/'phase1_batch.jsonl')
    env=dict(fake_env,CTIPEDIA_FAKE_OPENAI_DIR=str(d/'api'),CTIPEDIA_FAKE_EXPIRE_AT=f'1,{n_parts+1}',CTIPEDIA_FAKE_EXPIRE_KEEP='1')
    head=(f"$ErrorActionPreference='Stop'\n$PYTHON='{sys.executable}'\n$PIPE='{ROOT}'\n$LOG_DIR='{d/'logs'}'\n"
          f"$BATCH_MAX_EST_TOKENS={budget}; $BATCH_POLL_SECONDS=0;"
          " $BATCH_MAX_POLL_HOURS=25; $BATCH_MAX_RETRY_ROUNDS=1; $BATCH_MAX_CONCURRENT_PARTS=3; $BATCH_MAX_INFLIGHT_EST_TOKENS=0\n")
    body=(f"$cov = Invoke-CTIBatchCore -StepId 'p1' -InputJsonl '{d/'phase1_batch.jsonl'}' -MergedOutput '{d/'phase1_merged.jsonl'}' -JobPrefix 'p1'\n"
          "'RESULT ' + $cov.strict_pass + ' ' + $cov.expected_requests + ' ' + $cov.success_requests\n")
    (d/'case.ps1').write_text(head+funcs+body,encoding='ascii')
    p1=subprocess.run([pwsh,'-NoProfile','-File',str(d/'case.ps1')],capture_output=True,text=True,env=env,timeout=600)
    st1=json.loads((d/'api'/'stats.json').read_text()) if (d/'api'/'stats.json').exists() else {}
    p2=subprocess.run([pwsh,'-NoProfile','-File',str(d/'case.ps1')],capture_output=True,text=True,env=env,timeout=600)
    st2=json.loads((d/'api'/'stats.json').read_text()) if (d/'api'/'stats.json').exists() else {}
    last=[x for x in p2.stdout.splitlines() if x.startswith('RESULT ')]
    merged=_jsonl(d/'phase1_merged.jsonl')
    ok=(p1.returncode!=0 and 'still without an answer' in (p1.stdout+p1.stderr) and st1.get('created')==n_parts+1 and st1.get('expired')==2
        and p2.returncode==0 and last==[f'RESULT True {len(reqs)} {len(reqs)}'] and [r['custom_id'] for r in merged]==[r['custom_id'] for r in reqs]
        and st2.get('created')==n_parts+2 and st2.get('expired')==2 and (d/'phase1_merged_retry_02_results.jsonl').exists()
        and 'was finished by an earlier start' in p2.stdout)
    if not ok: print('rounds_exhausted',p1.returncode,st1,p2.returncode,last,st2,p1.stdout[-1500:],p1.stderr[-1500:],p2.stdout[-2500:],p2.stderr[-2500:])
    checks.append(('runner_batch_core_restart_after_exhausted_rounds',ok))


def lock_reuse_checks(t,checks):
    """21.11.2026 (full run): the Phase-1 lock of 20.11. named pid 17104. Windows hands pids out again (above all after the
    PC was off); if another program has that pid, the old check (pid alive?) waited for it forever. The lock now records
    when its process started, and a lock from before the last boot is stale."""
    import threading, os, types
    import batch_orchestrator_common as b
    d=t/'lock_reuse'; d.mkdir()
    def lock_file(name,rec):
        p=d/name; p.write_text(json.dumps(rec),encoding='utf-8'); return p
    def try_acquire(p,seconds):
        logs=[]; lk=b.WorkDirLock(p,wait_seconds=0.05,log=logs.append); th=threading.Thread(target=lk.acquire,daemon=True); th.start(); th.join(seconds)
        return lk,th,logs
    other=subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)'])
    try:
        real=b.process_start_token(other.pid); now=b.utc_now_iso()
        # 1 the pid runs, but it is another process than the one that wrote the lock -> taken over at once
        p=lock_file('reused.lock',{'pid':other.pid,'started_at_utc':now,'process_start':'linux:other-boot:1'})
        lk,th,logs=try_acquire(p,5); rec=json.loads(p.read_text())
        checks.append(('lock_pid_reused_by_another_process_taken_over',not th.is_alive() and lk.held and rec.get('pid')==os.getpid()
                       and rec.get('process_start')==b.process_start_token(os.getpid()) and any('[lock] taking over' in x for x in logs)))
        lk.release()
        # 2 the writer still runs (same pid, same start) -> waits; 3 a lock written before 21.11.2026 (no start time) -> waits
        waits={}
        for name,rec in (('same',{'pid':other.pid,'started_at_utc':now,'process_start':real}),('old_format',{'pid':other.pid,'started_at_utc':now})):
            p=lock_file(name+'.lock',rec); lk,th,logs=try_acquire(p,0.6)
            waits[name]=(th.is_alive() and not lk.held and any('[wait]' in x for x in logs))
        # 4 a lock written before the last boot -> stale even without a start time and with a running pid
        p=lock_file('before_boot.lock',{'pid':other.pid,'started_at_utc':'2000-01-01T00:00:00Z'})
        lk,th,logs=try_acquire(p,5); before_boot=(not th.is_alive() and lk.held); lk.release()
    finally:
        other.kill(); other.wait()
    time.sleep(0.3)
    checks.append(('lock_of_running_writer_waits[same_start,old_format]',real is not None and waits=={'same':True,'old_format':True}))
    checks.append(('lock_from_before_last_boot_is_stale',before_boot))
    # 5 Windows rules (simulated): no start time readable and access denied -> another user's process; any other
    # reason -> trust the pid, so a running orchestrator is never taken over by mistake
    saved=(b.os,b.pid_alive,b.process_start_token,b._nt_access_denied,b.system_boot_epoch)
    try:
        b.os=types.SimpleNamespace(name='nt',getpid=os.getpid); b.pid_alive=lambda pid:True; b.system_boot_epoch=lambda:None
        rec={'pid':4242,'started_at_utc':b.utc_now_iso(),'process_start':'nt:133000000000000000'}
        res={}
        for case,token,denied in (('denied',None,True),('unreadable',None,False),('other_start','nt:1',False),('same_start','nt:133000000000000000',False)):
            b.process_start_token=lambda pid,_t=token:_t; b._nt_access_denied=lambda pid,_d=denied:_d
            res[case]=b.lock_owner_running(rec)
    finally:
        b.os,b.pid_alive,b.process_start_token,b._nt_access_denied,b.system_boot_epoch=saved
    checks.append(('lock_windows_rules',res=={'denied':False,'unreadable':True,'other_start':False,'same_start':True}))
    if res!={'denied':False,'unreadable':True,'other_start':False,'same_start':True}: print('lock windows rules',res)


def probe_checks(t,checks,fake_env):
    """21.11.2026 (full run): probe_batch_custom_ids.py asks the API once whether the non-ASCII custom_ids of the parts pass
    the batch validation: collects only those IDs, cancels an accepted probe batch, reports a rejection with exit 2, and
    does not stop on a console without UTF-8 (the host's cp1252)."""
    parts=t/'probe'/'work'/'parts'; parts.mkdir(parents=True)
    ids=['00001_plain_ascii','01294_ip_safeguard–an_ai','02751ꯍa_better_model','03910_ai‐based']
    (parts/'phase1_openai_batch_part_001.jsonl').write_text(''.join(json.dumps({'custom_id':c,'method':'POST','url':'/v1/responses',
        'body':{'model':'gpt-5.6-terra','input':'x'}},ensure_ascii=False)+'\n' for c in ids),encoding='utf-8')
    res={}
    for case,extra,code in (('accepted',{'CTIPEDIA_FAKE_BATCH_POLLS':'3'},0),('rejected',{'CTIPEDIA_FAKE_REJECT_NON_ASCII_IDS':'1'},2)):
        api=t/'probe'/f'api_{case}'; out=t/'probe'/f'result_{case}.json'
        env=dict(fake_env,CTIPEDIA_FAKE_OPENAI_DIR=str(api),PYTHONIOENCODING='cp1252',PYTHONUTF8='0',**extra)
        p=subprocess.run([sys.executable,str(ROOT/'probe_batch_custom_ids.py'),'--parts-dir',str(parts),'--out',str(out),'--poll-seconds','0'],
                         capture_output=True,text=True,env=env,timeout=600,encoding='cp1252',errors='replace')
        r=json.loads(out.read_text(encoding='utf-8')) if out.exists() else {}
        st=json.loads((api/'stats.json').read_text()) if (api/'stats.json').exists() else {}
        sent=[json.loads(x)['custom_id'] for f in (api/'files').glob('file-*') for x in f.read_text(encoding='utf-8').splitlines() if x.strip()] if (api/'files').exists() else []
        ok=(p.returncode==code and r.get('custom_ids')==ids[1:] and sorted(sent)==sorted(['probe_ascii_control']+ids[1:]) and st.get('created')==1
            and 'Traceback' not in p.stderr)
        if case=='accepted': ok=ok and r.get('verdict')=='ACCEPTED' and r.get('cancelled') is True and st.get('cancelled')==1 and 'ACCEPTED' in p.stdout
        else: ok=ok and r.get('verdict')=='REJECTED' and len((r.get('errors') or {}).get('data') or [])==3 and 'REJECTED' in p.stdout
        if not ok: print('probe',case,p.returncode,r,st,sent,p.stdout[-1500:],p.stderr[-1500:])
        checks.append((f'custom_id_probe[{case}]',ok))


def parallel_checks(t,checks,fake_env,orch,conc_reqs):
    """16.11.2026 (S500: RQ2/RQ3 waited for hours behind one RQ1 part): batches run side by side.
    - the API refuses for the queue limit more often than the old three resubmits: the part waits and is sent again;
    - a second orchestrator for the same work folder waits for the first (lock), nothing is submitted twice;
    - a lock left by a process that no longer runs is taken over;
    - --progress-file holds the latest progress line."""
    import os, shutil, time
    def reset():
        for d in ('conc_work','fake_api'): shutil.rmtree(t/d,ignore_errors=True)
        (t/'conc_merged.jsonl').unlink(missing_ok=True)
    reset()
    p=orch(['--max-concurrent-parts','1','--progress-file',str(t/'progress.txt')],dict(fake_env,CTIPEDIA_FAKE_TOKEN_LIMIT_FAILS='5'))
    stats=json.loads((t/'fake_api'/'stats.json').read_text()) if (t/'fake_api'/'stats.json').exists() else {}
    prog=(t/'progress.txt').read_text(encoding='utf-8') if (t/'progress.txt').exists() else ''
    if p.returncode!=0: print(p.stdout[-2000:],p.stderr[-2000:])
    checks.append(('token_limit_more_than_three_refusals_waits_and_resends',p.returncode==0 and stats.get('token_limit_failures')==5
                   and p.stdout.count('[requeue] part 001')==5 and 'next try in' in p.stdout and len((t/'conc_merged.jsonl').read_text().splitlines())==6))
    checks.append(('progress_line_and_file',f'[progress] parts done 6/6' in p.stdout and '[progress] parts done' in prog and '[requeue]' in prog))
    # two orchestrators on one work folder: the second waits, then finds every part downloaded
    reset()
    slow=dict(fake_env,CTIPEDIA_FAKE_BATCH_POLLS='4')
    cmd=lambda: [sys.executable,str(ROOT/'run_openai_batch_parts_orchestrator.py'),'--input-jsonl',str(t/'conc_input.jsonl'),'--job-prefix','st',
                 '--merged-output',str(t/'conc_merged.jsonl'),'--work-dir',str(t/'conc_work'),'--max-est-input-tokens','40',
                 '--allow-single-over-budget','--poll-seconds','1','--max-concurrent-parts','2']
    # 17.11.2026 (S500 host: this suite hung for good): the first orchestrator writes to files, not to a pipe nobody
    # reads while the second one runs. A Windows pipe fills after a few KB; the first then blocks while it holds the
    # lock, and the second waits for that lock forever. Every wait here has a time limit.
    out1_path,err1_path=t/'first_stdout.txt',t/'first_stderr.txt'
    with open(out1_path,'w',encoding='utf-8') as fo, open(err1_path,'w',encoding='utf-8') as fe:
        first=subprocess.Popen(cmd()+['--no-merge'],stdout=fo,stderr=fe,text=True,env=slow)
    lock=t/'conc_work'/'state'/'orchestrator.lock'
    for _ in range(200):
        if lock.exists(): break
        time.sleep(0.05)
    try:
        second=subprocess.run(cmd(),capture_output=True,text=True,env=slow,timeout=300)
        first.wait(timeout=300)
    except subprocess.TimeoutExpired:
        first.kill(); first.wait()
        print('second_orchestrator_waits_for_lock: no end within 300 s')
        checks.append(('second_orchestrator_waits_for_lock (time limit)',False)); reset(); return
    out1,err1=out1_path.read_text(encoding='utf-8'),err1_path.read_text(encoding='utf-8')
    stats=json.loads((t/'fake_api'/'stats.json').read_text())
    if second.returncode!=0 or first.returncode!=0: print(out1[-1500:],err1[-1500:],second.stdout[-1500:],second.stderr[-1500:])
    checks.append(('second_orchestrator_waits_for_lock',first.returncode==0 and second.returncode==0 and '[wait] another orchestrator' in second.stdout
                   and second.stdout.count('[skip] part')==6 and stats.get('created')==6 and not lock.exists()
                   and len((t/'conc_merged.jsonl').read_text().splitlines())==6))
    # a lock of a process that no longer runs
    reset()
    (t/'conc_work'/'state').mkdir(parents=True)
    dead=subprocess.Popen([sys.executable,'-c','pass']); dead.wait()
    (t/'conc_work'/'state'/'orchestrator.lock').write_text(json.dumps({'pid':dead.pid}))
    p=orch(['--max-concurrent-parts','3'],fake_env)
    checks.append(('stale_lock_taken_over',p.returncode==0 and '[wait] another' not in p.stdout and len((t/'conc_merged.jsonl').read_text().splitlines())==6))
    reset()


def runner_parallel_check(t,checks,fake_env):
    """Runner (pwsh): Invoke-CTIBatchParallel sends three batches side by side; the batch cores afterwards merge
    without sending anything again."""
    import re, shutil
    pwsh=shutil.which('pwsh')
    if not pwsh:
        checks.append(('runner_batches_side_by_side (pwsh missing: SKIP)',True)); print('SKIP runner_batches_side_by_side: pwsh not on PATH'); return
    text=(ROOT/'RUN_CTIpedia_FULL_ONECLICK_EX569.ps1').read_text(encoding='ascii')
    funcs="$script:BATCH_LAST_PROGRESS = @{}\n"+''.join(re.search(rf'function {fn}\b.*?\n}}\r?\n',text,re.S).group(0) for fn in (
        'Count-Jsonl','Show-BatchProgressLine','Invoke-PythonLogged','Invoke-CTIBatchCore','ConvertTo-ProcessArgumentString','Invoke-CTIBatchParallel'))
    d=t/'runner_parallel'; d.mkdir(); (d/'logs').mkdir()
    specs=[]
    for k in ('rq1','rq2','rq3'):
        rows=[{'custom_id':f'{k}-{i}','method':'POST','url':'/v1/responses','body':{'model':'gpt-6.1-terra','input':f'{k} request number {i}'}} for i in range(1,5)]
        (d/k).mkdir(); (d/k/'batch.jsonl').write_text('\n'.join(json.dumps(x) for x in rows)+'\n')
        specs.append(f"@{{ StepId='{k}_batch'; InputJsonl='{d/k/'batch.jsonl'}'; MergedOutput='{d/k/'results.jsonl'}'; JobPrefix='{k}' }}")
    env=dict(fake_env,CTIPEDIA_FAKE_OPENAI_DIR=str(d/'api'),CTIPEDIA_FAKE_BATCH_POLLS='3',CTIPEDIA_BATCH_PARALLEL_WAIT_SECONDS='1')
    head=(f"$ErrorActionPreference='Stop'\n$PYTHON='{sys.executable}'\n$PIPE='{ROOT}'\n$LOG_DIR='{d/'logs'}'\n"
          "$BATCH_MAX_EST_TOKENS=1000; $BATCH_POLL_SECONDS=1; $BATCH_MAX_POLL_HOURS=25; $BATCH_MAX_RETRY_ROUNDS=3; $BATCH_MAX_CONCURRENT_PARTS=1;"
          " $BATCH_MAX_INFLIGHT_EST_TOKENS=0; $BATCH_REUSE_IDENTICAL_REQUESTS=$true\n"
          "function Test-StepDone([string]$StepId) { return $false }\n")
    body=("$specs = @(" + ",".join(specs) + ")\nInvoke-CTIBatchParallel -Specs $specs\n"
          "foreach ($s in $specs) { $cov = Invoke-CTIBatchCore -StepId $s.StepId -InputJsonl $s.InputJsonl -MergedOutput $s.MergedOutput -JobPrefix $s.JobPrefix; "
          "'RESULT ' + $s.StepId + ' ' + $cov.strict_pass + ' ' + $cov.success_requests }\n")
    (d/'case.ps1').write_text(head+funcs+body,encoding='ascii')
    p=subprocess.run([pwsh,'-NoProfile','-File',str(d/'case.ps1')],capture_output=True,text=True,env=env,timeout=600)
    st=json.loads((d/'api'/'stats.json').read_text()) if (d/'api'/'stats.json').exists() else {}
    res=[x for x in p.stdout.splitlines() if x.startswith('RESULT ')]
    n_parts=sum(len(json.loads((d/k/'batch_orchestration_batch'/'parts'/'batch_parts_manifest.json').read_text())['parts'])
                for k in ('rq1','rq2','rq3') if (d/k/'batch_orchestration_batch'/'parts'/'batch_parts_manifest.json').exists())
    # one part in flight per track ($BATCH_MAX_CONCURRENT_PARTS=1): more than one in flight means the tracks overlapped
    ok=(p.returncode==0 and res==['RESULT rq1_batch True 4','RESULT rq2_batch True 4','RESULT rq3_batch True 4']
        and n_parts>=3 and st.get('created')==n_parts and st.get('max_inflight',0)>=2 and 'Batches laufen parallel' in p.stdout and p.stdout.count('alle Teile heruntergeladen')==3
        and '[progress]' in p.stdout and all((d/'logs'/f'{k}_batch_parallel.log').exists() for k in ('rq1','rq2','rq3')))
    if not ok: print(p.returncode,res,st,p.stdout[-3000:],p.stderr[-2500:])
    checks.append(('runner_batches_side_by_side',ok))


def main():
    checks=[]
    with tempfile.TemporaryDirectory(prefix='cti_batch_selftest_') as td:
        t=Path(td); inp=t/'input.jsonl'
        reqs=[{'custom_id':f'id-{i}','method':'POST','url':'/v1/responses','body':{'model':'gpt-5.6-terra','input':'hello '+str(i)}} for i in range(1,5)]
        inp.write_text('\n'.join(json.dumps(x) for x in reqs)+'\n')
        parts=t/'parts'
        run([ROOT/'split_batch_file_by_tokens.py','--input',inp,'--out-dir',parts,'--max-est-input-tokens','100000'])
        m=json.loads((parts/'batch_parts_manifest.json').read_text()); checks.append(('split_preserves_requests',m['total_requests']==4))
        checks.append(('split_no_line_fragmentation',sum(p['requests'] for p in m['parts'])==4))
        state=t/'state'; out=t/'outputs'; state.mkdir(); out.mkdir()
        for pm in m['parts']:
            part=pm['part']; rows=[{'custom_id':cid,'response':{'status_code':200,'body':{'id':'r'}},'error':None} for cid in pm['custom_ids']]
            op=out/f'batch_output_part_{part:03d}.jsonl'; op.write_text('\n'.join(json.dumps(x) for x in rows)+'\n')
            d={'manifest_input_sha256':m['input_sha256'],'batch_file_sha256':pm['sha256'],'request_counts':{'total':len(rows),'completed':len(rows),'failed':0},'output_path':str(op),'output_sha256':sha(op),'error_path':None,'error_sha256':None}
            (state/f'batch_download_part_{part:03d}.json').write_text(json.dumps(d))
        merged=t/'merged.jsonl'
        run([ROOT/'merge_batch_outputs_orch.py','--input-jsonl',inp,'--parts-dir',parts,'--state-dir',state,'--outputs-dir',out,'--merged',merged])
        checks.append(('strict_merge_count',len(merged.read_text().splitlines())==4))
        cov=json.loads((Path(str(merged)+'.coverage.json')).read_text()); checks.append(('strict_coverage',cov['strict_pass'] is True))
        # Missing part/download state must not create a canonical merge.
        import shutil
        missing_state=t/'state_missing'; shutil.copytree(state, missing_state)
        last_part=m['parts'][-1]['part']; (missing_state/f'batch_download_part_{last_part:03d}.json').unlink()
        missing_merge=t/'missing.jsonl'
        p_missing=subprocess.run([sys.executable,str(ROOT/'merge_batch_outputs_orch.py'),'--input-jsonl',str(inp),'--parts-dir',str(parts),'--state-dir',str(missing_state),'--outputs-dir',str(out),'--merged',str(missing_merge)],capture_output=True,text=True,timeout=600)
        checks.append(('partial_merge_blocked',p_missing.returncode!=0 and not missing_merge.exists()))
        # Duplicate custom_id rejected by splitter.
        dup=t/'dup.jsonl'; dup.write_text(json.dumps(reqs[0])+'\n'+json.dumps(reqs[0])+'\n')
        p=subprocess.run([sys.executable,str(ROOT/'split_batch_file_by_tokens.py'),'--input',str(dup),'--out-dir',str(t/'dup_parts')],capture_output=True,text=True,timeout=600)
        checks.append(('duplicate_rejected',p.returncode!=0))
        # Failure creates retry and refuses canonical output.
        pm=m['parts'][0]; part=pm['part']; op=out/f'batch_output_part_{part:03d}.jsonl'; rows=[json.loads(x) for x in op.read_text().splitlines()]
        failed_id=rows[0]['custom_id']; op.write_text('\n'.join(json.dumps(x) for x in rows[1:])+('\n' if rows[1:] else ''))
        ep=out/f'batch_errors_part_{part:03d}.jsonl'; ep.write_text(json.dumps({'custom_id':failed_id,'error':{'code':'synthetic'}})+'\n')
        dp=state/f'batch_download_part_{part:03d}.json'; d=json.loads(dp.read_text()); d['request_counts']={'total':pm['requests'],'completed':pm['requests']-1,'failed':1}; d['output_sha256']=sha(op); d['error_path']=str(ep); d['error_sha256']=sha(ep); dp.write_text(json.dumps(d))
        failed_merge=t/'failed.jsonl'; p=subprocess.run([sys.executable,str(ROOT/'merge_batch_outputs_orch.py'),'--input-jsonl',str(inp),'--parts-dir',str(parts),'--state-dir',str(state),'--outputs-dir',str(out),'--merged',str(failed_merge)],capture_output=True,text=True,timeout=600)
        checks.append(('request_failure_hard_stop',p.returncode!=0 and not failed_merge.exists()))
        retry=t/'failed_retry_requests.jsonl'; checks.append(('retry_file_exact',retry.exists() and failed_id in retry.read_text()))
        # Simulate successful retry and reconcile with original partial output.
        retry_success=t/'retry_success.jsonl'
        retry_success.write_text(json.dumps({'custom_id':failed_id,'response':{'status_code':200,'body':{'id':'retry'}},'error':None})+'\n')
        reconciled=t/'reconciled.jsonl'
        run([ROOT/'reconcile_batch_retry_outputs.py','--input-jsonl',inp,'--success-jsonl',t/'failed_PARTIAL.jsonl','--success-jsonl',retry_success,'--output',reconciled])
        checks.append(('retry_reconciliation',reconciled.exists() and len(reconciled.read_text().splitlines())==4))
        # rc4 (G5): an answer cut off at max_output_tokens counts as failure; its retry gets twice the cap.
        inc_inp=t/'inc_input.jsonl'
        inc_reqs=[{'custom_id':f'inc-{i}','method':'POST','url':'/v1/responses','body':{'model':'gpt-5.6-terra','input':'x'+str(i),'max_output_tokens':4500}} for i in range(1,3)]
        inc_inp.write_text('\n'.join(json.dumps(x) for x in inc_reqs)+'\n')
        inc_parts=t/'inc_parts'; run([ROOT/'split_batch_file_by_tokens.py','--input',inc_inp,'--out-dir',inc_parts,'--max-est-input-tokens','100000'])
        im=json.loads((inc_parts/'batch_parts_manifest.json').read_text()); inc_state=t/'inc_state'; inc_out=t/'inc_out'; inc_state.mkdir(); inc_out.mkdir()
        for pm2 in im['parts']:
            part2=pm2['part']
            rows2=[{'custom_id':'inc-1','response':{'status_code':200,'body':{'id':'a','status':'completed','output':[]}},'error':None},
                   {'custom_id':'inc-2','response':{'status_code':200,'body':{'id':'b','status':'incomplete','incomplete_details':{'reason':'max_output_tokens'},'output':[]}},'error':None}]
            op2=inc_out/f'batch_output_part_{part2:03d}.jsonl'; op2.write_text('\n'.join(json.dumps(x) for x in rows2)+'\n')
            d2={'manifest_input_sha256':im['input_sha256'],'batch_file_sha256':pm2['sha256'],'request_counts':{'total':2,'completed':2,'failed':0},'output_path':str(op2),'output_sha256':sha(op2),'error_path':None,'error_sha256':None}
            (inc_state/f'batch_download_part_{part2:03d}.json').write_text(json.dumps(d2))
        inc_merged=t/'inc_merged.jsonl'
        p=subprocess.run([sys.executable,str(ROOT/'merge_batch_outputs_orch.py'),'--input-jsonl',str(inc_inp),'--parts-dir',str(inc_parts),'--state-dir',str(inc_state),'--outputs-dir',str(inc_out),'--merged',str(inc_merged)],capture_output=True,text=True,timeout=600)
        inc_retry=[json.loads(x) for x in (t/'inc_merged_retry_requests.jsonl').read_text().splitlines() if x.strip()]
        checks.append(('incomplete_answer_is_failure',p.returncode!=0 and not inc_merged.exists() and [r['custom_id'] for r in inc_retry]==['inc-2']))
        checks.append(('incomplete_retry_doubles_cap',inc_retry and inc_retry[0]['body']['max_output_tokens']==9000))
        # rc4 (G6): parts run side by side against the offline fake API; token-limit failures are resubmitted.
        import os
        fake_env=dict(os.environ,PYTHONPATH=str(ROOT/'selftest_fakes')+os.pathsep+os.environ.get('PYTHONPATH',''),OPENAI_API_KEY='sk-fake-selftest',
                      CTIPEDIA_FAKE_OPENAI_DIR=str(t/'fake_api'),CTIPEDIA_FAKE_BATCH_POLLS='2')
        conc_inp=t/'conc_input.jsonl'
        conc_reqs=[{'custom_id':f'c-{i}','method':'POST','url':'/v1/responses','body':{'model':'gpt-5.6-terra','input':'request number '+str(i)}} for i in range(1,7)]
        conc_inp.write_text('\n'.join(json.dumps(x) for x in conc_reqs)+'\n')
        def orch(extra,env):
            return subprocess.run([sys.executable,str(ROOT/'run_openai_batch_parts_orchestrator.py'),'--input-jsonl',str(conc_inp),'--job-prefix','st',
                                   '--merged-output',str(t/'conc_merged.jsonl'),'--work-dir',str(t/'conc_work'),'--max-est-input-tokens','40',
                                   '--allow-single-over-budget','--poll-seconds','0',*extra],capture_output=True,text=True,env=env,timeout=600)
        p=orch(['--max-concurrent-parts','3'],fake_env)
        stats=json.loads((t/'fake_api'/'stats.json').read_text()) if (t/'fake_api'/'stats.json').exists() else {}
        merged_ids=sorted(json.loads(x)['custom_id'] for x in (t/'conc_merged.jsonl').read_text().splitlines() if x.strip()) if (t/'conc_merged.jsonl').exists() else []
        if p.returncode!=0: print(p.stdout[-2000:],p.stderr[-2000:])
        checks.append(('concurrent_parts_in_flight',p.returncode==0 and stats.get('created')==6 and stats.get('max_inflight')==3 and merged_ids==sorted(r['custom_id'] for r in conc_reqs)))
        import shutil as _sh
        for d in ('conc_work','fake_api'): _sh.rmtree(t/d,ignore_errors=True)
        (t/'conc_merged.jsonl').unlink(missing_ok=True)
        p=orch(['--max-concurrent-parts','3'],dict(fake_env,CTIPEDIA_FAKE_TOKEN_LIMIT_FAILS='2'))
        stats=json.loads((t/'fake_api'/'stats.json').read_text()) if (t/'fake_api'/'stats.json').exists() else {}
        if p.returncode!=0: print(p.stdout[-2000:],p.stderr[-2000:])
        checks.append(('token_limit_parts_resubmitted',p.returncode==0 and stats.get('token_limit_failures')==2 and stats.get('created')==8 and '[requeue]' in p.stdout
                       and len((t/'conc_merged.jsonl').read_text().splitlines())==6))
        parallel_checks(t,checks,fake_env,orch,conc_reqs)
        expiry_checks(t,checks,fake_env)
        runner_parallel_check(t,checks,fake_env)
        probe_checks(t,checks,fake_env)
        sys.path.insert(0,str(ROOT)); lock_reuse_checks(t,checks)
        # Dry run needs no API package/key.
        p=run([ROOT/'run_openai_batch_parts_orchestrator.py','--input-jsonl',inp,'--job-prefix','selftest','--merged-output',t/'x.jsonl','--work-dir',t/'dry','--dry-run'])
        checks.append(('dry_run_without_api',p.returncode==0))
    failed=[name for name,ok in checks if not ok]
    for name,ok in checks: print(f"{'PASS' if ok else 'FAIL'} {name}")
    if failed: raise SystemExit('failed: '+', '.join(failed))
    print(f"PASS {len(checks)}/{len(checks)}")
if __name__=='__main__': main()
