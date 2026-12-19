#!/usr/bin/env python3
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import math
import os
import re
import shutil
import sys
import unicodedata
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Iterable

from slr_core import (
    document_basic_metadata,
    extract_document_pages_for_evidence,
    load_jsonl,
    save_json,
    save_jsonl,
    write_xlsx,
)

PROMPT_VERSION = "pdf_identity_gate_v3_2_outer_quoted_csv_preflight_verified"

DOI_RE = re.compile(r"10\.\d{4,9}/[-._;()/:A-Z0-9]+", re.I)
YEAR_RE = re.compile(r"\b(?:19|20)\d{2}\b")
ARTICLE_LIKE_TYPES = {
    "article", "journal_article", "conference_paper", "conferencepaper", "inproceedings",
    "proceedings_article", "book_chapter", "chapter", "incollection", "workshop_paper",
}

AUTO_PASS = {"PASS_HIGH", "PASS_MEDIUM"}
BLOCKED = {"REVIEW", "FAIL", "UNVERIFIABLE"}


def sha256_file(path: str | Path) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _norm_record_id(value: Any) -> str:
    return normalize_space(str(value or ""))


def _numeric_record_prefix(record_id: str) -> str:
    m = re.match(r"^(\d{3,8})(?:_|$)", record_id)
    return m.group(1) if m else ""


def _candidate_map_columns(fieldnames: list[str]) -> tuple[str | None, str | None]:
    low = {str(x).strip().lower(): str(x) for x in fieldnames if x is not None}
    rid_candidates = [
        "record_id", "recordid", "id", "record", "paper_id", "paperid",
    ]
    path_candidates = [
        "pdf_path", "pdfpath", "path", "local_path", "local_pdf_path", "filepath",
        "file_path", "pdf", "filename", "file", "resolved_pdf_path",
    ]
    rid_col = next((low[x] for x in rid_candidates if x in low), None)
    path_col = next((low[x] for x in path_candidates if x in low), None)
    return rid_col, path_col


def load_manual_map(path: str | Path | None) -> tuple[list[dict[str, str]], dict[str, Any]]:
    if not path:
        return [], {"provided": False, "rows": 0, "fieldnames": [], "record_id_column": None, "pdf_path_column": None}
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"ManualMap not found: {p}")
    rows: list[dict[str, str]] = []
    fieldnames: list[str] = []
    rid_col: str | None = None
    path_col: str | None = None
    if p.suffix.lower() in {".jsonl", ".ndjson"}:
        with p.open("r", encoding="utf-8-sig") as f:
            raw_rows = [json.loads(line) for line in f if line.strip()]
        if raw_rows:
            fieldnames = list(raw_rows[0].keys())
            rid_col, path_col = _candidate_map_columns(fieldnames)
        for obj in raw_rows:
            if rid_col and path_col:
                rid = _norm_record_id(obj.get(rid_col))
                pdf = normalize_space(str(obj.get(path_col) or ""))
                if rid:
                    rows.append({"record_id": rid, "pdf_path": pdf})
    else:
        text = p.read_text(encoding="utf-8-sig", errors="replace")

        # Do NOT trust csv.Sniffer alone here. Windows paths and quoted fields can
        # cause Sniffer to select the wrong delimiter. Try the expected delimiters
        # deterministically and accept the first one whose header actually contains
        # both a record-id column and a PDF-path column.
        parsed_objects: list[dict[str, str]] | None = None
        detected_delimiter: str | None = None
        attempts: list[dict[str, Any]] = []
        for delimiter, label in [(",", "comma"), (";", "semicolon"), ("\t", "tab"), ("|", "pipe")]:
            try:
                reader_try = csv.DictReader(io.StringIO(text), delimiter=delimiter, quotechar='"')
                fns = list(reader_try.fieldnames or [])
                rcol, pcol = _candidate_map_columns(fns)
                attempts.append({"delimiter": label, "fieldnames": fns, "recognized": bool(rcol and pcol)})
                if rcol and pcol:
                    parsed_objects = list(reader_try)
                    fieldnames = fns
                    rid_col, path_col = rcol, pcol
                    detected_delimiter = label
                    break
            except Exception as exc:
                attempts.append({"delimiter": label, "error": str(exc), "recognized": False})

        # Some Excel/PowerShell export paths serialize each complete CSV row as one
        # quoted CSV field, e.g.
        #   "record_id,""pdf_path"""
        #   "00001_slug,""D:\\Literatur\\00001.pdf"""
        # A normal DictReader correctly sees this as ONE field. Decode that outer
        # CSV layer first, then parse the recovered inner CSV normally.
        if parsed_objects is None:
            try:
                physical_lines = [line for line in text.splitlines() if line.strip()]
                inner_lines: list[str] = []
                outer_ok = bool(physical_lines)
                for physical in physical_lines:
                    decoded = next(csv.reader([physical], delimiter=",", quotechar='"'))
                    if len(decoded) != 1:
                        outer_ok = False
                        break
                    inner_lines.append(decoded[0])
                if outer_ok and inner_lines:
                    inner_text = "\n".join(inner_lines)
                    reader_try = csv.DictReader(io.StringIO(inner_text), delimiter=",", quotechar='"')
                    fns = list(reader_try.fieldnames or [])
                    rcol, pcol = _candidate_map_columns(fns)
                    attempts.append({"delimiter": "outer_quoted_csv->comma", "fieldnames": fns, "recognized": bool(rcol and pcol)})
                    if rcol and pcol:
                        parsed_objects = list(reader_try)
                        fieldnames = fns
                        rid_col, path_col = rcol, pcol
                        detected_delimiter = "outer_quoted_csv->comma"
            except Exception as exc:
                attempts.append({"delimiter": "outer_quoted_csv->comma", "error": str(exc), "recognized": False})

        # Last-resort Sniffer, but only accept it if the resulting schema is valid.
        if parsed_objects is None:
            try:
                dialect = csv.Sniffer().sniff(text[:8192], delimiters=",;\t|")
                reader_try = csv.DictReader(io.StringIO(text), dialect=dialect)
                fns = list(reader_try.fieldnames or [])
                rcol, pcol = _candidate_map_columns(fns)
                attempts.append({"delimiter": f"sniffer:{repr(dialect.delimiter)}", "fieldnames": fns, "recognized": bool(rcol and pcol)})
                if rcol and pcol:
                    parsed_objects = list(reader_try)
                    fieldnames = fns
                    rid_col, path_col = rcol, pcol
                    detected_delimiter = f"sniffer:{repr(dialect.delimiter)}"
            except Exception as exc:
                attempts.append({"delimiter": "sniffer", "error": str(exc), "recognized": False})

        if parsed_objects is None or not rid_col or not path_col:
            first_line = (text.splitlines()[0] if text.splitlines() else "")[:500]
            raise ValueError(
                f"Could not identify record-id/path columns in ManualMap {p}. "
                f"FirstLine={first_line!r}. Attempts={attempts}. "
                f"Expected record_id plus one of pdf_path/path/local_path/filepath/filename."
            )

        for obj in parsed_objects:
            rid = _norm_record_id(obj.get(rid_col))
            pdf = normalize_space(str(obj.get(path_col) or ""))
            if rid:
                rows.append({"record_id": rid, "pdf_path": pdf})
    if path and (not rid_col or not path_col):
        raise ValueError(f"ManualMap schema not recognized: {p}; columns={fieldnames}")
    return rows, {
        "provided": True,
        "path": str(p.resolve()),
        "sha256": sha256_file(p),
        "rows": len(rows),
        "fieldnames": fieldnames,
        "record_id_column": rid_col,
        "pdf_path_column": path_col,
        "delimiter": (detected_delimiter if p.suffix.lower() not in {".jsonl", ".ndjson"} else "jsonl"),
        "delimiter_attempts": (attempts if p.suffix.lower() not in {".jsonl", ".ndjson"} else []),
    }


