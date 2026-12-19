#!/usr/bin/env python3
"""Finish a checkpointed Colab semantic run with bounded memory: no GPU, no model, no recomputation.

Why (28.11.2026, full run full_v4_1, register 20): all 5,813 papers were ranked on a T4 and saved in the Drive
checkpoint, but the builder's finalization was killed (SIGKILL, 12.7 GB system RAM). It holds every output in
memory (~7.5 GB for the full run), builds the flat list on top and hashes the review source as one string
(another ~6 GB). This tool reads the checkpoint record by record and writes the same files as the builder:

* JSONL files byte for byte (candidates, windows, flat, score matrix),
* the report and flat workbooks with the builder's own write_xlsx,
* the review bundle with the builder's own write_review_bundle and the same source_content_sha256
  (the hash over the full outputs is computed in a stream; the workbook only needs per-record fields),
* the validation artifacts with slr_validate.validate_rows, one record at a time,
* then, like COLAB_RUN_SEMANTIC_V4.py after the builder, the score-matrix manifest and the seven return files.

Nothing is computed: every record must already be in the checkpoint (a missing or unreadable record stops the
tool; cell 5 of the notebook computes it on the GPU). The builder file stays unchanged; its SHA-256 is part of
the checkpoint fingerprint, which is checked against the handoff files before anything is written.

Colab (after cells 2-4 of the notebook):
    python3 -u colab_finalize_semantic.py --root /content/ctipedia_handoff --checkpoint-dir <RUN_DIR>/checkpoint \\
        --return-dir /content/RETURN_FROM_COLAB --status-text <RUN_DIR>/STATUS.txt
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Iterator

STEP_ID = "phase2_semantic_candidates"
NEXT_STEP = "phase2_evidence_atoms"
INPUT_NAME = "phase2_fulltext_chunks_READY.jsonl"
CONFIG_NAME = "semantic_retrieval_config_v4.json"
# Keys of the checkpoint fingerprint that tie it to this handoff; recomputed from the files and compared.
# Only results of the productive GPU run are taken over (the self-test sets this to None for its CPU checkpoint).
REQUIRED_BACKEND: str | None = "hybrid_rerank"
# Copied from phase2_build_semantic_windows._run_records (builder b202a793..., 10.11.2026); the self-test
# compares every output with the builder's own finalization, so a drift in either copy is caught there.
REPORT_COLUMNS = [
    "record_id", "title", "coverage_status", "coverage_reasons", "chunks_scored", "query_families", "candidates",
    "pages_selected", "middle_candidates", "first_anchor_pages", "first_anchor_candidate_ratio", "group_candidate_counts",
    "group_rescue_added", "group_rescue_shortfalls", "middle_rescue_added", "middle_rescue_shortfalls",
    "post_cap_group_shortfalls", "post_cap_middle_shortfalls", "candidate_cap", "mandatory_candidate_overflow",
    "highest_omitted_candidate_score", "backend", "dense_used", "query_profile", "embedding_model", "reranker_model",
    "retrieval_config_version", "retrieval_config_sha256", "reranker_saturation_warning_families", "auto_continue", "auto_reason",
]
FLAT_COLUMNS = [
    "record_id", "title", "window_id", "source_chunk_id", "page", "section_hint", "document_quarter", "rq_hint",
    "matched_query_families", "matched_query_ids", "matched_queries", "score", "score_breakdown", "selection_reasons",
    "previous_chunk_id", "next_chunk_id", "text",
]
CONTEXT_FIELDS = [
    "stats.coverage_status", "stats.coverage_reasons", "stats.chunks_scored", "stats.query_families", "stats.candidates", "stats.pages_selected",
    "stats.middle_candidates", "stats.first_anchor_candidate_ratio", "stats.group_candidate_counts", "stats.group_rescue_shortfalls",
    "stats.middle_rescue_shortfalls", "stats.post_cap_group_shortfalls", "stats.post_cap_middle_shortfalls", "stats.backend", "stats.dense_used",
    "stats.retrieval_config_version", "stats.retrieval_config_sha256",
]
RETURN_FILES = [  # COLAB_RUN_SEMANTIC_V4.run: six results, then the manifest
    "phase2_semantic_candidates.jsonl",
    "phase2_semantic_candidates_flat.xlsx",
    "phase2_semantic_candidates_report.xlsx",
    "review/phase2_semantic_candidates_review.xlsx",
    "review/phase2_semantic_candidates_review_REVIEW_GUIDE.md",
    "validation/phase2_semantic_candidates_validation_summary.json",
]


def auto_decision(r: dict[str, Any]) -> tuple[bool, str]:
    """The builder's lambda for write_review_bundle."""
    return (bool((r.get("stats") or {}).get("coverage_status") in {"PASS", "RETRIEVAL_DEGRADED"} and r.get("windows")),
            ";".join((r.get("stats") or {}).get("coverage_reasons") or []) or "semantic candidates available")


