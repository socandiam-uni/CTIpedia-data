#!/usr/bin/env python3
"""Self-test for pipeline/export_run_for_analysis.py (offline, a few seconds)."""
from __future__ import annotations

import json
import sys
import tempfile
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import export_run_for_analysis as ex  # noqa: E402

FAILS: list[str] = []


def check(cond: bool, msg: str) -> None:
    print(("PASS " if cond else "FAIL ") + msg)
    if not cond:
        FAILS.append(msg)


def wjsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


def openai_line(rid: str, model: str, inp: int, out: int, cached: int = 0) -> dict:
    return {"id": "batch_req_" + rid, "custom_id": "c" + rid, "response": {"status_code": 200, "body": {
        "id": "resp_" + rid, "model": model, "usage": {"input_tokens": inp, "input_tokens_details": {"cached_tokens": cached},
                                                       "output_tokens": out, "output_tokens_details": {"reasoning_tokens": 1}}}}}


def main() -> int:
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        run = base / "results" / "run_x"
        long_text = "x" * 5000
        wjsonl(run / "07_phase2_final" / "phase2_fulltext_master_FINAL.jsonl", [
            {"record_id": "00001", "phase2_packet": {"atoms": ["a" * 900]}, "fulltext_gate": {"S0_pass": True, "reason": long_text}}])
        wjsonl(run / "08_phase3_rq1" / "reviewed" / "phase3_rq1_definitions_master_REVIEWED.jsonl", [
            {"record_id": "00001", "definition_text": "d" * 1500, "phase3_packet": "p" * 9000}])
        wjsonl(run / "08_phase3_rq1" / "reviewed" / "phase3_rq1_definitions_master_CONTINUE.jsonl", [{"record_id": "00001"}])
        wjsonl(run / "08_phase3_rq1" / "phase3_rq1_prepared_records.jsonl", [{"record_id": "00001"}])
        # resp_1 was produced by the earlier send and reused in the current results: billed once, to the earlier send
        wjsonl(run / "09_phase3_rq2" / "phase3_rq2_batch_results.jsonl",
               [openai_line("1", "gpt-6.1-terra", 100, 10, 40), openai_line("2", "gpt-6.1-terra", 30, 3, 20)])
        wjsonl(run / "09_phase3_rq2" / "_resend" / "previous_1" / "phase3_rq2_batch_results.jsonl",
               [openai_line("0", "gpt-6.1-terra", 50, 5), openai_line("1", "gpt-6.1-terra", 100, 10, 40)])
        wjsonl(run / "09_phase3_rq2" / "phase3_rq2_batch_results.jsonl.request_snapshot.jsonl", [{"body": long_text}])
        wjsonl(run / "03_semantic_candidates" / "phase2_semantic_score_matrix.jsonl", [{"m": [0.1] * 10}])
        wjsonl(run / "xmodel_claude" / "phase2" / "anthropic_batch_results_raw.jsonl", [
            {"custom_id": "c9", "result": {"type": "succeeded", "message": {"id": "msg_9", "model": "claude-sonnet-5-5",
                                                                             "usage": {"input_tokens": 7, "output_tokens": 3, "cache_read_input_tokens": 2}}}},
            {"custom_id": "c8", "result": {"type": "errored", "error": {"type": "x"}}}])
        (run / "_orchestrator" / "steps").mkdir(parents=True)
        (run / "_orchestrator" / "steps" / "16_phase2_final.json").write_text(json.dumps({"status": "completed"}), encoding="utf-8")
        out = base / "results" / "_exports" / "x.zip"

        rc = ex.main(["--run-dir", str(run), "--out", str(out)])
        check(rc == 0 and out.exists(), "export writes the zip")
        # 20.11.2026 (host): the zip is closed before the temporary folder is removed; Windows refuses to delete an open file
        with zipfile.ZipFile(out) as z:
            names = set(z.namelist())
            final = json.loads(z.read("run_x/07_phase2_final/phase2_fulltext_master_FINAL.jsonl"))
            check("phase2_packet" not in final, "evidence packet dropped")
            check(final["fulltext_gate"]["S0_pass"] is True, "coded decision kept")
            check(len(final["fulltext_gate"]["reason"]) < 400 and "[+4700 Zeichen]" in final["fulltext_gate"]["reason"], "long text shortened to 300 with marker")
            rq1 = json.loads(z.read("run_x/08_phase3_rq1/reviewed/phase3_rq1_definitions_master_REVIEWED.jsonl"))
            check(len(rq1["definition_text"]) == 1500 and "phase3_packet" not in rq1, "RQ1 keeps definition text up to 2000 characters")
            check("run_x/08_phase3_rq1/reviewed/phase3_rq1_definitions_master_CONTINUE.jsonl" not in names, "CONTINUE skipped when REVIEWED exists")
            check(not any("prepared_records" in n or "request" in n or "batch_results" in n or "03_semantic" in n for n in names),
                  "packets, requests, raw responses and semantic matrices are not exported")
            check("run_x/_orchestrator/steps/16_phase2_final.json" in names, "step snapshots exported")
            usage = json.loads(z.read("_export/usage_summary.json"))["rows"]
            by = {(r["stage"], r["model"]): r for r in usage}
            cur = by.get(("run_x/09_phase3_rq2", "gpt-6.1-terra"), {})
            old = by.get(("run_x/09_phase3_rq2 (frühere Sendung)", "gpt-6.1-terra"), {})
            check(cur.get("responses") == 1 and cur.get("input_tokens") == 30 and cur.get("cached_input_tokens") == 20, "usage of the current results")
            check(old.get("responses") == 2 and old.get("input_tokens") == 150, "reused response counted once, at the earlier send")
            cl = by.get(("run_x/xmodel_claude/phase2", "claude-sonnet-5-5"), {})
            check(cl.get("responses") == 1 and cl.get("cached_input_tokens") == 2, "Anthropic usage, errored line not counted")
            manifest = json.loads(z.read("_export/EXPORT_MANIFEST.json"))
            check(all(len(f["sha256"]) == 64 for f in manifest["files"]), "manifest carries the SHA-256 of every source file")
            sizes = json.loads(z.read("_export/folder_sizes_bytes.json"))
            check(any("03_semantic_candidates" in v for v in sizes.values()), "folder sizes include skipped folders")
        try:
            ex.main(["--run-dir", str(run), "--out", str(run / "inside.zip")])
            check(False, "zip inside the run folder is refused")
        except SystemExit:
            check(True, "zip inside the run folder is refused")
    print("export_run_for_analysis_selftest:", "FAIL" if FAILS else "PASS")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
