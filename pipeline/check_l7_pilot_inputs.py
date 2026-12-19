#!/usr/bin/env python3
"""Pre-flight check for the 24-paper L7 pilot — run it BEFORE any API call.

It reads exactly the inputs that RUN_CTIpedia_30_ONECLICK_EX569.ps1 uses and checks,
for every pilot record_id:

1. the record exists in the Phase-0 legacy master (canonical identity);
2. it is not terminally excluded there (pdf_resolution.final_decision EX5/EX6/EX9)
   and its year passes the formal year gate (<= 2025);
3. the manual PDF map gives a path, the file exists and is a real PDF;
4. the file is the same PDF that was open-coded in M2 (SHA-256 from
   protocol/M2_open_coding_pilot_24_pdf_sha256.csv); if not, the title on the
   first pages is compared with the expected title.

It also checks the environment: OPENAI_API_KEY, ANTHROPIC_API_KEY (needed only for
the second coder) and the Python packages.  No network call is made.

Exit code 0 = READY, 1 = something must be fixed first.  A report is written to
<output-dir>/L7_input_check.json and .csv.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import importlib.util
import json
import os
import re
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[1]
# Same location rule as the runner: $RESULTS_ROOT\_setup\FINAL_INPUT, RESULTS_ROOT = CTIPEDIA_RESULTS_ROOT or <repo>\results
DEFAULT_SETUP = Path(os.getenv("CTIPEDIA_RESULTS_ROOT") or (REPO / "results")) / "_setup" / "FINAL_INPUT"
TERMINAL = {"EX5", "EX6", "EX9"}
YEAR_CUTOFF = 2025


def _norm_id(value: Any) -> str:
    out = str(value or "").strip()
    for _ in range(4):  # Excel _xHHHH_ escapes, as in phase0_prepare_corpus.py
        new = re.sub(r"_x([0-9A-Fa-f]{4})_", lambda m: chr(int(m.group(1), 16)), out)
        if new == out:
            break
        out = new
    return out


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _first_pages_text(path: Path, pages: int = 2) -> str | None:
    try:
        import fitz  # PyMuPDF
    except Exception:
        return None
    try:
        with fitz.open(path) as doc:
            return " ".join(doc[i].get_text() for i in range(min(pages, len(doc))))
    except Exception:
        return None


def load_manifest(path: Path) -> dict[str, dict[str, str]]:
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        return {r["record_id"].strip(): r for r in csv.DictReader(f)}


def load_legacy(path: Path, wanted: set[str]) -> dict[str, dict[str, Any]]:
    found: dict[str, dict[str, Any]] = {}
    with path.open("r", encoding="utf-8-sig") as f:
        for line in f:
            if not line.strip():
                continue
            row = json.loads(line)
            rid = _norm_id(row.get("record_id"))
            if rid in wanted:
                found[rid] = row
    return found


def load_map(path: Path) -> dict[str, str]:
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        headers = {str(x or "").strip().lower(): x for x in (reader.fieldnames or [])}
        rid_key = headers.get("record_id") or headers.get("recordid") or headers.get("id")
        path_key = headers.get("pdf_path") or headers.get("pdfpath") or headers.get("path")
        if not rid_key or not path_key:
            raise SystemExit(f"Manual PDF map needs record_id and pdf_path columns: {path}")
        return {_norm_id(r.get(rid_key)): str(r.get(path_key) or "").strip().strip(";") for r in reader}


def check(args: argparse.Namespace) -> dict[str, Any]:
    manifest = load_manifest(Path(args.manifest))
    ids = [_norm_id(x) for x in Path(args.ids).read_text(encoding="utf-8-sig").splitlines() if x.strip()] if args.ids else list(manifest)
    expected = {}
    if Path(args.pdf_sha256).exists():
        with Path(args.pdf_sha256).open("r", encoding="utf-8-sig", newline="") as f:
            expected = {r["record_id"]: r["sha256"] for r in csv.DictReader(f)}
    legacy = load_legacy(Path(args.legacy_master), set(ids))
    pdf_map = load_map(Path(args.manual_pdf_map))

    rows: list[dict[str, Any]] = []
    for rid in ids:
        problems: list[str] = []
        warnings: list[str] = []
        leg = legacy.get(rid)
        decision = str(((leg or {}).get("pdf_resolution") or {}).get("final_decision") or "").upper()
        year_match = re.search(r"(?:19|20)\d{2}", str((leg or {}).get("year") or (manifest.get(rid) or {}).get("year") or ""))
        year = int(year_match.group(0)) if year_match else None
        if not leg:
            problems.append("record_id not in legacy master (Phase 0 cannot select it)")
        if decision in TERMINAL:
            problems.append(f"terminally excluded in legacy master: {decision}")
        if year and year > YEAR_CUTOFF:
            problems.append(f"year {year} fails the formal year gate (> {YEAR_CUTOFF})")
        pdf_path = pdf_map.get(rid, "")
        p = Path(pdf_path) if pdf_path else None
        sha = None
        identity = None
        if not pdf_path:
            problems.append("no entry in manual PDF map")
        elif not p.is_file():
            problems.append(f"PDF path does not exist: {pdf_path}")
        else:
            with p.open("rb") as f:
                if not f.read(5).startswith(b"%PDF"):
                    problems.append("file is not a PDF")
            sha = _sha256(p)
            if expected.get(rid) and sha == expected[rid]:
                identity = "identical_to_M2_pdf"
            else:
                text = _first_pages_text(p)
                title = (manifest.get(rid) or {}).get("title") or (leg or {}).get("title") or ""
                if text is None:
                    identity = "not_checked_no_pymupdf"
                    problems.append("file differs from the M2 PDF and its title cannot be checked (python -m pip install PyMuPDF)")
                else:
                    nt = re.sub(r"[^a-z0-9]", "", title.lower())
                    ntext = re.sub(r"[^a-z0-9]", "", text.lower())
                    head, tail = nt[:40], nt[-40:]
                    if nt and (head in ntext or tail in ntext):
                        identity = "title_found_on_first_pages"
                        warnings.append("different file than the M2 PDF, but the title is on the first pages")
                    else:
                        identity = "title_not_found"
                        problems.append("PDF does not look like the expected paper (title not found on the first two pages)")
        rows.append({
            "record_id": rid, "in_legacy_master": bool(leg), "legacy_final_decision": decision or None, "year": year,
            "pdf_path": pdf_path or None, "pdf_identity": identity, "sha256": sha,
            "status": "OK" if not problems else "FIX", "problems": problems, "warnings": warnings,
        })

    env = {
        "OPENAI_API_KEY": bool(os.getenv("OPENAI_API_KEY", "").strip()),
        "ANTHROPIC_API_KEY": bool(os.getenv("ANTHROPIC_API_KEY", "").strip()),
        "python_packages": {m: importlib.util.find_spec(m) is not None for m in ["openai", "anthropic", "fitz", "openpyxl", "pydantic", "bibtexparser"]},
    }
    env_problems = []
    if not env["OPENAI_API_KEY"]:
        env_problems.append("OPENAI_API_KEY is not set in this PowerShell session")
    if not env["python_packages"]["openai"]:
        env_problems.append("Python package 'openai' missing (the runner installs requirements; or: python -m pip install openai)")
    env_warnings = []
    if not env["ANTHROPIC_API_KEY"]:
        env_warnings.append("ANTHROPIC_API_KEY not set: needed only for the second coder after the primary run")
    if not env["python_packages"]["anthropic"]:
        env_warnings.append("Python package 'anthropic' missing: python -m pip install anthropic (second coder only)")
    ready = all(r["status"] == "OK" for r in rows) and not env_problems
    return {
        "status": "READY" if ready else "FIX_FIRST",
        "records_checked": len(rows), "records_ok": sum(r["status"] == "OK" for r in rows),
        "identical_to_m2_pdf": sum(r["pdf_identity"] == "identical_to_M2_pdf" for r in rows),
        "environment": env, "environment_problems": env_problems, "environment_warnings": env_warnings,
        "inputs": {"ids": args.ids, "legacy_master": args.legacy_master, "manual_pdf_map": args.manual_pdf_map},
        "records": rows,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--ids", default=os.getenv("CTIPEDIA_IDS_FILE") or str(REPO / "results" / "_l2_l7_setup" / "L7_pilot_ids.txt"))
    ap.add_argument("--manifest", default=str(REPO / "protocol" / "M2_open_coding_pilot_24_manifest.csv"))
    ap.add_argument("--pdf-sha256", default=str(REPO / "protocol" / "M2_open_coding_pilot_24_pdf_sha256.csv"))
    ap.add_argument("--legacy-master", default=os.getenv("CTIPEDIA_LEGACY_MASTER") or str(DEFAULT_SETUP / "phase1_master_pdf_gate_EX569_ONLY.jsonl"))
    ap.add_argument("--manual-pdf-map", default=os.getenv("CTIPEDIA_MANUAL_PDF_MAP") or str(DEFAULT_SETUP / "phase2_manual_pdf_map_EX569_ONLY.csv"))
    ap.add_argument("--output-dir", default=str(REPO / "results" / "_l2_l7_setup"))
    args = ap.parse_args(argv)
    for name in ["ids", "legacy_master", "manual_pdf_map"]:
        if not Path(getattr(args, name)).exists():
            raise SystemExit(f"missing input --{name.replace('_', '-')}: {getattr(args, name)}")
    result = check(args)
    out = Path(args.output_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / "L7_input_check.json").write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
    with (out / "L7_input_check.csv").open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["record_id", "status", "in_legacy_master", "legacy_final_decision", "year", "pdf_path", "pdf_identity", "problems", "warnings"])
        w.writeheader()
        for r in result["records"]:
            w.writerow({**{k: r[k] for k in w.fieldnames if k not in {"problems", "warnings"}}, "problems": " | ".join(r["problems"]), "warnings": " | ".join(r["warnings"])})
    print(f"STATUS: {result['status']}  records OK: {result['records_ok']}/{result['records_checked']}  identical to M2 PDF: {result['identical_to_m2_pdf']}")
    for r in result["records"]:
        if r["status"] != "OK" or r["warnings"]:
            print(f"  {r['record_id'][:5]} {r['status']}: " + "; ".join(r["problems"] + r["warnings"]))
    for msg in result["environment_problems"]:
        print(f"  ENV FIX: {msg}")
    for msg in result["environment_warnings"]:
        print(f"  ENV NOTE: {msg}")
    print(f"Report: {out / 'L7_input_check.csv'}")
    return 0 if result["status"] == "READY" else 1


if __name__ == "__main__":
    raise SystemExit(main())
