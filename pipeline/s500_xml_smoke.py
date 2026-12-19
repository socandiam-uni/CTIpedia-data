#!/usr/bin/env python3
"""Smoke test of the S500 XML documents before the run (re-audit N06 / audit F11, 10.11.2026). Offline, no API call.

Some S500 records are publisher or database XML files, not PDFs (6 at sampling; more if a full text was obtained
later as XML, 10.11.2026). GROBID skips them (stage_status
not_pdf_structured_xml) and Phase 2 reads them with the classic extractor. This script runs the Phase-2 chunker
with the run's settings on exactly these records, from the files on this computer, and checks for each:
a chunk record, no extraction error, chunks, coverage_status PASS, no missing captions.

    python pipeline/s500_xml_smoke.py --pdf-map <inputs>/phase2_manual_pdf_map_L7_PILOT.csv --pdf-dir D:\\Literatur --out-dir <dir>

Exit code 0 = PASS, 1 = FAIL (the result file names the record and the reason). A FAIL does not damage the run: the
record goes to the full-text gate (08b) with a rescue action there. It tells you before Phase 1 is paid for.
"""
from __future__ import annotations

import argparse
import csv
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path, PureWindowsPath

HERE = Path(__file__).resolve().parent
XML_SUFFIXES = (".xml", ".nxml")
# the runner's chunk settings (RUN_CTIpedia_FULL_ONECLICK_EX569.ps1, step 08_fulltext_chunks)
CHUNK_ARGS = ["--pdf-backend", "auto", "--max-pages-to-scan", "80", "--standard-paper-max-pages", "80", "--target-chunk-chars", "950",
              "--max-chunk-chars", "1250", "--min-chunk-chars", "120", "--overlap-sentences", "1", "--include-first-pages", "4",
              "--include-last-pages", "2", "--min-page-coverage", "0.95"]


def _suffix(path: str) -> str:
    return (PureWindowsPath(path).suffix if "\\" in path else Path(path).suffix).lower()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--pdf-map", required=True, help="record_id,pdf_path (results/_s500_wave1/inputs/phase2_manual_pdf_map_L7_PILOT.csv)")
    ap.add_argument("--pdf-dir", required=True)
    ap.add_argument("--master", default=str(HERE / "RECHECK_INPUT" / "phase1_master_pdf_final_CANONICAL.jsonl"))
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--expect", type=int, default=None, help="optional: number of XML records expected in the map")
    a = ap.parse_args(argv)
    out = Path(a.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    with Path(a.pdf_map).open("r", encoding="utf-8-sig", newline="") as f:
        mapping = {r["record_id"].strip(): r["pdf_path"].strip() for r in csv.DictReader(f)}
    xml = {rid: p for rid, p in mapping.items() if _suffix(p) in XML_SUFFIXES}
    rows = []
    with Path(a.master).open("r", encoding="utf-8-sig") as f:
        for line in f:
            if line.strip():
                r = json.loads(line)
                if r.get("record_id") in xml:
                    # the file of the run's map, not an older path in the master: the chunker prefers an existing
                    # pdf_path of the record over the map (host 12.11.2026: the selftest read D:\Literatur\02208.xml)
                    rows.append({**r, "pdf_path": xml[r["record_id"]]})
    (out / "input.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    (out / "ids.txt").write_text("".join(f"{rid}\n" for rid in xml), encoding="utf-8")
    with (out / "xml_map.csv").open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["record_id", "pdf_path"])
        for rid, p in xml.items():
            w.writerow([rid, p])
    log = out / "chunker.log"
    with log.open("w", encoding="utf-8") as lf:
        proc = subprocess.run([sys.executable, "-W", "ignore", str(HERE / "phase2_build_fulltext_chunks.py"), "--phase1-master", str(out / "input.jsonl"),
                               "--pdf-dir", a.pdf_dir, "--manual-pdf-map", str(out / "xml_map.csv"), "--ids", str(out / "ids.txt"),
                               "--output-dir", str(out / "chunks"), *CHUNK_ARGS], stdout=lf, stderr=subprocess.STDOUT)
    chunks_file = out / "chunks" / "phase2_fulltext_chunks.jsonl"
    by_id = {}
    if chunks_file.exists():
        for line in chunks_file.read_text(encoding="utf-8").splitlines():
            if line.strip():
                r = json.loads(line)
                by_id[r.get("record_id")] = r
    result = []
    for rid, path in xml.items():
        rec = by_id.get(rid)
        if rec is None:
            result.append({"record_id": rid, "path": path, "pass": False, "reason": "no chunk record (file missing or chunker error, see chunker.log)"})
            continue
        st = rec.get("stats") or {}
        problems = []
        if st.get("xml_body_missing"):
            # 20.11.2026: publisher XML without the article body (only title, abstract, keywords): replace it by the PDF
            problems.append("XML ohne Volltext (nur Titel, Abstract, Keywords): PDF als NNNNN.pdf ablegen und die XML-Datei aus dem Ordner nehmen")
        if rec.get("extraction_error"):
            problems.append(f"extraction_error: {rec.get('extraction_error')}")
        if not rec.get("chunks"):
            problems.append("no chunks")
        if st.get("coverage_status") != "PASS":
            problems.append(f"coverage_status {st.get('coverage_status')}")
        if st.get("captions_missing"):
            problems.append(f"captions_missing {len(st.get('captions_missing'))}")
        result.append({"record_id": rid, "path": path, "pass": not problems, "reason": "; ".join(problems),
                       "chunks": len(rec.get("chunks") or []), "coverage_status": st.get("coverage_status"),
                       "backend": st.get("backend") or rec.get("backend"), "chars": sum(len(str(c.get("text") or "")) for c in rec.get("chunks") or [])})
    count_ok = a.expect is None or len(xml) == a.expect
    status = "PASS" if count_ok and all(r["pass"] for r in result) and (proc.returncode == 0 or not xml) else "FAIL"
    summary = {"status": status, "checked_utc": datetime.now(timezone.utc).isoformat(), "xml_records": len(xml), "expected": a.expect,
               "chunker_exit_code": proc.returncode, "records": result}
    (out / "XML_SMOKE_RESULT.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"XML-Smoke-Test: {status} ({len(xml)} XML-Records" + (f", erwartet {a.expect})" if a.expect is not None else ")"))
    for r in result:
        print(f"  {r['record_id'][:5]}: {'PASS' if r['pass'] else 'FAIL'} {r.get('chunks', '')} Chunks {r.get('reason') or ''}")
    if not count_ok:
        print(f"  FAIL: {len(xml)} statt {a.expect} XML-Records in der Zuordnung")
    return 0 if status == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
