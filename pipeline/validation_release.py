#!/usr/bin/env python3
from __future__ import annotations

"""Blinded, sequential release of the step-32 validation workbooks (B8, 05.12.2026).

Step 32 writes one reviewer workbook per slot (validation_reviewer_A/B.xlsx) with every task in one file. Its audit
(KI_32 protocol) found two indirect hints at the machine labels:

1. shared record IDs across sheets: a record that is in Phase1_TKA but missing from Phase2_Fulltext was excluded by the
   machine in Phase 1;
2. the Phase-3 candidate order follows the sampling criteria (D41 non-own first, then critical, then routine), so the
   row position hints at the stratum and, for RQ2, at the pipeline's origin label.

This tool leaves the six step-32 files untouched (their hashes are documented) and derives release packs from them:

* one workbook per stage (formal year, Phase 1, Phase 2, RQ1, RQ2, RQ3), released one after the other: a pack is
  only released after the previous one was returned, and every release and return is logged with time and SHA-256;
* rows shuffled per slot and pack with a seed that does not depend on the sampling strata;
* study packs carry a task ID instead of the record ID; Phase-2 PDFs are copied under the task ID, so the reviewer's
  full-text access is verified before release (missing PDFs block the pack);
* an optional stratified subset for slot B (partial double coding, B8 option c).

``merge`` writes the returned answers back into a copy of the step-32 workbook (``*_completed.xlsx``), which the
runner's step 32b reads ($VALIDATION_REVIEWER_A_COMPLETED / _B_COMPLETED). ``gold`` builds the adjudicated human
reference from reviewer A, the adjudicated disagreements and both reviewers' added instances.

The key file (``_key/release_key.json``) maps task IDs to record IDs. It stays with the project lead.
"""

import argparse
import hashlib
import json
import math
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill, Protection
from openpyxl.worksheet.datavalidation import DataValidation

SCHEMA = "ctipedia_validation_release_v1"
KEY_DIR = "_key"
LOG_NAME = "release_log.json"

# (pack, source sheets, task prefix for study packs, kind)
PACKS: list[tuple[str, list[str], str | None, str]] = [
    ("01_Formal_Year", ["Formal_Year"], "FY", "study"),
    ("02_Phase1_TKA", ["Phase1_TKA"], "P1", "study"),
    ("03_Phase2_Fulltext", ["Phase2_Fulltext"], "P2", "study"),
    ("04_RQ1", ["RQ1_Candidates", "RQ1_Added"], None, "instance"),
    ("05_RQ2", ["RQ2_Candidates", "RQ2_Added"], None, "instance"),
    ("06_RQ3", ["RQ3_Candidates", "RQ3_Added"], None, "instance"),
]
PACK_NAMES = [p[0] for p in PACKS]

# allowed values, identical to build_validation_sample.write_reviewer_workbook
ALLOWED = {
    "reviewer_year_eligible": ["YES", "NO", "UNCLEAR", "PENDING"],
    "reviewer_phase1_decision": ["INCLUDE_CANDIDATE", "MAYBE_FULLTEXT", "EXCLUDE", "UNCLEAR", "PENDING"],
    "reviewer_phase2_disposition": ["ANALYTIC_KEEP", "BACKGROUND_KEEP", "EXCLUDED", "MANUAL_PENDING", "REPAIR_PENDING", "UNCLEAR", "PENDING"],
    "reviewer_include": ["INCLUDE", "EXCLUDE", "UNCLEAR", "PENDING"],
    "reviewer_evidence_supported": ["YES", "NO", "PARTIAL", "UNCLEAR", "PENDING"],
    "reviewer_confidence": ["HIGH", "MEDIUM", "LOW"],
    "reviewer_instance_origin": ["own_contribution", "referenced_work", "background_description", "unclear", "PENDING"],
    "reviewer_prior_exposure": ["YES", "NO"],
}
# B8: a reviewer who saw the pipeline's decision on a record before (gates, B7 reading, earlier audits) marks the row;
# the evaluation can then be repeated without these rows. Not in the step-32 workbook, added by merge.
EXPOSURE = "reviewer_prior_exposure"
ROUTES = {"A1", "A2", "B"}
EXCLUSION_CODES = {f"EX{i}" for i in range(1, 10)}
# the answer that makes a row complete
REQUIRED = {
    "Formal_Year": "reviewer_year_eligible",
    "Phase1_TKA": "reviewer_phase1_decision",
    "Phase2_Fulltext": "reviewer_phase2_disposition",
    "RQ1_Candidates": "reviewer_include",
    "RQ2_Candidates": "reviewer_include",
    "RQ3_Candidates": "reviewer_include",
}
ADDED_ROWS = 40
FULLTEXT_SUFFIXES = {".pdf", ".xml", ".nxml", ".html", ".htm"}  # publisher XML/HTML full texts keep their type
WIDE = {"title", "abstract", "candidate_text", "evidence_quote", "evidence_context", "reviewer_reason", "reviewer_codes_json"}

