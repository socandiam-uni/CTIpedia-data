#!/usr/bin/env python3
from __future__ import annotations

"""Evaluate CTIpedia L1 inter-rater agreement and machine-vs-human validity.

Validation v2 reports:
- human-human agreement separately from machine-vs-adjudicated-human validity;
- formal-year, Phase-1 and Phase-2 gates separately;
- precision, recall, specificity, NPV and F1 with Wilson 95% confidence intervals;
- Cohen's kappa, nominal Krippendorff alpha and Gwet AC1 for categorical tasks;
- weighted study-gate validity estimates for the stratified validation sample;
- Phase-3 instance inclusion and evidence-faithfulness metrics.
"""

import argparse
import json
import math
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from openpyxl import load_workbook

from slr_core import load_jsonl, save_json, save_jsonl, write_xlsx

INSTANCE_SHEETS = ["RQ1_Candidates", "RQ2_Candidates", "RQ3_Candidates"]
STUDY_SHEETS = ["Formal_Year", "Phase1_TKA", "Phase2_Fulltext"]


def rows_from_sheet(path: str | Path, sheet: str) -> list[dict[str, Any]]:
    wb = load_workbook(path, read_only=True, data_only=True)
    try:
        if sheet not in wb.sheetnames:
            return []
        # 18.11.2026: one pass; ws.cell(r, c) on a read-only sheet parses the sheet from the top on every call (N^2)
        it = wb[sheet].iter_rows(values_only=True)
        first = next(it, None)
        if first is None:
            return []
        headers = [str(v or "") for v in first]
        out = []
        for values in it:
            values = tuple(values) + (None,) * (len(headers) - len(values))
            row = {headers[c]: values[c] for c in range(len(headers)) if headers[c]}
            if any(v not in (None, "") for v in row.values()):
                out.append(row)
        return out
    finally:
        wb.close()


def metadata(path: str | Path) -> dict[str, str]:
    wb = load_workbook(path, read_only=True, data_only=True)
    try:
        if "_validation_metadata" not in wb.sheetnames:
            raise ValueError(f"missing _validation_metadata: {path}")
        return {str(r[0]): str((r[1] if len(r) > 1 else None) or "") for r in wb["_validation_metadata"].iter_rows(values_only=True) if r and r[0]}
    finally:
        wb.close()


def norm(value: Any) -> str:
    return str(value or "").strip().upper()


def set_value(value: Any) -> set[str]:
    text = str(value or "").replace(",", ";")
    return {x.strip().upper() for x in text.split(";") if x.strip()}


def index(rows: list[dict[str, Any]], key: str) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for row in rows:
        ident = str(row.get(key) or "")
        if not ident:
            continue
        if ident in out:
            raise ValueError(f"duplicate {key}={ident}")
        out[ident] = row
    return out


def _valid_pairs(a: list[str], b: list[str], invalid: set[str] | None = None) -> list[tuple[str, str]]:
    invalid = {"", "PENDING", "UNCLEAR"} if invalid is None else invalid
    return [(x, y) for x, y in zip(a, b) if x not in invalid and y not in invalid]


def cohen_kappa(pairs: list[tuple[str, str]]) -> float | None:
    n = len(pairs)
    if not n:
        return None
    ca = Counter(x for x, _ in pairs); cb = Counter(y for _, y in pairs)
    agreement = sum(x == y for x, y in pairs) / n
    labels = set(ca) | set(cb)
    pe = sum((ca[l] / n) * (cb[l] / n) for l in labels)
    return (agreement - pe) / (1 - pe) if pe < 1 else 1.0


def krippendorff_alpha_nominal(pairs: list[tuple[str, str]]) -> float | None:
    """Nominal alpha for two raters and complete paired observations."""
    n = len(pairs)
    if not n:
        return None
    do = sum(x != y for x, y in pairs) / n
    counts = Counter()
    for x, y in pairs:
        counts[x] += 1; counts[y] += 1
    total = 2 * n
    if total <= 1:
        return None
    de = sum(c * (total - c) for c in counts.values()) / (total * (total - 1))
    if de == 0:
        return 1.0 if do == 0 else None
    return 1 - do / de


