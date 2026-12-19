#!/usr/bin/env python3
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator

from openpyxl import Workbook, load_workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.formatting.rule import FormulaRule
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from review_guides import write_review_guide

# Excel's hard cell limit is 32,767 characters. Values are never silently
# truncated: long strings and nested values are emitted losslessly in companion
# long-form sheets, split into bounded chunks.
MAX_CELL = 30_000
BUNDLE_VERSION = "ctipedia_pipeline_review_v6_lossless_json_bounded_xlsx"
# S500 step 35 (18.11.2026): the long form of 186 records came to roughly 9 million rows; one sheet alone
# (RQ2 master) above Excel's 1,048,576 rows, and openpyxl kept every cell in memory, so the step ran for hours.
# A long form above this many rows is not written to the XLSX; it stays complete in the JSON bundle, and the
# XLSX gets a note sheet in its place.
LONG_SHEET_MAX_ROWS = int(os.environ.get("CTIPEDIA_BUNDLE_LONG_SHEET_MAX_ROWS") or 100_000)


class _LongSink:
    """Long-form rows up to the limit; beyond it the rows are only counted (memory stays bounded)."""

    def __init__(self, limit: int) -> None:
        self.limit, self.rows, self.count = limit, [], 0

    def append(self, row: dict[str, Any]) -> None:
        self.count += 1
        if self.count <= self.limit:
            self.rows.append(row)
        elif self.rows:
            self.rows = []

    @property
    def overflow(self) -> bool:
        return self.count > self.limit

    def __len__(self) -> int:
        return self.count


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _parse_jsonl_line(line: str, line_no: int) -> dict[str, Any]:
    try:
        obj = json.loads(line)
    except Exception as exc:
        return {"_parse_error": str(exc), "_line_no": line_no, "_raw": line.rstrip("\n")}
    return obj if isinstance(obj, dict) else {"value": obj, "_line_no": line_no}


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8-sig", errors="replace") as f:
        for line_no, line in enumerate(f, 1):
            if not line.strip():
                continue
            rows.append(_parse_jsonl_line(line, line_no))
    return rows


def iter_jsonl_located(path: Path) -> Iterator[tuple[int, int, dict[str, Any]]]:
    """(position, line number, row) for every row of read_jsonl, in the same text mode.

    28.11.2026 (full run): the bundle no longer holds the record sources (~6 GB of JSONL, far more as objects); it
    remembers where each row is and reads it again when the record is written (seek to the position of the same
    text-mode reader, so BOM, decoding and line ends behave exactly as in read_jsonl)."""
    with path.open("r", encoding="utf-8-sig", errors="replace") as f:
        line_no = 0
        while True:
            pos = f.tell()
            line = f.readline()
            if not line:
                return
            line_no += 1
            if line.strip():
                yield pos, line_no, _parse_jsonl_line(line, line_no)


class _RowReader:
    """Reads single JSONL rows back by position; one open handle per file."""

    def __init__(self) -> None:
        self._handles: dict[str, Any] = {}

    def get(self, path: Path, pos: int, line_no: int) -> dict[str, Any]:
        key = str(path)
        f = self._handles.get(key)
        if f is None:
            f = self._handles[key] = path.open("r", encoding="utf-8-sig", errors="replace")
        f.seek(pos)
        return _parse_jsonl_line(f.readline(), line_no)

    def close(self) -> None:
        for f in self._handles.values():
            f.close()
        self._handles.clear()


def _is_jsonl(source: dict[str, Any]) -> bool:
    path = Path(source["path"])
    return (source.get("kind") or path.suffix.lower().lstrip(".")) == "jsonl"


def _source_rows(source: dict[str, Any], memory_rows: list[dict[str, Any]] | None) -> Iterable[dict[str, Any]]:
    """The rows of a source as load_source returns them: from memory, or read again from the JSONL file."""
    if memory_rows is not None:
        return memory_rows
    path = Path(source["path"])
    return (row for _, _, row in iter_jsonl_located(path)) if path.exists() else []


