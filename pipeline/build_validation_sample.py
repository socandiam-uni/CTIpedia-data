#!/usr/bin/env python3
from __future__ import annotations

"""Build the CTIpedia L1 human-validation package.

Validation v2 deliberately separates three study-level decision stages:
1) deterministic formal-year eligibility;
2) Phase-1 TKA screening (EX1 vs retain);
3) Phase-2 full-text eligibility/routing (especially EX2 and EX8).

The sample is drawn from both machine exclusions and retained records. Review workbooks
are blinded to automatic labels/strata. Automatic labels, population counts, sampling
fractions, and inverse-probability weights are stored only in separate audit artefacts.

Phase-3 instance validation is sampled independently from the study-gate sample.
"""

import argparse
import hashlib
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Iterable

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill, Protection
from openpyxl.worksheet.datavalidation import DataValidation

from pipeline_contracts import canonical_routes, phase2_human_override
from slr_core import load_jsonl, save_json, save_jsonl, write_xlsx

SCHEMA_VERSION = "ctipedia_validation_sample_v2"
DEFAULT_STUDY_QUOTAS = {
    "formal_ex6_year": 50,
    "phase1_ex1": 100,
    "phase1_retained_no_phase2": 25,
    "phase2_ex2": 50,
    "phase2_ex8": 50,
    "phase2_analytic_keep": 100,
    "phase2_other_nonanalytic": 25,
}


def canonical_hash(rows: Iterable[dict[str, Any]]) -> str:
    h = hashlib.sha256()
    for row in rows:
        payload = json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
        h.update(payload.encode("utf-8")); h.update(b"\n")
    return h.hexdigest()


def stable_key(seed: int, value: str) -> str:
    return hashlib.sha256(f"{seed}:{value}".encode("utf-8")).hexdigest()


def _rid(row: dict[str, Any]) -> str:
    return str(row.get("record_id") or "")


