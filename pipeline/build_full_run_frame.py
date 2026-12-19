#!/usr/bin/env python3
"""ID list of the full-corpus run (CTIpedia, 19.11.2026).

Frame rule (as for the S500 frame of 27.10.2026, protocol/S500_wave1/S500_sample_manifest.json, with three
documented changes):

- Phase-0 API candidates of the canonical BibTeX corpus (Phase 0 of the A/B run, 06.11.2026; the BibTeX file is
  unchanged since then: its SHA-256 is recorded) whose canonical-master record has
  ``pdf_resolution.final_decision = PROCEED``;
- bibliographic year 1989-2025.

Changes against the S500 frame, each recorded in the manifest:
1. the 24 M2/L7 pilot papers are included (they belong to the corpus; the S500 left them out only for sampling);
2. the 10 records whose Phase-0 ID writes title characters raw while the master escapes them are included under
   their Phase-0 ID (the input builder finds them by number, 19.11.2026);
3. records without a year are included; the formal year gate of the run sends them to manual review.

Records of 2026 stay outside (protocol: literature up to 2025). The S500 records are part of the frame: the full run
processes them again with the final configuration.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
CANDIDATES = REPO / "results" / "ab_rc7_20261105_grobid" / "00_phase0_identity" / "phase1_api_candidates_full.jsonl"
MASTER = REPO / "pipeline" / "RECHECK_INPUT" / "phase1_master_pdf_final_CANONICAL.jsonl"
BIB = REPO / "protocol" / "Literature" / "updated_v1_sanitized.bib"
PILOT = REPO / "protocol" / "M2_open_coding_pilot_24_manifest.csv"
S500 = REPO / "protocol" / "S500_wave1" / "S500_ids.txt"


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def read_jsonl(path: Path) -> list[dict]:
    with path.open(encoding="utf-8-sig") as f:
        return [json.loads(line) for line in f if line.strip()]


def year_of(value) -> int | None:
    text = str(value or "").strip()
    return int(text[:4]) if text[:4].isdigit() else None


def build(out_dir: Path) -> dict:
    cands = read_jsonl(CANDIDATES)
    master = {str(r["record_id"])[:5]: r for r in read_jsonl(MASTER)}
    master_ids = {str(r["record_id"]) for r in master.values()}
    with PILOT.open(encoding="utf-8-sig", newline="") as f:
        pilot = {str(r.get("record_id") or "").strip()[:5] for r in csv.DictReader(f) if r.get("record_id")}
    if len(pilot) != 24:
        raise SystemExit(f"pilot manifest: expected 24 records, found {len(pilot)}")
    s500 = [x.strip() for x in S500.read_text(encoding="utf-8-sig").splitlines() if x.strip()]

    ids: list[str] = []
    reasons: Counter = Counter()
    for c in cands:
        rid = str(c["record_id"])
        m = master.get(rid[:5])
        decision = str(((m or {}).get("pdf_resolution") or {}).get("final_decision") or "NOT_IN_MASTER").upper()
        if decision != "PROCEED":
            reasons[f"final_decision_{decision}"] += 1
            continue
        y = year_of(c.get("year"))
        if y is not None and y >= 2026:
            reasons["year_2026_or_later"] += 1
            continue
        if y is not None and y < 1989:
            reasons["year_before_1989"] += 1
            continue
        ids.append(rid)
        if rid not in master_ids:
            reasons["included_phase0_id_differs_from_master"] += 1
        if y is None:
            reasons["included_year_missing_to_manual_review"] += 1
        if rid[:5] in pilot:
            reasons["included_pilot_24"] += 1
    ids = sorted(set(ids))
    missing_s500 = sorted(set(s500) - set(ids))
    if missing_s500:
        raise SystemExit(f"S500 records outside the frame: {missing_s500[:5]}")

    out_dir.mkdir(parents=True, exist_ok=True)
    ids_path = out_dir / "FULL_ids.txt"
    ids_path.write_text("\n".join(ids) + "\n", encoding="utf-8")
    manifest = {
        "frame": "CTIpedia full-corpus run (codebook 4.1)",
        "created_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "rule": "Phase-0 API candidates with canonical-master pdf_resolution.final_decision PROCEED; year 1989-2025 or missing "
                "(missing goes to the formal year gate's manual review); pilot papers and Phase-0 IDs with raw title characters included",
        "n": len(ids),
        "phase0_candidates": len(cands),
        "counts": dict(sorted(reasons.items())),
        "s500_records_in_frame": len(s500),
        "changes_against_s500_frame": [
            "the 24 M2/L7 pilot papers are included",
            "10 records with raw title characters in the Phase-0 ID are included (input builder matches by number)",
            "records without a year are included and checked at the formal year gate",
        ],
        "sources": {str(p.relative_to(REPO)).replace("\\", "/"): sha256(p) for p in (CANDIDATES, MASTER, BIB, PILOT, S500)},
        "ids_file": ids_path.name,
        "ids_sha256": sha256(ids_path),
    }
    (out_dir / "FULL_frame_manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    decisions = out_dir / "FULL_retrieval_decisions.csv"
    if not decisions.exists():
        decisions.write_text("record_id,decision,reason,source,decided_on\n", encoding="utf-8")
    return manifest


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out-dir", default=str(REPO / "protocol" / "FULL_run"))
    a = ap.parse_args(argv)
    m = build(Path(a.out_dir))
    print(json.dumps({k: m[k] for k in ("n", "phase0_candidates", "counts")}, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
