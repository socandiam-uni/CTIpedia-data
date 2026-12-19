#!/usr/bin/env python3
"""Selftest of the rc4 pipeline update package (pilot-24 review, 2026-10-27). Offline, no API.

Each test names the finding it guards (F = Codex review of the 24-paper GROBID run,
G = own review; see protocol/CTIpedia_Pilot24_Review_rc4.md).
"""
from __future__ import annotations

import json
import sys
import tempfile
import traceback
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

TESTS: list[str] = []
FAILURES: list[str] = []


def check(name: str, fn) -> None:
    try:
        fn()
        TESTS.append(name)
    except Exception:  # noqa: BLE001
        FAILURES.append(name)
        traceback.print_exc()


def chunk_args(**kw):
    base = dict(target_chunk_chars=950, max_chunk_chars=1250, overlap_sentences=1, min_chunk_chars=120,
                include_first_pages=4, include_last_pages=2, min_page_coverage=0.95)
    base.update(kw)
    return SimpleNamespace(**base)


BODY = ("Threat intelligence platforms collect indicators from many sources and enrich them before analysts "
        "decide which of them are shared with partner organisations in the community. ")


# ---------------------------------------------------------------------------------------------
# Extraction and chunking (F1, F2, F3, F18, G4, duplicate tail chunks, short segments)
# ---------------------------------------------------------------------------------------------
def test_text_sanitizer():
    from slr_core import replace_garbled_formula_tokens, sanitize_extracted_text
    out = sanitize_extracted_text("Let ܧ ൌ ሼ݁ଵ, ݁ଶ, … , ݁௡ሽ be the expert group. The re\ufb01nement (ܧ) is used.")
    assert "\ufb01" not in out and "refinement" in out, out          # F18 ligature
    assert "[formula]" in out and "ܧ" not in out, out               # F3 garbled formula glyphs
    assert "be the expert group" in out
    arabic = "Arabic text مرحبا بالعالم stays"
    assert sanitize_extracted_text(arabic) == arabic                 # real script text is kept
    assert replace_garbled_formula_tokens("plain ASCII text") == ("plain ASCII text", 0)


def test_text_layer_paths_not_cipher():
    from slr_core import _text_sanity_metrics
    words = ("analysts share indicators with partners and the platform stores them for later use "
             "in detection rules and reports ") * 220
    keys = (" HKEY_LOCAL_MACHINE\\SOFTWARE\\MICROSOFT\\WINDOWS\\CURRENTVERSION\\RUN "
            " C:\\WINDOWS\\SYSTEM32\\DRIVERS\\ETC\\HOSTS  %APPDATA%\\MICROSOFT\\WINDOWS\\STARTUP ") * 3
    m = _text_sanity_metrics(words + keys, pages_count=8)
    assert "suspected_encoded_glyph_runs" not in (m.get("sanity_flags") or []), m   # G4
    assert int(m.get("path_or_registry_runs_ignored") or 0) >= 1, m


def test_headings():
    from phase2_build_fulltext_chunks import (classify_heading, classify_heading_line, classify_structural_heading,
                                              collapse_letter_spacing)
    assert collapse_letter_spacing("R E F E R E N C E S") == "REFERENCES"
    assert collapse_letter_spacing("R E L A T E D  W O R K") == "RELATED WORK"
    assert collapse_letter_spacing("c o m p u t e r s & s e c u r i t y 7 2 ( 2 0 1 8 )").startswith("c o m")
    assert classify_heading("R E F E R E N C E S") == "references"                     # F2 (06628)
    assert classify_heading("a b s t r a c t") == "abstract"
    assert classify_heading("I. INTRODUCTION") == "introduction"                      # IEEE Roman numbering
    assert classify_heading("IV. RESULTS") == "results"
    assert classify_heading("sharing") is None and classify_heading("model") is None  # wrapped words
    assert classify_heading_line("Summary: We note that the platforms benefit") == ("conclusion", True)
    assert classify_structural_heading("APPENDIX") == "appendix"
    assert classify_structural_heading("APPENDIX - GROUP COMPARISON TESTS") == "appendix"
    assert classify_structural_heading("Appendix B: Interview guide") == "appendix"
    assert classify_structural_heading("Appendix. The defensive perspective of a “Kill") == "appendix"
    assert classify_structural_heading("Appendix C has the list of questions we used") is None
    assert classify_structural_heading("Appendix A, we detail our selection of parameters") is None
    assert classify_structural_heading("ACKNOWLEDGMENTS") == "back_matter"
    assert classify_structural_heading("CRediT authorship contribution statement") == "back_matter"


def test_reference_detection_windows():
    from phase2_build_fulltext_chunks import _looks_like_reference_section
    # 01034: one-word lines after the heading (the old 17-line window saw one entry)
    lines = ["REFERENCES", "[1] R.", "Bourgue,", "J.", "Budd,", "J.", "Homola,", "M.", "Wlasenko,", "and",
             "D. Kulawik, “Detect , SHARE , Protect Solutions for Improving", "Threat", "Data", "Exchange", "among",
             "CERTs,”", "European", "Network", "and", "Information Security Agency (ENISA), no. October, p. 51, 2013.",
             "[2] ENISA, “Exploring the opportunities and limitations o current Threat"]
    assert _looks_like_reference_section(lines, 0, 6, 6, "unknown")
    # 03938: "1." numbering, author-year
    lines = ["References", " 1. J. Teuton et al., “Linebacker: Bio-Inspired Data Reduction toward",
             "Real Time Network Traffic Analysis,” Proc. 6th Int’l Symp. Resilient", "Control Systems (ISRCS), 2013,",
             "pp. 170–174.", " 2. D. Carasso, Exploring Splunk, CITO", "Research, 2012."]
    assert _looks_like_reference_section(lines, 0, 3, 3, "unknown")
    # table column "References" (06628 p4) stays body
    lines = ["TI sub-domains", "Depends on", "References", "Formal, Informal", "the gathering method",
             "(Ahrend et al., 2016)", "Strategic, Operational", "the analysis form used to produce intelligence"]
    assert not _looks_like_reference_section(lines, 2, 4, 22, "definition_concepts")


def test_appendix_after_references_and_back_matter():
    from phase2_build_fulltext_chunks import build_chunks
    refs = "\n".join(f"[{i}] A. Author, B. Author, “Title {i},” in Proc. IEEE Conf., 2020, pp. {i}–{i+5}." for i in range(1, 12))
    pages = [{"page": p, "text": "\n".join([BODY] * 6)} for p in range(1, 9)]
    pages[7]["text"] = BODY * 3 + "\nACKNOWLEDGMENTS\nWe thank the CIRCL team for their support and the reviewers for comments.\nREFERENCES\n" + refs
    pages.append({"page": 9, "text": refs})
    pages.append({"page": 10, "text": "APPENDIX A - INTERVIEW GUIDE\n" + "\n".join(["Question one asks the analysts how threat intelligence feeds are evaluated before they are shared with partners."] * 5)})
    chunks, stats = build_chunks({"record_id": "T"}, pages, chunk_args())
    assert stats["reference_start_page"] == 8, stats
    assert stats["appendix_pages"] == [10] and stats["appendix_chunks"] >= 1, stats      # F1
    assert stats["coverage_status"] == "PASS" and stats["page_coverage_ratio"] == 1.0, stats
    text = " ".join(c["text"] for c in chunks)
    assert "CIRCL team" not in text and "Title 3" not in text                              # back matter, references
    assert any(c["section_hint"] == "appendix" for c in chunks)
    # coverage counts appendix pages: an appendix page without chunks fails coverage
    pages2 = pages[:-1] + [{"page": 10, "text": "APPENDIX\n" + "\n".join(["Short line."] * 3) + "\n" + BODY * 2}]
    _, st2 = build_chunks({"record_id": "T"}, pages2, chunk_args())
    assert 10 in st2["appendix_pages"], st2


