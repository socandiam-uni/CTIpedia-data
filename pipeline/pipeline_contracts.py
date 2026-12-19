from __future__ import annotations

"""Canonical cross-phase contracts for CTIpedia Pipeline Hardening v5.

This module is deliberately dependency-light.  It is the single source of truth
for Phase-2 disposition/routing, strict review values, and analytical-corpus
eligibility.  Phase scripts may expose legacy aliases, but may not derive their
own routing semantics.
"""

from dataclasses import dataclass
from typing import Any, Iterable

ANALYTIC_ROUTES = ("A1", "A2", "B")
DISPOSITIONS = ("ANALYTIC_KEEP", "BACKGROUND_KEEP", "MANUAL_PENDING", "REPAIR_PENDING", "EXCLUDED")
WORKFLOW_STATUSES = ("READY", "PENDING_REVIEW", "PENDING_REPAIR", "STOPPED")
REVIEW_ACTIONS = ("ACCEPT", "MODIFY", "REEXTRACT", "EXCLUDE", "PENDING")
# reviewer_name of rows that [A] filled with the automatic recommendation. The review
# apply records them as source "auto_accepted", never as a human review.
AUTO_ACCEPT_REVIEWER = "AUTO_ACCEPTED"
# reviewer_name of decisions an AI assistant prepared or made ("AI_ASSISTED" or
# "AI_ASSISTED:<tool>", e.g. AI_ASSISTED:codex). The review apply records them as source
# "ai_assisted": never a human review and never human gold (rc3, L7 pilot: Codex decisions
# were stored as AUTO_ACCEPTED and one MODIFY as HUMAN_MODIFIED).
AI_ASSISTED_REVIEWER = "AI_ASSISTED"
# phase2_decision.review_status of a routing MODIFY, by the source of the decision.
MODIFY_REVIEW_STATUS = {"reviewer": "HUMAN_MODIFIED", "author_override": "HUMAN_MODIFIED", "ai_assisted": "AI_ASSISTED_MODIFIED"}
# S500 gate 15 (16.11.2026): a person includes a record against the model's Phase-2 assessment
# (review_disposition OVERRIDE_KEEP). The model's fulltext_gate stays as the model gave it; the
# person's routes are in routing and phase2_decision, with phase2_decision.human_override saying
# what the model had decided and why the person decided otherwise. Only a person may do this
# (reviewer with a name, or author override), never an AI assistant or [A].
OVERRIDE_KEEP = "OVERRIDE_KEEP"
HUMAN_OVERRIDE_REVIEW_STATUS = "HUMAN_OVERRIDE"
HUMAN_OVERRIDE_SOURCES = ("reviewer", "author_override")
RESCUE_ACTIONS = (
    "PROCESS_STANDARD", "PROCESS_FULL_DOCUMENT", "PROCESS_SELECTED_PAGES", "SPLIT_CONTAINER",
    "OCR_RETRY", "REMAP_PDF", "BACKGROUND_ONLY", "EXCLUDE", "MANUAL_PENDING",
    # rc6: named pages chunked without heading/reference filter (text the chunker dropped)
    "PROCESS_PAGES_NO_FILTER",
)
HARD_EXCLUDES = {"EX1", "EX2", "EX3", "EX4", "EX5", "EX6", "EX7", "EX9"}


class ContractError(ValueError):
    pass


def _bool(value: Any) -> bool:
    return value is True or str(value).strip().lower() in {"true", "1", "yes", "y"}


def track_combination(routes: Iterable[str]) -> str:
    active = [r for r in ANALYTIC_ROUTES if r in set(routes)]
    return "_".join(active) if active else "none"


def routes_from_track(track: str | None) -> list[str]:
    if not track or str(track).lower() == "none":
        return []
    parts = [p for p in str(track).split("_") if p]
    bad = [p for p in parts if p not in ANALYTIC_ROUTES]
    if bad:
        raise ContractError(f"invalid track combination: {track!r}")
    return [r for r in ANALYTIC_ROUTES if r in parts]


