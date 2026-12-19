"""Selftest for the A/B test of 05.11.2026 (pipeline/ab_test, offline, no API).

Checks the parts a wrong result would not show by itself:
- the five Phase-3 variants: scripts exist, rc4 copies carry the rc4 prompt versions,
  every variant gets the same user prompt (packets) as the production variant;
- the rc7 variant without D33 drops value_atoms from prompt and schema (and only that);
- the review workbook is blinded: no model or prompt name, no rc7-only field;
- decision rules R1-R6 are present, prices exist for every model used;
- the runners default to the GPT-6 models and accept CTIPEDIA_MODEL_PHASE1/2/3, the FULL runner
  accepts CTIPEDIA_LEGACY_MASTER / CTIPEDIA_MANUAL_PDF_MAP like the 30 runner.
"""
from __future__ import annotations

import importlib.util
import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "ab_test"))

import ab_test_rc7 as ab  # noqa: E402
import phase3_extract_rq2_process_instances as rq2  # noqa: E402
import phase3_extract_rq3_field_evolution as rq3  # noqa: E402
from phase3_rq_common import variant_without_value_citations  # noqa: E402

PASSED: list[str] = []


def ok(name: str) -> None:
    PASSED.append(name)
    print("PASS", name)


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_arms() -> None:
    ids = [a["id"] for a in ab.ARMS]
    assert ids == ["A", "B", "C", "D", "E"] and sum(1 for a in ab.ARMS if a.get("base")) == 1
    for arm in ab.ARMS:
        for t in arm["tracks"]:
            assert ab._script(t, arm["prompt"]).exists(), (arm["id"], t)
        assert ab.price_for(arm["model"]), arm["model"]
    for m in ab.PHASE1_MODELS + ab.PHASE2_VARIANT_MODELS + ["gpt-6.1-terra"]:
        assert ab.price_for(m + "-2026-10-26"), m
    legacy2 = _load(HERE / "ab_test" / "legacy_rc4" / "phase3_extract_rq2_process_instances.py", "legacy_rq2")
    legacy3 = _load(HERE / "ab_test" / "legacy_rc4" / "phase3_extract_rq3_field_evolution.py", "legacy_rq3")
    assert legacy2.PROMPT_VERSION.endswith("prompt4_rc4") and legacy3.PROMPT_VERSION.endswith("rc4_prompt4")
    assert "value_atoms" not in json.dumps(legacy2.schema()) and "cell_evidence" not in json.dumps(legacy2.schema())
    rc7_rq2 = _load(HERE / "ab_test" / "legacy_rc7" / "phase3_extract_rq2_process_instances.py", "rc7_rq2")
    rc7_rq3 = _load(HERE / "ab_test" / "legacy_rc7" / "phase3_extract_rq3_field_evolution.py", "rc7_rq3")
    assert rc7_rq2.PROMPT_VERSION.endswith("prompt5_rc7") and rc7_rq3.PROMPT_VERSION.endswith("rc7_prompt5")
    assert rq2.PROMPT_VERSION.endswith("prompt8_rc9") and rq3.PROMPT_VERSION.endswith("v4_1_prompt7"), \
        "the pipeline extractors are rc8; the rc7 arms use the frozen copies"
    assert "from_reactive_to_proactive" not in rc7_rq3.CLAIMED_SHIFT and "from_reactive_to_proactive" in rq3.CLAIMED_SHIFT
    for arm in ab.ARMS:
        if arm["prompt"] in ("rc7", "rc7_noD33"):
            assert ab._script("rq2", arm["prompt"]).parent.name == "legacy_rc7" and ab._script("rq3", arm["prompt"]).parent.name == "legacy_rc7"
    # the frozen rc7 copy, run with today's shared modules, still sends the rc7 prompt and schema
    assert "claimed_benefits" not in rc7_rq2.SYSTEM_PROMPT and "claimed_benefits" not in json.dumps(rc7_rq2.schema())
    assert "Exception:" not in rc7_rq2.SYSTEM_PROMPT and "Exception:" in rq2.SYSTEM_PROMPT
    # same packet builder: the user prompt of a record is identical across prompt versions
    rec = {"record_id": "R1", "title": "T", "year": 2020, "phase2_route": {}}
    assert legacy2.build_user_prompt(rec, "ATOMS") == rq2.build_user_prompt(rec, "ATOMS") == rc7_rq2.build_user_prompt(rec, "ATOMS")
    assert legacy3.build_user_prompt(rec, "ATOMS") == rq3.build_user_prompt(rec, "ATOMS")
    ok("five variants: scripts exist, rc4 copies carry prompt4, rc7 arms use the frozen rc7 RQ2 copy, same user prompt (packets), prices known")