def test_reference_heading_at_page_foot():
    from phase2_build_fulltext_chunks import build_chunks
    refs = "\n".join(f"Author{i} JM, Other K. Paper number {i} on threat sharing, in: Proceedings of Conf., IEEE, pp. 1–10; 201{i % 10}." for i in range(1, 15))
    pages = [{"page": p, "text": BODY * 6} for p in range(1, 10)]
    pages.append({"page": 10, "text": BODY * 4 + "\nR E F E R E N C E S\nAuthor0 JM, Jirotka M. On the practices of analysts, in: Cyber Situational Awareness, IEEE, pp. 1–10; 2016."})
    pages.append({"page": 11, "text": refs})
    pages.append({"page": 12, "text": refs + "\nWiem Author is a cyber security scientist and R&D professional."})
    chunks, stats = build_chunks({"record_id": "T"}, pages, chunk_args())
    assert stats["reference_start_page"] == 10, stats                                     # F2 (06628)
    assert not [c for c in chunks if c["page"] >= 11], [c["page"] for c in chunks]


REFS_IEEE = "\n".join(f"[{i}] A. Author, B. Author, “Title {i},” in Proc. IEEE Conf., 2020, pp. {i}–{i+5}." for i in range(1, 14))


def _all_text(chunks):
    return " ".join(c["text"] for c in chunks)


def test_v4_table_column_references_is_no_reference_list():
    """05107 / 06101 (full run 08b): the column "References" of a review table started the reference
    state on page 4 of 23; every later page was dropped while page coverage stayed PASS."""
    from phase2_build_fulltext_chunks import build_chunks
    pages = [{"page": p, "text": BODY * 6} for p in range(1, 4)]
    pages.append({"page": 4, "text": BODY * 3 + "\nTable 1. Descriptions, Strengths, and Weaknesses of mHealth Embedded Systems.\n"
                  "System components\nDescription\nStrengths\nWeaknesses\nReferences\nSensors\nCollect health-related data (e.g.,\n"
                  "heart rate, BP, temperature, glucose).\nReal-time monitoring\nsupports individualized care\nAccuracy may vary; sensor\n"
                  "drift\n[15-16],\nMicrocontrollers/\nProcessors\nProcess and manage sensor data;\nenable real-time decision-making.\n"
                  "Energy efficient; suitable\nfor real-time processing\nLimited computational\npower\n[17]\nCommunication Modules\n"
                  "For remote access and monitoring,\ndata can be transmitted via\nBluetooth, Wi-Fi, or 4G/5G.\n[18]"})
    pages.append({"page": 5, "text": "Table 1 (continued)\nReferences\nAuthor\nTechnology\nParameter evaluated\n[9]\nFranco et al.\n(2021)\n"
                  "Honeypot type\nTaxonomy and in-depth analysis of current honeypots\n" + BODY * 4})
    pages += [{"page": p, "text": f"Section {p} body. " + BODY * 6} for p in range(6, 9)]
    pages.append({"page": 9, "text": BODY * 2 + "\nREFERENCES\n" + REFS_IEEE})
    pages.append({"page": 10, "text": REFS_IEEE})
    chunks, stats = build_chunks({"record_id": "T"}, pages, chunk_args())
    text = _all_text(chunks)
    assert stats["reference_start_page"] == 9, stats
    assert all(f"Section {p} body." in text for p in range(6, 9)), sorted({c["page"] for c in chunks})
    assert "Communication Modules" in text and "Franco et al." in text, "table text lost"
    assert "Title 3" not in text and not [c for c in chunks if c["page"] == 10]


def test_v4_reference_list_with_one_word_lines_stays_out():
    """00083 (regression of the first v4 draft): a bibliography whose first entry breaks into one-word
    lines ("[1] Verizon." / "State" / "of") is no table header row."""
    from phase2_build_fulltext_chunks import build_chunks
    pages = [{"page": p, "text": BODY * 6} for p in range(1, 4)]
    pages.append({"page": 4, "text": BODY * 2 + "\nREFERENCES\n[1] Verizon.\nState\nof\nthe\nMarket:\nEnterprise\nCloud.\n"
                  "http://www.verizonenterprise.com/resources/reports/rp_state-of-the-market.pdf, 2017.\n" + REFS_IEEE})
    chunks, stats = build_chunks({"record_id": "T"}, pages, chunk_args())
    assert stats["reference_start_page"] == 4, stats
    assert "Verizon" not in _all_text(chunks) and "Title 3" not in _all_text(chunks)


def test_v4_chapter_bibliographies_of_a_dissertation():
    """00862 / 01008: a dissertation with a bibliography after every chapter lost all later chapters."""
    from phase2_build_fulltext_chunks import build_chunks
    refs_apa = "\n".join(f"Author{i}, J., & Other, K. (201{i % 10}). Paper {i} on threat sharing. Journal of Security, {i}(2), 1–20. https://doi.org/10.1/{i}" for i in range(1, 14))
    pages = [{"page": 1, "text": "CHAPTER 1\nINTRODUCTION\n" + BODY * 6}]
    pages.append({"page": 2, "text": BODY * 2 + "\nReferences\n" + refs_apa})
    pages.append({"page": 3, "text": "CHAPTER 2\nThe sharing study\n" + "Chapter two text. " + BODY * 6})
    pages.append({"page": 4, "text": "Chapter two continues. " + BODY * 3 + "\nREFERENCES\n" + refs_apa})
    pages.append({"page": 5, "text": refs_apa})
    pages.append({"page": 6, "text": "Chapter three text without a heading on top. " + BODY * 6})
    pages.append({"page": 7, "text": "4. Conclusion\n" + "Chapter four text. " + BODY * 5})
    chunks, stats = build_chunks({"record_id": "T"}, pages, chunk_args())
    text = _all_text(chunks)
    for marker in ("Chapter two text.", "Chapter two continues.", "Chapter three text", "Chapter four text."):
        assert marker in text, (marker, sorted({c["page"] for c in chunks}))
    assert "Paper 3 on threat sharing" not in text, "bibliography leaked into the chunks"
    assert {3, 6} & set(stats.get("reference_state_exits") or []), stats.get("reference_state_exits")
    assert stats["coverage_status"] == "PASS", stats


def test_v4_appendix_after_references_without_the_word_appendix():
    """00319 (ACM): the appendix "A ..." after the references was lost; author notes after the
    references stay out (06628, test_reference_heading_at_page_foot)."""
    from phase2_build_fulltext_chunks import build_chunks
    pages = [{"page": p, "text": BODY * 6} for p in range(1, 7)]
    pages.append({"page": 7, "text": BODY * 2 + "\nREFERENCES\n" + REFS_IEEE})
    pages.append({"page": 8, "text": "A ADDITIONAL MEASUREMENTS\nWe previously noted that the scanners concentrate on few subnets. " + BODY * 5})
    chunks, stats = build_chunks({"record_id": "T"}, pages, chunk_args())
    assert "We previously noted that the scanners" in _all_text(chunks), sorted({c["page"] for c in chunks})
    assert stats.get("reference_state_exits") == [8] and stats["reference_start_page"] == 7, stats
    # the new stats fields pass the step-08 schema (StrictBaseModel, extra=forbid; lesson of PR #93)
    from slr_models import MODEL_REGISTRY
    for i, c in enumerate(chunks):
        c.setdefault("chunk_id", f"C{i + 1:05d}")
    MODEL_REGISTRY["fulltext_chunks_record"].model_validate({"record_id": "T", "title": "T", "pdf_path": "x.pdf", "chunks": chunks, "stats": stats})


