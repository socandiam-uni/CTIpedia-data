#!/usr/bin/env python3
from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
from pathlib import Path
from typing import Any

from slr_core import (
    PHASE2_ATOM_QUOTAS,
    atom_quota_group,
    phase2_classify_evidence_text,
    phase2_support_roles_for_text,
    iter_jsonl,
    split_at_boundaries,
    split_sentences,
    save_jsonl,
    write_xlsx,
)
from slr_review import write_review_bundle
from slr_validate import write_validation_artifacts

MIN_SCHEMA_ATOM_CHARS=40


def normalize_text(text: str | None) -> str:
    return re.sub(r"\s+"," ",text or "").strip()


def approx_tokens(text: str | None) -> int:
    return int(math.ceil(len(text or "")/4.0))


def _split_long_sentence(sent: str, max_chars: int) -> list[str]:
    """rc4: split at clause or word boundaries (slr_core.split_at_boundaries); before,
    650-character slices cut words and dropped the remainder (31 atoms in the pilot,
    e.g. 00030 A0030 "throughou")."""
    return split_at_boundaries(sent, max_chars)


def sentence_chunks(text: str, *, min_chars: int, max_chars: int) -> list[str]:
    """Atoms of one window: sentences joined up to max_chars, long sentences split at clause
    or word boundaries. Nothing is dropped: a piece shorter than min_chars joins its
    neighbour (up to max_chars + min_chars), else it stays an atom of its own if it reaches
    the schema minimum of 40 characters, else it joins the previous atom anyway."""
    clean=normalize_text(text)
    if not clean:return []
    sentences=[normalize_text(x) for x in split_sentences(clean) if normalize_text(x)] or [clean]  # shared rule (slr_core)
    chunks=[];buf=""
    for sent in sentences:
        if len(sent)>max_chars:
            if buf:chunks.append(buf);buf=""
            chunks.extend(_split_long_sentence(sent,max_chars))
            continue
        candidate=(buf+" "+sent).strip() if buf else sent
        if len(candidate)<=max_chars:buf=candidate
        else:
            if buf:chunks.append(buf)
            buf=sent
    if buf:chunks.append(buf)
    merged=[];carry=""
    soft_max=max_chars+min_chars
    for c in chunks:
        if carry:
            c=(carry+" "+c).strip();carry=""
        if len(c)<min_chars and merged and len(merged[-1])+1+len(c)<=soft_max:
            merged[-1]+=" "+c
        elif len(c)<MIN_SCHEMA_ATOM_CHARS:
            if merged:merged[-1]+=" "+c
            else:carry=c
        else:
            merged.append(c)
    if carry:
        if merged:merged[-1]+=" "+carry
        elif len(carry)>=MIN_SCHEMA_ATOM_CHARS:merged.append(carry)
    return merged


def atom_group(item: dict[str,Any]) -> str:
    """Primary quota group of an atom (reports, legacy). Since rc4 the atom selection uses
    atom_groups_all: an atom labelled cti_context and rq1 counts for both groups."""
    labels=[str(x) for x in item.get("semantic_query_types") or []]+[str(item.get("rq_hint") or "")]+[str(x) for x in item.get("support_roles") or []]
    return atom_quota_group(labels)


def atom_groups_all(item: dict[str,Any]) -> list[str]:
    """Every quota group whose rule matches one of the atom's labels (term_lists.json
    label_routing.atom_quota_groups), in the order rq1, rq2, rq3, audit, support.

    rc4: before, the first matching rule decided (support before rq2 before rq3 before rq1):
    in the pilot 496 atoms with RQ labels counted as support because the cti_context family
    also matched, and only 37 of 2,390 atoms reached the rq1 quota."""
    groups=[]
    for label in [str(x) for x in item.get("semantic_query_types") or []]+[str(item.get("rq_hint") or "")]+[str(x) for x in item.get("support_roles") or []]:
        g=atom_quota_group([label])
        if g!="general" and g not in groups:groups.append(g)
    order={"rq1":0,"rq2":1,"rq3":2,"audit":3,"support":4}
    return sorted(groups,key=lambda g:order.get(g,9)) or ["general"]


