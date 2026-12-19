#!/usr/bin/env python3
"""Offline selftest of the GROBID citation layer (no network, no real GROBID, no API calls).

Runs in step 00 of the OneClick runners. Covers: fixed request parameters, TEI parsing
(sections, sentences, exact citation offsets, figures/tables/footnotes, bibliography),
TEI cache and Colab import validation, the GROBID REST client against a mock service,
the GROBID stage (service, Colab handoff, Colab runner, import), the Phase-1 abstract
enrichment, classic Phase-2 chunks unchanged by the citation layer, placing TEI citation
callouts on the chunk text (context, page breaks, reference numbers and ranges, author-year,
ambiguity and conflicts), the reasons for a missing layer, citation-bearing evidence atoms,
RQ1 origin resolution and definition families, the L7 pre-test, runner wiring and guides.
"""
from __future__ import annotations

import contextlib
import csv
import io
import json
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import grobid_core as gc  # noqa: E402
import grobid_selftest_fixtures as fx  # noqa: E402

TESTS: list[str] = []
FAILURES: list[str] = []
PARAMS_HASH = "8979329bfdb037fa"  # FULLTEXT_PARAMS of ctipedia_grobid_core_v1_0


def check(name: str, fn: Callable[[], None]) -> None:
    try:
        fn()
        TESTS.append(name)
    except Exception as exc:  # noqa: BLE001 - every failure is reported, the run continues
        FAILURES.append(f"{name}: {type(exc).__name__}: {exc}")