INSTRUCTIONS = {
    "01_Formal_Year": "Publikationsjahr: Liegt das Erscheinungsjahr im Fenster der Cut-off-Regel? YES / NO / UNCLEAR.",
    "02_Phase1_TKA": "Phase 1: Nur Titel, Schlagwörter und Abstract. INCLUDE_CANDIDATE, MAYBE_FULLTEXT oder EXCLUDE; bei EXCLUDE den EX-Code.",
    "03_Phase2_Fulltext": "Phase 2: Das ganze PDF im Ordner pdfs/ (Dateiname = task_id). Disposition, bei Ausschluss EX-Code, bei Aufnahme die Routen A1;A2;B.",
    "04_RQ1": "RQ1: Ist der Kandidat eine CTI-Definition dieses Papers (INCLUDE/EXCLUDE)? Trägt der Beleg ihn (YES/PARTIAL/NO)? Übersehene Definitionen im Blatt RQ1_Added.",
    "05_RQ2": "RQ2: Ist der Kandidat ein CTI-Prozess (INCLUDE/EXCLUDE)? Trägt der Beleg ihn? Herkunft nach D41. Übersehene Prozesse im Blatt RQ2_Added.",
    "06_RQ3": "RQ3: Ist der Kandidat ein Beitrag oder eine Aussage zur Feldentwicklung (INCLUDE/EXCLUDE)? Trägt der Beleg ihn? Übersehene Instanzen in RQ3_Added.",
}


# ---------------------------------------------------------------------------------------------------------------------
# helpers

def now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def stable_key(*parts: Any) -> str:
    return hashlib.sha256("|".join(str(p) for p in parts).encode("utf-8")).hexdigest()


def norm(value: Any) -> str:
    return str(value if value is not None else "").strip()


def read_sheet(path: Path, sheet: str) -> tuple[list[str], list[dict[str, Any]]]:
    wb = load_workbook(path, read_only=True, data_only=False)
    try:
        if sheet not in wb.sheetnames:
            return [], []
        it = wb[sheet].iter_rows(values_only=True)
        first = next(it, None)
        if first is None:
            return [], []
        headers = [str(v or "") for v in first]
        rows = []
        for values in it:
            values = tuple(values) + (None,) * (len(headers) - len(values))
            row = {headers[c]: values[c] for c in range(len(headers)) if headers[c]}
            if row.get("status") == "NO_CANDIDATES":
                continue
            if any(v not in (None, "") for k, v in row.items()):
                rows.append(row)
        return [h for h in headers if h], rows
    finally:
        wb.close()


def read_metadata(path: Path, sheet: str) -> dict[str, str]:
    wb = load_workbook(path, read_only=True, data_only=True)
    try:
        if sheet not in wb.sheetnames:
            return {}
        return {str(r[0]): str((r[1] if len(r) > 1 else None) or "") for r in wb[sheet].iter_rows(values_only=True) if r and r[0]}
    finally:
        wb.close()


def set_text(cell, value: Any) -> None:
    """Strings are stored as strings: a text starting with '=' must not become a formula (Register 29.4)."""
    if isinstance(value, (dict, list)):
        value = json.dumps(value, ensure_ascii=False, sort_keys=True)
    cell.value = value
    if isinstance(value, str):
        cell.data_type = "s"


def load_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def save_json(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2, sort_keys=False) + "\n", encoding="utf-8")


def is_added(sheet: str) -> bool:
    return sheet.endswith("_Added")


def row_id(sheet: str, row: dict[str, Any]) -> str:
    if sheet in ("Formal_Year", "Phase1_TKA", "Phase2_Fulltext"):
        return norm(row.get("record_id"))
    return norm(row.get("candidate_id"))


# ---------------------------------------------------------------------------------------------------------------------
# prepare