def gwet_ac1(pairs: list[tuple[str, str]]) -> float | None:
    n = len(pairs)
    if not n:
        return None
    labels = sorted(set(x for p in pairs for x in p))
    q = len(labels)
    if q <= 1:
        return 1.0
    po = sum(x == y for x, y in pairs) / n
    marg = Counter()
    for x, y in pairs:
        marg[x] += 1; marg[y] += 1
    pi = {l: marg[l] / (2 * n) for l in labels}
    pe = sum(p * (1 - p) for p in pi.values()) / (q - 1)
    return (po - pe) / (1 - pe) if pe < 1 else 1.0


def categorical_metrics(a: list[str], b: list[str], invalid: set[str] | None = None) -> dict[str, Any]:
    pairs = _valid_pairs(a, b, invalid)
    n = len(pairs)
    if not n:
        return {"n": 0, "percent_agreement": None, "cohen_kappa": None, "krippendorff_alpha_nominal": None, "gwet_ac1": None}
    agreement = sum(x == y for x, y in pairs) / n
    vals = {
        "n": n,
        "percent_agreement": agreement,
        "cohen_kappa": cohen_kappa(pairs),
        "krippendorff_alpha_nominal": krippendorff_alpha_nominal(pairs),
        "gwet_ac1": gwet_ac1(pairs),
    }
    return {k: (round(v, 6) if isinstance(v, float) else v) for k, v in vals.items()}


def wilson_ci(successes: float, total: float, z: float = 1.959963984540054) -> list[float] | None:
    if total <= 0:
        return None
    p = successes / total
    den = 1 + z * z / total
    center = (p + z * z / (2 * total)) / den
    half = z * math.sqrt((p * (1 - p) / total) + z * z / (4 * total * total)) / den
    return [round(max(0.0, center - half), 6), round(min(1.0, center + half), 6)]


def binary_metrics(tp: float, fp: float, fn: float, tn: float) -> dict[str, Any]:
    precision_den = tp + fp; recall_den = tp + fn; specificity_den = tn + fp; npv_den = tn + fn
    precision = tp / precision_den if precision_den else None
    recall = tp / recall_den if recall_den else None
    specificity = tn / specificity_den if specificity_den else None
    npv = tn / npv_den if npv_den else None
    f1 = 2 * precision * recall / (precision + recall) if precision is not None and recall is not None and precision + recall else None
    return {
        "tp": round(tp, 6), "fp": round(fp, 6), "fn": round(fn, 6), "tn": round(tn, 6),
        "precision": None if precision is None else round(precision, 6),
        "precision_ci95": wilson_ci(tp, precision_den),
        "recall": None if recall is None else round(recall, 6),
        "recall_ci95": wilson_ci(tp, recall_den),
        "specificity": None if specificity is None else round(specificity, 6),
        "specificity_ci95": wilson_ci(tn, specificity_den),
        "npv": None if npv is None else round(npv, 6),
        "npv_ci95": wilson_ci(tn, npv_den),
        "f1": None if f1 is None else round(f1, 6),
    }


def _compare_sheet_field(path_a: str, path_b: str, sheet: str, key: str, field: str, disagreements: list[dict[str, Any]],
                         invalid: set[str] | None = None) -> dict[str, Any]:
    ia, ib = index(rows_from_sheet(path_a, sheet), key), index(rows_from_sheet(path_b, sheet), key)
    if set(ia) != set(ib):
        raise ValueError(f"reviewer sets differ: {sheet}")
    ids = sorted(ia)
    a = [norm(ia[i].get(field)) for i in ids]; b = [norm(ib[i].get(field)) for i in ids]
    # B8 (05.12.2026): partial double coding. A row one reviewer left empty was not coded by that reviewer (subset
    # design); it is no disagreement. Completeness of the coded rows is checked when the packs are returned
    # (validation_release.py), so an empty cell here never hides a missing answer of a full-coverage reviewer.
    double = 0
    for ident in ids:
        av, bv = norm(ia[ident].get(field)), norm(ib[ident].get(field))
        if not av or not bv:
            continue
        double += 1
        if av != bv:
            disagreements.append({"unit": sheet, "id": ident, "record_id": ia[ident].get("record_id", ident), "field": field, "reviewer_a": av, "reviewer_b": bv})
    return {**categorical_metrics(a, b, invalid), "n_double_coded": double, "n_rows": len(ids)}