def index_pdf_dir(pdf_dir: str | Path | None) -> dict[str, Any]:
    if not pdf_dir:
        return {"provided": False, "root": None, "pdf_count": 0, "files": [], "by_name": {}, "by_stem": {}, "by_numeric": {}}
    root = Path(pdf_dir)
    if not root.exists() or not root.is_dir():
        raise FileNotFoundError(f"PdfDir not found or not a directory: {root}")
    files = sorted((p for p in root.rglob("*.pdf") if p.is_file()), key=lambda x: str(x).lower())
    by_name: dict[str, list[Path]] = {}
    by_stem: dict[str, list[Path]] = {}
    by_numeric: dict[str, list[Path]] = {}
    for f in files:
        by_name.setdefault(f.name.casefold(), []).append(f)
        by_stem.setdefault(f.stem.casefold(), []).append(f)
        m = re.match(r"^(\d{3,8})(?:_|$)", f.stem)
        if m:
            by_numeric.setdefault(m.group(1), []).append(f)
    return {"provided": True, "root": str(root.resolve()), "pdf_count": len(files), "files": files, "by_name": by_name, "by_stem": by_stem, "by_numeric": by_numeric}


def _unique_path(paths: list[Path] | None) -> Path | None:
    vals = [p for p in (paths or []) if p.exists() and p.is_file()]
    return vals[0] if len(vals) == 1 else None


def _resolve_stale_path(raw_path: str, record_id: str, pdf_index: dict[str, Any]) -> tuple[Path | None, str]:
    if not raw_path:
        return None, ""
    p = Path(raw_path)
    if p.exists() and p.is_file():
        return p.resolve(), "existing"
    if not pdf_index.get("provided"):
        return None, ""
    # Highest-confidence rebase: exact original filename.
    by_name = pdf_index.get("by_name") or {}
    cand = _unique_path(by_name.get(p.name.casefold())) if p.name else None
    if cand:
        return cand.resolve(), "rebased_basename"
    # Next: exact stem.
    by_stem = pdf_index.get("by_stem") or {}
    cand = _unique_path(by_stem.get(p.stem.casefold())) if p.stem else None
    if cand:
        return cand.resolve(), "rebased_stem"
    # Last mapping fallback: unique numeric record prefix in PdfDir.
    num = _numeric_record_prefix(record_id)
    if num:
        cand = _unique_path((pdf_index.get("by_numeric") or {}).get(num))
        if cand:
            return cand.resolve(), "rebased_numeric_record_id"
    return None, ""


