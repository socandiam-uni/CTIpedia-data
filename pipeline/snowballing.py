#!/usr/bin/env python3
"""CTIpedia snowballing inside the one-click run (rc4): seeds, waves, merge, PRISMA counts.

The run snowballs after the Phase-2 decisions and before Phase 3 (TARCiS: citation
searching on the included studies, new finds screened with the same criteria). One wave:

  seeds   the full-text includes (ANALYTIC_KEEP) of the base corpus (wave 1) or of the
          previous wave (wave k > 1)
  chase   phase2b_citation_chasing.py: backward and forward, OpenAlex + Semantic Scholar
          (+ GROBID reference lists); new in-window candidates, deduplicated against the
          corpus and all earlier waves
  delta   this script: Phase-1 input records with stable record IDs
  wave    the runner runs Phase 1 -> full-text acquisition (fulltext_acquisition.py) ->
          Phase 2 for the wave in <wave>/run (same gates and reviews as the base run)
  merge   this script: base + waves -> the Phase-3 inputs, PRISMA 2020 "other methods"

Subcommands
-----------
  seeds   --phase2-final F [--pdf-map M ...] --output seeds.csv
  corpus  --base-corpus F [--wave-input F ...] --output corpus.jsonl
  delta   --candidates cc_candidates.jsonl [--grey cc_grey_references.csv] --wave k
          --registry snowball_record_registry.jsonl --existing-ids-from F ... --output-dir D
  merge   --base-* files --wave-marker WAVE_COMPLETE.json ... --output-dir D

Record IDs of snowball records are 5-digit numbers from 70000 upward (a range Phase 0 does
not reach) plus a title slug. The registry keeps them stable across reruns (candidate_key ->
record_id); an ID is never reused for another work.
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import sys
import unicodedata
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator

sys.path.insert(0, str(Path(__file__).resolve().parent))

from pipeline_contracts import is_analytic_record  # noqa: E402

SNOWBALL_VERSION = "ctipedia_snowballing_rc4_v1"
ID_START = 70000
ID_END = 99999
MAP_HEADER = ["record_id", "pdf_path"]


# ---------------------------------------------------------------------------
# I/O
# ---------------------------------------------------------------------------

def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def iter_jsonl(path: str | Path) -> Iterator[dict[str, Any]]:
    """read_jsonl one row at a time (28.11.2026, full run: the base semantic file is ~3 GB)."""
    if not path:
        return
    p = Path(path)
    if not p.is_file():
        return
    with p.open(encoding="utf-8-sig") as fh:
        for line in fh:
            line = line.strip()
            if line:
                yield json.loads(line)


def read_jsonl(path: str | Path) -> list[dict[str, Any]]:
    return list(iter_jsonl(path))


def write_jsonl(path: str | Path, rows: Iterable[dict[str, Any]]) -> int:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    n = 0
    tmp = p.with_suffix(p.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
            n += 1
    tmp.replace(p)
    return n


def write_json(path: str | Path, obj: Any) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(obj, indent=2, ensure_ascii=False, default=str) + "\n", encoding="utf-8")


def read_csv(path: str | Path) -> list[dict[str, str]]:
    p = Path(path)
    if not p.exists():
        return []
    with p.open(encoding="utf-8-sig", newline="") as fh:
        return [dict(r) for r in csv.DictReader(fh)]


def write_csv(path: str | Path, rows: list[dict[str, Any]], columns: list[str]) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("w", encoding="utf-8-sig", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=columns, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({k: ("; ".join(map(str, v)) if isinstance(v, list) else v) for k, v in r.items()})


def read_pdf_maps(paths: Iterable[str | Path]) -> dict[str, str]:
    out: dict[str, str] = {}
    for p in paths:
        for row in read_csv(p):
            rid = str(row.get("record_id") or "").strip()
            path = str(row.get("pdf_path") or "").strip()
            if rid and path:
                out[rid] = path
    return out


# ---------------------------------------------------------------------------
# Text helpers
# ---------------------------------------------------------------------------

def norm_doi(value: Any) -> str:
    s = str(value or "").strip().lower()
    s = re.sub(r"^(https?://(dx\.)?doi\.org/|doi:\s*)", "", s)
    return s.strip().rstrip(".")


def norm_title(value: Any) -> str:
    s = unicodedata.normalize("NFKD", str(value or "")).encode("ascii", "ignore").decode("ascii").lower()
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def slugify(text: Any, max_len: int = 80) -> str:
    s = norm_title(text).replace(" ", "_")
    return (s[:max_len].rstrip("_")) or "untitled"


def first(values: Any) -> str:
    if isinstance(values, list):
        return str(values[0]) if values else ""
    return str(values or "")


def entry_type_of(cand: dict[str, Any]) -> str:
    """BibTeX entry type, same rule as the citation-chasing delta BibTeX (citation_chasing_core.bib_entry_type)."""
    try:
        import citation_chasing_core as cc  # noqa: PLC0415

        return cc.bib_entry_type(cand)[0]
    except Exception:  # noqa: BLE001
        return "article"


# ---------------------------------------------------------------------------
# seeds
# ---------------------------------------------------------------------------

def seeds_from_phase2(rows: list[dict[str, Any]], pdf_map: dict[str, str]) -> list[dict[str, Any]]:
    """Full-text includes: ANALYTIC_KEEP with at least one analytic route (pipeline_contracts)."""
    out = []
    seen: set[str] = set()
    for r in rows:
        rid = str(r.get("record_id") or "")
        if not rid or rid in seen or r.get("pipeline_continue") is False or not is_analytic_record(r):
            continue
        seen.add(rid)
        out.append({"record_id": rid, "doi": norm_doi(r.get("doi")), "title": r.get("title") or "",
                    "year": r.get("year") or (r.get("formal_metadata") or {}).get("year_verified") or "",
                    "pdf_path": pdf_map.get(rid) or r.get("pdf_path") or ""})
    return out


def cmd_seeds(a: argparse.Namespace) -> int:
    rows = [r for p in a.phase2_final for r in read_jsonl(p)]
    seeds = seeds_from_phase2(rows, read_pdf_maps(a.pdf_map or []))
    write_csv(a.output, seeds, ["record_id", "doi", "title", "year", "pdf_path"])
    print(json.dumps({"phase2_records": len(rows), "seeds": len(seeds), "output": str(a.output)}))
    return 0


# ---------------------------------------------------------------------------
# corpus for deduplication
# ---------------------------------------------------------------------------

def cmd_corpus(a: argparse.Namespace) -> int:
    """Base corpus (all records, incl. excluded) + the snowball records of earlier waves."""
    rows = read_jsonl(a.base_corpus)
    seen = {str(r.get("record_id")) for r in rows}
    added = 0
    for p in a.wave_input or []:
        for r in read_jsonl(p):
            rid = str(r.get("record_id") or "")
            if rid and rid not in seen:
                seen.add(rid)
                rows.append({"record_id": rid, "title": r.get("title"), "doi": r.get("doi"), "year": r.get("year"),
                             "decision": f"snowball_wave_{(r.get('snowball') or {}).get('wave', '')}"})
                added += 1
    n = write_jsonl(a.output, rows)
    print(json.dumps({"corpus_records": n, "snowball_records_added": added}))
    return 0


# ---------------------------------------------------------------------------
# delta: citation-chasing candidates -> Phase-1 input
# ---------------------------------------------------------------------------

class Registry:
    """candidate_key -> record_id, persisted; IDs are never reused."""

    def __init__(self, path: Path, existing_ids: set[str]):
        self.path = path
        self.rows = read_jsonl(path)
        self.by_key = {r["candidate_key"]: r for r in self.rows}
        used = {int(r["record_id"][:5]) for r in self.rows if re.match(r"^\d{5}_", r["record_id"])}
        used |= {int(x[:5]) for x in existing_ids if re.match(r"^\d{5}_", x)}
        self.used_prefixes = used
        self.existing_ids = set(existing_ids) | {r["record_id"] for r in self.rows}
        self.next_prefix = max([ID_START - 1] + [u for u in used if ID_START <= u <= ID_END]) + 1

    def record_id(self, key: str, title: str, wave: int) -> str:
        hit = self.by_key.get(key)
        if hit:
            return hit["record_id"]
        while self.next_prefix in self.used_prefixes:
            self.next_prefix += 1
        if self.next_prefix > ID_END:
            raise SystemExit(f"snowball record-ID range {ID_START}-{ID_END} exhausted")
        rid = f"{self.next_prefix:05d}_{slugify(title)}"
        if rid in self.existing_ids:
            raise SystemExit(f"record ID collision: {rid}")
        self.used_prefixes.add(self.next_prefix)
        self.existing_ids.add(rid)
        row = {"candidate_key": key, "record_id": rid, "wave": wave, "title": title, "assigned_utc": utc_now()}
        self.rows.append(row)
        self.by_key[key] = row
        return rid

    def save(self) -> None:
        write_jsonl(self.path, self.rows)


def phase1_record(cand: dict[str, Any], rid: str, wave: int, source_name: str) -> dict[str, Any]:
    doi = norm_doi(first(cand.get("dois")))
    title = str(cand.get("title") or "").strip()
    year = cand.get("year")
    abstract = str(cand.get("abstract") or "").strip() or None
    src = str(cand.get("abstract_source") or "")
    rec: dict[str, Any] = {
        "record_id": rid,
        "source_file": source_name,
        "source_format": "citation_chasing",
        "raw_id": cand.get("bib_key") or cand.get("candidate_key"),
        "entry_type": entry_type_of(cand),
        "title": title,
        "abstract": abstract,
        "keywords": [],
        "authors": list(cand.get("authors") or [])[:60],
        "year": str(year) if year else "",
        "venue": cand.get("venue"),
        "doi": doi or None,
        "url": cand.get("url") or (f"https://doi.org/{doi}" if doi else None),
        "publisher": None,
        "notes": f"snowball wave {wave}",
        "normalized_title": norm_title(title),
        "dedupe_key": doi or norm_title(title),
        "identity": {"identity_status": "snowball_new_record", "record_id": rid, "primary_bib_key": cand.get("bib_key"),
                     "snowball_version": SNOWBALL_VERSION},
        "snowball": {
            "wave": wave, "candidate_key": cand.get("candidate_key"), "bib_key": cand.get("bib_key"),
            "grey_id": cand.get("grey_id"),
            "directions": cand.get("directions") or [], "indexes": cand.get("indexes") or [],
            "seeds_backward": cand.get("seeds_backward") or [], "seeds_forward": cand.get("seeds_forward") or [],
            "cited_by_n_seeds": cand.get("cited_by_n_seeds"), "cites_n_seeds": cand.get("cites_n_seeds"),
            "dois": cand.get("dois") or [], "oa_ids": cand.get("oa_ids") or [], "s2_ids": cand.get("s2_ids") or [],
            "arxiv_ids": cand.get("arxiv_ids") or [], "type": cand.get("type"), "year_status": cand.get("year_status"),
        },
    }
    if abstract and src and src != "citation_index":
        rec["abstract_enrichment"] = {"status": "filled", "source": src, "match": "citation_chasing",
                                      "tool_version": SNOWBALL_VERSION}
    elif abstract:
        rec["abstract_source"] = "citation_index"
    return rec


def grey_candidates(path: str | Path | None) -> list[dict[str, Any]]:
    """Grey-literature clusters a person marked include_for_screening (cc_grey_references.csv)."""
    out = []
    for g in read_csv(path) if path else []:
        if str(g.get("review_action") or "").strip().lower() != "include_for_screening" or not g.get("bib_key"):
            continue
        year = re.match(r"\d{4}", str(g.get("year") or ""))
        out.append({"candidate_key": f"grey:{g.get('grey_id')}", "grey_id": g.get("grey_id"), "bib_key": g.get("bib_key"),
                    "title": g.get("title"), "year": int(year.group(0)) if year else None, "venue": g.get("venue"),
                    "authors": [x.strip() for x in str(g.get("authors") or "").split(";") if x.strip()],
                    "type": g.get("ref_type_guess"), "dois": [], "abstract": None,
                    "url": (str(g.get("urls") or "").split(";")[0].strip() or None), "directions": ["backward"],
                    "indexes": [x.strip() for x in str(g.get("indexes") or "").split(";") if x.strip()]})
    return out


def cmd_delta(a: argparse.Namespace) -> int:
    out = Path(a.output_dir)
    out.mkdir(parents=True, exist_ok=True)
    cands = [c for c in read_jsonl(a.candidates) if c.get("for_screening")]
    grey = grey_candidates(a.grey)
    if grey:
        # A human 'include_for_screening' is NOT an override of the corpus identity constraint.
        # Prevent grey literature from silently producing a second record for an existing work.
        if a.corpus:
            import citation_chasing_core as cc  # noqa: PLC0415
            index = cc.CorpusIndex(read_jsonl(a.corpus))
            for g in grey:
                hit = index.match([], g.get("title"), g.get("year"))
                if hit:
                    raise SystemExit(f"Grey candidate {g.get('grey_id')} is a possible corpus duplicate "
                                     f"({hit['record_id']}, {hit['method']}); mark already_in_corpus "
                                     "or adjudicate before creating a new ID")
    cands += grey
    existing: set[str] = set()
    for p in a.existing_ids_from or []:
        existing |= {str(r.get("record_id")) for r in read_jsonl(p) if r.get("record_id")}
    reg = Registry(Path(a.registry), existing)
    records = []
    seen_rids: set[str] = set()
    for c in sorted(cands, key=lambda x: str(x.get("candidate_key"))):
        key = str(c.get("candidate_key") or "")
        title = str(c.get("title") or "").strip()
        if not key or not title:
            continue
        rid = reg.record_id(key, title, a.wave)
        if rid in seen_rids:
            continue
        seen_rids.add(rid)
        records.append(phase1_record(c, rid, a.wave, f"cc_candidates.jsonl (snowball wave {a.wave})"))
    reg.save()
    n = write_jsonl(out / "phase1_snowball_candidates.jsonl", records)
    (out / "IDs_snowball_candidates.txt").write_text("".join(r["record_id"] + "\n" for r in records), encoding="utf-8")
    write_csv(out / "phase2_manual_pdf_map_snowball.csv", [], MAP_HEADER)
    summary = {"version": SNOWBALL_VERSION, "wave": a.wave, "candidates_for_screening": len(cands), "records": n,
               "with_abstract": sum(1 for r in records if r.get("abstract")),
               "without_year": sum(1 for r in records if not r.get("year")), "created_utc": utc_now()}
    write_json(out / "delta_summary.json", summary)
    print(json.dumps(summary))
    return 0


# ---------------------------------------------------------------------------
# merge: base + waves -> Phase-3 inputs
# ---------------------------------------------------------------------------

# phase1_master: machine Phase-1 decisions of every screened record (incl. EX1), for the validation sample (F07)
MERGE_KINDS = ("phase1_reviewed", "phase1_master", "formal_master", "fulltext_chunks", "fulltext_ready", "rescue_ledger",
               "semantic", "phase2_final", "atoms")


def _union(kind: str, base: Iterable[dict[str, Any]], waves: list[tuple[int, list[dict[str, Any]]]], drop: set[str],
           counter: dict[str, int] | None = None) -> Iterator[dict[str, Any]]:
    """Base rows, then the new rows of every wave (28.11.2026: a stream; the base corpus is no longer held in memory).
    counter (optional) receives base and total row counts."""
    counter = counter if counter is not None else {}
    counter["base"] = counter["total"] = 0
    seen: set[str] = set()
    for r in base:
        seen.add(str(r.get("record_id")))
        counter["base"] += 1
        counter["total"] += 1
        yield r
    for wave, wrows in waves:
        for r in wrows:
            rid = str(r.get("record_id") or "")
            if rid in drop:
                continue
            if rid in seen:
                raise SystemExit(f"{kind}: record {rid} of snowball wave {wave} is already in the corpus (duplicate record_id)")
            seen.add(rid)
            counter["total"] += 1
            yield r


def _prisma_wave(marker: dict[str, Any]) -> dict[str, Any]:
    """PRISMA 2020 'other methods' counts of one wave (citation searching)."""
    files = marker.get("files") or {}
    cc = {}
    if marker.get("cc_prisma") and Path(marker["cc_prisma"]).exists():
        cc = json.loads(Path(marker["cc_prisma"]).read_text(encoding="utf-8"))
    p1_in = read_jsonl(files.get("phase1_input") or "")
    formal = read_jsonl(files.get("formal_master") or "")
    p1_all = read_jsonl(files.get("phase1_master") or "")
    p1_cont = read_jsonl(files.get("phase1_reviewed") or "")
    p2 = read_jsonl(files.get("phase2_final") or "")
    ex9 = set(marker.get("ex9_record_ids") or [])
    year_ex = sum(1 for r in formal if (r.get("formal_metadata") or {}).get("formal_eligibility_status") not in {None, "PASS"})
    dispositions = Counter(str((r.get("routing") or {}).get("disposition")) for r in p2)
    included = sum(1 for r in p2 if is_analytic_record(r))
    return {
        "wave": marker.get("wave"),
        "seeds": cc.get("seeds"),
        "records_identified_citation_searching": cc.get("records_identified_citation_searching"),
        "unique_works_after_merging": cc.get("unique_works_after_merging"),
        "already_in_corpus": cc.get("already_in_corpus"),
        "new_post_cutoff_excluded_year_policy": cc.get("new_post_cutoff_excluded_year_policy"),
        "new_records_for_screening": len(p1_in),
        "excluded_year_gate": year_ex,
        "records_screened_phase1": len(p1_all) if p1_all else len(p1_in) - year_ex,
        "records_excluded_phase1": (len(p1_all) - len(p1_cont)) if p1_all else None,
        "reports_sought_for_retrieval": len(p1_cont),
        "reports_not_retrieved_EX9": len(ex9),
        "reports_assessed_for_eligibility": len(p2),
        "reports_excluded_or_background": {k: v for k, v in sorted(dispositions.items()) if k != "ANALYTIC_KEEP"},
        "new_studies_included": included,
    }


def cmd_merge(a: argparse.Namespace) -> int:
    out = Path(a.output_dir)
    out.mkdir(parents=True, exist_ok=True)
    markers = [json.loads(Path(p).read_text(encoding="utf-8")) for p in a.wave_marker or []]
    merged_paths: dict[str, str] = {}
    counts: dict[str, Any] = {}
    for kind in MERGE_KINDS:
        waves = []
        for m in markers:
            f = (m.get("files") or {}).get(kind)
            if f:
                waves.append((int(m.get("wave") or 0), read_jsonl(f)))
        # EX9 records went through Phase 1 but have no full text: kept out of the full-text accounting
        drop = {x for m in markers for x in (m.get("ex9_record_ids") or [])} if kind == "phase1_reviewed" else set()
        path = out / f"{kind}_with_snowball.jsonl"
        n = {}
        write_jsonl(path, _union(kind, iter_jsonl(getattr(a, "base_" + kind) or ""), waves, drop, n))
        merged_paths[kind] = str(path)
        counts[kind] = {"base": n["base"], "snowball": n["total"] - n["base"], "total": n["total"]}
    waves_prisma = [_prisma_wave(m) for m in markers]
    totals: Counter = Counter()
    for w in waves_prisma:
        for k, v in w.items():
            if isinstance(v, int) and k != "wave":
                totals[k] += v
    prisma = {"version": SNOWBALL_VERSION, "waves": waves_prisma, "total": dict(totals),
              "note": "PRISMA 2020, identification of new studies via other methods (citation searching); "
                      "per wave: identified -> deduplicated -> year policy -> screened (Phase 1) -> sought -> "
                      "not retrieved (EX9) -> assessed (Phase 2) -> included (ANALYTIC_KEEP)."}
    write_json(out / "snowball_prisma_other_methods.json", prisma)
    summary = {"version": SNOWBALL_VERSION, "created_utc": utc_now(), "waves": len(markers), "counts": counts,
               "merged": merged_paths, "snowball_records_to_phase3": counts["phase2_final"]["snowball"],
               "snowball_records_in_fulltext_accounting": counts["phase1_reviewed"]["snowball"]}
    write_json(out / "snowball_merge_summary.json", summary)
    try:
        from slr_core import write_xlsx  # noqa: PLC0415

        rows = [{"wave": w["wave"], **{k: (json.dumps(v) if isinstance(v, dict) else v) for k, v in w.items() if k != "wave"}}
                for w in waves_prisma]
        cols = list(rows[0].keys()) if rows else ["wave"]
        write_xlsx(rows, out / "snowball_prisma_other_methods.xlsx", [(c, c) for c in cols], sheet_name="prisma_other_methods")
    except Exception as exc:  # noqa: BLE001 - the JSON is canonical; the workbook is a view
        print(f"[snowball] PRISMA workbook not written: {exc}", file=sys.stderr)
    print(json.dumps({"waves": len(markers), "phase2_snowball": counts["phase2_final"]["snowball"],
                      "atoms_snowball": counts["atoms"]["snowball"]}))
    return 0


def cmd_count_summary(a: argparse.Namespace) -> int:
    """Codebook v4.1 D47: counts of a wave that is searched but not screened (count_only).

    Reads the seeds, the PRISMA counts of the citation search and the summary of the identity check against the
    corpus; writes one JSON with what is identified, what is new after each check and how many duplicates are
    unclear. Nothing is screened and no record ID is allocated.
    """
    import csv as _csv
    import json as _json
    from datetime import datetime as _dt, timezone as _tz

    with open(a.seeds, encoding="utf-8-sig", newline="") as f:
        seeds = sum(1 for _ in _csv.DictReader(f))
    prisma = _json.loads(Path(a.cc_prisma).read_text(encoding="utf-8"))
    dedup = _json.loads(Path(a.dedup_summary).read_text(encoding="utf-8")) if a.dedup_summary and Path(a.dedup_summary).exists() else {}
    counts = dedup.get("counts") or {}
    summary = {
        "mode": "count_only",
        "codebook_rule": "v4.1 D47",
        "wave": a.wave,
        "created_utc": _dt.now(_tz.utc).isoformat(timespec="seconds"),
        "seeds": seeds,
        "records_identified_citation_searching": int(prisma.get("records_identified_citation_searching") or 0),
        "unique_works_after_merging": prisma.get("unique_works_after_merging"),
        "new_records_for_screening": int(prisma.get("new_records_for_screening") or 0),
        "new_after_identity_check": int(counts.get("KEEP_NEW") or 0),
        "duplicates_found_by_identity_check": int(counts.get("DROP_DUPLICATE") or 0),
        "unclear_duplicates": int(counts.get("MANUAL_PENDING") or 0),
        "identity_check_available": bool(dedup),
        "cc_prisma_other_methods": prisma,
        "identity_check_counts": counts,
        "note": "Counted only: the new candidates are not screened in this run; the author decides after the counts (D47).",
    }
    Path(a.output).write_text(_json.dumps(summary, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(_json.dumps({k: summary[k] for k in ("seeds", "records_identified_citation_searching", "new_records_for_screening",
                                               "new_after_identity_check", "unclear_duplicates")}))
    return 0


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("seeds")
    s.add_argument("--phase2-final", action="append", required=True)
    s.add_argument("--pdf-map", action="append")
    s.add_argument("--output", required=True)
    c = sub.add_parser("corpus")
    c.add_argument("--base-corpus", required=True)
    c.add_argument("--wave-input", action="append")
    c.add_argument("--output", required=True)
    d = sub.add_parser("delta")
    d.add_argument("--candidates", required=True)
    d.add_argument("--grey")
    d.add_argument("--corpus", help="Required when approved grey literature is present; full corpus index")
    d.add_argument("--wave", type=int, required=True)
    d.add_argument("--registry", required=True)
    d.add_argument("--existing-ids-from", action="append", help="JSONL whose record_id values are taken")
    d.add_argument("--output-dir", required=True)
    m = sub.add_parser("merge")
    for kind in MERGE_KINDS:
        m.add_argument("--base-" + kind.replace("_", "-"), dest="base_" + kind)
    m.add_argument("--wave-marker", action="append")
    m.add_argument("--output-dir", required=True)
    cs = sub.add_parser("count-summary")
    cs.add_argument("--wave", type=int, required=True)
    cs.add_argument("--seeds", required=True)
    cs.add_argument("--cc-prisma", required=True)
    cs.add_argument("--dedup-summary")
    cs.add_argument("--output", required=True)
    return ap


def main(argv: list[str] | None = None) -> int:
    a = build_parser().parse_args(argv)
    return {"seeds": cmd_seeds, "corpus": cmd_corpus, "delta": cmd_delta, "merge": cmd_merge, "count-summary": cmd_count_summary}[a.cmd](a)


if __name__ == "__main__":
    raise SystemExit(main())
