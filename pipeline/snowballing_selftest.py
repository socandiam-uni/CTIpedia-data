#!/usr/bin/env python3
"""Offline selftest of the rc4 snowballing: seeds, delta IDs, merge/PRISMA, full-text acquisition.

No network: the API answers and downloads are fakes. Run: python snowballing_selftest.py
"""
from __future__ import annotations

import csv
import json
import os
import sys
import tempfile
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

import fulltext_acquisition as fa  # noqa: E402
import snowballing as sb  # noqa: E402

TESTS: list[str] = []
FAILURES: list[str] = []
SECRETS = {"OPENALEX_API_KEY": "oa-SECRET-123", "S2_API_KEY": "s2-SECRET-456", "SPRINGER_API_KEY": "sp-SECRET-789",
           "ELSEVIER_API_KEY": "el-SECRET-abc", "ELSEVIER_INSTTOKEN": "it-SECRET-def", "IEEE_API_KEY": "ie-SECRET-ghi",
           "CTIPEDIA_MAILTO": "tester@uni.example"}


def check(name, fn):
    try:
        fn()
        TESTS.append(name)
    except Exception:  # noqa: BLE001
        FAILURES.append(name)
        traceback.print_exc()


def wj(path: Path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


def phase2_row(rid, disposition="ANALYTIC_KEEP", routes=("A2", "B")):
    return {"record_id": rid, "title": f"Paper {rid}", "doi": f"10.1000/{rid[:5]}", "year": "2020",
            "routing": {"disposition": disposition, "analytic_routes": list(routes) if disposition == "ANALYTIC_KEEP" else []}}


def make_pdf(text: str = "Cyber threat intelligence sharing platforms") -> bytes:
    import fitz

    doc = fitz.open()
    for i in range(6):
        page = doc.new_page()
        page.insert_text((72, 72), f"{text} page {i}", fontsize=11)
        for line in range(40):
            page.insert_text((72, 100 + line * 16), f"line {line} " + "x" * (40 + i), fontsize=8)
    data = doc.tobytes(garbage=0, deflate=False)
    doc.close()
    return data


JATS = ("<response><records><article><front><article-meta><title-group><article-title>OA paper</article-title>"
        "</title-group></article-meta></front><body><sec><title>Introduction</title><p>"
        + "Threat intelligence is shared between organisations. " * 120 + "</p></sec></body></article></records></response>")
ELSEVIER_FULL = ("<full-text-retrieval-response><coredata><title>Elsevier paper</title></coredata><originalText><doc>"
                 "<sections><section><section-title>Intro</section-title><para>" + "Indicators feed security operations. " * 120
                 + "</para></section></sections></doc></originalText></full-text-retrieval-response>")


# ---------------------------------------------------------------------------

def test_seeds_and_corpus():
    with tempfile.TemporaryDirectory() as tmp:
        t = Path(tmp)
        wj(t / "p2.jsonl", [phase2_row("00001_a"), phase2_row("00002_b", "BACKGROUND_KEEP"), phase2_row("00003_c"),
                            {**phase2_row("00004_d"), "pipeline_continue": False}])
        with (t / "map.csv").open("w", encoding="utf-8-sig", newline="") as fh:
            fh.write("record_id,pdf_path\n00001_a,C:\\Lit\\00001.pdf\n")
        assert sb.main(["seeds", "--phase2-final", str(t / "p2.jsonl"), "--pdf-map", str(t / "map.csv"), "--output", str(t / "seeds.csv")]) == 0
        rows = list(csv.DictReader((t / "seeds.csv").open(encoding="utf-8-sig")))
        assert [r["record_id"] for r in rows] == ["00001_a", "00003_c"], rows
        assert rows[0]["pdf_path"] == "C:\\Lit\\00001.pdf" and rows[0]["doi"] == "10.1000/00001"
        wj(t / "base.jsonl", [{"record_id": "00001_a", "title": "Paper"}])
        wj(t / "w1.jsonl", [{"record_id": "70000_x", "title": "Snow", "doi": "10.9/x", "year": "2021", "snowball": {"wave": 1}}])
        assert sb.main(["corpus", "--base-corpus", str(t / "base.jsonl"), "--wave-input", str(t / "w1.jsonl"), "--output", str(t / "c.jsonl")]) == 0
        corpus = sb.read_jsonl(t / "c.jsonl")
        assert [r["record_id"] for r in corpus] == ["00001_a", "70000_x"] and corpus[1]["decision"] == "snowball_wave_1"


def test_delta_ids_stable_and_phase1_ready():
    from formal_metadata_gate import annotate_formal_year
    from phase1_screen_tka_v5_8 import build_user_prompt

    with tempfile.TemporaryDirectory() as tmp:
        t = Path(tmp)
        cands = [
            {"candidate_key": "doi:10.5/b", "for_screening": True, "title": "Second CTI Paper", "year": 2019, "dois": ["10.5/b"],
             "authors": ["A. Author"], "venue": "Computers & Security", "type": "article", "abstract": "We study CTI sharing.",
             "abstract_source": "citation_index", "directions": ["backward"], "indexes": ["openalex"], "oa_ids": ["W2"]},
            {"candidate_key": "doi:10.5/a", "for_screening": True, "title": "First: CTI Platforms!", "year": None, "dois": ["10.5/a"],
             "venue": "Proc. of the Workshop on Security", "type": "proceedings-article", "abstract": None, "directions": ["forward"]},
            {"candidate_key": "doi:10.5/c", "for_screening": False, "title": "Not for screening", "year": 2030},
        ]
        wj(t / "cc.jsonl", cands)
        with (t / "grey.csv").open("w", encoding="utf-8-sig", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=["grey_id", "review_action", "bib_key", "title", "year", "venue", "authors", "urls", "indexes", "ref_type_guess"])
            w.writeheader()
            w.writerow({"grey_id": "grey_00001", "review_action": "include_for_screening", "bib_key": "cc1_g_00001",
                        "title": "MITRE ATT&CK Report", "year": "2018", "authors": "MITRE", "urls": "https://attack.mitre.org", "indexes": "grobid"})
            w.writerow({"grey_id": "grey_00002", "review_action": "ignore", "bib_key": "", "title": "Blog", "year": "2017"})
        wj(t / "corpus.jsonl", [{"record_id": "70000_taken_by_someone"}, {"record_id": "00001_a"}])
        args = ["delta", "--candidates", str(t / "cc.jsonl"), "--grey", str(t / "grey.csv"), "--wave", "1",
                "--registry", str(t / "reg.jsonl"), "--existing-ids-from", str(t / "corpus.jsonl"), "--output-dir", str(t / "in")]
        assert sb.main(args) == 0
        recs = sb.read_jsonl(t / "in" / "phase1_snowball_candidates.jsonl")
        ids = [r["record_id"] for r in recs]
        assert len(recs) == 3 and all(x[:5].isdigit() and int(x[:5]) >= 70001 for x in ids), ids   # 70000 already used
        assert len({x[:5] for x in ids}) == 3
        by_key = {r["snowball"]["candidate_key"]: r for r in recs}
        assert by_key["doi:10.5/a"]["entry_type"] == "inproceedings" and by_key["doi:10.5/a"]["year"] == ""
        assert by_key["doi:10.5/b"]["abstract_source"] == "citation_index" and by_key["grey:grey_00001"]["snowball"]["grey_id"] == "grey_00001"
        assert (t / "in" / "phase2_manual_pdf_map_snowball.csv").read_text(encoding="utf-8-sig").strip() == "record_id,pdf_path"
        # rerun: same IDs (registry), and a new candidate gets the next free number
        wj(t / "cc.jsonl", cands + [{"candidate_key": "doi:10.5/d", "for_screening": True, "title": "Third", "year": 2021, "dois": ["10.5/d"]}])
        assert sb.main(args) == 0
        recs2 = sb.read_jsonl(t / "in" / "phase1_snowball_candidates.jsonl")
        assert {r["snowball"]["candidate_key"]: r["record_id"] for r in recs2 if r["snowball"]["candidate_key"] in by_key} == \
               {k: v["record_id"] for k, v in by_key.items()}
        assert len(recs2) == 4
        # the records pass the year gate and render as Phase-1 prompts
        annotated, _ = annotate_formal_year(recs2, cutoff_year=2025)
        status = {r["snowball"]["candidate_key"]: r["formal_metadata"]["formal_eligibility_status"] for r in annotated}
        assert status["doi:10.5/b"] == "PASS" and status["doi:10.5/a"] != "PASS", status            # no year -> year review
        prompt = build_user_prompt(by_key["doi:10.5/b"])
        assert "Second CTI Paper" in prompt and "We study CTI sharing." in prompt


def test_merge_and_prisma():
    with tempfile.TemporaryDirectory() as tmp:
        t = Path(tmp)
        wj(t / "b_p1.jsonl", [{"record_id": "00001_a"}])
        wj(t / "b_p2.jsonl", [phase2_row("00001_a")])
        wj(t / "b_atoms.jsonl", [{"record_id": "00001_a", "atoms": []}])
        w = t / "w1"
        wj(w / "p1_in.jsonl", [{"record_id": "70001_x"}, {"record_id": "70002_y"}, {"record_id": "70003_z"}])
        wj(w / "formal.jsonl", [{"record_id": r, "formal_metadata": {"formal_eligibility_status": s}}
                                for r, s in [("70001_x", "PASS"), ("70002_y", "PASS"), ("70003_z", "EX6_YEAR")]])
        wj(w / "p1_master.jsonl", [{"record_id": "70001_x"}, {"record_id": "70002_y"}])
        wj(w / "p1_rev.jsonl", [{"record_id": "70001_x"}, {"record_id": "70002_y"}])
        wj(w / "p2.jsonl", [phase2_row("70001_x")])
        wj(w / "atoms.jsonl", [{"record_id": "70001_x", "atoms": []}])
        wj(w / "cc_prisma.json", [])
        (w / "cc_prisma.json").write_text(json.dumps({"seeds": 1, "records_identified_citation_searching": 40, "unique_works_after_merging": 30,
                                                      "already_in_corpus": 5, "new_post_cutoff_excluded_year_policy": 2}), encoding="utf-8")
        marker = {"wave": 1, "ex9_record_ids": ["70002_y"], "cc_prisma": str(w / "cc_prisma.json"),
                  "files": {"phase1_input": str(w / "p1_in.jsonl"), "formal_master": str(w / "formal.jsonl"), "phase1_master": str(w / "p1_master.jsonl"),
                            "phase1_reviewed": str(w / "p1_rev.jsonl"), "phase2_final": str(w / "p2.jsonl"), "atoms": str(w / "atoms.jsonl")}}
        (w / "WAVE_COMPLETE.json").write_text(json.dumps(marker), encoding="utf-8")
        args = ["merge", "--output-dir", str(t / "m"), "--base-phase1-reviewed", str(t / "b_p1.jsonl"), "--base-phase2-final", str(t / "b_p2.jsonl"),
                "--base-atoms", str(t / "b_atoms.jsonl"), "--wave-marker", str(w / "WAVE_COMPLETE.json")]
        assert sb.main(args) == 0
        summary = json.loads((t / "m" / "snowball_merge_summary.json").read_text(encoding="utf-8"))
        assert summary["counts"]["phase2_final"] == {"base": 1, "snowball": 1, "total": 2}
        assert summary["counts"]["phase1_reviewed"]["snowball"] == 1                 # EX9 record kept out of the full-text accounting
        assert summary["counts"]["phase1_master"]["snowball"] == len(sb.read_jsonl(w / "p1_master.jsonl"))  # F07: every screened wave record
        assert [r["record_id"] for r in sb.read_jsonl(summary["merged"]["atoms"])] == ["00001_a", "70001_x"]
        prisma = json.loads((t / "m" / "snowball_prisma_other_methods.json").read_text(encoding="utf-8"))["waves"][0]
        assert prisma["new_records_for_screening"] == 3 and prisma["excluded_year_gate"] == 1
        assert prisma["reports_sought_for_retrieval"] == 2 and prisma["reports_not_retrieved_EX9"] == 1
        assert prisma["reports_assessed_for_eligibility"] == 1 and prisma["new_studies_included"] == 1
        assert prisma["records_identified_citation_searching"] == 40
        # a wave record that is already in the base corpus is a hard error
        wj(w / "p2.jsonl", [phase2_row("00001_a")])
        try:
            sb.main(args)
        except SystemExit as exc:
            assert "duplicate record_id" in str(exc)
        else:
            raise AssertionError("duplicate record across base and wave was accepted")


class FakeApi:
    """Answers of the metadata APIs (transport of citation_chasing_core.CachedHttp)."""

    def __init__(self):
        self.calls: list[str] = []

    def __call__(self, method, url, params, headers, files, data, timeout):
        self.calls.append(url)
        if "api.openalex.org/works/doi:10.1000/oa" in url:
            return 200, {}, json.dumps({"best_oa_location": {"is_oa": True, "pdf_url": "https://repo.example/oa.pdf"}})
        if "api.openalex.org/works/doi:10.1000/html" in url:
            return 200, {}, json.dumps({"best_oa_location": {"is_oa": True, "pdf_url": "https://repo.example/landing.html",
                                                             "landing_page_url": "https://repo.example/landing"}})
        if "api.openalex.org" in url:
            return 404, {}, "{}"
        if "api.unpaywall.org/v2/10.1000/html" in url:
            return 200, {}, json.dumps({"best_oa_location": {"url_for_pdf": "https://pmc.example/real.pdf", "host_type": "repository"}})
        if "api.unpaywall.org" in url:
            return 404, {}, "{}"
        if "api.semanticscholar.org" in url:
            return 404, {}, "{}"
        if "ieeexploreapi.ieee.org" in url:
            return 200, {}, json.dumps({"articles": [{"access_type": "LOCKED", "pdf_url": "https://ieeexplore.ieee.org/stamp/stamp.jsp?arnumber=1"}]})
        return 404, {}, "{}"


def test_fulltext_acquisition():
    old_env = {k: os.environ.get(k) for k in SECRETS}
    os.environ.update(SECRETS)
    pdf = make_pdf()
    downloads: list[str] = []

    def fetch(url, headers, timeout):
        downloads.append(url)
        if url == "https://repo.example/oa.pdf" or url == "https://pmc.example/real.pdf":
            return 200, {}, pdf
        if url == "https://repo.example/landing.html":
            return 200, {}, b"<html>login</html>"
        if url.startswith("https://api.springernature.com/openaccess/jats") and "10.1007%2Fjats" in url.replace("/", "%2F"):
            return 200, {}, JATS.encode()
        if url.startswith("https://api.springernature.com/openaccess/jats"):
            return 200, {}, b"<response><records/></response>"
        if url.startswith("https://api.elsevier.com/content/article/doi/10.1016/full"):
            assert headers.get("X-ELS-APIKey") == SECRETS["ELSEVIER_API_KEY"]
            return 200, {}, ELSEVIER_FULL.encode()
        if url.startswith("https://api.elsevier.com"):
            return 200, {}, b"<full-text-retrieval-response><coredata><title>abstract only</title></coredata></full-text-retrieval-response>"
        return 403, {}, b""

    try:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            recs = [{"record_id": f"7000{i}_{name}", "title": f"Title {name}", "doi": doi, "routing": {"to_phase2": True}}
                    for i, (name, doi) in enumerate([("oa", "10.1000/oa"), ("html", "10.1000/html"), ("jats", "10.1007/jats"),
                                                     ("elsevier", "10.1016/full"), ("locked", "10.1109/locked"), ("nodoi", None)], 1)]
            recs.append({"record_id": "70009_excluded", "title": "x", "routing": {"to_phase2": False}})
            wj(t / "p1.jsonl", recs)
            out, pdfs, cache = t / "ft", t / "pdfs", t / "cache"
            argv = ["fetch", "--phase1-master", str(t / "p1.jsonl"), "--pdf-dir", str(pdfs), "--output-dir", str(out), "--cache-dir", str(cache)]
            api = FakeApi()
            assert fa.main(argv, transport=api, fetch=fetch) == 0
            rows = {r["record_id"]: r for r in fa.read_jsonl(out / "fulltext_acquisition.jsonl")}
            assert "70009_excluded" not in rows
            assert rows["70001_oa"]["status"] == "auto" and rows["70001_oa"]["source"] == "openalex" and (pdfs / "70001_oa.pdf").exists()
            assert rows["70002_html"]["source"] == "unpaywall" and "openalex:not_a_pdf" in rows["70002_html"]["tried"]
            assert rows["70003_jats"]["kind"] == "xml" and rows["70003_jats"]["source"] == "springer_oa" and (pdfs / "70003_jats.xml").exists()
            assert rows["70004_elsevier"]["source"] == "elsevier" and rows["70004_elsevier"]["url"] is None
            assert rows["70005_locked"]["status"] == "manual_needed" and rows["70005_locked"]["link"].startswith("https://ieeexplore.ieee.org/")
            assert rows["70006_nodoi"]["status"] == "manual_needed" and "scholar.google.com" in rows["70006_nodoi"]["link"]
            # no secret in any output, cache or full-text file name
            blob = "".join(p.read_text(encoding="utf-8", errors="ignore") for p in list(out.rglob("*.json*")) + list(cache.rglob("*.json")))
            assert not any(v in blob for v in SECRETS.values()), "secret leaked into outputs or cache"
            assert not any("SECRET" in str(p) for p in cache.rglob("*"))
            # the checklist holds exactly the two open records, four columns
            from openpyxl import load_workbook
            ws = load_workbook(out / "fulltext_checklist.xlsx")["checkliste"]
            assert [ws.cell(1, c).value for c in range(1, ws.max_column + 1)] == fa.CHECKLIST_COLUMNS
            assert sorted(ws.cell(r, 1).value for r in range(2, ws.max_row + 1)) == ["70005_locked", "70006_nodoi"]
            # incomplete -> exit 2 with cell references
            assert fa.main(["apply", "--output-dir", str(out)]) == 2
            open_items = (out / "fulltext_checklist_open_items.txt").read_text(encoding="utf-8")
            assert "checkliste!D2" in open_items and "checkliste!D3" in open_items
            # a wrong path is refused, then a valid PDF and EX9 complete the checklist
            wb = load_workbook(out / "fulltext_checklist.xlsx")
            ws = wb["checkliste"]
            row_of = {ws.cell(r, 1).value: r for r in range(2, ws.max_row + 1)}
            manual_pdf = t / "manual" / "locked.pdf"
            manual_pdf.parent.mkdir()
            manual_pdf.write_bytes(pdf)
            ws.cell(row_of["70005_locked"], 4, str(t / "manual" / "missing.pdf"))
            ws.cell(row_of["70006_nodoi"], 4, "ex9")
            wb.save(out / "fulltext_checklist.xlsx")
            assert fa.main(["apply", "--output-dir", str(out)]) == 2
            assert "file_not_found" in (out / "fulltext_checklist_open_items.txt").read_text(encoding="utf-8")
            ws.cell(row_of["70005_locked"], 4, f'"{manual_pdf}"')        # Windows "copy as path" adds quotes
            wb.save(out / "fulltext_checklist.xlsx")
            assert fa.main(["apply", "--output-dir", str(out)]) == 0
            pmap = {r["record_id"]: r["pdf_path"] for r in csv.DictReader((out / "phase2_manual_pdf_map_snowball.csv").open(encoding="utf-8-sig"))}
            assert pmap["70005_locked"] == str(manual_pdf) and "70006_nodoi" not in pmap and len(pmap) == 5
            ids = (out / "IDs_phase2_snowball.txt").read_text(encoding="utf-8").split()
            assert "70006_nodoi" not in ids and len(ids) == 5
            summary = json.loads((out / "fulltext_acquisition_summary.json").read_text(encoding="utf-8"))
            assert summary["not_retrieved_EX9"] == 1 and summary["ex9_record_ids"] == ["70006_nodoi"] and summary["checklist_path"] == 1
            # a rerun keeps downloaded files and the reviewer's checklist entries
            n_downloads = len(downloads)
            assert fa.main(argv, transport=api, fetch=fetch) == 0
            rows2 = {r["record_id"]: r for r in fa.read_jsonl(out / "fulltext_acquisition.jsonl")}
            assert rows2["70001_oa"]["source"] == "existing_file"
            ws = load_workbook(out / "fulltext_checklist.xlsx")["checkliste"]
            kept = {ws.cell(r, 1).value: ws.cell(r, 4).value for r in range(2, ws.max_row + 1)}
            assert kept["70006_nodoi"] == "ex9", kept
            assert len(downloads) > n_downloads  # only the open records were tried again
    finally:
        for k, v in old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def test_tei_cache_reference_track():
    """GROBID reference lists from the TEI cache; only the reference list leaves the cache (L8)."""
    import grobid_core as gcore
    import citation_chasing_core as cc
    from phase2b_citation_chasing import TeiCacheGrobid, references_only_tei

    tei = (f"<TEI xmlns='{cc.TEI}'><teiHeader/><text><body><div><p>FULL TEXT BODY SECRET</p></div></body><back>"
           f"<div type='references'><listBibl><biblStruct><analytic><title level='a'>Cited work on CTI</title>"
           f"<author><persName><surname>Doe</surname></persName></author></analytic><monogr><imprint><date when='2019'/></imprint>"
           f"</monogr></biblStruct></listBibl></div></back></text></TEI>")
    refs_tei = references_only_tei(tei)
    assert "FULL TEXT BODY" not in refs_tei and "Cited work on CTI" in refs_tei
    assert [r.get("title") for r in cc.parse_grobid_tei(refs_tei)] == ["Cited work on CTI"]
    with tempfile.TemporaryDirectory() as tmp:
        t = Path(tmp)
        pdf = t / "seed.pdf"
        pdf.write_bytes(make_pdf())
        key = gcore.CacheKey(gcore.sha256_file(pdf), gcore.FULLTEXT_SERVICE, gcore.params_hash())
        gcore.write_cache(t / "cache", key, status="ok", tei_text=tei, grobid_version="0.9.1")
        g = TeiCacheGrobid(t / "cache", None)
        text, _ = g.process_references(pdf)
        assert "Cited work on CTI" in text and g.hits == 1
        other = t / "other.pdf"
        other.write_bytes(make_pdf("other"))
        try:
            g.process_references(other)
        except cc.HttpError:
            pass
        else:
            raise AssertionError("missing TEI without service must fail for that seed")


def main() -> int:
    for name, fn in [("seeds_and_corpus", test_seeds_and_corpus), ("delta_ids_stable_and_phase1_ready", test_delta_ids_stable_and_phase1_ready),
                     ("merge_and_prisma", test_merge_and_prisma), ("fulltext_acquisition", test_fulltext_acquisition),
                     ("tei_cache_reference_track", test_tei_cache_reference_track)]:
        check(name, fn)
    status = "PASS" if not FAILURES else "FAIL"
    print(json.dumps({"status": status, "tests": len(TESTS), "passed": TESTS, "failed": FAILURES}, indent=2))
    return 0 if not FAILURES else 1


if __name__ == "__main__":
    raise SystemExit(main())