def resolve_pdf_paths(records: list[dict[str, Any]], manual_map_path: str | None, pdf_dir: str | None) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    map_rows, map_meta = load_manual_map(manual_map_path)
    pdf_index = index_pdf_dir(pdf_dir)
    master_ids = {_norm_record_id(r.get("record_id")) for r in records}

    map_by_id: dict[str, list[str]] = {}
    for row in map_rows:
        map_by_id.setdefault(row["record_id"], []).append(row.get("pdf_path") or "")

    method_counts: dict[str, int] = {}
    manual_stats = {
        "rows": len(map_rows),
        "unique_record_ids": len(map_by_id),
        "record_ids_in_master": sum(1 for rid in map_by_id if rid in master_ids),
        "record_ids_not_in_master": sum(1 for rid in map_by_id if rid not in master_ids),
        "direct_existing": 0,
        "rebased_basename": 0,
        "rebased_stem": 0,
        "rebased_numeric_record_id": 0,
        "resolved_total": 0,
        "unresolved": 0,
        "duplicate_record_ids": sum(1 for paths in map_by_id.values() if len(paths) > 1),
    }

    # Resolve each unique ManualMap ID once for a clean preflight count.
    manual_resolved: dict[str, tuple[Path | None, str, str]] = {}
    for rid, raw_paths in map_by_id.items():
        resolved: Path | None = None
        submethod = ""
        chosen_raw = ""
        for raw in raw_paths:
            rp, sm = _resolve_stale_path(raw, rid, pdf_index)
            if rp:
                resolved, submethod, chosen_raw = rp, sm, raw
                break
        manual_resolved[rid] = (resolved, submethod, chosen_raw)
        if resolved:
            manual_stats["resolved_total"] += 1
            if submethod in manual_stats:
                manual_stats[submethod] += 1
        else:
            manual_stats["unresolved"] += 1

    resolved_records: list[dict[str, Any]] = []
    unresolved_ids: list[str] = []
    for rec in records:
        rid = _norm_record_id(rec.get("record_id"))
        chosen: Path | None = None
        method = ""
        score = None

        # Priority 1: ManualMap.
        if rid in manual_resolved:
            chosen, submethod, _raw = manual_resolved[rid]
            if chosen:
                method = f"manual_map_{submethod}"
                score = 1.0

        # Priority 2: top-level pdf_path.
        if not chosen:
            rp, sm = _resolve_stale_path(str(rec.get("pdf_path") or ""), rid, pdf_index)
            if rp:
                chosen, method, score = rp, f"master_pdf_path_{sm}", rec.get("pdf_match_score")

        # Priority 3: nested local_pdf.pdf_path.
        if not chosen:
            lp = rec.get("local_pdf") or {}
            local_path = lp.get("pdf_path") if isinstance(lp, dict) else ""
            rp, sm = _resolve_stale_path(str(local_path or ""), rid, pdf_index)
            if rp:
                chosen, method, score = rp, f"local_pdf_path_{sm}", None

        # Priority 4: PdfDir unique numeric record id.
        if not chosen and pdf_index.get("provided"):
            num = _numeric_record_prefix(rid)
            cand = _unique_path((pdf_index.get("by_numeric") or {}).get(num)) if num else None
            if cand:
                chosen, method, score = cand.resolve(), "pdfdir_numeric_record_id", None

        out = {**rec}
        if chosen:
            out["pdf_path"] = str(chosen)
            out["pdf_match_method"] = method
            out["pdf_match_score"] = score
            method_counts[method] = method_counts.get(method, 0) + 1
        else:
            out["pdf_path"] = None
            out["pdf_match_method"] = "unresolved"
            out["pdf_match_score"] = None
            unresolved_ids.append(rid)
            method_counts["unresolved"] = method_counts.get("unresolved", 0) + 1
        resolved_records.append(out)

    resolved_count = len(records) - len(unresolved_ids)
    preflight = {
        "identity_gate_version": PROMPT_VERSION,
        "python_executable": sys.executable,
        "gate_script_path": str(Path(__file__).resolve()),
        "gate_script_sha256": sha256_file(Path(__file__).resolve()),
        "master_path": str(Path(records and "" or "")),
        "manual_map": map_meta,
        "manual_map_resolution": manual_stats,
        "pdf_dir": {"provided": bool(pdf_index.get("provided")), "root": pdf_index.get("root"), "pdf_count": pdf_index.get("pdf_count", 0)},
        "records": len(records),
        "resolved_records": resolved_count,
        "unresolved_records": len(unresolved_ids),
        "method_counts": method_counts,
        "priority": "ManualMap > pdf_path > local_pdf.pdf_path > PdfDir",
        "unresolved_sample": unresolved_ids[:25],
    }
    return resolved_records, preflight


def normalize_space(text: str | None) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def ascii_fold(text: str | None) -> str:
    raw = unicodedata.normalize("NFKD", text or "")
    return "".join(ch for ch in raw if not unicodedata.combining(ch))


def normalize_title(text: str | None) -> str:
    text = ascii_fold(text).lower()
    text = text.replace("&", " and ")
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return normalize_space(text)


def title_tokens(text: str | None) -> list[str]:
    stop = {"a", "an", "the", "of", "for", "and", "or", "to", "in", "on", "with", "using", "via"}
    return [t for t in normalize_title(text).split() if len(t) > 1 and t not in stop]


def token_jaccard(a: Iterable[str], b: Iterable[str]) -> float:
    sa, sb = set(a), set(b)
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / len(sa | sb)


def token_coverage(expected: Iterable[str], candidate: Iterable[str]) -> float:
    se, sc = set(expected), set(candidate)
    if not se:
        return 0.0
    return len(se & sc) / len(se)


def title_similarity(expected: str | None, candidate: str | None) -> dict[str, float]:
    en = normalize_title(expected)
    cn = normalize_title(candidate)
    if not en or not cn:
        return {"score": 0.0, "sequence": 0.0, "jaccard": 0.0, "coverage": 0.0, "exact": 0.0}
    if en == cn:
        return {"score": 1.0, "sequence": 1.0, "jaccard": 1.0, "coverage": 1.0, "exact": 1.0}
    exact = 1.0 if len(en) >= 18 and en in cn else 0.0
    seq = SequenceMatcher(None, en, cn).ratio()
    et, ct = title_tokens(en), title_tokens(cn)
    jac = token_jaccard(et, ct)
    cov = token_coverage(et, ct)
    score = 1.0 if exact else 0.45 * seq + 0.35 * cov + 0.20 * jac
    return {
        "score": round(min(1.0, score), 4),
        "sequence": round(seq, 4),
        "jaccard": round(jac, 4),
        "coverage": round(cov, 4),
        "exact": exact,
    }