def select_balanced(candidates: list[dict[str,Any]], maximum: int, quotas: dict[str,int] | None = None,
                    *, min_per_window: int = 0) -> list[dict[str,Any]]:
    """Quota-balanced atom selection, multi-label (rc4): each quota draws, best score first,
    from the atoms that carry its group; an atom fills one quota. Remaining capacity goes to
    the best remaining atoms. The result is in document order.

    rc5 (pilot 24 audit 04, 00359/06628/04963/02092: exactly 180 atoms each, whole passages and
    85 of 86 reviewer-added chunks lost):
    - atoms flagged ``_protected`` (reviewer-added chunks, chunks named in a repair order) are
      always kept and do not count against ``maximum``;
    - with ``min_per_window`` > 0 every candidate window keeps its best ``min_per_window``
      atoms even when that exceeds ``maximum`` (the cap may cut depth, never a whole passage).
    """
    ranked=sorted(candidates,key=lambda x:(-x["_score"],x["_doc_order"]))
    quotas=quotas or {"rq1":PHASE2_ATOM_QUOTAS.get("rq1",22),"rq2":PHASE2_ATOM_QUOTAS.get("rq2",42),"rq3":PHASE2_ATOM_QUOTAS.get("rq3",32),"audit":PHASE2_ATOM_QUOTAS.get("audit",14),"support":10}
    selected=[];used=set()
    def take(x):
        selected.append(x);used.add(id(x))
    for x in ranked:
        if x.get("_protected"):take(x)
    if min_per_window>0:
        per_window={}
        for x in ranked:
            if id(x) in used:
                per_window[x["source_window_id"]]=per_window.get(x["source_window_id"],0)+1
        for x in ranked:
            w=x["source_window_id"]
            if id(x) not in used and per_window.get(w,0)<min_per_window:
                take(x);per_window[w]=per_window.get(w,0)+1
    unprotected=lambda: sum(1 for y in selected if not y.get("_protected"))
    for group in ["rq1","rq2","rq3","audit","support"]:
        quota=int(quotas.get(group,0))
        for x in ranked:
            if unprotected()>=maximum or quota<=0:break
            if id(x) in used or group not in x.get("_groups",atom_groups_all(x)):continue
            take(x);quota-=1
    for x in ranked:
        if unprotected()>=maximum:break
        if id(x) not in used:take(x)
    return sorted(selected,key=lambda x:x["_doc_order"])


def group_coverage(atoms: list[dict[str,Any]]) -> dict[str,int]:
    """Atoms per group, multi-label (an atom with rq2 and audit labels counts for both)."""
    out={g:0 for g in ["rq1","rq2","rq3","audit","support","general"]}
    for a in atoms:
        for g in atom_groups_all(a):
            out[g]=out.get(g,0)+1
    return out


def evidence_retention(record: dict[str,Any], atoms: list[dict[str,Any]], args: argparse.Namespace) -> dict[str,Any]:
    """rc5: what the selection kept, per source chunk. The report showed reviewer_added_chunks=86
    for 02092 while only one of them reached an atom; now the difference is a number."""
    with_atom={str(a.get("source_chunk_id")) for a in atoms}
    cand={str(w.get("source_chunk_id")) for w in record.get("windows") or [] if w.get("source_chunk_id")}
    ov=record_override(args,str(record.get("record_id")))
    chunks=(getattr(args,"chunk_index",None) or {}).get(str(record.get("record_id"))) or {}
    added=[str(x) for x in record.get("review_added_chunk_ids") or []]+[str(x) for x in ov.get("protect_chunk_ids") or []]
    if any(x.upper()=="ALL" for x in added):
        added=[x for x in added if x.upper()!="ALL"]+list(chunks)
    protected=sorted(set(added))
    return {"candidate_windows_without_atom":len(cand-with_atom),"protected_chunks":len(protected),
            "protected_chunks_without_atom":len([c for c in protected if c not in with_atom]),
            "protected_chunk_ids_without_atom":[c for c in protected if c not in with_atom][:50],
            "atoms_protected":sum(1 for a in atoms if a.get("protected"))}


