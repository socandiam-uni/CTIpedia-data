#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from batch_orchestrator_common import (
    atomic_write_json,
    custom_id_of,
    request_body_model,
    sha256_file,
    sha256_text,
    utc_now_iso,
    validate_unique_custom_ids,
)

DEFAULT_MAX_EST_INPUT_TOKENS = 350_000
DEFAULT_CHARS_PER_TOKEN_FALLBACK = 3.0
MANIFEST_VERSION = "batch_parts_manifest_v3_coverage_safe"


def load_encoder(model: str | None):
    try:
        import tiktoken  # type: ignore
    except Exception:
        return None
    candidates: list[str] = []
    if model:
        candidates.append(model)
    candidates.extend(["o200k_base", "cl100k_base"])
    for name in candidates:
        try:
            if name in {"o200k_base", "cl100k_base"}:
                return tiktoken.get_encoding(name)
            return tiktoken.encoding_for_model(name)
        except Exception:
            continue
    return None


def estimate_tokens(line: str, encoder: Any, chars_per_token_fallback: float) -> int:
    if encoder is not None:
        return len(encoder.encode(line))
    return max(1, int(len(line) / chars_per_token_fallback) + 1)


def read_and_validate(path: Path, endpoint: str) -> tuple[list[str], list[dict[str, Any]]]:
    lines: list[str] = []
    rows: list[dict[str, Any]] = []
    errors: list[str] = []
    with path.open("r", encoding="utf-8-sig") as f:
        for line_no, raw in enumerate(f, 1):
            if not raw.strip():
                continue
            line = raw if raw.endswith("\n") else raw + "\n"
            lines.append(line)
            try:
                obj = json.loads(raw)
            except Exception as exc:
                errors.append(f"line {line_no}: invalid JSON: {exc}")
                continue
            if not isinstance(obj, dict):
                errors.append(f"line {line_no}: expected JSON object")
                continue
            obj["__source_line_no"] = line_no
            rows.append(obj)
            for key in ("custom_id", "method", "url", "body"):
                if key not in obj:
                    errors.append(f"line {line_no}: missing key {key}")
            if obj.get("method") != "POST":
                errors.append(f"line {line_no}: method must be POST")
            if obj.get("url") != endpoint:
                errors.append(f"line {line_no}: url {obj.get('url')!r} != {endpoint!r}")
            body = obj.get("body")
            if not isinstance(body, dict):
                errors.append(f"line {line_no}: body is not an object")
            else:
                if not body.get("model"):
                    errors.append(f"line {line_no}: body missing model")
                if "input" not in body:
                    errors.append(f"line {line_no}: body missing input")
    errors.extend(validate_unique_custom_ids(rows, label=str(path)))
    if errors:
        print("[validate] ERRORS:")
        for err in errors[:100]:
            print("  - " + err)
        if len(errors) > 100:
            print(f"  ... {len(errors) - 100} more")
        raise SystemExit("Batch JSONL failed local validation.")
    if not lines:
        raise SystemExit("Input JSONL is empty.")
    if len(lines) != len(rows):
        raise SystemExit("Internal validation mismatch between non-empty lines and parsed rows.")
    return lines, rows


def write_part(
    *, out_dir: Path, stem: str, part_no: int, chunk: list[str], chunk_rows: list[dict[str, Any]],
    est_tokens: int, token_counts: list[int], manifest_parts: list[dict[str, Any]],
) -> None:
    out_path = out_dir / f"{stem}_part_{part_no:03d}.jsonl"
    out_path.write_text("".join(chunk), encoding="utf-8")
    ids = [custom_id_of(r) for r in chunk_rows]
    if any(cid is None for cid in ids):
        raise RuntimeError("Validated chunk unexpectedly contains missing custom_id")
    ids_str = [str(cid) for cid in ids]
    manifest_parts.append({
        "part": part_no,
        "filename": out_path.name,
        "path": str(out_path),
        "requests": len(chunk),
        "estimated_input_tokens": est_tokens,
        "max_single_request_estimated_tokens": max(token_counts) if token_counts else 0,
        "bytes": out_path.stat().st_size,
        "sha256": sha256_file(out_path),
        "custom_ids": ids_str,
        "custom_ids_sha256": sha256_text("\n".join(ids_str) + "\n"),
    })
    print(f"[split] part {part_no:03d}: requests={len(chunk)} est_input_tokens={est_tokens:,} file={out_path.name}")


