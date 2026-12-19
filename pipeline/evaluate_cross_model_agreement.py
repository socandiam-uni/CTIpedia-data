#!/usr/bin/env python3
"""Cross-model agreement, correlated errors and model-assisted estimation (CTIpedia).

This script compares the primary pipeline coder (OpenAI model) with an independent
second coder (Claude, see ``claude_second_coder.py``) that received the identical
requests.  It answers different questions and keeps them separate on purpose:

E1  inter-model agreement (same inputs)          -> robustness to the model choice;
                                                   NOT inter-rater reliability, NOT validity
E2  validity of each model vs the adjudicated human reference (L1 sample)
E3  correlated-error structure (does agreement imply correctness?)
E4  performance of combined decision rules (e.g. exclude only if both models exclude,
    otherwise human triage) and the resulting human workload
E5  model-assisted (difference / prediction-powered) estimates of population
    proportions with design-based confidence intervals
E6  sensitivity of record-level aggregates (inputs of the Phase-4 matrices) to the model
E7  Alternative Annotator Test (Calderon, Reichart & Dror, ACL 2025) when >= 2 human
    annotators are available; with fewer than 3 annotators it is reported as underpowered.

All confidence intervals for agreement statistics are percentile bootstrap intervals
with resampling of records (clusters) so that several instances of one paper are not
treated as independent observations.
"""
from __future__ import annotations

import argparse
import difflib
import json
import math
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Callable, Iterable

import numpy as np

from evaluate_validation_agreement import binary_metrics, index, norm, rows_from_sheet, set_value, wilson_ci
from pipeline_contracts import canonical_routes
from slr_core import load_jsonl, save_json, save_jsonl, write_xlsx

TOOL_VERSION = "ctipedia_cross_model_agreement_v1"
MISSING = {None, ""}


def _is_missing(value: Any) -> bool:
    return value is None or (isinstance(value, str) and value.strip() == "")

# --------------------------------------------------------------------------------------
# label extraction per stage
# --------------------------------------------------------------------------------------

def _rid(row: dict[str, Any]) -> str:
    return str(row.get("record_id") or "")


def phase1_labels(row: dict[str, Any]) -> dict[str, Any]:
    s = row.get("screening") or {}
    decision = str(s.get("decision") or "").strip().lower() or None
    return {
        "phase1_decision": decision,
        "phase1_retain": None if decision is None else decision in {"include_candidate", "maybe_fulltext"},
        "phase1_exclude_code": (str(s.get("exclude_code")).upper() if s.get("exclude_code") else "NONE") if decision else None,
        "phase1_cti_centrality": s.get("S3_cti_centrality_tka"),
        "phase1_cyber_context": s.get("S1_cyber_context"),
    }


def phase2_labels(row: dict[str, Any]) -> dict[str, Any]:
    gate = row.get("fulltext_gate") or {}
    routing = row.get("routing") or {}
    disposition = routing.get("disposition") or (row.get("phase2_decision") or {}).get("disposition")
    try:
        routes = set(canonical_routes(row))
    except Exception:
        routes = set()
    return {
        "phase2_disposition": disposition,
        "phase2_analytic_keep": None if disposition is None else (disposition == "ANALYTIC_KEEP" and bool(routes)),
        "phase2_s0_pass": None if "S0_pass" not in gate else bool(gate.get("S0_pass")),
        "phase2_exclude_code": (str(gate.get("exclude_code")).upper() if gate.get("exclude_code") else "NONE") if gate else None,
        "phase2_routes": routes if disposition is not None else None,
        "route_A1": None if disposition is None else "A1" in routes,
        "route_A2": None if disposition is None else "A2" in routes,
        "route_B": None if disposition is None else "B" in routes,
    }


PHASE3_SPECS: dict[str, dict[str, Any]] = {
    "rq1": {
        "container": "definition_instances",
        "id_key": "definition_instance_id",
        "text_key": "definition_text",
        "categorical": ["definition_explicitness", "definition_provenance", "definition_gate_reason", "A10_actionability", "A11_temporality", "derived_level_projection"],
        "multilabel": ["A1_object", "A2_form", "A3_subject", "A4_purpose", "A5_consumer", "A6_process_link", "A7_scope", "A8_sources", "A9_quality", "A13_boundary",
                       "intelligence_meaning.epistemic_status", "intelligence_meaning.agency", "intelligence_meaning.locus",
                       "intelligence_meaning.orientation", "intelligence_meaning.necessary_conditions", "intelligence_meaning.boundary_claim",
                       "source_reported_levels.level"],
        "critical": ["definition_explicitness", "definition_provenance"],
    },
    "rq2": {
        "container": "process_instances",
        "id_key": "process_instance_id",
        "text_key": "instance_description",
        # rc9 (D41): instance_origin decides whether an instance counts in the synthesis -> critical
        "categorical": ["instance_origin", "pathway_type", "feedback_status", "process_completeness", "integrated_pathway_verified", "learning_loop_verified"],
        "multilabel": ["domains_present", "structural_elements_present", "intended_consumers", "requirement_types", "feedback_sources", "feedback_mechanisms"],
        "critical": ["instance_origin", "pathway_type", "feedback_status", "learning_loop_verified"],
    },
    "rq3": {
        "container": "field_evolution_instances",
        "id_key": "field_evolution_instance_id",
        "text_key": "claim",
        "categorical": ["evidence_level", "temporal_orientation", "study_role", "ai_ml_llm_present", "evaluation_depth", "representation_output_type"],
        "multilabel": ["evolution_direction", "field_maturity_signal", "research_method", "ai_ml_llm_role", "automation_target", "method_family",
                       "relation_to_rq1_definition", "relation_to_rq2_process"],
        "critical": ["evidence_level"],
    },
}


