#!/usr/bin/env python3
from __future__ import annotations

import argparse
import csv
import json
import re
from collections import Counter
from pathlib import Path
from typing import Any

import check_pdf_identity_gate_v3_2 as ident
from slr_core import document_basic_metadata, extract_document_pages_for_evidence

SCRIPT_VERSION = "ctipedia_recheck_documents_ex569_v2_prefilled_terminal"
# Accepted prefilled exclusions are terminal and must never be reopened by the document-identity stage.
TERMINAL_PREPIPELINE = {"EX1", "EX2", "EX3", "EX4", "EX5", "EX6", "EX7", "EX9"}
REASSESS_IN_PIPELINE: set[str] = set()
ALLOWED_PREPIPELINE_DECISIONS = TERMINAL_PREPIPELINE | {"PROCEED"}
SUPPORTED = {".pdf", ".xml", ".nxml"}
PASS = {"PASS_HIGH", "PASS_MEDIUM"}
STATUS_RANK = {"PASS_HIGH": 5, "PASS_MEDIUM": 4, "REVIEW": 3, "FAIL": 2, "UNVERIFIABLE": 1}


def load_jsonl(path: str | Path) -> list[dict[str, Any]]:
    rows=[]
    with Path(path).open("r", encoding="utf-8-sig") as f:
        for line in f:
            if line.strip(): rows.append(json.loads(line))
    return rows


def save_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    with path.open("w", encoding="utf-8", newline="\n") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False)+"\n")


def save_json(path: Path, obj: Any) -> None:
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")


def final_decision(r: dict[str, Any]) -> str:
    return str((r.get("pdf_resolution") or {}).get("final_decision") or (r.get("screening") or {}).get("exclude_code") or "PROCEED").strip().upper()


def short_id(rid: str) -> str:
    m=re.match(r"^(\d{5})(?:_|$)", rid)
    return m.group(1) if m else ""


def read_mapping(path: str | None) -> dict[str,str]:
    if not path: return {}
    rows, _ = ident.load_manual_map(path)
    out={}
    for r in rows:
        rid=str(r.get("record_id") or "").strip(); p=str(r.get("pdf_path") or "").strip()
        if rid and p: out[rid]=p
    return out


def index_documents(root: Path) -> dict[str, Any]:
    files=sorted([p for p in root.rglob("*") if p.is_file() and p.suffix.lower() in SUPPORTED], key=lambda p:str(p).lower())
    by_numeric: dict[str,list[Path]]={}
    by_name: dict[str,list[Path]]={}
    by_stem: dict[str,list[Path]]={}
    ext=Counter()
    for p in files:
        ext[p.suffix.lower()]+=1
        by_name.setdefault(p.name.casefold(),[]).append(p)
        by_stem.setdefault(p.stem.casefold(),[]).append(p)
        m=re.match(r"^(\d{5})(?:_|$)", p.stem)
        if m: by_numeric.setdefault(m.group(1),[]).append(p)
    return {"files":files,"by_numeric":by_numeric,"by_name":by_name,"by_stem":by_stem,"extensions":dict(ext)}


def locate_candidates(record: dict[str, Any], existing_map: dict[str,str], idx: dict[str,Any]) -> tuple[list[Path],str]:
    rid=str(record["record_id"])
    # 1) final/current mapping if physically present
    p0=existing_map.get(rid)
    if p0 and Path(p0).exists():
        return [Path(p0).resolve()], "existing_mapping"
    # 2) any retained paths in master (normally absent for prior terminal exclusions)
    for raw in [record.get("pdf_path"), (record.get("local_pdf") or {}).get("pdf_path")]:
        if raw and Path(str(raw)).exists(): return [Path(str(raw)).resolve()], "master_path"
    # 3) exact numeric short-ID. This is the canonical local corpus naming convention.
    sid=short_id(rid)
    if sid:
        vals=[p.resolve() for p in idx["by_numeric"].get(sid,[]) if p.exists()]
        if vals: return vals, "pdfdir_numeric_record_id"
    # 4) exact prior basename/stem rebasing if a stale path was retained
    for raw in [p0, record.get("pdf_path"), (record.get("local_pdf") or {}).get("pdf_path")]:
        if not raw: continue
        rp=Path(str(raw))
        vals=idx["by_name"].get(rp.name.casefold(),[])
        if vals: return [p.resolve() for p in vals], "pdfdir_rebased_basename"
        vals=idx["by_stem"].get(rp.stem.casefold(),[])
        if vals: return [p.resolve() for p in vals], "pdfdir_rebased_stem"
    return [], "not_found"


