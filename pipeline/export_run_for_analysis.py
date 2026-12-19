#!/usr/bin/env python3
"""Compact analysis export of a pipeline run (S500 and later the full run).

A run folder is far too large for Git (S500: about 9 GB; one file alone 1.5 GB) and for a chat
attachment. This script writes a small zip with what the analysis needs:

- every coded decision and instance (Phase 1, Phase 2, Phase 3, Phase 4, second coder, checks),
  with the evidence packets removed and long texts shortened (the source files stay untouched);
- the step snapshots of the orchestrator (they carry the SHA-256 of every original file);
- token usage per stage and model, summed from the batch result files (for the cost projection);
- the size of every top-level folder (for the disk projection of the full run).

Nothing is written into the run folder. Chunks, atoms, semantic candidates, Colab handoffs, OCR
PDFs, the blinded validation package and the raw batch requests and responses are left out.

Usage (Windows, repository root):
  python pipeline\\export_run_for_analysis.py --run-dir results\\s500_wave1_rc9_grobid ^
      --extra-dir results\\_phase2_model_check_s500_wave1_rc9_grobid --extra-dir results\\_s500_wave1 ^
      --out results\\_exports\\s500_analysis_export.zip
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import zipfile
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

EXPORT_VERSION = "ctipedia_analysis_export_v1"

# Folders that hold full text, retrieval matrices, copies or blinded material: never exported.
SKIP_DIRS = {
    "_colab_handoff", "_repairs", "_review", "_grobid_cache", "_grobid_handoff", "_fulltext_cache", "_abstract_cache",
    "_cc_cache", "ocr", "_resend", "_sealed", "18_validation_sample", "derived", "01_input_150",
    "00_phase0_identity", "00c_grobid_tei_phase1", "02a_grobid_tei_phase2", "02_fulltext_chunks",
    "02_fulltext_chunks_reviewed", "02c_fulltext_chunks_ready", "03_semantic_candidates",
    "03_semantic_candidates_reviewed", "04_evidence_atoms", "04_evidence_atoms_reviewed", "05_phase2_gate_export",
    # copies: the reviewed stage holds the same records plus the review (merged master 11 is contained in 12)
    "06_phase2_gate_reviewed", "06b_phase2_gate_round2", "11_phase3_full_coverage", "11_phase3_full_coverage_reviewed",
    "12_phase3_cross_rq_bridge", "13_phase3_shared_concept_vector", "00_phase1_export",
    # per-record prompts and requests, raw batch outputs, validation copies
    "api_requests", "prompts", "validation", "outputs",
}
# Keys that carry the evidence packets or raw model text; the coded result is kept elsewhere in the record.
DROP_KEYS = {
    "phase2_packet", "packet_meta", "phase3_packet", "phase1_screening_spans", "model_output_raw",
    "phase2_round1_model_output_raw", "raw_output", "raw_response", "atoms", "chunks", "evidence_packet",
}
TEXT_EXT = {".json", ".jsonl", ".csv", ".md", ".txt", ".log"}
SMALL_XLSX_BYTES = 3_000_000
MAX_LOG_BYTES = 2_000_000


def _skip_file(name: str, siblings: set[str]) -> bool:
    low = name.lower()
    if "request" in low:  # batch request files and their snapshots: the packets again
        return True
    if any(x in low for x in ("prepared_records", "linked_candidates", ".before_", "_stop.jsonl")):
        return True  # API packets, candidate links, workbook backups, stopped records
    if low.endswith("_continue.jsonl") and name[: -len("_CONTINUE.jsonl")] + "_REVIEWED.jsonl" in siblings:
        return True  # CONTINUE is the subset of REVIEWED that goes on
    if "batch_results" in low and not low.endswith("_errors.jsonl"):
        return True  # raw responses: coded content is in the masters, usage is summed separately
    if low in {"results.jsonl", "results_without_quarantine.jsonl", "packets_sample.jsonl"}:
        return True  # Phase-2 check: raw responses and packets of the sample
    return False


def _shorten(value: Any, limit: int) -> Any:
    if isinstance(value, dict):
        return {k: _shorten(v, limit) for k, v in value.items() if k not in DROP_KEYS}
    if isinstance(value, list):
        return [_shorten(v, limit) for v in value]
    if isinstance(value, str) and len(value) > limit:
        return value[:limit] + f" …[+{len(value) - limit} Zeichen]"
    return value


def _limit_for(rel: str, default: int) -> int:
    # RQ1 keeps definition texts whole (the lineage and M3 analyses need the wording)
    return max(default, 2000) if "rq1" in rel.lower() else default


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _usage_numbers(usage: dict[str, Any]) -> dict[str, int]:
    out: dict[str, int] = {}
    if not isinstance(usage, dict):
        return out
    out["input_tokens"] = int(usage.get("input_tokens") or usage.get("prompt_tokens") or 0)
    out["output_tokens"] = int(usage.get("output_tokens") or usage.get("completion_tokens") or 0)
    details = usage.get("input_tokens_details") or usage.get("prompt_tokens_details") or {}
    out["cached_input_tokens"] = int(details.get("cached_tokens") or 0) + int(usage.get("cache_read_input_tokens") or 0)
    out["cache_write_tokens"] = int(details.get("cache_write_tokens") or 0) + int(usage.get("cache_creation_input_tokens") or 0)
    odet = usage.get("output_tokens_details") or usage.get("completion_tokens_details") or {}
    out["reasoning_tokens"] = int(odet.get("reasoning_tokens") or odet.get("thinking_tokens") or 0)
    return out


def _usage_line(d: dict[str, Any]) -> tuple[str, str, dict[str, int]] | None:
    """(response id, model, usage) of one batch result line (OpenAI or Anthropic), or None."""
    resp = d.get("response")
    if isinstance(resp, dict) and isinstance(resp.get("body"), dict):
        body = resp["body"]
        if not body.get("usage"):
            return None
        return str(body.get("id") or d.get("id") or d.get("custom_id")), str(body.get("model") or "?"), _usage_numbers(body["usage"])
    res = d.get("result")
    if isinstance(res, dict) and res.get("type") == "succeeded" and isinstance(res.get("message"), dict):
        msg = res["message"]
        return str(msg.get("id") or d.get("custom_id")), str(msg.get("model") or "?"), _usage_numbers(msg.get("usage") or {})
    return None


def usage_summary(roots: list[Path]) -> dict[str, Any]:
    """Sum billed tokens per stage folder and model; every response counted once (by its id), at its first send."""
    seen: set[str] = set()
    acc: dict[tuple[str, str], dict[str, int]] = defaultdict(lambda: defaultdict(int))
    files: list[str] = []
    for root in roots:
        if not root.exists():
            continue
        # earlier sends first: a reused response is billed to the send that produced it
        for path in sorted(root.rglob("*.jsonl"), key=lambda q: ("/_resend/" not in q.as_posix(), q.as_posix())):
            low = path.name.lower()
            is_openai = "batch_results" in low and not any(x in low for x in ("request", "error", "_retry"))
            is_check = low == "results.jsonl"
            is_anthropic = low.startswith("anthropic_batch_results")
            if not (is_openai or is_check or is_anthropic):
                continue
            rel = path.relative_to(root.parent).as_posix()
            stage = path.parent.relative_to(root.parent).as_posix()
            stage = stage.split("/_resend/")[0] + (" (frühere Sendung)" if "/_resend/" in stage else "")
            files.append(rel)
            with path.open(encoding="utf-8") as f:
                for line in f:
                    if not line.strip():
                        continue
                    try:
                        got = _usage_line(json.loads(line))
                    except (json.JSONDecodeError, TypeError, ValueError):
                        continue
                    if not got:
                        continue
                    rid, model, nums = got
                    if rid in seen:
                        continue
                    seen.add(rid)
                    slot = acc[(stage, model)]
                    slot["responses"] += 1
                    for k, v in nums.items():
                        slot[k] += v
    rows = [{"stage": s, "model": m, **dict(v)} for (s, m), v in sorted(acc.items())]
    return {"files_read": files, "rows": rows,
            "note": "Gezählt sind abgerechnete Antworten (je Antwort-ID einmal). Preise sind nicht eingerechnet."}


def folder_sizes(run_dir: Path) -> dict[str, int]:
    sizes: dict[str, int] = defaultdict(int)
    for dirpath, _dirs, names in os.walk(run_dir):
        rel = Path(dirpath).relative_to(run_dir).parts
        top = rel[0] if rel else "(Wurzel)"
        for n in names:
            try:
                sizes[top] += (Path(dirpath) / n).stat().st_size
            except OSError:
                pass
    return dict(sorted(sizes.items(), key=lambda kv: -kv[1]))


def collect(root: Path, default_limit: int) -> list[tuple[Path, str]]:
    picked: list[tuple[Path, str]] = []
    for dirpath, dirs, names in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
        siblings = set(names)
        for name in sorted(names):
            path = Path(dirpath) / name
            rel = path.relative_to(root.parent).as_posix()
            ext = path.suffix.lower()
            if _skip_file(name, siblings):
                continue
            try:
                size = path.stat().st_size
            except OSError:
                continue
            if ext == ".xlsx":
                # reports are derived from the JSONL; kept only where the decision or reason lives in the workbook
                keep = any(x in name.lower() for x in ("quarantine", "triage", "agreement", "review_blinded", "check_review"))
                if keep and size <= SMALL_XLSX_BYTES:
                    picked.append((path, rel))
            elif ext in TEXT_EXT:
                if ext == ".log" and size > MAX_LOG_BYTES:
                    continue
                picked.append((path, rel))
    return picked


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--run-dir", required=True)
    ap.add_argument("--extra-dir", action="append", default=[], help="further folder to export the same way (repeatable)")
    ap.add_argument("--out", required=True, help="zip to write (outside the run folder)")
    ap.add_argument("--max-chars", type=int, default=300, help="longer strings are shortened (RQ1: 2000)")
    a = ap.parse_args(argv)

    run_dir = Path(a.run_dir).resolve()
    if not run_dir.is_dir():
        raise SystemExit(f"Laufordner nicht gefunden: {run_dir}")
    roots = [run_dir] + [Path(x).resolve() for x in a.extra_dir if Path(x).is_dir()]
    missing = [x for x in a.extra_dir if not Path(x).is_dir()]
    out = Path(a.out).resolve()
    if any(out.is_relative_to(r) for r in roots):
        raise SystemExit("Die Zip-Datei darf nicht in einem der exportierten Ordner liegen.")
    out.parent.mkdir(parents=True, exist_ok=True)

    manifest: dict[str, Any] = {"export_version": EXPORT_VERSION, "created_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                                "run_dir": str(run_dir), "extra_dirs": [str(r) for r in roots[1:]], "missing_extra_dirs": missing,
                                "max_chars": a.max_chars, "drop_keys": sorted(DROP_KEYS), "skip_dirs": sorted(SKIP_DIRS), "files": []}
    tmp = out.with_suffix(out.suffix + ".tmp")
    raw_total = 0
    with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for root in roots:
            for path, rel in collect(root, a.max_chars):
                size = path.stat().st_size
                raw_total += size
                entry = {"path": rel, "bytes": size, "sha256": _sha256(path), "slimmed": False}
                if path.suffix.lower() == ".jsonl":
                    limit = _limit_for(rel, a.max_chars)
                    lines, bad = [], 0
                    with path.open(encoding="utf-8") as f:
                        for line in f:
                            if not line.strip():
                                continue
                            try:
                                lines.append(json.dumps(_shorten(json.loads(line), limit), ensure_ascii=False))
                            except json.JSONDecodeError:
                                bad += 1
                                lines.append(line.rstrip("\n"))
                    data = ("\n".join(lines) + ("\n" if lines else "")).encode("utf-8")
                    entry.update(slimmed=True, rows=len(lines), unparsable_rows=bad, slim_bytes=len(data))
                    z.writestr(rel, data)
                elif path.suffix.lower() == ".json" and size > 200_000:
                    try:
                        data = json.dumps(_shorten(json.loads(path.read_text(encoding="utf-8")), _limit_for(rel, a.max_chars)),
                                          ensure_ascii=False, indent=1).encode("utf-8")
                        entry.update(slimmed=True, slim_bytes=len(data))
                        z.writestr(rel, data)
                    except (json.JSONDecodeError, UnicodeDecodeError):
                        z.write(path, rel)
                else:
                    z.write(path, rel)
                manifest["files"].append(entry)
        z.writestr("_export/usage_summary.json", json.dumps(usage_summary(roots), ensure_ascii=False, indent=1))
        z.writestr("_export/folder_sizes_bytes.json", json.dumps({str(r): folder_sizes(r) for r in roots}, ensure_ascii=False, indent=1))
        manifest["source_bytes_total"] = raw_total
        z.writestr("_export/EXPORT_MANIFEST.json", json.dumps(manifest, ensure_ascii=False, indent=1))
    os.replace(tmp, out)
    mb = out.stat().st_size / 1e6
    print(f"{len(manifest['files'])} Dateien ({raw_total / 1e9:.2f} GB Quelle) -> {out} ({mb:.1f} MB)")
    if missing:
        print("Nicht gefunden (übersprungen): " + ", ".join(missing))
    if mb > 95:
        print("Hinweis: über 95 MB. Bitte Bescheid geben; dann teile ich den Export auf.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
