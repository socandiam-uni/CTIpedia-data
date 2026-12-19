#!/usr/bin/env python3
"""GROBID stage of the GROBID architecture: one cached TEI per PDF before it is used.

Runs twice in the OneClick runner:
  00c  before Phase 1, for the Phase-1 candidates after the API abstract step 00b
       (--select abstract_needed: only records still without a usable abstract; --select
       all: every candidate, so that Phase 2 later finds all TEI in the cache)
  07b  before the Phase-2 full-text chunks, for the mapped Phase-2 records (--select all)

Every later step (abstract enrichment, full-text chunks, rescue) only reads the TEI cache
(<cache>/<pdf sha256>/processFulltextDocument__<params_hash>.tei.xml + .meta.json).

Modes
  service  call GROBID at --grobid-url (Docker image grobid/grobid:0.9.1-crf)
  colab    write a Colab handoff with the PDFs that have no TEI yet and stop
           (notebooks/CTIpedia_GROBID_Colab.ipynb runs COLAB_RUN_GROBID.py); on the next
           run the returned TEI is imported from <handoff-dir>/RETURN_FROM_COLAB
  auto     service if GROBID answers at --grobid-url, otherwise colab

Returned TEI is imported only after validation (PDF hash belongs to this stage, same
request parameters, same GROBID version, well-formed XML). Existing TEI is never
overwritten; PDFs and records are never modified. PDFs above --max-pages (long documents,
manual path) and XML documents are not sent to GROBID; Phase 2 uses the classic extractor
for them, as for any PDF whose TEI is missing or an error.

Outputs (--output-dir): grobid_stage_report.jsonl/.xlsx, grobid_stage_summary.json.
summary.action_required = "colab_grobid_handoff" tells the runner to pause.
Exit code 2: GROBID not reachable or wrong version in service mode.
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
import zipfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

import grobid_core as gc  # noqa: E402

STAGE_VERSION = "ctipedia_grobid_stage_v1_0"
REPORT_COLUMNS = ["record_id", "title", "selected_for_grobid", "abstract_status", "stage_status", "tei_status", "grobid_version",
                  "error_code", "pages", "elapsed_s", "processed_by", "pdf_sha256", "pdf_path"]


def _load_jsonl(path: Path) -> list[dict[str, Any]]:
    rows = []
    with path.open("r", encoding="utf-8-sig") as fh:
        for line in fh:
            if line.strip():
                rows.append(json.loads(line))
    return rows


def _page_count(path: Path) -> int | None:
    try:
        import fitz  # noqa: PLC0415 - PyMuPDF is a pipeline requirement

        with fitz.open(str(path)) as doc:
            return len(doc)
    except Exception:  # noqa: BLE001 - an unreadable PDF is reported (pages=None), the chunk step decides
        return None


def link_documents(records: list[dict[str, Any]], pdf_dir: str | None, manual_map: str | None) -> dict[str, str]:
    """record_id -> document path, resolved exactly like the Phase-2 chunk builder does."""
    from phase2_build_fulltext_chunks import preserve_or_link  # noqa: PLC0415 - same resolver as Phase 2

    out: dict[str, str] = {}
    for row in preserve_or_link(records, pdf_dir or ".", manual_map):
        if row.get("pdf_path"):
            out[str(row.get("record_id"))] = str(row["pdf_path"])
    return out


_RETURN_MEMBER_RE = re.compile(
    r"^(?:.*/)?(?P<sha>[0-9a-f]{64})/(?P<name>" + re.escape(gc.FULLTEXT_SERVICE) + r"__[0-9a-f]{16}\.(?:tei\.xml|meta\.json))$"
)


def unpack_return_zips(return_dir: Path) -> int:
    """Unpack GROBID_RETURN*.zip dropped into the return folder (only TEI/meta members, no other paths)."""
    unpacked = 0
    for archive in sorted(return_dir.glob("*.zip")):
        target_root = return_dir / "_unzipped" / archive.stem
        with zipfile.ZipFile(archive) as zf:
            for member in zf.infolist():
                m = _RETURN_MEMBER_RE.match(member.filename.replace("\\", "/"))
                if member.is_dir() or not m:
                    continue
                target = target_root / m.group("sha") / m.group("name")
                if target.exists() and target.stat().st_size == member.file_size:
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(member) as src, target.open("wb") as dst:
                    shutil.copyfileobj(src, dst)
                unpacked += 1
    return unpacked


def import_colab_returns(return_dir: Path, cache_dir: Path, *, allowed: set[str], expected_version: str | None) -> Counter:
    counts: Counter = Counter()
    if not return_dir.exists():
        return counts
    unpack_return_zips(return_dir)
    for meta in sorted(return_dir.rglob("*.meta.json")):
        if not meta.name.startswith(gc.FULLTEXT_SERVICE + "__"):
            continue
        tei = meta.with_name(meta.name[: -len(".meta.json")] + ".tei.xml")
        ok, status = gc.import_cache_entry(tei if tei.exists() else None, meta, cache_dir,
                                           expected_version=expected_version, allowed_shas=allowed)
        counts[status if ok else f"rejected:{status}"] += 1
    return counts


def write_handoff(handoff: Path, todo: list[dict[str, Any]], *, expected_version: str | None, stage_label: str) -> dict[str, Any]:
    upload = handoff / "UPLOAD_TO_COLAB"
    pdf_out = upload / "pdfs"
    if upload.exists():
        shutil.rmtree(upload)
    pdf_out.mkdir(parents=True, exist_ok=True)
    (handoff / "RETURN_FROM_COLAB").mkdir(parents=True, exist_ok=True)
    items = []
    total_bytes = 0
    for row in todo:
        target = pdf_out / f"{row['pdf_sha256']}.pdf"
        if not target.exists():
            shutil.copy2(row["pdf_path"], target)
            total_bytes += target.stat().st_size
        items.append({"pdf_sha256": row["pdf_sha256"], "file": f"pdfs/{target.name}", "record_ids": row["record_ids"],
                      "pages": row.get("pages")})
    job = {
        "job_version": STAGE_VERSION, "stage": stage_label, "created_utc": gc.utc_now(),
        "grobid_core_version": gc.GROBID_CORE_VERSION, "expected_grobid_version": expected_version,
        "grobid_source_repo": gc.GROBID_SOURCE_REPO, "grobid_source_tag": gc.GROBID_SOURCE_TAG,
        "service": gc.FULLTEXT_SERVICE, "params": gc.FULLTEXT_PARAMS, "params_hash": gc.params_hash(),
        "pdfs": items,
    }
    (upload / "grobid_job.json").write_text(json.dumps(job, indent=2, ensure_ascii=False), encoding="utf-8")
    here = Path(__file__).resolve().parent
    for name in ("grobid_core.py", "COLAB_RUN_GROBID.py"):
        shutil.copy2(here / name, upload / name)
    instructions = f"""CTIpedia GROBID handoff ({stage_label})