def quiet(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    with contextlib.redirect_stdout(io.StringIO()):
        return fn(*args, **kwargs)


def write_jsonl(path: Path, rows: list[dict[str, Any]]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    return path


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


def run_py(args: list[str]) -> subprocess.CompletedProcess:
    proc = subprocess.run([sys.executable, *args], capture_output=True, text=True, cwd=str(HERE), timeout=600)
    if proc.returncode != 0:
        raise AssertionError(f"{Path(args[0]).name} exit {proc.returncode}: {(proc.stdout + proc.stderr)[-1500:]}")
    return proc


# ---------------------------------------------------------------------------
# fixtures shared by the tests
# ---------------------------------------------------------------------------
WORK = Path(tempfile.mkdtemp(prefix="ctipedia_grobid_selftest_"))
SPEC_A = fx.cti_paper_spec("Sharing Cyber Threat Intelligence: A Test Paper", doi="10.1234/ctipedia.test.a", seed=0)
SPEC_B = fx.cti_paper_spec("Threat Intelligence Platforms in Practice", doi="10.1234/ctipedia.test.b", seed=1, cited_definition=False)
SPEC_C = fx.cti_paper_spec("Scanned Report Without Text Layer", seed=2)
PDF_A, SHA_A, TEI_A = fx.make_paper(SPEC_A, WORK / "pdfs" / "90001.pdf")
PDF_B, SHA_B, TEI_B = fx.make_paper(SPEC_B, WORK / "pdfs" / "90002.pdf")
PDF_C, SHA_C, _ = fx.make_paper(SPEC_C, WORK / "pdfs" / "90003.pdf")
RECORDS = [
    {"record_id": "90001_sharing_cti", "title": SPEC_A["title"], "doi": SPEC_A["doi"], "year": "2020", "abstract": "", "keywords": []},
    {"record_id": "90002_tip_practice", "title": SPEC_B["title"], "doi": SPEC_B["doi"], "year": "2020",
     "abstract": "A bibliographic abstract that is long enough to count as present. " * 5, "keywords": ["threat intelligence"]},
    {"record_id": "90003_scanned", "title": SPEC_C["title"], "doi": None, "year": "2020", "abstract": "No abstract available", "keywords": []},
]
INPUT = write_jsonl(WORK / "records.jsonl", RECORDS)
MAP = WORK / "map.csv"
with MAP.open("w", encoding="utf-8", newline="") as fh:
    w = csv.writer(fh)
    w.writerow(["record_id", "pdf_path"])
    for rec, pdf in zip(RECORDS, (PDF_A, PDF_B, PDF_C)):
        w.writerow([rec["record_id"], str(pdf)])
CORPUS = write_jsonl(WORK / "corpus.jsonl", [
    {"record_id": "00348_misp_the_design", "title": "MISP: The Design and Implementation of a Collaborative Threat Intelligence Sharing Platform",
     "doi": "10.1145/2994539.2994542", "year": "2016"},
    {"record_id": "90001_sharing_cti", "title": SPEC_A["title"], "doi": SPEC_A["doi"], "year": "2020"},
])


def classifier():
    from slr_core import _infer_xml_section_hint  # noqa: PLC0415

    return _infer_xml_section_hint


# ---------------------------------------------------------------------------
# 1 parameters, versions
# ---------------------------------------------------------------------------
def t_params() -> None:
    assert gc.params_hash() == PARAMS_HASH, "FULLTEXT_PARAMS changed: every cached TEI becomes invalid - update PARAMS_HASH consciously"
    p = gc.FULLTEXT_PARAMS
    assert p["consolidateHeader"] == "0" and p["consolidateCitations"] == "0" and p["consolidateFunders"] == "0"
    assert p["segmentSentences"] == "1" and {"s", "ref", "biblStruct"} <= set(p["teiCoordinates"])


def t_versions() -> None:
    assert gc.version_matches("0.9.1") and gc.version_matches("0.9.1-SNAPSHOT") and gc.version_matches("0.9.1", "0.9.1")
    assert not gc.version_matches("0.9.10") and not gc.version_matches("0.8.2") and not gc.version_matches("")
    assert gc.version_matches("whatever", None)
    assert gc.GROBID_DOCKER_IMAGE == f"grobid/grobid:{gc.GROBID_EXPECTED_VERSION}-crf" and gc.GROBID_SOURCE_TAG == gc.GROBID_EXPECTED_VERSION


# ---------------------------------------------------------------------------
# 2 TEI parsing
# ---------------------------------------------------------------------------
def t_parse_tei() -> None:
    doc = gc.parse_tei(TEI_A, section_classifier=classifier())
    hdr = doc["header"]
    assert doc["grobid_version"] == "0.9.1" and hdr["title"] == SPEC_A["title"] and hdr["doi"] == SPEC_A["doi"]
    assert hdr["keywords"] == SPEC_A["keywords"] and hdr["abstract"].startswith("Cyber threat intelligence sharing helps")
    kinds = [u["kind"] for u in doc["units"]]
    for kind in ("abstract", "body", "figure", "table", "footnote", "annex", "acknowledgement"):
        assert kind in kinds, kinds
    sections = {u["head"]: u["section_hint"] for u in doc["units"] if u["kind"] == "body"}
    assert sections["Introduction"] == "introduction" and sections["Related Work"] == "related_work", sections
    fig = next(u for u in doc["units"] if u["kind"] == "figure")["sentences"][0]["text"]
    table = next(u for u in doc["units"] if u["kind"] == "table")["sentences"][0]["text"]
    assert fig.startswith("Fig. 1. Overview") and "[TABLE] Platform | Format" in table, (fig, table)
    callouts = 0
    for unit in doc["units"]:
        for sent in unit["sentences"]:
            for c in sent["callouts"]:
                assert sent["text"][c["start"]:c["end"]] == c["text"], (sent["text"], c)
                callouts += 1
    assert callouts == 5, callouts
    bib = doc["bibliography"]
    assert bib["b0"]["author_year"] == "McMillan (2013)" and bib["b1"]["author_year"] == "Wagner et al. (2016)"
    assert bib["b2"]["author_year"] == "Tounsi and Rais (2018)" and bib["b1"]["doi"] == "10.1145/2994539.2994542"
    assert all(s.get("page") for u in doc["units"] for s in u["sentences"] if u["kind"] != "acknowledgement")


def t_parse_tei_details() -> None:
    tei = ('<TEI xmlns="http://www.tei-c.org/ns/1.0"><teiHeader/><text><body><div><head n="3">Results</head>'
           '<p>First sentence with a note<ref type="foot" target="#foot_0">foot_0</ref> and a cite <ref type="bibr" target="#b0">(Smith, 2020)</ref>. '
           'Second   sentence\nacross lines.</p></div></body><back><div type="references"><listBibl>'
           '<biblStruct xml:id="b0"><analytic><title level="a" type="main">A Paper</title><author><persName><surname>Smith</surname></persName></author></analytic>'
           '<monogr><imprint><date when="2020"/></imprint></monogr></biblStruct></listBibl></div></back></text></TEI>')
    doc = gc.parse_tei(tei)
    sents = doc["units"][0]["sentences"]
    assert [s["text"] for s in sents] == ["First sentence with a note and a cite (Smith, 2020).", "Second sentence across lines."], sents
    c = sents[0]["callouts"]
    assert len(c) == 1 and c[0]["type"] == "bibr" and sents[0]["text"][c[0]["start"]:c[0]["end"]] == "(Smith, 2020)"
    assert doc["bibliography"]["b0"]["author_year"] == "Smith (2020)"
    # <p> without <s>: no sentence break inside "et al. (2020)", "e.g. [3]", "Fig. 2" or an initial, so no callout is lost
    # (found on real GROBID TEI: 9 of 39 callouts of a NAACL paper were dropped before the fix)
    para = ('<TEI xmlns="http://www.tei-c.org/ns/1.0"><teiHeader/><text><body><div><head>Method</head><p>We use a template. '
            '<ref type="bibr" target="#b0">Gupta et al. (2020)</ref> suggest rows as sentences, e.g. <ref type="bibr" target="#b1">[3]</ref>, '
            'as in Fig. 2 of J. Smith. The U.S. agencies agree.</p></div></body></text></TEI>')
    sents = gc.parse_tei(para)["units"][0]["sentences"]
    assert [s["text"][:12] for s in sents] == ["We use a tem", "Gupta et al.", "The U.S. age"], [s["text"] for s in sents]
    assert [c["text"] for c in sents[1]["callouts"]] == ["Gupta et al. (2020)", "[3]"], sents[1]["callouts"]
    assert all(s["text"][c["start"]:c["end"]] == c["text"] for s in sents for c in s["callouts"])


def t_abstract_status() -> None:
    assert gc.abstract_status("") == "missing" and gc.abstract_status("No abstract available.") == "placeholder"
    assert gc.abstract_status("… shared and used.") == "truncated_or_short" and gc.abstract_status("x" * 150) == "truncated_or_short"
    assert gc.abstract_status("A real abstract. " * 20) == "present"


def t_identity() -> None:
    doc = gc.parse_tei(TEI_A)
    assert gc.identity_check(doc, {"title": "something", "doi": SPEC_A["doi"]})["identity_status"] == "doi_match"
    assert gc.identity_check(doc, {"title": "x", "doi": "10.9999/other"})["identity_status"] == "doi_mismatch"
    assert gc.identity_check(doc, {"title": "Sharing Cyber Threat Intelligence"})["identity_status"] == "title_match"  # subtitle missing
    assert gc.identity_check(doc, {"title": "Deep learning for image segmentation"})["identity_status"] == "title_mismatch_check"


# ---------------------------------------------------------------------------
# 3 cache and Colab import
# ---------------------------------------------------------------------------
def t_cache() -> None:
    cache = WORK / "cache_unit"
    key = gc.CacheKey(SHA_A, gc.FULLTEXT_SERVICE, gc.params_hash())
    assert gc.ensure_tei(PDF_A, cache, None)["status"] == "missing"
    meta = gc.write_cache(cache, key, status="ok", tei_text=TEI_A, grobid_version="0.9.1")
    entry = gc.ensure_tei(PDF_A, cache, None)
    assert entry["status"] == "ok" and entry["cache_hit"] and Path(entry["tei_path"]).exists() and meta["params_hash"] == PARAMS_HASH
    assert gc.ensure_tei(PDF_A, cache, None, expected_version="0.9.2")["status"] == "stale_version"
    Path(entry["tei_path"]).write_text(TEI_A + " ", encoding="utf-8")
    assert gc.ensure_tei(PDF_A, cache, None)["status"] == "corrupt"


def t_import_validation() -> None:
    src = WORK / "colab_return_unit" / SHA_B
    src.mkdir(parents=True, exist_ok=True)
    good = {"pdf_sha256": SHA_B, "service": gc.FULLTEXT_SERVICE, "params_hash": gc.params_hash(), "grobid_version": "0.9.1",
            "status": "ok", "tei_sha256": gc.sha256_text(TEI_B)}
    tei = src / f"{gc.FULLTEXT_SERVICE}__{gc.params_hash()}.tei.xml"
    meta = src / f"{gc.FULLTEXT_SERVICE}__{gc.params_hash()}.meta.json"
    tei.write_text(TEI_B, encoding="utf-8")
    cache = WORK / "cache_import"

    def attempt(**changes: Any) -> tuple[bool, str]:
        meta.write_text(json.dumps({**good, **changes}), encoding="utf-8")
        return gc.import_cache_entry(tei, meta, cache, allowed_shas={SHA_B})

    assert attempt(params_hash="0000000000000000") == (False, "params_hash_mismatch")
    assert attempt(grobid_version="0.8.1")[1].startswith("grobid_version_mismatch")
    assert attempt(pdf_sha256=SHA_A) == (False, "pdf_not_in_handoff_job")
    assert attempt(pdf_sha256="nothex") == (False, "invalid_pdf_sha256")
    assert attempt(tei_sha256="0" * 64) == (False, "tei_sha256_mismatch")
    tei.write_text("<TEI><unclosed>", encoding="utf-8")
    assert attempt(tei_sha256=None)[1].startswith("tei_not_well_formed")
    tei.write_text(TEI_B, encoding="utf-8")
    assert attempt() == (True, "imported_ok") and attempt() == (True, "already_cached")


# ---------------------------------------------------------------------------
# 4 REST client against a mock GROBID
# ---------------------------------------------------------------------------
def t_client() -> None:
    with fx.MockGrobid(tei_by_sha={SHA_A: TEI_A}, errors={SHA_C: "NO_BLOCKS"}, busy_once={SHA_A}) as mock:
        client = gc.GrobidClient(mock.url, sleep=lambda s: None)
        assert client.is_alive() and client.version() == "0.9.1"
        cache = WORK / "cache_client"
        entry = gc.ensure_tei(PDF_A, cache, client)
        assert entry["status"] == "ok" and not entry["cache_hit"] and entry["processed_by"].startswith("service:")
        fields = mock.requests[-1]["fields"]
        expected = {k: (v if isinstance(v, list) else [v]) for k, v in gc.FULLTEXT_PARAMS.items()}
        assert fields == expected, fields
        assert len(mock.requests) == 2  # one 503, then the retry
        n = len(mock.requests)
        assert gc.ensure_tei(PDF_A, cache, client)["cache_hit"] and len(mock.requests) == n  # no second call
        err = gc.ensure_tei(PDF_C, cache, client)
        assert err["status"] == "error" and err["error_code"] == "NO_BLOCKS"
        assert gc.ensure_tei(PDF_C, cache, client)["cache_hit"]  # errors are not retried blindly
    with fx.MockGrobid(version="0.8.2") as old:
        try:
            gc.ensure_tei(PDF_B, WORK / "cache_old", gc.GrobidClient(old.url))
        except gc.GrobidUnavailable:
            pass
        else:
            raise AssertionError("a GROBID with another version must not be used")


# ---------------------------------------------------------------------------
# 5 GROBID stage: service, Colab handoff, Colab runner, import
# ---------------------------------------------------------------------------
STAGE_CACHE = WORK / "cache_stage"


def stage(mode: str, select: str, out: str, url: str | None = None, cache: Path = STAGE_CACHE) -> dict[str, Any]:
    import grobid_stage  # noqa: PLC0415

    args = ["--input-jsonl", str(INPUT), "--manual-pdf-map", str(MAP), "--select", select, "--cache-dir", str(cache),
            "--output-dir", str(WORK / out), "--handoff-dir", str(WORK / out / "handoff"), "--mode", mode]
    if url:
        args += ["--grobid-url", url]
    code = quiet(grobid_stage.main, args)
    assert code == 0, code
    return json.loads((WORK / out / "grobid_stage_summary.json").read_text(encoding="utf-8"))


def t_stage_service() -> None:
    with fx.MockGrobid(tei_by_sha={SHA_A: TEI_A, SHA_B: TEI_B}, errors={SHA_C: "NO_BLOCKS"}) as mock:
        s1 = stage("service", "abstract_needed", "stage_service_1", mock.url)
        assert s1["status_counts"] == {"tei_ready": 1, "not_selected": 1, "grobid_error": 1}, s1["status_counts"]
        s2 = stage("service", "all", "stage_service_2", mock.url)
        assert s2["status_counts"] == {"tei_ready": 2, "grobid_error": 1}, s2["status_counts"]
        calls = len(mock.requests)
        s3 = stage("auto", "all", "stage_service_3", mock.url)
        assert s3["mode_used"] == "cache_only" and len(mock.requests) == calls  # everything cached
    report = read_jsonl(WORK / "stage_service_2" / "grobid_stage_report.jsonl")
    assert [r["record_id"] for r in report] == [r["record_id"] for r in RECORDS]


def t_stage_colab_roundtrip() -> None:
    cache = WORK / "cache_colab"
    s1 = stage("colab", "all", "stage_colab", cache=cache)
    assert s1["action_required"] == "colab_grobid_handoff" and s1["handoff"]["handoff_pdfs"] == 3, s1
    handoff = WORK / "stage_colab" / "handoff"
    upload_zip = handoff / "GROBID_UPLOAD.zip"
    with zipfile.ZipFile(upload_zip) as zf:
        names = set(zf.namelist())
    assert {"grobid_job.json", "grobid_core.py", "COLAB_RUN_GROBID.py", f"pdfs/{SHA_A}.pdf"} <= names, names
    colab = WORK / "colab_vm"
    with zipfile.ZipFile(upload_zip) as zf:
        zf.extractall(colab / "upload")
    import COLAB_RUN_GROBID as colab_runner  # noqa: PLC0415

    with fx.MockGrobid(tei_by_sha={SHA_A: TEI_A, SHA_B: TEI_B}, errors={SHA_C: "NO_BLOCKS"}) as mock:
        code = quiet(colab_runner.main, ["--upload-dir", str(colab / "upload"), "--work-dir", str(colab / "work"),
                                         "--return-zip", str(colab / "GROBID_RETURN.zip"), "--grobid-url", mock.url, "--use-running-service"])
    assert code == 0, code
    with zipfile.ZipFile(colab / "GROBID_RETURN.zip") as zf:
        summary = json.loads(zf.read("grobid_colab_run_summary.json"))
        assert summary["status_counts"] == {"ok": 2, "error": 1}, summary["status_counts"]
        metas = [json.loads(zf.read(n)) for n in zf.namelist() if n.endswith(".meta.json")]
    assert all(m["processed_by"].startswith("colab:") and m["params_hash"] == PARAMS_HASH for m in metas)
    shutil.copy2(colab / "GROBID_RETURN.zip", handoff / "RETURN_FROM_COLAB" / "GROBID_RETURN.zip")
    s2 = stage("colab", "all", "stage_colab", cache=cache)
    assert s2["action_required"] is None and s2["status_counts"] == {"tei_ready": 2, "grobid_error": 1}, s2
    assert s2["imported_from_colab"] == {"imported_ok": 2, "imported_error": 1}, s2["imported_from_colab"]
    tei_a = next((cache / SHA_A).glob("*.tei.xml")).read_text(encoding="utf-8")
    assert tei_a == TEI_A


# ---------------------------------------------------------------------------
# 6 Phase-1 abstract enrichment
# ---------------------------------------------------------------------------
def enrich(out: str, rows: list[dict[str, Any]] | None = None, reject: list[str] | None = None) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    import phase1_enrich_abstracts_grobid as en  # noqa: PLC0415

    src = write_jsonl(WORK / out / "input.jsonl", rows or RECORDS)
    reject_file = WORK / out / "reject.txt"
    if reject is not None:
        reject_file.write_text("# test\n" + "\n".join(reject) + "\n", encoding="utf-8")
    code = quiet(en.main, ["--input-jsonl", str(src), "--manual-pdf-map", str(MAP), "--cache-dir", str(STAGE_CACHE),
                           "--output-dir", str(WORK / out), "--reject-ids-file", str(reject_file)])
    assert code == 0
    report = {r["record_id"]: r for r in read_jsonl(WORK / out / en.REPORT_JSONL)}
    return read_jsonl(WORK / out / en.OUTPUT_JSONL), report


def t_enrichment() -> None:
    rows, report = enrich("enrich_1")
    assert [r["record_id"] for r in rows] == [r["record_id"] for r in RECORDS]
    a, b, c = rows
    assert report[a["record_id"]]["enrichment_action"] == "filled_missing" and a["abstract_source"] == "grobid_tei_header"
    assert a["abstract"].startswith("Cyber threat intelligence sharing helps") and a["abstract_original"] == ""
    assert a["keywords"] == SPEC_A["keywords"] and a["keywords_source"] == "grobid_tei_header"
    assert report[b["record_id"]]["enrichment_action"] == "unchanged_bibliographic" and b["abstract"] == RECORDS[1]["abstract"]
    assert b["abstract_source"] == "bibliographic_record" and "abstract_original" not in b
    assert report[c["record_id"]]["enrichment_action"] == "kept_bibliographic" and report[c["record_id"]]["enrichment_reason"] == "tei_error:NO_BLOCKS"
    assert c["abstract"] == "No abstract available" and c["abstract_source"] is None
    # own provenance field; the field abstract_enrichment belongs to step 00b and is not created here
    assert all("abstract_enrichment" not in r and r["abstract_enrichment_document"]["enrichment_version"] == "ctipedia_document_abstract_enrichment_v1_0" for r in rows)
    assert a["abstract_enrichment_document"]["abstract_source_before"] is None and b["abstract_enrichment_document"]["abstract_source_before"] == "bibliographic_record"
    rows2, report2 = enrich("enrich_2", reject=[RECORDS[0]["record_id"]])
    assert report2[RECORDS[0]["record_id"]]["enrichment_reason"] == "manual_reject_list" and rows2[0]["abstract"] == ""
    wrong = [{**RECORDS[0], "title": "Deep learning for image segmentation", "doi": None}]
    _, report3 = enrich("enrich_3", rows=wrong)
    assert report3[RECORDS[0]["record_id"]]["enrichment_reason"].startswith("identity_unconfirmed"), report3
    truncated = [{**RECORDS[0], "abstract": "… how threat intelligence is produced, shared and used, and which barriers occur", "keywords": ["kept"]}]
    rows4, report4 = enrich("enrich_4", rows=truncated)
    assert report4[RECORDS[0]["record_id"]]["enrichment_action"] == "replaced_truncated" and rows4[0]["abstract_original"].startswith("…")
    assert rows4[0]["keywords"] == ["kept"] and rows4[0]["keywords_source"] == "bibliographic_record"
    unrelated = [{**RECORDS[0], "abstract": "A short note about wireless sensor energy harvesting in farms and fields today."}]
    _, report5 = enrich("enrich_5", rows=unrelated)
    assert report5[RECORDS[0]["record_id"]]["enrichment_reason"] == "bibliographic_text_not_in_document_abstract", report5


def t_enrichment_after_api_step() -> None:
    """Step 00d after main's API step 00b: 00b's provenance is kept, API abstracts stay the primary source."""
    api_text = "An abstract delivered by the Semantic Scholar API for this record, long enough to count as present. " * 3
    filled = {"status": "filled", "source": "s2_batch", "match": "doi", "retrieved_utc": "2026-10-21", "tool_version": "ctipedia_abstract_enrichment_v1_0"}
    missing = {"status": "missing", "reason": "not_found_in_queried_sources", "checked_utc": "2026-10-21", "tool_version": "ctipedia_abstract_enrichment_v1_0"}
    short = {**filled, "source": "ieee"}
    rows_in = [
        {**RECORDS[1], "abstract": api_text, "abstract_enrichment": dict(filled)},        # 00b filled: unchanged
        {**RECORDS[0], "abstract": "", "abstract_enrichment": dict(missing)},              # 00b found nothing: document
    ]
    rows, report = enrich("enrich_api", rows=rows_in)
    b, a = rows
    assert b["abstract"] == api_text and b["abstract_source"] == "s2_batch" and b["abstract_enrichment"] == filled, b
    assert report[b["record_id"]]["enrichment_action"] == "unchanged_bibliographic" and report[b["record_id"]]["abstract_source_before"] == "s2_batch"
    assert a["abstract_source"] == "grobid_tei_header" and a["abstract_enrichment"] == missing, a  # 00b says what 00b did
    assert a["abstract_enrichment_document"]["action"] == "filled_missing" and a["abstract_enrichment_document"]["abstract_source_before"] is None
    cut = "… how threat intelligence is produced, shared and used, and which barriers occur"
    rows2, report2 = enrich("enrich_api_truncated", rows=[{**RECORDS[0], "abstract": cut, "abstract_enrichment": dict(short)}])
    r = rows2[0]
    assert report2[r["record_id"]]["enrichment_action"] == "replaced_truncated" and r["abstract_original"] == cut, report2
    assert r["abstract_source"] == "grobid_tei_header" and r["abstract_enrichment"] == short
    assert r["abstract_enrichment_document"]["abstract_source_before"] == "ieee"
    summary = json.loads((WORK / "enrich_api" / "document_abstract_summary.json").read_text(encoding="utf-8"))
    assert summary["abstract_source_before"] == {"s2_batch": 1, "none": 1} and summary["abstract_source_after"] == {"s2_batch": 1, "grobid_tei_header": 1}, summary


def t_enrichment_checks() -> None:
    import phase1_enrich_abstracts_grobid as en  # noqa: PLC0415

    good = ("Threat intelligence sharing between organizations is studied with interviews of analysts and the results show "
            "that trust, timeliness and quality of the shared information decide whether it is used in practice. ") * 2
    assert en.check_candidate_abstract(good, "A title", min_english_ratio=0.65)[0] is None
    pairs = good + "We compare sharing/exchange, producer/consumer and finger/wrist pairs in the text."
    assert en.check_candidate_abstract(pairs, "A title", min_english_ratio=0.65)[0] is None
    cipher = good + " &\\EHU7KUHDW ,QWHOOLJHQFH &\\EHU7KUHDW &\\EHU7KUHDWV &\\EHUVHFXULW\\ &\\EHU7KUHDW"
    assert str(en.check_candidate_abstract(cipher, "A title", min_english_ratio=0.65)[0]).startswith("document_abstract_text_sanity")
    assert en.check_candidate_abstract("Too short abstract.", None, min_english_ratio=0.65)[0] == "document_abstract_too_short"
    assert en.check_candidate_abstract("© 2020 IEEE. " + good, None, min_english_ratio=0.65)[0] == "copyright_or_licence_text"
    german = ("Die Analyse von Bedrohungsinformationen zwischen Organisationen wird mit Interviews untersucht und zeigt, "
              "dass Vertrauen und Qualität über die Nutzung entscheiden. ") * 3
    assert en.check_candidate_abstract(german, None, min_english_ratio=0.65)[0] == "document_abstract_not_english"
    assert en.clean_abstract("Abstract—Cyber threat intelligence is shared.") == "Cyber threat intelligence is shared."


# ---------------------------------------------------------------------------
# 7 Phase-2 chunks: classic, with the citation layer from the TEI
# ---------------------------------------------------------------------------
CHUNKS_OUT = WORK / "chunks_citation_layer"
CHUNKS_PLAIN = WORK / "chunks_plain"


def chunk_args(**extra: Any) -> SimpleNamespace:
    base = dict(target_chunk_chars=950, max_chunk_chars=1250, min_chunk_chars=120, overlap_sentences=1, include_first_pages=4,
                include_last_pages=2, min_page_coverage=0.95, max_pages_to_scan=80, min_chars=1000, min_english_ratio=0.65)
    return SimpleNamespace(**{**base, **extra})


def _without_callouts(chunks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{k: v for k, v in c.items() if k != "citation_callouts"} for c in chunks]


def t_chunks_cli() -> None:
    """Step 08 with --citation-layer grobid: the chunks are exactly those without it (main); the
    reference list and the citation callouts of the TEI come on top."""
    base = [str(HERE / "phase2_build_fulltext_chunks.py"), "--phase1-master", str(INPUT), "--manual-pdf-map", str(MAP), "--min-page-coverage", "0.5"]
    run_py([*base, "--output-dir", str(CHUNKS_OUT), "--citation-layer", "grobid", "--grobid-cache-dir", str(STAGE_CACHE), "--corpus-master", str(CORPUS)])
    run_py([*base, "--output-dir", str(CHUNKS_PLAIN)])
    recs = {r["record_id"]: r for r in read_jsonl(CHUNKS_OUT / "phase2_fulltext_chunks.jsonl")}
    plain = {r["record_id"]: r for r in read_jsonl(CHUNKS_PLAIN / "phase2_fulltext_chunks.jsonl")}
    from slr_models import FulltextChunksRecord  # noqa: PLC0415

    assert list(recs) == list(plain)
    for rid, rec in recs.items():
        FulltextChunksRecord.model_validate(rec)
        assert _without_callouts(rec["chunks"]) == plain[rid]["chunks"], rid  # same chunk texts, ids and pages as main
        assert rec["extraction_error"] == plain[rid]["extraction_error"]
        assert "citation_layer_status" not in plain[rid]["stats"] and "bibliography" not in plain[rid]
    a = recs[RECORDS[0]["record_id"]]
    st = a["stats"]
    assert st["citation_layer_status"] == "ok" and st["grobid_identity_status"] == "doi_match", st
    assert st["grobid_bibliography_entries"] == 3 and st["grobid_bibliography_in_corpus"] == 1, st
    assert st["grobid_tei_callouts"] == st["grobid_callouts_on_chunks"] == 5 and st["grobid_callouts_on_chunks_share"] == 1.0, st
    bib = {b["ref_id"]: b for b in a["bibliography"]}
    assert bib["b1"].get("corpus_record_id") == "00348_misp_the_design", bib["b1"]
    assert [bib[k].get("reference_number") for k in ("b0", "b1", "b2")] == [1, 2, 3], bib  # numeric style: [n] -> entry
    placed = [(c["text"], c["targets"]) for ch in a["chunks"] for c in ch.get("citation_callouts") or []]
    for item in (("[1]", ["b0"]), ("[2,", ["b1"]), ("3]", ["b2"]), ("[2]", ["b1"]), ("[3]", ["b2"])):
        assert item in placed, (item, placed)
    for chunk in a["chunks"]:
        for c in chunk.get("citation_callouts") or []:
            assert chunk["text"][c["start"]:c["end"]] == c["text"] and all(t in bib for t in c["targets"])
    c = recs[RECORDS[2]["record_id"]]
    assert c["stats"]["citation_layer_status"] == "grobid_error:NO_BLOCKS" and c["chunks"] and not c.get("bibliography"), c["stats"]
    summary = json.loads((CHUNKS_OUT / "phase2_citation_layer_summary.json").read_text(encoding="utf-8"))
    assert summary["records_by_citation_layer_status"] == {"grobid_error:NO_BLOCKS": 1, "ok": 2}, summary
    assert summary["callouts_on_chunks"] == summary["tei_callouts"] > 0 and summary["identity_doi_mismatch"] == [], summary


def t_classic_unchanged() -> None:
    from phase2_build_fulltext_chunks import build_chunks, extract_record_chunks  # noqa: PLC0415
    from slr_core import extract_document_pages_for_evidence  # noqa: PLC0415

    pages, backend, error = extract_document_pages_for_evidence(str(PDF_A), max_pages_to_scan=80, backend="auto", min_chars=1000, min_english_ratio=0.65)
    rec = {**RECORDS[0], "pdf_path": str(PDF_A)}
    direct = build_chunks({**rec, "fulltext_extraction_backend": backend}, pages, chunk_args())
    via = extract_record_chunks(rec, str(PDF_A), chunk_args(), None, pages=pages, backend=backend, error=error)
    assert via[0] == direct[0] and via[1] == direct[1] and via[2] == {}


def t_layer_reasons() -> None:
    """Without a usable TEI the chunks stay the classic ones; only the layer is missing, with its reason."""
    from phase2_build_fulltext_chunks import GrobidContext, build_chunks, extract_record_chunks  # noqa: PLC0415
    from slr_core import extract_document_pages_for_evidence  # noqa: PLC0415

    pages, backend, error = extract_document_pages_for_evidence(str(PDF_B), max_pages_to_scan=80, backend="auto", min_chars=1000, min_english_ratio=0.65)
    classic = build_chunks({**RECORDS[1], "pdf_path": str(PDF_B), "fulltext_extraction_backend": backend}, pages, chunk_args())[0]

    def run(ctx: GrobidContext, **kw: Any) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, Any]]:
        return extract_record_chunks({**RECORDS[1]}, kw.pop("path", str(PDF_B)), chunk_args(), ctx, pages=pages,
                                     backend=kw.pop("backend", backend), error=kw.pop("error", error))

    def ctx_with(tei: str | None, name: str) -> GrobidContext:
        cache = WORK / name
        if tei is not None:
            gc.write_cache(cache, gc.CacheKey(SHA_B, gc.FULLTEXT_SERVICE, gc.params_hash()), status="ok", tei_text=tei, grobid_version="0.9.1")
        return GrobidContext(cache_dir=cache, url=None, expected_version=None, corpus_master=None)

    chunks, st, ex = run(ctx_with(None, "cache_empty"))
    assert st["citation_layer_status"] == "grobid_missing" and chunks == classic and not ex.get("bibliography"), st
    _, st, _ = run(ctx_with(None, "cache_empty"), backend="ocr_tesseract", error=None)
    assert st["citation_layer_status"] == "text_layer_requires_ocr", st
    xml = WORK / "doc.xml"
    xml.write_text("<article><front><article-title>X</article-title></front></article>", encoding="utf-8")
    _, st, _ = run(ctx_with(None, "cache_empty"), path=str(xml), error=None)
    assert st["citation_layer_status"] == "structured_xml_source", st
    # a TEI that holds only part of the text: the layer still runs and finds the callouts that are there
    thin = fx.make_tei({**SPEC_B, "sections": SPEC_B["sections"][:1], "figures": [], "annex": [], "footnotes": [], "abstract": []})
    chunks, st, _ = run(ctx_with(thin, "cache_thin"))
    assert st["citation_layer_status"] == "ok" and st["grobid_text_ratio"] < 0.5 and _without_callouts(chunks) == classic, st
    assert st["grobid_callouts_on_chunks"] == st["grobid_tei_callouts"] == 2, st
    # another paper's PDF? DOI in the TEI header differs -> human decision in 08b (rc4: coverage stays
    # PASS, identity_review_required; ACCEPT = right PDF, REEXTRACT + REMAP_PDF = wrong PDF), layer kept
    chunks, st, _ = run(ctx_with(fx.make_tei({**SPEC_B, "doi": "10.9999/another.paper"}), "cache_other"))
    assert st["grobid_identity_status"] == "doi_mismatch" and st["coverage_status"] == "PASS" and st["identity_review_required"] is True and st["citation_layer_status"] == "ok", st
    # TEI text with broken glyphs the classic text does not have: no layer
    cipher = "&\\EHU7KUHDW,QWHOOLJHQFH RIDZRUOG\\DQDO\\VLV &\\EHUVHFXULW\\ "
    broken = fx.make_tei({**SPEC_B, "sections": [{**SPEC_B["sections"][0], "paragraphs": [[cipher * 3 + "{{b1|[2]}}."] * 12]}]})
    chunks, st, ex = run(ctx_with(broken, "cache_broken"))
    assert st["citation_layer_status"].startswith("grobid_text_sanity_failed:") and chunks == classic and not ex.get("bibliography"), st