def _support(gate: dict[str, Any], key: str) -> list[str]:
    support = gate.get("evidence_support") or {}
    return [str(x) for x in support.get(key) or [] if str(x).strip()]


# Codebook v3.1 section E3: the six RQ3 dimensions. Two enum values are finer parts of
# one dimension and do not count twice.
RQ3_CODEBOOK_DIMENSION = {
    "temporal_evolution": "temporal",
    "methodological_contribution": "methodological",
    "evaluation_benchmark_shift": "methodological",
    "thematic_field_contribution": "thematic",
    "standards_platform_shift": "thematic",
    "technology_shift": "technology",
    "community_practice_shift": "community",
    "relation_to_rq1_rq2": "relation",
}
# rq3_relevance_type stays for reports and older consumers; it is derived from the dimensions.
RQ3_RELEVANCE_BY_DIMENSION = {
    "temporal_evolution": "trend_field_mapping",
    "methodological_contribution": "methodology",
    "evaluation_benchmark_shift": "methodology",
    "thematic_field_contribution": "thematic_shift",
    "standards_platform_shift": "standards_formats",
    "technology_shift": "ai_ml_llm",
    "community_practice_shift": "community_practice",
}
RQ3_DERIVED_FIELDS = ("rq3_gate_level", "rq3_relevance_type", "workstream_b_reason")


def derive_rq3_fields(g: dict[str, Any], *, eligible: bool) -> list[str]:
    """Codebook v3.1 E3 from the model's RQ3 judgments.

    The model gives rq3_field_dimensions_detected and rq3_cti_field_link (and the
    S3/S4 flags). Not CTI-bound or no dimension = not_relevant, one dimension =
    context_B, two or more = core_B, and high_priority_B when the paper is a
    secondary study (S4), a standard/format paper (S3) or a benchmark. Sets
    rq3_gate_level, rq3_relevance_type and workstream_b_reason in place; returns a
    log line for every value an older answer gave differently.
    """
    dims = [d for d in dict.fromkeys(g.get("rq3_field_dimensions_detected") or []) if d in RQ3_CODEBOOK_DIMENSION]
    count = len({RQ3_CODEBOOK_DIMENSION[d] for d in dims})
    cti_bound = g.get("rq3_cti_field_link") not in {None, "none", "generic_cyber_only"}
    secondary = _bool(g.get("S4_secondary_study"))
    high_type = secondary or _bool(g.get("S3_standards_formats")) or "evaluation_benchmark_shift" in dims
    if not cti_bound or count == 0:
        level = "not_relevant"
    elif count == 1:
        level = "context_B"
    else:
        level = "high_priority_B" if high_type else "core_B"
    types: list[str] = []
    if level != "not_relevant":
        types = list(dict.fromkeys(RQ3_RELEVANCE_BY_DIMENSION[d] for d in dims if d in RQ3_RELEVANCE_BY_DIMENSION))
        if secondary:
            types.append("secondary_synthesis")
    if not eligible:
        reason = "excluded_or_not_applicable"
    elif level in {"core_B", "high_priority_B"}:
        reason = "secondary_study" if secondary else "rq3_mapping"
    elif level == "context_B":
        reason = "low_substance_cti_background"
    else:
        reason = "excluded_or_not_applicable"
    derived = {"rq3_gate_level": level, "rq3_relevance_type": types or ["none"], "workstream_b_reason": reason}
    log = [f"{key} derived as {value!r} by Codebook E3 (answer had {g.get(key)!r})"
           for key, value in derived.items() if g.get(key) is not None and g.get(key) != value]
    g.update(derived)
    return log