def test_v4_biographies_and_peer_review_after_references_stay_out():
    """Regression run of the v4 draft (462 records): IEEE author biographies (04086, 02305), licence notes
    (05075) and open peer-review reports (01268, Open Research Europe) after the reference list are no
    body text of the paper and must not end the reference state."""
    from phase2_build_fulltext_chunks import build_chunks
    bios = ("Jinwen Liang (Member, IEEE) received the B.S. and Ph.D. degrees from Hunan University, Changsha, China, in 2015 and 2021. "
            "He is currently a postdoctoral fellow with the Department of Computing. His research interests include applied cryptography "
            "and secure data sharing for the internet of things and the protection of threat intelligence platforms. ") * 3
    review = ("Open Peer Review\nCurrent Peer Review Status: Version 3\nReviewer Report 05 November 2025\n"
              "The authors present an ontology of hybrid threats. The revisions reflect a marked improvement in clarity and structure, "
              "and the manuscript now explains the knowledge representation choices and the evaluation of the competency questions. ") * 3
    # 07648: a list of web sources continues the references on the next page ("CISA (2025) ... Available online at")
    web = "\n".join(f"{i}) CISA (2025). Partnerships and Collaboration part {i}. Available online at: https://www.cisa.gov/topics/partnerships-{i}"
                    for i in range(1, 16))
    pages = [{"page": p, "text": BODY * 6} for p in range(1, 7)]
    pages.append({"page": 7, "text": BODY * 2 + "\nREFERENCES\n" + REFS_IEEE})
    pages.append({"page": 8, "text": web})
    pages.append({"page": 9, "text": bios})
    pages.append({"page": 10, "text": review})
    # the authors' response on the next page carries none of the markers (01268 p. 31)
    pages.append({"page": 11, "text": "Key technical decisions, including knowledge representation language selection and validation "
                  "architecture, are now explained by comparing our approach with existing ontologies. " + BODY * 5})
    chunks, stats = build_chunks({"record_id": "T"}, pages, chunk_args())
    text = _all_text(chunks)
    assert "received the B.S." not in text and "Reviewer Report" not in text, sorted({c["page"] for c in chunks})
    assert "Partnerships and Collaboration" not in text, "web-source list after the references leaked"
    assert "Key technical decisions" not in text, "author response to the peer review leaked"
    assert not stats.get("reference_state_exits"), stats.get("reference_state_exits")


def test_v4_back_matter_words_in_tables_and_running_text():
    """06614 / 00866: the column "Authors" of a table, 07149 / 05517: a wrapped "funding" in running text
    started the back-matter state late in the paper; real back matter stays out."""
    from phase2_build_fulltext_chunks import build_chunks
    pages = [{"page": p, "text": BODY * 6} for p in range(1, 7)]
    pages.append({"page": 7, "text": BODY * 3 + "\nTable 4 (continued)\nAuthors\nYear\nType of Study\nDocument\n"
                  "Ogundokun R.O.; Awotunde J.B.\nExperiment\nMachine learning techniques for intrusion detection vary in accuracy across datasets.\n" + BODY * 2})
    pages.append({"page": 8, "text": "Organizations with direct board-level engagement in cybersecurity budgeting face a lack of\n"
                  "funding\nfor threat intelligence programmes, which slows the adoption of sharing platforms. " + BODY * 4})
    pages.append({"page": 9, "text": BODY * 3 + "\nthe other column of an OCR'd page ends here in the middle of a sentence and the\nACKNOWLEDGMENTS\n"
                  "This material is based upon work supported by DARPA; we thank the CIRCL team for their support.\nAuthors\n"
                  "John Doe received the B.Sc. degree in computer science from Example University in 2010 and is now a professor at Other University.\n"
                  "REFERENCES\n" + REFS_IEEE})
    chunks, stats = build_chunks({"record_id": "T"}, pages, chunk_args())
    text = _all_text(chunks)
    assert "Machine learning techniques for intrusion detection" in text, "table under 'Authors' lost"
    assert "for threat intelligence programmes" in text, "text after a wrapped 'funding' lost"
    assert "CIRCL team" not in text and "received the B.Sc." not in text and "DARPA" not in text, "real back matter leaked"
    assert stats["reference_start_page"] == 9, stats


def test_v4_bibliography_page_without_heading_in_a_book():
    """01852 / 02102 (regression of v4 on books): a chapter bibliography continues on a page without a heading,
    one entry per paragraph and each entry below the 200-character floor of the chunk filter; the page starts
    the reference state, the next chapter page ends it."""
    from phase2_build_fulltext_chunks import build_chunks
    entries = "\n\n".join(f"Abraham{i}, A., C. Grosan, and C. Martin-Vide. Evolutionary design of intrusion detection programs {i}. "
                          f"In: International Journal of Network Security {i} (3) (200{i % 10}a): 1-{i}." for i in range(1, 16))
    pages = [{"page": p, "text": f"Chapter text {p}. " + BODY * 6} for p in range(1, 7)]
    pages.append({"page": 7, "text": entries})
    pages.append({"page": 8, "text": "CHAPTER 4\nAnomaly detection\nChapter four starts here. " + BODY * 6})
    chunks, stats = build_chunks({"record_id": "T"}, pages, chunk_args())
    text = _all_text(chunks)
    assert "Evolutionary design of intrusion detection programs" not in text, "heading-less bibliography leaked"
    assert "Chapter four starts here." in text and "Chapter text 6." in text, sorted({c["page"] for c in chunks})
    assert stats.get("reference_state_entries") == [7] and stats.get("reference_state_exits") == [8], stats


def test_v4_back_matter_left_at_a_body_page():
    """07244: a "Data Availability" heading in the last 40 % before further chapter text; the next page
    without back-matter wording ends the state."""
    from phase2_build_fulltext_chunks import build_chunks
    pages = [{"page": p, "text": BODY * 6} for p in range(1, 8)]
    pages.append({"page": 8, "text": BODY * 3 + "\nData Availability\nThe data used in this chapter are available from the authors on request.\n"})
    pages.append({"page": 9, "text": "The landscape of adversarial machine learning in cyber security offers an opportunity. " + BODY * 5})
    pages.append({"page": 10, "text": BODY * 2 + "\nREFERENCES\n" + REFS_IEEE})
    chunks, stats = build_chunks({"record_id": "T"}, pages, chunk_args())
    text = _all_text(chunks)
    assert "The landscape of adversarial machine learning" in text and stats.get("back_matter_exits") == [9], stats
    assert "available from the authors on request" not in text


def test_no_duplicate_tail_chunks_and_short_segments_kept():
    from phase2_build_fulltext_chunks import build_chunks, chunk_segment
    text = " ".join(f"Sentence number {i} explains how analysts validate and share indicators with partners." for i in range(1, 30))
    chunks = chunk_segment(text, target_chars=950, max_chars=1250, overlap_sentences=1, min_chars=120)
    assert all(b not in a for a, b in zip(chunks, chunks[1:])), "tail chunk repeats the previous chunk"
    # a paragraph continued at the top of the next page (shorter than one chunk) is kept
    pages = [{"page": 1, "text": "I. INTRODUCTION\n" + BODY * 5 + "Finally, section VI concludes our work and provides an"},
             {"page": 2, "text": "outlook for future research.\nII. RELATED WORK\n" + BODY * 5}]
    chunks, stats = build_chunks({"record_id": "T"}, pages, chunk_args())
    assert "outlook for future research" in " ".join(c["text"] for c in chunks)
    assert {c["section_hint"] for c in chunks} == {"introduction", "related_work"}, {c["section_hint"] for c in chunks}


