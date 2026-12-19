#!/usr/bin/env python3
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import re
import sys
import unicodedata
from collections import Counter, defaultdict
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

try:
    import bibtexparser
except ImportError as exc:  # pragma: no cover
    raise SystemExit(
        "Missing dependency 'bibtexparser'. Install with: python -m pip install bibtexparser==1.4.1"
    ) from exc

try:
    from openpyxl import Workbook, load_workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter
except ImportError as exc:  # pragma: no cover
    raise SystemExit("Missing dependency 'openpyxl'. Install with: python -m pip install openpyxl") from exc

from review_guides import write_review_guide

PHASE0_VERSION = "ctipedia_phase0_identity_v1_3_ex569_gate"
# Only corpus/availability decisions are authoritative before the SLR screening pipeline.
# EX1-EX4 and EX7 must be reassessed by Phase 1 / Phase 2 according to the codebook.
TERMINAL_MANUAL_CODES = {"EX5", "EX6", "EX9"}
PIPELINE_REASSESS_CODES = {"EX1", "EX2", "EX3", "EX4", "EX7"}
NONTERMINAL_MANUAL_CODES = {"EX8"}
EX_CODE_RE = re.compile(r"\bEX([1-9])\b", re.IGNORECASE)
RECORD_ID_RE = re.compile(r"\b\d{5}_[A-Za-z0-9_\-]+")


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8-sig") as f:
        for line_no, line in enumerate(f, 1):
            if not line.strip():
                continue
            try:
                obj = json.loads(line)
            except Exception as exc:
                raise ValueError(f"Invalid JSONL {path}, line {line_no}: {exc}") from exc
            if not isinstance(obj, dict):
                raise ValueError(f"JSONL row is not an object: {path}, line {line_no}")
            rows.append(obj)
    return rows


def write_jsonl(path: Path, rows: Iterable[dict[str, Any]]) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    with path.open("w", encoding="utf-8", newline="\n") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
            count += 1
    return count