def derive_phase2_decision(gate: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], list[str]]:
    """Normalize a Phase-2 gate and derive all routing aliases from one decision.

    Returns ``(normalized_gate, routing, decision, normalization_log)``.
    Model output must be preserved by the caller before invoking this function.
    """
    g = dict(gate or {})
    log: list[str] = []
    s0 = _bool(g.get("S0_pass"))
    exclude = g.get("exclude_code")

    # EX8 is deep-synthesis insufficiency.  It cannot coexist with deep A1/A2.
    if exclude == "EX8":
        if g.get("rq1_gate_level") not in {None, "not_eligible", "weak"}:
            log.append("EX8 downgraded rq1_gate_level to weak")
            g["rq1_gate_level"] = "weak"
        if g.get("rq2_gate_level") not in {None, "not_eligible", "weak"}:
            log.append("EX8 downgraded rq2_gate_level to weak")
            g["rq2_gate_level"] = "weak"

    conflict = g.get("judgment_conflict")
    if conflict:
        log.append(f"judgment conflict ({conflict}): no route until a reviewer decides")
    eligible = bool(s0 and exclude not in HARD_EXCLUDES and not conflict)
    log.extend(derive_rq3_fields(g, eligible=eligible))
    if not eligible:
        a1 = a2 = b = False
    else:
        a1 = bool(
            exclude != "EX8"
            and g.get("rq1_definition_substance") == "eligible"
            and g.get("rq1_gate_level") in {"deep_A1", "strong_A1"}
            and _support(g, "rq1_atom_ids")
        )
        rq2_evidence = (
            _support(g, "rq2_creation_atom_ids") + _support(g, "rq2_sharing_atom_ids")
            + _support(g, "rq2_usage_atom_ids") + _support(g, "rq2_feedback_atom_ids")
        )
        # Codebook v3.1 E2: route to A2 when deep_A2, integrated_A2 or learning_loop_A2
        # holds. A level that the paper's own signals do not carry is lowered, not
        # dropped (before, such papers lost the A2 route altogether).
        level = g.get("rq2_gate_level")
        if level == "learning_loop_A2" and not (_bool(g.get("rq2_feedback_signal")) and _support(g, "rq2_feedback_atom_ids")):
            level = "integrated_A2"
            log.append("learning_loop_A2 lowered: no explicit feedback signal with feedback atoms")
        if level == "integrated_A2" and not all(_bool(g.get(k)) for k in ("rq2_creation_signal", "rq2_sharing_signal", "rq2_usage_signal")):
            level = "deep_A2"
            log.append("integrated_A2 lowered to deep_A2: creation, sharing and usage are not all explicit")
        g["rq2_gate_level"] = level
        a2 = bool(
            exclude != "EX8"
            and g.get("rq2_process_substance") == "eligible"
            and level in {"deep_A2", "integrated_A2", "learning_loop_A2"}
            and g.get("rq2_structural_elements_detected")
            and rq2_evidence
        )
        # Codebook v3.1 E3: B when the derived level is core_B or high_priority_B
        # (two or more CTI-bound dimensions) and RQ3 atoms are cited; EX8 keeps B possible.
        b = bool(g.get("rq3_gate_level") in {"core_B", "high_priority_B"} and _support(g, "rq3_atom_ids"))

    routes = [r for r, keep in (("A1", a1), ("A2", a2), ("B", b)) if keep]
    if conflict:
        disposition, workflow = "MANUAL_PENDING", "PENDING_REVIEW"
    elif routes:
        disposition, workflow = "ANALYTIC_KEEP", "READY"
    elif not s0 or exclude in HARD_EXCLUDES:
        disposition, workflow = "EXCLUDED", "STOPPED"
    elif exclude == "EX8" or g.get("workstream_b_reason") == "low_substance_cti_background":
        disposition, workflow = "BACKGROUND_KEEP", "READY"
    else:
        disposition, workflow = "MANUAL_PENDING", "PENDING_REVIEW"

    # All legacy aliases are deterministic derivatives.
    g.update({
        "rq1_keep": a1, "rq2_keep": a2, "rq3_keep": b,
        "to_a1_rq1_definition_corpus": a1,
        "to_a2_rq2_process_corpus": a2,
        "to_b_rq3_field_mapping_corpus": b,
        "workstream_a_keep": bool(a1 or a2),
        "workstream_b_keep": b,
        "track_combination": track_combination(routes),
    })
    routing = {
        "disposition": disposition,
        "analytic_routes": routes,
        "workflow_status": workflow,
        "to_phase3": bool(routes),
        "to_workstream_a_core": bool(a1 or a2),
        "to_workstream_b_mapping": b,
        "to_rq1_corpus": a1,
        "to_rq2_corpus": a2,
        "to_rq3_corpus": b,
        "to_a1_rq1_definition_corpus": a1,
        "to_a2_rq2_process_corpus": a2,
        "to_b_rq3_field_mapping_corpus": b,
        "to_excluded_background": disposition in {"BACKGROUND_KEEP", "EXCLUDED"},
        "track_combination": track_combination(routes),
    }
    decision = {
        "disposition": disposition,
        "analytic_routes": routes,
        "workflow_status": workflow,
        "repair_action": None,
        "review_status": "AUTO_DERIVED",
    }
    validate_phase2_contract({"fulltext_gate": g, "routing": routing, "phase2_decision": decision})
    return g, routing, decision, log