def test_inline_summary_label_keeps_text_and_section():
    from phase2_build_fulltext_chunks import build_chunks
    pages = [{"page": 1, "text": "3. Sharing approaches\n" + BODY * 4 + "\nSummary: We note that collaboration in sharing communities improves the timeliness of indicators.\n" + BODY * 3}]
    chunks, _ = build_chunks({"record_id": "T"}, pages, chunk_args())
    text = " ".join(c["text"] for c in chunks)
    assert "Summary: We note that collaboration" in text
    assert "conclusion" not in {c["section_hint"] for c in chunks}


def test_fulltext_auto_decisions():
    from phase2_build_fulltext_chunks import fulltext_auto_decision
    ok = {"chunks": [{"chunk_id": "C00001"}], "stats": {"coverage_status": "PASS"}}
    assert fulltext_auto_decision(ok)[0] is True
    ident = {"chunks": [{"chunk_id": "C00001"}], "stats": {"coverage_status": "PASS", "identity_review_required": True,
                                                            "identity_review_reason": "GROBID header DOI '10.1/x' differs"}}
    keep, reason, extra = fulltext_auto_decision(ident)                                    # G1
    assert keep is False and extra.get("human_reason") and "ACCEPT" in reason and "REMAP_PDF" in reason
    low = {"chunks": [{"chunk_id": "C00001"}], "stats": {"coverage_status": "REVIEW_REQUIRED", "page_coverage_ratio": 0.9, "pages_without_chunks": [7]}}
    assert fulltext_auto_decision(low)[2] == {"repair_action": "PROCESS_STANDARD"}         # G2
    ocr = {"chunks": [], "stats": {}, "extraction_error": "ocr_or_replace_bad_text_layer"}
    assert fulltext_auto_decision(ocr)[2] == {"repair_action": "OCR_RETRY"}
    missing = {"chunks": [], "stats": {}, "extraction_error": "missing_pdf"}
    assert fulltext_auto_decision(missing)[2].get("human_reason") == "missing_pdf"