def _subset(source: Path, manifest: Path | None, fraction: float, seed: int) -> dict[str, set[str]]:
    """Stratified subset for partial double coding: per validation stratum (study) and per track (instances)."""
    out: dict[str, set[str]] = {}
    strata: dict[str, list[str]] = {}
    if manifest:
        for line in manifest.read_text(encoding="utf-8").splitlines():
            if line.strip():
                r = json.loads(line)
                strata.setdefault(str(r.get("validation_stratum") or "unknown"), []).append(str(r["record_id"]))
    else:
        ids = set()
        for sheet in ("Formal_Year", "Phase1_TKA", "Phase2_Fulltext"):
            ids |= {row_id(sheet, r) for r in read_sheet(source, sheet)[1]}
        strata["all"] = sorted(ids)
    chosen: set[str] = set()
    for stratum, ids in sorted(strata.items()):
        ids = sorted(set(ids), key=lambda rid: stable_key(seed, "subset", stratum, rid))
        chosen |= set(ids[: math.ceil(fraction * len(ids))])
    out["study"] = chosen
    for unit in ("RQ1", "RQ2", "RQ3"):
        ids = sorted({row_id(f"{unit}_Candidates", r) for r in read_sheet(source, f"{unit}_Candidates")[1]},
                     key=lambda cid: stable_key(seed, "subset", unit, cid))
        out[unit] = set(ids[: math.ceil(fraction * len(ids))])
    return out


def _pdf_index(pdf_root: Path | None) -> dict[str, list[Path]]:
    """File name -> paths below the PDF root (Zotero keeps one folder per item)."""
    index: dict[str, list[Path]] = {}
    if pdf_root:
        for path in pdf_root.rglob("*"):
            if path.is_file() and path.suffix.lower() in FULLTEXT_SUFFIXES:
                index.setdefault(path.name.lower(), []).append(path)
    return index


def _resolve_pdf(locator: str, pdf_root: Path | None, index: dict[str, list[Path]] | None = None) -> Path | None:
    if not locator:
        return None
    raw = Path(locator.replace("\\", "/"))
    candidates = [Path(locator)]
    if pdf_root:
        candidates += [pdf_root / raw, pdf_root / raw.name]
    for c in candidates:
        try:
            if c.is_file():
                return c
        except OSError:
            continue
    hits = (index or {}).get(raw.name.lower(), [])
    return hits[0] if len(hits) == 1 else None  # an ambiguous file name is reported as missing, never guessed


def _write_pack_sheet(wb: Workbook, name: str, headers: list[str], rows: list[dict[str, Any]], *, added: bool) -> None:
    ws = wb.create_sheet(name[:31])
    for c, h in enumerate(headers, 1):
        cell = ws.cell(1, c, h)
        cell.font = Font(bold=True)
        cell.fill = PatternFill("solid", fgColor="D9EAF7")
        cell.protection = Protection(locked=True)
    body = rows if not added else [{} for _ in range(ADDED_ROWS)]
    for rno, row in enumerate(body, 2):
        for c, h in enumerate(headers, 1):
            cell = ws.cell(rno, c)
            set_text(cell, row.get(h, None) if row.get(h, None) not in ("",) else None)
            cell.alignment = Alignment(wrap_text=True, vertical="top")
            editable = added or h.startswith("reviewer_")
            cell.protection = Protection(locked=not editable)
            if editable:
                cell.fill = PatternFill("solid", fgColor="FFF2CC")
    last = max(len(body) + 1, 2)
    for field, values in ALLOWED.items():
        if field in headers:
            dv = DataValidation(type="list", formula1='"' + ",".join(values) + '"', allow_blank=True)
            ws.add_data_validation(dv)
            letter = ws.cell(1, headers.index(field) + 1).column_letter
            dv.add(f"{letter}2:{letter}{last}")
    ws.freeze_panes = "A2"
    for c, h in enumerate(headers, 1):
        ws.column_dimensions[ws.cell(1, c).column_letter].width = 70 if h in WIDE else 22
    ws.protection.sheet = True
    ws.protection.password = "ctipedia"
    # filtering and sorting stay possible; the shuffled order is only the starting order
    ws.protection.autoFilter = False
    ws.protection.sort = False
    ws.auto_filter.ref = f"A1:{ws.cell(1, len(headers)).column_letter}{last}"