def write_json(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")


def clean_text(value: Any) -> str | None:
    if value is None:
        return None
    text = re.sub(r"\s+", " ", str(value)).strip()
    return text or None


def decode_excel_xml_escapes(text: str) -> str:
    # Excel uses _xHHHH_ escape sequences in some exports. Apply repeatedly
    # because literal underscores can themselves be escaped as _x005F_.
    out = str(text or "")
    pat = re.compile(r"_x([0-9A-Fa-f]{4})_")
    for _ in range(4):
        new = pat.sub(lambda m: chr(int(m.group(1), 16)), out)
        if new == out:
            break
        out = new
    return out


def ascii_fold(text: Any) -> str:
    value = decode_excel_xml_escapes(str(text or ""))
    value = unicodedata.normalize("NFKD", value)
    return value.encode("ascii", "ignore").decode("ascii")


def strip_latex(text: Any) -> str:
    s = str(text or "")
    # Common accent/control forms; normalization later handles remaining noise.
    s = re.sub(r"\\(?:textit|textbf|emph|mathrm|mathbf|operatorname)\s*\{([^{}]*)\}", r"\1", s)
    s = re.sub(r"\\[\"'`^~=\.uvHckbdtr]\s*\{?([A-Za-z])\}?", r"\1", s)
    s = re.sub(r"\\[A-Za-z]+\*?(?:\[[^\]]*\])?", " ", s)
    return s.replace("{", "").replace("}", "")


def normalize_title(text: Any) -> str:
    s = ascii_fold(strip_latex(text)).lower()
    return " ".join(re.findall(r"[a-z0-9]+", s))


def normalize_doi(value: Any) -> str:
    s = str(value or "").strip().lower()
    s = re.sub(r"^https?://(?:dx\.)?doi\.org/", "", s)
    s = re.sub(r"^doi\s*:\s*", "", s)
    return s.rstrip(" .;,")


def normalize_raw_id(value: Any) -> str:
    return decode_excel_xml_escapes(str(value or "").strip())


def normalize_record_id(value: Any) -> str:
    return decode_excel_xml_escapes(str(value or "").strip())


def normalize_year(value: Any) -> str:
    m = re.search(r"(?:19|20)\d{2}", str(value or ""))
    return m.group(0) if m else str(value or "").strip()


def first_author_token(value: Any) -> str:
    if isinstance(value, list):
        value = value[0] if value else ""
    s = str(value or "").split(" and ")[0].strip()
    if "," in s:
        surname = s.split(",", 1)[0]
    else:
        bits = s.split()
        surname = bits[-1] if bits else ""
    return "".join(re.findall(r"[a-z0-9]+", ascii_fold(surname).lower()))


def split_semicolon_or_and(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, list):
        return [str(x).strip() for x in value if str(x).strip()]
    text = str(value)
    parts = re.split(r"\s+and\s+|\s*;\s*", text)
    return [clean_text(x) for x in parts if clean_text(x)]  # type: ignore[list-item]


def split_keywords(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, list):
        vals = value
    else:
        vals = re.split(r"\s*;\s*|\s*,\s*", str(value))
    return [x for x in (clean_text(v) for v in vals) if x]


def slugify(text: Any, max_len: int = 90) -> str:
    s = normalize_title(text).replace(" ", "_")
    s = re.sub(r"_+", "_", s).strip("_")
    return (s or "untitled")[:max_len].rstrip("_")


def flatten_for_xlsx(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def add_sheet(wb: Workbook, name: str, headers: list[str], rows: Iterable[dict[str, Any]], *, editable: set[str] | None = None) -> None:
    ws = wb.create_sheet(title=name[:31])
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:{get_column_letter(len(headers))}1"
    fill = PatternFill("solid", fgColor="1F4E78")
    edit_fill = PatternFill("solid", fgColor="FFF2CC")
    for col, h in enumerate(headers, 1):
        c = ws.cell(1, col, h)
        c.fill = fill
        c.font = Font(color="FFFFFF", bold=True)
        c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        if editable and h in editable:
            c.fill = edit_fill
            c.font = Font(color="000000", bold=True)
    widths = {h: min(42, max(10, len(h) + 2)) for h in headers}
    for row in rows:
        vals = [flatten_for_xlsx(row.get(h)) for h in headers]
        ws.append(vals)
        for h, v in zip(headers, vals):
            if isinstance(v, str):
                widths[h] = min(42, max(widths[h], min(42, len(v) + 2)))
    for i, h in enumerate(headers, 1):
        ws.column_dimensions[get_column_letter(i)].width = widths[h]
    for row in ws.iter_rows(min_row=2):
        for cell in row:
            cell.alignment = Alignment(vertical="top", wrap_text=True)


def save_workbook(path: Path, sheets: list[tuple[str, list[str], list[dict[str, Any]], set[str] | None]]) -> None:
    wb = Workbook()
    wb.remove(wb.active)
    for name, headers, rows, editable in sheets:
        add_sheet(wb, name, headers, rows, editable=editable)
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)


_FULL_MONTH_NAMES = {
    "january": "January",
    "february": "February",
    "march": "March",
    "april": "April",
    "may": "May",
    "june": "June",
    "july": "July",
    "august": "August",
    "september": "September",
    "october": "October",
    "november": "November",
    "december": "December",
}

_UNQUOTED_FULL_MONTH_RE = re.compile(
    r"(?i)(\bmonth\s*=\s*)(january|february|march|april|may|june|july|august|september|october|november|december)(?=\s*[,}])"
)


def _normalize_unquoted_full_months(text: str) -> tuple[str, int]:
    """Make common Zotero/Rayyan BibTeX month variants parser-safe.

    Standard BibTeX defines jan..dec macros. Some exports instead emit full
    unquoted names such as ``month = july``. bibtexparser then interprets
    ``july`` as an undefined string macro and aborts the entire corpus load.
    We normalize only the month field in memory; the source .bib is untouched.
    """
    count = 0

    def repl(match: re.Match[str]) -> str:
        nonlocal count
        count += 1
        month = _FULL_MONTH_NAMES[match.group(2).lower()]
        return f"{match.group(1)}{{{month}}}"

    return _UNQUOTED_FULL_MONTH_RE.sub(repl, text), count


def parse_bib(path: Path) -> list[dict[str, Any]]:
    parser = bibtexparser.bparser.BibTexParser(common_strings=True)
    parser.ignore_nonstandard_types = False

    # Accept full unquoted month names in addition to standard jan..dec macros.
    # Registering aliases handles ordinary parser input; the in-memory rewrite
    # also protects against parser/version-specific string expansion behavior.
    parser.bib_database.strings.update(_FULL_MONTH_NAMES)
    bib_text = path.read_text(encoding="utf-8-sig", errors="replace")
    bib_text, normalized_months = _normalize_unquoted_full_months(bib_text)
    if normalized_months:
        print(
            f"[phase0] normalized {normalized_months} unquoted full month value(s) in memory",
            flush=True,
        )
    try:
        db = bibtexparser.loads(bib_text, parser=parser)
    except Exception as exc:
        if exc.__class__.__name__ == "UndefinedString":
            raise ValueError(
                f"BibTeX contains an undefined unquoted string macro: {exc}. "
                "Quote the value or wrap it in braces. Standard month aliases "
                "and full month names are handled automatically by Phase 0."
            ) from exc
        raise
    rows: list[dict[str, Any]] = []
    for order, entry in enumerate(db.entries, 1):
        title = clean_text(entry.get("title"))
        doi = normalize_doi(entry.get("doi")) or None
        authors = split_semicolon_or_and(entry.get("author"))
        venue = clean_text(entry.get("journal") or entry.get("booktitle") or entry.get("publisher"))
        bib_key = clean_text(entry.get("ID")) or f"missing_key_{order}"
        normalized = {
            "bib_order": order,
            "bib_key": bib_key,
            "raw_id": bib_key,
            "entry_type": clean_text(entry.get("ENTRYTYPE")),
            "title": title,
            "abstract": clean_text(entry.get("abstract")),
            "keywords": split_keywords(entry.get("keywords") or entry.get("keyword")),
            "authors": authors,
            "year": normalize_year(entry.get("year")) or None,
            "venue": venue,
            "doi": doi,
            "url": clean_text(entry.get("url")),
            "publisher": clean_text(entry.get("publisher")),
            "notes": clean_text(entry.get("note")),
            "normalized_title": normalize_title(title),
            "dedupe_key": doi or normalize_title(title) or f"bib:{bib_key}",
            "source_file": path.name,
            "source_format": "bib",
        }
        rows.append(normalized)
    return rows


def build_indexes(legacy: list[dict[str, Any]]) -> dict[str, dict[Any, list[dict[str, Any]]]]:
    idx: dict[str, defaultdict[Any, list[dict[str, Any]]]] = {
        "record_id": defaultdict(list),
        "raw_id": defaultdict(list),
        "doi": defaultdict(list),
        "title_year_author": defaultdict(list),
        "title": defaultdict(list),
    }
    for row in legacy:
        rid = normalize_record_id(row.get("record_id"))
        idx["record_id"][rid].append(row)
        raw = normalize_raw_id(row.get("raw_id"))
        if raw:
            idx["raw_id"][raw].append(row)
        doi = normalize_doi(row.get("doi"))
        if doi:
            idx["doi"][doi].append(row)
        title = normalize_title(row.get("title"))
        year = normalize_year(row.get("year"))
        author = first_author_token(row.get("authors"))
        if title:
            idx["title"][title].append(row)
            idx["title_year_author"][(title, year, author)].append(row)
    return idx  # type: ignore[return-value]


def unique_candidate(rows: list[dict[str, Any]]) -> dict[str, Any] | None:
    by_id = {normalize_record_id(r.get("record_id")): r for r in rows if normalize_record_id(r.get("record_id"))}
    return next(iter(by_id.values())) if len(by_id) == 1 else None


def _doi_conflict(entry_doi: str, cand: dict[str, Any], idx: dict[str, dict[Any, list[dict[str, Any]]]]) -> list[str] | None:
    """F02 (audit 06.11.2026): two different non-empty DOIs are two works, whatever key or title says.
    Returns the candidate IDs for the identity review, or None when there is no conflict."""
    cand_doi = normalize_doi(cand.get("doi"))
    if not entry_doi or not cand_doi or entry_doi == cand_doi:
        return None
    ids = [normalize_record_id(cand.get("record_id"))] + [normalize_record_id(r.get("record_id")) for r in idx["doi"].get(entry_doi, [])]
    return sorted(dict.fromkeys(ids))


def match_bib_entry(entry: dict[str, Any], idx: dict[str, dict[Any, list[dict[str, Any]]]]) -> tuple[str, dict[str, Any] | None, list[str]]:
    raw = normalize_raw_id(entry.get("bib_key"))
    doi = normalize_doi(entry.get("doi"))
    cand = unique_candidate(idx["raw_id"].get(raw, []))
    if cand:
        conflict = _doi_conflict(doi, cand, idx)
        if conflict:
            return "doi_conflict_identity", None, conflict
        return "raw_id_exact", cand, [cand["record_id"]]
    if doi:
        cand = unique_candidate(idx["doi"].get(doi, []))
        if cand:
            return "doi_exact", cand, [cand["record_id"]]
    key = (
        normalize_title(entry.get("title")),
        normalize_year(entry.get("year")),
        first_author_token(entry.get("authors")),
    )
    if key[0]:
        cand = unique_candidate(idx["title_year_author"].get(key, []))
        if cand:
            conflict = _doi_conflict(doi, cand, idx)
            if conflict:
                return "doi_conflict_identity", None, conflict
            return "title_year_author_exact", cand, [cand["record_id"]]
    title = normalize_title(entry.get("title"))
    if title:
        cand = unique_candidate(idx["title"].get(title, []))
        if cand:
            conflict = _doi_conflict(doi, cand, idx)
            if conflict:
                return "doi_conflict_identity", None, conflict
            return "title_exact", cand, [cand["record_id"]]
    candidates: dict[str, dict[str, Any]] = {}
    for rows in (
        idx["raw_id"].get(raw, []),
        idx["doi"].get(doi, []) if doi else [],
        idx["title"].get(title, []) if title else [],
    ):
        for row in rows:
            candidates[normalize_record_id(row.get("record_id"))] = row
    if candidates:
        return "ambiguous_exact_identity", None, sorted(candidates)
    return "unmatched_new", None, []


def choose_primary(entries: list[tuple[dict[str, Any], str]], legacy: dict[str, Any] | None) -> tuple[dict[str, Any], str]:
    priority = {"raw_id_exact": 0, "doi_exact": 1, "title_year_author_exact": 2, "title_exact": 3}
    legacy_raw = normalize_raw_id((legacy or {}).get("raw_id"))
    ordered = sorted(
        entries,
        key=lambda item: (
            0 if normalize_raw_id(item[0].get("bib_key")) == legacy_raw and legacy_raw else 1,
            priority.get(item[1], 9),
            int(item[0].get("bib_order") or 10**9),
        ),
    )
    return ordered[0]


def metadata_record(entry: dict[str, Any], record_id: str) -> dict[str, Any]:
    return {
        "record_id": record_id,
        "source_file": entry.get("source_file"),
        "source_format": entry.get("source_format"),
        "raw_id": entry.get("bib_key"),
        "entry_type": entry.get("entry_type"),
        "title": entry.get("title"),
        "abstract": entry.get("abstract"),
        "keywords": entry.get("keywords") or [],
        "authors": entry.get("authors") or [],
        "year": entry.get("year"),
        "venue": entry.get("venue"),
        "doi": entry.get("doi"),
        "url": entry.get("url"),
        "publisher": entry.get("publisher"),
        "notes": entry.get("notes"),
        "normalized_title": entry.get("normalized_title"),
        "dedupe_key": entry.get("dedupe_key"),
    }


def resolve_external_identity(
    *,
    record_id: Any,
    raw_id: Any,
    doi: Any,
    title: Any,
    legacy_idx: dict[str, dict[Any, list[dict[str, Any]]]],
    current_record_ids: set[str],
) -> tuple[str | None, str, list[str]]:
    rid = normalize_record_id(record_id)
    if rid in current_record_ids:
        return rid, "record_id_exact", [rid]
    decoded = decode_excel_xml_escapes(rid)
    if decoded in current_record_ids:
        return decoded, "record_id_excel_xml_decoded", [decoded]
    raw = normalize_raw_id(raw_id)
    cand = unique_candidate(legacy_idx["raw_id"].get(raw, [])) if raw else None
    if cand and normalize_record_id(cand.get("record_id")) in current_record_ids:
        crid = normalize_record_id(cand.get("record_id"))
        return crid, "raw_id_exact", [crid]
    d = normalize_doi(doi)
    cand = unique_candidate(legacy_idx["doi"].get(d, [])) if d else None
    if cand and normalize_record_id(cand.get("record_id")) in current_record_ids:
        crid = normalize_record_id(cand.get("record_id"))
        return crid, "doi_exact", [crid]
    t = normalize_title(title)
    candidates = {
        normalize_record_id(x.get("record_id"))
        for x in legacy_idx["title"].get(t, [])
        if normalize_record_id(x.get("record_id")) in current_record_ids
    } if t else set()
    if len(candidates) == 1:
        crid = next(iter(candidates))
        return crid, "title_exact", [crid]
    return None, "unresolved", sorted(candidates)


def load_todo(path: Path) -> tuple[list[str], list[dict[str, Any]]]:
    wb = load_workbook(path, read_only=True, data_only=True)
    ws = wb[wb.sheetnames[0]]
    rows = ws.iter_rows(values_only=True)
    headers = [str(x or "").strip() for x in next(rows)]
    out: list[dict[str, Any]] = []
    for values in rows:
        row = {headers[i]: values[i] for i in range(min(len(headers), len(values)))}
        if any(v not in (None, "") for v in row.values()):
            out.append(row)
    return headers, out


def extract_ex_codes(row: dict[str, Any]) -> tuple[list[str], str]:
    source_columns = ["exclude_code", "pdf_link", "Spalte1", "resolver_detail", "manual_pdf_path"]
    snippets: list[str] = []
    codes: list[str] = []
    for col in source_columns:
        val = clean_text(row.get(col))
        if not val:
            continue
        found = [f"EX{m}" for m in EX_CODE_RE.findall(val)]
        if found:
            snippets.append(f"{col}={val}")
            codes.extend(found)
    return sorted(set(codes), key=lambda x: int(x[2:])), " | ".join(snippets)


def load_manual_map(path: Path) -> list[dict[str, Any]]:
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        headers = {decode_excel_xml_escapes(str(x or "")).strip().lower(): x for x in (reader.fieldnames or [])}
        rid_key = headers.get("record_id") or headers.get("recordid") or headers.get("id")
        path_key = headers.get("pdf_path") or headers.get("pdfpath") or headers.get("path")
        if not rid_key or not path_key:
            raise ValueError(f"Manual map must contain record_id and pdf_path columns: {path}")
        return [{"record_id": row.get(rid_key), "pdf_path": row.get(path_key)} for row in reader]


def load_ids(path: Path) -> list[str]:
    ids = [normalize_record_id(x) for x in path.read_text(encoding="utf-8-sig").splitlines() if x.strip()]
    if len(ids) != len(set(ids)):
        dup = [x for x, n in Counter(ids).items() if n > 1]
        raise ValueError(f"Duplicate IDs in {path}: {dup[:10]}")
    return ids


def find_review_overrides(path: Path | None, key_col: str) -> dict[str, dict[str, Any]]:
    if not path:
        return {}
    wb = load_workbook(path, read_only=True, data_only=True)
    ws = wb[wb.sheetnames[0]]
    rows = ws.iter_rows(values_only=True)
    headers = [str(x or "").strip() for x in next(rows)]
    out: dict[str, dict[str, Any]] = {}
    for values in rows:
        row = {headers[i]: values[i] for i in range(min(len(headers), len(values)))}
        key = clean_text(row.get(key_col))
        if key:
            out[key] = row
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description="CTIpedia Phase 0: canonical identity, manual adjudication, PDF map, and test subset preparation")
    ap.add_argument("--bib", required=True)
    ap.add_argument("--legacy-master", required=True)
    ap.add_argument("--todo-xlsx", required=True)
    ap.add_argument("--manual-pdf-map", required=True)
    ap.add_argument("--ids", help="Optional ordered test-subset ID file")
    ap.add_argument("--output-dir", required=True)
    ap.add_argument("--reviewer-name", default="")
    ap.add_argument("--identity-review-xlsx")
    ap.add_argument("--adjudication-review-xlsx")
    ap.add_argument("--check-pdf-exists", action=argparse.BooleanOptionalAction, default=True)
    args = ap.parse_args()

    bib_path = Path(args.bib).resolve()
    legacy_path = Path(args.legacy_master).resolve()
    todo_path = Path(args.todo_xlsx).resolve()
    map_path = Path(args.manual_pdf_map).resolve()
    ids_path = Path(args.ids).resolve() if args.ids else None
    out = Path(args.output_dir).resolve()
    out.mkdir(parents=True, exist_ok=True)
    started = utc_now()

    for p in [bib_path, legacy_path, todo_path, map_path] + ([ids_path] if ids_path else []):
        if p and not p.exists():
            raise FileNotFoundError(p)

    print("[phase0] loading BibTeX", flush=True)
    bib_entries = parse_bib(bib_path)
    legacy = read_jsonl(legacy_path)
    legacy_ids = [normalize_record_id(r.get("record_id")) for r in legacy]
    if len(legacy_ids) != len(set(legacy_ids)):
        raise SystemExit("Legacy master contains duplicate record_id values")
    legacy_by_id = {normalize_record_id(r.get("record_id")): r for r in legacy}
    legacy_idx = build_indexes(legacy)
    max_prefix = max(int(rid[:5]) for rid in legacy_ids if re.match(r"^\d{5}_", rid))

    identity_review = find_review_overrides(Path(args.identity_review_xlsx).resolve() if args.identity_review_xlsx else None, "bib_key")
    entry_audit: list[dict[str, Any]] = []
    mapped_groups: defaultdict[str, list[tuple[dict[str, Any], str]]] = defaultdict(list)
    conflicts: list[dict[str, Any]] = []
    new_entries: list[dict[str, Any]] = []
    for entry in bib_entries:
        method, legacy_match, candidates = match_bib_entry(entry, legacy_idx)
        override = identity_review.get(str(entry.get("bib_key")))
        if override:
            action = str(override.get("review_action") or "").strip().lower()
            reviewed_rid = normalize_record_id(override.get("review_record_id"))
            if action == "map_existing" and reviewed_rid in legacy_by_id:
                method, legacy_match, candidates = "review_map_existing", legacy_by_id[reviewed_rid], [reviewed_rid]
            elif action == "new_record":
                method, legacy_match, candidates = "review_new_record", None, []
            elif action == "ignore_source_alias":
                entry_audit.append({
                    "bib_order": entry["bib_order"], "bib_key": entry["bib_key"], "title": entry.get("title"),
                    "doi": entry.get("doi"), "status": "ignored_by_review", "match_method": "review_ignore_source_alias",
                    "record_id": None, "candidate_record_ids": candidates,
                })
                continue
        if legacy_match:
            rid = normalize_record_id(legacy_match.get("record_id"))
            mapped_groups[rid].append((entry, method))
            status = "matched_legacy_id"
        elif method in {"unmatched_new", "review_new_record"}:
            new_entries.append(entry)
            rid = None
            status = "new_record_pending_id"
        else:
            rid = None
            status = "identity_review_required"
            candidate_details = [
                {
                    "record_id": crid,
                    "raw_id": (legacy_by_id.get(crid) or {}).get("raw_id"),
                    "title": (legacy_by_id.get(crid) or {}).get("title"),
                    "year": (legacy_by_id.get(crid) or {}).get("year"),
                    "doi": (legacy_by_id.get(crid) or {}).get("doi"),
                    "authors": (legacy_by_id.get(crid) or {}).get("authors"),
                }
                for crid in candidates
            ]
            conflicts.append({
                "bib_order": entry["bib_order"], "bib_key": entry["bib_key"], "title": entry.get("title"),
                "year": entry.get("year"), "authors": entry.get("authors"), "doi": entry.get("doi"),
                "status": status, "match_method": method, "candidate_record_ids": candidates,
                "candidate_details": candidate_details,
                "review_action": "", "review_record_id": "", "review_notes": "",
            })
        entry_audit.append({
            "bib_order": entry["bib_order"], "bib_key": entry["bib_key"], "title": entry.get("title"),
            "year": entry.get("year"), "doi": entry.get("doi"), "status": status,
            "match_method": method, "record_id": rid, "candidate_record_ids": candidates,
        })

    # Append-only IDs for truly new records. Never reuse a legacy prefix.
    new_id_by_key: dict[str, str] = {}
    for offset, entry in enumerate(sorted(new_entries, key=lambda x: int(x["bib_order"])), 1):
        rid = f"{max_prefix + offset:05d}_{slugify(entry.get('title') or entry.get('bib_key'))}"
        new_id_by_key[str(entry["bib_key"])] = rid
        mapped_groups[rid].append((entry, "new_append_only_id"))
        for audit in entry_audit:
            if audit["bib_key"] == entry["bib_key"] and audit["status"] == "new_record_pending_id":
                audit["record_id"] = rid
                audit["status"] = "new_append_only_id"
                audit["match_method"] = "new_append_only_id"

    current_records: list[dict[str, Any]] = []
    identity_registry: list[dict[str, Any]] = []
    for rid, entries in sorted(mapped_groups.items(), key=lambda kv: kv[0]):
        legacy_row = legacy_by_id.get(rid)
        primary, primary_method = choose_primary(entries, legacy_row)
        base = metadata_record(primary, rid)
        # Fill missing current-bib metadata from legacy identity record, but do not copy old screening decisions.
        if legacy_row:
            for field in ["entry_type", "title", "abstract", "keywords", "authors", "year", "venue", "doi", "url", "publisher", "notes"]:
                if base.get(field) in (None, "", []):
                    base[field] = deepcopy(legacy_row.get(field))
            base["normalized_title"] = normalize_title(base.get("title"))
            base["dedupe_key"] = normalize_doi(base.get("doi")) or base["normalized_title"] or f"record:{rid}"
        aliases = [str(e["bib_key"]) for e, _ in sorted(entries, key=lambda x: int(x[0]["bib_order"]))]
        methods = [m for _, m in sorted(entries, key=lambda x: int(x[0]["bib_order"]))]
        identity = {
            "phase0_version": PHASE0_VERSION,
            "record_id": rid,
            "identity_status": "matched_legacy_id" if legacy_row else "new_append_only_id",
            "primary_bib_key": primary.get("bib_key"),
            "primary_match_method": primary_method,
            "bib_alias_keys": aliases,
            "bib_alias_match_methods": methods,
            "legacy_raw_id": (legacy_row or {}).get("raw_id"),
            "legacy_record_present": bool(legacy_row),
            "present_in_current_bib": True,
        }
        base["identity"] = identity
        if legacy_row:
            base["legacy_provenance"] = {
                "legacy_record_id": rid,
                "legacy_raw_id": legacy_row.get("raw_id"),
                "zotero": legacy_row.get("zotero"),
                "legacy_local_pdf": legacy_row.get("local_pdf"),
                "legacy_pipeline_prompt_version": (legacy_row.get("pipeline") or {}).get("prompt_version"),
            }
        current_records.append(base)
        identity_registry.append({**identity, "title": base.get("title"), "year": base.get("year"), "doi": base.get("doi")})

    alias_groups: list[dict[str, Any]] = []
    for record in current_records:
        ident = record.get("identity") or {}
        aliases = ident.get("bib_alias_keys") or []
        if len(aliases) > 1:
            alias_groups.append({
                "record_id": record["record_id"],
                "title": record.get("title"),
                "year": record.get("year"),
                "doi": record.get("doi"),
                "primary_bib_key": ident.get("primary_bib_key"),
                "alias_count": len(aliases),
                "bib_alias_keys": aliases,
                "bib_alias_match_methods": ident.get("bib_alias_match_methods") or [],
            })

    current_ids = {r["record_id"] for r in current_records}
    for rid, legacy_row in sorted(legacy_by_id.items()):
        if rid not in current_ids:
            identity_registry.append({
                "phase0_version": PHASE0_VERSION,
                "record_id": rid,
                "identity_status": "legacy_absent_from_current_bib",
                "primary_bib_key": None,
                "primary_match_method": None,
                "bib_alias_keys": [],
                "bib_alias_match_methods": [],
                "legacy_raw_id": legacy_row.get("raw_id"),
                "legacy_record_present": True,
                "present_in_current_bib": False,
                "title": legacy_row.get("title"), "year": legacy_row.get("year"), "doi": legacy_row.get("doi"),
            })

    current_by_id = {r["record_id"]: r for r in current_records}

    print("[phase0] normalizing manual adjudications", flush=True)
    _, todo_rows = load_todo(todo_path)
    adjudication_review = find_review_overrides(Path(args.adjudication_review_xlsx).resolve() if args.adjudication_review_xlsx else None, "source_row")
    adjudications: list[dict[str, Any]] = []
    adjudication_by_id: dict[str, dict[str, Any]] = {}
    unresolved_todo: list[dict[str, Any]] = []
    for row_no, row in enumerate(todo_rows, 2):
        rid, resolution_method, candidates = resolve_external_identity(
            record_id=row.get("record_id"), raw_id=row.get("raw_id"), doi=row.get("doi"), title=row.get("title"),
            legacy_idx=legacy_idx, current_record_ids=current_ids,
        )
        out_of_scope_legacy_id = None
        if not rid:
            legacy_scope_id, legacy_scope_method, _ = resolve_external_identity(
                record_id=row.get("record_id"), raw_id=row.get("raw_id"), doi=row.get("doi"), title=row.get("title"),
                legacy_idx=legacy_idx, current_record_ids=set(legacy_by_id),
            )
            if legacy_scope_id and legacy_scope_id not in current_ids:
                out_of_scope_legacy_id = legacy_scope_id
                resolution_method = f"{legacy_scope_method}_out_of_scope_current_bib"
        codes, raw_ex = extract_ex_codes(row)
        override = adjudication_review.get(str(row_no))
        reviewed_code = str((override or {}).get("review_final_ex_code") or "").strip().upper()
        if reviewed_code and EX_CODE_RE.fullmatch(reviewed_code):
            final_code = reviewed_code
            review_required = False
            review_status = "reviewed"
        elif len(codes) == 1:
            final_code = codes[0]
            review_required = False
            review_status = "auto_single_code"
        elif len(codes) > 1:
            final_code = None
            review_required = True
            review_status = "multiple_codes_review_required"
        else:
            final_code = None
            review_required = False
            review_status = "no_manual_ex_code"
        if not rid and out_of_scope_legacy_id:
            review_required = False
            review_status = "out_of_scope_not_in_current_bib"
        elif not rid:
            review_required = True
            review_status = "identity_unresolved"
        target_candidates: list[str] = []
        if raw_ex:
            for found in RECORD_ID_RE.findall(decode_excel_xml_escapes(raw_ex)):
                canonical_target, _, _ = resolve_external_identity(
                    record_id=found, raw_id=None, doi=None, title=None,
                    legacy_idx=legacy_idx, current_record_ids=current_ids,
                )
                if canonical_target and canonical_target != rid:
                    target_candidates.append(canonical_target)
        target_candidates = sorted(set(target_candidates))
        adj = {
            "source_row": row_no,
            "source_file": todo_path.name,
            "source_record_id": clean_text(row.get("record_id")),
            "record_id": rid,
            "identity_resolution_method": resolution_method,
            "identity_candidates": candidates,
            "out_of_scope_legacy_record_id": out_of_scope_legacy_id,
            "raw_id": clean_text(row.get("raw_id")), "title": clean_text(row.get("title")),
            "detected_ex_codes": codes, "manual_ex_raw": raw_ex,
            "manual_ex_code_final": final_code,
            "manual_decision": "exclude" if final_code else None,
            "terminal_manual_exclusion": bool(final_code in TERMINAL_MANUAL_CODES),
            "nonterminal_manual_restriction": bool(final_code in NONTERMINAL_MANUAL_CODES),
            "supersession_or_duplicate_targets": target_candidates,
            "review_required": review_required,
            "review_status": review_status,
            "review_final_ex_code": reviewed_code,
            "review_notes": clean_text((override or {}).get("review_notes")),
        }
        adjudications.append(adj)
        if rid and (final_code or review_required or codes):
            if rid in adjudication_by_id:
                prior = adjudication_by_id[rid]
                combined = sorted(set((prior.get("detected_ex_codes") or []) + codes), key=lambda x: int(x[2:]))
                prior["detected_ex_codes"] = combined
                prior["review_required"] = True
                prior["review_status"] = "duplicate_todo_rows_review_required"
                prior["manual_ex_code_final"] = None
                prior["terminal_manual_exclusion"] = False
                prior["nonterminal_manual_restriction"] = False
            else:
                adjudication_by_id[rid] = adj
        if review_required:
            unresolved_todo.append(adj)

    # ------------------------------------------------------------------
    # FINAL PDF REVIEW OVERRIDE (authoritative legacy-master layer)
    # ------------------------------------------------------------------
    # A completed PDF/document review can be written back into the legacy
    # master as pdf_resolution.final_decision.  When present, this is more
    # recent and more authoritative than the historical download-ToDo sheet.
    # This keeps one canonical source of truth and prevents stale EX9/EX6/
    # duplicate decisions from being reintroduced by an older ToDo workbook.
    raw_unresolved_todo = list(unresolved_todo)
    legacy_pdf_final_decisions: list[dict[str, Any]] = []
    legacy_pdf_final_by_id: dict[str, str] = {}
    for rid in sorted(current_ids):
        legacy_row = legacy_by_id.get(rid) or {}
        resolution = legacy_row.get("pdf_resolution") or {}
        raw_final_decision = (clean_text(resolution.get("final_decision")) or "").upper()
        if not raw_final_decision:
            continue
        allowed = {"PROCEED"} | TERMINAL_MANUAL_CODES | PIPELINE_REASSESS_CODES
        if raw_final_decision not in allowed:
            raise SystemExit(
                f"Unsupported legacy-master pdf_resolution.final_decision for {rid}: {raw_final_decision}"
            )
        # EX1-EX4/EX7 are prior human/content judgments, not pre-pipeline corpus gates.
        # Re-open them as Phase-1 candidates while retaining the prior code only as audit provenance.
        effective_final_decision = "PROCEED" if raw_final_decision in PIPELINE_REASSESS_CODES else raw_final_decision
        legacy_pdf_final_by_id[rid] = effective_final_decision
        source = {
            "source_row": None,
            "source_file": legacy_path.name,
            "source_record_id": rid,
            "record_id": rid,
            "identity_resolution_method": "legacy_master_record_id_exact",
            "identity_candidates": [rid],
            "out_of_scope_legacy_record_id": None,
            "raw_id": clean_text(legacy_row.get("raw_id")),
            "title": clean_text(legacy_row.get("title")),
            "detected_ex_codes": [raw_final_decision] if raw_final_decision in TERMINAL_MANUAL_CODES else [],
            "manual_ex_raw": f"pdf_resolution.final_decision={raw_final_decision}; effective_pre_pipeline={effective_final_decision}",
            "manual_ex_code_final": raw_final_decision if raw_final_decision in TERMINAL_MANUAL_CODES else None,
            "manual_decision": "exclude" if raw_final_decision in TERMINAL_MANUAL_CODES else "proceed",
            "terminal_manual_exclusion": effective_final_decision in TERMINAL_MANUAL_CODES,
            "nonterminal_manual_restriction": False,
            "prior_pipeline_reassessment_code": raw_final_decision if raw_final_decision in PIPELINE_REASSESS_CODES else None,
            "pipeline_reassessment_required": raw_final_decision in PIPELINE_REASSESS_CODES,
            "supersession_or_duplicate_targets": [],
            "review_required": False,
            "review_status": "final_master_pdf_resolution_reassess_in_pipeline" if raw_final_decision in PIPELINE_REASSESS_CODES else "final_master_pdf_resolution",
            "review_final_ex_code": raw_final_decision if raw_final_decision in TERMINAL_MANUAL_CODES else "",
            "review_notes": clean_text(resolution.get("reviewer_note")),
            "decision_provenance": "legacy_master.pdf_resolution.final_decision",
        }
        adjudication_by_id[rid] = source
        legacy_pdf_final_decisions.append(source)

    # If the final master covers the full current corpus, the historical ToDo
    # sheet becomes audit-only.  Otherwise only uncovered records can remain
    # pending from that older source.
    if legacy_pdf_final_by_id:
        covered = set(legacy_pdf_final_by_id)
        unresolved_todo = [
            a for a in unresolved_todo
            if not a.get("record_id") or a.get("record_id") not in covered
        ]
        if covered == current_ids:
            unresolved_todo = []

    print(
        f"[phase0] authoritative final-master PDF decisions: "
        f"{len(legacy_pdf_final_by_id)} ("
        f"PROCEED={sum(1 for x in legacy_pdf_final_by_id.values() if x == 'PROCEED')}, "
        f"terminal={sum(1 for x in legacy_pdf_final_by_id.values() if x in TERMINAL_MANUAL_CODES)}, "
        f"reassess_from_prior_EX1_4_7={sum(1 for rid in current_ids if (clean_text(((legacy_by_id.get(rid) or {}).get('pdf_resolution') or {}).get('final_decision')) or '').upper() in PIPELINE_REASSESS_CODES)})",
        flush=True,
    )

    print("[phase0] applying current PDF map", flush=True)
    map_rows = load_manual_map(map_path)
    pdf_audit: list[dict[str, Any]] = []
    pdf_by_id: dict[str, dict[str, Any]] = {}
    for row_no, row in enumerate(map_rows, 2):
        rid, method, candidates = resolve_external_identity(
            record_id=row.get("record_id"), raw_id=None, doi=None, title=None,
            legacy_idx=legacy_idx, current_record_ids=current_ids,
        )
        out_of_scope_legacy_id = None
        if not rid:
            legacy_scope_id, legacy_scope_method, _ = resolve_external_identity(
                record_id=row.get("record_id"), raw_id=None, doi=None, title=None,
                legacy_idx=legacy_idx, current_record_ids=set(legacy_by_id),
            )
            if legacy_scope_id and legacy_scope_id not in current_ids:
                out_of_scope_legacy_id = legacy_scope_id
                method = f"{legacy_scope_method}_out_of_scope_current_bib"
        pdf_path = clean_text(row.get("pdf_path"))
        exists: bool | None
        if args.check_pdf_exists and pdf_path:
            exists = Path(pdf_path).exists()
        else:
            exists = None
        audit = {
            "source_row": row_no, "source_record_id": clean_text(row.get("record_id")),
            "record_id": rid, "identity_resolution_method": method, "identity_candidates": candidates,
            "out_of_scope_legacy_record_id": out_of_scope_legacy_id,
            "pdf_path": pdf_path, "pdf_exists": exists,
            "mapping_status": (
                "mapped" if rid and pdf_path
                else "out_of_scope_not_in_current_bib" if out_of_scope_legacy_id
                else "unresolved"
            ),
        }
        pdf_audit.append(audit)
        if rid and pdf_path:
            if rid in pdf_by_id and pdf_by_id[rid].get("pdf_path") != pdf_path:
                raise SystemExit(f"Conflicting PDF paths for record_id {rid}")
            pdf_by_id[rid] = audit

    # Attach manual and current-PDF layers to current metadata records.
    for record in current_records:
        rid = record["record_id"]
        adj = adjudication_by_id.get(rid)
        record["manual_adjudication"] = deepcopy(adj) if adj else {
            "manual_ex_code_final": None,
            "manual_decision": None,
            "terminal_manual_exclusion": False,
            "nonterminal_manual_restriction": False,
            "review_required": False,
            "review_status": "no_manual_adjudication",
        }
        mapped = pdf_by_id.get(rid)
        record["current_pdf"] = {
            "pdf_path": (mapped or {}).get("pdf_path"),
            "pdf_exists": (mapped or {}).get("pdf_exists"),
            "mapping_source": map_path.name if mapped else None,
            "mapping_status": "mapped_current_manual_map" if mapped else "missing_current_pdf_mapping",
        }
        record["phase0"] = {
            "phase0_version": PHASE0_VERSION,
            "generated_at_utc": started,
            "canonical_bib": bib_path.name,
            "legacy_identity_source": legacy_path.name,
            "manual_adjudication_source": todo_path.name,
            "effective_manual_adjudication_source": (
                "legacy_master.pdf_resolution.final_decision"
                if rid in legacy_pdf_final_by_id else todo_path.name
            ),
            "current_pdf_map_source": map_path.name,
        }

    api_candidates_full = [r for r in current_records if not (r.get("manual_adjudication") or {}).get("terminal_manual_exclusion") and not (r.get("manual_adjudication") or {}).get("review_required")]
    terminal_full = [r for r in current_records if (r.get("manual_adjudication") or {}).get("terminal_manual_exclusion")]
    held_review_full = [r for r in current_records if (r.get("manual_adjudication") or {}).get("review_required")]

    subset_records: list[dict[str, Any]] = []
    subset_candidates: list[dict[str, Any]] = []
    subset_terminal: list[dict[str, Any]] = []
    subset_held: list[dict[str, Any]] = []
    subset_missing_ids: list[str] = []
    selected_ids: list[str] = []
    if ids_path:
        selected_ids = load_ids(ids_path)
        for source_id in selected_ids:
            rid = source_id if source_id in current_by_id else decode_excel_xml_escapes(source_id)
            record = current_by_id.get(rid)
            if not record:
                subset_missing_ids.append(source_id)
                continue
            subset_records.append(record)
            adj = record.get("manual_adjudication") or {}
            if adj.get("review_required"):
                subset_held.append(record)
            elif adj.get("terminal_manual_exclusion"):
                subset_terminal.append(record)
            else:
                subset_candidates.append(record)

    # Canonical selected-corpus contract for the downstream Phase-1 pipeline.
    # With --ids this is the requested test subset; without --ids it is the full
    # current BibTeX corpus. Candidate IDs intentionally exclude terminal manual
    # exclusions and records still held for adjudication.
    selected_records = subset_records if ids_path else current_records
    selected_candidates = subset_candidates if ids_path else api_candidates_full
    selected_terminal = subset_terminal if ids_path else terminal_full
    selected_held = subset_held if ids_path else held_review_full
    selected_missing_ids = subset_missing_ids if ids_path else []
    selected_all_ids = [r["record_id"] for r in selected_records]
    selected_candidate_ids = [r["record_id"] for r in selected_candidates]
    selection_status = (
        "PASS"
        if not selected_missing_ids and not selected_held and (ids_path is not None or not conflicts)
        else "REVIEW_REQUIRED"
    )

    # Persist JSONL layers.
    write_jsonl(out / "phase0_bib_entries_normalized.jsonl", bib_entries)
    write_jsonl(out / "phase0_identity_entry_audit.jsonl", entry_audit)
    write_jsonl(out / "record_identity_registry.jsonl", identity_registry)
    write_jsonl(out / "phase0_bib_alias_duplicate_groups.jsonl", alias_groups)
    write_jsonl(out / "identity_conflicts.jsonl", conflicts)
    write_jsonl(out / "manual_adjudications.jsonl", adjudications)
    write_jsonl(out / "manual_adjudications_review_required_raw_todo.jsonl", raw_unresolved_todo)
    write_jsonl(out / "manual_adjudications_review_required.jsonl", unresolved_todo)
    write_jsonl(out / "legacy_master_pdf_final_decisions.jsonl", legacy_pdf_final_decisions)
    write_jsonl(out / "current_pdf_mapping_audit.jsonl", pdf_audit)
    write_jsonl(out / "phase1_base_master_full.jsonl", current_records)
    write_jsonl(out / "phase1_api_candidates_full.jsonl", api_candidates_full)
    write_jsonl(out / "phase1_terminal_manual_exclusions_full.jsonl", terminal_full)
    write_jsonl(out / "phase1_held_for_manual_review_full.jsonl", held_review_full)

    # Stable generic handoff names used by the integrated Phase-0 -> Phase-1 orchestrator.
    write_jsonl(out / "phase1_base_master_selected.jsonl", selected_records)
    write_jsonl(out / "phase1_api_candidates_selected.jsonl", selected_candidates)
    write_jsonl(out / "phase1_terminal_manual_exclusions_selected.jsonl", selected_terminal)
    write_jsonl(out / "phase1_held_for_manual_review_selected.jsonl", selected_held)
    (out / "IDs_selected_all_canonical.txt").write_text(
        "\n".join(selected_all_ids) + ("\n" if selected_all_ids else ""), encoding="utf-8"
    )
    (out / "IDs_selected_phase1_candidates.txt").write_text(
        "\n".join(selected_candidate_ids) + ("\n" if selected_candidate_ids else ""), encoding="utf-8"
    )
    with (out / "phase2_manual_pdf_map_selected.csv").open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["record_id", "pdf_path"])
        for record in selected_candidates:
            path = (record.get("current_pdf") or {}).get("pdf_path")
            if path:
                writer.writerow([record["record_id"], path])
    write_jsonl(out / "phase0_selected_missing_pdf_mapping.jsonl", [
        {"record_id": r["record_id"], "title": r.get("title"), "reason": "missing_current_pdf_mapping"}
        for r in selected_candidates if not (r.get("current_pdf") or {}).get("pdf_path")
    ])

    if ids_path:
        write_jsonl(out / "phase1_base_master_150.jsonl", subset_records)
        write_jsonl(out / "phase1_api_candidates_150.jsonl", subset_candidates)
        write_jsonl(out / "phase1_terminal_manual_exclusions_150.jsonl", subset_terminal)
        write_jsonl(out / "phase1_held_for_manual_review_150.jsonl", subset_held)
        (out / "IDs_150_canonical.txt").write_text("\n".join(r["record_id"] for r in subset_records) + ("\n" if subset_records else ""), encoding="utf-8")
        with (out / "phase2_manual_pdf_map_150.csv").open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(["record_id", "pdf_path"])
            for record in subset_records:
                path = (record.get("current_pdf") or {}).get("pdf_path")
                if path:
                    writer.writerow([record["record_id"], path])
        write_jsonl(out / "phase0_150_missing_pdf_mapping.jsonl", [
            {"record_id": r["record_id"], "title": r.get("title"), "reason": "missing_current_pdf_mapping"}
            for r in subset_records if not (r.get("current_pdf") or {}).get("pdf_path")
        ])

    ex_counts = Counter(a.get("manual_ex_code_final") for a in adjudications if a.get("manual_ex_code_final"))
    detected_ex_counts = Counter(code for a in adjudications for code in (a.get("detected_ex_codes") or []))
    match_counts = Counter(a.get("match_method") for a in entry_audit)
    mapped_pdf_count = sum(1 for r in current_records if (r.get("current_pdf") or {}).get("pdf_path"))
    manual_terminal_with_current_pdf = sum(
        1 for r in current_records
        if (r.get("manual_adjudication") or {}).get("terminal_manual_exclusion")
        and (r.get("current_pdf") or {}).get("pdf_path")
    )
    subset_mapped_pdf = sum(1 for r in subset_records if (r.get("current_pdf") or {}).get("pdf_path"))
    full_status = "PASS" if not conflicts and not unresolved_todo else "REVIEW_REQUIRED"
    subset_status = None
    if ids_path:
        subset_status = "PASS" if not subset_missing_ids and not subset_held and len(subset_records) == len(selected_ids) else "REVIEW_REQUIRED"

    source_manifest = {
        "phase0_version": PHASE0_VERSION,
        "generated_at_utc": started,
        "sources": [
            {"role": "canonical_bib", "path": str(bib_path), "bytes": bib_path.stat().st_size, "sha256": sha256_file(bib_path)},
            {"role": "legacy_identity_master", "path": str(legacy_path), "bytes": legacy_path.stat().st_size, "sha256": sha256_file(legacy_path)},
            {"role": "manual_adjudication_todo", "path": str(todo_path), "bytes": todo_path.stat().st_size, "sha256": sha256_file(todo_path)},
            {"role": "current_manual_pdf_map", "path": str(map_path), "bytes": map_path.stat().st_size, "sha256": sha256_file(map_path)},
        ] + ([{"role": "test_subset_ids", "path": str(ids_path), "bytes": ids_path.stat().st_size, "sha256": sha256_file(ids_path)}] if ids_path else []),
    }
    write_json(out / "phase0_sources_manifest.json", source_manifest)

    summary = {
        "phase0_version": PHASE0_VERSION,
        "generated_at_utc": started,
        "reviewer_name": args.reviewer_name,
        "full_status": full_status,
        "subset_status": subset_status,
        "selection_status": selection_status,
        "selection_mode": "ids_file" if ids_path else "full_current_bib",
        "counts": {
            "bib_entries": len(bib_entries),
            "bib_keys_unique": len({r["bib_key"] for r in bib_entries}),
            "legacy_records": len(legacy),
            "current_canonical_records": len(current_records),
            "identity_registry_rows_including_absent_legacy": len(identity_registry),
            "identity_conflicts": len(conflicts),
            "canonical_records_with_multiple_bib_aliases": len(alias_groups),
            "duplicate_bib_alias_entries": sum(max(0, int(g["alias_count"]) - 1) for g in alias_groups),
            "new_append_only_records": len(new_entries),
            "legacy_absent_from_current_bib": sum(1 for r in identity_registry if not r.get("present_in_current_bib")),
            "todo_rows": len(todo_rows),
            "manual_adjudications_with_code": sum(1 for a in adjudications if a.get("manual_ex_code_final")),
            "manual_adjudications_review_required": len(unresolved_todo),
            "manual_adjudications_review_required_raw_todo": len(raw_unresolved_todo),
            "legacy_master_pdf_final_decisions": len(legacy_pdf_final_by_id),
            "legacy_master_pdf_final_proceed": sum(1 for x in legacy_pdf_final_by_id.values() if x == "PROCEED"),
            "legacy_master_pdf_final_terminal": sum(1 for x in legacy_pdf_final_by_id.values() if x in TERMINAL_MANUAL_CODES),
            "legacy_master_pdf_final_reassess_in_pipeline": sum(1 for rid in current_ids if (clean_text(((legacy_by_id.get(rid) or {}).get("pdf_resolution") or {}).get("final_decision")) or "").upper() in PIPELINE_REASSESS_CODES),
            "api_candidates_full": len(api_candidates_full),
            "terminal_manual_exclusions_full": len(terminal_full),
            "held_for_manual_review_full": len(held_review_full),
            "current_pdf_mappings": mapped_pdf_count,
            "terminal_manual_exclusions_with_current_pdf_mapping": manual_terminal_with_current_pdf,
            "selected_records": len(selected_records),
            "selected_api_candidates": len(selected_candidates),
            "selected_terminal_manual_exclusions": len(selected_terminal),
            "selected_held_for_manual_review": len(selected_held),
            "selected_candidate_pdf_mappings": sum(1 for r in selected_candidates if (r.get("current_pdf") or {}).get("pdf_path")),
            "selected_candidate_missing_pdf_mappings": sum(1 for r in selected_candidates if not (r.get("current_pdf") or {}).get("pdf_path")),
            "test_ids_requested": len(selected_ids),
            "test_records_resolved": len(subset_records),
            "test_ids_missing": len(subset_missing_ids),
            "test_api_candidates": len(subset_candidates),
            "test_terminal_manual_exclusions": len(subset_terminal),
            "test_held_for_manual_review": len(subset_held),
            "test_current_pdf_mappings": subset_mapped_pdf,
            "test_missing_pdf_mappings": len(subset_records) - subset_mapped_pdf,
        },
        "identity_match_methods": dict(sorted(match_counts.items())),
        "manual_ex_code_counts_final": dict(sorted(ex_counts.items())),
        "manual_ex_code_counts_detected": dict(sorted(detected_ex_counts.items())),
        "subset_missing_ids": subset_missing_ids,
        "next_inputs_for_pipeline": {
            "phase1_input_selected": str(out / "phase1_api_candidates_selected.jsonl"),
            "ids_selected_phase1_candidates": str(out / "IDs_selected_phase1_candidates.txt"),
            "manual_pdf_map_selected": str(out / "phase2_manual_pdf_map_selected.csv"),
            "phase1_input_150": str(out / "phase1_api_candidates_150.jsonl") if ids_path else None,
            "ids_150_all_selected": str(out / "IDs_150_canonical.txt") if ids_path else None,
            "manual_pdf_map_150_all_selected": str(out / "phase2_manual_pdf_map_150.csv") if ids_path else None,
            "phase1_input_full_after_review": str(out / "phase1_api_candidates_full.jsonl"),
        },
    }
    write_json(out / "PHASE0_REVIEW_SUMMARY.json", summary)

    summary_rows = [{"metric": k, "value": v} for k, v in summary["counts"].items()]
    summary_rows += [
        {"metric": "full_status", "value": full_status},
        {"metric": "subset_status", "value": subset_status},
        {"metric": "selection_status", "value": selection_status},
    ]
    conflict_headers = ["bib_order", "bib_key", "title", "year", "authors", "doi", "status", "match_method", "candidate_record_ids", "candidate_details", "review_action", "review_record_id", "review_notes"]
    adjudication_headers = [
        "source_row", "source_record_id", "record_id", "identity_resolution_method", "out_of_scope_legacy_record_id", "raw_id", "title",
        "detected_ex_codes", "manual_ex_raw", "manual_ex_code_final", "terminal_manual_exclusion",
        "nonterminal_manual_restriction", "supersession_or_duplicate_targets", "review_required", "review_status",
        "review_final_ex_code", "review_notes",
    ]
    selected_review_rows = []
    for r in selected_records:
        selected_review_rows.append({
            "record_id": r["record_id"], "raw_id": r.get("raw_id"), "title": r.get("title"), "year": r.get("year"), "doi": r.get("doi"),
            "identity_status": (r.get("identity") or {}).get("identity_status"),
            "primary_bib_key": (r.get("identity") or {}).get("primary_bib_key"),
            "manual_ex_code": (r.get("manual_adjudication") or {}).get("manual_ex_code_final"),
            "manual_review_required": (r.get("manual_adjudication") or {}).get("review_required"),
            "phase1_api_candidate": r in selected_candidates,
            "current_pdf_path": (r.get("current_pdf") or {}).get("pdf_path"),
            "pdf_exists": (r.get("current_pdf") or {}).get("pdf_exists"),
            "pdf_mapping_status": (r.get("current_pdf") or {}).get("mapping_status"),
        })
    identity_registry_headers = [
        "record_id", "identity_status", "primary_bib_key", "primary_match_method", "bib_alias_keys",
        "bib_alias_match_methods", "legacy_raw_id", "legacy_record_present", "present_in_current_bib", "title", "year", "doi",
    ]
    pdf_headers = ["source_row", "source_record_id", "record_id", "identity_resolution_method", "out_of_scope_legacy_record_id", "pdf_path", "pdf_exists", "mapping_status"]
    entry_headers = ["bib_order", "bib_key", "title", "year", "doi", "status", "match_method", "record_id", "candidate_record_ids"]
    source_rows = source_manifest["sources"]
    save_workbook(out / "PHASE0_REVIEW_FULL.xlsx", [
        ("Summary", ["metric", "value"], summary_rows, None),
        ("Sources", ["role", "path", "bytes", "sha256"], source_rows, None),
        ("Identity Registry", identity_registry_headers, identity_registry, None),
        ("Bib Alias Groups", ["record_id", "title", "year", "doi", "primary_bib_key", "alias_count", "bib_alias_keys", "bib_alias_match_methods"], alias_groups, None),
        ("Bib Entry Audit", entry_headers, entry_audit, None),
        ("Identity Conflicts", conflict_headers, conflicts, {"review_action", "review_record_id", "review_notes"}),
        ("Manual Adjudications", adjudication_headers, adjudications, {"review_final_ex_code", "review_notes"}),
        ("Current PDF Map", pdf_headers, pdf_audit, None),
        ("Selected Corpus", list(selected_review_rows[0].keys()) if selected_review_rows else ["record_id"], selected_review_rows, None),
    ])
    save_workbook(out / "phase0_identity_conflicts_review.xlsx", [
        ("Identity Review", conflict_headers, conflicts, {"review_action", "review_record_id", "review_notes"}),
    ])
    save_workbook(out / "phase0_manual_adjudications_review.xlsx", [
        ("Adjudication Review", adjudication_headers, [a for a in adjudications if a.get("review_required")], {"review_final_ex_code", "review_notes"}),
    ])

    write_review_guide(out / "PHASE0_REVIEW_FULL.xlsx", force=True)
    write_review_guide(out / "phase0_identity_conflicts_review.xlsx", force=True)
    write_review_guide(out / "phase0_manual_adjudications_review.xlsx", force=True)

    next_steps = [
        "CTIpedia Phase 0 completed.",
        f"Full status: {full_status}",
        f"Selected-corpus status: {selection_status}",
        f"150 subset status: {subset_status}",
        "",
        "Configure Phase 1 with the canonical selected-corpus handoff:",
        f"PHASE1_INPUT = {out / 'phase1_api_candidates_selected.jsonl'}",
        f"IDS            = {out / 'IDs_selected_phase1_candidates.txt'}",
        f"MANUAL_MAP     = {out / 'phase2_manual_pdf_map_selected.csv'}",
        f"EXPECTED_INPUT_COUNT = {len(selected_candidates)}",
        "",
        "Do not use the legacy Phase-1 master as a new Phase-1 result.",
        "If selection_status is REVIEW_REQUIRED, resolve the Phase-0 review workbooks and rerun Phase 0.",
    ]
    (out / "NEXT_STEPS_SELECTED.txt").write_text("\n".join(next_steps) + "\n", encoding="utf-8")
    (out / "NEXT_STEPS_150.txt").write_text("\n".join(next_steps) + "\n", encoding="utf-8")

    # Hard invariants for the generic selected-corpus handoff.
    if len(selected_all_ids) != len(set(selected_all_ids)):
        raise SystemExit("Phase 0 selection failed: duplicate canonical record IDs")
    if len(selected_candidate_ids) != len(set(selected_candidate_ids)):
        raise SystemExit("Phase 0 selection failed: duplicate Phase-1 candidate IDs")
    if not set(selected_candidate_ids).issubset(set(selected_all_ids)):
        raise SystemExit("Phase 0 selection failed: candidate IDs outside selected corpus")
    if len(selected_candidates) + len(selected_terminal) + len(selected_held) != len(selected_records):
        raise SystemExit("Phase 0 selection failed: candidate/terminal/held partition mismatch")

    # Hard invariants for the requested test subset.
    if ids_path and subset_missing_ids:
        raise SystemExit(f"Phase 0 subset failed: {len(subset_missing_ids)} requested IDs could not be resolved")
    if ids_path and len(subset_records) != len(selected_ids):
        raise SystemExit("Phase 0 subset failed: selected record count differs from requested ID count")
    if ids_path and len({r['record_id'] for r in subset_records}) != len(subset_records):
        raise SystemExit("Phase 0 subset failed: duplicate canonical record IDs")

    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print(f"[phase0] review: {out / 'PHASE0_REVIEW_FULL.xlsx'}")
    print(f"[phase0] selected Phase-1 input: {out / 'phase1_api_candidates_selected.jsonl'}")


if __name__ == "__main__":
    main()