def validate_existing_manifest_or_raise(
    *, manifest_path: Path, input_path: Path, out_dir: Path, stem: str, endpoint: str,
    max_est_input_tokens: int, chars_per_token_fallback: float,
) -> dict[str, Any]:
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise SystemExit(f"Existing manifest is unreadable: {manifest_path}: {exc}") from exc
    problems: list[str] = []
    expected = {
        "manifest_version": MANIFEST_VERSION,
        "input_sha256": sha256_file(input_path),
        "input_bytes": input_path.stat().st_size,
        "stem": stem,
        "endpoint": endpoint,
        "max_est_input_tokens": int(max_est_input_tokens),
        "chars_per_token_fallback": float(chars_per_token_fallback),
    }
    for key, value in expected.items():
        observed = manifest.get(key)
        if key in {"max_est_input_tokens"}:
            observed = int(observed or -1)
        if key in {"chars_per_token_fallback"}:
            observed = float(observed or -1.0)
        if observed != value:
            problems.append(f"{key} mismatch: {observed!r} != {value!r}")
    parts = manifest.get("parts") or []
    if not parts:
        problems.append("manifest has no parts")
    for p in parts:
        part_path = out_dir / str(p.get("filename") or "")
        if not part_path.exists():
            problems.append(f"part {p.get('part')}: missing file {part_path}")
            continue
        if int(p.get("bytes", -1)) != part_path.stat().st_size:
            problems.append(f"part {p.get('part')}: byte-size mismatch")
        if p.get("sha256") != sha256_file(part_path):
            problems.append(f"part {p.get('part')}: sha256 mismatch")
    if problems:
        print("[split] STALE/INVALID EXISTING PARTS:")
        for item in problems:
            print("  - " + item)
        raise SystemExit("Existing batch parts do not match current input/config. Use --force after resetting state.")
    print(f"[split] existing parts verified; reuse {manifest_path}")
    return manifest