def doi_norm(value: str | None) -> str | None:
    if not value:
        return None
    v = str(value).strip().lower()
    v = re.sub(r"^https?://(?:dx\.)?doi\.org/", "", v)
    v = re.sub(r"^doi\s*:\s*", "", v)
    v = v.rstrip(".,;)]}>\"")
    return v or None


def extract_dois(text: str | None) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for raw in DOI_RE.findall(text or ""):
        d = doi_norm(raw)
        if d and d not in seen:
            out.append(d)
            seen.add(d)
    return out


def author_surname(author: str) -> str:
    a = ascii_fold(author).lower().strip()
    if not a:
        return ""
    if "," in a:
        surname = a.split(",", 1)[0]
    else:
        parts = re.findall(r"[a-z][a-z'\-]+", a)
        surname = parts[-1] if parts else ""
    return re.sub(r"[^a-z0-9]", "", surname)


def expected_authors(record: dict[str, Any]) -> list[str]:
    raw = record.get("authors")
    if isinstance(raw, list):
        vals = [str(x) for x in raw]
    elif raw:
        vals = re.split(r"\s+and\s+|;|\|", str(raw), flags=re.I)
    else:
        single = record.get("author")
        vals = re.split(r"\s+and\s+|;|\|", str(single), flags=re.I) if single else []
    return [normalize_space(v) for v in vals if normalize_space(v)]


def author_overlap_score(authors: list[str], first_page_text: str) -> tuple[float, list[str]]:
    if not authors:
        return 0.0, []
    blob = re.sub(r"[^a-z0-9]", "", ascii_fold(first_page_text).lower())
    surnames = [author_surname(a) for a in authors]
    surnames = [s for s in surnames if len(s) >= 3]
    if not surnames:
        return 0.0, []
    matched = [s for s in surnames if s in blob]
    return round(len(set(matched)) / len(set(surnames)), 4), sorted(set(matched))


def pdf_metadata(path: Path) -> dict[str, Any]:
    out = {"title": "", "author": "", "subject": "", "keywords": "", "creator": "", "producer": "", "creationDate": "", "doi_candidates": []}
    if path.suffix.lower() != ".pdf":
        return out
    try:
        import fitz  # type: ignore
        with fitz.open(str(path)) as doc:
            meta = doc.metadata or {}
            for k in list(out):
                if k == "doi_candidates":
                    continue
                out[k] = normalize_space(str(meta.get(k) or ""))
        meta_blob = " ".join(str(out.get(k) or "") for k in ["title", "author", "subject", "keywords"])
        out["doi_candidates"] = extract_dois(meta_blob)
    except Exception as exc:
        out["metadata_error"] = str(exc)
    return out


def candidate_title_spans(pages: list[dict[str, Any]], metadata_title: str = "", max_lines_per_page: int = 80) -> list[dict[str, Any]]:
    candidates: list[dict[str, Any]] = []
    if normalize_space(metadata_title):
        candidates.append({"text": metadata_title, "page": 0, "source": "pdf_metadata", "position": 0})
    for page in pages:
        page_no = int(page.get("page") or 0)
        raw_lines = [normalize_space(x) for x in str(page.get("text") or "").splitlines()]
        lines = [x for x in raw_lines if 4 <= len(x) <= 240][:max_lines_per_page]
        for i in range(len(lines)):
            for width in (1, 2, 3, 4):
                if i + width > len(lines):
                    break
                text = normalize_space(" ".join(lines[i:i + width]))
                if 8 <= len(text) <= 420:
                    candidates.append({"text": text, "page": page_no, "source": "page_text", "position": i})
    return candidates


def best_title_match(expected: str, pages: list[dict[str, Any]], metadata_title: str = "") -> dict[str, Any]:
    best: dict[str, Any] = {"text": "", "page": None, "source": "", "position": None, "score": 0.0, "sequence": 0.0, "jaccard": 0.0, "coverage": 0.0, "exact": 0.0}
    for cand in candidate_title_spans(pages, metadata_title=metadata_title):
        metrics = title_similarity(expected, cand["text"])
        # Mild preference for title-page evidence; never enough to rescue a poor match.
        page_bonus = 0.012 if cand["page"] == 1 and cand["position"] is not None and int(cand["position"]) < 25 else 0.0
        adjusted = min(1.0, float(metrics["score"]) + page_bonus)
        if adjusted > float(best.get("adjusted_score") or 0.0):
            best = {**cand, **metrics, "adjusted_score": round(adjusted, 4)}
    if best.get("adjusted_score") is not None:
        best["score"] = round(float(best.get("score") or 0.0), 4)
    return best


def direct_title_occurrence(expected: str, pages: list[dict[str, Any]]) -> dict[str, Any]:
    en = normalize_title(expected)
    if not en:
        return {"found": False, "page": None, "position": None}
    for page in pages:
        pn = normalize_title(str(page.get("text") or ""))
        pos = pn.find(en)
        if pos >= 0:
            return {"found": True, "page": int(page.get("page") or 0), "position": pos}
    return {"found": False, "page": None, "position": None}


def year_match(expected_year: Any, text: str, metadata: dict[str, Any]) -> tuple[bool | None, list[str]]:
    y = str(expected_year or "").strip()
    if not y:
        return None, []
    detected = sorted(set(YEAR_RE.findall(" ".join([text[:10000], str(metadata.get("creationDate") or "")]))))
    return (y in detected), detected


def _ocr_runtime(tesseract_cmd: str | None = None) -> tuple[bool, str]:
    try:
        import pytesseract  # type: ignore
        if tesseract_cmd:
            pytesseract.pytesseract.tesseract_cmd = tesseract_cmd
        elif shutil.which("tesseract"):
            pytesseract.pytesseract.tesseract_cmd = shutil.which("tesseract") or "tesseract"
        _ = pytesseract.get_tesseract_version()
        return True, "ok"
    except Exception as exc:
        return False, str(exc)


