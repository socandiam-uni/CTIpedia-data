#!/usr/bin/env python3
"""Offline selftest for phase2b_citation_chasing.py / citation_chasing_core.py.

No network, no GROBID, no API keys. A fake transport answers like OpenAlex,
Semantic Scholar, Crossref and GROBID would, for a three-seed toy corpus. The test
checks resolution paths, merging, deduplication, year gate, document-type gate,
co-citation and coupling, the GROBID track (linking, DOI and Crossref resolution,
grey clustering), truncation flags, offline reproducibility, secret redaction,
grey-review feedback, iteration dedup, the protocol-workbook copy and that the delta
BibTeX round-trips through Phase 0's own parser.

Run:  python citation_chasing_selftest.py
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

import citation_chasing_core as cc  # noqa: E402
import phase2b_citation_chasing as p2b  # noqa: E402

FAILS: list[str] = []
PASSES = 0


def check(cond: bool, label: str) -> None:
    global PASSES
    if cond:
        PASSES += 1
        print(f"  PASS  {label}")
    else:
        FAILS.append(label)
        print(f"  FAIL  {label}")


# ---------------------------------------------------------------------------
# Toy world
# ---------------------------------------------------------------------------

def oa_work(wid, doi, title, year, refs=(), typ="article", venue="Journal of CTI", abstract=None, no_abstract=False):
    return {
        "id": f"https://openalex.org/{wid}",
        "doi": f"https://doi.org/{doi}" if doi else None,
        "title": title,
        "display_name": title,
        "publication_year": year,
        "type": typ,
        "primary_location": {"source": {"display_name": venue}, "landing_page_url": None},
        "authorships": [{"author": {"display_name": "Jane Doe"}}],
        "abstract_inverted_index": None if no_abstract else (
            abstract or {"An": [0], "abstract": [1], "for": [2], title.split()[0]: [3]}),
        "referenced_works": [f"https://openalex.org/{r}" for r in refs],
        "cited_by_count": 5,
        "ids": {"openalex": f"https://openalex.org/{wid}"},
    }


WORKS = {
    "W1": oa_work("W1", "10.1000/seed1", "Seed One: Threat Intelligence Sharing Platforms", 2016,
                  ["W10", "W11", "W12", "W13"]),
    "W2": oa_work("W2", "10.1000/seed2", "Seed Two: Behaviour Models for Threat Information", 2015,
                  ["W11", "W14", "W1"]),
    "W10": oa_work("W10", "10.1000/corp1", "Existing Corpus Paper About STIX Indicators", 2014),
    "W11": oa_work("W11", "10.1000/new11", "New Backward Paper on Indicator Quality", 2015, ["W10"]),
    "W12": oa_work("W12", None, "A Taxonomy of Threat Intelligence Exchange Formats", 2017),
    "W14": oa_work("W14", "10.1000/new14", "Early Work on Information Sharing Communities", 2012, no_abstract=True),
    "W20": oa_work("W20", "10.1000/new20", "Forward Paper Citing Both Seeds", 2019, ["W10", "W11", "W1", "W2"]),
    "W21": oa_work("W21", "10.1000/new21", "Very Recent LLM Based CTI Extraction", 2026, ["W1"]),
    "W22": oa_work("W22", "10.1000/new22", "Second Page Forward Paper", 2020, ["W1"]),
    "W30": oa_work("W30", "10.1000/grobiddoi", "Some Paper Resolved via DOI From the Reference List", 2018),
    "W40": oa_work("W40", "10.1000/paratext", "Front Matter", 2017, ["W2"], typ="paratext"),
}
DOI_TO_W = {cc.normalize_doi(w["doi"]): wid for wid, w in WORKS.items() if w["doi"]}

TEI_HEAD = '<?xml version="1.0" encoding="UTF-8"?>\n<TEI xmlns="http://www.tei-c.org/ns/1.0">'
TEI1 = TEI_HEAD + """
<teiHeader><fileDesc><titleStmt><title>Seed One</title></titleStmt>
<sourceDesc><biblStruct><analytic><title>Header Should Be Ignored</title></analytic><monogr><imprint/></monogr></biblStruct></sourceDesc>
</fileDesc></teiHeader>
<text><back><div><listBibl>
<biblStruct xml:id="b0"><analytic><title level="a" type="main">New backward paper on indicator quality</title>
<author><persName><forename type="first">J</forename><surname>Doe</surname></persName></author></analytic>
<monogr><title level="j">Journal of CTI</title><imprint><date type="published" when="2015"/></imprint></monogr>
<note type="raw_reference">J. Doe, New backward paper on indicator quality, Journal of CTI, 2015.</note></biblStruct>
<biblStruct xml:id="b1"><monogr><title level="m" type="main">Guide to Cyber Threat Information Sharing</title>
<author><orgName>NIST</orgName></author><imprint><publisher>National Institute of Standards and Technology</publisher>
<date type="published" when="2016"/></imprint></monogr>
<note type="raw_reference">C. Johnson et al., Guide to Cyber Threat Information Sharing, NIST SP 800-150, 2016.</note></biblStruct>
<biblStruct xml:id="b2"><analytic><title level="a" type="main">Some paper resolved via DOI from the reference list</title></analytic>
<monogr><title level="j">Some Journal</title><imprint><date when="2018"/></imprint></monogr>
<idno type="DOI">10.1000/GROBIDDOI</idno></biblStruct>
<biblStruct xml:id="b3"><monogr><title level="m" type="main">Intelligence-Driven Computer Network Defense Informed by Analysis of Adversary Campaigns and Intrusion Kill Chains</title>
<author><persName><forename>E</forename><surname>Hutchins</surname></persName></author>
<imprint><publisher>Lockheed Martin Corporation</publisher><date when="2011"/></imprint></monogr>
<note type="raw_reference">E. Hutchins, M. Cloppert, R. Amin, Intelligence-driven computer network defense, Lockheed Martin white paper, 2011.</note></biblStruct>
<biblStruct xml:id="b4"><analytic><title level="a" type="main">New backward paper on indicator quality</title></analytic>
<monogr><imprint><date when="2015"/></imprint></monogr></biblStruct>
<biblStruct xml:id="b5"><analytic><title level="a" type="main">Existing corpus paper about STIX indicators</title></analytic>
<monogr><imprint><date when="2014"/></imprint></monogr></biblStruct>
</listBibl></div></back></text></TEI>"""
TEI2 = TEI_HEAD + """
<teiHeader/><text><back><div><listBibl>
<biblStruct xml:id="c0"><monogr><title level="m" type="main">Guide to cyber threat information sharing</title>
<author><orgName>NIST</orgName></author><imprint><date when="2016"/></imprint></monogr>
<note type="raw_reference">NIST, Guide to cyber threat information sharing, SP 800-150, 2016.</note></biblStruct>
<biblStruct xml:id="c1"><analytic><title level="a" type="main">Behaviour-based detection with an unindexed academic paper</title>
<author><persName><forename>Ann</forename><surname>Author</surname></persName></author></analytic>
<monogr><title level="m">Proceedings of Something</title><imprint><date when="2014"/></imprint></monogr>
<note type="raw_reference">A. Author, Behaviour-based detection with an unindexed academic paper, Proceedings of Something, 2014.</note></biblStruct>
<biblStruct xml:id="c2"><analytic><title level="a" type="main">New Backward Paper on Indicator Quality</title></analytic>
<monogr><imprint><date when="2015"/></imprint></monogr></biblStruct>
<biblStruct xml:id="c3"><monogr><imprint><date when="2019"/></imprint></monogr>
<note type="raw_reference">Anonymous. Threat feeds compared, company blog, https://example.org/blog, 2019.</note></biblStruct>
</listBibl></div></back></text></TEI>"""


class FakeWorld:
    def __init__(self):
        self.calls: list[tuple] = []
        self.fail_once: dict[str, int] = {}

    def __call__(self, method, url, params, headers, files, data, timeout):
        self.calls.append((method, url, dict(params or {}), dict(headers or {})))
        u = urlparse(url)
        if u.netloc == "api.openalex.org":
            return self.openalex(u.path, params or {})
        if u.netloc == "api.semanticscholar.org":
            return self.s2(u.path, params or {}, method, data)
        if u.netloc == "api.crossref.org":
            return self.crossref(u.path, params or {})
        if u.netloc == "grobid.test":
            return self.grobid(u.path, files)
        return 404, {}, "not found"

    @staticmethod
    def j(obj, status=200):
        return status, {"Content-Type": "application/json"}, json.dumps(obj)

    def openalex(self, path, params):
        if path.startswith("/works/doi:"):
            wid = DOI_TO_W.get(cc.normalize_doi(path[len("/works/doi:"):]))
            return self.j(WORKS[wid]) if wid else (404, {}, '{"error":"not found"}')
        if path == "/works":
            flt = params.get("filter", "")
            if flt.startswith("ids.openalex:"):
                return 400, {}, '{"error":"invalid filter"}'
            if flt.startswith("openalex:"):
                ids = flt.split(":", 1)[1].split("|")
                return self.j({"meta": {"count": 0}, "results": [WORKS[i] for i in ids if i in WORKS]})
            if flt.startswith("cites:W1"):
                if params.get("cursor") == "*":
                    return self.j({"meta": {"count": 3, "next_cursor": "c2"}, "results": [WORKS["W20"], WORKS["W21"]]})
                return self.j({"meta": {"count": 3, "next_cursor": None}, "results": [WORKS["W22"]]})
            if flt.startswith("cites:W2"):
                return self.j({"meta": {"count": 2, "next_cursor": None}, "results": [WORKS["W20"], WORKS["W40"]]})
            if flt.startswith("title.search:"):
                return self.j({"meta": {"count": 0}, "results": []})
            if flt.startswith("doi:"):
                dois = flt.split(":", 1)[1].split("|")
                hits = [WORKS[DOI_TO_W[cc.normalize_doi(d)]] for d in dois if cc.normalize_doi(d) in DOI_TO_W]
                return self.j({"meta": {"count": len(hits)}, "results": hits})
        return 404, {}, "{}"

    def s2(self, path, params, method="GET", data=None):
        p = path.replace("/graph/v1", "")
        if p == "/paper/batch" and method == "POST":
            ids = json.loads(data)["ids"]
            known = {"s15": {"paperId": "s15", "abstract": "We compare threat feeds in a workshop setting and report how often their indicators overlap."},
                     "s14": {"paperId": "s14", "abstract": None}}
            return self.j([known.get(i) for i in ids])
        if p == "/paper/DOI:10.1000/seed1":
            return self.j({"paperId": "P1", "title": "Seed One", "year": 2016, "referenceCount": 3, "citationCount": 1})
        if p == "/paper/search/match":
            if "Seed Two" in params.get("query", ""):
                return self.j({"data": [{"paperId": "P2", "title": "Seed Two: Behaviour Models for Threat Information",
                                         "year": 2015, "matchScore": 99.0, "referenceCount": 6, "citationCount": 4}]})
            return 404, {}, '{"error":"Title match not found"}'
        if p == "/paper/P1/references":
            if "P1ref" not in self.fail_once:
                self.fail_once["P1ref"] = 1
                return 429, {"Retry-After": "3"}, "rate limited"
            return self.j({"offset": 0, "data": [
                {"citedPaper": {"paperId": "s11", "externalIds": {"DOI": "10.1000/NEW11"},
                                "title": "New Backward Paper on Indicator Quality", "year": 2015}},
                {"citedPaper": {"paperId": None, "externalIds": None,
                                "title": "NIST Special Publication 800-150: Guide to Cyber Threat Information Sharing",
                                "year": 2016}},
                {"citedPaper": {"paperId": "s15", "externalIds": {}, "title": "Only In Semantic Scholar Workshop Paper on Feeds",
                                "year": 2017, "venue": "Workshop on Threat Feeds",
                                "authors": [{"name": "Kim Lee"}]}},
                {"citedPaper": {"paperId": None, "title": "Standardizing Cyber Threat Intelligence Information with the "
                                "Structured Threat Information eXpression (STIX \u2122)", "year": 2012}},
                {"citedPaper": {"paperId": None, "title": "Q16 Do you plan to deploy a threat intelligence sharing "
                                "platform in the next five years?"}},
            ]})
        if p == "/paper/P1/citations":
            return self.j({"offset": 0, "data": [{"citingPaper": {"paperId": "s20", "externalIds": {"DOI": "10.1000/new20"},
                                                                  "title": "Forward Paper Citing Both Seeds", "year": 2019}}]})
        if p == "/paper/P2/references":
            return self.j({"offset": 0, "data": [
                {"citedPaper": {"paperId": "s14", "externalIds": {"DOI": "10.1000/new14"},
                                "title": "Early Work on Information Sharing Communities", "year": 2012}},
                {"citedPaper": {"paperId": None, "externalIds": None, "title": None}},
                {"citedPaper": {"paperId": None, "externalIds": None, "title": None}},
                {"citedPaper": {"paperId": None, "title": "Standardizing cyber threat intelligence information with the "
                                "structured threat information expression (STIX)", "year": 2012}},
                {"citedPaper": {"paperId": None, "title": "Q16 Do you plan to deploy a threat intelligence sharing "
                                "platform in the next five years?"}},
                {"citedPaper": {"paperId": None, "title": "Intelligence-driven computer network defense informed by "
                                "analysis of adversary campaign and intrusion kill chains", "year": 2011}},
            ]})
        if p == "/paper/P2/citations":
            return self.j({"offset": 0, "data": []})
        return 404, {}, '{"error":"Paper not found"}'

    def crossref(self, path, params):
        if path.startswith("/works/"):
            doi = cc.normalize_doi(path[len("/works/"):])
            if doi == "10.1000/crres":
                return self.j({"status": "ok", "message": {"DOI": doi, "abstract":
                               "<jats:title>Abstract</jats:title><jats:p>Behaviour-based detection &amp; more: we evaluate detectors on shared threat data.</jats:p>"}})
            return 404, {}, "Resource not found."
        q = params.get("query.bibliographic", "")
        items = []
        if "Seed Two" in q:
            items = [{"DOI": "10.1000/seed2", "title": ["Seed Two: Behaviour Models for Threat Information"],
                      "issued": {"date-parts": [[2015]]}, "score": 80}]
        elif "Guide to" in q or "guide to" in q:
            items = [{"DOI": "10.9999/unrelated", "title": ["A Completely Different Paper About Sharing"],
                      "issued": {"date-parts": [[2016]]}, "score": 20}]
        elif "Behaviour-based detection" in q:
            items = [{"DOI": "10.1000/crres", "title": ["Behaviour-Based Detection With an Unindexed Academic Paper"],
                      "issued": {"date-parts": [[2014]]}, "container-title": ["Proceedings of Something"],
                      "type": "proceedings-article", "author": [{"given": "Ann", "family": "Author"}], "score": 90}]
        return self.j({"status": "ok", "message": {"items": items}})

    def grobid(self, path, files):
        if path == "/api/isalive":
            return 200, {}, "true"
        if path == "/api/version":
            return 200, {}, "0.9.1-test"
        if path == "/api/processReferences":
            name = files["input"][0]
            return 200, {}, {"00001.pdf": TEI1, "00002.pdf": TEI2}.get(name, TEI_HEAD + "<text/></TEI>")
        return 404, {}, ""


def build_inputs(root: Path) -> dict[str, Path]:
    pdf_dir = root / "pdfs"
    pdf_dir.mkdir()
    (pdf_dir / "00001.pdf").write_bytes(b"%PDF-1.4 fake seed one")
    (pdf_dir / "00002.pdf").write_bytes(b"%PDF-1.4 fake seed two")
    corpus = [
        {"record_id": "00001_seed_one_threat_intelligence_sharing_platforms", "doi": "10.1000/seed1",
         "title": "Seed One: Threat Intelligence Sharing Platforms", "year": "2016",
         "pdf_path": "D:\\ctipedia_selftest_no_such_folder\\00001.pdf", "pdf_resolution": {"final_decision": "PROCEED"}},
        {"record_id": "00002_seed_two_behaviour_models_for_threat_information", "doi": None,
         "title": "Seed Two: Behaviour Models for Threat Information", "year": "2015",
         "pdf_path": "D:\\ctipedia_selftest_no_such_folder\\00002.pdf", "pdf_resolution": {"final_decision": "PROCEED"}},
        {"record_id": "00003_unresolvable_seed_three_about_nothing", "doi": "10.1000/seed3",
         "title": "Unresolvable Seed Three About Nothing", "year": "2018", "pdf_path": None,
         "pdf_resolution": {"final_decision": "PROCEED"}},
        {"record_id": "00010_existing_corpus_paper_about_stix_indicators", "doi": "10.1000/corp1",
         "title": "Existing Corpus Paper About STIX Indicators", "year": "2014",
         "pdf_resolution": {"final_decision": "EX9"}},
        {"record_id": "00011_a_taxonomy_of_threat_intelligence_exchange_formats", "doi": None,
         "title": "A Taxonomy of Threat Intelligence Exchange Formats", "year": "2017",
         "pdf_resolution": {"final_decision": "PROCEED"}},
    ]
    corpus_path = root / "corpus.jsonl"
    corpus_path.write_text("\n".join(json.dumps(r) for r in corpus) + "\n", encoding="utf-8")
    seeds_path = root / "seeds.csv"
    with seeds_path.open("w", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["pilot_no", "record_id", "title", "year"])
        for i, r in enumerate(corpus[:3], 1):
            w.writerow([f"{i:02d}", r["record_id"], r["title"], r["year"]])
    bib = root / "corpus.bib"
    bib.write_text("@article{orig1,\n  title = {An Original Corpus Entry},\n  year = {2019},\n  doi = {10.1000/orig1}\n}\n",
                   encoding="utf-8")
    return {"pdf_dir": pdf_dir, "corpus": corpus_path, "seeds": seeds_path, "bib": bib}


def args_for(inp: dict[str, Path], out: Path, cache: Path, *extra: str):
    base = ["--seeds", str(inp["seeds"]), "--corpus", str(inp["corpus"]), "--output-dir", str(out),
            "--cache-dir", str(cache), "--pdf-dir", str(inp["pdf_dir"]), "--grobid-url", "http://grobid.test",
            "--mailto", "tester@example.org"]
    return p2b.build_parser().parse_args(base + list(extra))


def by_key(cands):
    return {c["candidate_key"]: c for c in cands}


def files_contain(root: Path, needle: str) -> list[str]:
    hits = []
    for p in root.rglob("*"):
        if p.is_file():
            try:
                if needle.encode() in p.read_bytes():
                    hits.append(str(p))
            except OSError:
                pass
    return hits


# Settings that phase2b reads from the environment. The selftest must not depend on (or send) the
# caller's real keys, mail address or GROBID URL, so they are removed for this process only.
ISOLATED_ENV = ("OPENALEX_API_KEY", "S2_API_KEY", "SEMANTIC_SCHOLAR_API_KEY", "CTIPEDIA_MAILTO", "GROBID_URL",
                "SPRINGER_API_KEY", "IEEE_API_KEY", "ELSEVIER_API_KEY", "ELSEVIER_INSTTOKEN", "WOS_API_KEY")


def main() -> int:
    quiet = lambda msg: None  # noqa: E731
    sleeps: list[float] = []
    ignored = [name for name in ISOLATED_ENV if os.environ.pop(name, None) is not None]
    if ignored:
        print(f"[0] ignoring {len(ignored)} environment setting(s) for this test only: {', '.join(ignored)}")

    print("[1] normalisation matches Phase 0")
    try:
        import phase0_prepare_corpus as p0
        for t in ["MISP: The Design and {I}mplementation", "Caf\u00e9 \\textit{CTI} -- 2.0", "  A  B  "]:
            check(cc.normalize_title(t) == p0.normalize_title(t), f"normalize_title equal for {t!r}")
        for d in ["https://doi.org/10.1145/2994539.2994542", "DOI: 10.1109/TRUSTCOM.2018.00049.", "10.3390/electronics9050824"]:
            check(cc.normalize_doi(d) == p0.normalize_doi(d), f"normalize_doi equal for {d!r}")
        p0_ok = True
    except SystemExit as exc:  # phase0 exits on missing bibtexparser/openpyxl
        print(f"  SKIP  phase0 import ({exc})")
        p0_ok = False
    check(cc.normalize_doi("10.1109/\u2121for52709.2021") == "10.1109/telfor52709.2021", "NFKC repairs ligature DOI")
    check(cc.normalize_doi("not a doi") == "", "invalid DOI rejected")

    print("[2] TEI parsing and reference typing")
    refs = cc.parse_grobid_tei(TEI1)
    check(len(refs) == 6, f"6 references parsed, header biblStruct ignored (got {len(refs)})")
    check(refs[2]["doi"] == "10.1000/grobiddoi", "DOI from idno normalised")
    check(refs[1]["org_authors"] == ["NIST"] and cc.classify_reference(refs[1])[0] == "standard_or_agency",
          "NIST guide classified as standard_or_agency")
    check(cc.classify_reference(refs[3])[1] == ["Lockheed Martin"], "Lockheed Martin white paper detected")
    check(refs[0]["raw"].startswith("J. Doe"), "raw reference kept")

    print("[3] title-merge guard")
    reg = cc.CandidateRegistry()
    reg.add({"index": "openalex", "doi": "10.1/a", "title": "Cyber threat intelligence", "year": 2019,
             "authors": ["Ann Alpha"]}, seed_record_id="s", direction="backward", index="openalex", iteration=1)
    reg.add({"index": "openalex", "doi": "10.1/b", "title": "Cyber Threat Intelligence", "year": 2019,
             "authors": ["Bob Beta"]}, seed_record_id="s", direction="backward", index="openalex", iteration=1)
    reg.add({"index": "grobid", "doi": "", "title": "Cyber threat intelligence", "year": 2020,
             "authors": ["A. Alpha"]}, seed_record_id="s", direction="backward", index="grobid", iteration=1)
    reg.merge_by_title()
    cands, _ = reg.consolidate()
    check(len(cands) == 2, f"generic title: distinct DOIs+authors kept apart, GROBID copy joined (got {len(cands)})")

    print("[4] retry with Retry-After")
    with tempfile.TemporaryDirectory() as td:
        state = {"n": 0}

        def flaky(method, url, params, headers, files, data, timeout):
            state["n"] += 1
            return (429, {"Retry-After": "7"}, "") if state["n"] == 1 else (200, {}, '{"ok":1}')
        h = cc.CachedHttp(Path(td), transport=flaky, sleep=sleeps.append, intervals={"x.test": 0})
        status, body, _ = h.get_json("https://x.test/a")
        check(status == 200 and body == {"ok": 1} and 7.0 in sleeps, "429 retried after Retry-After seconds")

    with tempfile.TemporaryDirectory() as td:
        def half_broken(method, url, params, headers, files, data, timeout):
            ids = params.get("filter", "").split(":", 1)[1].split("|")
            if "W150" in ids:
                return 500, {}, "server error"
            return 200, {}, json.dumps({"results": [{"id": f"https://openalex.org/{i}"} for i in ids]})
        h = cc.CachedHttp(Path(td), transport=half_broken, sleep=lambda s: None, max_retries=1,
                          intervals={"api.openalex.org": 0})
        client = cc.OpenAlexClient(h)
        got = client.works_by_ids([f"W{i}" for i in range(1, 201)])
        check(len(got) == 100 and len(client.batch_errors) == 1, "failed OpenAlex chunk keeps the other chunk's results")

    print("[4b] Semantic Scholar response diagnostics")
    with tempfile.TemporaryDirectory() as td:
        def elided(method, url, params, headers, files, data, timeout):
            return 200, {}, json.dumps({"offset": 0, "data": [], "message": "references elided"})
        h = cc.CachedHttp(Path(td), transport=elided, sleep=lambda s: None, intervals={"api.semanticscholar.org": 0})
        papers, meta = cc.SemanticScholarClient(h).references("P9")
        check(papers == [] and meta["raw_items"] == 0 and "message" in meta["extra"], "empty S2 answer keeps extra keys")
        check(p2b._s2_status(meta, 39, "reference") == "empty_despite_reference_count",
              "empty reference list with reported count is flagged")
        check(p2b._s2_status({"raw_items": 3, "empty_items": 3}, 3, "reference") == "only_empty_placeholders",
              "placeholder-only reference list is flagged")

    print("[4c] grey title normalisation and noise")
    check(cc.grey_title_norm("Standardizing CTI with STIX \u2122") == cc.grey_title_norm("Standardizing CTI with STIX"),
          "trademark sign ignored")
    check(cc.grey_title_norm("RSS 2.0 Specification. Available online: https://x.org (accessed on 3 April 2020)")
          == "rss 2 0 specification", "URL / access-date tail removed")
    check(cc.grey_title_norm("NIST Special Publication 800-150: Guide to Cyber Threat Information Sharing")
          == "guide to cyber threat information sharing", "document-number prefix removed")
    check(cc.noise_reason("Q16 Do you plan to deploy a platform?") == "questionnaire_item", "questionnaire item is noise")
    check(cc.noise_reason("ARES 2023, August 29\u2013September 01, 2023, Benevento, Italy") == "conference_header_line",
          "conference header line is noise")
    check(cc.noise_reason("Threat Intelligence, Malware Analysis, and Incident Response") is None,
          "title-case title with commas is not mistaken for an author list")

    def gobs(t, y, seed):
        return {"node": {"title": t, "year": y, "authors": [], "raw": None, "index": "s2"}, "seed_record_id": seed,
                "index": "s2"}
    gcl = cc.build_grey_clusters([
        gobs("Threat intelligence: Collecting, analysing, evaluating", 2015, "A"),
        gobs("Threat intelligence: Collecting, analysing, evaluating. MWR Infosecurity, UK Cert, CPNI", 2015, "B"),
        gobs("Cyber threat intelligence sharing platforms", 2020, "A"),
        gobs("Cyber threat intelligence sharing platforms: a systematic review of trust models", 2020, "B")], None, 2)
    check(len(gcl) == 3 and gcl[0]["cited_by_n_seeds"] == 2 and len(gcl[0]["merged_keys"]) == 2,
          "publisher tail after a full stop merged; subtitle after a colon kept apart")

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        inp = build_inputs(root)
        repo_protocol = HERE.parent / "protocol" / "CTI_SLR_SearchProtocol_Template_EXTENDED.xlsx"
        proto_hash_before = cc.sha256_file(repo_protocol) if repo_protocol.exists() else None

        print("[5] full run, no API keys (fake transport)")
        world = FakeWorld()
        extra = ["--append-to-bib", str(inp["bib"])]
        if repo_protocol.exists():
            extra += ["--protocol-xlsx", str(repo_protocol)]
        res = p2b.run(args_for(inp, root / "A", root / "cacheA", *extra), transport=world, sleep=sleeps.append, log=quiet)
        C = by_key(res["candidates"])
        seeds = {s["record_id"][:5]: s for s in res["seeds"]}
        check(seeds["00001"]["oa_method"] == "doi" and seeds["00001"]["s2_id"] == "P1", "seed 1 resolved by DOI in both indexes")
        check(seeds["00002"]["oa_method"] == "crossref_title_to_doi" and seeds["00002"]["doi_recovered"] == "10.1000/seed2",
              "seed 2 (no DOI) resolved via Crossref title -> DOI")
        check(seeds["00002"]["s2_method"] == "title_match", "seed 2 resolved in S2 via title match")
        check(not seeds["00003"]["oa_id"] and not seeds["00003"]["s2_id"], "seed 3 unresolved and reported")
        check(seeds["00001"]["pdf_method"] == "record_pdf_name_in_pdf_dir", "PDF found via D:\\ path name in --pdf-dir")
        check(seeds["00001"]["backward_openalex_missing"] == 1, "deleted OpenAlex work counted as missing")
        check(any(c[2].get("filter", "").startswith("openalex:") for c in world.calls), "ids.openalex 400 -> openalex: fallback")

        n11 = C.get("doi:10.1000/new11", {})
        check(n11.get("cited_by_n_seeds") == 2 and set(n11.get("indexes", [])) == {"grobid", "openalex", "s2"},
              "W11 merged across OpenAlex, S2 (upper-case DOI) and GROBID; co-cited by 2 seeds")
        check(C.get("doi:10.1000/corp1", {}).get("dedup_status") == "in_corpus"
              and C["doi:10.1000/corp1"]["corpus_status"] == "EX9", "corpus duplicate by DOI, incl. excluded record")
        check(C.get("oa:W12", {}).get("corpus_match_method") == "title_exact", "corpus duplicate by title (no DOI)")
        check(C.get("doi:10.1000/seed1", {}).get("dedup_status") == "seed", "seed found again marked as seed")
        n20 = C.get("doi:10.1000/new20", {})
        check(n20.get("cites_n_seeds") == 2 and n20.get("bc_max_shared") == 2 and n20.get("bc_n_seeds_coupled") == 2
              and n20.get("bc_best_seed", "").startswith("00002"),
              "forward W20: cites 2 seeds; coupled to both, Salton tie-break picks seed 2")
        check(C.get("doi:10.1000/new21", {}).get("year_status") == "post_cutoff"
              and not C["doi:10.1000/new21"]["for_screening"], "2026 forward paper held back (year policy)")
        check(C.get("doi:10.1000/paratext", {}).get("dedup_status") == "excluded_doc_type", "paratext excluded")
        check("doi:10.1000/new22" not in C, "no key: OpenAlex forward stops after first page")
        check(any("openalex_no_api_key_first_page_only" in t for t in seeds["00001"]["truncated"]),
              "truncation flagged in seed table")
        check(C.get("doi:10.1000/grobiddoi", {}).get("resolutions") == ["grobid_doi_openalex"],
              "GROBID-only reference resolved via DOI -> OpenAlex")
        check(C.get("doi:10.1000/crres", {}).get("resolutions") == ["grobid_crossref"],
              "GROBID reference without DOI resolved via Crossref")
        check(C.get("s2:s15", {}).get("for_screening") is True, "S2-only paper without DOI kept as candidate")
        check(seeds["00001"]["grobid_duplicates_in_list"] == 1, "duplicate entry in one reference list counted once")
        check(seeds["00001"]["grobid_matched_index"] == 2, "GROBID refs linked to index results by title")
        check(seeds["00002"]["s2_ref_items_raw"] == 6 and seeds["00002"]["s2_ref_items_empty"] == 2
              and seeds["00002"]["s2_backward_status"] == "ok_with_empty_placeholders",
              "S2 placeholder references counted per seed")
        check(seeds["00002"]["s2_forward_status"] == "empty_despite_citation_count",
              "S2 empty citation list despite citation count flagged")
        check(seeds["00001"]["s2_backward_status"] == "ok" and seeds["00003"]["s2_backward_status"] == "not_run",
              "S2 status for normal and unresolved seeds")

        print("[5b] abstracts for new records")
        man_a = json.loads((root / "A" / "cc_run_manifest.json").read_text(encoding="utf-8"))
        ab = man_a["abstract_enrichment"]
        check(ab == {"targets": 3, "s2_batch": 1, "crossref": 1, "still_missing": 1},
              f"3 missing: 1 via S2 batch, 1 via Crossref, 1 left (got {ab})")
        check(C["s2:s15"]["abstract_source"] == "s2_batch" and C["s2:s15"]["has_abstract"], "S2 batch abstract attached")
        check(C["doi:10.1000/crres"]["abstract"] == "Behaviour-based detection & more: we evaluate detectors on shared threat data."
              and C["doi:10.1000/crres"]["abstract_source"] == "crossref", "Crossref JATS abstract cleaned")
        check(C["doi:10.1000/new11"]["abstract_source"] == "citation_index", "index abstract marked as such")
        check(not C["doi:10.1000/new14"]["has_abstract"], "record without any abstract stays without")
        check(any(c[0] == "POST" and c[1].endswith("/paper/batch") for c in world.calls), "S2 batch endpoint used")

        print("[5c] Phase-1 cost estimate")
        est = man_a["phase1_screening_estimate"]
        check(est["records"] == 6 and est["model"] == "gpt-6-luna", "estimate covers the 6 delta records, model from profile")
        check(est["input_tokens_per_record_mean"] > 1000 and est["prompt_source"] in {"phase1_screen_tka_v5_8", "fallback_fixed_sizes"},
              f"input tokens include system prompt and schema ({est['input_tokens_per_record_mean']})")
        up = est["cost_usd"]["upper_bound_standard"]
        check(up > 0 and abs(est["cost_usd"]["upper_bound_batch"] - up * 0.5) <= 0.01, "upper bound and batch figure")
        check("calibrated_standard" not in est["cost_usd"], "no calibration without usage sample")

        grey = {g["cluster_key"]: g for g in res["clusters"]}
        nist = grey.get("t:guide to cyber threat information sharing")
        check(nist is not None and nist["cited_by_n_seeds"] == 2 and nist["n_mentions"] == 3
              and nist["suggested_action"] == "check_manually" and "NIST" in nist["organisations"],
              "NIST SP 800-150: GROBID and S2 variants (SP number prefix) in one cluster, check manually")
        stix = next((g for g in res["clusters"] if "structured threat information expression" in g["cluster_key"]), None)
        check(stix is not None and stix["cited_by_n_seeds"] == 2 and stix["suggested_action"] == "check_manually",
              "STIX with and without trademark sign merged across seeds")
        kill = next((g for g in res["clusters"] if "adversary campaign" in g["cluster_key"]), None)
        check(kill is not None and kill["cited_by_n_seeds"] == 2 and len(kill["merged_keys"]) == 2,
              "near-identical Kill Chain titles merged by fuzzy match")
        q16 = next((g for g in res["clusters"] if g["cluster_key"].startswith("t:q16")), None)
        check(q16 is not None and q16["suggested_action"] == "noise" and q16["cited_by_n_seeds"] == 2
              and res["clusters"][-1] is q16, "questionnaire item flagged as noise (not checked), sorted last")
        check(any(g["cluster_key"].startswith("r:") for g in res["clusters"]), "title-less raw reference clustered")
        check(len(res["clusters"]) == 5, f"5 grey clusters (got {len(res['clusters'])})")
        grey_edges = [e for e in res["edges"] if e["edge_type"] == "grey"]
        check({e["candidate_key"] for e in grey_edges} == {g["grey_id"] for g in res["clusters"]},
              "every grey edge points to an existing cluster")
        check(all(g["ref_type_guess"] != "standard" or "OASIS" not in g["organisations"] for g in res["clusters"]),
              "paper titles mentioning STIX are not typed as OASIS standards")

        P = res["prisma"]
        check(P["new_records_for_screening"] == 6, f"6 new records for screening (got {P['new_records_for_screening']})")
        check(P["unique_works_after_merging"] == len(res["candidates"]) == 11, f"11 unique works (got {len(res['candidates'])})")
        out = root / "A"
        for name in ["cc_delta_iter1.bib", "cc_candidates.jsonl", "cc_edges.csv", "cc_seeds_resolved.csv",
                     "cc_grey_references.csv", "cc_snowballing_log_rows.csv", "cc_prisma_other_methods.json",
                     "cc_report.xlsx", "cc_run_manifest.json", "cc_post_cutoff_for_update_run.csv"]:
            check((out / name).exists(), f"output {name} written")
        for name in p2b.LEGACY_OUTPUTS:
            check(not (out / name).exists(), f"duplicate output {name} not written")
        check((out / "grobid_tei").is_dir() and len(list((out / "grobid_tei").glob("*.xml"))) == 2, "TEI saved per seed")
        log_rows = list(csv.DictReader((out / "cc_snowballing_log_rows.csv").open(encoding="utf-8-sig")))
        check(len(log_rows) == 3 * (2 + 2 + 1) and log_rows[0]["Direction"] in {"Backward", "Forward"},
              f"Snowballing_Log rows per seed x direction x index (got {len(log_rows)})")
        if repo_protocol.exists():
            copy = out / "CTI_SLR_SearchProtocol_Template_EXTENDED_with_snowballing_iter1.xlsx"
            from openpyxl import load_workbook
            ws = load_workbook(copy)["Snowballing_Log"]
            filled = sum(1 for r in ws.iter_rows(min_row=2, values_only=True) if any(v not in (None, "") for v in r))
            check(filled == len(log_rows), "protocol workbook COPY has the log rows appended")
            check(cc.sha256_file(repo_protocol) == proto_hash_before, "original protocol workbook untouched")
        check(not files_contain(root / "A", "tester@example.org") and not files_contain(root / "cacheA", "tester@example.org"),
              "mailto never written to outputs or cache")
        check(3.0 in sleeps, "S2 429 handled with Retry-After")

        if p0_ok:
            entries = p0.parse_bib(out / "cc_delta_iter1.bib")
            check(len(entries) == 6 and all(e["title"] for e in entries), "delta .bib parses with Phase 0 (6 entries)")
            check(any(e["doi"] == "10.1000/new11" for e in entries) and all("citation chasing" in (e["notes"] or "") for e in entries),
                  "delta entries carry DOI and provenance note")
            check({e["bib_key"] for e in entries} == {c["bib_key"] for c in res["candidates"] if c["for_screening"]},
                  "bib keys recorded in cc_candidates.jsonl")
            check(sum(1 for e in entries if e["abstract"]) == 5, "5 of 6 delta entries carry an abstract")
            comb = p0.parse_bib(out / "combined_corpus_plus_cc_iter1.bib")
            check(len(comb) == 7, "combined corpus+delta .bib parses with Phase 0 (1+6)")

        print("[6] offline replay is identical")
        def no_network(*_a):
            raise AssertionError("offline run touched the network")
        res_off = p2b.run(args_for(inp, root / "A_off", root / "cacheA", "--offline"), transport=no_network,
                          sleep=sleeps.append, log=quiet)
        def body(path):
            return [ln for ln in path.read_text(encoding="utf-8").splitlines() if not ln.startswith("%")]
        same = all((root / "A" / f).read_bytes() == (root / "A_off" / f).read_bytes()
                   for f in ["cc_candidates.jsonl", "cc_edges.csv", "cc_grey_references.csv"])
        same = same and body(root / "A" / "cc_delta_iter1.bib") == body(root / "A_off" / "cc_delta_iter1.bib")
        check(same and not res_off["errors"], "offline run reproduces candidates, edges, grey list and delta")

        print("[7] API keys: paging works, secrets never persisted")
        world_b = FakeWorld()
        (root / "B").mkdir()
        (root / "B" / "cc_candidates.csv").write_text("stale", encoding="utf-8")
        usage = root / "phase1_usage.jsonl"
        usage.write_text("\n".join(json.dumps({"custom_id": f"r{i}", "response": {"status_code": 200, "body": {
            "model": "gpt-6-luna-2026-10-01", "usage": {"input_tokens": 3000, "output_tokens": 700,
                                                          "input_tokens_details": {"cached_tokens": 1500}}}}})
            for i in range(4)) + "\n", encoding="utf-8")
        res_b = p2b.run(args_for(inp, root / "B", root / "cacheB", "--openalex-api-key", "SECRET-OA-KEY-123",
                                 "--s2-api-key", "SECRET-S2-KEY-456", "--phase1-usage-from", str(usage)),
                        transport=world_b, sleep=sleeps.append, log=quiet)
        man_b = json.loads((root / "B" / "cc_run_manifest.json").read_text(encoding="utf-8"))
        check(not (root / "B" / "cc_candidates.csv").exists() and man_b["removed_legacy_outputs"] == ["cc_candidates.csv"],
              "stale duplicate output from v1.0 removed and logged")
        est_b = man_b["phase1_screening_estimate"]
        check(est_b["usage_sample"]["requests"] == 4 and est_b["usage_sample"]["cached_share"] == 0.5
              and est_b["cost_usd"]["calibrated_standard"] < est_b["cost_usd"]["upper_bound_standard"],
              "usage sample calibrates the estimate below the upper bound")
        check("doi:10.1000/new22" in by_key(res_b["candidates"]), "with key: OpenAlex cursor paging fetches page 2")
        check(any(c[2].get("api_key") == "SECRET-OA-KEY-123" for c in world_b.calls)
              and any(c[3].get("x-api-key") == "SECRET-S2-KEY-456" for c in world_b.calls), "keys were sent to the APIs")
        leaks = files_contain(root / "B", "SECRET-") + files_contain(root / "cacheB", "SECRET-")
        check(not leaks, f"no key in any output or cache file {leaks[:2]}")
        man = json.loads((root / "B" / "cc_run_manifest.json").read_text(encoding="utf-8"))
        check(man["parameters"]["openalex_api_key"] == "<set>", "manifest records key presence only")

        print("[8] grey review feedback and iteration dedup")
        nist_id = nist["grey_id"] if nist else "missing"
        dec = root / "grey_decisions.csv"
        dec.write_text(f"grey_id,review_action,review_note\n{nist_id},include_for_screening,NIST SP 800-150\n", encoding="utf-8")
        res_c = p2b.run(args_for(inp, root / "C", root / "cacheA", "--offline", "--grey-decisions", str(dec)),
                        transport=None, sleep=sleeps.append, log=quiet)
        check(res_c["prisma"]["new_records_for_screening"] == 7 and res_c["prisma"]["of_which_grey_reviewed_included"] == 1,
              "reviewed grey item added to the delta")
        if p0_ok:
            check(len(p0.parse_bib(root / "C" / "cc_delta_iter1.bib")) == 7, "delta with grey item parses with Phase 0")
        from openpyxl import load_workbook
        wb = load_workbook(root / "A" / "cc_report.xlsx")
        ws = wb["Grey_review"]
        head = [c.value for c in ws[1]]
        for row in ws.iter_rows(min_row=2):
            if row[head.index("grey_id")].value == nist_id:
                row[head.index("review_action")].value = "include_for_screening"
        wb.save(root / "edited_report.xlsx")
        res_e = p2b.run(args_for(inp, root / "E", root / "cacheA", "--offline", "--grey-decisions",
                                 str(root / "edited_report.xlsx")), transport=None, sleep=sleeps.append, log=quiet)
        check(res_e["prisma"]["of_which_grey_reviewed_included"] == 1, "grey decisions read from the report's Grey_review sheet")
        res_d = p2b.run(args_for(inp, root / "D", root / "cacheA", "--offline", "--iteration", "2",
                                 "--prior-candidates", str(root / "A" / "cc_candidates.jsonl")),
                        transport=None, sleep=sleeps.append, log=quiet)
        check(res_d["prisma"]["new_records_for_screening"] == 0
              and res_d["prisma"]["seen_in_prior_iteration"] == 8, "iteration 2 does not re-send iteration-1 finds")

    print()
    print(f"citation chasing selftest: {PASSES} passed, {len(FAILS)} failed")
    for f in FAILS:
        print(f"  - {f}")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