def _tei_sentence(markup: str) -> dict[str, Any]:
    """{"text", "callouts"} of one TEI sentence from fixture markup ("knowledge {{b0|[1]}} about")."""
    text, callouts, pos = "", [], 0
    for m in fx.CALLOUT_RE.finditer(markup):
        text += markup[pos:m.start()]
        callouts.append({"start": len(text), "end": len(text) + len(m.group(2)), "type": "bibr", "targets": [m.group(1)], "text": m.group(2)})
        text += m.group(2)
        pos = m.end()
    return {"text": text + markup[pos:], "callouts": callouts, "page": None}


def _doc(units: list[list[str]], refs: int) -> dict[str, Any]:
    return {"units": [{"kind": "body", "sentences": [_tei_sentence(s) for s in unit]} for unit in units],
            "bibliography": {f"b{i}": {"ref_id": f"b{i}"} for i in range(refs)}}


def _placed(per_chunk: dict[str, list[dict[str, Any]]], chunks: list[dict[str, Any]]) -> list[tuple[str, str, str, list[str]]]:
    out = []
    for ch in chunks:
        for c in per_chunk.get(ch["chunk_id"]) or []:
            assert ch["text"][c["start"]:c["end"]] == c["text"]
            out.append((ch["chunk_id"], c["text"], c["match"], c["targets"]))
    return out


