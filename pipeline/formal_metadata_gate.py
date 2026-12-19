#!/usr/bin/env python3
from __future__ import annotations

import argparse
import csv
import json
import re
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from slr_core import load_jsonl, load_records, save_json, save_jsonl, write_xlsx

YEAR_RE = re.compile(r"(?<!\d)((?:19|20)\d{2})(?!\d)")
AIS_COLLECTION_NAMES = {"aiselibrary", "ais electronic library", "aisel"}
AIS_TEXT_MARKERS = ("ais electronic library", "aisel", "association for information systems")

FORMAL_PASS = "PASS"
FORMAL_EX6_YEAR = "EX6_YEAR"
FORMAL_REVIEW_YEAR = "MANUAL_REVIEW_YEAR"


def _norm(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _ascii_lower(value: Any) -> str:
    return unicodedata.normalize("NFKD", _norm(value)).encode("ascii", "ignore").decode("ascii").lower()


def parse_year(value: Any) -> int | None:
    if isinstance(value, int):
        return value if 1900 <= value <= 2100 else None
    text = _norm(value)
    if re.fullmatch(r"(?:19|20)\d{2}", text):
        return int(text)
    return None


def normalize_doi(value: Any) -> str:
    text = _norm(value).lower()
    for prefix in ("https://doi.org/", "http://doi.org/", "https://dx.doi.org/", "http://dx.doi.org/", "doi:"):
        if text.startswith(prefix):
            text = text[len(prefix):]
    return text.strip()


def canonical_title(value: Any) -> str:
    text = _ascii_lower(value)
    text = re.sub(r"^ais electronic library\s*\(aisel\)\s*-\s*", "", text)
    # Strip common proceedings wrappers only when a colon separates wrapper and paper title.
    text = re.sub(
        r"^[^:]{0,180}\b(?:19|20)\d{2}(?:\s*\([^)]*\))?[^:]{0,80}:\s*",
        "",
        text,
    )
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return " ".join(text.split())


def record_collections(record: dict[str, Any]) -> list[str]:
    z = record.get("zotero") or {}
    vals = z.get("collections") if isinstance(z, dict) else []
    return [str(x) for x in (vals or [])]


def is_ais_record(record: dict[str, Any]) -> bool:
    collections = {_ascii_lower(x) for x in record_collections(record)}
    if collections & AIS_COLLECTION_NAMES:
        return True
    text = " ".join(
        _ascii_lower(record.get(k))
        for k in ("title", "venue", "publisher", "url", "source_file")
    )
    return any(marker in text for marker in AIS_TEXT_MARKERS)


def build_year_indexes(records: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    by_doi: dict[str, set[int]] = defaultdict(set)
    by_title: dict[str, set[int]] = defaultdict(set)
    # (year, normalized DOI) per title: a title match is only evidence for the
    # same work when the DOIs do not conflict (identical titles of different works
    # are common for generic titles, e.g. "The Role of AI in Cybersecurity").
    by_title_doi: dict[str, set[tuple[int, str]]] = defaultdict(set)
    for record in records:
        year = parse_year(record.get("year"))
        if year is None:
            continue
        doi = normalize_doi(record.get("doi"))
        title = canonical_title(record.get("title"))
        if doi:
            by_doi[doi].add(year)
        if title:
            by_title[title].add(year)
            by_title_doi[title].add((year, doi))
    return {"doi": by_doi, "title": by_title, "title_doi": by_title_doi}


def _unique_non_artifact_year(years: set[int], artifact_year: int = 2026) -> int | None:
    candidates = {y for y in years if y != artifact_year}
    return next(iter(candidates)) if len(candidates) == 1 else None


def infer_internal_year(record: dict[str, Any], indexes: dict[str, dict[str, set[int]]]) -> tuple[int | None, str | None, list[int]]:
    candidates: list[tuple[int, str]] = []

    doi = normalize_doi(record.get("doi"))
    if doi:
        y = _unique_non_artifact_year(indexes["doi"].get(doi, set()))
        if y is not None:
            candidates.append((y, "corpus_doi_match"))

        m = re.search(r"10\.24251/hicss\.((?:19|20)\d{2})\.", doi)
        if m:
            candidates.append((int(m.group(1)), "doi_embedded_hicss_year"))
        m = re.search(r"10\.62036/isd\.((?:19|20)\d{2})\.", doi)
        if m:
            candidates.append((int(m.group(1)), "doi_embedded_isd_year"))

    title = canonical_title(record.get("title"))
    if title:
        own_doi = normalize_doi(record.get("doi"))
        compatible_years = {
            year for year, other_doi in (indexes.get("title_doi") or {}).get(title, set())
            if not own_doi or not other_doi or other_doi == own_doi
        }
        y = _unique_non_artifact_year(compatible_years)
        if y is not None:
            candidates.append((y, "corpus_title_match"))

    raw_title = _norm(record.get("title"))
    if re.search(r"proceedings|conference|hicss|icis|amcis|pacis|ecis|wirtschaftsinformatik", raw_title, re.I):
        years = {int(x) for x in YEAR_RE.findall(raw_title) if int(x) <= 2025}
        if len(years) == 1:
            candidates.append((next(iter(years)), "title_embedded_event_year"))

    distinct = sorted({year for year, _ in candidates})
    if len(distinct) == 1:
        methods = sorted({method for year, method in candidates if year == distinct[0]})
        return distinct[0], "+".join(methods), distinct
    return None, None, distinct


def load_overrides(path: str | Path | None) -> dict[str, dict[str, Any]]:
    if not path:
        return {}
    p = Path(path)
    rows: list[dict[str, Any]]
    if p.suffix.lower() == ".jsonl":
        rows = load_jsonl(p)
    elif p.suffix.lower() == ".json":
        data = json.loads(p.read_text(encoding="utf-8-sig"))
        rows = data if isinstance(data, list) else data.get("overrides", [])
    else:
        with p.open("r", encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
    out: dict[str, dict[str, Any]] = {}
    for row in rows:
        rid = _norm(row.get("record_id"))
        if not rid:
            continue
        year = parse_year(row.get("year_verified"))
        if year is None:
            continue
        out[rid] = {
            "year_verified": year,
            "year_source": _norm(row.get("year_source")) or "manual_override",
            "verification_note": _norm(row.get("verification_note")) or None,
        }
    return out


def annotate_formal_year(
    records: list[dict[str, Any]],
    *,
    cutoff_year: int = 2025,
    overrides: dict[str, dict[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    overrides = overrides or {}
    indexes = build_year_indexes(records)
    annotated: list[dict[str, Any]] = []
    audit: list[dict[str, Any]] = []

    for source_record in records:
        record = dict(source_record)
        rid = _norm(record.get("record_id"))
        raw_year = parse_year(record.get("year"))
        ais = is_ais_record(record)
        verified_year: int | None = None
        year_source: str | None = None
        verification_status = "unresolved"
        verification_note: str | None = None
        inference_candidates: list[int] = []

        if rid in overrides:
            ov = overrides[rid]
            verified_year = int(ov["year_verified"])
            year_source = str(ov.get("year_source") or "manual_override")
            verification_status = "verified_override"
            verification_note = ov.get("verification_note")
        elif raw_year == 2026:
            inferred_year, method, inference_candidates = infer_internal_year(record, indexes)
            if inferred_year is not None and inferred_year <= cutoff_year:
                verified_year = inferred_year
                year_source = method or "internal_bibliographic_reconstruction"
                verification_status = "corrected_ais_export_artifact" if ais else "corrected_internal_metadata_conflict"
            elif ais:
                # AISeLibrary 2026 is a known source-specific artifact in this corpus.
                # Unresolved AIS cases are reviewed rather than automatically excluded.
                verification_status = "manual_review_ais_2026"
            else:
                verified_year = raw_year
                year_source = "source_bibliography"
                verification_status = "accepted_source_metadata"
        elif raw_year is not None:
            verified_year = raw_year
            year_source = "source_bibliography"
            verification_status = "accepted_source_metadata"
        else:
            verification_status = "manual_review_missing_or_ambiguous_year"

        if verified_year is None:
            formal_status = FORMAL_REVIEW_YEAR
        elif verified_year > cutoff_year:
            formal_status = FORMAL_EX6_YEAR
        else:
            formal_status = FORMAL_PASS

        formal = {
            "year_raw": record.get("year"),
            "year_verified": verified_year,
            "year_source": year_source,
            "year_verification_status": verification_status,
            "year_verification_note": verification_note,
            "year_inference_candidates": inference_candidates,
            "is_ais_record": ais,
            "cutoff_year": cutoff_year,
            "formal_eligibility_status": formal_status,
        }
        record["formal_metadata"] = formal
        annotated.append(record)
        audit.append({
            "record_id": rid,
            "title": record.get("title"),
            "doi": record.get("doi"),
            "venue": record.get("venue"),
            **formal,
        })
    return annotated, audit


def split_for_phase1(records: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    eligible, excluded, review = [], [], []
    for record in records:
        status = ((record.get("formal_metadata") or {}).get("formal_eligibility_status"))
        if status == FORMAL_PASS:
            eligible.append(record)
        elif status == FORMAL_EX6_YEAR:
            excluded.append(record)
        else:
            review.append(record)
    return eligible, excluded, review


def write_year_audit(audit: list[dict[str, Any]], out_dir: str | Path) -> dict[str, Any]:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    save_jsonl(out / "year_metadata_audit.jsonl", audit)
    cols = [(k, k) for k in [
        "record_id", "title", "doi", "venue", "year_raw", "year_verified", "year_source",
        "year_verification_status", "year_verification_note", "year_inference_candidates",
        "is_ais_record", "cutoff_year", "formal_eligibility_status",
    ]]
    write_xlsx(audit, out / "year_metadata_audit.xlsx", cols, sheet_name="year_audit")
    manual = [r for r in audit if r["formal_eligibility_status"] == FORMAL_REVIEW_YEAR]
    write_xlsx(manual, out / "year_manual_review.xlsx", cols, sheet_name="manual_review")
    with (out / "year_manual_review_overrides.csv").open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=["record_id", "title", "year_raw", "year_verified", "year_source", "verification_note"])
        writer.writeheader()
        for row in manual:
            writer.writerow({
                "record_id": row.get("record_id"),
                "title": row.get("title"),
                "year_raw": row.get("year_raw"),
                "year_verified": "",
                "year_source": "",
                "verification_note": "",
            })

    counter = Counter(r["formal_eligibility_status"] for r in audit)
    ais = [r for r in audit if r["is_ais_record"]]
    summary = {
        "records_checked": len(audit),
        "pass": counter.get(FORMAL_PASS, 0),
        "deterministic_ex6_year": counter.get(FORMAL_EX6_YEAR, 0),
        "manual_review_year": counter.get(FORMAL_REVIEW_YEAR, 0),
        "raw_year_2026": sum(parse_year(r.get("year_raw")) == 2026 for r in audit),
        "ais_records_checked": len(ais),
        "ais_raw_2026": sum(parse_year(r.get("year_raw")) == 2026 for r in ais),
        "ais_corrected_export_artifact": sum(r["year_verification_status"] == "corrected_ais_export_artifact" for r in ais),
        "ais_manual_review": sum(r["formal_eligibility_status"] == FORMAL_REVIEW_YEAR for r in ais),
        "non_ais_internal_year_corrections": sum(r["year_verification_status"] == "corrected_internal_metadata_conflict" for r in audit),
    }
    save_json(out / "year_metadata_summary.json", summary)
    return summary


def main() -> None:
    ap = argparse.ArgumentParser(description="Deterministic publication-year normalization and EX6 gate for CTIpedia.")
    ap.add_argument("--input", required=True, nargs="+", help="Phase-0 JSONL or bibliographic input (.bib/.ris).")
    ap.add_argument("--output-dir", "-o", required=True)
    ap.add_argument("--cutoff-year", type=int, default=2025)
    ap.add_argument("--overrides", help="CSV/JSON/JSONL with record_id, year_verified, year_source, verification_note")
    args = ap.parse_args()

    input_paths = [Path(p) for p in args.input]
    if input_paths and all(p.suffix.lower() == ".jsonl" for p in input_paths):
        records = []
        for p in input_paths:
            records.extend(load_jsonl(p))
    else:
        records, _duplicates = load_records(input_paths)
    annotated, audit = annotate_formal_year(
        records,
        cutoff_year=args.cutoff_year,
        overrides=load_overrides(args.overrides),
    )
    eligible, excluded, review = split_for_phase1(annotated)
    out = Path(args.output_dir)
    out.mkdir(parents=True, exist_ok=True)
    save_jsonl(out / "formal_metadata_master.jsonl", annotated)
    save_jsonl(out / "formal_metadata_phase1_eligible.jsonl", eligible)
    save_jsonl(out / "formal_metadata_ex6_year.jsonl", excluded)
    save_jsonl(out / "formal_metadata_manual_review.jsonl", review)
    summary = write_year_audit(audit, out)
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