def _get_path(item: dict[str, Any], dotted: str) -> Any:
    head, _, tail = dotted.partition(".")
    value = item.get(head)
    if not tail:
        return value
    if isinstance(value, dict):
        return value.get(tail)
    if isinstance(value, list):  # list of dicts, e.g. source_reported_levels.level
        return [x.get(tail) for x in value if isinstance(x, dict) and not _is_missing(x.get(tail))]
    return None


def _as_set(value: Any) -> set[str]:
    if _is_missing(value):
        return set()
    if isinstance(value, (list, tuple, set)):
        return {str(x) for x in value if not _is_missing(x)}
    return {str(value)}


def _as_cat(value: Any) -> str | None:
    if _is_missing(value):
        return None
    if isinstance(value, (list, tuple, set)):
        return "|".join(sorted(str(x) for x in value)) or None
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


# --------------------------------------------------------------------------------------
# agreement statistics on weighted confusion matrices (fast cluster bootstrap)
# --------------------------------------------------------------------------------------

def _stats_from_confusion(c: np.ndarray) -> dict[str, float | None]:
    n = float(c.sum())
    k = c.shape[0]
    if n <= 0:
        return {"percent_agreement": None, "cohen_kappa": None, "krippendorff_alpha_nominal": None, "gwet_ac1": None, "pabak": None}
    po = float(np.trace(c)) / n
    pa = c.sum(axis=1) / n
    pb = c.sum(axis=0) / n
    pe_k = float((pa * pb).sum())
    kappa = (po - pe_k) / (1 - pe_k) if pe_k < 1 else (1.0 if po == 1 else None)
    m = c.sum(axis=1) + c.sum(axis=0)  # pooled values, total 2n
    total = 2 * n
    de = float((m * (total - m)).sum()) / (total * (total - 1)) if total > 1 else 0.0
    do = (n - float(np.trace(c))) / n
    alpha = (1 - do / de) if de > 0 else (1.0 if do == 0 else None)
    pi = m / total
    pe_g = float((pi * (1 - pi)).sum()) / (k - 1) if k > 1 else 0.0
    ac1 = (po - pe_g) / (1 - pe_g) if pe_g < 1 else None
    pabak = (k * po - 1) / (k - 1) if k > 1 else None
    return {"percent_agreement": po, "cohen_kappa": kappa, "krippendorff_alpha_nominal": alpha, "gwet_ac1": ac1, "pabak": pabak}


def _rnd(value: Any, digits: int = 4) -> Any:
    if isinstance(value, float):
        if math.isnan(value):
            return None
        return round(value, digits)
    if isinstance(value, list):
        return [_rnd(v, digits) for v in value]
    if isinstance(value, dict):
        return {k: _rnd(v, digits) for k, v in value.items()}
    return value


def agreement_with_ci(
    pairs: list[tuple[str, str, str]],
    *,
    categories: Iterable[str] | None = None,
    n_boot: int = 1000,
    seed: int = 20261015,
    positive: str | None = None,
) -> dict[str, Any]:
    """pairs = (cluster_id, label_a, label_b); missing labels must be filtered upstream."""
    if not pairs:
        return {"n": 0}
    cats = sorted(set(categories or []) | {a for _, a, _ in pairs} | {b for _, _, b in pairs})
    pos = {c: i for i, c in enumerate(cats)}
    k = len(cats)
    clusters = sorted({c for c, _, _ in pairs})
    cidx = {c: i for i, c in enumerate(clusters)}
    a = np.array([pos[x] for _, x, _ in pairs])
    b = np.array([pos[y] for _, _, y in pairs])
    cl = np.array([cidx[c] for c, _, _ in pairs])
    flat = a * k + b
    base = np.bincount(flat, minlength=k * k).reshape(k, k).astype(float)
    point = _stats_from_confusion(base)
    rng = np.random.default_rng(seed)
    boots: dict[str, list[float]] = defaultdict(list)
    n_cl = len(clusters)
    if n_boot and n_cl > 1:
        for _ in range(n_boot):
            counts = np.bincount(rng.integers(0, n_cl, n_cl), minlength=n_cl).astype(float)
            w = counts[cl]
            conf = np.bincount(flat, weights=w, minlength=k * k).reshape(k, k)
            for key, val in _stats_from_confusion(conf).items():
                if val is not None and not math.isnan(val):
                    boots[key].append(val)
    out: dict[str, Any] = {"n": len(pairs), "n_clusters": n_cl, "categories": k}
    for key, val in point.items():
        out[key] = val
        vals = boots.get(key) or []
        out[f"{key}_ci95"] = [float(np.percentile(vals, 2.5)), float(np.percentile(vals, 97.5))] if len(vals) >= 20 else None
    if k == 2:
        p = positive if positive in pos else cats[-1]
        q = cats[0] if p == cats[-1] else cats[-1]
        n = base.sum()
        a11 = base[pos[p], pos[p]]; a00 = base[pos[q], pos[q]]; a10 = base[pos[p], pos[q]]; a01 = base[pos[q], pos[p]]
        out["prevalence_index"] = abs(a11 - a00) / n
        out["bias_index"] = abs(a10 - a01) / n
        out["positive_label"] = p
        out["confusion_primary_rows"] = {"pos_pos": int(a11), "pos_neg": int(a10), "neg_pos": int(a01), "neg_neg": int(a00)}
    else:
        top = Counter({f"{cats[i]} -> {cats[j]}": int(base[i, j]) for i in range(k) for j in range(k) if i != j and base[i, j] > 0})
        out["top_disagreements"] = dict(top.most_common(8))
    return _rnd(out)