def compare_humans(path_a: str, path_b: str, disagreements: list[dict[str, Any]]) -> dict[str, Any]:
    result = {
        "formal_year_eligible": _compare_sheet_field(path_a, path_b, "Formal_Year", "record_id", "reviewer_year_eligible", disagreements),
        "phase1_decision": _compare_sheet_field(path_a, path_b, "Phase1_TKA", "record_id", "reviewer_phase1_decision", disagreements),
        "phase2_disposition": _compare_sheet_field(path_a, path_b, "Phase2_Fulltext", "record_id", "reviewer_phase2_disposition", disagreements),
    }
    # Route-set agreement is reported separately because it is multilabel.
    a2, b2 = index(rows_from_sheet(path_a, "Phase2_Fulltext"), "record_id"), index(rows_from_sheet(path_b, "Phase2_Fulltext"), "record_id")
    ids = sorted(set(a2) & set(b2))
    jaccards, exact = [], 0
    for rid in ids:
        # B8: only rows both reviewers coded (partial double coding)
        if not norm(a2[rid].get("reviewer_phase2_disposition")) or not norm(b2[rid].get("reviewer_phase2_disposition")):
            continue
        sa, sb = set_value(a2[rid].get("reviewer_routes")), set_value(b2[rid].get("reviewer_routes"))
        if not sa and not sb:
            continue
        jaccards.append(len(sa & sb) / len(sa | sb) if sa | sb else 1.0)
        exact += sa == sb
        if sa != sb:  # B8: route sets go to adjudication like every other field
            disagreements.append({"unit": "Phase2_Fulltext", "id": rid, "record_id": rid, "field": "reviewer_routes",
                                  "reviewer_a": ";".join(sorted(sa)), "reviewer_b": ";".join(sorted(sb))})
    result["phase2_routes"] = {
        "n": len(jaccards),
        "mean_jaccard": round(sum(jaccards) / len(jaccards), 6) if jaccards else None,
        "exact_agreement": round(exact / len(jaccards), 6) if jaccards else None,
    }
    for unit in ("RQ1","RQ2","RQ3"):
        sheet = f"{unit}_Candidates"
        result[f"{unit.lower()}_instance_include"] = _compare_sheet_field(path_a, path_b, sheet, "candidate_id", "reviewer_include", disagreements)
        result[f"{unit.lower()}_evidence_support"] = _compare_sheet_field(path_a, path_b, sheet, "candidate_id", "reviewer_evidence_supported", disagreements)
    # re-audit N04: D41 origin of RQ2 instances, human against human
    # (unclear is a category of D41, not a missing answer)
    result["rq2_instance_origin"] = _compare_sheet_field(path_a, path_b, "RQ2_Candidates", "candidate_id", "reviewer_instance_origin", disagreements,
                                                         invalid={"", "PENDING"})
    return result


def _kish_wilson(num_w: float, den_w: float, den_w2: float) -> list[float] | None:
    """Wilson interval for a weighted proportion using Kish's effective sample size.

    Applying the unweighted Wilson formula to inverse-sampling-fraction weighted
    counts treats population-scale totals as if they were observed sample sizes and
    yields intervals that are far too narrow.
    """
    if den_w <= 0 or den_w2 <= 0:
        return None
    n_eff = den_w * den_w / den_w2
    return wilson_ci((num_w / den_w) * n_eff, n_eff)


