#!/usr/bin/env python3
from __future__ import annotations

from formal_metadata_gate import (
    FORMAL_EX6_YEAR,
    FORMAL_PASS,
    FORMAL_REVIEW_YEAR,
    annotate_formal_year,
    split_for_phase1,
)
from phase1_screen_tka_v5_8 import _assert_formal_year_gate_pass
from phase2_fulltext_gate_v2_budgeted import _assert_no_formal_ex6_year


def rec(record_id: str, year, title: str = "CTI paper", doi: str | None = None, collections=None):
    return {
        "record_id": record_id,
        "year": year,
        "title": title,
        "doi": doi,
        "zotero": {"collections": collections or []},
    }


def main() -> None:
    records = [
        rec("r_pass", 2024, "CTI paper A", doi="10.1000/a"),
        rec("r_ex6", 2026, "CTI paper B", doi="10.1000/b"),
        # regression: identical generic title, different DOI -> different work, no year transfer
        rec("r_same_title_other_work", 2026, "CTI paper A", doi="10.1000/c"),
        rec(
            "r_ais",
            2026,
            "AIS Electronic Library (AISeL) - Hawaii International Conference on System Sciences 2020 (HICSS-53): CTI Example",
            collections=["AISeLibrary"],
        ),
        rec("r_missing", None),
    ]
    annotated, audit = annotate_formal_year(records, cutoff_year=2025)
    by_id = {r["record_id"]: r for r in annotated}

    assert by_id["r_pass"]["formal_metadata"]["formal_eligibility_status"] == FORMAL_PASS
    assert by_id["r_ex6"]["formal_metadata"]["formal_eligibility_status"] == FORMAL_EX6_YEAR
    assert by_id["r_same_title_other_work"]["formal_metadata"]["formal_eligibility_status"] == FORMAL_EX6_YEAR
    assert by_id["r_ais"]["formal_metadata"]["year_verified"] == 2020
    assert by_id["r_ais"]["formal_metadata"]["formal_eligibility_status"] == FORMAL_PASS
    assert by_id["r_missing"]["formal_metadata"]["formal_eligibility_status"] == FORMAL_REVIEW_YEAR

    eligible, excluded, review = split_for_phase1(annotated)
    assert {r["record_id"] for r in eligible} == {"r_pass", "r_ais"}
    assert {r["record_id"] for r in excluded} == {"r_ex6", "r_same_title_other_work"}
    assert {r["record_id"] for r in review} == {"r_missing"}

    _assert_formal_year_gate_pass(eligible)
    try:
        _assert_formal_year_gate_pass([by_id["r_ex6"]])
    except ValueError:
        pass
    else:
        raise AssertionError("Phase 1 accepted EX6_YEAR record")

    _assert_no_formal_ex6_year(eligible)
    try:
        _assert_no_formal_ex6_year([by_id["r_ex6"]])
    except ValueError:
        pass
    else:
        raise AssertionError("Phase 2 accepted EX6_YEAR record")

    overrides = {
        "r_missing": {
            "year_verified": 2025,
            "year_source": "manual_test",
            "verification_note": "selftest",
        }
    }
    annotated2, _ = annotate_formal_year(records, cutoff_year=2025, overrides=overrides)
    by_id2 = {r["record_id"]: r for r in annotated2}
    assert by_id2["r_missing"]["formal_metadata"]["formal_eligibility_status"] == FORMAL_PASS
    assert by_id2["r_missing"]["formal_metadata"]["year_verified"] == 2025

    print("formal_metadata_gate_selftest: PASS")


if __name__ == "__main__":
    main()
