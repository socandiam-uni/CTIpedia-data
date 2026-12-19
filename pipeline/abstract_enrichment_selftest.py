#!/usr/bin/env python3
"""Offline selftest for abstract_enrichment.py and enrich_abstracts.py (no network, no keys).

A fake transport answers like Semantic Scholar, OpenAlex, Springer Nature, IEEE Xplore,
ScienceDirect, Scopus and Crossref. Checked: source order and routing by DOI prefix,
existing abstracts untouched, provenance per record, placeholder rejection, Springer OR
query with fallback to single DOIs, IEEE budget and continuation from the cache, Scopus
switched off on 401, title match only for records without DOI, offline replay, secrets
never written.

Run:  python abstract_enrichment_selftest.py
"""
from __future__ import annotations

import csv
import json
import os
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlparse

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import abstract_enrichment as ae  # noqa: E402
import enrich_abstracts as ea  # noqa: E402

ISOLATED_ENV = ("S2_API_KEY", "SEMANTIC_SCHOLAR_API_KEY", "OPENALEX_API_KEY", "CTIPEDIA_MAILTO", "SPRINGER_API_KEY",
                "IEEE_API_KEY", "ELSEVIER_API_KEY", "ELSEVIER_INSTTOKEN")
FAILS: list[str] = []
PASSES = 0
LONG = " The study reports results on threat intelligence sharing across organisations."


def check(cond: bool, label: str) -> None:
    global PASSES
    if cond:
        PASSES += 1
        print(f"  PASS  {label}")
    else:
        FAILS.append(label)
        print(f"  FAIL  {label}")


RECORDS = [
    {"record_id": "r01", "doi": "10.1145/keep", "title": "Has an abstract", "year": "2020",
     "abstract": "Existing abstract that must stay exactly as it is, even if other sources know better."},
    {"record_id": "r02", "doi": "10.1007/spr-a", "title": "Springer chapter A", "year": "2019", "abstract": ""},
    {"record_id": "r03", "doi": "10.1007/spr-b", "title": "Springer chapter B", "year": "2019"},
    {"record_id": "r04", "doi": "10.1109/ieee-x", "title": "IEEE paper", "year": "2018", "abstract": None},
    {"record_id": "r05", "doi": "10.1016/j.els.y", "title": "Elsevier article", "year": "2017", "abstract": ""},
    {"record_id": "r06", "doi": "10.1145/acm-z", "title": "ACM paper", "year": "2021", "abstract": ""},
    {"record_id": "r07", "doi": "10.1000/oa-w", "title": "OpenAlex only", "year": "2016", "abstract": ""},
    {"record_id": "r08", "doi": "", "title": "Threat Intelligence Sharing in Small Firms", "year": "2015", "abstract": ""},
    {"record_id": "r09", "doi": "", "title": "Some Unknown Workshop Paper", "year": "2014", "abstract": ""},
    {"record_id": "r10", "doi": "10.1000/placeholder", "title": "Placeholder at S2", "year": "2013", "abstract": ""},
]


class Fake:
    def __init__(self, springer_or: bool = True, scopus_entitled: bool = False):
        self.calls: list[tuple] = []
        self.springer_or = springer_or
        self.scopus_entitled = scopus_entitled

    def __call__(self, method, url, params, headers, files, data, timeout):
        self.calls.append((method, url, dict(params or {}), dict(headers or {}), data))
        u = urlparse(url)
        host, path = u.netloc, u.path
        if host == "api.semanticscholar.org":
            if path.endswith("/paper/batch"):
                ids = json.loads(data)["ids"]
                known = {"DOI:10.1145/acm-z": {"abstract": "S2 abstract for the ACM paper." + LONG},
                         "DOI:10.1000/placeholder": {"abstract": "No abstract available."}}
                return 200, {}, json.dumps([known.get(i) for i in ids])
            if path.endswith("/paper/search/match"):
                q = params.get("query", "")
                if "Small Firms" in q:
                    return 200, {}, json.dumps({"data": [{"paperId": "m8", "title": "Threat intelligence sharing in small firms",
                                                          "year": 2015, "abstract": "Matched by title." + LONG}]})
                if "Unknown Workshop" in q:
                    return 200, {}, json.dumps({"data": [{"paperId": "m9", "title": "A Completely Different Paper",
                                                          "year": 2014, "abstract": "Wrong paper." + LONG}]})
                return 404, {}, "{}"
        if host == "api.openalex.org" and path == "/works":
            flt = params.get("filter", "")
            hits = []
            if "10.1000/oa-w" in flt:
                hits.append({"id": "https://openalex.org/W7", "doi": "https://doi.org/10.1000/oa-w",
                             "abstract_inverted_index": {"OpenAlex": [0], "abstract": [1], "text": [2],
                                                         "about": [3], "sharing": [4], "threat": [5], "data": [6],
                                                         "between": [7], "many": [8], "partner": [9], "organisations": [10]}})
            return 200, {}, json.dumps({"meta": {"count": len(hits)}, "results": hits})
        if host == "api.springernature.com":
            q = params.get("q", "")
            if " OR " in q and not self.springer_or:
                return 400, {}, '{"error": "bad query"}'
            recs = []
            if "spr-a" in q:
                recs.append({"doi": "10.1007/spr-a", "abstract": {"h1": "Abstract", "p": "Springer abstract A." + LONG}})
            return 200, {}, json.dumps({"records": recs, "result": [{"total": str(len(recs))}]})
        if host == "ieeexploreapi.ieee.org":
            return 200, {}, json.dumps({"total_records": 1, "articles": [
                {"doi": "10.1109/ieee-x", "abstract": "<p>IEEE abstract.</p>" + LONG}]})
        if host == "api.elsevier.com":
            if path.startswith("/content/article/doi/"):
                return 200, {}, json.dumps({"full-text-retrieval-response": {"coredata": {
                    "dc:description": "Abstract The Elsevier abstract." + LONG}}})
            if path == "/content/search/scopus":
                if not self.scopus_entitled:
                    return 401, {}, '{"service-error": {"status": {"statusText": "not authorized"}}}'
                return 200, {}, json.dumps({"search-results": {"entry": [
                    {"prism:doi": "10.1007/spr-b", "dc:description": "Scopus abstract B." + LONG}]}})
        if host == "api.crossref.org":
            if path.endswith("10.1000/placeholder"):
                return 200, {}, json.dumps({"message": {"abstract": "<jats:p>Crossref abstract &amp; text." + LONG + "</jats:p>"}})
            return 404, {}, "Resource not found."
        return 404, {}, "{}"


