#!/usr/bin/env python3
"""Self-test for live progress and checkpoint/resume in phase2_build_semantic_windows.py.

Runs the builder on synthetic records with the CPU backend (local_tfidf) and
checks that progress tracking and checkpointing never change any output:

* plain run == checkpointed run == run killed mid-way and resumed
* stop file and time budget pause cleanly (exit 75) and resume to the same result
* a checkpoint from different settings is refused; --reset-checkpoint sets it aside
* an unreadable record file is recomputed; a second concurrent run is refused
* GPU speed-ups: query embeddings are computed once per run, and --rerank-calls
  per_record scores the same pairs in one call (checked with deterministic
  stand-in models whose scores do not depend on batching)
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import openpyxl

ROOT = Path(__file__).resolve().parent
BUILDER = ROOT / "phase2_build_semantic_windows.py"
sys.path.insert(0, str(ROOT))
from pipeline_fulltext_indexed_selftest import make_record  # noqa: E402

EXIT_PAUSED = 75
TESTS: list[str] = []


def write_input(path: Path, count: int = 14) -> None:
    rows = []
    for n in range(count):
        rec = make_record(8 + (n * 5) % 23)
        rec["record_id"] = f"R{n:03d}"
        rec["title"] = f"Synthetic paper {n}"
        rec["stats"]["record_id"] = rec["record_id"]
        rows.append(rec)
    skipped = dict(rows[0], record_id="SKIP", pipeline_continue=False)
    rows.insert(3, skipped)
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")


def builder_cmd(tmp: Path, out: str, *extra: str) -> list[str]:
    return [
        sys.executable, str(BUILDER),
        "--fulltext-chunks-jsonl", str(tmp / "input.jsonl"),
        "--retrieval-config", str(tmp / "config.json"),
        "--backend", "local_tfidf", "--allow-dependency-fallback",
        "--output-dir", str(tmp / out), *extra,
    ]


def run(cmd: list[str], expect: int = 0) -> subprocess.CompletedProcess:
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != expect:
        raise AssertionError(f"exit {proc.returncode} (expected {expect}) for {' '.join(cmd)}\n{proc.stdout[-3000:]}\n{proc.stderr[-3000:]}")
    return proc


def _out_spellings(out: Path) -> list[str]:
    """Every way the output folder can appear in a file: as given, resolved (Windows: the 8.3 short name in TEMP,
    e.g. MATHIS~1.MUE, becomes the long name), with forward slashes, and JSON-escaped (backslashes doubled).
    Host run 10.11.2026: only str(out) was replaced, so the Windows outputs differed."""
    forms = set()
    for p in {str(out), str(out.resolve())}:
        for v in (p, p.replace("\\", "/")):
            forms.update({v, json.dumps(v)[1:-1]})
    return sorted(forms, key=len, reverse=True)


def _norm(text: str, forms: list[str]) -> str:
    for f in forms:
        text = text.replace(f, "<OUT>")
    return text


def fingerprint_dir(out: Path) -> dict[str, str]:
    """Content of every output; the output folder's own path is normalised."""
    forms = _out_spellings(out)
    result = {}
    for p in sorted(out.rglob("*")):
        if not p.is_file():
            continue
        rel = str(p.relative_to(out))
        if p.suffix == ".xlsx":
            wb = openpyxl.load_workbook(p, read_only=True)
            rows = [[_norm(c, forms) if isinstance(c, str) else c for c in row]
                    for ws in wb.worksheets for row in ws.iter_rows(values_only=True)]
            wb.close()
            data = json.dumps(rows, default=str).encode("utf-8")
        else:
            data = _norm(p.read_text(encoding="utf-8"), forms).encode("utf-8")
        result[rel] = hashlib.sha256(data).hexdigest()
    return result


def assert_same(reference: dict[str, str], tmp: Path, out: str, name: str) -> None:
    got = fingerprint_dir(tmp / out)
    if got != reference:
        diff = sorted(k for k in set(got) | set(reference) if got.get(k) != reference.get(k))
        raise AssertionError(f"{name}: outputs differ from the plain run: {diff}")
    TESTS.append(name)


