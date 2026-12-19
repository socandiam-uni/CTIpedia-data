#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from slr_review import write_review_bundle


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8-sig") as f:
        for line_no, line in enumerate(f, 1):
            if not line.strip():
                continue
            obj = json.loads(line)
            if not isinstance(obj, dict):
                raise ValueError(f"line {line_no} is not an object: {path}")
            rows.append(obj)
    return rows


def nested_get(row: dict[str, Any], path: str) -> Any:
    cur: Any = row
    for part in path.split("."):
        if not isinstance(cur, dict):
            return None
        cur = cur.get(part)
    return cur


def normalize_name(path: str) -> str:
    return path.replace(".", "__").replace("-", "_")


def truthy(value: Any, yes_values: set[str]) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    return str(value).strip().lower() in yes_values


def main() -> None:
    ap = argparse.ArgumentParser(description="Create a standard CTIpedia protected review workbook for any record-level JSONL.")
    ap.add_argument("--input-jsonl", required=True)
    ap.add_argument("--output-dir", required=True)
    ap.add_argument("--step-id", required=True)
    ap.add_argument("--next-step", required=True)
    ap.add_argument("--filename-prefix")
    ap.add_argument("--auto-path", help="Nested dotted path controlling the automatic decision. Default: retain unless pipeline_continue=false.")
    ap.add_argument("--yes-value", action="append", default=[], help="Value treated as YES for --auto-path; repeatable.")
    ap.add_argument("--context-field", action="append", default=[], help="Nested dotted field copied into the review sheet; repeatable.")
    ap.add_argument("--default-auto", choices=["YES", "NO"], default="YES")
    args = ap.parse_args()

    inp = Path(args.input_jsonl)
    rows = read_jsonl(inp)
    yes_values = {str(x).strip().lower() for x in args.yes_value} or {"true", "yes", "1", "include_candidate", "maybe_fulltext"}

    # Preserve the source rows byte-for-byte at the semantic JSON level so the
    # workbook source hash can be verified when the review is applied.  The
    # review writer resolves dotted context paths itself.
    context_names = list(dict.fromkeys(args.context_field))

    def auto_decision(row: dict[str, Any]) -> tuple[bool, str]:
        if row.get("pipeline_continue") is False:
            return False, str(row.get("pipeline_stop_reason") or "stopped by previous reviewed step")
        if args.auto_path:
            value = nested_get(row, args.auto_path)
            keep = truthy(value, yes_values)
            return keep, f"automatic decision from {args.auto_path}={value!r}"
        keep = args.default_auto == "YES"
        return keep, "retained for manual review" if keep else "stopped by configured default"

    xlsx, jsonl = write_review_bundle(
        rows,
        args.output_dir,
        step_id=args.step_id,
        next_step=args.next_step,
        auto_decision=auto_decision,
        context_fields=context_names,
        filename_prefix=args.filename_prefix,
    )
    result = {
        "input_jsonl": str(inp.resolve()),
        "records": len(rows),
        "review_xlsx": str(xlsx.resolve()),
        "review_template_jsonl": str(jsonl.resolve()),
        "step_id": args.step_id,
    }
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
