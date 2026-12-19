#!/usr/bin/env python3
from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path
from typing import Any


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8-sig") as f:
        for line_no, line in enumerate(f, 1):
            raw = line.strip()
            if not raw:
                continue
            obj = json.loads(raw)
            if not isinstance(obj, dict):
                raise ValueError(f"JSONL line {line_no} is not an object: {path}")
            rows.append(obj)
    return rows


def write_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")


def clean(value: Any) -> str:
    return str(value or "").lstrip("\ufeff").strip().rstrip(";").strip()


def noncyber_maybe_state(row: dict[str, Any]) -> bool:
    """maybe_fulltext with high confidence although S1/S2 and CTI role/terminology are all absent."""
    screening = row.get("screening") or {}
    cti_role = row.get("cti_role") or {}
    routing = row.get("routing") or {}
    return (
        screening.get("S1_cyber_context") == "absent"
        and screening.get("S2_cti_signal") == "absent"
        and cti_role.get("role") == "none"
        and cti_role.get("terminology") == "none"
        and screening.get("decision") == "maybe_fulltext"
        and screening.get("confidence") == "HIGH"
        and routing.get("to_phase2") is True
    )


def current_phase1_prompt_version() -> str | None:
    try:
        from phase1_screen_tka_v5_8 import PROMPT_VERSION  # noqa: PLC0415
    except Exception:  # noqa: BLE001
        return None
    return PROMPT_VERSION


def stale_phase1_state_reason(row: dict[str, Any], current_version: str | None = None) -> str | None:
    """Detect a Phase-1 master from older pipeline code that is reused before Phase 2.

    The state above was taken as impossible: the v5.8 guardrails hard-exclude clear non-cyber
    records. The current guardrails produce it on purpose, though: a high-confidence EX1 with weak
    evidence (no abstract, no keywords) is kept for the full text (_enforce_low_confidence_exclude_guardrail).
    S500 15.11.2026: 06358 (title only) stopped the run here. A row imported with the current
    Phase-1 code (pipeline.prompt_version) is therefore never stale; only rows of older code are.
    """
    if not noncyber_maybe_state(row):
        return None
    version = str((row.get("pipeline") or {}).get("prompt_version") or "")
    current = current_version if current_version is not None else current_phase1_prompt_version()
    if current and version == current:
        return None
    return "stale_pre_v5_8_noncyber_maybe_fulltext"


def canonical_header(value: str) -> str:
    v = clean(value).lower().replace("-", "_").replace(" ", "_")
    if v in {"record_id", "recordid", "id"}:
        return "record_id"
    if v in {"pdf_path", "path", "file_path", "document_path", "pdf"}:
        return "pdf_path"
    return v


def read_ids(path: Path | None) -> list[str]:
    if path is None:
        return []
    ids = [clean(x) for x in path.read_text(encoding="utf-8-sig").splitlines() if clean(x)]
    dup = sorted({x for x in ids if ids.count(x) > 1})
    if dup:
        raise ValueError(f"Duplicate record IDs in {path}: {dup[:20]}")
    return ids


def sniff_delimiter(path: Path) -> str:
    sample = path.read_text(encoding="utf-8-sig", errors="replace")[:8192]
    try:
        return csv.Sniffer().sniff(sample, delimiters=",;\t").delimiter
    except csv.Error:
        return ","


def read_map(path: Path | None) -> tuple[dict[str, str], list[str]]:
    if path is None:
        return {}, []
    mapping: dict[str, str] = {}
    duplicates: list[str] = []
    if path.suffix.lower() == ".jsonl":
        rows = read_jsonl(path)
        for row in rows:
            rid, pdf = clean(row.get("record_id")), clean(row.get("pdf_path"))
            if not rid or not pdf:
                continue
            if rid in mapping:
                duplicates.append(rid)
            mapping[rid] = pdf
        return mapping, sorted(set(duplicates))

    delimiter = sniff_delimiter(path)
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f, delimiter=delimiter)
        raw_headers = reader.fieldnames or []
        headers = [canonical_header(h) for h in raw_headers]
        for row in reader:
            norm = {new: clean(row.get(old)) for old, new in zip(raw_headers, headers)}
            rid, pdf = norm.get("record_id", ""), norm.get("pdf_path", "")
            if not rid or not pdf:
                continue
            if rid in mapping:
                duplicates.append(rid)
            mapping[rid] = pdf
    return mapping, sorted(set(duplicates))