def categorical_pairs(a: dict[str, dict[str, Any]], b: dict[str, dict[str, Any]], field: str) -> tuple[list[tuple[str, str, str]], int]:
    pairs, missing = [], 0
    for rid in sorted(set(a) & set(b)):
        x, y = _as_cat(a[rid].get(field)), _as_cat(b[rid].get(field))
        if x is None or y is None:
            missing += 1
            continue
        pairs.append((rid, x, y))
    return pairs, missing


def set_field_agreement(a: dict[str, dict[str, Any]], b: dict[str, dict[str, Any]], field: str) -> dict[str, Any]:
    exact, jacc, n = 0, [], 0
    for rid in sorted(set(a) & set(b)):
        x, y = a[rid].get(field), b[rid].get(field)
        if x is None or y is None:
            continue
        n += 1
        x, y = set(x), set(y)
        exact += x == y
        jacc.append(1.0 if not x and not y else len(x & y) / len(x | y))
    return _rnd({"n": n, "exact_set_agreement": exact / n if n else None, "mean_jaccard": float(np.mean(jacc)) if jacc else None})


# --------------------------------------------------------------------------------------
# Phase-3 instance alignment
# --------------------------------------------------------------------------------------

def _instances(row: dict[str, Any], container: str) -> list[dict[str, Any]]:
    return [x for x in row.get(container) or [] if isinstance(x, dict)]


def _similarity(x: dict[str, Any], y: dict[str, Any], text_key: str) -> float:
    ax, ay = set(map(str, x.get("evidence_atom_ids") or [])), set(map(str, y.get("evidence_atom_ids") or []))
    atom = len(ax & ay) / len(ax | ay) if (ax or ay) else 0.0
    tx, ty = str(x.get(text_key) or x.get("evidence_quote") or ""), str(y.get(text_key) or y.get("evidence_quote") or "")
    text = difflib.SequenceMatcher(None, tx.lower(), ty.lower()).ratio() if tx and ty else 0.0
    return max(atom, 0.9 * text)


def align_instances(xs: list[dict[str, Any]], ys: list[dict[str, Any]], text_key: str, threshold: float) -> list[tuple[int, int, float]]:
    if not xs or not ys:
        return []
    sim = np.array([[_similarity(x, y, text_key) for y in ys] for x in xs])
    try:
        from scipy.optimize import linear_sum_assignment  # type: ignore
        rows, cols = linear_sum_assignment(-sim)
        pairs = list(zip(rows.tolist(), cols.tolist()))
    except Exception:  # greedy fallback
        pairs, used_r, used_c = [], set(), set()
        for i, j in sorted(((i, j) for i in range(len(xs)) for j in range(len(ys))), key=lambda t: -sim[t]):
            if i not in used_r and j not in used_c:
                pairs.append((i, j)); used_r.add(i); used_c.add(j)
    return [(i, j, float(sim[i, j])) for i, j in pairs if sim[i, j] >= threshold]