def t_citation_placement() -> None:
    """grobid_core.place_citations_on_chunks: TEI callouts on classic chunk text (cases from a real GROBID TEI)."""
    # 1 line-break hyphenation, ligature and spacing do not matter; a page break with a running head
    #   breaks one side of the context; the overlap sentence of two chunks carries its callout in both
    doc = _doc([["Threat intelligence platforms support the exchange of indicators {{b0|[4]}} between partners.",
                 "Quality and trust remain open problems, as defined by {{b1|[5]}} and refined later by others.",
                 "Shared indicators arrive late in most organisations {{b2|[6]}} according to the interviews."]], 7)
    chunks = [{"chunk_id": "C1", "text": "Threat intel- ligence platforms support the exchange of indicators [4] between part ners. "
                                         "Quality and trust remain open problems, as deﬁned by [5]"},
              {"chunk_id": "C2", "text": "Journal of Synthetic Test Papers 3 and refined later by others. Shared indicators arrive late "
                                         "in most organisations [6] according to the interviews."},
              {"chunk_id": "C3", "text": "Shared indicators arrive late in most organisations [6] according to the interviews. Nothing else."}]
    per_chunk, st = gc.place_citations_on_chunks(doc, chunks)
    got = _placed(per_chunk, chunks)
    assert ("C1", "[4]", "context", ["b0"]) in got and ("C1", "[5]", "left_context", ["b1"]) in got, got
    assert ("C2", "[6]", "context", ["b2"]) in got and ("C3", "[6]", "context", ["b2"]) in got, got
    assert st["callouts_on_chunks"] == st["tei_callouts"] == 3 and st["placed_by_method"] == {"context": 2, "left_context": 1}, st

    # 2 numeric style: "[10-14]" is linked by GROBID as 10, 11, 12, 13, 14 but printed with two numbers; the
    #   last one has no matching context (footnote marker); "[0, 1]" is an interval, not a citation
    seq = " ".join("{{b%d|[%d]}}" % (n - 1, n) for n in range(10, 15))
    doc = _doc([["Studies on CTI sharing are cited here {{b1|[2]}} and here {{b2|[3]}} for a start.",
                 "Physical therapy alone is ineffective " + seq + " due to its simplicity and cost."]], 20)
    chunks = [{"chunk_id": "C1", "text": "Studies on CTI sharing are cited here [2] and here [3] for a start. Physical therapy alone is "
                                         "ineffective [10–14]. * Corresponding author. Values lie in [0, 1] for all runs."}]
    per_chunk, st = gc.place_citations_on_chunks(doc, chunks)
    got = _placed(per_chunk, chunks)
    assert ("C1", "10", "left_context", ["b9"]) in got and ("C1", "14", "reference_number", ["b13"]) in got, got
    assert {tuple(x[3]) for x in got if x[2] == "reference_number_range"} == {("b10",), ("b11",), ("b12",)}, got
    assert {x[1] for x in got if x[2] == "reference_number_range"} == {"10–14"}, got
    assert not any(x[1] in {"0", "1"} for x in got), got  # the interval is left alone
    assert st["callouts_on_chunks"] == st["tei_callouts"] == 7 and st["reference_range_members"] == 3 and st["numeric_marker_share"] == 1.0, st
    assert doc["bibliography"]["b11"]["reference_number"] == 12 and doc["bibliography"]["b1"]["reference_number"] == 2

    # 3 author-year style: two callouts in one bracket and a narrative citation; no reference numbers
    doc = _doc([["Sharing platforms were compared before ({{b0|Wagner et al., 2016}}; {{b1|Tounsi and Rais, 2018}}).",
                 "{{b2|McMillan (2013)}} defines threat intelligence as evidence-based knowledge about threats."]], 3)
    chunks = [{"chunk_id": "C1", "text": "Sharing platforms were compared before (Wagner et al., 2016; Tounsi and Rais, 2018). "
                                         "McMillan (2013) deﬁnes threat intelligence as evidence-based knowledge about threats. See [1]."}]
    per_chunk, st = gc.place_citations_on_chunks(doc, chunks)
    got = _placed(per_chunk, chunks)
    assert [x[1] for x in got] == ["Wagner et al., 2016", "Tounsi and Rais, 2018", "McMillan (2013)"], got
    assert st["reference_numbers_mapped"] == 0 and st["reference_number_callouts"] == 0, st  # "[1]" is not used
    assert "reference_number" not in doc["bibliography"]["b0"]

    # 4 the same sentence twice in one chunk is ambiguous there; one position claimed by two references is
    #   dropped (and "[7]", voted for by both, gets no reference number either)
    doc = _doc([["Indicators are shared within hours as reported by {{b0|Smith (2020)}} for the vendors."],
                ["As shown before {{b1|[7]}} the method works for small teams."],
                ["As shown before {{b2|[7]}} the method works for small teams."]], 3)
    twice = "Indicators are shared within hours as reported by Smith (2020) for the vendors. "
    chunks = [{"chunk_id": "C1", "text": twice + twice}, {"chunk_id": "C2", "text": "As shown before [7] the method works for small teams."}]
    per_chunk, st = gc.place_citations_on_chunks(doc, chunks)
    assert per_chunk == {} and st["ambiguous_in_chunk"] >= 1 and st["conflicts_dropped"] == 1, (per_chunk, st)
    # in a numeric paper a repeated "[1]" is still placed: the number names the reference, whatever the context
    doc = _doc([["Indicators are shared within hours as reported {{b0|[1]}} by the vendors.", "Feeds differ {{b1|[2]}} a lot."]], 2)
    per_chunk, st = gc.place_citations_on_chunks(doc, [{"chunk_id": "C1", "text": "Indicators are shared within hours as reported [1] by the vendors. " * 2}])
    assert [(c["text"], c["match"]) for c in per_chunk["C1"]] == [("1", "reference_number"), ("1", "reference_number")], per_chunk