def audit_xml(record: dict[str,Any], path: Path, args: argparse.Namespace) -> dict[str,Any]:
    base={
        "record_id":record.get("record_id"), "expected_title":record.get("title"), "expected_doi":record.get("doi"),
        "expected_year":record.get("year"), "expected_authors":ident.expected_authors(record), "pdf_path":str(path),
        "pdf_link_method":record.get("pdf_match_method"), "pdf_link_score":record.get("pdf_match_score"),
    }
    try:
        meta=document_basic_metadata(path, backend="auto")
        pages, backend, extraction_error=extract_document_pages_for_evidence(path,max_pages_to_scan=args.max_pages,backend="auto",min_chars=1,min_english_ratio=0.0)
    except Exception as exc:
        return {**base,"pdf_exists":True,"identity_status":"UNVERIFIABLE","identity_reason":f"xml_extract_failed:{exc}","recommended_action":"repair_or_manual_xml_identity","identity_final_ready":False,"identity_source":"xml"}
    chars=ident.text_chars(pages)
    best=ident.best_title_match(str(record.get("title") or ""),pages,metadata_title="")
    direct=ident.direct_title_occurrence(str(record.get("title") or ""),pages)
    first_page_text=str(next((p.get("text") for p in pages if int(p.get("page") or 0)==1),"") or "")
    all_text="\n".join(str(p.get("text") or "") for p in pages)
    author_score, matched=ident.author_overlap_score(ident.expected_authors(record),first_page_text)
    ymatch, detected_years=ident.year_match(record.get("year"),first_page_text,{})
    # XML often stores DOI in <article-id> metadata rather than visible section text.
    try:
        raw_xml = path.read_text(encoding="utf-8", errors="replace")
    except Exception:
        raw_xml = ""
    detected_dois=ident.extract_dois(all_text + "\n" + raw_xml)
    strong_dois=ident.extract_dois(first_page_text[:8000] + "\n" + raw_xml[:40000])
    status,reason,action,ready=ident.decide_identity(
        expected_title=str(record.get("title") or ""),expected_doi=record.get("doi"),title_match=best,title_direct=direct,
        author_score=author_score,year_ok=ymatch,detected_dois=detected_dois,strong_detected_dois=strong_dois,
        chars=chars,pages_total=int(meta.get("pages_total") or len(pages)),container_flag=False,extraction_error=extraction_error,
        ocr_attempted=False,ocr_error=None)
    return {
        **base,"pdf_exists":True,"pages_total":meta.get("pages_total") or len(pages),"size_mb":meta.get("size_mb"),
        "detected_title":ident.normalize_space(str(best.get("text") or "")),"detected_title_page":best.get("page"),"detected_title_source":best.get("source"),
        "title_similarity":round(float(best.get("score") or 0.0),4),"title_direct_match":bool(direct.get("found")),"title_direct_match_page":direct.get("page"),
        "detected_dois":detected_dois,"strong_detected_dois":strong_dois,
        "doi_match":bool(ident.doi_norm(record.get("doi")) and ident.doi_norm(record.get("doi")) in detected_dois),
        "doi_strong_match":bool(ident.doi_norm(record.get("doi")) and ident.doi_norm(record.get("doi")) in strong_dois),
        "author_similarity":author_score,"matched_author_surnames":matched,"detected_years":detected_years,"year_match":ymatch,
        "pages_checked":len(pages),"identity_text_chars":chars,"identity_source":backend or "xml","ocr_attempted":False,"ocr_error":None,
        "document_scope":"structured_xml_article","identity_status":status,"identity_reason":reason,"recommended_action":action,"identity_final_ready":bool(ready),
    }


def audit_any(record: dict[str,Any], path: Path, args: argparse.Namespace) -> dict[str,Any]:
    rr=dict(record); rr["pdf_path"]=str(path)
    if path.suffix.lower() in {".xml",".nxml"}: return audit_xml(rr,path,args)
    return ident.audit_one(rr,args)