def prepare(args: argparse.Namespace) -> dict[str, Any]:
    source = Path(args.source)
    out = Path(args.out_dir)
    if out.exists() and any(out.iterdir()):
        raise SystemExit(f"output folder is not empty: {out}")
    out.mkdir(parents=True, exist_ok=True)
    slot = args.slot.upper()
    meta = read_metadata(source, "_validation_metadata")
    if not meta.get("study_sample_sha256"):
        raise SystemExit(f"{source} has no _validation_metadata (not a step-32 workbook)")
    if meta.get("reviewer_slot") and meta["reviewer_slot"].upper() != slot:
        raise SystemExit(f"slot {slot} given, workbook is slot {meta['reviewer_slot']}")
    seed = int(args.seed)
    subset = _subset(source, Path(args.subset_manifest) if args.subset_manifest else None, args.subset_fraction, seed) \
        if args.subset_fraction else None
    pdf_root = Path(args.pdf_root) if args.pdf_root else None
    pdf_index = _pdf_index(pdf_root)

    key: dict[str, Any] = {
        "schema": SCHEMA, "slot": slot, "seed": seed, "created_utc": now(),
        "source": str(source), "source_sha256": sha256_file(source),
        "study_sample_sha256": meta.get("study_sample_sha256"),
        "coverage": "subset" if subset else "full",
        "subset_fraction": args.subset_fraction or None,
        "packs": {},
    }
    report: dict[str, Any] = {"slot": slot, "coverage": key["coverage"], "packs": {}, "blocking": []}
    log: dict[str, Any] = {"schema": SCHEMA, "slot": slot, "source_sha256": key["source_sha256"], "packs": {}}

    for pack, sheets, prefix, kind in PACKS:
        wb = Workbook()
        guide = wb.active
        guide.title = "So_gehts"
        guide.cell(1, 1, f"CTIpedia Validierung · Prüfer {slot} · Paket {pack}").font = Font(bold=True)
        guide.cell(2, 1, INSTRUCTIONS[pack])
        guide.cell(3, 1, "Nur die gelben Spalten ausfüllen. Keine Zeilen löschen oder verschieben. "
                         "Maschinelle Ergebnisse und andere Prüfer nicht ansehen. Grundlage: Prüferleitfaden B8.")
        guide.cell(4, 1, "Nach dem Ausfüllen speichern und an die Projektleitung zurückgeben. Das nächste Paket folgt danach.")
        guide.column_dimensions["A"].width = 120
        pack_rows: list[dict[str, Any]] = []
        pdfs: dict[str, str] = {}
        missing_pdfs: list[str] = []
        counts: dict[str, int] = {}
        for sheet in sheets:
            headers, rows = read_sheet(source, sheet)
            if is_added(sheet):
                _write_pack_sheet(wb, sheet, headers or ["record_id", "added_instance_id", "evidence_atom_ids", "evidence_quote",
                                                         "reviewer_codes_json", "reviewer_confidence", "reviewer_reason", "reviewer_include"],
                                  [], added=True)
                continue
            if subset is not None:
                allowed = subset["study"] if kind == "study" else subset[sheet.split("_")[0]]
                rows = [r for r in rows if row_id(sheet, r) in allowed]
            rows.sort(key=lambda r: stable_key(seed, slot, pack, row_id(sheet, r)))
            out_rows = []
            for n, r in enumerate(rows, 1):
                ident = row_id(sheet, r)
                task = f"{prefix}-{n:03d}" if prefix else f"{pack[3:6]}-{n:03d}"
                row = {"task_id": task, **{k: v for k, v in r.items() if not k.startswith("reviewer_")}}
                if kind == "study":
                    row.pop("record_id", None)
                if sheet == "Phase2_Fulltext":
                    locator = norm(r.get("pdf_or_fulltext_locator"))
                    found = _resolve_pdf(locator, pdf_root, pdf_index)
                    if found:
                        # 07.12.2026: keep the file type; 8 of 295 locators in full_v4_1 are publisher XML, which a
                        # reviewer could not open under a .pdf name
                        suffix = found.suffix.lower() if found.suffix.lower() in FULLTEXT_SUFFIXES else ".pdf"
                        dest = out / pack / "pdfs" / f"{task}{suffix}"
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(found, dest)
                        pdfs[task] = sha256_file(dest)
                        row["pdf_or_fulltext_locator"] = f"pdfs/{task}{suffix}"
                    else:
                        missing_pdfs.append(task)
                        row["pdf_or_fulltext_locator"] = "FEHLT – Projektleitung fragen"
                    row.pop("fulltext_quality_status", None)
                out_rows.append(row)
                pack_rows.append({"task_id": task, "sheet": sheet, "id": ident, "record_id": norm(r.get("record_id"))})
            reviewer_cols = [h for h in headers if h.startswith("reviewer_")] + [EXPOSURE]
            base_cols = ["task_id"] + [h for h in headers if not h.startswith("reviewer_") and not (kind == "study" and h == "record_id")
                                       and not (sheet == "Phase2_Fulltext" and h == "fulltext_quality_status")]
            _write_pack_sheet(wb, sheet, base_cols + reviewer_cols, out_rows, added=False)
            counts[sheet] = len(out_rows)
        meta_ws = wb.create_sheet("_release_metadata")
        for i, (k, v) in enumerate({"schema": SCHEMA, "slot": slot, "pack": pack, "source_sha256": key["source_sha256"],
                                    "study_sample_sha256": key["study_sample_sha256"], "coverage": key["coverage"]}.items(), 1):
            meta_ws.cell(i, 1, k)
            set_text(meta_ws.cell(i, 2), v)
        meta_ws.sheet_state = "hidden"
        pack_dir = out / pack
        pack_dir.mkdir(parents=True, exist_ok=True)
        path = pack_dir / f"CTIpedia_Validierung_{slot}_{pack}.xlsx"
        wb.save(path)
        digest = sha256_file(path)
        key["packs"][pack] = {"file": str(path.relative_to(out)), "sha256": digest, "rows": pack_rows, "pdf_sha256": pdfs}
        log["packs"][pack] = {"file": str(path.relative_to(out)), "sha256": digest, "rows": len(pack_rows),
                              "released_utc": None, "returned_utc": None, "returned_sha256": None}
        report["packs"][pack] = {"rows": counts, "missing_pdfs": missing_pdfs}
        if missing_pdfs:
            report["blocking"].append(f"{pack}: {len(missing_pdfs)} PDFs fehlen ({', '.join(missing_pdfs[:10])}{' …' if len(missing_pdfs) > 10 else ''})")
        if sheets[0] == "Phase2_Fulltext" and not pdf_root:
            report["blocking"].append(f"{pack}: kein --pdf-root; der Volltextzugang ist nicht geprüft")
    save_json(out / KEY_DIR / "release_key.json", key)
    log["key_sha256"] = sha256_file(out / KEY_DIR / "release_key.json")
    save_json(out / LOG_NAME, log)
    save_json(out / "prepare_report.json", report)
    return report