# ---------------------------------------------------------------------------
# 8 evidence atoms with citations
# ---------------------------------------------------------------------------
def t_atoms() -> None:
    from phase2_build_evidence_atoms import atom_citations, build_atoms, load_chunk_citations  # noqa: PLC0415
    from phase2_build_semantic_windows import compute_record, load_config  # noqa: PLC0415
    from slr_models import EvidenceAtom, EvidenceAtomsRecord  # noqa: PLC0415

    cfg_path = HERE / "semantic_retrieval_config_v4.json"
    cfg = load_config(cfg_path)
    rec = next(r for r in read_jsonl(CHUNKS_OUT / "phase2_fulltext_chunks.jsonl") if r["record_id"] == RECORDS[0]["record_id"])
    sem_args = SimpleNamespace(query_profile="phase2", backend="local_tfidf", embedding_model="BAAI/bge-m3", encode_batch_size=8,
                               allow_dependency_fallback=True, raw_top_k=None, rerank_top_k=None, reranker_model="cross-encoder/ms-marco-MiniLM-L-12-v2",
                               rerank_batch_size=8, max_candidates_per_record=120, retrieval_config=str(cfg_path))
    output, _ = quiet(compute_record, rec, sem_args, cfg)
    atom_args = SimpleNamespace(min_atom_chars=80, max_atom_chars=650, max_atoms_per_window=4, max_atoms_per_record=140,
                                atom_quotas=cfg["ranking"]["atom_selection"]["quotas"],
                                chunk_citations=load_chunk_citations(CHUNKS_OUT / "phase2_fulltext_chunks.jsonl"))
    atoms = build_atoms(output, atom_args)
    cited = [a for a in atoms if a.get("citations")]
    assert cited, "no atom carries citations"
    for atom in cited:
        for c in atom["citations"]:
            assert atom["text"][c["start"]:c["end"]] == c["marker"], (atom["text"], c)
    EvidenceAtomsRecord.model_validate({"record_id": rec["record_id"], "title": rec["title"], "pdf_path": None, "atoms": atoms,
                                        "stats": {"record_id": rec["record_id"], "atoms": len(atoms), "source_candidate_windows": len(output["windows"]),
                                                  "source_semantic_windows": len(output["windows"]), "source_evidence_windows": len(output["windows"])}})
    bad = {**cited[0], "citations": [{**cited[0]["citations"][0], "start": 5, "end": 10_000}]}
    try:
        EvidenceAtom.model_validate(bad)
    except Exception:  # noqa: BLE001
        pass
    else:
        raise AssertionError("citation offsets outside the atom text must be rejected")
    assert atom_citations("not in chunk", "chunk text", [{"start": 0, "end": 5, "targets": ["b0"], "text": "chunk"}], {"b0": {}}) == []
    assert all(c.get("match") and c.get("reference_number") for a in cited for c in a["citations"]), cited[0]["citations"]
    classic_atoms = build_atoms(output, SimpleNamespace(**{**vars(atom_args), "chunk_citations": {}}))
    assert not any(a.get("citations") for a in classic_atoms)  # without the layer: atoms exactly as before
    # with the layer the atoms are the same, they only carry their citations
    assert [{k: v for k, v in a.items() if k != "citations"} for a in atoms] == classic_atoms