def weighted_binary_metrics(w: Counter, w2: Counter) -> dict[str, Any]:
    base = binary_metrics(w["tp"], w["fp"], w["fn"], w["tn"])
    base["precision_ci95"] = _kish_wilson(w["tp"], w["tp"] + w["fp"], w2["tp"] + w2["fp"])
    base["recall_ci95"] = _kish_wilson(w["tp"], w["tp"] + w["fn"], w2["tp"] + w2["fn"])
    base["specificity_ci95"] = _kish_wilson(w["tn"], w["tn"] + w["fp"], w2["tn"] + w2["fp"])
    base["npv_ci95"] = _kish_wilson(w["tn"], w["tn"] + w["fn"], w2["tn"] + w2["fn"])
    base["ci_method"] = "Wilson with Kish effective sample size"
    return base


def _gold_bool(value: str, positive: set[str], negative: set[str]) -> bool | None:
    v = norm(value)
    if v in positive:
        return True
    if v in negative:
        return False
    return None


def _weight_map(manifest_path: str | None) -> dict[str, float]:
    if not manifest_path:
        return {}
    rows = load_jsonl(manifest_path)
    return {str(r.get("record_id")): float(r.get("analysis_weight") or 1.0) for r in rows if r.get("record_id")}


def _strata_map(manifest_path: str | None) -> dict[str, str]:
    if not manifest_path:
        return {}
    return {str(r.get("record_id")): str(r.get("validation_stratum") or "") for r in load_jsonl(manifest_path) if r.get("record_id")}


def _answered(value: Any) -> bool:
    return norm(value) not in {"", "PENDING"}


def _coverage_weights(scope: list[str], answered: set[str], weights: dict[str, float], strata: dict[str, str]) -> tuple[dict[str, float], list[str]]:
    """B8 (07.12.2026): within-stratum adjustment for rows the reviewer did not code.

    In a subset design or a time-boxed pack the reviewer codes only part of the sampled rows. The packs present the
    rows in an order that does not depend on the strata (validation_release.py), so the coded rows are a random part
    of each stratum. Each coded row carries its sampling weight times rows-in-sample / rows-coded of its stratum.
    With full coverage the factor is 1 and the estimate is unchanged. Strata without a coded row are returned, because
    the weighted estimate does not represent them.
    """
    n_scope = Counter(strata.get(r, "") for r in scope)
    n_done = Counter(strata.get(r, "") for r in answered)
    adjusted = {r: float(weights.get(r, 1.0)) * n_scope[strata.get(r, "")] / n_done[strata.get(r, "")] for r in answered}
    return adjusted, sorted(s for s in n_scope if not n_done.get(s))


def _binary_gate(auto_rows: dict[str, dict[str, Any]], gold_rows: dict[str, dict[str, Any]], gold_field: str, auto_field: str, positive: set[str], negative: set[str], weights: dict[str, float], strata: dict[str, str] | None = None) -> dict[str, Any]:
    raw = Counter(); weighted = Counter(); weighted2 = Counter()
    scope = [rid for rid in gold_rows if rid in auto_rows]
    answered = {rid for rid in scope if _answered(gold_rows[rid].get(gold_field))}
    adjusted, uncovered = _coverage_weights(scope, answered, weights, strata or {})
    for rid in scope:
        if rid not in answered:
            continue
        gb = _gold_bool(str(gold_rows[rid].get(gold_field) or ""), positive, negative)
        if gb is None:
            continue
        ab = bool(auto_rows[rid].get(auto_field))
        key = "tp" if ab and gb else "fp" if ab and not gb else "fn" if (not ab and gb) else "tn"
        raw[key] += 1
        weighted[key] += adjusted[rid]
        weighted2[key] += adjusted[rid] ** 2
    return {
        "unweighted": binary_metrics(raw["tp"], raw["fp"], raw["fn"], raw["tn"]),
        "weighted_by_inverse_sampling_fraction": weighted_binary_metrics(weighted, weighted2),
        "n_adjudicated": sum(raw.values()),
        "n_in_sample": len(scope), "n_coded": len(answered), "strata_without_coded_rows": uncovered,
    }