def phase3_compare(a_rows: dict[str, dict[str, Any]], b_rows: dict[str, dict[str, Any]], track: str, *, threshold: float, n_boot: int, seed: int, min_support: int) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    spec = PHASE3_SPECS[track]
    common = sorted(set(a_rows) & set(b_rows))
    per_record = []
    cat_pairs: dict[str, list[tuple[str, str, str]]] = defaultdict(list)
    label_pairs: dict[tuple[str, str], list[tuple[str, str, str]]] = defaultdict(list)
    agg_a: dict[str, dict[str, set[str]]] = {}
    agg_b: dict[str, dict[str, set[str]]] = {}
    disagreements: list[dict[str, Any]] = []
    vocab: dict[str, set[str]] = defaultdict(set)
    for rid in common:
        xs, ys = _instances(a_rows[rid], spec["container"]), _instances(b_rows[rid], spec["container"])
        for field in spec["multilabel"]:
            for inst in xs + ys:
                vocab[field] |= _as_set(_get_path(inst, field))
        matches = align_instances(xs, ys, spec["text_key"], threshold)
        per_record.append((rid, len(xs), len(ys), len(matches)))
        for i, j, _ in matches:
            x, y = xs[i], ys[j]
            for field in spec["categorical"]:
                cx, cy = _as_cat(_get_path(x, field)), _as_cat(_get_path(y, field))
                if cx is not None and cy is not None:
                    cat_pairs[field].append((rid, cx, cy))
                    if field in spec["critical"] and cx != cy:
                        disagreements.append({"record_id": rid, "stage": f"phase3_{track}", "field": field, "primary": cx, "secondary": cy,
                                              "primary_instance": x.get(spec["id_key"]), "secondary_instance": y.get(spec["id_key"])})
            for field in spec["multilabel"]:
                sx, sy = _as_set(_get_path(x, field)), _as_set(_get_path(y, field))
                for label in vocab[field]:
                    label_pairs[(field, label)].append((rid, str(label in sx), str(label in sy)))
        agg_a[rid] = {f: set().union(*[_as_set(_get_path(x, f)) for x in xs]) if xs else set() for f in spec["multilabel"] + spec["categorical"]}
        agg_b[rid] = {f: set().union(*[_as_set(_get_path(y, f)) for y in ys]) if ys else set() for f in spec["multilabel"] + spec["categorical"]}
        if (len(xs) == 0) != (len(ys) == 0) or abs(len(xs) - len(ys)) >= 2:
            disagreements.append({"record_id": rid, "stage": f"phase3_{track}", "field": "instance_count", "primary": len(xs), "secondary": len(ys)})

    # instance-level matching F1 with record bootstrap
    arr = np.array([(na, nb, m) for _, na, nb, m in per_record], dtype=float) if per_record else np.zeros((0, 3))
    def f1(rows: np.ndarray) -> float | None:
        den = rows[:, 0].sum() + rows[:, 1].sum()
        return float(2 * rows[:, 2].sum() / den) if den else None
    rng = np.random.default_rng(seed)
    boots = []
    if len(arr) > 1:
        for _ in range(n_boot):
            v = f1(arr[rng.integers(0, len(arr), len(arr))])
            if v is not None:
                boots.append(v)
    zero_pairs = [(rid, str(na > 0), str(nb > 0)) for rid, na, nb, _ in per_record]
    summary: dict[str, Any] = {
        "records_compared": len(common),
        "instances_primary": int(arr[:, 0].sum()) if len(arr) else 0,
        "instances_secondary": int(arr[:, 1].sum()) if len(arr) else 0,
        "instances_matched": int(arr[:, 2].sum()) if len(arr) else 0,
        "instance_match_f1": _rnd(f1(arr)) if len(arr) else None,
        "instance_match_f1_ci95": _rnd([float(np.percentile(boots, 2.5)), float(np.percentile(boots, 97.5))]) if len(boots) >= 20 else None,
        "alignment_threshold": threshold,
        "record_has_instances": agreement_with_ci(zero_pairs, n_boot=n_boot, seed=seed, positive="True"),
        "matched_instance_categorical": {f: agreement_with_ci(p, n_boot=n_boot, seed=seed) for f, p in cat_pairs.items()},
    }
    # multilabel: per-label binary agreement on matched instances
    ml: dict[str, Any] = {}
    for field in spec["multilabel"]:
        per_label = {}
        for label in sorted(vocab[field]):
            pairs = label_pairs.get((field, label)) or []
            support = sum(1 for _, x, y in pairs if x == "True" or y == "True")
            if support >= min_support:
                per_label[label] = agreement_with_ci(pairs, categories=["False", "True"], n_boot=n_boot, seed=seed, positive="True")
                per_label[label]["support"] = support
        kappas = [v["cohen_kappa"] for v in per_label.values() if v.get("cohen_kappa") is not None]
        ac1s = [v["gwet_ac1"] for v in per_label.values() if v.get("gwet_ac1") is not None]
        ml[field] = {"labels_with_support": len(per_label), "macro_kappa": _rnd(float(np.mean(kappas))) if kappas else None,
                     "macro_ac1": _rnd(float(np.mean(ac1s))) if ac1s else None, "per_label": per_label}
    summary["matched_instance_multilabel"] = ml
    # record-level aggregate sensitivity (what feeds the Phase-4 matrices)
    sens: dict[str, Any] = {}
    for field in spec["multilabel"] + spec["categorical"]:
        labels = set().union(*[agg_a[r][field] | agg_b[r][field] for r in common]) if common else set()
        rows = []
        for label in sorted(labels):
            xa = np.array([label in agg_a[r][field] for r in common], dtype=float)
            xb = np.array([label in agg_b[r][field] for r in common], dtype=float)
            if xa.sum() + xb.sum() < min_support:
                continue
            diff = float(xb.mean() - xa.mean())
            bd = []
            for _ in range(n_boot):
                idx = rng.integers(0, len(common), len(common))
                bd.append(float(xb[idx].mean() - xa[idx].mean()))
            rows.append({"label": label, "share_primary": _rnd(float(xa.mean())), "share_secondary": _rnd(float(xb.mean())), "difference_secondary_minus_primary": _rnd(diff),
                         "difference_ci95": _rnd([float(np.percentile(bd, 2.5)), float(np.percentile(bd, 97.5))]) if bd else None})
        if rows:
            sens[field] = rows
    summary["record_level_aggregate_sensitivity"] = sens
    return summary, disagreements


# --------------------------------------------------------------------------------------
# three-way validity, correlated errors, decision rules
# --------------------------------------------------------------------------------------

def mcnemar_exact(b: int, c: int) -> float | None:
    """Two-sided exact McNemar p-value for discordant counts b and c."""
    n = b + c
    if n == 0:
        return None
    k = min(b, c)
    tail = sum(math.comb(n, i) for i in range(0, k + 1)) / (2 ** n)
    return min(1.0, 2 * tail)


def weighted_wilson(success_w: float, total_w: float, w2_sum: float) -> list[float] | None:
    """Wilson interval using Kish's effective sample size for weighted proportions."""
    if total_w <= 0 or w2_sum <= 0:
        return None
    n_eff = total_w ** 2 / w2_sum
    p = success_w / total_w
    return wilson_ci(p * n_eff, n_eff)