# ---------------------------------------------------------------------------------------------------------------------
# release / return

def _log(release_dir: Path) -> dict[str, Any]:
    return load_json(release_dir / LOG_NAME)


def _check_order(log: dict[str, Any], pack: str) -> None:
    idx = PACK_NAMES.index(pack)
    for prev in PACK_NAMES[:idx]:
        if prev in log["packs"] and log["packs"][prev]["rows"] and not log["packs"][prev]["returned_utc"]:
            raise SystemExit(f"{prev} is not returned yet: release {pack} only after it (sequential blinding)")


def release(args: argparse.Namespace) -> dict[str, Any]:
    d = Path(args.release_dir)
    log = _log(d)
    pack = _pack_name(args.pack)
    _check_order(log, pack)
    entry = log["packs"][pack]
    if sha256_file(d / entry["file"]) != entry["sha256"]:
        raise SystemExit(f"{pack}: pack file changed since prepare")
    if entry["released_utc"] and not args.force:
        raise SystemExit(f"{pack} was released at {entry['released_utc']}")
    entry["released_utc"] = now()
    save_json(d / LOG_NAME, log)
    return {"pack": pack, "file": str(d / entry["file"]), "released_utc": entry["released_utc"]}


def _pack_name(value: str) -> str:
    for name in PACK_NAMES:
        if value == name or value == name[:2] or value.lower() == name[3:].lower():
            return name
    raise SystemExit(f"unknown pack {value}; one of {', '.join(PACK_NAMES)}")


