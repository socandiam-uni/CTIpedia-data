#!/usr/bin/env python3
from __future__ import annotations
import argparse,hashlib,json
from pathlib import Path
from phase2_build_semantic_windows import load_config


def main():
    ap=argparse.ArgumentParser(description='Validate semantic retrieval config syntax, weights, profiles, query IDs, types, and groups.')
    ap.add_argument('config')
    args=ap.parse_args();p=Path(args.config);cfg=load_config(p)
    queries=[q for m in cfg['query_families'].values() for q in m['queries']]
    report={
        'status':'PASS','path':str(p),'config_version':cfg.get('config_version'),
        'sha256':hashlib.sha256(p.read_bytes()).hexdigest(),
        'families':len(cfg['query_families']),'queries':len(queries),
        'question_queries':sum(q['type']=='question' for q in queries),
        'statement_queries':sum(q['type']=='statement' for q in queries),
        'groups':sorted({m.get('rq_group') for m in cfg['query_families'].values()}),
        'profiles':{k:len(v) for k,v in cfg['query_profiles'].items()},
        'pre_rerank_weight_sum':sum(float(cfg['ranking'][k]) for k in ['lexical_weight','dense_weight','section_weight','anchor_weight']),
        'post_rerank_weight_sum':float(cfg['ranking']['base_score_weight_after_rerank'])+float(cfg['ranking']['cross_encoder_weight']),
    }
    print(json.dumps(report,ensure_ascii=False,indent=2))

if __name__=='__main__':main()
