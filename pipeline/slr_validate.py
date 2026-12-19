from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from typing import Any, Iterator

from pydantic import ValidationError

from slr_core import save_json, save_jsonl, write_xlsx
from slr_models import MODEL_REGISTRY, schema_for, validation_errors_as_strings


def iter_jsonl(path: str | Path) -> Iterator[dict[str, Any]]:
    """Rows with their line number (__line_no), one at a time."""
    with Path(path).open("r", encoding="utf-8-sig") as f:
        for line_no, line in enumerate(f, start=1):
            raw = line.strip()
            if not raw:
                continue
            obj = json.loads(raw)
            obj["__line_no"] = line_no
            yield obj


def read_jsonl(path: str | Path) -> list[dict[str, Any]]:
    return list(iter_jsonl(path))


def validate_rows(rows: list[dict[str, Any]], model_name: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    if model_name not in MODEL_REGISTRY:
        raise KeyError(f"Unknown model_name={model_name}; known={sorted(MODEL_REGISTRY)}")
    model = MODEL_REGISTRY[model_name]
    valid: list[dict[str, Any]] = []
    invalid: list[dict[str, Any]] = []
    for row in rows:
        line_no = row.pop("__line_no", None)
        try:
            parsed = model.model_validate(row)
            valid.append(parsed.model_dump(mode="json"))
        except ValidationError as exc:
            invalid.append({
                "line_no": line_no,
                "record_id": row.get("record_id"),
                "model": model_name,
                "errors": validation_errors_as_strings(exc),
                "raw": row,
            })
    return valid, invalid


def write_validation_artifacts(*, input_path: str | Path, model_name: str, output_dir: str | Path, prefix: str | None = None) -> dict[str, Any]:
    output = Path(output_dir)
    output.mkdir(parents=True, exist_ok=True)
    pref = prefix or model_name
    if model_name not in MODEL_REGISTRY:
        raise KeyError(f"Unknown model_name={model_name}; known={sorted(MODEL_REGISTRY)}")
    # 28.11.2026 (full run): one row at a time. The old version held every row and every validated copy (~3 GB of
    # semantic candidates became ~15 GB); the files are the same.
    save_json(output / f"{pref}_schema.json", schema_for(model_name))
    count = valid_count = 0
    invalid: list[dict[str, Any]] = []
    valid_path = output / f"{pref}_valid.jsonl"
    tmp = valid_path.with_name(f".{valid_path.name}.{os.getpid()}.tmp")  # an unreadable input leaves the old file
    try:
        with tmp.open("w", encoding="utf-8") as vf:
            for row in iter_jsonl(input_path):
                count += 1
                valid, bad = validate_rows([row], model_name)
                for item in valid:
                    vf.write(json.dumps(item, ensure_ascii=False) + "\n")  # slr_core.save_jsonl
                valid_count += len(valid)
                invalid.extend(bad)
        os.replace(tmp, valid_path)
    finally:
        tmp.unlink(missing_ok=True)
    save_jsonl(output / f"{pref}_invalid.jsonl", invalid)
    report_rows = [{
        "input": str(input_path),
        "model": model_name,
        "rows": count,
        "valid": valid_count,
        "invalid": len(invalid),
        "status": "pass" if not invalid else "fail",
    }]
    save_json(output / f"{pref}_validation_summary.json", report_rows[0])
    write_xlsx(report_rows, output / f"{pref}_validation_summary.xlsx", [
        ("input", "input"), ("model", "model"), ("rows", "rows"),
        ("valid", "valid"), ("invalid", "invalid"), ("status", "status"),
    ], sheet_name="summary")
    if invalid:
        flat = []
        for item in invalid:
            for e in item.get("errors") or []:
                flat.append({"line_no": item.get("line_no"), "record_id": item.get("record_id"), "error": e})
        write_xlsx(flat, output / f"{pref}_validation_errors.xlsx", [
            ("line_no", "line_no"), ("record_id", "record_id"), ("error", "error"),
        ], sheet_name="errors")
    return report_rows[0]


def main() -> None:
    ap = argparse.ArgumentParser(description="Validate CTI SLR JSONL artifacts against Pydantic models.")
    ap.add_argument("--input", required=True)
    ap.add_argument("--model", required=True, choices=sorted(MODEL_REGISTRY))
    ap.add_argument("--output-dir", "-o", required=True)
    ap.add_argument("--prefix")
    args = ap.parse_args()
    summary = write_validation_artifacts(input_path=args.input, model_name=args.model, output_dir=args.output_dir, prefix=args.prefix)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if summary["invalid"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
