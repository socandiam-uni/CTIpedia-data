#!/usr/bin/env python3
"""Delete provider-side copies of full-text batch data after a run (review point L8).

OpenAI keeps uploaded Batch input files "until deleted" and Batch output files for
30 days; Anthropic keeps Message Batch inputs and results for up to 29 days.  The
input files contain copyrighted full-text evidence packets.  Once the results are
downloaded and verified locally, the provider no longer needs them, so this script
deletes them:

* OpenAI: every ``batch_submit_part_NNN.json`` / ``batch_download_part_NNN.json``
  pair below ``--run-dir``.  Input, output and error files are deleted only when
  the local output file exists and matches the recorded SHA-256.
* Anthropic: every ``anthropic_batch_ids.json`` below ``--run-dir`` whose
  ``anthropic_batch_results_raw.jsonl`` exists locally; the batches are deleted.

Default is a dry run that only lists what would be deleted.  ``--execute`` deletes
and writes ``provider_deletion_log.json`` into ``--run-dir``.  Local files are
never touched.  Abuse-monitoring logs that the providers keep for up to 30 days
cannot be deleted through the API; they expire on their own.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
from pathlib import Path
from typing import Any, Callable


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _read(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def openai_targets(run_dir: Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Return (deletable file records, skipped parts with reason)."""
    targets: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    for submit_path in sorted(run_dir.rglob("batch_submit_part_*.json")):
        part = submit_path.stem.rsplit("_", 1)[-1]
        download_path = submit_path.with_name(f"batch_download_part_{part}.json")
        submit = _read(submit_path)
        if not download_path.exists():
            skipped.append({"state": str(submit_path), "reason": "not_downloaded"})
            continue
        download = _read(download_path)
        out = Path(download.get("output_path") or "")
        if download.get("output_file_id"):
            if not out.is_file() or _sha256(out) != download.get("output_sha256"):
                skipped.append({"state": str(download_path), "reason": "local_output_missing_or_hash_mismatch"})
                continue
        for kind, key, source in [("input", "input_file_id", submit), ("output", "output_file_id", download), ("error", "error_file_id", download)]:
            file_id = source.get(key)
            if file_id:
                targets.append({"provider": "openai", "kind": kind, "file_id": file_id, "batch_id": download.get("batch_id"), "state": str(download_path)})
    return targets, skipped


def anthropic_targets(run_dir: Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    targets: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    for ids_path in sorted(run_dir.rglob("anthropic_batch_ids.json")):
        raw = ids_path.with_name("anthropic_batch_results_raw.jsonl")
        if not raw.is_file() or raw.stat().st_size == 0:
            skipped.append({"state": str(ids_path), "reason": "results_not_downloaded"})
            continue
        for b in _read(ids_path).get("batches") or []:
            targets.append({"provider": "anthropic", "kind": "message_batch", "batch_id": b.get("batch_id"), "state": str(ids_path)})
    return targets, skipped


def delete_all(targets: list[dict[str, Any]], *, openai_delete: Callable[[str], Any] | None,
               anthropic_delete: Callable[[str], Any] | None) -> list[dict[str, Any]]:
    log: list[dict[str, Any]] = []
    for t in targets:
        entry = dict(t)
        try:
            if t["provider"] == "openai":
                assert openai_delete is not None
                openai_delete(t["file_id"])
            else:
                assert anthropic_delete is not None
                anthropic_delete(t["batch_id"])
            entry["result"] = "deleted"
        except Exception as exc:  # already deleted/expired objects are reported, not fatal
            entry["result"] = f"error: {type(exc).__name__}: {exc}"
        entry["utc"] = dt.datetime.now(dt.timezone.utc).isoformat()
        log.append(entry)
    return log


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--run-dir", required=True)
    ap.add_argument("--provider", choices=["openai", "anthropic", "both"], default="both")
    ap.add_argument("--execute", action="store_true", help="really delete (default: dry run)")
    args = ap.parse_args(argv)
    run_dir = Path(args.run_dir).resolve()
    if not run_dir.is_dir():
        raise SystemExit(f"run directory not found: {run_dir}")

    targets: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    if args.provider in {"openai", "both"}:
        t, s = openai_targets(run_dir); targets += t; skipped += s
    if args.provider in {"anthropic", "both"}:
        t, s = anthropic_targets(run_dir); targets += t; skipped += s

    summary = {
        "run_dir": str(run_dir), "mode": "execute" if args.execute else "dry_run",
        "targets": len(targets), "by_provider": {p: sum(t["provider"] == p for t in targets) for p in ["openai", "anthropic"]},
        "skipped": skipped,
    }
    if not args.execute:
        print(json.dumps({**summary, "would_delete": targets}, indent=2, ensure_ascii=False))
        return 0

    openai_delete = anthropic_delete = None
    if any(t["provider"] == "openai" for t in targets):
        from batch_orchestrator_common import build_openai_client
        client = build_openai_client()
        openai_delete = lambda fid: client.files.delete(fid)  # noqa: E731
    if any(t["provider"] == "anthropic" for t in targets):
        from claude_second_coder import _client
        aclient = _client()
        anthropic_delete = lambda bid: aclient.messages.batches.delete(bid)  # noqa: E731
    log = delete_all(targets, openai_delete=openai_delete, anthropic_delete=anthropic_delete)
    result = {**summary, "deleted": sum(e["result"] == "deleted" for e in log), "log": log}
    (run_dir / "provider_deletion_log.json").write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps({k: result[k] for k in ["mode", "targets", "deleted", "by_provider"]}, indent=2))
    return 0 if result["deleted"] == len(log) else 1


if __name__ == "__main__":
    raise SystemExit(main())
