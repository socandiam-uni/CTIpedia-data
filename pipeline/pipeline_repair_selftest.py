#!/usr/bin/env python3
"""Offline selftest for rc5 automatic rework (pipeline_repair.py) and the atom selection fixes.

Regression cases from the pilot-24 audit (Pruefbericht 04, 31.10.2026):
- 02092: 120 semantic windows + 86 reviewer-added chunks; only 1 of 86 reached an atom (cap 180,
  reviewer bonus 50 below semantic score*100) -> all protected chunks keep atoms.
- 300-character duplicate key: two atoms with the same opening and a different continuation
  counted as one -> both kept.
- REEXTRACT stops the run -> plan writes a repair order, attempts are limited, identical
  parameters on a deterministic step are refused, carry-review keeps unchanged decisions.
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

import phase2_build_evidence_atoms as atoms_mod  # noqa: E402
import pipeline_repair as rp  # noqa: E402
from slr_review import write_review_bundle  # noqa: E402

PASSED: list[str] = []


def ok(name: str) -> None:
    PASSED.append(name)
    print(f"PASS {name}")


def _sentence(i: int, k: int) -> str:
    return (f"Paragraph {i} sentence {k} discusses threat intelligence sharing between organisations, "
            f"trust models, legal limits and the exchange of indicators in section {i}.")


def _chunk_text(i: int) -> str:
    return " ".join(_sentence(i, k) for k in range(8))  # ~1,100 characters -> 2-3 atoms


def _record_02092_like() -> tuple[dict, dict]:
    chunks = {f"C{i:05d}": {"chunk_id": f"C{i:05d}", "text": _chunk_text(i), "page": 1 + i // 9, "document_order": i,
                            "section_hint": "body", "document_quarter": "Q2"} for i in range(1, 207)}
    windows = [{"window_id": f"W{i:04d}", "source_chunk_id": f"C{i:05d}", "page": 1 + i // 9, "document_order": i,
                "section_hint": "body", "document_quarter": "Q2", "rq_hint": "rq2_sharing",
                "matched_query_families": ["rq2_sharing"], "matched_query_ids": ["q1"],
                "score_breakdown": {"rq2_sharing": {"final_score": 0.9}}, "score": 0.9,
                "selection_reasons": ["semantic_top_k"], "text": _chunk_text(i)} for i in range(1, 121)]
    rec = {"record_id": "02092", "title": "t", "windows": windows,
           "review_added_chunk_ids": [f"C{i:05d}" for i in range(121, 207)]}
    return rec, {"02092": chunks}


def _args(**kw) -> argparse.Namespace:
    base = dict(min_atom_chars=140, max_atom_chars=650, max_atoms_per_window=4, max_atoms_per_record=180,
                min_atoms_per_window=1, atom_quotas=None, chunk_citations={}, chunk_index={}, record_overrides={})
    base.update(kw)
    return argparse.Namespace(**base)


def test_reviewer_added_protected() -> None:
    rec, index = _record_02092_like()
    atoms = atoms_mod.build_atoms(rec, _args(chunk_index=index))
    with_atom = {a["source_chunk_id"] for a in atoms}
    added = set(rec["review_added_chunk_ids"])
    assert added <= with_atom, f"reviewer-added chunks without atom: {sorted(added - with_atom)[:5]}"
    windows = {w["source_chunk_id"] for w in rec["windows"]}
    assert windows <= with_atom, "a candidate window lost every atom (coverage floor)"
    stats = atoms_mod.evidence_retention(rec, atoms, _args(chunk_index=index))
    assert stats["protected_chunks_without_atom"] == 0 and stats["candidate_windows_without_atom"] == 0
    ok("02092: all 86 reviewer-added chunks and all 120 candidate windows keep atoms")


def test_full_coverage_override() -> None:
    rec, index = _record_02092_like()
    rec["review_added_chunk_ids"] = []
    base = atoms_mod.build_atoms(rec, _args(chunk_index=index))
    full = atoms_mod.build_atoms(rec, _args(chunk_index=index, record_overrides={"02092": {"full_coverage": True}}))
    assert len(full) > len(base) >= 180, (len(base), len(full))
    capped = atoms_mod.build_atoms(rec, _args(chunk_index=index, record_overrides={"02092": {"max_atoms_per_record": 400}}))
    assert len(capped) <= 400 and len(capped) > len(base)
    prot = atoms_mod.build_atoms(rec, _args(chunk_index=index, record_overrides={"02092": {"protect_chunk_ids": rp.parse_chunk_ids("C00150; C00185-C00186")}}))
    assert {"C00150", "C00185", "C00186"} <= {a["source_chunk_id"] for a in prot}
    allrec = dict(rec); allrec["review_added_chunk_ids"] = ["ALL"]
    allatoms = atoms_mod.build_atoms(allrec, _args(chunk_index=index))
    assert set(index["02092"]) <= {a["source_chunk_id"] for a in allatoms}
    ok("repair overrides: full coverage, max_atoms, protect and ALL")


def test_full_text_dedup() -> None:
    opening = "Threat intelligence platforms collect indicators from many feeds and normalise them into a common model " * 3
    a = opening + "before analysts enrich them with context about adversaries and campaigns."
    b = opening + "while legal limits across borders restrict which indicators may be shared at all."
    assert atoms_mod.dedup_key(a)[:300] == atoms_mod.dedup_key(b)[:300]
    assert atoms_mod.dedup_key(a) != atoms_mod.dedup_key(b)
    rec = {"record_id": "X", "windows": [
        {"window_id": "W1", "source_chunk_id": "C00001", "page": 1, "document_order": 1, "text": a, "score": 0.5, "selection_reasons": []},
        {"window_id": "W2", "source_chunk_id": "C00002", "page": 2, "document_order": 2, "text": b, "score": 0.5, "selection_reasons": []}]}
    got = atoms_mod.build_atoms(rec, _args(max_atom_chars=2000))
    assert {x["source_chunk_id"] for x in got} == {"C00001", "C00002"}, got
    ok("duplicate key is the full text (same 300-char opening, different continuation kept)")


def test_params() -> None:
    p = rp.parse_rerun_params("phase2_evidence_atoms", "max_atoms=400; protect=C00049,C00053 C00150-C00152; full=false")
    assert p == {"max_atoms_per_record": 400, "protect_chunk_ids": ["C00049", "C00053", "C00150", "C00151", "C00152"], "full_coverage": False}, p
    for bad in ("max_atoms=abc", "foo=1", "protect=X1", "max_atoms=0"):
        try:
            rp.parse_rerun_params("phase2_evidence_atoms", bad)
        except ValueError:
            continue
        raise AssertionError(f"accepted {bad}")
    try:
        rp.parse_rerun_params("phase3_rq1_extraction", "max_atoms=10")
        raise AssertionError("API gate accepted parameters")
    except ValueError:
        pass
    # rc7: API gates that resend the same request take only a technical cause
    assert rp.parse_rerun_params("phase3_rq2_extraction", "cause=truncated_response") == {"cause": "truncated_response"}
    # S500 gate 15 (16.11.2026): since F06 the gate-15 recheck can be the same request; then it needs a technical cause too
    assert rp.parse_rerun_params("phase2_gate_master", "cause=invalid_response") == {"cause": "invalid_response"}
    for step, bad in (("phase3_rq2_extraction", "cause=wrong_relation_roles"), ("phase2_gate_master", "cause=wrong_exclusion"),
                      ("phase2_gate_master", "max_atoms=10")):
        try:
            rp.parse_rerun_params(step, bad)
        except ValueError as exc:
            assert "MODIFY" in str(exc) or "leer lassen" in str(exc) or "erlaubt" in str(exc), exc
            continue
        raise AssertionError(f"accepted {step} {bad}")
    ok("review_rerun_params parsed and validated per stage; API gates accept only a technical cause")


def _stop(tmp: Path, rows: list[dict]) -> Path:
    p = tmp / "stop.jsonl"
    rp.write_jsonl(p, rows)
    return p


def _plan(tmp: Path, step: str, stop: Path, *extra: str) -> int:
    return subprocess.run([sys.executable, str(HERE / "pipeline_repair.py"), "plan", "--step-id", step, "--gate-step", "11b_atom_review",
                           "--stop-jsonl", str(stop), "--repairs-dir", str(tmp / "_repairs"), "--max-attempts", "2",
                           "--overrides-json", str(tmp / "_repairs" / "ov.json"), "--out-text", str(tmp / "plan.txt"), *extra],
                          capture_output=True, text=True).returncode


def test_plan_attempts() -> None:
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        row = {"record_id": "00359", "review_current": {"action": "REEXTRACT", "reason": "C00093-C00095 fehlen", "repair_params": {}}}
        assert _plan(tmp, "phase2_evidence_atoms", _stop(tmp, [row])) == 0
        ov = json.loads((tmp / "_repairs" / "ov.json").read_text())
        assert ov["records"]["00359"]["full_coverage"] is True
        # same (default) parameters again on a deterministic step -> refused
        assert _plan(tmp, "phase2_evidence_atoms", _stop(tmp, [row])) == 4
        assert "ABGELEHNT" in (tmp / "plan.txt").read_text()
        row["review_current"]["repair_params"] = {"max_atoms_per_record": 600}
        assert _plan(tmp, "phase2_evidence_atoms", _stop(tmp, [row])) == 0
        row["review_current"]["repair_params"] = {"max_atoms_per_record": 900}
        assert _plan(tmp, "phase2_evidence_atoms", _stop(tmp, [row])) == 4
        assert "ESKALATION" in (tmp / "plan.txt").read_text()
        # rc7: content errors at an API gate are not resent (same request, same prompt)
        rq2 = {"record_id": "06628", "review_current": {"action": "REEXTRACT", "reason": "Kante ohne Beleg", "repair_params": {}}}
        assert _plan(tmp, "phase3_rq2_extraction", _stop(tmp, [rq2])) == 4
        assert "KEIN TECHNISCHER MANGEL" in (tmp / "plan.txt").read_text() and "MODIFY" in (tmp / "plan.txt").read_text()
        rq2["review_current"]["repair_params"] = {"cause": "truncated_response"}
        assert _plan(tmp, "phase3_rq2_extraction", _stop(tmp, [rq2])) == 0
        order = json.loads(Path((tmp / "_repairs" / "11b_atom_review" / "LATEST_ORDER.txt").read_text()).read_text())
        assert order["records"][0]["params"] == {"resend": True, "cause": "truncated_response"}, order["records"][0]
        excl = {"record_id": "01195", "review_current": {"action": "EXCLUDE", "reason": "x"}}
        assert _plan(tmp, "phase3_rq1_extraction", _stop(tmp, [excl])) == 4
        assert _plan(tmp, "phase2_gate_master", _stop(tmp, [excl]), "--allow-exclude") == 3
        # rc6: semantic REEXTRACT becomes an automatic conversion to MODIFY + added chunks
        sem = {"record_id": "02092", "review_current": {"action": "REEXTRACT", "reason": "Abschnitte fehlen", "repair_params": {}}}
        assert _plan(tmp, "phase2_semantic_candidates", _stop(tmp, [sem])) == 0
        assert "Semantik" in (tmp / "plan.txt").read_text()
    ok("repair plan: order, attempt limit, identical parameters refused, EXCLUDE not silent")


def test_batch_reuse() -> None:
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        req = lambda rid, txt: {"custom_id": f"rq1:{rid}", "method": "POST", "url": "/v1/responses", "body": {"input": txt}}
        res = lambda rid: {"custom_id": f"rq1:{rid}", "response": {"status_code": 200, "body": {"status": "completed", "output": [{"type": "message", "content": [{"type": "output_text", "text": "{}"}]}]}}, "error": None}
        old = [req("A", "a"), req("B", "b"), req("C", "c")]
        new = [req("A", "a"), req("B", "b-changed"), req("C", "c")]
        rp.write_jsonl(tmp / "snap.jsonl", old); rp.write_jsonl(tmp / "in.jsonl", new)
        rp.write_jsonl(tmp / "res.jsonl", [res("A"), res("B"), res("C")])
        (tmp / "force.txt").write_text("C\n")
        subprocess.run([sys.executable, str(HERE / "pipeline_repair.py"), "batch-reuse", "--input-jsonl", str(tmp / "in.jsonl"),
                        "--snapshot", str(tmp / "snap.jsonl"), "--previous-results", str(tmp / "res.jsonl"), "--force-ids", str(tmp / "force.txt"),
                        "--reused-out", str(tmp / "reused.jsonl"), "--pending-out", str(tmp / "pending.jsonl")], check=True, capture_output=True)
        reused = [r["custom_id"] for r in rp.read_jsonl(tmp / "reused.jsonl")]
        pending = [r["custom_id"] for r in rp.read_jsonl(tmp / "pending.jsonl")]
        assert reused == ["rq1:A"] and pending == ["rq1:B", "rq1:C"], (reused, pending)
    ok("batch reuse: identical request reused, changed and forced requests resent")


def test_carry_review() -> None:
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        auto = lambda row: (True, "ok")
        old_rows = [{"record_id": r, "atoms": [], "stats": {"atoms": 0, "created_at_utc": "x"}} for r in ("00348", "00359", "06628")]
        rp.write_jsonl(tmp / "old.jsonl", old_rows)
        old_x, _ = write_review_bundle(old_rows, tmp / "old", step_id="phase2_evidence_atoms", next_step="n", auto_decision=auto, context_fields=[])
        from openpyxl import load_workbook
        wb = load_workbook(old_x); ws = wb["review_decisions"]
        h = [c.value for c in ws[1]]
        for r in range(2, ws.max_row + 1):
            rid = ws.cell(r, h.index("record_id") + 1).value
            ws.cell(r, h.index("reviewer_action") + 1).value = "REEXTRACT" if rid == "00359" else "ACCEPT"
            ws.cell(r, h.index("reviewer_name") + 1).value = "AI_ASSISTED:codex"
            ws.cell(r, h.index("reviewer_reason") + 1).value = "Grund " + rid
        wb.save(old_x)
        new_rows = [dict(old_rows[0], stats={"atoms": 0, "created_at_utc": "y"}),  # only a timestamp differs -> unchanged
                    dict(old_rows[1], atoms=[{"atom_id": "A0001"}]),                  # repaired
                    dict(old_rows[2], title="changed downstream")]                    # changed without order
        rp.write_jsonl(tmp / "new.jsonl", new_rows)
        new_x, _ = write_review_bundle(new_rows, tmp / "new", step_id="phase2_evidence_atoms", next_step="n", auto_decision=auto, context_fields=[])
        (tmp / "ids.txt").write_text("00359\n")
        subprocess.run([sys.executable, str(HERE / "pipeline_repair.py"), "carry-review", "--old-review", str(old_x), "--old-input", str(tmp / "old.jsonl"),
                        "--new-review", str(new_x), "--new-input", str(tmp / "new.jsonl"), "--repaired-ids", str(tmp / "ids.txt"),
                        "--out-text", str(tmp / "carry.txt")], check=True, capture_output=True)
        wb = load_workbook(new_x); ws = wb["review_decisions"]; h = [c.value for c in ws[1]]
        got = {ws.cell(r, h.index("record_id") + 1).value: (ws.cell(r, h.index("reviewer_action") + 1).value, ws.cell(r, h.index("review_repair_note") + 1).value) for r in range(2, ws.max_row + 1)}
        assert got["00348"][0] == "ACCEPT" and not got["00348"][1], got
        assert got["00359"][0] == "PENDING" and "NACH NACHARBEIT" in got["00359"][1] and "REEXTRACT" in got["00359"][1], got
        assert got["06628"][0] == "PENDING" and "GEAENDERT" in got["06628"][1], got
        # the carried workbook is still accepted by slr_apply_review (same source hash, metadata kept)
        import slr_apply_review as ap
        reviews, _ = ap.load_review(new_x, new_rows, "phase2_evidence_atoms")
        assert reviews["00348"]["reviewer_action"] == "ACCEPT"
    # A/B run 07.11.2026: a re-import with changed code changed provenance and derived fields of every record,
    # so every decision came back PENDING. Now: provenance -> carried; derived fields the workbook does not show
    # -> carried; a changed or newly filled shown value -> PENDING.
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        auto = lambda row: (True, "ok")
        base = lambda rid: {"record_id": rid, "title": "T " + rid, "atoms": [], "stats": {"atoms": 0},  # noqa: E731
                            "reproducibility": {"prompt_version": "p6", "prompt_sha256": "a"}, "pipeline": {"model": "m1"}}
        old_rows = [base(r) for r in ("10001", "10002", "10003", "10004")]
        rp.write_jsonl(tmp / "old.jsonl", old_rows)
        old_x, _ = write_review_bundle(old_rows, tmp / "old", step_id="phase2_evidence_atoms", next_step="n", auto_decision=auto, context_fields=[])
        from openpyxl import load_workbook
        wb = load_workbook(old_x); ws = wb["review_decisions"]; h = [c.value for c in ws[1]]
        for r in range(2, ws.max_row + 1):
            ws.cell(r, h.index("reviewer_action") + 1).value = "ACCEPT"
            ws.cell(r, h.index("reviewer_reason") + 1).value = "geprueft"
        wb.save(old_x)
        new_rows = [dict(base("10001"), reproducibility={"prompt_version": "p7", "prompt_sha256": "b"}, pipeline={"model": "m2"}),  # provenance
                    dict(base("10002"), internal_log=["derived by new code"]),       # derived field, not in the workbook
                    dict(base("10003"), title="T 10003 corrected"),                  # shown value changed
                    base("10004")]
        rp.write_jsonl(tmp / "new.jsonl", new_rows)
        new_x, _ = write_review_bundle(new_rows, tmp / "new", step_id="phase2_evidence_atoms", next_step="n", auto_decision=auto, context_fields=[])
        subprocess.run([sys.executable, str(HERE / "pipeline_repair.py"), "carry-review", "--old-review", str(old_x), "--old-input", str(tmp / "old.jsonl"),
                        "--new-review", str(new_x), "--new-input", str(tmp / "new.jsonl"), "--out-text", str(tmp / "carry.txt")], check=True, capture_output=True)
        wb = load_workbook(new_x); ws = wb["review_decisions"]; h = [c.value for c in ws[1]]
        got = {ws.cell(r, h.index("record_id") + 1).value: ws.cell(r, h.index("reviewer_action") + 1).value for r in range(2, ws.max_row + 1)}
        assert got == {"10001": "ACCEPT", "10002": "ACCEPT", "10003": "PENDING", "10004": "ACCEPT"}, got
        assert "Records unveraendert: 2 (gleicher Inhalt), 1 (nur Herkunft" in (tmp / "carry.txt").read_text(encoding="utf-8")
        # a column only the new workbook has, filled for a record, is content the reviewer has not seen
        old_view = {"review_decisions": {"header": ["title"], "rows": [["T"]]}}
        assert rp._same_view(old_view, {"review_decisions": {"header": ["title", "claimed_benefits"], "rows": [["T", ""]]}})
        assert not rp._same_view(old_view, {"review_decisions": {"header": ["title", "claimed_benefits"], "rows": [["T", "improved_detection"]]}})
        assert not rp._same_view(old_view, {"review_decisions": {"header": ["title"], "rows": [["T"], ["T"]]}})
    ok("carry-review: unchanged decisions kept, repaired/changed records PENDING with note; provenance-only and unseen derived changes keep the decision")


def test_resend_folder_per_attempt() -> None:
    """rc7 (pilot 24): the resend folder was named after the SHA of the pending requests only. A
    second repair order for the same records with an unchanged request landed in the folder of
    the first one, the orchestrator found the verified download and sent nothing. Now the repair
    order writes an attempt tag that is part of the folder name; an interrupted run of the same
    attempt still resumes in its folder."""
    import hashlib
    import re
    import shutil
    for name in ("RUN_CTIpedia_FULL_ONECLICK_EX569.ps1", "RUN_CTIpedia_30_ONECLICK_EX569.ps1"):
        text = (HERE / name).read_text(encoding="ascii")
        assert '".force_resend_attempt.txt") -Value (Split-Path $attemptDir -Leaf)' in text, name
        assert "Get-TextSha256 ($hFull + \"|\"" in text and "(Join-Path $prevDir \"force_resend_attempt.txt\")" in text, name
    pwsh = shutil.which("pwsh")
    if not pwsh:
        ok("resend folder per attempt (static check; pwsh not installed)")
        return
    text = (HERE / "RUN_CTIpedia_FULL_ONECLICK_EX569.ps1").read_text(encoding="ascii")
    funcs = "".join(re.search(rf"function {fn}\(.*?\n}}\r?\n", text, re.S).group(0) for fn in ("Get-TextSha256", "Get-Sha256"))
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        (tmp / "pending.jsonl").write_bytes(b'{"custom_id":"rq2:X"}\n')  # bytes: write_text gives CRLF on Windows
        script = (funcs + "\n$script:HashCache = @{}\n"
                  "function Name([string]$tag) { $hFull = Get-Sha256 '" + str(tmp / "pending.jsonl") + "'; "
                  "if ($tag) { $hFull = Get-TextSha256 ($hFull + '|' + $tag) }; return $hFull.Substring(0,12) }\n"
                  "Write-Output (Name ''); Write-Output (Name 'attempt_A'); Write-Output (Name 'attempt_B'); Write-Output (Name 'attempt_A');"
                  "Write-Output (Get-TextSha256 'abc')")
        out = subprocess.run([pwsh, "-NoProfile", "-Command", script], capture_output=True, text=True)
        assert out.returncode == 0, out.stderr
        plain, a1, b1, a2, abc = out.stdout.split()
        assert plain == hashlib.sha256(b'{"custom_id":"rq2:X"}\n').hexdigest()[:12]
        assert a1 != plain and a1 != b1 and a1 == a2, (plain, a1, b1, a2)
        assert abc == hashlib.sha256(b"abc").hexdigest()
    ok("resend folder per attempt: a new repair order resends an unchanged request, an interrupted attempt resumes")


def test_archive_carry_over() -> None:
    """Any re-run of a gate regenerates its workbook (not only a repair). A/B run 07.11.2026: after a re-import
    with changed code every decision came back PENDING. The runner archives the workbook of each completed
    gate and carries its decisions into a regenerated, still empty workbook; it never overwrites newer decisions."""
    import re
    import shutil
    for name in ("RUN_CTIpedia_FULL_ONECLICK_EX569.ps1", "RUN_CTIpedia_30_ONECLICK_EX569.ps1"):
        text = (HERE / name).read_text(encoding="ascii")
        assert text.count("Invoke-ArchiveCarryOver -StepId $StepId -InputJsonl $InputJsonl -ReviewFile $ReviewFile") == 1, name
        assert text.count("Save-GateArchive -StepId $StepId -InputJsonl $InputJsonl -ReviewFile $ReviewFile") == 1, name
        gate = text[text.index("function Invoke-ReviewGate"):]
        assert gate.index("Invoke-PendingCarryOver -StepId") < gate.index("Invoke-ArchiveCarryOver -StepId") < gate.index("Save-GateArchive -StepId"), name
    pwsh = shutil.which("pwsh")
    if not pwsh:
        ok("archive carry-over (static check; pwsh not installed)")
        return
    text = (HERE / "RUN_CTIpedia_FULL_ONECLICK_EX569.ps1").read_text(encoding="ascii")
    funcs = "".join(re.search(rf"function {fn}\(.*?\n}}\r?\n", text, re.S).group(0)
                    for fn in ("Get-Sha256", "Get-GateArchiveDir", "Save-GateArchive", "Invoke-ArchiveCarryOver"))
    from openpyxl import load_workbook
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        auto = lambda row: (True, "ok")  # noqa: E731
        rows = [{"record_id": r, "title": "T " + r, "atoms": [], "reproducibility": {"prompt_version": "p6"}} for r in ("20001", "20002")]
        rp.write_jsonl(tmp / "in.jsonl", rows)
        review, _ = write_review_bundle(rows, tmp / "gate", step_id="phase2_evidence_atoms", next_step="n", auto_decision=auto, context_fields=[])
        wb = load_workbook(review); ws = wb["review_decisions"]; h = [c.value for c in ws[1]]
        for r in range(2, ws.max_row + 1):
            ws.cell(r, h.index("reviewer_action") + 1).value = "ACCEPT"
            ws.cell(r, h.index("reviewer_reason") + 1).value = "ok"
        wb.save(review)
        stub = ("function Invoke-PythonLogged { param([string]$StepId,[string[]]$Arguments,[switch]$AllowFailure) "
                f"& '{sys.executable}' @Arguments | Out-Null; return @{{ExitCode=$LASTEXITCODE}} }}\n")
        head = (funcs + stub + "$script:HashCache = @{}\n$REPAIRS_DIR = '" + str(tmp / "repairs") + "'\n$PIPE = '" + str(HERE) + "'\n"
                f"$in = '{tmp / 'in.jsonl'}'; $rv = '{review}'\n")

        def run(body: str) -> None:
            out = subprocess.run([pwsh, "-NoProfile", "-Command", head + body], capture_output=True, text=True)
            assert out.returncode == 0, out.stderr

        def actions() -> dict:
            ws2 = load_workbook(review)["review_decisions"]; h2 = [c.value for c in ws2[1]]
            return {ws2.cell(r, h2.index("record_id") + 1).value: ws2.cell(r, h2.index("reviewer_action") + 1).value for r in range(2, ws2.max_row + 1)}

        run("Save-GateArchive -StepId 'G1' -InputJsonl $in -ReviewFile $rv")
        # the gate re-runs after a code change: provenance differs, the producer writes a fresh workbook
        rows2 = [dict(r, reproducibility={"prompt_version": "p7"}) for r in rows]
        rows2[1]["title"] = "changed"
        rp.write_jsonl(tmp / "in.jsonl", rows2)
        write_review_bundle(rows2, tmp / "gate", step_id="phase2_evidence_atoms", next_step="n", auto_decision=auto, context_fields=[])
        assert set(actions().values()) == {"PENDING"}
        run("Invoke-ArchiveCarryOver -StepId 'G1' -InputJsonl $in -ReviewFile $rv")
        assert actions() == {"20001": "ACCEPT", "20002": "PENDING"}, actions()
        # decisions made since are never overwritten by a later carry-over
        wb = load_workbook(review); ws = wb["review_decisions"]; h = [c.value for c in ws[1]]
        for r in range(2, ws.max_row + 1):
            if ws.cell(r, h.index("record_id") + 1).value == "20002":
                ws.cell(r, h.index("reviewer_action") + 1).value = "MODIFY"
        wb.save(review)
        run("Invoke-ArchiveCarryOver -StepId 'G1' -InputJsonl $in -ReviewFile $rv")
        assert actions() == {"20001": "ACCEPT", "20002": "MODIFY"}, actions()
    ok("archive carry-over: a regenerated gate workbook gets the decisions of unchanged records; newer decisions are kept")


def test_track_reset() -> None:
    """A/B run 07./08.11.2026: an RQ2 REEXTRACT reset the RQ1 and RQ3 steps as well (linear reset); their folders
    were rewritten and their gates reopened. A repair of Phase-3 tracks now leaves the other tracks in place;
    merge and later steps, and any repair outside the Phase-3 batches, still reset everything after the producer."""
    import re
    import shutil
    for name in ("RUN_CTIpedia_FULL_ONECLICK_EX569.ps1", "RUN_CTIpedia_30_ONECLICK_EX569.ps1"):
        text = (HERE / name).read_text(encoding="ascii")
        assert text.count('foreach ($imp in $P3_IMPORTS)') == 1 and '"21_rq2_import"; track="rq2"' in text, name
        assert '-Outputs @($imp.master) -Metrics' in text and "$imp.review" not in text, name
        assert '"21a_j7_primary" -Status "completed"' in text and '-Inputs @((Join-Path $RQ1 "phase3_rq1_definitions_master.jsonl"),(Join-Path $RQ3' in text, name
    pwsh = shutil.which("pwsh")
    if not pwsh:
        ok("track reset (static check; pwsh not installed)")
        return
    text = (HERE / "RUN_CTIpedia_FULL_ONECLICK_EX569.ps1").read_text(encoding="ascii")
    tracks = re.search(r"\$P3_TRACK_STEPS = \[ordered\]@\{.*?\n\}\r?\n", text, re.S).group(0)
    funcs = "".join(re.search(rf"function {fn}(\(| \{{).*?\n}}\r?\n", text, re.S).group(0) for fn in ("Get-SnapshotTime", "Get-TrackKeepSteps", "Reset-StepsFrom"))
    order = ["11_atoms", "16_phase2_final", "17_phase3_export", "18_rq1_batch", "19_rq2_batch", "20_rq3_batch", "21_rq1_import", "21_rq2_import",
             "21_rq3_import", "21_phase3_import", "21a_j7_primary", "22_rq1_review", "23_rq2_review", "24_rq3_review", "25_phase3_merge", "35_final_review_bundle"]

    def reset(producers: list[str], gate: str) -> list[str]:
        with tempfile.TemporaryDirectory() as d:
            steps = Path(d) / "steps"
            steps.mkdir()
            for i, sid in enumerate(order):
                (steps / f"{sid}.json").write_text(json.dumps({"step_id": sid, "status": "completed", "timestamp_utc": f"2026-11-07T10:{i:02d}:00Z",
                                                               "review_files": [], "input_files": []}), encoding="utf-8")
            script = (tracks + funcs + "function Save-GateForCarryOver { param($GateStepId,$InputJsonl,$ReviewFile,$BackupDir) }\n"
                      + f"$STEP_DIR = '{steps}'\n"
                      + "$r = Reset-StepsFrom -ProducerSteps @(" + ",".join(f"'{x}'" for x in producers) + f") -BackupDir '{Path(d) / 'b'}' -ExceptGate '{gate}'\n"
                      + "Write-Output ('RESET=' + ((@(Get-ChildItem -Path $STEP_DIR -Filter '*.json' | ForEach-Object { $_.BaseName }) | Sort-Object) -join ','))")
            out = subprocess.run([pwsh, "-NoProfile", "-Command", script], capture_output=True, text=True)
            assert out.returncode == 0, out.stderr
            left = next(x for x in out.stdout.splitlines() if x.startswith("RESET=")).split("=", 1)[1].split(",")
            return [x for x in order if x not in left]

    rq2 = reset(["19_rq2_batch"], "23_rq2_review")
    assert rq2 == ["19_rq2_batch", "21_rq2_import", "21_phase3_import", "23_rq2_review", "25_phase3_merge", "35_final_review_bundle"], rq2
    rq1 = reset(["18_rq1_batch"], "22_rq1_review")
    assert "21a_j7_primary" in rq1 and "19_rq2_batch" not in rq1 and "21_rq3_import" not in rq1 and "24_rq3_review" not in rq1, rq1
    both = reset(["19_rq2_batch", "20_rq3_batch"], "25b_phase3_merge_review")
    assert "22_rq1_review" not in both and "18_rq1_batch" not in both and "24_rq3_review" in both and "21a_j7_primary" in both, both
    atoms = reset(["11_atoms"], "")
    assert atoms == order, atoms  # outside the Phase-3 batches: linear
    ok("track reset: an RQ2 repair leaves RQ1/RQ3 batch, import, review and J7 in place; other repairs reset linearly")


def main() -> None:
    for t in (test_reviewer_added_protected, test_full_coverage_override, test_full_text_dedup, test_params,
              test_plan_attempts, test_batch_reuse, test_carry_review, test_resend_folder_per_attempt, test_archive_carry_over,
              test_track_reset):
        t()
    print(json.dumps({"suite": "pipeline_repair_selftest", "passed": len(PASSED), "status": "PASS"}))


if __name__ == "__main__":
    main()