def three_way_binary(target: str, gold: dict[str, bool], prim: dict[str, bool], sec: dict[str, bool], weights: dict[str, float]) -> dict[str, Any]:
    ids = sorted(i for i in gold if i in prim and i in sec and prim[i] is not None and sec[i] is not None)
    if not ids:
        return {"target": target, "n": 0}
    def conf(pred: dict[str, bool]) -> dict[str, Any]:
        c = Counter()
        for i in ids:
            g, p = gold[i], pred[i]
            c["tp" if p and g else "fp" if p and not g else "fn" if g and not p else "tn"] += 1
        return binary_metrics(c["tp"], c["fp"], c["fn"], c["tn"])
    correct_p = {i: prim[i] == gold[i] for i in ids}
    correct_s = {i: sec[i] == gold[i] for i in ids}
    b = sum(1 for i in ids if correct_p[i] and not correct_s[i])
    c = sum(1 for i in ids if correct_s[i] and not correct_p[i])
    both_wrong = sum(1 for i in ids if not correct_p[i] and not correct_s[i])
    wrong_p = sum(1 for i in ids if not correct_p[i])
    wrong_s = sum(1 for i in ids if not correct_s[i])
    agree = [i for i in ids if prim[i] == sec[i]]
    disagree = [i for i in ids if prim[i] != sec[i]]
    err_agree = sum(1 for i in agree if prim[i] != gold[i])
    union = {i: bool(prim[i] or sec[i]) for i in ids}          # keep if either keeps
    intersection = {i: bool(prim[i] and sec[i]) for i in ids}  # keep only if both keep
    triage = {i: (prim[i] if prim[i] == sec[i] else gold[i]) for i in ids}  # disagreements resolved by humans
    w = [weights.get(i, 1.0) for i in ids]
    w_err_agree = sum(weights.get(i, 1.0) for i in agree if prim[i] != gold[i])
    w_agree = sum(weights.get(i, 1.0) for i in agree)
    w2_agree = sum(weights.get(i, 1.0) ** 2 for i in agree)
    return _rnd({
        "target": target,
        "n": len(ids),
        "primary_vs_gold": conf(prim),
        "secondary_vs_gold": conf(sec),
        "mcnemar_correctness": {"primary_only_correct": b, "secondary_only_correct": c, "p_value_exact": mcnemar_exact(b, c)},
        "correlated_errors": {
            "both_wrong": both_wrong,
            "p_secondary_wrong_given_primary_wrong": both_wrong / wrong_p if wrong_p else None,
            "p_primary_wrong_given_secondary_wrong": both_wrong / wrong_s if wrong_s else None,
            "independence_expectation_both_wrong": (wrong_p / len(ids)) * (wrong_s / len(ids)) * len(ids),
        },
        "error_rate_when_models_agree": {"n": len(agree), "errors": err_agree, "rate": err_agree / len(agree) if agree else None, "ci95": wilson_ci(err_agree, len(agree)) if agree else None,
                                          "weighted_rate": w_err_agree / w_agree if w_agree else None, "weighted_ci95_kish": weighted_wilson(w_err_agree, w_agree, w2_agree)},
        "disagreement_rate": {"n": len(disagree), "rate": len(disagree) / len(ids)},
        "rule_keep_if_either_keeps": conf(union),
        "rule_keep_only_if_both_keep": conf(intersection),
        "rule_disagreements_to_human_triage": {**conf(triage), "human_triage_share": len(disagree) / len(ids)},
        "sum_weights": sum(w),
    })


def gold_targets(gold_xlsx: str) -> dict[str, dict[str, bool]]:
    out: dict[str, dict[str, bool]] = defaultdict(dict)
    for rid, row in index(rows_from_sheet(gold_xlsx, "Phase1_TKA"), "record_id").items():
        v = norm(row.get("reviewer_phase1_decision"))
        if v in {"INCLUDE_CANDIDATE", "MAYBE_FULLTEXT"}:
            out["phase1_retain"][rid] = True
        elif v == "EXCLUDE":
            out["phase1_retain"][rid] = False
    for rid, row in index(rows_from_sheet(gold_xlsx, "Phase2_Fulltext"), "record_id").items():
        disp = norm(row.get("reviewer_phase2_disposition"))
        if disp in {"ANALYTIC_KEEP", "BACKGROUND_KEEP", "EXCLUDED"}:
            out["phase2_analytic_keep"][rid] = disp == "ANALYTIC_KEEP"
            routes = set_value(row.get("reviewer_routes"))
            for r in ("A1", "A2", "B"):
                out[f"route_{r}"][rid] = r in routes
            code = norm(row.get("reviewer_exclusion_code"))
            out["phase2_ex2"][rid] = code == "EX2"
            out["phase2_ex8"][rid] = code == "EX8"
    return out


# --------------------------------------------------------------------------------------
# E5: model-assisted (difference / PPI-type) estimator for stratified samples
# --------------------------------------------------------------------------------------