def _dumps(value: Any, level: int) -> str:
    """json.dump(..., indent=2) of a value that sits `level` levels deep in the bundle."""
    text = json.dumps(value, ensure_ascii=False, indent=2, default=str)
    return text.replace("\n", "\n" + "  " * level) if level else text


def read_csv(path: Path) -> list[dict[str, Any]]:
    with path.open("r", encoding="utf-8-sig", errors="replace", newline="") as f:
        return list(csv.DictReader(f))


def read_review_xlsx(path: Path) -> list[dict[str, Any]]:
    """Rows of the review_decisions sheet, read in one pass.

    S500 step 35 (18.11.2026): ws.cell(r, c) on a read-only sheet parses the sheet from the top on every call, so
    reading N rows cost N^2; with the S500 review workbooks (thousands of decision rows) the step ran for hours
    at full CPU and ~100 MB memory. The workbook is also closed again (Windows keeps an open file locked)."""
    wb = load_workbook(path, data_only=True, read_only=True)
    try:
        if "review_decisions" not in wb.sheetnames:
            return []
        it = wb["review_decisions"].iter_rows(values_only=True)
        first = next(it, None)
        if first is None:
            return []
        headers = [str(v or f"col_{c}") for c, v in enumerate(first, 1)]
        rows: list[dict[str, Any]] = []
        for values in it:
            values = tuple(values) + (None,) * (len(headers) - len(values))
            obj = {headers[c]: values[c] for c in range(len(headers))}
            if any(v not in {None, ""} for v in obj.values()):
                rows.append(obj)
        return rows
    finally:
        wb.close()


def load_source(source: dict[str, Any]) -> list[dict[str, Any]]:
    path = Path(source["path"])
    if not path.exists():
        return []
    kind = source.get("kind") or path.suffix.lower().lstrip(".")
    if kind == "jsonl":
        return read_jsonl(path)
    if kind == "json":
        obj = json.loads(path.read_text(encoding="utf-8-sig", errors="replace"))
        return obj if isinstance(obj, list) else [obj]
    if kind == "csv":
        return read_csv(path)
    if kind in {"review_xlsx", "xlsx"}:
        return read_review_xlsx(path)
    return []


def safe_sheet_name(name: str, used: set[str]) -> str:
    base = re.sub(r"[\\/*?:\[\]]", "_", name).strip() or "Sheet"
    base = base[:31]
    candidate = base
    idx = 2
    while candidate in used:
        suffix = f"_{idx}"
        candidate = base[: 31 - len(suffix)] + suffix
        idx += 1
    used.add(candidate)
    return candidate


def _scalar(value: Any) -> bool:
    return value is None or isinstance(value, (str, int, float, bool))


def _chunk_text(value: Any) -> list[str]:
    text = "" if value is None else str(value)
    if not text:
        return [""]
    return [text[i:i + MAX_CELL] for i in range(0, len(text), MAX_CELL)]


def _nested_size(value: Any) -> int:
    if isinstance(value, (list, dict)):
        return len(value)
    return 0


