#!/usr/bin/env python3
"""GROBID pre-test for the L7 pilot (branch feature/grobid-architecture). Free: no API call.

Before the paid L7 run with the GROBID citation layer this script runs, on the real pilot
PDFs, every step that needs no API, and reports what the run will do:

  1. TEI for every pilot PDF (grobid_stage.py: local GROBID 0.9.1 or Colab handoff)
  2. preview of the abstracts before Phase 1:
     a. step 00b (enrich_abstracts.py, as on main) replayed OFFLINE from the shared API cache
        results/_abstract_cache: which empty abstracts the APIs will fill (no network call;
        without cached answers the column stays empty)
     b. step 00d (phase1_enrich_abstracts_grobid.py): the document abstract for every record
        without a usable abstract in the master, i.e. without 00b (an upper bound: in the run
        00d only acts on the records that are still without one after 00b)
  3. Phase-2 chunks as in runner step 08: the classic chunks (same as main, including the
     text-layer check: which records would stop at 08b) with the citation layer, i.e. how many
     citation callouts of the TEI land on the chunk text (the basis of the RQ1 origins, M5)
  4. TEI diagnostics per PDF (checks the TEI parser on real GROBID output)

Inputs come from the L7 environment (results/_setup/L7_INPUT/L7_env.ps1): CTIPEDIA_IDS_FILE,
CTIPEDIA_LEGACY_MASTER, CTIPEDIA_MANUAL_PDF_MAP, CTIPEDIA_PDF_DIR, plus
CTIPEDIA_GROBID_STAGE_MODE (auto | service | colab) and GROBID_URL. The TEI go to the shared
cache results/_grobid_cache, so the L7 run reuses them and calls GROBID no second time.
Run folders are not touched. The abstracts shown here are a preview from the canonical
master; the binding check is checkpoint 00e of the run.

Output: results/_grobid_pretest/GROBID_L7_PRETEST_REPORT.md, .json and .csv
Exit codes: 0 report written (status PASS or CHECK), 1 input error, 2 GROBID not reachable
or wrong version, 3 Colab handoff written (run the notebook, put GROBID_RETURN.zip into the
return folder, start this script again).
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import subprocess
import sys
from collections import Counter
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
sys.path.insert(0, str(HERE))

import grobid_core as gc  # noqa: E402

PRETEST_VERSION = "ctipedia_grobid_l7_pretest_v2_0"
API_PREVIEW_JSONL = "pretest_records_api_abstracts.jsonl"
MIN_CALLOUT_TARGET_SHARE = 0.50  # citation callouts linked to a reference-list entry
MIN_ON_CHUNKS_SHARE = 0.80       # per record: TEI callouts placed on the classic chunk text
# Same chunk parameters as step 08 of RUN_CTIpedia_30_ONECLICK_EX569.ps1
CHUNK_ARGS = ["--max-pages-to-scan", "80", "--standard-paper-max-pages", "80", "--target-chunk-chars", "950",
              "--max-chunk-chars", "1250", "--min-chunk-chars", "120", "--overlap-sentences", "1",
              "--include-first-pages", "4", "--include-last-pages", "2", "--min-page-coverage", "0.95"]
CSV_COLUMNS = ["record_id", "stage_status", "error_code", "pages", "coverage_status", "classic_reason", "classic_detail",
               "page_coverage_ratio", "chunks_total", "citation_layer_status", "grobid_identity_status", "grobid_title_similarity",
               "grobid_text_ratio", "tei_bibr_callouts", "tei_bibr_callouts_with_target", "callouts_on_chunks", "callouts_on_chunks_share",
               "callouts_by_method", "reference_numbers", "chunks_with_citations", "tei_bibliography_entries",
               "grobid_bibliography_in_corpus", "grobid_cited_references", "tei_sentences", "tei_abstract_chars", "abstract_status",
               "api_abstract_00b", "enrichment_action", "enrichment_reason", "processed_by", "grobid_version", "pdf_sha256", "title"]


def _env(name: str, default: str | Path | None = None) -> str | None:
    value = os.getenv(name)
    return value.strip() if value and value.strip() else (str(default) if default is not None else None)


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    with path.open("r", encoding="utf-8-sig") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def _run(step: str, args: list[str], log_dir: Path) -> int:
    log = log_dir / f"{step}.log"
    print(f"[pretest] {step} ...", flush=True)
    with log.open("w", encoding="utf-8") as fh:
        proc = subprocess.run([sys.executable, *args], stdout=fh, stderr=subprocess.STDOUT, cwd=str(HERE))
    if proc.returncode != 0:
        tail = log.read_text(encoding="utf-8", errors="replace").splitlines()[-15:]
        print("\n".join(tail))
        print(f"[pretest] {step} stopped with exit code {proc.returncode}; full log: {log}")
    return proc.returncode


def _tei_diagnostics(pdf_path: str | None, sha: str | None, cache: Path, expected: str | None) -> dict[str, Any]:
    if not pdf_path or not sha:
        return {}
    entry = gc.ensure_tei(pdf_path, cache, None, expected_version=expected, pdf_sha256=sha)
    if entry.get("status") != "ok":
        return {}
    try:
        from slr_core import _infer_xml_section_hint as classifier  # noqa: PLC0415
    except Exception:  # noqa: BLE001 - diagnostics work without the pipeline vocabulary
        classifier = None
    doc = gc.parse_tei(Path(entry["tei_path"]).read_text(encoding="utf-8"), section_classifier=classifier)
    s = gc._summary(doc)  # noqa: SLF001 - the inspection summary of grobid_core
    return {"tei_sentences": s["sentences"], "tei_sentences_with_coords": s["sentences_with_coords"],
            "tei_bibr_callouts": s["bibr_callouts"], "tei_bibr_callouts_with_target": s["bibr_callouts_with_target"],
            "tei_bibliography_entries": s["bibliography_entries"], "tei_abstract_chars": s["abstract_chars"],
            "tei_units_by_kind": s["units_by_kind"]}


def api_abstract_label(record: dict[str, Any]) -> str:
    """Result of the offline replay of step 00b for one record."""
    info = record.get("abstract_enrichment")
    if not isinstance(info, dict):
        return "not_empty"  # 00b only looks at empty abstracts; all others pass unchanged
    if info.get("status") == "filled":
        return str(info.get("source") or "filled")
    return "not_filled"  # not found, or no cached answer (see api_abstracts_00b_note)


def build_rows(records: list[dict[str, Any]], out: Path, cache: Path, expected: str | None) -> list[dict[str, Any]]:
    stage = {r["record_id"]: r for r in _read_jsonl(out / "stage" / "grobid_stage_report.jsonl")}
    api = {str(r.get("record_id")): r for r in _read_jsonl(out / "api_abstracts" / API_PREVIEW_JSONL)}
    enrich = {r["record_id"]: r for r in _read_jsonl(out / "document_abstracts" / "document_abstract_report.jsonl")}
    chunks = {r["record_id"]: r for r in _read_jsonl(out / "chunks" / "phase2_fulltext_chunks.jsonl")}
    failures = {str(r.get("record_id")): r for r in _read_jsonl(out / "chunks" / "phase2_fulltext_chunk_failures.jsonl")}
    rows = []
    for rec in records:
        rid = str(rec["record_id"])
        st, en, ch = stage.get(rid, {}), enrich.get(rid, {}), chunks.get(rid, {})
        stats = ch.get("stats") or {}
        fail = failures.get(rid) or {}
        row = {
            "record_id": rid, "title": rec.get("title"), "stage_status": st.get("stage_status"), "error_code": st.get("error_code"),
            "pages": st.get("pages"), "processed_by": st.get("processed_by"), "grobid_version": st.get("grobid_version"),
            "pdf_sha256": st.get("pdf_sha256"), "abstract_status": st.get("abstract_status"),
            # the classic extractor of step 08 (same as main): would the record stop at 08b, and why?
            "coverage_status": stats.get("coverage_status"),
            "classic_reason": None if stats.get("coverage_status") == "PASS" else (ch.get("extraction_error") or fail.get("reason")),
            "classic_detail": fail.get("error") or None,
            "page_coverage_ratio": stats.get("page_coverage_ratio"), "chunks_total": stats.get("chunks_total"),
            "citation_layer_status": stats.get("citation_layer_status"),
            "grobid_identity_status": stats.get("grobid_identity_status"), "grobid_title_similarity": stats.get("grobid_title_similarity"),
            "grobid_text_ratio": stats.get("grobid_text_ratio"),
            "callouts_on_chunks": stats.get("grobid_callouts_on_chunks"), "callouts_on_chunks_share": stats.get("grobid_callouts_on_chunks_share"),
            "callouts_by_method": ", ".join(f"{k}:{v}" for k, v in sorted((stats.get("grobid_callouts_by_method") or {}).items()) if v),
            "reference_numbers": stats.get("grobid_reference_numbers"),
            "chunks_with_citations": sum(1 for c in ch.get("chunks") or [] if c.get("citation_callouts")),
            "grobid_bibliography_in_corpus": stats.get("grobid_bibliography_in_corpus"),
            "grobid_cited_references": stats.get("grobid_cited_references"),
            "api_abstract_00b": api_abstract_label(api[rid]) if rid in api else None,
            "enrichment_action": en.get("enrichment_action"), "enrichment_reason": en.get("enrichment_reason"),
        }
        row.update(_tei_diagnostics(st.get("pdf_path"), st.get("pdf_sha256"), cache, expected))
        rows.append(row)
    return rows


def verdict(rows: list[dict[str, Any]]) -> tuple[str, list[str], dict[str, Any]]:
    ready = [r for r in rows if r.get("stage_status") == "tei_ready"]
    bibr = sum(int(r.get("tei_bibr_callouts") or 0) for r in ready)
    linked = sum(int(r.get("tei_bibr_callouts_with_target") or 0) for r in ready)
    layer_ok = [r for r in rows if r.get("citation_layer_status") == "ok"]
    tei_linked = sum(int(r.get("tei_bibr_callouts_with_target") or 0) for r in layer_ok)
    on_chunks = sum(int(r.get("callouts_on_chunks") or 0) for r in layer_ok)
    metrics = {
        "records": len(rows), "stage_status": dict(Counter(str(r.get("stage_status")) for r in rows)),
        "classic_coverage_status": dict(Counter(str(r.get("coverage_status")) for r in rows)),
        "citation_layer_status": dict(Counter(str(r.get("citation_layer_status")) for r in rows)),
        "identity_status": dict(Counter(str(r.get("grobid_identity_status")) for r in ready)),
        "api_abstracts_00b": dict(Counter(str(r.get("api_abstract_00b")) for r in rows)),
        "enrichment_actions": dict(Counter(str(r.get("enrichment_action")) for r in rows)),
        "callout_target_share": round(linked / bibr, 3) if bibr else None,
        "callouts_on_chunks": on_chunks, "tei_callouts_with_target": tei_linked,
        "callouts_on_chunks_share": round(on_chunks / tei_linked, 3) if tei_linked else None,
        "chunks_with_citations": sum(int(r.get("chunks_with_citations") or 0) for r in rows),
    }
    checks: list[str] = []
    if not ready:
        checks.append("Keine einzige TEI vorhanden: GROBID-Schritt prüfen (stage_status, error_code).")
    empty = [r["record_id"] for r in ready if not r.get("tei_sentences")]
    if empty:
        checks.append("TEI ohne Sätze (Parser oder GROBID-Ausgabe prüfen): " + ", ".join(empty))
    stopped = [f"{r['record_id']} ({r.get('classic_reason') or r.get('coverage_status')})" for r in rows if r.get("coverage_status") != "PASS"]
    if stopped:
        checks.append("Diese Records hielten in 08b an (klassische Prüfung wie auf main): " + "; ".join(stopped))
    no_layer = [f"{r['record_id']} ({r.get('citation_layer_status')})" for r in ready
                if r.get("coverage_status") == "PASS" and r.get("citation_layer_status") != "ok"]
    if no_layer:
        checks.append("Ohne Zitationsschicht trotz TEI: " + "; ".join(no_layer))
    low = [f"{r['record_id']} ({r.get('callouts_on_chunks_share')})" for r in layer_ok
           if r.get("callouts_on_chunks_share") is not None and float(r["callouts_on_chunks_share"]) < MIN_ON_CHUNKS_SHARE]
    if low:
        checks.append(f"Weniger als {MIN_ON_CHUNKS_SHARE:.0%} der Zitatverweise auf dem Chunktext (RQ1-Herkünfte dort stichprobenartig prüfen): " + "; ".join(low))
    if metrics["callout_target_share"] is not None and metrics["callout_target_share"] < MIN_CALLOUT_TARGET_SHARE:
        checks.append(f"Nur {metrics['callout_target_share']:.0%} der Zitatverweise sind mit dem Literaturverzeichnis verknüpft (erwartet >= {MIN_CALLOUT_TARGET_SHARE:.0%}).")
    mismatch = [r["record_id"] for r in ready if r.get("grobid_identity_status") == "doi_mismatch"]
    if mismatch:
        checks.append("DOI im PDF passt nicht zum Record (falsches PDF?): " + ", ".join(mismatch))
    return ("PASS" if not checks else "CHECK"), checks, metrics


def api_cache_note(out: Path) -> str:
    """One line on the offline replay of step 00b (empty when the step did not run)."""
    path = out / "api_abstracts" / "abstract_enrichment_report.json"
    if not path.exists():
        return "nicht gelaufen (Log in _logs)"
    rep = json.loads(path.read_text(encoding="utf-8"))
    misses = sum(int(v) for k, v in (rep.get("http_stats") or {}).items() if str(k).startswith("cache_miss_offline"))
    keys = ", ".join(k for k, v in sorted((rep.get("keys_present") or {}).items()) if v) or "keine"
    text = f"{rep.get('missing_before')} ohne Abstract, {rep.get('filled_total')} aus dem Cache gefüllt {rep.get('filled_by_source') or {}}"
    if misses:
        text += (f"; {misses} Anfrage(n) ohne Antwort im Cache: Spalte unvollständig (results\\_abstract_cache vom main-Rechner"
                 " kopieren oder ohne Vorschau weiter; der Lauf fragt die APIs selbst)")
    return text + f"; Keys in diesem Fenster: {keys}"


def write_reports(out: Path, rows: list[dict[str, Any]], status: str, checks: list[str], metrics: dict[str, Any],
                  stage_summary: dict[str, Any]) -> None:
    api_note = api_cache_note(out)
    payload = {"pretest_version": PRETEST_VERSION, "grobid_core_version": gc.GROBID_CORE_VERSION,
               "expected_grobid_version": gc.GROBID_EXPECTED_VERSION, "params_hash": gc.params_hash(),
               "grobid_mode_used": stage_summary.get("mode_used"), "status": status, "checks": checks, "metrics": metrics,
               "api_abstracts_00b_note": api_note, "records": rows, "created_utc": gc.utc_now(), "api_calls": 0}
    (out / "GROBID_L7_PRETEST_REPORT.json").write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    with (out / "GROBID_L7_PRETEST_REPORT.csv").open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=CSV_COLUMNS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)

    def cell(value: Any) -> str:
        return "" if value is None else str(value).replace("|", "/")

    lines = [
        f"# GROBID-Vortest L7: {status}", "",
        f"GROBID {gc.GROBID_EXPECTED_VERSION}, Parameter {gc.params_hash()}, Modus {stage_summary.get('mode_used')}, keine API-Aufrufe.", "",
        f"- Records: {metrics['records']}; GROBID-Schritt: {metrics['stage_status']}",
        f"- Klassische Chunks (Schritt 08, wie auf main): {metrics['classic_coverage_status']}",
        f"- Zitationsschicht je Record: {metrics['citation_layer_status']}",
        f"- Zitatverweise auf dem Chunktext: {metrics['callouts_on_chunks']} von {metrics['tei_callouts_with_target']} ({metrics['callouts_on_chunks_share']})",
        f"- Identität TEI ↔ Record: {metrics['identity_status']}",
        f"- Schritt 00b, Abstracts aus den APIs (offline aus results\\_abstract_cache): {api_note}",
        f"- Schritt 00d, Abstract aus dem Dokument (Vorschau ohne 00b, also Obergrenze): {metrics['enrichment_actions']}",
        f"- Zitatverweise mit Ziel im Literaturverzeichnis (TEI): {metrics['callout_target_share']}; Chunks mit Zitaten: {metrics['chunks_with_citations']}",
        "", "## Prüfhinweise", *([f"- {c}" for c in checks] or ["- keine"]), "",
        "## Je Record", "",
        "| record_id | GROBID | Klassisch (08b) | Schicht | Identität | Verweise auf Chunks | Lit./zitiert/im Korpus | 00b API | 00d Dokument |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        classic = "PASS" if r.get("coverage_status") == "PASS" else f"{r.get('coverage_status')}: {r.get('classic_reason') or ''}"
        placed = f"{r.get('callouts_on_chunks')}/{r.get('tei_bibr_callouts_with_target')}" if r.get("citation_layer_status") == "ok" else ""
        lines.append("| " + " | ".join(cell(x) for x in (
            r["record_id"][:40], r.get("stage_status"), classic, r.get("citation_layer_status"),
            r.get("grobid_identity_status"), placed,
            f"{r.get('tei_bibliography_entries', '')}/{r.get('grobid_cited_references') or ''}/{r.get('grobid_bibliography_in_corpus') or ''}",
            r.get("api_abstract_00b"), r.get("enrichment_action"))) + " |")
    lines += ["", "PASS: der Lauf kann starten (die TEI liegen im Cache). CHECK: Prüfhinweise lesen und diesen Bericht"
              " (MD + CSV) vor dem bezahlten Lauf schicken; er enthält keine Volltexte."]
    (out / "GROBID_L7_PRETEST_REPORT.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    results_default = Path(_env("CTIPEDIA_RESULTS_ROOT", REPO / "results"))
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--ids-file", default=_env("CTIPEDIA_IDS_FILE", results_default / "_l2_l7_setup" / "L7_pilot_ids.txt"))
    ap.add_argument("--master", default=_env("CTIPEDIA_LEGACY_MASTER", HERE / "RECHECK_INPUT" / "phase1_master_pdf_final_CANONICAL.jsonl"))
    ap.add_argument("--manual-pdf-map", default=_env("CTIPEDIA_MANUAL_PDF_MAP"))
    ap.add_argument("--pdf-dir", default=_env("CTIPEDIA_PDF_DIR", REPO / "data" / "pdfs"))
    ap.add_argument("--results-root", default=str(results_default))
    ap.add_argument("--output-dir", default=None, help="default: <results-root>/_grobid_pretest")
    ap.add_argument("--mode", default=_env("CTIPEDIA_GROBID_STAGE_MODE", "auto"), choices=["auto", "service", "colab"])
    ap.add_argument("--grobid-url", default=_env("GROBID_URL", gc.DEFAULT_GROBID_URL))
    ap.add_argument("--expected-version", default=gc.GROBID_EXPECTED_VERSION, help="'any' only for tests")
    ap.add_argument("--workers", type=int, default=4)
    args = ap.parse_args(argv)

    if not args.manual_pdf_map or not Path(args.manual_pdf_map).is_file():
        print("[pretest] PDF-Map fehlt: zuerst . .\\results\\_setup\\L7_INPUT\\L7_env.ps1 in diesem Fenster laden (oder --manual-pdf-map).")
        return 1
    for label, value in (("IDs", args.ids_file), ("Master", args.master)):
        if not value or not Path(value).is_file():
            print(f"[pretest] {label}-Datei fehlt: {value}")
            return 1
    # Sub-steps run with cwd=HERE (pipeline/), not the caller's working directory.
    # Normalize ALL paths passed to subprocesses so --output-dir works relative to
    # the repo root, including an explicitly supplied relative path (L7 rc4 fix).
    args.ids_file = str(Path(args.ids_file).resolve())
    args.master = str(Path(args.master).resolve())
    args.manual_pdf_map = str(Path(args.manual_pdf_map).resolve())
    args.pdf_dir = str(Path(args.pdf_dir).resolve())
    results = Path(args.results_root).resolve()
    out = Path(args.output_dir).resolve() if args.output_dir else results / "_grobid_pretest"
    logs = out / "_logs"
    logs.mkdir(parents=True, exist_ok=True)
    cache = results / "_grobid_cache"  # same shared cache as the OneClick runner
    expected = None if args.expected_version == "any" else args.expected_version

    ids = list(dict.fromkeys(x.strip() for x in Path(args.ids_file).read_text(encoding="utf-8-sig").splitlines() if x.strip()))
    wanted = set(ids)
    found: dict[str, dict[str, Any]] = {}
    with Path(args.master).open("r", encoding="utf-8-sig") as fh:
        for line in fh:
            if line.strip():
                row = json.loads(line)
                if str(row.get("record_id")) in wanted:
                    found[str(row["record_id"])] = row
    missing = [i for i in ids if i not in found]
    if missing:
        print(f"[pretest] {len(missing)} record_id(s) not in the master: {', '.join(missing[:5])}")
        return 1
    records = [found[i] for i in ids]
    records_path = out / "pretest_records.jsonl"
    records_path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records), encoding="utf-8")
    print(f"[pretest] {PRETEST_VERSION}: {len(records)} records, GROBID {expected}, mode {args.mode}, cache {cache}")

    code = _run("1_grobid_stage", [str(HERE / "grobid_stage.py"), "--input-jsonl", str(records_path), "--manual-pdf-map", args.manual_pdf_map,
                                   "--pdf-dir", str(args.pdf_dir), "--select", "all", "--stage-label", "l7_pretest", "--cache-dir", str(cache),
                                   "--output-dir", str(out / "stage"), "--handoff-dir", str(out / "_grobid_handoff"), "--mode", args.mode,
                                   "--grobid-url", args.grobid_url, "--workers", str(args.workers), "--max-pages", "80",
                                   "--expected-version", args.expected_version], logs)
    if code != 0:
        print("[pretest] GROBID stage failed; inspect the subprocess traceback/log above before diagnosing the service. "
              "A stage failure does not necessarily mean Docker/GROBID is unavailable.")
        return 2
    stage_summary = json.loads((out / "stage" / "grobid_stage_summary.json").read_text(encoding="utf-8"))
    if stage_summary.get("action_required") == "colab_grobid_handoff":
        handoff = stage_summary.get("handoff") or {}
        print(f"[pretest] Colab nötig für {handoff.get('handoff_pdfs')} PDF(s). Anleitung: {handoff.get('instructions')}")
        print(f"[pretest] Upload: {handoff.get('upload_zip')}")
        print(f"[pretest] GROBID_RETURN.zip danach unverändert nach {handoff.get('return_dir')} legen und dieses Skript erneut starten.")
        return 3
    print(f"[pretest] GROBID: {stage_summary.get('status_counts')}")
    # 00b offline: replays cached API answers only, never fails the pre-test
    _run("2a_api_abstracts_offline", [str(HERE / "enrich_abstracts.py"), "--input", str(records_path),
                                       "--output", str(out / "api_abstracts" / API_PREVIEW_JSONL), "--report-dir", str(out / "api_abstracts"),
                                       "--cache-dir", str(results / "_abstract_cache"), "--offline"], logs)
    reject = out / "document_abstracts" / "document_abstract_reject_ids.txt"
    if _run("2b_document_abstracts", [str(HERE / "phase1_enrich_abstracts_grobid.py"), "--input-jsonl", str(records_path),
                                      "--manual-pdf-map", args.manual_pdf_map, "--pdf-dir", str(args.pdf_dir), "--cache-dir", str(cache),
                                      "--output-dir", str(out / "document_abstracts"), "--reject-ids-file", str(reject),
                                      "--expected-version", args.expected_version], logs) != 0:
        return 1
    if _run("3_fulltext_chunks", [str(HERE / "phase2_build_fulltext_chunks.py"), "--phase1-master", str(records_path),
                                  "--pdf-dir", str(args.pdf_dir), "--manual-pdf-map", args.manual_pdf_map, "--output-dir", str(out / "chunks"),
                                  "--pdf-backend", "auto", "--citation-layer", "grobid", *CHUNK_ARGS, "--grobid-cache-dir", str(cache),
                                  "--grobid-expected-version", args.expected_version, "--corpus-master", str(args.master)], logs) != 0:
        return 1
    rows = build_rows(records, out, cache, expected)
    status, checks, metrics = verdict(rows)
    write_reports(out, rows, status, checks, metrics, stage_summary)
    print(f"[pretest] STATUS: {status}")
    for c in checks:
        print(f"[pretest]   - {c}")
    print(f"[pretest] classic chunks (08): {metrics['classic_coverage_status']}; citation layer: {metrics['citation_layer_status']}")
    print(f"[pretest] citation callouts on the chunk text: {metrics['callouts_on_chunks']} of {metrics['tei_callouts_with_target']}")
    print(f"[pretest] 00b API abstracts (offline, cache): {metrics['api_abstracts_00b']}")
    print(f"[pretest] 00d document abstracts (preview without 00b): {metrics['enrichment_actions']}")
    print(f"[pretest] report: {out / 'GROBID_L7_PRETEST_REPORT.md'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
