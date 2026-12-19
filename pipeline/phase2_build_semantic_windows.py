#!/usr/bin/env python3
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import math
import os
import re
import socket
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from slr_review import write_review_bundle
from slr_validate import write_validation_artifacts
from slr_core import load_jsonl, save_jsonl, write_xlsx

MODEL_CACHE: dict[str, Any] = {}
RERANKER_CACHE: dict[str, Any] = {}
# Query embeddings are the same for every record: computed once per run with the
# same inputs and batch size as before, so the vectors (and results) are unchanged.
QUERY_EMBEDDING_CACHE: dict[tuple[Any, ...], Any] = {}


# ---------------------------------------------------------------------------
# Live progress and per-record checkpoints for long GPU runs (Google Colab).
#
# Both are opt-in (--status-json/--status-text and --checkpoint-dir). They only
# observe and persist finished records; scoring, selection and the content of
# every output file are unchanged. Without these options the builder behaves
# exactly as before.
# ---------------------------------------------------------------------------
EXIT_PAUSED = 75  # EX_TEMPFAIL: stopped cleanly after a record; start again to resume
STATUS_SCHEMA = "ctipedia_semantic_status_v1"
CHECKPOINT_FORMAT = "ctipedia_semantic_checkpoint_v1"
CHECKPOINT_LOCK_NAME = "RUNNING.json"
CHECKPOINT_LOCK_STALE_SECONDS = 300

STEP_LABELS_DE = {
    "load_input": "Eingabe lesen",
    "loading_models": "Modelle laden (beim ersten Start mit Download)",
    "lexical": "Lexikalische Bewertung",
    "embed_chunks": "Abschnitte einbetten",
    "embed_queries": "Suchanfragen einbetten (nur beim ersten Paper)",
    "dense_scores": "Dense-Scores berechnen",
    "combine_scores": "Scores kombinieren",
    "rerank": "Reranking",
    "select_candidates": "Kandidaten auswählen",
    "load_checkpoint": "Zwischenstände zusammenführen",
    "write_outputs": "Ergebnisdateien schreiben",
}
STATE_LABELS_DE = {
    "starting": "startet",
    "preparing": "bereitet vor",
    "loading_models": "lädt Modelle",
    "running": "läuft",
    "finalizing": "schreibt Ergebnisse",
    "completed": "Builder fertig, Ergebnisprüfung folgt",
    "done": "fertig",
    "paused": "angehalten (Fortsetzen möglich)",
    "failed": "Fehler",
}


def _atomic_write_bytes(path: Path, data: bytes, *, fsync: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    with tmp.open("wb") as fh:
        fh.write(data)
        if fsync:
            fh.flush()
            os.fsync(fh.fileno())
    os.replace(tmp, path)


def _format_duration(seconds: float | None) -> str:
    if seconds is None:
        return "–"
    seconds = max(0, int(round(seconds)))
    if seconds < 60:
        return f"{seconds} s"
    if seconds < 3600:
        return f"{seconds // 60} min"
    return f"{seconds // 3600}:{(seconds % 3600) // 60:02d} h"


class RunProgress:
    """Thread-safe progress tracker that writes a small status file.

    The JSON file is meant for a live display (written on changes, at most once
    per second, plus a heartbeat every few seconds). The optional text file is a
    human-readable summary, refreshed about once a minute, which can live on
    Google Drive so a run can be checked from a phone.
    """

    def __init__(self, status_json: str | None, status_text: str | None, *, timezone_name: str = "UTC",
                 heartbeat_seconds: float = 5.0, text_interval_seconds: float = 60.0) -> None:
        self.status_json = Path(status_json) if status_json else None
        self.status_text = Path(status_text) if status_text else None
        self.heartbeat_seconds = heartbeat_seconds
        self.text_interval_seconds = text_interval_seconds
        self._tz = timezone.utc
        self._tz_name = "UTC"
        try:
            from zoneinfo import ZoneInfo
            self._tz = ZoneInfo(timezone_name)
            self._tz_name = timezone_name
        except Exception:
            pass
        self._lock = threading.RLock()
        self._started = time.time()
        self._last_json = 0.0
        self._last_text = 0.0
        self._write_error_reported = False
        self.state = "starting"
        self.message: str | None = None
        self.total = 0
        self.done_before_session = 0
        self.done_session = 0
        self.current: dict[str, Any] | None = None
        self.step_name: str | None = None
        self.step_detail: str | None = None
        self._step_started: float | None = None
        self.step_seconds: dict[str, float] = {}
        self._duration_sum = 0.0
        self._recent: deque[float] = deque(maxlen=20)
        self.last_record: dict[str, Any] | None = None
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._heartbeat, name="semantic-progress", daemon=True)
        self._thread.start()
        self.write(force=True)

    # -- state changes -----------------------------------------------------
    def set_totals(self, total: int, done_before_session: int) -> None:
        with self._lock:
            self.total = int(total)
            self.done_before_session = int(done_before_session)
        self.write(force=True, force_text=True)

    def set_state(self, state: str, step: str | None = None, detail: str | None = None, message: str | None = None) -> None:
        with self._lock:
            now = time.time()
            self._close_step(now)
            state_changed = state != self.state
            self.state = state
            self.message = message
            self.step_name = step
            self.step_detail = detail
            self._step_started = now if step else None
        self.write(force=True, force_text=state_changed)

    def begin_record(self, position: int, record: dict[str, Any]) -> None:
        with self._lock:
            now = time.time()
            self._close_step(now)
            state_changed = self.state != "running"
            self.state = "running"
            self.message = None
            self.current = {
                "position": int(position),
                "record_id": record.get("record_id"),
                "title": record.get("title"),
                "chunks": len(record.get("chunks") or []),
                "started_at": now,
            }
            self.step_name = None
            self.step_detail = None
            self._step_started = None
        self.write(force=True, force_text=state_changed)

    def step(self, name: str, detail: str | None = None) -> None:
        with self._lock:
            now = time.time()
            if name != self.step_name:
                self._close_step(now)
                self._step_started = now
            self.step_name = name
            self.step_detail = detail
        self.write()

    def end_record(self) -> None:
        with self._lock:
            now = time.time()
            self._close_step(now)
            if self.current:
                seconds = now - float(self.current["started_at"])
                self._duration_sum += seconds
                self._recent.append(seconds)
                self.last_record = {
                    "position": self.current["position"], "record_id": self.current["record_id"],
                    "title": self.current.get("title"), "seconds": round(seconds, 2),
                }
            self.done_session += 1
            self.current = None
            self.step_name = None
            self.step_detail = None
        self.write(force=True)

    def close(self, state: str, message: str | None = None) -> None:
        with self._lock:
            self._close_step(time.time())
            self.state = state
            self.message = message
            self.current = None
            self.step_name = None
            self.step_detail = None
        self._stop.set()
        self.write(force=True, force_text=True)

    # -- internals ---------------------------------------------------------
    def _close_step(self, now: float) -> None:
        if self.step_name and self._step_started is not None:
            self.step_seconds[self.step_name] = self.step_seconds.get(self.step_name, 0.0) + max(0.0, now - self._step_started)
        self._step_started = None

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            now = time.time()
            done = self.done_before_session + self.done_session
            remaining = max(0, self.total - done)
            mean = self._duration_sum / self.done_session if self.done_session else None
            recent = sum(self._recent) / len(self._recent) if self._recent else None
            current = None
            current_elapsed = 0.0
            if self.current:
                current_elapsed = now - float(self.current["started_at"])
                current = {k: v for k, v in self.current.items() if k != "started_at"}
                current["elapsed_seconds"] = round(current_elapsed, 1)
            step_seconds = dict(self.step_seconds)
            if self.step_name and self._step_started is not None:
                step_seconds[self.step_name] = step_seconds.get(self.step_name, 0.0) + max(0.0, now - self._step_started)
            eta = None
            if mean is not None and self.state in {"running", "loading_models", "starting", "preparing"}:
                eta = max(0.0, remaining * mean - min(current_elapsed, mean))
            return {
                "schema": STATUS_SCHEMA,
                "state": self.state,
                "message": self.message,
                "pid": os.getpid(),
                "host": socket.gethostname(),
                "started_at": self._started,
                "updated_at": now,
                "total": self.total,
                "done": done,
                "done_session": self.done_session,
                "done_before_session": self.done_before_session,
                "percent": round(100.0 * done / self.total, 2) if self.total else 0.0,
                "current": current,
                "step": self.step_name,
                "step_label": STEP_LABELS_DE.get(self.step_name or "", self.step_name),
                "step_detail": self.step_detail,
                "seconds_per_record_mean": round(mean, 2) if mean is not None else None,
                "seconds_per_record_recent": round(recent, 2) if recent is not None else None,
                "eta_seconds": round(eta, 1) if eta is not None else None,
                "session_elapsed_seconds": round(now - self._started, 1),
                "step_seconds": {k: round(v, 2) for k, v in step_seconds.items()},
                "last_record": self.last_record,
            }

    def render_text(self, snap: dict[str, Any]) -> str:
        stamp = datetime.fromtimestamp(snap["updated_at"], self._tz).strftime("%Y-%m-%d %H:%M:%S")
        lines = [
            "CTIpedia Semantic Retrieval – Status",
            f"Stand: {stamp} ({self._tz_name})",
            "Liegt dieser Zeitpunkt deutlich länger als ein paar Minuten zurück, läuft der Lauf nicht mehr.",
            "",
            f"Status: {STATE_LABELS_DE.get(snap['state'], snap['state'])}",
            (f"Fortschritt: {snap['done']} von {snap['total']} Papers fertig ({snap['percent']:.1f} %)"
             if snap["total"] else "Fortschritt: wird ermittelt"),
            f"Davon in dieser Sitzung: {snap['done_session']}",
        ]
        cur = snap.get("current")
        if cur:
            lines.append(f"Aktuell: Paper {cur['position']} – {cur.get('record_id')} – {cur.get('title') or ''}".rstrip(" –"))
        if snap.get("step"):
            detail = f" ({snap['step_detail']})" if snap.get("step_detail") else ""
            lines.append(f"Schritt: {snap.get('step_label')}{detail}")
        if snap.get("seconds_per_record_mean") is not None:
            lines.append(f"Tempo: {snap['seconds_per_record_mean']:.0f} s pro Paper (letzte 20: {snap['seconds_per_record_recent']:.0f} s)")
        if snap.get("eta_seconds") is not None:
            lines.append(f"Restzeit: ca. {_format_duration(snap['eta_seconds'])}")
        lines.append(f"Laufzeit dieser Sitzung: {_format_duration(snap['session_elapsed_seconds'])}")
        if snap.get("message"):
            lines += ["", f"Hinweis: {snap['message']}"]
        return "\n".join(lines) + "\n"

    def write(self, force: bool = False, force_text: bool = False) -> None:
        now = time.time()
        write_json = self.status_json is not None and (force or now - self._last_json >= 1.0)
        write_text = self.status_text is not None and (force_text or self._last_text == 0.0 or now - self._last_text >= self.text_interval_seconds)
        if not (write_json or write_text):
            return
        snap = self.snapshot()
        try:
            if write_json:
                self._last_json = now
                _atomic_write_bytes(self.status_json, json.dumps(snap, ensure_ascii=False, indent=1).encode("utf-8"))
            if write_text:
                self._last_text = now
                _atomic_write_bytes(self.status_text, self.render_text(snap).encode("utf-8"))
        except OSError as exc:  # a status hiccup (e.g. Drive) must never stop the run
            if not self._write_error_reported:
                print(f"[semantic] warning: could not write status file: {exc}", flush=True)
                self._write_error_reported = True

    def _heartbeat(self) -> None:
        while not self._stop.wait(self.heartbeat_seconds):
            self.write(force=True)


