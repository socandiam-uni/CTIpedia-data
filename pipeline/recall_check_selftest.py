"""Selftest for pipeline/ab_test/recall_check.py (recall check before the 500 run), offline.

A synthetic base run with one record routed to RQ2 and one not. Checks that the sample keeps the
hard case and seals the reasons, and that the trace names the right stage for every quote:
reaches the end, lost at the atoms, lost at the RQ2 route, lost at the element, not in the full text.

rq2-rerun (rc8): the annotated papers through the current RQ2 extractor, offline: the frozen rc7 copy
writes the "base run" requests, the rerun exports with rc8 (same packets), the batch is stubbed with a
model answer, the real import runs, trace --rq2-dir and trace-arms read the rerun.
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "ab_test"))

import recall_check as rc  # noqa: E402
import phase3_extract_rq2_process_instances as rq2  # noqa: E402

PASSED: list[str] = []
USE = "The security operations centre uses the enriched indicators to prioritise alerts during triage of incidents."
OTHER = "Section five discusses the legal framework of data protection in the member states in great detail here."
NOROUTE = "Analysts consume the weekly threat report when they plan patching for the exposed servers of the bank."


def ok(name: str) -> None:
    PASSED.append(name)
    print("PASS", name)


def _w(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


def _req(cid: str, lines: list[str]) -> dict:
    return {"custom_id": cid, "body": {"input": [{"role": "system", "content": [{"type": "input_text", "text": "sys"}]},
                                                 {"role": "user", "content": [{"type": "input_text", "text": "\n".join(lines)}]}]}}


def build(root: Path) -> tuple[Path, Path]:
    run, ab = root / "run", root / "ab"
    _w(run / "02_fulltext_chunks" / "phase2_fulltext_chunks.jsonl", [
        {"record_id": "11111_paper_one", "title": "Paper one", "pdf_path": "D:\\L\\11111.pdf",
         "chunks": [{"chunk_id": "C00001", "page": 1, "text": USE}, {"chunk_id": "C00002", "page": 2, "text": OTHER}]},
        {"record_id": "22222_paper_two", "title": "Paper two", "pdf_path": "D:\\L\\22222.pdf",
         "chunks": [{"chunk_id": "C00001", "page": 1, "text": NOROUTE}]}])
    _w(run / "04_evidence_atoms_reviewed" / "phase2_evidence_atoms_CONTINUE.jsonl", [
        {"record_id": "11111_paper_one", "atoms": [{"atom_id": "A0001", "text": USE}]},
        {"record_id": "22222_paper_two", "atoms": [{"atom_id": "A0001", "text": NOROUTE}]}])
    _w(run / "05_phase2_gate_export" / "phase2_openai_batch.jsonl", [
        _req("phase2:11111_paper_one", ["record_id: 11111", "A0001 | p.1 | section=x :: " + USE]),
        _req("phase2:22222_paper_two", ["A0001 | p.1 | section=x :: " + NOROUTE])])
    _w(run / "07_phase2_final" / "phase2_fulltext_master_FINAL.jsonl", [
        {"record_id": "11111_paper_one", "routing": {"disposition": "ANALYTIC_KEEP", "analytic_routes": ["A2"], "to_rq2_corpus": True}},
        {"record_id": "22222_paper_two", "routing": {"disposition": "ANALYTIC_KEEP", "analytic_routes": ["B"], "to_rq2_corpus": False}}])
    _w(run / "09_phase3_rq2" / "phase3_rq2_openai_batch.jsonl", [_req("rq2:11111_paper_one", ["A0001 | p.1 | section=x :: " + USE])])
    _w(run / "09_phase3_rq2" / "phase3_rq2_process_master.jsonl", [
        {"record_id": "11111_paper_one", "process_instances": [
            {"id": 1, "evidence_atom_ids": ["A0001"], "usage_contexts": ["alert triage"], "feedback_sources": [],
             "process_relations": [{"source": "indicators", "relation": "uses", "target": "soc", "evidence_atom_ids": ["A0001"]}]}]}])
    ab.mkdir(parents=True)
    (ab / "ab_ids_20.txt").write_text("11111_paper_one\n22222_paper_two\n33333_paper_three\n", encoding="utf-8")
    return run, ab


def test_constants() -> None:
    assert rc.CREATION_RELATIONS == rq2.CREATION_RELATIONS and rc.SHARING_RELATIONS == rq2.SHARING_RELATIONS
    assert rc.USAGE_RELATIONS == rq2.USAGE_RELATIONS and rc.RETURN_RELATIONS == rq2.RETURN_RELATIONS
    props = rq2.schema().get("schema", rq2.schema())["properties"]["process_instances"]["items"]["properties"]
    for el, (fields, _) in rc.ELEMENTS.items():
        assert all(f in props for f in fields), (el, fields)
    ok("relation sets and element fields match the RQ2 extractor")


def test_matching() -> None:
    q = rc.grams("The SOC uses enriched indi-\ncators to prioritise alerts.")
    assert rc.best_match(q, [("C1", rc.grams("the soc uses enriched indicators to prioritise alerts"))])["found"]
    half = rc.grams("the soc uses enriched indicators")
    split = rc.best_match(rc.grams("the soc uses enriched indicators to prioritise alerts during triage"),
                          [("A1", half), ("A2", rc.grams("to prioritise alerts during triage"))])
    assert split["found"] and set(split["units"]) == {"A1", "A2"}, split
    assert not rc.best_match(rc.grams(OTHER), [("C1", rc.grams(USE))])["found"]
    ok("matching: hyphenation and case, quote across two units, unrelated text not found")


def test_sample_and_trace(root: Path) -> None:
    from openpyxl import load_workbook
    run, ab = build(root)
    out = root / "out"
    rc.main(["--ab-dir", str(ab), "--run-dir", str(run), "--out-dir", str(out), "sample", "--n", "2"])
    sealed = json.loads((out / "_sealed" / "selection_DO_NOT_OPEN_BEFORE_TRACE.json").read_text(encoding="utf-8"))
    reasons = {s["record_id"]: s["reason"] for s in sealed["selection"]}
    assert reasons.get("22222_paper_two") == "phase2_no_rq2_route" and len(reasons) == 2, reasons
    assert sealed["categories_in_ab20"]["not_in_phase2"] == 1
    wb = load_workbook(out / "RECALL_ANNOTATION.xlsx")
    assert "reason" not in json.dumps([[c.value for c in r] for r in wb["Paper"].iter_rows()]), "reasons stay sealed"
    assert wb["Elemente"].max_row == 1 + 2 * len(rc.GUIDE_ELEMENTS["rc7"])  # default guide rc7, as for the recall-10 annotation
    wsb = wb["Belege"]
    wsb.append(["11111_paper_one", "NUTZUNG", USE, 1, "TEXT", "EIGENER_BEITRAG", "JA", ""])
    wsb.append(["11111_paper_one", "NUTZUNG", OTHER, 2, "TEXT", "HINTERGRUND", "JA", ""])
    wsb.append(["11111_paper_one", "FEEDBACK", USE, 1, "TEXT", "EIGENER_BEITRAG", "NEIN", ""])
    wsb.append(["11111_paper_one", "OUTCOME", "Figure 3 shows the mean time to respond fell by forty percent after deployment.", 5, "ABBILDUNG", "EIGENER_BEITRAG", "JA", ""])
    wsb.append(["22222_paper_two", "NUTZUNG", NOROUTE, 1, "TEXT", "EIGENER_BEITRAG", "JA", ""])
    status = {("11111", "NUTZUNG"): "VORHANDEN", ("11111", "FEEDBACK"): "VORHANDEN", ("11111", "OUTCOME"): "VORHANDEN",
              ("22222", "NUTZUNG"): "VORHANDEN"}
    for row in wb["Elemente"].iter_rows(min_row=2):
        row[2].value = status.get((rc.prefix(row[0].value), row[1].value), "NICHT_BERICHTET")
    wb.save(out / "RECALL_ANNOTATION.xlsx")
    rc.main(["--ab-dir", str(ab), "--run-dir", str(run), "--out-dir", str(out), "trace"])
    res = json.loads((out / "RECALL_TRACE.json").read_text(encoding="utf-8"))
    lost = [(b["record_id"][:5], b["element"], b["verloren_bei"]) for b in res["belege"]]
    assert lost == [("11111", "NUTZUNG", "-"), ("11111", "NUTZUNG", "4_atome"), ("11111", "FEEDBACK", "10_rq2_element_maschine"),
                    ("11111", "OUTCOME", "1_volltext"), ("22222", "NUTZUNG", "7_rq2_route")], lost
    assert res["belege"][0]["2_semantik_kandidaten"] == "n/a", "missing stage files are n/a, not a loss"
    cmp = {(m["record_id"][:5], m["element"]): m["vergleich_maschine"] for m in res["elemente"]}
    assert cmp[("11111", "NUTZUNG")] == "beide" and cmp[("11111", "FEEDBACK")] == "nur_mensch"
    assert cmp[("22222", "NUTZUNG")] == "nur_mensch" and cmp[("11111", "ERZEUGUNG")] == "keiner"
    assert "Wie weit kommen die Belege" in (out / "RECALL_TRACE.md").read_text(encoding="utf-8")
    ok("sample keeps the hard case and seals the reasons; trace names the stage: end, atoms, element, full text, RQ2 route")


def test_rq2_rerun(root: Path) -> None:
    import importlib.util
    import os
    import subprocess
    from openpyxl import Workbook
    run, out = root / "run", root / "out"
    atoms = [{"atom_id": "A0001", "page": 1, "section_hint": "method", "rq_hint": "rq2_creation", "support_roles": ["rq2_creation"],
              "text": "Our platform collects indicators from partner feeds and enriches them into threat reports."},
             {"atom_id": "A0002", "page": 6, "section_hint": "conclusion", "rq_hint": "rq2_usage", "support_roles": ["rq2_usage"],
              "text": "We expect the platform to help analysts detect intrusions earlier."}]
    _w(run / "04_evidence_atoms_reviewed" / "phase2_evidence_atoms_CONTINUE.jsonl",
       [{"record_id": "11111_paper_one", "atoms": atoms}, {"record_id": "44444_paper_four", "atoms": atoms}])
    p2row = lambda rid: {"record_id": rid, "title": f"T {rid}", "fulltext_gate": {"S0_pass": True, "exclude_code": None},  # noqa: E731
                         "routing": {"disposition": "ANALYTIC_KEEP", "analytic_routes": ["A2"]}}
    _w(run / "07_phase2_final" / "phase2_fulltext_master_FINAL.jsonl", [p2row("11111_paper_one"), p2row("44444_paper_four")])
    # "base run": the frozen rc7 script exports both records (gpt-6.1-terra, effort high)
    env = {**os.environ, "PYTHONPATH": str(HERE), "CTIPEDIA_REASONING_EFFORT": "high"}
    base = run / "09_phase3_rq2"
    subprocess.run([sys.executable, "-W", "ignore", str(HERE / "ab_test" / "legacy_rc7" / "phase3_extract_rq2_process_instances.py"),
                    "--phase2-master", str(run / "07_phase2_final" / "phase2_fulltext_master_FINAL.jsonl"),
                    "--evidence-atoms-jsonl", str(run / "04_evidence_atoms_reviewed" / "phase2_evidence_atoms_CONTINUE.jsonl"),
                    "--output-dir", str(base), "--model", "gpt-6.1-terra-2026-10-26", "--max-atoms", "0", "--max-output-tokens", "14000",
                    "--mode", "export", "--write-batch-jsonl"], check=True, env=env, capture_output=True)
    assert len(rc.load_jsonl(base / "phase3_rq2_openai_batch.jsonl")) == 2
    out.mkdir(parents=True)
    wb = Workbook()
    ws = wb.active
    ws.title = "Belege"
    ws.append(["record_id", "element", "zitat", "seite", "ort", "kontext", "explizit", "kommentar"])
    ws.append(["11111_paper_one", "OUTCOME", atoms[1]["text"], 6, "TEXT", "EIGENER_BEITRAG", "JA", ""])
    we = wb.create_sheet("Elemente")
    we.append(["record_id", "element", "status"])
    we.append(["11111_paper_one", "OUTCOME", "VORHANDEN"])
    we.append(["11111_paper_one", "FEEDBACK", "NICHT_BERICHTET"])
    wb.save(out / "RECALL_ANNOTATION.xlsx")
    # the batch step is stubbed: a model answer under the rc8 schema
    spec = importlib.util.spec_from_file_location("ab_test_rc7_stub", HERE / "ab_test" / "ab_test_rc7.py")
    ab = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ab)
    sent = []
    answer = {"record_id": "11111_paper_one", "paper_meta": {"paper_type": "design_science", "cti_centrality": "core"},
              "paper_level_process_summary": {"models_referenced": [], "contribution_modes": ["proposes_new"], "evaluation_present": False,
                                              "evaluation_scope": "none", "evaluation_object": None, "evaluation_evidence_atom_ids": [],
                                              "quality_dimensions": [], "quality_scope": [], "confidence": "MEDIUM", "notes": None},
              "process_instances": [{
                  "id": 1, "instance_origin": "own_contribution", "origin_reference": None,
                  "process_instance_type": "platform_workflow", "process_scope": "technical_system",
                  "instance_description": "The platform collects and enriches indicators into reports.", "triggers": [], "input_sources": [],
                  "transformation_activities": ["collection", "enrichment"], "artifacts": [], "actors": [], "intended_consumers": ["analysts"],
                  "information_requirements": [], "requirement_types": [], "sharing_mechanisms": [], "governance_conditions": [], "barriers": [],
                  "usage_contexts": [], "decisions_actions": [], "outcomes": [], "claimed_benefits": ["improved_detection"],
                  "feedback_sources": [], "feedback_mechanisms": [], "feedback_target": None, "feedback_scope": "none",
                  "process_relations": [{"source": "platform", "source_type": "system", "relation": "produces", "target": "threat report",
                                         "target_type": "artifact", "evidence_atom_ids": ["A0001"]}],
                  "intelligence_transformation_claim": "implicit_transformation_to_intelligence", "transformation_modes": ["enrichment"],
                  "cti_link_evidence_atom_ids": ["A0001"], "evidence_atom_ids": ["A0001", "A0002"],
                  "cell_evidence": [{"dimension": "claimed_benefits", "value": "improved_detection", "support_status": "context_stated",
                                     "evidence_atom_ids": ["A0002"], "basis": None}],
                  "value_atoms": [{"field": "intended_consumers", "value": "analysts", "atom_ids": ["A0002"]}],
                  "confidence": "MEDIUM", "notes": None}],
              "rq2_notes": None}

    def fake_run_batch(req, res, job, log, dry_run=False):
        rows = rc.load_jsonl(req)
        sent.append([r["custom_id"] for r in rows])
        res.write_text("".join(json.dumps({"custom_id": r["custom_id"], "response": {"status_code": 200, "body": {
            "status": "completed", "model": r["body"]["model"], "usage": {"input_tokens": 1000, "output_tokens": 500},
            "output": [{"type": "message", "content": [{"type": "output_text", "text": json.dumps(answer)}]}]}}}) + "\n" for r in rows),
            encoding="utf-8")
        return res
    ab.run_batch = fake_run_batch
    real_driver = rc._driver
    rc._driver = lambda: ab
    try:
        rc.main(["--run-dir", str(run), "--out-dir", str(out), "--ab-dir", str(root / "ab_none"), "rq2-rerun", "--dry-run"])
        d = out / "rq2_rerun_rc8"
        st = json.loads((d / "rq2_rerun_state.json").read_text(encoding="utf-8"))
        assert st["records"] == ["11111_paper_one"] and st["prompt_version"].endswith("prompt8_rc9"), st
        assert st["model"] == "gpt-6.1-terra-2026-10-26" and st["reasoning_effort"] == "high" and st["max_output_tokens"] == "14000", st
        assert st["packets_identical_to_base"] == "1/1", "rc8 sends the same packet as the rc7 base run"
        req = rc.load_jsonl(d / "phase3_rq2_openai_batch.jsonl")[0]["body"]
        assert req["reasoning"]["effort"] == "high" and "claimed_benefits" in json.dumps(req["text"])
        assert not sent and not (d / "phase3_rq2_process_master.jsonl").exists(), "dry run sends nothing"
        # a dry run with an older prompt is exported again automatically (here: simulated by editing the request file)
        reqp = d / "phase3_rq2_openai_batch.jsonl"
        rows = rc.load_jsonl(reqp)
        rows[0]["body"]["input"][0]["content"][0]["text"] = "an older system prompt"
        reqp.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
        rc.main(["--run-dir", str(run), "--out-dir", str(out), "--ab-dir", str(root / "ab_none"), "rq2-rerun"])
        assert rc._system_text(rc.load_jsonl(reqp)[0]) == rc._current_rq2_system_prompt(), "stale export must be rewritten before sending"
    finally:
        rc._driver = real_driver
    assert sent == [["phase3_rq2:11111_paper_one"]] or len(sent) == 1, sent
    master = rc.load_jsonl(d / "phase3_rq2_process_master.jsonl")
    inst = master[0]["process_instances"][0]
    assert inst["claimed_benefits"] == ["improved_detection"] and inst["outcomes"] == [] and "usage" not in inst["domains_present"], inst
    # an answer to a request sent before rc8 (no claimed_benefits, e.g. the second coder on the rc7 base run)
    # is imported by today's extractor unchanged, not quarantined
    old_answer = json.loads(json.dumps(answer))
    old_answer["process_instances"][0].pop("claimed_benefits")
    old_answer["process_instances"][0].pop("instance_origin")
    old_answer["process_instances"][0].pop("origin_reference")
    old_answer["process_instances"][0]["cell_evidence"] = []
    old_res = root / "old_answer_results.jsonl"
    old_res.write_text(json.dumps({"custom_id": "phase3_rq2:11111_paper_one", "response": {"status_code": 200, "body": {
        "status": "completed", "output": [{"type": "message", "content": [{"type": "output_text", "text": json.dumps(old_answer)}]}]}}}) + "\n",
        encoding="utf-8")
    subprocess.run([sys.executable, "-W", "ignore", str(HERE / "phase3_extract_rq2_process_instances.py"), "--phase2-master", str(d / "inputs" / "phase2_fulltext_master_FINAL_recall.jsonl"),
                    "--evidence-atoms-jsonl", str(run / "04_evidence_atoms_reviewed" / "phase2_evidence_atoms_CONTINUE.jsonl"),
                    "--output-dir", str(root / "old_import"), "--max-atoms", "0", "--mode", "import-responses", "--responses-jsonl", str(old_res),
                    "--request-prompt-version", "phase3_rq2_process_instances_v4_prompt5_rc7"],
                   check=True, env=env, capture_output=True)
    old_master = rc.load_jsonl(root / "old_import" / "phase3_rq2_process_master.jsonl")
    assert old_master and old_master[0]["process_instances"] and "claimed_benefits" not in old_master[0]["process_instances"][0], old_master
    assert old_master[0]["rq2_instance_origin_required"] is False and "instance_origin" not in old_master[0]["process_instances"][0]
    # re-audit N01: the same answer without a known old request is an answer to an rc9 request: quarantined, not own
    subprocess.run([sys.executable, "-W", "ignore", str(HERE / "phase3_extract_rq2_process_instances.py"), "--phase2-master", str(d / "inputs" / "phase2_fulltext_master_FINAL_recall.jsonl"),
                    "--evidence-atoms-jsonl", str(run / "04_evidence_atoms_reviewed" / "phase2_evidence_atoms_CONTINUE.jsonl"),
                    "--output-dir", str(root / "old_import_rc9"), "--max-atoms", "0", "--mode", "import-responses", "--responses-jsonl", str(old_res)],
                   check=True, env=env, capture_output=True)
    assert rc.load_jsonl(root / "old_import_rc9" / "phase3_rq2_process_master.jsonl") == []
    q = rc.load_jsonl(root / "old_import_rc9" / "phase3_rq2_invalid_quarantine.jsonl")
    assert len(q) == 1 and "N01" in q[0]["error"] and "instance_origin" in q[0]["error"], q
    rc.main(["--run-dir", str(run), "--out-dir", str(out), "--ab-dir", str(root / "ab_none"), "trace", "--rq2-dir", str(d)])
    tr = json.loads((d / "RECALL_TRACE.json").read_text(encoding="utf-8"))
    assert tr["belege"][0]["verloren_bei"] == "-" and tr["elemente"][0]["vergleich_maschine"] == "beide", tr["elemente"]
    assert not (out / "RECALL_TRACE.json").exists(), "the base trace is not overwritten"
    rc.main(["--run-dir", str(run), "--out-dir", str(out), "--ab-dir", str(root / "ab_none"), "trace-arms"])
    arms = json.loads((out / "RECALL_ARMS.json").read_text(encoding="utf-8"))["arms"]
    assert list(arms) == ["rq2_rerun_rc8"] and arms["rq2_rerun_rc8"]["both"] == 1 and arms["rq2_rerun_rc8"]["only_pipeline"] == 0
    assert arms["rq2_rerun_rc8"]["outcome_only_via_claimed_benefits"] == ["11111"], arms
    ok("rq2-rerun: rc8 export with the base run's packets, model and effort; dry run sends nothing; import; trace --rq2-dir and trace-arms count OUTCOME via claimed_benefits")


def test_rc8_validation_sample(root: Path) -> None:
    """Validation set of the S500 run (after the freeze): other id list and seed, only papers that reached Phase 2,
    exclusion lists, the rc8 guide with OUTCOME split into observed effect and claimed benefit; trace reads it."""
    from openpyxl import load_workbook
    run, ab = build(root)
    ids = root / "s500_ids.txt"
    ids.write_text("11111_paper_one\n22222_paper_two\n33333_paper_three\n44444_paper_four\n", encoding="utf-8")
    excl = root / "exclude.txt"
    excl.write_text("44444_paper_four\n", encoding="utf-8")
    out = root / "val"
    rc.main(["--ab-dir", str(root / "ab_none"), "--run-dir", str(run), "--out-dir", str(out), "sample", "--n", "5",
             "--ids-file", str(ids), "--seed", "20261110", "--frame", "phase2", "--guide", "rc8", "--exclude-ids", str(excl)])
    sealed = json.loads((out / "_sealed" / "selection_DO_NOT_OPEN_BEFORE_TRACE.json").read_text(encoding="utf-8"))
    chosen = {s["record_id"] for s in sealed["selection"]}
    assert chosen == {"11111_paper_one", "22222_paper_two"}, chosen  # 33333 never reached Phase 2, 44444 excluded
    assert sealed["guide"] == "rc8" and sealed["seed"] == 20261110 and sealed["frame"] == "phase2"
    wb = load_workbook(out / "RECALL_ANNOTATION.xlsx")
    els = {r[1].value for r in wb["Elemente"].iter_rows(min_row=2)}
    assert els == set(rc.GUIDE_ELEMENTS["rc8"]) and "OUTCOME" not in els and {"OUTCOME_EFFEKT", "NUTZEN_BEHAUPTET"} <= els
    guide = " ".join(str(r[0].value) for r in wb["Anleitung"].iter_rows())
    assert "rc9" in guide and "Leistungszahlen" in guide and "Uebergabe an ein eigenes System ist NUTZUNG" in guide
    assert "ZITIERTE_ARBEIT" in guide and "ZITIERTE_ARBEIT" in {r[4].value for r in wb["Listen"].iter_rows()}, "rc9 (D41) context"
    meta = {r[0].value: r[1].value for r in wb["Meta"].iter_rows()}
    assert meta["guide"] == "rc8"
    # a claimed benefit is found through claimed_benefits, an observed effect is not
    inst = {"claimed_benefits": ["improved_detection"], "outcomes": []}
    assert rc.element_coded(inst, "NUTZEN_BEHAUPTET") and not rc.element_coded(inst, "OUTCOME_EFFEKT")
    wb["Belege"].append(["11111_paper_one", "NUTZUNG", USE, 1, "TEXT", "EIGENER_BEITRAG", "JA", ""])
    for row in wb["Elemente"].iter_rows(min_row=2):
        row[2].value = "VORHANDEN" if (rc.prefix(row[0].value), row[1].value) == ("11111", "NUTZUNG") else "NICHT_BERICHTET"
    wb.save(out / "RECALL_ANNOTATION.xlsx")
    rc.main(["--ab-dir", str(root / "ab_none"), "--run-dir", str(run), "--out-dir", str(out), "trace"])
    tr = json.loads((out / "RECALL_TRACE.json").read_text(encoding="utf-8"))
    assert tr["belege"][0]["verloren_bei"] == "-", tr["belege"]
    ok("rc8 validation sample: id list, seed, Phase-2 frame, exclusions, rc8 guide (effect vs claimed benefit); trace reads it")


def main() -> None:
    test_constants()
    test_matching()
    with tempfile.TemporaryDirectory() as tmp:
        test_sample_and_trace(Path(tmp))
    with tempfile.TemporaryDirectory() as tmp:
        test_rq2_rerun(Path(tmp))
    with tempfile.TemporaryDirectory() as tmp:
        test_rc8_validation_sample(Path(tmp))
    print(json.dumps({"suite": "recall_check_selftest", "passed": len(PASSED), "status": "PASS"}))


if __name__ == "__main__":
    main()
