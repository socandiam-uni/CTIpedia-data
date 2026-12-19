#!/usr/bin/env python3
"""Identity review of 16.10.2026 against the documents of the full run (offline; a few minutes).

The author's identity review (CTIpedia_Identity_Open_ToDos_geprueft_2026-10-16.xlsx, 285 cases) was never imported
into the canonical master. 198 of its cases are in the full-run frame (protocol/FULL_run/FULL_identity_review_2026-10-16.csv):
- EX9 (62): must stand in protocol/FULL_run/FULL_retrieval_decisions.csv (carried over 19.11.2026);
- PROCEED (102): the author confirmed a document, often a corrected one from another folder (Gepruefte_PDFs,
  CTIpedia_Continue_20260923\\verified). The run reads <pdf-dir>\\NNNNN.pdf. This check makes sure that file is the
  confirmed document: same SHA-256 as the selected file (when --selected-root finds it by name) or a passing
  identity check (title, authors, DOI, year on the first pages; check_pdf_identity_gate_v3_2);
- open (34): no decision yet. Each needs PROCEED (the file in <pdf-dir> is the work; recorded in
  protocol/FULL_run/FULL_identity_open_decisions.csv) or EX9 (not obtainable; FULL_retrieval_decisions.csv).
A case decided later in FULL_retrieval_decisions.csv (EX9 not obtainable, or EX5 duplicate; 20.11.2026) counts as
settled, also when the review said PROCEED; an EX9 whose file is still in the PDF folder is a CHECK.

Nothing is sent anywhere and nothing in the repository changes. Writes into --out-dir:
- identity_decisions_check.csv: one row per case with verdict OK / CHECK / OPEN / EX9_NOT_CARRIED;
- identity_decisions_TODO.csv: the rows that need the author.

Usage (Windows, repository root):
  python pipeline\\check_identity_decisions.py --pdf-dir D:\\Literatur --selected-root C:\\Users\\<name>
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
sys.path.insert(0, str(HERE))
from build_l7_pilot_inputs import _id_key, locate_document  # noqa: E402

COLS = ["record_id", "decision", "verdict", "reason", "run_document", "run_sha256", "selected_file", "selected_found",
        "same_as_selected", "identity_status", "identity_reason", "title_similarity", "todo_category", "review_note"]


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def index_by_name(root: Path | None, names: set[str]) -> dict[str, list[Path]]:
    """Files under root whose name is one of the selected file names (a walk, no content read)."""
    found: dict[str, list[Path]] = {}
    if not root or not names:
        return found
    wanted = {n.lower() for n in names}
    for dirpath, _dirs, files in os.walk(root):
        for name in files:
            if name.lower() in wanted:
                found.setdefault(name.lower(), []).append(Path(dirpath) / name)
    return found


def identity_audit(record: dict, path: Path) -> dict:
    """Title/author/DOI/year check of the run document; never raises (a broken PDF is a CHECK, not a crash)."""
    try:
        import check_pdf_identity_gate_v3_2 as gate
    except Exception as exc:  # missing PDF libraries on this machine
        return {"identity_status": "UNVERIFIABLE", "identity_reason": f"identity gate not importable: {type(exc).__name__}: {exc}"}
    args = argparse.Namespace(max_pages=3, ocr_if_needed=False, ocr_trigger_chars=700, ocr_trigger_title_similarity=0.50,
                              ocr_max_pages=3, ocr_dpi=180, tesseract_cmd=None)
    try:
        return gate.audit_one({**record, "pdf_path": str(path)}, args)
    except Exception as exc:
        return {"identity_status": "UNVERIFIABLE", "identity_reason": f"{type(exc).__name__}: {exc}"}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--pdf-dir", default=os.getenv("CTIPEDIA_PDF_DIR"))
    ap.add_argument("--selected-root", help="Folder searched (recursively, by file name) for the documents the review selected, e.g. C:\\Users\\<name>.")
    ap.add_argument("--review", default=str(REPO / "protocol" / "FULL_run" / "FULL_identity_review_2026-10-16.csv"))
    ap.add_argument("--master", default=str(HERE / "RECHECK_INPUT" / "phase1_master_pdf_final_CANONICAL.jsonl"))
    ap.add_argument("--static-map", default=str(HERE / "RECHECK_INPUT" / "phase2_manual_pdf_map_local_clean_FINAL.csv"))
    ap.add_argument("--retrieval-decisions", default=str(REPO / "protocol" / "FULL_run" / "FULL_retrieval_decisions.csv"))
    ap.add_argument("--open-decisions", default=str(REPO / "protocol" / "FULL_run" / "FULL_identity_open_decisions.csv"),
                    help="PROCEED decisions of the author for open cases (record_id, decision, reason, decided_by, decided_on).")
    ap.add_argument("--out-dir", default=str(REPO / "results" / "_full_run" / "_preflight"))
    a = ap.parse_args(argv)
    if not a.pdf_dir or not Path(a.pdf_dir).is_dir():
        raise SystemExit(f"PDF-Ordner fehlt oder nicht gefunden: {a.pdf_dir!r} (z. B. --pdf-dir D:\\Literatur)")
    pdf_dir = Path(a.pdf_dir)

    with Path(a.review).open(encoding="utf-8-sig", newline="") as f:
        cases = list(csv.DictReader(f))
    by_prefix: dict[str, dict] = {}
    with Path(a.master).open(encoding="utf-8-sig") as f:
        for line in f:
            if line.strip():
                row = json.loads(line)
                by_prefix[str(row.get("record_id"))[:5]] = row
    with Path(a.static_map).open(encoding="utf-8-sig", newline="") as f:
        static = {r["record_id"].strip(): r["pdf_path"].strip() for r in csv.DictReader(f)}
    with Path(a.retrieval_decisions).open(encoding="utf-8-sig", newline="") as f:
        decided = {r["record_id"].strip(): r for r in csv.DictReader(f) if (r.get("decision") or "").strip().upper() in ("EX9", "EX5")}
    ex9 = {rid for rid, r in decided.items() if r["decision"].strip().upper() == "EX9"}
    proceed: dict[str, dict] = {}
    if Path(a.open_decisions).exists():
        with Path(a.open_decisions).open(encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f):
                rid = (r.get("record_id") or "").strip()
                if rid and (r.get("decision") or "").strip().upper() == "PROCEED" and (r.get("reason") or "").strip():
                    proceed[rid] = r
    selected = index_by_name(Path(a.selected_root) if a.selected_root else None, {c["selected_file"] for c in cases if c.get("selected_file")})

    rows: list[dict] = []
    for c in cases:
        rid, decision = c["record_id"], (c.get("decision") or "").strip().upper()
        rec = by_prefix.get(rid[:5]) or {}
        if rec and rec.get("record_id") != rid and _id_key(rid) != _id_key(str(rec.get("record_id"))):
            rec = {}
        row = {k: "" for k in COLS}
        row.update({"record_id": rid, "decision": decision or "OPEN", "selected_file": c.get("selected_file", ""),
                    "todo_category": c.get("todo_category", ""), "review_note": (c.get("review_note") or "")[:300]})
        if decision == "EX9":
            ok = rid in ex9
            row.update(verdict="OK" if ok else "EX9_NOT_CARRIED",
                       reason="EX9 in FULL_retrieval_decisions.csv" if ok else "EX9 of the review is missing in FULL_retrieval_decisions.csv")
            rows.append(row)
            continue
        _cands, found = locate_document(rid, rec, static, pdf_dir)
        doc = Path(found) if found else None
        row["run_document"] = str(doc) if doc else ""
        if doc and doc.is_file():
            row["run_sha256"] = sha256(doc)
        hits = selected.get((c.get("selected_file") or "").lower(), [])
        row["selected_found"] = str(len(hits)) if a.selected_root else ""
        if hits and row["run_sha256"]:
            row["same_as_selected"] = "yes" if any(sha256(h) == row["run_sha256"] for h in hits) else "no"
        audit = identity_audit(rec or {"record_id": rid}, doc) if doc and doc.suffix.lower() == ".pdf" else {}
        row["identity_status"] = audit.get("identity_status", "XML" if doc and doc.suffix.lower() == ".xml" else "")
        row["identity_reason"] = str(audit.get("identity_reason", ""))[:200]
        sim = audit.get("title_similarity")
        row["title_similarity"] = f"{float(sim):.2f}" if isinstance(sim, (int, float)) else ""
        later = (decided.get(rid) or {}).get("decision", "").strip().upper()
        if later == "EX9" and doc:
            row.update(verdict="CHECK", reason="EX9 decided later, but the file is still in the PDF folder: move it (e.g. to _EX9)")
        elif later:
            # 20.11.2026: open or PROCEED in the review, decided later by the author (EX9 not obtainable, EX5 duplicate)
            row.update(verdict="OK", reason=(f"{decision or 'open'} in the review; {later} in FULL_retrieval_decisions.csv: "
                                             f"{decided[rid].get('reason', '')}")[:300])
        elif not decision and rid in proceed and doc:
            row.update(verdict="OK", reason=f"open in the review; PROCEED by the author ({proceed[rid].get('decided_on', '')}): {proceed[rid]['reason']}"[:300])
        elif not decision and rid in proceed:
            row.update(verdict="CHECK", reason="PROCEED decided for this open case, but no document in the PDF folder")
        elif not decision:
            row.update(verdict="OPEN", reason=("no decision in the identity review; file present: decide PROCEED (it is the work) or EX9"
                                               if doc else "no decision and no file: procure as NNNNN.pdf/.xml or decide EX9"))
        elif not doc:
            row.update(verdict="CHECK", reason="PROCEED in the review, but no document in the PDF folder")
        elif row["same_as_selected"] == "yes":
            row.update(verdict="OK", reason="run document is the selected file (same SHA-256)")
        elif row["same_as_selected"] == "no":
            row.update(verdict="CHECK", reason="run document differs from the selected file: copy the selected file over NNNNN.pdf")
        elif row["identity_status"] in ("PASS_HIGH", "PASS_MEDIUM"):
            row.update(verdict="OK", reason="identity check passes (title/authors/DOI on the first pages)")
        else:
            row.update(verdict="CHECK", reason="selected file not found for comparison and identity check does not pass: open the PDF and compare")
        rows.append(row)

    out = Path(a.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    todo = [r for r in rows if r["verdict"] != "OK"]
    for name, data in (("identity_decisions_check.csv", rows), ("identity_decisions_TODO.csv", todo)):
        with (out / name).open("w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, fieldnames=COLS)
            w.writeheader()
            w.writerows(data)
    count = Counter((r["decision"], r["verdict"]) for r in rows)
    print(f"Identitaetspruefung 16.10.2026: {len(rows)} Faelle im Rahmen, PDF-Ordner {pdf_dir}")
    for (d, v), n in sorted(count.items()):
        print(f"  {d:8s} {v:16s} {n}")
    print(f"Listen: {out}")
    if todo:
        print("Offen: identity_decisions_TODO.csv. CHECK = PDF oeffnen und vergleichen, ggf. die gepruefte Datei als NNNNN.pdf ablegen; "
              "OPEN = Entscheidung: PROCEED (Datei ist das Werk) mit Grund in protocol\\FULL_run\\FULL_identity_open_decisions.csv, "
              "EX9 mit Grund in protocol\\FULL_run\\FULL_retrieval_decisions.csv.")
    return 0 if not todo else 1


if __name__ == "__main__":
    raise SystemExit(main())