INSTANCE_OWN_ORIGINS = {"own_contribution", "legacy_without_origin"}


def _instance_stratum(unit: str, ref: dict[str, Any]) -> str:
    """Sampling stratum of a Phase-3 candidate, recomputed exactly as build_validation_sample.sample_instances drew it."""
    from build_validation_sample import _critical_instance  # noqa: PLC0415
    if unit == "RQ2" and str(ref.get("auto_instance_origin") or "legacy_without_origin") not in INSTANCE_OWN_ORIGINS:
        return "non_own"
    return "critical" if _critical_instance(unit, ref.get("auto_payload") or {}) else "routine"


def _instance_populations(audit: dict[str, Any] | None, unit: str) -> dict[str, int] | None:
    a = ((audit or {}).get("instance_sampling") or {}).get(unit)
    if not a:
        return None
    non_own = int(a.get("non_own_population") or 0)
    critical = int(a.get("critical_population") or 0)
    return {"non_own": non_own, "critical": critical, "routine": int(a["population"]) - non_own - critical}


def _weighted_instances(unit: str, gold: dict[str, dict[str, Any]], auto_by_id: dict[str, dict[str, Any]],
                        audit: dict[str, Any] | None) -> dict[str, Any]:
    """B8 (07.12.2026): Phase-3 precision and evidence support weighted back to the track population.

    Step 32 oversamples deliberately (RQ2 non-own instances up to 15 %, critical instances 30 %). Unweighted, the
    instance figures describe the sample, not the track: in full_v4_1 critical instances are 8 % of RQ3 but 30 % of the
    sample, and non-own instances 62 % of RQ2 but 15 % of the sample. Weight per stratum = population / coded rows.
    """
    pops = _instance_populations(audit, unit)
    if pops is None:
        return {"estimated": False, "reason": "validation_sampling_audit.json not found or without instance_sampling"}
    sampled: Counter = Counter(); coded: Counter = Counter()
    tp: Counter = Counter(); fp: Counter = Counter(); sup: Counter = Counter()
    for cid, row in gold.items():
        if cid not in auto_by_id:
            continue
        s = _instance_stratum(unit, auto_by_id[cid])
        sampled[s] += 1
        inc = norm(row.get("reviewer_include"))
        if not _answered(inc):
            continue
        coded[s] += 1
        if inc == "INCLUDE":
            tp[s] += 1
            sup[s] += norm(row.get("reviewer_evidence_supported")) in {"YES", "PARTIAL"}
        elif inc == "EXCLUDE":
            fp[s] += 1
    w = {s: pops[s] / coded[s] for s in coded if coded[s] and pops.get(s)}
    num = sum(w[s] * tp[s] for s in w); den = sum(w[s] * (tp[s] + fp[s]) for s in w)
    den2 = sum(w[s] ** 2 * (tp[s] + fp[s]) for s in w)
    snum = sum(w[s] * sup[s] for s in w); sden = num; sden2 = sum(w[s] ** 2 * tp[s] for s in w)
    expected = ((audit or {}).get("instance_sampling") or {}).get(unit) or {}
    check = {"critical": expected.get("critical_sample"), "non_own": expected.get("non_own_sample")}
    return {
        "estimated": True,
        "precision": round(num / den, 6) if den else None,
        "precision_ci95": _kish_wilson(num, den, den2),
        "full_or_partial_supported_rate": round(snum / sden, 6) if sden else None,
        "full_or_partial_supported_ci95": _kish_wilson(snum, sden, sden2),
        "ci_method": "Wilson with Kish effective sample size",
        "by_stratum": {s: {"population": pops.get(s), "sampled": sampled[s], "coded": coded[s], "include": tp[s], "exclude": fp[s],
                           "supported": sup[s]} for s in ("non_own", "critical", "routine") if pops.get(s) or sampled[s]},
        "strata_without_coded_rows": sorted(s for s in ("non_own", "critical", "routine") if pops.get(s) and sampled[s] and not coded[s]),
        "stratum_recount_matches_sampling_audit": all(v is None or sampled[k] == int(v) for k, v in check.items()),
    }


