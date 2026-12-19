#!/usr/bin/env python3
from __future__ import annotations

import argparse
import csv
import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from phase2_build_fulltext_chunks import CITATION_LAYERS, GrobidContext, build_chunks, detect_container_signals, extract_record_chunks
from slr_core import extract_document_pages_for_evidence, load_jsonl, save_jsonl, write_xlsx
from slr_validate import write_validation_artifacts

ALLOWED_ACTIONS = {
    "PROCESS_STANDARD", "PROCESS_FULL_DOCUMENT", "PROCESS_SELECTED_PAGES", "SPLIT_CONTAINER",
    "OCR_RETRY", "REMAP_PDF", "BACKGROUND_ONLY", "EXCLUDE", "MANUAL_PENDING", "PROCESS_PAGES_NO_FILTER",
}


def parse_page_ranges(raw: str | None) -> set[int]:
    pages: set[int] = set()
    for token in str(raw or "").replace(",", ";").split(";"):
        token = token.strip()
        if not token:
            continue
        if "-" in token:
            left, right = token.split("-", 1)
            a, b = int(left), int(right)
            if a < 1 or b < a:
                raise ValueError(f"invalid page range: {token}")
            pages.update(range(a, b + 1))
        else:
            page = int(token)
            if page < 1:
                raise ValueError(f"invalid page number: {page}")
            pages.add(page)
    return pages


def clean_record(row: dict[str, Any], chunks: list[dict[str, Any]], stats: dict[str, Any], *, pdf_path: str,
                 error: str | None = None, extras: dict[str, Any] | None = None) -> dict[str, Any]:
    """Fulltext record in the READY contract. Citation-layer extras (bibliography, grobid) travel with the chunks."""
    extras = row if extras is None else extras
    out = {
        "record_id": row.get("record_id"), "parent_record_id": row.get("parent_record_id"),
        "title": row.get("title"), "year": row.get("year"),
        "doi": row.get("doi"), "venue": row.get("venue"), "pdf_path": pdf_path,
        "rq_hint": row.get("rq_hint"), "cti_role": row.get("cti_role"), "screening": row.get("screening"),
        "chunks": chunks, "stats": stats, "extraction_error": error,
    }
    for key in ("bibliography", "grobid"):
        if extras.get(key):
            out[key] = extras[key]
    return out