def ocr_first_pages(path: Path, max_pages: int, dpi: int, tesseract_cmd: str | None = None) -> tuple[list[dict[str, Any]], str | None]:
    try:
        import fitz  # type: ignore
        import pytesseract  # type: ignore
        from PIL import Image  # type: ignore
    except Exception as exc:
        return [], f"ocr_dependency_missing:{exc}"
    ok, msg = _ocr_runtime(tesseract_cmd)
    if not ok:
        return [], f"tesseract_unavailable:{msg}"
    pages: list[dict[str, Any]] = []
    try:
        scale = max(1.0, float(dpi) / 72.0)
        with fitz.open(str(path)) as doc:
            for i in range(min(max_pages, len(doc))):
                pix = doc[i].get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False)
                mode = "RGB" if pix.n < 4 else "RGBA"
                image = Image.frombytes(mode, [pix.width, pix.height], pix.samples)
                text = pytesseract.image_to_string(image, lang="eng")
                pages.append({"page": i + 1, "text": text, "extractor": "ocr_tesseract"})
        return pages, None
    except Exception as exc:
        return pages, f"ocr_failed:{exc}"


def text_chars(pages: list[dict[str, Any]]) -> int:
    return sum(len(normalize_space(str(p.get("text") or ""))) for p in pages)


def record_entry_type(record: dict[str, Any]) -> str:
    return str(record.get("entry_type") or record.get("item_type") or record.get("publication_type") or "").strip().lower()


def possible_container(record: dict[str, Any], pages_total: int, title_score: float, title_direct: bool) -> bool:
    if pages_total < 120:
        return False
    typ = record_entry_type(record)
    article_like = typ in ARTICLE_LIKE_TYPES or any(x in typ for x in ["article", "conference", "chapter", "proceed"])
    return bool(article_like and not title_direct and title_score < 0.90)


def decide_identity(
    *,
    expected_title: str,
    expected_doi: str | None,
    title_match: dict[str, Any],
    title_direct: dict[str, Any],
    author_score: float,
    year_ok: bool | None,
    detected_dois: list[str],
    strong_detected_dois: list[str],
    chars: int,
    pages_total: int,
    container_flag: bool,
    extraction_error: str | None,
    ocr_attempted: bool,
    ocr_error: str | None,
) -> tuple[str, str, str, bool]:
    ts = float(title_match.get("score") or 0.0)
    direct = bool(title_direct.get("found"))
    exp_doi = doi_norm(expected_doi)
    doi_any = bool(exp_doi and exp_doi in detected_dois)
    doi_strong = bool(exp_doi and exp_doi in strong_detected_dois)
    header_doi_conflict = bool(exp_doi and strong_detected_dois and exp_doi not in strong_detected_dois)
    text_sufficient = chars >= 500

    reasons: list[str] = []
    if doi_strong:
        reasons.append("expected_doi_found_in_metadata_or_page1_header")
    elif doi_any:
        reasons.append("expected_doi_found_in_first_pages")
    if direct:
        reasons.append(f"normalized_title_occurs_on_page_{title_direct.get('page')}")
    reasons.append(f"title_similarity={ts:.3f}")
    if author_score:
        reasons.append(f"author_overlap={author_score:.3f}")
    if year_ok is True:
        reasons.append("year_matches")
    elif year_ok is False:
        reasons.append("year_not_detected")
    if header_doi_conflict:
        reasons.append("different_header_or_metadata_doi_detected")
    if container_flag:
        reasons.append("possible_container_instead_of_article_unit")
    if extraction_error:
        reasons.append(f"extract_info={extraction_error}")
    if ocr_attempted:
        reasons.append("targeted_ocr_used")
    if ocr_error:
        reasons.append(ocr_error)

    # Strong bibliographic identity anchors.
    if doi_strong and not container_flag:
        return "PASS_HIGH", ";".join(reasons), "proceed", True
    if direct and int(title_direct.get("page") or 99) <= 2 and not container_flag:
        if author_score >= 0.20 or year_ok is True or ts >= 0.94:
            return "PASS_HIGH", ";".join(reasons), "proceed", True
    if ts >= 0.93 and not container_flag and (author_score >= 0.20 or year_ok is True):
        return "PASS_HIGH", ";".join(reasons), "proceed", True

    # Medium confidence: strong title evidence, but one or more bibliographic anchors are absent.
    if not container_flag:
        if ts >= 0.90 and not header_doi_conflict:
            return "PASS_MEDIUM", ";".join(reasons), "proceed", True
        if ts >= 0.82 and author_score >= 0.34 and not header_doi_conflict:
            return "PASS_MEDIUM", ";".join(reasons), "proceed", True
        if doi_any and ts >= 0.72:
            return "PASS_MEDIUM", ";".join(reasons), "proceed", True

    # Containers and contradictory bibliographic signals are review cases, not automatic failures.
    if container_flag:
        return "REVIEW", ";".join(reasons), "manual_check_container_or_split_child", False
    if header_doi_conflict and ts >= 0.70:
        return "REVIEW", ";".join(reasons), "manual_check_conflicting_bibliographic_signals", False
    if 0.65 <= ts < 0.90:
        return "REVIEW", ";".join(reasons), "manual_check_identity", False
    if ts >= 0.55 and author_score >= 0.20:
        return "REVIEW", ";".join(reasons), "manual_check_identity", False

    # Distinguish a readable wrong document from an unreadable/unprovable document.
    # A conflicting DOI from PDF metadata / the first-page header is strong negative
    # identity evidence when the expected title is also weak.
    if header_doi_conflict and ts < 0.65 and chars >= 150 and author_score < 0.20:
        return "FAIL", ";".join(reasons), "remap_pdf", False
    if text_sufficient:
        if ts < 0.55 and not doi_any and author_score < 0.20:
            return "FAIL", ";".join(reasons), "remap_pdf", False
        return "REVIEW", ";".join(reasons), "manual_check_identity", False

    # Low/no text after the targeted OCR attempt is not proof of a wrong assignment.
    return "UNVERIFIABLE", ";".join(reasons), "manual_check_or_repair_identity_evidence", False