def choose_candidate(record: dict[str,Any], paths: list[Path], args: argparse.Namespace) -> tuple[dict[str,Any],list[dict[str,Any]]]:
    if not paths:
        row={"record_id":record.get("record_id"),"expected_title":record.get("title"),"expected_doi":record.get("doi"),"expected_year":record.get("year"),"pdf_path":None,"identity_status":"UNVERIFIABLE","identity_reason":"missing_document_path","recommended_action":"locate_document_or_EX9","identity_final_ready":False}
        return row,[]
    results=[]
    for p in paths:
        x=audit_any(record,p,args); x["candidate_path"]=str(p); results.append(x)
    results.sort(key=lambda x:(STATUS_RANK.get(str(x.get("identity_status")),0),1 if x.get("doi_strong_match") else 0,float(x.get("title_similarity") or 0),float(x.get("author_similarity") or 0)),reverse=True)
    best=dict(results[0])
    if len(results)>1:
        best["candidate_count"]=len(results)
        best["candidate_paths"]=[str(x.get("candidate_path")) for x in results]
        a=results[0]; b=results[1]
        # Do not auto-select two essentially tied documents.
        if STATUS_RANK.get(str(a.get("identity_status")),0)==STATUS_RANK.get(str(b.get("identity_status")),0) and abs(float(a.get("title_similarity") or 0)-float(b.get("title_similarity") or 0))<0.02 and bool(a.get("doi_strong_match"))==bool(b.get("doi_strong_match")):
            best["identity_status"]="REVIEW"; best["identity_final_ready"]=False
            best["recommended_action"]="manual_check_ambiguous_multiple_local_documents"
            best["identity_reason"]="ambiguous_multiple_local_documents;"+str(best.get("identity_reason") or "")
    return best,results


def write_csv(path:Path, rows:list[dict[str,Any]]) -> None:
    cols=[]
    for r in rows:
        for k in r:
            if k not in cols: cols.append(k)
    with path.open("w",encoding="utf-8-sig",newline="") as f:
        w=csv.DictWriter(f,fieldnames=cols,extrasaction="ignore"); w.writeheader()
        for r in rows:
            w.writerow({k:(json.dumps(v,ensure_ascii=False) if isinstance(v,(list,dict)) else v) for k,v in r.items()})