def validate_pack(d: Path, pack: str, filled: Path) -> dict[str, Any]:
    key = load_json(d / KEY_DIR / "release_key.json")
    entry = key["packs"][pack]
    meta = read_metadata(filled, "_release_metadata")
    if meta.get("pack") != pack or meta.get("slot") != key["slot"] or meta.get("source_sha256") != key["source_sha256"]:
        raise SystemExit(f"{filled} is not pack {pack} of slot {key['slot']}")
    original = d / entry["file"]
    issues: list[str] = []
    incomplete: list[str] = []
    answered = 0
    added_rows = 0
    expected = {r["task_id"]: r for r in entry["rows"]}
    for sheet in dict.fromkeys(r["sheet"] for r in entry["rows"]):
        o_headers, o_rows = read_sheet(original, sheet)
        f_headers, f_rows = read_sheet(filled, sheet)
        if o_headers != f_headers:
            issues.append(f"{sheet}: columns changed")
            continue
        o_by = {norm(r.get("task_id")): r for r in o_rows}
        f_by = {norm(r.get("task_id")): r for r in f_rows}
        if set(o_by) != set(f_by):
            issues.append(f"{sheet}: rows added, removed or task_id changed")
            continue
        for task, frow in f_by.items():
            for h in o_headers:
                if not h.startswith("reviewer_") and norm(o_by[task].get(h)) != norm(frow.get(h)):
                    issues.append(f"{sheet} {task}: locked column {h} changed")
            for field, values in ALLOWED.items():
                v = norm(frow.get(field))
                if v and v not in values:
                    issues.append(f"{sheet} {task}: {field}={v} not allowed")
            code = norm(frow.get("reviewer_exclusion_code")).upper()
            if code and code not in EXCLUSION_CODES:
                issues.append(f"{sheet} {task}: reviewer_exclusion_code={code} not allowed")
            routes = {x.strip().upper() for x in norm(frow.get("reviewer_routes")).replace(",", ";").split(";") if x.strip()}
            if routes - ROUTES:
                issues.append(f"{sheet} {task}: reviewer_routes {sorted(routes - ROUTES)} not allowed")
            main = norm(frow.get(REQUIRED[sheet]))
            if not main or main == "PENDING":
                incomplete.append(task)
                continue
            answered += 1
            if not norm(frow.get(EXPOSURE)):
                incomplete.append(f"{task} (Vorkenntnis YES/NO fehlt)")
            if sheet == "Phase2_Fulltext":
                if main == "EXCLUDED" and not code:
                    incomplete.append(f"{task} (EX-Code fehlt)")
                if main in ("ANALYTIC_KEEP",) and not routes:
                    incomplete.append(f"{task} (Routen fehlen)")
            if sheet.endswith("_Candidates") and main == "INCLUDE":
                if not norm(frow.get("reviewer_evidence_supported")):
                    incomplete.append(f"{task} (Belegstützung fehlt)")
                if sheet == "RQ2_Candidates" and not norm(frow.get("reviewer_instance_origin")):
                    incomplete.append(f"{task} (Herkunft fehlt)")
        if not set(expected) >= set(o_by):
            issues.append(f"{sheet}: pack rows do not match the key")
    for sheet in (s for s in PACKS[PACK_NAMES.index(pack)][1] if is_added(s)):
        _, rows = read_sheet(filled, sheet)
        for r in rows:
            if not norm(r.get("record_id")):
                issues.append(f"{sheet}: added row without record_id")
            added_rows += 1
    return {"pack": pack, "answered": answered, "expected": len(entry["rows"]), "incomplete": incomplete,
            "issues": issues, "added_rows": added_rows}


def return_pack(args: argparse.Namespace) -> dict[str, Any]:
    d = Path(args.release_dir)
    log = _log(d)
    pack = _pack_name(args.pack)
    entry = log["packs"][pack]
    if not entry["released_utc"]:
        raise SystemExit(f"{pack} was never released")
    filled = Path(args.file)
    result = validate_pack(d, pack, filled)
    if result["issues"]:
        raise SystemExit("returned pack rejected:\n- " + "\n- ".join(result["issues"][:50]))
    if result["incomplete"] and not args.allow_incomplete:
        raise SystemExit(f"{len(result['incomplete'])} open rows, e.g. {', '.join(result['incomplete'][:10])} "
                         "(--allow-incomplete only with a documented reason)")
    dest = d / "returned" / f"{pack}.xlsx"
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(filled, dest)
    entry["returned_utc"] = now()
    entry["returned_sha256"] = sha256_file(dest)
    entry["returned_incomplete"] = len(result["incomplete"])
    if args.allow_incomplete:
        entry["incomplete_reason"] = args.allow_incomplete
    save_json(d / LOG_NAME, log)
    return result


# ---------------------------------------------------------------------------------------------------------------------
# merge into the step-32 workbook