def record_files(ckpt: Path) -> list[Path]:
    return sorted((ckpt / "records").glob("*/*.json.gz"))


def test_query_cache_and_rerank_calls() -> None:
    import math
    from types import SimpleNamespace

    import numpy as np
    import phase2_build_semantic_windows as builder

    def vec(text: str) -> list[float]:
        raw = [b / 255.0 - 0.5 for b in hashlib.sha256(text.encode("utf-8")).digest()[:16]]
        norm = math.sqrt(sum(x * x for x in raw)) or 1.0
        return [x / norm for x in raw]

    cfg_path = ROOT / "semantic_retrieval_config_v4.json"
    cfg = builder.load_config(cfg_path)
    query_texts = {q["text"] for fam in cfg["query_families"].values() for q in fam["queries"]}

    class FakeEmbedder:
        query_encodes = 0

        def encode(self, texts, normalize_embeddings=True, batch_size=32, show_progress_bar=False):
            if texts and set(texts) <= query_texts:
                FakeEmbedder.query_encodes += 1
            return np.array([vec(t) for t in texts])

    class FakeCrossEncoder:
        calls = 0

        def predict(self, pairs, batch_size=16):
            FakeCrossEncoder.calls += 1
            return [int(hashlib.sha256((q + "|" + d).encode("utf-8")).hexdigest()[:6], 16) / 2**24 * 8 - 4 for q, d in pairs]

    # The builder imports sentence_transformers before using its model cache; a stand-in
    # module keeps this test free of the real package and of model downloads.
    import types
    if "sentence_transformers" not in sys.modules:
        stub = types.ModuleType("sentence_transformers")
        stub.SentenceTransformer = stub.CrossEncoder = object
        sys.modules["sentence_transformers"] = stub
    builder.MODEL_CACHE["fake-embed"] = FakeEmbedder()
    builder.RERANKER_CACHE["fake-rerank"] = FakeCrossEncoder()
    families = len(cfg["query_profiles"]["phase2"])
    records = []
    for n, pages in enumerate([9, 17, 26]):
        rec = make_record(pages)
        rec["record_id"] = f"Q{n}"
        records.append(rec)

    def run(mode: str) -> tuple[list[str], int, int]:
        builder.QUERY_EMBEDDING_CACHE.clear()
        FakeEmbedder.query_encodes = 0
        FakeCrossEncoder.calls = 0
        args = SimpleNamespace(query_profile="phase2", backend="hybrid_rerank", embedding_model="fake-embed",
                               reranker_model="fake-rerank", encode_batch_size=16, rerank_batch_size=8, rerank_calls=mode,
                               allow_dependency_fallback=False, raw_top_k=80, rerank_top_k=12,
                               max_candidates_per_record=120, retrieval_config=str(cfg_path))
        dumps = []
        for rec in records:
            output, matrix = builder.compute_record(rec, args, cfg)
            dumps.append(json.dumps([output, matrix], sort_keys=True))
        return dumps, FakeEmbedder.query_encodes, FakeCrossEncoder.calls

    per_family, q_family, calls_family = run("per_family")
    per_record, q_record, calls_record = run("per_record")
    assert per_family == per_record, "per_record must score exactly the same pairs as per_family"
    assert q_family == families and q_record == families, (q_family, q_record, families)
    assert calls_family == families * len(records) and calls_record == len(records), (calls_family, calls_record)
    TESTS.append("query_embeddings_once_per_run")
    TESTS.append("rerank_per_record_same_pairs")


