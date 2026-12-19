#!/usr/bin/env python3
"""Self-test: identity review of 16.10.2026 against the full run (offline, small generated PDFs).

- the committed extract has the 198 frame cases (102 PROCEED, 62 EX9, 34 open) and all its EX9 stand in
  FULL_retrieval_decisions.csv; the Phase-0 count follows (6,121 minus the EX9 and EX5 decisions);
- the check: EX9 carried = OK, PROCEED with the selected file (same SHA-256) = OK, PROCEED with another file = CHECK,
  PROCEED without the selected file but a matching first page = OK, a non-matching one = CHECK, open = OPEN.
"""
from __future__ import annotations

import csv
import json
import shutil
import sys
import tempfile
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
sys.path.insert(0, str(HERE))
import check_identity_decisions as chk  # noqa: E402

FAILS: list[str] = []


def ok(cond: bool, msg: str) -> None:
    print(("PASS " if cond else "FAIL ") + msg)
    if not cond:
        FAILS.append(msg)


def pdf(path: Path, text: str) -> None:
    import fitz  # PyMuPDF, as in the pipeline
    doc = fitz.open()
    page = doc.new_page()
    y = 72
    for line in text.split("\n"):
        page.insert_text((72, y), line, fontsize=12)
        y += 18
    doc.save(str(path))
    doc.close()