class FinalizeError(RuntimeError):
    pass


# ---------------------------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------------------------
def _memory_gb() -> tuple[float | None, float | None]:
    """(current, peak) resident memory of this process in GB (Linux); (None, None) elsewhere."""
    try:
        values = {}
        for line in Path("/proc/self/status").read_text().splitlines():
            if line.startswith(("VmRSS:", "VmHWM:")):
                key, val = line.split(":", 1)
                values[key] = int(val.split()[0]) / 1024 / 1024
        return values.get("VmRSS"), values.get("VmHWM")
    except OSError:
        return None, None


class Status:
    """Console lines plus an optional human-readable status file (e.g. STATUS.txt in the Drive run folder)."""

    def __init__(self, path: str | None, tz_name: str) -> None:
        self.path = Path(path) if path else None
        self.started = time.time()
        try:
            from zoneinfo import ZoneInfo
            self.tz = ZoneInfo(tz_name)
        except Exception:
            self.tz = timezone.utc
        self.tz_name = tz_name

    def __call__(self, text: str, *, state: str = "Zusammenführung läuft") -> None:
        now, peak = _memory_gb()
        mem = f" | RAM {now:.2f} GB (Spitze {peak:.2f} GB)" if now is not None else ""
        elapsed = int(time.time() - self.started)
        print(f"[finalize {elapsed // 60:3d}:{elapsed % 60:02d}] {text}{mem}", flush=True)
        if self.path is None:
            return
        stamp = datetime.now(self.tz).strftime("%Y-%m-%d %H:%M:%S")
        body = ["CTIpedia Semantic Retrieval – Status", f"Stand: {stamp} ({self.tz_name})", "",
                f"Status: {state} (aus dem Checkpoint, ohne GPU)", f"Hinweis: {text}"]
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_name(f".{self.path.name}.{os.getpid()}.tmp")
            tmp.write_text("\n".join(body) + "\n", encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError as exc:  # a Drive hiccup must not stop the tool
            print(f"warning: could not write status file: {exc}", flush=True)


def iter_ready_ids(source: Path) -> Iterator[str | None]:
    """record_id of every record the builder processes (load_jsonl + pipeline_continue filter), one line at a time."""
    with source.open("r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            row = json.loads(line)
            if row.get("pipeline_continue") is not False:
                yield row.get("record_id")


class JsonlRows:
    """A read-only, re-iterable view of the first `count` rows of a JSONL file.

    slr_core.write_xlsx only slices from the start (rows[:300], rows[:XLSX_MAX_DATA_ROWS]), asks len() and
    iterates; this view answers those from the file, so the builder's own workbook writer runs unchanged
    without holding the ~300,000 flat candidate rows in memory.
    """

    def __init__(self, path: Path, count: int) -> None:
        self.path, self.count = path, count

    def __len__(self) -> int:
        return self.count

    def __getitem__(self, item: Any) -> "JsonlRows":
        if not isinstance(item, slice) or item.start not in (None, 0) or item.step not in (None, 1):
            raise TypeError("JsonlRows supports only rows[:n]")
        stop = self.count if item.stop is None else max(0, min(self.count, int(item.stop)))
        return JsonlRows(self.path, stop)

    def __iter__(self) -> Iterator[dict[str, Any]]:
        if not self.count:
            return
        seen = 0
        with self.path.open("r", encoding="utf-8") as fh:
            for line in fh:
                yield json.loads(line)
                seen += 1
                if seen >= self.count:
                    return
        if seen != self.count:
            raise FinalizeError(f"{self.path}: expected {self.count} rows, found {seen}")


def _write_line(fh: Any, obj: Any) -> None:
    fh.write(json.dumps(obj, ensure_ascii=False) + "\n")  # slr_core.save_jsonl


# ---------------------------------------------------------------------------------------------
# checkpoint identity
# ---------------------------------------------------------------------------------------------
def verify_checkpoint(builder: Any, root: Path, checkpoint_dir: Path, job: dict[str, Any], say: Status) -> tuple[dict[str, Any], list[str | None]]:
    """The checkpoint's fingerprint must be the one the builder computes for this handoff."""
    meta_path = checkpoint_dir / "checkpoint_meta.json"
    if not meta_path.exists():
        raise FinalizeError(f"Kein Checkpoint in {checkpoint_dir} (checkpoint_meta.json fehlt).")
    fp = json.loads(meta_path.read_text(encoding="utf-8")).get("fingerprint") or {}
    source = root / INPUT_NAME
    config = root / CONFIG_NAME
    say("Eingabe lesen (record_ids) und Prüfsummen berechnen …")
    ids = list(iter_ready_ids(source))
    # The scoring settings are taken from the checkpoint itself: they describe how its records were computed.
    # Everything that ties it to this handoff (input, record list, builder, config) is recomputed by the
    # builder's own checkpoint_fingerprint and must match.
    ns = SimpleNamespace(
        retrieval_config=str(config), query_profile=fp.get("query_profile"), backend=fp.get("backend"),
        embedding_model=fp.get("embedding_model"), reranker_model=fp.get("reranker_model"),
        raw_top_k=fp.get("raw_top_k"), rerank_top_k=fp.get("rerank_top_k"),
        max_candidates_per_record=fp.get("max_candidates_per_record"), encode_batch_size=fp.get("encode_batch_size"),
        rerank_batch_size=fp.get("rerank_batch_size"), rerank_calls=fp.get("rerank_calls"),
        allow_dependency_fallback=bool(fp.get("allow_dependency_fallback")),
    )
    expected = builder.checkpoint_fingerprint(str(source), [{"record_id": rid} for rid in ids], ns)
    changed = sorted(k for k in set(expected) | set(fp) if expected.get(k) != fp.get(k))
    if changed:
        detail = "; ".join(f"{k}: Checkpoint={fp.get(k)!r}, Handoff={expected.get(k)!r}" for k in changed)
        raise FinalizeError(f"Checkpoint passt nicht zu diesem Handoff ({detail}). Nichts geschrieben.")
    if REQUIRED_BACKEND and (fp.get("backend") != REQUIRED_BACKEND or fp.get("allow_dependency_fallback")):
        raise FinalizeError(f"Checkpoint stammt nicht aus dem produktiven GPU-Lauf (backend={fp.get('backend')!r}, "
                            f"allow_dependency_fallback={fp.get('allow_dependency_fallback')!r}).")
    # Information only: colab_job_config.json may have been edited after the run (e.g. batch 64 -> 16).
    job_view = {"embedding_model": job.get("embedding_model"), "reranker_model": job.get("reranker_model"),
                "raw_top_k": job.get("raw_top_k", 80), "rerank_top_k": job.get("rerank_top_k", 12),
                "max_candidates_per_record": job.get("max_candidates_per_record", 120),
                "encode_batch_size": job.get("encode_batch_size", 16), "rerank_batch_size": job.get("rerank_batch_size", 8),
                "rerank_calls": job.get("rerank_calls") or "per_family"}
    settings = ", ".join(f"{k}={fp.get(k)}" for k in job_view)
    say(f"Checkpoint passt zum Handoff ({len(ids)} Papers, Builder {fp['builder_sha256'][:12]}, Eingabe {fp['input_sha256'][:12]}). "
        f"Einstellungen laut Checkpoint: {settings}")
    differs = {k: (fp.get(k), v) for k, v in job_view.items() if fp.get(k) != v}
    if differs:
        say("Hinweis: colab_job_config.json weicht vom Checkpoint ab (maßgeblich ist der Checkpoint): "
            + "; ".join(f"{k} Checkpoint={a} Datei={b}" for k, (a, b) in differs.items()))
    return fp, ids


# ---------------------------------------------------------------------------------------------
# validation (slr_validate.write_validation_artifacts, one record at a time)
# ---------------------------------------------------------------------------------------------
def stream_validation(input_path: Path, model_name: str, output_dir: Path, prefix: str) -> dict[str, Any]:
    from slr_core import save_json, save_jsonl, write_xlsx
    from slr_models import schema_for
    from slr_validate import validate_rows

    output_dir.mkdir(parents=True, exist_ok=True)
    save_json(output_dir / f"{prefix}_schema.json", schema_for(model_name))
    rows = valid_count = 0
    invalid: list[dict[str, Any]] = []
    with (output_dir / f"{prefix}_valid.jsonl").open("w", encoding="utf-8") as vf, \
            Path(input_path).open("r", encoding="utf-8-sig") as fh:
        for line_no, line in enumerate(fh, start=1):  # slr_validate.read_jsonl
            raw = line.strip()
            if not raw:
                continue
            obj = json.loads(raw)
            obj["__line_no"] = line_no
            rows += 1
            valid, bad = validate_rows([obj], model_name)
            for item in valid:
                _write_line(vf, item)
            valid_count += len(valid)
            invalid.extend(bad)
    save_jsonl(output_dir / f"{prefix}_invalid.jsonl", invalid)
    report = {"input": str(input_path), "model": model_name, "rows": rows, "valid": valid_count,
              "invalid": len(invalid), "status": "pass" if not invalid else "fail"}
    save_json(output_dir / f"{prefix}_validation_summary.json", report)
    write_xlsx([report], output_dir / f"{prefix}_validation_summary.xlsx", [
        ("input", "input"), ("model", "model"), ("rows", "rows"),
        ("valid", "valid"), ("invalid", "invalid"), ("status", "status"),
    ], sheet_name="summary")
    if invalid:
        flat = [{"line_no": item.get("line_no"), "record_id": item.get("record_id"), "error": e}
                for item in invalid for e in item.get("errors") or []]
        write_xlsx(flat, output_dir / f"{prefix}_validation_errors.xlsx", [
            ("line_no", "line_no"), ("record_id", "record_id"), ("error", "error"),
        ], sheet_name="errors")
    return report


# ---------------------------------------------------------------------------------------------
# main work
# ---------------------------------------------------------------------------------------------
def finalize(args: argparse.Namespace) -> dict[str, Any]:
    root = Path(args.root).resolve()
    sys.path.insert(0, str(root))
    say = Status(args.status_text, args.status_timezone)
    required = [INPUT_NAME, "phase2_build_semantic_windows.py", "slr_review.py", "slr_validate.py", "slr_core.py",
                "slr_models.py", "review_guides.py", "human_guides.py", "pipeline_contracts.py", CONFIG_NAME, "colab_job_config.json"]
    missing = [n for n in required if not (root / n).exists()]
    if missing:
        raise FinalizeError(f"Handoff-Dateien fehlen in {root}: {missing}")
    import phase2_build_semantic_windows as builder  # the handoff's builder (no models are loaded)
    import slr_review
    from slr_core import write_xlsx

    job = json.loads((root / "colab_job_config.json").read_text(encoding="utf-8-sig"))
    versions = []
    for mod in ("pydantic", "openpyxl"):
        try:
            versions.append(f"{mod} {__import__(mod).__version__}")
        except Exception:  # noqa: BLE001 - information only
            versions.append(f"{mod} ?")
    say(f"Python {sys.version.split()[0]}, {', '.join(versions)}; Handoff {root}")
    checkpoint_dir = Path(args.checkpoint_dir)
    fp, ids = verify_checkpoint(builder, root, checkpoint_dir, job, say)
    n = len(ids)
    if len(set(map(str, ids))) != n or any(not rid for rid in ids):
        raise FinalizeError("record_id in der Eingabe nicht eindeutig oder leer.")
    try:
        ckpt = builder.RecordCheckpoint(checkpoint_dir, fp, reset=False)
    except RuntimeError as exc:
        raise FinalizeError(str(exc)) from exc
    done = ckpt.completed_indices() & set(range(n))
    absent = [i for i in range(n) if i not in done]
    if absent:
        names = ", ".join(f"{i}:{ids[i]}" for i in absent[:15])
        raise FinalizeError(f"{len(absent)} von {n} Papers fehlen im Checkpoint ({names}{' …' if len(absent) > 15 else ''}). "
                            "Zelle 5 (GPU) berechnet sie; danach dieses Werkzeug erneut starten.")
    say(f"Alle {n} Papers liegen im Checkpoint.")
    if args.check_only:
        say("Nur Prüfung (--check-only): nichts geschrieben.", state="geprüft")
        return {"records": n, "check_only": True}

    out = Path(args.output_dir).resolve() if args.output_dir else root / "03_semantic_candidates"
    out.mkdir(parents=True, exist_ok=True)
    cand_path = out / "phase2_semantic_candidates.jsonl"
    flat_path = out / "phase2_semantic_candidates_flat.jsonl"
    matrix_path = out / "phase2_semantic_score_matrix.jsonl"
    hasher = hashlib.sha256()  # slr_review._canonical_rows_hash over the full outputs, in a stream
    report: list[dict[str, Any]] = []
    slim: list[dict[str, Any]] = []
    n_flat = 0
    try:
        ckpt.acquire_lock()  # refuses while another session works on this checkpoint
    except RuntimeError as exc:
        raise FinalizeError(str(exc)) from exc
    try:
        with matrix_path.open("w", encoding="utf-8") as mf, cand_path.open("w", encoding="utf-8") as cf, \
                (out / "phase2_semantic_windows.jsonl").open("w", encoding="utf-8") as wf, \
                flat_path.open("w", encoding="utf-8") as ff:
            for idx, rid in enumerate(ids):
                payload = ckpt.load(idx, rid)
                if payload is None:  # unreadable file: load() has set it aside
                    raise FinalizeError(f"Checkpoint-Datei für Paper {idx} ({rid}) unlesbar und beiseitegelegt. "
                                        "Zelle 5 (GPU) berechnet es neu; danach dieses Werkzeug erneut starten.")
                output, matrix = payload["output"], payload["matrix"]
                mf.write(json.dumps(matrix, ensure_ascii=False) + "\n")
                line = json.dumps(output, ensure_ascii=False) + "\n"
                cf.write(line)
                wf.write(line)
                for w in output["windows"]:
                    _write_line(ff, {"record_id": output["record_id"], "title": output.get("title"), **w})
                    n_flat += 1
                report.append(builder._report_row(output))
                if idx:
                    hasher.update(b"\n")
                hasher.update(json.dumps(output, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8"))
                # write_review_bundle reads per record only record_id/title, stats.* and whether windows exist
                slim.append({**{k: v for k, v in output.items() if k != "windows"},
                             "windows": [{"window_id": w.get("window_id")} for w in output["windows"]]})
                del payload, output, matrix, line
                if (idx + 1) % 250 == 0 or idx + 1 == n:
                    say(f"Checkpoint gelesen: {idx + 1}/{n} Papers, {n_flat} Kandidaten")
    finally:
        ckpt.release_lock()
    source_hash = hasher.hexdigest()

    say("Report-Workbook schreiben …")
    write_xlsx(report, out / "phase2_semantic_candidates_report.xlsx", [(k, k) for k in REPORT_COLUMNS], sheet_name="semantic_coverage")
    say(f"Flat-Workbook schreiben ({n_flat} Zeilen, aus der Datei gestreamt) …")
    write_xlsx(JsonlRows(flat_path, n_flat), out / "phase2_semantic_candidates_flat.xlsx", [(k, k) for k in FLAT_COLUMNS],
               sheet_name="semantic_candidates")

    say("Review-Workbook schreiben …")
    original_hash = slr_review._canonical_rows_hash
    expected_ids = [r["record_id"] for r in slim]

    def _streamed_hash(rows: Any) -> str:
        rows = list(rows)
        if [r.get("record_id") for r in rows] != expected_ids:
            raise FinalizeError("internal: review rows differ from the streamed outputs")
        return source_hash

    slr_review._canonical_rows_hash = _streamed_hash
    try:
        slr_review.write_review_bundle(slim, out, step_id=STEP_ID, next_step=NEXT_STEP, auto_decision=auto_decision,
                                       context_fields=CONTEXT_FIELDS)
    finally:
        slr_review._canonical_rows_hash = original_hash
    del slim

    say("Validierung (Datensatz für Datensatz) …")
    summary = stream_validation(cand_path, "semantic_candidates_record", out / "validation", "phase2_semantic_candidates")
    cfg = builder.load_config(root / CONFIG_NAME)
    result = {"records": n, "candidates": n_flat, "config": str(root / CONFIG_NAME), "config_version": cfg.get("config_version"),
              "config_sha256": builder.file_sha256(root / CONFIG_NAME), "validation": summary,
              "source_content_sha256": source_hash}
    print(json.dumps(result, ensure_ascii=False, indent=2), flush=True)
    if summary.get("invalid"):
        raise FinalizeError(f"Semantic candidate validation failed: {summary}")

    # --- COLAB_RUN_SEMANTIC_V4.run after a successful builder ---------------------------------
    outputs = [out / p for p in RETURN_FILES]
    for path in outputs + [matrix_path]:
        if not (path.exists() and path.stat().st_size > 0):
            raise FinalizeError(f"Ergebnisdatei fehlt oder ist leer: {path}")
    say("Manifest der Score-Matrix (Größe, SHA-256, Zeilen) …")
    import COLAB_RUN_SEMANTIC_V4 as colab_run
    manifest = colab_run.write_score_matrix_manifest(
        matrix_path, out / "phase2_semantic_score_matrix_MANIFEST.json",
        SimpleNamespace(checkpoint_dir=str(checkpoint_dir)), returned=False)
    if int(manifest["rows"]) != n:
        raise FinalizeError(f"Score-Matrix hat {manifest['rows']} Zeilen, erwartet {n}.")
    returned = outputs + [out / "phase2_semantic_score_matrix_MANIFEST.json"]
    if args.return_dir:
        return_dir = Path(args.return_dir).resolve()
        return_dir.mkdir(parents=True, exist_ok=True)
        for path in returned:
            shutil.copy2(path, return_dir / path.name)
        say(f"Sieben Ergebnisdateien geprüft und nach {return_dir} kopiert; weiter mit Zelle 6 und 7.", state="fertig")
    else:
        say("Ergebnisdateien geprüft (ohne --return-dir nicht kopiert).", state="fertig")
    result["score_matrix"] = {k: manifest[k] for k in ("bytes", "rows", "sha256")}
    return result


def main() -> None:
    ap = argparse.ArgumentParser(description="Finish a checkpointed CTIpedia semantic run (Colab) with bounded memory, without recomputing.")
    ap.add_argument("--root", default="/content/ctipedia_handoff", help="Folder with the handoff files (notebook: WORK).")
    ap.add_argument("--checkpoint-dir", required=True, help="Checkpoint of the run (notebook: CHECKPOINT_DIR).")
    ap.add_argument("--output-dir", help="Default: <root>/03_semantic_candidates, as COLAB_RUN_SEMANTIC_V4.py uses.")
    ap.add_argument("--return-dir", help="Receives the seven return files (notebook: RETURN).")
    ap.add_argument("--status-text", help="Human-readable status file, e.g. STATUS.txt in the Drive run folder.")
    ap.add_argument("--status-timezone", default="Europe/Berlin")
    ap.add_argument("--check-only", action="store_true", help="Only check fingerprint and completeness; write nothing.")
    args = ap.parse_args()
    try:
        finalize(args)
    except FinalizeError as exc:
        Status(args.status_text, args.status_timezone)(f"FEHLER: {exc}", state="Fehler")
        raise SystemExit(2)


if __name__ == "__main__":
    main()