def test_pid_check_never_signals_on_windows() -> None:
    """Host selftest 10.11.2026: on Windows os.kill(pid, 0) is TerminateProcess - the lock check of a resumed run
    would have ended the process it asked about. On Windows the builder asks OpenProcess/GetExitCodeProcess."""
    import types
    import phase2_build_semantic_windows as sbw

    def no_signal(*_a, **_k):
        raise AssertionError("os.kill must not be called on Windows")
    saved_os, saved_win = sbw.os, sbw._win_process_alive
    try:
        sbw.os = types.SimpleNamespace(name="nt", kill=no_signal)
        asked = []
        sbw._win_process_alive = lambda pid: asked.append(pid) or pid == 4242
        assert sbw._pid_alive(4242) is True and sbw._pid_alive(4243) is False and asked == [4242, 4243]
        assert sbw._pid_alive(0) is False
    finally:
        sbw.os, sbw._win_process_alive = saved_os, saved_win
    if os.name != "nt":
        assert sbw._pid_alive(2 ** 22 + 12345) is False, "a pid that does not exist is not alive"
    TESTS.append("pid_check_without_signal_on_windows")


def _read_status(path: Path) -> dict | None:
    """Read the live status file while the builder is running (17.11.2026, S500 host: PermissionError). On Windows a
    file that os.replace is swapping in can be refused for a moment; that is a poll miss, not a failure."""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, PermissionError, json.JSONDecodeError):
        return None