# ---------------------------------------------------------------------------
# 9 RQ1 origin resolution and definition families
# ---------------------------------------------------------------------------
def t_rq1_origin() -> None:
    import phase3_extract_rq1_definitions as rq1  # noqa: PLC0415

    text = "Threat data alone is not enough. Cyber threat intelligence (CTI) is evidence-based knowledge about existing or emerging threats [1]. Platforms share it [2,3]."
    i1, i2, i3 = text.index("[1]"), text.index("[2,"), text.index("3]")
    cites = [
        {"marker": "[1]", "ref_id": "b0", "start": i1, "end": i1 + 3, "author_year": "McMillan (2013)", "first_author_surname": "McMillan", "year": 2013,
         "title": "Definition: Threat Intelligence", "doi": None, "corpus_record_id": None},
        {"marker": "[2,", "ref_id": "b1", "start": i2, "end": i2 + 3, "author_year": "Wagner et al. (2016)", "first_author_surname": "Wagner", "year": 2016,
         "title": "MISP", "doi": "10.1145/2994539.2994542", "corpus_record_id": "00348_misp_the_design"},
        {"marker": "3]", "ref_id": "b2", "start": i3, "end": i3 + 2, "author_year": "Tounsi and Rais (2018)", "first_author_surname": "Tounsi", "year": 2018,
         "title": "A survey", "doi": None, "corpus_record_id": None},
    ]
    amap = {"A0001": {"atom_id": "A0001", "text": text, "citations": cites}}
    base = {"record_id": "R1", "doi": "10.1/r1", "packet_meta": {"evidence_atoms_by_id": amap}}

    def item(**kw: Any) -> dict[str, Any]:
        d = {"definition_text": "Cyber threat intelligence (CTI) is evidence-based knowledge about existing or emerging threats",
             "evidence_atom_ids": ["A0001"], "definition_provenance": "cited_source", "cited_source": "[1]",
             "origin_bib_key": None, "origin_doi": None, "origin_author_year": None}
        d.update(kw)
        return d

    d = item()
    rq1._resolve_origin(d, amap)
    assert d["origin_resolution_status"] == "resolved" and d["origin_ref_id"] == "b0" and d["origin_author_year"] == "McMillan (2013)"
    assert d["origin_model_values"]["cited_source"] == "[1]" and rq1._definition_family(d, base)[1] == "origin_reference_list_entry"
    d = item(cited_source="Wagner et al.", definition_text="Platforms share it")
    rq1._resolve_origin(d, amap)
    assert d["origin_ref_id"] == "b1" and d["origin_doi"] == "10.1145/2994539.2994542" and rq1._definition_family(d, base)[1] == "origin_doi", d
    d = item(cited_source="several works", definition_text="Platforms share it")
    rq1._resolve_origin(d, amap)
    assert d["origin_resolution_status"] == "ambiguous" and {c["ref_id"] for c in d["origin_candidates"]} == {"b1", "b2"}
    d = item(definition_provenance="current_paper_statement", cited_source=None)
    rq1._resolve_origin(d, amap)
    assert d["origin_resolution_status"] == "not_applicable_current_paper" and d["origin_review_flags"]
    # without GROBID citations nothing changes, and a bare reference number stays inside its paper
    d1, d2 = item(), item()
    rq1._resolve_origin(d1, {"A0001": {"text": text}})
    assert d1["origin_resolution_status"] == "no_citation_data" and "origin_model_values" not in d1
    f1 = rq1._definition_family(d1, {"record_id": "R1"})
    f2 = rq1._definition_family(d2, {"record_id": "R2"})
    assert f1[1] == "record_local_citation_marker" and f1[0] != f2[0]
    same_doi = [rq1._definition_family({"definition_provenance": "cited_source", "origin_doi": v}, base)[0]
                for v in ("10.1145/2994539.2994542", "https://doi.org/10.1145/2994539.2994542", "doi:10.1145/2994539.2994542")]
    assert len(set(same_doi)) == 1
    # numeric style: the model names "[12]", the definition sentence cites the range "[10-14]" (12 inside it)
    rng = "Training alone is not enough. Threat intelligence is evidence-based knowledge about threats [10–14]."
    k = rng.index("10–14")
    span = {"start": k, "end": k + 5, "marker": "10–14", "author_year": None, "first_author_surname": None, "year": None, "title": None, "doi": None, "corpus_record_id": None}
    range_cites = [{**span, "ref_id": "b9", "start": k, "end": k + 2, "marker": "10", "reference_number": 10, "match": "left_context"},
                   *[{**span, "ref_id": f"b{n - 1}", "reference_number": n, "match": "reference_number_range"} for n in (11, 12, 13)],
                   {**span, "ref_id": "b13", "start": k + 3, "end": k + 5, "marker": "14", "reference_number": 14, "match": "reference_number"}]
    range_cites[2]["title"] = "Twelfth reference"
    d = item(definition_text="Threat intelligence is evidence-based knowledge about threats", cited_source="[12]")
    rq1._resolve_origin(d, {"A0001": {"atom_id": "A0001", "text": rng, "citations": range_cites}})
    assert d["origin_resolution_status"] == "resolved" and d["origin_ref_id"] == "b11" and d["origin_title"] == "Twelfth reference", d
    assert d["origin_resolution_method"] == "definition_sentence_citation_named_by_model", d
    d = item(definition_text="Threat intelligence is evidence-based knowledge about threats", cited_source="[10–14]")
    rq1._resolve_origin(d, {"A0001": {"atom_id": "A0001", "text": rng, "citations": range_cites}})
    assert d["origin_resolution_status"] == "ambiguous" and len(d["origin_candidates"]) == 5, d  # a range names five sources
    # author-year citation in front of the definition: "et al. (2013)" is no sentence end
    ay = "Data is not enough. According to McMillan et al. (2013), threat intelligence is evidence-based knowledge about threats."
    j = ay.index("McMillan et al. (2013)")
    ay_cite = {**cites[0], "marker": "McMillan et al. (2013)", "start": j, "end": j + len("McMillan et al. (2013)")}
    d = item(definition_text="threat intelligence is evidence-based knowledge about threats", cited_source="McMillan et al. (2013)")
    rq1._resolve_origin(d, {"A0001": {"atom_id": "A0001", "text": ay, "citations": [ay_cite]}})
    assert d["origin_resolution_status"] == "resolved" and d["origin_resolution_method"] == "single_citation_in_definition_sentence", d