def atoms_auto_decision(row: dict[str,Any]) -> tuple[bool,str]:
    """One rule for the atom report and the 10b review (rc4; before, the report flagged five
    records while the review recommended ACCEPT for all). Thin coverage is a warning: the
    Phase-2 gate judges on what is there (a missing topic is no proof of absence)."""
    atoms=row.get("atoms") or []
    if not atoms:
        return False,"no evidence atoms"
    cov=group_coverage(atoms)
    warnings=[]
    if cov["audit"]==0:warnings.append("no S0/audit atom")
    if cov["rq1"]+cov["rq2"]+cov["rq3"]==0:warnings.append("no RQ atom")
    st=row.get("stats") or {}
    if int(st.get("protected_chunks_without_atom") or 0):
        # rc5: a passage a reviewer or repair order asked for did not reach an atom
        return False,f"{st['protected_chunks_without_atom']} protected (reviewer-added/repair) chunk(s) without atom: {(st.get('protected_chunk_ids_without_atom') or [])[:10]}"
    return True,("evidence atoms available" if not warnings else "evidence atoms available; coverage warning: "+", ".join(warnings))


CITATION_FIELDS=("reference_number","author_year","first_author_surname","year","title","doi","corpus_record_id")


def load_chunk_citations(path: str | Path | None) -> dict[str,dict[str,Any]]:
    """record_id -> chunk texts with citation callouts and the parsed bibliography.

    The callouts come from the GROBID citation layer (placed on the classic chunk text in step
    08). Only records with callouts are kept: without the layer chunks carry none, so atoms stay
    exactly as on main.
    """
    index: dict[str,dict[str,Any]]={}
    if not path:
        return index
    for rec in iter_jsonl(path):  # 28.11.2026: one record at a time (full run: READY ~0.7 GB)
        if not any(c.get("citation_callouts") for c in rec.get("chunks") or []):
            continue
        # rc4: all chunks of a record with a citation layer (a chunk without placed callouts can
        # still carry "[2]" markers that the number fallback resolves, 00964 D001)
        chunks={str(c.get("chunk_id")):(normalize_text(c.get("text")),c.get("citation_callouts") or []) for c in rec.get("chunks") or []}
        bib={str(b.get("ref_id")):b for b in rec.get("bibliography") or [] if b.get("ref_id")}
        index[str(rec.get("record_id"))]={"chunks":chunks,"bib":bib}
    return index


_NUMERIC_MARKER_RE=re.compile(r"\[(\d{1,3}(?:\s*[,\u2013\u2014-]\s*\d{1,3})*)\]")


def reference_numbers_by_position(bib: dict[str,dict[str,Any]]) -> dict[int,str]:
    """Reference number -> ref_id. GROBID misses some numbers (00964: [1] and [2]); a run of
    unnumbered entries whose length exactly fills the gap between two numbered neighbours (or
    before the first one) gets the missing numbers in list order."""
    out={int(b["reference_number"]):rid for rid,b in bib.items() if b.get("reference_number") is not None}
    ordered=sorted(bib,key=lambda r:(int(re.sub(r"\D","",r) or 10**6),r))
    numbers=[bib[r].get("reference_number") for r in ordered]
    i=0
    while i<len(ordered):
        if numbers[i] is not None:
            i+=1;continue
        j=i
        while j<len(ordered) and numbers[j] is None:
            j+=1
        prev=int(numbers[i-1]) if i>0 else 0
        nxt=int(numbers[j]) if j<len(ordered) else None
        if nxt is not None and nxt-prev-1==j-i:
            for k in range(i,j):
                n=prev+1+(k-i)
                if n not in out:
                    out[n]=ordered[k]
        i=j
    return out


def _marker_numbers(group: str) -> list[int]:
    out=[]
    for part in re.split(r"\s*,\s*",group):
        bounds=[int(x) for x in re.split(r"\s*[\u2013\u2014-]\s*",part) if x.strip().isdigit()]
        if len(bounds)==2 and 0<bounds[1]-bounds[0]<=30:
            out.extend(range(bounds[0],bounds[1]+1))
        elif bounds:
            out.append(bounds[0])
    return out


