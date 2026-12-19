#!/usr/bin/env python3
"""Automatic evidence-retention check before every API submit (rc6).

Replaces the manual seven-word-sequence audit of checkpoints 12b and 17b (pilot 24, audit 05:
21 repaired passages and 80 of 86 reviewer additions of 02092 were missing from the prompts
although the atom review had released them). Rule: what a review released is not cut by a
later step.

Stages
- phase2_round1:   every protected atom (reviewer addition, repair target) is in its record's
                   round-1 packet.
- phase2_complete: for every record that stays after round 1, round 1 plus round 2 together
                   showed every released atom.
- phase3:          every RQ packet holds every released atom of its record (since the audit of
                   27.11.2026; before: every protected atom and nothing omitted by a cap, read
                   from the wrong packet).

Writes <stage>_retention_check.xlsx/.json/.txt into --output-dir. Exit 0 = PASS, 3 = a
violation (the runner stops before the API and names the records).
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from slr_core import iter_jsonl, write_xlsx  # noqa: E402

# 28.11.2026 (full run): the check reads only atom IDs, protected flags, packet atom IDs and the round-1 decision.
# Rows are read one at a time and only these fields are kept (full run: ~0.8 GB atoms, ~1.1 GB packets, ~1.2 GB
# master; ~6-9 GB as whole rows); the results are the same.


def atoms_by_record(path: str) -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = {}
    for row in iter_jsonl(path):
        out.setdefault(str(row.get("record_id")), []).extend(
            {"atom_id": x.get("atom_id"), "protected": x.get("protected")} for x in row.get("atoms") or [])
    return out


def packet_ids(row: dict[str, Any]) -> set[str]:
    meta = row.get("phase2_packet") or row.get("packet_meta") or {}
    return set((meta.get("evidence_atoms_by_id") or {}).keys())


def phase3_packet_ids(row: dict[str, Any]) -> set[str]:
    # Audit 27.11.2026: a Phase-3 prepared record still carries the Phase-2 master's
    # phase2_packet; packet_ids() read that one, so the phase3 stage compared against the
    # Phase-2 packet and could not see a gap in the RQ packet.
    return set(((row.get("packet_meta") or {}).get("evidence_atoms_by_id") or {}).keys())


def kept(row: dict[str, Any]) -> bool:
    gate = row.get("fulltext_gate") or {}
    return bool(gate.get("S0_pass")) and (gate.get("exclude_code") in (None, "", "EX8"))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--stage", required=True, choices=["phase2_round1", "phase2_complete", "phase3"])
    ap.add_argument("--atoms-jsonl", required=True, help="released atoms (04_evidence_atoms_reviewed/..._CONTINUE.jsonl)")
    ap.add_argument("--round1-prepared"); ap.add_argument("--round1-master"); ap.add_argument("--round2-prepared")
    ap.add_argument("--phase3-prepared", action="append", help="track=path, e.g. rq1=.../phase3_rq1_prepared_records.jsonl")
    ap.add_argument("--output-dir", required=True)
    a = ap.parse_args()
    atoms = atoms_by_record(a.atoms_jsonl)
    rows: list[dict[str, Any]] = []
    if a.stage in {"phase2_round1", "phase2_complete"}:
        r1 = {str(r["record_id"]): packet_ids(r) for r in iter_jsonl(a.round1_prepared)}
        r2 = {str(r["record_id"]): packet_ids(r) for r in iter_jsonl(a.round2_prepared)} if a.round2_prepared and Path(a.round2_prepared).exists() else {}
        master = {str(r["record_id"]): kept(r) for r in iter_jsonl(a.round1_master)} if a.round1_master else {}
        for rid, shown in r1.items():
            all_ids = {str(x.get("atom_id")) for x in atoms.get(rid, [])}
            prot = {str(x.get("atom_id")) for x in atoms.get(rid, []) if x.get("protected")}
            if a.stage == "phase2_round1":
                missing = sorted(prot - shown)
                rows.append({"record_id": rid, "check": "protected atoms in round-1 packet", "released": len(all_ids),
                             "protected": len(prot), "sent": len(shown & all_ids), "missing": len(missing), "missing_ids": ", ".join(missing[:40]),
                             "status": "FAIL" if missing else "PASS"})
            else:
                stays = master[rid] if rid in master else True
                union = shown | r2.get(rid, set())
                missing = sorted(all_ids - union) if stays else []
                # rc8 (F06): an exclusion names how much of the evidence it rests on
                seen = len(shown & all_ids)
                check = ("all released atoms seen (round 1 + round 2)" if stays else
                         "excluded after round 1: all released atoms seen" if seen >= len(all_ids) else
                         f"excluded after round 1 on a sample: {seen} of {len(all_ids)} atoms seen (F06)")
                rows.append({"record_id": rid, "check": check,
                             "released": len(all_ids), "protected": len(prot), "sent": len(union & all_ids), "missing": len(missing),
                             "missing_ids": ", ".join(missing[:40]), "status": "FAIL" if missing else "PASS"})
    else:
        for spec in a.phase3_prepared or []:
            track, path = spec.split("=", 1)
            if not Path(path).exists():
                continue
            for prep in iter_jsonl(path):
                rid = str(prep.get("record_id")); meta = prep.get("packet_meta") or {}
                released = {str(x.get("atom_id")) for x in atoms.get(rid, []) if x.get("atom_id")}
                prot = {str(x.get("atom_id")) for x in atoms.get(rid, []) if x.get("protected")}
                shown = phase3_packet_ids(prep)
                omitted = int(meta.get("atoms_omitted_by_max_atoms") or 0)
                # Audit 27.11.2026: every released atom, not only the protected ones. Since the
                # track filter keeps all tracks (phase3_rq_common.select_track_atoms), a released
                # atom missing from an RQ packet is a program error. A cap (--max-atoms) is
                # reported as before.
                missing = sorted(released - shown) if omitted == 0 else sorted(prot - shown)
                rows.append({"record_id": rid, "check": f"{track}: every released atom in the packet, none cut by a cap", "released": len(released),
                             "protected": len(prot), "sent": len(shown & released), "missing": len(missing) + omitted,
                             "missing_ids": ", ".join(missing[:40]) + (f" (+{omitted} cut by --max-atoms)" if omitted else ""),
                             "status": "FAIL" if (missing or omitted) else "PASS"})
    out = Path(a.output_dir); out.mkdir(parents=True, exist_ok=True)
    stem = f"{a.stage}_retention_check"
    write_xlsx(rows, out / f"{stem}.xlsx", [(k, k) for k in ["record_id", "check", "released", "protected", "sent", "missing", "missing_ids", "status"]], sheet_name="retention")
    fails = [r for r in rows if r["status"] == "FAIL"]
    summary = {"stage": a.stage, "records": len(rows), "fail": len(fails), "status": "FAIL" if fails else "PASS"}
    (out / f"{stem}.json").write_text(json.dumps({**summary, "failures": fails}, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = [f"Evidenz-Pruefung {a.stage}: {summary['status']} ({len(rows)} Records, {len(fails)} mit Luecke)"]
    lines += [f"  {r['record_id']}: {r['check']}: {r['missing']} fehlen ({r['missing_ids']})" for r in fails[:30]]
    (out / f"{stem}.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    raise SystemExit(3 if fails else 0)


if __name__ == "__main__":
    main()