def t_rq1_postprocess() -> None:
    import phase3_extract_rq1_definitions as rq1  # noqa: PLC0415

    text = "Cyber threat intelligence (CTI) is evidence-based knowledge about existing or emerging threats that can be used to inform decisions [1]."
    i1 = text.index("[1]")
    amap = {"A0001": {"atom_id": "A0001", "text": text, "page": 1, "section_hint": "introduction",
                      "citations": [{"marker": "[1]", "ref_id": "b0", "start": i1, "end": i1 + 3, "author_year": "McMillan (2013)",
                                     "first_author_surname": "McMillan", "year": 2013, "title": "Definition: Threat Intelligence", "doi": None, "corpus_record_id": None}]}}
    base = {"record_id": "R1", "doi": "10.1/r1", "packet_meta": {"evidence_atoms_by_id": amap}}
    result = {"record_id": "R1", "definition_instances": [{
        "id": 1, "is_primary": True, "definition_text": text[:-5], "candidate_statement_type": "cti_definition",
        "definition_provenance": "cited_source", "cited_source": "[1]", "origin_bib_key": None, "origin_doi": None, "origin_author_year": None,
        "evidence_atom_ids": ["A0001"], "evidence_quote": text, "intelligence_meaning": {}, "cell_evidence": [], "other_notes": [],
        "source_reported_levels": [],
    }], "intelligence_lineage_instances": [], "boundary_concept_instances": []}
    out = rq1.postprocess(result, base)
    d = out["definition_instances"][0]
    assert d["definition_gate_pass"] and d["origin_resolution_status"] == "resolved" and d["family_match_method"] == "origin_reference_list_entry", d
    assert out["rq1_v4_audit"]["origins_resolved_from_citations"] == 1
    # a reviewer correction (MODIFY in the RQ1 review) survives the postprocess run after the review
    fixed = {"origin_resolution_status": rq1.REVIEWER_SET_ORIGIN, "origin_author_year": "Wagner et al. (2016)",
             "origin_doi": "10.1145/2994539.2994542", "origin_title": "MISP", "cited_source": "Wagner et al. (2016)"}
    again = rq1.postprocess({**out, "definition_instances": [{**d, **fixed}]}, base)
    d2 = again["definition_instances"][0]
    assert {k: d2.get(k) for k in fixed} == fixed and d2["family_match_method"] == "origin_doi", d2


def t_rq1_rc3_origins() -> None:
    """Codebook v4.0-rc3 with GROBID citations: a definition accepted through the paper's own
    abbreviation, a definition with a model-class conflict and a rejected candidate restored in the
    review (cell_evidence_add) all get the citation-based origin like any other definition."""
    import phase3_extract_rq1_definitions as rq1  # noqa: PLC0415
    from phase3_rq_common import document_cti_abbreviations  # noqa: PLC0415
    from slr_apply_review import _merge_cell_evidence  # noqa: PLC0415

    intro = "This paper studies actionable threat intelligence (TI) for security operation centres and how analysts use it in practice."
    text = "TI is evidence-based knowledge about existing or emerging threats that informs security decisions [1]."
    i1 = text.index("[1]")
    cite = {"marker": "[1]", "ref_id": "b0", "start": i1, "end": i1 + 3, "author_year": "McMillan (2013)", "first_author_surname": "McMillan",
            "year": 2013, "title": "Definition: Threat Intelligence", "doi": None, "corpus_record_id": None}
    amap = {"A0001": {"atom_id": "A0001", "text": intro, "page": 1, "section_hint": "introduction", "citations": []},
            "A0002": {"atom_id": "A0002", "text": text, "page": 2, "section_hint": "definition_concepts", "citations": [cite]}}
    abbreviations = document_cti_abbreviations({"record_id": "R1", "title": "A study of security operation centres"}, list(amap.values()))
    assert [(a["abbreviation"], a["expansion"], a["source"]) for a in abbreviations] == [("TI", "threat intelligence", "atom:A0001")], abbreviations
    base = {"record_id": "R1", "doi": "10.1/r1", "packet_meta": {"evidence_atoms_by_id": amap, "document_cti_abbreviations": abbreviations}}
    a10 = {"dimension": "A10_actionability", "value": "explicit", "support_status": "definition_stated", "evidence_atom_ids": ["A0002"]}

    def candidate(model_type: str = "cti_definition", *, with_a10: bool = True) -> dict[str, Any]:
        cells = [{"dimension": "A1_object", "value": "knowledge", "support_status": "definition_stated", "evidence_atom_ids": ["A0002"]}]
        return {"id": 1, "is_primary": True, "definition_text": text[:-5], "candidate_statement_type": model_type,
                "definition_provenance": "cited_source", "cited_source": "[1]", "origin_bib_key": None, "origin_doi": None, "origin_author_year": None,
                "evidence_atom_ids": ["A0002"], "evidence_quote": text, "A1_object": ["knowledge"], "A10_actionability": "explicit",
                "intelligence_meaning": {}, "cell_evidence": cells + ([a10] if with_a10 else []), "other_notes": [], "source_reported_levels": []}

    def run(item: dict[str, Any]) -> dict[str, Any]:
        return rq1.postprocess({"record_id": "R1", "definition_instances": [item], "intelligence_lineage_instances": [], "boundary_concept_instances": []}, base)

    out = run(candidate())
    d = out["definition_instances"][0]
    assert d["definition_explicitness"] == "explicit" and d["cti_abbreviation_resolution"][0]["abbreviation"] == "TI", d
    assert d["definition_text"] == text[:-5]  # the wording of the paper is kept
    assert d["origin_resolution_status"] == "resolved" and d["origin_ref_id"] == "b0" and d["family_match_method"] == "origin_reference_list_entry", d
    assert out["rq1_v4_audit"]["cti_abbreviations_resolved"] == 1 and out["rq1_v4_audit"]["origins_resolved_from_citations"] == 1
    # without the paper's own abbreviation on record "TI" is no CTI name
    plain = rq1.postprocess({"record_id": "R1", "definition_instances": [candidate()], "intelligence_lineage_instances": [], "boundary_concept_instances": []},
                            {**base, "packet_meta": {"evidence_atoms_by_id": {"A0002": amap["A0002"]}, "document_cti_abbreviations": []}})
    assert not plain["definition_instances"] and "no_explicit_cti_link" in plain["rejected_definition_candidates"][0]["rejection_reasons"], plain

    out = run(candidate("intelligence_definition_applied_to_cti"))
    d = out["definition_instances"][0]
    assert d["model_class_conflict"] == "intelligence_definition_applied_to_cti" and d["origin_resolution_status"] == "resolved", d

    out = run(candidate(with_a10=False))
    assert not out["definition_instances"] and out["rejected_definition_candidates"][0]["rejection_reasons"] == ["cell_provenance_invalid"], out
    assert "origin_resolution_status" not in out["rejected_definition_candidates"][0]["candidate"]
    reviewed = {**base, **out}
    stored = reviewed["rejected_definition_candidates"][0]["candidate"]
    _merge_cell_evidence(stored, [a10], "R1", "Rejected_Definitions")  # what MODIFY with cell_evidence_add does in slr_apply_review
    stored["reviewer_restored"] = True
    again = rq1.postprocess(reviewed, reviewed)  # the apply step re-validates with the full record as base
    assert not again["rejected_definition_candidates"] and len(again["definition_instances"]) == 1, again
    d = again["definition_instances"][0]
    assert d["origin_resolution_status"] == "resolved" and d["origin_ref_id"] == "b0" and d["reviewer_restored"], d


# ---------------------------------------------------------------------------
# 10 runner wiring, configuration, guides
# ---------------------------------------------------------------------------
def t_l7_pretest() -> None:
    import grobid_l7_pretest as pre  # noqa: PLC0415

    ids = WORK / "pretest_ids.txt"
    ids.write_text("\n".join(r["record_id"] for r in RECORDS) + "\n", encoding="utf-8")
    base = ["--ids-file", str(ids), "--master", str(INPUT), "--manual-pdf-map", str(MAP), "--pdf-dir", str(WORK / "pdfs")]
    code = quiet(pre.main, [*base, "--results-root", str(WORK / "pretest_colab"), "--mode", "colab"])
    assert code == 3 and (WORK / "pretest_colab" / "_grobid_pretest" / "_grobid_handoff" / "GROBID_UPLOAD.zip").exists(), code
    with fx.MockGrobid(tei_by_sha={SHA_A: TEI_A, SHA_B: TEI_B}, errors={SHA_C: "NO_BLOCKS"}) as mock:
        code = quiet(pre.main, [*base, "--results-root", str(WORK / "pretest"), "--mode", "service", "--grobid-url", mock.url])
    assert code == 0, code
    out = WORK / "pretest" / "_grobid_pretest"
    report = json.loads((out / "GROBID_L7_PRETEST_REPORT.json").read_text(encoding="utf-8"))
    m = report["metrics"]
    assert report["api_calls"] == 0 and report["status"] == "PASS", (report["status"], report["checks"])
    assert m["stage_status"] == {"tei_ready": 2, "grobid_error": 1} and m["classic_coverage_status"] == {"PASS": 3}, m
    assert m["citation_layer_status"] == {"ok": 2, "grobid_error:NO_BLOCKS": 1}, m
    assert m["callouts_on_chunks"] == m["tei_callouts_with_target"] > 0 and m["callouts_on_chunks_share"] == 1.0, m
    assert m["enrichment_actions"] == {"filled_missing": 1, "unchanged_bibliographic": 1, "kept_bibliographic": 1}, m
    # 00b replayed offline from an empty API cache: no network, nothing filled; 00b only looks at empty abstracts
    # (the placeholder of record C is not empty for 00b; 00d treats it as missing)
    assert m["api_abstracts_00b"] == {"not_filled": 1, "not_empty": 2}, m
    assert "ohne Abstract, 0 aus dem Cache gefüllt" in report["api_abstracts_00b_note"], report["api_abstracts_00b_note"]
    api_rep = json.loads((out / "api_abstracts" / "abstract_enrichment_report.json").read_text(encoding="utf-8"))
    assert api_rep["offline"] is True and not any(not k.startswith("cache_miss_offline") for k in api_rep["http_stats"]), api_rep["http_stats"]
    a = next(r for r in report["records"] if r["record_id"] == RECORDS[0]["record_id"])
    assert a["tei_sentences"] > 0 and a["tei_bibliography_entries"] == 3 and a["grobid_identity_status"] == "doi_match", a
    assert (WORK / "pretest" / "_grobid_cache" / SHA_A).is_dir()  # shared cache of the runner, reused by the L7 run
    with (out / "GROBID_L7_PRETEST_REPORT.csv").open(encoding="utf-8-sig", newline="") as fh:
        assert next(csv.reader(fh)) == pre.CSV_COLUMNS
    assert "GROBID-Vortest L7: PASS" in (out / "GROBID_L7_PRETEST_REPORT.md").read_text(encoding="utf-8")
    status, checks, _ = pre.verdict([{**a, "citation_layer_status": "grobid_missing"}])
    assert status == "CHECK" and any("Ohne Zitationsschicht" in c for c in checks), checks
    status, checks, _ = pre.verdict([{**a, "coverage_status": "REVIEW_REQUIRED", "classic_reason": "ocr_or_replace_bad_text_layer"}])
    assert status == "CHECK" and any("08b" in c and "ocr_or_replace_bad_text_layer" in c for c in checks), checks
    status, checks, _ = pre.verdict([{**a, "callouts_on_chunks_share": 0.5}])
    assert status == "CHECK" and any("Chunktext" in c for c in checks), checks


