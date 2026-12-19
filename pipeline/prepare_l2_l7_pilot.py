#!/usr/bin/env python3
from __future__ import annotations

import argparse
import csv
import hashlib
import json
from pathlib import Path


def stable(seed: int, rid: str) -> str:
    return hashlib.sha256(f"{seed}:{rid}".encode("utf-8")).hexdigest()


def main() -> None:
    ap=argparse.ArgumentParser(description="Prepare the fixed 24-paper L7 pilot and 6-paper L2 stability subset.")
    ap.add_argument("--manifest", default=str(Path(__file__).resolve().parents[1] / "protocol" / "M2_open_coding_pilot_24_manifest.csv"))
    ap.add_argument("--output-dir", required=True)
    ap.add_argument("--stability-n", type=int, default=6)
    ap.add_argument("--seed", type=int, default=20261007)
    args=ap.parse_args()
    out=Path(args.output_dir); out.mkdir(parents=True, exist_ok=True)
    with Path(args.manifest).open("r",encoding="utf-8-sig",newline="") as f:
        rows=list(csv.DictReader(f))
    if not (15 <= len(rows) <= 25):
        raise ValueError(f"L7 pilot must contain 15-25 papers; got {len(rows)}")
    ids=[str(r["record_id"]).strip() for r in rows]
    if len(ids)!=len(set(ids)) or any(not x for x in ids):
        raise ValueError("Pilot manifest has duplicate/empty record_id")
    stability=sorted(rows,key=lambda r:stable(args.seed,str(r["record_id"])))[:args.stability_n]
    (out/"L7_pilot_ids.txt").write_text("\n".join(ids)+"\n",encoding="utf-8")
    (out/"L2_stability_ids.txt").write_text("\n".join(str(r["record_id"]) for r in stability)+"\n",encoding="utf-8")
    with (out/"L2_stability_subset.csv").open("w",encoding="utf-8-sig",newline="") as f:
        w=csv.DictWriter(f,fieldnames=list(rows[0].keys())+["selection_seed","selection_rank"])
        w.writeheader()
        for i,r in enumerate(stability,1):
            w.writerow({**r,"selection_seed":args.seed,"selection_rank":i})
    audit={
        "pilot_manifest":str(Path(args.manifest).resolve()),
        "pilot_n":len(rows),"stability_n":len(stability),"seed":args.seed,
        "pilot_ids_sha256":hashlib.sha256(("\n".join(ids)+"\n").encode()).hexdigest(),
        "stability_ids":[r["record_id"] for r in stability],
    }
    (out/"L2_L7_pilot_preparation.json").write_text(json.dumps(audit,indent=2,ensure_ascii=False)+"\n",encoding="utf-8")
    print(json.dumps(audit,indent=2,ensure_ascii=False))


if __name__=="__main__":
    main()