def main() -> None:
    ap=argparse.ArgumentParser(description="Recheck CTIpedia document identity for PROCEED records only; prefilled EX1-EX7 (except EX8) and EX9 remain terminal.")
    ap.add_argument("--master",required=True)
    ap.add_argument("--pdf-dir",required=True)
    ap.add_argument("--existing-mapping")
    ap.add_argument("--output-dir",required=True)
    ap.add_argument("--scope",choices=["reassess","pipeline","all"],default="pipeline",help="reassess=deprecated/no-op (prefilled EX1-4/7 remain terminal); pipeline=PROCEED records only; all=all master records")
    ap.add_argument("--max-pages",type=int,default=3)
    ap.add_argument("--ocr-max-pages",type=int,default=3)
    ap.add_argument("--ocr-dpi",type=int,default=180)
    ap.add_argument("--ocr-trigger-chars",type=int,default=700)
    ap.add_argument("--ocr-trigger-title-similarity",type=float,default=0.50)
    ap.add_argument("--tesseract-cmd")
    ap.add_argument("--no-ocr",dest="ocr_if_needed",action="store_false")
    ap.set_defaults(ocr_if_needed=True)
    args=ap.parse_args()

    out=Path(args.output_dir); out.mkdir(parents=True,exist_ok=True)
    master=load_jsonl(args.master)
    decision_counts=Counter(final_decision(r) for r in master)
    unexpected=Counter(final_decision(r) for r in master if final_decision(r) not in ALLOWED_PREPIPELINE_DECISIONS)
    if unexpected:
        raise SystemExit(f"FATAL: unexpected pre-pipeline decisions: {dict(unexpected)}. EX8 must be resolved in the later full-text gate, not treated as a prefilled terminal code here.")
    if args.scope=="reassess":
        # Deliberate no-op: accepted prefilled EX1/EX2/EX3/EX4/EX7 decisions are terminal.
        rows=[]
    elif args.scope=="pipeline":
        rows=[r for r in master if final_decision(r)=="PROCEED"]
    else:
        rows=master
    mapping=read_mapping(args.existing_mapping)
    root=Path(args.pdf_dir)
    if not root.is_dir(): raise SystemExit(f"FATAL: PdfDir not found: {root}")
    idx=index_documents(root)
    print(f"[{SCRIPT_VERSION}] scope={args.scope} records={len(rows)} documents={len(idx['files'])} extensions={idx['extensions']}",flush=True)

    audit=[]; candidate_details=[]
    for i,r in enumerate(rows,1):
        paths,method=locate_candidates(r,mapping,idx)
        best,details=choose_candidate(r,paths,args)
        best["prior_pdf_final_decision"]=final_decision(r)
        best["pipeline_terminal_predecision"]=final_decision(r) in TERMINAL_PREPIPELINE
        best["pipeline_reassessment_code"]=None
        best["resolution_method"]=method
        best["located_candidate_count"]=len(paths)
        audit.append(best)
        for d in details:
            candidate_details.append({"record_id":r.get("record_id"),"prior_pdf_final_decision":final_decision(r),"resolution_method":method,**d})
        if i%100==0 or i==len(rows): print(f"[recheck] {i}/{len(rows)}",flush=True)

    counts=Counter(str(r.get("identity_status") or "UNKNOWN") for r in audit)
    missing=[r for r in audit if str(r.get("identity_reason"))=="missing_document_path"]
    blocked=[r for r in audit if r.get("identity_status") not in PASS]
    passed=[r for r in audit if r.get("identity_status") in PASS]
    # Mapping only for nonterminal candidates that actually passed identity.
    map_rows=[]
    for r in passed:
        if r.get("prior_pdf_final_decision")=="PROCEED" and r.get("pdf_path"):
            map_rows.append({"record_id":r["record_id"],"pdf_path":r["pdf_path"]})
    map_rows.sort(key=lambda x:x["record_id"])

    save_jsonl(out/f"document_identity_{args.scope}.jsonl",audit)
    save_jsonl(out/f"document_identity_{args.scope}_all_candidates.jsonl",candidate_details)
    write_csv(out/f"document_identity_{args.scope}.csv",audit)
    write_csv(out/f"document_identity_{args.scope}_blocked.csv",blocked)
    write_csv(out/f"document_identity_{args.scope}_missing.csv",missing)
    with (out/f"phase2_manual_pdf_map_{args.scope}_IDENTITY_PASS.csv").open("w",encoding="utf-8-sig",newline="") as f:
        w=csv.DictWriter(f,fieldnames=["record_id","pdf_path"]);w.writeheader();w.writerows(map_rows)

    expected_pipeline=sum(1 for r in master if final_decision(r)=="PROCEED")
    pipeline_go=bool(args.scope=="pipeline" and len(rows)==expected_pipeline and not blocked and len(map_rows)==expected_pipeline)
    summary={
        "script_version":SCRIPT_VERSION,"scope":args.scope,"master_records":len(master),"scope_records":len(rows),
        "source_final_decision_counts":dict(decision_counts),"terminal_pre_pipeline_codes":sorted(TERMINAL_PREPIPELINE),
        "reassess_in_pipeline_codes":sorted(REASSESS_IN_PIPELINE),"expected_pipeline_candidates":expected_pipeline,
        "documents_found_in_pdfdir":len(idx["files"]),"document_extension_counts":idx["extensions"],"identity_counts":dict(counts),
        "identity_pass":len(passed),"identity_blocked":len(blocked),"missing_documents":len(missing),"identity_pass_mapping_rows":len(map_rows),
        "pipeline_go":pipeline_go,
        "pipeline_go_rule":"scope=pipeline AND every PROCEED record is PASS_HIGH/PASS_MEDIUM AND has exactly one selected document mapping",
    }
    save_json(out/f"document_identity_{args.scope}_summary.json",summary)
    print(json.dumps(summary,ensure_ascii=False,indent=2))
    if args.scope=="pipeline" and not pipeline_go:
        raise SystemExit(2)

if __name__=="__main__": main()
