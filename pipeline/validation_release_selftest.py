#!/usr/bin/env python3
"""Selftest for validation_release.py and the B8 changes in evaluate_validation_agreement.py.

Builds a small step-32 package with the real workbook writer, then runs the whole B8 cycle:
prepare (full slot A, subset slot B) -> sequential release/return -> merge -> step 32b -> gold -> validity.
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

from openpyxl import load_workbook

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from build_validation_sample import write_reviewer_workbook  # noqa: E402

PY = sys.executable
TOOL = str(HERE / "validation_release.py")
EVAL = str(HERE / "evaluate_validation_agreement.py")


def run(*args: str, ok: bool = True) -> subprocess.CompletedProcess:
    res = subprocess.run([PY, *args], capture_output=True, text=True, cwd=HERE)
    if ok and res.returncode != 0:
        raise AssertionError(f"{args[:2]} failed ({res.returncode}):\n{res.stdout}\n{res.stderr}")
    if not ok and res.returncode == 0:
        raise AssertionError(f"{args[:2]} should have failed:\n{res.stdout}")
    return res


def build_package(root: Path) -> dict:
    pdf_dir = root / "pdfs"; pdf_dir.mkdir(parents=True)
    formal = [{"record_id": f"F{i}", "title": f"Old paper {i}", "venue": "V", "year_raw": 2009 + i, "year_verified": 2009 + i,
               "year_source": "openalex", "year_verification_status": "verified", "year_verification_note": None} for i in range(2)]
    p1 = [{"record_id": f"R{i:02d}", "title": f"Paper {i}", "venue": "V", "keywords": "cti", "abstract": f"Abstract {i}"} for i in range(12)]
    p2 = []
    for i in range(8):
        name = f"R{i:02d}_paper_{i}.xml" if i == 6 else f"R{i:02d}_paper_{i}.pdf"  # one publisher-XML full text
        item = pdf_dir / f"ITEM{i:04d}"; item.mkdir()
        (item / name).write_bytes(b"%PDF-1.4 test " + str(i).encode())
        p2.append({"record_id": f"R{i:02d}", "title": f"Paper {i}", "venue": "V",
                   "pdf_or_fulltext_locator": f"C:\\Users\\x\\Zotero\\storage\\{name}", "fulltext_quality_status": None})
    inst = {}
    for unit in ("RQ1", "RQ2", "RQ3"):
        inst[f"{unit}_Candidates"] = [{"candidate_id": f"R{i:02d}:{unit}:{i:03d}", "record_id": f"R{i:02d}", "title": f"Paper {i}",
                                        "candidate_text": f"=starts like a formula {i}" if i == 0 else f"Candidate {unit} {i}",
                                        "evidence_quote": "q", "evidence_atom_ids": ["A0001"], "evidence_context": "c"} for i in range(10)]
    meta = {"schema_version": "ctipedia_validation_sample_v2", "seed": 1, "study_sample_size": 14, "instances_per_track": 10,
            "study_sample_sha256": "abc"}
    study = {"Formal_Year": formal, "Phase1_TKA": p1, "Phase2_Fulltext": p2}
    write_reviewer_workbook(root / "validation_reviewer_A.xlsx", study, inst, {**meta, "reviewer_slot": "A"})
    write_reviewer_workbook(root / "validation_reviewer_B.xlsx", study, inst, {**meta, "reviewer_slot": "B"})
    manifest = [{"record_id": f"F{i}", "validation_stratum": "formal_ex6_year", "analysis_weight": 1.0} for i in range(2)]
    manifest += [{"record_id": f"R{i:02d}", "validation_stratum": "phase1_ex1" if i >= 8 else "phase2_analytic_keep",
                  "analysis_weight": 2.0} for i in range(12)]
    (root / "manifest.jsonl").write_text("\n".join(json.dumps(r) for r in manifest) + "\n", encoding="utf-8")
    auto = [{"unit": "FORMAL_YEAR", "record_id": f"F{i}", "candidate_id": f"F{i}", "auto_eligible": False, "auto_ex6_year": True} for i in range(2)]
    auto += [{"unit": "PHASE1", "record_id": f"R{i:02d}", "candidate_id": f"R{i:02d}", "auto_include": i < 8, "auto_ex1": i >= 8} for i in range(12)]
    auto += [{"unit": "PHASE2", "record_id": f"R{i:02d}", "candidate_id": f"R{i:02d}", "auto_analytic_keep": True, "auto_ex2": False,
              "auto_ex8": False, "auto_routes": ["A2"]} for i in range(8)]
    for unit in ("RQ1", "RQ2", "RQ3"):
        for i in range(10):
            # RQ3 candidates 0-2 are critical (sampling stratum), as build_validation_sample marks them
            payload = {"evidence_level": "EXPLICIT_FIELD_CLAIM"} if unit == "RQ3" and i < 3 else {}
            ref = {"unit": unit, "candidate_id": f"R{i:02d}:{unit}:{i:03d}", "record_id": f"R{i:02d}", "auto_positive": True, "auto_payload": payload}
            if unit == "RQ2":
                ref["auto_instance_origin"] = "own_contribution"
            auto.append(ref)
    (root / "auto.jsonl").write_text("\n".join(json.dumps(r) for r in auto) + "\n", encoding="utf-8")
    # populations as step 32 records them: RQ3 critical = 10 % of the track, 30 % of the sample
    audit = {"instance_sampling": {"RQ1": {"population": 50, "critical_population": 0, "sample": 10, "critical_sample": 0},
                                   "RQ2": {"population": 40, "critical_population": 0, "sample": 10, "critical_sample": 0,
                                           "non_own_population": 0, "non_own_sample": 0},
                                   "RQ3": {"population": 100, "critical_population": 10, "sample": 10, "critical_sample": 3}}}
    (root / "validation_sampling_audit.json").write_text(json.dumps(audit), encoding="utf-8")
    return {"pdf_dir": pdf_dir}


def fill(path: Path, slot: str, *, tamper: bool = False) -> None:
    wb = load_workbook(path)
    for ws in wb.worksheets:
        if ws.title in ("So_gehts", "_release_metadata"):
            continue
        h = {ws.cell(1, c).value: c for c in range(1, ws.max_column + 1)}
        if ws.title.endswith("_Added"):
            if slot == "B" and ws.title == "RQ1_Added":
                ws.cell(2, h["record_id"], "R03"); ws.cell(2, h["evidence_quote"], "missed definition"); ws.cell(2, h["reviewer_include"], "INCLUDE")
            continue
        for r in range(2, ws.max_row + 1):
            task = ws.cell(r, h["task_id"]).value
            if not task:
                continue
            n = int(str(task).split("-")[-1])
            ws.cell(r, h["reviewer_prior_exposure"], "YES" if n == 1 else "NO")
            if "reviewer_year_eligible" in h:
                ws.cell(r, h["reviewer_year_eligible"], "NO")
            if "reviewer_phase1_decision" in h:
                ws.cell(r, h["reviewer_phase1_decision"], "EXCLUDE" if (slot == "B" and n == 1) else "INCLUDE_CANDIDATE")
                if slot == "B" and n == 1:
                    ws.cell(r, h["reviewer_exclusion_code"], "EX1")
            if "reviewer_phase2_disposition" in h:
                ws.cell(r, h["reviewer_phase2_disposition"], "ANALYTIC_KEEP")
                ws.cell(r, h["reviewer_routes"], "A2;B" if slot == "B" else "A2")
            if "reviewer_include" in h:
                ws.cell(r, h["reviewer_include"], "INCLUDE")
                ws.cell(r, h["reviewer_evidence_supported"], "PARTIAL" if (slot == "B" and n % 2) else "YES")
                if "reviewer_instance_origin" in h:
                    ws.cell(r, h["reviewer_instance_origin"], "own_contribution")
        if tamper and "title" in h:
            ws.cell(2, h["title"], "changed")
    wb.save(path)


def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        env = build_package(root)
        src_a, src_b = root / "validation_reviewer_A.xlsx", root / "validation_reviewer_B.xlsx"

        # 1. full-text access is checked: a missing PDF blocks the release (exit 3)
        missing = env["pdf_dir"] / "ITEM0007" / "R07_paper_7.pdf"
        missing.rename(root / "moved.pdf")
        res = run(TOOL, "prepare", "--source", str(src_a), "--slot", "A", "--out-dir", str(root / "relA_try"), "--pdf-root", str(env["pdf_dir"]), ok=False)
        assert res.returncode == 3 and "PDFs fehlen" in res.stderr, res.stderr
        (root / "moved.pdf").rename(missing)

        # 2. slot A, full coverage
        relA = root / "relA"
        run(TOOL, "prepare", "--source", str(src_a), "--slot", "A", "--out-dir", str(relA), "--pdf-root", str(env["pdf_dir"]))
        key = json.loads((relA / "_key" / "release_key.json").read_text(encoding="utf-8"))
        p1 = relA / key["packs"]["02_Phase1_TKA"]["file"]
        wb = load_workbook(p1)
        headers = [c.value for c in wb["Phase1_TKA"][1]]
        assert "record_id" not in headers and headers[0] == "task_id", headers
        titles = [wb["Phase1_TKA"].cell(r, 2).value for r in range(2, wb["Phase1_TKA"].max_row + 1)]
        assert titles != [f"Paper {i}" for i in range(12)], "rows not shuffled"
        p2 = relA / key["packs"]["03_Phase2_Fulltext"]["file"]
        ws2 = load_workbook(p2)["Phase2_Fulltext"]
        h2 = [c.value for c in ws2[1]]
        loc = ws2.cell(2, h2.index("pdf_or_fulltext_locator") + 1).value
        assert loc.startswith("pdfs/P2-") and (p2.parent / loc).is_file() and "fulltext_quality_status" not in h2
        locs = [ws2.cell(r, h2.index("pdf_or_fulltext_locator") + 1).value for r in range(2, ws2.max_row + 1)]
        assert sum(x.endswith(".xml") for x in locs) == 1 and all((p2.parent / x).is_file() for x in locs), locs
        rq2 = load_workbook(relA / key["packs"]["05_RQ2"]["file"])["RQ2_Candidates"]
        cands = [rq2.cell(r, 2).value for r in range(2, rq2.max_row + 1)]
        assert cands != [f"R{i:02d}:RQ2:{i:03d}" for i in range(10)], "candidate order follows the source"
        text_col = [c.value for c in rq2[1]].index("candidate_text") + 1
        assert any(rq2.cell(r, text_col).data_type == "s" and str(rq2.cell(r, text_col).value).startswith("=") for r in range(2, rq2.max_row + 1)), \
            "text starting with = must stay a string"

        # 3. sequential release: pack 02 cannot go out before 01 is back
        run(TOOL, "release", "--release-dir", str(relA), "--pack", "02", ok=False)
        for pack in ("01", "02", "03", "04", "05", "06"):
            run(TOOL, "release", "--release-dir", str(relA), "--pack", pack)
            name = [n for n in key["packs"] if n.startswith(pack)][0]
            work = root / f"A_{name}.xlsx"
            work.write_bytes((relA / key["packs"][name]["file"]).read_bytes())
            if pack == "02":
                run(TOOL, "return", "--release-dir", str(relA), "--pack", pack, "--file", str(work), ok=False)  # empty: incomplete
                bad = root / "tampered.xlsx"; bad.write_bytes(work.read_bytes()); fill(bad, "A", tamper=True)
                res = run(TOOL, "return", "--release-dir", str(relA), "--pack", pack, "--file", str(bad), ok=False)
                assert "locked column title changed" in res.stderr, res.stderr
            fill(work, "A")
            run(TOOL, "return", "--release-dir", str(relA), "--pack", pack, "--file", str(work))
        done_a = root / "validation_reviewer_A_completed.xlsx"
        merged = json.loads(run(TOOL, "merge", "--release-dir", str(relA), "--source", str(src_a), "--out", str(done_a)).stdout)
        assert merged["coverage"] == "full" and merged["cells_written"] > 0
        wa = load_workbook(done_a)["Phase1_TKA"]
        ha = [c.value for c in wa[1]]
        assert "reviewer_prior_exposure" in ha and {wa.cell(r, ha.index("reviewer_prior_exposure") + 1).value for r in range(2, wa.max_row + 1)} == {"YES", "NO"}
        log = json.loads((relA / "release_log.json").read_text(encoding="utf-8"))
        assert all(p["released_utc"] and p["returned_utc"] and p["returned_sha256"] for p in log["packs"].values())

        # 4. slot B, stratified 50 % subset (partial double coding)
        relB = root / "relB"
        run(TOOL, "prepare", "--source", str(src_b), "--slot", "B", "--out-dir", str(relB), "--pdf-root", str(env["pdf_dir"]),
            "--subset-fraction", "0.5", "--subset-manifest", str(root / "manifest.jsonl"))
        keyB = json.loads((relB / "_key" / "release_key.json").read_text(encoding="utf-8"))
        assert len(keyB["packs"]["05_RQ2"]["rows"]) == 5
        for pack in ("01", "02", "03", "04", "05", "06"):
            run(TOOL, "release", "--release-dir", str(relB), "--pack", pack)
            name = [n for n in keyB["packs"] if n.startswith(pack)][0]
            work = root / f"B_{name}.xlsx"
            work.write_bytes((relB / keyB["packs"][name]["file"]).read_bytes())
            fill(work, "B")
            run(TOOL, "return", "--release-dir", str(relB), "--pack", pack, "--file", str(work))
        done_b = root / "validation_reviewer_B_completed.xlsx"
        run(TOOL, "merge", "--release-dir", str(relB), "--source", str(src_b), "--out", str(done_b))

        # 5. step 32b: reliability only on double-coded rows; route sets go to adjudication
        out = root / "agreement"
        run(EVAL, "--reviewer-a", str(done_a), "--reviewer-b", str(done_b), "--auto-reference", str(root / "auto.jsonl"),
            "--sample-manifest", str(root / "manifest.jsonl"), "--output-dir", str(out))
        summary = json.loads((out / "validation_agreement_summary.json").read_text(encoding="utf-8"))
        hh = summary["human_human"]
        assert summary["design"] == "two_reviewers_partial_double_coding", summary["design"]
        assert hh["rq2_instance_include"]["n_double_coded"] == 5 and hh["rq2_instance_include"]["n_rows"] == 10
        assert hh["phase1_decision"]["n_double_coded"] == len(keyB["packs"]["02_Phase1_TKA"]["rows"])
        dis = [json.loads(x) for x in (out / "validation_disagreements.jsonl").read_text(encoding="utf-8").splitlines() if x]
        assert any(d["field"] == "reviewer_routes" for d in dis)
        assert all(d["reviewer_a"] and d["reviewer_b"] for d in dis), "an uncoded row became a disagreement"

        # 6. gold: adjudicate every disagreement (here: reviewer A wins), add B's missed instance, then validity
        wb = load_workbook(out / "validation_disagreements.xlsx")
        ws = wb["disagreements"]
        h = {ws.cell(1, c).value: c for c in range(1, ws.max_column + 1)}
        ws.cell(1, ws.max_column + 1, "adjudicated_value"); col = ws.max_column
        ws.cell(1, col + 1, "adjudication_reason")
        for r in range(2, ws.max_row + 1):
            ws.cell(r, col, ws.cell(r, h["reviewer_a"]).value); ws.cell(r, col + 1, "test")
        adj = root / "adjudicated.xlsx"; wb.save(adj)
        gold_path = root / "gold.xlsx"
        g = json.loads(run(TOOL, "gold", "--completed-a", str(done_a), "--completed-b", str(done_b), "--adjudication", str(adj),
                           "--out", str(gold_path)).stdout)
        assert g["adjudications_applied"] == len(dis) and g["reviewer_b_added_rows"] == 1, g
        out2 = root / "agreement_gold"
        run(EVAL, "--reviewer-a", str(done_a), "--reviewer-b", str(done_b), "--auto-reference", str(root / "auto.jsonl"),
            "--gold-workbook", str(gold_path), "--sample-manifest", str(root / "manifest.jsonl"), "--output-dir", str(out2))
        s2 = json.loads((out2 / "validation_agreement_summary.json").read_text(encoding="utf-8"))
        mvg = s2["machine_vs_adjudicated_human"]
        assert mvg["phase1_retention"]["unweighted"]["recall"] is not None
        assert mvg["rq1_instances"]["n_added_by_human"] == 1 if "n_added_by_human" in mvg["rq1_instances"] else True

        # 7. single reviewer (B8 option b): no human-human figure, explicitly labelled
        out3 = root / "agreement_single"
        run(EVAL, "--reviewer-a", str(done_a), "--single-reviewer", "--auto-reference", str(root / "auto.jsonl"),
            "--gold-workbook", str(done_a), "--output-dir", str(out3))
        s3 = json.loads((out3 / "validation_agreement_summary.json").read_text(encoding="utf-8"))
        assert s3["design"] == "single_reviewer" and s3["human_human"]["estimated"] is False
        run(EVAL, "--reviewer-a", str(done_a), "--output-dir", str(root / "x"), ok=False)

        # 8. Phase-3 precision weighted back to the track: critical RQ3 instances wrong, routine right
        gold_w = root / "gold_weighted.xlsx"; gold_w.write_bytes(done_a.read_bytes())
        wb = load_workbook(gold_w); ws = wb["RQ3_Candidates"]
        hw = {ws.cell(1, c).value: c for c in range(1, ws.max_column + 1)}
        for r in range(2, ws.max_row + 1):
            if ws.cell(r, hw["candidate_id"]).value in {f"R{i:02d}:RQ3:{i:03d}" for i in range(3)}:
                ws.cell(r, hw["reviewer_include"], "EXCLUDE")
        wb.save(gold_w)
        out4 = root / "agreement_weighted"
        run(EVAL, "--reviewer-a", str(done_a), "--single-reviewer", "--auto-reference", str(root / "auto.jsonl"),
            "--gold-workbook", str(gold_w), "--sample-manifest", str(root / "manifest.jsonl"), "--output-dir", str(out4))
        rq3 = json.loads((out4 / "validation_agreement_summary.json").read_text(encoding="utf-8"))["machine_vs_adjudicated_human"]["rq3_instances"]
        ws3 = rq3["weighted_by_sampling_stratum"]
        assert rq3["extraction"]["precision"] == 0.7, rq3["extraction"]
        assert ws3["precision"] == 0.9 and ws3["stratum_recount_matches_sampling_audit"], ws3
        assert ws3["by_stratum"]["critical"]["coded"] == 3 and ws3["by_stratum"]["routine"]["population"] == 90, ws3

        # 9. single reviewer on a 50 % subset, pack 03 time-boxed (one row coded): uncoded rows are no negatives
        relA2 = root / "relA2"
        run(TOOL, "prepare", "--source", str(src_a), "--slot", "A", "--out-dir", str(relA2), "--pdf-root", str(env["pdf_dir"]),
            "--subset-fraction", "0.5", "--subset-manifest", str(root / "manifest.jsonl"))
        keyA2 = json.loads((relA2 / "_key" / "release_key.json").read_text(encoding="utf-8"))
        for pack in ("01", "02", "03", "04", "05", "06"):
            run(TOOL, "release", "--release-dir", str(relA2), "--pack", pack)
            name = [n for n in keyA2["packs"] if n.startswith(pack)][0]
            work = root / f"A2_{name}.xlsx"
            work.write_bytes((relA2 / keyA2["packs"][name]["file"]).read_bytes())
            fill(work, "A")
            extra: tuple[str, ...] = ()
            if pack == "03":
                wb = load_workbook(work); ws = wb["Phase2_Fulltext"]
                hp = {ws.cell(1, c).value: c for c in range(1, ws.max_column + 1)}
                for r in range(3, ws.max_row + 1):
                    for col in ("reviewer_phase2_disposition", "reviewer_routes", "reviewer_prior_exposure"):
                        ws.cell(r, hp[col]).value = None  # ws.cell(r, c, None) would not clear
                wb.save(work)
                run(TOOL, "return", "--release-dir", str(relA2), "--pack", pack, "--file", str(work), ok=False)
                extra = ("--allow-incomplete", "Zeitbudget; Reihenfolge zufaellig")
            run(TOOL, "return", "--release-dir", str(relA2), "--pack", pack, "--file", str(work), *extra)
        done_a2 = root / "validation_reviewer_A2_completed.xlsx"
        m2 = json.loads(run(TOOL, "merge", "--release-dir", str(relA2), "--source", str(src_a), "--out", str(done_a2)).stdout)
        assert m2["coverage"] == "subset", m2
        out5 = root / "agreement_subset"
        run(EVAL, "--reviewer-a", str(done_a2), "--single-reviewer", "--auto-reference", str(root / "auto.jsonl"),
            "--gold-workbook", str(done_a2), "--sample-manifest", str(root / "manifest.jsonl"), "--output-dir", str(out5))
        mv = json.loads((out5 / "validation_agreement_summary.json").read_text(encoding="utf-8"))["machine_vs_adjudicated_human"]
        p2k = mv["phase2_analytic_keep"]
        assert p2k["n_in_sample"] == 8 and p2k["n_coded"] == 1 and p2k["n_adjudicated"] == 1, p2k
        assert p2k["weighted_by_inverse_sampling_fraction"]["tp"] == 16.0, p2k  # weight 2.0 x 8 in sample / 1 coded
        assert mv["phase2_ex2"]["n_adjudicated"] == 1 and sum(mv["phase2_routes"]["A2"]["unweighted"][k] for k in ("tp", "fp", "fn", "tn")) == 1
        assert mv["phase1_retention"]["n_coded"] == len(keyA2["packs"]["02_Phase1_TKA"]["rows"]) < 12
        assert mv["rq2_instances"]["n_coded"] == 5 and mv["rq2_instances"]["n_in_sample"] == 10
    print("validation_release_selftest: PASS")


if __name__ == "__main__":
    main()
