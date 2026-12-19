#!/usr/bin/env python3
"""Offline selftest for rc6 (rework at every stage, aligned evidence limits, Phase-2 loop).

Regression cases from the pilot-24 audits 02 and 05 (30./31.10.2026):
- 03938/00964: figure captions lost when the reference filter dropped figure text.
- audit 05: protected (repaired / reviewer-added) atoms missing from the Phase-2 prompt;
  silent [PACKET_TRUNCATED] after the atom map was built; Phase-3 caps 100/130.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import phase2_build_fulltext_chunks as chunker  # noqa: E402
import phase2_fulltext_gate_v2_budgeted as gate  # noqa: E402
import phase3_rq_common as p3  # noqa: E402
import pipeline_repair as rp  # noqa: E402
from slr_review import write_review_bundle  # noqa: E402

PASSED: list[str] = []


def ok(name: str) -> None:
    PASSED.append(name)
    print(f"PASS {name}")


def _gate_args(**kw) -> argparse.Namespace:
    base = dict(max_packet_chars=90000, max_atom_chars=1000, max_s0_atoms=30, max_rq1_atoms=40, max_rq2_creation_atoms=30,
                max_rq2_sharing_atoms=30, max_rq2_usage_atoms=30, max_rq2_feedback_atoms=20, max_rq3_atoms=60, max_general_atoms=20,
                round2_max_packet_chars=300000, force_round2_ids=None, external_evidence_atoms={}, stage_exclusions={})
    base.update(kw)
    return argparse.Namespace(**base)


def _atoms(n: int, *, protected_from: int | None = None) -> list[dict]:
    out = []
    for i in range(1, n + 1):
        out.append({"atom_id": f"A{i:04d}", "page": 1 + i // 10, "text": f"Atom {i}: threat intelligence sharing evidence sentence number {i} with enough words to be realistic for the packet.",
                    "support_roles": ["rq2_sharing"], "atom_score": float(1000 - i), **({"protected": True} if protected_from and i >= protected_from else {})})
    return out


def test_caption_salvage() -> None:
    a = argparse.Namespace(min_chunk_chars=120, target_chunk_chars=950, max_chunk_chars=1250, overlap_sentences=1,
                           include_first_pages=4, include_last_pages=2, min_page_coverage=0.95)
    body = " ".join(f"Sentence {i} explains cooperative threat awareness between organisations in plain words." for i in range(14))
    fig = ("Fig. 8. Macro-F1 and Micro-F1 for the other infrastructure nodes across all classifiers.\n"
           "2019 2020 2021 [1] [2] [3] 0.81 0.79 2018 2017 [4] [5] (2016) (2015) Proc. IEEE ACM 2014 2013 [6] [7] Vol. 12 pp. 1-9 2012 2011 J. Smith, A. Doe, 2010, In: Proc.")
    pages = [{"page": 1, "text": body}, {"page": 2, "text": body + "\n" + fig}, {"page": 3, "text": body}]
    chunks, stats = chunker.build_chunks({"record_id": "X"}, pages, a)
    caps = [c for c in chunks if c["section_hint"] == "figure_caption"]
    assert caps and caps[0]["text"].startswith("Fig. 8.") and stats["reference_like_pages"] == [2], (caps, stats["reference_like_pages"])
    assert [c["document_order"] for c in chunks] == list(range(1, len(chunks) + 1))
    a.unfiltered_pages = {2}
    chunks2, _ = chunker.build_chunks({"record_id": "X"}, pages, a)
    assert any("0.81 0.79" in c["text"] for c in chunks2)
    ok("03938/00964: caption kept from text the reference filter drops; PROCESS_PAGES_NO_FILTER brings the page back")


def test_captions_outside_body_and_appendix_numbering() -> None:
    """rc7 (pilot 24): captions after the reference list or in back matter were dropped with
    that text (06628 Fig. A1 after the references, 03938 Fig. 2 next to author notes), and
    appendix numbering (Fig. A1, Table A.2) was not recognised; page coverage still said 100 %."""
    a = argparse.Namespace(min_chunk_chars=120, target_chunk_chars=950, max_chunk_chars=1250, overlap_sentences=1,
                           include_first_pages=4, include_last_pages=2, min_page_coverage=0.95)
    for line in ("Fig. A1 – Typical steps of a staged intrusion.", "Table A.2 Results per group", "Figure S3: Overview",
                 "Fig. 8. Macro-F1 per node type", "Table 4: Overview of the scales", "Figure IV. Process"):
        assert chunker.CAPTION_START_RE.match(line + " "), line
    for line in ("Figures show that", "Tables are useful", "Fig. caption without number"):
        assert not chunker.CAPTION_START_RE.match(line + " "), line
    body = " ".join(f"Sentence {i} explains cooperative threat awareness between organisations in plain words." for i in range(14))
    refs = "\n".join(f"[{i}] A. Author, B. Writer, Title of cited work number {i}, in: Proc. Conference on Security, 20{10+i}, pp. {i}-{i+9}."
                     for i in range(1, 16))
    pages = [{"page": p, "text": body} for p in range(1, 9)]
    pages.append({"page": 9, "text": "References\n" + refs})
    pages.append({"page": 10, "text": refs + "\nFig. A1 – Typical steps of a staged intrusion across several networks and phases of an attack."})
    pages.append({"page": 11, "text": "About the authors\nJane Doe is a researcher in a security group and works on information exchange.\n"
                                      "Figure 2. Conceptual design of cooperative threat awareness between the partner organisations."})
    chunks, stats = chunker.build_chunks({"record_id": "X"}, pages, a)
    texts = [c["text"] for c in chunks]
    assert any(t.startswith("Fig. A1 – Typical steps") for t in texts), texts[-3:]
    assert any(t.startswith("Figure 2. Conceptual design") for t in texts), texts[-3:]
    assert not any("A. Author, B. Writer" in t for t in texts), "reference entries must stay out of the chunks"
    assert stats["captions_in_raw_text"] == 2 and stats["captions_in_chunks"] == 2 and stats["captions_missing"] == [], stats
    # a caption that is still missing is named in the 08b recommendation, without blocking the record
    row = {"chunks": chunks, "stats": {**stats, "captions_missing": [{"page": 10, "caption": "Fig. A1 ..."}]}}
    ok_flag, reason, _ = chunker.fulltext_auto_decision(row)
    assert ok_flag and "caption" in reason and "PROCESS_PAGES_NO_FILTER" in reason and "[10]" in reason, reason
    ok("rc7: captions after the references and in back matter are kept, appendix numbering recognised, caption coverage reported")
    # rc7b: short table captions with a separator in back matter (pilot 00027, Tab. 4-7) are kept too;
    # a short line without separator is running text and stays out
    pages2 = pages[:9] + [{"page": 10, "text": refs + "\nTable 4. Participants.\nTable 5: Tasks per group\nTable 6 shows"}]
    chunks3, stats3 = chunker.build_chunks({"record_id": "X"}, pages2, a)
    texts3 = [c["text"] for c in chunks3]
    # rc9 (S500 15.11.2026): captions below the 40-character schema minimum join a neighbouring chunk
    assert any("Table 4. Participants." in t for t in texts3) and any("Table 5: Tasks per group" in t for t in texts3), texts3[-4:]
    assert all(len(t) >= 40 for t in texts3), [t for t in texts3 if len(t) < 40]
    assert not any(t.startswith("Table 6 shows") for t in texts3) and stats3["captions_missing"] == [], stats3["captions_missing"]
    ok("rc7b: short captions with a separator after the number (Table 4. Participants.) are kept from dropped text")


def test_phase2_round1_protected_and_no_cut() -> None:
    atoms = _atoms(200, protected_from=150)  # 51 protected, lowest relevance, beyond every quota
    packet, st = gate.build_evidence_packet({}, atoms, _gate_args())
    assert st["protected_in_packet"] == st["atoms_protected"] == 51, st
    assert "[PACKET_TRUNCATED]" not in packet and not st["packet_truncated_to_max_chars"]
    small = _gate_args(max_packet_chars=12000)
    packet2, st2 = gate.build_evidence_packet({}, atoms, small)
    assert len(packet2) <= 12000 or st2["packet_over_budget"], len(packet2)
    ids = set(st2["evidence_atoms_by_id"])
    for aid in ids:  # every atom in the map is in the text, whole
        assert st2["evidence_atoms_by_id"][aid]["text"] in packet2
    unmapped = [{"atom_id": "A0001", "page": 1, "text": "Audit-only atom about threat intelligence centrality in this paper, long enough.", "support_roles": ["audit"], "atom_score": 1.0}]
    _, st3 = gate.build_evidence_packet({}, unmapped, _gate_args())
    assert st3["atoms_in_packet"] == 1
    ok("Phase 2 round 1: protected atoms always in; budget drops whole atoms, never cuts text; unmapped roles go to context")


def test_round2_supplement_full_and_conflicts() -> None:
    atoms = _atoms(200)
    args = _gate_args(external_evidence_atoms={"R1": atoms, "R2": atoms, "R3": atoms})
    _, st = gate.build_evidence_packet({}, atoms, args)
    prepared1 = [{"record_id": r, "phase2_packet": {"evidence_atoms_by_id": st["evidence_atoms_by_id"]}} for r in ("R1", "R2", "R3")]
    keep = {"fulltext_gate": {"S0_pass": True, "exclude_code": None}, "routing": {"analytic_routes": ["A2", "B"]}, "model_output_raw": {"x": 1}}
    out = {"fulltext_gate": {"S0_pass": False, "exclude_code": "EX2"}, "routing": {"analytic_routes": []}}
    r1 = [{"record_id": "R1", **keep}, {"record_id": "R2", **out}, {"record_id": "R3", **out}]
    with tempfile.TemporaryDirectory() as d:
        force = Path(d) / "force.txt"; force.write_text("R3\n")
        args.force_round2_ids = str(force)
        prep = gate.prepare_round2(r1, prepared1, args)
    by = {p["record_id"]: p for p in prep}
    assert set(by) == {"R1", "R3"}, set(by)  # R2 excluded and not forced: sample suffices
    assert by["R1"]["phase2_round2_meta"]["mode"] == "supplement" and by["R1"]["phase2_round2_meta"]["atoms_added"] == 200 - st["atoms_in_packet"]
    assert len(by["R1"]["phase2_packet"]["evidence_atoms_by_id"]) == 200  # union: round 1 + round 2
    assert by["R3"]["phase2_round2_meta"]["mode"] == "full_recheck" and by["R3"]["phase2_round2_meta"]["atoms_added"] == 200
    system, user = gate.round2_user_prompt(by["R1"])
    assert gate.ROUND2_ADDENDUM.strip() in system and "EARLIER ASSESSMENT" in user and "ADDITIONAL EVIDENCE ATOMS" in user
    system3, user3 = gate.round2_user_prompt(by["R3"])
    assert system3 == gate.SYSTEM_PROMPT and "EARLIER ASSESSMENT" not in user3
    ok("Phase 2 round 2: supplement only for records that stay, full recheck for REEXTRACT, union atom map")


def test_round2_conflict_flag() -> None:
    from slr_review import phase2_review_flags
    row = {"fulltext_gate": {}, "routing": {"analytic_routes": ["B"]}, "phase2_round2": {"conflicts": ["route(s) removed: A2"]}}
    flags, blocking = phase2_review_flags(row)
    assert "round2_conflict" in blocking and any("A2" in f for f in flags)
    ok("round-2 decision against the paper needs a person (round2_conflict)")


def test_exclusion_without_evidence_flag() -> None:
    # Audit 27.11.2026: an exclusion whose cited atom IDs all failed the import is flagged at gate 15
    from slr_review import phase2_review_flags
    excluded = {"fulltext_gate": {"S0_pass": False, "exclude_code": "EX3", "evidence_atom_ids": []}, "routing": {"analytic_routes": []}}
    flags, blocking = phase2_review_flags(excluded)
    assert any(f.startswith("exclusion_without_cited_evidence") for f in flags) and not blocking, flags
    cited = {"fulltext_gate": {"S0_pass": False, "exclude_code": "EX3", "evidence_atom_ids": ["A0004"]}, "routing": {"analytic_routes": []}}
    assert not any(f.startswith("exclusion_without_cited_evidence") for f in phase2_review_flags(cited)[0])
    ex8_kept = {"fulltext_gate": {"S0_pass": True, "exclude_code": "EX8", "evidence_atom_ids": []}, "routing": {"analytic_routes": ["B"]}}
    assert not any(f.startswith("exclusion_without_cited_evidence") for f in phase2_review_flags(ex8_kept)[0])
    ok("gate 15 flags an exclusion without any cited atom (not blocking); EX8 with a route is no exclusion")


def test_phase3_all_atoms_and_protected() -> None:
    atoms = _atoms(300)
    atoms[5]["support_roles"] = ["s0"]; atoms[5]["protected"] = True; atoms[5]["semantic_query_types"] = []
    chosen, counts = p3.select_track_atoms(atoms, track="rq1", max_atoms=0)
    assert counts["omitted_by_max_atoms"] == 0
    assert any(a["atom_id"] == "A0006" for a in chosen)  # protected atom goes to every track
    capped, c2 = p3.select_track_atoms(atoms, track="rq2", max_atoms=130)
    assert len(capped) == 130 and c2["omitted_by_max_atoms"] > 0
    # Audit 27.11.2026: RQ1 also gets the atoms that carry only another track's labels
    # (the _atoms() fixture labels every atom rq2_sharing); before, RQ1 got 1 of 300 here.
    assert len(chosen) == 300 and counts["other_track"] == 299, counts
    for track in ("rq1", "rq2", "rq3"):
        sel, _ = p3.select_track_atoms(atoms, track=track, max_atoms=0)
        assert [a["atom_id"] for a in sel] == [a["atom_id"] for a in atoms], track  # document order, all atoms
    # with a cap, the track's own atoms still come first
    capped1, c3 = p3.select_track_atoms(atoms, track="rq1", max_atoms=1)
    assert [a["atom_id"] for a in capped1] == ["A0006"] and c3["omitted_by_max_atoms"] == 299
    ok("Phase 3: max_atoms 0 = every released atom in every track (RQ1 included); protected atoms first under a cap")


def test_retention_check_script() -> None:
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        atoms = [{"record_id": "R1", "atoms": [{"atom_id": "A0001"}, {"atom_id": "A0002", "protected": True}]}]
        (tmp / "atoms.jsonl").write_text("\n".join(json.dumps(x) for x in atoms) + "\n")
        (tmp / "p1.jsonl").write_text(json.dumps({"record_id": "R1", "phase2_packet": {"evidence_atoms_by_id": {"A0001": {}}}}) + "\n")
        run = lambda *a: subprocess.run([sys.executable, str(HERE / "evidence_retention_check.py"), *a], capture_output=True, text=True)
        r = run("--stage", "phase2_round1", "--atoms-jsonl", str(tmp / "atoms.jsonl"), "--round1-prepared", str(tmp / "p1.jsonl"), "--output-dir", str(tmp))
        assert r.returncode == 3 and "A0002" in r.stdout, r.stdout
        (tmp / "m.jsonl").write_text(json.dumps({"record_id": "R1", "fulltext_gate": {"S0_pass": True}}) + "\n")
        (tmp / "p2.jsonl").write_text(json.dumps({"record_id": "R1", "phase2_packet": {"evidence_atoms_by_id": {"A0002": {}}}}) + "\n")
        r = run("--stage", "phase2_complete", "--atoms-jsonl", str(tmp / "atoms.jsonl"), "--round1-prepared", str(tmp / "p1.jsonl"),
                "--round1-master", str(tmp / "m.jsonl"), "--round2-prepared", str(tmp / "p2.jsonl"), "--output-dir", str(tmp))
        assert r.returncode == 0, r.stdout
        # Audit 27.11.2026, phase3 stage: the prepared record still carries the full Phase-2
        # packet; the check must read the RQ packet (packet_meta) and require every released atom.
        full_p2 = {"evidence_atoms_by_id": {"A0001": {}, "A0002": {}}}
        gap = {"record_id": "R1", "phase2_packet": full_p2, "packet_meta": {"evidence_atoms_by_id": {"A0002": {}}, "atoms_omitted_by_max_atoms": 0}}
        (tmp / "rq1.jsonl").write_text(json.dumps(gap) + "\n")
        r = run("--stage", "phase3", "--atoms-jsonl", str(tmp / "atoms.jsonl"), "--phase3-prepared", f"rq1={tmp / 'rq1.jsonl'}", "--output-dir", str(tmp))
        assert r.returncode == 3 and "A0001" in r.stdout, r.stdout  # old code: PASS (read phase2_packet)
        gap["packet_meta"]["evidence_atoms_by_id"]["A0001"] = {}
        (tmp / "rq1.jsonl").write_text(json.dumps(gap) + "\n")
        r = run("--stage", "phase3", "--atoms-jsonl", str(tmp / "atoms.jsonl"), "--phase3-prepared", f"rq1={tmp / 'rq1.jsonl'}", "--output-dir", str(tmp))
        assert r.returncode == 0, r.stdout
    ok("automatic retention check: FAIL names the missing protected atom, PASS when round 2 completes the record; phase3 reads the RQ packet and needs every released atom")


def test_rework_stage_and_exclusion_category() -> None:
    import slr_apply_review as ap
    assert ap._rework_stage({"review_rework_stage": "Atome 11"}, "REEXTRACT", "R") == "phase2_evidence_atoms"
    for bad in ({"review_rework_stage": "Atome 11"}, "ACCEPT"), ({"review_rework_stage": "Phase 9"}, "REEXTRACT"):
        try:
            ap._rework_stage(bad[0], bad[1], "R"); raise AssertionError(bad)
        except ValueError:
            pass
    assert ap._exclusion_category({}, "EXCLUDE", "R") == "WISSENSCHAFTLICH"
    assert ap._exclusion_category({"review_exclusion_category": "nur_testlauf"}, "EXCLUDE", "R") == "NUR_TESTLAUF"
    assert ap._exclusion_category({}, "ACCEPT", "R") is None
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        rows = [{"record_id": "R1", "review_current": {"action": "REEXTRACT", "reason": "Belege fehlen", "rework_stage": "phase2_evidence_atoms", "repair_params": {}}},
                # rc7: rework of an API extraction needs a technical cause (same request is sent again)
                {"record_id": "R2", "review_current": {"action": "REEXTRACT", "reason": "RQ1 neu", "rework_stage": "phase3_rq1_extraction", "repair_params": {"cause": "invalid_response"}}}]
        rp.write_jsonl(tmp / "stop.jsonl", rows)
        run = lambda step, *x: subprocess.run([sys.executable, str(HERE / "pipeline_repair.py"), "plan", "--step-id", step, "--gate-step", "26b_bridge_review",
                                                "--stop-jsonl", str(tmp / "stop.jsonl"), "--repairs-dir", str(tmp / "_repairs"), "--overrides-json",
                                                str(tmp / "_repairs" / "ov.json"), "--out-text", str(tmp / "plan.txt"), *x], capture_output=True, text=True)
        r = run("phase3_cross_rq_bridge")
        assert r.returncode == 0, (r.stdout, r.stderr)
        order = json.loads(Path((tmp / "_repairs" / "26b_bridge_review" / "LATEST_ORDER.txt").read_text()).read_text())
        assert order["local_atoms"] and order["batches"] == ["rq1"] and order["kind"] == "mixed"
        assert json.loads((tmp / "_repairs" / "ov.json").read_text())["records"]["R1"]["full_coverage"] is True
        rp.write_jsonl(tmp / "stop.jsonl", [{"record_id": "R3", "review_current": {"action": "REEXTRACT", "reason": "x", "repair_params": {}}}])
        r = run("phase3_cross_rq_bridge")
        assert r.returncode == 4 and "URSACHE FEHLT" in (tmp / "plan.txt").read_text()
    ok("'cause lies in stage' sends rework to atoms / RQ1 from a synthesis gate; without it a clear message; exclusion category")


def test_convert_semantic_and_human_sheet() -> None:
    from openpyxl import load_workbook
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        rows = [{"record_id": "02092", "windows": [], "stats": {}}]
        x, _ = write_review_bundle(rows, tmp, step_id="phase2_semantic_candidates", next_step="n", auto_decision=lambda r: (True, "ok"), context_fields=[])
        wb = load_workbook(x)
        assert wb.sheetnames[0] == "So_gehts" and "Semantik" in str(wb["So_gehts"]["A1"].value)
        ws = wb["review_decisions"]; h = [c.value for c in ws[1]]
        ws.cell(2, h.index("reviewer_action") + 1).value = "REEXTRACT"; ws.cell(2, h.index("reviewer_reason") + 1).value = "Abschnitte 5.3-5.6 fehlen"
        ws.cell(2, h.index("reviewer_name") + 1).value = "Mathis Mueller"
        wb.save(x)
        order = {"records": [{"record_id": "02092", "kind": "semantic_convert", "params": {"protect_chunk_ids": ["ALL"]}}]}
        (tmp / "order.json").write_text(json.dumps(order))
        subprocess.run([sys.executable, str(HERE / "pipeline_repair.py"), "convert-semantic", "--order", str(tmp / "order.json"), "--review-file", str(x),
                        "--out-text", str(tmp / "c.txt")], check=True, capture_output=True)
        import slr_apply_review as ap
        reviews, _ = ap.load_review(x, rows, "phase2_semantic_candidates")
        r = reviews["02092"]
        assert r["reviewer_action"] == "MODIFY" and r["review_add_chunk_ids"] == "ALL" and "Nacharbeit" in r["reviewer_reason"]
        guide = (x.parent / (x.stem + "_REVIEW_GUIDE.md")).read_text(encoding="utf-8")
        assert "## So geht's" in guide and "Was du waehlen kannst" in guide
    ok("semantic REEXTRACT is converted to MODIFY + ALL chunks in the workbook; 'So geht's' sheet and guide block for people")


def _judgment(rid: str, *, s0_ids: list[str], rq2_ids: list[str], exclude: bool = False) -> dict:
    return {"record_id": rid, "fulltext_gate": {
        "I0_cyber_context": True, "I1_cti_centrality": not exclude, "I2_scholarliness": True,
        "S1_superseded": False, "S2_hidden_cti": False, "S3_standards_formats": False, "S4_secondary_study": False,
        "exclude_code": "EX2" if exclude else None,
        "rq1_definition_substance": "not_eligible", "rq1_gate_level": "not_eligible",
        "rq2_process_substance": "not_eligible" if exclude else "eligible", "rq2_gate_level": "not_eligible" if exclude else "deep_A2",
        "rq2_creation_signal": False, "rq2_sharing_signal": not exclude, "rq2_usage_signal": False, "rq2_feedback_signal": False,
        "rq2_structural_elements_detected": [] if exclude else ["activity", "artifact"],
        "rq3_field_dimensions_detected": [], "rq3_cti_field_link": "none",
        "evidence_support": {"s0_atom_ids": s0_ids, "exclusion_atom_ids": s0_ids if exclude else [], "rq1_atom_ids": [],
                             "rq2_creation_atom_ids": [], "rq2_sharing_atom_ids": [] if exclude else rq2_ids, "rq2_usage_atom_ids": [],
                             "rq2_feedback_atom_ids": [], "rq3_atom_ids": []},
        "confidence": "HIGH", "notes": None}}


def _response_line(cid: str, obj: dict) -> str:
    return json.dumps({"custom_id": cid, "response": {"status_code": 200, "body": {"status": "completed", "output": [
        {"type": "message", "content": [{"type": "output_text", "text": json.dumps(obj)}]}]}}, "error": None})


def test_round2_cli_end_to_end() -> None:
    """Gate CLI: round-1 export/import, round-2 export (only the record that stays), round-2 import with
    a delta atom cited; the merged master carries round-2 decisions and the round-1 view."""
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        master = [{"record_id": r, "title": f"Paper {r}", "routing": {"to_phase2": True},
                   "formal_metadata": {"formal_eligibility_status": "PASS"}} for r in ("R1", "R2")]
        (tmp / "m.jsonl").write_text("\n".join(json.dumps(x) for x in master) + "\n")
        atoms = _atoms(160)
        (tmp / "atoms.jsonl").write_text("\n".join(json.dumps({"record_id": r, "atoms": atoms}) for r in ("R1", "R2")) + "\n")
        g = [sys.executable, str(HERE / "phase2_fulltext_gate_v2_budgeted.py"), "--phase1-master", str(tmp / "m.jsonl"),
             "--evidence-atoms-jsonl", str(tmp / "atoms.jsonl"), "--max-output-tokens", "4500"]
        run = lambda *a: subprocess.run(g + list(a), capture_output=True, text=True)
        r = run("--output-dir", str(tmp / "r1"), "--mode", "export", "--write-batch-jsonl")
        assert r.returncode == 0, r.stderr[-800:]
        shown = list(json.loads((tmp / "r1" / "phase2_prepared_records.jsonl").read_text().splitlines()[0])["phase2_packet"]["evidence_atoms_by_id"])
        delta_id = next(a["atom_id"] for a in atoms if a["atom_id"] not in shown)
        (tmp / "r1_res.jsonl").write_text("\n".join([_response_line("phase2:R1", _judgment("R1", s0_ids=[shown[0]], rq2_ids=[shown[1]])),
                                                      _response_line("phase2:R2", _judgment("R2", s0_ids=[shown[0]], rq2_ids=[], exclude=True))]) + "\n")
        r = run("--output-dir", str(tmp / "r1imp"), "--mode", "import-responses", "--responses-jsonl", str(tmp / "r1_res.jsonl"))
        assert r.returncode == 0, r.stderr[-1500:]
        r2 = ["--round", "2", "--round1-master", str(tmp / "r1imp" / "phase2_fulltext_master.jsonl"),
              "--round1-prepared", str(tmp / "r1" / "phase2_prepared_records.jsonl"), "--output-dir", str(tmp / "r2")]
        r = run(*r2, "--mode", "export")
        assert r.returncode == 0, r.stderr[-1500:]
        batch = [json.loads(x) for x in (tmp / "r2" / "phase2_openai_batch.jsonl").read_text().splitlines() if x.strip()]
        assert [b["custom_id"] for b in batch] == ["phase2:R1"], batch
        assert "ADDITIONAL EVIDENCE ATOMS" in json.dumps(batch[0])
        (tmp / "r2_res.jsonl").write_text(_response_line("phase2:R1", _judgment("R1", s0_ids=[shown[0]], rq2_ids=[shown[1], delta_id])) + "\n")
        r = run(*r2, "--mode", "import-responses", "--responses-jsonl", str(tmp / "r2_res.jsonl"))
        assert r.returncode == 0, r.stderr[-1500:]
        merged = {x["record_id"]: x for x in map(json.loads, (tmp / "r2" / "phase2_fulltext_master.jsonl").read_text().splitlines())}
        assert merged["R1"]["phase2_round2"]["mode"] == "supplement" and not merged["R1"]["phase2_round2"]["conflicts"]
        assert delta_id in merged["R1"]["fulltext_gate"]["evidence_support"]["rq2_sharing_atom_ids"]
        assert "phase2_round2" not in merged["R2"]  # excluded on the sample, unchanged
    ok("gate CLI end to end: round 1 -> round 2 only for the record that stays -> a round-2 atom is cited in the merged master")


def test_guides_explain_why_and_second_coder_aligned() -> None:
    """Deliberate limits are explained to every reviewer (person, other AI); the Claude second coder imports with the primary's limits."""
    import shutil
    from openpyxl import Workbook
    import human_guides as hg
    md = "\n".join(hg.human_block_markdown("x.xlsx", "phase2_fulltext_chunks"))
    for needle in ("**Warum so:**", "Bildunterschriften", "woertliches Zitat", "Pruefmassstab", "nie der Ausschluss"):
        assert needle in md, needle
    wb = Workbook(); hg.add_human_sheet(wb, "phase2_gate_master")
    cells = " ".join(str(c.value) for row in wb["So_gehts"].iter_rows() for c in row if c.value)
    assert "Warum so" in cells and "Stichprobe" in cells and "Pruefmassstab" in cells
    sc = (HERE / "RUN_CLAUDE_SECOND_CODER.ps1").read_text(encoding="utf-8")
    assert "evidence_policy.json" in sc and "+ $P2_PACKET_ARGS" in sc and '"75000"' not in sc and "$P3_ATOMS_RQ1" in sc
    assert "-ForegroundColor Green\n }" not in sc and "'^wave_[0-9]+$'" in sc  # regex line was corrupted on the branch
    # a stray line " -ForegroundColor Green" at the end made the script fail after all work was done (exit 1)
    assert not [ln for ln in sc.splitlines() if ln.lstrip().startswith("-ForegroundColor")]
    # snowball runs: Phase 3 is imported from the merged base + waves inputs; child runs use the wave's PDF map
    assert "snowball_merge_summary.json" in sc and sc.count('"--phase2-master",$P3_PHASE2_MASTER,"--evidence-atoms-jsonl",$P3_ATOMS_JSONL') == 3
    assert "phase2_manual_pdf_map_snowball.csv" in sc
    pwsh = shutil.which("pwsh")
    if pwsh:
        cmd = ("$e=$null;$t=$null;[void][System.Management.Automation.Language.Parser]::ParseFile('" + str(HERE / "RUN_CLAUDE_SECOND_CODER.ps1")
               + "',[ref]$t,[ref]$e); if($e){exit 1}")
        assert subprocess.run([pwsh, "-NoProfile", "-Command", cmd]).returncode == 0, "RUN_CLAUDE_SECOND_CODER.ps1 does not parse"
    ok("guides carry 'Warum so' and the Pruefmassstab (images/captions); second coder parses and uses the run's evidence policy")