def main() -> None:
    test_pid_check_never_signals_on_windows()
    test_query_cache_and_rerank_calls()
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        write_input(tmp / "input.jsonl")
        (tmp / "config.json").write_bytes((ROOT / "semantic_retrieval_config_v4.json").read_bytes())

        run(builder_cmd(tmp, "plain"))
        reference = fingerprint_dir(tmp / "plain")

        # 1. Status and checkpoint enabled, uninterrupted.
        status = tmp / "status.json"
        text = tmp / "STATUS.txt"
        run(builder_cmd(tmp, "ckpt", "--checkpoint-dir", str(tmp / "c1"), "--status-json", str(status), "--status-text", str(text)))
        assert_same(reference, tmp, "ckpt", "checkpoint_run_identical")
        snap = json.loads(status.read_text(encoding="utf-8"))
        assert snap["state"] == "completed" and snap["done"] == snap["total"] == 14, snap
        assert snap["step_seconds"].get("lexical", 0) > 0 and "select_candidates" in snap["step_seconds"], snap
        assert "14 von 14 Papers" in text.read_text(encoding="utf-8")
        assert len(record_files(tmp / "c1")) == 14 and not (tmp / "c1" / "RUNNING.json").exists()
        TESTS.append("status_files_written")

        # 2. Killed with SIGKILL mid-run, then resumed.
        proc = subprocess.Popen(builder_cmd(tmp, "killed", "--checkpoint-dir", str(tmp / "c2"), "--status-json", str(tmp / "s2.json")),
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deadline = time.time() + 120
        while len(record_files(tmp / "c2")) < 4 and proc.poll() is None and time.time() < deadline:
            time.sleep(0.02)
        if proc.poll() is None:
            proc.kill()  # SIGKILL on POSIX, TerminateProcess on Windows (signal.SIGKILL does not exist there)
        proc.wait()
        partial = len(record_files(tmp / "c2"))
        assert 0 < partial < 14, f"kill test needs a partial checkpoint, got {partial}"
        # The killed run left its lock behind; its pid is dead, so the next run takes over.
        resumed = run(builder_cmd(tmp, "killed", "--checkpoint-dir", str(tmp / "c2")))
        assert f"resume: {partial}/14" in resumed.stdout, resumed.stdout[-500:]
        assert_same(reference, tmp, "killed", "sigkill_resume_identical")

        # 3. Stop file: pause after the current record, then resume.
        stop = tmp / "STOP"
        cmd = builder_cmd(tmp, "stopped", "--checkpoint-dir", str(tmp / "c3"), "--stop-file", str(stop), "--status-json", str(tmp / "s3.json"))
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        deadline = time.time() + 120
        while (_read_status(tmp / "s3.json") or {}).get("state") != "running":
            if proc.poll() is not None or time.time() > deadline:
                proc.kill()
                raise AssertionError("stop-file test: the builder never reported state=running: " + (proc.communicate()[0] or "")[-2000:])
            time.sleep(0.01)
        stop.write_text("stop", encoding="utf-8")
        output, _ = proc.communicate(timeout=120)
        assert proc.returncode == EXIT_PAUSED, output[-2000:]
        snap = json.loads((tmp / "s3.json").read_text(encoding="utf-8"))
        assert snap["state"] == "paused" and "Stop-Datei" in (snap["message"] or ""), snap
        assert 0 < snap["done"] < 14 and not stop.exists(), snap
        assert not (tmp / "stopped" / "phase2_semantic_candidates.jsonl").exists(), "a paused run must not write final outputs"
        run(builder_cmd(tmp, "stopped", "--checkpoint-dir", str(tmp / "c3"), "--stop-file", str(stop)))
        assert_same(reference, tmp, "stopped", "stop_file_pause_resume_identical")

        # 4. Time budget: a tiny budget pauses after every record until done.
        cmd = builder_cmd(tmp, "budget", "--checkpoint-dir", str(tmp / "c4"), "--time-budget-hours", "0.0000001")
        sessions = 0
        while True:
            proc = subprocess.run(cmd, capture_output=True, text=True)
            sessions += 1
            if proc.returncode == 0:
                break
            assert proc.returncode == EXIT_PAUSED and "PAUSED" in proc.stdout, proc.stdout[-1000:] + proc.stderr[-1000:]
            assert sessions < 30
        assert sessions == 14, sessions
        assert_same(reference, tmp, "budget", "time_budget_sessions_identical")

        # 5. Changed settings are refused; reset sets the old checkpoint aside.
        bad = run(builder_cmd(tmp, "other", "--checkpoint-dir", str(tmp / "c1"), "--max-candidates-per-record", "40"), expect=1)
        assert "does not match this run" in bad.stderr and "max_candidates_per_record" in bad.stderr, bad.stderr[-800:]
        run(builder_cmd(tmp, "other", "--checkpoint-dir", str(tmp / "c1"), "--max-candidates-per-record", "40", "--reset-checkpoint"))
        assert list(tmp.glob("c1.replaced-*")), "old checkpoint must be renamed, not deleted"
        TESTS.append("fingerprint_mismatch_refused_and_reset")

        # 6. An unreadable record file is set aside and recomputed.
        victim = record_files(tmp / "c2")[5]
        victim.write_bytes(b"not gzip")
        run(builder_cmd(tmp, "repaired", "--checkpoint-dir", str(tmp / "c2")))
        assert list(victim.parent.glob(victim.name + ".corrupt-*"))
        assert_same(reference, tmp, "repaired", "corrupt_record_recomputed_identical")

        # 7. A live run holds the lock; a second run on the same checkpoint is refused.
        lock = tmp / "c2" / "RUNNING.json"
        holder = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", "phase2_build_semantic_windows"])
        try:
            import socket
            lock.write_text(json.dumps({"host": socket.gethostname(), "pid": holder.pid, "updated_at": time.time()}), encoding="utf-8")
            busy = run(builder_cmd(tmp, "locked", "--checkpoint-dir", str(tmp / "c2")), expect=1)
            assert "Another run is using checkpoint" in busy.stderr, busy.stderr[-800:]
            lock.write_text(json.dumps({"host": "other-machine", "pid": 1, "updated_at": time.time() - 3600}), encoding="utf-8")
            run(builder_cmd(tmp, "locked", "--checkpoint-dir", str(tmp / "c2")))
        finally:
            holder.kill()
            holder.wait()
        TESTS.append("concurrent_run_lock")

        # 8. Pause options without a checkpoint are rejected up front.
        run(builder_cmd(tmp, "x", "--stop-file", str(stop)), expect=2)
        TESTS.append("pause_requires_checkpoint")

    print(json.dumps({"status": "PASS", "tests": TESTS}, indent=2))


if __name__ == "__main__":
    main()
