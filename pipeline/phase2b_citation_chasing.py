#!/usr/bin/env python3
r"""CTIpedia Phase 2b: backward and forward citation chasing (snowballing).

Runs after the Phase-2 full-text decisions: the seeds are the full-text includes
(TARCiS recommendation 4). New candidates leave this script as a delta BibTeX that
enters the normal pipeline (Phase 0 -> Phase 1 -> year gate -> Phase 2), so citation
searching finds are screened with exactly the same criteria, model and runtime profile
as the database records.

Sources per seed
----------------
  backward  OpenAlex referenced_works  +  Semantic Scholar references  +  GROBID
            reference list of the seed PDF (catches what neither index resolves)
  forward   OpenAlex filter=cites:<id> +  Semantic Scholar citations

GROBID references are first linked to the index results of the same seed (DOI, then
title similarity). Unlinked references with a DOI are resolved through OpenAlex
(single-work lookups are free); without a DOI through Crossref query.bibliographic.
What still cannot be resolved is clustered as grey literature and ranked by how many
seeds cite it.

Outputs (into --output-dir)
---------------------------
  cc_delta_iter<k>.bib              new, in-window candidates for Phase 0 (abstracts
                                    enriched where any source has one)
  cc_candidates.jsonl               one row per merged work: dedup status, bib_key,
                                    abstract source, co-citation / coupling signals
  cc_edges.csv                      seed x direction x index x candidate (audit trail)
  cc_seeds_resolved.csv             per seed: IDs, PDF, counts, truncation, coverage,
                                    Semantic Scholar response diagnostics
  cc_grey_references.csv            unresolved reference clusters with review columns
                                    (edit and feed back with --grey-decisions)
  cc_post_cutoff_for_update_run.csv candidates published after --year-max
  cc_snowballing_log_rows.csv       rows for the protocol sheet Snowballing_Log
  cc_prisma_other_methods.json      counts for PRISMA 2020 "other methods"
  cc_report.xlsx                    human-readable workbook (summary incl. Phase-1
                                    cost estimate, new records, grey review, seeds, log)
  cc_run_manifest.json              parameters (secrets redacted), versions, hashes,
                                    abstract enrichment and Phase-1 cost estimate
  grobid_tei/<record_id>.tei.xml    raw GROBID output per seed

Files written by v1.0 that duplicated other outputs (cc_candidates.csv,
cc_grey_review.csv, cc_delta_bibkey_map.csv) are no longer written and are removed
from the output folder when found there.

API keys are read from --openalex-api-key / --s2-api-key or the environment
(OPENALEX_API_KEY, S2_API_KEY or SEMANTIC_SCHOLAR_API_KEY). They never reach a cache
file, log or output.

Example (pilot, Windows CMD)
----------------------------
  py phase2b_citation_chasing.py ^
     --seeds ..\protocol\M2_open_coding_pilot_24_manifest.csv ^
     --corpus RECHECK_INPUT\phase1_master_pdf_final_CANONICAL.jsonl ^
     --pdf-dir D:\Literatur ^
     --pdf-map RECHECK_INPUT\phase2_manual_pdf_map_local_clean_FINAL.csv ^
     --mailto you@uni.example ^
     --output-dir ..\results\citation_chasing_pilot24\iter1

Requires: requests, openpyxl (report and protocol copy); a running GROBID service
(docker run --rm --init --ulimit core=0 -p 8070:8070 grobid/grobid:0.9.1-crf).
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import platform
import sys
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path, PureWindowsPath
from typing import Any, Callable, Iterable

sys.path.insert(0, str(Path(__file__).resolve().parent))

import abstract_enrichment as ae  # noqa: E402
import citation_chasing_core as cc  # noqa: E402

SNOWBALL_LOG_COLUMNS = [
    "Seed Paper (DOI/ID)", "Direction", "Tool/DB", "Date",
    "Candidates Found", "New Included", "Iteration", "Notes",
]
INDEX_LABEL = {
    "openalex": "OpenAlex API",
    "s2": "Semantic Scholar Graph API",
    "grobid": "GROBID processReferences",
}
GREY_ACTIONS = {"include_for_screening", "ignore", "already_in_corpus", ""}
# OpenAlex work types that are not research documents and cannot be screened.
NON_SCREENABLE_TYPES = {"paratext", "erratum", "retraction", "peer-review", "supplementary-materials"}
# Outputs of v1.0 that duplicated other files; removed when found in the output folder.
LEGACY_OUTPUTS = ("cc_candidates.csv", "cc_grey_review.csv", "cc_delta_bibkey_map.csv")
# Standard (non-batch) list prices in USD per 1M tokens, used only for the Phase-1 cost
# estimate. Source: developers.openai.com/api/docs/models/gpt-5.6-luna (checked 2026-10-18).
# Override with --phase1-price-in / --phase1-price-cached / --phase1-price-out.
PHASE1_PRICES_USD_PER_MTOK = {
    "gpt-5.6-luna": {"input": 0.20, "cached_input": 0.02, "output": 1.20},
    # rc7 (05.11.2026): GPT-6 generation, standard list price (developers.openai.com/api/docs/pricing)
    "gpt-6-luna": {"input": 0.10, "cached_input": 0.01, "output": 0.50},
}


# ---------------------------------------------------------------------------
# I/O helpers
# ---------------------------------------------------------------------------

def read_jsonl(path: Path) -> list[dict[str, Any]]:
    rows = []
    with Path(path).open(encoding="utf-8-sig") as fh:
        for line in fh:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def read_table(path: Path, sheet: str | None = None) -> list[dict[str, Any]]:
    """CSV/JSONL/XLSX. For workbooks, `sheet` is used when present, else the first sheet."""
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix in {".jsonl", ".ndjson"}:
        return read_jsonl(path)
    if suffix in {".xlsx", ".xlsm"}:
        from openpyxl import load_workbook
        wb = load_workbook(path, read_only=True, data_only=True)
        try:
            ws = wb[sheet] if sheet and sheet in wb.sheetnames else wb.worksheets[0]
            rows = list(ws.iter_rows(values_only=True))
        finally:
            wb.close()
        if not rows:
            return []
        head = [str(h or "").strip() for h in rows[0]]
        return [{head[i]: ("" if v is None else v) for i, v in enumerate(r) if i < len(head)} for r in rows[1:]]
    with path.open(encoding="utf-8-sig", newline="") as fh:
        return list(csv.DictReader(fh))


def flat(value: Any) -> Any:
    if isinstance(value, (list, tuple, set)):
        return "; ".join(str(v) for v in value)
    if isinstance(value, dict):
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    return "" if value is None else value


def write_csv(path: Path, rows: list[dict[str, Any]], columns: list[str]) -> None:
    with Path(path).open("w", encoding="utf-8-sig", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=columns, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({c: flat(r.get(c)) for c in columns})


def write_jsonl(path: Path, rows: Iterable[dict[str, Any]]) -> None:
    with Path(path).open("w", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n")


def write_json(path: Path, obj: Any) -> None:
    Path(path).write_text(json.dumps(obj, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")


# ---------------------------------------------------------------------------
# Seeds and PDFs
# ---------------------------------------------------------------------------

def load_seeds(seeds_path: Path, corpus_by_id: dict[str, dict[str, Any]], limit: int | None) -> list[dict[str, Any]]:
    seeds = []
    seen = set()
    for row in read_table(seeds_path):
        rid = str(row.get("record_id") or row.get("id") or "").strip()
        if not rid or rid in seen:
            continue
        seen.add(rid)
        base = corpus_by_id.get(rid) or {}
        seed = {
            "record_id": rid,
            "doi": cc.normalize_doi(row.get("doi") or base.get("doi")),
            "title": cc.clean_text(row.get("title") or base.get("title")),
            "year": cc.parse_year(row.get("year") or base.get("year")),
            "pdf_path": cc.clean_text(row.get("pdf_path") or base.get("pdf_path")),
            "in_corpus": bool(base),
        }
        seeds.append(seed)
        if limit and len(seeds) >= limit:
            break
    return seeds


def load_pdf_map(path: Path | None) -> dict[str, str]:
    if not path:
        return {}
    out = {}
    for row in read_table(path):
        rid = str(row.get("record_id") or "").strip()
        p = str(row.get("pdf_path") or "").strip()
        if rid and p:
            out[rid] = p
    return out


def resolve_pdf(seed: dict[str, Any], pdf_dir: Path | None, pdf_map: dict[str, str]) -> tuple[Path | None, str]:
    rid = seed["record_id"]
    tried: list[tuple[Path, str]] = []
    mapped = pdf_map.get(rid)
    if mapped:
        p = Path(mapped)
        tried.append((p, "pdf_map_absolute"))
        if pdf_dir:
            tried.append((pdf_dir / mapped, "pdf_map_relative"))
            tried.append((pdf_dir / PureWindowsPath(mapped).name, "pdf_map_name"))
    if seed.get("pdf_path"):
        tried.append((Path(seed["pdf_path"]), "record_pdf_path"))
        if pdf_dir:
            tried.append((pdf_dir / PureWindowsPath(seed["pdf_path"]).name, "record_pdf_name_in_pdf_dir"))
    prefix = rid[:5] if rid[:5].isdigit() else ""
    if pdf_dir and prefix:
        tried.append((pdf_dir / f"{prefix}.pdf", "prefix_in_pdf_dir"))
    for p, method in tried:
        try:
            if p.is_file():
                return p, method
        except OSError:
            continue
    if pdf_dir and prefix and pdf_dir.is_dir():
        hits = sorted(pdf_dir.glob(f"{prefix}*.pdf"))
        if hits:
            return hits[0], "prefix_glob_in_pdf_dir"
    return None, "not_found"


# ---------------------------------------------------------------------------
# GROBID reference lists from the run's full-text TEI cache (rc4)
# ---------------------------------------------------------------------------

def references_only_tei(tei_text: str) -> str:
    """The <listBibl> elements of a full-text TEI in a minimal TEI document. The full text
    itself stays in the TEI cache (L8): only the reference list is written to grobid_tei/."""
    import xml.etree.ElementTree as ET  # noqa: PLC0415

    ns = cc.TEI
    ET.register_namespace("", ns)
    root = ET.fromstring(tei_text.encode("utf-8"))
    out = ET.Element(f"{{{ns}}}TEI")
    div = ET.SubElement(ET.SubElement(ET.SubElement(out, f"{{{ns}}}text"), f"{{{ns}}}back"), f"{{{ns}}}div", {"type": "references"})
    for lb in root.iter(f"{{{ns}}}listBibl"):
        div.append(lb)
    return ET.tostring(out, encoding="unicode")


class TeiCacheGrobid:
    """process_references() from the grobid_core full-text cache; the service (if any) only for misses."""

    def __init__(self, cache_dir: Path, service: Any = None):
        self.cache_dir, self.service = Path(cache_dir), service
        self.hits = self.misses = 0

    def process_references(self, pdf_path: Path, *, version_hint: str | None = None) -> tuple[str, str]:
        import grobid_core as gcore  # noqa: PLC0415

        key = gcore.CacheKey(gcore.sha256_file(pdf_path), gcore.FULLTEXT_SERVICE, gcore.params_hash())
        entry = gcore.read_cache(self.cache_dir, key)
        if entry and entry.get("status") == "ok" and entry.get("tei_path"):
            self.hits += 1
            return references_only_tei(Path(entry["tei_path"]).read_text(encoding="utf-8")), str(entry.get("created_utc") or "")
        self.misses += 1
        if self.service is not None:
            return self.service.process_references(pdf_path, version_hint=version_hint)
        raise cc.HttpError(0, "grobid-tei-cache", "no cached TEI for this PDF and no GROBID service")


# ---------------------------------------------------------------------------
# Main run (also called by the selftest with a fake transport)
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="CTIpedia backward/forward citation chasing (Phase 2b).")
    ap.add_argument("--seeds", required=True, help="CSV/JSONL/XLSX with record_id (doi,title,year,pdf_path optional).")
    ap.add_argument("--corpus", required=True, help="Corpus master JSONL (all records, incl. excluded) for dedup.")
    ap.add_argument("--output-dir", required=True)
    ap.add_argument("--iteration", type=int, default=1)
    ap.add_argument("--pdf-dir", help="Folder with seed PDFs (e.g. D:\\Literatur).")
    ap.add_argument("--pdf-map", help="CSV record_id,pdf_path (relative to --pdf-dir or absolute).")
    ap.add_argument("--directions", default="backward,forward")
    ap.add_argument("--indexes", default="openalex,s2", help="Citation indexes: openalex, s2.")
    ap.add_argument("--no-grobid", action="store_true", help="Skip the GROBID reference-list track.")
    ap.add_argument("--grobid-url", default=os.environ.get("GROBID_URL", "http://localhost:8070"))
    ap.add_argument("--allow-missing-grobid", action="store_true",
                    help="Continue without GROBID if the service is not reachable.")
    ap.add_argument("--grobid-tei-cache", default=None,
                    help="TEI cache of the run (grobid_core, results/_grobid_cache): reference lists are read from the "
                         "full-text TEI of the seed PDF, so the GROBID track also works when GROBID ran in Colab; "
                         "the service is asked only for PDFs without a cached TEI")
    ap.add_argument("--grobid-workers", type=int, default=2)
    ap.add_argument("--grobid-timeout", type=float, default=300.0)
    ap.add_argument("--no-crossref", action="store_true", help="Do not resolve GROBID references via Crossref.")
    ap.add_argument("--mailto", default=os.environ.get("CTIPEDIA_MAILTO", ""),
                    help="Contact e-mail sent to Crossref/OpenAlex (polite usage). Not written to outputs.")
    ap.add_argument("--openalex-api-key", default=os.environ.get("OPENALEX_API_KEY", ""))
    ap.add_argument("--s2-api-key", default=os.environ.get("S2_API_KEY") or os.environ.get("SEMANTIC_SCHOLAR_API_KEY", ""))
    ap.add_argument("--springer-api-key", default=os.environ.get("SPRINGER_API_KEY", ""), help=argparse.SUPPRESS)
    ap.add_argument("--ieee-api-key", default=os.environ.get("IEEE_API_KEY", ""), help=argparse.SUPPRESS)
    ap.add_argument("--elsevier-api-key", default=os.environ.get("ELSEVIER_API_KEY", ""), help=argparse.SUPPRESS)
    ap.add_argument("--elsevier-insttoken", default=os.environ.get("ELSEVIER_INSTTOKEN", ""), help=argparse.SUPPRESS)
    ap.add_argument("--abstract-cache-dir",
                    help="Cache for abstract lookups; share it with enrich_abstracts.py (e.g. results\\_abstract_cache) "
                         "so publisher quotas are spent once per DOI. Default: the citation-chasing cache.")
    ap.add_argument("--abstract-sources", default=",".join(ae.SOURCE_ORDER),
                    help="Abstract sources and order (see abstract_enrichment.py).")
    ap.add_argument("--springer-budget", type=int, default=450, help="Max. real Springer calls this run.")
    ap.add_argument("--ieee-budget", type=int, default=190, help="Max. real IEEE calls this run.")
    ap.add_argument("--cache-dir", help="Default: <output-dir>/../_cc_cache (shared across iterations).")
    ap.add_argument("--offline", action="store_true", help="Replay cached API answers only (reproduction).")
    ap.add_argument("--refresh-cache", action="store_true", help="Ignore cached answers and re-query.")
    ap.add_argument("--year-max", type=int, default=2025, help="Corpus cut-off year (policy: 2025).")
    ap.add_argument("--year-min", type=int, default=None)
    ap.add_argument("--max-forward-per-seed", type=int, default=0, help="0 = unlimited (logged if truncated).")
    ap.add_argument("--title-threshold", type=float, default=0.90)
    ap.add_argument("--corpus-fuzzy-threshold", type=float, default=0.95)
    ap.add_argument("--coupling-min-shared", type=int, default=2)
    ap.add_argument("--grey-min-seeds", type=int, default=2)
    ap.add_argument("--grey-decisions",
                    help="Edited cc_grey_references.csv, or cc_report.xlsx (sheet Grey_review), from an earlier run.")
    ap.add_argument("--no-abstract-enrichment", action="store_true",
                    help="Do not fetch missing abstracts for new records (S2 batch, OpenAlex, Crossref).")
    ap.add_argument("--runtime-profile", default=str(Path(__file__).resolve().parent / "API_RUNTIME_PROFILE_v4.json"),
                    help="Pipeline runtime profile; supplies the Phase-1 model for the cost estimate.")
    ap.add_argument("--phase1-model", help="Override the Phase-1 model used for the cost estimate.")
    ap.add_argument("--phase1-price-in", type=float, help="USD per 1M input tokens (default: built-in list price).")
    ap.add_argument("--phase1-price-cached", type=float, help="USD per 1M cached input tokens.")
    ap.add_argument("--phase1-price-out", type=float, help="USD per 1M output tokens (incl. reasoning).")
    ap.add_argument("--phase1-batch-discount", type=float, default=0.5,
                    help="Discount of the Batch API relative to list price (default 0.5 = 50%%; verify).")
    ap.add_argument("--phase1-max-output-tokens", type=int, default=1600,
                    help="Phase-1 max_output_tokens; used as the output upper bound per record.")
    ap.add_argument("--phase1-usage-from",
                    help="Folder or JSONL with earlier Phase-1 API results; their 'usage' fields calibrate the estimate.")
    ap.add_argument("--prior-candidates", nargs="*", default=[], help="cc_candidates.jsonl of earlier iterations.")
    ap.add_argument("--protocol-xlsx", help="Search protocol workbook; an updated COPY is written to output-dir.")
    ap.add_argument("--append-to-bib", help="Corpus .bib; a combined COPY (corpus + delta) is written to output-dir.")
    ap.add_argument("--limit-seeds", type=int, default=0)
    ap.add_argument("--strict", action="store_true", help="Exit non-zero if any retrieval error occurred.")
    return ap


def run(args: argparse.Namespace, *, transport: cc.Transport | None = None,
        sleep: Callable[[float], None] | None = None, log: Callable[[str], None] = print) -> dict[str, Any]:
    started = cc.utc_now()
    run_date = started[:10]
    out = Path(args.output_dir).resolve()
    out.mkdir(parents=True, exist_ok=True)
    cache_dir = Path(args.cache_dir).resolve() if args.cache_dir else out.parent / "_cc_cache"
    directions = [d.strip() for d in args.directions.split(",") if d.strip()]
    indexes = [i.strip() for i in args.indexes.split(",") if i.strip()]
    bad = [d for d in directions if d not in {"backward", "forward"}] + [i for i in indexes if i not in {"openalex", "s2"}]
    if bad:
        raise SystemExit(f"Unknown direction/index: {bad}")
    k = int(args.iteration)
    errors: list[dict[str, Any]] = []
    warnings: list[str] = []
    removed_legacy = []
    for name in LEGACY_OUTPUTS:
        old = out / name
        if old.is_file():
            old.unlink()
            removed_legacy.append(name)
    if removed_legacy:
        log(f"[cc] removed outdated duplicate outputs: {', '.join(removed_legacy)}")

    def err(seed_id: str, stage: str, exc: Exception) -> None:
        errors.append({"seed": seed_id, "stage": stage, "error": http.redact(str(exc))[:400]})
        log(f"  ! {seed_id} {stage}: {http.redact(str(exc))[:200]}")

    secrets = [args.openalex_api_key, args.s2_api_key, args.mailto, args.springer_api_key, args.ieee_api_key,
               args.elsevier_api_key, args.elsevier_insttoken]
    http = cc.CachedHttp(
        cache_dir, transport=transport, offline=args.offline, refresh=args.refresh_cache,
        sleep=sleep or __import__("time").sleep, secrets=secrets, log=log,
        intervals={"api.openalex.org": 0.04 if args.openalex_api_key else 0.12},
    )
    oa = cc.OpenAlexClient(http, api_key=args.openalex_api_key, mailto=args.mailto) if "openalex" in indexes else None
    s2 = cc.SemanticScholarClient(http, api_key=args.s2_api_key) if "s2" in indexes else None
    cr = None if args.no_crossref else cc.CrossrefClient(http, mailto=args.mailto)
    grobid = None
    grobid_version = None
    if not args.no_grobid:
        grobid = cc.GrobidClient(http, args.grobid_url, timeout=args.grobid_timeout)
        version_file = cache_dir / "grobid_version.txt"
        if args.offline:
            grobid_version = version_file.read_text(encoding="utf-8").strip() if version_file.exists() else "unknown"
            log(f"[grobid] offline replay with cached GROBID {grobid_version} output")
        elif grobid.is_alive():
            grobid_version = grobid.version()
            version_file.write_text(grobid_version, encoding="utf-8")
            log(f"[grobid] {args.grobid_url} alive, version {grobid_version}")
        elif args.allow_missing_grobid:
            warnings.append(f"GROBID not reachable at {args.grobid_url}; reference-list track skipped.")
            log("[grobid] not reachable, continuing without (--allow-missing-grobid)")
            grobid = None
        else:
            raise SystemExit(
                f"GROBID is not reachable at {args.grobid_url}.\n"
                "Start it with:  docker run --rm --init --ulimit core=0 -p 8070:8070 grobid/grobid:0.9.1-crf\n"
                "or re-run with --no-grobid / --allow-missing-grobid."
            )
    if args.grobid_tei_cache:
        grobid = TeiCacheGrobid(Path(args.grobid_tei_cache), grobid)
        grobid_version = grobid_version or "tei_cache"
        log(f"[grobid] reference lists from the TEI cache {args.grobid_tei_cache}"
            + ("" if grobid.service else " (no GROBID service: PDFs without cached TEI are skipped)"))
    if not args.openalex_api_key and oa and "forward" in directions:
        warnings.append("No OpenAlex API key: forward citations from OpenAlex are limited to the first page "
                        "(100 per seed) and flagged as truncated. A free key lifts this.")
    if not args.s2_api_key and s2:
        warnings.append("No Semantic Scholar API key: requests use the shared public pool and may be slowed by 429s.")
    if not args.mailto:
        warnings.append("No --mailto given: Crossref polite pool is not used.")
    for w in warnings:
        log(f"[warn] {w}")

    # ---------------- inputs
    corpus_records = read_jsonl(Path(args.corpus))
    corpus_by_id = {str(r.get("record_id")): r for r in corpus_records}
    corpus = cc.CorpusIndex(corpus_records, fuzzy_threshold=args.corpus_fuzzy_threshold)
    seeds = load_seeds(Path(args.seeds), corpus_by_id, args.limit_seeds or None)
    if not seeds:
        raise SystemExit("No seeds found (need a record_id column).")
    pdf_dir = Path(args.pdf_dir) if args.pdf_dir else None
    pdf_map = load_pdf_map(Path(args.pdf_map)) if args.pdf_map else {}
    log(f"[cc] iteration {k}: {len(seeds)} seeds, corpus {len(corpus_records)} records, cache {cache_dir}")

    # ---------------- 1. resolve seeds
    info: dict[str, dict[str, Any]] = {}
    for n, seed in enumerate(seeds, 1):
        rid = seed["record_id"]
        si = {**seed, "oa_id": "", "s2_id": "", "oa_method": "", "s2_method": "", "doi_recovered": "",
              "oa_refs": [], "notes": [], "truncated": [], "s2_reference_count": None, "s2_citation_count": None,
              "oa_cited_by_count": None}
        pdf, pdf_method = resolve_pdf(seed, pdf_dir, pdf_map)
        si["pdf_resolved"] = str(pdf) if pdf else ""
        si["pdf_method"] = pdf_method
        si["pdf_sha256"] = cc.sha256_file(pdf) if pdf else ""
        doi = seed["doi"]
        if oa:
            work, method = None, ""
            try:
                if doi:
                    work, method = oa.work_by_doi(doi), "doi"
                if not work and seed["title"] and cr:
                    for item in cr.bibliographic(f"{seed['title']} {seed['year'] or ''}"):
                        ok, _ = cc.accept_crossref_match({"title": seed["title"], "year": seed["year"]}, item,
                                                         args.title_threshold)
                        if ok:
                            si["doi_recovered"] = cc.normalize_doi(item.get("DOI"))
                            work, method = oa.work_by_doi(si["doi_recovered"]), "crossref_title_to_doi"
                            break
                if not work and seed["title"]:
                    best, best_sim = None, 0.0
                    for w in oa.search_title(seed["title"], seed["year"]):
                        sim = cc.title_similarity(seed["title"], w.get("title") or w.get("display_name"))
                        if sim > best_sim and cc.years_compatible(seed["year"], cc.parse_year(w.get("publication_year"))):
                            best, best_sim = w, sim
                    if best and best_sim >= args.title_threshold:
                        work, method = best, "openalex_title_search"
            except (cc.HttpError, cc.CacheMiss) as exc:
                err(rid, "resolve_openalex", exc)
            if work:
                node = cc.node_from_openalex(work)
                si.update(oa_id=node["oa_id"], oa_method=method, oa_refs=node["referenced_works"],
                          oa_cited_by_count=node["cited_by_count"], oa_node=node)
                if seed["title"] and cc.title_similarity(seed["title"], node["title"]) < 0.6:
                    si["notes"].append("openalex_title_differs_from_corpus_title")
            else:
                si["notes"].append("not_resolved_in_openalex")
        if s2:
            p, method = None, ""
            try:
                d = doi or si["doi_recovered"]
                if d:
                    p, method = s2.paper(f"DOI:{d}"), "doi"
                if not p and seed["title"]:
                    m = s2.match_title(seed["title"])
                    if m and cc.title_similarity(seed["title"], m.get("title")) >= args.title_threshold \
                            and cc.years_compatible(seed["year"], cc.parse_year(m.get("year"))):
                        p, method = m, "title_match"
            except (cc.HttpError, cc.CacheMiss) as exc:
                err(rid, "resolve_s2", exc)
            if p:
                si.update(s2_id=p.get("paperId") or "", s2_method=method,
                          s2_reference_count=p.get("referenceCount"), s2_citation_count=p.get("citationCount"))
            else:
                si["notes"].append("not_resolved_in_semantic_scholar")
        info[rid] = si
        log(f"[seed {n}/{len(seeds)}] {rid[:60]} oa={si['oa_id'] or '-'} s2={(si['s2_id'] or '-')[:12]} "
            f"pdf={'yes' if pdf else 'no'}")

    registry = cc.CandidateRegistry()
    grey_obs: list[dict[str, Any]] = []
    counts: dict[str, Counter] = defaultdict(Counter)

    # ---------------- 2. backward
    if "backward" in directions and oa:
        all_refs = sorted({r for si in info.values() for r in si["oa_refs"]})
        works: dict[str, dict[str, Any]] = {}
        if all_refs:
            log(f"[backward/openalex] fetching {len(all_refs)} referenced works")
            works = oa.works_by_ids(all_refs)
            for msg in oa.batch_errors:
                err("*", "backward_openalex_batch", Exception(msg))
        for rid, si in info.items():
            for ref in si["oa_refs"]:
                w = works.get(ref)
                if w:
                    registry.add(cc.node_from_openalex(w), seed_record_id=rid, direction="backward",
                                 index="openalex", iteration=k, retrieved_utc=run_date)
                    counts[rid]["backward_openalex"] += 1
                else:
                    counts[rid]["backward_openalex_missing"] += 1
    if "backward" in directions and s2:
        for rid, si in info.items():
            if not si["s2_id"]:
                continue
            try:
                refs, meta = s2.references(si["s2_id"])
            except (cc.HttpError, cc.CacheMiss) as exc:
                err(rid, "backward_s2", exc)
                si["s2_backward_status"] = "error"
                continue
            if meta.get("truncated"):
                si["truncated"].append(f"backward_s2:{meta['truncated']}")
            si["s2_ref_items_raw"] = meta.get("raw_items", 0)
            si["s2_ref_items_empty"] = meta.get("empty_items", 0)
            si["s2_backward_status"] = _s2_status(meta, si.get("s2_reference_count"), "reference")
            if meta.get("extra"):
                si["notes"].append("s2_references_response_keys=" + ",".join(sorted(meta["extra"])))
            for p in refs:
                node = cc.node_from_s2(p)
                if node["s2_id"] or node["doi"]:
                    registry.add(node, seed_record_id=rid, direction="backward", index="s2",
                                 iteration=k, retrieved_utc=run_date)
                    counts[rid]["backward_s2"] += 1
                elif node["title"]:
                    grey_obs.append({"node": node, "seed_record_id": rid, "index": "s2"})
                    counts[rid]["backward_s2_unresolved"] += 1

    # ---------------- 3. GROBID reference lists
    tei_dir = out / "grobid_tei"
    if "backward" in directions and grobid:
        tei_dir.mkdir(exist_ok=True)
        api_obs_by_seed: dict[str, list[tuple[int, dict[str, Any]]]] = defaultdict(list)
        for i, o in enumerate(registry.obs):
            if o["direction"] == "backward" and o["index"] in {"openalex", "s2"}:
                api_obs_by_seed[o["seed_record_id"]].append((i, o["node"]))
        jobs = [(rid, si) for rid, si in info.items() if si["pdf_resolved"]]
        log(f"[grobid] processing {len(jobs)} PDFs with {args.grobid_workers} worker(s)")

        def _proc(job):
            rid, si = job
            try:
                tei, _ = grobid.process_references(Path(si["pdf_resolved"]), version_hint=grobid_version)
                return rid, tei, None
            except Exception as exc:  # noqa: BLE001 - logged per seed
                return rid, None, exc

        with ThreadPoolExecutor(max_workers=max(1, args.grobid_workers)) as pool:
            results = list(pool.map(_proc, jobs))
        for rid, tei, exc in sorted(results, key=lambda x: x[0]):
            si = info[rid]
            if exc is not None:
                err(rid, "grobid", exc)
                si["notes"].append("grobid_failed")
                continue
            safe = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in rid)[:120]
            (tei_dir / f"{safe}.tei.xml").write_text(tei or "", encoding="utf-8")
            try:
                refs = cc.parse_grobid_tei(tei or "")
            except Exception as exc:  # noqa: BLE001
                err(rid, "grobid_parse", exc)
                continue
            _link_grobid_refs(rid, si, refs, registry, grey_obs, counts, oa, cr, args, k, run_date, err,
                              api_obs_by_seed.get(rid, []))

    # ---------------- 4. forward
    if "forward" in directions:
        cap = args.max_forward_per_seed or None
        for rid, si in info.items():
            if oa and si["oa_id"]:
                try:
                    works_fw, meta = oa.citing(si["oa_id"], cap)
                    if meta.get("truncated"):
                        si["truncated"].append(f"forward_openalex:{meta['truncated']}"
                                               f"({meta['retrieved']}/{meta['total_reported']})")
                    for w in works_fw:
                        registry.add(cc.node_from_openalex(w), seed_record_id=rid, direction="forward",
                                     index="openalex", iteration=k, retrieved_utc=run_date)
                        counts[rid]["forward_openalex"] += 1
                except (cc.HttpError, cc.CacheMiss) as exc:
                    err(rid, "forward_openalex", exc)
            if s2 and si["s2_id"]:
                try:
                    papers, meta = s2.citations(si["s2_id"], cap)
                    if meta.get("truncated"):
                        si["truncated"].append(f"forward_s2:{meta['truncated']}")
                    si["s2_forward_status"] = _s2_status(meta, si.get("s2_citation_count"), "citation")
                    for p in papers:
                        node = cc.node_from_s2(p)
                        if node["s2_id"] or node["doi"]:
                            registry.add(node, seed_record_id=rid, direction="forward", index="s2",
                                         iteration=k, retrieved_utc=run_date)
                            counts[rid]["forward_s2"] += 1
                except (cc.HttpError, cc.CacheMiss) as exc:
                    err(rid, "forward_s2", exc)
                    si["s2_forward_status"] = "error"

    # ---------------- 5. grey refs that another source did resolve
    title_owner: dict[str, list[int]] = defaultdict(list)
    for i, o in enumerate(registry.obs):
        tk = cc.title_key(o["node"].get("title"))
        if tk:
            title_owner[tk].append(i)
    remaining_grey = []
    for g in grey_obs:
        tk = cc.title_key(g["node"].get("title"))
        target = None
        for i in title_owner.get(tk or "", []):
            if cc.years_compatible(g["node"].get("year"), registry.obs[i]["node"].get("year"), 1):
                target = i
                break
        if target is None:
            remaining_grey.append(g)
            continue
        j = registry.add(g["node"], seed_record_id=g["seed_record_id"], direction="backward", index=g["index"],
                         iteration=k, retrieved_utc=run_date, resolution=f"{g['index']}_title_matched_resolved")
        registry.link(j, target)

    title_merges = registry.merge_by_title()
    candidates, obs_to_key = registry.consolidate()

    # ---------------- 6. dedup, windows, signals
    seed_dois = {}
    seed_titles = {}
    for rid, si in info.items():
        for d in {si["doi"], si["doi_recovered"], (si.get("oa_node") or {}).get("doi")}:
            if d:
                seed_dois[d] = rid
        if si["title"]:
            seed_titles[cc.normalize_title(si["title"])] = rid
        if si.get("oa_node", {}).get("title"):
            seed_titles[cc.normalize_title(si["oa_node"]["title"])] = rid
    seed_oa = {si["oa_id"]: rid for rid, si in info.items() if si["oa_id"]}
    seed_s2 = {si["s2_id"]: rid for rid, si in info.items() if si["s2_id"]}
    prior_dois, prior_titles = set(), set()
    for p in args.prior_candidates or []:
        for row in read_jsonl(Path(p)):
            prior_dois.update(row.get("dois") or [])
            if row.get("title"):
                prior_titles.add(cc.normalize_title(row["title"]))
    seed_refs = {rid: set(si["oa_refs"]) for rid, si in info.items() if si["oa_refs"]}

    for c in candidates:
        seed_hit = next((seed_dois[d] for d in c["dois"] if d in seed_dois), None) \
            or next((seed_oa[x] for x in c["oa_ids"] if x in seed_oa), None) \
            or next((seed_s2[x] for x in c["s2_ids"] if x in seed_s2), None)
        if not seed_hit and c.get("title"):
            sr = seed_titles.get(cc.normalize_title(c["title"]))
            if sr and cc.years_compatible(c.get("year"), info[sr]["year"], 1):
                seed_hit = sr
        m = corpus.match(c["dois"], c.get("title"), c.get("year"))
        c["is_seed_record_id"] = seed_hit or ""
        c["corpus_record_id"] = m["record_id"] if m else ""
        c["corpus_match_method"] = m["method"] if m else ""
        c["corpus_match_score"] = m["score"] if m else ""
        c["corpus_status"] = m["status"] if m else ""
        y = c.get("year")
        if y is None:
            c["year_status"] = "year_unknown"
        elif args.year_max and y > args.year_max:
            c["year_status"] = "post_cutoff"
        elif args.year_min and y < args.year_min:
            c["year_status"] = "pre_window"
        else:
            c["year_status"] = "in_window"
        prior = any(d in prior_dois for d in c["dois"]) or \
            (c.get("title") and cc.normalize_title(c["title"]) in prior_titles)
        if seed_hit:
            status = "seed"
        elif m:
            status = "in_corpus"
        elif prior:
            status = "seen_prior_iteration"
        elif not c.get("title"):
            status = "no_title"
        elif str(c.get("type") or "").lower() in NON_SCREENABLE_TYPES:
            status = "excluded_doc_type"
        else:
            status = "new"
        c["dedup_status"] = status
        c["for_screening"] = status == "new" and c["year_status"] in {"in_window", "year_unknown"}
        c.update(cc.coupling_metrics(c["referenced_works"], seed_refs, args.coupling_min_shared))
        c["abstract_source"] = "citation_index" if c.get("abstract") else ""
        c["iteration"] = k

    # ---------------- 6b. abstracts for records that go to Phase 1 (shared module, only missing ones)
    enrichment: Counter = Counter()
    abstract_sources: dict[str, Any] = {}
    targets = [c for c in candidates if c["for_screening"] and not c.get("abstract")]
    if targets and not args.no_abstract_enrichment:
        log(f"[abstracts] {len(targets)} new records without abstract")
        abs_http = http if not args.abstract_cache_dir else cc.CachedHttp(
            Path(args.abstract_cache_dir), transport=transport, offline=args.offline, refresh=args.refresh_cache,
            sleep=sleep or __import__("time").sleep, secrets=secrets, log=log,
            intervals={"api.openalex.org": 0.04 if args.openalex_api_key else 0.12})
        enricher = ae.build_enricher(
            abs_http, s2_key=args.s2_api_key, openalex_key=args.openalex_api_key, mailto=args.mailto,
            springer_key=args.springer_api_key, ieee_key=args.ieee_api_key, elsevier_key=args.elsevier_api_key,
            elsevier_insttoken=args.elsevier_insttoken,
            sources=[x.strip() for x in args.abstract_sources.split(",") if x.strip()],
            springer_budget=args.springer_budget, ieee_budget=args.ieee_budget,
            s2=s2 if abs_http is http else None, oa=oa if abs_http is http else None,
            cr=cr if abs_http is http else None, log=log)
        items = [ae.Item(key=c["candidate_key"], doi=(c["dois"] or [""])[0], s2_id=(c["s2_ids"] or [""])[0],
                         title=c.get("title") or "", year=c.get("year"), has_openalex_record=bool(c["oa_ids"]))
                 for c in targets]
        res_abs = enricher.run(items)
        for e in res_abs.errors:
            err("*", "abstracts", Exception(e))
        by_key = {c["candidate_key"]: c for c in targets}
        for key, hit in res_abs.found.items():
            by_key[key]["abstract"], by_key[key]["abstract_source"] = hit["abstract"], hit["source"]
        enrichment = Counter({kk: vv for kk, vv in res_abs.stats.items() if vv})
        enrichment["targets"] = len(targets)
        enrichment["still_missing"] = res_abs.stats.get("still_missing", 0)
        abstract_sources = res_abs.providers
        for name, st in abstract_sources.items():
            if st.get("reason"):
                log(f"[abstracts] {name}: {st['reason']}")
    else:
        enrichment["targets"] = len(targets)
        enrichment["still_missing"] = len(targets)
    for c in candidates:
        c["has_abstract"] = bool(c.get("abstract"))

    # ---------------- 7. grey clusters and reviewed decisions
    clusters = cc.build_grey_clusters(remaining_grey, corpus, args.grey_min_seeds)
    decisions: dict[str, dict[str, Any]] = {}
    if args.grey_decisions:
        for row in read_table(Path(args.grey_decisions), sheet="Grey_review"):
            gid = str(row.get("grey_id") or "").strip()
            action = str(row.get("review_action") or "").strip().lower()
            if not gid:
                continue
            if action not in GREY_ACTIONS:
                warnings.append(f"grey decision {gid}: unknown review_action '{action}' ignored")
                continue
            decisions[gid] = {"review_action": action, "review_note": row.get("review_note") or ""}
    known_grey = {c["grey_id"] for c in clusters}
    for gid in sorted(set(decisions) - known_grey):
        warnings.append(f"grey decision {gid} does not match any grey cluster of this run")
    for gc in clusters:
        d = decisions.get(gc["grey_id"], {})
        gc["review_action"] = d.get("review_action", "")
        gc["review_note"] = d.get("review_note", "")

    # ---------------- 8. edges
    edge_rows: dict[tuple, dict[str, Any]] = {}
    for i, o in enumerate(registry.obs):
        key = (o["seed_record_id"], o["direction"], o["index"], obs_to_key[i])
        row = edge_rows.get(key)
        if row is None:
            n = o["node"]
            edge_rows[key] = {
                "iteration": k, "seed_record_id": o["seed_record_id"], "direction": o["direction"],
                "index": o["index"], "candidate_key": obs_to_key[i], "edge_type": "candidate",
                "resolutions": {o["resolution"]}, "native_id": n.get("oa_id") or n.get("s2_id") or n.get("grobid_id") or "",
                "n_mentions": 1, "run_date": o["retrieved_utc"],
            }
        else:
            row["resolutions"].add(o["resolution"])
            row["n_mentions"] += 1
    grey_key_to_id = cc.grey_key_index(clusters)
    for g in remaining_grey:
        gk = cc.grey_cluster_key(g["node"])
        if not gk:
            continue
        key = (g["seed_record_id"], "backward", g["index"], grey_key_to_id[gk])
        row = edge_rows.get(key)
        if row is None:
            edge_rows[key] = {
                "iteration": k, "seed_record_id": g["seed_record_id"], "direction": "backward",
                "index": g["index"], "candidate_key": grey_key_to_id[gk], "edge_type": "grey",
                "resolutions": {"unresolved"}, "native_id": g["node"].get("grobid_id") or "",
                "n_mentions": 1, "run_date": run_date,
            }
        else:
            row["n_mentions"] += 1
    edges = sorted(edge_rows.values(), key=lambda r: (r["seed_record_id"], r["direction"], r["index"], r["candidate_key"]))
    for e in edges:
        e["resolutions"] = sorted(e["resolutions"])

    # ---------------- 9. delta bib
    bib_parts = []
    for c in candidates:
        c["bib_key"] = ""
        if not c["for_screening"]:
            continue
        bkey = f"cc{k}_{cc.short_hash(c['candidate_key'], 10)}"
        c["bib_key"] = bkey
        note = (f"CTIpedia citation chasing; iteration={k}; directions={'+'.join(c['directions'])}; "
                f"indexes={'+'.join(c['indexes'])}; cited_by_n_seeds={c['cited_by_n_seeds']}; "
                f"cites_n_seeds={c['cites_n_seeds']}; candidate_key={c['candidate_key']}")
        bib_parts.append(cc.bib_entry(bkey, c, note))
    for gc in clusters:
        gc["bib_key"] = ""
        if gc.get("review_action") != "include_for_screening":
            continue
        bkey = f"cc{k}_g_{gc['grey_id'][5:]}"
        gc["bib_key"] = bkey
        pseudo = {"title": gc["title"], "year": gc["year"], "authors": gc["authors"], "venue": gc["venue"],
                  "type": gc["ref_type_guess"], "dois": [], "url": (gc["urls"] or [None])[0], "abstract": None}
        note = (f"CTIpedia citation chasing; iteration={k}; grey literature reviewed for screening; "
                f"grey_id={gc['grey_id']}; cited_by_n_seeds={gc['cited_by_n_seeds']}; "
                f"review_note={gc.get('review_note') or ''}")
        bib_parts.append(cc.bib_entry(bkey, pseudo, note))
    header = (f"% CTIpedia citation chasing delta, iteration {k}, generated {started}\n"
              f"% {CC_HEADER_NOTE}\n\n")
    delta_path = out / f"cc_delta_iter{k}.bib"
    delta_path.write_text(header + "\n\n".join(bib_parts) + ("\n" if bib_parts else ""), encoding="utf-8")
    if args.append_to_bib:
        src = Path(args.append_to_bib)
        combined = out / f"combined_{src.stem}_plus_cc_iter{k}.bib"
        combined.write_text(src.read_text(encoding="utf-8-sig") + f"\n\n% --- CTIpedia citation chasing iteration {k} ---\n\n"
                            + "\n\n".join(bib_parts) + "\n", encoding="utf-8")

    # ---------------- 10. per-seed table, snowballing log, PRISMA
    status_by_key = {c["candidate_key"]: c for c in candidates}
    per_combo: dict[tuple, Counter] = defaultdict(Counter)
    for e in edges:
        combo = (e["seed_record_id"], e["direction"], e["index"])
        if e["edge_type"] == "grey":
            per_combo[combo]["grey"] += 1
            continue
        c = status_by_key[e["candidate_key"]]
        per_combo[combo]["candidates"] += 1
        per_combo[combo][c["dedup_status"]] += 1
        if c["year_status"] == "post_cutoff":
            per_combo[combo]["post_cutoff"] += 1
        if c["for_screening"]:
            per_combo[combo]["for_screening"] += 1

    log_rows = []
    combos_run = []
    for rid, si in info.items():
        for direction in directions:
            idx_list = list(indexes) + (["grobid"] if direction == "backward" and grobid is not None else [])
            for index in idx_list:
                combos_run.append((rid, direction, index))
    for rid, direction, index in combos_run:
        si = info[rid]
        ctr = per_combo.get((rid, direction, index), Counter())
        resolved = {"openalex": bool(si["oa_id"]), "s2": bool(si["s2_id"]), "grobid": bool(si["pdf_resolved"])}[index]
        trunc = [t for t in si["truncated"] if t.startswith(f"{direction}_{index}")]
        tool = INDEX_LABEL[index] + (f" {grobid_version}" if index == "grobid" and grobid_version else "")
        if index == "grobid":
            tool += " + OpenAlex/Crossref resolution"
        notes = (f"record_id={rid}; for_screening={ctr['for_screening']}; in_corpus={ctr['in_corpus']}; "
                 f"seeds={ctr['seed']}; post_cutoff={ctr['post_cutoff']}; grey_unresolved={ctr['grey']}")
        if not resolved:
            notes += "; seed not resolved / no PDF for this source"
        if trunc:
            notes += "; truncated=" + ",".join(trunc)
        log_rows.append({
            "Seed Paper (DOI/ID)": si["doi"] or si["doi_recovered"] or rid,
            "Direction": direction.capitalize(),
            "Tool/DB": tool,
            "Date": run_date,
            "Candidates Found": ctr["candidates"],
            "New Included": "",
            "Iteration": k,
            "Notes": notes,
        })

    seed_rows = []
    for rid, si in info.items():
        c = counts[rid]
        seed_rows.append({
            "record_id": rid, "doi": si["doi"], "doi_recovered": si["doi_recovered"], "title": si["title"],
            "year": si["year"], "oa_id": si["oa_id"], "oa_method": si["oa_method"], "s2_id": si["s2_id"],
            "s2_method": si["s2_method"], "pdf_resolved": si["pdf_resolved"], "pdf_method": si["pdf_method"],
            "pdf_sha256": si["pdf_sha256"],
            "backward_openalex": c["backward_openalex"], "backward_openalex_missing": c["backward_openalex_missing"],
            "backward_s2": c["backward_s2"], "backward_s2_unresolved": c["backward_s2_unresolved"],
            "s2_reference_count": si["s2_reference_count"],
            "s2_ref_items_raw": si.get("s2_ref_items_raw", ""), "s2_ref_items_empty": si.get("s2_ref_items_empty", ""),
            "s2_backward_status": si.get("s2_backward_status", "not_run" if not si["s2_id"] else ""),
            "grobid_refs": c["grobid_refs"], "grobid_duplicates_in_list": c["grobid_duplicates"],
            "grobid_matched_index": c["grobid_matched_index"], "grobid_resolved_doi": c["grobid_resolved_doi"],
            "grobid_resolved_crossref": c["grobid_resolved_crossref"], "grobid_unresolved": c["grobid_unresolved"],
            "grobid_share_not_in_indexes": round(1 - c["grobid_matched_index"] / c["grobid_refs"], 3) if c["grobid_refs"] else "",
            "forward_openalex": c["forward_openalex"], "oa_cited_by_count": si["oa_cited_by_count"],
            "forward_s2": c["forward_s2"], "s2_citation_count": si["s2_citation_count"],
            "s2_forward_status": si.get("s2_forward_status", "not_run" if not si["s2_id"] else ""),
            "truncated": si["truncated"], "notes": si["notes"],
        })

    sc = Counter(c["dedup_status"] for c in candidates)
    yc = Counter(c["year_status"] for c in candidates if c["dedup_status"] == "new")
    in_corpus_proceed = sum(1 for c in candidates if c["dedup_status"] == "in_corpus" and c["corpus_status"] == "PROCEED")
    n_for_screening = sum(1 for c in candidates if c["for_screening"])
    n_grey_included = sum(1 for g in clusters if g.get("review_action") == "include_for_screening")
    cand_edges = [e for e in edges if e["edge_type"] == "candidate"]
    prisma = {
        "iteration": k,
        "run_started_utc": started,
        "seeds": len(info),
        "seeds_resolved_openalex": sum(1 for si in info.values() if si["oa_id"]),
        "seeds_resolved_s2": sum(1 for si in info.values() if si["s2_id"]),
        "seeds_with_pdf": sum(1 for si in info.values() if si["pdf_resolved"]),
        "records_identified_citation_searching": len(cand_edges),
        "records_identified_by_direction": dict(Counter(e["direction"] for e in cand_edges)),
        "records_identified_by_index": dict(Counter(e["index"] for e in cand_edges)),
        "unique_works_after_merging": len(candidates),
        "duplicates_removed_within_citation_searching": len(cand_edges) - len(candidates),
        "title_merges": title_merges,
        "seed_records_found_again": sc["seed"],
        "already_in_corpus": sc["in_corpus"],
        "already_in_corpus_status_PROCEED": in_corpus_proceed,
        "seen_in_prior_iteration": sc["seen_prior_iteration"],
        "new_without_title_not_screenable": sc["no_title"],
        "new_non_research_doc_type_excluded": sc["excluded_doc_type"],
        "new_post_cutoff_excluded_year_policy": yc["post_cutoff"],
        "new_pre_window_excluded": yc["pre_window"],
        "new_records_for_screening": n_for_screening + n_grey_included,
        "of_which_year_unknown": yc["year_unknown"],
        "of_which_grey_reviewed_included": n_grey_included,
        "grey_clusters_unresolved": len(clusters),
        "grey_clusters_check_manually": sum(1 for g in clusters if g["suggested_action"] == "check_manually"),
        "grey_clusters_already_in_corpus": sum(1 for g in clusters if g["suggested_action"] == "already_in_corpus"),
        "grey_clusters_noise": sum(1 for g in clusters if g["suggested_action"] == "noise"),
        "corpus_overlap_share_raw": round(sc["in_corpus"] / (sc["in_corpus"] + n_for_screening), 4)
        if (sc["in_corpus"] + n_for_screening) else None,
        "note_recall": ("corpus_overlap_share_raw counts all candidates, relevant or not. The recall indicator for "
                        "the database search is relevant_in_corpus / (relevant_in_corpus + relevant_new), computed "
                        "after the delta has passed Phase 1/2. Citation network and indexing are not independent, "
                        "so the indicator is optimistic."),
        "stop_rule": "Iterate with the new full-text includes as seeds; stop when an iteration yields no new includes.",
    }

    s2_unusable = Counter(si.get("s2_backward_status") for si in info.values()
                          if si.get("s2_backward_status") in {"empty_despite_reference_count", "only_empty_placeholders"})
    if s2_unusable:
        warnings.append(
            f"Semantic Scholar returned no usable references for {sum(s2_unusable.values())} seed(s) although it "
            f"reports reference counts ({', '.join(f'{kk}={vv}' for kk, vv in sorted(s2_unusable.items()))}; see "
            "s2_backward_status in cc_seeds_resolved.csv). Backward coverage for these seeds rests on OpenAlex and GROBID.")
    screening_records = [c for c in candidates if c["for_screening"]] + [
        {"title": g["title"], "year": g["year"], "venue": g["venue"], "dois": [], "type": g["ref_type_guess"],
         "abstract": None} for g in clusters if g.get("review_action") == "include_for_screening"]
    phase1_estimate = estimate_phase1(screening_records, args, n_seeds=len(info), warn=warnings.append)

    # ---------------- 11. write everything
    cand_cols = ["candidate_key", "dedup_status", "for_screening", "year_status", "title", "year", "years_observed",
                 "venue", "type", "authors", "dois", "oa_ids", "s2_ids", "arxiv_ids", "has_abstract", "abstract_source",
                 "directions", "indexes", "resolutions", "cited_by_n_seeds", "cites_n_seeds", "seeds_backward",
                 "seeds_forward", "bc_max_shared", "bc_max_salton", "bc_best_seed", "bc_n_seeds_coupled",
                 "corpus_record_id", "corpus_match_method", "corpus_match_score", "corpus_status",
                 "is_seed_record_id", "cited_by_count", "n_observations", "url", "bib_key", "iteration"]
    write_jsonl(out / "cc_candidates.jsonl", candidates)
    edge_cols = ["iteration", "seed_record_id", "direction", "index", "candidate_key", "edge_type",
                 "resolutions", "native_id", "n_mentions", "run_date"]
    write_csv(out / "cc_edges.csv", edges, edge_cols)
    seed_cols = list(seed_rows[0].keys()) if seed_rows else ["record_id"]
    write_csv(out / "cc_seeds_resolved.csv", seed_rows, seed_cols)
    grey_cols = ["grey_id", "suggested_action", "review_action", "review_note", "cited_by_n_seeds", "n_mentions",
                 "title", "year", "years_observed", "ref_type_guess", "noise_reason", "organisations", "venue",
                 "authors", "urls", "seeds", "indexes", "in_corpus_record_id", "in_corpus_method", "raw_examples",
                 "bib_key", "cluster_key", "merged_keys"]
    write_csv(out / "cc_grey_references.csv", clusters, grey_cols)
    post = [c for c in candidates if c["dedup_status"] == "new" and c["year_status"] == "post_cutoff"]
    write_csv(out / "cc_post_cutoff_for_update_run.csv", post, cand_cols)
    write_csv(out / "cc_snowballing_log_rows.csv", log_rows, SNOWBALL_LOG_COLUMNS)
    write_json(out / "cc_prisma_other_methods.json", prisma)

    report_path = None
    try:
        extra_summary = [(f"abstracts_{kk}", vv) for kk, vv in sorted(enrichment.items())]
        extra_summary += [(f"phase1_estimate_{kk}", vv) for kk, vv in _flatten(phase1_estimate).items()]
        report_path = _write_report(out / "cc_report.xlsx", prisma, seed_rows, seed_cols, candidates, cand_cols,
                                    clusters, grey_cols, log_rows, edges, edge_cols, warnings, errors, extra_summary)
    except ImportError:
        warnings.append("openpyxl missing: cc_report.xlsx not written")
    protocol_copy = None
    if args.protocol_xlsx:
        try:
            protocol_copy = _append_protocol_copy(Path(args.protocol_xlsx), out, log_rows, k)
        except Exception as exc:  # noqa: BLE001
            warnings.append(f"protocol workbook copy failed: {exc}")

    inputs = {"seeds": args.seeds, "corpus": args.corpus, "pdf_map": args.pdf_map,
              "grey_decisions": args.grey_decisions, "protocol_xlsx": args.protocol_xlsx,
              "append_to_bib": args.append_to_bib}
    manifest = {
        "version": cc.CC_VERSION,
        "run_started_utc": started,
        "run_finished_utc": cc.utc_now(),
        "iteration": k,
        "python": platform.python_version(),
        "platform": platform.platform(),
        "grobid_url": args.grobid_url if grobid else None,
        "grobid_version": grobid_version,
        "parameters": {kk: (("<set>" if vv else "<not set>") if kk in {
            "openalex_api_key", "s2_api_key", "mailto", "springer_api_key", "ieee_api_key", "elsevier_api_key",
            "elsevier_insttoken"} else vv)
                       for kk, vv in sorted(vars(args).items())},
        "input_sha256": {name: cc.sha256_file(Path(p)) for name, p in inputs.items() if p and Path(p).is_file()},
        "prior_candidates_sha256": {p: cc.sha256_file(Path(p)) for p in args.prior_candidates or []},
        "cache_dir": str(cache_dir),
        "http_stats": dict(sorted(http.stats.items())),
        "abstract_enrichment": dict(sorted(enrichment.items())),
        "abstract_sources": abstract_sources,
        "phase1_screening_estimate": phase1_estimate,
        "removed_legacy_outputs": removed_legacy,
        "warnings": warnings,
        "errors": errors,
        "outputs": sorted(p.name for p in out.iterdir() if p.is_file()),
        "report": report_path.name if report_path else None,
        "protocol_copy": protocol_copy.name if protocol_copy else None,
    }
    write_json(out / "cc_run_manifest.json", manifest)

    log("")
    log(f"[cc] seeds {prisma['seeds']} (OpenAlex {prisma['seeds_resolved_openalex']}, S2 {prisma['seeds_resolved_s2']}, "
        f"PDF {prisma['seeds_with_pdf']})")
    log(f"[cc] identified {prisma['records_identified_citation_searching']} -> unique {prisma['unique_works_after_merging']}"
        f" | in corpus {prisma['already_in_corpus']} | seeds {prisma['seed_records_found_again']}"
        f" | post-cutoff {prisma['new_post_cutoff_excluded_year_policy']} | NEW FOR SCREENING {prisma['new_records_for_screening']}")
    log(f"[cc] grey clusters {prisma['grey_clusters_unresolved']} (check manually {prisma['grey_clusters_check_manually']}, "
        f"noise {prisma['grey_clusters_noise']})")
    log(f"[cc] abstracts for new records: missing before {enrichment.get('targets', 0)}, "
        f"filled S2 {enrichment.get('s2_batch', 0)} / OpenAlex {enrichment.get('openalex_doi', 0)} / "
        f"Crossref {enrichment.get('crossref', 0)}, still missing {enrichment.get('still_missing', 0)}")
    cost = phase1_estimate.get("cost_usd") or {}
    if cost:
        log(f"[cc] Phase-1 estimate for {phase1_estimate['records']} records ({phase1_estimate['model']}): "
            f"upper bound ${cost.get('upper_bound_standard')} list / ${cost.get('upper_bound_batch')} batch"
            + (f"; calibrated ${cost.get('calibrated_standard')} / ${cost.get('calibrated_batch')}"
               if "calibrated_standard" in cost else ""))
    log(f"[cc] errors {len(errors)}, warnings {len(warnings)} -> {out}")
    return {"prisma": prisma, "manifest": manifest, "candidates": candidates, "clusters": clusters,
            "edges": edges, "seeds": seed_rows, "errors": errors, "warnings": warnings, "output_dir": out}


CC_HEADER_NOTE = "Provenance per entry in the note field; full audit trail in cc_edges.csv and cc_candidates.jsonl."


def _s2_status(meta: dict[str, Any], reported: Any, what: str) -> str:
    """Classifies a Semantic Scholar references/citations answer."""
    raw = int(meta.get("raw_items") or 0)
    empty = int(meta.get("empty_items") or 0)
    try:
        reported_n = int(reported or 0)
    except (TypeError, ValueError):
        reported_n = 0
    if raw == 0:
        return f"empty_despite_{what}_count" if reported_n > 0 else f"no_{what}s_reported"
    if empty == raw:
        return "only_empty_placeholders"
    if empty:
        return "ok_with_empty_placeholders"
    return "ok"


def _flatten(obj: Any, prefix: str = "") -> dict[str, Any]:
    out: dict[str, Any] = {}
    if isinstance(obj, dict):
        for kk, vv in obj.items():
            out.update(_flatten(vv, f"{prefix}{kk}_" if isinstance(vv, dict) else f"{prefix}{kk}"))
        return out
    return {prefix.rstrip("_"): obj}


def _phase1_model(args) -> str:
    if args.phase1_model:
        return args.phase1_model
    try:
        prof = json.loads(Path(args.runtime_profile).read_text(encoding="utf-8"))
        return str((prof.get("models") or {}).get("phase1") or "gpt-6-luna")
    except (OSError, ValueError):
        return "gpt-5.6-luna"


def _usage_sample(path: Path, model: str, max_files: int = 400, max_lines: int = 200_000) -> dict[str, Any] | None:
    """Mean usage per request from earlier Phase-1 API results (batch output or raw responses)."""
    files = [path] if path.is_file() else sorted(path.rglob("*.jsonl"))[:max_files]
    ins, outs, cached, n_lines = [], [], [], 0
    for f in files:
        try:
            fh = f.open(encoding="utf-8", errors="replace")
        except OSError:
            continue
        with fh:
            for line in fh:
                n_lines += 1
                if n_lines > max_lines:
                    break
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                body = ((obj.get("response") or {}).get("body") if isinstance(obj.get("response"), dict) else None) \
                    or obj.get("body") or obj
                usage = (body or {}).get("usage") if isinstance(body, dict) else None
                if not isinstance(usage, dict) or "output_tokens" not in usage:
                    continue
                m = str((body or {}).get("model") or "")
                if m and model and not m.startswith(model):
                    continue
                ins.append(int(usage.get("input_tokens") or 0))
                outs.append(int(usage.get("output_tokens") or 0))
                cached.append(int((usage.get("input_tokens_details") or {}).get("cached_tokens") or 0))
    if not outs:
        return None
    return {
        "requests": len(outs),
        "input_tokens_mean": round(sum(ins) / len(ins), 1),
        "output_tokens_mean": round(sum(outs) / len(outs), 1),
        "cached_share": round(sum(cached) / sum(ins), 4) if sum(ins) else 0.0,
    }


def estimate_phase1(records: list[dict[str, Any]], args, *, n_seeds: int, warn) -> dict[str, Any]:
    """Token and cost estimate for screening the delta with the unchanged Phase-1 request.

    Input tokens are counted on the real Phase-1 prompt (system prompt + JSON schema +
    user prompt built from the record) with tiktoken when available, else with the
    pipeline's own chars-per-token fallback. Output is bounded by max_output_tokens; with
    --phase1-usage-from the observed means (incl. reasoning tokens and cache hits) give a
    calibrated figure.
    """
    model = _phase1_model(args)
    try:
        import phase1_screen_tka_v5_8 as p1
        system, schema = p1.SYSTEM_PROMPT, json.dumps(p1.phase1_schema())
        build = p1.build_user_prompt
        prompt_source = "phase1_screen_tka_v5_8"
    except Exception as exc:  # noqa: BLE001 - estimate must never break the run
        warn(f"Phase-1 prompt builder not importable ({type(exc).__name__}); estimate uses fixed prompt sizes.")
        system, schema, prompt_source = "x" * 2700, "x" * 4700, "fallback_fixed_sizes"

        def build(r):
            return "\n".join(f"{kk}: {r.get(kk) or ''}" for kk in
                             ("record_id", "entry_type", "year", "venue", "doi", "publisher", "title", "keywords", "abstract"))
    try:
        from split_batch_file_by_tokens import DEFAULT_CHARS_PER_TOKEN_FALLBACK, estimate_tokens, load_encoder
        encoder = load_encoder(model)
        cpt = DEFAULT_CHARS_PER_TOKEN_FALLBACK
    except Exception:  # noqa: BLE001
        encoder, cpt = None, 3.0

        def estimate_tokens(text, enc, fallback):
            return max(1, int(len(text) / fallback) + 1)
    method = "tiktoken" if encoder is not None else f"chars_per_token_{cpt}"
    fixed = estimate_tokens(system, encoder, cpt) + estimate_tokens(schema, encoder, cpt) + 20
    total_in = 0
    for r in records:
        title = r.get("title") or ""
        rec = {
            "record_id": f"99999_{cc.normalize_title(title).replace(' ', '_')[:90]}",
            "entry_type": cc.bib_entry_type(r)[0], "year": r.get("year") or "", "venue": r.get("venue") or "",
            "doi": (r.get("dois") or [""])[0], "publisher": "", "title": title, "keywords": [],
            "abstract": r.get("abstract") or "",
        }
        total_in += fixed + estimate_tokens(build(rec), encoder, cpt)
    n = len(records)
    price = dict(PHASE1_PRICES_USD_PER_MTOK.get(model, {}))
    for key, val in (("input", args.phase1_price_in), ("cached_input", args.phase1_price_cached),
                     ("output", args.phase1_price_out)):
        if val is not None:
            price[key] = val
    est: dict[str, Any] = {
        "model": model,
        "records": n,
        "new_records_per_seed": round(n / n_seeds, 1) if n_seeds else None,
        "prompt_source": prompt_source,
        "token_count_method": method,
        "input_tokens_total": total_in,
        "input_tokens_per_record_mean": round(total_in / n, 1) if n else 0,
        "output_tokens_upper_bound_per_record": args.phase1_max_output_tokens,
        "prices_usd_per_mtok": price,
        "price_source": "built-in list price (see PHASE1_PRICES_USD_PER_MTOK)" if not any(
            v is not None for v in (args.phase1_price_in, args.phase1_price_cached, args.phase1_price_out))
        else "command line",
        "batch_discount_assumed": args.phase1_batch_discount,
    }
    sample = _usage_sample(Path(args.phase1_usage_from), model) if args.phase1_usage_from else None
    if args.phase1_usage_from and not sample:
        warn(f"--phase1-usage-from: no usable 'usage' records found in {args.phase1_usage_from}")
    if sample:
        est["usage_sample"] = sample
    if {"input", "output"} <= set(price):
        disc = 1.0 - float(args.phase1_batch_discount or 0.0)
        upper = total_in / 1e6 * price["input"] + n * args.phase1_max_output_tokens / 1e6 * price["output"]
        cost = {"upper_bound_standard": round(upper, 2), "upper_bound_batch": round(upper * disc, 2)}
        if sample:
            share = sample["cached_share"]
            p_cached = price.get("cached_input", price["input"])
            calib = (total_in * (1 - share) / 1e6 * price["input"] + total_in * share / 1e6 * p_cached
                     + n * sample["output_tokens_mean"] / 1e6 * price["output"])
            cost.update(calibrated_standard=round(calib, 2), calibrated_batch=round(calib * disc, 2))
        est["cost_usd"] = cost
    else:
        warn(f"No price known for Phase-1 model {model}; pass --phase1-price-in/--phase1-price-out for a cost figure.")
    return est


def _link_grobid_refs(rid, si, refs, registry, grey_obs, counts, oa, cr, args, k, run_date, err, api_obs) -> None:
    """Attach GROBID references of one seed to index observations, resolve the rest."""
    by_doi = {n["doi"]: i for i, n in api_obs if n.get("doi")}
    seen = set()
    for ref in refs:
        dedup = ref.get("doi") or cc.normalize_title(ref.get("title")) or cc.normalize_title(ref.get("raw"))
        if not dedup:
            continue
        if dedup in seen:
            counts[rid]["grobid_duplicates"] += 1
            continue
        seen.add(dedup)
        counts[rid]["grobid_refs"] += 1
        target = by_doi.get(ref.get("doi")) if ref.get("doi") else None
        if target is None and ref.get("title"):
            best, best_sim = None, 0.0
            for i, n in api_obs:
                if not n.get("title") or not cc.years_compatible(ref.get("year"), n.get("year"), 1):
                    continue
                sim = cc.title_similarity(ref["title"], n["title"])
                if sim > best_sim:
                    best, best_sim = i, sim
            if best is not None and best_sim >= args.title_threshold:
                target = best
        if target is not None:
            j = registry.add(ref, seed_record_id=rid, direction="backward", index="grobid", iteration=k,
                             retrieved_utc=run_date, resolution="grobid_matched_index")
            registry.link(j, target)
            counts[rid]["grobid_matched_index"] += 1
            continue
        node, resolution = None, ""
        try:
            if ref.get("doi"):
                w = oa.work_by_doi(ref["doi"]) if oa else None
                node, resolution = (cc.node_from_openalex(w), "grobid_doi_openalex") if w else (ref, "grobid_doi_only")
                counts[rid]["grobid_resolved_doi"] += 1
            elif cr and (ref.get("title") or ref.get("raw")):
                query = ref.get("raw") or " ".join(str(x) for x in [ref.get("title"), ref.get("year") or ""] if x)
                for item in cr.bibliographic(query):
                    ok, _ = cc.accept_crossref_match(ref, item, args.title_threshold)
                    if ok:
                        doi = cc.normalize_doi(item.get("DOI"))
                        w = oa.work_by_doi(doi) if oa else None
                        node = cc.node_from_openalex(w) if w else cc.node_from_crossref(item)
                        resolution = "grobid_crossref"
                        counts[rid]["grobid_resolved_crossref"] += 1
                        break
        except (cc.HttpError, cc.CacheMiss) as exc:
            err(rid, "grobid_resolve", exc)
        if node is not None:
            node = dict(node)
            node["raw"] = ref.get("raw")
            registry.add(node, seed_record_id=rid, direction="backward", index="grobid", iteration=k,
                         retrieved_utc=run_date, resolution=resolution)
        else:
            grey_obs.append({"node": ref, "seed_record_id": rid, "index": "grobid"})
            counts[rid]["grobid_unresolved"] += 1


def _write_report(path: Path, prisma, seed_rows, seed_cols, candidates, cand_cols, clusters, grey_cols,
                  log_rows, edges, edge_cols, warnings, errors, extra_summary=()) -> Path:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    ws = wb.active
    ws.title = "Summary"
    ws.append(["Metric", "Value"])
    for kk, vv in list(prisma.items()) + list(extra_summary):
        ws.append([kk, flat(vv) if not isinstance(vv, (int, float)) or isinstance(vv, bool) else vv])
    ws.append([])
    for w in warnings:
        ws.append(["warning", w])
    for e in errors:
        ws.append(["error", f"{e['seed']} {e['stage']}: {e['error']}"])
    head_font = Font(bold=True)
    edit_fill = PatternFill("solid", fgColor="FFF2CC")

    def sheet(name: str, cols: list[str], rows: list[dict[str, Any]], editable: set[str] = frozenset()):
        s = wb.create_sheet(name)
        s.append(cols)
        for r in rows:
            s.append([flat(r.get(c)) if not isinstance(r.get(c), (int, float)) or isinstance(r.get(c), bool)
                      else r.get(c) for c in cols])
        for i, c in enumerate(cols, 1):
            cell = s.cell(row=1, column=i)
            cell.font = head_font
            if c in editable:
                cell.fill = edit_fill
            s.column_dimensions[get_column_letter(i)].width = min(60, max(10, len(c) + 2))
        s.freeze_panes = "A2"
        if rows:
            s.auto_filter.ref = s.dimensions
        return s

    for c in ws["A"]:
        c.alignment = Alignment(wrap_text=False)
    ws["A1"].font = head_font
    ws["B1"].font = head_font
    ws.column_dimensions["A"].width = 45
    ws.column_dimensions["B"].width = 90
    sheet("New_for_screening", cand_cols, [c for c in candidates if c["for_screening"]])
    sheet("All_candidates", cand_cols, candidates)
    sheet("Grey_review", grey_cols, clusters, editable={"review_action", "review_note"})
    sheet("Seeds", seed_cols, seed_rows)
    sheet("Snowballing_Log", SNOWBALL_LOG_COLUMNS, log_rows)
    sheet("Edges", edge_cols, edges)
    wb.save(path)
    return path


def _append_protocol_copy(src: Path, out: Path, log_rows: list[dict[str, Any]], k: int) -> Path:
    from openpyxl import load_workbook

    wb = load_workbook(src)
    ws = wb["Snowballing_Log"]
    header = [str(c.value or "").strip() for c in ws[1]]
    col_of = {h: i + 1 for i, h in enumerate(header) if h}
    row = 2
    while any(ws.cell(row=row, column=c).value not in (None, "") for c in col_of.values()):
        row += 1
    for r in log_rows:
        for name, col in col_of.items():
            if name in r:
                ws.cell(row=row, column=col, value=r[name])
        row += 1
    dest = out / f"{src.stem}_with_snowballing_iter{k}.xlsx"
    wb.save(dest)
    return dest


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    result = run(args)
    if args.strict and result["errors"]:
        return 4
    return 0


if __name__ == "__main__":
    sys.exit(main())