def test_no_d33_variant() -> None:
    for mod, fields, coll in ((rq2, rq2.RQ2_VALUE_CITED, "process_instances"), (rq3, rq3.RQ3_VALUE_CITED, "field_evolution_instances")):
        sp, sch, pv = variant_without_value_citations(mod.SYSTEM_PROMPT, mod.schema(), mod.PROMPT_VERSION, fields, coll)
        assert "value_atoms" in mod.SYSTEM_PROMPT and "value_atoms" not in sp
        assert "cell_evidence" in sp, "D30 stays in the variant"
        item = sch.get("schema", sch)["properties"][coll]["items"]
        assert "value_atoms" not in item["properties"] and "value_atoms" not in item["required"]
        assert "value_atoms" in mod.schema().get("schema", mod.schema())["properties"][coll]["items"]["required"], "original schema untouched"
        assert pv == mod.PROMPT_VERSION + "_noD33"
        assert len(mod.SYSTEM_PROMPT) - len(sp) < 600
    ok("rc7 without D33: value_atoms leave prompt and schema, cell evidence stays, prompt version _noD33")


def test_blinding() -> None:
    inst = {"actors": ["analyst team"], "cell_evidence": [{"dimension": "outcomes"}], "value_atoms": [{"field": "actors"}],
            "uncited_values": [{"field": "actors"}], "auto_corrections": [{"rule": "value_without_cell_evidence"}],
            "relations_removed_by_rule": [{}], "evidence_atom_ids": ["A0001"], "notes": "n", "process_instance_type": "x"}
    text = ab.summarize_instance(inst)
    for leak in ("cell_evidence", "value_atoms", "uncited", "auto_corrections", "relations_removed", "A0001"):
        assert leak not in text, (leak, text)
    assert "actors: analyst team" in text and "process_instance_type: x" in text
    for line in ab.GUIDE_LINES:
        assert not any(w in line.lower() for w in ("gpt-", "terra", "luna", "rc4", "prompt4", "prompt5")), line
    ok("review text hides model, prompt and every rc7-only field")