def _walk_long(
    value: Any, *, source: str, record_id: str, title: str, path: str,
    output: list[dict[str, Any]], instance_id: str = "",
) -> None:
    if isinstance(value, dict):
        local_id = instance_id or str(
            value.get("definition_instance_id") or value.get("process_instance_id")
            or value.get("field_evolution_instance_id") or value.get("bridge_id")
            or value.get("instance_id") or value.get("id") or ""
        )
        if not value:
            output.append({"source": source, "record_id": record_id, "title": title, "instance_id": local_id, "path": path, "value_type": "empty_object", "chunk_index": 1, "chunk_count": 1, "value": "{}"})
        for key, child in value.items():
            _walk_long(child, source=source, record_id=record_id, title=title, path=f"{path}.{key}" if path else str(key), output=output, instance_id=local_id)
        return
    if isinstance(value, list):
        if not value:
            output.append({"source": source, "record_id": record_id, "title": title, "instance_id": instance_id, "path": path, "value_type": "empty_list", "chunk_index": 1, "chunk_count": 1, "value": "[]"})
        for idx, child in enumerate(value):
            _walk_long(child, source=source, record_id=record_id, title=title, path=f"{path}[{idx}]", output=output, instance_id=instance_id)
        return
    chunks = _chunk_text(value)
    for idx, chunk in enumerate(chunks, 1):
        output.append({
            "source": source, "record_id": record_id, "title": title,
            "instance_id": instance_id, "path": path,
            "value_type": type(value).__name__, "chunk_index": idx,
            "chunk_count": len(chunks), "value": chunk,
        })


def project_source_rows(source_name: str, rows: list[dict[str, Any]], limit: int | None = None) -> tuple[list[dict[str, Any]], _LongSink]:
    summaries: list[dict[str, Any]] = []
    long_rows = _LongSink(LONG_SHEET_MAX_ROWS if limit is None else limit)
    for row_no, row in enumerate(rows, 1):
        rid = str(row.get("record_id") or "")
        title = str(row.get("title") or "")
        summary: dict[str, Any] = {"_source_row": row_no}
        for key, value in row.items():
            if _scalar(value):
                text = "" if value is None else str(value)
                if isinstance(value, str) and len(text) > MAX_CELL:
                    summary[key] = f"[LONG_VALUE: see {source_name}_Long; {len(text)} chars]"
                    _walk_long(value, source=source_name, record_id=rid, title=title, path=key, output=long_rows)
                else:
                    summary[key] = value
            else:
                summary[f"{key}__type"] = type(value).__name__
                summary[f"{key}__count"] = _nested_size(value)
                summary[f"{key}__longform"] = f"[SEE {source_name}_Long]"
                _walk_long(value, source=source_name, record_id=rid, title=title, path=key, output=long_rows)
        summaries.append(summary)
    return summaries, long_rows


def write_table_sheet(
    wb: Workbook, name: str, rows: list[dict[str, Any]], used: set[str],
    source_path: str | None = None,
) -> str:
    """One table sheet in a write-only workbook (28.11.2026, full run: the normal workbook kept every cell of every
    sheet in memory). Same cells, styles, widths, filter and formatting as the former in-memory sheet."""
    sheet_name = safe_sheet_name(name, used)
    ws = wb.create_sheet(sheet_name)
    start_row = 3 if source_path else 1
    ws.freeze_panes = f"A{start_row + 1}"
    preferred = ["record_id", "title", "instance_id", "path", "step_id", "pipeline_continue", "pipeline_stop_reason", "source", "status"]
    all_keys = {k for row in rows for k in row}
    keys = [k for k in preferred if k in all_keys] + sorted(all_keys - set(preferred))
    # A write-only sheet has no <dimension> unless told; readers that open the workbook read-only (max_row) need it.
    last_row = start_row + len(rows) if rows else start_row
    last_col = max(len(keys) if rows else 1, 2 if source_path else 1)
    ws.calculate_dimension = lambda ref=f"A1:{get_column_letter(last_col)}{last_row}": ref
    if rows:
        # column widths and the filter belong to the sheet head/tail; widths must be set before the first row
        for idx, key in enumerate(keys, 1):
            width = 16
            if key in {"record_id", "step_id", "status", "source", "path"}:
                width = 28
            elif key == "title":
                width = 50
            elif any(x in key.lower() for x in ["reason", "notes", "rationale", "evidence", "claim", "value"]):
                width = 45
            ws.column_dimensions[get_column_letter(idx)].width = min(width, 55)
        ws.auto_filter.ref = f"A{start_row}:{get_column_letter(len(keys))}{start_row + len(rows)}"
        if "pipeline_continue" in keys:
            col = get_column_letter(keys.index("pipeline_continue") + 1)
            rng = f"{col}{start_row + 1}:{col}{start_row + len(rows)}"
            ws.conditional_formatting.add(rng, FormulaRule(formula=[f"{col}{start_row + 1}=FALSE"], fill=PatternFill("solid", fgColor="F4CCCC")))
    if source_path:
        ws.append(["source_path", source_path])
        ws.append([])
    if not rows:
        ws.append(["No rows"])
        return sheet_name
    head_font, head_fill = Font(bold=True, color="FFFFFF"), PatternFill("solid", fgColor="1F4E78")
    wrap = Alignment(wrap_text=True, vertical="top")
    header = []
    for key in keys:
        cell = WriteOnlyCell(ws, value=key)
        cell.font, cell.fill, cell.alignment = head_font, head_fill, wrap
        header.append(cell)
    ws.append(header)
    for row in rows:
        out = []
        for key in keys:
            value = row.get(key)
            if isinstance(value, (dict, list)):
                raise ValueError(f"nested value reached XLSX writer for {name}.{key}; project it to long form")
            if isinstance(value, str) and len(value) > MAX_CELL:
                raise ValueError(f"oversized value reached XLSX writer for {name}.{key}: {len(value)} chars")
            cell = WriteOnlyCell(ws, value=value)
            cell.alignment = wrap
            out.append(cell)
        ws.append(out)
    return sheet_name


