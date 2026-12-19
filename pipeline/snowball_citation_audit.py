#!/usr/bin/env python3
"""Snowball citation discovery coverage/identity audit; independent of model coding.

This audits source-level retrieval and the candidate/edge graph. Exact in-PDF
reference-to-index verification still requires human inspection of the TEI/PDF.
"""
import argparse,csv,json,collections
from pathlib import Path

def records(path):
    with Path(path).open(encoding="utf-8-sig") as f:
        return [json.loads(s) for s in f if s.strip()]

def run(argv=None):
    p=argparse.ArgumentParser()
    for x in ("candidates","edges","seeds","manifest","output-dir"): p.add_argument("--"+x,required=True)
    p.add_argument("--fail-on-errors",action="store_true")
    a=p.parse_args(argv)
    out=Path(a.output_dir);out.mkdir(parents=True,exist_ok=True)
    cands=records(a.candidates)
    with Path(a.edges).open(encoding="utf-8-sig",newline="") as f: edges=list(csv.DictReader(f))
    with Path(a.seeds).open(encoding="utf-8-sig",newline="") as f: seeds=list(csv.DictReader(f))
    meta=json.loads(Path(a.manifest).read_text(encoding="utf-8-sig"))
    bykey={str(c.get("candidate_key")):c for c in cands}
    missing=[e for e in edges if e.get("edge_type")=="candidate" and e.get("candidate_key") not in bykey]
    seed_ids={r.get("record_id") for r in seeds}
    unknown_seeds=[e for e in edges if e.get("seed_record_id") not in seed_ids]
    rows=[]
    for c in cands:
        row=dict(candidate_key=c.get("candidate_key"),title=c.get("title"),year=c.get("year"),
                 dois=";".join(str(x) for x in c.get("dois") or []),
                 sources=";".join(c.get("indexes") or []),directions=";".join(c.get("directions") or []),
                 corpus_record_id=c.get("corpus_record_id"),corpus_match_method=c.get("corpus_match_method"),
                 corpus_match_score=c.get("corpus_match_score"),dedup_status=c.get("dedup_status"),
                 for_screening=c.get("for_screening"),resolution=";".join(c.get("resolutions") or []),
                 cited_by_n_seeds=c.get("cited_by_n_seeds"),cites_n_seeds=c.get("cites_n_seeds"))
        rows.append(row)
    with (out/"citation_identity_review.csv").open("w",encoding="utf-8-sig",newline="") as f:
        fields=list(rows[0]) if rows else ["candidate_key"]
        w=csv.DictWriter(f,fieldnames=fields);w.writeheader();w.writerows(rows)
    statuscounts=collections.Counter(str(c.get("dedup_status")) for c in cands)
    failures=meta.get("errors") or []
    truncated=[{"seed_record_id":r.get("record_id"),"truncated":r.get("truncated")} for r in seeds if str(r.get("truncated") or "").strip() not in ("","[]")]
    grobid_missing=[r.get("record_id") for r in seeds if str(r.get("pdf_resolved") or "").strip().lower() in ("false","0","")]
    diagnostics=dict(version=1,seed_count=len(seeds),candidate_count=len(cands),edge_count=len(edges),
                     candidate_statuses=dict(statuscounts),retrieval_error_count=len(failures),
                     dangling_candidate_edges=len(missing),unknown_seed_edges=len(unknown_seeds),
                     truncated_seed_rows=truncated,grobid_pdf_unresolved_seeds=grobid_missing,
                     interpretation="This is a structural audit; paper identity and GROBID bibr-to-reference placement require independent PDF spot check.",
                     failures=failures)
    (out/"citation_audit.json").write_text(json.dumps(diagnostics,indent=2,ensure_ascii=False,default=str)+"\n",encoding="utf-8")
    print(json.dumps({k:diagnostics[k] for k in ("seed_count","candidate_count","edge_count","retrieval_error_count","dangling_candidate_edges","unknown_seed_edges")}))
    if missing or unknown_seeds: return 2
    if a.fail_on_errors and failures: return 2
    return 0
if __name__=="__main__": raise SystemExit(run())
