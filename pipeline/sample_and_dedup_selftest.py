#!/usr/bin/env python3
"""Offline regressions for second-coder sampling and snowball identity guard."""
import csv,json,tempfile
from pathlib import Path
from unittest.mock import patch
import claude_sample_records as sample
import snowball_dedup_preflight as dedup

def writej(path,rows):
    path.write_text("".join(json.dumps(r)+"\n" for r in rows),encoding="utf-8")

def check_sample(tmp):
    requests=[{"custom_id":f"phase1:{i:05d}_paper_{i}", "body":{}} for i in range(1,51)]
    # Patch only the request parsing; test sample/reproducibility independently of batch schema.
    def rid(row):
        return row["custom_id"].split(":",1)[1]
    p=tmp/"req.jsonl";writej(p,requests)
    with patch.object(sample,"record_id",side_effect=rid):
        args=["--request-jsonl",str(p),"--stage","phase1","--output-dir",str(tmp/"s"),"--fraction","0.2","--minimum","0","--pilot-all-if-at-most","24"]
        assert sample.run(args)==0
        x=(tmp/"s"/"selected_ids.txt").read_bytes()
        assert len(x.splitlines())==10
        assert sample.run(args)==0 and x==(tmp/"s"/"selected_ids.txt").read_bytes()
        args2=args.copy();args2[-1]="60"
        assert sample.run(args2)==0
        assert len((tmp/"s"/"selected_ids.txt").read_text().splitlines())==50

def check_dedup(tmp):
    base=[{"record_id":"00001_a","title":"Threat Intelligence Sharing in Enterprises","year":"2021","doi":"10.1000/known"},
          {"record_id":"00002_b","title":"Threat Intelligence Sharing by Enterprises","year":"2022","doi":"10.1000/other"}]
    cands=[
        {"candidate_key":"x:known","title":"Threat Intelligence Sharing in Enterprises","year":2021,"dois":["https://doi.org/10.1000/known"],"for_screening":True},
        {"candidate_key":"x:new","title":"A Completely New Cyber Threat Intelligence Study","year":2020,"dois":[],"for_screening":True},
        {"candidate_key":"x:suspect","title":"Threat Intelligence Sharing in Enterprises","year":2021,"dois":[],"for_screening":True}]
    cp=tmp/"base.jsonl"; pp=tmp/"candidates.jsonl"
    writej(cp,base);writej(pp,cands)
    args=["--candidates",str(pp),"--corpus",str(cp),"--output-dir",str(tmp/"audit"),"--fail-on-review"]
    assert dedup.run(args)==2
    summary=json.loads((tmp/"audit"/"preflight_summary.json").read_text())
    assert summary["pending"]>=1
    with (tmp/"review.csv").open("w",newline="",encoding="utf-8") as f:
        w=csv.writer(f);w.writerow(["candidate_key","review_action","review_note"])
        w.writerow(["x:suspect","DROP_DUPLICATE","Manually confirmed identity"])
    assert dedup.run(args+["--review-csv",str(tmp/"review.csv")])==0
    retained=[r for r in dedup.read(tmp/"audit"/"candidates_checked.jsonl") if r["for_screening"]]
    assert [r["candidate_key"] for r in retained]==["x:new"]

if __name__=="__main__":
    with tempfile.TemporaryDirectory() as d:
        root=Path(d);check_sample(root);check_dedup(root)
    print("sample_and_dedup_selftest PASS")