def auto_vs_gold(auto_path: str, gold_path: str, manifest_path: str | None, sampling_audit_path: str | None = None) -> dict[str, Any]:
    auto = load_jsonl(auto_path)
    weights = _weight_map(manifest_path)
    strata = _strata_map(manifest_path)
    audit_path = Path(sampling_audit_path) if sampling_audit_path else Path(auto_path).with_name("validation_sampling_audit.json")
    sampling_audit = json.loads(audit_path.read_text(encoding="utf-8")) if audit_path.is_file() else None
    by_unit: dict[str, dict[str, dict[str, Any]]] = defaultdict(dict)
    for row in auto:
        unit, rid = str(row.get("unit") or ""), str(row.get("record_id") or row.get("candidate_id") or "")
        if unit and rid:
            by_unit[unit][rid] = row

    formal_gold = index(rows_from_sheet(gold_path, "Formal_Year"), "record_id")
    p1_gold = index(rows_from_sheet(gold_path, "Phase1_TKA"), "record_id")
    p2_gold = index(rows_from_sheet(gold_path, "Phase2_Fulltext"), "record_id")

    result = {
        "formal_year_eligibility": _binary_gate(by_unit["FORMAL_YEAR"], formal_gold, "reviewer_year_eligible", "auto_eligible", {"YES"}, {"NO"}, weights, strata),
        "phase1_retention": _binary_gate(by_unit["PHASE1"], p1_gold, "reviewer_phase1_decision", "auto_include", {"INCLUDE_CANDIDATE","MAYBE_FULLTEXT"}, {"EXCLUDE"}, weights, strata),
        "phase2_analytic_keep": _binary_gate(by_unit["PHASE2"], p2_gold, "reviewer_phase2_disposition", "auto_analytic_keep", {"ANALYTIC_KEEP"}, {"BACKGROUND_KEEP","EXCLUDED"}, weights, strata),
    }

    # B8 (07.12.2026): only Phase-2 rows the reviewer coded count. Before, an uncoded row (subset design, time-boxed
    # pack) entered the EX2/EX8 and route metrics as "no code" / "no route", i.e. as a negative of the human reference.
    p2_scope = [rid for rid in p2_gold if rid in by_unit["PHASE2"]]
    p2_done = {rid for rid in p2_scope if _answered(p2_gold[rid].get("reviewer_phase2_disposition"))}
    p2_w, p2_uncovered = _coverage_weights(p2_scope, p2_done, weights, strata)

    # EX2 and EX8 are evaluated as exclusion-code classifiers among adjudicated Phase-2 records.
    for code, auto_field in [("EX2","auto_ex2"),("EX8","auto_ex8")]:
        raw = Counter(); weighted = Counter(); weighted2 = Counter()
        for rid in p2_scope:
            if rid not in p2_done:
                continue
            g = p2_gold[rid]
            gold_ex = norm(g.get("reviewer_exclusion_code")) == code
            auto_ex = bool(by_unit["PHASE2"][rid].get(auto_field))
            key = "tp" if auto_ex and gold_ex else "fp" if auto_ex and not gold_ex else "fn" if (not auto_ex and gold_ex) else "tn"
            raw[key] += 1; weighted[key] += p2_w[rid]; weighted2[key] += p2_w[rid] ** 2
        result[f"phase2_{code.lower()}"] = {
            "unweighted": binary_metrics(raw["tp"], raw["fp"], raw["fn"], raw["tn"]),
            "weighted_by_inverse_sampling_fraction": weighted_binary_metrics(weighted, weighted2),
            "n_adjudicated": sum(raw.values()),
            "n_in_sample": len(p2_scope), "n_coded": len(p2_done), "strata_without_coded_rows": p2_uncovered,
        }

    # Phase-2 route validity, one binary metric per analytical route.
    route_metrics = {}
    for route in ("A1","A2","B"):
        raw = Counter(); weighted = Counter(); weighted2 = Counter()
        for rid in p2_scope:
            if rid not in p2_done:
                continue
            gold_routes = set_value(p2_gold[rid].get("reviewer_routes"))
            auto_routes = set(by_unit["PHASE2"][rid].get("auto_routes") or [])
            gb, ab = route in gold_routes, route in auto_routes
            key = "tp" if ab and gb else "fp" if ab and not gb else "fn" if (not ab and gb) else "tn"
            raw[key] += 1; weighted[key] += p2_w[rid]; weighted2[key] += p2_w[rid] ** 2
        route_metrics[route] = {
            "unweighted": binary_metrics(raw["tp"], raw["fp"], raw["fn"], raw["tn"]),
            "weighted_by_inverse_sampling_fraction": weighted_binary_metrics(weighted, weighted2),
        }
    result["phase2_routes"] = route_metrics

    # Instance-level positive extraction validity. Added human instances are FNs.
    for unit in ("RQ1","RQ2","RQ3"):
        sheet = f"{unit}_Candidates"; added_sheet = f"{unit}_Added"
        gold = index(rows_from_sheet(gold_path, sheet), "candidate_id")
        auto_unit = {str(r.get("candidate_id")): r for r in auto if r.get("unit") == unit}
        auto_ids = set(auto_unit)
        tp = fp = 0
        support_yes = support_partial = support_no = 0
        for cid, row in gold.items():
            if cid not in auto_ids:
                continue
            inc = norm(row.get("reviewer_include"))
            if inc == "INCLUDE": tp += 1
            elif inc == "EXCLUDE": fp += 1
            if inc == "INCLUDE":
                support = norm(row.get("reviewer_evidence_supported"))
                support_yes += support == "YES"; support_partial += support == "PARTIAL"; support_no += support == "NO"
        added = rows_from_sheet(gold_path, added_sheet)
        fn = sum(1 for r in added if str(r.get("record_id") or "").strip() and str(r.get("evidence_quote") or "").strip())
        if unit == "RQ2":
            # re-audit N04: D41 origin against the adjudicated reference (confusion matrix, referenced -> own false
            # positives, own processes missed, missing names, Phase-4 own count before/after review)
            from d41_origin_validation import origin_metrics  # noqa: PLC0415
            auto_by_id = {str(r.get("candidate_id")): r for r in auto if r.get("unit") == "RQ2"}
            origin_rows = [{"auto_origin": auto_by_id[cid].get("auto_instance_origin")
                                           or (auto_by_id[cid].get("auto_payload") or {}).get("instance_origin") or "legacy_without_origin",
                            "auto_reference": auto_by_id[cid].get("auto_origin_reference"),
                            "gold_origin": str(row.get("reviewer_instance_origin") or "").strip(),
                            "gold_reference": row.get("reviewer_origin_reference")}
                           for cid, row in gold.items() if cid in auto_by_id and _answered(row.get("reviewer_include"))
                           and norm(row.get("reviewer_include")) != "EXCLUDE"]
            result["rq2_instance_origin"] = origin_metrics(origin_rows)
        result[f"{unit.lower()}_instances"] = {
            "extraction": binary_metrics(tp, fp, fn, 0),
            "faithfulness": {
                "included_instances": tp,
                "fully_supported": support_yes,
                "partially_supported": support_partial,
                "unsupported": support_no,
                "fully_supported_rate": round(support_yes / tp, 6) if tp else None,
                "full_or_partial_supported_rate": round((support_yes + support_partial) / tp, 6) if tp else None,
            },
            "n_in_sample": sum(1 for cid in gold if cid in auto_ids),
            "n_coded": sum(1 for cid, row in gold.items() if cid in auto_ids and _answered(row.get("reviewer_include"))),
            "weighted_by_sampling_stratum": _weighted_instances(unit, gold, auto_unit, sampling_audit),
        }
    return result