def atom_citations(atom_text: str, chunk_text: str, callouts: list[dict[str,Any]], bib: dict[str,dict[str,Any]]) -> list[dict[str,Any]]:
    """References cited inside the atom: callouts whose span lies within the atom's span in the chunk."""
    pos=chunk_text.find(atom_text)
    if pos<0:
        return []
    end=pos+len(atom_text)
    out=[];seen=set();covered=[]
    for c in callouts:
        if c.get("start",-1)<pos or c.get("end",10**9)>end:
            continue
        covered.append((int(c["start"])-pos,int(c["end"])-pos))
        for ref_id in c.get("targets") or []:
            if (ref_id,c.get("start")) in seen or ref_id not in bib:
                continue
            seen.add((ref_id,c.get("start")))
            entry=bib[ref_id]
            out.append({"marker":str(c.get("text") or ""),"ref_id":ref_id,"start":int(c["start"])-pos,"end":int(c["end"])-pos,"match":c.get("match"),**{k:entry.get(k) for k in CITATION_FIELDS}})
    # rc4 fallback: a numeric marker "[2]" that GROBID did not place on this text (00964 D001,
    # drop-cap first page) is resolved by its number when the reference list is numbered.
    by_number=reference_numbers_by_position(bib)
    if by_number:
        for m in _NUMERIC_MARKER_RE.finditer(atom_text):
            if any(a<=m.start()<b or a<m.end()<=b for a,b in covered):
                continue
            for n in _marker_numbers(m.group(1)):
                ref_id=by_number.get(n)
                if ref_id is None or (ref_id,m.start()+pos) in seen:
                    continue
                seen.add((ref_id,m.start()+pos))
                entry=bib[ref_id]
                out.append({"marker":m.group(0),"ref_id":ref_id,"start":m.start(),"end":m.end(),"match":"marker_number_fallback",**{k:entry.get(k) for k in CITATION_FIELDS}})
    return out


def reviewer_added_windows(record: dict[str,Any], chunk_index: dict[str,dict[str,dict[str,Any]]],
                           extra_ids: list[str] | None = None) -> list[dict[str,Any]]:
    """Windows for chunks a reviewer added at the semantic review (MODIFY with
    review_add_chunk_ids, rc4) or named in an atom repair order (rc5, ``extra_ids``). They come
    from the READY chunks and carry the selection reason reviewer_added; their atoms are
    protected in the selection. ``ALL`` (rc5) adds every READY chunk of the record."""
    wanted=[str(x) for x in record.get("review_added_chunk_ids") or []]+[str(x) for x in extra_ids or []]
    if not wanted:
        return []
    chunks=chunk_index.get(str(record.get("record_id"))) or {}
    if any(x.strip().upper()=="ALL" for x in wanted):
        wanted=[x for x in wanted if x.strip().upper()!="ALL"]+[cid for cid in chunks if cid not in wanted]
    have={str(w.get("source_chunk_id")) for w in record.get("windows") or []}
    missing=[cid for cid in wanted if cid not in chunks]
    if missing:
        raise ValueError(f"{record.get('record_id')}: review_add_chunk_ids not in the READY chunks: {missing[:10]}")
    out=[];seen=set()
    for cid in wanted:
        if cid in have or cid in seen:continue
        seen.add(cid);c=chunks[cid]
        out.append({"window_id":f"R{len(out)+1:04d}","source_chunk_id":cid,"page":c.get("page"),"section_hint":c.get("section_hint"),
                    "document_order":c.get("document_order"),"document_quarter":c.get("document_quarter"),"window_type":"reviewer_added_chunk",
                    "rq_hint":"support","matched_query_families":[],"matched_query_ids":[],"matched_queries":[],"score":0.0,
                    "score_breakdown":{},"selection_reasons":["reviewer_added"],"text":c.get("text")})
    return out


def dedup_key(text: str) -> str:
    """Duplicate key of an atom: the whole normalized text (rc5). Before, the first 300
    characters were the key, so two atoms with the same opening but a different continuation
    counted as one and the second was dropped (02092 C00089/C00148: 31-40 % of the text lost)."""
    return re.sub(r"\W+"," ",text.casefold()).strip()