def test_rules_and_runners() -> None:
    rules = json.loads((HERE / "ab_test" / "ab_decision_rules.json").read_text(encoding="utf-8"))
    assert set(rules["rules"]) == {"R1_prompt_rc7", "R2_D33_value_citations", "R3_model_terra_6_1", "R4_model_luna_phase3",
                                   "R5_model_phase1", "R6_model_phase2"}
    assert ab._wilson(0, 0) == (0.0, 0.0) and ab._wilson(5, 10)[0] < 0.5 < ab._wilson(5, 10)[1]
    for name in ("RUN_CTIpedia_FULL_ONECLICK_EX569.ps1", "RUN_CTIpedia_30_ONECLICK_EX569.ps1"):
        src = (HERE / name).read_text(encoding="ascii")
        # A/B 09.11.2026: Phase 1 gpt-6-luna (R5), Phase 2 gpt-5.6-terra (R6 KEEP CURRENT), Phase 3 gpt-6.1-terra (R3)
        assert 'else { "gpt-6-luna" }' in src and src.count('else { "gpt-6.1-terra" }') == 2, name
        # v4.1 D42 (19.11.2026): Phase 2 on gpt-6.1-terra for the full corpus (documented deviation from the S500 check rule)
        assert '$MODEL_PHASE2 = if ($env:CTIPEDIA_MODEL_PHASE2) { $env:CTIPEDIA_MODEL_PHASE2 } else { "gpt-6.1-terra" }' in src, name
        for var in ("CTIPEDIA_MODEL_PHASE1", "CTIPEDIA_MODEL_PHASE2", "CTIPEDIA_MODEL_PHASE3"):
            assert f"$env:{var}" in src and f'"{var}"' in src, (name, var)
        assert "$env:CTIPEDIA_LEGACY_MASTER" in src and "$env:CTIPEDIA_MANUAL_PDF_MAP" in src, name
        # decision R2 as a setting: CTIPEDIA_VALUE_CITATIONS=0 passes --no-value-citations to the RQ2/RQ3 export and import
        assert src.count("+ $RQ23_VARIANT_ARGS)") == 4 and "phase3_value_citations=$PHASE3_VALUE_CITATIONS" in src, name
        assert '"CTIPEDIA_VALUE_CITATIONS"' in src, name
    sc = (HERE / "RUN_CLAUDE_SECOND_CODER.ps1").read_text(encoding="utf-8")
    assert sc.count("+ $RQ23_VARIANT_ARGS)") == 2 and "CTIPEDIA_VALUE_CITATIONS" in sc, "second coder imports with the run's D33 setting"
    prof = json.loads((HERE / "API_RUNTIME_PROFILE_v4.json").read_text(encoding="utf-8"))["models"]
    assert prof["phase1"] == "gpt-6-luna" and prof["phase2"] == "gpt-6.1-terra" and prof["phase3_rq2"] == "gpt-6.1-terra"
    ver = json.loads((HERE / "PIPELINE_VERSION_CURRENT.json").read_text(encoding="utf-8"))["default_models"]
    assert {k: ver[k] for k in prof} == prof, "runtime profile and version file name the same models"
    ok("rules R1-R6, Wilson interval, runner model defaults and variables, FULL runner input variables, D33 switch in runners and second coder")


def test_start_script() -> None:
    start = (HERE.parent / "START_AB_TEST.ps1").read_text(encoding="ascii")
    watch = (HERE / "ab_test" / "ab_watch.ps1").read_text(encoding="ascii")
    runner = (HERE / "RUN_CTIpedia_FULL_ONECLICK_EX569.ps1").read_text(encoding="ascii")
    assert (HERE.parent / "START_AB_TEST.cmd").exists()
    for src in (start, watch):
        assert ab.DEFAULT_AB_DIR.name in src and ab.DEFAULT_RUN_NAME + "_grobid" in src
        for sid in ("14_phase2_import", "21_phase3_import", "35_final_review_bundle"):
            if sid in src:
                assert f'-StepId "{sid}"' in runner, sid
    assert '"--exclude-ids", $S500_IDS, "--n-main", "0"' in start
    assert "-SampleFraction 0.3 -SampleMinimum 6 -PilotAllIfAtMost 0" in start
    assert (HERE.parent / "protocol" / "S500_wave1" / "S500_ids.txt").exists()
    # the helper p3 checks the folder the driver writes the snapshot of variant C into
    assert 'phase3_arms\\C\\rq2\\base_snapshot' in watch and 'snap = d / "base_snapshot"' in (HERE / "ab_test" / "ab_test_rc7.py").read_text(encoding="utf-8")
    ok("start script and helper windows: driver folders, runner step ids, S500 kept out, second coder on 6 records")