def audit_one(record: dict[str, Any], args: argparse.Namespace) -> dict[str, Any]:
    path_raw = record.get("pdf_path")
    base = {
        "record_id": record.get("record_id"),
        "expected_title": record.get("title"),
        "expected_doi": record.get("doi"),
        "expected_year": record.get("year"),
        "expected_authors": expected_authors(record),
        "pdf_path": path_raw,
        "pdf_link_method": record.get("pdf_match_method"),
        "pdf_link_score": record.get("pdf_match_score"),
    }
    if not path_raw:
        return {**base, "identity_status": "UNVERIFIABLE", "identity_reason": "missing_pdf_path", "recommended_action": "remap_or_locate_pdf", "identity_final_ready": False}
    path = Path(str(path_raw))
    if not path.exists():
        return {**base, "identity_status": "UNVERIFIABLE", "identity_reason": "pdf_path_not_found", "recommended_action": "remap_or_locate_pdf", "identity_final_ready": False}
    if path.suffix.lower() != ".pdf":
        return {**base, "identity_status": "UNVERIFIABLE", "identity_reason": f"not_pdf:{path.suffix.lower()}", "recommended_action": "manual_check_non_pdf_document", "identity_final_ready": False}

    meta = document_basic_metadata(path, backend="auto")
    pmeta = pdf_metadata(path)
    pages, backend, extraction_error = extract_document_pages_for_evidence(
        path,
        max_pages_to_scan=args.max_pages,
        backend="auto",
        min_chars=1,
        min_english_ratio=0.0,
    )
    normal_pages = pages
    normal_chars = text_chars(normal_pages)
    normal_best = best_title_match(str(record.get("title") or ""), normal_pages, metadata_title=str(pmeta.get("title") or ""))
    normal_direct = direct_title_occurrence(str(record.get("title") or ""), normal_pages)

    ocr_attempted = False
    ocr_error: str | None = None
    ocr_pages: list[dict[str, Any]] = []
    # OCR only when native extraction does not already establish the title.
    # This keeps a full-corpus identity recheck cheap while still rescuing image-only/broken text layers.
    need_ocr = bool(
        args.ocr_if_needed
        and not normal_direct.get("found")
        and (
            normal_chars < args.ocr_trigger_chars
            or float(normal_best.get("score") or 0.0) < args.ocr_trigger_title_similarity
        )
    )
    if need_ocr:
        ocr_attempted = True
        ocr_pages, ocr_error = ocr_first_pages(path, args.ocr_max_pages, args.ocr_dpi, args.tesseract_cmd)

    # Choose the extraction that gives stronger title evidence, then richer text.
    chosen_pages = normal_pages
    identity_source = backend or "none"
    best = normal_best
    direct = normal_direct
    if ocr_pages:
        ocr_best = best_title_match(str(record.get("title") or ""), ocr_pages, metadata_title=str(pmeta.get("title") or ""))
        ocr_direct = direct_title_occurrence(str(record.get("title") or ""), ocr_pages)
        normal_rank = (1 if normal_direct.get("found") else 0, float(normal_best.get("score") or 0.0), normal_chars)
        ocr_rank = (1 if ocr_direct.get("found") else 0, float(ocr_best.get("score") or 0.0), text_chars(ocr_pages))
        if ocr_rank > normal_rank:
            chosen_pages = ocr_pages
            identity_source = "ocr_tesseract"
            best = ocr_best
            direct = ocr_direct

    chars = text_chars(chosen_pages)
    first_page_text = str(next((p.get("text") for p in chosen_pages if int(p.get("page") or 0) == 1), "") or "")
    first_pages_text = "\n".join(str(p.get("text") or "") for p in chosen_pages)

    authors = expected_authors(record)
    author_score, matched_surnames = author_overlap_score(authors, first_page_text)
    ymatch, detected_years = year_match(record.get("year"), first_page_text, pmeta)

    detected_dois = extract_dois(" ".join([first_pages_text, str(pmeta.get("title") or ""), str(pmeta.get("subject") or ""), str(pmeta.get("keywords") or "")]))
    strong_dois = extract_dois(" ".join([
        first_page_text[:5000],
        str(pmeta.get("title") or ""), str(pmeta.get("subject") or ""), str(pmeta.get("keywords") or "")
    ]))
    for d in pmeta.get("doi_candidates") or []:
        if d not in strong_dois:
            strong_dois.append(d)
        if d not in detected_dois:
            detected_dois.append(d)

    pages_total = int(meta.get("pages_total") or 0)
    container_flag = possible_container(record, pages_total, float(best.get("score") or 0.0), bool(direct.get("found")))
    status, reason, action, ready = decide_identity(
        expected_title=str(record.get("title") or ""),
        expected_doi=record.get("doi"),
        title_match=best,
        title_direct=direct,
        author_score=author_score,
        year_ok=ymatch,
        detected_dois=detected_dois,
        strong_detected_dois=strong_dois,
        chars=chars,
        pages_total=pages_total,
        container_flag=container_flag,
        extraction_error=extraction_error,
        ocr_attempted=ocr_attempted,
        ocr_error=ocr_error,
    )

    detected_title = normalize_space(str(best.get("text") or ""))
    return {
        **base,
        "pdf_exists": True,
        "pages_total": pages_total,
        "size_mb": meta.get("size_mb"),
        "pdf_metadata_title": pmeta.get("title"),
        "pdf_metadata_author": pmeta.get("author"),
        "detected_title": detected_title,
        "detected_title_page": best.get("page"),
        "detected_title_source": best.get("source"),
        "title_similarity": round(float(best.get("score") or 0.0), 4),
        "title_sequence_similarity": round(float(best.get("sequence") or 0.0), 4),
        "title_token_jaccard": round(float(best.get("jaccard") or 0.0), 4),
        "title_token_coverage": round(float(best.get("coverage") or 0.0), 4),
        "title_direct_match": bool(direct.get("found")),
        "title_direct_match_page": direct.get("page"),
        "detected_dois": detected_dois,
        "strong_detected_dois": strong_dois,
        "doi_match": bool(doi_norm(record.get("doi")) and doi_norm(record.get("doi")) in detected_dois),
        "doi_strong_match": bool(doi_norm(record.get("doi")) and doi_norm(record.get("doi")) in strong_dois),
        "author_similarity": author_score,
        "matched_author_surnames": matched_surnames,
        "detected_years": detected_years,
        "year_match": ymatch,
        "identity_source": identity_source,
        "pages_checked": len(chosen_pages),
        "identity_text_chars": chars,
        "ocr_attempted": ocr_attempted,
        "ocr_error": ocr_error,
        "document_scope": "possible_container" if container_flag else "document_unit_plausible",
        "identity_status": status,
        "identity_reason": reason,
        "recommended_action": action,
        "identity_final_ready": bool(ready),
        "review_decision": "",
        "review_notes": "",
    }