def record_override(args: argparse.Namespace, record_id: str) -> dict[str,Any]:
    return dict((getattr(args,"record_overrides",None) or {}).get(str(record_id)) or {})


def build_atoms(record: dict[str,Any], args: argparse.Namespace) -> list[dict[str,Any]]:
    candidates=[];seen=set()
    rid=str(record.get("record_id"))
    ov=record_override(args,rid)
    protect_ids={str(x) for x in ov.get("protect_chunk_ids") or []}
    windows=list(record.get("windows") or [])+reviewer_added_windows(record,getattr(args,"chunk_index",None) or {},
                                                                     [x for x in ov.get("protect_chunk_ids") or [] if x])
    per_window_cap=int(ov.get("max_atoms_per_window") or args.max_atoms_per_window)
    record_cap=int(ov.get("max_atoms_per_record") or args.max_atoms_per_record)
    full_coverage=bool(ov.get("full_coverage"))
    for order,window in enumerate(windows,1):
        text=normalize_text(window.get("text"))
        if not text:continue
        local=[]
        family_scores=window.get("score_breakdown") or {}
        family_names=list(window.get("matched_query_families") or [])
        query_ids=list(window.get("matched_query_ids") or [])
        semantic_scores=[]
        for fam in family_names:
            try:semantic_scores.append(float((family_scores.get(fam) or {}).get("final_score") or window.get("score") or 0.0))
            except Exception:pass
        for idx,chunk in enumerate(sentence_chunks(text,min_chars=args.min_atom_chars,max_chars=args.max_atom_chars),1):
            key=dedup_key(chunk)
            if key in seen:continue
            seen.add(key)
            cls=phase2_classify_evidence_text(chunk,str(window.get("section_hint") or "unknown"))
            rq_hint=str(cls.get("rq_hint") or window.get("rq_hint") or "general")
            roles=phase2_support_roles_for_text(chunk,str(window.get("section_hint") or "unknown"))
            max_sem=max(semantic_scores+[float(window.get("score") or 0.0)])
            reasons=window.get("selection_reasons") or []
            selection_bonus=5.0 if "semantic_top_k" in reasons else 50.0 if "reviewer_added" in reasons else 2.0 if "middle_document_rescue" in reasons else 0.0
            local.append({
                "_score":max_sem*100.0+selection_bonus+max([float(v) for v in (cls.get("scores") or {}).values()]+[0.0]),
                "_doc_order":(int(window.get("page") or 999999),int(window.get("document_order") or order),idx),
                "source_window_id":window.get("window_id"),"source_chunk_id":window.get("source_chunk_id"),"page":int(window.get("page") or 1),"section_hint":window.get("section_hint"),"document_quarter":window.get("document_quarter"),"rq_hint":rq_hint,"window_type":window.get("window_type"),
                "support_roles":roles,"atom_groups":roles,"semantic_query_types":family_names,"semantic_query_ids":query_ids,"semantic_scores":semantic_scores,"selection_reasons":window.get("selection_reasons") or [],"text":chunk,
            })
        protected=full_coverage or "reviewer_added" in (window.get("selection_reasons") or []) or str(window.get("source_chunk_id")) in protect_ids
        for x in local:
            x["_groups"]=atom_groups_all(x)
            x["_protected"]=protected
        # protected windows keep every atom (a reviewer or repair order asked for the passage)
        candidates.extend(local if protected else sorted(local,key=lambda x:-x["_score"])[:per_window_cap])
    selected=select_balanced(candidates,record_cap,getattr(args,"atom_quotas",None),
                             min_per_window=int(ov.get("min_atoms_per_window",getattr(args,"min_atoms_per_window",0)) or 0))
    atoms=[]
    for i,x in enumerate(selected,1):
        text=normalize_text(x["text"])
        atoms.append({"atom_id":f"A{i:04d}","source_window_id":x["source_window_id"],"source_chunk_id":x.get("source_chunk_id"),"page":x["page"],"section_hint":x.get("section_hint"),"document_quarter":x.get("document_quarter"),"rq_hint":x.get("rq_hint") or "general","window_type":x.get("window_type"),"atom_groups":x.get("atom_groups") or ["general"],"support_roles":x.get("support_roles") or ["general"],"semantic_query_types":x.get("semantic_query_types") or [],"semantic_query_ids":x.get("semantic_query_ids") or [],"semantic_scores":x.get("semantic_scores") or [],"selection_reasons":x.get("selection_reasons") or [],"quota_groups":x.get("_groups") or ["general"],**({"protected":True} if x.get("_protected") else {}),"atom_score":round(float(x["_score"]),4),"text":text,"char_len":len(text),"est_tokens":approx_tokens(text)})
    source=(getattr(args,"chunk_citations",None) or {}).get(str(record.get("record_id")))
    if source:
        for atom in atoms:
            chunk=source["chunks"].get(str(atom.get("source_chunk_id")))
            if chunk:
                cites=atom_citations(atom["text"],chunk[0],chunk[1],source["bib"])
                if cites:
                    atom["citations"]=cites
    return atoms