def difference_estimator(
    population_pred: dict[str, float],
    population_stratum: dict[str, str],
    sample_gold: dict[str, float],
    z: float = 1.959963984540054,
) -> dict[str, Any]:
    """Design-based difference estimator of a population mean of the gold label.

    theta = (1/N) * sum_h [ sum_{i in U_h} f_i + N_h * mean_{i in s_h}(y_i - f_i) ]
    Var   = (1/N^2) * sum_h N_h^2 * (1 - n_h/N_h) * s^2_{d,h} / n_h

    Valid for arbitrary bias in f as long as the sample is a (stratified) probability
    sample with known strata.  Equivalent in spirit to prediction-powered inference
    (Angelopoulos et al., Science 2023) and design-based supervised learning
    (Egami et al., NeurIPS 2023).
    """
    strata: dict[str, list[str]] = defaultdict(list)
    for rid, h in population_stratum.items():
        if rid in population_pred:
            strata[h].append(rid)
    N = sum(len(v) for v in strata.values())
    if N == 0:
        return {"N": 0}
    total, var, sample_only, var_sample_only = 0.0, 0.0, 0.0, 0.0
    detail = {}
    for h, ids in strata.items():
        Nh = len(ids)
        s = [i for i in ids if i in sample_gold]
        nh = len(s)
        pred_sum = sum(population_pred[i] for i in ids)
        if nh == 0:
            # no human information in this stratum: the estimator falls back to the
            # model prediction for this stratum and the interval does not cover its bias.
            total += pred_sum
            detail[h] = {"N_h": Nh, "n_h": 0, "warning": "no human labels in stratum; bias not corrected"}
            continue
        d = np.array([sample_gold[i] - population_pred[i] for i in s], dtype=float)
        y = np.array([sample_gold[i] for i in s], dtype=float)
        total += pred_sum + Nh * d.mean()
        fpc = 1 - nh / Nh
        if nh > 1:
            var += Nh ** 2 * fpc * d.var(ddof=1) / nh
            var_sample_only += Nh ** 2 * fpc * y.var(ddof=1) / nh
        sample_only += Nh * y.mean()
        detail[h] = {"N_h": Nh, "n_h": nh, "mean_residual": float(d.mean()), "model_mean": pred_sum / Nh, "gold_mean_in_sample": float(y.mean())}
    theta = total / N
    se = math.sqrt(var) / N
    so = sample_only / N
    se_so = math.sqrt(var_sample_only) / N
    return _rnd({
        "N": N,
        "model_only_estimate": sum(population_pred[i] for v in strata.values() for i in v) / N,
        "difference_estimate": theta,
        "difference_ci95": [theta - z * se, theta + z * se],
        "stratified_sample_only_estimate": so,
        "stratified_sample_only_ci95": [so - z * se_so, so + z * se_so],
        "variance_ratio_difference_vs_sample_only": (var / var_sample_only) if var_sample_only > 0 else None,
        "strata": detail,
    }, 5)


# --------------------------------------------------------------------------------------
# E7: Alternative Annotator Test (Calderon, Reichart & Dror, ACL 2025)
# --------------------------------------------------------------------------------------

def _benjamini_yekutieli(pvalues: list[float], q: float) -> list[bool]:
    m = len(pvalues)
    if m == 0:
        return []
    c_m = sum(1.0 / i for i in range(1, m + 1))
    order = sorted(range(m), key=lambda i: pvalues[i])
    k_max = 0
    for rank, i in enumerate(order, 1):
        if pvalues[i] <= rank * q / (m * c_m):
            k_max = rank
    rejected = [False] * m
    for rank, i in enumerate(order, 1):
        if rank <= k_max:
            rejected[i] = True
    return rejected


def alternative_annotator_test(llm: dict[str, str], humans: dict[str, dict[str, str]], *, epsilon: float = 0.2, q: float = 0.05) -> dict[str, Any]:
    names = sorted(humans)
    per, pvals = [], []
    for j in names:
        wf, wh = [], []
        for item, hj in humans[j].items():
            if item not in llm:
                continue
            others = [humans[k][item] for k in names if k != j and item in humans[k]]
            if not others:
                continue
            s_llm = sum(llm[item] == o for o in others) / len(others)
            s_h = sum(hj == o for o in others) / len(others)
            wf.append(1.0 if s_llm >= s_h else 0.0)
            wh.append(1.0 if s_h >= s_llm else 0.0)
        n = len(wf)
        if n == 0:
            per.append({"annotator": j, "n": 0}); pvals.append(1.0); continue
        d = np.array(wh) - np.array(wf) - epsilon  # H0: E[d] >= 0 ; H1: E[d] < 0
        p = 1.0
        try:
            from scipy import stats  # type: ignore
            if np.allclose(d, d[0]):
                p = 0.0 if d[0] < 0 else 1.0
            elif n < 30:
                p = float(stats.wilcoxon(d, alternative="less").pvalue)
            else:
                p = float(stats.ttest_1samp(d, 0.0, alternative="less").pvalue)
        except Exception:
            se = d.std(ddof=1) / math.sqrt(n) if n > 1 else 0.0
            zstat = d.mean() / se if se > 0 else (-math.inf if d.mean() < 0 else math.inf)
            p = 0.5 * math.erfc(-zstat / math.sqrt(2)) if math.isfinite(zstat) else (0.0 if zstat < 0 else 1.0)
        per.append({"annotator": j, "n": n, "rho_llm": float(np.mean(wf)), "rho_human": float(np.mean(wh)), "p_value": p})
        pvals.append(p)
    rejected = _benjamini_yekutieli(pvals, q)
    for row, r in zip(per, rejected):
        row["rejected_H0"] = r
    omega = sum(rejected) / len(names) if names else None
    rho = float(np.mean([r["rho_llm"] for r in per if r.get("n")])) if any(r.get("n") for r in per) else None
    return _rnd({
        "annotators": len(names),
        "epsilon": epsilon,
        "q_fdr_by": q,
        "winning_rate_omega": omega,
        "average_advantage_probability_rho": rho,
        "passes_alt_test": bool(omega is not None and omega >= 0.5 and len(names) >= 3),
        "note": None if len(names) >= 3 else "fewer than 3 human annotators: the alt-test is reported descriptively only (Calderon et al. recommend >= 3)",
        "per_annotator": per,
    })


# --------------------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------------------

def _load_by_id(path: str) -> dict[str, dict[str, Any]]:
    return {_rid(r): r for r in load_jsonl(path) if _rid(r)}