KEYS = ["--springer-api-key", "SPRINGERKEY-1234567890", "--ieee-api-key", "IEEEKEY-1234567890",
        "--elsevier-api-key", "ELSKEY-1234567890", "--s2-api-key", "S2KEY-1234567890"]


def write_input(path: Path) -> None:
    path.write_text("\n".join(json.dumps(r) for r in RECORDS) + "\n", encoding="utf-8")


def run_cli(root: Path, name: str, cache: str, fake, *extra: str) -> tuple[dict, list[dict]]:
    out = root / name / "enriched.jsonl"
    args = ea.build_parser().parse_args(["--input", str(root / "in.jsonl"), "--output", str(out),
                                         "--cache-dir", str(root / cache)] + KEYS + list(extra))
    report = ea.run(args, transport=fake, sleep=lambda s: None, log=lambda m: None)
    rows = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines() if line.strip()]
    return report, rows


def files_contain(root: Path, needle: str) -> list[str]:
    return [str(p) for p in root.rglob("*") if p.is_file() and needle.encode() in p.read_bytes()]


def main() -> int:
    for name in ISOLATED_ENV:
        os.environ.pop(name, None)

    print("[1] text cleaning")
    check(ae.clean_abstract({"h1": "Abstract", "p": "Text of the abstract." + LONG}) == "Text of the abstract." + LONG,
          "Springer-style object flattened, heading dropped")
    check(ae.clean_abstract("No abstract available.") is None and ae.clean_abstract("[No abstract available]") is None,
          "placeholders rejected")
    check(ae.clean_abstract("Too short.") is None, "fragments below minimum length rejected")
    check(ae.clean_abstract("Abstract: Body." + LONG + " © 2020 Elsevier Ltd. All rights reserved.") == "Body." + LONG,
          "leading 'Abstract:' and copyright tail removed")

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        write_input(root / "in.jsonl")

        print("[2] full run, Scopus not entitled")
        fake = Fake()
        rep, rows = run_cli(root, "A", "cache", fake)
        by = {r["record_id"]: r for r in rows}
        check([r["record_id"] for r in rows] == [r["record_id"] for r in RECORDS], "same records, same order")
        check(by["r01"]["abstract"] == RECORDS[0]["abstract"] and "abstract_enrichment" not in by["r01"],
              "existing abstract untouched, no provenance added")
        expected = {"r02": "springer", "r04": "ieee", "r05": "elsevier_sciencedirect", "r06": "s2_batch",
                    "r07": "openalex_doi", "r08": "s2_title_match", "r10": "crossref"}
        got = {k: by[k].get("abstract_enrichment", {}).get("source") for k in expected}
        check(got == expected, f"each record filled by the expected source ({got})")
        check(by["r05"]["abstract"].startswith("The Elsevier abstract."), "ScienceDirect heading 'Abstract' stripped")
        check(by["r10"]["abstract"].startswith("Crossref abstract & text."),
              "S2 placeholder skipped, Crossref JATS used instead")
        check(by["r03"]["abstract_enrichment"] == {**by["r03"]["abstract_enrichment"], "status": "missing",
                                                   "reason": "not_found_in_queried_sources"},
              "unfilled DOI record marked missing with reason")
        check(by["r09"]["abstract_enrichment"]["reason"] == "no_doi_no_match" and not by["r09"]["abstract"],
              "title match below threshold not accepted")
        check(rep["missing_before"] == 9 and rep["filled_total"] == 7 and rep["still_missing"] == 2,
              f"report counts (missing {rep['missing_before']}, filled {rep['filled_total']}, left {rep['still_missing']})")
        check(rep["providers"]["scopus"]["enabled"] is False and "network" in rep["providers"]["scopus"]["reason"],
              "Scopus switched off after 401 with a clear reason")
        scopus_calls = [c for c in fake.calls if c[1].endswith("/content/search/scopus")]
        check(len(scopus_calls) == 1, "one Scopus probe only")
        sp = [c for c in fake.calls if urlparse(c[1]).netloc == "api.springernature.com"]
        check(len(sp) == 1 and " OR " in sp[0][2]["q"], "Springer DOIs combined in one OR query")
        ieee_calls = [c for c in fake.calls if urlparse(c[1]).netloc == "ieeexploreapi.ieee.org"]
        check(len(ieee_calls) == 1, "IEEE asked only for the IEEE DOI")
        els_sd = [c for c in fake.calls if "/content/article/doi/" in c[1]]
        check(len(els_sd) == 1 and els_sd[0][3].get("X-ELS-APIKey") == "ELSKEY-1234567890",
              "ScienceDirect asked only for the Elsevier DOI, key in header")
        oa_calls = [c for c in fake.calls if urlparse(c[1]).netloc == "api.openalex.org"]
        check(oa_calls and all("10.1007/spr-a" in c[2]["filter"] or "10.1000/oa-w" in c[2]["filter"] for c in oa_calls),
              "OpenAlex asked by DOI")
        missing_csv = list(csv.DictReader((root / "A" / "abstract_enrichment_still_missing.csv").open(encoding="utf-8-sig")))
        check({r["record_id"] for r in missing_csv} == {"r03", "r09"}, "still-missing list")
        leaks = files_contain(root, "SPRINGERKEY") + files_contain(root, "IEEEKEY") + files_contain(root, "ELSKEY") \
            + files_contain(root, "S2KEY")
        check(not leaks, f"no key in outputs or cache {leaks[:2]}")
        check(rep["keys_present"]["springer_api_key"] is True and "SPRINGERKEY" not in json.dumps(rep),
              "report shows key presence only")

        print("[3] offline replay")
        def no_net(*_a):
            raise AssertionError("network used in offline mode")
        rep_off, rows_off = run_cli(root, "B", "cache", no_net, "--offline")
        check(rows_off == rows and rep_off["error_count"] == 0, "offline replay gives identical records")

        print("[4] Springer without OR support, Scopus entitled")
        fake2 = Fake(springer_or=False, scopus_entitled=True)
        rep2, rows2 = run_cli(root, "C", "cache2", fake2)
        by2 = {r["record_id"]: r for r in rows2}
        sp2 = [c for c in fake2.calls if urlparse(c[1]).netloc == "api.springernature.com"]
        check(len(sp2) == 3 and by2["r02"]["abstract_enrichment"]["source"] == "springer",
              "Springer falls back to single DOIs after 400")
        check(by2["r03"]["abstract_enrichment"]["source"] == "scopus", "Scopus fills the rest when entitled")

        print("[5] daily budget and continuation")
        fake3 = Fake()
        rep3, rows3 = run_cli(root, "D", "cache3", fake3, "--ieee-budget", "0")
        by3 = {r["record_id"]: r for r in rows3}
        check(rep3["not_queried_due_to_budget"].get("ieee") == 1 and by3["r04"]["abstract_enrichment"]["status"] == "missing",
              "IEEE budget 0: record left for the next day and reported")
        fake4 = Fake()
        rep4, rows4 = run_cli(root, "E", "cache3", fake4)
        by4 = {r["record_id"]: r for r in rows4}
        # 401/403 are never cached on purpose (a later run from the university network must test again),
        # so the Scopus entitlement probe is the only other request.
        new_calls = [c for c in fake4.calls if urlparse(c[1]).netloc != "ieeexploreapi.ieee.org"
                     and not c[1].endswith("/content/search/scopus")]
        check(by4["r04"]["abstract_enrichment"]["source"] == "ieee" and not new_calls,
              "next run asks only IEEE (and re-probes Scopus); everything else comes from the cache")
        check(rep4["providers"]["springer"]["calls"] == 0 and rep4["providers"]["springer"]["cache_hits"] == 1,
              "cache hits do not count against the Springer budget")

        print("[6] no publisher keys")
        args = ea.build_parser().parse_args(["--input", str(root / "in.jsonl"), "--output", str(root / "F" / "o.jsonl"),
                                             "--cache-dir", str(root / "cache5")])
        rep5 = ea.run(args, transport=Fake(), sleep=lambda s: None, log=lambda m: None)
        check(rep5["providers"]["springer"]["enabled"] is False and "SPRINGER_API_KEY" in rep5["providers"]["springer"]["reason"],
              "without keys the publisher sources are skipped and named")
        check(rep5["filled_by_source"].get("springer") is None and rep5["filled_by_source"].get("s2_batch") == 1,
              "free sources still used")

    print()
    print(f"abstract enrichment selftest: {PASSES} passed, {len(FAILS)} failed")
    for f in FAILS:
        print(f"  - {f}")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
