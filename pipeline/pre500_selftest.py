#!/usr/bin/env python3
"""Selftests for the fixes before the S500 run (09.11.2026), offline, no API calls.

- F07 (audit 06.11.2026): the validation sample samples Phase-1 exclusions from the machine master; the
  reviewed outcome is stored apart; a CONTINUE file as Phase-1 input is refused; Phase-2 records the review
  stopped are classified by their machine decision.
- F02: DOI conflict after a key/title match goes to the identity review.
- T1/T1b: short captions next to flattened tables; caption net; T1 reads the READY chunks.
- S500 Phase-2 model check end to end on the A/B data (no API).
- Codebook rc8 freeze, D40 RQ3 vocabulary; frozen rc7 RQ3 copy for the A/B arms.
- F06 all atoms in round 1 and its invariant; D41 RQ2 instance origin (codebook rc9).
- Re-audit 10.11.2026: N01 request provenance at the RQ2 import, N02 unnamed referenced works, N03 no-own-process chain
  merge -> integration, N04 D41 origin validation, N05 rc9 naming, N06 preflight report, SKIP count, XML smoke test.
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

PASSED: list[str] = []
SKIPPED: list[str] = []


def ok(msg: str) -> None:
    PASSED.append(msg)
    print("PASS", msg)


def _xlsx_rows(path: Path, sheet: str | None = None) -> list[tuple]:
    """All rows of a sheet as values; the workbook is closed at once. A read_only workbook keeps its file open, and on
    Windows an open file cannot be deleted (host run 10.11.2026: WinError 32 when the temporary folder was removed)."""
    from openpyxl import load_workbook
    wb = load_workbook(path, read_only=True, data_only=True)
    try:
        ws = wb[sheet] if sheet else wb.active
        return [tuple(r) for r in ws.iter_rows(values_only=True)]
    finally:
        wb.close()


def skip(msg: str) -> None:
    """Re-audit N06: a skipped check is counted and printed as SKIP (the S500 preflight report lists them);
    CTIPEDIA_SELFTEST_STRICT=1 turns a skip into a failure."""
    import os
    SKIPPED.append(msg)
    print("SKIP", msg)
    if os.getenv("CTIPEDIA_SELFTEST_STRICT") == "1":
        raise SystemExit(f"SKIP not allowed (CTIPEDIA_SELFTEST_STRICT=1): {msg}")


def _w(path: Path, rows: list[dict]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return path


def _p1(rid: str, ex1: bool) -> dict:
    return {"record_id": rid, "title": f"T {rid}", "abstract": "a",
            "screening": {"decision": "exclude", "exclude_code": "EX1"} if ex1 else {"decision": "include_candidate", "exclude_code": None}}


def _p2(rid: str, keep: bool, code: str | None = None) -> dict:
    return {"record_id": rid, "title": f"T {rid}", "fulltext_gate": {"S0_pass": keep, "exclude_code": code},
            "routing": {"disposition": "ANALYTIC_KEEP" if keep else "EXCLUDED", "analytic_routes": ["A2"] if keep else []}}


def test_f07_validation_sample() -> None:
    with tempfile.TemporaryDirectory() as d:
        t = Path(d)
        ids = [f"{i:05d}" for i in range(1, 41)]
        ex1 = set(ids[:15])
        formal = _w(t / "formal.jsonl", [{"record_id": r, "formal_metadata": {"formal_eligibility_status": "PASS"}} for r in ids])
        machine = _w(t / "00_phase1_import" / "phase1_screening_master.jsonl", [_p1(r, r in ex1) for r in ids])
        cont_rows = [_p1(r, False) for r in ids if r not in ex1]
        cont = _w(t / "00_phase1_reviewed" / "phase1_screening_master_CONTINUE.jsonl", cont_rows)
        p2_ids = [r for r in ids if r not in ex1]
        # the review stopped 00016 (machine kept it): it is missing from the final master
        gate = _w(t / "gate.jsonl", [_p2(r, r != "00017", None if r != "00017" else "EX2") for r in p2_ids])
        final = _w(t / "final.jsonl", [_p2(r, r != "00017", None if r != "00017" else "EX2") for r in p2_ids if r != "00016"])
        out = t / "sample"
        base = [sys.executable, str(HERE / "build_validation_sample.py"), "--formal-master", str(formal), "--phase2-final", str(final),
                "--study-sample-size", "20", "--output-dir", str(out)]
        bad = subprocess.run(base + ["--phase1-master", str(cont)], capture_output=True, text=True)
        assert bad.returncode != 0 and "CONTINUE file" in (bad.stderr + bad.stdout), bad.stderr
        subprocess.run(base + ["--phase1-master", str(machine), "--phase1-continue", str(cont), "--phase2-machine", str(gate)],
                       check=True, capture_output=True, text=True)
        audit = json.loads((out / "validation_sampling_audit.json").read_text(encoding="utf-8"))["study_sampling"]
        assert audit["population_by_stratum"]["phase1_ex1"] == 15 and audit["sample_by_stratum"].get("phase1_ex1", 0) > 0, audit
        assert audit["machine_phase1_ex1_records"] == 15 and "machine" in audit["phase2_decision_source"]
        assert audit["population_by_stratum"]["phase2_ex2"] == 1
        auto = [json.loads(x) for x in (out / "validation_auto_reference.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
        p1_auto = {r["record_id"]: r for r in auto if r["unit"] == "PHASE1"}
        ex1_rows = [r for r in p1_auto.values() if r["auto_ex1"]]
        assert ex1_rows and all(r["reviewed_continue"] is False for r in ex1_rows), ex1_rows[:2]
        assert all(r["reviewed_continue"] is True for r in p1_auto.values() if not r["auto_ex1"])
        stopped = [r for r in auto if r["unit"] == "PHASE2" and r["record_id"] == "00016"]
        if stopped:  # sampled: classified by its machine decision, final outcome stored apart
            assert stopped[0]["auto_analytic_keep"] is True and stopped[0]["final_in_phase2_final"] is False, stopped
        # the reviewer workbooks stay blind to auto labels and strata
        from openpyxl import load_workbook
        wb = load_workbook(out / "validation_reviewer_A.xlsx")
        heads = {c.value for ws in wb for c in ws[1]}
        assert not any(str(h).startswith(("auto_", "reviewed_", "final_")) or h == "validation_stratum" for h in heads if h), heads
    for name in ("RUN_CTIpedia_FULL_ONECLICK_EX569.ps1", "RUN_CTIpedia_30_ONECLICK_EX569.ps1"):
        text = (HERE / name).read_text(encoding="ascii")
        block = text[text.index('"32_validation_sample" -Arguments'):text.index('"32_validation_sample" -Status')]
        assert '"--phase1-master",$PHASE1_MACHINE_MASTER' in block and '"--phase1-continue",$PHASE1_REVIEWED_MASTER' in block, name
        assert '"--phase2-machine",$PHASE2_GATE_MASTER' in block, name
        assert "$PHASE1_MACHINE_MASTER = $PHASE1_SOURCE_MASTER" in text and '"--base-phase1-master",$PHASE1_MACHINE_MASTER' in text, name
    ok("F07: Phase-1 exclusions are sampled from the machine master, reviewed outcome kept apart, CONTINUE input refused; runner wired")


def test_f02_doi_conflict() -> None:
    import phase0_prepare_corpus as p0
    legacy = [{"record_id": "00001_a", "raw_id": "key", "doi": "10.1/a", "title": "Paper A", "year": 2020, "authors": ["Smith"]},
              {"record_id": "00002_b", "raw_id": "other", "doi": "10.1/b", "title": "Paper B", "year": 2021, "authors": ["Jones"]}]
    idx = p0.build_indexes(legacy)
    # audit reproduction: bib key of A, DOI of B -> identity review, not A
    method, cand, ids = p0.match_bib_entry({"bib_key": "key", "doi": "10.1/b", "title": "Paper A"}, idx)
    assert method == "doi_conflict_identity" and cand is None and ids == ["00001_a", "00002_b"], (method, ids)
    assert p0.match_bib_entry({"bib_key": "key", "doi": "10.1/a"}, idx)[0] == "raw_id_exact"
    assert p0.match_bib_entry({"bib_key": "key", "doi": ""}, idx)[0] == "raw_id_exact"      # no DOI: no conflict
    assert p0.match_bib_entry({"bib_key": "zzz", "doi": "10.9/x", "title": "Paper B", "year": 2021, "authors": ["Jones"]}, idx)[0] == "doi_conflict_identity"
    ok("F02: a bib key or title match with a different DOI goes to the identity review (0 such cases in the 7,990-entry bib, none in S500)")


def _chunk_args():
    import argparse
    return argparse.Namespace(min_chunk_chars=120, target_chunk_chars=950, max_chunk_chars=1250, overlap_sentences=1,
                              include_first_pages=4, include_last_pages=2, min_page_coverage=0.95)


def test_t1b_caption_before_flattened_table(chunker=None) -> None:
    """A/B T1b (00027, ACSAC'21 appendix C): 'Table 4: Participant demographics.' stood before a table
    that the PDF text layer flattens into one line longer than a chunk. The caption formed a chunk of
    34 characters (< 40) and was dropped; T1 (3 of 20 records) needed a manual rescue per record."""
    if chunker is None:
        import phase2_build_fulltext_chunks as chunker
    body = " ".join(f"Sentence {i} explains cooperative threat awareness between organisations in plain words." for i in range(14))
    # the flattened table as in 00027: no sentence end, > 1250 characters, starts with a capital
    table = "N Demographic Count Percent 74 Gender " + " ".join(f"\u2022 Category {i} {i*3} {i*1.7:.1f} %" for i in range(80))
    pages = [{"page": p, "text": body} for p in range(1, 13)]
    pages.append({"page": 13, "text": "Appendix\nB DEMOGRAPHIC DIFFERENCES\n" + body})
    # appendix page that opens with the caption, the table below it (00027 p. 14)
    pages.append({"page": 14, "text": "Table 4: Participant demographics.\n" + table})
    # trailing short caption after the long unit
    pages.append({"page": 15, "text": table + " Total 100 %.\nTable 5: Tasks."})
    chunks, stats = chunker.build_chunks({"record_id": "X"}, pages, _chunk_args())
    texts = [c["text"] for c in chunks]
    assert stats["captions_missing"] == [], stats["captions_missing"]
    assert any("Table 4: Participant demographics." in t and c["page"] == 14 for c, t in zip(chunks, texts)), [t[:60] for t in texts[-4:]]
    assert any("Table 5: Tasks." in t and c["page"] == 15 for c, t in zip(chunks, texts)), [t[:60] for t in texts[-4:]]
    # chunk_segment no longer drops a short unit next to an over-long one (any text, not only captions)
    parts = chunker.chunk_segment("Short lead.\n" + table, target_chars=950, max_chars=1250, overlap_sentences=1, min_chars=40)
    assert parts and parts[0].startswith("Short lead."), parts[:1]
    tail = chunker.chunk_segment(table + " Total 100 %.\nShort tail.", target_chars=950, max_chars=1250, overlap_sentences=1, min_chars=40)
    assert tail and tail[-1].endswith("Short tail."), tail[-1][-40:]
    # the net: a caption carried to another page by the short-segment merge is added on its own page
    pages2 = [{"page": p, "text": body} for p in range(1, 4)] + [{"page": 4, "text": "Fig. 3. Flow.\nIntroduction\n" + body}]
    chunks2, stats2 = chunker.build_chunks({"record_id": "X"}, pages2, _chunk_args())
    assert stats2["captions_missing"] == [], stats2["captions_missing"]
    from slr_models import FulltextChunksRecord
    for cks, st in ((chunks, stats), (chunks2, stats2)):  # S500 15.11.2026: the chunks must also pass the schema
        FulltextChunksRecord.model_validate({"record_id": "X", "chunks": cks, "stats": {**st, "record_id": "X"}})
    ok("T1b: short caption before/after a flattened table is kept; caption net closes page gaps (captions_missing empty)")


def test_short_caption_chunks_meet_schema(chunker=None) -> None:
    """15.11.2026, S500 host, step 08_fulltext_chunks: 16 of 475 chunk records failed the schema. rc7b keeps short
    captions with a separator (from 12 characters, "Table 4. Participants.") and the rc8 caption net adds them as
    chunks of their own; the chunk model, the semantic candidates and the atoms require 40 characters. The T1b
    tests only looked for the captions, never validated the records. A chunk below 40 characters now joins a
    neighbour (same page first); the caption stays in the text and in the caption coverage."""
    if chunker is None:
        import phase2_build_fulltext_chunks as chunker
    from slr_models import FulltextChunksRecord
    body = " ".join(f"Sentence {i} explains cooperative threat awareness between organisations in plain words." for i in range(14))
    a = _chunk_args()

    def valid(chunks: list[dict[str, Any]], stats: dict[str, Any]) -> None:
        FulltextChunksRecord.model_validate({"record_id": "X", "chunks": chunks, "stats": {**stats, "record_id": "X"}})
        assert all(len(c["text"]) >= 40 for c in chunks), [c["text"] for c in chunks if len(c["text"]) < 40]

    # 1. caption net on a page with body text: joins the chunk of its own page
    pages = [{"page": p, "text": body} for p in range(1, 4)] + [{"page": 4, "text": "Fig. 3. Flow.\nIntroduction\n" + body}]
    chunks, stats = chunker.build_chunks({"record_id": "X"}, pages, a)
    valid(chunks, stats)
    assert any("Fig. 3. Flow." in c["text"] and c["page"] == 4 for c in chunks) and stats["captions_missing"] == [], stats["captions_missing"]
    assert stats["short_chunks_joined"] >= 1, stats
    # 2. a short caption alone on a page (rest dropped as reference list): joins the previous page, still counted present
    refs = "\n".join(f"[{i}] A. Author, B. Writer. Paper title {i}. In Proc. Conf., 2019, pp. {i}-{i+9}." for i in range(1, 30))
    pages3 = [{"page": p, "text": body} for p in range(1, 9)] + [{"page": 9, "text": refs + "\nTable 7: Notation."}]
    chunks3, stats3 = chunker.build_chunks({"record_id": "X"}, pages3, a)
    valid(chunks3, stats3)
    assert any("Table 7: Notation." in c["text"] for c in chunks3), [c["text"][-60:] for c in chunks3[-2:]]
    assert stats3["captions_missing"] == [], stats3["captions_missing"]
    # 3. the join itself: same page before other pages, two short units of a page together, a lone short chunk dropped
    mk = lambda page, text: {"chunk_id": "", "page": page, "section_hint": "x", "document_order": 0, "text": text,  # noqa: E731
                             "char_len": len(text), "est_tokens": 1, "text_hash": "", "previous_chunk_id": None, "next_chunk_id": None,
                             "document_quarter": "", "is_first_page_anchor": False, "is_last_page_anchor": False}
    long1, long2 = "A" * 60, "B" * 60
    out, joined, moved, dropped = chunker.join_short_chunks([mk(1, long1), mk(2, "Fig. 1. Short."), mk(2, long2)])
    assert [c["text"] for c in out] == [long1, "Fig. 1. Short. " + long2] and joined == 1 and moved == {} and dropped == 0, out
    out, joined, moved, dropped = chunker.join_short_chunks([mk(1, long1), mk(2, "Table 1. Data."), mk(2, "Table 2: Tasks.")])
    assert [c["text"] for c in out] == [long1, "Table 1. Data. Table 2: Tasks."] or len(out[-1]["text"]) >= 40, out
    assert all(len(c["text"]) >= 40 for c in out) and [c["document_order"] for c in out] == list(range(1, len(out) + 1)), out
    out, joined, moved, dropped = chunker.join_short_chunks([mk(1, long1), mk(3, "Fig. 9. Map.")])
    assert [c["text"] for c in out] == [long1 + " Fig. 9. Map."] and moved == {3: ["Fig. 9. Map."]}, (out, moved)
    out, joined, moved, dropped = chunker.join_short_chunks([mk(1, "Too short.")])
    assert out == [] and dropped == 1
    ok("short caption chunks meet the 40-character schema: joined to a neighbour (same page first), captions still counted, records valid")


def test_t1_check_reads_ready_chunks() -> None:
    src = (HERE / "ab_test" / "ab_test_rc7.py").read_text(encoding="utf-8")
    assert '"chunks_ready": run / "02c_fulltext_chunks_ready" / "phase2_fulltext_chunks_READY.jsonl"' in src
    ok("T1 reads the chunks after the full-text review and rescue (02c READY), the pre-rescue count is reported as info")


def test_phase2_model_check_on_ab_data() -> None:
    """S500 Phase-2 check end to end without API on the A/B data of 09.11.2026: the gpt-5.6-terra answers of
    the A/B comparison play the run (base), the base run's gpt-6.1-terra answers the candidate. The check must
    find the same disagreements as the A/B report and apply the pre-registered rule."""
    import shutil
    from openpyxl import load_workbook
    sys.path.insert(0, str(HERE / "ab_test"))
    import phase2_model_check as chk
    ab_run = HERE.parent / "results" / "ab_rc7_20261105_grobid"
    cmp_dir = HERE.parent / "results" / "_ab_rc7_20261105" / "phase2_compare"
    if not (ab_run / "05_phase2_gate_export" / "phase2_openai_batch.jsonl").exists() or not (cmp_dir / "gpt-5.6-terra").exists():
        skip("phase2 model check: A/B data not in this checkout")
        return
    rule = chk.rule()
    assert rule["base_model"] == "gpt-5.6-terra" and rule["candidate_model"] == "gpt-6.1-terra" and rule["sample"]["n"] == 100
    with tempfile.TemporaryDirectory() as d:
        run = Path(d) / "s500_test_grobid"
        src = chk.paths(ab_run)
        dst = chk.paths(run)
        for k in ("prepared", "master150", "manual_map", "atoms", "policy", "step14"):
            dst[k].parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(src[k], dst[k])
        # the S500 run gives round 1 every atom (F06); the packet comparison needs that flag in the run's policy
        pol = json.loads(dst["policy"].read_text(encoding="utf-8"))
        pol["phase2_packet_args"] = pol["phase2_packet_args"] + " --round1-all-atoms"
        dst["policy"].write_text(json.dumps(pol), encoding="utf-8")
        reqs = [json.loads(x) for x in src["requests"].read_text(encoding="utf-8").splitlines() if x.strip()]
        # the run is simulated with the current code: since codebook 4.1 (D43) the Phase-2 cache key is v14, the A/B
        # requests carry v13; the packet arm rightly refuses requests that differ in more than the packet
        import phase2_fulltext_gate_v2_budgeted as p2
        for r in reqs:
            r["body"]["model"] = "gpt-5.6-terra"
            r["body"]["prompt_cache_key"] = p2.PROMPT_CACHE_KEY
        _w(dst["requests"], reqs)
        dst["master"].parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(cmp_dir / "gpt-5.6-terra" / "imported" / "phase2_fulltext_master.jsonl", dst["master"])
        out = Path(d) / "check"
        args = ["--run-dir", str(run), "--out", str(out), "--pdf-dir", str(Path(d) / "pdfs")]
        chk.main(["prepare"] + args)
        man = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
        assert len(man["sample_ids"]) == 20 and man["identical_except_model"] is True, man
        cand = [json.loads(x) for x in (out / "candidate" / "requests.jsonl").read_text(encoding="utf-8").splitlines()]
        assert {c["body"]["model"] for c in cand} == {"gpt-6.1-terra"}
        # packet comparison: quota-sample requests equal the run's requests except the packet (offline export)
        assert man["packet_arm"] == "active"
        pk = [json.loads(x) for x in (out / "packet_arm" / "requests.jsonl").read_text(encoding="utf-8").splitlines()]
        assert len(pk) == 20 and {x["body"]["model"] for x in pk} == {"gpt-5.6-terra"}
        assert (out / "packet_arm" / "quota_sample_coverage.json").exists()
        # the base run's real gpt-6.1-terra answers stand in for the model batch, the A/B gpt-5.6-terra answers to the
        # quota-sample packets for the packet batch (the fixture run's own answers, so the packet arm agrees fully)
        shutil.copy(ab_run / "05_phase2_gate_export" / "phase2_openai_batch_results.jsonl", out / "candidate" / "results.jsonl")
        shutil.copy(cmp_dir / "gpt-5.6-terra" / "phase2_openai_batch_results.jsonl", out / "packet_arm" / "results.jsonl")
        chk.main(["import"] + args)
        summary = chk.cmd_compare(type("A", (), {"out": str(out)})())
        psum = json.loads((out / "packet_compare_summary.json").read_text(encoding="utf-8"))
        assert psum["agreement"]["key"] == 1.0 and not psum["disagreements"] and psum["technical_failures"] == 0, psum
        ab_sum = json.loads((cmp_dir / "phase2_compare_summary.json").read_text(encoding="utf-8"))["agreement_with_base"]["gpt-5.6-terra"]
        assert summary["agreement"]["routes"] == ab_sum["routes"] and summary["agreement"]["S0_pass"] == ab_sum["S0_pass"], (summary, ab_sum)
        assert summary["technical_failures"] == 0 and summary["disagreements"], summary
        # rerunning prepare must reuse the frozen sample; a re-export of the run must stop the check
        chk.main(["prepare"] + args)
        _w(dst["requests"], reqs[:-1])
        try:
            chk.main(["import"] + args)
            raise AssertionError("import must stop after a re-export")
        except SystemExit as exc:
            assert "re-exported" in str(exc)
        _w(dst["requests"], reqs)
        # review: open -> OPEN; candidate always right -> ADOPT; candidate wrongly excludes -> KEEP
        key = json.loads((out / chk.KEY).read_text(encoding="utf-8"))["records"]
        a = type("A", (), {"out": str(out)})()
        first = chk.cmd_report(a)
        assert first["verdict"].startswith("OPEN") and first["packet_comparison"]["disagreements"] == 0, first
        def fill(judge):
            wb = load_workbook(out / chk.WORKBOOK)
            ws = wb["Disagreements"]
            head = [c.value for c in ws[1]]
            for row in ws.iter_rows(min_row=2):
                rid = next(k for k in key if k.startswith(str(row[0].value)))
                for col in "XY":
                    row[head.index(f"REVIEW_{col}")].value = judge(key[rid][col])
            wb.save(out / chk.WORKBOOK)
        fill(lambda m: "CORRECT" if m == "gpt-6.1-terra" else "WRONG")
        rep = chk.cmd_report(a)
        assert rep["verdict"].startswith("ADOPT") and rep["checks"]["A1_route_agreement"], rep
        fill(lambda m: "WRONG" if m == "gpt-6.1-terra" else "CORRECT")
        rep = chk.cmd_report(a)
        assert rep["verdict"].startswith("KEEP") and not rep["checks"]["A2_candidate_correct_at_least_base"], rep
        assert (out / "PHASE2_CHECK_REPORT.md").exists()
        # 18.11.2026: a workbook filled outside and copied back: a missing row is open, a renamed sheet stops the report
        saved = (out / chk.WORKBOOK).read_bytes()
        wb = load_workbook(out / chk.WORKBOOK)
        wb["Disagreements"].delete_rows(2)
        wb.save(out / chk.WORKBOOK)
        rep = chk.cmd_report(a)
        assert rep["verdict"].startswith("OPEN"), rep
        wb = load_workbook(out / chk.WORKBOOK)
        wb["Disagreements"].title = "Review"
        wb.save(out / chk.WORKBOOK)
        try:
            chk.cmd_report(a)
            raise AssertionError("a workbook without the Disagreements sheet must stop the report")
        except SystemExit as exc:
            assert "Disagreements" in str(exc)
        (out / chk.WORKBOOK).write_bytes(saved)
        assert chk.cmd_report(a)["verdict"].startswith("KEEP")
        # packet comparison with a difference: the quota sample excludes a record that all atoms keep
        imp = out / "packet_arm" / "imported" / "phase2_fulltext_master.jsonl"
        rows = [json.loads(x) for x in imp.read_text(encoding="utf-8").splitlines() if x.strip()]
        flip = next(r for r in rows if (r.get("fulltext_gate") or {}).get("S0_pass"))
        flip["fulltext_gate"] = {**flip["fulltext_gate"], "S0_pass": False, "exclude_code": "EX2"}
        flip["routing"] = {**(flip.get("routing") or {}), "analytic_routes": [], "disposition": "EXCLUDED"}
        _w(imp, rows)
        (out / "packet_compare_summary.json").unlink()
        psum = chk._compare_arm(out, man, "packet")
        assert psum["disagreements"] == [flip["record_id"]] and (out / chk.ARMS["packet"]["workbook"]).exists()
        pkey = json.loads((out / chk.ARMS["packet"]["key"]).read_text(encoding="utf-8"))["records"]
        assert chk.cmd_report(a)["verdict"].startswith("OPEN"), "an open packet review keeps the check open"
        wb = load_workbook(out / chk.ARMS["packet"]["workbook"])
        ws = wb["Disagreements"]
        head = [c.value for c in ws[1]]
        for col in "XY":
            ws.cell(row=2, column=head.index(f"REVIEW_{col}") + 1).value = "WRONG" if pkey[flip["record_id"]][col] == "quota_sample" else "CORRECT"
        wb.save(out / chk.ARMS["packet"]["workbook"])
        rep = chk.cmd_report(a)
        pc = rep["packet_comparison"]
        assert rep["verdict"].startswith("KEEP") and pc["false_exclusions_in_disagreements"] == {"all_atoms": 0, "quota_sample": 1}, rep
        md = (out / "PHASE2_CHECK_REPORT.md").read_text(encoding="utf-8")
        assert "Paket: alle Atome gegen die alte Quoten-Stichprobe" in md
        text = " ".join(str(c.value) for ws in load_workbook(out / chk.ARMS["packet"]["workbook"]) for row in ws.iter_rows() for c in row if c.value)
        assert "quota" not in text and "all_atoms" not in text and "gpt-" not in text, "the packet workbook is blind too"
        # blinding: the workbook names no model
        wb = load_workbook(out / chk.WORKBOOK)
        text = " ".join(str(c.value) for ws in wb for row in ws.iter_rows() for c in row if c.value)
        assert "gpt-" not in text and "terra" not in text, "model names must not be in the review workbook"
    ok(f"S500 Phase-2 check end to end on the A/B data: sample frozen, same agreement as the A/B report "
       f"(routes {summary['agreement']['routes']}), packet comparison exported/imported, re-export stops, rule gives OPEN/ADOPT/KEEP, workbook blind")


def test_rq3_rc8_d40_and_frozen_rc7_copy() -> None:
    """Codebook rc8 freeze, D40: the pipeline RQ3 extractor has the J7 values; the frozen rc7 copy for the A/B arms
    still builds the prompt and schema of the A/B base run's requests byte for byte."""
    import importlib.util
    def load(path: Path, name: str):
        spec = importlib.util.spec_from_file_location(name, path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    new = load(HERE / "phase3_extract_rq3_field_evolution.py", "rq3_rc8")
    old = load(HERE / "ab_test" / "legacy_rc7" / "phase3_extract_rq3_field_evolution.py", "rq3_rc7_frozen")
    assert {"conceptual_argumentation", "comparative_artifact_analysis"} <= set(new.METHOD) and "from_reactive_to_proactive" in new.CLAIMED_SHIFT
    assert not ({"conceptual_argumentation", "comparative_artifact_analysis"} & set(old.METHOD))
    assert new.METHOD[-2:] == ["other", "unclear"] and new.CLAIMED_SHIFT[-1] == "other"
    req_file = HERE.parent / "results" / "ab_rc7_20261105_grobid" / "10_phase3_rq3" / "phase3_rq3_openai_batch.jsonl"
    if req_file.exists():
        body = json.loads(req_file.read_text(encoding="utf-8").splitlines()[0])["body"]
        sys_msg = next(x for x in body["input"] if x.get("role") in ("system", "developer"))
        text = sys_msg["content"] if isinstance(sys_msg["content"], str) else sys_msg["content"][0]["text"]
        assert old.SYSTEM_PROMPT == text and new.SYSTEM_PROMPT != text
        assert json.dumps(old.schema(), sort_keys=True) == json.dumps(body["text"]["format"]["schema"], sort_keys=True)
    ok("rc8 D40: RQ3 vocabulary from J7 in the extractor; frozen rc7 copy = A/B base run prompt and schema byte for byte")


def test_s500_start_script() -> None:
    """START_S500_RUN.ps1 + helper window: ASCII/CRLF rules, parse, the commands and step IDs it relies on exist,
    models come from the version file, the S500 list is checked against its manifest, second coder per protocol."""
    import hashlib
    import re
    import shutil
    root = HERE.parent
    start = (root / "START_S500_RUN.ps1").read_text(encoding="ascii")
    watch = (HERE / "ab_test" / "phase2_check_watch.ps1").read_text(encoding="ascii")
    cmd = (root / "START_S500_RUN.cmd").read_bytes()
    assert b"\r\n" in cmd and b"START_S500_RUN.ps1" in cmd
    attrs = (root / ".gitattributes").read_text(encoding="utf-8")
    assert "START_S500_RUN.ps1 text eol=crlf" in attrs and "protocol/S500_wave1/** -text" in attrs
    runner = (HERE / "RUN_CTIpedia_FULL_ONECLICK_EX569.ps1").read_text(encoding="ascii")
    for sid in ("14_phase2_import", "35_final_review_bundle"):
        assert sid in start + watch and f'-StepId "{sid}"' in runner, sid
    manifest = json.loads((root / "protocol" / "S500_wave1" / "S500_sample_manifest.json").read_text(encoding="utf-8"))
    sha = hashlib.sha256((root / "protocol" / "S500_wave1" / "S500_ids.txt").read_bytes()).hexdigest()
    assert sha == manifest["ids_sha256"] and f'$S500_SHA = "{sha}"' in start
    # models only from the version file, never hard-coded in the start script
    assert "default_models" in start and not re.search(r"gpt-\d", start), "model names belong in PIPELINE_VERSION_CURRENT.json"
    assert '$env:CTIPEDIA_VALUE_CITATIONS = "1"' in start and '$SNOWBALL_ITERATIONS = "0"' in start
    # the commands it calls exist with these options
    bl7 = (HERE / "build_l7_pilot_inputs.py").read_text(encoding="utf-8")
    assert all(f'"{o}"' in bl7 for o in ("--ids", "--pdf-dir", "--run-name", "--output-dir"))
    assert '"--openai-model"' in (HERE / "check_environment.py").read_text(encoding="utf-8")
    sc = (HERE / "RUN_CLAUDE_SECOND_CODER.ps1").read_text(encoding="ascii")
    assert "[switch]$FullSecondCoding" in sc and '$Stages = @($Stages | ForEach-Object { $_ -split "," }' in sc
    assert "-Stages phase1,phase2 -FullSecondCoding" in start and "-Stages phase3_rq1,phase3_rq2,phase3_rq3" in start
    assert '"--l1-reference-jsonl",(Join-Path $RUN "18_validation_sample' in sc and '$VALIDATION = Join-Path $RUN "18_validation_sample"' in runner
    for c in ("all", "report"):
        assert f'@("{c}")' in start + watch, c
    for wb in ("PHASE2_CHECK_REVIEW_blinded.xlsx", "PHASE2_PACKET_CHECK_REVIEW_blinded.xlsx"):
        assert wb in start and wb in watch, wb
    assert "[string](Read-Host" in start, "a closed input must not count as a yes"
    # re-audit N05: run name, guide and decisions name codebook rc9; a run begun under the rc8 name is not continued
    assert '$RUN_NAME            = "s500_wave1_rc9"' in start and 'results\\s500_wave1_rc8_grobid\\_orchestrator\\steps' in start
    guide = (root / "protocol" / "S500_Run_Anleitung_2026-11-09.md").read_text(encoding="utf-8")
    assert "results\\s500_wave1_rc9_grobid" in guide and "_validation_s500_rc9" in guide and "--guide rc9" in guide
    assert guide.count("s500_wave1_rc8") == 1 and "_validation_s500_rc8" not in guide and "--guide rc8" not in guide, "rc8 only in the guard note"
    assert "Codebook_v4_rc9_freeze_2026-11-10.md" in guide and "d41_origin_validation.py sheet" in guide and "chunker-regression" in guide
    decisions = (root / "protocol" / "Model_Decisions_S500_2026-11-09.md").read_text(encoding="utf-8")
    assert "`prompt8_rc9`" in decisions and "v4.0, rc9" in decisions and "Codebook_v4_rc9_freeze_2026-11-10.md" in decisions
    rc = (HERE / "ab_test" / "recall_check.py").read_text(encoding="utf-8")
    assert 'choices=["rc7", "rc8", "rc9"]' in rc
    # re-audit N06: environment and test report per commit, SKIPs counted, logs per commit, XML smoke test of the 6 S500 XMLs
    for needle in ("PREFLIGHT_REPORT_", "pip freeze --all", "python -VV", "$PSVersionTable.PSVersion", "/api/version", "'^\\s*SKIP\\b'",
                   "with_skips", "Join-Path $preDir $COMMIT", "s500_xml_smoke.py", "xml_smoke_"):
        assert needle in start, needle
    # 17.11.2026 (S500 host: one suite hung for good): each suite has a time limit, a hung one is ended with its children
    for needle in ("$proc.WaitForExit([int]($selftestMaxMinutes * 60000))", "$proc.Kill($true)", "ZEITLIMIT", "Zeitlimit $selftestMaxMinutes Minuten"):
        assert needle in start, needle
    report_at = start.index('$envReport = Join-Path $preDir ("PREFLIGHT_REPORT_" + $COMMIT')  # 2c reads older reports before
    assert report_at > start.index("check_environment.py") > start.index("s500_xml_smoke.py"), \
        "the report comes after GROBID and the environment check, the XML test after the inputs"
    assert report_at < start.index("RUN_CTIpedia_FULL_ONECLICK_EX569.ps1"), "report before the first API call"
    if shutil.which("pwsh"):
        for path in (root / "START_S500_RUN.ps1", HERE / "ab_test" / "phase2_check_watch.ps1", HERE / "RUN_CLAUDE_SECOND_CODER.ps1"):
            ps = ("$t=$null;$e=$null;[void][System.Management.Automation.Language.Parser]::ParseFile('" + str(path) +
                  "',[ref]$t,[ref]$e);$e.Count")
            out = subprocess.run(["pwsh", "-NoProfile", "-Command", ps], capture_output=True, text=True)
            assert out.stdout.strip() == "0", (path.name, out.stdout, out.stderr)
    ok("S500 start script: list hash, models from the version file, step IDs, commands, second coder per protocol, scripts parse")


def test_second_coder_l1_records() -> None:
    """Protocol section 4: the Phase-3 second-coder sample contains every record of the L1 validation sample."""
    with tempfile.TemporaryDirectory() as d:
        t = Path(d)
        req = _w(t / "r.jsonl", [{"custom_id": f"rq2:{i:05d}_x", "body": {"input": [{"role": "user", "content": [{"type": "input_text", "text": "x"}]}]}}
                                 for i in range(400)])
        l1 = _w(t / "l1.jsonl", [{"unit": u, "record_id": f"{i:05d}_x"} for u, i in (("RQ2", 3), ("RQ2", 399), ("RQ1", 5), ("RQ2", 9999))])
        base = [sys.executable, str(HERE / "claude_sample_records.py"), "--request-jsonl", str(req), "--stage", "phase3_rq2"]
        subprocess.run(base + ["--output-dir", str(t / "a")], check=True, capture_output=True)
        subprocess.run(base + ["--output-dir", str(t / "b"), "--l1-reference-jsonl", str(l1)], check=True, capture_output=True)
        a = set((t / "a" / "selected_ids.txt").read_text().split())
        b = set((t / "b" / "selected_ids.txt").read_text().split())
        man = json.loads((t / "b" / "sample_manifest.json").read_text(encoding="utf-8"))
        assert len(a) == 150 and a <= b and {"00003_x", "00399_x"} <= b and man["l1_records_added"] == 2
        assert b - a <= {"00003_x", "00399_x"}, "only RQ2 records of the L1 sample in the frame are added"
    ok("second coder: Phase-3 sample = seeded 20 % / >= 150 plus the L1 validation records of that RQ")


def test_codex_fixes_07_08_11() -> None:
    """Fixes made during the A/B run (commits c0142fb, 7657e3e, 18af1e3) had no tests."""
    import argparse
    from unittest import mock
    # 18af1e3 RQ1: adverb before 'refers to', closing quote before ', which', 'with the term CTI we refer to'
    import phase3_extract_rq1_definitions as rq1
    for text in ("Cyber threat intelligence instead refers to evidence-based knowledge about threats.",
                 "With the term CTI we refer to knowledge about adversaries and their methods.",
                 "This work studies \u2018cyber threat intelligence\u2019, which is defined as actionable knowledge about threats."):
        assert rq1._is_explicit_definition(text), text
    for text in ("CTI is important for defenders.", "With the term CTI we mean many things in this paper"):
        assert not rq1._is_explicit_definition(text), text
    # 7657e3e RQ3 validator: an explicit field claim with an explicit comparison baseline is valid in current-state wording
    import slr_models as m
    base = {"id": 1, "evidence_level": "EXPLICIT_FIELD_CLAIM", "temporal_orientation": "current_state", "study_role": "primary_empirical",
            "ai_ml_llm_present": False, "evidence_atom_ids": ["A0001"], "research_method": ["survey_questionnaire"]}
    m.RQ3EvolutionInstance(**base, temporal_basis="explicit_year_comparison", comparison_baseline="the 2015 edition of the same survey")
    for bad in ({"temporal_basis": "explicit_year_comparison"}, {"temporal_basis": "none", "comparison_baseline": "earlier study"}):
        try:
            m.RQ3EvolutionInstance(**base, **bad)
            raise AssertionError(f"must fail: {bad}")
        except ValueError as exc:
            assert "explicit field claim" in str(exc), exc
    # c0142fb OCR_RETRY: --force-ocr replaces a defective text layer; caption pages are chunked without filter; a
    # remaining gap stops the rescue
    import phase2_apply_fulltext_rescue as resc
    with tempfile.TemporaryDirectory() as d:
        pdf = Path(d) / "x.pdf"
        pdf.write_bytes(b"%PDF-1.4")
        args = argparse.Namespace(ocr_executable="ocrmypdf", output_dir=d, max_pages_to_scan=0, pdf_backend="auto", min_chars=0,
                                  min_english_ratio=0.0, grobid_context=None, unfiltered_pages=set())
        calls: list[set] = []
        def fake_chunks(rec, path, a, ctx, **kw):
            calls.append(set(a.unfiltered_pages))
            missing = [] if a.unfiltered_pages else [{"page": 3, "caption": "Table 2"}]
            return [{"chunk_id": "C00001", "page": 1, "text": "t"}], {"captions_missing": missing, "coverage_status": "PASS"}, {}
        with mock.patch.object(resc.shutil, "which", return_value="ocrmypdf"), \
             mock.patch.object(resc.subprocess, "run") as run, \
             mock.patch.object(resc, "extract_document_pages_for_evidence", return_value=([{"page": 1, "text": "t"}], "pymupdf", None)), \
             mock.patch.object(resc, "extract_record_chunks", side_effect=fake_chunks), \
             mock.patch.object(resc, "detect_container_signals", return_value={}), \
             mock.patch.object(resc, "clean_record", side_effect=lambda rec, ch, st, **kw: {"record_id": rec.get("record_id"), "stats": st}):
            out = resc.extract_for_action({"record_id": "X", "pdf_path": str(pdf)}, "OCR_RETRY", {}, args)
            cmd = run.call_args[0][0]
            assert "--force-ocr" in cmd and "--skip-text" not in cmd, cmd
            assert calls == [set(), {3}] and out[0]["stats"]["captions_missing"] == [], calls
            calls.clear()
            def still_missing(rec, path, a, ctx, **kw):
                return [{"chunk_id": "C00001", "page": 1, "text": "t"}], {"captions_missing": [{"page": 3, "caption": "T"}], "coverage_status": "PASS"}, {}
            with mock.patch.object(resc, "extract_record_chunks", side_effect=still_missing):
                try:
                    resc.extract_for_action({"record_id": "X", "pdf_path": str(pdf)}, "OCR_RETRY", {}, args)
                    raise AssertionError("a remaining caption gap must stop the OCR retry")
                except RuntimeError as exc:
                    assert "missing captions" in str(exc)
    ok("Codex fixes 07./08.11.: RQ1 definition patterns, RQ3 validator with comparison baseline, OCR_RETRY (--force-ocr, caption pages)")


def test_f06_round1_all_atoms() -> None:
    """F06 (decision 09.11.2026): round 1 of Phase 2 gets every released atom, so no full-text exclusion rests on a
    sample; round 2 then sends nothing except review-requested full rechecks; the runner sets the flag; the
    retention check names how much evidence an exclusion rests on. Checked on the A/B run's inputs (offline)."""
    run = HERE.parent / "results" / "ab_rc7_20261105_grobid"
    for name in ("RUN_CTIpedia_FULL_ONECLICK_EX569.ps1", "RUN_CTIpedia_30_ONECLICK_EX569.ps1"):
        text = (HERE / name).read_text(encoding="ascii")
        block = text[text.index("$PHASE2_PACKET_ARGS = @("):text.index("# rc6 EVIDENCE LIMITS")]
        assert '"--round1-all-atoms")' in block, name
    if not (run / "04_evidence_atoms_reviewed" / "phase2_evidence_atoms_CONTINUE.jsonl").exists():
        skip("F06 export check: A/B data not in this checkout")
        return
    packet = ["--max-packet-chars", "90000", "--max-atom-chars", "1000", "--max-s0-atoms", "30", "--max-rq1-atoms", "40",
              "--max-rq2-creation-atoms", "30", "--max-rq2-sharing-atoms", "30", "--max-rq2-usage-atoms", "30",
              "--max-rq2-feedback-atoms", "20", "--max-rq3-atoms", "60", "--max-general-atoms", "20"]
    atoms = run / "04_evidence_atoms_reviewed" / "phase2_evidence_atoms_CONTINUE.jsonl"
    common = [sys.executable, str(HERE / "phase2_fulltext_gate_v2_budgeted.py"), "--phase1-master", str(run / "01_input_150" / "phase1_master_150_mapped.jsonl"),
              "--manual-pdf-map", str(run / "00_phase0_identity" / "phase2_manual_pdf_map_selected.csv"), "--evidence-atoms-jsonl", str(atoms),
              "--model", "gpt-5.6-terra", "--service-tier", "auto", "--max-output-tokens", "4500"]
    with tempfile.TemporaryDirectory() as d:
        t = Path(d)
        for sub, extra in (("sample", []), ("all", ["--round1-all-atoms"])):
            subprocess.run(common + ["--pdf-dir", str(t / "pdfs"), "--output-dir", str(t / sub), "--mode", "export", "--write-batch-jsonl"] + packet + extra,
                           check=True, capture_output=True, text=True)
        prep = {k: [json.loads(x) for x in (t / k / "phase2_prepared_records.jsonl").read_text(encoding="utf-8").splitlines()] for k in ("sample", "all")}
        cov = lambda rows: (sum(r["phase2_packet"]["atoms_in_packet"] for r in rows), sum(r["phase2_packet"]["atoms_available"] for r in rows))
        s_in, s_av = cov(prep["sample"])
        a_in, a_av = cov(prep["all"])
        assert s_in < s_av and a_in == a_av == s_av, (s_in, s_av, a_in, a_av)
        assert all(r["phase2_packet"]["packet_selection"].endswith("_all") and not r["phase2_packet"]["atoms_dropped_for_budget"] for r in prep["all"])
        # round 2 after an all-atom round 1: nothing left to add for records that stay
        r2 = common + ["--pdf-dir", str(t / "pdfs"), "--output-dir", str(t / "r2"), "--round", "2",
                       "--round1-master", str(run / "06_phase2_gate_imported" / "phase2_fulltext_master.jsonl"),
                       "--round1-prepared", str(t / "all" / "phase2_prepared_records.jsonl"), "--mode", "export"] + packet + ["--round1-all-atoms"]
        subprocess.run(r2, check=True, capture_output=True, text=True)
        batch = t / "r2" / "phase2_openai_batch.jsonl"
        assert not batch.exists() or not batch.read_text(encoding="utf-8").strip(), "round 2 must send nothing after an all-atom round 1"
        # retention check: the label says how much evidence an exclusion rests on
        for sub in ("sample", "all"):
            # without round 2 the kept records of the quota sample miss atoms (exit 3, FAIL rows); with every atom: PASS
            res = subprocess.run([sys.executable, str(HERE / "evidence_retention_check.py"), "--stage", "phase2_complete", "--atoms-jsonl", str(atoms),
                                  "--round1-prepared", str(t / sub / "phase2_prepared_records.jsonl"),
                                  "--round1-master", str(run / "06_phase2_gate_imported" / "phase2_fulltext_master.jsonl"),
                                  "--output-dir", str(t / f"ret_{sub}")], capture_output=True, text=True)
            assert res.returncode == (3 if sub == "sample" else 0), (sub, res.returncode, res.stderr[-300:])
        def labels(sub: str) -> list[str]:
            rows = _xlsx_rows(t / f"ret_{sub}" / "phase2_complete_retention_check.xlsx", "retention")
            col = list(rows[0]).index("check")
            return [str(r[col]) for r in rows[1:] if str(r[col]).startswith("excluded")]
        assert labels("sample") and any("on a sample" in x and "(F06)" in x for x in labels("sample")), labels("sample")
        assert labels("all") and all(x == "excluded after round 1: all released atoms seen" for x in labels("all")), labels("all")
        # audit 10.11.2026: the invariant holds for every input; a packet above the ceiling stops before anything is written
        res = subprocess.run(common + ["--pdf-dir", str(t / "pdfs"), "--output-dir", str(t / "tight"), "--mode", "export", "--write-batch-jsonl"]
                             + packet + ["--round1-all-atoms", "--round2-max-packet-chars", "60000"], capture_output=True, text=True)
        assert res.returncode != 0 and "rc8 F06" in (res.stderr + res.stdout) and "Nothing was cut" in (res.stderr + res.stdout), res.stderr[-400:]
        assert not (t / "tight" / "phase2_openai_batch.jsonl").exists(), "nothing may be written for the API"
    ok(f"F06: round 1 with every atom ({a_in}/{a_av} on the A/B inputs, quota sample {s_in}/{s_av}); round 2 sends nothing; "
       "runner flag set; retention check names the evidence an exclusion rests on; an over-long packet stops before the API")


def test_all_atoms_invariant_unit() -> None:
    """Audit 10.11.2026 (F02 of that audit): with take_all and allow_drop=False no atom ever leaves, also above the
    limit (reported as packet_over_budget); the quota sample keeps its budget behaviour. The runners pass the ceiling
    as a packet argument so every rebuild (import, round 2, second coder, Phase-2 check) uses the same one."""
    import argparse
    import phase2_fulltext_gate_v2_budgeted as g
    args = argparse.Namespace(max_packet_chars=90000, max_atom_chars=1000, max_s0_atoms=30, max_rq1_atoms=40,
                              max_rq2_creation_atoms=30, max_rq2_sharing_atoms=30, max_rq2_usage_atoms=30,
                              max_rq2_feedback_atoms=20, max_rq3_atoms=60, max_general_atoms=20)
    atoms = [{"atom_id": f"A{i:04d}", "page": 1 + i // 10, "text": f"Atom {i} " + "cyber threat intelligence sharing " * 25,
              "roles": ["rq2_sharing"], "relevance": 1.0 - i / 1000, "protected": i < 3} for i in range(400)]
    _, full = g.build_evidence_packet({}, atoms, args, take_all=True, max_chars=50000, allow_drop=False)
    assert full["atoms_in_packet"] == 400 and full["atoms_dropped_for_budget"] == 0 and full["packet_over_budget"], full["packet_chars"]
    _, cut = g.build_evidence_packet({}, atoms, args, take_all=True, max_chars=50000)
    assert cut["atoms_dropped_for_budget"] > 0 and cut["protected_in_packet"] == 3, "the old budget path still drops unprotected atoms"
    src = (HERE / "phase2_fulltext_gate_v2_budgeted.py").read_text(encoding="utf-8")
    assert "max_chars=args.round2_max_packet_chars, allow_drop=False" in src, "round 2 never drops either"
    for name in ("RUN_CTIpedia_FULL_ONECLICK_EX569.ps1", "RUN_CTIpedia_30_ONECLICK_EX569.ps1"):
        text = (HERE / name).read_text(encoding="ascii")
        assert '$PHASE2_PACKET_ARGS += @("--round2-max-packet-chars",[string]$PHASE2_ROUND2_MAX_PACKET_CHARS)' in text, name
        assert "$env:CTIPEDIA_PHASE2_MAX_PACKET_CHARS" in text, name
        assert text.index("$PHASE2_PACKET_ARGS += @(") < text.index("$evidencePolicyText"), "ceiling in the policy's packet args"
    start = (HERE.parent / "START_S500_RUN.ps1").read_text(encoding="ascii")
    assert '$PHASE2_MAX_PACKET_CHARS = ""' in start and "CTIPEDIA_PHASE2_MAX_PACKET_CHARS" in start
    assert "--untracked-files=all -- pipeline" in start, "untracked code in pipeline/ is checked before the first step"
    ok("all-atoms invariant: no atom dropped for any input (over-long = stop), round 2 too; one ceiling for every rebuild; untracked code checked")


def test_d41_rq2_instance_origin() -> None:
    """rc9 D41 (preflight audit 10.11.2026): every RQ2 instance names its origin; only the paper's own processes enter
    Phase 4, bridges, concept vectors and integration; referenced works are listed apart and grouped by name.
    End to end on the reviewed A/B master with the origins labelled as checked by hand on 10.11.2026."""
    import shutil
    import phase3_extract_rq2_process_instances as rq2
    from pipeline_contracts import is_own_process, own_processes
    sch = rq2.schema()
    item = sch["properties"]["process_instances"]["items"]
    assert {"instance_origin", "origin_reference"} <= set(item["required"])
    assert item["properties"]["instance_origin"]["enum"] == rq2.INSTANCE_ORIGINS
    imp = rq2.import_schema({"schema": sch})["schema"]["properties"]["process_instances"]["items"]["required"]
    assert "instance_origin" not in imp and "origin_reference" not in imp, "answers before rc9 are imported"
    assert "instance_origin: where the process comes from" in rq2.SYSTEM_PROMPT and rq2.PROMPT_VERSION.endswith("prompt8_rc9")
    # postprocess: invalid -> unclear; missing (answers before rc9) stays absent; a valid value is kept
    def one(origin: Any, ref: Any = None) -> dict:
        inst = {"id": 1, "process_instance_type": "designed_workflow", "instance_description": "x", "cti_link_evidence_atom_ids": ["A1"],
                "evidence_atom_ids": ["A1"], "transformation_activities": ["collection"],
                "process_relations": [{"source": "analyst", "source_type": "actor", "relation": "produces", "target": "report", "target_type": "artifact", "evidence_atom_ids": ["A1"]}]}
        if origin is not ...:
            inst["instance_origin"] = origin
            inst["origin_reference"] = ref
        res = rq2.postprocess({"record_id": "R", "process_instances": [inst], "paper_level_process_summary": {}}, {})
        return res
    legacy = one(...)["process_instances"][0]
    assert "instance_origin" not in legacy and is_own_process(legacy), "answers before rc9 stay as they were and count as before"
    assert one("made_up")["process_instances"][0]["instance_origin"] == "unclear"
    r = one("referenced_work", "  SystemX ")
    assert r["process_instances"][0]["instance_origin"] == "referenced_work" and r["process_instances"][0]["origin_reference"] == "SystemX"
    assert r["paper_level_process_summary"]["instances_by_origin"]["referenced_work"] == 1
    assert is_own_process({}) and is_own_process({"instance_origin": "own_contribution"}) and not is_own_process({"instance_origin": "unclear"})
    master = HERE.parent / "results" / "ab_rc7_20261105_grobid" / "12_phase3_cross_rq_bridge_reviewed" / "phase3_codebook_master_with_cross_rq_bridge_CONTINUE.jsonl"
    if not master.exists():
        skip("D41 Phase-4 check: A/B data not in this checkout")
        return
    labels = {"05392": {2: ("referenced_work", "STIXnet"), 3: ("referenced_work", "aCTIon"), 4: ("background_description", None)},
              "02859": {2: ("background_description", None), 3: ("background_description", None)},
              "05711": {1: ("referenced_work", "AGIR"), 2: ("referenced_work", "AttacKG"), 3: ("referenced_work", "K-CTIAA"), 4: ("referenced_work", "LLM-TIKG")},
              "01182": {1: ("referenced_work", "CIF")}}
    rows = [json.loads(x) for x in master.read_text(encoding="utf-8").splitlines() if x.strip()]
    total = sum(len(r.get("rq2_process_instances") or []) for r in rows)
    for r in rows:
        for p in r.get("rq2_process_instances") or []:
            n = int(str(p["process_instance_id"]).rsplit(":P", 1)[1])
            p["instance_origin"], p["origin_reference"] = labels.get(r["record_id"][:5], {}).get(n, ("own_contribution", None))
    non_own = sum(len(v) for v in labels.values())
    with tempfile.TemporaryDirectory() as d:
        t = Path(d)
        labelled = _w(t / "master.jsonl", rows)
        outs = {}
        for name, src in (("legacy", master), ("d41", labelled)):
            subprocess.run([sys.executable, str(HERE / "phase4_rq2_build_intelligence_production_model.py"), "--phase3-master", str(src),
                            "--output-dir", str(t / name)], check=True, capture_output=True, text=True)
            outs[name] = json.loads((t / name / "rq2_cti_intelligence_production_meta_model.json").read_text(encoding="utf-8"))
        assert outs["legacy"]["evidence_base"]["process_instances"] == total, "masters before rc9 count as before"
        d41 = outs["d41"]
        assert d41["evidence_base"]["process_instances"] == total - non_own and d41["evidence_base"]["process_instances_not_own"] == non_own, d41["evidence_base"]
        assert d41["instances_by_origin"] == {"own_contribution": total - non_own, "referenced_work": 7, "background_description": 3}, d41["instances_by_origin"]
        assert sum(d41["observed_pathway_counts"].values()) == total - non_own
        refs = _xlsx_rows(t / "d41" / "rq2_referenced_works.xlsx")[1:]
        assert len(refs) == 7 and all(r for r in refs), refs
        arts = {json.loads(x)["record_id"][:5]: json.loads(x) for x in (t / "d41" / "rq2_record_artifacts.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()}
        assert len(arts["05392"]["process_instance_ids"]) == 1 and len(arts["05392"]["non_own_process_instance_ids"]) == 3
        assert arts["05711"]["process_instance_ids"] == [] and len(arts["05711"]["non_own_process_instance_ids"]) == 4
        assert len(own_processes(next(r for r in rows if r["record_id"].startswith("02859")))) == 1
    for name in ("phase3_build_cross_rq_bridge.py", "phase3_build_shared_concept_vector.py", "phase4_build_cross_rq_integration.py"):
        src = (HERE / name).read_text(encoding="utf-8")
        assert "own_processes(" in src and 'row.get("rq2_process_instances") or []' not in src and 'base.get("rq2_process_instances") or []' not in src, name
    ok(f"D41: origin in prompt, schema, import and review; Phase 4 on the A/B master counts {total - non_own} own of {total} instances, "
       f"lists {non_own} apart (7 referenced works by name, 3 background); bridges, concept vectors and integration use own processes")


_RQ2_ATOMS = [{"atom_id": "A0001", "page": 1, "section_hint": "method", "rq_hint": "rq2_creation", "support_roles": ["rq2_creation"],
               "text": "Our platform collects indicators from partner feeds and enriches them into threat reports."},
              {"atom_id": "A0002", "page": 6, "section_hint": "related work", "rq_hint": "rq2_creation", "support_roles": ["rq2_creation"],
               "text": "STIXnet extracts entities from reports and builds STIX bundles for sharing."}]


def _rq2_answer(rid: str, origin: Any = ..., ref: Any = None) -> dict:
    inst = {"id": 1, "process_instance_type": "platform_workflow", "process_scope": "technical_system",
            "instance_description": "The platform collects and enriches indicators into reports.", "triggers": [], "input_sources": [],
            "transformation_activities": ["collection", "enrichment"], "artifacts": [], "actors": [], "intended_consumers": [],
            "information_requirements": [], "requirement_types": [], "sharing_mechanisms": [], "governance_conditions": [], "barriers": [],
            "usage_contexts": [], "decisions_actions": [], "outcomes": [], "claimed_benefits": [],
            "feedback_sources": [], "feedback_mechanisms": [], "feedback_target": None, "feedback_scope": "none",
            "process_relations": [{"source": "platform", "source_type": "system", "relation": "produces", "target": "threat report",
                                   "target_type": "artifact", "evidence_atom_ids": ["A0001"]}],
            "intelligence_transformation_claim": "implicit_transformation_to_intelligence", "transformation_modes": ["enrichment"],
            "cti_link_evidence_atom_ids": ["A0001"], "evidence_atom_ids": ["A0001"], "cell_evidence": [], "value_atoms": [],
            "confidence": "MEDIUM", "notes": None}
    if origin is not ...:
        inst["instance_origin"], inst["origin_reference"] = origin, ref
    return {"record_id": rid, "paper_meta": {"paper_type": "design_science", "cti_centrality": "core"},
            "paper_level_process_summary": {"models_referenced": [], "contribution_modes": ["proposes_new"], "evaluation_present": False,
                                            "evaluation_scope": "none", "evaluation_object": None, "evaluation_evidence_atom_ids": [],
                                            "quality_dimensions": [], "quality_scope": [], "confidence": "MEDIUM", "notes": None},
            "process_instances": [inst], "rq2_notes": None}


def _batch_line(custom_id: str, answer: dict) -> dict:
    return {"custom_id": custom_id, "response": {"status_code": 200, "body": {
        "status": "completed", "output": [{"type": "message", "content": [{"type": "output_text", "text": json.dumps(answer)}]}]}}}


def test_n01_rq2_import_provenance() -> None:
    """Re-audit N01 (10.11.2026): whether an RQ2 answer must carry instance_origin is decided by the request it
    answers (prompt version in the batch request file), not by whether the field is there. An answer to an rc9
    request without the field is quarantined; an answer to an rc8 request is imported as legacy (counted as
    before D41); a record imported from an rc9 request never counts an instance without origin as own."""
    import os
    import phase3_extract_rq2_process_instances as rq2
    from pipeline_contracts import is_own_process, own_processes, rq2_synthesis_status
    assert rq2.origin_required(rq2.PROMPT_VERSION) and rq2.origin_required(rq2.PROMPT_VERSION + "_noD33")
    assert not rq2.origin_required("phase3_rq2_process_instances_v4_prompt7_rc8")
    assert not rq2.origin_required("phase3_rq2_process_instances_v4_prompt5_rc7") and not rq2.origin_required("legacy_without_prompt_cache_key")
    assert rq2.origin_required(None) and rq2.origin_required(""), "no known request: the import's own (rc9) requests"
    # unit: postprocess with the import flag raises, the review re-run of an rc9 record sets unclear
    try:
        rq2.postprocess(_rq2_answer("R"), {"rq2_instance_origin_required": True, "rq2_request_prompt_version": rq2.PROMPT_VERSION})
        raise AssertionError("an rc9 answer without instance_origin must not be imported")
    except ValueError as exc:
        assert "N01" in str(exc) and "instance_origin" in str(exc)
    rev = rq2.postprocess({**_rq2_answer("R"), "rq2_instance_origin_required": True}, {})
    assert rev["process_instances"][0]["instance_origin"] == "unclear"
    legacy = rq2.postprocess(_rq2_answer("R"), {"rq2_instance_origin_required": False})
    assert "instance_origin" not in legacy["process_instances"][0]
    assert not is_own_process({}, origin_required=True) and is_own_process({}) and is_own_process({"instance_origin": "own_contribution"}, True)
    row = {"rq2_status": "extracted", "rq2_instance_origin_required": True, "rq2_process_instances": [{"process_instance_id": "x:P001"}]}
    assert own_processes(row) == [] and rq2_synthesis_status(row) == "no_own_process"
    assert own_processes({**row, "rq2_instance_origin_required": False}) and rq2_synthesis_status({**row, "rq2_instance_origin_required": False}) == "own_process"
    # end to end: export writes the rc9 requests, the import reads their prompt version
    env = {**os.environ, "PYTHONPATH": str(HERE)}
    with tempfile.TemporaryDirectory() as d:
        t = Path(d)
        p2row = lambda rid: {"record_id": rid, "title": f"T {rid}", "fulltext_gate": {"S0_pass": True, "exclude_code": None},  # noqa: E731
                             "routing": {"disposition": "ANALYTIC_KEEP", "analytic_routes": ["A2"]}}
        p2 = _w(t / "p2.jsonl", [p2row("11111_one"), p2row("22222_two")])
        atoms = _w(t / "atoms.jsonl", [{"record_id": "11111_one", "atoms": _RQ2_ATOMS}, {"record_id": "22222_two", "atoms": _RQ2_ATOMS}])
        out = t / "rq2"
        base = [sys.executable, "-W", "ignore", str(HERE / "phase3_extract_rq2_process_instances.py"), "--phase2-master", str(p2),
                "--evidence-atoms-jsonl", str(atoms), "--output-dir", str(out), "--max-atoms", "0"]
        subprocess.run(base + ["--mode", "export", "--write-batch-jsonl"], check=True, env=env, capture_output=True)
        req = [json.loads(x) for x in (out / "phase3_rq2_openai_batch.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
        assert {r["body"]["prompt_cache_key"] for r in req} == {"ctipedia:" + rq2.PROMPT_VERSION}
        res = _w(t / "results.jsonl", [_batch_line("rq2:11111_one", _rq2_answer("11111_one", "own_contribution")),
                                       _batch_line("rq2:22222_two", _rq2_answer("22222_two"))])
        r = subprocess.run(base + ["--mode", "import-responses", "--responses-jsonl", str(res)], check=True, env=env, capture_output=True, text=True)
        assert "1 record(s)" not in r.stdout or "2 record(s) with D41" in r.stdout, r.stdout
        master = [json.loads(x) for x in (out / "phase3_rq2_process_master.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
        assert [m["record_id"] for m in master] == ["11111_one"] and master[0]["rq2_instance_origin_required"] is True
        assert master[0]["rq2_request_prompt_version"] == rq2.PROMPT_VERSION
        q = [json.loads(x) for x in (out / "phase3_rq2_invalid_quarantine.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
        assert len(q) == 1 and q[0]["custom_id"] == "rq2:22222_two" and "N01" in q[0]["error"], q
        # the same answer to an rc8 request (request file says so): legacy import, counted as before D41
        for x in req:
            if x["custom_id"] == "rq2:22222_two":
                x["body"]["prompt_cache_key"] = "ctipedia:phase3_rq2_process_instances_v4_prompt7_rc8"
        _w(out / "phase3_rq2_openai_batch.jsonl", req)
        subprocess.run(base + ["--mode", "import-responses", "--responses-jsonl", str(res)], check=True, env=env, capture_output=True)
        master = {m["record_id"]: m for m in (json.loads(x) for x in (out / "phase3_rq2_process_master.jsonl").read_text(encoding="utf-8").splitlines() if x.strip())}
        assert set(master) == {"11111_one", "22222_two"}
        assert master["22222_two"]["rq2_instance_origin_required"] is False and "instance_origin" not in master["22222_two"]["process_instances"][0]
        assert master["11111_one"]["rq2_instance_origin_required"] is True
        # an explicit request file that does not exist stops the import
        r = subprocess.run(base + ["--mode", "import-responses", "--responses-jsonl", str(res), "--requests-jsonl", str(t / "nope.jsonl")],
                           env=env, capture_output=True, text=True)
        assert r.returncode != 0 and "--requests-jsonl not found" in (r.stderr + r.stdout)
    sc = (HERE / "RUN_CLAUDE_SECOND_CODER.ps1").read_text(encoding="utf-8")
    assert '"--requests-jsonl",(Join-Path $RQ2 "phase3_rq2_openai_batch.jsonl")' in sc, "second coder: provenance from the run's request file"
    ok("N01: rc9 request + answer without instance_origin -> quarantine; rc8 request -> legacy import; provenance from the request "
       "file (prompt_cache_key), the record carries it; an instance without origin in an rc9 record is never own")


def test_n02_unnamed_referenced_works() -> None:
    """Re-audit N02: referenced works without a name are never merged into one pseudo-work; named ones are grouped
    by normalized name (descriptive, not bibliometric)."""
    def row(rid: str, origins: list[tuple[str, Any]]) -> dict:
        return {"record_id": rid, "title": f"T {rid}", "fulltext_gate": {"S0_pass": True, "exclude_code": None},
                "routing": {"disposition": "ANALYTIC_KEEP", "analytic_routes": ["A2"]}, "rq2_status": "extracted",
                "rq2_instance_origin_required": True,
                "rq2_process_instances": [{"process_instance_id": f"{rid}:P{i:03d}", "instance_origin": o, "origin_reference": ref,
                                           "instance_description": f"process {i} of {rid}", "pathway_type": "creation_only",
                                           "process_instance_type": "platform_workflow", "evidence_atom_ids": ["A0001"]}
                                          for i, (o, ref) in enumerate(origins, 1)]}
    rows = [row("11111_a", [("referenced_work", None), ("own_contribution", None)]),
            row("22222_b", [("referenced_work", None)]),
            row("33333_c", [("referenced_work", "STIXnet")]),
            row("44444_d", [("referenced_work", "  stixnet ")]),
            row("55555_e", [("own_contribution", None)])]
    with tempfile.TemporaryDirectory() as d:
        t = Path(d)
        subprocess.run([sys.executable, str(HERE / "phase4_rq2_build_intelligence_production_model.py"), "--phase3-master", str(_w(t / "m.jsonl", rows)),
                        "--output-dir", str(t / "out")], check=True, capture_output=True, text=True)
        rows_x = _xlsx_rows(t / "out" / "rq2_referenced_works.xlsx")
        head = list(rows_x[0])
        refs = [dict(zip(head, r)) for r in rows_x[1:]]
        named = [r for r in refs if str(r["name_missing"]) == "False"]
        unnamed = [r for r in refs if str(r["name_missing"]) == "True"]
        assert len(named) == 1 and int(named[0]["citing_record_count"]) == 2 and named[0]["origin_reference"] == "STIXnet", named
        assert len(unnamed) == 2 and all(int(r["citing_record_count"]) == 1 for r in unnamed), unnamed
        assert sorted(str(r["citing_records"]) for r in unnamed) == ["11111_a", "22222_b"], unnamed
        model = json.loads((t / "out" / "rq2_cti_intelligence_production_meta_model.json").read_text(encoding="utf-8"))
        eb = model["evidence_base"]
        assert eb["referenced_works"] == 1 and eb["referenced_work_instances_without_name"] == 2, eb
        assert eb["records_with_own_process"] == 2 and eb["records_rq2_no_own_process"] == 3, eb
        assert model["records_rq2_no_own_process"] == ["22222_b", "33333_c", "44444_d"]
    ok("N02: two unnamed referenced works from two papers stay two rows (name_missing); 'STIXnet' and ' stixnet ' are one work cited by 2 papers")


def test_n03_no_own_process_chain() -> None:
    """Re-audit N03: a paper whose RQ2 instances are all referenced works or background (D41) is not a technical zero
    result and not an RQ2 product. Merge -> bridge -> shared vector -> Phase 4 RQ2 -> integration on the A/B data:
    one record made A2-only with a referenced work only (before: the integration stopped with 'shared concept vector
    zero result must be adjudicated'), one A1/A2/B record with referenced/background instances only."""
    ab = HERE.parent / "results" / "ab_rc7_20261105_grobid"
    if not (ab / "09_phase3_rq2" / "reviewed" / "phase3_rq2_process_master_CONTINUE.jsonl").exists():
        skip("N03 chain: A/B data not in this checkout")
        return
    from pipeline_contracts import track_combination

    def load(p: Path) -> list[dict]:
        return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]

    p2 = load(ab / "07_phase2_final" / "phase2_fulltext_master_FINAL.jsonl")
    for r in p2:  # 00924 (A2, B) -> A2 only
        if r["record_id"].startswith("00924"):
            routes = ["A2"]
            r["routing"]["analytic_routes"] = routes
            for k, v in {"to_rq3_corpus": False, "to_b_rq3_field_mapping_corpus": False, "to_workstream_b_mapping": False,
                         "track_combination": track_combination(routes)}.items():
                r["routing"][k] = v
            for k, v in {"to_b_rq3_field_mapping_corpus": False, "rq3_keep": False, "workstream_b_keep": False,
                         "track_combination": track_combination(routes)}.items():
                if k in r["fulltext_gate"]:
                    r["fulltext_gate"][k] = v
    rq2m = load(ab / "09_phase3_rq2" / "reviewed" / "phase3_rq2_process_master_CONTINUE.jsonl")
    for r in rq2m:
        r["rq2_instance_origin_required"] = True
        for i, p in enumerate(r.get("process_instances") or [], 1):
            p["instance_origin"], p["origin_reference"] = "own_contribution", None
            if r["record_id"].startswith("00924"):
                p["instance_origin"], p["origin_reference"] = "referenced_work", "MISP"
            if r["record_id"].startswith("01182"):
                p["instance_origin"], p["origin_reference"] = ("referenced_work", "CIF") if i == 1 else ("background_description", None)
    with tempfile.TemporaryDirectory() as d:
        t = Path(d)
        run = lambda *a: subprocess.run([sys.executable, "-W", "ignore", *map(str, a)], check=True, capture_output=True, text=True)  # noqa: E731
        run(HERE / "phase3_merge_codebook_master.py", "--phase2-master", _w(t / "p2.jsonl", p2),
            "--rq1-master", ab / "08_phase3_rq1" / "reviewed" / "phase3_rq1_definitions_master_CONTINUE.jsonl",
            "--rq2-master", _w(t / "rq2.jsonl", rq2m),
            "--rq3-master", ab / "10_phase3_rq3" / "reviewed" / "phase3_rq3_field_evolution_master_CONTINUE.jsonl",
            "--output-dir", t / "merge")
        merged = {r["record_id"][:5]: r for r in load(t / "merge" / "phase3_codebook_master.jsonl")}
        assert merged["00924"]["rq2_status"] == "extracted" and merged["00924"]["rq2_synthesis_status"] == "no_own_process"
        assert merged["00924"]["rq2_own_process_count"] == 0 and merged["00924"]["rq2_non_own_process_count"] == 1
        assert merged["01182"]["rq2_synthesis_status"] == "no_own_process" and merged["05392"]["rq2_synthesis_status"] == "own_process"
        assert all(r["rq2_instance_origin_required"] for r in merged.values())
        ledger = {r["record_id"][:5]: r for r in load(t / "merge" / "phase3_rq2_no_own_process_ledger.jsonl")}
        assert set(ledger) == {"00924", "01182"} and "A2 only" in ledger["00924"]["consequence"], ledger
        assert ledger["00924"]["origin_references"] == ["MISP"]
        assert not merged["00924"]["phase3_requires_adjudication"], "no own process is not a technical zero result (no route adjudication)"
        # the merged-master review (25b) as in the A/B run: zero results there were accepted; here MANUAL_ACCEPT_ZERO
        for r in merged.values():
            if r.get("phase3_requires_adjudication"):
                r["phase3_requires_adjudication"] = False
                r["phase3_zero_result_manual_acceptance"] = {"accepted": True, "tracks": r["phase3_zero_result_tracks"], "reason": "selftest"}
        m_rev = _w(t / "merged_reviewed.jsonl", list(merged.values()))
        run(HERE / "phase3_build_cross_rq_bridge.py", "--phase3-master", m_rev, "--output-dir", t / "bridge")
        bm = t / "bridge" / "phase3_codebook_master_with_cross_rq_bridge.jsonl"
        bridged = {r["record_id"][:5]: r for r in load(bm)}
        non_own_ids = {p["process_instance_id"] for k in ("00924", "01182") for p in bridged[k]["rq2_process_instances"]}
        assert non_own_ids and not any(set(map(str, b.get("source_instance_ids") or [])) & non_own_ids or
                                       str(b.get("rq2_process_instance_id") or "") in non_own_ids
                                       for r in bridged.values() for b in r.get("cross_rq_bridge_instances") or []), "no bridge to a non-own process"
        run(HERE / "phase3_build_shared_concept_vector.py", "--phase3-master", bm, "--output-dir", t / "vec")
        vecs = {r["record_id"][:5]: r for r in load(t / "vec" / "phase3_shared_cti_concept_vectors.jsonl")}
        assert vecs["00924"]["vector_status"] == "SHARED_VECTOR_ZERO_RESULT" and vecs["00924"]["rq2_synthesis_status"] == "no_own_process"
        assert vecs["01182"]["vector_status"] == "POPULATED" and "RQ2" not in vecs["01182"]["source_rqs"]
        run(HERE / "phase4_rq2_build_intelligence_production_model.py", "--phase3-master", bm, "--output-dir", t / "p4rq2")
        model = json.loads((t / "p4rq2" / "rq2_cti_intelligence_production_meta_model.json").read_text(encoding="utf-8"))
        assert [x[:5] for x in model["records_rq2_no_own_process"]] == ["00924", "01182"], model["records_rq2_no_own_process"]
        assert model["evidence_base"]["records_rq2_no_own_process"] == 2 and model["evidence_base"]["process_instances_not_own"] == 3
        arts = {r["record_id"][:5]: r for r in load(t / "p4rq2" / "rq2_record_artifacts.jsonl")}
        assert arts["00924"]["process_instance_ids"] == [] and arts["00924"]["rq2_synthesis_status"] == "no_own_process"
        run(HERE / "phase4_build_cross_rq_integration.py", "--phase3-master-with-bridge", bm,
            "--shared-concept-vectors", t / "vec" / "phase3_shared_cti_concept_vectors.jsonl",
            "--rq2-record-artifacts-reviewed", t / "p4rq2" / "rq2_record_artifacts.jsonl", "--output-dir", t / "int")
        excl = {r["record_id"][:5]: r["reason"] for r in load(t / "int" / "ctipedia_integration_excluded.jsonl")}
        assert excl.get("00924") == "rq2_no_own_process", excl
        integ = {r["record_id"][:5]: r for r in load(t / "int" / "ctipedia_integrated_record_artifacts.jsonl")}
        assert "01182" in integ and integ["01182"]["production_layer"]["process_instance_ids"] == []
        art = json.loads((t / "int" / "ctipedia_integrated_dsr_artifact.json").read_text(encoding="utf-8"))
        assert art["excluded_by_reason"].get("rq2_no_own_process") == 1 and art["records_rq2_no_own_process"] == 2, art["excluded_by_reason"]
        # the same chain on the merged master of the run before this fix would have stopped the integration
        src = (HERE / "phase4_build_cross_rq_integration.py").read_text(encoding="utf-8")
        assert 'if rq2_synthesis_status(base) == "no_own_process":' in src
    ok("N03: A2-only paper with a referenced work only -> merge status no_own_process (ledger), zero vector, Phase 4 lists it, "
       "integration excludes it with reason rq2_no_own_process instead of stopping; A1/A2/B paper keeps RQ1/RQ3, no RQ2 layer")


def test_n04_d41_origin_validation() -> None:
    """Re-audit N04: the D41 origin gets its own gold metric. (a) The S500 validation papers: a blinded workbook of
    every RQ2 instance (pipeline origin sealed), evaluated as confusion matrix, referenced->own false positives,
    own processes missed, missing names and the Phase-4 own count before/after review. (b) The L1 validation sample
    (step 32): blind reviewer_instance_origin column on the RQ2 sheet, non-own stratum, evaluator metric."""
    import d41_origin_validation as d41
    from openpyxl import load_workbook

    def inst(rid: str, n: int, origin: Any = ..., ref: Any = None) -> dict:
        p = {"process_instance_id": f"{rid}:P{n:03d}", "instance_description": f"process {n} of {rid}", "process_instance_type": "platform_workflow",
             "evidence_atom_ids": ["A0001"]}
        if origin is not ...:
            p["instance_origin"], p["origin_reference"] = origin, ref
        return p
    machine = [{"record_id": "11111_a", "title": "A", "rq2_instance_origin_required": True,
                "process_instances": [inst("11111_a", 1, "own_contribution"), inst("11111_a", 2, "own_contribution")]},
               {"record_id": "22222_b", "title": "B", "rq2_instance_origin_required": True,
                "process_instances": [inst("22222_b", 1, "referenced_work", "STIXnet"), inst("22222_b", 2, "referenced_work", None)]},
               {"record_id": "33333_c", "title": "C", "rq2_instance_origin_required": True,
                "process_instances": [inst("33333_c", 1, "background_description"), inst("33333_c", 2)]},
               {"record_id": "99999_z", "title": "not in the validation set", "process_instances": [inst("99999_z", 1, "own_contribution")]}]
    reviewed = json.loads(json.dumps(machine))
    reviewed[0]["process_instances"][1]["instance_origin"] = "referenced_work"  # gate 23 corrected 11111_a:P002
    gold = {"11111_a:P001": ("own_contribution", None), "11111_a:P002": ("referenced_work", "AttacKG"),
            "22222_b:P001": ("referenced_work", "STIXnet"), "22222_b:P002": ("own_contribution", None),
            "33333_c:P001": ("background_description", None), "33333_c:P002": ("unclear", None)}
    with tempfile.TemporaryDirectory() as d:
        t = Path(d)
        run = t / "run"
        _w(run / "09_phase3_rq2" / "phase3_rq2_process_master.jsonl", machine)
        _w(run / "09_phase3_rq2" / "reviewed" / "phase3_rq2_process_master_CONTINUE.jsonl", reviewed)
        _w(run / "04_evidence_atoms_reviewed" / "phase2_evidence_atoms_CONTINUE.jsonl",
           [{"record_id": r["record_id"], "atoms": _RQ2_ATOMS} for r in machine])
        ids = t / "recall_ids.txt"
        ids.write_text("11111_a\n22222_b\n33333_c\n44444_d\n", encoding="utf-8")
        out = t / "d41"
        d41.main(["sheet", "--run-dir", str(run), "--ids-file", str(ids), "--out-dir", str(out)])
        wb = load_workbook(out / d41.WORKBOOK)
        ws = wb["Instanzen"]
        head = [c.value for c in ws[1]]
        cells = {str(c.value) for row in ws.iter_rows(min_row=2) for c in row if c.value is not None}
        assert not ({"own_contribution", "referenced_work", "background_description", "unclear", "STIXnet"} & cells), "blind: no pipeline origin"
        assert [h for h in head if "origin" in str(h)] == ["reviewer_instance_origin", "reviewer_origin_reference"], head
        assert ws.max_row - 1 == 6, "every instance of the validation papers, nothing else"
        try:
            d41.main(["sheet", "--run-dir", str(run), "--ids-file", str(ids), "--out-dir", str(out)])
            raise AssertionError("an existing review workbook must not be overwritten")
        except SystemExit as exc:
            assert "existiert" in str(exc)
        col = {h: i + 1 for i, h in enumerate(head)}
        for r in range(2, ws.max_row + 1):
            iid = ws.cell(r, col["instance_id"]).value
            if iid != "33333_c:P002":  # one row left open first
                ws.cell(r, col["reviewer_instance_origin"]).value, ws.cell(r, col["reviewer_origin_reference"]).value = gold[iid]
        wb.save(out / d41.WORKBOOK)
        d41.main(["evaluate", "--out-dir", str(out)])
        res = json.loads((out / "D41_ORIGIN_RESULT.json").read_text(encoding="utf-8"))
        assert res["status"] == "OPEN" and res["machine_vs_review"]["n_open"] == 1
        wb = load_workbook(out / d41.WORKBOOK)
        ws = wb["Instanzen"]
        for r in range(2, ws.max_row + 1):
            if ws.cell(r, col["instance_id"]).value == "33333_c:P002":
                ws.cell(r, col["reviewer_instance_origin"]).value = "unclear"
        wb.save(out / d41.WORKBOOK)
        d41.main(["evaluate", "--out-dir", str(out)])
        res = json.loads((out / "D41_ORIGIN_RESULT.json").read_text(encoding="utf-8"))
        m, g = res["machine_vs_review"], res["gate23_vs_review"]
        assert res["status"] == "COMPLETE" and m["n_reviewed"] == 6
        # machine counts 11111_a:P001, 11111_a:P002 as own; the review says P002 is a referenced work
        assert m["counted_own_but_not_own"]["count"] == 1 and m["counted_own_but_not_own"]["of"] == 2
        assert m["referenced_work_counted_as_own"]["count"] == 1 and m["referenced_work_counted_as_own"]["of"] == 2
        assert m["own_process_missed"]["count"] == 1 and m["own_process_missed"]["of"] == 2  # 22222_b:P002
        assert m["missing_name_rate_auto"]["count"] == 1 and m["missing_name_rate_auto"]["of"] == 2
        assert m["confusion_auto_rows_gold_columns"]["unclear"]["unclear"] == 1, "missing origin in an rc9 record counts as unclear"
        assert m["phase4_own_process_count"] == {"pipeline": 2, "after_independent_review": 2, "delta": 0, "relative_delta": 0.0}
        assert g["counted_own_but_not_own"]["count"] == 0 and g["phase4_own_process_count"]["pipeline"] == 1
        assert "Konfusionsmatrix" in (out / "D41_ORIGIN_RESULT.md").read_text(encoding="utf-8")
    # (b) L1 validation sample and evaluator
    with tempfile.TemporaryDirectory() as d:
        t = Path(d)
        ids5 = [f"{i:05d}" for i in range(1, 11)]
        formal = _w(t / "formal.jsonl", [{"record_id": r, "formal_metadata": {"formal_eligibility_status": "PASS"}} for r in ids5])
        p1 = _w(t / "p1.jsonl", [_p1(r, False) for r in ids5])
        p2 = _w(t / "p2.jsonl", [_p2(r, True) for r in ids5])
        p3rows = [{"record_id": r, "title": f"T {r}", "rq2_instance_origin_required": True,
                   "rq2_process_instances": [inst(r, 1, "own_contribution"), inst(r, 2, "referenced_work" if i % 2 else "own_contribution", None)]}
                  for i, r in enumerate(ids5)]
        p3 = _w(t / "p3.jsonl", p3rows)
        out = t / "val"
        subprocess.run([sys.executable, str(HERE / "build_validation_sample.py"), "--formal-master", str(formal), "--phase1-master", str(p1),
                        "--phase2-final", str(p2), "--phase3-master", str(p3), "--study-sample-size", "6", "--instances-per-track", "8",
                        "--output-dir", str(out)], check=True, capture_output=True, text=True)
        audit = json.loads((out / "validation_sampling_audit.json").read_text(encoding="utf-8"))
        rq2_audit = audit.get("instance_sampling", audit).get("RQ2") or next(v for v in audit.values() if isinstance(v, dict) and "RQ2" in v)["RQ2"]
        assert rq2_audit["non_own_population"] == 5 and rq2_audit["non_own_sample"] == 1, rq2_audit
        wa = load_workbook(out / "validation_reviewer_A.xlsx")["RQ2_Candidates"]
        heads = [c.value for c in wa[1]]
        assert "reviewer_instance_origin" in heads and "instance_origin" not in heads, heads
        cells = {str(c.value) for row in wa.iter_rows(min_row=2) for c in row if c.value is not None}
        assert not ({"own_contribution", "referenced_work"} & cells), "blind"
        auto = [json.loads(x) for x in (out / "validation_auto_reference.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
        rq2_auto = {r["candidate_id"]: r for r in auto if r["unit"] == "RQ2"}
        assert {r["auto_instance_origin"] for r in rq2_auto.values()} == {"own_contribution", "referenced_work"}
        # gold: the reviewer says every sampled instance is own
        gold_wb = load_workbook(out / "validation_reviewer_A.xlsx")
        ws = gold_wb["RQ2_Candidates"]
        ws.protection.sheet = False
        hc = {c.value: c.column for c in ws[1]}
        sampled = []
        for r in range(2, ws.max_row + 1):
            cid = ws.cell(r, hc["candidate_id"]).value
            sampled.append(cid)
            ws.cell(r, hc["reviewer_include"]).value = "INCLUDE"
            ws.cell(r, hc["reviewer_instance_origin"]).value = "own_contribution"
        gold_wb.save(t / "gold.xlsx")
        res = subprocess.run([sys.executable, str(HERE / "evaluate_validation_agreement.py"), "--reviewer-a", str(t / "gold.xlsx"),
                              "--reviewer-b", str(out / "validation_reviewer_B.xlsx"), "--auto-reference", str(out / "validation_auto_reference.jsonl"),
                              "--gold-workbook", str(t / "gold.xlsx"), "--output-dir", str(t / "eval")], check=True, capture_output=True, text=True)
        summ = json.loads((t / "eval" / "validation_agreement_summary.json").read_text(encoding="utf-8"))
        om = summ["machine_vs_adjudicated_human"]["rq2_instance_origin"]
        n_non_own = sum(1 for c in sampled if rq2_auto[c]["auto_instance_origin"] == "referenced_work")
        assert om["n_reviewed"] == len(sampled) and om["own_process_missed"]["count"] == n_non_own >= 1, om
        assert "rq2_instance_origin" in summ["human_human"]
    ok("N04: D41 origin review of the validation papers (blind workbook, sealed key, confusion matrix, referenced->own, "
       "missed own, missing names, Phase-4 own count before/after); L1 sample: blind origin column, non-own stratum, evaluator metric")


def test_n06_xml_smoke_and_t1_records() -> None:
    """Re-audit N06 / audit F11: the 6 XML records of the S500 go through the Phase-2 chunker before the run (start
    script step 2b). Synthetic JATS files here; on the host the real ones. F04: the chunker regression also reports
    the three A/B records with missing captions in T1 (INFO, no change to the T1b status)."""
    import csv
    import s500_xml_smoke as xs
    para = " ".join(["Threat intelligence sharing helps organisations detect attacks earlier and coordinate responses."] * 6)
    with tempfile.TemporaryDirectory() as d:
        t = Path(d)
        docs = t / "docs"
        docs.mkdir()
        ids = [f"{n}_x" for n in ("02037", "02080", "02208", "02354", "02569", "06112")]
        _w(t / "master.jsonl", [{"record_id": r, "title": f"T {r}", "abstract": "a"} for r in ids + ["00001_pdf"]])
        for r in ids:
            secs = "".join(f"<sec><title>Section {i}</title><p>{para}</p><p>{para}</p></sec>" for i in range(1, 8))
            (docs / f"{r[:5]}.xml").write_text(f'<?xml version="1.0"?><article><front><article-meta><title-group><article-title>P {r}</article-title>'
                                               f"</title-group></article-meta></front><body>{secs}</body></article>", encoding="utf-8")
        with (t / "map.csv").open("w", encoding="utf-8", newline="") as f:
            w = csv.writer(f)
            w.writerow(["record_id", "pdf_path"])
            for r in ids:
                w.writerow([r, str(docs / f"{r[:5]}.xml")])
            w.writerow(["00001_pdf", str(docs / "00001.pdf")])
        base = ["--pdf-map", str(t / "map.csv"), "--pdf-dir", str(docs), "--master", str(t / "master.jsonl")]
        assert xs.main(base + ["--out-dir", str(t / "ok")]) == 0
        res = json.loads((t / "ok" / "XML_SMOKE_RESULT.json").read_text(encoding="utf-8"))
        assert res["status"] == "PASS" and res["xml_records"] == 6 and all(r["chunks"] > 0 for r in res["records"]), res
        (docs / "02208.xml").write_text("<article><front><article-title>X</article-title></front></article>", encoding="utf-8")
        assert xs.main(base + ["--out-dir", str(t / "bad")]) == 1
        bad = {r["record_id"][:5]: r for r in json.loads((t / "bad" / "XML_SMOKE_RESULT.json").read_text(encoding="utf-8"))["records"]}
        assert not bad["02208"]["pass"] and bad["02208"]["reason"] and bad["02037"]["pass"], bad["02208"]
        assert xs.main(base + ["--out-dir", str(t / "count"), "--expect", "7"]) == 1, "a missing XML record in the map is a FAIL"
    src = (HERE / "ab_test" / "ab_test_rc7.py").read_text(encoding="utf-8")
    assert 'AB_T1_RECORDS = ("06173", "02859", "01827")' in src and "ab_t1_records_info" in src
    assert "prefix(r[\"record_id\"]) in AB_T1_RECORDS" in src
    ok("N06/F11: XML smoke test PASS on six JATS files, FAIL names a broken file and a missing record; chunker regression reports the A/B T1 records")


def test_s500_retrieval_decisions_phase0() -> None:
    """Host start 10.11.2026: 10 of 500 documents not found. Six are Springer chapters the identity review of 16.10. had
    already set to EX9 (not obtainable) - the canonical master the sample was drawn from never got that decision - and
    four were obtained now, two of them as XML. protocol/S500_wave1/S500_retrieval_decisions.csv records the six; the
    input builder accepts NNNNN.xml and writes a copy of the master with EX9 for exactly these records; Phase 0 counts
    them as terminal (not retrieved): 500 selected, 494 candidates, 6 EX9, PASS. Real ids, master, bib and map."""
    import csv
    root = HERE.parent
    ids_file = root / "protocol" / "S500_wave1" / "S500_ids.txt"
    dec_file = root / "protocol" / "S500_wave1" / "S500_retrieval_decisions.csv"
    master = HERE / "RECHECK_INPUT" / "phase1_master_pdf_final_CANONICAL.jsonl"
    todo = root / "results" / "_inputs" / "download_todo_12._06.xlsx"
    if not (master.exists() and todo.exists()):
        skip("S500 retrieval decisions: canonical master or ToDo workbook not in this checkout")
        return
    ids = [x.strip() for x in ids_file.read_text(encoding="utf-8-sig").splitlines() if x.strip()]
    with dec_file.open("r", encoding="utf-8-sig", newline="") as f:
        dec = {r["record_id"]: r for r in csv.DictReader(f)}
    assert len(dec) == 6 and set(dec) <= set(ids) and {r["decision"] for r in dec.values()} == {"EX9"}
    assert {k[:5] for k in dec} == {"05503", "06918", "06936", "06988", "07233", "07275"}
    with (HERE / "RECHECK_INPUT" / "phase2_manual_pdf_map_local_clean_FINAL.csv").open("r", encoding="utf-8-sig", newline="") as f:
        static = {r["record_id"].strip(): r["pdf_path"].strip() for r in csv.DictReader(f)}
    with tempfile.TemporaryDirectory() as d:
        t = Path(d)
        lit = t / "lit"
        lit.mkdir()
        for rid in ids:
            if rid in dec:
                continue
            if rid[:5] in ("01462", "01596"):  # obtained 10.11. as XML
                (lit / f"{rid[:5]}.xml").write_bytes(b"<article><body><p>x</p></body></article>")
            else:
                (lit / static[rid].replace("\\", "/").split("/")[-1]).write_bytes(b"%PDF-1.4 x")
        build = [sys.executable, "-W", "ignore", str(HERE / "build_l7_pilot_inputs.py"), "--ids", str(ids_file), "--pdf-dir", str(lit),
                 "--run-name", "s500_wave1_rc9"]
        r = subprocess.run(build + ["--output-dir", str(t / "in"), "--retrieval-decisions", str(dec_file)], capture_output=True, text=True)
        assert r.returncode == 0, r.stdout + r.stderr
        assert "PDFs found: 494/500 (of them XML: 8)   not retrievable (EX9): 6" in r.stdout, r.stdout[:600]
        with (t / "in" / "phase2_manual_pdf_map_L7_PILOT.csv").open("r", encoding="utf-8", newline="") as f:
            mp = {x["record_id"]: x["pdf_path"] for x in csv.DictReader(f)}
        assert len(mp) == 494 and not (set(mp) & set(dec))
        assert next(v for k, v in mp.items() if k.startswith("01462")).endswith("01462.xml")
        derived = t / "in" / "phase1_master_pdf_final_CANONICAL_retrieval.jsonl"
        env = (t / "in" / "L7_env.ps1").read_text(encoding="utf-8")
        assert str(derived.resolve()) in env and "CTIPEDIA_LEGACY_MASTER" in env
        changed = []
        with master.open("r", encoding="utf-8-sig") as a, derived.open("r", encoding="utf-8") as b:
            for la, lb in zip((x for x in a if x.strip()), (x for x in b if x.strip())):
                if la.strip() != lb.strip():
                    ra, rb = json.loads(la), json.loads(lb)
                    changed.append(rb["record_id"])
                    assert rb["pdf_resolution"]["final_decision"] == "EX9" and ra["pdf_resolution"]["final_decision"] == "PROCEED"
                    assert {k: v for k, v in rb.items() if k != "pdf_resolution"} == {k: v for k, v in ra.items() if k != "pdf_resolution"}
        assert sorted(changed) == sorted(dec), changed
        # Phase 0 with these inputs: as the runner calls it
        p0 = t / "p0"
        subprocess.run([sys.executable, "-W", "ignore", str(HERE / "phase0_prepare_corpus.py"), "--bib", str(root / "protocol" / "Literature" / "updated_v1_sanitized.bib"),
                        "--legacy-master", str(derived), "--todo-xlsx", str(todo), "--manual-pdf-map", str(t / "in" / "phase2_manual_pdf_map_L7_PILOT.csv"),
                        "--output-dir", str(p0), "--reviewer-name", "selftest", "--ids", str(ids_file), "--no-check-pdf-exists"],
                       check=True, capture_output=True, text=True)
        summ = json.loads((p0 / "PHASE0_REVIEW_SUMMARY.json").read_text(encoding="utf-8"))
        c = summ["counts"]
        assert summ["selection_status"] == "PASS" and c["selected_records"] == 500 and c["selected_api_candidates"] == 494, c
        assert c["selected_terminal_manual_exclusions"] == 6 and c["selected_candidate_missing_pdf_mappings"] == 0, c
        term = [json.loads(x) for x in (p0 / "phase1_terminal_manual_exclusions_selected.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
        assert sorted(x["record_id"] for x in term) == sorted(dec)
        assert all(x["manual_adjudication"]["manual_ex_code_final"] == "EX9" and "Springer" in (x["manual_adjudication"].get("review_notes") or "") for x in term)
        subprocess.run([sys.executable, "-W", "ignore", str(HERE / "phase0_validate_outputs.py"), "--output-dir", str(p0), "--expected-candidate-count", "494"],
                       check=True, capture_output=True, text=True)
        # guards: a file for an EX9 record, a missing file without a decision, a decision outside the list
        ex = next(iter(dec))
        (lit / f"{ex[:5]}.pdf").write_bytes(b"%PDF-1.4 x")
        r = subprocess.run(build + ["--output-dir", str(t / "in2"), "--retrieval-decisions", str(dec_file)], capture_output=True, text=True)
        assert r.returncode != 0 and "remove the decision or the file" in (r.stdout + r.stderr)
        (lit / f"{ex[:5]}.pdf").unlink()
        (lit / "01462.xml").unlink()
        r = subprocess.run(build + ["--output-dir", str(t / "in3"), "--retrieval-decisions", str(dec_file)], capture_output=True, text=True)
        assert r.returncode == 1 and "NOT FOUND: 01462" in r.stdout, r.stdout[-400:]
        bad = t / "bad.csv"
        bad.write_text("record_id,decision,reason,source,decided_on\n99999_not_in_s500,EX9,x,y,z\n", encoding="utf-8")
        r = subprocess.run(build + ["--output-dir", str(t / "in4"), "--retrieval-decisions", str(bad)], capture_output=True, text=True)
        assert r.returncode != 0 and "not in --ids" in (r.stdout + r.stderr)
    start = (root / "START_S500_RUN.ps1").read_text(encoding="ascii")
    assert '--retrieval-decisions (Join-Path $REPO "protocol\\S500_wave1\\S500_retrieval_decisions.csv")' in start
    assert '"--expect", type=int, default=None' in (HERE / "s500_xml_smoke.py").read_text(encoding="utf-8"), "no fixed XML count (8 XML since 10.11.)"
    ok("S500 retrieval: 6 Springer chapters EX9 (decision file), NNNNN.xml accepted, master copy changes only these 6; "
       "Phase 0: 500 selected, 494 candidates, 6 terminal EX9, PASS; guards for EX9 with file, missing file, foreign id")


def test_xml_more_sections_than_page_limit() -> None:
    """S500 host 12.11.2026: 02208 (Elsevier XML, 85 sections, 117k characters) failed the XML smoke test. The PDF page
    limit (--max-pages-to-scan 80) was applied to the XML pseudo-pages (= sections): 80 of 85 read, flagged
    truncated_scan, recommended_action manual_review_or_repair_xml, 0 chunks. XML sections are now read in full."""
    import csv
    import s500_xml_smoke as xs
    from slr_core import check_document_for_phase2, extract_document_pages_for_evidence
    para = "Vehicular networks exchange safety messages between cars and roadside units, and attackers target each layer. "
    with tempfile.TemporaryDirectory() as d:
        t = Path(d)
        secs = "".join(f"<sec id='s{i}'><title>Section {i}</title><p>{para * 4}</p></sec>" for i in range(1, 91))
        x = t / "02208.xml"
        x.write_text(f"<article><front><article-meta><title-group><article-title>Cybersecurity challenges</article-title></title-group>"
                     f"<abstract><p>{para}</p></abstract></article-meta></front><body>{secs}</body></article>", encoding="utf-8")
        pages, backend, err = extract_document_pages_for_evidence(x, max_pages_to_scan=80, backend="auto")
        assert backend == "xml" and err is None and len(pages) == 91 and "Section 90" in pages[-1]["text"], (len(pages), err)
        chk = check_document_for_phase2(x, max_pages_to_check=80)
        assert chk["standard_auto_eligible"] and chk["recommended_action"] == "process_auto_xml_structured_fulltext", chk["recommended_action"]
        assert "truncated_scan" not in chk.get("flags", []), chk.get("flags")
        rid = "02208_cybersecurity_challenges_in_vehicular_communications"
        with (t / "map.csv").open("w", encoding="utf-8", newline="") as f:
            w = csv.writer(f)
            w.writerow(["record_id", "pdf_path"])
            w.writerow([rid, str(x)])
        # host 12.11.2026: the master row carried an existing pdf_path (D:\Literatur\02208.xml) and the chunker took it
        # instead of the map; here a decoy file in the master row - the smoke test must use the map's file
        decoy = t / "decoy.xml"
        decoy.write_text(f"<article><body><sec><title>Decoy</title><p>{para * 4}</p></sec></body></article>", encoding="utf-8")
        _w(t / "master.jsonl", [{"record_id": rid, "title": "Cybersecurity challenges", "pdf_path": str(decoy)}])
        assert xs.main(["--pdf-map", str(t / "map.csv"), "--pdf-dir", str(t), "--master", str(t / "master.jsonl"), "--out-dir", str(t / "out")]) == 0
        rec = json.loads((t / "out" / "chunks" / "phase2_fulltext_chunks.jsonl").read_text(encoding="utf-8").splitlines()[0])
        assert Path(rec["pdf_path"]) == x, rec["pdf_path"]
        st = rec["stats"]
        assert st["pages_total"] == st["pages_extracted"] == 91 and st["pages_chunked"] >= 90 and st["coverage_status"] == "PASS", st
        assert any("Section 90" in c["text"] for c in rec["chunks"]), "the sections after the 80th are chunked"
        # a PDF keeps its page limit
        from slr_core import classify_document_for_phase2
        cls = classify_document_for_phase2({"suffix": ".pdf", "exists": True, "pages_total": 120}, pages_checked=80, chars=200000,
                                           english_ratio=0.95, max_pages_to_check=80)
        assert "truncated_scan" in cls["flags"]
    ok("XML: 91 sections read and chunked in full (page limit 80 only for PDFs); 02208 case of the S500 host")


def test_xml_without_body_is_no_fulltext() -> None:
    """Full run 20.11.2026: 7 Elsevier full-text responses held only title, abstract and keywords; the article text was in
    xocs:rawtext only. 6 of them passed the XML smoke test with 3 chunks (page coverage 1/1), so the run would have read
    the abstract as the full text; 02477 failed for too little text. Such an XML now goes to 08b (REVIEW_REQUIRED,
    xml_body_missing) with a person deciding (PDF via REMAP_PDF or EX9); an XML with a body is unchanged."""
    import csv
    import s500_xml_smoke as xs
    from phase2_build_fulltext_chunks import fulltext_auto_decision
    abstract = ("The paper explores cyber-security in the maritime field, a sector increasingly vulnerable to cyber-attacks, "
                "and the knowledge and training required. ") * 8
    raw = "ScienceDirect Introduction The maritime sector depends on networked systems. " * 400
    ns = 'xmlns="http://www.elsevier.com/xml/svapi/article/dtd" xmlns:ce="http://www.elsevier.com/xml/common/dtd" ' \
         'xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:xocs="http://www.elsevier.com/xml/xocs/dtd"'
    no_body = (f"<full-text-retrieval-response {ns}><coredata><dc:title>Critical infrastructures cybersecurity and the maritime "
               f"sector</dc:title><dc:description>{abstract}</dc:description></coredata><originalText><xocs:doc><xocs:rawtext>{raw}"
               f"</xocs:rawtext></xocs:doc></originalText></full-text-retrieval-response>")
    para = "Vehicular networks exchange safety messages between cars and roadside units, and attackers target each layer. "
    secs = "".join(f"<sec id='s{i}'><title>Section {i}</title><p>{para * 4}</p></sec>" for i in range(1, 6))
    with_body = (f"<article><front><article-meta><title-group><article-title>Cybersecurity challenges</article-title></title-group>"
                 f"<abstract><p>{para}</p></abstract></article-meta></front><body>{secs}</body></article>")
    with tempfile.TemporaryDirectory() as d:
        t = Path(d)
        (t / "00995.xml").write_text(no_body, encoding="utf-8")
        (t / "02208.xml").write_text(with_body, encoding="utf-8")
        ids = {"00995_critical_infrastructures_cybersecurity_and_the_maritime_sector": t / "00995.xml",
               "02208_cybersecurity_challenges_in_vehicular_communications": t / "02208.xml"}
        with (t / "map.csv").open("w", encoding="utf-8", newline="") as f:
            w = csv.writer(f)
            w.writerow(["record_id", "pdf_path"])
            for rid, x in ids.items():
                w.writerow([rid, str(x)])
        _w(t / "master.jsonl", [{"record_id": rid, "title": rid[6:].replace("_", " ")} for rid in ids])
        rc = xs.main(["--pdf-map", str(t / "map.csv"), "--pdf-dir", str(t), "--master", str(t / "master.jsonl"), "--out-dir", str(t / "out")])
        res = {r["record_id"][:5]: r for r in json.loads((t / "out" / "XML_SMOKE_RESULT.json").read_text(encoding="utf-8"))["records"]}
        assert rc == 1 and not res["00995"]["pass"] and "XML ohne Volltext" in res["00995"]["reason"] and res["02208"]["pass"], res
        recs = {json.loads(l)["record_id"][:5]: json.loads(l) for l in (t / "out" / "chunks" / "phase2_fulltext_chunks.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()}
        st = recs["00995"]["stats"]
        assert recs["00995"]["chunks"] and st.get("xml_body_missing") is True and st["coverage_status"] == "REVIEW_REQUIRED", st
        assert not recs["02208"]["stats"].get("xml_body_missing") and recs["02208"]["stats"]["coverage_status"] == "PASS"
        keep, reason, extra = fulltext_auto_decision(recs["00995"])
        assert keep is False and extra.get("human_reason") == "xml_body_missing" and "REMAP_PDF" in reason and not extra.get("repair_action"), (reason, extra)
        # 22.11.2026: the chunk record must pass the schema of step 08 (the field was missing in FulltextChunkStats)
        from slr_models import MODEL_REGISTRY
        for rid, rec in recs.items():
            MODEL_REGISTRY["fulltext_chunks_record"].model_validate(rec)
    ok("XML without the article body (only title, abstract, keywords): smoke test FAIL, 08b REVIEW_REQUIRED for a person; XML with a body unchanged; both chunk records pass the step-08 schema")


def test_phase1_review_decides_phase2_candidates() -> None:
    """15.11.2026, S500 host, step 06_phase2_mapping: the run stopped on 06358 (title only, no keywords) as a
    "stale Phase-1 decision". The current guardrails keep a high-confidence EX1 with weak evidence for the full
    text; the check took that state as a sign of an older master. Found on the way: the Phase-2 export took the
    automatic routing, not the review. The 9 records the reviewer rescued from an automatic EX1 (ACCEPT,
    to_phase2 still false) would have been dropped there without a message. Chain with the runner's commands:
    review workbook, apply, Phase-2 input, Phase-2 candidate filter (and the full-text acquisition list)."""
    import phase1_screen_tka_v5_8 as p1
    from fulltext_acquisition import phase2_records
    from openpyxl import load_workbook
    from phase2_fulltext_gate_v2_budgeted import filter_records_for_phase2
    from prepare_phase2_150_input import stale_phase1_state_reason

    meta = {"phase": "phase1", "prompt_version": p1.PROMPT_VERSION}

    def row(rid: str, decision: str, code: Any, to_p2: bool, s1: str = "explicit", s2: str = "explicit_cti", role: str = "central_object",
            term: str = "exact_cti", prio: str = "medium") -> dict[str, Any]:
        return {"record_id": rid, "title": f"Title {rid}", "abstract": "An abstract.", "keywords": [], "abstract_source": "bibliographic_record",
                "screening": {"decision": decision, "exclude_code": code, "S1_cyber_context": s1, "S2_cti_signal": s2, "confidence": "HIGH"},
                "routing": {"to_phase2": to_p2, "phase2_priority": prio, "manual_review_needed": False}, "cti_role": {"role": role, "terminology": term},
                "decision_rationale_auto": f"{decision}", "pipeline": dict(meta)}

    # 06358 as the current guardrails leave it: the model's EX1 on a title-only record, evidence weak
    title_only = {"record_id": "R4_title_only", "title": "Towards Practicalization of Blockchain-based Decentralized Applications", "abstract": "", "keywords": []}
    answer = {"record_id": "R4_title_only",
              "screening": {"S1_cyber_context": "absent", "S2_cti_signal": "absent", "S3_cti_centrality_tka": "unclear", "S5_study_nature_guess": "unclear",
                            "S6_secondary_study_guess": False, "S8_standards_format_flag": False, "decision": "exclude", "exclude_code": "EX1",
                            "confidence": "HIGH", "evidence_title": ["Blockchain-based Decentralized Applications"], "evidence_keywords": [], "evidence_abstract": []},
              "routing": {"phase2_priority": "low", "manual_review_needed": False, "manual_review_reason": [], "include_strength": "none"},
              "rq_hint": {"rq1_definition_hint": "none", "rq2_process_hint": "none", "rq3_trends_hint": "none"},
              "cti_role": {"role": "none", "terminology": "none"},
              "granularity": {"analytical_unit": "paper_or_article", "container_issue": "none", "requires_chapter_level_screening": False, "parent_child_action": "none"},
              "soft_exclusion_pressure": [], "phase1_evidence_sufficiency": "weak"}
    result, warnings = p1.enforce_phase1_guardrails(json.loads(json.dumps(answer)), title_only)
    r4 = {**title_only, **result, "validation_warnings": warnings, "abstract_source": None, "pipeline": dict(meta)}
    r4["decision_rationale_auto"] = p1.build_decision_rationale_auto(r4)
    assert r4["screening"]["decision"] == "maybe_fulltext" and r4["routing"]["to_phase2"] is True, r4["screening"]
    assert stale_phase1_state_reason(r4) is None, "a row of the current Phase-1 code is not stale"
    assert stale_phase1_state_reason({**r4, "pipeline": {"phase": "phase1", "prompt_version": "phase1_v5_7"}}) == "stale_pre_v5_8_noncyber_maybe_fulltext"
    assert stale_phase1_state_reason({k: v for k, v in r4.items() if k != "pipeline"}) == "stale_pre_v5_8_noncyber_maybe_fulltext"

    rows = [row("R1_include", "maybe_fulltext", None, True),
            row("R2_rescued", "exclude", "EX1", False, s1="absent", s2="absent", role="none", term="none", prio="low"),
            row("R3_reviewer_excludes", "maybe_fulltext", None, True), r4]
    decisions = {"R1_include": ("ACCEPT", ""), "R2_rescued": ("ACCEPT", "Abstract names attacks on ML systems; full text decides."),
                 "R3_reviewer_excludes": ("EXCLUDE", "EX1: speaker diarization, MISP is a speech challenge."), "R4_title_only": ("ACCEPT", "Abstract fehlt")}
    with tempfile.TemporaryDirectory() as td:
        t = Path(td)
        imp, rev, inp = t / "00_phase1_import", t / "00_phase1_reviewed", t / "01_input_150"
        imp.mkdir()
        master = imp / "phase1_screening_master.jsonl"
        master.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
        run = lambda *a: subprocess.run([sys.executable, *a], capture_output=True, text=True)  # noqa: E731
        p = run(str(HERE / "create_generic_review_bundle.py"), "--input-jsonl", str(master), "--output-dir", str(rev), "--step-id", "phase1_master",
                "--filename-prefix", "phase1_master", "--next-step", "phase2_mapping", "--auto-path", "routing.to_phase2", "--yes-value", "true",
                "--context-field", "screening.decision", "--context-field", "screening.exclude_code", "--context-field", "routing.to_phase2",
                "--context-field", "routing.phase2_priority", "--context-field", "routing.manual_review_needed", "--context-field", "decision_rationale_auto",
                "--context-field", "abstract_source")
        assert p.returncode == 0, p.stderr[-2000:]
        wb_path = rev / "review" / "phase1_master_review.xlsx"
        wb = load_workbook(wb_path)
        ws = wb["review_decisions"]
        hdr = [c.value for c in ws[1]]
        for r in range(2, ws.max_row + 1):
            rid = ws.cell(r, hdr.index("record_id") + 1).value
            action, reason = decisions[rid]
            ws.cell(r, hdr.index("reviewer_action") + 1).value = action
            ws.cell(r, hdr.index("reviewer_reason") + 1).value = reason or None
            ws.cell(r, hdr.index("reviewer_name") + 1).value = "AI_ASSISTED:selftest"
        wb.save(wb_path)
        wb.close()
        p = run(str(HERE / "slr_apply_review.py"), "--input-jsonl", str(master), "--review-file", str(wb_path), "--step-id", "phase1_master",
                "--require-all-reviewed", "--output-dir", str(rev))
        assert p.returncode == 0, p.stdout[-1500:] + p.stderr[-2000:]
        cont = rev / "phase1_screening_master_CONTINUE.jsonl"
        cont_ids = [json.loads(x)["record_id"] for x in cont.read_text(encoding="utf-8").splitlines() if x.strip()]
        assert cont_ids == ["R1_include", "R2_rescued", "R4_title_only"], cont_ids
        # step 06_phase2_mapping (the host stopped here on 06358)
        p = run(str(HERE / "prepare_phase2_150_input.py"), "--master", str(cont), "--expected-count", "3", "--output-dir", str(inp))
        assert p.returncode == 0, p.stderr[-2000:]
        summary = json.loads((inp / "phase1_master_150_mapping_summary.json").read_text(encoding="utf-8"))
        assert summary["phase1_weak_evidence_kept_for_fulltext"] == ["R4_title_only"], summary
        mapped = [json.loads(x) for x in (inp / "phase1_master_150_mapped.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
        # steps 12/14: the Phase-2 candidates are the reviewed records, including the rescued one
        cands = [r["record_id"] for r in filter_records_for_phase2(mapped, include_maybes=True, priorities=None, ignore_phase1_routing=False)]
        assert cands == ["R1_include", "R2_rescued", "R4_title_only"], cands
        assert [r["record_id"] for r in phase2_records(cont)] == ["R1_include", "R2_rescued", "R4_title_only"]
        # without an applied review the automatic routing still decides; a stopped record never passes
        unreviewed = [{k: v for k, v in r.items() if k not in {"pipeline_continue"}} for r in mapped]
        assert [r["record_id"] for r in filter_records_for_phase2(unreviewed, True, None, False)] == ["R1_include", "R4_title_only"]
        stopped = [{**mapped[0], "pipeline_continue": False}]
        assert filter_records_for_phase2(stopped, True, None, False) == []
    ok("Phase-1 review decides the Phase-2 candidates: a rescued automatic EX1 reaches Phase 2, a title-only weak-evidence record is not 'stale'")


_RESCUE_CASE = r"""
param([string]$Work)
$ErrorActionPreference = "Stop"
$STEP_DIR = Join-Path $Work "steps"; $CHUNKS = Join-Path $Work "chunks"; $CHUNKS_R = Join-Path $Work "chunks_r"; $CHUNKS_READY = Join-Path $Work "ready"
$PIPE = $Work; $MAX_PAGES_TO_SCAN = 80; $MIN_PAGE_COVERAGE = 0.95; $CITATION_LAYER_ARGS = @()
New-Item -ItemType Directory -Force -Path $STEP_DIR, $CHUNKS_READY | Out-Null
$script:gateCalls = 0; $script:rescueCalls = 0
function Test-StepDone([string]$StepId) { Test-Path (Join-Path $STEP_DIR ($StepId + ".json")) }
function Write-StepSnapshot { param([string]$StepId, [string]$Status, [string]$Description, $Inputs, $Outputs, $Metrics) Set-Content (Join-Path $STEP_DIR ($StepId + ".json")) "{}" }
function Count-Jsonl([string]$Path) { 0 }
function Invoke-ReviewGate { param([string]$StepId, $InputJsonl, $ReviewFile, $OutputDir, $ApplyStepId, $Reports, $Description)
  if (Test-StepDone $StepId) { return }
  $script:gateCalls++; Write-Host "GATE $StepId $($script:gateCalls)"; Set-Content (Join-Path $STEP_DIR ($StepId + ".json")) "{}" }
function Invoke-PythonLogged { param([string]$StepId, [switch]$AllowFailure, [string[]]$Arguments)
  $script:rescueCalls++
  $f = Join-Path $CHUNKS_READY "phase2_fulltext_rescue_failures.jsonl"
  if ($script:rescueCalls -eq 1) { Set-Content $f '{"record_id": "R7", "action": "OCR_RETRY", "error": "OCR_RETRY did not restore complete chunk coverage"}'; return @{ ExitCode = 2; Log = "log" } }
  Set-Content $f ""; return @{ ExitCode = 0; Log = "log" } }
"""


def test_rescue_failure_reopens_08b() -> None:
    """S500 review 15.11.2026: a rescue action at 08c that cannot be carried out (exit 2) stopped the run with no way
    back to 08b except deleting its step file by hand. Invoke-FulltextReviewAndRescue names the records and errors,
    reopens the 08b review and runs 08c again after the new decision."""
    import re
    import shutil
    import tempfile
    runner = (HERE / "RUN_CTIpedia_FULL_ONECLICK_EX569.ps1").read_text(encoding="ascii")
    fn = re.search(r"function Invoke-FulltextReviewAndRescue \{.*?\n\}\r?\n", runner, re.S)
    assert fn, "Invoke-FulltextReviewAndRescue missing in the runner"
    assert runner.count("Invoke-FulltextReviewAndRescue") == 2, "defined once and called once"
    assert "-AllowFailure -Arguments $rescueArgs" in fn.group(0)
    if not shutil.which("pwsh"):
        skip("rescue failure reopens 08b: pwsh not on PATH (text checks passed)")
        return
    with tempfile.TemporaryDirectory() as td:
        t = Path(td)
        (t / "case.ps1").write_text(_RESCUE_CASE + fn.group(0) + "Invoke-FulltextReviewAndRescue\n"
                                    "Write-Host ('RESULT gate=' + $script:gateCalls + ' rescue=' + $script:rescueCalls + ' done=' + (Test-StepDone '08c_fulltext_rescue'))\n",
                                    encoding="ascii")
        p = subprocess.run(["pwsh", "-NoProfile", "-File", str(t / "case.ps1"), "-Work", str(t)], capture_output=True, text=True, timeout=120)
        out = p.stdout + p.stderr
        assert p.returncode == 0, out
        assert "R7: OCR_RETRY -> OCR_RETRY did not restore complete chunk coverage" in out, out
        assert "RESULT gate=2 rescue=2 done=True" in out, out
    ok("rescue failure at 08c reopens the 08b review with the record errors; 08c runs again after the new decision")


def test_audit_s500_paths() -> None:
    """S500 review 15.11.2026 (rehearsal of steps 12-35 on the A/B run with S500 cases): the regression audit (33)
    failed on four paths that pilot and A/B never reached: records stopped at the Phase-1 review (expected input
    count), a record whose last route was removed at 25b (phase3 coverage), a zero result accepted at 25b
    (zero_result_adjudication) and the zero vectors the integration documents (no own process, D41; manual zero).
    Checked here on the committed A/B run with these cases built in."""
    import tempfile
    ab = HERE.parent / "results" / "ab_rc7_20261105_grobid"
    if not (ab / "07_phase2_final" / "phase2_fulltext_master_FINAL.jsonl").exists():
        skip("audit S500 paths: committed A/B run not in this checkout")
        return
    load = lambda p: [json.loads(x) for x in Path(p).read_text(encoding="utf-8-sig").splitlines() if x.strip()]  # noqa: E731
    phase2 = ab / "07_phase2_final" / "phase2_fulltext_master_FINAL.jsonl"
    bridge = load(ab / "12_phase3_cross_rq_bridge_reviewed" / "phase3_codebook_master_with_cross_rq_bridge_CONTINUE.jsonl")
    shared = load(ab / "13_phase3_shared_concept_vector_reviewed" / "phase3_shared_cti_concept_vectors_CONTINUE.jsonl")
    phase1 = load(ab / "00_phase1_reviewed" / "phase1_screening_master_CONTINUE.jsonl")
    left, manual = bridge[0], bridge[1]
    with tempfile.TemporaryDirectory() as td:
        t = Path(td)
        def w(name: str, rows: list[dict[str, Any]]) -> str:
            (t / name).write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
            return str(t / name)
        stop = {**phase1[0], "record_id": "99999_stopped_at_phase1", "pipeline_continue": False}
        # 25b: the last route of `left` removed (BACKGROUND_KEEP); `manual` accepted as a zero result on its routes
        left_25b = {**left, "routing": {**(left.get("routing") or {}), "disposition": "BACKGROUND_KEEP", "analytic_routes": []},
                    "phase3_zero_result_route_removal": {"removed_tracks": ["A1", "A2", "B"], "remaining_tracks": [], "reason": "test"}}
        manual_row = {**manual, "rq1_status": "routed_zero_instances", "phase3_requires_adjudication": False,
                      "phase3_zero_result_manual_acceptance": {"accepted": True, "tracks": ["A1"], "reason": "test"}}
        # S500 25b (18.11.2026): a record with results moved to BACKGROUND_KEEP by a reviewer's MODIFY (17b objection),
        # built with the apply step's own function; the audit knew only the zero-result path and stopped with P0
        import copy
        import slr_apply_review as sar
        direct = copy.deepcopy(bridge[3])
        direct.pop("phase3_zero_result_route_removal", None)  # a record with results, not a zero result
        sar._apply_phase2_modification(direct, {"review_disposition": "BACKGROUND_KEEP"}, "MODIFY", "phase3_merged_master", "ai_assisted")
        direct.update({"pipeline_continue": True, "review_current": {"step_id": "phase3_merged_master", "action": "MODIFY",
                                                                       "reason": "17b: no CTI-specific contribution"}})
        no_reason = {**direct, "review_current": {**direct["review_current"], "reason": ""}}
        phase3 = [manual_row] + [r for r in bridge[2:] if r["record_id"] != direct["record_id"]]
        shared2 = [({**v, "vector_status": "SHARED_VECTOR_ZERO_RESULT"} if v["record_id"] == manual["record_id"] else v)
                   for v in shared if v["record_id"] not in {left["record_id"], direct["record_id"]}]
        base = ["--phase2-final", str(phase2), "--phase1-master", w("p1.jsonl", phase1), "--phase3-master", w("p3.jsonl", phase3),
                "--shared-vectors", w("sh.jsonl", shared2), "--expected-input-count", str(len(phase1) + 1)]

        def audit(extra: list[str], name: str) -> tuple[int, list[str]]:
            proc = subprocess.run([sys.executable, str(HERE / "pipeline_regression_audit.py"), *base, *extra, "--output-dir", str(t / name)],
                                  capture_output=True, text=True)
            fails = [json.loads(x)["check"] for x in (t / name / "pipeline_regression_audit_failures.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
            return proc.returncode, sorted(set(fails))

        code, fails = audit([], "without")
        # without the Phase-1 STOP and the 25b master the count and the coverage cannot be accounted for
        assert code != 0 and fails == ["expected_input_count", "phase3_analytic_coverage"], fails
        code, fails = audit(["--phase1-stop", w("stop.jsonl", [stop]), "--phase3-merged-reviewed", w("m25b.jsonl", [left_25b, manual_row, direct])], "with")
        assert code == 0 and fails == [], fails
        summary = json.loads((t / "with" / "pipeline_regression_audit_summary.json").read_text(encoding="utf-8"))["metrics"]
        assert summary["phase1_stopped"] == 1 and summary["phase3_left_analytic_corpus_at_25b"] == sorted([left["record_id"], direct["record_id"]]), summary
        # the same move without the reviewer's reason is not documented and stays a failure
        code, fails = audit(["--phase1-stop", str(t / "stop.jsonl"), "--phase3-merged-reviewed", w("m25b_noreason.jsonl", [left_25b, manual_row, no_reason])], "noreason")
        assert code != 0 and fails == ["phase3_analytic_coverage"], fails
        assert summary["shared_vector_zero_documented"] == [manual["record_id"]], summary
        # an undocumented zero vector stays a failure
        undocumented = [({**v, "vector_status": "SHARED_VECTOR_ZERO_RESULT"} if v["record_id"] == bridge[2]["record_id"] else v) for v in shared2]
        base[base.index("--shared-vectors") + 1] = w("sh2.jsonl", undocumented)
        code, fails = audit(["--phase1-stop", str(t / "stop.jsonl"), "--phase3-merged-reviewed", str(t / "m25b.jsonl")], "undocumented")
        assert code != 0 and fails == ["shared_vector_zero"], fails
    ok("audit 33: Phase-1 stops count as input; 25b route removal, a reviewer's BACKGROUND_KEEP at 25b and documented zero vectors pass; "
       "the same without a reason and an undocumented zero still fail")


_RESUME_CASE = r"""
param([string]$Repo, [string]$Pre, [string]$Steps, [string]$StartedFlag)
$ErrorActionPreference = "Stop"
Set-Location $Repo
function Say([string]$Text, [string]$Color = "Gray") { Write-Host $Text }
function Stop-Here([string]$Text) { Write-Host "STOPPED $Text"; exit 1 }
# the test answers through stdin; the marker shows that START asked
function Read-Host { param([Parameter(Position = 0)][string]$Prompt) Write-Host "PROMPT_SHOWN"; [Console]::In.ReadLine() }
$RUN_NAME = "s500_wave1_rc9"; $preDir = $Pre; $STEPS = $Steps; $started = ($StartedFlag -eq "1")  # PowerShell names ignore case: a [string]$Started parameter would turn $false into "False"
$COMMIT = (& git rev-parse --short HEAD).Trim()
Remove-Item Env:\CTIPEDIA_ALLOW_RESUME_WITH_CHANGED_CODE -ErrorAction SilentlyContinue
"""
# inlined, not dot-sourced: exit in Stop-Here must end the whole script as it ends START
_RESUME_TAIL = r"""
Write-Host ("RESULT ALLOW=" + $env:CTIPEDIA_ALLOW_RESUME_WITH_CHANGED_CODE + " FROM=" + $codeUpdateFrom)
"""


def test_resume_with_code_update() -> None:
    """13.11.2026: two Phase-1 batches of the S500 expired; the repair changes pipeline code while the run is started.
    The runner refuses completed steps of other code unless CTIPEDIA_ALLOW_RESUME_WITH_CHANGED_CODE=1, which START
    removes. START (2c) now asks once per commit when a file of the runner's code fingerprint changed since the run's
    last start, stores the confirmation and sets the switch; a restart without a code change asks nothing."""
    import shutil
    import tempfile
    root = HERE.parent
    start = (root / "START_S500_RUN.ps1").read_text(encoding="ascii")
    i2c = start.index("# --- 2c. Fortsetzen mit aktualisiertem Code")
    block = start[i2c:start.index("# --- 3. GROBID")]
    assert start.index('"CTIPEDIA_ALLOW_RESUME_WITH_CHANGED_CODE", "CTIPEDIA_RUN_CLAUDE_SECOND_CODER"') < i2c < start.index("PREFLIGHT_REPORT_")
    log_at = start.index("Add-Content -Path $startLog")
    log_line = start[log_at:start.index("ConvertTo-Json -Compress)", log_at) + len("ConvertTo-Json -Compress)")]
    assert log_at < start.index('"pipeline\\RUN_CTIpedia_FULL_ONECLICK_EX569.ps1")'), "the start is logged before the runner"
    assert "resume_with_code_update" in start
    if not (shutil.which("pwsh") and shutil.which("git")):
        skip("resume with code update: pwsh or git not on PATH (text checks passed)")
        return
    with tempfile.TemporaryDirectory() as td:
        t = Path(td)
        repo, pre, steps = t / "repo", t / "pre", t / "steps"
        for d in (repo / "pipeline", repo / "protocol", pre, steps):
            d.mkdir(parents=True)
        (t / "case.ps1").write_text(_RESUME_CASE + block + "New-Item -ItemType Directory -Force -Path $preDir | Out-Null\n" + log_line + "\n" + _RESUME_TAIL,
                                    encoding="ascii")

        def git(*a: str) -> str:
            return subprocess.run(["git", "-c", "user.name=selftest", "-c", "user.email=selftest@example.invalid", "-c", "core.autocrlf=false", *a],
                                  cwd=repo, capture_output=True, text=True, check=True).stdout.strip()

        def commit(files: dict, msg: str) -> str:
            for name, text in files.items():
                (repo / name).write_text(text, encoding="utf-8")
            git("add", "-A")
            git("commit", "-q", "-m", msg)
            return git("rev-parse", "HEAD")

        git("init", "-q")
        a = commit({"pipeline/merge_batch_outputs_orch.py": "a = 1\n", "protocol/notes.md": "x\n"}, "A")
        d = commit({"protocol/notes.md": "y\n", "pipeline/x_selftest.py": "t\n"}, "docs and a test only")
        b = commit({"pipeline/merge_batch_outputs_orch.py": "a = 2\n"}, "B: repair")
        c = commit({"protocol/notes.md": "z\n"}, "C: docs only")
        (steps / "02_phase1_packet_review.json").write_text(json.dumps({"status": "completed", "timestamp_utc": "2026-11-12T11:00:00.0000000Z"}))
        (pre / f"PREFLIGHT_REPORT_{a[:7]}.json").write_text(json.dumps({"created_utc": "2026-11-12T09:00:00.0000000Z", "git": {"commit": a}}))
        (pre / "PREFLIGHT_REPORT_0ld0000.json").write_text(json.dumps({"created_utc": "2026-11-11T09:00:00.0000000Z", "git": {"commit": "0ld0000" + "0" * 33}}))

        def case(at: str, answer: str = "", started: str = "1") -> tuple[int, str]:
            git("checkout", "-q", at)
            p = subprocess.run(["pwsh", "-NoProfile", "-File", str(t / "case.ps1"), "-Repo", str(repo), "-Pre", str(pre), "-Steps", str(steps),
                                "-StartedFlag", started],
                               input=answer + "\n", capture_output=True, text=True, timeout=120)
            return p.returncode, p.stdout

        start_log = pre / "runner_starts_s500_wave1_rc9.jsonl"
        # 1. restart at the run's commit (run begun before the start log existed): nothing to ask, nothing allowed
        rc, out = case(a)
        assert rc == 0 and "PROMPT_SHOWN" not in out and "RESULT ALLOW= FROM=" in out, out
        start_log.unlink()
        # 2. only documentation and tests changed: nothing to ask
        rc, out = case(d)
        assert rc == 0 and "PROMPT_SHOWN" not in out and "RESULT ALLOW= FROM=" in out, out
        start_log.unlink()
        # 3. a pipeline file changed: START asks; no answer = stop, nothing recorded
        rc, out = case(b, "")
        assert rc == 1 and "PROMPT_SHOWN" in out and "pipeline/merge_batch_outputs_orch.py" in out and "STOPPED" in out, out
        assert not (pre / f"code_update_{b[:7]}.json").exists() and not start_log.exists()
        # 4. [U]: the switch is set, the confirmation stored with the changed files, the start logged
        rc, out = case(b, "U")
        assert rc == 0 and "PROMPT_SHOWN" in out and f"RESULT ALLOW=1 FROM={a}" in out, out
        cu = json.loads((pre / f"code_update_{b[:7]}.json").read_text(encoding="utf-8-sig"))
        assert cu["from_commit"] == a and cu["to_commit"] == b and cu["changed_fingerprint_files"] == ["pipeline/merge_batch_outputs_orch.py"], cu
        last = json.loads(start_log.read_text(encoding="utf-8-sig").splitlines()[-1])
        assert last["commit"] == b and last["allow_resume_with_changed_code"] is True and last["code_update_from"] == a, last
        # 5. restart at the same commit: confirmed before, no question
        rc, out = case(b)
        assert rc == 0 and "PROMPT_SHOWN" not in out and f"RESULT ALLOW=1 FROM={a}" in out, out
        # 6. a later commit without pipeline changes keeps going with the updated code
        rc, out = case(c)
        assert rc == 0 and "PROMPT_SHOWN" not in out and f"RESULT ALLOW=1 FROM={a}" in out, out
        # 7. a run that has not started: nothing to ask, nothing allowed
        rc, out = case(b, "", started="0")
        assert rc == 0 and "PROMPT_SHOWN" not in out and "RESULT ALLOW= FROM=" in out, out
    ok("resume with code update: START asks once per commit when fingerprinted pipeline code changed since the run's last start, stores it, sets the switch")


def test_gate15_human_override() -> None:
    """S500 gate 15 (16.11.2026): 35 rows were set to REEXTRACT. Since F06 round 1 sends every atom, so the full
    recheck would have sent the same request again (the reviewer's note never reaches the model). Rows where the
    reviewer doubted a model exclusion (EX2/EX3) had no other way in: MODIFY may only set routes the model gate
    supports. Now: REEXTRACT at gate 15 without new atoms needs a technical cause (all such rows named at once), and
    a person may include a record against the model gate with review_disposition OVERRIDE_KEEP (never an AI
    assistant). The model gate stays unchanged, the decision is HUMAN_OVERRIDE through steps 16, Phase 3 selection,
    a later route removal (25b) and the audit. Runner commands on six A/B records."""
    from openpyxl import load_workbook
    from pipeline_contracts import ContractError, phase2_human_override, validate_phase2_contract
    from phase3_rq_common import filter_phase2_records, record_cti_abbreviations
    import slr_apply_review as sar

    src = HERE.parent / "results" / "ab_rc7_20261105_grobid" / "06_phase2_gate_imported" / "phase2_fulltext_master.jsonl"
    if not src.exists():
        skip("gate 15 human override: committed A/B run not in this checkout")
        return
    rows = {r["record_id"][:5]: r for r in (json.loads(x) for x in src.read_text(encoding="utf-8-sig").splitlines() if x.strip())}
    pick = ["02793", "05711", "00924", "03104", "03496", "04800", "01827"]
    picked = [json.loads(json.dumps(rows[k])) for k in pick]
    by = {r["record_id"][:5]: r for r in picked}
    assert by["03104"]["fulltext_gate"]["exclude_code"] == "EX3" and by["03496"]["fulltext_gate"]["exclude_code"] == "EX2"
    by["04800"]["phase2_packet"]["atoms_not_in_packet"] = 0   # as in the S500: round 1 held every atom
    assert int(by["01827"]["phase2_packet"]["atoms_not_in_packet"]) > 0
    rid = {k: by[k]["record_id"] for k in pick}
    run = lambda *a: subprocess.run([sys.executable, *a], capture_output=True, text=True)  # noqa: E731
    with tempfile.TemporaryDirectory() as td:
        t = Path(td)
        master = t / "phase2_fulltext_master.jsonl"
        master.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in picked), encoding="utf-8")
        rev = t / "06_phase2_gate_reviewed"
        p = run(str(HERE / "create_generic_review_bundle.py"), "--input-jsonl", str(master), "--output-dir", str(rev),
                "--step-id", "phase2_gate_master", "--filename-prefix", "phase2_gate_master", "--next-step", "phase3_rq_extraction",
                "--default-auto", "YES", "--context-field", "fulltext_gate.S0_pass", "--context-field", "fulltext_gate.exclude_code",
                "--context-field", "routing.disposition")
        assert p.returncode == 0, p.stderr[-2000:]
        wb_path = rev / "review" / "phase2_gate_master_review.xlsx"
        wb = load_workbook(wb_path)
        dv = " ".join(str(d.formula1) for d in wb["review_decisions"].data_validations.dataValidation)
        assert "OVERRIDE_KEEP" in dv, dv
        wb.close()
        AI, PERSON = "AI_ASSISTED:selftest", "Mathis Mueller"

        def fill(decisions: dict[str, dict[str, Any]]) -> subprocess.CompletedProcess:
            wb = load_workbook(wb_path); ws = wb["review_decisions"]; hdr = [c.value for c in ws[1]]
            for r in range(2, ws.max_row + 1):
                key = str(ws.cell(r, hdr.index("record_id") + 1).value)[:5]
                for col in ("reviewer_action", "reviewer_reason", "reviewer_name", "review_disposition", "review_analytic_routes",
                            "review_rerun_params", "author_override_action", "author_override_reason", "author_name", "author_timestamp"):
                    ws.cell(r, hdr.index(col) + 1).value = None
                ws.cell(r, hdr.index("author_override_action") + 1).value = "PENDING"
                for col, val in decisions[key].items():
                    ws.cell(r, hdr.index(col) + 1).value = val
            wb.save(wb_path); wb.close()
            return run(str(HERE / "slr_apply_review.py"), "--input-jsonl", str(master), "--review-file", str(wb_path),
                       "--step-id", "phase2_gate_master", "--require-all-reviewed", "--output-dir", str(rev))

        base = {"02793": {"reviewer_action": "ACCEPT", "reviewer_name": AI},
                "05711": {"reviewer_action": "MODIFY", "reviewer_reason": "A2 only", "reviewer_name": PERSON,
                          "review_disposition": "OVERRIDE_KEEP", "review_analytic_routes": "A2"},
                "00924": {"reviewer_action": "MODIFY", "reviewer_reason": "B only", "reviewer_name": AI,
                          "review_disposition": "ANALYTIC_KEEP", "review_analytic_routes": "B"},
                "03104": {"reviewer_action": "MODIFY", "reviewer_reason": "Own CTI sharing process (A0012); EX3 too strict.",
                          "reviewer_name": PERSON, "review_disposition": "OVERRIDE_KEEP", "review_analytic_routes": "A2;B"},
                "03496": {"reviewer_action": "EXCLUDE", "reviewer_reason": "EX2: model", "reviewer_name": AI,
                          "author_override_action": "MODIFY", "author_override_reason": "Author: field mapping relevant (B).",
                          "author_name": PERSON, "author_timestamp": "2026-11-16T20:00:00+01:00",
                          "review_disposition": "OVERRIDE_KEEP", "review_analytic_routes": "B"},
                "04800": {"reviewer_action": "REEXTRACT", "reviewer_reason": "answer cut off", "reviewer_name": AI,
                          "review_rerun_params": "cause=truncated_response"},
                "01827": {"reviewer_action": "REEXTRACT", "reviewer_reason": "round 1 lacked atoms", "reviewer_name": AI}}
        # an AI assistant may not include against the model; ANALYTIC_KEEP on unsupported routes names OVERRIDE_KEEP;
        # REEXTRACT that would resend the same request is refused with every such row named
        for change, needle in (({"03104": {**base["03104"], "reviewer_name": AI}}, "nur eine Person"),
                               ({"03104": {**base["03104"], "review_disposition": "ANALYTIC_KEEP"}}, "OVERRIDE_KEEP"),
                               ({"04800": {"reviewer_action": "REEXTRACT", "reviewer_reason": "recheck", "reviewer_name": AI}}, "ohne neue Information fuer 1 Record")):
            p = fill({**base, **change})
            assert p.returncode not in (0, 2) and needle in p.stderr, (needle, p.stderr[-1500:])
            if "ohne neue Information" in needle:
                assert rid["04800"] in p.stderr and rid["01827"] not in p.stderr.split("ohne neue Information")[1], p.stderr[-800:]
        p = fill(base)
        assert p.returncode == 0, p.stdout[-1000:] + p.stderr[-2000:]
        load = lambda name: [json.loads(x) for x in (rev / name).read_text(encoding="utf-8").splitlines() if x.strip()]  # noqa: E731
        cont = {r["record_id"][:5]: r for r in load("phase2_fulltext_master_CONTINUE.jsonl")}
        stop = {r["record_id"][:5]: r for r in load("phase2_fulltext_master_STOP.jsonl")}
        assert sorted(cont) == ["00924", "02793", "03104", "03496", "05711"] and sorted(stop) == ["01827", "04800"], (sorted(cont), sorted(stop))
        o = cont["03104"]
        assert o["fulltext_gate"] == by["03104"]["fulltext_gate"], "the model gate stays as the model gave it"
        assert o["routing"]["analytic_routes"] == ["A2", "B"] and o["routing"]["disposition"] == "ANALYTIC_KEEP"
        ho = phase2_human_override(o)
        assert o["phase2_decision"]["review_status"] == "HUMAN_OVERRIDE" and ho["decided_by"] == PERSON and ho["model_exclude_code"] == "EX3", o["phase2_decision"]
        assert ho["model_S0_pass"] is False and ho["model_routes"] == [], ho
        a = cont["03496"]
        assert phase2_human_override(a)["source"] == "author_override" and a["routing"]["analytic_routes"] == ["B"]
        assert cont["05711"]["phase2_decision"]["review_status"] == "HUMAN_MODIFIED" and phase2_human_override(cont["05711"]) is None, \
            "OVERRIDE_KEEP on routes the gate supports is an ordinary MODIFY"
        assert phase2_human_override(cont["00924"]) is None and cont["00924"]["phase2_decision"]["review_status"] == "AI_ASSISTED_MODIFIED"
        for r in cont.values():
            validate_phase2_contract(r)
        for bad in ({**o, "phase2_decision": {**o["phase2_decision"], "review_source": "ai_assisted"}},
                    {**o, "phase2_decision": {**o["phase2_decision"], "human_override": {**ho, "routes": ["A2"]}}},
                    {**o, "phase2_decision": {**o["phase2_decision"], "human_override": {**ho, "reason": " "}}},
                    {**o, "phase2_decision": {k: v for k, v in o["phase2_decision"].items() if k != "human_override"}}):
            try:
                validate_phase2_contract(bad)
                raise AssertionError("a HUMAN_OVERRIDE without person, matching routes, reason or block must fail the contract")
            except ContractError:
                pass
        # step 16 and its validation (runner commands)
        final = t / "07_phase2_final"
        p = run(str(HERE / "phase2_merge_auto_manual_master.py"), "--auto-phase2-master", str(rev / "phase2_fulltext_master_CONTINUE.jsonl"), "--output-dir", str(final))
        assert p.returncode == 0, p.stderr[-2000:]
        assert json.loads(p.stdout)["human_overrides"] == sorted([rid["03104"], rid["03496"]]), p.stdout
        p = run(str(HERE / "slr_validate.py"), "--input", str(final / "phase2_fulltext_master_FINAL.jsonl"), "--model", "phase2_master",
                "--output-dir", str(final / "validation"), "--prefix", "phase2_fulltext_master_FINAL")
        assert p.returncode == 0, p.stdout[-1000:] + p.stderr[-1500:]
        fin = [json.loads(x) for x in (final / "phase2_fulltext_master_FINAL.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
        # Phase-3 track selection
        assert [r["record_id"][:5] for r in filter_phase2_records(fin, "rq2")].count("03104") == 1
        assert sorted(r["record_id"][:5] for r in filter_phase2_records(fin, "rq3") if r["record_id"][:5] in {"03104", "03496"}) == ["03104", "03496"]
        assert "03496" not in [r["record_id"][:5] for r in filter_phase2_records(fin, "rq2")]
        meta = {"packet_meta": {"document_cti_abbreviations": [{"abbreviation": "CTI"}]}}
        i0_false = {**o, **meta, "fulltext_gate": {**o["fulltext_gate"], "I0_cyber_context": False}}
        assert record_cti_abbreviations(i0_false) == [{"abbreviation": "CTI"}]
        assert record_cti_abbreviations({k: v for k, v in i0_false.items() if k != "phase2_decision"}) == []
        # a later gate (25b) removes a route of the person's inclusion: the inclusion stays, the change is recorded
        later = json.loads(json.dumps(o))
        sar._apply_phase2_modification(later, {"review_disposition": "ANALYTIC_KEEP", "review_analytic_routes": "B"}, "MODIFY", "phase3_merged_master", "ai_assisted")
        lo = phase2_human_override(later)
        assert later["routing"]["analytic_routes"] == ["B"] and lo["routes"] == ["B"] and lo["route_changes"][0]["routes_before"] == ["A2", "B"]
        assert later["phase2_decision"]["review_source"] == "reviewer" and later["fulltext_gate"] == by["03104"]["fulltext_gate"]
        gone = json.loads(json.dumps(o))
        sar._apply_phase2_modification(gone, {"review_disposition": "EXCLUDED"}, "MODIFY", "phase3_merged_master", "ai_assisted")
        assert gone["phase2_decision"]["previous_human_override"]["routes"] == ["A2", "B"] and phase2_human_override(gone) is None
        try:
            sar._apply_phase2_modification(json.loads(json.dumps(o)), {"review_disposition": "OVERRIDE_KEEP", "review_analytic_routes": "A1"},
                                           "MODIFY", "phase3_merged_master", "reviewer")
            raise AssertionError("OVERRIDE_KEEP exists only at gate 15")
        except ValueError as exc:
            assert "nur am Phase-2-Gate" in str(exc)
        # audit (33): the inclusion is documented and counted, not a leak; without the override it is one
        p = run(str(HERE / "pipeline_regression_audit.py"), "--phase2-final", str(final / "phase2_fulltext_master_FINAL.jsonl"), "-o", str(t / "audit"))
        summ = json.loads((t / "audit" / "pipeline_regression_audit_summary.json").read_text(encoding="utf-8"))
        fails = lambda d: [json.loads(x) for x in (d / "pipeline_regression_audit_failures.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]  # noqa: E731
        assert not [f for f in fails(t / "audit") if f["check"] in {"analytic_leakage", "phase2_contract"}], fails(t / "audit")
        assert summ["metrics"]["phase2_human_overrides"] == sorted([rid["03104"], rid["03496"]]), summ["metrics"]
        leak = t / "leak.jsonl"
        leak.write_text("".join(json.dumps({**r, "phase2_decision": {**r["phase2_decision"], "review_status": "HUMAN_MODIFIED"}} if r["record_id"] == rid["03104"] else r,
                                           ensure_ascii=False) + "\n" for r in fin), encoding="utf-8")
        run(str(HERE / "pipeline_regression_audit.py"), "--phase2-final", str(leak), "-o", str(t / "audit2"))
        assert any(f["check"] in {"analytic_leakage", "phase2_contract"} and f["record_id"] == rid["03104"] for f in fails(t / "audit2")), fails(t / "audit2")
        # rework plan (runner command): the technical cause and the round 1 that lacked atoms make orders; a row that
        # reaches the plan without new atoms and without a cause (e.g. a later gate's review_rework_stage) escalates
        reps = t / "_repairs"
        p = run(str(HERE / "pipeline_repair.py"), "plan", "--step-id", "phase2_gate_master", "--gate-step", "15_phase2_master_review",
                "--stop-jsonl", str(rev / "phase2_fulltext_master_STOP.jsonl"), "--repairs-dir", str(reps), "--out-text", str(t / "plan.txt"))
        assert p.returncode == 0, (t / "plan.txt").read_text(encoding="utf-8") if (t / "plan.txt").exists() else p.stderr[-1500:]
        same = t / "same_stop.jsonl"
        s_row = {**stop["04800"], "review_current": {**stop["04800"]["review_current"], "repair_params": {}}}
        same.write_text(json.dumps(s_row, ensure_ascii=False) + "\n", encoding="utf-8")
        p = run(str(HERE / "pipeline_repair.py"), "plan", "--step-id", "phase2_gate_master", "--gate-step", "15_phase2_master_review",
                "--stop-jsonl", str(same), "--repairs-dir", str(t / "_repairs2"), "--out-text", str(t / "plan2.txt"))
        assert p.returncode == 4 and "GLEICHE ANFRAGE" in (t / "plan2.txt").read_text(encoding="utf-8"), p.returncode
    ok("gate 15: OVERRIDE_KEEP lets a person include against the model gate (documented through 16, Phase 3, 25b, audit); "
       "REEXTRACT without new atoms needs a technical cause")


def main() -> None:
    test_f07_validation_sample()
    test_f02_doi_conflict()
    test_t1b_caption_before_flattened_table()
    test_t1_check_reads_ready_chunks()
    test_phase2_model_check_on_ab_data()
    test_rq3_rc8_d40_and_frozen_rc7_copy()
    test_s500_start_script()
    test_second_coder_l1_records()
    test_codex_fixes_07_08_11()
    test_f06_round1_all_atoms()
    test_all_atoms_invariant_unit()
    test_d41_rq2_instance_origin()
    test_n01_rq2_import_provenance()
    test_n02_unnamed_referenced_works()
    test_n03_no_own_process_chain()
    test_n04_d41_origin_validation()
    test_n06_xml_smoke_and_t1_records()
    test_s500_retrieval_decisions_phase0()
    test_xml_more_sections_than_page_limit()
    test_xml_without_body_is_no_fulltext()
    test_resume_with_code_update()
    test_phase1_review_decides_phase2_candidates()
    test_short_caption_chunks_meet_schema()
    test_rescue_failure_reopens_08b()
    test_audit_s500_paths()
    test_gate15_human_override()
    print(json.dumps({"suite": "pre500_selftest", "passed": len(PASSED), "skipped": len(SKIPPED), "skipped_checks": SKIPPED, "status": "PASS"}))


if __name__ == "__main__":
    main()
