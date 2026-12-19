#!/usr/bin/env python3
"""Self-test: full-run frame, input builder with raw-character IDs, full-text availability check (offline)."""
from __future__ import annotations

import csv
import json
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import build_full_run_frame as frame  # noqa: E402
import build_l7_pilot_inputs as builder  # noqa: E402
import check_fulltext_availability as check  # noqa: E402

FAILS: list[str] = []


def ok(cond: bool, msg: str) -> None:
    print(("PASS " if cond else "FAIL ") + msg)
    if not cond:
        FAILS.append(msg)


def master_without_paths(dst: Path) -> Path:
    """Copy of the canonical master without document paths. 20.11.2026 (host): the master points to D:\\Literatur\\NNNNN.pdf,
    so on the run host the builder found the real file of the test's EX9 record and stopped; the test sees only its own files."""
    src = HERE / "RECHECK_INPUT" / "phase1_master_pdf_final_CANONICAL.jsonl"
    with src.open(encoding="utf-8-sig") as f, dst.open("w", encoding="utf-8", newline="\n") as out:
        for line in f:
            if line.strip():
                row = json.loads(line)
                (row.get("pdf_resolution") or {}).pop("resolved_document_path", None)
                (row.get("local_pdf") or {}).pop("pdf_path", None)
                out.write(json.dumps(row, ensure_ascii=False) + "\n")
    return dst


def main() -> int:
    with tempfile.TemporaryDirectory() as td:
        t = Path(td)
        m = frame.build(t / "frame")
        ids = (t / "frame" / "FULL_ids.txt").read_text(encoding="utf-8").split()
        ok(m["n"] == len(ids) == 6121, f"frame has 6121 records (got {m['n']})")
        ok(m["counts"].get("included_pilot_24") == 24 and m["counts"].get("included_year_missing_to_manual_review") == 15
           and m["counts"].get("included_phase0_id_differs_from_master") == 10 and m["counts"].get("year_2026_or_later") == 396,
           "frame counts: 24 pilot, 15 without year, 10 raw-character IDs, 396 of 2026 left out")
        s500 = set(frame.S500.read_text(encoding="utf-8-sig").split())
        ok(s500 <= set(ids), "all 500 S500 records are in the frame")
        repo_list = (frame.REPO / "protocol" / "FULL_run" / "FULL_ids.txt")
        ok(repo_list.exists() and repo_list.read_text(encoding="utf-8").split() == ids, "committed FULL_ids.txt equals the rebuilt list")

        pdf = t / "pdf"
        pdf.mkdir()
        mst = str(master_without_paths(t / "master.jsonl"))
        raw = "01294_ip_safeguard–an_ai_driven_malicious_ip_detection_framework"
        odd = "02751ꯍa_better_model_for_named_entity_recognition_in_cyber_threat_intelligence"
        plain = "00001_feedref2022_a_named_entity_recognition_dataset_for_extracting_indicators_of_comp"
        dup = next(x for x in ids if x.startswith("06697_"))  # EX5 (duplicate of 00027), 20.11.2026: its file may stay
        (pdf / "01294.pdf").write_bytes(b"%PDF")
        (pdf / "00001.xml").write_text("<x/>", encoding="utf-8")
        (pdf / "06697.pdf").write_bytes(b"%PDF")
        (t / "ids.txt").write_text("\n".join([plain, raw, odd, dup]) + "\n", encoding="utf-8")
        (t / "dec.csv").write_text(f"record_id,decision,reason,source,decided_on\n{odd},EX9,not obtainable,test,2026-11-19\n"
                                   f"{dup},EX5,duplicate of 00027,test,2026-11-20\n", encoding="utf-8")
        rc = builder.main(["--master", mst, "--ids", str(t / "ids.txt"), "--pdf-dir", str(pdf), "--run-name", "t", "--output-dir", str(t / "b"),
                           "--retrieval-decisions", str(t / "dec.csv")])
        ok(rc == 0, "input builder accepts raw-character IDs (found by number) and an EX9 for one of them")
        copy = [json.loads(x) for x in (t / "b" / "phase1_master_pdf_final_CANONICAL_retrieval.jsonl").read_text(encoding="utf-8").splitlines()]
        row = next(r for r in copy if str(r["record_id"]).startswith("02751"))
        ok(row["pdf_resolution"]["final_decision"] == "EX9", "EX9 decision lands on the escaped master record")
        row5 = next(r for r in copy if str(r["record_id"]).startswith("06697"))
        ok(row5["pdf_resolution"]["final_decision"] == "EX5" and row5["pdf_resolution"].get("final_decision_before_retrieval_check") == "PROCEED",
           "EX5 decision (duplicate) lands on the master record; a file of it does not stop the builder")
        with (t / "b" / "phase2_manual_pdf_map_L7_PILOT.csv").open(encoding="utf-8") as f:
            mp = {r["record_id"]: r["pdf_path"] for r in csv.DictReader(f)}
        ok(mp.get(raw, "").endswith("01294.pdf") and mp.get(plain, "").endswith("00001.xml") and odd not in mp and dup not in mp,
           "PDF map uses the run's IDs; XML is found; the EX9 and EX5 records have no mapping")
        bad = "01294_something_else_entirely"
        (t / "ids2.txt").write_text(bad + "\n", encoding="utf-8")
        rc2 = builder.main(["--master", mst, "--ids", str(t / "ids2.txt"), "--pdf-dir", str(pdf), "--run-name", "t", "--output-dir", str(t / "b2")])
        ok(rc2 == 1, "a number with a different title is not taken for the master record")

        rc3 = check.main(["--master", mst, "--ids", str(t / "ids.txt"), "--pdf-dir", str(pdf), "--retrieval-decisions", str(t / "dec.csv"), "--out-dir", str(t / "c")])
        with (t / "c" / "fulltext_availability.csv").open(encoding="utf-8-sig") as f:
            st = {r["record_id"]: r["status"] for r in csv.DictReader(f)}
        ok(st == {plain: "FOUND_XML", raw: "FOUND", odd: "EX9_DECIDED", dup: "EX5_DECIDED"} and rc3 == 0, f"availability check statuses ({st})")
        (t / "dec_bad.csv").write_text(f"record_id,decision,reason,source,decided_on\n{odd},EX4,x,test,2026-11-20\n", encoding="utf-8")
        try:
            builder.main(["--master", mst, "--ids", str(t / "ids.txt"), "--pdf-dir", str(pdf), "--run-name", "t", "--output-dir", str(t / "b3"),
                          "--retrieval-decisions", str(t / "dec_bad.csv")])
            refused = False
        except SystemExit as exc:
            refused = "EX9" in str(exc) and "EX5" in str(exc)
        ok(refused, "a decision code other than EX9/EX5 is refused before Phase 0")
        (pdf / "01294.pdf").unlink()
        rc4 = check.main(["--master", mst, "--ids", str(t / "ids.txt"), "--pdf-dir", str(pdf), "--retrieval-decisions", str(t / "dec.csv"), "--out-dir", str(t / "d")])
        todo = (t / "d" / "retrieval_decisions_TODO.csv").read_text(encoding="utf-8-sig")
        ok(rc4 == 1 and raw in todo, "a missing full text is listed with a TODO row and exit 1")
    print("full_run_frame_selftest:", "FAIL" if FAILS else "PASS")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