def test_report_v2(tmp: Path) -> None:
    """F12: omitted instances count as errors; incomplete review -> OPEN; rules changed after the build -> INVALID."""
    from openpyxl import Workbook
    rules = json.loads((HERE / "ab_test" / "ab_decision_rules.json").read_text(encoding="utf-8"))
    assert rules["version"].startswith("ab_rc7_models_rules_v2") and rules["require_complete_review"] is True
    assert any("Blatt Omissions" in line for line in ab.GUIDE_LINES)

    def build(ab_dir: Path, omission_b: str, rules_sha: str) -> dict:
        (ab_dir / "_key").mkdir(parents=True, exist_ok=True)
        (ab_dir / "phase3_arms").mkdir(exist_ok=True)
        (ab_dir / "phase3_arms" / "arms_state.json").write_text("{}", encoding="utf-8")
        key = {"created_utc": "t", "variants": {"rq2|11111_x|K": "A", "rq2|11111_x|L": "B"}, "phase1": {}, "phase2": {},
               "rules_sha256": rules_sha}
        (ab_dir / "_key" / "ab_key_DO_NOT_OPEN_BEFORE_REPORT.json").write_text(json.dumps(key), encoding="utf-8")
        wb = Workbook()
        ws = wb.active
        ws.title = "Anleitung"
        rq2 = wb.create_sheet("RQ2")
        rq2.append(["row_id", "record", "track", "variant", "REVIEW_verdict", "REVIEW_wrong_values", "REVIEW_missing_values"])
        rq2.append(["rq2-1", "11111", "rq2", "K", "OK", "", ""])
        rq2.append(["rq2-2", "11111", "rq2", "K", "MAJOR", "actors=x", ""])
        rq2.append(["rq2-3", "11111", "rq2", "L", "OK", "", ""])
        om = wb.create_sheet("Omissions")
        om.append(["record", "title", "track", "variant", "instances_shown", "REVIEW_missing_instances", "REVIEW_missing_note"])
        om.append(["11111", "t", "rq2", "K", 2, "0", ""])
        om.append(["11111", "t", "rq2", "L", 1, omission_b, ""])
        for name in ("Restore_Check", "Phase1_Disagreements", "Phase2_Disagreements"):
            wb.create_sheet(name).append(["record"])
        wb.save(ab_dir / "AB_REVIEW_blinded.xlsx")
        ab.main(["--ab-dir", str(ab_dir), "report", "--run-dir", str(tmp / "run")])
        rep = json.loads((ab_dir / "AB_REPORT.json").read_text(encoding="utf-8"))
        return {d["rule"]: d["result"] for d in rep["decisions"]} | {"_B": rep["pooled_rq2_rq3"]["B"]}

    sha = ab.sha256(HERE / "ab_test" / "ab_decision_rules.json")
    res = build(tmp / "complete", "2", sha)
    # v1 would adopt (B corrected 0/1 vs A 1/2); with the 2 omitted instances B has 2 errors in 3 units
    assert res["_B"]["share"] == round(2 / 3, 4) and res["_B"]["corrected_share"] == 0.0, res["_B"]
    assert res["R1_prompt_rc7"] == "KEEP CURRENT", res
    assert build(tmp / "open", "", sha)["R1_prompt_rc7"].startswith("OPEN"), "an empty omission cell keeps R1 open"
    assert build(tmp / "changed", "0", "other")["R1_prompt_rc7"].startswith("INVALID")
    ok("report v2: omitted instances count as errors, incomplete review gives OPEN, changed rules give INVALID")