def test_fill_auto_writes_repair_action_and_apply_accepts():
    """G1/G2: [A] writes the rescue action with REEXTRACT; a person can ACCEPT a DOI-mismatch record."""
    from openpyxl import load_workbook
    from phase2_build_fulltext_chunks import fulltext_auto_decision
    from slr_review import write_review_bundle
    import subprocess
    rows = []
    for rid, st, err in [("R_OK", {"coverage_status": "PASS"}, None),
                         ("R_LOW", {"coverage_status": "REVIEW_REQUIRED", "page_coverage_ratio": 0.9, "pages_without_chunks": [3]}, None),
                         ("R_DOI", {"coverage_status": "PASS", "identity_review_required": True, "identity_review_reason": "DOI differs"}, None)]:
        rows.append({"record_id": rid, "title": rid, "chunks": [{"chunk_id": "C00001"}], "stats": st, "extraction_error": err})
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        src = tmp / "in.jsonl"
        src.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
        xlsx, _ = write_review_bundle(rows, tmp, step_id="phase2_fulltext_chunks", next_step="x",
                                      auto_decision=fulltext_auto_decision, context_fields=["stats.coverage_status"])
        subprocess.run([sys.executable, str(ROOT / "fill_pending_review_with_auto.py"), "--review-file", str(xlsx), "--reviewer-name", "T"],
                       check=True, capture_output=True)
        wb = load_workbook(xlsx)
        ws = wb["review_decisions"]
        h = {str(ws.cell(1, c).value): c for c in range(1, ws.max_column + 1)}
        by = {ws.cell(r, h["record_id"]).value: r for r in range(2, ws.max_row + 1)}
        assert ws.cell(by["R_LOW"], h["reviewer_action"]).value == "REEXTRACT"
        assert ws.cell(by["R_LOW"], h["review_repair_action"]).value == "PROCESS_STANDARD"
        assert str(ws.cell(by["R_DOI"], h["reviewer_action"]).value or "PENDING") == "PENDING"   # left to a person
        ws.cell(by["R_DOI"], h["reviewer_action"], "ACCEPT")
        ws.cell(by["R_DOI"], h["reviewer_reason"], "PDF checked: DOI in the PDF header is the preprint DOI")
        ws.cell(by["R_DOI"], h["reviewer_name"], "Tester")
        wb.save(xlsx)
        res = subprocess.run([sys.executable, str(ROOT / "slr_apply_review.py"), "--input-jsonl", str(src), "--review-file", str(xlsx),
                              "--step-id", "phase2_fulltext_chunks", "--require-all-reviewed", "-o", str(tmp / "out")],
                             capture_output=True, text=True)
        assert res.returncode == 0, res.stderr[-2000:]
        reviewed = [json.loads(x) for x in (tmp / "out" / "in_REVIEWED.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
        low = next(r for r in reviewed if r["record_id"] == "R_LOW")
        assert low["rescue_decision"]["action"] == "PROCESS_STANDARD"


# --- Phase 2: semantic retrieval, atoms, gate -------------------------------------------------

def test_robust_sigmoid_spreads_scores():
    """F-semantic saturation (22 warnings in the pilot): robust_sigmoid keeps the order and maps
    p10/p90 of one call to about 0.1/0.9 instead of 0/1."""
    from phase2_build_semantic_windows import _reranker_transform
    raw = [-9.0, -7.5, -6.0, -4.0, -2.0, 0.5, 2.0, 4.0, 6.5, 8.0, 9.5]
    out, mode, stats = _reranker_transform(raw, {"score_transform": "robust_sigmoid"})
    assert mode == "robust_sigmoid"
    assert sorted(range(len(raw)), key=lambda i: out[i]) == list(range(len(raw)))      # order kept
    assert 0.05 < stats["prob_p10"] < 0.2 and 0.8 < stats["prob_p90"] < 0.95, stats
    assert stats["saturation_warning"] is False
    _, _, plain = _reranker_transform(raw, {"score_transform": "sigmoid"})
    assert plain["saturation_fraction"] > stats["saturation_fraction"]


def test_atoms_split_at_word_boundaries_nothing_dropped():
    """31 atoms of the pilot ended mid-word and the rest of the sentence was lost (00030 A0030)."""
    from phase2_build_evidence_atoms import sentence_chunks
    words = [f"word{i:03d}" for i in range(260)]
    long_sentence = " ".join(words) + "."
    text = "Short opening sentence about threat intelligence sharing. " + long_sentence + " Closing remark on CTI."
    pieces = sentence_chunks(text, min_chars=90, max_chars=650)
    assert all(len(p) <= 650 + 90 for p in pieces)
    joined = " ".join(pieces).split()
    for w in words:
        assert w in joined or w + "." in joined, w                                          # nothing dropped
    for p in pieces:
        last = p.split()[-1].rstrip(".,;:")
        assert last.startswith("word") is False or last in words, p[-30:]                  # no cut word


def test_multilabel_quota_selection():
    """An atom with cti_context and rq1 labels serves the rq1 quota (pilot: 37 of 2,390 atoms reached rq1)."""
    from phase2_build_evidence_atoms import select_balanced
    cands = []
    for i in range(12):
        cands.append({"source_window_id": f"W{i}", "text": f"t{i}", "_score": 1.0 - i / 100, "_doc_order": i,
                      "_groups": ["rq1", "support"] if i % 3 == 0 else ["support"]})
    sel = select_balanced(cands, 6, {"rq1": 4, "rq2": 0, "rq3": 0, "audit": 0, "support": 2})
    rq1 = [x for x in sel if "rq1" in x["_groups"]]
    assert len(rq1) == 4, [x["source_window_id"] for x in sel]
    assert [x["_doc_order"] for x in sel] == sorted(x["_doc_order"] for x in sel)


def test_reference_number_gap_fill():
    """00964: GROBID gave [1] and [2] no number; the unnumbered run fits the gap exactly."""
    from phase2_build_evidence_atoms import reference_numbers_by_position
    bib = {"b0": {}, "b1": {}, "b2": {"reference_number": 3}, "b3": {"reference_number": 4},
           "b4": {}, "b5": {"reference_number": 7}}
    m = reference_numbers_by_position(bib)
    assert m[1] == "b0" and m[2] == "b1" and m[3] == "b2"
    assert 5 not in m and 6 not in m                                                        # one entry for two numbers: no guess


def test_phase2_review_flags():
    """S4 conflicts block, typology-only A1 atoms and cross-group citations only inform."""
    from slr_review import phase2_review_flags
    amap = {"A0001": {"atom_id": "A0001", "text": "CTI can be described at strategic, operational and tactical levels."}}
    row = {"title": "A Systematic Literature Review of Threat Intelligence Sharing", "abstract": "",
           "routing": {"analytic_routes": ["A1", "B"]}, "phase2_packet": {"evidence_atoms_by_id": amap},
           "fulltext_gate": {"S4_secondary_study": False, "evidence_support": {"rq1_atom_ids": ["A0001"]},
                             "cross_group_citations": [{"atom_id": "A0001"}]}}
    flags, blocking = phase2_review_flags(row)
    assert "S4_signal_conflict" in blocking
    assert any(f.startswith("A1_without_definitional_statement") for f in flags)
    assert "A1_without_definitional_statement" not in blocking
    assert any(f.startswith("cross_group_citations") for f in flags)
    row2 = {"title": "Threat intelligence platforms in practice", "routing": {"analytic_routes": ["A2"]},
            "phase2_packet": {"evidence_atoms_by_id": {"A0002": {"atom_id": "A0002", "text": "Indicators are pushed to the firewall."}}},
            "fulltext_gate": {"S4_secondary_study": False, "rq2_feedback_signal": True, "evidence_support": {"rq2_feedback_atom_ids": ["A0002"]},
                              "rq2_gate_level": "learning_loop_A2"}}
    _, blocking2 = phase2_review_flags(row2)
    assert blocking2 == ["feedback_signal_unsupported"], blocking2


# --- Phase 3 ------------------------------------------------------------------------------------

def _rel(src, kind, tgt, st="unspecified", tt="unspecified"):
    return {"source": src, "relation": kind, "target": tgt, "source_type": st, "target_type": tt, "evidence_atom_ids": ["A0001"]}


def test_rq2_integrated_pathway_on_directed_flow():
    """F27: shared node names in any direction were enough for an integrated pathway."""
    from phase3_extract_rq2_process_instances import _verify_integrated_pathway, _verify_learning_loop, _feedback_status, normalize_relation
    good = {"process_relations": [_rel("analyst", "produces", "report", "actor", "artifact"),
                                  _rel("report", "shares", "partner", "artifact", "actor"),
                                  _rel("partner", "uses", "report", "actor", "artifact")]}
    assert _verify_integrated_pathway(good)
    counter = {"process_relations": [_rel("analyst", "produces", "report", "actor", "artifact"),
                                     _rel("partner", "shares", "analyst", "actor", "actor"),
                                     _rel("partner", "uses", "feed", "actor", "artifact")]}
    assert not _verify_integrated_pathway(counter)                                           # names touch, flow does not
    loop = dict(good, feedback_sources=["partner"], feedback_mechanisms=["sighting"], feedback_target="analyst")
    loop["process_relations"] = good["process_relations"] + [_rel("partner", "feeds_back_to", "analyst", "actor", "actor")]
    assert _feedback_status(loop) == "strict" and _verify_learning_loop(loop)
    delivery = _rel("ioc feed", "feeds_back_to", "firewall", "artifact", "system")
    normalize_relation(delivery)
    fw = dict(good, feedback_sources=["sensor"], feedback_mechanisms=["push"], feedback_target="firewall",
              process_relations=good["process_relations"] + [delivery])
    assert delivery.get("forward_delivery_not_feedback") and _feedback_status(fw) == "partial"  # 06628/04963
    reversed_use = _rel("report", "uses", "soc", "artifact", "actor")
    log = normalize_relation(reversed_use)
    assert reversed_use["source"] == "soc" and reversed_use["direction_normalized"] and log


def test_rq2_forward_delivery_makes_no_feedback_domain():
    """01.12.2026 (full run, 3 of 2,792 RQ2 records quarantined): feedback fields filled and the only returning
    relation an artifact fed to a system (forward delivery, rc4). The domain derivation still counted it, the status
    did not, and the model validator rejected the record. Domain and status now count the same relations."""
    from phase3_extract_rq2_process_instances import postprocess
    from slr_models import Phase3RQ2Response

    def cell(dim, value):
        return {"dimension": dim, "value": value, "support_status": "context_stated", "evidence_atom_ids": ["A0002"], "basis": None}

    def instance(iid, feedback_rel):
        return {
            "id": iid, "instance_origin": "own_contribution", "origin_reference": None, "process_instance_type": "system_pipeline",
            "process_scope": "single_system", "instance_description": "detection platform with continuous learning",
            "triggers": [], "input_sources": [], "transformation_activities": ["analysis"], "artifacts": [], "actors": [],
            "intended_consumers": [], "information_requirements": [], "requirement_types": [], "sharing_mechanisms": [],
            "governance_conditions": [], "barriers": [], "usage_contexts": [], "decisions_actions": ["detect"], "outcomes": [],
            "claimed_benefits": [], "feedback_sources": ["detection_results"], "feedback_mechanisms": ["model_update"],
            "feedback_target": "detection models", "feedback_scope": "model_or_tool_calibration",
            "process_relations": [_rel("analysis engine", "produces", "detection findings", "activity", "artifact"),
                                  _rel("detection findings", "supports_decision", "block traffic", "artifact", "outcome"),
                                  feedback_rel],
            "intelligence_transformation_claim": "explicit_transformation_to_intelligence", "transformation_modes": [],
            "cti_link_evidence_atom_ids": ["A0001"], "evidence_atom_ids": ["A0001", "A0002"],
            "cell_evidence": [cell("feedback_sources", "detection_results"), cell("feedback_mechanisms", "model_update"),
                              cell("decisions_actions", "detect"), cell("transformation_activities", "analysis")],
            "value_atoms": [], "confidence": "medium", "notes": None,
        }

    result = {"record_id": "99999_t", "paper_meta": {"paper_type": "system_or_tool", "cti_centrality": "central"}, "paper_level_process_summary": None, "rq2_notes": None,
              "process_instances": [instance(1, _rel("detection findings", "feeds_back_to", "detection models", "artifact", "system")),
                                    instance(2, _rel("analysis engine", "feeds_back_to", "detection models", "activity", "system"))]}
    out = Phase3RQ2Response.model_validate(postprocess(result, {})).model_dump(mode="json")
    delivery, returning = out["process_instances"]
    assert "feedback" not in delivery["domains_present"] and delivery["feedback_status"] == "partial", delivery["domains_present"]
    assert "feedback" in delivery["structural_elements_present"]                       # the partial evidence stays visible
    assert "feedback" in returning["domains_present"] and returning["feedback_status"] == "strict"


def test_rq3_rc4_rules():
    """F36-F38: reported studies, human-AI signal without AI, field state vs change over time."""
    from phase3_extract_rq3_field_evolution import _rc4_rq3_rules
    rep = {"evidence_origin": "reported_from_cited_study", "study_role": "primary_empirical", "evidence_level": "PAPER_CONTRIBUTION"}
    _rc4_rq3_rules(rep)
    assert rep["study_role"] == "secondary_synthesis" and rep["evidence_role"] == "reported_secondary"
    hai = {"ai_ml_llm_present": False, "field_maturity_signal": ["human_ai_reconfiguration", "standardization"]}
    _rc4_rq3_rules(hai)
    assert hai["field_maturity_signal"] == ["standardization"]
    state = {"evidence_level": "EXPLICIT_FIELD_CLAIM", "temporal_orientation": "current_state", "temporal_basis": "none",
             "claim": "Most CTI research focuses on sharing platforms."}
    _rc4_rq3_rules(state)
    assert state["field_claim_kind"] == "field_state"
    change = {"evidence_level": "EXPLICIT_FIELD_CLAIM", "temporal_orientation": "current_state", "temporal_basis": "explicit_year_comparison",
              "time_period_or_years": "2015-2022", "claim": "Since 2015 the share of ML-based CTI papers has grown."}
    _rc4_rq3_rules(change)
    assert change["field_claim_kind"] == "temporal_change", change
    stix = {"claim": "STIX 2.1 was released in 2017.", "evidence_level": "PAPER_CONTRIBUTION"}
    _rc4_rq3_rules(stix)
    assert stix.get("standard_date_notes"), stix


def test_rq3_field_claim_rechecked_after_study_role_rule():
    """Pilot 24 (01195, 00382): study_role became secondary_synthesis after the support check, the
    field claim stayed without evidence_base_count and the response failed validation (quarantine)."""
    from phase3_extract_rq3_field_evolution import postprocess
    from slr_models import RQ3EvolutionInstance
    item = {"id": 1, "evidence_level": "EXPLICIT_FIELD_CLAIM", "temporal_orientation": "retrospective",
            "temporal_basis": "explicit_year_comparison", "time_period_or_years": "2015-2020", "comparison_baseline": None,
            "evidence_base_count": None, "evidence_origin": "reported_from_cited_study", "study_role": "primary_empirical",
            "research_method": ["survey"], "evolution_direction": ["sharing_expansion"], "field_maturity_signal": ["community_growth"],
            "ai_ml_llm_present": False, "evidence_atom_ids": ["A0001"], "confidence": "HIGH",
            "claim": "Threat intelligence sharing grew between 2015 and 2020.",
            "evidence_quote": "A cited study reports that threat intelligence sharing grew between 2015 and 2020."}
    out = postprocess({"record_id": "01195_x", "paper_meta": {}, "field_evolution_instances": [item]}, {})
    inst = out["field_evolution_instances"][0]
    assert inst["study_role"] == "secondary_synthesis" and inst["evidence_level"] == "PAPER_CONTRIBUTION", inst
    assert inst["field_maturity_signal"] == [] and "field_claim_kind" not in inst
    assert any(d.get("after_rule") for d in out["rq3_field_claim_downgrades"])
    RQ3EvolutionInstance.model_validate(inst)  # failed before the fix: evidence_base_count >= 2 required


def test_rq3_synthesis_kinds():
    """F37: publication years are no temporal evidence (46 of 46 'trends' in the pilot)."""
    from phase4_rq3_build_field_evolution_map import derive_trends
    def sup(rid, year, level="PAPER_CONTRIBUTION", kind=None, temporal="current_state"):
        return {"record_id": rid, "year": year, "instance_id": rid + ":E001", "evidence_level": level, "field_claim_kind": kind,
                "temporal_orientation": temporal, "evidence_role": None, "evidence_atom_ids": ["A1"], "evidence_atom_refs": [rid + "#A1"]}
    groups = {
        ("thematic_focus", "sharing"): [sup("R1", 2016), sup("R2", 2019), sup("R3", 2023)],
        ("claimed_shift", "automation"): [sup("R1", 2016, "EXPLICIT_FIELD_CLAIM", "field_state"), sup("R2", 2020, "EXPLICIT_FIELD_CLAIM", "field_state")],
        ("claimed_shift", "llm"): [sup("R4", 2023, "EXPLICIT_FIELD_CLAIM", "temporal_change"), sup("R5", 2024, "EXPLICIT_FIELD_CLAIM", "temporal_change"),
                                   sup("R6", 2024, "EXPLICIT_FIELD_CLAIM", "temporal_change", "predictive_future")],
    }
    groups[("theme", "llm_in_cti")] = [dict(x) for x in groups[("claimed_shift", "llm")]]
    by = {(t["dimension"], t["value"]): t for t in derive_trends(groups)}
    assert by[("theme", "llm_in_cti")]["synthesis_kind"] == "RECURRING_FIELD_CLAIM"            # a theme is not the change
    assert by[("thematic_focus", "sharing")]["synthesis_kind"] == "CORPUS_PREVALENCE"
    assert by[("thematic_focus", "sharing")]["temporal_support"] is False
    assert by[("claimed_shift", "automation")]["synthesis_kind"] == "RECURRING_FIELD_CLAIM"
    llm = by[("claimed_shift", "llm")]
    assert llm["synthesis_kind"] == "TEMPORAL_CHANGE" and llm["temporal_change_record_ids"] == ["R4", "R5"]
    assert llm["future_proposal_record_ids"] == ["R6"] and llm["confidence"] == "MEDIUM"
    assert all(t["review_status"] == "pending_author_adjudication" for t in by.values())


def test_bridges_evidence_strength():
    """F32/F33: RQ3 relation codes are not direct evidence; lineage/boundary instances get bridges."""
    from phase3_build_cross_rq_bridge import build
    from slr_models import CrossRQBridgeInstance
    row = {"record_id": "R",
           "rq1_definition_instances": [{"definition_instance_id": "R:D001", "evidence_atom_ids": ["A1"],
                                         "cell_evidence": [{"evidence_atom_ids": ["A1"], "support_status": "definition_stated"}]}],
           "rq1_intelligence_lineage_instances": [{"instance_id": "R:L001", "evidence_atom_ids": ["A3"]}],
           "rq1_boundary_concept_instances": [],
           "rq2_process_instances": [{"process_instance_id": "R:P001", "evidence_atom_ids": ["A1", "A2"]}],
           "rq3_field_evolution_instances": [{"field_evolution_instance_id": "R:E001", "evidence_atom_ids": ["A3"],
                                              "evidence_level": "PAPER_CONTRIBUTION", "temporal_orientation": "predictive_future",
                                              "relation_to_rq1_definition": ["changes_form"], "relation_to_rq2_process": ["changes_creation"]}]}
    bridges = build(row)
    shared = [b for b in bridges if b["evidence_strength"] == "shared_atom"]
    coded = [b for b in bridges if b["evidence_strength"] == "model_coded_relation"]
    assert {tuple(b["source_instance_ids"]) for b in shared} == {("R:D001",), ("R:L001",)}
    assert all(b["is_direct_evidence"] and b["direct_evidence_atom_ids"] for b in shared)
    assert len(coded) == 2 and not any(b["is_direct_evidence"] or b["direct_evidence_atom_ids"] for b in coded)
    assert all(b["relation"].startswith("proposed future work") and b["claim_status"] == "proposed_or_future" for b in coded)
    assert all(b["target_level"] == "construct" for b in coded)
    assert all(ref.startswith("R#") for b in bridges for ref in b["evidence_atom_refs"])
    bad = dict(coded[0], is_direct_evidence=True, direct_evidence_atom_ids=["A3"])
    try:
        CrossRQBridgeInstance.model_validate(bad)
    except Exception:  # noqa: BLE001
        pass
    else:
        raise AssertionError("model-coded bridge marked direct was accepted")


def test_zero_result_route_removal_auto_apply():
    """G3/D12: [A] removes an extracted-but-empty route and keeps the others; recorded as automatic."""
    from slr_review import write_review_artifacts
    from pipeline_hardening_v5_selftest import _complete_phase2_row
    import subprocess
    def master(rid, routes, statuses, zero, **extra):
        row = _complete_phase2_row(rid)
        row["routing"] = dict(row["routing"], analytic_routes=routes)
        row.update({"title": rid, "rq1_status": statuses[0], "rq2_status": statuses[1], "rq3_status": statuses[2],
                    "phase3_zero_result_tracks": zero, "phase3_requires_adjudication": True, **extra})
        return row
    rows = [
        master("Z1", ["A1", "A2", "B"], ("extracted", "extracted", "extracted"), ["A1"], rq1_definition_status="no_definition"),
        master("Z2", ["A2"], ("not_routed", "routed_zero_instances", "not_routed"), ["A2"]),
        master("Z3", ["A2", "B"], ("not_routed", "missing_response", "extracted"), ["A2"]),
    ]
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        src = tmp / "phase3_codebook_master.jsonl"
        src.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
        xlsx, _ = write_review_artifacts(rows, tmp, step_id="phase3_merged_master", next_step="phase3_cross_rq_bridge")
        subprocess.run([sys.executable, str(ROOT / "fill_pending_review_with_auto.py"), "--review-file", str(xlsx), "--reviewer-name", "T"],
                       check=True, capture_output=True)
        from openpyxl import load_workbook
        wb = load_workbook(xlsx)
        ws = wb["review_decisions"]
        h = {str(ws.cell(1, c).value): c for c in range(1, ws.max_column + 1)}
        by = {ws.cell(r, h["record_id"]).value: r for r in range(2, ws.max_row + 1)}
        assert ws.cell(by["Z1"], h["reviewer_action"]).value == "MODIFY"
        assert ws.cell(by["Z1"], h["review_analytic_routes"]).value in ("A2;B", "A2; B", "A2,B")
        assert str(ws.cell(by["Z2"], h["reviewer_action"]).value or "PENDING") == "PENDING"     # every route zero: a person
        assert ws.cell(by["Z3"], h["reviewer_action"]).value == "REEXTRACT"                     # missing response
        # the person decides Z2; Z3 is set aside for this test
        ws.cell(by["Z2"], h["reviewer_action"], "MODIFY")
        ws.cell(by["Z2"], h["review_zero_result_action"], "REMOVE_ROUTE")
        ws.cell(by["Z2"], h["review_disposition"], "BACKGROUND_KEEP")
        ws.cell(by["Z2"], h["reviewer_reason"], "no CTI process in the paper")
        ws.cell(by["Z2"], h["reviewer_name"], "Tester")
        ws.cell(by["Z3"], h["reviewer_action"], "ACCEPT")
        ws.cell(by["Z3"], h["reviewer_reason"], "test")
        ws.cell(by["Z3"], h["reviewer_name"], "Tester")
        wb.save(xlsx)
        res = subprocess.run([sys.executable, str(ROOT / "slr_apply_review.py"), "--input-jsonl", str(src), "--review-file", str(xlsx),
                              "--step-id", "phase3_merged_master", "-o", str(tmp / "out")], capture_output=True, text=True)
        # Z3: ACCEPT on a zero-result record is refused (explicit adjudication required)
        assert res.returncode != 0 and "cannot be ACCEPTed" in (res.stderr + res.stdout), res.stderr[-1500:]
        ws.cell(by["Z3"], h["reviewer_action"], "MODIFY")
        ws.cell(by["Z3"], h["review_zero_result_action"], "REMOVE_ROUTE")
        ws.cell(by["Z3"], h["review_disposition"], "ANALYTIC_KEEP")
        ws.cell(by["Z3"], h["review_analytic_routes"], "B")
        wb.save(xlsx)
        res = subprocess.run([sys.executable, str(ROOT / "slr_apply_review.py"), "--input-jsonl", str(src), "--review-file", str(xlsx),
                              "--step-id", "phase3_merged_master", "--require-all-reviewed", "-o", str(tmp / "out")], capture_output=True, text=True)
        assert res.returncode == 0, (res.stdout + res.stderr)[-2500:]
        out = {json.loads(x)["record_id"]: json.loads(x) for x in (tmp / "out").glob("*_REVIEWED.jsonl").__next__().read_text(encoding="utf-8").splitlines() if x.strip()}
        z1 = out["Z1"]
        assert z1["routing"]["analytic_routes"] == ["A2", "B"] and z1["phase3_requires_adjudication"] is False
        assert z1["phase2_decision"]["review_status"] == "AUTO_ZERO_RESULT_ROUTE_REMOVED", z1["phase2_decision"]
        assert z1["phase3_zero_result_route_removal"]["removed_tracks"] == ["A1"]
        assert out["Z2"]["routing"]["disposition"] == "BACKGROUND_KEEP" and out["Z2"]["routing"]["analytic_routes"] == []
        assert out["Z3"]["routing"]["analytic_routes"] == ["B"] and out["Z3"]["phase2_decision"]["review_status"] != "AUTO_ZERO_RESULT_ROUTE_REMOVED"


def test_review_open_items_report():
    """F24: the gate names the cells that keep it open and an author override that stops a record."""
    from openpyxl import load_workbook
    from phase2_build_fulltext_chunks import fulltext_auto_decision
    from slr_review import write_review_bundle
    import subprocess
    rows = [{"record_id": rid, "title": rid, "chunks": [{"chunk_id": "C00001"}], "stats": st, "extraction_error": None}
            for rid, st in [("R_OK", {"coverage_status": "PASS"}), ("R_EX", {"coverage_status": "PASS"}),
                            ("R_DOI", {"coverage_status": "PASS", "identity_review_required": True, "identity_review_reason": "DOI differs"})]]
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        src = tmp / "in.jsonl"
        src.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
        xlsx, _ = write_review_bundle(rows, tmp, step_id="phase2_fulltext_chunks", next_step="x",
                                      auto_decision=fulltext_auto_decision, context_fields=[])
        subprocess.run([sys.executable, str(ROOT / "fill_pending_review_with_auto.py"), "--review-file", str(xlsx), "--reviewer-name", "T"],
                       check=True, capture_output=True)
        wb = load_workbook(xlsx)
        ws = wb["review_decisions"]
        h = {str(ws.cell(1, c).value): c for c in range(1, ws.max_column + 1)}
        by = {ws.cell(r, h["record_id"]).value: r for r in range(2, ws.max_row + 1)}
        ws.cell(by["R_EX"], h["author_override_action"], "EXCLUDE")
        ws.cell(by["R_EX"], h["author_override_reason"], "Test Exclude")
        wb.save(xlsx)
        res = subprocess.run([sys.executable, str(ROOT / "slr_apply_review.py"), "--input-jsonl", str(src), "--review-file", str(xlsx),
                              "--step-id", "phase2_fulltext_chunks", "--require-all-reviewed", "-o", str(tmp / "out")],
                             capture_output=True, text=True)
        assert res.returncode == 2, res.stderr[-1500:]
        report = (tmp / "out" / "in_review_open_items.txt").read_text(encoding="utf-8")
        from openpyxl.utils import get_column_letter
        col = get_column_letter(h["reviewer_action"])
        assert f"review_decisions!{col}{by['R_DOI']} (reviewer_action)" in report, report
        ocol = get_column_letter(h["author_override_action"])
        assert f"STOPP  review_decisions!{ocol}{by['R_EX']} (author_override_action)" in report and "Vorrang" in report, report
        assert "ueberschreibt reviewer_action=ACCEPT" in report, report
        out_rows = [json.loads(x) for x in (tmp / "out" / "in_REVIEWED.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
        assert not any("_excel_row" in json.dumps(r) for r in out_rows)


def test_grobid_transient_errors_retried():
    """G7: overload/timeouts are retried in the call and on later runs; content errors stay cached."""
    import grobid_core as gc

    class Resp:
        def __init__(self, code, text):
            self.status_code, self.text, self.encoding = code, text, None

    class Session:
        def __init__(self, answers):
            self.answers, self.posts = list(answers), 0
        def get(self, url, timeout=None):
            return Resp(200, '{"version": "0.9.1"}') if url.endswith("/api/version") else Resp(200, "true")
        def post(self, url, **kw):
            self.posts += 1
            return self.answers.pop(0)

    tei = "<TEI xmlns='http://www.tei-c.org/ns/1.0'><text/></TEI>"
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        for i, (answers, first, second, posts) in enumerate([
            ([Resp(502, "bad gateway"), Resp(429, "slow down"), Resp(200, tei)], "ok", "ok", 3),          # retried within the call
            ([Resp(500, "[TIMEOUT] PDF took too long")] , "error", "ok", 2),                             # retried on the next run
            ([Resp(500, "[BAD_INPUT_DATA] not a PDF")], "error", "error", 1),                            # content error: cached
        ]):
            pdf = tmp / f"p{i}.pdf"
            pdf.write_bytes(b"%PDF-1.4 test " + bytes([i]))
            sess = Session(answers + [Resp(200, tei)])
            client = gc.GrobidClient("http://x", session=sess, sleep=lambda _s: None, retries=3)
            e1 = gc.ensure_tei(pdf, tmp / "cache", client, expected_version="0.9.1")
            assert e1["status"] == first, (i, e1)
            if first == "error":
                assert e1["attempts"] == 1 and e1["error_class"] == ("transient" if i == 1 else "permanent"), e1
            e2 = gc.ensure_tei(pdf, tmp / "cache", client, expected_version="0.9.1")
            assert e2["status"] == second and sess.posts == posts, (i, e2, sess.posts)
        # a transient error is retried at most MAX_AUTO_RETRY_RUNS times
        pdf = tmp / "p9.pdf"; pdf.write_bytes(b"%PDF-1.4 nine")
        sess = Session([Resp(504, "timeout")] * 40)
        client = gc.GrobidClient("http://x", session=sess, sleep=lambda _s: None, retries=0)
        attempts = [gc.ensure_tei(pdf, tmp / "cache", client, expected_version="0.9.1").get("attempts") for _ in range(5)]
        assert attempts == [1, 2, 3, 3, 3] and sess.posts == gc.MAX_AUTO_RETRY_RUNS, (attempts, sess.posts)


def test_page_range_not_taken_as_date():
    """G8: '1-20' typed into Excel becomes 20 January; the column is text and a date is refused."""
    from datetime import datetime as _dt
    from openpyxl import load_workbook
    from phase2_build_fulltext_chunks import fulltext_auto_decision
    from slr_review import write_review_bundle
    import subprocess
    rows = [{"record_id": "R_LONG", "title": "long", "chunks": [], "stats": {}, "extraction_error": "long_document"}]
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        src = tmp / "in.jsonl"
        src.write_text(json.dumps(rows[0]) + "\n", encoding="utf-8")
        xlsx, _ = write_review_bundle(rows, tmp, step_id="phase2_fulltext_chunks", next_step="x",
                                      auto_decision=fulltext_auto_decision, context_fields=[])
        wb = load_workbook(xlsx)
        ws = wb["review_decisions"]
        h = {str(ws.cell(1, c).value): c for c in range(1, ws.max_column + 1)}
        assert ws.cell(2, h["review_page_ranges"]).number_format == "@"
        for col, val in [("reviewer_action", "MODIFY"), ("reviewer_reason", "pages of the article"), ("reviewer_name", "Tester"),
                         ("review_repair_action", "PROCESS_SELECTED_PAGES")]:
            ws.cell(2, h[col], val)
        ws.cell(2, h["review_page_ranges"], _dt(2026, 1, 20))
        wb.save(xlsx)
        res = subprocess.run([sys.executable, str(ROOT / "slr_apply_review.py"), "--input-jsonl", str(src), "--review-file", str(xlsx),
                              "--step-id", "phase2_fulltext_chunks", "-o", str(tmp / "out")], capture_output=True, text=True)
        assert res.returncode == 1 and "stored the entry as a date" in res.stderr, res.stderr[-800:]


def main() -> int:
    for name, fn in [
        ("text_sanitizer_ligatures_formulas", test_text_sanitizer),
        ("text_layer_paths_not_cipher", test_text_layer_paths_not_cipher),
        ("headings_roman_letter_spaced_structural", test_headings),
        ("reference_detection_windows", test_reference_detection_windows),
        ("appendix_after_references_and_back_matter", test_appendix_after_references_and_back_matter),
        ("reference_heading_at_page_foot", test_reference_heading_at_page_foot),
        ("v4_table_column_references_is_no_reference_list", test_v4_table_column_references_is_no_reference_list),
        ("v4_reference_list_with_one_word_lines_stays_out", test_v4_reference_list_with_one_word_lines_stays_out),
        ("v4_chapter_bibliographies_of_a_dissertation", test_v4_chapter_bibliographies_of_a_dissertation),
        ("v4_appendix_after_references_without_the_word_appendix", test_v4_appendix_after_references_without_the_word_appendix),
        ("v4_biographies_and_peer_review_after_references_stay_out", test_v4_biographies_and_peer_review_after_references_stay_out),
        ("v4_back_matter_words_in_tables_and_running_text", test_v4_back_matter_words_in_tables_and_running_text),
        ("v4_bibliography_page_without_heading_in_a_book", test_v4_bibliography_page_without_heading_in_a_book),
        ("v4_back_matter_left_at_a_body_page", test_v4_back_matter_left_at_a_body_page),
        ("no_duplicate_tail_chunks_short_segments_kept", test_no_duplicate_tail_chunks_and_short_segments_kept),
        ("inline_summary_label", test_inline_summary_label_keeps_text_and_section),
        ("fulltext_auto_decisions", test_fulltext_auto_decisions),
        ("fill_auto_repair_action_and_identity_accept", test_fill_auto_writes_repair_action_and_apply_accepts),
        ("robust_sigmoid_spreads_scores", test_robust_sigmoid_spreads_scores),
        ("atoms_split_at_word_boundaries", test_atoms_split_at_word_boundaries_nothing_dropped),
        ("multilabel_quota_selection", test_multilabel_quota_selection),
        ("reference_number_gap_fill", test_reference_number_gap_fill),
        ("phase2_review_flags", test_phase2_review_flags),
        ("rq2_integrated_pathway_directed_flow", test_rq2_integrated_pathway_on_directed_flow),
        ("rq2_forward_delivery_makes_no_feedback_domain", test_rq2_forward_delivery_makes_no_feedback_domain),
        ("rq3_rc4_rules", test_rq3_rc4_rules),
        ("rq3_field_claim_rechecked_after_study_role_rule", test_rq3_field_claim_rechecked_after_study_role_rule),
        ("rq3_synthesis_kinds", test_rq3_synthesis_kinds),
        ("bridges_evidence_strength", test_bridges_evidence_strength),
        ("zero_result_route_removal_auto_apply", test_zero_result_route_removal_auto_apply),
        ("review_open_items_report", test_review_open_items_report),
        ("grobid_transient_errors_retried", test_grobid_transient_errors_retried),
        ("page_range_not_taken_as_date", test_page_range_not_taken_as_date),
    ]:
        check(name, fn)
    status = "PASS" if not FAILURES else "FAIL"
    print(json.dumps({"status": status, "tests": len(TESTS), "passed": TESTS, "failed": FAILURES}, indent=2))
    return 0 if not FAILURES else 1


if __name__ == "__main__":
    raise SystemExit(main())