def main() -> int:
    run_dir = REPO / "protocol" / "FULL_run"
    with (run_dir / "FULL_identity_review_2026-10-16.csv").open(encoding="utf-8-sig", newline="") as f:
        cases = list(csv.DictReader(f))
    with (run_dir / "FULL_retrieval_decisions.csv").open(encoding="utf-8-sig", newline="") as f:
        decided = {r["record_id"]: r["decision"] for r in csv.DictReader(f)}
    ex9 = {k for k, v in decided.items() if v == "EX9"}
    ex5 = {k for k, v in decided.items() if v == "EX5"}
    ids = set((run_dir / "FULL_ids.txt").read_text(encoding="utf-8").split())
    c = Counter(x["decision"] or "OPEN" for x in cases)
    ok(len(cases) == 198 and c == Counter({"PROCEED": 102, "EX9": 62, "OPEN": 34}) and all(x["record_id"] in ids for x in cases),
       f"extract: 198 frame cases, 102 PROCEED / 62 EX9 / 34 open ({dict(c)})")
    with (run_dir / "FULL_retrieval_decisions.csv").open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    ok({x["record_id"] for x in cases if x["decision"] == "EX9"} <= ex9 and set(decided) <= ids and len(rows) == len(decided)
       and set(decided.values()) <= {"EX9", "EX5"}
       and all(r["reason"].strip() and r["source"].strip() and r["decided_on"].strip() for r in rows),
       f"all 62 EX9 of the review stand in FULL_retrieval_decisions.csv; every decision is EX9 or EX5, with reason, source, date, once "
       f"({len(ex9)} EX9, {len(ex5)} EX5)")
    ok(len(ex9) >= 62, f"Phase 0 then expects {len(ids) - len(decided)} candidates (6,121 - {len(ex9)} EX9 - {len(ex5)} EX5)")
    with (run_dir / "FULL_identity_open_decisions.csv").open(encoding="utf-8-sig", newline="") as f:
        dec = list(csv.DictReader(f))
    open_ids = {x["record_id"] for x in cases if not x["decision"]}
    ok({d["record_id"] for d in dec} <= open_ids and all(d["decision"] == "PROCEED" and d["reason"] and d["decided_by"] for d in dec)
       and not ({d["record_id"] for d in dec} & set(decided)), f"PROCEED decisions only for open cases, with reason and decider, none also EX9/EX5 ({len(dec)})")

    master = [json.loads(l) for l in (HERE / "RECHECK_INPUT" / "phase1_master_pdf_final_CANONICAL.jsonl").read_text(encoding="utf-8-sig").splitlines() if l.strip()]
    by = {str(r["record_id"])[:5]: r for r in master}
    pick = {d: [x for x in cases if (x["decision"] or "OPEN") == d] for d in ("PROCEED", "EX9", "OPEN")}
    p_same, p_diff, p_match, p_nomatch = pick["PROCEED"][:4]
    # open cases the author has not decided by EX9/EX5 (the test passes its own PROCEED file for o2)
    undecided_open = [x for x in pick["OPEN"] if x["record_id"] not in decided]
    e1, o1, o2 = pick["EX9"][0], undecided_open[0], undecided_open[1]
    o3 = next(x for x in pick["OPEN"] if x["record_id"] in ex9)  # open in the review, EX9 decided later (19.11.2026)
    # PROCEED in the review, decided later (20.11.2026): EX9 without a file = OK, EX9 with a file left = CHECK, EX5 with a file = OK
    later9 = [x for x in pick["PROCEED"] if x["record_id"] in ex9]
    p_ex9, p_ex9_file = later9[0], later9[1]
    p_ex5 = next(x for x in pick["PROCEED"] if x["record_id"] in ex5)
    with tempfile.TemporaryDirectory() as td:
        t = Path(td)
        pdfs, sel = t / "pdf", t / "home" / "Gepruefte_PDFs"
        pdfs.mkdir(); sel.mkdir(parents=True)

        def first_page(rec: dict) -> str:
            authors = rec.get("authors") or []
            authors = authors if isinstance(authors, list) else [str(authors)]
            return "\n".join([str(rec.get("title") or ""), ", ".join(str(a) for a in authors[:3]), f"doi: {rec.get('doi') or ''}", str(rec.get("year") or "")])

        for case in (p_same, p_diff):
            pdf(sel / case["selected_file"], first_page(by[case["record_id"][:5]]))
        shutil.copy2(sel / p_same["selected_file"], pdfs / (p_same["record_id"][:5] + ".pdf"))
        pdf(pdfs / (p_diff["record_id"][:5] + ".pdf"), "An unrelated document\nabout gardening")
        pdf(pdfs / (p_match["record_id"][:5] + ".pdf"), first_page(by[p_match["record_id"][:5]]))
        pdf(pdfs / (p_nomatch["record_id"][:5] + ".pdf"), "Quarterly sales report\nACME Corp")
        pdf(pdfs / (o2["record_id"][:5] + ".pdf"), "Some document")
        pdf(pdfs / (p_ex9_file["record_id"][:5] + ".pdf"), "A wrong document left in the folder")
        pdf(pdfs / (p_ex5["record_id"][:5] + ".pdf"), "The main article")
        opendec = t / "open.csv"
        opendec.write_text("record_id,decision,reason,decided_by,decided_on\n" + o2["record_id"] + ",PROCEED,file is the work,test,2026-11-19\n", encoding="utf-8")
        review = t / "review.csv"
        with review.open("w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(cases[0].keys()))
            w.writeheader()
            w.writerows([p_same, p_diff, p_match, p_nomatch, e1, o1, o2, o3, p_ex9, p_ex9_file, p_ex5])
        # 20.11.2026: a master without document paths, so that files on the run host (D:\\Literatur) do not enter the test
        mst = t / "master.jsonl"
        with mst.open("w", encoding="utf-8", newline="\n") as out:
            for row in master:
                row = json.loads(json.dumps(row))
                (row.get("pdf_resolution") or {}).pop("resolved_document_path", None)
                (row.get("local_pdf") or {}).pop("pdf_path", None)
                out.write(json.dumps(row, ensure_ascii=False) + "\n")
        rc = chk.main(["--pdf-dir", str(pdfs), "--selected-root", str(t / "home"), "--review", str(review), "--out-dir", str(t / "out"),
                       "--open-decisions", str(opendec), "--master", str(mst)])
        with (t / "out" / "identity_decisions_check.csv").open(encoding="utf-8-sig", newline="") as f:
            got = {r["record_id"]: r for r in csv.DictReader(f)}
        v = {k[:5]: (r["verdict"], r["same_as_selected"], r["identity_status"]) for k, r in got.items()}
        want = {p_same["record_id"][:5]: "OK", p_diff["record_id"][:5]: "CHECK", p_match["record_id"][:5]: "OK",
                p_nomatch["record_id"][:5]: "CHECK", e1["record_id"][:5]: "OK", o1["record_id"][:5]: "OPEN", o2["record_id"][:5]: "OK",
                o3["record_id"][:5]: "OK", p_ex9["record_id"][:5]: "OK", p_ex9_file["record_id"][:5]: "CHECK", p_ex5["record_id"][:5]: "OK"}
        ok({k: x[0] for k, x in v.items()} == want and rc == 1,
           f"verdicts: same file OK, other file CHECK, matching page OK, other page CHECK, EX9 OK, open OPEN, open with PROCEED decision OK, "
           f"open with later EX9 OK, PROCEED with later EX9 OK (file left: CHECK), PROCEED with later EX5 OK ({v})")
        ok(v[p_same["record_id"][:5]][1] == "yes" and v[p_diff["record_id"][:5]][1] == "no", "the selected file is found by name and compared by SHA-256")
        todo = (t / "out" / "identity_decisions_TODO.csv").read_text(encoding="utf-8-sig")
        ok(p_diff["record_id"] in todo and o1["record_id"] in todo and p_same["record_id"] not in todo, "TODO list holds only what needs the author")
    print("check_identity_decisions_selftest:", "FAIL" if FAILS else "PASS")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