def load_child_manifest(path: str | Path) -> list[dict[str, Any]]:
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(p)
    if p.suffix.lower() == ".jsonl":
        return load_jsonl(p)
    if p.suffix.lower() == ".json":
        obj = json.loads(p.read_text(encoding="utf-8-sig"))
        return obj if isinstance(obj, list) else obj.get("children") or []
    with p.open("r", encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def extract_for_action(row: dict[str, Any], action: str, decision: dict[str, Any], args: argparse.Namespace) -> list[dict[str, Any]]:
    pdf_path = str(decision.get("pdf_path") or row.get("pdf_path") or "")
    if not pdf_path or not Path(pdf_path).exists():
        raise FileNotFoundError(f"PDF not found: {pdf_path}")
    if action == "OCR_RETRY":
        exe = shutil.which(args.ocr_executable)
        if not exe:
            raise RuntimeError(f"OCR_RETRY requested but {args.ocr_executable!r} is not installed")
        ocr_dir = Path(args.output_dir) / "ocr"; ocr_dir.mkdir(parents=True, exist_ok=True)
        target = ocr_dir / f"{row.get('record_id')}.pdf"
        # A reviewed OCR retry must replace an existing but defective text layer too.
        subprocess.run([sys.executable, "-m", "ocrmypdf", "--force-ocr", "--deskew", "--jobs", "1", "--use-threads", pdf_path, str(target)], check=True)
        pdf_path = str(target)
    max_pages = 0 if action in {"PROCESS_FULL_DOCUMENT", "PROCESS_SELECTED_PAGES", "SPLIT_CONTAINER", "OCR_RETRY", "PROCESS_PAGES_NO_FILTER"} else args.max_pages_to_scan
    pages, backend, error = extract_document_pages_for_evidence(
        pdf_path, max_pages_to_scan=max_pages, backend=args.pdf_backend,
        min_chars=args.min_chars, min_english_ratio=args.min_english_ratio,
    )
    if not pages:
        raise RuntimeError(error or "no extractable pages")
    selected = parse_page_ranges(decision.get("page_ranges")) if action == "PROCESS_SELECTED_PAGES" else set()
    # rc6: the whole document as usual, the named pages without heading/reference filter
    args.unfiltered_pages = parse_page_ranges(decision.get("page_ranges")) if action == "PROCESS_PAGES_NO_FILTER" else set()
    if action == "PROCESS_PAGES_NO_FILTER" and not args.unfiltered_pages:
        raise ValueError("PROCESS_PAGES_NO_FILTER needs review_page_ranges (e.g. 3; 13)")
    if selected:
        if not [p for p in pages if int(p.get("page") or 0) in selected]:
            raise ValueError("selected page ranges produced no pages")
    rec = {**row, "pdf_path": pdf_path, "fulltext_extraction_backend": backend}
    # The rescue uses the same extractor as step 08; with --citation-layer grobid the citations
    # come from the TEI of this PDF (from the cache, or from a live GROBID for a new or OCRed PDF).
    chunks, stats, extras = extract_record_chunks(rec, pdf_path, args, getattr(args, "grobid_context", None),
                                                  pages=pages, backend=backend, error=error, selected_pages=selected or None)
    if action == "OCR_RETRY":
        missing_caption_pages = {int(caption["page"]) for caption in stats.get("captions_missing") or []}
        if missing_caption_pages:
            args.unfiltered_pages = missing_caption_pages
            chunks, stats, extras = extract_record_chunks(
                rec, pdf_path, args, getattr(args, "grobid_context", None),
                pages=pages, backend=backend, error=error,
            )
        if stats.get("captions_missing"):
            raise RuntimeError(f"OCR_RETRY still has missing captions: {stats['captions_missing']}")
        if stats.get("coverage_status") != "PASS":
            raise RuntimeError("OCR_RETRY did not restore complete chunk coverage")
    stats.update(detect_container_signals(rec, [p for p in pages if not selected or int(p.get("page") or 0) in selected]))
    stats["coverage_status"] = "PASS" if chunks else "REVIEW_REQUIRED"
    if not chunks:
        raise RuntimeError("rescue action produced no chunks")
    return [clean_record(rec, chunks, stats, pdf_path=pdf_path, error=error, extras=extras)]


def split_container(row: dict[str, Any], decision: dict[str, Any], args: argparse.Namespace) -> list[dict[str, Any]]:
    manifest = decision.get("child_manifest")
    if not manifest:
        raise ValueError("SPLIT_CONTAINER requires review_child_manifest")
    children = [c for c in load_child_manifest(manifest) if str(c.get("parent_record_id") or row.get("record_id")) == str(row.get("record_id"))]
    if not children:
        raise ValueError("child manifest contains no rows for this parent")
    out: list[dict[str, Any]] = []
    for index, child in enumerate(children, 1):
        child_id = str(child.get("child_record_id") or f"{row.get('record_id')}_chapter_{index:02d}")
        child_row = {**row, "record_id": child_id, "title": child.get("title") or f"{row.get('title')} — chapter {index}"}
        child_decision = {**decision, "page_ranges": child.get("page_ranges") or child.get("pages"), "pdf_path": child.get("pdf_path") or decision.get("pdf_path")}
        child_row["parent_record_id"] = row.get("record_id")
        out.extend(extract_for_action(child_row, "PROCESS_SELECTED_PAGES", child_decision, args))
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description="Materialize reviewed full-text rescue decisions before semantic retrieval.")
    ap.add_argument("--reviewed-fulltext-jsonl", required=True)
    ap.add_argument("--output-dir", "-o", required=True)
    ap.add_argument("--pdf-backend", choices=["auto", "pymupdf", "pdfplumber"], default="auto")
    ap.add_argument("--citation-layer", choices=list(CITATION_LAYERS), default="none")
    ap.add_argument("--grobid-cache-dir"); ap.add_argument("--grobid-url"); ap.add_argument("--grobid-expected-version")
    ap.add_argument("--corpus-master")
    ap.add_argument("--max-pages-to-scan", type=int, default=80)
    ap.add_argument("--min-chars", type=int, default=1000)
    ap.add_argument("--min-english-ratio", type=float, default=0.60)
    ap.add_argument("--target-chunk-chars", type=int, default=950)
    ap.add_argument("--max-chunk-chars", type=int, default=1250)
    ap.add_argument("--min-chunk-chars", type=int, default=120)
    ap.add_argument("--overlap-sentences", type=int, default=1)
    ap.add_argument("--include-first-pages", type=int, default=4)
    ap.add_argument("--include-last-pages", type=int, default=2)
    ap.add_argument("--min-page-coverage", type=float, default=0.95)
    ap.add_argument("--ocr-executable", default="ocrmypdf")
    args = ap.parse_args()
    out = Path(args.output_dir); out.mkdir(parents=True, exist_ok=True)
    args.grobid_context = GrobidContext.from_args(args)
    ready: list[dict[str, Any]] = []; ledger: list[dict[str, Any]] = []; failed: list[dict[str, Any]] = []
    for row in load_jsonl(args.reviewed_fulltext_jsonl):
        rid = str(row.get("record_id") or "")
        decision = row.get("rescue_decision") or {}
        action = str(decision.get("action") or "").upper()
        base_ledger = {
            "record_id": rid, "title": row.get("title"), "parent_record_id": row.get("parent_record_id"),
            "source_pdf_path": row.get("pdf_path"), "requested_pdf_path": decision.get("pdf_path"),
            "page_ranges": decision.get("page_ranges"), "child_manifest": decision.get("child_manifest"),
            "review_action": (row.get("review_current") or {}).get("action"),
            "review_source": (row.get("review_current") or {}).get("source"),
            "input_had_chunks": bool(row.get("chunks")),
            "input_coverage_status": (row.get("stats") or {}).get("coverage_status"),
        }
        try:
            if row.get("chunks") and (row.get("stats") or {}).get("coverage_status") == "PASS" and not action:
                record = clean_record(row, row.get("chunks") or [], row.get("stats") or {}, pdf_path=str(row.get("pdf_path") or ""), error=row.get("extraction_error"))
                ready.append(record)
                ledger.append({**base_ledger, "action": "EXISTING_READY", "status": "READY", "output_records": 1, "output_record_ids": [record["record_id"]], "error": None})
                continue
            if action not in ALLOWED_ACTIONS:
                raise ValueError("empty or invalid rescue action for non-ready record")
            if action == "MANUAL_PENDING":
                raise ValueError("MANUAL_PENDING is unresolved and blocks semantic retrieval")
            if action in {"BACKGROUND_ONLY", "EXCLUDE"}:
                ledger.append({**base_ledger, "action": action, "status": action, "output_records": 0, "output_record_ids": [], "error": None})
                continue
            produced = split_container(row, decision, args) if action == "SPLIT_CONTAINER" else extract_for_action(row, action, decision, args)
            ready.extend(produced)
            ledger.append({**base_ledger, "action": action, "status": "READY", "output_records": len(produced), "output_record_ids": [x.get("record_id") for x in produced], "error": None})
        except Exception as exc:
            item = {**base_ledger, "action": action or None, "status": "REPAIR_PENDING", "output_records": 0, "output_record_ids": [], "error": str(exc)}
            ledger.append(item); failed.append(item)
    save_jsonl(out / "phase2_fulltext_chunks_READY.jsonl", ready)
    save_jsonl(out / "phase2_fulltext_rescue_ledger.jsonl", ledger)
    save_jsonl(out / "phase2_fulltext_rescue_failures.jsonl", failed)
    ledger_columns = [
        "record_id", "parent_record_id", "title", "action", "status", "review_action", "review_source",
        "source_pdf_path", "requested_pdf_path", "page_ranges", "child_manifest",
        "input_had_chunks", "input_coverage_status", "output_records", "output_record_ids", "error",
    ]
    write_xlsx(ledger, out / "phase2_fulltext_rescue_ledger.xlsx", [(k, k) for k in ledger_columns], sheet_name="rescue_ledger")
    summary = write_validation_artifacts(input_path=out / "phase2_fulltext_chunks_READY.jsonl", model_name="fulltext_chunks_record", output_dir=out / "validation", prefix="phase2_fulltext_chunks_READY")
    print(json.dumps({"ready_records": len(ready), "ledger_records": len(ledger), "repair_pending": len(failed), "validation": summary}, indent=2))
    if failed:
        raise SystemExit(2)

if __name__ == "__main__":
    main()
