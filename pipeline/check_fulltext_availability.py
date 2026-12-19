#!/usr/bin/env python3
"""Full texts of the full-corpus run: which are in the PDF folder, which are missing (offline, 1-2 minutes).

Uses the same search as the run's input builder (build_l7_pilot_inputs.locate_document): the static map, the
master's paths, NNNNN.pdf and NNNNN.xml in --pdf-dir. Nothing is sent anywhere and nothing in the repository changes.

Writes into --out-dir:
- fulltext_availability.csv: every record with status FOUND / FOUND_XML / MISSING / EX9_DECIDED / EX5_DECIDED (duplicate,
  20.11.2026) / EMPTY_FILE;
- missing_fulltexts.csv: the missing ones with title, year and DOI (to procure or decide);
- retrieval_decisions_TODO.csv: the missing ones as rows of the retrieval-decision file, decision empty. Fill in EX9
  and a reason for a full text that cannot be obtained, then copy the rows into protocol/FULL_run/FULL_retrieval_decisions.csv.

Usage (Windows, repository root):
  python pipeline\\check_fulltext_availability.py --pdf-dir D:\\Literatur
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_l7_pilot_inputs import _id_key, locate_document  # noqa: E402

REPO = Path(__file__).resolve().parents[1]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--ids", default=str(REPO / "protocol" / "FULL_run" / "FULL_ids.txt"))
    ap.add_argument("--pdf-dir", default=os.getenv("CTIPEDIA_PDF_DIR"))
    ap.add_argument("--master", default=str(REPO / "pipeline" / "RECHECK_INPUT" / "phase1_master_pdf_final_CANONICAL.jsonl"))
    ap.add_argument("--static-map", default=str(REPO / "pipeline" / "RECHECK_INPUT" / "phase2_manual_pdf_map_local_clean_FINAL.csv"))
    ap.add_argument("--retrieval-decisions", default=str(REPO / "protocol" / "FULL_run" / "FULL_retrieval_decisions.csv"))
    ap.add_argument("--out-dir", default=str(REPO / "results" / "_full_run" / "_preflight"))
    a = ap.parse_args(argv)
    if not a.pdf_dir:
        raise SystemExit("--pdf-dir fehlt (oder $env:CTIPEDIA_PDF_DIR setzen), z. B. --pdf-dir D:\\Literatur")
    pdf_dir = Path(a.pdf_dir)
    if not pdf_dir.is_dir():
        raise SystemExit(f"PDF-Ordner nicht gefunden: {pdf_dir}")

    ids = [x.strip() for x in Path(a.ids).read_text(encoding="utf-8-sig").splitlines() if x.strip()]
    by_prefix: dict[str, dict] = {}
    with Path(a.master).open(encoding="utf-8-sig") as f:
        for line in f:
            if line.strip():
                row = json.loads(line)
                by_prefix[str(row.get("record_id"))[:5]] = row
    with Path(a.static_map).open(encoding="utf-8-sig", newline="") as f:
        static = {r["record_id"].strip(): r["pdf_path"].strip() for r in csv.DictReader(f)}
    decided: dict[str, dict] = {}
    if Path(a.retrieval_decisions).exists():
        with Path(a.retrieval_decisions).open(encoding="utf-8-sig", newline="") as f:
            decided = {r["record_id"].strip(): r for r in csv.DictReader(f) if (r.get("record_id") or "").strip()}

    rows, missing = [], []
    status_count: Counter = Counter()
    for rid in ids:
        rec = by_prefix.get(rid[:5]) or {}
        if rec and rec.get("record_id") != rid and _id_key(rid) != _id_key(str(rec.get("record_id"))):
            rec = {}
        candidates, found = locate_document(rid, rec, static, pdf_dir)
        if rid in decided and (decided[rid].get("decision") or "").strip().upper() == "EX5":
            status = "EX5_DECIDED"  # duplicate of another frame record; a file may stay
        elif rid in decided:
            status = "EX9_DECIDED" if not found else "EX9_DECIDED_BUT_FILE_EXISTS"
        elif not found:
            status = "MISSING"
        elif Path(found).stat().st_size == 0:
            status = "EMPTY_FILE"
        else:
            status = "FOUND_XML" if found.lower().endswith(".xml") else "FOUND"
        status_count[status] += 1
        row = {"record_id": rid, "status": status, "path": found or candidates[0], "title": rec.get("title") or "",
               "year": rec.get("year") or "", "doi": rec.get("doi") or "", "in_master": bool(rec)}
        rows.append(row)
        if status in ("MISSING", "EMPTY_FILE"):
            missing.append(row)

    out = Path(a.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    cols = ["record_id", "status", "path", "title", "year", "doi", "in_master"]
    for name, data in (("fulltext_availability.csv", rows), ("missing_fulltexts.csv", missing)):
        with (out / name).open("w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, fieldnames=cols)
            w.writeheader()
            w.writerows(data)
    with (out / "retrieval_decisions_TODO.csv").open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["record_id", "decision", "reason", "source", "decided_on", "title", "doi"])
        w.writeheader()
        for r in missing:
            w.writerow({"record_id": r["record_id"], "decision": "", "reason": "", "source": "", "decided_on": "", "title": r["title"], "doi": r["doi"]})

    print(f"{len(ids)} Records im Rahmen, PDF-Ordner {pdf_dir}")
    for k in ("FOUND", "FOUND_XML", "EX9_DECIDED", "EX5_DECIDED", "MISSING", "EMPTY_FILE", "EX9_DECIDED_BUT_FILE_EXISTS"):
        if status_count.get(k):
            print(f"  {k:28s} {status_count[k]}")
    not_in_master = sum(1 for r in rows if not r["in_master"])
    if not_in_master:
        print(f"  nicht im Master gefunden: {not_in_master} (bitte melden)")
    print(f"Listen: {out}")
    if missing:
        print("Fehlende Volltexte: beschaffen (als NNNNN.pdf oder NNNNN.xml in den PDF-Ordner) oder in "
              "retrieval_decisions_TODO.csv als EX9 mit Grund eintragen und nach protocol\\FULL_run\\FULL_retrieval_decisions.csv übernehmen.")
    if status_count.get("EX9_DECIDED_BUT_FILE_EXISTS"):
        # 19.11.2026: the identity review set 56 more records to EX9 (often only a preview was available)
        print("EX9 mit vorhandener Datei (Status EX9_DECIDED_BUT_FILE_EXISTS, Pfad in fulltext_availability.csv): Das Startskript "
              "hält hier an (Schritt 2). Meist ist es eine Vorschau: die Datei aus dem PDF-Ordner nehmen (z. B. in einen Unterordner "
              "_EX9 verschieben). Ist es doch der vollständige Volltext, die Zeile aus protocol\\FULL_run\\FULL_retrieval_decisions.csv "
              "entfernen (committen).")
    return 0 if not missing and not status_count.get("EX9_DECIDED_BUT_FILE_EXISTS") and not not_in_master else 1


if __name__ == "__main__":
    raise SystemExit(main())
