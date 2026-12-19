#!/usr/bin/env python3
from __future__ import annotations

import argparse
from pathlib import Path

from slr_core import load_jsonl


def assert_formal_metadata_pass(records: list[dict]) -> None:
    invalid = []
    for record in records:
        meta = record.get("formal_metadata") or {}
        status = meta.get("formal_eligibility_status")
        if status != "PASS":
            invalid.append({
                "record_id": record.get("record_id"),
                "status": status,
                "year_raw": meta.get("year_raw", record.get("year")),
                "year_verified": meta.get("year_verified"),
            })
    if invalid:
        raise ValueError(
            "Input master is not compatible with the deterministic publication-year gate. "
            "Every record must have formal_metadata.formal_eligibility_status=PASS. "
            f"invalid_count={len(invalid)} sample={invalid[:20]}"
        )


def main() -> None:
    ap = argparse.ArgumentParser(description="Assert that a Phase-1 master has passed the deterministic publication-year gate.")
    ap.add_argument("--input-jsonl", required=True)
    args = ap.parse_args()
    records = load_jsonl(Path(args.input_jsonl))
    assert_formal_metadata_pass(records)
    print(f"formal_metadata_pass_assertion: PASS ({len(records)} records)")


if __name__ == "__main__":
    main()