def main() -> None:
    ap = argparse.ArgumentParser(description="Evaluate CTIpedia L1 validation v2")
    ap.add_argument("--reviewer-a", required=True)
    ap.add_argument("--reviewer-b", help="omit only with --single-reviewer")
    ap.add_argument("--single-reviewer", action="store_true",
                    help="B8 option b: one human reviewer; no human-human reliability is computed or reported")
    ap.add_argument("--auto-reference")
    ap.add_argument("--gold-workbook")
    ap.add_argument("--sample-manifest", help="validation_study_sample_manifest.jsonl for weighted estimates")
    ap.add_argument("--sampling-audit", help="validation_sampling_audit.json for weighted Phase-3 estimates "
                                             "(default: next to --auto-reference)")
    ap.add_argument("--output-dir", required=True)
    args = ap.parse_args()

    out = Path(args.output_dir); out.mkdir(parents=True, exist_ok=True)
    if bool(args.reviewer_b) == bool(args.single_reviewer):
        ap.error("give --reviewer-b (two reviewers) or --single-reviewer (B8 option b), not both and not neither")
    ma = metadata(args.reviewer_a)
    if args.reviewer_b:
        mb = metadata(args.reviewer_b)
        for key in ("schema_version","study_sample_sha256"):
            if ma.get(key) != mb.get(key):
                raise ValueError(f"review workbooks mismatch on {key}")

    disagreements: list[dict[str, Any]] = []
    human_human = (compare_humans(args.reviewer_a, args.reviewer_b, disagreements) if args.reviewer_b else
                   {"estimated": False, "reason": "single human reviewer (B8 option b): no human-human reliability; "
                                                  "machine-vs-human validity rests on one reviewer"})
    summary: dict[str, Any] = {
        "schema_version": "ctipedia_validation_agreement_v2",
        "study_sample_sha256": ma.get("study_sample_sha256"),
        "design": ("single_reviewer" if args.single_reviewer else
                   "two_reviewers_partial_double_coding" if "subset" in (ma.get("release_coverage"), mb.get("release_coverage"))
                   else "two_reviewers"),
        "human_human": human_human,
        "disagreement_count": len(disagreements),
        "interpretation": {
            "human_human": "agreement between independent human coders before adjudication",
            "machine_vs_gold": "validity against the adjudicated human reference; never labelled inter-rater reliability",
            "weighted_metrics": "inverse sampling-fraction weighting corrects descriptive gate estimates for deliberate stratified oversampling",
            "coverage_adjustment": "rows a reviewer did not code (subset design, time-boxed pack) are left out; the coded rows of a "
                                   "stratum carry its weight (rows in sample / rows coded)",
            "instance_weighting": "Phase-3 precision and evidence support are reported unweighted (sample) and weighted back to the "
                                  "track population per sampling stratum (non-own, critical, routine); population statements use the weighted value",
        },
    }
    if args.auto_reference and args.gold_workbook:
        summary["machine_vs_adjudicated_human"] = auto_vs_gold(args.auto_reference, args.gold_workbook, args.sample_manifest, args.sampling_audit)

    save_json(out / "validation_agreement_summary.json", summary)
    save_jsonl(out / "validation_disagreements.jsonl", disagreements)

    flat = []
    def walk(prefix: str, obj: Any) -> None:
        if isinstance(obj, dict):
            for k, v in obj.items():
                walk(f"{prefix}.{k}" if prefix else k, v)
        elif isinstance(obj, list):
            flat.append({"metric": prefix, "value": json.dumps(obj)})
        else:
            flat.append({"metric": prefix, "value": obj})
    walk("", summary)
    write_xlsx(flat, out / "validation_agreement_metrics.xlsx", [("metric","metric"),("value","value")], sheet_name="metrics")
    if disagreements:
        cols = ["unit","id","record_id","field","reviewer_a","reviewer_b"]
        write_xlsx(disagreements, out / "validation_disagreements.xlsx", [(c,c) for c in cols], sheet_name="disagreements")
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
