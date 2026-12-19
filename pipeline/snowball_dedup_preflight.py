#!/usr/bin/env python3
"""Fail-closed pre-delta identity audit for CTIpedia citation-searching waves.

Output is the ONLY accepted input to snowballing.py delta. Potential duplicate /
identity conflicts require explicit review. Exact matches never create new records.
"""
import argparse,csv,json
from pathlib import Path
from collections import Counter
import citation_chasing_core as core

FIELDS=["candidate_key","decision","reason","existing_record_id","match_method","match_score","title","year","doi","review_action","review_note"]
ACTION={"","KEEP_NEW","DROP_DUPLICATE"}

def read(path):
    return [json.loads(x) for x in Path(path).read_text(encoding="utf-8-sig").splitlines() if x.strip()]

def run(argv=None):
    p=argparse.ArgumentParser()
    p.add_argument("--candidates",required=True)
    p.add_argument("--corpus",required=True)
    p.add_argument("--output-dir",required=True)
    p.add_argument("--review-csv")
    p.add_argument("--fail-on-review",action="store_true")
    a=p.parse_args(argv)
    out=Path(a.output_dir);out.mkdir(parents=True,exist_ok=True)
    candidates=read(a.candidates)
    corpus=read(a.corpus)
    idx=core.CorpusIndex(corpus)
    decisions={}
    if a.review_csv and Path(a.review_csv).exists():
        with Path(a.review_csv).open(encoding="utf-8-sig",newline="") as f:
            for row in csv.DictReader(f):
                key=row.get("candidate_key","").strip()
                action=row.get("review_action","").strip()
                if action not in ACTION: raise SystemExit("invalid review_action: "+action)
                if key in decisions: raise SystemExit("duplicate review key: "+key)
                decisions[key]=row
    audit=[];clean=[];seen_keys=set();counts=Counter()
    for c in candidates:
        key=c.get("candidate_key") or ""
        if not key or key in seen_keys: raise SystemExit("missing/repeated candidate_key "+key)
        seen_keys.add(key)
        dois=[core.normalize_doi(d) for d in c.get("dois",[]) if d]
        title=str(c.get("title") or "")
        year=core.parse_year(c.get("year"))
        exact=idx.match(dois,title,year)
        title_only=idx.match([],title,year)
        action="KEEP_NEW";reason="no_corpus_match";existing="";match_method="";match_score=""
        if c.get("for_screening"):
            if exact and exact["method"]=="doi":
                if title_only and title_only["record_id"]!=exact["record_id"]:
                    action="MANUAL_PENDING";reason="doi_title_identity_conflict"
                elif title and core.title_similarity(title,next((r.get("title") for r in corpus if str(r.get("record_id"))==exact["record_id"]),""))<0.75:
                    action="MANUAL_PENDING";reason="doi_title_identity_conflict"
                else: action="DROP_DUPLICATE";reason="doi_match"
            elif exact and exact["method"] in ("title_exact","title_fuzzy"):
                # Title-only matches may refer to distinct versions/authors. Review, do not silently drop.
                action="MANUAL_PENDING";reason="title_based_corpus_match"
            if exact:
                existing=exact["record_id"];match_method=exact["method"];match_score=exact["score"]
            if c.get("dedup_status") in ("seed","in_corpus","seen_prior_iteration"):
                action="DROP_DUPLICATE";reason="citation_chasing_already_known"
        else:
            action="NOT_FOR_SCREENING";reason=str(c.get("dedup_status") or "prior_filter")
        override=decisions.get(key,{})
        if action=="MANUAL_PENDING" and override.get("review_action") in ("KEEP_NEW","DROP_DUPLICATE") and override.get("review_note","").strip():
            action=override["review_action"];reason+=";human_adjudicated"
        row=dict(candidate_key=key,decision=action,reason=reason,existing_record_id=existing,match_method=match_method,match_score=match_score,title=title,year=year,doi=";".join(dois),review_action=override.get("review_action",""),review_note=override.get("review_note",""))
        audit.append(row);counts[action]+=1
        if action=="KEEP_NEW":
            c["for_screening"]=True
        else:
            c["for_screening"]=False
        clean.append(c)
    unexpected=set(decisions)-seen_keys
    if unexpected: raise SystemExit("review contains keys not in candidate file: "+str(sorted(unexpected)[:5]))
    with (out/"identity_audit.csv").open("w",encoding="utf-8-sig",newline="") as f:
        w=csv.DictWriter(f,fieldnames=FIELDS);w.writeheader();w.writerows(audit)
    (out/"candidates_checked.jsonl").write_text("".join(json.dumps(c,ensure_ascii=False)+"\n" for c in clean),encoding="utf-8")
    result={"counts":dict(counts),"pending":counts["MANUAL_PENDING"],"source_candidates":str(a.candidates),"source_corpus":str(a.corpus),"audit":"identity_audit.csv"}
    (out/"preflight_summary.json").write_text(json.dumps(result,indent=2)+"\n")
    print(json.dumps(result))
    if a.fail_on_review and result["pending"]: return 2
    return 0
if __name__=="__main__": raise SystemExit(run())
