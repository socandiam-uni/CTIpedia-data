#!/usr/bin/env python3
# CTIpedia Colab semantic step — upload this file together with the handoff files.
# In Colab run: %run /content/COLAB_RUN_SEMANTIC_V4.py
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

EXIT_PAUSED = 75  # the builder stopped cleanly after a record (stop file or time budget); start again to resume
STATE_LABELS_DE = {
    "preparing": "bereitet vor",
    "finalizing": "prüft Ergebnisse",
    "done": "fertig",
    "paused": "angehalten (Fortsetzen möglich)",
    "failed": "Fehler",
}
STEP_LABELS_DE = {
    "pip_install": "Pakete installieren",
    "gpu_check": "GPU prüfen",
    "validate": "Ergebnisdateien prüfen",
}


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def write_status(args: argparse.Namespace, state: str, step: str | None = None, message: str | None = None) -> None:
    """Runner phases before/after the builder, merged into the builder's status file (optional)."""
    if not (args.status_json or args.status_text):
        return
    data: dict = {}
    if args.status_json:
        try:
            data = json.loads(Path(args.status_json).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
    if state == "failed" and data.get("state") == "failed" and data.get("message"):
        message = data["message"]  # keep the builder's own error, it names the real cause
    data.update({
        "schema": data.get("schema", "ctipedia_semantic_status_v1"), "state": state, "step": step,
        "step_label": STEP_LABELS_DE.get(step or "", step), "step_detail": None, "message": message,
        "updated_at": time.time(), "runner_pid": os.getpid(),
    })
    if state in {"done", "failed", "paused"}:
        data["current"] = None
        data["eta_seconds"] = None
    try:
        if args.status_json:
            _atomic_write(Path(args.status_json), json.dumps(data, ensure_ascii=False, indent=1))
        if args.status_text:
            try:
                from zoneinfo import ZoneInfo
                tz = ZoneInfo(args.status_timezone)
            except Exception:
                tz = timezone.utc
            stamp = datetime.fromtimestamp(data["updated_at"], tz).strftime("%Y-%m-%d %H:%M:%S")
            lines = [
                "CTIpedia Semantic Retrieval – Status",
                f"Stand: {stamp} ({args.status_timezone})",
                "",
                f"Status: {STATE_LABELS_DE.get(state, state)}" + (f" – {data['step_label']}" if step else ""),
            ]
            if data.get("total"):
                lines.append(f"Fortschritt: {data.get('done', 0)} von {data['total']} Papers fertig")
            if message:
                lines += ["", f"Hinweis: {message}"]
            _atomic_write(Path(args.status_text), "\n".join(lines) + "\n")
    except OSError as exc:  # status output must never stop the run
        print(f"warning: could not write status file: {exc}", flush=True)


def main() -> None:
    ap = argparse.ArgumentParser(description="Run the CTIpedia Phase-2 semantic retrieval handoff in Google Colab.")
    ap.add_argument("--root", default="/content", help="Directory containing the uploaded handoff files.")
    ap.add_argument("--skip-install", action="store_true", help="Skip pip dependency installation when the environment is already prepared.")
    ap.add_argument("--no-download", action="store_true", help="Do not invoke google.colab.files.download after validation.")
    ap.add_argument("--return-dir", help="Optional directory that receives the seven validated result files (six results and the score-matrix manifest) using the filenames expected by the PowerShell runner.")
    ap.add_argument("--checkpoint-dir", help="Save every finished paper here (e.g. on Google Drive); a later run with the same handoff resumes from it.")
    ap.add_argument("--reset-checkpoint", action="store_true", help="Set an existing checkpoint aside (renamed, not deleted) and start again.")
    ap.add_argument("--status-json", help="Live status file for the notebook's progress display.")
    ap.add_argument("--status-text", help="Human-readable status file refreshed about once a minute (e.g. on Google Drive).")
    ap.add_argument("--status-timezone", default="UTC", help="Time zone for timestamps in --status-text, e.g. Europe/Berlin.")
    ap.add_argument("--time-budget-hours", type=float, default=0.0, help=f"Pause cleanly after this many hours (exit code {EXIT_PAUSED}); requires --checkpoint-dir.")
    ap.add_argument("--stop-file", help=f"Pause cleanly after the current paper once this file exists (exit code {EXIT_PAUSED}); requires --checkpoint-dir.")
    ap.add_argument("--return-score-matrix", action="store_true",
                    help="Also copy/download phase2_semantic_score_matrix.jsonl (full run: about 15-20 GB). By default only its "
                         "manifest (size, SHA-256, rows, where it is kept) goes back; nothing downstream reads the matrix.")
    args = ap.parse_args()
    try:
        run(args)
    except SystemExit:
        raise
    except BaseException as exc:
        write_status(args, "failed", message=f"{type(exc).__name__}: {exc}")
        raise


def run(args: argparse.Namespace) -> None:

    root = Path(args.root).resolve()
    job_path = root / "colab_job_config.json"
    if not job_path.exists():
        raise FileNotFoundError(f"Missing Colab job configuration: {job_path}")
    job = json.loads(job_path.read_text(encoding="utf-8-sig"))

    required_inputs = [
        "phase2_fulltext_chunks_READY.jsonl",
        "phase2_build_semantic_windows.py",
        "pipeline_contracts.py",
        "slr_review.py",
        "review_guides.py",
        "human_guides.py",
        "slr_validate.py",
        "slr_core.py",
        "slr_models.py",
        "semantic_retrieval_config_v4.json",
    ]
    missing = [name for name in required_inputs if not (root / name).exists()]
    if missing:
        raise FileNotFoundError(f"Missing uploaded Colab files: {missing}")

    # Fail closed when an obsolete semantic-builder version is uploaded. The
    # productive path must consume fulltext chunks and the versioned retrieval
    # config; older evidence-window builders are not compatible with this runner.
    semantic_source = (root / "phase2_build_semantic_windows.py").read_text(encoding="utf-8-sig", errors="ignore")
    required_markers = [
        "--fulltext-chunks-jsonl",
        "--retrieval-config",
        "hybrid_rerank",
        "retrieval_provenance",
        "matched_query_families",
    ]
    if args.checkpoint_dir or args.status_json or args.status_text:
        # Progress and resume need a builder that understands these options.
        required_markers += ["--checkpoint-dir", "--status-json", "--stop-file", "--time-budget-hours"]
    if job.get("rerank_calls"):
        required_markers += ["--rerank-calls"]
    missing_markers = [marker for marker in required_markers if marker not in semantic_source]
    if missing_markers:
        raise RuntimeError(
            "Wrong/obsolete phase2_build_semantic_windows.py for V4. "
            f"Missing markers: {missing_markers}"
        )

    import hashlib
    semantic_sha256 = hashlib.sha256(semantic_source.encode("utf-8")).hexdigest()
    config_sha256 = hashlib.sha256((root / "semantic_retrieval_config_v4.json").read_bytes()).hexdigest()
    print("SEMANTIC_BUILDER_SHA256:", semantic_sha256)
    print("RETRIEVAL_CONFIG_SHA256:", config_sha256)

    if not args.skip_install:
        write_status(args, "preparing", "pip_install")
        subprocess.run([
            sys.executable, "-m", "pip", "install", "-U",
            "pydantic>=2.7", "openpyxl>=3.1", "scikit-learn>=1.5",
            "sentence-transformers>=3.0",
        ], check=True)

    write_status(args, "preparing", "gpu_check")
    import torch
    print("CUDA:", torch.cuda.is_available())
    print("GPU:", torch.cuda.get_device_name(0) if torch.cuda.is_available() else "NONE")
    if not torch.cuda.is_available():
        raise RuntimeError("GPU runtime is not active. In Colab select Runtime > Change runtime type > GPU.")

    out = root / "03_semantic_candidates"
    out.mkdir(parents=True, exist_ok=True)
    cmd = [
        sys.executable, str(root / "phase2_build_semantic_windows.py"),
        "--fulltext-chunks-jsonl", str(root / "phase2_fulltext_chunks_READY.jsonl"),
        "--output-dir", str(out),
        "--retrieval-config", str(root / "semantic_retrieval_config_v4.json"),
        "--query-profile", "phase2",
        "--backend", "hybrid_rerank",
        "--embedding-model", job["embedding_model"],
        "--reranker-model", job["reranker_model"],
        "--raw-top-k", str(job.get("raw_top_k", 80)),
        "--rerank-top-k", str(job.get("rerank_top_k", 12)),
        "--max-candidates-per-record", str(job.get("max_candidates_per_record", 120)),
        "--encode-batch-size", str(job.get("encode_batch_size", 16)),
        "--rerank-batch-size", str(job.get("rerank_batch_size", 8)),
        "--strict-dependencies",
    ]
    if job.get("rerank_calls"):
        cmd += ["--rerank-calls", str(job["rerank_calls"])]
    for flag, value in [
        ("--checkpoint-dir", args.checkpoint_dir), ("--status-json", args.status_json), ("--status-text", args.status_text),
        ("--stop-file", args.stop_file),
    ]:
        if value:
            cmd += [flag, str(value)]
    if args.status_json or args.status_text:
        cmd += ["--status-timezone", args.status_timezone]
    if args.time_budget_hours:
        cmd += ["--time-budget-hours", str(args.time_budget_hours)]
    if args.reset_checkpoint:
        cmd += ["--reset-checkpoint"]
    print("RUN:", " ".join(cmd), flush=True)
    result = subprocess.run(cmd, cwd=str(root))
    if result.returncode == EXIT_PAUSED:
        print("PAUSED: finished papers are saved in the checkpoint. Run the same command again to continue.", flush=True)
        sys.exit(EXIT_PAUSED)
    if result.returncode != 0:
        raise subprocess.CalledProcessError(result.returncode, cmd)
    write_status(args, "finalizing", "validate")

    outputs = [
        out / "phase2_semantic_candidates.jsonl",
        out / "phase2_semantic_candidates_flat.xlsx",
        out / "phase2_semantic_candidates_report.xlsx",
        out / "review" / "phase2_semantic_candidates_review.xlsx",
        out / "review" / "phase2_semantic_candidates_review_REVIEW_GUIDE.md",
        out / "validation" / "phase2_semantic_candidates_validation_summary.json",
    ]
    matrix = out / "phase2_semantic_score_matrix.jsonl"
    for path in outputs + [matrix]:
        print(path, path.exists(), path.stat().st_size if path.exists() else None)
    if not all(path.exists() and path.stat().st_size > 0 for path in outputs + [matrix]):
        raise RuntimeError("One or more expected semantic output files are missing.")
    summary = json.loads(outputs[-1].read_text(encoding="utf-8"))
    print("VALIDATION:", summary)
    if int(summary.get("invalid", 0)) != 0:
        raise RuntimeError("Semantic validation contains invalid records.")
    # 19.11.2026 (full run): the score matrix grows to about 15-20 GB and nothing downstream reads it; a browser
    # download or a Drive copy of that size fails. It stays in Colab (and, per paper, in the Drive checkpoint);
    # the manifest documents it and goes back instead.
    manifest = write_score_matrix_manifest(matrix, out / "phase2_semantic_score_matrix_MANIFEST.json", args,
                                           returned=bool(args.return_score_matrix))
    print("SCORE_MATRIX:", manifest["bytes"], "bytes,", manifest["rows"], "rows, sha256", manifest["sha256"])
    returned = outputs + [out / "phase2_semantic_score_matrix_MANIFEST.json"]
    if args.return_score_matrix:
        returned.append(matrix)

    if args.return_dir:
        return_dir = Path(args.return_dir).resolve()
        return_dir.mkdir(parents=True, exist_ok=True)
        for path in returned:
            shutil.copy2(path, return_dir / path.name)
        print("RETURN_DIR:", return_dir)

    if not args.no_download:
        try:
            from google.colab import files
        except ImportError as exc:
            raise RuntimeError("google.colab is unavailable; use --no-download outside Colab.") from exc
        print("Downloading semantic outputs one by one. Browser downloads may require permission.")
        for path in returned:
            files.download(str(path))
    n = "Acht" if args.return_score_matrix else "Sieben"
    write_status(args, "done", message=f"{n} Ergebnisdateien geprüft und bereit für RETURN_FROM_COLAB.")
    print(f"DONE. {len(returned)} validated semantic result files are ready for RETURN_FROM_COLAB.")


def write_score_matrix_manifest(matrix: Path, target: Path, args: argparse.Namespace, returned: bool) -> dict:
    """Size, SHA-256 and row count of the score matrix and where it is kept (one pass over the file)."""
    import hashlib
    h = hashlib.sha256()
    rows = 0
    with matrix.open("rb") as fh:
        for chunk in iter(lambda: fh.read(8 * 1024 * 1024), b""):
            h.update(chunk)
            rows += chunk.count(b"\n")
    manifest = {
        "schema": "ctipedia_semantic_score_matrix_manifest_v1",
        "file": matrix.name,
        "bytes": matrix.stat().st_size,
        "sha256": h.hexdigest(),
        "rows": rows,
        "returned": returned,
        "kept_in_colab": str(matrix),
        "checkpoint_dir": str(Path(args.checkpoint_dir).resolve()) if args.checkpoint_dir else None,
        "note": ("Not returned (19.11.2026): nothing downstream reads the matrix. With a checkpoint the matrix of every paper "
                 "stays in checkpoint/records/*/*.json.gz (key 'matrix'); without one it is lost with the Colab runtime."
                 if not returned else "Returned together with the other result files."),
        "created_utc": datetime.now(timezone.utc).isoformat(),
    }
    target.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return manifest


if __name__ == "__main__":
    main()
