#!/usr/bin/env python3
"""Self-test for the streamed review bundle (build_pipeline_review_bundle.py, 28.11.2026).

Full run full_v4_1: step 35 held every record source and the whole workbook in memory (S500: 712 MB JSON, too
big to even load in 3.9 GB; full run ~9 GB). The bundle now indexes JSONL rows by position, writes the JSON part
by part and the workbook in write-only mode. This test checks that the result is what the former in-memory build
wrote, against a reference kept here (the former assembly and sheet writer, verbatim in substance):

* JSON byte for byte (records grouped by ID with first title, later duplicates winning, whitespace IDs, rows
  without ID, parse errors, non-object rows, BOM and CRLF, review workbook dates, rows_data of non-record sources,
  count-only sources, missing and empty files);
* every sheet with the same cells, styles, widths, freeze panes, filter and conditional formatting, including the
  long-form overflow note (XLSX_Omitted_Long);
* memory does not follow the size of the sources.
"""
from __future__ import annotations

import csv
import datetime as dt
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
TESTS: list[str] = []
CLOCK = "2026-11-28T00:00:00+00:00"


def make_run(base: Path, n: int, blob: int = 0) -> Path:
    run, state = base / "run", base / "state"
    for d in (run / "a", run / "b", run / "c", state / "steps"):
        d.mkdir(parents=True, exist_ok=True)

    def rec(i: int, extra: dict[str, Any] | None = None) -> dict[str, Any]:
        r: dict[str, Any] = {"record_id": f"R{i:05d}", "title": (f"Title {i} \u2028 \u00fcn\u00efcode" if i % 3 else ""),
                             "pipeline_continue": i % 4 != 0, "nested": {"a": [1, 2, {"b": "x" * (i % 5)}], "empty": {}, "lst": []},
                             "score": i / 7, "nan": float("nan") if i == 5 else 0.5}
        if blob:
            r["blob"] = {"items": [{"text": "lorem ipsum " * 40, "k": j} for j in range(blob)]}
        if i % 11 == 0:
            r["long_text"] = "L" * 31000
        r.update(extra or {})
        return r

    lines = []
    for i in range(n):
        lines.append(json.dumps(rec(i), ensure_ascii=False))
        if i == 3:
            lines.append("")
        if i == 4:
            lines.append("{not json")
        if i == 6:
            lines.append("[1, 2, 3]")
        if i == 7:
            lines.append(json.dumps({"record_id": "  R00007  ", "title": "spaced", "x": 1}))
        if i == 8:
            lines.append(json.dumps({"title": "no id"}))
    lines.append(json.dumps(rec(2, {"dup": True}), ensure_ascii=False))
    (run / "a" / "phase_a.jsonl").write_bytes(b"\xef\xbb\xbf" + "\r\n".join(lines).encode("utf-8") + b"\r\n")
    with (run / "b" / "phase_b.jsonl").open("w", encoding="utf-8", newline="\n") as f:
        for i in range(0, n, 2):
            f.write(json.dumps({"record_id": f"R{i:05d}", "title": f"B title {i}", "val": [i, {"q": "w"}]}) + "\n")
        f.write(json.dumps({"record_id": "R99999", "title": "only in B"}) + "\n")
    with (run / "c" / "map.csv").open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["record_id", "pdf", "title"])
        for i in range(0, n, 3):
            w.writerow([f"R{i:05d}", f"D:/x/{i}.pdf", ""])
    (run / "c" / "summary.json").write_text(json.dumps({"k": 1, "when": "now"}), encoding="utf-8")
    with (run / "c" / "ledger.jsonl").open("w", encoding="utf-8", newline="\n") as f:
        for i in range(n // 2):
            f.write(json.dumps({"record_id": f"R{i:05d}", "status": "READY", "deep": {"x": [i]}}) + "\n")
    (run / "c" / "empty.jsonl").write_text("", encoding="utf-8")
    with (run / "c" / "semantic.jsonl").open("w", encoding="utf-8", newline="\n") as f:
        for i in range(n):
            f.write(json.dumps({"record_id": f"R{i:05d}", "windows": ["w"] * 5}) + "\n")
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.title = "review_decisions"
    ws.append(["record_id", "reviewer_action", "reviewer_timestamp", "notes"])
    for i in range(0, n, 5):
        ws.append([f"R{i:05d}", "ACCEPT", dt.datetime(2026, 11, 28, 10, i % 60), None if i % 2 else "ok"])
    wb.save(run / "c" / "review.xlsx")
    (state / "steps" / "01_a.json").write_text(json.dumps({"step_id": "01_a", "status": "completed", "metrics": {"n": n}}), encoding="utf-8")
    (state / "steps" / "02_b.json").write_text("{broken", encoding="utf-8")

    def src(name: str, path: Path, **kw: Any) -> dict[str, Any]:
        return {"name": name, "path": str(path), **kw}
    manifest = {"pipeline_config": {"x": 1, "list": [1, 2]}, "sources": [
        src("Phase_A", run / "a" / "phase_a.jsonl", kind="jsonl", include_in_record_json=True),
        src("Review_C", run / "c" / "review.xlsx", kind="review_xlsx"),
        src("Map_C", run / "c" / "map.csv", kind="csv", include_in_record_json=True),
        src("Phase_B", run / "b" / "phase_b.jsonl", kind="jsonl", include_in_record_json=True, include_in_xlsx=False),
        src("Ledger", run / "c" / "ledger.jsonl", kind="jsonl"),
        src("Ledger_xlsx_only", run / "c" / "ledger.jsonl", kind="jsonl", include_in_json=False, sheet_name="LedgerSheet"),
        src("Summary", run / "c" / "summary.json", kind="json"),
        src("Empty", run / "c" / "empty.jsonl", kind="jsonl"),
        src("Missing", run / "c" / "missing.jsonl", kind="jsonl", include_in_record_json=True),
        src("Semantic", run / "c" / "semantic.jsonl", kind="jsonl", include_in_json=False, include_in_xlsx=False),
    ]}
    (base / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return base


def run_bundle(base: Path, out: Path, long_limit: int | None = None) -> subprocess.CompletedProcess:
    out.mkdir(parents=True, exist_ok=True)
    code = ("import sys; sys.path.insert(0, sys.argv[1]); import build_pipeline_review_bundle as b; "
            f"b.utc_now = lambda: {CLOCK!r}; sys.argv = ['x'] + sys.argv[2:]\n"
            "try:\n    b.main()\nfinally:\n"
            "    import os\n    if os.path.exists('/proc/self/status'):\n"
            "        print('VmHWM_KB', [l for l in open('/proc/self/status') if l.startswith('VmHWM:')][0].split()[1], file=sys.stderr)")
    env = dict(os.environ)
    if long_limit is not None:
        env["CTIPEDIA_BUNDLE_LONG_SHEET_MAX_ROWS"] = str(long_limit)
    cmd = [sys.executable, "-c", code, str(HERE), "--run-dir", str(base / "run"), "--state-dir", str(base / "state"),
           "--sources-manifest", str(base / "manifest.json"), "--output-json", str(out / "bundle.json"),
           "--output-xlsx", str(out / "bundle.xlsx"), "--reviewer-name", "T", "--hash-cache", str(out / "hashcache.json")]
    proc = subprocess.run(cmd, capture_output=True, text=True, env=env)
    assert proc.returncode == 0, proc.stdout[-1500:] + proc.stderr[-3000:]
    return proc


# --- reference: the former in-memory assembly (d5c350d), used only to compare --------------------------------------
def reference(base: Path, out: Path, long_limit: int) -> tuple[bytes, Any]:
    import build_pipeline_review_bundle as b
    from openpyxl import Workbook
    from openpyxl.formatting.rule import FormulaRule
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter
    produced = json.loads((out / "bundle.json").read_text(encoding="utf-8"))
    manifest = json.loads((base / "manifest.json").read_text(encoding="utf-8"))
    source_payload: dict[str, Any] = {}
    review_decisions: list[dict[str, Any]] = []
    records: dict[str, dict[str, Any]] = {}
    summaries: list[dict[str, Any]] = []
    loaded = []
    for source in manifest["sources"]:
        name = str(source.get("name") or Path(source["path"]).stem)
        path = Path(source["path"])
        count_only = b._is_jsonl(source) and not source.get("include_in_json", True) and not source.get("include_in_xlsx", True) and not source.get("include_in_record_json")
        rows = [] if count_only else b.load_source(source)
        count = sum(1 for line in path.open(encoding="utf-8-sig", errors="replace") if line.strip()) if count_only and path.exists() else len(rows)
        loaded.append((source, name, rows))
        meta = {"path": str(path), "kind": source.get("kind"), "exists": path.exists(), "rows": count}
        if source.get("include_in_json", True):
            source_payload[name] = meta if source.get("include_in_record_json") else {**meta, "rows_data": rows}
        else:
            source_payload[name] = meta
        summaries.append({"name": name, **meta})
        if source.get("kind") == "review_xlsx":
            review_decisions.extend({"review_source": name, **row} for row in rows)
        if source.get("include_in_record_json"):
            for row in rows:
                rid = str(row.get("record_id") or "").strip()
                if not rid:
                    continue
                rec = records.setdefault(rid, {"record_id": rid})
                if not rec.get("title") and row.get("title"):
                    rec["title"] = row.get("title")
                rec[name] = row
    sets = {name: {str(r.get("record_id")) for r in rows if r.get("record_id")} for source, name, rows in loaded if source.get("include_in_record_json")}
    coverage = []
    for rid, rec in sorted(records.items()):
        row = {"record_id": rid, "title": rec.get("title")}
        for name, ids in sets.items():
            row[f"in_{name}"] = rid in ids
        coverage.append(row)
    steps = produced["steps"]; files = produced["file_inventory"]
    bundle = {
        "bundle_version": b.BUNDLE_VERSION, "generated_at_utc": CLOCK, "reviewer_name": "T", "run_dir": str(base / "run"),
        "pipeline_config": manifest.get("pipeline_config") or {}, "steps": steps, "step_summary": produced["step_summary"],
        "source_summaries": summaries, "file_inventory": files, "file_hash_cache": produced["file_hash_cache"],
        "review_decisions": review_decisions, "record_coverage": coverage,
        "records": [records[k] for k in sorted(records)], "sources": source_payload,
    }
    text = json.dumps(bundle, ensure_ascii=False, indent=2, default=str).encode("utf-8")

    def sheet(wb: Any, name: str, rows: list[dict[str, Any]], used: set[str], source_path: str | None = None) -> None:
        ws = wb.create_sheet(b.safe_sheet_name(name, used))
        if source_path:
            ws["A1"] = "source_path"; ws["B1"] = source_path; start = 3
        else:
            start = 1
        ws.freeze_panes = f"A{start + 1}"
        if not rows:
            ws.cell(start, 1, "No rows"); return
        preferred = ["record_id", "title", "instance_id", "path", "step_id", "pipeline_continue", "pipeline_stop_reason", "source", "status"]
        allk = {k for r in rows for k in r}
        keys = [k for k in preferred if k in allk] + sorted(allk - set(preferred))
        for c, key in enumerate(keys, 1):
            cell = ws.cell(start, c, key)
            cell.font = Font(bold=True, color="FFFFFF"); cell.fill = PatternFill("solid", fgColor="1F4E78")
            cell.alignment = Alignment(wrap_text=True, vertical="top")
        for r_i, r in enumerate(rows, start + 1):
            for c_i, key in enumerate(keys, 1):
                ws.cell(r_i, c_i, r.get(key)).alignment = Alignment(wrap_text=True, vertical="top")
        ws.auto_filter.ref = f"A{start}:{get_column_letter(len(keys))}{start + len(rows)}"
        for i, key in enumerate(keys, 1):
            width = 28 if key in {"record_id", "step_id", "status", "source", "path"} else 50 if key == "title" else \
                45 if any(x in key.lower() for x in ["reason", "notes", "rationale", "evidence", "claim", "value"]) else 16
            ws.column_dimensions[get_column_letter(i)].width = min(width, 55)
        if "pipeline_continue" in keys:
            col = get_column_letter(keys.index("pipeline_continue") + 1)
            ws.conditional_formatting.add(f"{col}{start + 1}:{col}{start + len(rows)}",
                                          FormulaRule(formula=[f"{col}{start + 1}=FALSE"], fill=PatternFill("solid", fgColor="F4CCCC")))

    wb = Workbook(); wb.remove(wb.active); used: set[str] = set(); omitted = []
    run_summary = [{"key": k, "value": v} for k, v in [
        ("bundle_version", b.BUNDLE_VERSION), ("generated_at_utc", CLOCK), ("reviewer_name", "T"), ("run_dir", str(base / "run")),
        ("step_snapshots", len(steps)), ("completed_steps", produced["step_summary"]["completed"]), ("failed_steps", produced["step_summary"]["failed"]),
        ("files_in_inventory", len(files)), ("hash_cache_hits", produced["file_hash_cache"]["hits"]), ("record_ids_in_bundle", len(records)),
        ("review_decisions", len(review_decisions)), ("full_lossless_json_bundle", str(out / "bundle.json")),
        ("xlsx_nested_value_policy", "No truncation; nested/long values are split losslessly into *_Long sheets")]]
    sheet(wb, "Run_Summary", run_summary, used)

    def long(label: str, sink: Any, place: str, sp: str | None = None) -> None:
        if not sink:
            return
        if sink.overflow:
            note = {"long_form_rows": sink.count, "xlsx_limit": sink.limit, "where": f"bundle.json -> {place}",
                    "note": "Long form above the XLSX limit: complete and untruncated in the JSON bundle only."}
            sheet(wb, f"{label}_Long", [note], used, sp); omitted.append({"sheet": f"{label}_Long", **note})
        else:
            sheet(wb, f"{label}_Long", sink.rows, used, sp)
    b.LONG_SHEET_MAX_ROWS = long_limit
    for title, rows, place in [("Step_Log", steps, "steps"), ("Source_Summary", summaries, "source_summaries"), ("File_Inventory", files, "file_inventory"),
                               ("Record_Coverage", coverage, "record_coverage"), ("All_Review_Decisions", review_decisions, "review_decisions")]:
        proj, sink = b.project_source_rows(title, rows); sheet(wb, title, proj, used); long(title, sink, place)
    for source, name, rows in loaded:
        if not source.get("include_in_xlsx", True):
            continue
        label = str(source.get("sheet_name") or name or "Source")
        proj, sink = b.project_source_rows(name, rows)
        sheet(wb, label, proj, used, str(source.get("path")))
        long(label, sink, f"records[].{name}" if source.get("include_in_record_json") else f"sources.{name}.rows_data", str(source.get("path")))
    if omitted:
        sheet(wb, "XLSX_Omitted_Long", omitted, used)
    wb.save(out / "reference.xlsx")
    return text, out / "reference.xlsx"


def _style(c: Any) -> tuple:
    f, fill, al = c.font, c.fill, c.alignment
    return (bool(f.b), str(fill.fill_type), str(fill.fgColor.rgb) if fill.fgColor is not None else None, bool(al.wrap_text), str(al.vertical))


def signature(path: Path) -> dict[str, Any]:
    import openpyxl
    wb = openpyxl.load_workbook(path)
    out: dict[str, Any] = {"sheets": wb.sheetnames}
    for ws in wb.worksheets:
        cf = [(str(r.sqref), rule.type, list(rule.formula or [])) for r in ws.conditional_formatting for rule in r.rules]
        out[ws.title] = {"freeze": ws.freeze_panes, "filter": ws.auto_filter.ref, "cf": cf,
                         "widths": {k: v.width for k, v in sorted(ws.column_dimensions.items()) if v.width},
                         "cells": [[(c.value, _style(c)) for c in row] for row in ws.iter_rows()]}
    return out


def test_same_as_in_memory_build(tmp: Path) -> None:
    base = make_run(tmp / "syn", 60)
    out = tmp / "out"
    run_bundle(base, out, long_limit=40)
    ref_json, ref_xlsx = reference(base, out, 40)
    # both builds write through a text-mode file (CRLF on Windows), so the text is compared
    assert (out / "bundle.json").read_text(encoding="utf-8") == ref_json.decode("utf-8"), "JSON differs from the in-memory build"
    TESTS.append("json_byte_identical (duplicates, whitespace IDs, parse errors, BOM/CRLF, dates, rows_data, count-only, missing)")
    got, ref = signature(out / "bundle.xlsx"), signature(ref_xlsx)
    assert got["sheets"] == ref["sheets"], (got["sheets"], ref["sheets"])
    diff = [n for n in got["sheets"] if got[n] != ref[n]]
    assert not diff, f"sheets differ from the in-memory build: {diff}"
    assert "XLSX_Omitted_Long" in got["sheets"] and "LedgerSheet" in got["sheets"]
    TESTS.append(f"xlsx_identical ({len(got['sheets'])} sheets incl. overflow note and conditional formatting)")
    guide = out / "bundle_REVIEW_GUIDE.md"
    assert guide.exists() and "bundle.xlsx" in guide.read_text(encoding="utf-8")
    TESTS.append("review_guide_written")


def test_memory_does_not_follow_sources(tmp: Path) -> None:
    if not Path("/proc/self/status").exists():
        TESTS.append("memory_check_skipped (no /proc)")
        return
    peaks = {}
    for n in (150, 600):
        base = make_run(tmp / f"m{n}", n, blob=30)
        proc = run_bundle(base, tmp / f"mo{n}")
        peak = int([x for x in proc.stderr.splitlines() if x.startswith("VmHWM_KB")][0].split()[1]) / 1024
        peaks[n] = (peak, (tmp / f"mo{n}" / "bundle.json").stat().st_size / 1e6)
    (p1, s1), (p2, s2) = peaks[150], peaks[600]
    # the in-memory build grew by ~18x the added JSON (synthetic 300 -> 1200 records: +318 MB for +18 MB)
    assert p2 - p1 < 3 * (s2 - s1), f"memory follows the sources: {peaks}"
    TESTS.append(f"memory_bounded (150 rec: {p1:.0f} MB, 600 rec: {p2:.0f} MB; JSON {s1:.0f} -> {s2:.0f} MB)")


def main() -> None:
    with tempfile.TemporaryDirectory() as raw_td:
        # Windows hands out TEMP as an 8.3 short path (C:\Users\MATHIS~1.MUE\...); the bundle resolves --run-dir to
        # the long form, the in-memory reference used the short one, so "run_dir" differed (host 28.11.2026).
        td = Path(raw_td).resolve()
        test_same_as_in_memory_build(td / "a")
        test_memory_does_not_follow_sources(td / "b")
    print(json.dumps({"suite": "review_bundle_stream_selftest", "passed": len(TESTS), "status": "PASS", "tests": TESTS}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