def main() -> None:
    ap=argparse.ArgumentParser(description="Atomize semantically selected candidate windows. Complete full-text chunks remain stored locally and are not discarded.")
    ap.add_argument("--candidate-windows-jsonl")
    ap.add_argument("--evidence-windows-jsonl",help="Deprecated alias for --candidate-windows-jsonl")
    ap.add_argument("--semantic-windows-jsonl",help="Deprecated; ignored because candidate windows already contain semantic scores")
    ap.add_argument("--output-dir","-o",required=True)
    ap.add_argument("--min-atom-chars",type=int,default=140)
    ap.add_argument("--max-atom-chars",type=int,default=650)
    ap.add_argument("--max-atoms-per-window",type=int,default=4)
    ap.add_argument("--max-atoms-per-record",type=int,default=180)  # rc4: 140 -> 180 (semantic step keeps short records complete)
    ap.add_argument("--min-atoms-per-window",type=int,default=1,help="rc5: every candidate window keeps its best N atoms even above --max-atoms-per-record (0 = old behaviour)")
    ap.add_argument("--record-overrides-json",help="rc5 repair orders: {record_id: {max_atoms_per_record, max_atoms_per_window, min_atoms_per_window, protect_chunk_ids, full_coverage}} (pipeline_repair.py)")
    ap.add_argument("--retrieval-config",default=str(Path(__file__).resolve().parent/"semantic_retrieval_config_v4.json"))
    ap.add_argument("--fulltext-chunks-jsonl",help="READY full-text chunks: their citation callouts (GROBID citation layer) become atom citations")
    args=ap.parse_args()
    args.chunk_citations=load_chunk_citations(args.fulltext_chunks_jsonl)
    args.record_overrides=json.loads(Path(args.record_overrides_json).read_text(encoding="utf-8")).get("records",{}) if args.record_overrides_json and Path(args.record_overrides_json).exists() else {}
    args.chunk_index={str(r.get("record_id")):{str(c.get("chunk_id")):c for c in r.get("chunks") or []} for r in iter_jsonl(args.fulltext_chunks_jsonl)} if args.fulltext_chunks_jsonl else {}
    cfg=json.loads(Path(args.retrieval_config).read_text(encoding="utf-8"))
    args.atom_quotas={str(k):int(v) for k,v in (((cfg.get("ranking") or {}).get("atom_selection") or {}).get("quotas") or {}).items()}
    source=args.candidate_windows_jsonl or args.evidence_windows_jsonl
    if not source:ap.error("--candidate-windows-jsonl is required")
    out=Path(args.output_dir);out.mkdir(parents=True,exist_ok=True)
    # 28.11.2026 (full run): candidate windows are read one record at a time; the semantic CONTINUE file is ~3 GB
    # (~7.5 GB as a list). Every record is atomized on its own, so the outputs are the same.
    records=(r for r in iter_jsonl(source) if r.get("pipeline_continue") is not False)
    outputs=[];flat=[];report=[]
    for rec in records:
        atoms=build_atoms(rec,args);rid=rec.get("record_id")
        config_sha=hashlib.sha256(Path(args.retrieval_config).read_bytes()).hexdigest()
        stats={"record_id":rid,"atoms":len(atoms),"atomizer_version":"fulltext_semantic_atomizer_v5_rc5","source_candidate_windows":len(rec.get("windows") or []),"source_semantic_windows":len(rec.get("windows") or []),"source_evidence_windows":len(rec.get("windows") or []),"backend":"fulltext_semantic_atomizer_v3","retrieval_config_version":cfg.get("config_version"),"retrieval_config_sha256":config_sha}
        row={"record_id":rid,"title":rec.get("title"),"pdf_path":rec.get("pdf_path"),"atoms":atoms,"stats":stats,"retrieval_provenance":rec.get("retrieval_provenance") or {"retrieval_config_version":cfg.get("config_version"),"retrieval_config_sha256":config_sha}};outputs.append(row)
        flat.extend({"record_id":rid,"title":rec.get("title"),**a} for a in atoms)
        groups=group_coverage(atoms)
        primary={g:sum(1 for a in atoms if (a.get("quota_groups") or ["general"])[0]==g) for g in ["rq1","rq2","rq3","audit","support","general"]}
        stats["reviewer_added_chunks"]=len(rec.get("review_added_chunk_ids") or [])
        cov=evidence_retention(rec,atoms,args)
        stats.update(cov)
        ov=record_override(args,str(rid))
        if ov:
            stats["repair_override"]=ov
        auto,auto_reason=atoms_auto_decision(row)
        report.append({"record_id":rid,"title":rec.get("title"),"atoms":len(atoms),"atoms_with_citations":sum(1 for a in atoms if a.get("citations")),"source_candidate_windows":stats["source_candidate_windows"],"reviewer_added_chunks":stats["reviewer_added_chunks"],"candidate_windows_without_atom":stats["candidate_windows_without_atom"],"protected_chunks_without_atom":stats["protected_chunks_without_atom"],"atoms_protected":stats["atoms_protected"],"repair_override":json.dumps(stats.get("repair_override") or {},ensure_ascii=False) if stats.get("repair_override") else "","group_counts":groups,"primary_group_counts":primary,"pages_with_atoms":len({a["page"] for a in atoms}),"middle_atoms":sum(1 for a in atoms if a.get("document_quarter") in {"Q2","Q3"}),"auto_continue":auto,"auto_reason":auto_reason})
    save_jsonl(out/"phase2_evidence_atoms.jsonl",outputs);save_jsonl(out/"phase2_evidence_atoms_flat.jsonl",flat)
    write_xlsx(report,out/"phase2_evidence_atoms_report.xlsx",[(k,k) for k in ["record_id","title","atoms","atoms_with_citations","source_candidate_windows","reviewer_added_chunks","candidate_windows_without_atom","protected_chunks_without_atom","atoms_protected","repair_override","group_counts","primary_group_counts","pages_with_atoms","middle_atoms","auto_continue","auto_reason"]],sheet_name="atom_coverage")
    write_xlsx(flat,out/"phase2_evidence_atoms_flat.xlsx",[(k,k) for k in ["record_id","title","atom_id","source_window_id","source_chunk_id","page","section_hint","document_quarter","rq_hint","quota_groups","atom_score","support_roles","semantic_query_types","semantic_query_ids","semantic_scores","selection_reasons","citations","text"]],sheet_name="evidence_atoms")
    write_review_bundle(outputs,out,step_id="phase2_evidence_atoms",next_step="phase2_fulltext_gate",auto_decision=atoms_auto_decision,context_fields=["stats.atoms","stats.reviewer_added_chunks","stats.candidate_windows_without_atom","stats.protected_chunks_without_atom","stats.source_candidate_windows","stats.backend","stats.retrieval_config_version","stats.retrieval_config_sha256"])
    summary=write_validation_artifacts(input_path=out/"phase2_evidence_atoms.jsonl",model_name="evidence_atoms_record",output_dir=out/"validation",prefix="phase2_evidence_atoms_fulltext_indexed")
    print(json.dumps({"records":len(outputs),"atoms":len(flat),"validation":summary},ensure_ascii=False,indent=2))
    if summary.get("invalid"):raise RuntimeError(f"Evidence atom validation failed: {summary}")

if __name__=="__main__":main()