def build_population_strata(formal_jsonl: str | None, phase1_jsonl: str | None, phase2_jsonl: str | None) -> dict[str, str]:
    """Classify every record into the L1 validation strata (same rule as the sampler)."""
    from build_validation_sample import classify_study_stratum
    formal = _load_by_id(formal_jsonl) if formal_jsonl else {}
    phase1 = _load_by_id(phase1_jsonl) if phase1_jsonl else {}
    phase2 = _load_by_id(phase2_jsonl) if phase2_jsonl else {}
    out = {}
    for rid in sorted(set(formal) | set(phase1) | set(phase2)):
        s = classify_study_stratum(rid, formal, phase1, phase2)
        if s != "unclassified":
            out[rid] = s
    return out


def run(args: argparse.Namespace) -> dict[str, Any]:
    out = Path(args.output_dir)
    out.mkdir(parents=True, exist_ok=True)
    prim_rows, sec_rows = _load_by_id(args.primary_jsonl), _load_by_id(args.secondary_jsonl)
    summary: dict[str, Any] = {
        "tool_version": TOOL_VERSION,
        "stage": args.stage,
        "primary_jsonl": args.primary_jsonl,
        "secondary_jsonl": args.secondary_jsonl,
        "records_primary": len(prim_rows),
        "records_secondary": len(sec_rows),
        "records_common": len(set(prim_rows) & set(sec_rows)),
        "records_only_primary": len(set(prim_rows) - set(sec_rows)),
        "records_only_secondary": len(set(sec_rows) - set(prim_rows)),
        "interpretation": "E1 inter-model agreement on identical inputs; this is not human inter-rater reliability and not validity",
        "bootstrap": {"replicates": args.bootstrap, "seed": args.seed, "unit": "record"},
    }
    disagreements: list[dict[str, Any]] = []
    prim_labels: dict[str, dict[str, Any]] = {}
    sec_labels: dict[str, dict[str, Any]] = {}

    if args.stage in {"phase1", "phase2"}:
        extractor: Callable[[dict[str, Any]], dict[str, Any]] = phase1_labels if args.stage == "phase1" else phase2_labels
        prim_labels = {rid: extractor(r) for rid, r in prim_rows.items()}
        sec_labels = {rid: extractor(r) for rid, r in sec_rows.items()}
        fields = list(next(iter(prim_labels.values())).keys()) if prim_labels else []
        metrics = {}
        for field in fields:
            if field == "phase2_routes":
                metrics[field] = set_field_agreement(prim_labels, sec_labels, field)
                continue
            pairs, missing = categorical_pairs(prim_labels, sec_labels, field)
            positive = "true" if field.endswith(("retain", "analytic_keep", "s0_pass")) or field.startswith("route_") else None
            metrics[field] = {**agreement_with_ci(pairs, n_boot=args.bootstrap, seed=args.seed, positive=positive), "missing_pairs": missing}
        summary["agreement"] = metrics
        critical = ["phase1_retain", "phase1_exclude_code"] if args.stage == "phase1" else ["phase2_analytic_keep", "phase2_exclude_code", "route_A1", "route_A2", "route_B"]
        for rid in sorted(set(prim_labels) & set(sec_labels)):
            for field in critical:
                x, y = _as_cat(prim_labels[rid].get(field)), _as_cat(sec_labels[rid].get(field))
                if x is not None and y is not None and x != y:
                    disagreements.append({"record_id": rid, "title": prim_rows[rid].get("title"), "stage": args.stage, "field": field, "primary": x, "secondary": y})
    else:
        track = args.stage.split("_", 1)[1]
        res, dis = phase3_compare(prim_rows, sec_rows, track, threshold=args.alignment_threshold, n_boot=args.bootstrap, seed=args.seed, min_support=args.min_support)
        summary["agreement"] = res
        for d in dis:
            d["title"] = (prim_rows.get(d["record_id"]) or {}).get("title")
        disagreements = dis

    # three-way validity against adjudicated human reference
    if args.gold_xlsx and args.stage in {"phase1", "phase2"}:
        gold = gold_targets(args.gold_xlsx)
        weights = {}
        if args.manifest:
            weights = {str(r.get("record_id")): float(r.get("analysis_weight") or 1.0) for r in load_jsonl(args.manifest)}
        targets = ["phase1_retain"] if args.stage == "phase1" else ["phase2_analytic_keep", "route_A1", "route_A2", "route_B", "phase2_ex2", "phase2_ex8"]
        three = {}
        for t in targets:
            if t in {"phase2_ex2", "phase2_ex8"}:
                code = t.split("_")[1].upper()
                pm = {rid: (lab.get("phase2_exclude_code") == code) if lab.get("phase2_exclude_code") is not None else None for rid, lab in prim_labels.items()}
                sm = {rid: (lab.get("phase2_exclude_code") == code) if lab.get("phase2_exclude_code") is not None else None for rid, lab in sec_labels.items()}
            else:
                pm = {rid: lab.get(t) for rid, lab in prim_labels.items()}
                sm = {rid: lab.get(t) for rid, lab in sec_labels.items()}
            three[t] = three_way_binary(t, gold.get(t, {}), pm, sm, weights)
        summary["three_way_validity"] = three
        summary["three_way_note"] = "validity is estimated only on the adjudicated human sample; weighted rates use inverse sampling fractions with Kish effective n"

    # E5 model-assisted population estimate
    have_strata = bool(args.population_strata_jsonl or (args.phase1_jsonl or args.phase2_jsonl))
    if args.gold_xlsx and have_strata and args.stage in {"phase1", "phase2"}:
        if args.population_strata_jsonl:
            strata = {str(r["record_id"]): str(r["validation_stratum"]) for r in load_jsonl(args.population_strata_jsonl) if r.get("record_id")}
        else:
            strata = build_population_strata(args.formal_jsonl, args.phase1_jsonl, args.phase2_jsonl)
            save_jsonl(out / "population_strata.jsonl", [{"record_id": k, "validation_stratum": v} for k, v in sorted(strata.items())])
        if args.stage == "phase2":
            strata = {k: v for k, v in strata.items() if v.startswith("phase2_")}
        else:
            strata = {k: v for k, v in strata.items() if v != "formal_ex6_year"}
        gold = gold_targets(args.gold_xlsx)
        target = "phase1_retain" if args.stage == "phase1" else "phase2_analytic_keep"
        est = {}
        for name, labels in [("primary", prim_labels), ("secondary", sec_labels)]:
            pred = {rid: float(lab[target]) for rid, lab in labels.items() if lab.get(target) is not None}
            pop_strata = {rid: h for rid, h in strata.items() if rid in pred}
            est[name] = difference_estimator(pred, pop_strata, {rid: float(v) for rid, v in gold.get(target, {}).items()})
        summary["model_assisted_estimates"] = {"target": target, **est}

    # E7 alternative annotator test
    if args.human_workbooks and args.stage in {"phase1", "phase2"}:
        sheet, field = ("Phase1_TKA", "reviewer_phase1_decision") if args.stage == "phase1" else ("Phase2_Fulltext", "reviewer_phase2_disposition")
        humans: dict[str, dict[str, str]] = {}
        for i, wb in enumerate(args.human_workbooks, 1):
            rows = index(rows_from_sheet(wb, sheet), "record_id")
            humans[f"H{i}"] = {rid: norm(r.get(field)) for rid, r in rows.items() if norm(r.get(field)) not in {"", "PENDING", "UNCLEAR"}}
        key = "phase1_decision" if args.stage == "phase1" else "phase2_disposition"
        for name, labels in [("primary", prim_labels), ("secondary", sec_labels)]:
            llm = {rid: norm(lab.get(key)) for rid, lab in labels.items() if lab.get(key)}
            summary.setdefault("alternative_annotator_test", {})[name] = alternative_annotator_test(llm, humans, epsilon=args.epsilon)

    save_json(out / f"cross_model_{args.stage}_summary.json", summary)
    save_jsonl(out / f"cross_model_{args.stage}_disagreements.jsonl", disagreements)
    if disagreements:
        cols = ["record_id", "title", "stage", "field", "primary", "secondary", "primary_instance", "secondary_instance"]
        triage = [{**d, "human_decision": "", "human_reason": ""} for d in disagreements]
        write_xlsx(triage, out / f"cross_model_{args.stage}_human_triage.xlsx", [(c, c) for c in cols + ["human_decision", "human_reason"]], sheet_name="triage")
    flat = []
    def walk(prefix: str, obj: Any) -> None:
        if isinstance(obj, dict):
            for k, v in obj.items():
                walk(f"{prefix}.{k}" if prefix else str(k), v)
        else:
            flat.append({"metric": prefix, "value": json.dumps(obj, ensure_ascii=False) if isinstance(obj, (list, dict)) else obj})
    walk("", {k: v for k, v in summary.items() if k not in {"primary_jsonl", "secondary_jsonl"}})
    write_xlsx(flat, out / f"cross_model_{args.stage}_metrics.xlsx", [("metric", "metric"), ("value", "value")], sheet_name="metrics")
    print(json.dumps({"stage": args.stage, "records_common": summary["records_common"], "disagreements": len(disagreements), "output_dir": str(out)}, indent=2))
    return summary


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--stage", required=True, choices=["phase1", "phase2", "phase3_rq1", "phase3_rq2", "phase3_rq3"])
    ap.add_argument("--primary-jsonl", required=True, help="unreviewed primary-model master of the stage")
    ap.add_argument("--secondary-jsonl", required=True, help="unreviewed second-coder master of the same stage")
    ap.add_argument("--output-dir", required=True)
    ap.add_argument("--gold-xlsx", help="adjudicated human reference workbook (L1)")
    ap.add_argument("--manifest", help="validation_study_sample_manifest.jsonl (analysis weights)")
    ap.add_argument("--population-strata-jsonl", help="record_id + validation_stratum for the full population (E5)")
    ap.add_argument("--formal-jsonl", help="formal-year master; with --phase1-jsonl/--phase2-jsonl used to derive population strata (E5)")
    ap.add_argument("--phase1-jsonl", help="primary Phase-1 master for population strata (E5)")
    ap.add_argument("--phase2-jsonl", help="primary Phase-2 master for population strata (E5)")
    ap.add_argument("--human-workbooks", nargs="*", help="independent human reviewer workbooks before adjudication (E7)")
    ap.add_argument("--epsilon", type=float, default=0.2, help="alt-test cost-benefit parameter (0.2 = expert annotators)")
    ap.add_argument("--alignment-threshold", type=float, default=0.3)
    ap.add_argument("--min-support", type=int, default=5)
    ap.add_argument("--bootstrap", type=int, default=1000)
    ap.add_argument("--seed", type=int, default=20261015)
    run(ap.parse_args(argv))


if __name__ == "__main__":
    main()
