#!/usr/bin/env python3
"""Check before the run gets there whether the OpenAI Batch API accepts the run's non-ASCII custom_ids (21.11.2026).

Full run full_v4_1: four record IDs in the Phase-1 batch carry a raw character from their title (01294 en dash,
01395 em dash, 02751 U+ABCD, 03910 U+2010); no earlier run sent such an ID. The OpenAI guide sets no rule for the
characters of a custom_id. If the API rejected one, the whole part would fail its validation and the orchestrator
would stop sending further parts, so this probe asks the API once, outside the run:

  * it collects every non-ASCII custom_id of the batch parts in --parts-dir (or takes --custom-id),
  * sends them in ONE small batch with a minimal request each (same model as the parts, a few output tokens),
  * waits until the batch has left "validating", then cancels it (at most a few tiny requests are paid),
  * prints ACCEPTED or REJECTED and writes the result as JSON (--out).

Needs OPENAI_API_KEY in the environment, like the run. Touches nothing of the run: own files, own batch.
Exit code 0 = accepted, 2 = rejected, 1 = could not decide (timeout, other error).
"""
from __future__ import annotations

import argparse, json, sys, tempfile, time
from pathlib import Path

from batch_orchestrator_common import atomic_write_json, build_openai_client, jsonable, read_jsonl, utc_now_iso

ACCEPTED_STATES = {"in_progress", "finalizing", "completed", "cancelling", "cancelled", "expired"}


def collect(parts_dir: Path) -> tuple[list[str], str | None]:
    ids: list[str] = []; model = None
    for f in sorted(parts_dir.glob("*_part_*.jsonl")):
        for row in read_jsonl(f):
            body = row.get("body") or {}
            model = model or body.get("model")
            cid = str(row.get("custom_id") or "")
            if cid and not cid.isascii() and cid not in ids:
                ids.append(cid)
    return ids, model


def main() -> None:
    for stream in (sys.stdout, sys.stderr):  # a Windows console without UTF-8 must not stop the probe on an ID it prints
        try:
            stream.reconfigure(errors="backslashreplace")
        except Exception:
            pass
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--parts-dir", type=Path, help="parts folder of a batch orchestration (.../batch_orchestration_*/parts)")
    ap.add_argument("--custom-id", action="append", default=[], help="custom_id to test (repeatable); added to the ones from --parts-dir")
    ap.add_argument("--model", default=None, help="model of the probe requests (default: the model of the parts)")
    ap.add_argument("--endpoint", default="/v1/responses")
    ap.add_argument("--out", type=Path, default=None, help="result JSON (default: probe_batch_custom_ids_result.json in the current folder; never inside the run's work folder)")
    ap.add_argument("--timeout-seconds", type=int, default=900)
    ap.add_argument("--poll-seconds", type=float, default=5.0)
    a = ap.parse_args()

    ids: list[str] = []; model = a.model
    if a.parts_dir:
        found, part_model = collect(a.parts_dir)
        ids += found; model = model or part_model
    for cid in a.custom_id:
        if cid not in ids:
            ids.append(cid)
    out = a.out or (Path.cwd() / "probe_batch_custom_ids_result.json")
    result: dict = {"version": "probe_batch_custom_ids_v1", "checked_at_utc": utc_now_iso(), "custom_ids": ids, "model": model}
    if not ids:
        result["verdict"] = "NOTHING_TO_TEST"; atomic_write_json(out, result)
        print("No non-ASCII custom_id found - nothing to test."); return
    if not model:
        raise SystemExit("No model: pass --model or a --parts-dir with batch parts.")
    # one ASCII control request: if it is rejected too, the cause is not the characters
    probe_ids = ["probe_ascii_control"] + ids
    rows = [{"custom_id": cid, "method": "POST", "url": a.endpoint,
             "body": {"model": model, "input": "Reply with the single word OK.", "max_output_tokens": 32}} for cid in probe_ids]
    client = build_openai_client(max_retries=3, timeout_seconds=120)
    with tempfile.TemporaryDirectory(prefix="cti_probe_") as td:
        f = Path(td) / "probe_custom_ids.jsonl"
        f.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
        with f.open("rb") as fh:
            uploaded = client.files.create(file=fh, purpose="batch")
    batch = client.batches.create(input_file_id=uploaded.id, endpoint=a.endpoint, completion_window="24h",
                                  metadata={"purpose": "ctipedia custom_id probe"})
    result.update({"input_file_id": uploaded.id, "batch_id": batch.id})
    print(f"Probe batch {batch.id}: {len(probe_ids)} requests ({len(ids)} non-ASCII custom_ids + 1 control), waiting for validation ...", flush=True)
    deadline = time.monotonic() + a.timeout_seconds; status = str(getattr(batch, "status", ""))
    while status in ("validating", "") and time.monotonic() < deadline:
        time.sleep(a.poll_seconds)
        batch = client.batches.retrieve(batch.id); status = str(getattr(batch, "status", ""))
    result["status_after_validation"] = status
    result["errors"] = jsonable(getattr(batch, "errors", None))
    if status in ACCEPTED_STATES:
        result["verdict"] = "ACCEPTED"
        if status not in ("completed", "cancelled", "cancelling", "expired"):
            try:
                client.batches.cancel(batch.id); result["cancelled"] = True
            except Exception as exc:  # the probe is decided; a failed cancel only means a few tiny requests run
                result["cancelled"] = False; result["cancel_error"] = str(exc)[:300]
    elif status == "failed":
        result["verdict"] = "REJECTED"
    else:
        result["verdict"] = "UNDECIDED"
    atomic_write_json(out, result)
    if result["verdict"] == "ACCEPTED":
        print(f"ACCEPTED: the API validated the batch with the non-ASCII custom_ids (status {status}); probe batch cancelled.")
        print("The run's parts with these IDs can go out unchanged.")
    elif result["verdict"] == "REJECTED":
        print(f"REJECTED: the API failed the probe batch at validation. Errors: {json.dumps(result['errors'], ensure_ascii=True)[:1500]}")
        print("Do not let the run reach these parts; report this result.")
    else:
        print(f"UNDECIDED: batch status {status!r} after {a.timeout_seconds}s; run the probe again later.")
    print(f"Result: {out}")
    sys.exit({"ACCEPTED": 0, "REJECTED": 2}.get(result["verdict"], 1))


if __name__ == "__main__":
    main()