def xlsx_columns() -> list[tuple[str, str]]:
    cols = [
        "record_id", "expected_title", "pdf_path", "pdf_link_method", "pdf_link_score",
        "detected_title", "detected_title_page", "detected_title_source", "title_similarity",
        "title_direct_match", "title_direct_match_page", "expected_doi", "detected_dois",
        "strong_detected_dois", "doi_match", "doi_strong_match", "expected_authors",
        "matched_author_surnames", "author_similarity", "expected_year", "detected_years", "year_match",
        "pdf_metadata_title", "pdf_metadata_author", "pages_total", "size_mb", "pages_checked",
        "identity_text_chars", "identity_source", "ocr_attempted", "ocr_error", "document_scope",
        "identity_status", "identity_reason", "recommended_action", "identity_final_ready",
        "review_decision", "review_notes",
    ]
    return [(c, c) for c in cols]


def merge_identity_into_records(records: list[dict[str, Any]], audit: list[dict[str, Any]]) -> list[dict[str, Any]]:
    amap = {str(x.get("record_id")): x for x in audit}
    out: list[dict[str, Any]] = []
    for r in records:
        rid = str(r.get("record_id"))
        a = amap.get(rid) or {}
        merged = {**r}
        merged["pdf_identity"] = {
            k: a.get(k)
            for k in [
                "identity_status", "identity_reason", "recommended_action", "identity_final_ready",
                "title_similarity", "title_direct_match", "doi_match", "doi_strong_match",
                "author_similarity", "year_match", "detected_title", "detected_dois",
                "identity_source", "pages_checked", "ocr_attempted", "document_scope",
            ]
        }
        out.append(merged)
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description="Conservative PDF-to-record identity gate before CTIpedia full-text processing.")
    ap.add_argument("--master-jsonl", required=True, help="JSONL master containing record_id/title and ideally pdf_path.")
    ap.add_argument("--output-dir", "-o", required=True)
    ap.add_argument("--pdf-dir", help="Optional: link PDFs first when master has no pdf_path.")
    ap.add_argument("--manual-map", help="Optional record_id,pdf_path CSV/JSONL used only for linking; not identity proof.")
    ap.add_argument("--max-pages", type=int, default=3, help="Maximum normally extracted pages for identity evidence.")
    ap.add_argument("--ocr-max-pages", type=int, default=3, help="Maximum OCR pages when identity cannot be established from text.")
    ap.add_argument("--ocr-dpi", type=int, default=180)
    ap.add_argument("--ocr-trigger-chars", type=int, default=700)
    ap.add_argument("--ocr-trigger-title-similarity", type=float, default=0.50)
    ap.add_argument("--tesseract-cmd")
    ap.add_argument("--no-ocr", dest="ocr_if_needed", action="store_false")
    ap.add_argument("--preflight-only", action="store_true", help="Resolve paths, verify script/hash, report ManualMap/PdfDir counts, then exit.")
    ap.set_defaults(ocr_if_needed=True)
    args = ap.parse_args()

    outdir = Path(args.output_dir)
    outdir.mkdir(parents=True, exist_ok=True)
    master_path = Path(args.master_jsonl)
    records = load_jsonl(master_path)
    records, preflight = resolve_pdf_paths(records, args.manual_map, args.pdf_dir)
    preflight["master_path"] = str(master_path.resolve())
    preflight["master_sha256"] = sha256_file(master_path)
    save_json(outdir / "phase0_pdf_identity_preflight.json", preflight)
    write_xlsx([
        {"metric": "identity_gate_version", "value": preflight.get("identity_gate_version")},
        {"metric": "gate_script_path", "value": preflight.get("gate_script_path")},
        {"metric": "gate_script_sha256", "value": preflight.get("gate_script_sha256")},
        {"metric": "python_executable", "value": preflight.get("python_executable")},
        {"metric": "master_path", "value": preflight.get("master_path")},
        {"metric": "manual_map_path", "value": (preflight.get("manual_map") or {}).get("path")},
        {"metric": "manual_map_delimiter", "value": (preflight.get("manual_map") or {}).get("delimiter")},
        {"metric": "manual_map_record_id_column", "value": (preflight.get("manual_map") or {}).get("record_id_column")},
        {"metric": "manual_map_pdf_path_column", "value": (preflight.get("manual_map") or {}).get("pdf_path_column")},
        {"metric": "manual_map_rows", "value": (preflight.get("manual_map_resolution") or {}).get("rows")},
        {"metric": "manual_map_unique_record_ids", "value": (preflight.get("manual_map_resolution") or {}).get("unique_record_ids")},
        {"metric": "manual_map_resolved_total", "value": (preflight.get("manual_map_resolution") or {}).get("resolved_total")},
        {"metric": "manual_map_unresolved", "value": (preflight.get("manual_map_resolution") or {}).get("unresolved")},
        {"metric": "pdf_dir", "value": (preflight.get("pdf_dir") or {}).get("root")},
        {"metric": "pdf_dir_pdf_count", "value": (preflight.get("pdf_dir") or {}).get("pdf_count")},
        {"metric": "master_records", "value": preflight.get("records")},
        {"metric": "resolved_records", "value": preflight.get("resolved_records")},
        {"metric": "unresolved_records", "value": preflight.get("unresolved_records")},
    ], outdir / "phase0_pdf_identity_preflight.xlsx", [("metric", "metric"), ("value", "value")], sheet_name="preflight")
    print("\n=== CTIpedia PDF IDENTITY PREFLIGHT ===", flush=True)
    print(json.dumps(preflight, ensure_ascii=False, indent=2), flush=True)

    mm = preflight.get("manual_map_resolution") or {}
    if args.manual_map and int(mm.get("rows") or 0) == 0:
        raise SystemExit("FATAL: ManualMap was supplied but 0 mapping rows were read.")
    if args.manual_map and int(mm.get("resolved_total") or 0) == 0:
        raise SystemExit("FATAL: ManualMap was supplied but 0 mapped PDFs could be resolved. Check ManualMap columns/paths and PdfDir.")
    if args.pdf_dir and int((preflight.get("pdf_dir") or {}).get("pdf_count") or 0) == 0:
        raise SystemExit("FATAL: PdfDir was supplied but contains 0 PDFs recursively.")
    if int(preflight.get("resolved_records") or 0) == 0:
        raise SystemExit("FATAL: 0 master records resolved to PDFs; identity gate will not run.")
    if args.preflight_only:
        print("PREFLIGHT_ONLY: no identity extraction performed.", flush=True)
        return

    audit: list[dict[str, Any]] = []
    for i, rec in enumerate(records, start=1):
        row = audit_one(rec, args)
        audit.append(row)
        if i % 100 == 0:
            print(f"[identity] processed {i}/{len(records)}", flush=True)

    merged = merge_identity_into_records(records, audit)
    ready_ids = {str(a.get("record_id")) for a in audit if a.get("identity_status") in AUTO_PASS}
    ready_master = [r for r in merged if str(r.get("record_id")) in ready_ids]
    blocked_master = [r for r in merged if str(r.get("record_id")) not in ready_ids]
    review_rows = [a for a in audit if a.get("identity_status") in BLOCKED]
    fail_rows = [a for a in audit if a.get("identity_status") == "FAIL"]

    save_jsonl(outdir / "phase0_pdf_identity_audit.jsonl", audit)
    save_jsonl(outdir / "phase0_pdf_identity_master.jsonl", merged)
    save_jsonl(outdir / "phase0_pdf_identity_pipeline_ready.jsonl", ready_master)
    save_jsonl(outdir / "phase0_pdf_identity_blocked.jsonl", blocked_master)
    save_jsonl(outdir / "phase0_pdf_identity_review.jsonl", review_rows)
    save_jsonl(outdir / "phase0_pdf_identity_fail.jsonl", fail_rows)

    write_xlsx(audit, outdir / "phase0_pdf_identity_audit.xlsx", xlsx_columns(), sheet_name="identity_audit")
    write_xlsx(review_rows, outdir / "phase0_pdf_identity_review.xlsx", xlsx_columns(), sheet_name="identity_review")

    counts: dict[str, int] = {}
    for a in audit:
        status = str(a.get("identity_status") or "UNKNOWN")
        counts[status] = counts.get(status, 0) + 1
    summary = {
        "records": len(records),
        "counts": counts,
        "pipeline_ready": len(ready_master),
        "blocked": len(blocked_master),
        "ocr_enabled": bool(args.ocr_if_needed),
        "max_pages": args.max_pages,
        "ocr_max_pages": args.ocr_max_pages,
        "identity_gate_version": PROMPT_VERSION,
        "resolved_records_preflight": preflight.get("resolved_records"),
        "unresolved_records_preflight": preflight.get("unresolved_records"),
        "manual_map_resolved_preflight": (preflight.get("manual_map_resolution") or {}).get("resolved_total"),
        "pdf_dir_pdf_count_preflight": (preflight.get("pdf_dir") or {}).get("pdf_count"),
        "gate_script_path": preflight.get("gate_script_path"),
        "gate_script_sha256": preflight.get("gate_script_sha256"),
        "note": "FAIL is a PDF mapping failure, not an EX exclusion code. EX9 remains reserved for a record whose correct full text cannot be obtained.",
    }
    save_json(outdir / "phase0_pdf_identity_summary.json", summary)
    write_xlsx([
        {"status": k, "count": v} for k, v in sorted(counts.items())
    ] + [{"status": "PIPELINE_READY", "count": len(ready_master)}, {"status": "BLOCKED", "count": len(blocked_master)}],
        outdir / "phase0_pdf_identity_summary.xlsx", [("status", "status"), ("count", "count")], sheet_name="summary")

    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if review_rows:
        print(f"Manual identity review required for {len(review_rows)} records: {outdir / 'phase0_pdf_identity_review.xlsx'}")
    print(f"Pipeline-ready identity-passed master: {outdir / 'phase0_pdf_identity_pipeline_ready.jsonl'}")


if __name__ == "__main__":
    main()
