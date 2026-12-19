#!/usr/bin/env python3
"""Compare two runs of the same papers: main vs. the GROBID citation layer (this branch).

    python compare_l7_architectures.py --baseline-run ..\\results\\l7_e2e_pilot_24 ^
        --grobid-run ..\\results\\l7_e2e_pilot_24_grobid --output-dir ..\\results\\l7_architecture_comparison

Works on whatever both runs have produced so far (missing steps are reported, not fatal).
Nothing is changed in either run. Both runs use the classic extractor, so chunks, atoms and
the Phase-2/3 requests must be the same; the branch adds the citation layer (reference list
and citations on the chunks, RQ1 origins) and the document abstracts of step 00d. Per record
and in total:

  Phase 1       abstracts from the APIs (step 00b, must be the same in both runs), abstract the
                model saw (GROBID run: document abstract action of step 00d), decision,
                exclusion, routing to Phase 2
  Extraction    chunk texts the same in both runs (chunk id, page, text hash), chunks, page
                coverage; GROBID run: citation layer status, identity check, callouts on chunks
  M2 coverage   share of the 942 coded M2 quotes (protocol/M2_open_coding_pilot_24_coded.csv)
                found in the chunk corpus, in the semantic candidates and in the evidence atoms
                (5-gram match >= 0.8 after normalisation) - the human-coded ground truth
  Atoms         atom texts the same in both runs, atoms, atoms with resolved citations
  Requests      model requests per stage: the same body in both runs (custom_id), differing,
                only in one run. Same requests mean that differences in the answers are model
                variance (test-retest), not an effect of the code.
  Phase 2 gate  S0, exclusion code, A1/A2/B routes, disposition
  Phase 3       RQ1 definitions (explicit/implicit, provenance, origin resolution, families),
                RQ2/RQ3 instance counts
  Tokens        input/output tokens of the batch results per stage

Outputs: architecture_comparison.xlsx (one sheet per block), architecture_comparison_summary.json,
architecture_comparison_report.md.
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Iterable

LABELS = ("classic", "grobid")
STEP_FILES = {
    "phase1_master": "00_phase1_import/phase1_screening_master.jsonl",
    "phase1_reviewed": "00_phase1_reviewed/phase1_screening_master_CONTINUE.jsonl",
    "api_abstracts": "00b_abstract_enrichment/phase1_input_abstracts_enriched.jsonl",
    "document_abstracts": "00d_document_abstract_enrichment/document_abstract_report.jsonl",
    "chunks": "02_fulltext_chunks/phase2_fulltext_chunks.jsonl",
    "chunks_ready": "02c_fulltext_chunks_ready/phase2_fulltext_chunks_READY.jsonl",
    "semantic": "03_semantic_candidates_reviewed/phase2_semantic_candidates_CONTINUE.jsonl",
    "semantic_raw": "03_semantic_candidates/phase2_semantic_candidates.jsonl",
    "atoms": "04_evidence_atoms_reviewed/phase2_evidence_atoms_CONTINUE.jsonl",
    "atoms_raw": "04_evidence_atoms/phase2_evidence_atoms.jsonl",
    "phase2_master": "06_phase2_gate_imported/phase2_fulltext_master.jsonl",
    "phase2_final": "07_phase2_final/phase2_fulltext_master_FINAL.jsonl",
    "rq1": "08_phase3_rq1/phase3_rq1_definitions_master.jsonl",
    "rq2": "09_phase3_rq2/phase3_rq2_process_master.jsonl",
    "rq3": "10_phase3_rq3/phase3_rq3_field_evolution_master.jsonl",
    "rq1_families": "14_phase4_rq1_concept/rq1_definition_instance_corpus.jsonl",
}
API_ABSTRACT_REPORT = "00b_abstract_enrichment/abstract_enrichment_report.json"
REQUEST_FILES = {
    "phase1": "00_phase1_export/phase1_openai_batch.jsonl",
    "phase2": "05_phase2_gate_export/phase2_openai_batch.jsonl",
    "rq1": "08_phase3_rq1/phase3_rq1_openai_batch.jsonl",
    "rq2": "09_phase3_rq2/phase3_rq2_openai_batch.jsonl",
    "rq3": "10_phase3_rq3/phase3_rq3_openai_batch.jsonl",
}
BATCH_FILES = {
    "phase1": "00_phase1_export/phase1_openai_batch_results.jsonl",
    "phase2": "05_phase2_gate_export/phase2_openai_batch_results.jsonl",
    "rq1": "08_phase3_rq1/phase3_rq1_batch_results.jsonl",
    "rq2": "09_phase3_rq2/phase3_rq2_batch_results.jsonl",
    "rq3": "10_phase3_rq3/phase3_rq3_batch_results.jsonl",
}


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    with path.open("r", encoding="utf-8-sig") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def by_id(rows: Iterable[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {str(r.get("record_id")): r for r in rows if r.get("record_id")}


def first_existing(run: Path, *keys: str) -> tuple[str | None, list[dict[str, Any]]]:
    for key in keys:
        rows = load_jsonl(run / STEP_FILES[key])
        if rows:
            return key, rows
    return None, []


def tokens(text: str) -> list[str]:
    text = unicodedata.normalize("NFKC", str(text or "")).casefold()
    text = re.sub(r"(\w)[-­]\s+(\w)", r"\1\2", text)  # hyphenation at line ends
    return re.findall(r"[a-z0-9]+", text)


def shingles(toks: list[str], n: int = 5) -> set[tuple[str, ...]]:
    return {tuple(toks[i:i + n]) for i in range(max(0, len(toks) - n + 1))}


class TextIndex:
    """Normalized texts of one record; a quote is found when >= 80 % of its 5-grams occur."""

    def __init__(self, texts: Iterable[str]):
        self.shingles: set[tuple[str, ...]] = set()
        self.joined = " "
        for t in texts:
            toks = tokens(t)
            self.shingles |= shingles(toks)
            self.joined += " ".join(toks) + " "

    def coverage(self, quote: str) -> float:
        toks = tokens(quote)
        if not toks:
            return 0.0
        if len(toks) < 5:
            return 1.0 if f" {' '.join(toks)} " in self.joined else 0.0
        q = shingles(toks)
        return sum(1 for s in q if s in self.shingles) / len(q)


def chunk_texts(rec: dict[str, Any]) -> list[str]:
    return [str(c.get("text") or "") for c in rec.get("chunks") or []]


def window_texts(rec: dict[str, Any]) -> list[str]:
    return [str(w.get("text") or "") for w in rec.get("windows") or []]


def atom_texts(rec: dict[str, Any]) -> list[str]:
    return [str(a.get("text") or "") for a in rec.get("atoms") or []]


def record_ids(runs: dict[str, Path]) -> list[str]:
    ids: list[str] = []
    for run in runs.values():
        for key in ("phase1_master", "chunks", "phase2_master"):
            for rid in by_id(load_jsonl(run / STEP_FILES[key])):
                if rid not in ids:
                    ids.append(rid)
    return ids


def api_abstract_state(rec: dict[str, Any] | None) -> str | None:
    """Result of step 00b for one record: has_abstract, filled:<source>, missing:<reason>; None = no record."""
    if rec is None:
        return None
    info = rec.get("abstract_enrichment")
    if not isinstance(info, dict):
        return "has_abstract"
    if info.get("status") == "filled":
        return f"filled:{info.get('source')}"
    return f"missing:{info.get('reason')}"


def api_abstract_summary(runs: dict[str, Path], ids: list[str]) -> dict[str, Any]:
    """Step 00b (API abstracts, PR #25) must give both runs the same Phase-1 input."""
    out: dict[str, Any] = {}
    recs = {lab: by_id(load_jsonl(run / STEP_FILES["api_abstracts"])) for lab, run in runs.items()}
    for lab, run in runs.items():
        rep_path = run / API_ABSTRACT_REPORT
        rep = json.loads(rep_path.read_text(encoding="utf-8")) if rep_path.exists() else {}
        out[f"{lab}_step_present"] = bool(recs[lab])
        out[f"{lab}_missing_before"] = rep.get("missing_before")
        out[f"{lab}_filled"] = rep.get("filled_total")
        out[f"{lab}_filled_by_source"] = rep.get("filled_by_source") or {}
        out[f"{lab}_keys_present"] = rep.get("keys_present") or {}
    differing = []
    if recs["classic"] and recs["grobid"]:
        for rid in ids:
            a, b = recs["classic"].get(rid), recs["grobid"].get(rid)
            if a is None and b is None:
                continue
            if api_abstract_state(a) != api_abstract_state(b) or str((a or {}).get("abstract") or "") != str((b or {}).get("abstract") or ""):
                differing.append(rid)
    out["records_differing"] = differing
    out["identical"] = bool(recs["classic"] and recs["grobid"] and not differing)
    out["keys_present_equal"] = out["classic_keys_present"] == out["grobid_keys_present"]
    return out


def phase1_rows(runs: dict[str, Path], ids: list[str]) -> list[dict[str, Any]]:
    masters = {lab: by_id(load_jsonl(run / STEP_FILES["phase1_master"])) for lab, run in runs.items()}
    api = {lab: by_id(load_jsonl(run / STEP_FILES["api_abstracts"])) for lab, run in runs.items()}
    enrich = by_id(load_jsonl(runs["grobid"] / STEP_FILES["document_abstracts"]))
    rows = []
    for rid in ids:
        row: dict[str, Any] = {"record_id": rid}
        for lab in LABELS:
            row[f"{lab}_api_abstract_00b"] = api_abstract_state(api[lab].get(rid)) if api[lab] else "step_missing"
        row["api_abstract_same"] = (row["classic_api_abstract_00b"] == row["grobid_api_abstract_00b"]
                                    and str((api["classic"].get(rid) or {}).get("abstract") or "") == str((api["grobid"].get(rid) or {}).get("abstract") or ""))
        e = enrich.get(rid) or {}
        row["grobid_abstract_action"] = e.get("enrichment_action")
        row["grobid_abstract_reason"] = e.get("enrichment_reason")
        for lab in LABELS:
            m = masters[lab].get(rid) or {}
            scr = m.get("screening") or {}
            rt = m.get("routing") or {}
            row[f"{lab}_title"] = row.get(f"{lab}_title") or m.get("title")
            row[f"{lab}_abstract_chars"] = len(str(m.get("abstract") or "")) if m else None
            row[f"{lab}_decision"] = scr.get("decision")
            row[f"{lab}_exclude_code"] = scr.get("exclude_code")
            row[f"{lab}_to_phase2"] = rt.get("to_phase2")
            row[f"{lab}_priority"] = rt.get("phase2_priority")
        row["decision_changed"] = bool(row["classic_decision"] and row["grobid_decision"] and row["classic_decision"] != row["grobid_decision"])
        row["routing_changed"] = row["classic_to_phase2"] is not None and row["grobid_to_phase2"] is not None and row["classic_to_phase2"] != row["grobid_to_phase2"]
        rows.append(row)
    return rows


def _chunk_keys(rec: dict[str, Any]) -> list[tuple[Any, ...]]:
    return [(c.get("chunk_id"), c.get("page"), c.get("text_hash") or c.get("text")) for c in rec.get("chunks") or []]


def extraction_rows(runs: dict[str, Path], ids: list[str]) -> list[dict[str, Any]]:
    recs = {lab: by_id(first_existing(run, "chunks_ready", "chunks")[1]) for lab, run in runs.items()}
    rows = []
    for rid in ids:
        row: dict[str, Any] = {"record_id": rid}
        for lab in LABELS:
            r = recs[lab].get(rid)
            if not r:
                continue
            st = r.get("stats") or {}
            chunks = r.get("chunks") or []
            row[f"{lab}_chunks"] = len(chunks)
            row[f"{lab}_chars"] = sum(len(str(c.get("text") or "")) for c in chunks)
            row[f"{lab}_page_coverage"] = st.get("page_coverage_ratio")
            row[f"{lab}_coverage_status"] = st.get("coverage_status")
            if lab == "grobid":
                row["grobid_citation_layer_status"] = st.get("citation_layer_status")
                row["grobid_identity_status"] = st.get("grobid_identity_status")
                row["grobid_bibliography_entries"] = st.get("grobid_bibliography_entries")
                row["grobid_tei_callouts"] = st.get("grobid_tei_callouts")
                row["grobid_callouts_on_chunks"] = st.get("grobid_callouts_on_chunks")
                row["grobid_callouts_on_chunks_share"] = st.get("grobid_callouts_on_chunks_share")
                row["grobid_cited_references"] = st.get("grobid_cited_references")
                row["grobid_bibliography_in_corpus"] = st.get("grobid_bibliography_in_corpus")
        if rid in recs["classic"] and rid in recs["grobid"]:
            row["chunk_texts_same"] = _chunk_keys(recs["classic"][rid]) == _chunk_keys(recs["grobid"][rid])
        rows.append(row)
    return rows


def m2_rows(runs: dict[str, Path], coded_csv: Path | None) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    if not coded_csv or not coded_csv.exists():
        return [], []
    with coded_csv.open("r", encoding="utf-8-sig", newline="") as fh:
        quotes = [r for r in csv.DictReader(fh) if (r.get("exact_quote") or "").strip()]
    levels = {"chunks": ("chunks_ready", "chunks", chunk_texts), "candidates": ("semantic", "semantic_raw", window_texts),
              "atoms": ("atoms", "atoms_raw", atom_texts)}
    index: dict[tuple[str, str], dict[str, TextIndex]] = {}
    for lab, run in runs.items():
        for level, (k1, k2, fn) in levels.items():
            _, rows = first_existing(run, k1, k2)
            index[(lab, level)] = {str(r.get("record_id")): TextIndex(fn(r)) for r in rows}
    detail = []
    for q in quotes:
        rid = str(q.get("record_id") or "")
        row: dict[str, Any] = {"record_id": rid, "page": q.get("page"), "support_type": q.get("support_type"),
                               "open_code": q.get("open_code"), "quote": q.get("exact_quote")}
        for lab in LABELS:
            for level in levels:
                idx = index[(lab, level)].get(rid)
                row[f"{lab}_{level}"] = None if idx is None else round(idx.coverage(q["exact_quote"]), 3)
        detail.append(row)
    summary = []
    per_record: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in detail:
        per_record[row["record_id"]].append(row)
    for rid, rows in [("ALL", detail)] + sorted(per_record.items()):
        s: dict[str, Any] = {"record_id": rid, "quotes": len(rows)}
        for lab in LABELS:
            for level in levels:
                vals = [r[f"{lab}_{level}"] for r in rows if r[f"{lab}_{level}"] is not None]
                s[f"{lab}_{level}_found"] = sum(1 for v in vals if v >= 0.8) if vals else None
                s[f"{lab}_{level}_rate"] = round(sum(1 for v in vals if v >= 0.8) / len(vals), 3) if vals else None
        summary.append(s)
    return summary, detail


def atom_rows(runs: dict[str, Path], ids: list[str]) -> list[dict[str, Any]]:
    recs = {lab: by_id(first_existing(run, "atoms", "atoms_raw")[1]) for lab, run in runs.items()}
    rows = []
    for rid in ids:
        row: dict[str, Any] = {"record_id": rid}
        for lab in LABELS:
            atoms = (recs[lab].get(rid) or {}).get("atoms")
            if atoms is None:
                continue
            row[f"{lab}_atoms"] = len(atoms)
            row[f"{lab}_atoms_with_citations"] = sum(1 for a in atoms if a.get("citations"))
            row[f"{lab}_middle_atoms"] = sum(1 for a in atoms if a.get("document_quarter") in {"Q2", "Q3"})
            row[f"{lab}_pages_with_atoms"] = len({a.get("page") for a in atoms})
        a_rec, b_rec = recs["classic"].get(rid), recs["grobid"].get(rid)
        if a_rec is not None and b_rec is not None:
            def keys(rec: dict[str, Any]) -> list[tuple[Any, ...]]:
                return [(a.get("atom_id"), a.get("source_chunk_id"), a.get("text")) for a in rec.get("atoms") or []]
            row["atom_texts_same"] = keys(a_rec) == keys(b_rec)
        rows.append(row)
    return rows


def request_rows(runs: dict[str, Path]) -> list[dict[str, Any]]:
    """Model requests per stage: same body (canonical JSON) in both runs, differing, or only in one."""
    rows = []
    for stage, rel in REQUEST_FILES.items():
        bodies = {lab: {str(r.get("custom_id")): json.dumps(r.get("body"), sort_keys=True, ensure_ascii=False)
                        for r in load_jsonl(run / rel)} for lab, run in runs.items()}
        a, b = bodies["classic"], bodies["grobid"]
        if not a and not b:
            continue
        both = sorted(set(a) & set(b))
        differing = [cid for cid in both if a[cid] != b[cid]]
        rows.append({"stage": stage, "requests_classic": len(a), "requests_grobid": len(b), "in_both": len(both),
                     "same_body": len(both) - len(differing), "differing": len(differing),
                     "differing_custom_ids": differing, "only_classic": sorted(set(a) - set(b)), "only_grobid": sorted(set(b) - set(a))})
    return rows


def _routes(rec: dict[str, Any]) -> str:
    rt = rec.get("routing") or {}
    routes = [name for name, key in (("A1", "to_a1_rq1_definition_corpus"), ("A2", "to_a2_rq2_process_corpus"), ("B", "to_b_rq3_field_mapping_corpus")) if rt.get(key)]
    return ";".join(routes)


def gate_rows(runs: dict[str, Path], ids: list[str]) -> list[dict[str, Any]]:
    recs = {lab: by_id(first_existing(run, "phase2_final", "phase2_master")[1]) for lab, run in runs.items()}
    rows = []
    for rid in ids:
        row: dict[str, Any] = {"record_id": rid}
        for lab in LABELS:
            r = recs[lab].get(rid)
            if not r:
                continue
            gate = r.get("fulltext_gate") or {}
            row[f"{lab}_S0"] = gate.get("S0_pass")
            row[f"{lab}_exclude_code"] = gate.get("exclude_code")
            row[f"{lab}_routes"] = _routes(r)
            row[f"{lab}_disposition"] = (r.get("routing") or {}).get("disposition")
        if "classic_routes" in row and "grobid_routes" in row:
            row["routes_changed"] = row["classic_routes"] != row["grobid_routes"]
            row["exclusion_changed"] = row["classic_exclude_code"] != row["grobid_exclude_code"]
        rows.append(row)
    return rows


def _norm_def(text: Any) -> str:
    return " ".join(tokens(str(text or "")))


def phase3_rows(runs: dict[str, Path], ids: list[str]) -> list[dict[str, Any]]:
    rq = {(lab, k): by_id(load_jsonl(run / STEP_FILES[k])) for lab, run in runs.items() for k in ("rq1", "rq2", "rq3")}
    rows = []
    for rid in ids:
        row: dict[str, Any] = {"record_id": rid}
        defs: dict[str, set[str]] = {}
        for lab in LABELS:
            r1 = rq[(lab, "rq1")].get(rid)
            if r1 is not None:
                d = r1.get("definition_instances") or []
                defs[lab] = {_norm_def(x.get("definition_text")) for x in d}
                row[f"{lab}_definitions"] = len(d)
                row[f"{lab}_explicit"] = sum(1 for x in d if x.get("definition_explicitness") == "explicit")
                row[f"{lab}_cited_provenance"] = sum(1 for x in d if x.get("definition_provenance") in {"cited_source", "composite_synthesis"})
                row[f"{lab}_origin_resolved"] = sum(1 for x in d if x.get("origin_resolution_status") == "resolved")
                row[f"{lab}_family_methods"] = dict(Counter(str(x.get("family_match_method")) for x in d))
                row[f"{lab}_rejected_candidates"] = len(r1.get("rejected_definition_candidates") or [])
            r2 = rq[(lab, "rq2")].get(rid)
            if r2 is not None:
                row[f"{lab}_rq2_instances"] = len(r2.get("process_instances") or [])
            r3 = rq[(lab, "rq3")].get(rid)
            if r3 is not None:
                row[f"{lab}_rq3_instances"] = len(r3.get("field_evolution_instances") or [])
        if len(defs) == 2:
            row["same_definition_texts"] = len(defs["classic"] & defs["grobid"])
        rows.append(row)
    return rows


def family_summary(runs: dict[str, Path], ids: list[str]) -> dict[str, Any]:
    """Distinct RQ1 definition families per run, and definitions grouped across papers by a bare
    reference number such as "[1]". Since PR #24 such a marker stays inside its paper in both
    architectures, so the count must be 0; more means the run used code without PR #24."""
    from phase3_extract_rq1_definitions import _bare_reference_marker  # noqa: PLC0415

    wanted = set(ids)
    out: dict[str, Any] = {}
    for lab, run in runs.items():
        defs = [d for r in load_jsonl(run / STEP_FILES["rq1"]) if str(r.get("record_id")) in wanted
                for d in r.get("definition_instances") or []]
        out[f"{lab}_definition_families"] = len({d.get("definition_family_id") for d in defs if d.get("definition_family_id")})
        out[f"{lab}_bare_marker_cross_paper_definitions"] = sum(
            1 for d in defs if d.get("family_match_method") == "normalized_cited_source_candidate"
            and _bare_reference_marker(d.get("cited_source")))
        out[f"{lab}_family_methods"] = dict(Counter(str(d.get("family_match_method")) for d in defs))
    return out


def token_rows(runs: dict[str, Path]) -> list[dict[str, Any]]:
    rows = []
    for stage, rel in BATCH_FILES.items():
        row: dict[str, Any] = {"stage": stage}
        for lab, run in runs.items():
            lines = load_jsonl(run / rel)
            if not lines:
                continue
            inp = out = cached = 0
            for line in lines:
                usage = (((line.get("response") or {}).get("body") or {}).get("usage") or {})
                inp += int(usage.get("input_tokens") or 0)
                out += int(usage.get("output_tokens") or 0)
                cached += int(((usage.get("input_tokens_details") or {}).get("cached_tokens")) or 0)
            row[f"{lab}_requests"] = len(lines)
            row[f"{lab}_input_tokens"] = inp
            row[f"{lab}_output_tokens"] = out
            row[f"{lab}_cached_input_tokens"] = cached
        rows.append(row)
    return rows


def inventory(runs: dict[str, Path]) -> list[dict[str, Any]]:
    rows = []
    for key, rel in {**STEP_FILES, **{f"batch_{k}": v for k, v in BATCH_FILES.items()}}.items():
        row: dict[str, Any] = {"artifact": key, "path": rel}
        for lab, run in runs.items():
            p = run / rel
            row[f"{lab}_rows"] = len(load_jsonl(p)) if p.exists() else None
        rows.append(row)
    return rows


def write_workbook(path: Path, sheets: dict[str, list[dict[str, Any]]]) -> None:
    from openpyxl import Workbook  # noqa: PLC0415
    from openpyxl.styles import Font  # noqa: PLC0415

    from slr_core import _xlsx_safe  # noqa: PLC0415 - same cell sanitising as every review workbook

    wb = Workbook()
    wb.remove(wb.active)
    for name, rows in sheets.items():
        ws = wb.create_sheet(name[:31])
        cols: list[str] = []
        for r in rows:
            for k in r:
                if k not in cols:
                    cols.append(k)
        ws.append(cols or ["(no data)"])
        for cell in ws[1]:
            cell.font = Font(bold=True)
        for r in rows:
            ws.append([_xlsx_safe(r.get(c)) if isinstance(r.get(c), (dict, list, str)) else r.get(c) for c in cols])
        ws.freeze_panes = "B2"
    wb.save(path)


def api_abstract_line(api_abs: dict[str, Any]) -> str:
    """Report line on step 00b: same API abstracts in both runs, or why not."""
    def part(lab: str) -> str:
        if not api_abs[f"{lab}_step_present"]:
            return "Schritt fehlt"
        return f"{api_abs[f'{lab}_filled']} von {api_abs[f'{lab}_missing_before']} gefüllt {api_abs[f'{lab}_filled_by_source']}"
    line = f"- Abstracts aus den APIs (Schritt 00b, PR #25): klassisch {part('classic')}; GROBID {part('grobid')}."
    if not (api_abs["classic_step_present"] and api_abs["grobid_step_present"]):
        return (line + " Ein Lauf hat Schritt 00b nicht (Code vor PR #25 oder $ENRICH_ABSTRACTS = $false): Phase-1-Unterschiede"
                " können auch daher kommen.")
    if api_abs["identical"]:
        return line + " In beiden Läufen gleich: ja."
    diff = api_abs["records_differing"]
    text = (line + f" In beiden Läufen gleich: NEIN ({len(diff)} Records: {', '.join(diff[:6])}{' …' if len(diff) > 6 else ''})."
            " Phase-1-Unterschiede dieser Records sind kein Architektureffekt.")
    if not api_abs["keys_present_equal"]:
        text += f" Grund: andere API-Keys (klassisch {api_abs['classic_keys_present']}, GROBID {api_abs['grobid_keys_present']})."
    else:
        text += " Abhilfe beim nächsten Mal: results\\_abstract_cache vom ersten Rechner auf den zweiten kopieren, bevor dort Schritt 00b läuft."
    return text


def _rate(rows: list[dict[str, Any]], key: str) -> Any:
    return next((r.get(key) for r in rows if r.get("record_id") == "ALL"), None)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--baseline-run", required=True, help="run folder of the classic architecture (main)")
    ap.add_argument("--grobid-run", required=True, help="run folder of the GROBID architecture (this branch)")
    ap.add_argument("--m2-coded", default=str(Path(__file__).resolve().parents[1] / "protocol" / "M2_open_coding_pilot_24_coded.csv"))
    ap.add_argument("--output-dir", required=True)
    args = ap.parse_args(argv)
    runs = {"classic": Path(args.baseline_run), "grobid": Path(args.grobid_run)}
    for lab, run in runs.items():
        if not run.exists():
            raise SystemExit(f"{lab} run folder not found: {run}")
    out = Path(args.output_dir)
    out.mkdir(parents=True, exist_ok=True)

    ids = record_ids(runs)
    p1 = phase1_rows(runs, ids)
    ex = extraction_rows(runs, ids)
    m2_sum, m2_detail = m2_rows(runs, Path(args.m2_coded) if args.m2_coded else None)
    at = atom_rows(runs, ids)
    gt = gate_rows(runs, ids)
    p3 = phase3_rows(runs, ids)
    tk = token_rows(runs)
    rq = request_rows(runs)
    inv = inventory(runs)

    def total(rows: list[dict[str, Any]], key: str) -> int:
        return sum(int(r.get(key) or 0) for r in rows)

    api_abs = api_abstract_summary(runs, ids)
    summary = {
        "records": len(ids),
        "phase1": {
            "api_abstracts_00b": api_abs,
            "document_abstract_actions": dict(Counter(str(r["grobid_abstract_action"]) for r in p1 if r.get("grobid_abstract_action"))),
            "decisions": {lab: dict(Counter(str(r.get(f"{lab}_decision")) for r in p1 if r.get(f"{lab}_decision"))) for lab in LABELS},
            "decision_changed": sum(1 for r in p1 if r["decision_changed"]),
            "decision_changed_after_enrichment": sum(1 for r in p1 if r["decision_changed"] and str(r.get("grobid_abstract_action") or "").startswith(("filled", "replaced"))),
            "decision_changed_with_api_abstract_difference": sum(1 for r in p1 if r["decision_changed"] and not r["api_abstract_same"]),
            "routing_to_phase2_changed": sum(1 for r in p1 if r["routing_changed"]),
        },
        "extraction": {
            "chunk_texts_same_records": sum(1 for r in ex if r.get("chunk_texts_same") is True),
            "chunk_texts_differing_records": [r["record_id"] for r in ex if r.get("chunk_texts_same") is False],
            **{f"{lab}_{k}": total(ex, f"{lab}_{k}") for lab in LABELS for k in ("chunks", "chars")},
            "citation_layer_status": dict(Counter(str(r.get("grobid_citation_layer_status")) for r in ex if "grobid_chunks" in r)),
            "identity_doi_mismatch": [r["record_id"] for r in ex if r.get("grobid_identity_status") == "doi_mismatch"],
            **{k: total(ex, f"grobid_{k}") for k in ("tei_callouts", "callouts_on_chunks", "bibliography_entries", "cited_references", "bibliography_in_corpus")},
        },
        "requests": {r["stage"]: {k: r[k] for k in ("in_both", "same_body", "differing", "differing_custom_ids", "only_classic", "only_grobid")} for r in rq},
        "m2_quote_coverage": {f"{lab}_{level}_rate": _rate(m2_sum, f"{lab}_{level}_rate") for lab in LABELS for level in ("chunks", "candidates", "atoms")},
        "m2_quotes": len(m2_detail),
        "atoms": {**{f"{lab}_{k}": total(at, f"{lab}_{k}") for lab in LABELS for k in ("atoms", "atoms_with_citations", "middle_atoms")},
                  "atom_texts_same_records": sum(1 for r in at if r.get("atom_texts_same") is True),
                  "atom_texts_differing_records": [r["record_id"] for r in at if r.get("atom_texts_same") is False]},
        "phase2_gate": {"routes_changed": sum(1 for r in gt if r.get("routes_changed")), "exclusion_changed": sum(1 for r in gt if r.get("exclusion_changed")),
                        **{f"{lab}_routes": dict(Counter(str(r.get(f"{lab}_routes")) for r in gt if f"{lab}_routes" in r)) for lab in LABELS}},
        "phase3": {f"{lab}_{k}": total(p3, f"{lab}_{k}") for lab in LABELS
                   for k in ("definitions", "explicit", "cited_provenance", "origin_resolved", "rq2_instances", "rq3_instances")},
        "definition_families": family_summary(runs, ids),
        "tokens": tk,
        "note": ("Gleiche 24 Paper, gleiche Prompts und Modelle, in beiden Läufen der klassische Extraktor. Chunks, Atome und die "
                 "Anfragen für Phase 2 und 3 müssen gleich sein. Der Branch ergänzt die Zitationsschicht (Literaturverzeichnis, "
                 "Zitate auf den Chunks, RQ1-Herkunft) und Abstracts aus dem Dokument (00d, nur Phase 1). Unterschiede in den "
                 "Antworten bei gleicher Anfrage sind Modellvarianz (Test-Retest, vgl. L2)."),
    }
    write_workbook(out / "architecture_comparison.xlsx", {
        "Inventory": inv, "Phase1": p1, "Extraction": ex, "M2_Coverage": m2_sum, "M2_Quotes": m2_detail,
        "Atoms": at, "Requests": rq, "Phase2_Gate": gt, "Phase3": p3, "Tokens": tk,
    })
    (out / "architecture_comparison_summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")

    m2 = summary["m2_quote_coverage"]

    def pct(v: Any) -> str:
        return "-" if v is None else f"{100 * float(v):.1f} %"

    lines = [
        "# L7: main vs. GROBID-Zitationsschicht", "",
        f"Klassisch: `{runs['classic']}`  ", f"GROBID: `{runs['grobid']}`  ", f"Records: {len(ids)}", "",
        "## Phase 1",
        api_abstract_line(api_abs),
        f"- Abstract aus dem Dokument (Schritt 00d, GROBID-Lauf): {summary['phase1']['document_abstract_actions']}",
        f"- Entscheidungen klassisch: {summary['phase1']['decisions']['classic']}; GROBID: {summary['phase1']['decisions']['grobid']}",
        f"- geänderte Entscheidungen: {summary['phase1']['decision_changed']} (davon mit Abstract aus dem Dokument: {summary['phase1']['decision_changed_after_enrichment']};"
        f" mit unterschiedlichem API-Abstract: {summary['phase1']['decision_changed_with_api_abstract_difference']}); geändertes Routing nach Phase 2: {summary['phase1']['routing_to_phase2_changed']}",
        "", "## Volltext und Atome (müssen gleich sein)",
        f"- Chunk-Texte gleich: {summary['extraction']['chunk_texts_same_records']} Records"
        + (f"; VERSCHIEDEN: {', '.join(summary['extraction']['chunk_texts_differing_records'])}" if summary['extraction']['chunk_texts_differing_records'] else "; verschieden: keine")
        + f" (Chunks {summary['extraction']['classic_chunks']} / {summary['extraction']['grobid_chunks']})",
        f"- Atom-Texte gleich: {summary['atoms']['atom_texts_same_records']} Records"
        + (f"; VERSCHIEDEN: {', '.join(summary['atoms']['atom_texts_differing_records'])}" if summary['atoms']['atom_texts_differing_records'] else "; verschieden: keine"),
        "", "## Modellanfragen (gleiche Anfrage = Unterschiede in der Antwort sind Modellvarianz)",
        "| Stufe | in beiden | gleich | verschieden | nur main | nur GROBID |", "|---|---|---|---|---|---|",
        *[f"| {stage} | {v['in_both']} | {v['same_body']} | {v['differing']} | {len(v['only_classic'])} | {len(v['only_grobid'])} |" for stage, v in summary["requests"].items()],
        "- Verschiedene Phase-1-Anfragen erwartet nur bei Records mit Abstract aus dem Dokument (00d); Phase 2 und 3 sollen gleich sein,"
        " solange beide Läufe denselben Record dorthin schicken.",
        "", "## Zitationsschicht (GROBID-Lauf)",
        f"- Status je Record: {summary['extraction']['citation_layer_status']}; DOI im PDF passt nicht: {summary['extraction']['identity_doi_mismatch'] or 'keiner'}",
        f"- Zitatverweise auf dem Chunktext: {summary['extraction']['callouts_on_chunks']} von {summary['extraction']['tei_callouts']}; "
        f"Literatureinträge {summary['extraction']['bibliography_entries']}, davon zitiert {summary['extraction']['cited_references']}, im Korpus {summary['extraction']['bibliography_in_corpus']}",
        "", f"## M2-Belegstellen ({summary['m2_quotes']} codierte Zitate) gefunden in", "| Stufe | klassisch | GROBID |", "|---|---|---|",
        f"| Chunk-Korpus | {pct(m2['classic_chunks_rate'])} | {pct(m2['grobid_chunks_rate'])} |",
        f"| Semantic Candidates | {pct(m2['classic_candidates_rate'])} | {pct(m2['grobid_candidates_rate'])} |",
        f"| Evidence Atoms | {pct(m2['classic_atoms_rate'])} | {pct(m2['grobid_atoms_rate'])} |",
        "", "## Atoms, Gate, Phase 3", f"- Atoms: {summary['atoms']}", f"- Phase-2-Gate: Routen geändert {summary['phase2_gate']['routes_changed']}, Exklusion geändert {summary['phase2_gate']['exclusion_changed']}",
        f"- Phase 3: {summary['phase3']}",
        f"- RQ1-Definitionsfamilien klassisch/GROBID: {summary['definition_families']['classic_definition_families']} / {summary['definition_families']['grobid_definition_families']};"
        f" Definitionen, die nur über eine Referenznummer wie [1] papierübergreifend zusammengefasst sind (muss 0 sein):"
        f" {summary['definition_families']['classic_bare_marker_cross_paper_definitions']} / {summary['definition_families']['grobid_bare_marker_cross_paper_definitions']}."
        + (" Ein Lauf hat Code ohne PR #24 verwendet; seine Familien sind mit dem anderen Lauf nicht vergleichbar."
           if summary["definition_families"]["classic_bare_marker_cross_paper_definitions"] or summary["definition_families"]["grobid_bare_marker_cross_paper_definitions"]
           else " Familienunterschiede gehen damit auf die Herkunftsauflösung zurück (aufgelöste Literatureinträge statt Referenznummern)."),
        "", "## Hinweis", summary["note"],
        "Details je Record und je Zitat: architecture_comparison.xlsx.",
    ]
    (out / "architecture_comparison_report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(json.dumps({k: summary[k] for k in ("records", "phase1", "m2_quote_coverage", "atoms")}, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