def merge(args: argparse.Namespace) -> dict[str, Any]:
    d = Path(args.release_dir)
    key = load_json(d / KEY_DIR / "release_key.json")
    log = _log(d)
    source = Path(args.source)
    if sha256_file(source) != key["source_sha256"]:
        raise SystemExit(f"{source} is not the workbook the packs were made from")
    wb = load_workbook(source)
    written = 0
    added = 0
    missing_packs = []
    for pack, sheets, _, _ in PACKS:
        entry = log["packs"][pack]
        if not entry["rows"]:
            continue
        returned = d / "returned" / f"{pack}.xlsx"
        if not entry["returned_utc"] or not returned.exists():
            missing_packs.append(pack)
            continue
        if sha256_file(returned) != entry["returned_sha256"]:
            raise SystemExit(f"{pack}: returned file changed after return")
        task_map = {r["task_id"]: r for r in key["packs"][pack]["rows"]}
        for sheet in sheets:
            ws = wb[sheet]
            headers = [ws.cell(1, c).value for c in range(1, ws.max_column + 1)]
            col = {h: i + 1 for i, h in enumerate(headers) if h}
            if is_added(sheet):
                _, rows = read_sheet(returned, sheet)
                # the step-32 template row stays; added rows follow it
                next_row = ws.max_row + 1
                for r in rows:
                    for h, v in r.items():
                        if h in col and v not in (None, ""):
                            set_text(ws.cell(next_row, col[h]), v)
                    next_row += 1
                    added += 1
                continue
            id_col = col["record_id"] if sheet in ("Formal_Year", "Phase1_TKA", "Phase2_Fulltext") else col["candidate_id"]
            if EXPOSURE not in col:
                c = ws.max_column + 1
                ws.cell(1, c, EXPOSURE)
                col[EXPOSURE] = c
            rownum = {norm(ws.cell(r, id_col).value): r for r in range(2, ws.max_row + 1)}
            _, rows = read_sheet(returned, sheet)
            for r in rows:
                ident = task_map[norm(r["task_id"])]["id"]
                target = rownum.get(ident)
                if target is None:
                    raise SystemExit(f"{pack}: {ident} not found in {sheet} of {source}")
                for h, v in r.items():
                    if h.startswith("reviewer_") and h in col and v not in (None, ""):
                        set_text(ws.cell(target, col[h]), v)
                        written += 1
    if missing_packs and not args.allow_missing:
        raise SystemExit(f"not returned yet: {', '.join(missing_packs)}")
    meta = wb["_validation_metadata"]
    extra = {"release_schema": SCHEMA, "release_coverage": key["coverage"], "release_log_sha256": sha256_file(d / LOG_NAME),
             "release_merged_utc": now()}
    start = meta.max_row + 1
    for i, (k, v) in enumerate(extra.items()):
        meta.cell(start + i, 1, k)
        set_text(meta.cell(start + i, 2), v)
    out = Path(args.out)
    wb.save(out)
    return {"out": str(out), "sha256": sha256_file(out), "cells_written": written, "added_rows": added,
            "coverage": key["coverage"], "missing_packs": missing_packs}


# ---------------------------------------------------------------------------------------------------------------------
# adjudicated human reference