def main() -> None:
    ap = argparse.ArgumentParser(
        description=(
            "Prepare a mapped Phase-1 subset for a Phase-2 test run. Manual mapping has "
            "explicit precedence over any pdf_path already stored in the master."
        )
    )
    ap.add_argument("--master", required=True)
    ap.add_argument("--ids")
    ap.add_argument("--manual-pdf-map")
    ap.add_argument("--output-dir", "-o", required=True)
    ap.add_argument("--expected-count", type=int, default=0)
    ap.add_argument("--require-all-pdfs", action="store_true")
    args = ap.parse_args()

    master_path = Path(args.master)
    ids_path = Path(args.ids) if args.ids else None
    map_path = Path(args.manual_pdf_map) if args.manual_pdf_map else None
    out = Path(args.output_dir)
    out.mkdir(parents=True, exist_ok=True)

    rows = read_jsonl(master_path)
    by_id: dict[str, dict[str, Any]] = {}
    duplicate_master_ids: list[str] = []
    for row in rows:
        rid = clean(row.get("record_id"))
        if not rid:
            continue
        if rid in by_id:
            duplicate_master_ids.append(rid)
        by_id[rid] = row
    if duplicate_master_ids:
        raise ValueError(f"Duplicate record IDs in master: {sorted(set(duplicate_master_ids))[:20]}")

    requested_ids = read_ids(ids_path)
    selected_ids = requested_ids or list(by_id)

    current_version = current_phase1_prompt_version()
    stale_phase1 = [
        (rid, stale_phase1_state_reason(by_id[rid], current_version))
        for rid in selected_ids
        if rid in by_id and stale_phase1_state_reason(by_id[rid], current_version)
    ]
    # kept for the full text because the Phase-1 evidence was too weak for a hard exclusion (noted, not an error)
    weak_evidence_kept = [rid for rid in selected_ids if rid in by_id and noncyber_maybe_state(by_id[rid])]
    if stale_phase1:
        sample = [f"{rid}:{reason}" for rid, reason in stale_phase1[:20]]
        raise ValueError(
            "Stale Phase-1 decisions detected before Phase 2. Re-run the current "
            "phase1_screen_tka_v5_8.py instead of reusing an older master. "
            f"count={len(stale_phase1)} sample={sample}"
        )
    missing_in_master = [rid for rid in selected_ids if rid not in by_id]
    if missing_in_master:
        raise ValueError(f"IDs not present in master ({len(missing_in_master)}): {missing_in_master[:20]}")
    if args.expected_count and len(selected_ids) != args.expected_count:
        raise ValueError(f"Expected {args.expected_count} IDs, got {len(selected_ids)}")

    mapping, duplicate_map_ids = read_map(map_path)
    prepared: list[dict[str, Any]] = []
    audit: list[dict[str, Any]] = []
    missing_pdf_ids: list[str] = []

    for rid in selected_ids:
        row = dict(by_id[rid])
        existing = clean(row.get("pdf_path"))
        mapped = clean(mapping.get(rid))
        if mapped:
            effective = mapped
            source = "manual_map_override"
        elif existing:
            effective = existing
            source = "master_existing_path"
        else:
            effective = ""
            source = "missing"
        exists = bool(effective and Path(effective).exists())
        if not exists:
            missing_pdf_ids.append(rid)
        row["pdf_path"] = effective or None
        row["pdf_match_method"] = source
        row["pdf_match_score"] = 1.0 if effective else None
        row["phase2_input_mapping"] = {
            "source": source,
            "manual_map_path": str(map_path) if map_path else None,
            "path_exists_at_preparation": exists,
        }
        prepared.append(row)
        audit.append({
            "record_id": rid,
            "title": clean(row.get("title")),
            "existing_master_pdf_path": existing,
            "manual_map_pdf_path": mapped,
            "effective_pdf_path": effective,
            "mapping_source": source,
            "path_exists": "YES" if exists else "NO",
        })

    write_jsonl(out / "phase1_master_150_mapped.jsonl", prepared)
    write_jsonl(out / "phase1_master_150_mapping_audit.jsonl", audit)
    with (out / "phase1_master_150_mapping_audit.csv").open("w", encoding="utf-8-sig", newline="") as f:
        fields = list(audit[0]) if audit else [
            "record_id", "title", "existing_master_pdf_path", "manual_map_pdf_path",
            "effective_pdf_path", "mapping_source", "path_exists",
        ]
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(audit)
    (out / "phase1_master_150_missing_pdf_ids.txt").write_text(
        "\n".join(missing_pdf_ids) + ("\n" if missing_pdf_ids else ""), encoding="utf-8"
    )
    summary = {
        "master_rows": len(rows),
        "selected_rows": len(prepared),
        "manual_map_rows": len(mapping),
        "manual_map_duplicate_ids": duplicate_map_ids,
        "mapped_by_manual_override": sum(1 for x in audit if x["mapping_source"] == "manual_map_override"),
        "retained_existing_master_path": sum(1 for x in audit if x["mapping_source"] == "master_existing_path"),
        "missing_or_nonexistent_pdf": len(missing_pdf_ids),
        "phase1_weak_evidence_kept_for_fulltext": weak_evidence_kept,
        "output_master": str(out / "phase1_master_150_mapped.jsonl"),
    }
    (out / "phase1_master_150_mapping_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if args.require_all_pdfs and missing_pdf_ids:
        raise SystemExit(2)


if __name__ == "__main__":
    main()
