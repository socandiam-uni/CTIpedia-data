#!/usr/bin/env python3
from __future__ import annotations
import argparse,csv,json
from collections import Counter
from copy import deepcopy
from datetime import datetime,timezone
from pathlib import Path
from typing import Any

SCRIPT_VERSION='ctipedia_build_ex569_only_handoff_v2_prefilled_terminal'
# Keep accepted prefilled exclusion decisions terminal. EX8 is intentionally not a pre-pipeline code.
TERMINAL={'EX1','EX2','EX3','EX4','EX5','EX6','EX7','EX9'}
REASSESS=set()  # backward-compatible summary field; reopening is disabled
PASS={'PASS_HIGH','PASS_MEDIUM'}
ALLOWED_OVERRIDE={'PROCEED','EX9'}
ALLOWED_FINAL=TERMINAL|{'PROCEED'}

def load_jsonl(p):
    out=[]
    with Path(p).open(encoding='utf-8-sig') as f:
        for line in f:
            if line.strip(): out.append(json.loads(line))
    return out

def save_jsonl(p,rows):
    with Path(p).open('w',encoding='utf-8',newline='\n') as f:
        for r in rows:f.write(json.dumps(r,ensure_ascii=False)+'\n')

def final_decision(r):
    return str((r.get('pdf_resolution') or {}).get('final_decision') or (r.get('screening') or {}).get('exclude_code') or 'PROCEED').strip().upper()

def read_overrides(path):
    if not path:return {}
    out={}
    with Path(path).open(encoding='utf-8-sig',newline='') as f:
        for row in csv.DictReader(f):
            rid=str(row.get('record_id') or '').strip(); dec=str(row.get('final_decision') or '').strip().upper(); p=str(row.get('pdf_path') or row.get('final_pdf_path') or '').strip(); note=str(row.get('note') or row.get('reviewer_note') or '').strip()
            if not rid:continue
            if dec not in ALLOWED_OVERRIDE:raise SystemExit(f'FATAL override {rid}: final_decision must be PROCEED or EX9, got {dec!r}')
            if rid in out:raise SystemExit(f'FATAL duplicate override {rid}')
            out[rid]={'final_decision':dec,'pdf_path':p,'note':note}
    return out

