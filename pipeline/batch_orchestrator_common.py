#!/usr/bin/env python3
from __future__ import annotations

import hashlib
import json
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, TypeVar

T = TypeVar("T")
PART_RE = re.compile(r"batch_(?:output|errors)_part_(\d+)\.jsonl$")


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def pid_alive(pid: int) -> bool:
    """Is the process running? Windows asks OpenProcess/GetExitCodeProcess (os.kill(pid, 0) would end it there)."""
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return ctypes.get_last_error() == 5  # ERROR_ACCESS_DENIED: it exists but belongs to someone else
        try:
            code = wintypes.DWORD()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return True
            return code.value == 259  # STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def process_start_token(pid: int) -> str | None:
    """When the process with this pid started, as an opaque text; None if that cannot be read (21.11.2026).

    A pid alone does not name a process: Windows hands pids out again, above all after a restart. Together with the
    start time it does. Windows: creation time from GetProcessTimes. Linux: boot id plus start tick from /proc."""
    if pid <= 0:
        return None
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.OpenProcess.restype = wintypes.HANDLE
            kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
            kernel32.GetProcessTimes.restype = wintypes.BOOL
            kernel32.GetProcessTimes.argtypes = (wintypes.HANDLE,) + (ctypes.POINTER(wintypes.FILETIME),) * 4
            kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
            handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
            if not handle:
                return None
            try:
                times = [wintypes.FILETIME() for _ in range(4)]
                if not kernel32.GetProcessTimes(handle, *[ctypes.byref(t) for t in times]):
                    return None
                created = (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime
                return f"nt:{created}"
            finally:
                kernel32.CloseHandle(handle)
        except Exception:
            return None
    try:
        stat = Path(f"/proc/{pid}/stat").read_text(encoding="ascii", errors="replace")
        start_ticks = stat[stat.rindex(")") + 2:].split()[19]  # field 22 (starttime); the name in () may hold spaces
        boot = Path("/proc/sys/kernel/random/boot_id").read_text(encoding="ascii").strip()
        return f"linux:{boot}:{start_ticks}"
    except Exception:
        return None


def system_boot_epoch() -> float | None:
    """When this computer was last started (seconds since 1970), None if unknown."""
    try:
        if os.name == "nt":
            import ctypes
            kernel32 = ctypes.WinDLL("kernel32")
            kernel32.GetTickCount64.restype = ctypes.c_ulonglong
            return time.time() - kernel32.GetTickCount64() / 1000.0
        return time.time() - float(Path("/proc/uptime").read_text(encoding="ascii").split()[0])
    except Exception:
        return None


def _iso_epoch(value: Any) -> float | None:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return None


def lock_owner_running(owner: dict[str, Any]) -> bool:
    """Is the process that wrote this lock still running? A lock written before the computer was last started is
    stale. A lock with a start time must match the running process with that pid; a lock without one (written before
    21.11.2026) falls back to the pid."""
    pid = int(owner.get("pid") or 0)
    if not pid or not pid_alive(pid):
        return False
    written, boot = _iso_epoch(owner.get("started_at_utc")), system_boot_epoch()
    if written is not None and boot is not None and written < boot - 300:
        return False  # no process outlives a restart; 5 min margin for clock adjustments
    recorded = owner.get("process_start")
    if not recorded:
        return True
    current = process_start_token(pid)
    if current is None:
        # Windows: the writer of a lock with a start time was a process of this user, which can always be opened; a pid
        # that refuses access now belongs to another user or the system. Any other reason to have no start time
        # (an error here) trusts the pid, so a running orchestrator is never taken over by mistake.
        return not (os.name == "nt" and _nt_access_denied(pid))
    return current == recorded


def _nt_access_denied(pid: int) -> bool:
    try:
        import ctypes
        from ctypes import wintypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
        handle = kernel32.OpenProcess(0x1000, False, pid)
        if handle:
            kernel32.CloseHandle(handle)
            return False
        return ctypes.get_last_error() == 5
    except Exception:
        return False


class WorkDirLock:
    """One orchestrator per batch work folder (16.11.2026: the runner starts the RQ1/RQ2/RQ3 batches side by side).

    A second process for the same folder waits until the first has finished instead of submitting or downloading
    the same parts at the same time; a lock left by a process that no longer runs is taken over.
    21.11.2026 (full run): the lock also records when its process started. A pid that Windows has handed to another
    program since (e.g. after the PC was off) no longer counts as the owner; before, the orchestrator would have waited
    for that program forever."""

    def __init__(self, path: Path, *, wait_seconds: float = 60.0, log: Callable[[str], None] = print) -> None:
        self.path = path
        self.wait_seconds = wait_seconds
        self.log = log
        self.held = False

    def _owner_record(self) -> dict[str, Any]:
        try:
            rec = json.loads(self.path.read_text(encoding="utf-8"))
            return rec if isinstance(rec, dict) else {}
        except (OSError, ValueError):
            return {}

    def _owner(self) -> int:
        try:
            return int(self._owner_record().get("pid") or 0)
        except (ValueError, TypeError):
            return 0

    def acquire(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        announced = False
        while True:
            try:
                fd = os.open(str(self.path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                record = self._owner_record()
                owner = self._owner()
                if owner == os.getpid():
                    self.held = True
                    return
                if owner and lock_owner_running(record):
                    if not announced:
                        self.log(f"[wait] another orchestrator (pid {owner}) works on {self.path.parent}; waiting until it has finished")
                        announced = True
                    time.sleep(self.wait_seconds)
                    continue
                if owner:
                    self.log(f"[lock] taking over the lock of pid {owner} (started {record.get('started_at_utc') or '?'}): that process no longer runs")
                try:
                    self.path.unlink()  # left by a process that no longer runs
                except FileNotFoundError:
                    pass
                continue
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(json.dumps({"pid": os.getpid(), "started_at_utc": utc_now_iso(), "process_start": process_start_token(os.getpid())}))
            self.held = True
            return

    def release(self) -> None:
        if self.held and self._owner() in (0, os.getpid()):
            try:
                self.path.unlink()
            except FileNotFoundError:
                pass
        self.held = False

    def __enter__(self) -> "WorkDirLock":
        self.acquire()
        return self

    def __exit__(self, *exc: Any) -> None:
        self.release()


def atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def atomic_write_json(path: Path, obj: Any) -> None:
    atomic_write_text(path, json.dumps(obj, indent=2, ensure_ascii=False) + "\n")


def read_json(path: Path) -> dict[str, Any]:
    try:
        obj = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise SystemExit(f"Cannot read JSON file {path}: {exc}") from exc
    if not isinstance(obj, dict):
        raise SystemExit(f"Expected JSON object in {path}")
    return obj


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8-sig") as f:
        for line_no, line in enumerate(f, 1):
            if not line.strip():
                continue
            try:
                obj = json.loads(line)
            except Exception as exc:
                raise SystemExit(f"Invalid JSONL at {path}:{line_no}: {exc}") from exc
            if not isinstance(obj, dict):
                raise SystemExit(f"Expected JSON object at {path}:{line_no}")
            obj["__source_line_no"] = line_no
            rows.append(obj)
    return rows


def write_jsonl(path: Path, rows: Iterable[dict[str, Any]], *, strip_internal: bool = True) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    count = 0
    with tmp.open("w", encoding="utf-8") as w:
        for row in rows:
            out = {k: v for k, v in row.items() if not (strip_internal and k.startswith("__"))}
            w.write(json.dumps(out, ensure_ascii=False, separators=(",", ":")) + "\n")
            count += 1
    tmp.replace(path)
    return count


def custom_id_of(row: dict[str, Any]) -> str | None:
    cid = row.get("custom_id")
    if cid is None:
        return None
    text = str(cid).strip()
    return text or None


def validate_unique_custom_ids(rows: list[dict[str, Any]], *, label: str) -> list[str]:
    errors: list[str] = []
    seen: dict[str, int] = {}
    for row in rows:
        line_no = int(row.get("__source_line_no", 0) or 0)
        cid = custom_id_of(row)
        if not cid:
            errors.append(f"{label}: line {line_no}: missing/blank custom_id")
            continue
        if cid in seen:
            errors.append(f"{label}: duplicate custom_id {cid!r} at lines {seen[cid]} and {line_no}")
        else:
            seen[cid] = line_no
    return errors


def part_number(path: Path) -> int:
    m = PART_RE.search(path.name)
    if not m:
        raise ValueError(f"Cannot determine part number from {path.name}")
    return int(m.group(1))


def sorted_part_files(paths: Iterable[Path]) -> list[Path]:
    return sorted(paths, key=lambda p: (part_number(p), p.name))


def jsonable(obj: Any) -> Any:
    if obj is None:
        return None
    if hasattr(obj, "model_dump"):
        return obj.model_dump()
    if hasattr(obj, "dict"):
        return obj.dict()
    return obj


def request_counts_dict(batch: Any) -> dict[str, int]:
    raw = jsonable(getattr(batch, "request_counts", None)) or {}
    return {
        "total": int(raw.get("total", 0) or 0),
        "completed": int(raw.get("completed", 0) or 0),
        "failed": int(raw.get("failed", 0) or 0),
    }


def require_api_key() -> None:
    if not os.environ.get("OPENAI_API_KEY", "").strip():
        raise SystemExit("OPENAI_API_KEY is not set in the environment.")


def build_openai_client(*, max_retries: int = 5, timeout_seconds: float = 120.0):
    require_api_key()
    try:
        from openai import OpenAI  # type: ignore
    except Exception as exc:
        raise SystemExit(
            "The official OpenAI Python package is required. Install with: python -m pip install -U openai"
        ) from exc
    return OpenAI(max_retries=max_retries, timeout=timeout_seconds)


def retry_call(
    fn: Callable[[], T],
    *,
    attempts: int = 5,
    base_seconds: float = 2.0,
    label: str = "API call",
) -> T:
    if attempts < 1:
        raise ValueError("attempts must be >= 1")
    last: Exception | None = None
    for attempt in range(1, attempts + 1):
        try:
            return fn()
        except Exception as exc:  # SDK exception classes can vary by version
            last = exc
            if attempt >= attempts:
                break
            sleep_s = base_seconds * (2 ** (attempt - 1))
            print(f"[retry] {label} failed ({type(exc).__name__}: {exc}); retry in {sleep_s:.1f}s")
            time.sleep(sleep_s)
    assert last is not None
    raise last


def response_status_code(row: dict[str, Any]) -> int | None:
    response = row.get("response")
    if isinstance(response, dict):
        code = response.get("status_code")
        try:
            return int(code) if code is not None else None
        except Exception:
            return None
    return None


def unusable_response_reason(row: dict[str, Any]) -> str | None:
    """Why an HTTP-200 answer is not usable, or None (rc4, finding G5).

    A Responses API body with status "incomplete" (e.g. max_output_tokens reached, the JSON
    is cut off) or a refusal item counted as success before rc4; the import then failed on
    the whole stage. Such rows are now failures and go into the retry requests.
    """
    body = (row.get("response") or {}).get("body") if isinstance(row.get("response"), dict) else None
    if not isinstance(body, dict):
        return None
    if str(body.get("status") or "") == "incomplete":
        reason = str((body.get("incomplete_details") or {}).get("reason") or "unknown")
        return f"incomplete:{reason}"
    for item in body.get("output") or []:
        for content in (item.get("content") or []) if isinstance(item, dict) else []:
            if isinstance(content, dict) and content.get("type") == "refusal":
                return "refusal"
    return None


def classify_batch_result_row(row: dict[str, Any]) -> str:
    """Return success|failure|unknown for a Batch output/error JSON object."""
    if row.get("error") not in (None, {}, []):
        return "failure"
    code = response_status_code(row)
    if code is not None:
        if 200 <= code < 300 and unusable_response_reason(row):
            return "failure"
        return "success" if 200 <= code < 300 else "failure"
    # Error-file records may expose only an error object; successful output records normally have response.
    if isinstance(row.get("response"), dict):
        return "success"
    return "unknown"


def request_body_model(row: dict[str, Any]) -> str | None:
    body = row.get("body")
    if isinstance(body, dict) and body.get("model"):
        return str(body["model"])
    return None