def gold(args: argparse.Namespace) -> dict[str, Any]:
    wb = load_workbook(args.completed_a)
    applied = 0
    if args.adjudication:
        _, rows = read_sheet(Path(args.adjudication), args.adjudication_sheet)
        for r in rows:
            value = r.get("adjudicated_value")
            if value in (None, ""):
                raise SystemExit(f"disagreement {r.get('unit')} {r.get('id')} {r.get('field')} has no adjudicated_value")
            sheet, ident, field = norm(r.get("unit")), norm(r.get("id")), norm(r.get("field"))
            ws = wb[sheet]
            headers = [ws.cell(1, c).value for c in range(1, ws.max_column + 1)]
            col = {h: i + 1 for i, h in enumerate(headers) if h}
            id_col = col["record_id"] if sheet in ("Formal_Year", "Phase1_TKA", "Phase2_Fulltext") else col["candidate_id"]
            target = next((x for x in range(2, ws.max_row + 1) if norm(ws.cell(x, id_col).value) == ident), None)
            if target is None:
                raise SystemExit(f"{sheet}: {ident} not in reviewer A's workbook")
            set_text(ws.cell(target, col[field]), value)
            if "reviewer_reason" in col and norm(r.get("adjudication_reason")):
                old = norm(ws.cell(target, col["reviewer_reason"]).value)
                set_text(ws.cell(target, col["reviewer_reason"]), (old + " | " if old else "") + "ADJ: " + norm(r.get("adjudication_reason")))
            applied += 1
    added_b = 0
    if args.completed_b:
        for unit in ("RQ1", "RQ2", "RQ3"):
            sheet = f"{unit}_Added"
            headers_b, rows_b = read_sheet(Path(args.completed_b), sheet)
            ws = wb[sheet]
            headers = [ws.cell(1, c).value for c in range(1, ws.max_column + 1)]
            col = {h: i + 1 for i, h in enumerate(headers) if h}
            nxt = ws.max_row + 1
            for r in rows_b:
                if not norm(r.get("record_id")):
                    continue
                for h, v in r.items():
                    if h in col and v not in (None, ""):
                        set_text(ws.cell(nxt, col[h]), ("[B] " + str(v)) if h == "reviewer_reason" else v)
                nxt += 1
                added_b += 1
    open_rows: dict[str, int] = {}
    for sheet, field in REQUIRED.items():
        ws = wb[sheet]
        headers = [ws.cell(1, c).value for c in range(1, ws.max_column + 1)]
        if field not in headers:
            continue
        c = headers.index(field) + 1
        open_rows[sheet] = sum(1 for x in range(2, ws.max_row + 1) if norm(ws.cell(x, c).value).upper() in ("", "PENDING", "UNCLEAR")
                               and norm(ws.cell(x, 1).value) not in ("", "NO_CANDIDATES"))
    meta = wb["_validation_metadata"]
    start = meta.max_row + 1
    for i, (k, v) in enumerate({"gold_built_utc": now(), "gold_adjudications_applied": applied,
                                "gold_reviewer_b_added_rows": added_b}.items()):
        meta.cell(start + i, 1, k)
        set_text(meta.cell(start + i, 2), v)
    wb.save(args.out)
    return {"out": args.out, "sha256": sha256_file(Path(args.out)), "adjudications_applied": applied,
            "reviewer_b_added_rows": added_b, "open_or_unclear_rows": open_rows}


# ---------------------------------------------------------------------------------------------------------------------

def main() -> None:
    ap = argparse.ArgumentParser(description="Blinded sequential release of the CTIpedia validation workbooks (B8)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("prepare", help="derive the release packs from a step-32 reviewer workbook")
    p.add_argument("--source", required=True, help="validation_reviewer_A.xlsx or _B.xlsx from step 32 (unchanged)")
    p.add_argument("--slot", required=True, choices=["A", "B", "a", "b"])
    p.add_argument("--out-dir", required=True)
    p.add_argument("--pdf-root", help="folder that resolves the Phase-2 PDF locators; the PDFs are copied under the task ID")
    p.add_argument("--seed", type=int, default=20261205)
    p.add_argument("--subset-fraction", type=float, help="partial double coding (B8 option c): share per stratum and track")
    p.add_argument("--subset-manifest", help="validation_study_sample_manifest.jsonl for the stratified subset")
    r = sub.add_parser("release", help="log the release of the next pack (only after the previous one was returned)")
    r.add_argument("--release-dir", required=True); r.add_argument("--pack", required=True)
    r.add_argument("--force", action="store_true", help="re-release the same pack (logged time is overwritten)")
    t = sub.add_parser("return", help="check and log a returned pack")
    t.add_argument("--release-dir", required=True); t.add_argument("--pack", required=True); t.add_argument("--file", required=True)
    t.add_argument("--allow-incomplete", metavar="REASON", help="accept open rows with a documented reason")
    m = sub.add_parser("merge", help="write the returned answers into a copy of the step-32 workbook")
    m.add_argument("--release-dir", required=True); m.add_argument("--source", required=True); m.add_argument("--out", required=True)
    m.add_argument("--allow-missing", action="store_true", help="merge although packs are not returned (interim check only)")
    g = sub.add_parser("gold", help="adjudicated human reference from reviewer A, adjudicated disagreements and added instances")
    g.add_argument("--completed-a", required=True); g.add_argument("--completed-b")
    g.add_argument("--adjudication", help="validation_disagreements.xlsx with the columns adjudicated_value (and adjudication_reason)")
    g.add_argument("--adjudication-sheet", default="disagreements")
    g.add_argument("--out", required=True)
    args = ap.parse_args()
    result = {"prepare": prepare, "release": release, "return": return_pack, "merge": merge, "gold": gold}[args.cmd](args)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if args.cmd == "prepare" and result.get("blocking"):
        print("NOT READY FOR RELEASE:\n- " + "\n- ".join(result["blocking"]), file=sys.stderr)
        sys.exit(3)


if __name__ == "__main__":
    main()
