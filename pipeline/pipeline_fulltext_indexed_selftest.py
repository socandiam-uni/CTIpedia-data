#!/usr/bin/env python3
from __future__ import annotations

import hashlib,json,math,tempfile
from pathlib import Path
from types import SimpleNamespace

from phase2_build_fulltext_chunks import _looks_like_reference_section, classify_heading, detect_container_signals
from phase2_build_semantic_windows import compute_record, lexical_family_scores, load_config, _reranker_transform
from phase2_build_evidence_atoms import build_atoms
from slr_models import FulltextChunksRecord, SemanticCandidatesRecord, EvidenceAtomsRecord

ROOT=Path(__file__).resolve().parent
TESTS=[]

def check(name,fn):
    fn();TESTS.append(name)


def make_record(pages=20):
    chunks=[]
    for page in range(1,pages+1):
        if page==9:
            text='Within the cyber threat intelligence production cycle, analysts evaluate operational outcomes and consumer needs.'
        elif page==10:
            text='During operational use, the results obtained in practice were subsequently used to revise the initial analytical assumptions and update the original requirements for the next cycle.'
        else:
            text=f'Neutral filler material on page {page} describing routine documentation without a feedback relation or intelligence concept.'
        chunks.append({"chunk_id":f"C{page:05d}","page":page,"section_hint":"results" if page in {9,10} else "unknown","document_order":page,"text":text,"char_len":len(text),"est_tokens":math.ceil(len(text)/4),"text_hash":hashlib.sha256(text.encode()).hexdigest(),"previous_chunk_id":f"C{page-1:05d}" if page>1 else None,"next_chunk_id":f"C{page+1:05d}" if page<pages else None,"document_quarter":"Q1" if page/pages<=.25 else "Q2" if page/pages<=.5 else "Q3" if page/pages<=.75 else "Q4","is_first_page_anchor":page<=4,"is_last_page_anchor":page>pages-2})
    return {"record_id":"NEEDLE","title":"Needle test","year":"2026","doi":None,"venue":"test","pdf_path":None,"rq_hint":{"rq2_process_hint":"likely"},"cti_role":{"role":"process_or_sharing_focus"},"screening":None,"chunks":chunks,"stats":{"record_id":"NEEDLE","pdf_path":None,"pages_total":pages,"pages_extracted":pages,"pages_with_text":pages,"pages_with_nonreference_text":pages,"pages_chunked":pages,"page_coverage_ratio":1.0,"chunks_total":pages,"middle_chunks":pages//2,"reference_start_page":None,"backend":"synthetic","coverage_status":"PASS"},"extraction_error":None}


def args(config,max_candidates=80):
    return SimpleNamespace(query_profile='phase2',backend='local_tfidf',embedding_model='BAAI/bge-m3',encode_batch_size=8,allow_dependency_fallback=True,raw_top_k=None,rerank_top_k=None,reranker_model='cross-encoder/ms-marco-MiniLM-L-12-v2',rerank_batch_size=8,max_candidates_per_record=max_candidates,retrieval_config=str(config))


def main():
    cfg_path=ROOT/'semantic_retrieval_config_v4.json';cfg=load_config(cfg_path)
    check('weights_sum',lambda: (_ for _ in ()).throw(AssertionError()) if abs(sum(float(cfg['ranking'][k]) for k in ['lexical_weight','dense_weight','section_weight','anchor_weight'])-1)>1e-9 else None)
    check('query_ids_unique',lambda: (_ for _ in ()).throw(AssertionError()) if len({q['query_id'] for m in cfg['query_families'].values() for q in m['queries']}) != sum(len(m['queries']) for m in cfg['query_families'].values()) else None)
    def calibration_test():
        auto_cfg={**cfg['ranking']['reranker_calibration'],'score_transform':'auto'}
        probs,mode,stats=_reranker_transform([0.1,0.9],auto_cfg);assert mode=='identity' and probs==[0.1,0.9]
        probs2,mode2,stats2=_reranker_transform([-2.0,2.0],auto_cfg);assert mode2=='sigmoid' and probs2[0]<0.5<probs2[1]
        configured,configured_mode,cstats=_reranker_transform([-9.0,-3.0,0.0,2.0,8.0],cfg['ranking']['reranker_calibration']);assert configured_mode=='robust_sigmoid' and configured==sorted(configured) and 0.0<configured[0]<0.2 and 0.8<configured[-1]<1.0 and not cstats['saturation_warning']  # rc4: robust_sigmoid keeps the order and avoids saturation
    check('reranker_calibration_modes',calibration_test)
    def section_test():
        assert classify_heading('2 Related Work')=='related_work'
        assert classify_heading('7 Future Work')=='future_work'
        assert classify_heading('Outlook')=='future_work'
    check('section_labels_active',section_test)
    def ref_test():
        assert not _looks_like_reference_section(['Functions','References','Planning & Direction','Collection','[9, 12, 15]'],1,5,9,'results')
        assert _looks_like_reference_section(['REFERENCES','[1] A. Author. 2021. Journal of X.','[2] B. Author. 2020. Proceedings of Y.'],0,8,9,'conclusion')
    check('reference_heading_disambiguation',ref_test)
    def container_test():
        pages=[{'page':1,'text':'Table of Contents\nChapter 1 Introduction'},{'page':2,'text':'Abstract\nText'},{'page':3,'text':'References\n[1] A. Author. 2020. Journal of X.\n[2] B. Author. 2021. Journal of Y.'},{'page':4,'text':'Chapter 2 Methods\nAbstract\nText'},{'page':5,'text':'References\n[1] C. Author. 2022. Journal of Z.\n[2] D. Author. 2023. Proceedings of W.'},{'page':6,'text':'Chapter 3 Results\nAbstract'}]
        r=detect_container_signals({},pages)
        assert r['container_status']=='REVIEW_REQUIRED' and 'table_of_contents_detected' in r['container_signals']
    check('container_preflight',container_test)

    def sentence_rule_test():
        # one rule (slr_core.split_sentences) for Phase-1 abstract units, chunks and atoms:
        # no break after "et al.", "e.g.", "Fig." or an initial, so a citation is never cut in two
        from slr_core import SENTENCE_SPLIT_RE, split_sentences
        from phase2_build_fulltext_chunks import sentence_units
        from phase2_build_evidence_atoms import sentence_chunks
        from phase1_screen_tka_v5_8 import _split_abstract_sentences
        s2='Gupta et al. (2020) suggest that, e.g. [3], analysts check Fig. 2 of J. Smith before sharing.'
        text='Threat feeds are shared widely today. '+s2+' The U.S. agencies agree with this view. Results follow.'
        assert split_sentences(text)==['Threat feeds are shared widely today.',s2,'The U.S. agencies agree with this view.','Results follow.'],split_sentences(text)
        plain='One sentence here. Another one follows! A third? Yes. [4] Fourth. (5) Fifth.'
        assert split_sentences(plain)==SENTENCE_SPLIT_RE.split(plain)  # unchanged where no abbreviation precedes the period
        assert sentence_units(text)[1]==s2
        assert any(s2 in a for a in sentence_chunks(text,min_chars=10,max_chars=len(s2)+2)),sentence_chunks(text,min_chars=10,max_chars=len(s2)+2)  # rc4: the short first sentence joins s2 instead of being dropped
        assert s2 in _split_abstract_sentences(text)
    check('sentence_boundaries_shared_rule',sentence_rule_test)

    rec=make_record();FulltextChunksRecord.model_validate(rec);TESTS.append('fulltext_chunk_model')
    output,matrix=compute_record(rec,args(cfg_path),cfg);SemanticCandidatesRecord.model_validate(output);TESTS.append('semantic_candidate_model')
    needle=next(w for w in output['windows'] if w['source_chunk_id']=='C00010')
    assert 'rq2_feedback' in needle['matched_query_families'];TESTS.append('needle_feedback_retrieved')
    assert needle['matched_query_ids'];TESTS.append('query_id_provenance')
    assert output['stats']['retrieval_config_version']==cfg['config_version'];TESTS.append('config_provenance')
    assert output['stats']['first_anchor_pages']==4;TESTS.append('dynamic_first_anchor_metric')
    assert output['stats']['post_cap_group_shortfalls']==output['stats']['group_rescue_shortfalls'];TESTS.append('post_cap_group_invariants')

    atom_args=SimpleNamespace(min_atom_chars=80,max_atom_chars=650,max_atoms_per_window=4,max_atoms_per_record=140,atom_quotas=cfg['ranking']['atom_selection']['quotas'])
    atoms=build_atoms(output,atom_args)
    atom_record={'record_id':'NEEDLE','title':'Needle test','pdf_path':None,'atoms':atoms,'stats':{'record_id':'NEEDLE','atoms':len(atoms),'source_candidate_windows':len(output['windows']),'source_semantic_windows':len(output['windows']),'source_evidence_windows':len(output['windows']),'backend':'fulltext_semantic_atomizer_v3'}}
    EvidenceAtomsRecord.model_validate(atom_record);TESTS.append('evidence_atom_model')
    assert any('analytical assumptions' in a['text'] and 'rq2_feedback' in a['semantic_query_types'] for a in atoms);TESTS.append('needle_feedback_atomized')
    assert any(a.get('semantic_query_ids') for a in atoms);TESTS.append('atom_query_id_provenance')

    lex=lexical_family_scores(['The results obtained during operation were subsequently used to revise the initial analytical assumptions.'],cfg['query_profiles']['phase2'],cfg)
    top=max(cfg['query_profiles']['phase2'],key=lambda f:lex[f]['scores'][0])
    assert top in {'rq2_feedback','rq2_process_relations'};TESTS.append('query_probe_feedback_top')

    # Too few chunks cannot silently satisfy group minima; it must request review.
    short=make_record(3);short['record_id']='SHORT'
    short_out,_=compute_record(short,args(cfg_path,10),cfg)
    assert short_out['stats']['coverage_status'] in {'RETRIEVAL_DEGRADED','MANUAL_EVIDENCE_REQUIRED'} and short_out['stats']['group_rescue_shortfalls'];TESTS.append('score_bounded_group_shortfall')

    print(json.dumps({'status':'PASS','tests':TESTS},indent=2))

if __name__=='__main__':main()