def _index(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {_rid(r): r for r in rows if _rid(r)}


def _formal_status(row: dict[str, Any] | None) -> str:
    if not row:
        return ""
    return str((row.get("formal_metadata") or {}).get("formal_eligibility_status") or row.get("formal_eligibility_status") or "")


def _phase1_ex1(row: dict[str, Any] | None) -> bool:
    if not row:
        return False
    s = row.get("screening") or {}
    return str(s.get("decision") or "").lower() == "exclude" and str(s.get("exclude_code") or "").upper() == "EX1"


def _phase2_disposition(row: dict[str, Any] | None) -> str:
    if not row:
        return ""
    return str((row.get("routing") or {}).get("disposition") or (row.get("phase2_decision") or {}).get("disposition") or "")


def _phase2_exclude(row: dict[str, Any] | None) -> str:
    if not row or phase2_human_override(row) is not None:
        # gate 15 OVERRIDE_KEEP: a person included the record; the model's code stays in the gate for the record
        return ""
    return str((row.get("fulltext_gate") or {}).get("exclude_code") or "").upper()


def classify_study_stratum(
    rid: str,
    formal: dict[str, dict[str, Any]],
    phase1: dict[str, dict[str, Any]],
    phase2: dict[str, dict[str, Any]],
) -> str:
    f, p1, p2 = formal.get(rid), phase1.get(rid), phase2.get(rid)
    if _formal_status(f) == "EX6_YEAR":
        return "formal_ex6_year"
    if _phase1_ex1(p1):
        return "phase1_ex1"
    if p1 and not p2:
        return "phase1_retained_no_phase2"
    ex = _phase2_exclude(p2)
    if ex == "EX2":
        return "phase2_ex2"
    if ex == "EX8":
        return "phase2_ex8"
    if _phase2_disposition(p2) == "ANALYTIC_KEEP":
        return "phase2_analytic_keep"
    if p2:
        return "phase2_other_nonanalytic"
    return "unclassified"


def _scale_quotas(sample_size: int) -> dict[str, int]:
    base_total = sum(DEFAULT_STUDY_QUOTAS.values())
    if sample_size == base_total:
        return dict(DEFAULT_STUDY_QUOTAS)
    scale = sample_size / base_total
    if sample_size < len(DEFAULT_STUDY_QUOTAS):
        # Fewer slots than strata: the "at least one per stratum" rule below cannot be
        # met and previously looped forever. Use largest-remainder allocation instead.
        raw = {k: v * scale for k, v in DEFAULT_STUDY_QUOTAS.items()}
        q = {k: int(x) for k, x in raw.items()}
        for k in sorted(raw, key=lambda k: (raw[k] - q[k], DEFAULT_STUDY_QUOTAS[k]), reverse=True):
            if sum(q.values()) >= max(sample_size, 0):
                break
            q[k] += 1
        return q
    q = {k: max(1, int(v * scale)) for k, v in DEFAULT_STUDY_QUOTAS.items()}
    while sum(q.values()) > sample_size:
        for k in reversed(list(q)):
            if q[k] > 1 and sum(q.values()) > sample_size:
                q[k] -= 1
    while sum(q.values()) < sample_size:
        for k in DEFAULT_STUDY_QUOTAS:
            q[k] += 1
            if sum(q.values()) >= sample_size:
                break
    return q


def allocate_study_sample(
    formal_rows: list[dict[str, Any]],
    phase1_rows: list[dict[str, Any]],
    phase2_rows: list[dict[str, Any]],
    *,
    sample_size: int,
    seed: int,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    formal, phase1, phase2 = _index(formal_rows), _index(phase1_rows), _index(phase2_rows)
    all_ids = sorted(set(formal) | set(phase1) | set(phase2))
    buckets: dict[str, list[str]] = defaultdict(list)
    for rid in all_ids:
        s = classify_study_stratum(rid, formal, phase1, phase2)
        if s != "unclassified":
            buckets[s].append(rid)
    for s in buckets:
        buckets[s].sort(key=lambda rid: stable_key(seed, f"{s}:{rid}"))

    quotas = _scale_quotas(sample_size)
    selected: list[tuple[str, str]] = []
    used: set[str] = set()
    shortfall = 0
    for s in DEFAULT_STUDY_QUOTAS:
        take = min(quotas[s], len(buckets.get(s, [])))
        for rid in buckets.get(s, [])[:take]:
            selected.append((rid, s)); used.add(rid)
        shortfall += quotas[s] - take

    if shortfall:
        remaining = []
        for s, ids in buckets.items():
            for rid in ids:
                if rid not in used:
                    remaining.append((rid, s))
        remaining.sort(key=lambda x: stable_key(seed + 1, f"{x[1]}:{x[0]}"))
        for rid, s in remaining[:shortfall]:
            selected.append((rid, s)); used.add(rid)

    realized = Counter(s for _, s in selected)
    population = {s: len(buckets.get(s, [])) for s in DEFAULT_STUDY_QUOTAS}
    # F07 (audit 06.11.2026): a stratum without population is named, never silently filled from other strata
    missing_strata = [s for s in DEFAULT_STUDY_QUOTAS if quotas.get(s, 0) > 0 and not population[s]]
    sample_rows = []
    for rid, s in selected:
        base = phase2.get(rid) or phase1.get(rid) or formal.get(rid) or {}
        sample_n = int(realized[s])
        pop_n = int(population[s])
        sample_rows.append({
            "record_id": rid,
            "title": base.get("title"),
            "year": base.get("year"),
            "venue": base.get("venue"),
            "validation_stratum": s,
            "population_n": pop_n,
            "sample_n": sample_n,
            "sampling_fraction": (sample_n / pop_n) if pop_n else None,
            "analysis_weight": (pop_n / sample_n) if sample_n else None,
        })
    sample_rows.sort(key=lambda r: stable_key(seed + 2, r["record_id"]))
    audit = {
        "requested_sample_size": sample_size,
        "realized_sample_size": len(sample_rows),
        "requested_quotas": quotas,
        "population_by_stratum": population,
        "sample_by_stratum": dict(realized),
        "missing_strata": missing_strata,
    }
    return sample_rows, audit


def _keywords(row: dict[str, Any]) -> str:
    v = row.get("keywords")
    if isinstance(v, list):
        return "; ".join(str(x) for x in v)
    return str(v or "")


def _pdf_locator(row: dict[str, Any]) -> str:
    candidates = [
        row.get("pdf_path"),
        (row.get("pdf") or {}).get("path") if isinstance(row.get("pdf"), dict) else None,
        (row.get("pdf_linkage") or {}).get("pdf_path") if isinstance(row.get("pdf_linkage"), dict) else None,
        (row.get("zotero") or {}).get("pdf_path") if isinstance(row.get("zotero"), dict) else None,
        row.get("fulltext_path"),
    ]
    return next((str(x) for x in candidates if x), "")


def build_study_sheets(
    sampled: list[dict[str, Any]],
    formal_rows: list[dict[str, Any]],
    phase1_rows: list[dict[str, Any]],
    phase2_rows: list[dict[str, Any]],
    phase1_continue_ids: set[str] | None = None,
    phase2_final_rows: list[dict[str, Any]] | None = None,
) -> tuple[dict[str, list[dict[str, Any]]], list[dict[str, Any]]]:
    """phase1_rows/phase2_rows: machine decisions (auto reference). phase1_continue_ids and phase2_final_rows: the
    decisions after review, stored separately (F07: raw machine and reviewed decision are not mixed)."""
    formal, phase1, phase2 = _index(formal_rows), _index(phase1_rows), _index(phase2_rows)
    phase2_final = _index(phase2_final_rows) if phase2_final_rows is not None else None
    sheets = {"Formal_Year": [], "Phase1_TKA": [], "Phase2_Fulltext": []}
    auto: list[dict[str, Any]] = []
    for sample in sampled:
        rid = sample["record_id"]
        f, p1, p2 = formal.get(rid), phase1.get(rid), phase2.get(rid)
        source = p2 or p1 or f or {}
        base = {
            "record_id": rid,
            "title": source.get("title"),
            "venue": source.get("venue"),
        }
        if f:
            fm = f.get("formal_metadata") or {}
            sheets["Formal_Year"].append({
                **base,
                "year_raw": fm.get("year_raw", f.get("year")),
                "year_verified": fm.get("year_verified"),
                "year_source": fm.get("year_source"),
                "year_verification_status": fm.get("year_verification_status"),
                "year_verification_note": fm.get("year_verification_note"),
            })
            auto.append({
                "unit": "FORMAL_YEAR", "record_id": rid, "candidate_id": rid,
                "auto_eligible": _formal_status(f) == "PASS",
                "auto_ex6_year": _formal_status(f) == "EX6_YEAR",
            })
        if p1:
            s = p1.get("screening") or {}
            sheets["Phase1_TKA"].append({
                **base,
                "keywords": _keywords(p1),
                "abstract": p1.get("abstract"),
            })
            auto.append({
                "unit": "PHASE1", "record_id": rid, "candidate_id": rid,
                "auto_include": not _phase1_ex1(p1),
                "auto_ex1": _phase1_ex1(p1),
                "auto_decision": s.get("decision"),
                "auto_exclude_code": s.get("exclude_code"),
                "reviewed_continue": (rid in phase1_continue_ids) if phase1_continue_ids is not None else None,
            })
        if p2:
            gate, routing = p2.get("fulltext_gate") or {}, p2.get("routing") or {}
            sheets["Phase2_Fulltext"].append({
                **base,
                "pdf_or_fulltext_locator": _pdf_locator(p2),
                "fulltext_quality_status": (p2.get("extraction_quality") or {}).get("status") if isinstance(p2.get("extraction_quality"), dict) else None,
            })
            fin = phase2_final.get(rid) if phase2_final is not None else None
            auto.append({
                "unit": "PHASE2", "record_id": rid, "candidate_id": rid,
                "auto_analytic_keep": _phase2_disposition(p2) == "ANALYTIC_KEEP",
                "auto_ex2": _phase2_exclude(p2) == "EX2",
                "auto_ex8": _phase2_exclude(p2) == "EX8",
                "auto_disposition": routing.get("disposition"),
                "auto_routes": canonical_routes(p2),
                "auto_exclude_code": gate.get("exclude_code"),
                "final_in_phase2_final": (fin is not None) if phase2_final is not None else None,
                "final_disposition": _phase2_disposition(fin) if fin else None,
                "final_exclude_code": _phase2_exclude(fin) if fin else None,
            })
    return sheets, auto


def flatten_atoms(path: str | None) -> dict[str, dict[str, dict[str, Any]]]:
    out: dict[str, dict[str, dict[str, Any]]] = defaultdict(dict)
    if not path:
        return out
    for rec in load_jsonl(path):
        rid = _rid(rec)
        for idx, atom in enumerate(rec.get("atoms") or [], 1):
            aid = str(atom.get("atom_id") or atom.get("id") or f"A{idx:04d}")
            out[rid][aid] = atom
    return out


def evidence_text(atom_index: dict[str, dict[str, dict[str, Any]]], rid: str, ids: list[str]) -> str:
    parts = []
    for aid in ids:
        atom = atom_index.get(rid, {}).get(str(aid))
        if atom:
            parts.append(f"{aid} | p.{atom.get('page') or ''} | {atom.get('section_hint') or ''} :: {atom.get('text') or ''}")
    return "\n".join(parts)


def _critical_instance(unit: str, item: dict[str, Any]) -> bool:
    if unit == "RQ1":
        levels = {str(x.get("level")) for x in item.get("source_reported_levels") or [] if isinstance(x, dict)}
        return item.get("definition_explicitness") == "strong_implicit" or item.get("definition_provenance") == "composite_synthesis" or "technical" in levels
    if unit == "RQ2":
        return str(item.get("feedback_status") or "") not in {"", "absent"} or bool(item.get("integrated_pathway_verified")) or bool(item.get("learning_loop_verified"))
    if unit == "RQ3":
        return item.get("evidence_level") == "EXPLICIT_FIELD_CLAIM" or bool(item.get("operational_value_evidence_present"))
    return False


def sample_instances(
    p3_rows: list[dict[str, Any]],
    atom_index: dict[str, dict[str, dict[str, Any]]],
    *,
    per_track: int,
    seed: int,
) -> tuple[dict[str, list[dict[str, Any]]], list[dict[str, Any]], dict[str, Any]]:
    pools: dict[str, list[dict[str, Any]]] = {"RQ1": [], "RQ2": [], "RQ3": []}
    auto: list[dict[str, Any]] = []
    for row in p3_rows:
        rid, title = _rid(row), row.get("title")
        for unit, key, id_key, text_key in [
            ("RQ1", "rq1_definition_instances", "definition_instance_id", "definition_text"),
            ("RQ2", "rq2_process_instances", "process_instance_id", "instance_description"),
            ("RQ3", "rq3_field_evolution_instances", "field_evolution_instance_id", "claim"),
        ]:
            for idx, item in enumerate(row.get(key) or [], 1):
                cid = str(item.get(id_key) or f"{rid}:{unit}:{idx:03d}")
                ids = [str(x) for x in item.get("evidence_atom_ids") or []]
                pools[unit].append({
                    "candidate_id": cid, "record_id": rid, "title": title,
                    "candidate_text": item.get(text_key), "evidence_quote": item.get("evidence_quote"),
                    "evidence_atom_ids": ids, "evidence_context": evidence_text(atom_index, rid, ids),
                    "_critical": _critical_instance(unit, item),
                })
                ref = {"unit": unit, "candidate_id": cid, "record_id": rid, "auto_positive": True, "auto_payload": item}
                if unit == "RQ2":  # re-audit N04: D41 origin as the synthesis counts it (blind: not in the reviewer sheet)
                    required = bool(row.get("rq2_instance_origin_required"))
                    origin = item.get("instance_origin")
                    ref["auto_instance_origin"] = origin if origin else ("unclear" if required else "legacy_without_origin")
                    ref["auto_origin_reference"] = item.get("origin_reference")
                    pools[unit][-1]["_non_own"] = ref["auto_instance_origin"] not in {"own_contribution", "legacy_without_origin"}
                auto.append(ref)

    sheets: dict[str, list[dict[str, Any]]] = {}
    audit: dict[str, Any] = {}
    for unit, pool in pools.items():
        # re-audit N04: RQ2 instances the pipeline does not count as own (D41) are a stratum of their own (up to 15 %),
        # so the review sees enough of them; the origin metrics are conditional on the pipeline's label, so the
        # stratification does not bias them
        non_own = sorted([x for x in pool if x.get("_non_own")], key=lambda x: stable_key(seed + 30, x["candidate_id"]))
        target_non_own = min(len(non_own), max(1, int(per_track * 0.15))) if non_own else 0
        chosen_non_own = non_own[:target_non_own]
        taken = {x["candidate_id"] for x in chosen_non_own}
        rest = [x for x in pool if x["candidate_id"] not in taken]
        critical = [x for x in rest if x["_critical"]]
        routine = [x for x in rest if not x["_critical"]]
        critical.sort(key=lambda x: stable_key(seed + 10, x["candidate_id"]))
        routine.sort(key=lambda x: stable_key(seed + 20, x["candidate_id"]))
        target_critical = min(len(critical), max(1, int(per_track * 0.30)))
        chosen = chosen_non_own + critical[:target_critical]
        need = max(0, per_track - len(chosen))
        chosen += routine[:need]
        if len(chosen) < per_track:
            chosen += critical[target_critical: target_critical + (per_track - len(chosen))]
        for x in chosen:
            x.pop("_critical", None)
            x.pop("_non_own", None)
        sheets[f"{unit}_Candidates"] = chosen[:per_track]
        audit[unit] = {"population": len(pool), "critical_population": len(critical), "sample": len(chosen[:per_track]), "critical_sample": target_critical}
        if unit == "RQ2":
            audit[unit].update({"non_own_population": len(non_own), "non_own_sample": len(chosen_non_own)})
    return sheets, auto, audit


def add_validation(ws, column: str, values: str, max_row: int) -> None:
    headers = [ws.cell(1, c).value for c in range(1, ws.max_column + 1)]
    if column not in headers or max_row < 2:
        return
    col = headers.index(column) + 1
    dv = DataValidation(type="list", formula1=f'"{values}"', allow_blank=True)
    ws.add_data_validation(dv)
    letter = ws.cell(1, col).column_letter
    dv.add(f"{letter}2:{letter}{max_row}")


def write_sheet(wb: Workbook, name: str, rows: list[dict[str, Any]], reviewer_headers: list[str]) -> None:
    ws = wb.create_sheet(name[:31])
    base_headers: list[str] = []
    for row in rows:
        for key in row:
            if key not in base_headers:
                base_headers.append(key)
    headers = base_headers + reviewer_headers
    if not rows:
        rows = [{"status": "NO_CANDIDATES"}]
        headers = ["status"] + reviewer_headers
    for c, h in enumerate(headers, 1):
        cell = ws.cell(1, c, h); cell.font = Font(bold=True); cell.fill = PatternFill("solid", fgColor="D9EAF7"); cell.protection = Protection(locked=True)
    for rno, row in enumerate(rows, 2):
        for c, h in enumerate(headers, 1):
            value = row.get(h, "")
            if isinstance(value, (dict, list)):
                value = json.dumps(value, ensure_ascii=False, sort_keys=True)
            cell = ws.cell(rno, c, value); cell.alignment = Alignment(wrap_text=True, vertical="top")
            editable = h.startswith("reviewer_")
            cell.protection = Protection(locked=not editable)
            if editable:
                cell.fill = PatternFill("solid", fgColor="FFF2CC")
    ws.freeze_panes = "A2"; ws.auto_filter.ref = ws.dimensions
    for c, h in enumerate(headers, 1):
        ws.column_dimensions[ws.cell(1, c).column_letter].width = 70 if h in {"title","abstract","candidate_text","evidence_quote","evidence_context","reviewer_reason","reviewer_codes_json"} else 24
    ws.protection.sheet = True; ws.protection.password = "ctipedia"


def write_reviewer_workbook(
    path: Path,
    study_sheets: dict[str, list[dict[str, Any]]],
    instance_sheets: dict[str, list[dict[str, Any]]],
    metadata: dict[str, Any],
) -> None:
    wb = Workbook(); wb.remove(wb.active)
    write_sheet(wb, "Formal_Year", study_sheets["Formal_Year"], ["reviewer_year_eligible","reviewer_year_verified","reviewer_confidence","reviewer_reason"])
    write_sheet(wb, "Phase1_TKA", study_sheets["Phase1_TKA"], ["reviewer_phase1_decision","reviewer_exclusion_code","reviewer_confidence","reviewer_reason"])
    write_sheet(wb, "Phase2_Fulltext", study_sheets["Phase2_Fulltext"], ["reviewer_phase2_disposition","reviewer_exclusion_code","reviewer_routes","reviewer_confidence","reviewer_reason"])
    for unit in ("RQ1","RQ2","RQ3"):
        # re-audit N04: RQ2 adds the blind D41 origin (the pipeline's origin stays in the auto reference)
        origin_cols = ["reviewer_instance_origin", "reviewer_origin_reference"] if unit == "RQ2" else []
        write_sheet(wb, f"{unit}_Candidates", instance_sheets.get(f"{unit}_Candidates", []), ["reviewer_include","reviewer_evidence_supported"] + origin_cols + ["reviewer_confidence","reviewer_codes_json","reviewer_reason"])
        write_sheet(wb, f"{unit}_Added", [{"record_id":"","added_instance_id":"","evidence_atom_ids":"","evidence_quote":"","reviewer_codes_json":"","reviewer_confidence":"","reviewer_reason":""}], ["reviewer_include"])

    for sheet in wb.sheetnames:
        ws = wb[sheet]
        add_validation(ws, "reviewer_year_eligible", "YES,NO,UNCLEAR,PENDING", ws.max_row)
        add_validation(ws, "reviewer_phase1_decision", "INCLUDE_CANDIDATE,MAYBE_FULLTEXT,EXCLUDE,UNCLEAR,PENDING", ws.max_row)
        add_validation(ws, "reviewer_phase2_disposition", "ANALYTIC_KEEP,BACKGROUND_KEEP,EXCLUDED,MANUAL_PENDING,REPAIR_PENDING,UNCLEAR,PENDING", ws.max_row)
        add_validation(ws, "reviewer_include", "INCLUDE,EXCLUDE,UNCLEAR,PENDING", ws.max_row)
        add_validation(ws, "reviewer_evidence_supported", "YES,NO,PARTIAL,UNCLEAR,PENDING", ws.max_row)
        add_validation(ws, "reviewer_confidence", "HIGH,MEDIUM,LOW", ws.max_row)
        add_validation(ws, "reviewer_instance_origin", "own_contribution,referenced_work,background_description,unclear,PENDING", ws.max_row)

    meta_ws = wb.create_sheet("_validation_metadata")
    for idx, (k, v) in enumerate(metadata.items(), 1):
        meta_ws.cell(idx, 1, k); meta_ws.cell(idx, 2, json.dumps(v, ensure_ascii=False, sort_keys=True) if isinstance(v, (dict, list)) else v)
    meta_ws.sheet_state = "hidden"
    wb.save(path)


def main() -> None:
    ap = argparse.ArgumentParser(description="Build CTIpedia L1 validation v2 sample")
    ap.add_argument("--formal-master", required=True, help="formal_metadata_master.jsonl")
    ap.add_argument("--phase1-master", required=True,
                    help="machine Phase-1 master with EVERY screened record incl. EX1 (phase1_screening_master.jsonl), never the CONTINUE file")
    ap.add_argument("--phase1-continue", help="Phase-1 CONTINUE after review: stored as reviewed_continue in the auto reference")
    ap.add_argument("--phase2-final", required=True)
    ap.add_argument("--phase2-machine", help="Phase-2 gate master before review (machine decisions, also of records the review stopped)")
    ap.add_argument("--phase3-master")
    ap.add_argument("--evidence-atoms")
    ap.add_argument("--output-dir", required=True)
    ap.add_argument("--study-sample-size", type=int, default=400)
    ap.add_argument("--instances-per-track", type=int, default=120)
    ap.add_argument("--seed", type=int, default=20261007)
    args = ap.parse_args()

    out = Path(args.output_dir); out.mkdir(parents=True, exist_ok=True)
    formal_rows = load_jsonl(args.formal_master)
    phase1_rows = load_jsonl(args.phase1_master)
    phase2_final_rows = load_jsonl(args.phase2_final)
    # F07 (audit 06.11.2026): the runner passed the Phase-1 CONTINUE file, which holds no EX1 record, so the
    # EX1 stratum (100 of 400) was empty and filled from other strata. Machine decisions of every record now.
    if str(args.phase1_master).endswith("_CONTINUE.jsonl"):
        raise SystemExit("--phase1-master is a CONTINUE file (no Phase-1 exclusions); pass the machine master phase1_screening_master.jsonl")
    machine_ex1 = sum(1 for r in phase1_rows if _phase1_ex1(r))
    phase1_continue_ids = ({_rid(r) for r in load_jsonl(args.phase1_continue)}
                           if args.phase1_continue and Path(args.phase1_continue).exists() else None)
    # machine Phase-2 decisions; records the review stopped are missing from the final master and come from here
    phase2_machine = _index(load_jsonl(args.phase2_machine)) if args.phase2_machine and Path(args.phase2_machine).exists() else {}
    phase2_rows = list(phase2_machine.values()) + [r for r in phase2_final_rows if _rid(r) not in phase2_machine]
    phase3_rows = load_jsonl(args.phase3_master) if args.phase3_master else []
    atoms = flatten_atoms(args.evidence_atoms)

    sampled, sample_audit = allocate_study_sample(
        formal_rows, phase1_rows, phase2_rows,
        sample_size=args.study_sample_size, seed=args.seed,
    )
    if machine_ex1 and not sample_audit["population_by_stratum"].get("phase1_ex1"):
        raise SystemExit(f"{machine_ex1} machine EX1 records but an empty EX1 stratum: wiring error (F07)")
    sample_audit["machine_phase1_ex1_records"] = machine_ex1
    sample_audit["phase2_decision_source"] = "machine (gate master) + final for records without machine row" if phase2_machine else "final"
    for s in sample_audit["missing_strata"]:
        print(f"WARNING: validation stratum {s} has no records in this population; its quota went to other strata", file=sys.stderr)
    study_sheets, auto_study = build_study_sheets(sampled, formal_rows, phase1_rows, phase2_rows,
                                                  phase1_continue_ids=phase1_continue_ids, phase2_final_rows=phase2_final_rows)
    instance_sheets, auto_instances, instance_audit = sample_instances(
        phase3_rows, atoms, per_track=args.instances_per_track, seed=args.seed
    ) if phase3_rows else ({f"{u}_Candidates":[] for u in ("RQ1","RQ2","RQ3")}, [], {})

    source_hashes = {
        "formal_sha256": canonical_hash(formal_rows),
        "phase1_sha256": canonical_hash(phase1_rows),
        "phase2_sha256": canonical_hash(phase2_final_rows),
        "phase2_machine_sha256": canonical_hash(list(phase2_machine.values())) if phase2_machine else None,
        "phase1_continue_sha256": canonical_hash(sorted(phase1_continue_ids)) if phase1_continue_ids is not None else None,
        "phase3_sha256": canonical_hash(phase3_rows) if phase3_rows else None,
        "study_sample_sha256": canonical_hash(sampled),
    }
    metadata = {
        "schema_version": SCHEMA_VERSION,
        "seed": args.seed,
        "study_sample_size": len(sampled),
        "instances_per_track": args.instances_per_track,
        **source_hashes,
    }

    save_jsonl(out / "validation_study_sample_manifest.jsonl", sampled)
    save_jsonl(out / "validation_auto_reference.jsonl", auto_study + auto_instances)
    save_json(out / "validation_sampling_audit.json", {
        **metadata, "study_sampling": sample_audit, "instance_sampling": instance_audit,
        "blinding": "reviewer workbooks exclude auto labels, auto strata, and sampling weights",
    })
    write_xlsx(sampled, out / "validation_study_sample_manifest.xlsx", [(k,k) for k in [
        "record_id","title","year","venue","validation_stratum","population_n","sample_n","sampling_fraction","analysis_weight"
    ]], sheet_name="sample_audit")
    write_reviewer_workbook(out / "validation_reviewer_A.xlsx", study_sheets, instance_sheets, {**metadata, "reviewer_slot":"A"})
    write_reviewer_workbook(out / "validation_reviewer_B.xlsx", study_sheets, instance_sheets, {**metadata, "reviewer_slot":"B"})
    print(json.dumps({"schema_version":SCHEMA_VERSION,"study_sampling":sample_audit,"instance_sampling":instance_audit,**source_hashes}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