def _load_hash_cache(path: Path) -> dict[str, str]:
    if not path.exists():
        return {}
    try:
        obj = json.loads(path.read_text(encoding="utf-8-sig"))
        return {str(k): str(v) for k, v in obj.items()}
    except Exception:
        return {}


def _sha256_cached(path: Path, cache: dict[str, str]) -> tuple[str, bool]:
    stat = path.stat()
    key = f"{path.resolve()}|{stat.st_size}|{stat.st_mtime_ns}"
    if key in cache:
        return cache[key], True
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    digest = h.hexdigest()
    cache[key] = digest
    return digest, False


def main() -> None:
    ap = argparse.ArgumentParser(description="Build a lossless CTIpedia audit JSON and long-form multi-sheet XLSX.")
    ap.add_argument("--run-dir", required=True)
    ap.add_argument("--state-dir", required=True)
    ap.add_argument("--sources-manifest", required=True)
    ap.add_argument("--output-json", required=True)
    ap.add_argument("--output-xlsx", required=True)
    ap.add_argument("--reviewer-name", default="")
    ap.add_argument("--hash-cache")
    ap.add_argument("--max-hash-mb", type=float, default=512.0)
    args = ap.parse_args()

    run_dir = Path(args.run_dir).resolve()
    state_dir = Path(args.state_dir).resolve()
    manifest = json.loads(Path(args.sources_manifest).read_text(encoding="utf-8-sig"))
    sources: list[dict[str, Any]] = manifest.get("sources") or []

    steps: list[dict[str, Any]] = []
    step_dir = state_dir / "steps"
    if step_dir.exists():
        for p in sorted(step_dir.glob("*.json")):
            try:
                obj = json.loads(p.read_text(encoding="utf-8-sig"))
                obj["_snapshot_file"] = str(p)
                steps.append(obj)
            except Exception as exc:
                steps.append({"step_id": p.stem, "status": "snapshot_parse_error", "error": str(exc), "_snapshot_file": str(p)})

    hash_cache_path = Path(args.hash_cache) if args.hash_cache else state_dir / "artifact_fingerprint_cache_bundle.json"
    hash_cache = _load_hash_cache(hash_cache_path)
    files: list[dict[str, Any]] = []
    hash_hits = 0
    for p in sorted(run_dir.rglob("*")):
        if not p.is_file():
            continue
        stat = p.stat()
        info: dict[str, Any] = {
            "relative_path": str(p.relative_to(run_dir)), "absolute_path": str(p),
            "bytes": stat.st_size,
            "modified_utc": datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat(),
        }
        if stat.st_size <= args.max_hash_mb * 1024 * 1024:
            try:
                info["sha256"], hit = _sha256_cached(p, hash_cache)
                hash_hits += int(hit)
                info["sha256_cache_hit"] = hit
            except Exception as exc:
                info["sha256_error"] = str(exc)
        else:
            info["sha256_status"] = f"skipped_over_{args.max_hash_mb:g}_mb"
        if p.suffix.lower() == ".jsonl":
            try:
                info["jsonl_rows"] = sum(1 for line in p.open("r", encoding="utf-8-sig", errors="replace") if line.strip())
            except Exception:
                pass
        files.append(info)
    hash_cache_path.parent.mkdir(parents=True, exist_ok=True)
    hash_cache_path.write_text(json.dumps(hash_cache, ensure_ascii=False, indent=2), encoding="utf-8")

    # 28.11.2026 (full run): record sources are not held. JSONL rows are read once to index them (record IDs,
    # titles, position of every row), written into the JSON record by record from their position, and read once
    # more for the workbook. Only small sources (CSV, JSON, review workbooks) stay in memory. Output unchanged.
    source_payload: dict[str, tuple[dict[str, Any], tuple[dict[str, Any], list[dict[str, Any]] | None] | None]] = {}
    review_decisions: list[dict[str, Any]] = []
    record_index: dict[str, dict[str, Any]] = {}  # rid -> {"title": value, <source name>: row locator}, in insertion order
    source_summaries: list[dict[str, Any]] = []
    loaded_sources: list[tuple[dict[str, Any], str, list[dict[str, Any]] | None]] = []  # rows None = read from the file
    source_record_sets: dict[str, set[str]] = {}

    for source in sources:
        name = str(source.get("name") or Path(source["path"]).stem)
        path = Path(source["path"])
        # a JSONL source that appears neither in the JSON, the workbook nor the records is only counted
        # (Fulltext_Chunks ~0.7 GB, Semantic_Candidates ~3 GB); read_jsonl counts every non-empty line too
        count_only = (_is_jsonl(source) and not source.get("include_in_json", True)
                      and not source.get("include_in_xlsx", True) and not source.get("include_in_record_json"))
        in_records = bool(source.get("include_in_record_json"))
        memory_rows: list[dict[str, Any]] | None
        row_count = 0
        if count_only:
            memory_rows = []
            with path.open("r", encoding="utf-8-sig", errors="replace") if path.exists() else open(os.devnull, encoding="utf-8") as f:
                row_count = sum(1 for line in f if line.strip())
        elif _is_jsonl(source):
            memory_rows = None
            ids: set[str] = set()
            if path.exists():
                for pos, line_no, row in iter_jsonl_located(path):
                    row_count += 1
                    if not in_records:
                        continue
                    if row.get("record_id"):
                        ids.add(str(row.get("record_id")))
                    rid = str(row.get("record_id") or "").strip()
                    if not rid:
                        continue
                    entry = record_index.setdefault(rid, {})
                    if not entry.get("title") and row.get("title"):
                        entry["title"] = row.get("title")
                    entry[name] = ("file", path, pos, line_no)
            if in_records:
                source_record_sets[name] = ids
        else:
            memory_rows = load_source(source)
            row_count = len(memory_rows)
            if in_records:
                for row in memory_rows:
                    rid = str(row.get("record_id") or "").strip()
                    if not rid:
                        continue
                    entry = record_index.setdefault(rid, {})
                    if not entry.get("title") and row.get("title"):
                        entry["title"] = row.get("title")
                    entry[name] = ("row", row)
                source_record_sets[name] = {str(r.get("record_id")) for r in memory_rows if r.get("record_id")}
        loaded_sources.append((source, name, memory_rows))
        source_meta = {"path": str(path), "kind": source.get("kind"), "exists": path.exists(), "rows": row_count}
        if source.get("include_in_json", True) and not in_records:
            source_payload[name] = (source_meta, (source, memory_rows))
        else:
            source_payload[name] = (source_meta, None)
        source_summaries.append({"name": name, **source_meta})
        if source.get("kind") == "review_xlsx":
            review_decisions.extend({"review_source": name, **row} for row in (memory_rows or []))

    record_ids = sorted(record_index)
    coverage_rows: list[dict[str, Any]] = []
    for rid in record_ids:
        row: dict[str, Any] = {"record_id": rid, "title": record_index[rid].get("title")}
        for name, ids in source_record_sets.items():
            row[f"in_{name}"] = rid in ids
        coverage_rows.append(row)

    completed = sum(str(x.get("status")) == "completed" for x in steps)
    failed = sum(str(x.get("status")) == "failed" for x in steps)
    generated_at = utc_now()
    reader = _RowReader()

    def build_record(rid: str) -> dict[str, Any]:
        rec: dict[str, Any] = {"record_id": rid}
        for key, value in record_index[rid].items():
            if key == "title" and not isinstance(value, tuple):
                rec["title"] = value
            elif value[0] == "row":
                rec[key] = value[1]
            else:
                rec[key] = reader.get(value[1], value[2], value[3])
        return rec

    def write_records(fh: Any) -> None:
        if not record_ids:
            fh.write("[]")
            return
        fh.write("[")
        for i, rid in enumerate(record_ids):
            fh.write(("," if i else "") + "\n    " + _dumps(build_record(rid), 2))
        fh.write("\n  ]")

    def write_sources(fh: Any) -> None:
        if not source_payload:
            fh.write("{}")
            return
        fh.write("{")
        for i, (name, (meta, rows_spec)) in enumerate(source_payload.items()):
            fh.write(("," if i else "") + "\n    " + json.dumps(name, ensure_ascii=False) + ": ")
            if rows_spec is None:
                fh.write(_dumps(meta, 2))
                continue
            fh.write("{")
            for j, (key, value) in enumerate(meta.items()):
                fh.write(("," if j else "") + "\n      " + json.dumps(key, ensure_ascii=False) + ": " + _dumps(value, 3))
            fh.write(",\n      \"rows_data\": ")
            n = 0
            for row in _source_rows(*rows_spec):
                fh.write(("," if n else "[") + "\n        " + _dumps(row, 4))
                n += 1
            fh.write("\n      ]" if n else "[]")
            fh.write("\n    }")
        fh.write("\n  }")

    bundle_parts: list[tuple[str, Any]] = [
        ("bundle_version", BUNDLE_VERSION), ("generated_at_utc", generated_at),
        ("reviewer_name", args.reviewer_name), ("run_dir", str(run_dir)),
        ("pipeline_config", manifest.get("pipeline_config") or {}), ("steps", steps),
        ("step_summary", {"snapshots": len(steps), "completed": completed, "failed": failed}),
        ("source_summaries", source_summaries), ("file_inventory", files),
        ("file_hash_cache", {"path": str(hash_cache_path), "hits": hash_hits, "entries": len(hash_cache)}),
        ("review_decisions", review_decisions), ("record_coverage", coverage_rows),
        ("records", write_records), ("sources", write_sources),
    ]
    out_json = Path(args.output_json)
    out_json.parent.mkdir(parents=True, exist_ok=True)
    try:
        # the same text json.dump(bundle, indent=2) writes, assembled part by part
        with out_json.open("w", encoding="utf-8") as fh:
            fh.write("{")
            for i, (key, value) in enumerate(bundle_parts):
                fh.write(("," if i else "") + "\n  " + json.dumps(key, ensure_ascii=False) + ": ")
                if callable(value):
                    value(fh)
                else:
                    fh.write(_dumps(value, 1))
            fh.write("\n}")
    finally:
        reader.close()

    wb = Workbook(write_only=True); used: set[str] = set()
    summary_rows = [
        {"key": "bundle_version", "value": BUNDLE_VERSION},
        {"key": "generated_at_utc", "value": generated_at},
        {"key": "reviewer_name", "value": args.reviewer_name},
        {"key": "run_dir", "value": str(run_dir)},
        {"key": "step_snapshots", "value": len(steps)},
        {"key": "completed_steps", "value": completed},
        {"key": "failed_steps", "value": failed},
        {"key": "files_in_inventory", "value": len(files)},
        {"key": "hash_cache_hits", "value": hash_hits},
        {"key": "record_ids_in_bundle", "value": len(record_ids)},
        {"key": "review_decisions", "value": len(review_decisions)},
        {"key": "full_lossless_json_bundle", "value": str(out_json)},
        {"key": "xlsx_nested_value_policy", "value": "No truncation; nested/long values are split losslessly into *_Long sheets"},
    ]
    write_table_sheet(wb, "Run_Summary", summary_rows, used)
    omitted: list[dict[str, Any]] = []

    def write_long(label: str, long_rows: _LongSink, json_place: str, source_path: str | None = None) -> None:
        if not long_rows:
            return
        if long_rows.overflow:
            note = {"long_form_rows": long_rows.count, "xlsx_limit": long_rows.limit,
                    "where": f"{out_json.name} -> {json_place}",
                    "note": "Long form above the XLSX limit: complete and untruncated in the JSON bundle only."}
            write_table_sheet(wb, f"{label}_Long", [note], used, source_path=source_path)
            omitted.append({"sheet": f"{label}_Long", **note})
        else:
            write_table_sheet(wb, f"{label}_Long", long_rows.rows, used, source_path=source_path)

    for title, rows, place in [
        ("Step_Log", steps, "steps"), ("Source_Summary", source_summaries, "source_summaries"),
        ("File_Inventory", files, "file_inventory"), ("Record_Coverage", coverage_rows, "record_coverage"),
        ("All_Review_Decisions", review_decisions, "review_decisions"),
    ]:
        projected, long_rows = project_source_rows(title, rows)
        write_table_sheet(wb, title, projected, used)
        write_long(title, long_rows, place)
        del projected, long_rows

    for source, name, memory_rows in loaded_sources:
        if not source.get("include_in_xlsx", True):
            continue
        sheet_label = str(source.get("sheet_name") or name or "Source")
        projected, long_rows = project_source_rows(name, _source_rows(source, memory_rows))
        write_table_sheet(wb, sheet_label, projected, used, source_path=str(source.get("path")))
        place = f"records[].{name}" if source.get("include_in_record_json") else f"sources.{name}.rows_data"
        write_long(sheet_label, long_rows, place, source_path=str(source.get("path")))
        del projected, long_rows
    if omitted:
        write_table_sheet(wb, "XLSX_Omitted_Long", omitted, used)

    out_xlsx = Path(args.output_xlsx)
    out_xlsx.parent.mkdir(parents=True, exist_ok=True)
    wb.save(out_xlsx)
    write_review_guide(
        out_xlsx,
        description=("Konsolidiertes read-only Auditbundle. Kein verschachtelter oder langer Wert wird abgeschnitten; vollständige Werte "
                     "stehen im JSON-Bundle und, bis zur XLSX-Grenze, in *_Long-Sheets. Größere Long-Formen stehen nur im JSON "
                     "(Blatt XLSX_Omitted_Long nennt sie)."),
        force=True,
    )
    print(json.dumps({
        "output_json": str(out_json), "output_xlsx": str(out_xlsx),
        "records": len(record_ids), "steps": len(steps), "sources": len(sources),
        "hash_cache_hits": hash_hits, "xlsx_long_sheets_json_only": [(o["sheet"], o["long_form_rows"]) for o in omitted],
    }, ensure_ascii=False, indent=2))

if __name__ == "__main__":
    main()