def test_review_add_atoms(tmp: Path) -> None:
    """A/B run 09.11.2026: Phase-2 disagreement records that Phase 2 excluded had no atoms in the workbook, so their
    rows could not be judged. review-add-atoms appends them to an existing (reviewed) workbook; nothing else changes."""
    from openpyxl import Workbook, load_workbook
    run = tmp / "run"
    (run / "04_evidence_atoms_reviewed").mkdir(parents=True)
    (run / "04_evidence_atoms_reviewed" / "phase2_evidence_atoms_CONTINUE.jsonl").write_text("".join(json.dumps(r) + "\n" for r in [
        {"record_id": "22222_excluded_paper", "atoms": [{"atom_id": "A0002", "page": 2, "section_hint": "body", "text": "second"},
                                                       {"atom_id": "A0001", "page": 1, "section_hint": "abstract", "text": "first"}]},
        {"record_id": "11111_kept_paper", "atoms": [{"atom_id": "A0001", "page": 1, "section_hint": "abstract", "text": "kept"}]}]),
        encoding="utf-8")
    ab_dir = tmp / "ab"
    ab_dir.mkdir()
    wb = Workbook()
    wb.active.title = "Anleitung"
    p2 = wb.create_sheet("Phase2_Disagreements")
    p2.append(["record", "title", "X", "Y", "Z", "REVIEW_X", "REVIEW_Y", "REVIEW_Z"])
    p2.append(["22222", "t", "x", "y", "z", "", "", ""])
    p2.append(["11111", "t", "x", "y", "z", "CORRECT", "WRONG", "CORRECT"])
    at = wb.create_sheet("Atoms")
    at.append(["record", "atom_id", "page", "section", "text"])
    at.append(["11111", "A0001", 1, "abstract", "kept"])
    wb.save(ab_dir / "AB_REVIEW_blinded.xlsx")
    # as a script from another folder, like on the user's machine (09.11.2026: an import of a pipeline module
    # worked in this selftest but failed there)
    import subprocess
    import sys
    subprocess.run([sys.executable, "-W", "ignore", str(HERE / "ab_test" / "ab_test_rc7.py"), "--ab-dir", str(ab_dir), "review-add-atoms",
                    "--run-dir", str(run)], check=True, cwd=str(tmp), capture_output=True, env={k: v for k, v in os.environ.items() if k != "PYTHONPATH"})
    wb2 = load_workbook(ab_dir / "AB_REVIEW_blinded.xlsx")
    rows = [list(r) for r in wb2["Atoms"].iter_rows(min_row=2, values_only=True)]
    assert rows == [["11111", "A0001", 1, "abstract", "kept"], ["22222", "A0001", 1, "abstract", "first"], ["22222", "A0002", 2, "body", "second"]], rows
    assert [list(r) for r in wb2["Phase2_Disagreements"].iter_rows(values_only=True)][2][5:] == ["CORRECT", "WRONG", "CORRECT"]
    assert list(ab_dir.glob("AB_REVIEW_blinded.before_add_atoms_*.xlsx")), "a copy is kept before the change"
    ab.main(["--ab-dir", str(ab_dir), "review-add-atoms", "--run-dir", str(run)])  # second call: nothing to add
    assert len(list(load_workbook(ab_dir / "AB_REVIEW_blinded.xlsx")["Atoms"].iter_rows(min_row=2))) == 3
    ok("review-add-atoms: atoms of Phase-2 records outside Phase 3 appended once; review cells unchanged")


def test_phase1_compare_logic(tmp: Path) -> None:
    m_old, m_new = ab.PHASE1_MODELS
    rec = lambda d, to2: {"record_id": "R", "title": "T", "abstract": "A", "screening": {"decision": d, "exclude_code": None}, "routing": {"to_phase2": to2}}
    masters = {m_old: {"R": rec("include_candidate", True)}, m_new: {"R": rec("exclude", False)}}
    ab._compare_phase1(tmp, masters)
    s = json.loads((tmp / "phase1_compare_summary.json").read_text(encoding="utf-8"))
    assert s["records"] == 1 and s["agreement"]["to_phase2"] == 0 and s["disagreements"] == 1
    ok("Phase-1 comparison counts agreement and writes the disagreements")


def main() -> None:
    import tempfile
    test_arms()
    test_no_d33_variant()
    test_blinding()
    test_rules_and_runners()
    test_start_script()
    with tempfile.TemporaryDirectory() as tmp:
        test_phase1_compare_logic(Path(tmp))
    with tempfile.TemporaryDirectory() as tmp:
        test_report_v2(Path(tmp))
    with tempfile.TemporaryDirectory() as tmp:
        test_review_add_atoms(Path(tmp))
    print(json.dumps({"suite": "ab_test_selftest", "passed": len(PASSED), "status": "PASS"}))


if __name__ == "__main__":
    main()