def t_compare_api_abstracts() -> None:
    """compare_l7_architectures: step 00b must give both runs the same Phase-1 input; differences are named."""
    import compare_l7_architectures as cmp  # noqa: PLC0415

    filled = {"status": "filled", "source": "ieee", "match": "doi"}
    base = [{"record_id": "r1", "abstract": "API text " * 20, "abstract_enrichment": filled},
            {"record_id": "r2", "abstract": "", "abstract_enrichment": {"status": "missing", "reason": "not_found_in_queried_sources"}},
            {"record_id": "r3", "abstract": "Own abstract " * 20}]
    report = {"missing_before": 2, "filled_total": 1, "filled_by_source": {"ieee": 1}, "keys_present": {"ieee_api_key": True}}
    runs = {}
    for lab, rows, keys in (("classic", base, True), ("grobid", base, True), ("other", [base[0], {**base[1], "abstract": "x" * 80,
                            "abstract_enrichment": {"status": "filled", "source": "s2_batch"}}, base[2]], False)):
        run = WORK / "cmp_api" / lab
        write_jsonl(run / cmp.STEP_FILES["api_abstracts"], rows)
        (run / cmp.API_ABSTRACT_REPORT).write_text(json.dumps({**report, "keys_present": {"ieee_api_key": keys}}), encoding="utf-8")
        runs[lab] = run
    same = cmp.api_abstract_summary({"classic": runs["classic"], "grobid": runs["grobid"]}, ["r1", "r2", "r3"])
    assert same["identical"] and same["keys_present_equal"] and "gleich: ja" in cmp.api_abstract_line(same), same
    diff = cmp.api_abstract_summary({"classic": runs["classic"], "grobid": runs["other"]}, ["r1", "r2", "r3"])
    line = cmp.api_abstract_line(diff)
    assert diff["records_differing"] == ["r2"] and not diff["identical"] and "NEIN (1 Records: r2)" in line and "andere API-Keys" in line, line
    rows = cmp.phase1_rows({"classic": runs["classic"], "grobid": runs["other"]}, ["r1", "r2"])
    assert [r["api_abstract_same"] for r in rows] == [True, False] and rows[1]["grobid_api_abstract_00b"] == "filled:s2_batch", rows
    none = cmp.api_abstract_summary({"classic": WORK / "cmp_api" / "missing", "grobid": runs["grobid"]}, ["r1"])
    assert not none["classic_step_present"] and "Schritt 00b nicht" in cmp.api_abstract_line(none)


def t_runner_wiring() -> None:
    for name in ("RUN_CTIpedia_30_ONECLICK_EX569.ps1", "RUN_CTIpedia_FULL_ONECLICK_EX569.ps1"):
        text = (HERE / name).read_text(encoding="ascii")  # Windows PowerShell 5.1: ASCII only
        for needle in ('"00b_abstract_enrichment"', '"00c_grobid_tei_phase1"', '"00d_document_abstract_enrichment"', '"00e_document_abstract_review"', '"07b_grobid_tei_phase2"',
                       '"--citation-layer","grobid"', "$CITATION_LAYER_ARGS", '"--fulltext-chunks-jsonl"', '"grobid_fulltext_selftest.py"',
                       '"--pdf-backend","auto"', "phase2_citation_layer_summary.json",
                       '"--context-field","abstract_source"', "phase1_enrich_abstracts_grobid.py", "grobid_stage.py"):
            assert needle in text, f"{name}: {needle} missing"
        assert f'$GROBID_IMAGE = "{gc.GROBID_DOCKER_IMAGE}"' in text and f'$GROBID_EXPECTED_VERSION = "{gc.GROBID_EXPECTED_VERSION}"' in text, name
        # main's API step 00b (PR #25) runs first; the document step reads its output; old step names are gone
        assert text.index('Invoke-PythonLogged -StepId "00b_abstract_enrichment"') < text.index('Invoke-GrobidStage -StepId "00c_grobid_tei_phase1"') \
            < text.index('Invoke-PythonLogged -StepId "00d_document_abstract_enrichment"'), name
        for old in ('"00b_grobid_tei_phase1"', '"00c_abstract_enrichment"', '"00d_abstract_enrichment_review"', "abstract_enrichment_reject_ids.txt",
                    "$PDF_BACKEND", "$GROBID_EXTRACTION_ARGS", "phase2_fulltext_architecture_summary.json"):
            assert old not in text, f"{name}: {old} still present"
    ignore = (HERE.parent / ".gitignore").read_text(encoding="utf-8")
    assert "_grobid_cache/" in ignore and "_grobid_handoff/" in ignore and "_grobid_pretest/" in ignore  # TEI, PDF copies, chunk texts never go to Git (L8)
    nb = json.loads((HERE.parent / "notebooks" / "CTIpedia_GROBID_Colab.ipynb").read_text(encoding="utf-8"))
    assert any("COLAB_RUN_GROBID.py" in "".join(c["source"]) for c in nb["cells"])


def t_review_guides() -> None:
    import review_guides  # noqa: PLC0415

    generic = "Read-only Pipelinefeld"
    for col in ("stats.citation_layer_status", "stats.grobid_callouts_on_chunks_share", "stats.grobid_identity_status", "citation_callouts", "enrichment_action",
                "enrichment_reason", "abstract_source", "citations", "origin_resolution_status", "stage_status", "document_identity_status"):
        assert generic not in review_guides.column_description(col), col
    for col in ("abstract_enrichment", "abstract_enrichment_document", "abstract_source_before"):
        assert generic not in review_guides.column_description(col), col
    for name in ("x/grobid_stage_report.xlsx", "x/document_abstract_report.xlsx", "x/rq1_definition_origins.xlsx"):
        assert review_guides.infer_file_role(name), name


def main() -> int:
    for name, fn in [
        ("params_fixed", t_params), ("versions", t_versions), ("parse_tei_full_paper", t_parse_tei),
        ("parse_tei_details", t_parse_tei_details), ("abstract_status", t_abstract_status), ("identity_check", t_identity),
        ("tei_cache", t_cache), ("colab_import_validation", t_import_validation), ("rest_client_mock", t_client),
        ("stage_service", t_stage_service), ("stage_colab_roundtrip", t_stage_colab_roundtrip),
        ("abstract_enrichment", t_enrichment), ("abstract_after_api_step", t_enrichment_after_api_step), ("abstract_checks", t_enrichment_checks),
        ("chunks_citation_layer_cli", t_chunks_cli), ("classic_path_unchanged", t_classic_unchanged), ("citation_layer_reasons", t_layer_reasons),
        ("citation_placement", t_citation_placement), ("atoms_with_citations", t_atoms), ("rq1_origin_resolution", t_rq1_origin), ("rq1_postprocess", t_rq1_postprocess), ("rq1_rc3_origins", t_rq1_rc3_origins),
        ("l7_pretest", t_l7_pretest), ("compare_api_abstracts", t_compare_api_abstracts), ("runner_wiring", t_runner_wiring),
        ("review_guides", t_review_guides),
    ]:
        check(name, fn)
    shutil.rmtree(WORK, ignore_errors=True)
    if FAILURES:
        print("GROBID SELFTEST: FAIL")
        for failure in FAILURES:
            print(" -", failure)
        return 1
    print(json.dumps({"status": "PASS", "grobid_core_version": gc.GROBID_CORE_VERSION, "params_hash": gc.params_hash(),
                      "tests": TESTS, "network": False, "api_calls": 0}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
