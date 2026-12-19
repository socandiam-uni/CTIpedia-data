#!/usr/bin/env python3
from __future__ import annotations

import argparse
import hashlib
import itertools
import json
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from slr_core import CODEBOOK_RELEASE_CANDIDATE, CODEBOOK_VERSION, compute_other_rate, load_jsonl, save_json, save_jsonl, write_xlsx
from slr_models import Phase4RQ1RecordArtifact
from slr_review import review_allows_continue, write_review_artifacts
from pipeline_contracts import canonical_routes, is_analytic_record, validate_phase2_contract

FIELDS = [
    "A1_object", "A2_form", "A3_subject", "A4_purpose", "A5_consumer",
    "A6_process_link", "A7_scope", "A8_sources", "A9_quality",
    "A10_actionability", "A11_temporality", "A13_boundary",
]
STRICT_STATUSES = {"definition_stated"}
EXTENDED_STATUSES = {"definition_stated", "context_stated"}


def vals(x: dict[str, Any], key: str) -> list[str]:
    value = x.get(key)
    if isinstance(value, list):
        return [str(v) for v in value]
    return [str(value)] if value not in [None, ""] else []


def atoms(x: dict[str, Any]) -> list[str]:
    return [str(v) for v in x.get("evidence_atom_ids") or []]


def _cell_index(definition: dict[str, Any]) -> dict[tuple[str, str], dict[str, Any]]:
    return {
        (str(row.get("dimension")), str(row.get("value"))): row
        for row in definition.get("cell_evidence") or []
        if isinstance(row, dict)
    }


def _supported_values(definition: dict[str, Any], field: str, statuses: set[str]) -> list[str]:
    idx = _cell_index(definition)
    out: list[str] = []
    for value in vals(definition, field):
        ev = idx.get((field, value))
        if ev and str(ev.get("support_status")) in statuses:
            out.append(value)
    return out


def _matrix_row(row: dict[str, Any], definition: dict[str, Any], statuses: set[str]) -> dict[str, Any]:
    result = {
        "record_id": row.get("record_id"), "title": row.get("title"), "year": row.get("year"), "doi": row.get("doi"),
        "definition_instance_id": definition.get("definition_instance_id"),
        "is_primary": definition.get("is_primary"),
        "definition_text": definition.get("definition_text"),
        "definition_explicitness": definition.get("definition_explicitness"),
        "definition_provenance": definition.get("definition_provenance"),
        "definition_family_id": definition.get("definition_family_id"),
        "definition_gate_reason": definition.get("definition_gate_reason"),
    }
    for field in FIELDS:
        result[field] = _supported_values(definition, field, statuses)
    result["source_reported_levels"] = definition.get("source_reported_levels") or []
    result["derived_level_projection"] = definition.get("derived_level_projection")
    result["evidence_atom_ids"] = atoms(definition)
    result["evidence_quote"] = definition.get("evidence_quote")
    return result


