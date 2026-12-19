#!/usr/bin/env python3
r"""CTIpedia step 00b: fill missing abstracts before Phase 1 (main corpus).

Reads the Phase-1 input JSONL (after the formal year gate), fills ONLY empty abstracts
from bibliographic APIs (see abstract_enrichment.py for sources, order and rules) and
writes the same records in the same order. Records that already have an abstract are
passed through unchanged. Every record that was missing an abstract gets a provenance
field `abstract_enrichment` (status, source or reason, tool version, date).

Outputs
-------
  --output                          enriched JSONL (input for Phase 1)
  <report-dir>/abstract_enrichment_report.json      counts by source and DOI prefix,
                                                     provider status, budgets, errors
  <report-dir>/abstract_enrichment_still_missing.csv records still without abstract

Keys are read from the environment (S2_API_KEY, OPENALEX_API_KEY, CTIPEDIA_MAILTO,
SPRINGER_API_KEY, IEEE_API_KEY, ELSEVIER_API_KEY, ELSEVIER_INSTTOKEN) and are never
written to any file. Network problems never fail the step: records stay without
abstract and the report says why. --strict turns errors into exit code 4.

Example
-------
  python pipeline\enrich_abstracts.py --input <run>\00a_formal_metadata_gate\formal_metadata_phase1_eligible.jsonl ^
      --output <run>\00b_abstract_enrichment\phase1_input_abstracts_enriched.jsonl ^
      --cache-dir results\_abstract_cache
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import platform
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any, Callable

sys.path.insert(0, str(Path(__file__).resolve().parent))

import abstract_enrichment as ae  # noqa: E402
import citation_chasing_core as cc  # noqa: E402

KEY_ENV = {
    "s2_api_key": ("S2_API_KEY", "SEMANTIC_SCHOLAR_API_KEY"),
    "openalex_api_key": ("OPENALEX_API_KEY",),
    "mailto": ("CTIPEDIA_MAILTO",),
    "springer_api_key": ("SPRINGER_API_KEY",),
    "ieee_api_key": ("IEEE_API_KEY",),
    "elsevier_api_key": ("ELSEVIER_API_KEY",),
    "elsevier_insttoken": ("ELSEVIER_INSTTOKEN",),
}


def env_first(names: tuple[str, ...]) -> str:
    for n in names:
        v = os.environ.get(n, "")
        if v:
            return v
    return ""


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="Fill missing abstracts before Phase 1 (only empty abstracts).")
    ap.add_argument("--input", required=True, help="Phase-1 input JSONL (record_id, doi, title, year, abstract).")
    ap.add_argument("--output", required=True, help="Enriched JSONL.")
    ap.add_argument("--report-dir", help="Default: folder of --output.")
    ap.add_argument("--cache-dir", help="API cache, shared across runs (default: <report-dir>/_abstract_cache).")
    ap.add_argument("--offline", action="store_true", help="Replay cached answers only.")
    ap.add_argument("--refresh-cache", action="store_true")
    ap.add_argument("--sources", default=",".join(ae.SOURCE_ORDER), help="Subset/order of " + ",".join(ae.SOURCE_ORDER))
    ap.add_argument("--no-title-match", action="store_true", help="No S2 title match for records without DOI.")
    ap.add_argument("--springer-budget", type=int, default=450, help="Max. real Springer calls this run (500/day key).")
    ap.add_argument("--ieee-budget", type=int, default=190, help="Max. real IEEE calls this run (200/day key).")
    ap.add_argument("--elsevier-budget", type=int, default=5000, help="Max. real calls per Elsevier API this run.")
    ap.add_argument("--limit", type=int, default=0, help="Only the first N records (test).")
    ap.add_argument("--strict", action="store_true", help="Exit 4 if any source reported an error.")
    for arg in KEY_ENV:
        ap.add_argument("--" + arg.replace("_", "-"), default=None, help=argparse.SUPPRESS)
    return ap


def record_year(rec: dict[str, Any]) -> int | None:
    meta = rec.get("formal_metadata") or {}
    return cc.parse_year(meta.get("year_verified") or rec.get("year"))


def run(args: argparse.Namespace, *, transport: cc.Transport | None = None,
        sleep: Callable[[float], None] | None = None, log: Callable[[str], None] = print) -> dict[str, Any]:
    started = cc.utc_now()
    t0 = time.monotonic()
    inp, outp = Path(args.input), Path(args.output)
    report_dir = Path(args.report_dir) if args.report_dir else outp.parent
    report_dir.mkdir(parents=True, exist_ok=True)
    outp.parent.mkdir(parents=True, exist_ok=True)
    cache_dir = Path(args.cache_dir) if args.cache_dir else report_dir / "_abstract_cache"
    keys = {k: (getattr(args, k) if getattr(args, k) is not None else env_first(names)) for k, names in KEY_ENV.items()}
    sources = [s.strip() for s in args.sources.split(",") if s.strip()]
    unknown = [s for s in sources if s not in ae.SOURCE_ORDER]
    if unknown:
        raise SystemExit(f"Unknown source(s): {unknown}")

    records: list[dict[str, Any]] = []
    with inp.open(encoding="utf-8-sig") as fh:
        for line in fh:
            if line.strip():
                records.append(json.loads(line))
    if args.limit:
        records = records[:args.limit]

    http = cc.CachedHttp(cache_dir, transport=transport, offline=args.offline, refresh=args.refresh_cache,
                         sleep=sleep or time.sleep, secrets=[v for v in keys.values() if v], log=log,
                         intervals={"api.openalex.org": 0.04 if keys["openalex_api_key"] else 0.12})
    enricher = ae.build_enricher(
        http, s2_key=keys["s2_api_key"], openalex_key=keys["openalex_api_key"], mailto=keys["mailto"],
        springer_key=keys["springer_api_key"], ieee_key=keys["ieee_api_key"], elsevier_key=keys["elsevier_api_key"],
        elsevier_insttoken=keys["elsevier_insttoken"], sources=sources, title_match=not args.no_title_match,
        springer_budget=args.springer_budget, ieee_budget=args.ieee_budget, elsevier_budget=args.elsevier_budget,
        log=log)

    items, missing_before_prefix = [], Counter()
    for i, rec in enumerate(records):
        if cc.clean_text(rec.get("abstract")):
            continue
        key = str(rec.get("record_id") or f"row{i}")
        doi = cc.normalize_doi(rec.get("doi"))
        items.append(ae.Item(key=key, doi=doi, title=cc.clean_text(rec.get("title")) or "", year=record_year(rec)))
        missing_before_prefix[ae.doi_prefix(doi)] += 1
    log(f"[abstracts] {len(records)} records, {len(items)} without abstract; cache {cache_dir}")
    res = enricher.run(items) if items else ae.EnrichmentResult(stats=Counter({"targets": 0, "still_missing": 0}),
                                                                  providers=enricher.provider_status())

    run_date = started[:10]
    still_rows, still_prefix = [], Counter()
    for i, rec in enumerate(records):
        if cc.clean_text(rec.get("abstract")):
            continue
        key = str(rec.get("record_id") or f"row{i}")
        hit = res.found.get(key)
        if hit:
            rec["abstract"] = hit["abstract"]
            rec["abstract_enrichment"] = {"status": "filled", "source": hit["source"], "match": hit["match"],
                                          "retrieved_utc": run_date, "tool_version": ae.ENRICH_VERSION}
        else:
            reason = res.unfilled_reason.get(key, "not_queried")
            rec["abstract_enrichment"] = {"status": "missing", "reason": reason, "checked_utc": run_date,
                                          "tool_version": ae.ENRICH_VERSION}
            doi = cc.normalize_doi(rec.get("doi"))
            still_prefix[ae.doi_prefix(doi)] += 1
            still_rows.append({"record_id": key, "doi": doi, "year": record_year(rec) or "",
                               "title": rec.get("title") or "", "reason": reason})

    tmp = outp.with_suffix(outp.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        for rec in records:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    tmp.replace(outp)
    still_path = report_dir / "abstract_enrichment_still_missing.csv"
    with still_path.open("w", encoding="utf-8-sig", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["record_id", "doi", "year", "title", "reason"])
        w.writeheader()
        w.writerows(still_rows)

    filled = {k: v for k, v in res.stats.items() if k not in {"targets", "still_missing"} and not k.startswith("not_queried")}
    report = {
        "version": ae.ENRICH_VERSION,
        "run_started_utc": started,
        "run_finished_utc": cc.utc_now(),
        "elapsed_seconds": round(time.monotonic() - t0, 1),
        "python": platform.python_version(),
        "input": str(inp), "input_sha256": cc.sha256_file(inp),
        "output": str(outp), "output_sha256": cc.sha256_file(outp),
        "records": len(records),
        "with_abstract_before": len(records) - len(items),
        "missing_before": len(items),
        "filled_total": sum(filled.values()),
        "filled_by_source": dict(sorted(filled.items())),
        "still_missing": res.stats.get("still_missing", 0),
        "still_missing_by_reason": dict(Counter(r["reason"] for r in still_rows)),
        "not_queried_due_to_budget": {k[len("not_queried_budget_"):]: v for k, v in res.stats.items()
                                      if k.startswith("not_queried_budget_")},
        "missing_before_by_doi_prefix": dict(missing_before_prefix.most_common()),
        "still_missing_by_doi_prefix": dict(still_prefix.most_common()),
        "providers": res.providers,
        "sources_order": sources,
        "keys_present": {k: bool(v) for k, v in keys.items()},
        "offline": bool(args.offline),
        "cache_dir": str(cache_dir),
        "http_stats": dict(sorted(http.stats.items())),
        "error_count": len(res.errors),
        "errors": [http.redact(e)[:300] for e in res.errors[:50]],
        "rule": "Only empty abstracts are filled; existing abstracts are never changed. Text is taken verbatim "
                "from the source (markup removed); nothing is generated.",
    }
    (report_dir / "abstract_enrichment_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2),
                                                                encoding="utf-8")
    by_src = ", ".join(f"{k} {v}" for k, v in sorted(filled.items())) or "none"
    log(f"[abstracts] missing before {report['missing_before']}, filled {report['filled_total']} ({by_src}), "
        f"still missing {report['still_missing']}")
    for name, st in res.providers.items():
        if st.get("reason"):
            log(f"[abstracts] {name}: {st['reason']}")
    return report


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    report = run(args)
    return 4 if (args.strict and report["error_count"]) else 0


if __name__ == "__main__":
    sys.exit(main())