PROGRESS: RunProgress | None = None


def _progress_step(name: str, detail: str | None = None) -> None:
    if PROGRESS is not None:
        PROGRESS.step(name, detail)


def _progress_state(state: str, step: str | None = None, detail: str | None = None, message: str | None = None) -> None:
    if PROGRESS is not None:
        PROGRESS.set_state(state, step, detail, message)


def _win_process_alive(pid: int) -> bool:
    """Windows: is the process running? Asked through OpenProcess/GetExitCodeProcess, never by a signal."""
    import ctypes
    from ctypes import wintypes
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return ctypes.get_last_error() == 5  # ERROR_ACCESS_DENIED: the process exists but belongs to someone else
    try:
        code = wintypes.DWORD()
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return True
        return code.value == 259  # STILL_ACTIVE
    finally:
        kernel32.CloseHandle(handle)


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        # os.kill(pid, 0) on Windows calls TerminateProcess: it would end the process (or a stranger that reused
        # the pid of a crashed run) instead of asking whether it lives (host selftest 10.11.2026)
        return _win_process_alive(pid)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    try:
        cmdline = Path(f"/proc/{pid}/cmdline").read_bytes()
        return b"phase2_build_semantic_windows" in cmdline
    except OSError:
        return True


class RecordCheckpoint:
    """One gzip file per finished record, written atomically.

    A record file is either complete or absent, so an interrupted run loses at
    most the record in progress. The fingerprint (input, builder, config and
    scoring arguments) must match before a checkpoint is reused, otherwise the
    run stops instead of mixing results from different settings.
    """

    def __init__(self, directory: str | Path, fingerprint: dict[str, Any], *, reset: bool = False) -> None:
        self.dir = Path(directory)
        self.records_dir = self.dir / "records"
        self.meta_path = self.dir / "checkpoint_meta.json"
        self.fingerprint = fingerprint
        self._lock_path = self.dir / CHECKPOINT_LOCK_NAME
        self._lock_owned = False
        self._lock_stop = threading.Event()
        self._lock_thread: threading.Thread | None = None
        if self.meta_path.exists():
            meta = json.loads(self.meta_path.read_text(encoding="utf-8"))
            old = meta.get("fingerprint") or {}
            if old != fingerprint:
                changed = sorted(k for k in set(old) | set(fingerprint) if old.get(k) != fingerprint.get(k))
                if not reset:
                    raise RuntimeError(
                        f"Checkpoint in {self.dir} does not match this run (changed: {', '.join(changed)}). "
                        "Use --reset-checkpoint (notebook: RESET_CHECKPOINT = True) to set it aside and start again."
                    )
                self._set_aside()
        elif reset and self.dir.exists() and any(self.dir.iterdir()):
            self._set_aside()
        if not self.meta_path.exists():
            self.dir.mkdir(parents=True, exist_ok=True)
            meta = {"format": CHECKPOINT_FORMAT, "created_at": time.time(), "fingerprint": fingerprint}
            _atomic_write_bytes(self.meta_path, json.dumps(meta, ensure_ascii=False, indent=2).encode("utf-8"), fsync=True)
        self.records_dir.mkdir(parents=True, exist_ok=True)

    def _set_aside(self) -> None:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        target = self.dir.with_name(f"{self.dir.name}.replaced-{stamp}")
        os.replace(self.dir, target)
        print(f"[semantic] previous checkpoint set aside (not deleted): {target}", flush=True)

    # -- lock against two runs writing the same checkpoint -------------------
    def acquire_lock(self) -> None:
        if self._lock_path.exists():
            try:
                info = json.loads(self._lock_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                info = {}
            age = time.time() - float(info.get("updated_at") or 0.0)
            same_host = info.get("host") == socket.gethostname()
            pid = int(info.get("pid") or 0)
            busy = (same_host and pid != os.getpid() and _pid_alive(pid)) or (not same_host and age < CHECKPOINT_LOCK_STALE_SECONDS)
            if busy:
                wait = max(0, int(CHECKPOINT_LOCK_STALE_SECONDS - age))
                raise RuntimeError(
                    f"Another run is using checkpoint {self.dir} (host {info.get('host')}, pid {pid}, last seen {int(age)} s ago). "
                    f"Let it finish or stop it first; a lock from another machine expires {CHECKPOINT_LOCK_STALE_SECONDS} s after its last update"
                    + (f" (in about {wait} s)." if not same_host else ".")
                )
        self._write_lock()
        self._lock_owned = True
        self._lock_thread = threading.Thread(target=self._refresh_lock_loop, name="semantic-checkpoint-lock", daemon=True)
        self._lock_thread.start()
        for tmp in self.records_dir.glob("*/.*.tmp"):
            try:
                tmp.unlink()
            except OSError:
                pass

    def _write_lock(self) -> None:
        info = {"host": socket.gethostname(), "pid": os.getpid(), "updated_at": time.time()}
        try:
            _atomic_write_bytes(self._lock_path, json.dumps(info).encode("utf-8"))
        except OSError as exc:
            print(f"[semantic] warning: could not refresh checkpoint lock: {exc}", flush=True)

    def _refresh_lock_loop(self) -> None:
        while not self._lock_stop.wait(60.0):
            self._write_lock()

    def release_lock(self) -> None:
        self._lock_stop.set()
        if self._lock_owned:
            try:
                info = json.loads(self._lock_path.read_text(encoding="utf-8"))
                if info.get("pid") == os.getpid() and info.get("host") == socket.gethostname():
                    self._lock_path.unlink()
            except (OSError, ValueError):
                pass
            self._lock_owned = False

    # -- records -------------------------------------------------------------
    def _path(self, index: int) -> Path:
        return self.records_dir / f"{index // 1000:03d}" / f"{index:06d}.json.gz"

    def completed_indices(self) -> set[int]:
        done: set[int] = set()
        if not self.records_dir.exists():
            return done
        for shard in os.scandir(self.records_dir):
            if not shard.is_dir():
                continue
            for entry in os.scandir(shard.path):
                name = entry.name
                if name.endswith(".json.gz") and not name.startswith("."):
                    try:
                        done.add(int(name[:-len(".json.gz")]))
                    except ValueError:
                        pass
        return done

    def save(self, index: int, record_id: Any, output: dict[str, Any], matrix: dict[str, Any]) -> None:
        payload = {"format": CHECKPOINT_FORMAT, "index": index, "record_id": record_id, "output": output, "matrix": matrix}
        data = gzip.compress(json.dumps(payload, ensure_ascii=False).encode("utf-8"), compresslevel=6, mtime=0)
        # A mounted Google Drive can drop out for a moment; retry before giving up on a long run.
        delays = [2, 10, 30, 60, 120]
        for attempt in range(len(delays) + 1):
            try:
                _atomic_write_bytes(self._path(index), data, fsync=True)
                return
            except OSError as exc:
                if attempt == len(delays):
                    raise
                print(f"[semantic] checkpoint write failed ({exc}); retrying in {delays[attempt]} s", flush=True)
                time.sleep(delays[attempt])

    def load(self, index: int, record_id: Any) -> dict[str, Any] | None:
        path = self._path(index)
        if not path.exists():
            return None
        try:
            payload = json.loads(gzip.decompress(path.read_bytes()).decode("utf-8"))
        except (OSError, EOFError, ValueError) as exc:
            target = path.with_name(f"{path.name}.corrupt-{int(time.time())}")
            os.replace(path, target)
            print(f"[semantic] unreadable checkpoint record set aside and recomputed: {target} ({exc})", flush=True)
            return None
        if payload.get("index") != index or payload.get("record_id") != record_id:
            raise RuntimeError(
                f"Checkpoint record {path} belongs to record {payload.get('record_id')!r} (index {payload.get('index')}), "
                f"expected {record_id!r} (index {index}). Use --reset-checkpoint to start again."
            )
        return payload


def checkpoint_fingerprint(source: str | Path, records: list[dict[str, Any]], args: argparse.Namespace) -> dict[str, Any]:
    ids = "\n".join(str(r.get("record_id")) for r in records)
    return {
        "format": CHECKPOINT_FORMAT,
        "input_sha256": file_sha256(source),
        "input_records": len(records),
        "record_ids_sha256": hashlib.sha256(ids.encode("utf-8")).hexdigest(),
        "builder_sha256": file_sha256(Path(__file__).resolve()),
        "retrieval_config_path": str(Path(args.retrieval_config)),
        "retrieval_config_sha256": file_sha256(args.retrieval_config),
        "query_profile": args.query_profile,
        "backend": args.backend,
        "embedding_model": args.embedding_model,
        "reranker_model": args.reranker_model,
        "raw_top_k": args.raw_top_k,
        "rerank_top_k": args.rerank_top_k,
        "max_candidates_per_record": args.max_candidates_per_record,
        "encode_batch_size": args.encode_batch_size,
        "rerank_batch_size": args.rerank_batch_size,
        "rerank_calls": getattr(args, "rerank_calls", "per_family"),
        "allow_dependency_fallback": bool(args.allow_dependency_fallback),
    }


def normalize_text(text: str | None) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def approx_tokens(text: str | None) -> int:
    return int(math.ceil(len(text or "") / 4.0))


def sigmoid(value: float) -> float:
    if value >= 0:
        z = math.exp(-value)
        return 1.0 / (1.0 + z)
    z = math.exp(value)
    return z / (1.0 + z)


def file_sha256(path: str | Path) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def query_objects(meta: dict[str, Any], family: str) -> list[dict[str, Any]]:
    """Normalize v1/v2 string queries and v3 structured query objects."""
    out: list[dict[str, Any]] = []
    qn = sn = 0
    for raw in meta.get("queries") or []:
        if isinstance(raw, dict):
            text = normalize_text(raw.get("text"))
            qtype = str(raw.get("type") or "statement")
            qid = str(raw.get("query_id") or "")
            weight = float(raw.get("weight", 1.0))
            source = str(raw.get("source") or "unspecified")
        else:
            text = normalize_text(str(raw))
            qtype = "question" if text.endswith("?") or text.lower().startswith(("how ", "where ", "what ", "does ", "is ", "which ", "who ", "why ", "when ")) else "statement"
            if qtype == "question":
                qn += 1
                qid = f"{family}_q{qn:02d}"
            else:
                sn += 1
                qid = f"{family}_s{sn:02d}"
            weight = 1.0
            source = "legacy"
        if not text:
            raise ValueError(f"Empty query text in family {family}")
        if qtype not in {"question", "statement"}:
            raise ValueError(f"Unsupported query type {qtype!r} in family {family}")
        if not qid:
            raise ValueError(f"Missing query_id in family {family}")
        if weight <= 0:
            raise ValueError(f"Query weight must be > 0: {qid}")
        out.append({"query_id": qid, "type": qtype, "text": text, "weight": weight, "source": source})
    return out


def load_config(path: str | Path) -> dict[str, Any]:
    cfg = json.loads(Path(path).read_text(encoding="utf-8"))
    if not cfg.get("query_families") or not cfg.get("query_profiles"):
        raise ValueError("Retrieval config needs query_families and query_profiles")
    weights = cfg.get("ranking") or {}
    pre = sum(float(weights.get(k, 0.0)) for k in ["lexical_weight", "dense_weight", "section_weight", "anchor_weight"])
    if abs(pre - 1.0) > 1e-6:
        raise ValueError(f"Pre-rerank weights must sum to 1.0, got {pre}")
    post = float(weights.get("base_score_weight_after_rerank", 0.0)) + float(weights.get("cross_encoder_weight", 0.0))
    if abs(post - 1.0) > 1e-6:
        raise ValueError(f"Post-rerank weights must sum to 1.0, got {post}")

    seen_ids: set[str] = set()
    for family, meta in cfg["query_families"].items():
        qs = query_objects(meta, family)
        if not qs:
            raise ValueError(f"Query family {family} has no queries")
        for q in qs:
            if q["query_id"] in seen_ids:
                raise ValueError(f"Duplicate query_id: {q['query_id']}")
            seen_ids.add(q["query_id"])
        meta["queries"] = qs
    for profile, families in cfg["query_profiles"].items():
        unknown = [f for f in families if f not in cfg["query_families"]]
        if unknown:
            raise KeyError(f"Profile {profile} references unknown families: {unknown}")
    return cfg


# Backward-compatible exports for the optional LlamaIndex/Qdrant script.
_DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent / "semantic_retrieval_config_v4.json"
try:
    _DEFAULT_CONFIG = load_config(_DEFAULT_CONFIG_PATH)
    QUERY_SETS = {
        name: [q["text"] for q in meta.get("queries") or []]
        for name, meta in _DEFAULT_CONFIG.get("query_families", {}).items()
    }
except Exception:
    QUERY_SETS = {}


def load_evidence_windows(path: str | Path) -> dict[str, dict[str, Any]]:
    records: dict[str, dict[str, Any]] = {}
    for row in load_jsonl(path):
        rid = row.get("record_id")
        if rid:
            records[str(rid)] = row
    return records


def get_sentence_transformer(model_name: str):
    try:
        from sentence_transformers import SentenceTransformer
    except Exception as exc:
        raise RuntimeError("Dense retrieval requires sentence-transformers. Install: pip install sentence-transformers") from exc
    if model_name not in MODEL_CACHE:
        print(f"[semantic] loading embedding model: {model_name}", flush=True)
        MODEL_CACHE[model_name] = SentenceTransformer(model_name)
    return MODEL_CACHE[model_name]


def get_cross_encoder(model_name: str):
    try:
        from sentence_transformers import CrossEncoder
    except Exception as exc:
        raise RuntimeError("Cross-encoder reranking requires sentence-transformers.") from exc
    if model_name not in RERANKER_CACHE:
        print(f"[semantic] loading cross encoder: {model_name}", flush=True)
        RERANKER_CACHE[model_name] = CrossEncoder(model_name)
    return RERANKER_CACHE[model_name]


def active_families(cfg: dict[str, Any], profile: str) -> list[str]:
    if profile not in cfg["query_profiles"]:
        raise KeyError(f"Unknown query profile {profile}; known={sorted(cfg['query_profiles'])}")
    return list(cfg["query_profiles"][profile])


def _typed_top2_aggregate(query_scores: list[tuple[dict[str, Any], float]], cfg: dict[str, Any]) -> dict[str, Any]:
    """Aggregate per-query similarities without rewarding large families by a raw maximum."""
    agg = (cfg.get("ranking") or {}).get("family_aggregation") or {}
    top1_w = float(agg.get("within_type_top1_weight", 0.70))
    top2_w = float(agg.get("within_type_top2_weight", 0.30))
    question_w = float(agg.get("question_weight", 0.50))
    statement_w = float(agg.get("statement_weight", 0.50))
    fallback = bool(agg.get("fallback_to_available_type", True))

    by_type: dict[str, list[tuple[dict[str, Any], float]]] = {"question": [], "statement": []}
    for q, score in query_scores:
        by_type[q["type"]].append((q, max(0.0, float(score)) * float(q.get("weight", 1.0))))
    for values in by_type.values():
        values.sort(key=lambda x: x[1], reverse=True)

    type_scores: dict[str, float] = {}
    type_best: dict[str, dict[str, Any] | None] = {}
    type_second: dict[str, dict[str, Any] | None] = {}
    for qtype, values in by_type.items():
        if not values:
            type_scores[qtype] = 0.0
            type_best[qtype] = None
            type_second[qtype] = None
            continue
        first = values[0]
        second = values[1] if len(values) > 1 else None
        # Do not penalize a type that has only one anchor.
        denom = top1_w + (top2_w if second else 0.0)
        value = (top1_w * first[1] + (top2_w * second[1] if second else 0.0)) / max(denom, 1e-12)
        type_scores[qtype] = value
        type_best[qtype] = {**first[0], "weighted_similarity": first[1]}
        type_second[qtype] = ({**second[0], "weighted_similarity": second[1]} if second else None)

    available = [t for t in ["question", "statement"] if type_best[t] is not None]
    if not available:
        family_score = 0.0
    elif len(available) == 1 and fallback:
        family_score = type_scores[available[0]]
    else:
        denom = sum(question_w if t == "question" else statement_w for t in available)
        family_score = sum(type_scores[t] * (question_w if t == "question" else statement_w) for t in available) / max(denom, 1e-12)

    all_values = sorted(query_scores, key=lambda x: max(0.0, float(x[1])) * float(x[0].get("weight", 1.0)), reverse=True)
    best = all_values[0][0] if all_values else None
    second = all_values[1][0] if len(all_values) > 1 else None
    return {
        "score": float(family_score),
        "best_query": best,
        "second_query": second,
        "best_question": type_best["question"],
        "second_question": type_second["question"],
        "best_statement": type_best["statement"],
        "second_statement": type_second["statement"],
    }


def lexical_family_scores(texts: list[str], families: list[str], cfg: dict[str, Any]) -> dict[str, dict[str, Any]]:
    from sklearn.feature_extraction.text import TfidfVectorizer
    from sklearn.metrics.pairwise import cosine_similarity

    query_rows: list[tuple[str, dict[str, Any]]] = []
    for family in families:
        for query in cfg["query_families"][family]["queries"]:
            query_rows.append((family, query))
    all_queries = [q["text"] for _, q in query_rows]
    vectorizer = TfidfVectorizer(lowercase=True, stop_words="english", ngram_range=(1, 2), min_df=1)
    matrix = vectorizer.fit_transform(texts + all_queries)
    sims = cosine_similarity(matrix[len(texts):], matrix[:len(texts)])
    out = {f: {"scores": [], "details": []} for f in families}
    family_indices = {f: [i for i, (fam, _) in enumerate(query_rows) if fam == f] for f in families}
    for family in families:
        for doc_idx in range(len(texts)):
            values = [(query_rows[i][1], float(sims[i, doc_idx])) for i in family_indices[family]]
            detail = _typed_top2_aggregate(values, cfg)
            out[family]["scores"].append(detail["score"])
            out[family]["details"].append(detail)
    return out


def dense_family_scores(texts: list[str], families: list[str], cfg: dict[str, Any], *, model_name: str, batch_size: int) -> dict[str, dict[str, Any]]:
    from sklearn.metrics.pairwise import cosine_similarity

    model = get_sentence_transformer(model_name)
    _progress_step("embed_chunks", f"{len(texts)} Abschnitte")
    doc_vecs = model.encode(texts, normalize_embeddings=True, batch_size=batch_size, show_progress_bar=False)
    out = {f: {"scores": [], "details": []} for f in families}
    for family_pos, family in enumerate(families, 1):
        queries = cfg["query_families"][family]["queries"]
        key = (model_name, batch_size, tuple(q["text"] for q in queries))
        q_vecs = QUERY_EMBEDDING_CACHE.get(key)
        if q_vecs is None:
            _progress_step("embed_queries", f"Familie {family_pos}/{len(families)}")
            q_vecs = model.encode([q["text"] for q in queries], normalize_embeddings=True, batch_size=batch_size, show_progress_bar=False)
            QUERY_EMBEDDING_CACHE[key] = q_vecs
        _progress_step("dense_scores")
        sims = cosine_similarity(q_vecs, doc_vecs)
        for idx in range(len(texts)):
            values = [(queries[qi], max(0.0, float(sims[qi, idx]))) for qi in range(len(queries))]
            detail = _typed_top2_aggregate(values, cfg)
            out[family]["scores"].append(detail["score"])
            out[family]["details"].append(detail)
    return out


def _rerank_pairs(raw: list[dict[str, Any]], texts: list[str]) -> tuple[list[tuple[str, str]], list[tuple[int, dict[str, Any]]]]:
    """Cross-encoder pairs for one family's raw candidates (best lexical and best dense query per chunk)."""
    pair_meta: list[tuple[int, dict[str, Any]]] = []
    pairs: list[tuple[str, str]] = []
    for item_idx, item in enumerate(raw):
        query_candidates: list[dict[str, Any]] = []
        for q in [item.get("best_lexical_query"), item.get("best_dense_query")]:
            if q and q.get("text") and q.get("query_id") not in {x.get("query_id") for x in query_candidates}:
                query_candidates.append(q)
        if not query_candidates and item.get("best_query"):
            query_candidates.append({"query_id": item.get("best_query_id"), "type": item.get("best_query_type"), "text": item.get("best_query"), "source": item.get("best_query_source"), "weight": 1.0})
        for q in query_candidates:
            pairs.append((q["text"], texts[item["chunk_idx"]]))
            pair_meta.append((item_idx, q))
    return pairs, pair_meta


def section_score(chunk: dict[str, Any], cfg: dict[str, Any]) -> float:
    return float((cfg["ranking"].get("section_scores") or {}).get(str(chunk.get("section_hint") or "unknown"), 0.3))


def anchor_score(chunk: dict[str, Any]) -> float:
    return 1.0 if chunk.get("is_first_page_anchor") or chunk.get("is_last_page_anchor") else 0.0


def rq_group_for_family(family: str, cfg: dict[str, Any]) -> str:
    return str(cfg["query_families"][family].get("rq_group") or "support")


def document_cti_centrality_score(record: dict[str, Any]) -> float:
    role = str((record.get("cti_role") or {}).get("role") or "")
    mapping = {
        "central_object": 1.0,
        "substantial_component": 0.85,
        "process_or_sharing_focus": 0.90,
        "standard_or_format_focus": 0.80,
        "data_source_only": 0.30,
        "background_only": 0.15,
        "none": 0.0,
    }
    return float(mapping.get(role, 0.50 if role else 0.0))


def _query_public(q: dict[str, Any] | None) -> dict[str, Any] | None:
    if not q:
        return None
    return {k: q.get(k) for k in ["query_id", "type", "text", "weight", "source"]}


def _reranker_transform(values: list[float], calibration: dict[str, Any]) -> tuple[list[float], str, dict[str, Any]]:
    if not values:
        return [], "none", {"count": 0}
    requested = str(calibration.get("score_transform") or "auto")
    lo = float(calibration.get("auto_identity_range_min", 0.0))
    hi = float(calibration.get("auto_identity_range_max", 1.0))
    mode = requested
    if requested == "auto":
        mode = "identity" if min(values) >= lo and max(values) <= hi else "sigmoid"
    if mode == "identity":
        transformed = [min(1.0, max(0.0, float(v))) for v in values]
    elif mode == "minmax":
        vmin, vmax = min(values), max(values)
        transformed = [0.5 for _ in values] if abs(vmax - vmin) < 1e-12 else [(v - vmin) / (vmax - vmin) for v in values]
    elif mode == "rank_percentile":
        order = sorted(range(len(values)), key=lambda i: values[i])
        ranks = [0.0] * len(values)
        for rank, idx in enumerate(order):
            ranks[idx] = rank / max(1, len(values) - 1)
        transformed = ranks
    elif mode == "sigmoid":
        transformed = [sigmoid(float(v)) for v in values]
    elif mode == "robust_sigmoid":
        # rc4: centre on the median and scale by the 10-90 % spread of this call's raw scores,
        # so that p10 maps to 0.1 and p90 to 0.9; the order is the same as with sigmoid.
        ordered = sorted(float(v) for v in values)
        def _q(p: float) -> float:
            return ordered[min(len(ordered) - 1, max(0, int(round((len(ordered) - 1) * p))))]
        med, spread = _q(0.5), _q(0.9) - _q(0.1)
        scale = spread / (2.0 * math.log(9.0)) if spread > 1e-9 else 1.0
        transformed = [sigmoid((float(v) - med) / scale) for v in values]
    else:
        raise ValueError(f"Unknown reranker score transform: {mode}")

    sv = sorted(float(v) for v in values)
    sp = sorted(float(v) for v in transformed)
    def pct(arr: list[float], p: float) -> float:
        return arr[min(len(arr) - 1, max(0, int(round((len(arr) - 1) * p))))]
    low = float(calibration.get("saturation_low", 0.01))
    high = float(calibration.get("saturation_high", 0.99))
    saturated = sum(1 for x in transformed if x <= low or x >= high) / max(1, len(transformed))
    stats = {
        "count": len(values),
        "transform": mode,
        "raw_min": min(sv), "raw_p10": pct(sv, .10), "raw_median": pct(sv, .50), "raw_p90": pct(sv, .90), "raw_max": max(sv),
        "prob_min": min(sp), "prob_p10": pct(sp, .10), "prob_median": pct(sp, .50), "prob_p90": pct(sp, .90), "prob_max": max(sp),
        "saturation_fraction": round(saturated, 6),
        "saturation_warning": saturated >= float(calibration.get("saturation_warning_fraction", .80)),
    }
    return transformed, mode, stats


def _item_score_breakdown(item: dict[str, Any]) -> dict[str, Any]:
    keys = [
        "rq_group", "best_query", "best_query_id", "best_query_type", "best_query_source",
        "best_lexical_query", "best_dense_query", "second_lexical_query", "second_dense_query",
        "lexical_score", "dense_score", "semantic_content_score", "section_score", "anchor_score", "context_support_score", "neighbor_context_score",
        "context_bonus", "base_score", "rerank_raw", "rerank_probability", "rerank_query",
        "rerank_candidates", "final_score",
    ]
    return {k: item.get(k) for k in keys}


def _entry_matches_group(entry: dict[str, Any], group: str, cfg: dict[str, Any]) -> bool:
    return any(rq_group_for_family(f, cfg) == group for f in entry.get("matched_query_families") or [])


def _entry_middle(entry: dict[str, Any], lo: float, hi: float) -> bool:
    page = int((entry.get("chunk") or {}).get("page") or 0)
    return page > lo and page <= hi


def compute_record(record: dict[str, Any], args: argparse.Namespace, cfg: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    chunks = list(record.get("chunks") or [])
    texts = [normalize_text(c.get("text")) for c in chunks]
    families = active_families(cfg, args.query_profile)
    ranking = cfg["ranking"]
    _progress_step("lexical", f"{len(chunks)} Abschnitte")
    lexical = lexical_family_scores(texts, families, cfg)
    dense = {f: {"scores": [0.0] * len(chunks), "details": [{} for _ in chunks]} for f in families}
    dense_used = False
    if args.backend in {"dense", "hybrid", "hybrid_rerank"}:
        try:
            dense = dense_family_scores(texts, families, cfg, model_name=args.embedding_model, batch_size=args.encode_batch_size)
            dense_used = True
        except RuntimeError:
            if not args.allow_dependency_fallback:
                raise
            print(f"[semantic] dense unavailable for {record.get('record_id')}; lexical fallback", flush=True)

    _progress_step("combine_scores")
    lw = float(ranking["lexical_weight"])
    dw = float(ranking["dense_weight"])
    sw = float(ranking["section_weight"])
    aw = float(ranking["anchor_weight"])
    if not dense_used:
        lw += dw
        dw = 0.0
    effective_weights = {"lexical": lw, "dense": dw, "section": sw, "anchor": aw}

    support_cfg = ranking.get("context_support") or {}
    support_family = str(support_cfg.get("family") or "cti_context")
    doc_centrality = document_cti_centrality_score(record)
    pre_scores: dict[str, list[float]] = {f: [0.0] * len(chunks) for f in families}
    for idx, chunk in enumerate(chunks):
        sec = section_score(chunk, cfg)
        anc = anchor_score(chunk)
        for family in families:
            ls = float(lexical[family]["scores"][idx])
            ds = float(dense[family]["scores"][idx])
            pre_scores[family][idx] = lw * ls + dw * ds + sw * sec + aw * anc

    # CTI context grounding must come from semantic content, not from structural
    # position. Section/anchor scores may rank an already relevant passage, but
    # must not manufacture CTI context merely because a chunk is in the abstract
    # or on the first/last pages.
    if support_family in families:
        support_scores = [
            lw * float(lexical[support_family]["scores"][idx])
            + dw * float(dense[support_family]["scores"][idx])
            for idx in range(len(chunks))
        ]
    else:
        support_scores = [0.0] * len(chunks)
    index_by_chunk = {str(c.get("chunk_id")): i for i, c in enumerate(chunks)}
    context_scores: list[float] = []
    neighbor_context_scores: list[float] = []
    for idx, chunk in enumerate(chunks):
        neighbor_values=[]
        for key in [chunk.get("previous_chunk_id"), chunk.get("next_chunk_id")]:
            if key in index_by_chunk:
                neighbor_values.append(support_scores[index_by_chunk[str(key)]])
        neighbor_best=max(neighbor_values) if neighbor_values else 0.0
        neighbor_context_scores.append(neighbor_best)
        context_scores.append(max(support_scores[idx],neighbor_best))

    score_rows: list[dict[str, Any]] = []
    per_family: dict[str, list[dict[str, Any]]] = {f: [] for f in families}
    broad = set(str(x) for x in support_cfg.get("broad_families") or [])
    support_min = float(support_cfg.get("minimum_context_score_for_bonus", .05))
    for idx, chunk in enumerate(chunks):
        family_scores: dict[str, Any] = {}
        for family in families:
            ls = float(lexical[family]["scores"][idx])
            ds = float(dense[family]["scores"][idx])
            ldetail = lexical[family]["details"][idx]
            ddetail = dense[family]["details"][idx] if dense_used else {}
            lq = _query_public(ldetail.get("best_query"))
            lq2 = _query_public(ldetail.get("second_query"))
            dq = _query_public(ddetail.get("best_query")) if ddetail else None
            dq2 = _query_public(ddetail.get("second_query")) if ddetail else None
            sec = section_score(chunk, cfg)
            anc = anchor_score(chunk)
            group = rq_group_for_family(family, cfg)
            context_score = context_scores[idx]
            context_bonus = 0.0
            if support_cfg.get("enabled") and group in set(support_cfg.get("apply_to_groups") or []) and context_score >= support_min:
                same = support_scores[idx]
                neighbor = neighbor_context_scores[idx]
                context_bonus = float(support_cfg.get("same_chunk_bonus_weight", .08)) * same
                context_bonus += float(support_cfg.get("neighbor_bonus_weight", .04)) * neighbor
                if family in broad:
                    context_bonus += float(support_cfg.get("document_centrality_bonus_weight", .03)) * doc_centrality
            semantic_content = lw * ls + dw * ds
            base = pre_scores[family][idx] + context_bonus
            # This field is provisional until reranking chooses between lexical and dense anchors.
            provisional = dq if dense_used and ds >= ls and dq else lq
            item = {
                "chunk_idx": idx, "chunk_id": chunk["chunk_id"], "family": family, "rq_group": group,
                "best_query": (provisional or {}).get("text", ""),
                "best_query_id": (provisional or {}).get("query_id", ""),
                "best_query_type": (provisional or {}).get("type", ""),
                "best_query_source": (provisional or {}).get("source", ""),
                "best_lexical_query": lq, "second_lexical_query": lq2,
                "best_dense_query": dq, "second_dense_query": dq2,
                "lexical_score": round(ls, 6), "dense_score": round(ds, 6),
                "semantic_content_score": round(semantic_content, 6), "section_score": round(sec, 6), "anchor_score": round(anc, 6),
                "context_support_score": round(context_score, 6), "neighbor_context_score": round(neighbor_context_scores[idx], 6), "context_bonus": round(context_bonus, 6),
                "base_score": round(base, 6), "rerank_raw": None, "rerank_probability": None,
                "rerank_query": None, "rerank_candidates": [], "final_score": round(base, 6),
            }
            per_family[family].append(item)
            family_scores[family] = _item_score_breakdown(item)
        score_rows.append({
            "chunk_id": chunk["chunk_id"], "page": chunk.get("page"), "section_hint": chunk.get("section_hint"),
            "document_quarter": chunk.get("document_quarter"), "scores_by_family": family_scores,
        })

    raw_top = int(args.raw_top_k or ranking["raw_top_k_per_family"])
    final_top = int(args.rerank_top_k or ranking["final_top_k_per_family"])
    selected_by_family: dict[str, list[dict[str, Any]]] = {}
    reranker = None
    if args.backend == "hybrid_rerank":
        try:
            reranker = get_cross_encoder(args.reranker_model)
        except RuntimeError:
            if not args.allow_dependency_fallback:
                raise
    calibration_cfg = ranking.get("reranker_calibration") or {}
    calibration_by_family: dict[str, Any] = {}

    raw_by_family = {
        family: sorted(items, key=lambda x: x["base_score"], reverse=True)[:min(raw_top, len(items))]
        for family, items in per_family.items()
    }
    # per_record: score the pairs of all families in one cross-encoder call (fuller GPU
    # batches, fewer calls). The pairs and the per-family calibration are unchanged;
    # only the batch boundaries differ, which can move scores in the last digits.
    precomputed_rerank: dict[str, list[float]] = {}
    if reranker and getattr(args, "rerank_calls", "per_family") == "per_record":
        all_pairs: list[tuple[str, str]] = []
        spans: dict[str, tuple[int, int]] = {}
        for family, raw in raw_by_family.items():
            if raw:
                family_pairs, _ = _rerank_pairs(raw, texts)
                spans[family] = (len(all_pairs), len(all_pairs) + len(family_pairs))
                all_pairs.extend(family_pairs)
        _progress_step("rerank", f"{len(all_pairs)} Paare aus {len(spans)} Familien in einem Aufruf")
        all_values = [float(v) for v in reranker.predict(all_pairs, batch_size=args.rerank_batch_size)] if all_pairs else []
        precomputed_rerank = {family: all_values[a:b] for family, (a, b) in spans.items()}

    for family_pos, (family, items) in enumerate(per_family.items(), 1):
        raw = raw_by_family[family]
        if reranker and raw:
            pairs, pair_meta = _rerank_pairs(raw, texts)
            if family in precomputed_rerank:
                raw_values = precomputed_rerank[family]
            else:
                _progress_step("rerank", f"Familie {family_pos}/{len(per_family)} · {len(pairs)} Paare")
                raw_values = [float(v) for v in reranker.predict(pairs, batch_size=args.rerank_batch_size)] if pairs else []
            probs, transform, cal_stats = _reranker_transform(raw_values, calibration_cfg)
            calibration_by_family[family] = cal_stats
            by_item: dict[int, list[dict[str, Any]]] = {}
            for (item_idx, q), raw_val, prob in zip(pair_meta, raw_values, probs):
                by_item.setdefault(item_idx, []).append({"query": q, "raw": raw_val, "probability": prob})
            for item_idx, item in enumerate(raw):
                candidates = by_item.get(item_idx) or []
                if candidates:
                    best = max(candidates, key=lambda x: x["probability"])
                    item["rerank_raw"] = round(float(best["raw"]), 6)
                    item["rerank_probability"] = round(float(best["probability"]), 6)
                    item["rerank_query"] = _query_public(best["query"])
                    item["best_query"] = best["query"]["text"]
                    item["best_query_id"] = best["query"]["query_id"]
                    item["best_query_type"] = best["query"]["type"]
                    item["best_query_source"] = best["query"]["source"]
                    item["rerank_candidates"] = [
                        {"query": _query_public(x["query"]), "raw": round(float(x["raw"]), 6), "probability": round(float(x["probability"]), 6), "transform": transform}
                        for x in candidates
                    ]
                    item["final_score"] = round(
                        float(ranking["base_score_weight_after_rerank"]) * item["base_score"]
                        + float(ranking["cross_encoder_weight"]) * item["rerank_probability"], 6
                    )
                score_rows[item["chunk_idx"]]["scores_by_family"][family] = _item_score_breakdown(item)
        else:
            calibration_by_family[family] = {"count": 0, "transform": "not_used", "saturation_warning": False}

        ranked_family = sorted(raw, key=lambda x: x["final_score"], reverse=True)
        thresholds = ranking.get("selection_thresholds") or {}
        family_best = float(ranked_family[0]["final_score"]) if ranked_family else 0.0
        floor = max(float(thresholds.get("minimum_final_score", 0.0)), family_best * float(thresholds.get("relative_to_family_best", 0.0)))
        content_floor=float((thresholds.get("minimum_content_score_by_group") or {}).get(rq_group_for_family(family,cfg),0.0))
        selected_by_family[family] = [x for x in ranked_family if float(x["final_score"]) >= floor and float(x.get("semantic_content_score") or 0.0) >= content_floor][:final_top]

    _progress_step("select_candidates")
    selected: dict[str, dict[str, Any]] = {}
    def add_selection(item: dict[str, Any], reason: str) -> None:
        cid = item["chunk_id"]
        chunk = chunks[item["chunk_idx"]]
        entry = selected.setdefault(cid, {
            "chunk": chunk, "matched_query_families": [], "matched_query_ids": [], "matched_queries": [],
            "score_breakdown": {}, "selection_reasons": [], "max_score": 0.0,
        })
        fam = item.get("family")
        if fam and fam not in entry["matched_query_families"]:
            entry["matched_query_families"].append(fam)
        qid = item.get("best_query_id")
        if qid and qid not in entry["matched_query_ids"]:
            entry["matched_query_ids"].append(qid)
        q = item.get("best_query")
        if q and q not in entry["matched_queries"]:
            entry["matched_queries"].append(q)
        if fam:
            entry["score_breakdown"][fam] = _item_score_breakdown(item)
        if reason not in entry["selection_reasons"]:
            entry["selection_reasons"].append(reason)
        entry["max_score"] = max(float(entry["max_score"]), float(item.get("final_score") or item.get("base_score") or 0.0))

    for family, items in selected_by_family.items():
        for item in items:
            add_selection(item, "semantic_top_k")

    anchors = ranking.get("structural_anchors") or {}
    first_n = int(anchors.get("include_first_pages", 3))
    last_n = int(anchors.get("include_last_pages", 2))
    max_per_page = int(anchors.get("max_anchor_chunks_per_page", 1))
    total_pages = int((record.get("stats") or {}).get("pages_total") or max([int(c.get("page") or 0) for c in chunks] + [0]))
    chunk_pages = sorted({int(c.get("page") or 0) for c in chunks if int(c.get("page") or 0) > 0})
    anchor_pages = chunk_pages[:first_n] + (chunk_pages[-last_n:] if last_n else [])
    for page in list(dict.fromkeys(anchor_pages)):
        page_chunks = [(i, c) for i, c in enumerate(chunks) if int(c.get("page") or 0) == page]
        for i, c in page_chunks[:max_per_page]:
            add_selection({"chunk_idx": i, "chunk_id": c["chunk_id"], "family": None, "best_query": "", "base_score": 0.0, "final_score": 0.0}, "structural_anchor")

    priority_sections = list(anchors.get("priority_sections") or [])
    max_priority_total = int(anchors.get("max_priority_section_chunks", 8))
    max_priority_per_section = int(anchors.get("max_priority_chunks_per_section", 2))
    section_queues: dict[str, list[tuple[int, dict[str, Any]]]] = {
        sec: [(i, c) for i, c in enumerate(chunks) if c.get("section_hint") == sec][:max_priority_per_section]
        for sec in priority_sections
    }
    added_priority = 0
    while added_priority < max_priority_total and any(section_queues.values()):
        progressed = False
        for sec in priority_sections:
            if section_queues.get(sec):
                i, c = section_queues[sec].pop(0)
                add_selection({"chunk_idx": i, "chunk_id": c["chunk_id"], "family": None, "best_query": "", "base_score": 0.0, "final_score": 0.0}, "priority_section_anchor")
                added_priority += 1
                progressed = True
                if added_priority >= max_priority_total:
                    break
        if not progressed:
            break

    groups: dict[str, list[dict[str, Any]]] = {}
    for family, items in per_family.items():
        groups.setdefault(rq_group_for_family(family, cfg), []).extend(items)
    # rc4: a group minimum cannot exceed the chunks the record has (03938: 15 chunks, rq2
    # minimum 16 -> RETRIEVAL_DEGRADED although every chunk was selected).
    group_minima = {g: min(int(m), len(chunks)) for g, m in (ranking.get("minimum_candidates_by_group") or {}).items()}

    group_rescue_cfg = ranking.get("group_rescue") or {}
    group_min_scores = group_rescue_cfg.get("minimum_content_score_by_group") or {}
    group_shortfalls: dict[str, int] = {}
    group_rescue_added: dict[str, int] = {}
    for group, minimum in group_minima.items():
        current = sum(1 for e in selected.values() if _entry_matches_group(e, group, cfg))
        if current >= int(minimum):
            continue
        best_by_chunk: dict[str, dict[str, Any]] = {}
        threshold = float(group_min_scores.get(group, 0.0))
        for item in groups.get(group, []):
            if float(item.get("semantic_content_score") or 0.0) < threshold:
                continue
            old = best_by_chunk.get(item["chunk_id"])
            if old is None or item["base_score"] > old["base_score"]:
                best_by_chunk[item["chunk_id"]] = item
        for item in sorted(best_by_chunk.values(), key=lambda x: x["base_score"], reverse=True):
            if current >= int(minimum):
                break
            before = item["chunk_id"] in selected
            add_selection(item, "group_minimum_rescue")
            if not before:
                current += 1
                group_rescue_added[group] = group_rescue_added.get(group, 0) + 1
        if current < int(minimum):
            group_shortfalls[group] = int(minimum) - current

    rescue = ranking.get("middle_rescue") or {}
    middle_added: dict[str, int] = {}
    middle_shortfalls: dict[str, int] = {}
    lo = total_pages * float(rescue.get("middle_start_fraction", .25))
    hi = total_pages * float(rescue.get("middle_end_fraction", .75))
    if rescue.get("enabled") and total_pages >= int(rescue.get("minimum_document_pages", 12)):
        min_score = float(rescue.get("minimum_content_score", rescue.get("minimum_base_score", .04)))
        for group, minimum in (rescue.get("minimum_middle_candidates_by_group") or {}).items():
            current = sum(1 for e in selected.values() if _entry_middle(e, lo, hi) and _entry_matches_group(e, group, cfg))
            best_by_chunk: dict[str, dict[str, Any]] = {}
            for item in groups.get(group, []):
                page = int(chunks[item["chunk_idx"]].get("page") or 0)
                if not (page > lo and page <= hi) or float(item.get("semantic_content_score") or 0.0) < min_score:
                    continue
                old = best_by_chunk.get(item["chunk_id"])
                if old is None or item["base_score"] > old["base_score"]:
                    best_by_chunk[item["chunk_id"]] = item
            for item in sorted(best_by_chunk.values(), key=lambda x: x["base_score"], reverse=True):
                if current >= int(minimum):
                    break
                before = item["chunk_id"] in selected
                add_selection(item, "middle_document_rescue")
                if not before:
                    current += 1
                    middle_added[group] = middle_added.get(group, 0) + 1
            if current < int(minimum):
                middle_shortfalls[group] = int(minimum) - current

    neighbor_count = int(ranking.get("context_neighbors", 1))
    seed_ids = list(selected)
    for cid in seed_ids:
        i = index_by_chunk[cid]
        for offset in range(1, neighbor_count + 1):
            for j in [i - offset, i + offset]:
                if 0 <= j < len(chunks):
                    c = chunks[j]
                    add_selection({"chunk_idx": j, "chunk_id": c["chunk_id"], "family": None, "best_query": "", "base_score": 0.0, "final_score": 0.0}, "context_neighbor")

    # rc4 coverage policy (config ranking.coverage_policy): complete inclusion of short
    # records, page and gap coverage of long ones. (Chunks a reviewer adds at the semantic
    # review, MODIFY with review_add_chunk_ids, are added by the atom step.)
    coverage_cfg = ranking.get("coverage_policy") or {}
    best_item_by_chunk: dict[str, dict[str, Any]] = {}
    for family, items in per_family.items():
        floor_family = float(((ranking.get("selection_thresholds") or {}).get("minimum_content_score_by_group") or {}).get(rq_group_for_family(family, cfg), 0.0))
        for item in items:
            if float(item.get("semantic_content_score") or 0.0) < floor_family:
                continue
            old_item = best_item_by_chunk.get(item["chunk_id"])
            if old_item is None or float(item.get("final_score") or 0.0) > float(old_item.get("final_score") or 0.0):
                best_item_by_chunk[item["chunk_id"]] = item

    def add_coverage(i: int, reason: str) -> None:
        c = chunks[i]
        item = best_item_by_chunk.get(c["chunk_id"])
        if item is not None:
            add_selection(item, reason)
        else:
            add_selection({"chunk_idx": i, "chunk_id": c["chunk_id"], "family": None, "best_query": "", "base_score": 0.0, "final_score": 0.0}, reason)

    def chunk_strength(i: int) -> float:
        item = best_item_by_chunk.get(chunks[i]["chunk_id"])
        return float(item.get("final_score") or 0.0) if item else 0.0

    coverage_added: dict[str, int] = {}
    full_max = int(coverage_cfg.get("full_inclusion_max_chunks", 0) or 0)
    if full_max and len(chunks) <= full_max:
        for i, c in enumerate(chunks):
            if c["chunk_id"] not in selected:
                add_coverage(i, "full_document_inclusion")
                coverage_added["full_document_inclusion"] = coverage_added.get("full_document_inclusion", 0) + 1
    else:
        if coverage_cfg.get("page_coverage_rescue"):
            by_page: dict[int, list[int]] = {}
            for i, c in enumerate(chunks):
                by_page.setdefault(int(c.get("page") or 0), []).append(i)
            for page, idxs in sorted(by_page.items()):
                if not any(chunks[i]["chunk_id"] in selected for i in idxs):
                    add_coverage(max(idxs, key=chunk_strength), "page_coverage_rescue")
                    coverage_added["page_coverage_rescue"] = coverage_added.get("page_coverage_rescue", 0) + 1
        max_run = int(coverage_cfg.get("max_unselected_run", 0) or 0)
        if max_run > 0:
            run: list[int] = []
            for i in list(range(len(chunks))) + [None]:  # type: ignore[list-item]
                if i is not None and chunks[i]["chunk_id"] not in selected:
                    run.append(i)
                    continue
                # close the run: one candidate for each max_run+1 unselected chunks
                while len(run) > max_run:
                    window = run[:max_run + 1]
                    pick = max(window, key=chunk_strength)
                    add_coverage(pick, "gap_rescue")
                    coverage_added["gap_rescue"] = coverage_added.get("gap_rescue", 0) + 1
                    run = run[run.index(pick) + 1:]
                run = []

    thresholds = ranking.get("selection_thresholds") or {}
    max_families = int(thresholds.get("max_families_per_chunk", 6))
    for entry in selected.values():
        if len(entry["matched_query_families"]) > max_families:
            ranked_families = sorted(
                entry["matched_query_families"],
                key=lambda f: float((entry["score_breakdown"].get(f) or {}).get("final_score") or 0.0),
                reverse=True,
            )
            # Preserve the strongest family from each RQ/support group before
            # filling the remaining slots. This prevents max-family trimming from
            # silently deleting a group-minimum rescue label.
            keep=[];seen_groups=set()
            for family in ranked_families:
                group=rq_group_for_family(family,cfg)
                if group not in seen_groups and len(keep)<max_families:
                    keep.append(family);seen_groups.add(group)
            for family in ranked_families:
                if family not in keep and len(keep)<max_families:
                    keep.append(family)
            entry["matched_query_families"] = keep
            entry["score_breakdown"] = {f: entry["score_breakdown"][f] for f in keep if f in entry["score_breakdown"]}
            entry["matched_query_ids"] = list(dict.fromkeys(
                (entry["score_breakdown"].get(f) or {}).get("best_query_id") for f in keep
                if (entry["score_breakdown"].get(f) or {}).get("best_query_id")
            ))
            entry["matched_queries"] = list(dict.fromkeys(
                (entry["score_breakdown"].get(f) or {}).get("best_query") for f in keep
                if (entry["score_breakdown"].get(f) or {}).get("best_query")
            ))

    # Quota-protected final cap. Mandatory and group/middle reserve entries survive the cap.
    cap_cfg = ranking.get("cap_policy") or {}
    mandatory_reasons = set(cap_cfg.get("mandatory_selection_reasons") or [])
    all_entries = list(selected.values())
    reserved_ids: set[str] = {
        e["chunk"]["chunk_id"] for e in all_entries
        if mandatory_reasons.intersection(e.get("selection_reasons") or [])
    }
    # Reserve group minima from the best selected entries even if they came from semantic_top_k.
    for group, minimum in group_minima.items():
        matching = sorted([e for e in all_entries if _entry_matches_group(e, group, cfg)], key=lambda e: e["max_score"], reverse=True)
        reserved_ids.update(e["chunk"]["chunk_id"] for e in matching[:int(minimum)])
    if rescue.get("enabled") and total_pages >= int(rescue.get("minimum_document_pages", 12)):
        for group, minimum in (rescue.get("minimum_middle_candidates_by_group") or {}).items():
            matching = sorted([e for e in all_entries if _entry_middle(e, lo, hi) and _entry_matches_group(e, group, cfg)], key=lambda e: e["max_score"], reverse=True)
            reserved_ids.update(e["chunk"]["chunk_id"] for e in matching[:int(minimum)])

    max_candidates = int(args.max_candidates_per_record)
    reserved = sorted([e for e in all_entries if e["chunk"]["chunk_id"] in reserved_ids], key=lambda e: (-e["max_score"], int(e["chunk"].get("document_order") or 0)))
    overflow = max(0, len(reserved) - max_candidates)
    if overflow and not bool(cap_cfg.get("allow_mandatory_overflow", True)):
        reserved = reserved[:max_candidates]
    remaining_capacity = max(0, max_candidates - len(reserved))
    non_reserved = [e for e in all_entries if e["chunk"]["chunk_id"] not in {x["chunk"]["chunk_id"] for x in reserved}]
    if cap_cfg.get("reserve_context_neighbors_after_mandatory", True):
        context_entries = sorted([e for e in non_reserved if "context_neighbor" in e.get("selection_reasons", [])], key=lambda e: (-e["max_score"], int(e["chunk"].get("document_order") or 0)))
        other_entries = sorted([e for e in non_reserved if "context_neighbor" not in e.get("selection_reasons", [])], key=lambda e: (-e["max_score"], int(e["chunk"].get("document_order") or 0)))
        # Context is supportive, but should not crowd out all semantically scored items.
        context_budget = min(len(context_entries), max(0, remaining_capacity // 4))
        chosen_extra = context_entries[:context_budget]
        remaining_capacity -= len(chosen_extra)
        chosen_extra += other_entries[:remaining_capacity]
        remaining_capacity = max(0, max_candidates - len(reserved) - len(chosen_extra))
        if remaining_capacity:
            chosen_extra += context_entries[context_budget:context_budget + remaining_capacity]
    else:
        chosen_extra = sorted(non_reserved, key=lambda e: (-e["max_score"], int(e["chunk"].get("document_order") or 0)))[:remaining_capacity]
    ordered = reserved + chosen_extra
    if overflow and bool(cap_cfg.get("allow_mandatory_overflow", True)):
        # Reserved entries are retained even if this creates a local candidate overflow.
        ordered = reserved + chosen_extra

    # Last-resort deterministic full-text fallback.  Retrieval failure is an
    # instrument failure, not a study exclusion.  When all semantic thresholds
    # remove every candidate, retain a small section- and document-quarter-
    # balanced set of original chunks for manual evidence review.
    if not ordered and chunks:
        quarter_seen: set[str] = set()
        fallback_entries: list[dict[str, Any]] = []
        preferred_sections = {"abstract", "definition_concepts", "process_lifecycle", "method_framework", "discussion", "conclusion"}
        for idx, chunk in sorted(enumerate(chunks), key=lambda pair: (pair[1].get("section_hint") not in preferred_sections, int(pair[1].get("document_order") or 0))):
            quarter = str(chunk.get("document_quarter") or "")
            if quarter in quarter_seen and len(fallback_entries) >= 4:
                continue
            quarter_seen.add(quarter)
            fallback_entries.append({
                "chunk": chunk, "matched_query_families": [], "matched_query_ids": [],
                "matched_queries": [], "score_breakdown": {},
                "selection_reasons": ["deterministic_fulltext_fallback"], "max_score": 0.0,
            })
            if len(fallback_entries) >= min(12, max_candidates):
                break
        ordered = fallback_entries

    candidates: list[dict[str, Any]] = []
    for n, e in enumerate(ordered, 1):
        c = e["chunk"]
        candidates.append({
            "window_id": f"S{n:04d}", "source_chunk_id": c["chunk_id"], "page": c.get("page"),
            "section_hint": c.get("section_hint"), "document_order": c.get("document_order"),
            "document_quarter": c.get("document_quarter"), "window_type": "semantic_candidate_fulltext_index_v3",
            "rq_hint": e["matched_query_families"][0] if e["matched_query_families"] else "support",
            "matched_query_families": e["matched_query_families"], "matched_query_ids": e["matched_query_ids"],
            "matched_queries": e["matched_queries"], "score": round(float(e["max_score"]), 6),
            "score_breakdown": e["score_breakdown"], "selection_reasons": e["selection_reasons"],
            "previous_chunk_id": c.get("previous_chunk_id"), "next_chunk_id": c.get("next_chunk_id"),
            "text": c.get("text"), "char_len": c.get("char_len"), "est_tokens": c.get("est_tokens"),
        })

    pages_selected = {int(c.get("page") or 0) for c in candidates if c.get("page")}
    middle_selected = sum(1 for c in candidates if c.get("document_quarter") in {"Q2", "Q3"})
    first_anchor_count = sum(1 for c in candidates if int(c.get("page") or 0) <= first_n)
    concentration = first_anchor_count / max(1, len(candidates))
    active_groups = sorted({rq_group_for_family(f, cfg) for f in families})
    group_counts = {
        g: sum(1 for c in candidates if any(rq_group_for_family(f, cfg) == g for f in c["matched_query_families"]))
        for g in active_groups
    }
    post_cap_shortfalls = {
        g: int(minimum) - group_counts.get(g, 0)
        for g, minimum in group_minima.items()
        if group_counts.get(g, 0) < int(minimum)
    }
    post_cap_middle_shortfalls: dict[str, int] = {}
    if rescue.get("enabled") and total_pages >= int(rescue.get("minimum_document_pages", 12)):
        for group, minimum in (rescue.get("minimum_middle_candidates_by_group") or {}).items():
            count = sum(
                1 for c in candidates
                if int(c.get("page") or 0) > lo and int(c.get("page") or 0) <= hi
                and any(rq_group_for_family(f, cfg) == group for f in c["matched_query_families"])
            )
            if count < int(minimum):
                post_cap_middle_shortfalls[group] = int(minimum) - count

    selected_ids = {c["source_chunk_id"] for c in candidates}
    omitted_scores = sorted([
        float(e["max_score"]) for e in all_entries if e["chunk"]["chunk_id"] not in selected_ids
    ], reverse=True)
    saturation_warnings = [f for f, s in calibration_by_family.items() if s.get("saturation_warning")]
    coverage_status = "PASS"
    reasons: list[str] = []
    if not candidates:
        reasons.append("no_candidates")
    elif any("deterministic_fulltext_fallback" in (c.get("selection_reasons") or []) for c in candidates):
        reasons.append("deterministic_fulltext_fallback_used")
    # Intermediate rescue shortfalls remain in the audit stats. The post-cap
    # invariants below are authoritative because later middle rescue or reserved
    # selection can legitimately close an earlier gap.
    if post_cap_shortfalls:
        reasons.append("post_cap_group_shortfall")
    if post_cap_middle_shortfalls:
        reasons.append("post_cap_middle_shortfall")
    if total_pages >= int(rescue.get("minimum_document_pages", 12)) and middle_selected == 0:
        reasons.append("no_middle_document_candidates")
    if total_pages >= int(rescue.get("minimum_document_pages", 12)) and concentration > float(rescue.get("first_pages_concentration_threshold", .80)):
        reasons.append("high_first_anchor_concentration")
    if overflow and not bool(cap_cfg.get("allow_mandatory_overflow", True)):
        reasons.append("mandatory_candidates_truncated_by_cap")
    if saturation_warnings:
        reasons.append("reranker_score_saturation_warning")
    blocking = {
        "no_candidates", "post_cap_group_shortfall",
        "post_cap_middle_shortfall", "no_middle_document_candidates", "high_first_anchor_concentration",
        "mandatory_candidates_truncated_by_cap", "deterministic_fulltext_fallback_used",
    }
    if "no_candidates" in reasons:
        coverage_status = "MANUAL_EVIDENCE_REQUIRED"
    elif blocking.intersection(reasons):
        # Retrieval shortfalls describe the measuring instrument, not study eligibility.
        # Preserve all available candidates and route the record to a degraded/manual
        # evidence review rather than treating the paper as excluded.
        coverage_status = "RETRIEVAL_DEGRADED"

    config_path = Path(args.retrieval_config)
    provenance = {
        "retrieval_config_version": cfg.get("config_version"),
        "retrieval_config_path": str(config_path),
        "retrieval_config_sha256": file_sha256(config_path),
        "query_profile": args.query_profile,
        "embedding_model": args.embedding_model if dense_used else None,
        "reranker_model": args.reranker_model if reranker else None,
        "backend": args.backend,
        "effective_ranking_parameters": ranking,
    }
    stats = {
        "record_id": record.get("record_id"), "chunks_scored": len(chunks), "query_families": len(families),
        "candidates": len(candidates), "pages_selected": len(pages_selected), "middle_candidates": middle_selected,
        "first_anchor_pages": first_n, "first_anchor_candidate_ratio": round(concentration, 4),
        "group_candidate_counts": group_counts, "group_rescue_added": group_rescue_added,
        "group_rescue_shortfalls": group_shortfalls, "middle_rescue_added": middle_added,
        "middle_rescue_shortfalls": middle_shortfalls, "post_cap_group_shortfalls": post_cap_shortfalls,
        "post_cap_middle_shortfalls": post_cap_middle_shortfalls, "candidate_cap": max_candidates,
        "mandatory_candidate_overflow": overflow, "highest_omitted_candidate_score": round(omitted_scores[0], 6) if omitted_scores else None,
        "coverage_policy_added": coverage_added, "group_minima_effective": group_minima,
        "chunks_without_candidate": len(chunks) - len({c["source_chunk_id"] for c in candidates}),
        "coverage_status": coverage_status, "coverage_reasons": reasons, "backend": args.backend,
        "dense_used": dense_used, "query_profile": args.query_profile,
        "embedding_model": args.embedding_model if dense_used else None,
        "reranker_model": args.reranker_model if reranker else None,
        "effective_weights": effective_weights, "reranker_calibration": calibration_by_family,
        "reranker_saturation_warning_families": saturation_warnings,
        "retrieval_config_version": cfg.get("config_version"),
        "retrieval_config_sha256": provenance["retrieval_config_sha256"],
    }
    output = {
        "record_id": record.get("record_id"), "title": record.get("title"), "pdf_path": record.get("pdf_path"),
        "windows": candidates, "stats": stats, "retrieval_provenance": provenance,
    }
    matrix = {
        "record_id": record.get("record_id"), "title": record.get("title"), "pdf_path": record.get("pdf_path"),
        "chunks": score_rows,
        "stats": {
            "chunks_scored": len(chunks), "query_families": len(families), "backend": args.backend,
            "dense_used": dense_used, "effective_weights": effective_weights,
            "reranker_calibration": calibration_by_family,
            "retrieval_config_version": cfg.get("config_version"),
            "retrieval_config_sha256": provenance["retrieval_config_sha256"],
        },
        "retrieval_provenance": provenance,
    }
    return output, matrix


def main() -> None:
    here = Path(__file__).resolve().parent
    ap = argparse.ArgumentParser(description="Rank every local full-text chunk against editable RQ queries; selection occurs only after complete local scoring.")
    ap.add_argument("--fulltext-chunks-jsonl")
    ap.add_argument("--evidence-windows-jsonl", help="Deprecated alias for --fulltext-chunks-jsonl")
    ap.add_argument("--output-dir", "-o", required=True)
    ap.add_argument("--retrieval-config", default=str(here / "semantic_retrieval_config_v4.json"))
    ap.add_argument("--query-profile", default="phase2")
    ap.add_argument("--backend", choices=["local_tfidf", "dense", "hybrid", "hybrid_rerank"], default="hybrid_rerank")
    ap.add_argument("--embedding-model", default="BAAI/bge-m3")
    ap.add_argument("--reranker-model", default="cross-encoder/ms-marco-MiniLM-L-12-v2")
    ap.add_argument("--raw-top-k", type=int)
    ap.add_argument("--rerank-top-k", type=int)
    ap.add_argument("--max-candidates-per-record", type=int, default=120)
    ap.add_argument("--encode-batch-size", type=int, default=32)
    ap.add_argument("--rerank-batch-size", type=int, default=16)
    ap.add_argument("--rerank-calls", choices=["per_family", "per_record"], default="per_family",
                    help="per_family (default, as before): one cross-encoder call per query family; per_record: one call with all pairs of a record (faster on GPU, scores can differ in the last digits).")
    ap.add_argument("--allow-dependency-fallback", action="store_true", default=False)
    ap.add_argument("--strict-dependencies", dest="allow_dependency_fallback", action="store_false")
    progress = ap.add_argument_group("progress and resume (optional; results are identical with or without)")
    progress.add_argument("--status-json", help="Live status file (JSON) for a progress display, updated about every second.")
    progress.add_argument("--status-text", help="Human-readable status file refreshed about once a minute (e.g. on Google Drive).")
    progress.add_argument("--status-timezone", default="UTC", help="IANA time zone for timestamps in --status-text, e.g. Europe/Berlin.")
    progress.add_argument("--checkpoint-dir", help="Save every finished record here; a later run with the same input and settings resumes from it.")
    progress.add_argument("--reset-checkpoint", action="store_true", help="Set an existing checkpoint aside (renamed, not deleted) and start from the first record.")
    progress.add_argument("--time-budget-hours", type=float, default=0.0, help=f"Pause cleanly after this many hours (exit code {EXIT_PAUSED}); requires --checkpoint-dir. 0 = no limit.")
    progress.add_argument("--stop-file", help=f"Pause cleanly after the current record once this file exists (exit code {EXIT_PAUSED}); requires --checkpoint-dir.")
    args = ap.parse_args()

    source = args.fulltext_chunks_jsonl or args.evidence_windows_jsonl
    if not source:
        ap.error("--fulltext-chunks-jsonl is required")
    if (args.time_budget_hours or args.stop_file) and not args.checkpoint_dir:
        ap.error("--time-budget-hours and --stop-file require --checkpoint-dir")
    global PROGRESS
    if args.status_json or args.status_text:
        PROGRESS = RunProgress(args.status_json, args.status_text, timezone_name=args.status_timezone)
    try:
        _run(args, source)
    except SystemExit:
        raise
    except BaseException as exc:
        if PROGRESS is not None:
            PROGRESS.close("failed", f"{type(exc).__name__}: {exc}")
        raise


def _preload_models(args: argparse.Namespace) -> None:
    """Load the models before the first record so download time is not counted as per-record time."""
    if args.backend not in {"dense", "hybrid", "hybrid_rerank"}:
        return
    try:
        _progress_state("loading_models", "loading_models", args.embedding_model)
        get_sentence_transformer(args.embedding_model)
        if args.backend == "hybrid_rerank":
            _progress_state("loading_models", "loading_models", args.reranker_model)
            get_cross_encoder(args.reranker_model)
    except RuntimeError:
        # Missing dependency: compute_record raises or falls back exactly as without preloading.
        pass


def _report_row(output: dict[str, Any]) -> dict[str, Any]:
    return {
        "record_id": output["record_id"], "title": output.get("title"), **output["stats"],
        "auto_continue": output["stats"]["coverage_status"] in {"PASS", "RETRIEVAL_DEGRADED"} and bool(output["windows"]),
        "auto_reason": "complete semantic scoring and post-cap coverage invariants" if output["stats"]["coverage_status"] == "PASS" else "retrieval degraded; retain for evidence review: " + ";".join(output["stats"].get("coverage_reasons") or []),
    }


def _run(args: argparse.Namespace, source: str) -> None:
    out = Path(args.output_dir)
    out.mkdir(parents=True, exist_ok=True)
    _progress_state("preparing", "load_input")
    cfg = load_config(args.retrieval_config)
    records = [r for r in load_jsonl(source) if r.get("pipeline_continue") is not False]

    checkpoint: RecordCheckpoint | None = None
    if args.checkpoint_dir:
        checkpoint = RecordCheckpoint(args.checkpoint_dir, checkpoint_fingerprint(source, records, args), reset=args.reset_checkpoint)
        checkpoint.acquire_lock()
    try:
        _run_records(args, cfg, records, out, checkpoint)
    finally:
        if checkpoint is not None:
            checkpoint.release_lock()


def _run_records(args: argparse.Namespace, cfg: dict[str, Any], records: list[dict[str, Any]], out: Path,
                 checkpoint: RecordCheckpoint | None) -> None:
    done = checkpoint.completed_indices() if checkpoint is not None else set()
    done &= set(range(len(records)))
    if PROGRESS is not None:
        PROGRESS.set_totals(len(records), len(done))
    if checkpoint is not None and done:
        print(f"[semantic] resume: {len(done)}/{len(records)} records already in checkpoint {checkpoint.dir}", flush=True)
    if (PROGRESS is not None or checkpoint is not None) and len(done) < len(records):
        _preload_models(args)

    stop_file = Path(args.stop_file) if args.stop_file else None
    if stop_file is not None and stop_file.exists():
        stop_file.unlink()
        print(f"[semantic] removed stale stop file from an earlier session: {stop_file}", flush=True)
    budget_seconds = float(args.time_budget_hours or 0.0) * 3600.0
    started = time.monotonic()

    outputs: list[dict[str, Any]] = []
    matrices: list[dict[str, Any]] = []
    for i, record in enumerate(records, 1):
        if (i - 1) in done:
            continue
        if PROGRESS is not None:
            PROGRESS.begin_record(i, record)
        output, matrix = compute_record(record, args, cfg)
        if checkpoint is not None:
            checkpoint.save(i - 1, record.get("record_id"), output, matrix)
            done.add(i - 1)
        else:
            outputs.append(output)
            matrices.append(matrix)
        if PROGRESS is not None:
            PROGRESS.end_record()
        if i % 5 == 0:
            print(f"[semantic] processed {i}/{len(records)}", flush=True)
        if checkpoint is not None and len(done) < len(records):
            reason = None
            if stop_file is not None and stop_file.exists():
                stop_file.unlink()
                reason = "Anhalten angefordert (Stop-Datei)"
            elif budget_seconds and time.monotonic() - started >= budget_seconds:
                reason = f"Zeitbudget von {args.time_budget_hours:g} h erreicht"
            if reason:
                message = f"{reason}. {len(done)} von {len(records)} Papers sind gesichert; erneut starten, um fortzusetzen."
                print(f"[semantic] PAUSED: {message}", flush=True)
                if PROGRESS is not None:
                    PROGRESS.close("paused", message)
                raise SystemExit(EXIT_PAUSED)

    if checkpoint is not None:
        # Rebuild the full result in input order from the per-record files. The
        # score matrix is streamed to disk so memory holds only the candidates.
        matrix_path = out / "phase2_semantic_score_matrix.jsonl"
        with matrix_path.open("w", encoding="utf-8") as mf:
            for idx, record in enumerate(records):
                if PROGRESS is not None and (idx % 25 == 0 or idx == len(records) - 1):
                    PROGRESS.set_state("finalizing", "load_checkpoint", f"{idx + 1}/{len(records)}")
                payload = checkpoint.load(idx, record.get("record_id"))
                if payload is None:
                    output, matrix = compute_record(record, args, cfg)
                    checkpoint.save(idx, record.get("record_id"), output, matrix)
                else:
                    output, matrix = payload["output"], payload["matrix"]
                outputs.append(output)
                mf.write(json.dumps(matrix, ensure_ascii=False) + "\n")
                del payload, matrix

    _progress_state("finalizing", "write_outputs")
    flat: list[dict[str, Any]] = []
    report: list[dict[str, Any]] = []
    for output in outputs:
        flat.extend({"record_id": output["record_id"], "title": output.get("title"), **w} for w in output["windows"])
        report.append(_report_row(output))

    save_jsonl(out / "phase2_semantic_candidates.jsonl", outputs)
    save_jsonl(out / "phase2_semantic_windows.jsonl", outputs)
    if checkpoint is None:
        save_jsonl(out / "phase2_semantic_score_matrix.jsonl", matrices)
    save_jsonl(out / "phase2_semantic_candidates_flat.jsonl", flat)
    columns = [
        "record_id", "title", "coverage_status", "coverage_reasons", "chunks_scored", "query_families", "candidates",
        "pages_selected", "middle_candidates", "first_anchor_pages", "first_anchor_candidate_ratio", "group_candidate_counts",
        "group_rescue_added", "group_rescue_shortfalls", "middle_rescue_added", "middle_rescue_shortfalls",
        "post_cap_group_shortfalls", "post_cap_middle_shortfalls", "candidate_cap", "mandatory_candidate_overflow",
        "highest_omitted_candidate_score", "backend", "dense_used", "query_profile", "embedding_model", "reranker_model",
        "retrieval_config_version", "retrieval_config_sha256", "reranker_saturation_warning_families", "auto_continue", "auto_reason",
    ]
    write_xlsx(report, out / "phase2_semantic_candidates_report.xlsx", [(k, k) for k in columns], sheet_name="semantic_coverage")
    write_xlsx(flat, out / "phase2_semantic_candidates_flat.xlsx", [(k, k) for k in [
        "record_id", "title", "window_id", "source_chunk_id", "page", "section_hint", "document_quarter", "rq_hint",
        "matched_query_families", "matched_query_ids", "matched_queries", "score", "score_breakdown", "selection_reasons",
        "previous_chunk_id", "next_chunk_id", "text",
    ]], sheet_name="semantic_candidates")
    write_review_bundle(
        outputs, out, step_id="phase2_semantic_candidates", next_step="phase2_evidence_atoms",
        auto_decision=lambda r: (bool((r.get("stats") or {}).get("coverage_status") in {"PASS", "RETRIEVAL_DEGRADED"} and r.get("windows")), ";".join((r.get("stats") or {}).get("coverage_reasons") or []) or "semantic candidates available"),
        context_fields=[
            "stats.coverage_status", "stats.coverage_reasons", "stats.chunks_scored", "stats.query_families", "stats.candidates", "stats.pages_selected",
            "stats.middle_candidates", "stats.first_anchor_candidate_ratio", "stats.group_candidate_counts", "stats.group_rescue_shortfalls",
            "stats.middle_rescue_shortfalls", "stats.post_cap_group_shortfalls", "stats.post_cap_middle_shortfalls", "stats.backend", "stats.dense_used",
            "stats.retrieval_config_version", "stats.retrieval_config_sha256",
        ],
    )
    summary = write_validation_artifacts(
        input_path=out / "phase2_semantic_candidates.jsonl", model_name="semantic_candidates_record",
        output_dir=out / "validation", prefix="phase2_semantic_candidates",
    )
    print(json.dumps({
        "records": len(outputs), "candidates": len(flat), "config": args.retrieval_config,
        "config_version": cfg.get("config_version"), "config_sha256": file_sha256(args.retrieval_config), "validation": summary,
    }, ensure_ascii=False, indent=2))
    if summary.get("invalid"):
        raise RuntimeError(f"Semantic candidate validation failed: {summary}")
    if PROGRESS is not None:
        PROGRESS.close("completed", f"{len(outputs)} Papers verarbeitet, {len(flat)} Kandidaten.")


if __name__ == "__main__":
    main()