def main() -> None:
    ap = argparse.ArgumentParser(description="Build v4 RQ1 CTI concept matrices, genealogy and provenance audit.")
    ap.add_argument("--phase3-master", required=True)
    ap.add_argument("-o", "--output-dir", required=True)
    args = ap.parse_args()
    out = Path(args.output_dir)
    out.mkdir(parents=True, exist_ok=True)

    records: list[dict[str, Any]] = []
    defs_all: list[dict[str, Any]] = []
    strict_rows: list[dict[str, Any]] = []
    extended_rows: list[dict[str, Any]] = []
    meaning: list[dict[str, Any]] = []
    status_conditions: list[dict[str, Any]] = []
    bound: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    co: Counter[tuple[str, str]] = Counter()
    freq: dict[str, Counter[str]] = defaultdict(Counter)

    for row in load_jsonl(args.phase3_master):
        validate_phase2_contract(row)
        rid = str(row.get("record_id") or "")
        if not review_allows_continue(row):
            skipped.append({"record_id": rid, "reason": "review_stopped"}); continue
        if not is_analytic_record(row):
            skipped.append({"record_id": rid, "reason": "not_analytic"}); continue
        if row.get("phase3_requires_adjudication"):
            skipped.append({"record_id": rid, "reason": "phase3_requires_adjudication"}); continue
        if "A1" not in canonical_routes(row):
            # rc4 (F34): the definition corpus is A1; RQ1 lineage and boundary instances of other
            # analytic records (00030 after its A1 route was removed: the only link to military
            # intelligence) form a separate RQ1 context map and do not reopen A1
            for item in (row.get("rq1_boundary_concept_instances") or []) + (row.get("rq1_intelligence_lineage_instances") or []):
                bound.append({"record_id": rid, "title": row.get("title"), "rq1_scope": "context_outside_A1", **item,
                              "evidence_atom_refs": [f"{rid}#{a}" for a in atoms(item)]})
            skipped.append({"record_id": rid, "reason": "not_routed_to_A1_context_kept" if (row.get("rq1_boundary_concept_instances") or row.get("rq1_intelligence_lineage_instances")) else "not_routed_to_A1"})
            continue

        definitions = row.get("rq1_definition_instances") or []
        lineages = row.get("rq1_intelligence_lineage_instances") or []
        boundaries = row.get("rq1_boundary_concept_instances") or []
        vector: dict[str, list[str]] = {}
        ev: list[str] = []

        for definition in definitions:
            flat = {"record_id": rid, "title": row.get("title"), "year": row.get("year"), "doi": row.get("doi"), **definition}
            defs_all.append(flat)
            strict_rows.append(_matrix_row(row, definition, STRICT_STATUSES))
            extended = _matrix_row(row, definition, EXTENDED_STATUSES)
            extended_rows.append(extended)
            ev.extend(atoms(definition))

            labels: list[str] = []
            for field in FIELDS:
                vv = extended.get(field) or []
                if vv:
                    vector.setdefault(field, []).extend(str(x) for x in vv)
                for value in vv:
                    freq[field][str(value)] += 1
                    if str(value) != "other":  # escape value: counted, but not a concept for co-occurrence
                        labels.append(f"{field}:{value}")
            for a, b in itertools.combinations(sorted(set(labels)), 2):
                co[(a, b)] += 1

            idx = _cell_index(definition)
            for dim, values in (definition.get("intelligence_meaning") or {}).items():
                for value in values or []:
                    cell = idx.get((f"intelligence_meaning.{dim}", str(value))) or {}
                    support = cell.get("support_status")
                    entry = {
                        "record_id": rid,
                        "definition_instance_id": definition.get("definition_instance_id"),
                        "dimension": dim,
                        "value": value,
                        "support_status": support,
                        "evidence_atom_ids": cell.get("evidence_atom_ids") or [],
                    }
                    meaning.append(entry)
                    if dim in {"epistemic_status", "agency", "locus", "necessary_conditions", "boundary_claim"}:
                        status_conditions.append(entry)

            source_levels = [
                str(x.get("level")) for x in definition.get("source_reported_levels") or []
                if isinstance(x, dict) and x.get("level")
            ]
            if source_levels:
                vector.setdefault("source_reported_level", []).extend(source_levels)
            projection = str(definition.get("derived_level_projection") or "")
            if projection:
                vector.setdefault("derived_level_projection", []).append(projection)

        for item in boundaries + lineages:
            bound.append({"record_id": rid, "title": row.get("title"), "rq1_scope": "A1_definition_corpus", **item,
                          "evidence_atom_refs": [f"{rid}#{a}" for a in atoms(item)]})
            ev.extend(atoms(item))

        vector = {k: sorted(set(v)) for k, v in vector.items()}
        art = Phase4RQ1RecordArtifact.model_validate({
            "record_id": rid,
            "title": row.get("title"),
            "definition_instance_ids": [d.get("definition_instance_id") for d in definitions if d.get("definition_instance_id")],
            "lineage_instance_ids": [x.get("instance_id") for x in lineages if x.get("instance_id")],
            "boundary_concept_instance_ids": [x.get("instance_id") for x in boundaries if x.get("instance_id")],
            "concept_vector": vector,
            "intelligence_lineage_types": sorted(set(str(x.get("lineage_type")) for x in lineages if x.get("lineage_type"))),
            "boundary_relations": sorted(set(str(x.get("boundary_relation")) for x in boundaries if x.get("boundary_relation"))),
            "intelligence_loci": sorted(set(
                v for d in definitions for v in ((d.get("intelligence_meaning") or {}).get("locus") or [])
            )),
            "intelligence_status_conditions": sorted(set(
                v for d in definitions for k in ["necessary_conditions", "boundary_claim"]
                for v in ((d.get("intelligence_meaning") or {}).get(k) or [])
            )),
            "evidence_atom_ids": sorted(set(ev)),
        }).model_dump(mode="json")
        records.append(art)

    save_jsonl(out / "rq1_record_artifacts.jsonl", records)
    save_jsonl(out / "rq1_definition_instance_corpus.jsonl", defs_all)
    save_jsonl(out / "rq1_skipped_ledger.jsonl", skipped)

    matrix_cols = [
        "record_id","title","year","doi","definition_instance_id","is_primary","definition_text",
        "definition_explicitness","definition_provenance","definition_family_id","definition_gate_reason",
        *FIELDS,"source_reported_levels","derived_level_projection","evidence_atom_ids","evidence_quote",
    ]
    write_xlsx(strict_rows, out / "rq1_cti_definition_matrix_STRICT.xlsx", [(k,k) for k in matrix_cols], sheet_name="definition_stated_only")
    write_xlsx(extended_rows, out / "rq1_cti_concept_matrix_EXTENDED.xlsx", [(k,k) for k in matrix_cols], sheet_name="definition_plus_context")
    write_xlsx(meaning, out / "rq1_intelligence_meaning_typology.xlsx", [(k,k) for k in ["record_id","definition_instance_id","dimension","value","support_status","evidence_atom_ids"]], sheet_name="intelligence_meaning")
    write_xlsx(status_conditions, out / "rq1_intelligence_status_conditions.xlsx", [(k,k) for k in ["record_id","definition_instance_id","dimension","value","support_status","evidence_atom_ids"]], sheet_name="status_conditions")
    write_xlsx(bound, out / "rq1_boundary_and_lineage_map.xlsx", [(k,k) for k in ["record_id","title","rq1_scope","instance_id","concept","boundary_relation","lineage_type","relation_to_cti","claim","evidence_atom_ids","evidence_quote"]], sheet_name="boundaries_lineage")

    families: dict[str, dict[str, Any]] = {}
    for d in defs_all:
        fid = d.get("definition_family_id")
        if not fid:
            continue
        f = families.setdefault(str(fid), {
            "definition_family_id": fid, "family_match_method": d.get("family_match_method"),
            "family_match_confidence": d.get("family_match_confidence"), "instance_count": 0,
            "record_ids": [], "definition_instance_ids": [], "provenances": [], "origin_sources": [],
            "origin_titles": [], "origin_dois": [], "origin_record_ids": [], "origin_resolution_methods": [],
        })
        f["instance_count"] += 1
        for key, value in [
            ("record_ids", d.get("record_id")), ("definition_instance_ids", d.get("definition_instance_id")),
            ("provenances", d.get("definition_provenance")), ("origin_sources", d.get("cited_source") or d.get("origin_author_year") or d.get("origin_doi")),
            ("origin_titles", d.get("origin_title")), ("origin_dois", d.get("origin_doi")), ("origin_record_ids", d.get("origin_record_id")),
            ("origin_resolution_methods", d.get("origin_resolution_method")),
        ]:
            if value and value not in f[key]:
                f[key].append(value)
    family_rows = list(families.values())
    for f in family_rows:
        # rc4 (F34): families are candidates until the genealogy is adjudicated; counts per paper
        f["record_count"] = len(f["record_ids"])
        f["family_status"] = "candidate" if f.get("family_match_confidence") != "HIGH" else "resolved_by_source"
    unfamilied = [d.get("definition_instance_id") for d in defs_all if not d.get("definition_family_id")]
    write_xlsx(family_rows, out / "rq1_definition_families.xlsx", [(k,k) for k in ["definition_family_id","family_status","family_match_method","family_match_confidence","instance_count","record_count","record_ids","definition_instance_ids","provenances","origin_sources","origin_titles","origin_dois","origin_record_ids","origin_resolution_methods"]], sheet_name="definition_families")
    # Origin audit per definition (M5 genealogy): model statement next to the reference-list resolution.
    origin_rows = [{
        "record_id": d.get("record_id"), "definition_instance_id": d.get("definition_instance_id"),
        "definition_provenance": d.get("definition_provenance"), "definition_text": d.get("definition_text"),
        "cited_source": d.get("cited_source"), "origin_author_year": d.get("origin_author_year"), "origin_doi": d.get("origin_doi"),
        "origin_title": d.get("origin_title"), "origin_record_id": d.get("origin_record_id"),
        "origin_resolution_status": d.get("origin_resolution_status"), "origin_resolution_method": d.get("origin_resolution_method"),
        "origin_model_values": d.get("origin_model_values"), "origin_candidates": d.get("origin_candidates"),
        "definition_sentence_citations": d.get("definition_sentence_citations"), "origin_review_flags": d.get("origin_review_flags"),
        "definition_family_id": d.get("definition_family_id"), "family_match_method": d.get("family_match_method"),
    } for d in defs_all]
    write_xlsx(origin_rows, out / "rq1_definition_origins.xlsx", [(k,k) for k in origin_rows[0]] if origin_rows else [("record_id","record_id")], sheet_name="definition_origins")

    conflicts = []
    for record in records:
        for field, values in record["concept_vector"].items():
            if len(values) > 1:
                conflicts.append({"record_id":record["record_id"],"title":record.get("title"),"construct":field,"values":values,"conflict_type":"within_record_plurality"})
    write_xlsx(conflicts, out / "rq1_definition_conflict_map.xlsx", [(k,k) for k in ["record_id","title","construct","values","conflict_type"]], sheet_name="conflicts")

    corows = [{"concept_a":a,"concept_b":b,"cooccurrence_count":n} for (a,b),n in co.most_common()]
    write_xlsx(corows, out / "rq1_concept_cooccurrences.xlsx", [(k,k) for k in ["concept_a","concept_b","cooccurrence_count"]], sheet_name="cooccurrence")

    # J7 (rc2): A-axes plus the six intelligence_meaning dimensions; A10/A11 are closed scales.
    meaning_rows = [
        {f"intelligence_meaning.{dim}": values for dim, values in (d.get("intelligence_meaning") or {}).items()}
        for d in defs_all
    ]
    meaning_dims = sorted({k for r in meaning_rows for k in r})
    other_audit = [compute_other_rate(defs_all, field) for field in FIELDS if field not in {"A10_actionability", "A11_temporality"}]
    other_audit += [compute_other_rate(meaning_rows, field) for field in meaning_dims]
    other_notes = [
        {"record_id": d.get("record_id"), "definition_instance_id": d.get("definition_instance_id"), **note}
        for d in defs_all for note in (d.get("other_notes") or []) if isinstance(note, dict)
    ]
    other_flags = [
        {"record_id": d.get("record_id"), "definition_instance_id": d.get("definition_instance_id"), "flag": flag}
        for d in defs_all for flag in (d.get("other_audit_flags") or [])
    ]
    save_json(out / "rq1_other_rate_audit.json", {"codebook_version":CODEBOOK_VERSION,"codebook_release_candidate":CODEBOOK_RELEASE_CANDIDATE,"axes":other_audit,"other_notes":other_notes,"other_audit_flags":other_flags})
    write_xlsx(other_notes, out / "rq1_other_notes.xlsx", [(k,k) for k in ["record_id","definition_instance_id","axis","note","evidence_atom_ids"]], sheet_name="other_notes")
    write_xlsx(other_audit, out / "rq1_other_rate_audit.xlsx", [(k,k) for k in ["field","instances_with_other","instances_with_nonempty_axis","other_rate","threshold","vocabulary_review_required"]], sheet_name="other_rate")

    rules_path = Path(__file__).resolve().parents[1] / "protocol" / "RQ1_level_projection_rules_v4.json"
    rules_payload = json.loads(rules_path.read_text(encoding="utf-8")) if rules_path.exists() else {}
    rules_sha256 = hashlib.sha256(rules_path.read_bytes()).hexdigest() if rules_path.exists() else None
    framework = {
        "artifact_name":"CTI Conceptualization Framework","rq":"RQ1","codebook_version":CODEBOOK_VERSION,
        "level_projection_rules_version": rules_payload.get("projection_rules_version"),
        "level_projection_rules_fixed_at": rules_payload.get("fixed_at"),
        "level_projection_rules_sha256": rules_sha256,
        "constructs":{field:dict(freq[field]) for field in FIELDS},
        "matrix_semantics":{
            "strict":"definition_stated only",
            "extended":"definition_stated + context_stated",
            "analytically_derived":"reported separately and never presented as source-stated",
        },
        "definition_families":len(family_rows),
        "definition_families_note":"family candidates; resolved_by_source only with origin DOI, corpus record, bib key or the paper's own DOI (HIGH)",
        "definitions_without_family":unfamilied,
        "counting_units":{"definition_instances":len(defs_all),"papers":len({d.get('record_id') for d in defs_all}),"families":len(family_rows)},
        "construct_counts_by_paper":{field:dict(Counter(v for r in records for v in set(r["concept_vector"].get(field) or []))) for field in FIELDS},
        "rq1_context_outside_A1":sum(1 for b in bound if b.get("rq1_scope")=="context_outside_A1"),
        "definition_origin_resolution":dict(Counter(str(d.get("origin_resolution_status") or "no_citation_data") for d in defs_all)),
        "intelligence_meaning_dimensions":sorted(set(x["dimension"] for x in meaning)),
        "boundary_rules":[
            "Explicit CTI definitions pass directly.",
            "Strong implicit definitions require Object plus substantive Form, Purpose, Process Link, Boundary, or Necessary Condition.",
            "Generic cybersecurity scope never supplies the second implicit-definition condition.",
            "Human judgement, automated inference and hybrid agency remain distinct.",
            "Source-reported levels are preserved separately from analytical projection.",
        ],
        # rc4 (F34): atom references carry the record (atom IDs repeat across papers)
        "evidence_base":{"records":len(records),"definition_instances":len(defs_all),"atom_refs":sorted(set(f"{d.get('record_id')}#{a}" for d in defs_all for a in atoms(d)))},
    }
    save_json(out / "rq1_cti_conceptualization_framework.json", framework)
    write_review_artifacts(records, out, step_id="phase4_rq1_concept_matrix", next_step="phase4_cross_rq_integration")
    print(json.dumps({"records":len(records),"definitions":len(defs_all),"families":len(family_rows),"meaning_codes":len(meaning)}, indent=2))


if __name__ == "__main__":
    main()
