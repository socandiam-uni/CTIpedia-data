#!/usr/bin/env python3
"""Self-test for colab_finalize_semantic.py (28.11.2026, full run: T4 finalization killed at 12.7 GB RAM).

The finalizer must write exactly what the builder's own finalization writes, from the same checkpoint:

* every JSONL file byte for byte, the review guide and validation files byte for byte,
* every workbook with the same cells, styles, widths, freeze panes, filters, validations, protection and
  hidden sheets (incl. source_content_sha256 in _review_metadata),
* the score-matrix manifest and the seven return files as COLAB_RUN_SEMANTIC_V4.py writes them.

It refuses a checkpoint of other inputs or settings, an incomplete checkpoint, a non-productive backend and a
checkpoint in use, and writes nothing then. Its memory stays flat when the number of records grows.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import openpyxl

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
from semantic_progress_checkpoint_selftest import write_input  # noqa: E402

HANDOFF = ["phase2_build_semantic_windows.py", "pipeline_contracts.py", "slr_review.py", "review_guides.py", "human_guides.py",
           "slr_validate.py", "slr_core.py", "slr_models.py", "COLAB_RUN_SEMANTIC_V4.py", "colab_finalize_semantic.py"]
TESTS: list[str] = []


def make_handoff(tmp: Path, count: int = 14) -> Path:
    root = tmp / "handoff"
    root.mkdir(parents=True)
    for name in HANDOFF:
        shutil.copy2(ROOT / name, root / name)
    shutil.copy2(ROOT / "semantic_retrieval_config_v4.json", root / "semantic_retrieval_config_v4.json")
    write_input(root / "phase2_fulltext_chunks_READY.jsonl", count)
    (root / "colab_job_config.json").write_text(json.dumps({
        "embedding_model": "BAAI/bge-m3", "reranker_model": "cross-encoder/ms-marco-MiniLM-L-12-v2", "raw_top_k": 80,
        "rerank_top_k": 12, "max_candidates_per_record": 120, "encode_batch_size": 64, "rerank_batch_size": 128,
        "rerank_calls": "per_record"}), encoding="utf-8-sig")
    return root


def run_builder(root: Path, ckpt: Path) -> None:
    """The builder exactly as COLAB_RUN_SEMANTIC_V4.py calls it, but on the CPU backend."""
    cmd = [sys.executable, str(root / "phase2_build_semantic_windows.py"),
           "--fulltext-chunks-jsonl", str(root / "phase2_fulltext_chunks_READY.jsonl"),
           "--output-dir", str(root / "03_semantic_candidates"),
           "--retrieval-config", str(root / "semantic_retrieval_config_v4.json"),
           "--query-profile", "phase2", "--backend", "local_tfidf", "--allow-dependency-fallback",
           "--raw-top-k", "80", "--rerank-top-k", "12", "--max-candidates-per-record", "120",
           "--encode-batch-size", "16", "--rerank-batch-size", "128", "--rerank-calls", "per_record",
           "--checkpoint-dir", str(ckpt)]
    proc = subprocess.run(cmd, capture_output=True, text=True, cwd=str(root))
    assert proc.returncode == 0, proc.stdout[-2000:] + proc.stderr[-3000:]


def run_finalizer(root: Path, ckpt: Path, *extra: str, any_backend: bool = True, expect: int = 0) -> subprocess.CompletedProcess:
    """Runs the handoff copy (as in Colab); any_backend lets the CPU checkpoint of this test through."""
    code = ("import sys; sys.path.insert(0, sys.argv[1]); import colab_finalize_semantic as f; "
            + ("f.REQUIRED_BACKEND = None; " if any_backend else "")
            + "sys.argv = ['colab_finalize_semantic.py'] + sys.argv[2:]; f.main()")
    cmd = [sys.executable, "-c", code, str(root), "--root", str(root), "--checkpoint-dir", str(ckpt), *extra]
    proc = subprocess.run(cmd, capture_output=True, text=True, cwd=str(root))
    if proc.returncode != expect:
        raise AssertionError(f"finalizer exit {proc.returncode} (expected {expect})\n{proc.stdout[-3000:]}\n{proc.stderr[-3000:]}")
    return proc


def _style(cell) -> tuple:
    f, fill, al, pr = cell.font, cell.fill, cell.alignment, cell.protection
    return (bool(f.b), str(fill.fill_type), str(fill.fgColor.rgb) if fill.fgColor is not None else None,
            bool(al.wrap_text), str(al.vertical), bool(pr.locked), cell.number_format)


def xlsx_signature(path: Path) -> str:
    """Everything a reader or the apply step sees in a workbook (not the file's zip timestamps)."""
    wb = openpyxl.load_workbook(path)
    sig = {"sheets": wb.sheetnames}
    for ws in wb.worksheets:
        sig[ws.title] = {
            "state": ws.sheet_state, "freeze": ws.freeze_panes, "filter": ws.auto_filter.ref,
            "protected": bool(ws.protection.sheet), "password": ws.protection.password,
            "widths": {k: v.width for k, v in sorted(ws.column_dimensions.items())},
            "validations": sorted((str(dv.sqref), dv.formula1, bool(dv.showErrorMessage), bool(dv.allow_blank))
                                  for dv in ws.data_validations.dataValidation),
            "cells": [[(c.value, _style(c)) for c in row] for row in ws.iter_rows()],
        }
    return hashlib.sha256(json.dumps(sig, default=str, ensure_ascii=False).encode("utf-8")).hexdigest()


def tree(out: Path) -> dict[str, str]:
    result = {}
    for p in sorted(out.rglob("*")):
        if p.is_file():
            data = xlsx_signature(p) if p.suffix == ".xlsx" else hashlib.sha256(p.read_bytes()).hexdigest()
            result[str(p.relative_to(out)).replace("\\", "/")] = data
    return result


def test_identical_to_builder(tmp: Path) -> None:
    root = make_handoff(tmp)
    ckpt = tmp / "drive_run" / "checkpoint"
    run_builder(root, ckpt)
    ref_dir = root / "builder_reference"
    (root / "03_semantic_candidates").rename(ref_dir)
    sys.path.insert(0, str(root))
    import COLAB_RUN_SEMANTIC_V4 as colab_run  # what COLAB_RUN adds after the builder
    from types import SimpleNamespace
    ref_manifest = colab_run.write_score_matrix_manifest(ref_dir / "phase2_semantic_score_matrix.jsonl", tmp / "ref_manifest.json",
                                                         SimpleNamespace(checkpoint_dir=str(ckpt)), returned=False)
    ref = tree(ref_dir)

    ret = tmp / "RETURN_FROM_COLAB"
    status = tmp / "drive_run" / "STATUS.txt"
    proc = run_finalizer(root, ckpt, "--return-dir", str(ret), "--status-text", str(status))
    out = root / "03_semantic_candidates"
    got = tree(out)
    manifest = json.loads((out / "phase2_semantic_score_matrix_MANIFEST.json").read_text(encoding="utf-8"))
    del got["phase2_semantic_score_matrix_MANIFEST.json"]
    diff = sorted(k for k in set(ref) | set(got) if ref.get(k) != got.get(k))
    assert not diff, f"finalizer output differs from the builder's finalization: {diff}"
    for key in ("bytes", "sha256", "rows", "returned", "checkpoint_dir", "file", "schema", "note"):
        assert manifest[key] == ref_manifest[key], (key, manifest[key], ref_manifest[key])
    assert manifest["kept_in_colab"] == str(out / "phase2_semantic_score_matrix.jsonl")  # where COLAB_RUN keeps it
    assert manifest["rows"] == 14 and manifest["returned"] is False
    TESTS.append("outputs_identical_to_builder_finalization")

    names = sorted(p.name for p in ret.iterdir())
    expected = sorted(["phase2_semantic_candidates.jsonl", "phase2_semantic_candidates_flat.xlsx", "phase2_semantic_candidates_report.xlsx",
                       "phase2_semantic_candidates_review.xlsx", "phase2_semantic_candidates_review_REVIEW_GUIDE.md",
                       "phase2_semantic_candidates_validation_summary.json", "phase2_semantic_score_matrix_MANIFEST.json"])
    assert names == expected, names
    for name in names:
        src = next(out.rglob(name))
        assert src.read_bytes() == (ret / name).read_bytes(), name
    assert "fertig" in status.read_text(encoding="utf-8") and not (ckpt / "RUNNING.json").exists()
    assert '"source_content_sha256"' in proc.stdout
    TESTS.append("seven_return_files_and_status")

    # The review workbook passes the host's apply step against the returned candidates (stale-hash check).
    import slr_apply_review
    from openpyxl import load_workbook
    rows = slr_apply_review.read_jsonl(ret / "phase2_semantic_candidates.jsonl")
    wb = load_workbook(ret / "phase2_semantic_candidates_review.xlsx", data_only=True)
    meta = slr_apply_review._metadata(wb)
    assert meta["source_content_sha256"] == slr_apply_review.canonical_rows_hash(rows), "review hash must match the returned JSONL"
    TESTS.append("review_hash_matches_returned_candidates")

    # Running it again gives the same result (a disconnect during finalization costs only time).
    run_finalizer(root, ckpt, "--return-dir", str(ret))
    again = tree(out)
    del again["phase2_semantic_score_matrix_MANIFEST.json"]
    assert again == ref
    TESTS.append("repeatable")

    # The productive gate: a CPU checkpoint is refused by the shipped tool.
    proc = run_finalizer(root, ckpt, "--check-only", any_backend=False, expect=2)
    assert "nicht aus dem produktiven GPU-Lauf" in proc.stdout, proc.stdout
    TESTS.append("refuses_non_productive_checkpoint")


def test_refusals(tmp: Path) -> None:
    root = make_handoff(tmp, count=6)
    ckpt = tmp / "ck"
    run_builder(root, ckpt)
    shutil.rmtree(root / "03_semantic_candidates")

    proc = run_finalizer(root, ckpt, "--check-only")
    assert "Alle 6 Papers liegen im Checkpoint" in proc.stdout and "nichts geschrieben" in proc.stdout
    assert not (root / "03_semantic_candidates").exists()
    TESTS.append("check_only_writes_nothing")

    # other settings: a changed config is not this run
    cfg = root / "semantic_retrieval_config_v4.json"
    original = cfg.read_bytes()
    cfg.write_bytes(original + b"\n")
    proc = run_finalizer(root, ckpt, expect=2)
    assert "retrieval_config_sha256" in proc.stdout and not (root / "03_semantic_candidates").exists(), proc.stdout
    cfg.write_bytes(original)
    TESTS.append("refuses_other_config")

    # a different builder file is a different run
    builder = root / "phase2_build_semantic_windows.py"
    code = builder.read_bytes()
    builder.write_bytes(code + b"\n# changed\n")
    proc = run_finalizer(root, ckpt, expect=2)
    assert "builder_sha256" in proc.stdout, proc.stdout
    builder.write_bytes(code)
    TESTS.append("refuses_other_builder")

    # an incomplete checkpoint stops before anything is written
    files = sorted((ckpt / "records").glob("*/*.json.gz"))
    hidden = files[2].with_name("moved.bak")
    files[2].rename(hidden)
    proc = run_finalizer(root, ckpt, expect=2)
    assert "1 von 6 Papers fehlen" in proc.stdout and "2:R002" in proc.stdout, proc.stdout
    assert not (root / "03_semantic_candidates").exists()
    hidden.rename(files[2])
    TESTS.append("refuses_incomplete_checkpoint")

    # a checkpoint in use by a live builder on this machine (e.g. cell 5 still running) is refused
    import socket
    holder = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", "phase2_build_semantic_windows"])
    try:
        (ckpt / "RUNNING.json").write_text(json.dumps({"host": socket.gethostname(), "pid": holder.pid,
                                                       "updated_at": __import__("time").time()}), encoding="utf-8")
        proc = run_finalizer(root, ckpt, expect=2)
        assert "Another run is using checkpoint" in proc.stdout, proc.stdout
    finally:
        holder.kill()
        holder.wait()
        (ckpt / "RUNNING.json").unlink(missing_ok=True)
    TESTS.append("refuses_checkpoint_in_use")

    # an unreadable record file is set aside and named; nothing is recomputed here
    target = files[4]
    good = target.read_bytes()
    target.write_bytes(b"not gzip")
    proc = run_finalizer(root, ckpt, expect=2)
    assert "unlesbar" in proc.stdout and "R004" in proc.stdout, proc.stdout
    target.write_bytes(good)
    for p in target.parent.glob(target.name + ".corrupt-*"):
        p.unlink()
    TESTS.append("refuses_unreadable_record")


def _peak_rss_mb(proc_stdout: str) -> float:
    peaks = [float(x.split("Spitze ")[1].split(" GB")[0]) for x in proc_stdout.splitlines() if "Spitze " in x]
    return max(peaks) * 1024


def test_memory_stays_flat(tmp: Path) -> None:
    """Checkpoint records of ~0.7 MB each (full run: ~0.5 MB output + ~3 MB matrix): 40 vs 200 records."""
    import gzip
    peaks = {}
    for count in (40, 200):
        work = tmp / f"m{count}"
        root = make_handoff(work, count=count)
        ckpt = work / "ck"
        run_builder(root, ckpt)
        shutil.rmtree(root / "03_semantic_candidates")
        for f in (ckpt / "records").glob("*/*.json.gz"):
            payload = json.loads(gzip.decompress(f.read_bytes()))
            for w in payload["output"]["windows"]:
                # the full run's bulk: per-query score breakdowns (83 % of the candidate bytes)
                w["score_breakdown"] = {**(w.get("score_breakdown") or {}), **{f"q{i:04d}": {"lexical": i / 7, "dense": i / 9, "rerank": i / 11} for i in range(150)}}
            payload["matrix"]["chunks"] = payload["matrix"]["chunks"] * 4
            f.write_bytes(gzip.compress(json.dumps(payload, ensure_ascii=False).encode("utf-8"), mtime=0))
        proc = run_finalizer(root, ckpt)
        size = (root / "03_semantic_candidates" / "phase2_semantic_candidates.jsonl").stat().st_size / 1e6
        peaks[count] = (_peak_rss_mb(proc.stdout), size)
    (p40, s40), (p200, s200) = peaks[40], peaks[200]
    growth = p200 - p40
    # holding the outputs would add at least ~2.4x the added JSONL bytes (in-memory factor measured on S500)
    assert growth < 0.5 * (s200 - s40) * 2.4, f"memory grows with the records: {peaks}"
    TESTS.append(f"memory_flat (40 rec: {p40:.0f} MB, 200 rec: {p200:.0f} MB; candidates {s40:.0f} -> {s200:.0f} MB)")


def main() -> None:
    with tempfile.TemporaryDirectory() as raw_td:
        # Windows hands out TEMP as an 8.3 short path (C:\Users\MATHIS~1.MUE\...); the finalizer resolves its root
        # to the long form, the builder stores the config path as given, so the fingerprints differed (host
        # 28.11.2026). The test works in the resolved path, as Colab does (/content, no short names).
        td = Path(raw_td).resolve()
        test_identical_to_builder(td / "a")
        test_refusals(td / "b")
        if os.name != "nt":
            test_memory_stays_flat(td / "c")
    print(json.dumps({"status": "pass", "tests": TESTS}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