PDFs without TEI: {len(items)}  ({round(total_bytes / 1_048_576, 1)} MB)

1. Open notebooks/CTIpedia_GROBID_Colab.ipynb in Google Colab (CPU runtime is enough).
2. In the upload cell select the one file
   {handoff / 'GROBID_UPLOAD.zip'}
   (same content as the folder UPLOAD_TO_COLAB; for very large uploads put the zip on
   Google Drive and set UPLOAD_ZIP_ON_DRIVE in the notebook instead).
3. Run all cells. Colab builds GROBID {gc.GROBID_SOURCE_TAG} from the official source
   ({gc.GROBID_SOURCE_REPO}, about 5-10 minutes), starts it, processes the PDFs
   with the pipeline's parameters and downloads GROBID_RETURN.zip.
4. Put GROBID_RETURN.zip (as it is, no need to unpack) into
   {handoff / 'RETURN_FROM_COLAB'}
5. Start the launcher again (or answer R in the open window). The runner unpacks,
   validates and imports the TEI and continues.

The PDFs leave this computer only for this Colab session (copyright: do not share the
folder; delete it from Colab/Drive afterwards).
"""
    (handoff / "GROBID_COLAB_INSTRUCTIONS.txt").write_text(instructions, encoding="utf-8")
    upload_zip = handoff / "GROBID_UPLOAD.zip"
    with zipfile.ZipFile(upload_zip, "w", compression=zipfile.ZIP_STORED) as zf:  # PDFs are compressed already
        for f in sorted(upload.rglob("*")):
            if f.is_file():
                zf.write(f, f.relative_to(upload).as_posix())
    return {"handoff_pdfs": len(items), "handoff_mb": round(total_bytes / 1_048_576, 2), "upload_dir": str(upload),
            "upload_zip": str(upload_zip), "return_dir": str(handoff / "RETURN_FROM_COLAB"),
            "instructions": str(handoff / "GROBID_COLAB_INSTRUCTIONS.txt")}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--input-jsonl", required=True, help="records (Phase-1 candidates or mapped Phase-2 records)")
    ap.add_argument("--manual-pdf-map", default=None)
    ap.add_argument("--pdf-dir", default=".")
    ap.add_argument("--select", choices=["all", "abstract_needed"], default="all",
                    help="abstract_needed: only records whose abstract (after step 00b) is missing, a placeholder or truncated/short")
    ap.add_argument("--stage-label", default="grobid_stage")
    ap.add_argument("--cache-dir", required=True)
    ap.add_argument("--output-dir", required=True)
    ap.add_argument("--handoff-dir", required=True)
    ap.add_argument("--mode", choices=["auto", "service", "colab"], default="auto")
    ap.add_argument("--grobid-url", default=gc.DEFAULT_GROBID_URL)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--max-pages", type=int, default=80, help="longer PDFs are not sent to GROBID (manual long-document path); 0 = no limit")
    ap.add_argument("--expected-version", default=gc.GROBID_EXPECTED_VERSION, help="'any' only for tests")
    ap.add_argument("--retry-errors", action="store_true", help="call GROBID again for PDFs whose cached result is an error")
    args = ap.parse_args(argv)

    out = Path(args.output_dir)
    out.mkdir(parents=True, exist_ok=True)
    cache = Path(args.cache_dir)
    cache.mkdir(parents=True, exist_ok=True)
    handoff = Path(args.handoff_dir)
    expected = None if args.expected_version == "any" else args.expected_version
    print(f"[grobid-stage] {STAGE_VERSION} / {gc.GROBID_CORE_VERSION}: {args.stage_label}, GROBID {expected}, "
          f"params {gc.params_hash()}, mode {args.mode}, select {args.select}", flush=True)

    records = _load_jsonl(Path(args.input_jsonl))
    paths = link_documents(records, args.pdf_dir, args.manual_pdf_map)
    by_pdf: dict[str, dict[str, Any]] = {}
    report: list[dict[str, Any]] = []
    for rec in records:
        rid = str(rec.get("record_id"))
        status_abs = gc.abstract_status(rec.get("abstract"))
        selected = args.select == "all" or status_abs != "present"
        path = paths.get(rid)
        row: dict[str, Any] = {"record_id": rid, "title": rec.get("title"), "selected_for_grobid": selected, "abstract_status": status_abs,
                               "pdf_path": path, "pdf_sha256": None, "pages": None, "stage_status": None, "tei_status": None,
                               "grobid_version": None, "error_code": None, "elapsed_s": None, "processed_by": None}
        report.append(row)
        if not selected:
            row["stage_status"] = "not_selected"
            continue
        if not path or not Path(path).is_file():
            row["stage_status"] = "missing_document"
            continue
        if Path(path).suffix.lower() != ".pdf":
            row["stage_status"] = "not_pdf_structured_xml"
            continue
        key = str(Path(path).resolve())
        if key not in by_pdf:
            by_pdf[key] = {"pdf_path": path, "pages": _page_count(Path(path)), "record_ids": [], "pdf_sha256": gc.sha256_file(path)}
        item = by_pdf[key]
        item["record_ids"].append(rid)
        row["pages"] = item["pages"]
        row["pdf_sha256"] = item["pdf_sha256"]
        if args.max_pages and (item["pages"] or 0) > args.max_pages:
            row["stage_status"] = "skipped_long_document"
            item["skip"] = True

    allowed = {v["pdf_sha256"] for v in by_pdf.values() if not v.get("skip")}
    imported = import_colab_returns(handoff / "RETURN_FROM_COLAB", cache, allowed=allowed, expected_version=expected)
    if imported:
        print(f"[grobid-stage] Colab return imported: {dict(imported)}", flush=True)

    pending: list[dict[str, Any]] = []
    for item in by_pdf.values():
        if item.get("skip"):
            continue
        item["entry"] = gc.ensure_tei(item["pdf_path"], cache, None, expected_version=expected, pdf_sha256=item["pdf_sha256"])
        status = item["entry"].get("status")
        if status in {"missing", "stale_version", "corrupt"} or (status == "error" and (args.retry_errors or gc.auto_retry_due(item["entry"]))):
            pending.append(item)

    mode_used = args.mode
    if args.mode == "auto":
        mode_used = "service" if (pending and gc.GrobidClient(args.grobid_url).is_alive()) else ("colab" if pending else "cache_only")
    action_required = None
    handoff_info: dict[str, Any] = {}
    if pending and mode_used == "service":
        client = gc.GrobidClient(args.grobid_url)
        if not client.is_alive():
            print(f"[grobid-stage] FATAL: GROBID is not reachable at {args.grobid_url} (mode service).", flush=True)
            return 2
        version = client.version()
        if not gc.version_matches(version, expected):
            print(f"[grobid-stage] FATAL: GROBID at {args.grobid_url} is version {version!r}; expected {expected}. "
                  f"Use the image {gc.GROBID_DOCKER_IMAGE}.", flush=True)
            return 2
        print(f"[grobid-stage] GROBID {version} at {args.grobid_url}: {len(pending)} PDF(s), {args.workers} worker(s)", flush=True)

        def work(item: dict[str, Any]) -> dict[str, Any]:
            return gc.ensure_tei(item["pdf_path"], cache, client, expected_version=expected,
                                 retry_errors=args.retry_errors, pdf_sha256=item["pdf_sha256"])

        try:
            with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
                for done, (item, entry) in enumerate(zip(pending, pool.map(work, pending)), start=1):
                    item["entry"] = entry
                    if entry.get("status") != "ok":
                        print(f"[grobid-stage]   {item['record_ids'][0][:5]}: {entry.get('status')} {entry.get('error_code') or ''}", flush=True)
                    if done % 10 == 0 or done == len(pending):
                        print(f"[grobid-stage] {done}/{len(pending)}", flush=True)
        except gc.GrobidUnavailable as exc:
            print(f"[grobid-stage] FATAL: {exc}. Finished PDFs are cached; start the step again.", flush=True)
            return 2
    elif pending and mode_used == "colab":
        handoff_info = write_handoff(handoff, pending, expected_version=expected, stage_label=args.stage_label)
        action_required = "colab_grobid_handoff"
        print(f"[grobid-stage] Colab handoff written for {len(pending)} PDF(s): {handoff_info['upload_dir']}", flush=True)

    for row in report:
        if row["stage_status"]:
            continue
        item = next(v for v in by_pdf.values() if v["pdf_sha256"] == row["pdf_sha256"])
        entry = item.get("entry") or {}
        row["tei_status"] = entry.get("status")
        row["grobid_version"] = entry.get("grobid_version")
        row["error_code"] = entry.get("error_code")
        row["elapsed_s"] = entry.get("elapsed_s")
        row["processed_by"] = entry.get("processed_by")
        row["stage_status"] = {"ok": "tei_ready", "error": "grobid_error"}.get(str(entry.get("status")), "tei_missing")

    counts = Counter(r["stage_status"] for r in report)
    versions = sorted({str(r["grobid_version"]) for r in report if r.get("grobid_version")})
    summary = {
        "stage_version": STAGE_VERSION, "stage_label": args.stage_label, "grobid_core_version": gc.GROBID_CORE_VERSION,
        "expected_grobid_version": expected, "grobid_versions_in_cache": versions, "params_hash": gc.params_hash(),
        "mode_requested": args.mode, "mode_used": mode_used, "select": args.select, "grobid_url": args.grobid_url,
        "cache_dir": str(cache), "records": len(report), "selected_records": sum(1 for r in report if r["selected_for_grobid"]),
        "unique_pdfs": len(by_pdf), "status_counts": dict(counts), "tei_missing": counts.get("tei_missing", 0),
        "imported_from_colab": dict(imported), "action_required": action_required, "handoff": handoff_info,
        "created_utc": gc.utc_now(),
        "note": "Records without TEI (GROBID error, long document, XML, missing) use the classic extractor in Phase 2; nothing is excluded here.",
    }
    with (out / "grobid_stage_report.jsonl").open("w", encoding="utf-8") as fh:
        for row in report:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    (out / "grobid_stage_summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    try:
        from slr_core import write_xlsx  # noqa: PLC0415

        write_xlsx(report, out / "grobid_stage_report.xlsx", [(c, c) for c in REPORT_COLUMNS], sheet_name="grobid_stage")
    except Exception as exc:  # noqa: BLE001 - the JSONL report is authoritative
        print(f"[grobid-stage] note: xlsx report not written ({exc})", flush=True)
    print(json.dumps({k: summary[k] for k in ("mode_used", "status_counts", "action_required", "grobid_versions_in_cache")}, indent=2), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