def test_colab_handoff_is_self_contained() -> None:
    """The semantic builder runs in Colab only with the files the runner hands off (rc6: human_guides.py was missing)."""
    import re
    import shutil
    from pipeline_fulltext_indexed_selftest import make_record
    for runner in ("RUN_CTIpedia_30_ONECLICK_EX569.ps1", "RUN_CTIpedia_FULL_ONECLICK_EX569.ps1"):
        text = (HERE / runner).read_text(encoding="utf-8")
        block = text[text.index("function Write-ColabHandoff"):text.index("function Receive-ColabResults")]
        names = re.findall(r'Join-Path \$PIPE "([^"]+)"\);Name=', block)
        assert "human_guides.py" in names and "phase2_build_semantic_windows.py" in names, (runner, names)
    colab_required = (HERE / "COLAB_RUN_SEMANTIC_V4.py").read_text(encoding="utf-8")
    notebook = (HERE.parent / "notebooks" / "CTIpedia_Semantic_Retrieval_Colab.ipynb").read_text(encoding="utf-8")
    with tempfile.TemporaryDirectory() as d:
        work = Path(d) / "ctipedia_handoff"; work.mkdir()
        # 28.11.2026: colab_finalize_semantic.py is handed off for notebook cell 5c only (finish a complete checkpoint);
        # the builder does not import it, so it is not a required input of COLAB_RUN or notebook cell 4
        assert "colab_finalize_semantic.py" in names and "colab_finalize_semantic.py" in notebook, names
        for n in names:
            shutil.copy2(HERE / n, work / n)
            if n.endswith(".py") and n not in {"COLAB_RUN_SEMANTIC_V4.py", "colab_finalize_semantic.py"}:
                assert f'"{n}"' in colab_required and f"'{n}'" in notebook, f"{n} missing in the Colab/notebook check list"
        shutil.copy2(HERE / "semantic_retrieval_config_v4.json", work / "semantic_retrieval_config_v4.json")
        rows = []
        for i in range(3):
            rec = make_record(10 + i); rec["record_id"] = f"C{i:03d}"; rec["stats"]["record_id"] = rec["record_id"]; rows.append(rec)
        (work / "phase2_fulltext_chunks_READY.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
        # -E -s: like Colab (python3 script.py): only the handoff folder is on sys.path, no PYTHONPATH, no user site
        proc = subprocess.run([sys.executable, "-E", "-s", str(work / "phase2_build_semantic_windows.py"),
                               "--fulltext-chunks-jsonl", str(work / "phase2_fulltext_chunks_READY.jsonl"),
                               "--retrieval-config", str(work / "semantic_retrieval_config_v4.json"),
                               "--backend", "local_tfidf", "--allow-dependency-fallback", "--output-dir", str(work / "out")],
                              cwd=work, capture_output=True, text=True)
        assert proc.returncode == 0, proc.stderr[-2000:]
        guide = work / "out" / "review" / "phase2_semantic_candidates_review_REVIEW_GUIDE.md"
        assert guide.exists() and "## So geht's" in guide.read_text(encoding="utf-8")
        from openpyxl import load_workbook
        assert load_workbook(work / "out" / "review" / "phase2_semantic_candidates_review.xlsx").sheetnames[0] == "So_gehts"
    ok("Colab handoff is self-contained: the semantic builder runs from the handed-off files alone (human_guides.py included)")
def test_protected_above_round1_budget_sent_in_full() -> None:
    """Pilot 24 (02.11.): a full atom rework protects every atom (02092: 189,844 characters); the export
    stopped at 90,000. Protected atoms now go in full; only the round-2 ceiling stops the export."""
    import io
    from contextlib import redirect_stdout
    atoms = _atoms(120, protected_from=1)  # every atom protected
    rec = {"record_id": "02092", "title": "t"}
    with tempfile.TemporaryDirectory() as d:
        args = _gate_args(max_packet_chars=5000, external_evidence_atoms={"02092": atoms})
        buf = io.StringIO()
        with redirect_stdout(buf):
            prepared = gate.prepare_records([rec], Path(d), args)
        st = prepared[0]["phase2_packet"]
        assert st["packet_over_budget"] and st["protected_in_packet"] == 120 and st["atoms_in_packet"] == 120, st["atoms_in_packet"]
        assert "sent in full" in buf.getvalue()
        try:
            gate.prepare_records([rec], Path(d), _gate_args(max_packet_chars=5000, round2_max_packet_chars=6000, external_evidence_atoms={"02092": atoms}))
            raise AssertionError("expected a stop above the round-2 ceiling")
        except SystemExit as exc:
            assert "round2-max-packet-chars" in str(exc)
    ok("protected atoms above the round-1 budget are sent in full and reported; only the round-2 ceiling stops the export")


def main() -> None:
    for t in (test_caption_salvage, test_captions_outside_body_and_appendix_numbering, test_phase2_round1_protected_and_no_cut, test_round2_supplement_full_and_conflicts,
              test_round2_conflict_flag, test_exclusion_without_evidence_flag, test_phase3_all_atoms_and_protected, test_retention_check_script,
              test_rework_stage_and_exclusion_category, test_convert_semantic_and_human_sheet, test_round2_cli_end_to_end,
              test_guides_explain_why_and_second_coder_aligned, test_colab_handoff_is_self_contained,
              test_protected_above_round1_budget_sent_in_full):
        t()
    print(json.dumps({"suite": "pipeline_rc6_selftest", "passed": len(PASSED), "status": "PASS"}))


if __name__ == "__main__":
    main()
