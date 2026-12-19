#!/usr/bin/env python3
"""Take over the automatic recommendation for review rows that are still PENDING ([A]).

Filled rows are marked as automatic: reviewer_name is AUTO_ACCEPTED and the reason
names the person who chose [A] and the automatic reason. The review apply records
them as source "auto_accepted", so they are never counted as human review.

Rows flagged human_decision_required (e.g. Phase-2 MANUAL_PENDING, or an RQ1 definition whose
model class contradicts the deterministic gate) stay PENDING and must be decided by a person;
--all fills them too (L2 stability replay only). In Rejected_Definitions, ACCEPT keeps a
rejected candidate rejected.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone

from openpyxl import load_workbook

from pipeline_contracts import AUTO_ACCEPT_REVIEWER

INSTANCE_SHEETS = [
    "Definition_Instances", "Rejected_Definitions", "Lineage_Instances", "Boundary_Instances",
    "Process_Instances", "Process_Relations", "Field_Evolution_Instances", "Bridges",
]


def _truthy(value: object) -> bool:
    return value is True or str(value or "").strip().lower() in {"true", "1", "yes"}


def main() -> None:
    ap = argparse.ArgumentParser(description="Copy automatic CTIpedia recommendations into pending reviewer actions, marked as automatic.")
    ap.add_argument("--review-file", required=True)
    ap.add_argument("--reviewer-name", required=True, help="Person who chose [A]; written into the reason, not as reviewer.")
    ap.add_argument("--all", action="store_true", help="Also fill rows that require a human decision (L2 stability replay only).")
    args = ap.parse_args()
    wb = load_workbook(args.review_file)
    ws = wb["review_decisions"]
    headers = {str(ws.cell(1, c).value): c for c in range(1, ws.max_column + 1)}
    required = {"auto_recommendation", "reviewer_action", "reviewer_name", "reviewer_timestamp"}
    missing = required - set(headers)
    if missing:
        raise ValueError(f"review workbook lacks required v5 columns: {sorted(missing)}")
    changed = 0
    left_for_human = 0
    now = datetime.now(timezone.utc).isoformat()
    for r in range(2, ws.max_row + 1):
        current = str(ws.cell(r, headers["reviewer_action"]).value or "").strip().upper()
        author = str(ws.cell(r, headers.get("author_override_action", 0)).value or "").strip().upper() if headers.get("author_override_action") else "PENDING"
        if current not in {"", "PENDING"} or author not in {"", "PENDING"}:
            continue
        if not args.all and "human_decision_required" in headers and _truthy(ws.cell(r, headers["human_decision_required"]).value):
            left_for_human += 1
            continue
        auto = str(ws.cell(r, headers["auto_recommendation"]).value or "").strip().upper()
        if auto not in {"ACCEPT", "EXCLUDE", "REEXTRACT", "MODIFY"}:
            raise ValueError(f"row {r}: invalid automatic recommendation {auto!r}")
        # The automatic repair parameters travel with the action (rc4): 08b REEXTRACT with its
        # rescue action, 25b MODIFY with its zero-result adjudication and routes.
        for auto_col, review_col in (("auto_repair_action", "review_repair_action"),
                                     ("auto_zero_result_action", "review_zero_result_action"),
                                     ("auto_disposition", "review_disposition"),
                                     ("auto_analytic_routes", "review_analytic_routes")):
            if auto_col in headers and review_col in headers:
                value = str(ws.cell(r, headers[auto_col]).value or "").strip()
                if value and not str(ws.cell(r, headers[review_col]).value or "").strip():
                    ws.cell(r, headers[review_col], value)
        ws.cell(r, headers["reviewer_action"], auto)
        ws.cell(r, headers["reviewer_name"], AUTO_ACCEPT_REVIEWER)
        ws.cell(r, headers["reviewer_timestamp"], now)
        if "reviewer_reason" in headers and not str(ws.cell(r, headers["reviewer_reason"]).value or "").strip():
            auto_reason = str(ws.cell(r, headers["auto_reason"]).value or "").strip() if "auto_reason" in headers else ""
            ws.cell(r, headers["reviewer_reason"], f"Automatic recommendation taken over without row review ([A] by {args.reviewer_name}): {auto_reason}".strip())
        changed += 1
    instance_changed = 0
    for sheet_name in INSTANCE_SHEETS:
        if sheet_name not in wb.sheetnames:
            continue
        sheet = wb[sheet_name]
        ih = {str(sheet.cell(1, c).value): c for c in range(1, sheet.max_column + 1)}
        if "reviewer_instance_action" not in ih:
            continue
        for r in range(2, sheet.max_row + 1):
            current = str(sheet.cell(r, ih["reviewer_instance_action"]).value or "").strip().upper()
            if current in {"", "PENDING"} and not args.all and "human_decision_required" in ih and _truthy(sheet.cell(r, ih["human_decision_required"]).value):
                left_for_human += 1
                continue
            if current in {"", "PENDING"}:
                sheet.cell(r, ih["reviewer_instance_action"], "ACCEPT")
                if "reviewer_name" in ih:
                    sheet.cell(r, ih["reviewer_name"], AUTO_ACCEPT_REVIEWER)
                if "reviewer_timestamp" in ih:
                    sheet.cell(r, ih["reviewer_timestamp"], now)
                instance_changed += 1
    wb.save(args.review_file)
    print(f"record_rows_filled={changed} instance_rows_filled={instance_changed} rows_left_for_human_decision={left_for_human}")


if __name__ == "__main__":
    main()