def main():
    ap=argparse.ArgumentParser(description='Build canonical CTIpedia handoff where accepted prefilled EX1-EX7 (except EX8) and EX9 remain terminal; only PROCEED records enter the document pipeline.')
    ap.add_argument('--master',required=True,help='phase1_master_pdf_final_CANONICAL.jsonl')
    ap.add_argument('--pipeline-audit',required=True,help='document_identity_pipeline.jsonl from complete recheck')
    ap.add_argument('--overrides',help='Optional CSV: record_id,final_decision(PROCEED|EX9),pdf_path,note for blocked audit rows')
    ap.add_argument('--output-dir',required=True)
    ap.add_argument('--skip-path-existence-check',action='store_true')
    args=ap.parse_args()
    out=Path(args.output_dir);out.mkdir(parents=True,exist_ok=True)
    master=load_jsonl(args.master); audit_rows=load_jsonl(args.pipeline_audit); overrides=read_overrides(args.overrides)
    master_by={r['record_id']:r for r in master}; audit_by={r['record_id']:r for r in audit_rows}
    if len(master_by)!=len(master):raise SystemExit('FATAL duplicate record_id in master')
    if len(audit_by)!=len(audit_rows):raise SystemExit('FATAL duplicate record_id in audit')
    decisions={rid:final_decision(r) for rid,r in master_by.items()}
    unexpected=Counter(d for d in decisions.values() if d not in ALLOWED_FINAL)
    if unexpected:
        raise SystemExit(f'FATAL unexpected pre-pipeline decisions: {dict(unexpected)}. EX8 belongs to the later full-text gate and must not be silently handled here.')
    expected={rid for rid,d in decisions.items() if d=='PROCEED'}
    invalid_overrides=sorted(set(overrides)-expected)
    if invalid_overrides:
        raise SystemExit(f'FATAL overrides may target PROCEED records only; terminal/unknown override IDs={invalid_overrides[:10]} count={len(invalid_overrides)}')
    missing_audit=sorted(expected-set(audit_by)); extra_audit=sorted(set(audit_by)-expected)
    if missing_audit or extra_audit:
        raise SystemExit(f'FATAL pipeline audit coverage mismatch missing={len(missing_audit)} extra={len(extra_audit)} samples_missing={missing_audit[:10]} samples_extra={extra_audit[:10]}')
    unresolved=[]; updated=[]; mapping=[]; audit_out=[]
    now=datetime.now(timezone.utc).isoformat()
    for original in master:
        rid=original['record_id']; before=final_decision(original); row=deepcopy(original); ov=overrides.get(rid)
        effective=before; chosen_path=''; provenance='source_terminal_prefilled'
        if before in TERMINAL:
            effective=before
        elif before=='PROCEED':
            a=audit_by[rid]
            if ov:
                effective=ov['final_decision']; chosen_path=ov['pdf_path']; provenance='manual_override_after_identity_recheck'
            elif a.get('identity_status') in PASS and a.get('pdf_path'):
                effective='PROCEED'; chosen_path=str(a.get('pdf_path')); provenance='identity_recheck_pass'
            else:
                unresolved.append({'record_id':rid,'prior_final_decision':before,'identity_status':a.get('identity_status'),'identity_reason':a.get('identity_reason'),'pdf_path':a.get('pdf_path'),'recommended_action':a.get('recommended_action')})
                continue
        else:
            raise SystemExit(f'FATAL unexpected final_decision for {rid}: {before}')
        screening=dict(row.get('screening') or {}); routing=dict(row.get('routing') or {})
        old_pdf_resolution=dict(row.get('pdf_resolution') or {})
        if effective=='PROCEED':
            if not chosen_path:
                a=audit_by.get(rid) or {}; chosen_path=str(a.get('pdf_path') or '')
            if not chosen_path: unresolved.append({'record_id':rid,'prior_final_decision':before,'identity_status':'NO_PATH','identity_reason':'PROCEED has no path'}); continue
            if not args.skip_path_existence_check and not Path(chosen_path).exists(): unresolved.append({'record_id':rid,'prior_final_decision':before,'identity_status':'PATH_NOT_FOUND','identity_reason':chosen_path}); continue
            screening['exclude_code']=None
            if screening.get('decision')=='exclude':screening['decision']='maybe_fulltext'
            routing['to_phase2']=True; routing['manual_review_needed']=False
            row['pdf_path']=chosen_path
            local=dict(row.get('local_pdf') or {});local['pdf_path']=chosen_path;local['pdf_source']='ex569_pipeline_handoff';local['path_match_method']='identity_recheck_final';row['local_pdf']=local
            mapping.append({'record_id':rid,'pdf_path':chosen_path})
        else:
            if effective not in TERMINAL:raise SystemExit(f'FATAL internal effective decision {rid}: {effective}')
            screening['decision']='exclude';screening['exclude_code']=effective
            routing['to_phase2']=False;routing['manual_review_needed']=False
            row['pdf_path']=None
            local=dict(row.get('local_pdf') or {});local['pdf_path']=None;local['pdf_source']='ex569_terminal_exclusion';row['local_pdf']=local
        row['screening']=screening;row['routing']=routing
        row['pdf_resolution']={
            **old_pdf_resolution,
            'version':SCRIPT_VERSION,
            'final_decision':effective,
            'terminal_pre_pipeline':effective in TERMINAL,
            'pipeline_document_ready':effective=='PROCEED',
            'resolved_document_path':chosen_path or None,
            'prior_pdf_final_decision':before,
            'prior_content_screen_code_reopened':None,
            'pipeline_reassessment_required':False,
            'decision_provenance':provenance,
            'applied_at_utc':now,
            'reviewer_note':(ov or {}).get('note') or old_pdf_resolution.get('reviewer_note'),
        }
        updated.append(row)
        audit_out.append({'record_id':rid,'prior_pdf_final_decision':before,'effective_final_decision':effective,'path':chosen_path or None,'provenance':provenance})
    if unresolved:
        save_jsonl(out/'handoff_unresolved.jsonl',unresolved)
        with (out/'handoff_unresolved.csv').open('w',encoding='utf-8-sig',newline='') as f:
            cols=['record_id','prior_final_decision','identity_status','identity_reason','pdf_path','recommended_action'];w=csv.DictWriter(f,fieldnames=cols);w.writeheader();w.writerows([{k:r.get(k) for k in cols} for r in unresolved])
        raise SystemExit(f'FATAL: {len(unresolved)} nonterminal records remain unresolved. See handoff_unresolved.csv; resolve with overrides then rerun.')
    if len(updated)!=len(master):raise SystemExit(f'FATAL updated master count {len(updated)} != {len(master)}')
    if len(mapping)!=len({x['record_id'] for x in mapping}):raise SystemExit('FATAL duplicate record IDs in mapping')
    if len({x['pdf_path'].casefold() for x in mapping})!=len(mapping):raise SystemExit('FATAL duplicate document paths in mapping')
    counts=Counter(final_decision(r) for r in updated)
    if any(c not in ALLOWED_FINAL for c in counts):raise SystemExit(f'FATAL forbidden pre-pipeline codes remain: {dict(counts)}')
    mapping.sort(key=lambda x:x['record_id'])
    save_jsonl(out/'phase1_master_pdf_gate_EX569_ONLY.jsonl',updated)
    save_jsonl(out/'phase1_master_pipeline_candidates_EX569_ONLY.jsonl',[r for r in updated if final_decision(r)=='PROCEED'])
    save_jsonl(out/'phase1_master_terminal_EX569_ONLY.jsonl',[r for r in updated if final_decision(r) in TERMINAL])
    save_jsonl(out/'ex569_handoff_audit.jsonl',audit_out)
    with (out/'phase2_manual_pdf_map_EX569_ONLY.csv').open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.DictWriter(f,fieldnames=['record_id','pdf_path']);w.writeheader();w.writerows(mapping)
    summary={'script_version':SCRIPT_VERSION,'records':len(updated),'decision_counts':dict(counts),'mapping_rows':len(mapping),'terminal_codes':sorted(TERMINAL),'reopened_codes':sorted(REASSESS),'status':'PASS'}
    (out/'EX569_HANDOFF_SUMMARY.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(summary,ensure_ascii=False,indent=2))

if __name__=='__main__':main()
