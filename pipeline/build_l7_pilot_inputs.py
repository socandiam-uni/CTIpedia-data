#!/usr/bin/env python3
"""Build the Phase-0 inputs for the 24-paper L7 pilot without the full EX569 handoff.

The regular FINAL_INPUT files come from 02_RECHECK_ALL_PIPELINE_DOCUMENTS.ps1 and
03_BUILD_FINAL_EX569_HANDOFF.ps1, which need the whole corpus identity review to
be finished.  The pilot needs only its 24 records, which are all PROCEED in the
canonical master and none of which is an open identity case.  This script writes:

* ``phase2_manual_pdf_map_L7_PILOT.csv`` — record_id -> absolute PDF path for the
  24 pilot records (``<pdf-dir>\\NNNNN.pdf`` from the repository's static map, else the
  path stored in the canonical master if that file exists);
* ``phase0_todo_placeholder.xlsx`` — only if no ToDo workbook is given; the canonical
  master holds final PDF decisions for these records, so the ToDo sheet is audit-only;
* ``L7_env.ps1`` — the environment variables for the runner (dot-source it).

The canonical master in ``pipeline/RECHECK_INPUT`` is used directly as Phase-0
legacy master.  Nothing is sent anywhere; no file outside --output-dir is changed.

S500 (10.11.2026):
* a document may be ``NNNNN.xml`` instead of ``NNNNN.pdf`` in --pdf-dir (publisher or database XML);
* ``--retrieval-decisions`` (CSV record_id,decision,reason,source,decided_on) records full texts that could not be
  obtained (decision EX9).  Such a record needs no file; the script writes a copy of the canonical master in which
  only these records carry ``pdf_resolution.final_decision = EX9`` and points the runner to it.  Phase 0 then counts
  them as terminal manual exclusions (not retrieved), as for every other EX9 record of the corpus.  The canonical
  master in the repository is not changed.

Full run (20.11.2026): the same file may also hold EX5 (duplicate of another record in the frame, e.g. a supplement
whose only document is the main article).  Phase 0 counts EX5 as a terminal manual exclusion too.  An EX5 record may
still have a file (it is a copy of the kept record); an EX9 record may not.
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import re
from pathlib import Path, PureWindowsPath

REPO = Path(__file__).resolve().parents[1]
RESULTS = Path(os.getenv("CTIPEDIA_RESULTS_ROOT") or (REPO / "results"))
# decisions taken before Phase 0 (--retrieval-decisions); both are terminal manual codes of Phase 0
PRE_PHASE0_CODES = {"EX9": "full text not obtainable", "EX5": "duplicate of another record in the frame"}


def _id_key(rid: str) -> str:
    """Number plus the first letters of the slug, without escapes (_x2013_) and non-ASCII characters."""
    plain = re.sub(r"_x[0-9a-fA-F]{4}_", "_", rid)
    plain = "".join(ch for ch in plain if ch.isascii() and ch.isalnum()).lower()
    return plain[:14]


def _basename(path: str) -> str:
    return PureWindowsPath(path).name if "\\" in path else Path(path).name


def locate_document(rid: str, rec: dict, static: dict[str, str], pdf_dir: Path) -> tuple[list[str], str | None]:
    """Paths tried for a record's full text, in order, and the first that exists (or None)."""
    res = rec.get("pdf_resolution") or {}
    base = _basename(static.get(rid) or static.get(str(rec.get("record_id") or "")) or f"{rid[:5]}.pdf")
    # S500: a full text obtained later may be publisher/database XML (NNNNN.xml) instead of NNNNN.pdf
    candidates = [str(pdf_dir / base), str(res.get("resolved_document_path") or ""), str((rec.get("local_pdf") or {}).get("pdf_path") or ""),
                  str(pdf_dir / f"{rid[:5]}.pdf"), str(pdf_dir / f"{rid[:5]}.xml")]
    found = next((c for c in candidates if c and Path(c).is_file()), None)
    return candidates, found


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--ids", default=str(REPO / "results" / "_l2_l7_setup" / "L7_pilot_ids.txt"))
    ap.add_argument("--master", default=str(REPO / "pipeline" / "RECHECK_INPUT" / "phase1_master_pdf_final_CANONICAL.jsonl"))
    ap.add_argument("--static-map", default=str(REPO / "pipeline" / "RECHECK_INPUT" / "phase2_manual_pdf_map_local_clean_FINAL.csv"))
    ap.add_argument("--pdf-dir", default=os.getenv("CTIPEDIA_PDF_DIR"), help="folder with the NNNNN.pdf files (default: $env:CTIPEDIA_PDF_DIR)")
    ap.add_argument("--todo-xlsx", default=None, help="existing ToDo workbook; default: results/_inputs/download_todo_12._06.xlsx if present, else a placeholder")
    ap.add_argument("--run-name", default="l7_e2e_pilot_24")
    ap.add_argument("--output-dir", default=str(RESULTS / "_setup" / "L7_INPUT"))
    ap.add_argument("--retrieval-decisions", default=None,
                    help="CSV record_id,decision,reason,source,decided_on: full texts not obtainable (EX9) or duplicates (EX5); see the module text")
    args = ap.parse_args(argv)
    if not args.pdf_dir:
        raise SystemExit("Set --pdf-dir or $env:CTIPEDIA_PDF_DIR to the folder with the PDF files")
    for name in ["ids", "master", "static_map"]:
        if not Path(getattr(args, name)).exists():
            raise SystemExit(f"missing --{name.replace('_', '-')}: {getattr(args, name)}")
    pdf_dir = Path(args.pdf_dir)
    out = Path(args.output_dir)
    out.mkdir(parents=True, exist_ok=True)

    ids = [x.strip() for x in Path(args.ids).read_text(encoding="utf-8-sig").splitlines() if x.strip()]
    wanted = set(ids)
    # Full run (19.11.2026): Phase 0 names a few records with the raw title characters ("01294_ip_safeguard–an_ai...")
    # while the canonical master escapes them ("01294_ip_safeguard_x2013_an_ai..."). The five-digit number is unique in
    # the master, so a record is found by its exact ID or, failing that, by its number.
    by_prefix: dict[str, dict] = {}
    with Path(args.master).open("r", encoding="utf-8-sig") as f:
        for line in f:
            if line.strip():
                row = json.loads(line)
                rid0 = str(row.get("record_id") or "")
                if rid0[:5].isdigit():
                    if rid0[:5] in by_prefix:
                        raise SystemExit(f"record number {rid0[:5]} occurs twice in the master")
                    by_prefix[rid0[:5]] = row
    master: dict[str, dict] = {}
    for rid in ids:
        row = by_prefix.get(rid[:5]) if rid[:5].isdigit() else None
        if row is not None and (row.get("record_id") == rid or _id_key(rid) == _id_key(str(row.get("record_id")))):
            master[rid] = row
    master_id = {rid: str(row.get("record_id")) for rid, row in master.items()}
    with Path(args.static_map).open("r", encoding="utf-8-sig", newline="") as f:
        static = {r["record_id"].strip(): r["pdf_path"].strip() for r in csv.DictReader(f)}

    decisions: dict[str, dict[str, str]] = {}
    if args.retrieval_decisions:
        dpath = Path(args.retrieval_decisions)
        if not dpath.exists():
            raise SystemExit(f"missing --retrieval-decisions: {dpath}")
        with dpath.open("r", encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f):
                rid = (r.get("record_id") or "").strip()
                if not rid:
                    continue
                if rid not in wanted:
                    raise SystemExit(f"retrieval decision for a record that is not in --ids: {rid}")
                code = (r.get("decision") or "").strip().upper()
                if code not in PRE_PHASE0_CODES:
                    raise SystemExit(f"retrieval decision must be EX9 (full text not obtainable) or EX5 (duplicate): {rid} -> {r.get('decision')}")
                if not (r.get("reason") or "").strip():
                    raise SystemExit(f"retrieval decision without a reason: {rid}")
                decisions[rid] = {**{k: (v or "").strip() for k, v in r.items()}, "decision": code}

    rows, report, ex9_with_file = [], [], []
    for rid in ids:
        rec = master.get(rid) or {}
        res = rec.get("pdf_resolution") or {}
        candidates, found = locate_document(rid, rec, static, pdf_dir)
        if rid in decisions:
            code = decisions[rid]["decision"]
            if found and code == "EX9":
                ex9_with_file.append((rid, found))
            report.append({"record_id": rid, "in_master": bool(rec), "final_decision": code, "pdf_path": None, "exists": False,
                           "source": f"retrieval_decision_{code}", "reason": decisions[rid].get("reason")})
            continue  # not retrieved (EX9) or a duplicate (EX5): no mapping, Phase 0 counts the code
        chosen = found or candidates[0]
        rows.append({"record_id": rid, "pdf_path": chosen})
        report.append({
            "record_id": rid, "in_master": bool(rec), "final_decision": res.get("final_decision"),
            "pdf_path": chosen, "exists": bool(found),
            "source": "pdf_dir" if found == candidates[0] else ("pdf_dir_xml" if found and found.lower().endswith(".xml") else ("master_path" if found else "not_found")),
        })
    if ex9_with_file:
        raise SystemExit("EX9 (not obtainable) in --retrieval-decisions, but a file exists - remove the decision or the file:\n"
                         + "\n".join(f"  {rid[:5]}: {path}" for rid, path in ex9_with_file))

    legacy_master = Path(args.master).resolve()
    if decisions:
        # copy of the canonical master; only the decided records change (pdf_resolution.final_decision + note)
        legacy_master = (out / "phase1_master_pdf_final_CANONICAL_retrieval.jsonl").resolve()
        changed = 0
        with Path(args.master).open("r", encoding="utf-8-sig") as src, legacy_master.open("w", encoding="utf-8", newline="\n") as dst:
            by_master_id = {master_id[rid]: d for rid, d in decisions.items() if rid in master_id}
            for line in src:
                if not line.strip():
                    continue
                row = json.loads(line)
                d = by_master_id.get(row.get("record_id"))
                if d:
                    res = dict(row.get("pdf_resolution") or {})
                    res["final_decision_before_retrieval_check"] = res.get("final_decision")
                    res["final_decision"] = d["decision"]
                    res["reviewer_note"] = f"{d.get('reason')} | {d.get('source')} | {d.get('decided_on')}"
                    row["pdf_resolution"] = res
                    changed += 1
                    dst.write(json.dumps(row, ensure_ascii=False) + "\n")
                else:
                    dst.write(line if line.endswith("\n") else line + "\n")
        if changed != len(decisions):
            raise SystemExit(f"retrieval decisions: {len(decisions)} given, {changed} found in the master")

    map_path = out / "phase2_manual_pdf_map_L7_PILOT.csv"
    with map_path.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["record_id", "pdf_path"])
        w.writeheader()
        w.writerows(rows)

    todo = Path(args.todo_xlsx) if args.todo_xlsx else RESULTS / "_inputs" / "download_todo_12._06.xlsx"
    if not todo.exists():
        from openpyxl import Workbook
        todo = out / "phase0_todo_placeholder.xlsx"
        wb = Workbook()
        wb.active.append(["record_id", "raw_id", "doi", "title", "exclude_code", "pdf_link", "resolver_detail", "manual_pdf_path"])
        wb.save(todo)

    env_lines = [
        f"$env:CTIPEDIA_IDS_FILE = '{Path(args.ids).resolve()}'",
        f"$env:CTIPEDIA_RUN_NAME = '{args.run_name}'",
        f"$env:CTIPEDIA_LEGACY_MASTER = '{legacy_master}'",
        f"$env:CTIPEDIA_MANUAL_PDF_MAP = '{map_path.resolve()}'",
        f"$env:CTIPEDIA_TODO_XLSX = '{todo.resolve()}'",
        f"$env:CTIPEDIA_PDF_DIR = '{pdf_dir.resolve()}'",
        "Remove-Item Env:\\CTIPEDIA_STABILITY_REPLAY -ErrorAction SilentlyContinue",
    ]
    (out / "L7_env.ps1").write_text("\r\n".join(env_lines) + "\r\n", encoding="utf-8")
    (out / "L7_input_build_report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")

    ex9 = [r for r in report if r["source"] == "retrieval_decision_EX9"]
    ex5 = [r for r in report if r["source"] == "retrieval_decision_EX5"]
    missing = [r for r in report if not r["exists"] and not str(r["source"]).startswith("retrieval_decision_")]
    not_in_master = [r for r in report if not r["in_master"]]
    xml = [r for r in report if r["exists"] and str(r["pdf_path"]).lower().endswith(".xml")]
    print(f"PDFs found: {len(report) - len(missing) - len(ex9) - len(ex5)}/{len(report)} (of them XML: {len(xml)})   "
          f"not retrievable (EX9): {len(ex9)}   duplicates (EX5): {len(ex5)}   in canonical master: {len(report) - len(not_in_master)}/{len(report)}")
    for r in ex9:
        print(f"  EX9 (not retrievable): {r['record_id'][:5]}  {r.get('reason')}")
    for r in ex5:
        print(f"  EX5 (duplicate): {r['record_id'][:5]}  {r.get('reason')}")
    if ex9 or ex5:
        print(f"  Phase-0 master with these decisions: {legacy_master}")
    for r in missing:
        print(f"  NOT FOUND: {r['record_id'][:5]} expected {r['pdf_path']} (or {Path(str(r['pdf_path'])).with_suffix('.xml').name})")
    for r in not_in_master:
        print(f"  NOT IN MASTER: {r['record_id']}")
    print(f"Map:  {map_path}")
    print(f"Env:  {out / 'L7_env.ps1'}  (load with:  . '{out / 'L7_env.ps1'}')")
    return 0 if not missing and not not_in_master else 1


if __name__ == "__main__":
    raise SystemExit(main())