def canonical_routes(row: dict[str, Any]) -> list[str]:
    routing = row.get("routing") or {}
    if "analytic_routes" in routing:
        routes = [str(x) for x in routing.get("analytic_routes") or []]
    else:
        routes = routes_from_track(routing.get("track_combination") or (row.get("fulltext_gate") or {}).get("track_combination"))
    bad = [x for x in routes if x not in ANALYTIC_ROUTES]
    if bad:
        raise ContractError(f"invalid analytic routes: {bad}")
    return [r for r in ANALYTIC_ROUTES if r in routes]


def phase2_human_override(row: dict[str, Any] | None) -> dict[str, Any] | None:
    """The documented inclusion by a person against the model's Phase-2 assessment, or None.

    Only a decision with review_status HUMAN_OVERRIDE, a human source and a human_override block
    counts; validate_phase2_contract rejects anything else that claims the status."""
    decision = (row or {}).get("phase2_decision") or {}
    if decision.get("review_status") != HUMAN_OVERRIDE_REVIEW_STATUS:
        return None
    override = decision.get("human_override")
    if not isinstance(override, dict) or decision.get("review_source") not in HUMAN_OVERRIDE_SOURCES:
        return None
    return override


def validate_phase2_contract(row: dict[str, Any]) -> None:
    gate = row.get("fulltext_gate") or {}
    routing = row.get("routing") or {}
    routes = canonical_routes({"routing": routing, "fulltext_gate": gate})
    decision = row.get("phase2_decision") or {}
    disposition = routing.get("disposition") or decision.get("disposition")
    if disposition and disposition not in DISPOSITIONS:
        raise ContractError(f"invalid disposition: {disposition}")
    if disposition == "ANALYTIC_KEEP" and not routes:
        raise ContractError("ANALYTIC_KEEP requires at least one A1/A2/B route")
    if routes and disposition not in {None, "ANALYTIC_KEEP"}:
        raise ContractError("analytic routes require disposition=ANALYTIC_KEEP")
    override = phase2_human_override(row)
    if decision.get("review_status") == HUMAN_OVERRIDE_REVIEW_STATUS:
        # A person's inclusion against the model gate: the gate keeps the model's values, so its
        # S0/exclusion/alias fields are not checked against the routes - the override block is.
        if override is None:
            raise ContractError("HUMAN_OVERRIDE needs a human source (reviewer or author override) and a human_override block")
        if disposition != "ANALYTIC_KEEP" or not routes:
            raise ContractError("HUMAN_OVERRIDE requires disposition=ANALYTIC_KEEP with at least one route")
        if [r for r in ANALYTIC_ROUTES if r in (override.get("routes") or [])] != routes:
            raise ContractError(f"HUMAN_OVERRIDE routes {override.get('routes')!r} differ from the routing {routes!r}")
        if not str(override.get("reason") or "").strip():
            raise ContractError("HUMAN_OVERRIDE requires the person's reason")
    else:
        if not _bool(gate.get("S0_pass")) and routes:
            raise ContractError("S0_pass=false may not enter an analytic route")
        if gate.get("exclude_code") in HARD_EXCLUDES and routes:
            raise ContractError("hard-excluded record may not enter an analytic route")
    expected = track_combination(routes)
    aliases = {
        "to_rq1_corpus": "A1" in routes, "to_a1_rq1_definition_corpus": "A1" in routes,
        "to_rq2_corpus": "A2" in routes, "to_a2_rq2_process_corpus": "A2" in routes,
        "to_rq3_corpus": "B" in routes, "to_b_rq3_field_mapping_corpus": "B" in routes,
        "to_phase3": bool(routes), "track_combination": expected,
    }
    for key, value in aliases.items():
        if key in routing and routing.get(key) != value:
            raise ContractError(f"routing alias {key}={routing.get(key)!r} conflicts with canonical value {value!r}")
    if override is not None:
        return
    for key, value in {
        "rq1_keep": "A1" in routes, "to_a1_rq1_definition_corpus": "A1" in routes,
        "rq2_keep": "A2" in routes, "to_a2_rq2_process_corpus": "A2" in routes,
        "rq3_keep": "B" in routes, "to_b_rq3_field_mapping_corpus": "B" in routes,
        "track_combination": expected,
    }.items():
        if key in gate and gate.get(key) != value:
            raise ContractError(f"gate alias {key}={gate.get(key)!r} conflicts with canonical value {value!r}")


