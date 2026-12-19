#!/usr/bin/env python3
from __future__ import annotations

import csv
import json
import tempfile
from pathlib import Path

from openpyxl import Workbook

from review_guides import render_guide
from slr_core import build_openai_responses_request


def test_runtime_request() -> None:
    body = build_openai_responses_request(
        "system", "user", "test_schema",
        {"type": "object", "properties": {}, "additionalProperties": False, "required": []},
        "gpt-5.6-luna",
    )
    assert body["reasoning"]["effort"] == "medium"
    assert body["store"] is False
    assert "temperature" not in body
    assert "top_p" not in body
    assert "seed" not in body
    assert "service_tier" not in body

    try:
        build_openai_responses_request(
            "system", "user", "test_schema",
            {"type": "object", "properties": {}, "additionalProperties": False, "required": []},
            "some-model-latest",
        )
    except ValueError:
        pass
    else:
        raise AssertionError("latest model aliases must be rejected")


def test_runtime_profile_and_manifest() -> None:
    root = Path(__file__).resolve().parents[1]
    profile = json.loads((root / "pipeline" / "API_RUNTIME_PROFILE_v4.json").read_text(encoding="utf-8"))
    assert profile["reasoning_effort"] == "medium"
    assert profile["models"]["phase1"] == "gpt-6-luna"
    assert profile["models"]["phase2"] == "gpt-6.1-terra"  # v4.1 D42 (19.11.2026); A/B 09.11.2026 R6 had kept gpt-5.6-terra
    manifest = root / "protocol" / "M2_open_coding_pilot_24_manifest.csv"
    with manifest.open("r", encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 24
    assert len({r["record_id"] for r in rows}) == 24


def test_human_guide_obligations() -> None:
    with tempfile.TemporaryDirectory() as td:
        xlsx = Path(td) / "phase3_rq1_extraction_review.xlsx"
        wb = Workbook()
        ws = wb.active
        ws.title = "review"
        ws.append([
            "record_id", "reviewer_action", "reviewer_reason", "reviewer_name",
            "reviewer_timestamp", "reviewer_instance_action", "reviewer_corrected_codes",
        ])
        ws.append(["R1", "PENDING", "", "", "", "PENDING", ""])
        wb.save(xlsx)
        guide = render_guide(xlsx, step_id="phase3_rq1_extraction")
        assert "Pflicht / wann?" in guide
        assert "jede ungelöste Record-Zeile" in guide
        # pipes inside Markdown table cells are escaped by the guide renderer
        assert "ACCEPT \\| MODIFY \\| REEXTRACT \\| EXCLUDE \\| PENDING" in guide
        assert "Nur bei MODIFY: valides JSON" in guide


def test_powershell_scripts_parse_on_windows_powershell_51() -> None:
    """Windows PowerShell 5.1 reads BOM-less .ps1 files as ANSI (cp1252).

    A UTF-8 em dash (E2 80 94) then contains 0x94, which cp1252 maps to a right
    double quotation mark that PowerShell treats as a string delimiter, so the
    runner fails to parse. Scripts must be ASCII-only or carry a UTF-8 BOM.
    """
    from pathlib import Path
    for script in sorted(Path(__file__).resolve().parent.glob("*.ps1")):
        data = script.read_bytes()
        if data.startswith(b"\xef\xbb\xbf"):
            continue
        bad = [i for i, b in enumerate(data) if b > 127]
        assert not bad, f"{script.name}: non-ASCII byte at offset {bad[0]} without UTF-8 BOM (breaks Windows PowerShell 5.1)"


def main() -> None:
    test_runtime_request()
    test_runtime_profile_and_manifest()
    test_human_guide_obligations()
    test_powershell_scripts_parse_on_windows_powershell_51()
    print({"status": "PASS", "scope": "L2/L7 tooling + human guidance", "api_calls": 0})


if __name__ == "__main__":
    main()