def main() -> None:
    ap = argparse.ArgumentParser(description="Split OpenAI Batch JSONL by estimated input-token budget without splitting request lines.")
    ap.add_argument("--input", required=True)
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--stem", default=None)
    ap.add_argument("--endpoint", default="/v1/responses")
    ap.add_argument("--max-est-input-tokens", type=int, default=DEFAULT_MAX_EST_INPUT_TOKENS)
    ap.add_argument("--chars-per-token-fallback", type=float, default=DEFAULT_CHARS_PER_TOKEN_FALLBACK)
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--allow-single-over-budget", action="store_true")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    if args.max_est_input_tokens <= 0 or args.chars_per_token_fallback <= 0:
        raise SystemExit("Token budget and chars/token fallback must be positive.")
    input_path = Path(args.input).resolve()
    if not input_path.exists():
        raise FileNotFoundError(input_path)
    out_dir = Path(args.out_dir).resolve()
    stem = args.stem or input_path.stem
    manifest_path = out_dir / "batch_parts_manifest.json"
    if args.force and out_dir.exists():
        for p in out_dir.glob(f"{stem}_part_*.jsonl"):
            p.unlink()
        if manifest_path.exists():
            manifest_path.unlink()
    out_dir.mkdir(parents=True, exist_ok=True)
    existing = list(out_dir.glob(f"{stem}_part_*.jsonl"))
    if (existing or manifest_path.exists()) and not args.force:
        if not manifest_path.exists():
            raise SystemExit(f"Part files exist without manifest: {out_dir}")
        manifest = validate_existing_manifest_or_raise(
            manifest_path=manifest_path, input_path=input_path, out_dir=out_dir, stem=stem,
            endpoint=args.endpoint, max_est_input_tokens=args.max_est_input_tokens,
            chars_per_token_fallback=args.chars_per_token_fallback,
        )
        if args.json:
            print(json.dumps(manifest, ensure_ascii=False))
        return

    lines, rows = read_and_validate(input_path, args.endpoint)
    model = next((request_body_model(r) for r in rows if request_body_model(r)), None)
    encoder = load_encoder(model)
    estimator = "tiktoken" if encoder is not None else f"chars/{args.chars_per_token_fallback:g} fallback"

    manifest_parts: list[dict[str, Any]] = []
    chunk: list[str] = []
    chunk_rows: list[dict[str, Any]] = []
    chunk_counts: list[int] = []
    chunk_tokens = 0
    total_tokens = 0
    max_line_tokens = 0
    max_line_no = 0
    max_line_id: str | None = None
    over_budget = 0
    part_no = 1

    for line, row in zip(lines, rows):
        line_tokens = estimate_tokens(line, encoder, args.chars_per_token_fallback)
        total_tokens += line_tokens
        if line_tokens > max_line_tokens:
            max_line_tokens = line_tokens
            max_line_no = int(row.get("__source_line_no", 0) or 0)
            max_line_id = custom_id_of(row)
        if line_tokens > args.max_est_input_tokens:
            over_budget += 1
            msg = (f"Single request exceeds part budget at line {row.get('__source_line_no')} custom_id={custom_id_of(row)!r}: "
                   f"{line_tokens:,} > {args.max_est_input_tokens:,}. Reduce the evidence packet.")
            if not args.allow_single_over_budget:
                raise SystemExit(msg)
            print("[split] WARNING " + msg)
            if chunk:
                write_part(out_dir=out_dir, stem=stem, part_no=part_no, chunk=chunk, chunk_rows=chunk_rows,
                           est_tokens=chunk_tokens, token_counts=chunk_counts, manifest_parts=manifest_parts)
                part_no += 1
                chunk, chunk_rows, chunk_counts, chunk_tokens = [], [], [], 0
            write_part(out_dir=out_dir, stem=stem, part_no=part_no, chunk=[line], chunk_rows=[row],
                       est_tokens=line_tokens, token_counts=[line_tokens], manifest_parts=manifest_parts)
            part_no += 1
            continue
        if chunk and chunk_tokens + line_tokens > args.max_est_input_tokens:
            write_part(out_dir=out_dir, stem=stem, part_no=part_no, chunk=chunk, chunk_rows=chunk_rows,
                       est_tokens=chunk_tokens, token_counts=chunk_counts, manifest_parts=manifest_parts)
            part_no += 1
            chunk, chunk_rows, chunk_counts, chunk_tokens = [], [], [], 0
        chunk.append(line); chunk_rows.append(row); chunk_counts.append(line_tokens); chunk_tokens += line_tokens
    if chunk:
        write_part(out_dir=out_dir, stem=stem, part_no=part_no, chunk=chunk, chunk_rows=chunk_rows,
                   est_tokens=chunk_tokens, token_counts=chunk_counts, manifest_parts=manifest_parts)

    ids = [str(custom_id_of(r)) for r in rows]
    manifest = {
        "manifest_version": MANIFEST_VERSION,
        "created_at_utc": utc_now_iso(),
        "input_file": str(input_path),
        "input_filename": input_path.name,
        "input_bytes": input_path.stat().st_size,
        "input_sha256": sha256_file(input_path),
        "input_custom_ids_sha256": sha256_text("\n".join(ids) + "\n"),
        "stem": stem,
        "endpoint": args.endpoint,
        "model_detected": model,
        "estimator": estimator,
        "max_est_input_tokens": args.max_est_input_tokens,
        "chars_per_token_fallback": args.chars_per_token_fallback,
        "allow_single_over_budget": bool(args.allow_single_over_budget),
        "total_requests": len(lines),
        "total_estimated_input_tokens": total_tokens,
        "single_requests_over_budget": over_budget,
        "max_single_request_estimated_tokens": max_line_tokens,
        "max_single_request_line_no": max_line_no,
        "max_single_request_custom_id": max_line_id,
        "parts": manifest_parts,
    }
    atomic_write_json(manifest_path, manifest)
    print(f"[split] estimator={estimator} requests={len(lines)} parts={len(manifest_parts)} total_est={total_tokens:,}")
    print(f"[split] max request={max_line_tokens:,} custom_id={max_line_id!r}")
    print(f"[split] manifest={manifest_path}")
    if args.json:
        print(json.dumps(manifest, ensure_ascii=False))


if __name__ == "__main__":
    main()