def is_own_process(process: dict[str, Any], origin_required: bool = False) -> bool:
    """rc9 (D41, preflight audit 10.11.2026): only the paper's own processes (instance_origin = own_contribution)
    enter the RQ2 synthesis, the cross-RQ bridges and the concept vectors; referenced works, background
    descriptions and unclear origins are listed apart. Instances without the field come from masters before
    rc9 and count as before - but only there: a record whose RQ2 answer belongs to an rc9 request
    (rq2_instance_origin_required, re-audit N01) never counts an instance without origin as own."""
    origin = process.get("instance_origin")
    if origin is None:
        return not origin_required
    return origin == "own_contribution"


def rq2_origin_required(row: dict[str, Any]) -> bool:
    """Re-audit N01: set at the RQ2 import from the request provenance and carried by the merged master."""
    return bool(row.get("rq2_instance_origin_required"))


def own_processes(row: dict[str, Any]) -> list[dict[str, Any]]:
    required = rq2_origin_required(row)
    return [p for p in row.get("rq2_process_instances") or [] if isinstance(p, dict) and is_own_process(p, required)]


def non_own_processes(row: dict[str, Any]) -> list[dict[str, Any]]:
    required = rq2_origin_required(row)
    return [p for p in row.get("rq2_process_instances") or [] if isinstance(p, dict) and not is_own_process(p, required)]


RQ2_SYNTHESIS_STATUSES = ("own_process", "no_own_process")


def rq2_synthesis_status(row: dict[str, Any]) -> str:
    """Re-audit N03 (10.11.2026): what the A2 track gives the synthesis. own_process: at least one own process;
    no_own_process: instances were extracted, but all are referenced works, background or unclear (D41) - a
    paper without an own process contribution, not a technical zero result. Otherwise the merge status of the
    track (not_routed, routed_zero_instances, missing_response, invalid_response, review_excluded)."""
    status = str(row.get("rq2_status") or "")
    if status != "extracted":
        return status or "not_routed"
    return "own_process" if own_processes(row) else "no_own_process"


def is_analytic_record(row: dict[str, Any]) -> bool:
    routing = row.get("routing") or {}
    return (routing.get("disposition") == "ANALYTIC_KEEP") and bool(canonical_routes(row))


def normalize_review_action(value: Any) -> str:
    action = str(value or "").strip().upper()
    if action not in REVIEW_ACTIONS:
        raise ContractError(f"invalid review action {value!r}; allowed={REVIEW_ACTIONS}")
    return action
