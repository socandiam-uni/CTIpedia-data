from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator


class StrictBaseModel(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True)


Confidence = Literal["HIGH", "MEDIUM", "LOW"]
ExcludeCode = Literal["EX1", "EX2", "EX3", "EX4", "EX5", "EX6", "EX7", "EX8", "EX9"]

RQ1Substance = Literal["eligible", "not_eligible", "unclear"]
RQ2Substance = Literal["eligible", "not_eligible", "unclear"]
RQ2Element = Literal[
    "trigger", "input", "activity", "artifact", "actor", "mechanism",
    "governance", "barrier", "outcome", "feedback",
]
WorkstreamBReason = Literal[
    "rq3_mapping", "secondary_study", "standards_or_format_context",
    "ai_ml_llm_trend", "methodology_mapping", "thematic_shift",
    "community_practice_context", "low_substance_cti_background",
    "excluded_or_not_applicable",
]
RQ3RelevanceType = Literal[
    "trend_field_mapping", "methodology", "thematic_shift", "ai_ml_llm",
    "community_practice", "standards_formats", "secondary_synthesis", "none",
]

# Phase-2 v7 A1/A2/B routing types. These mirror the late RQ-balanced
# PHASE2_ENUMS override in slr_core.py and the grouped-atom gate output.
RQ1GateLevel = Literal["not_eligible", "weak", "deep_A1", "strong_A1"]
RQ2GateLevel = Literal["not_eligible", "weak", "deep_A2", "integrated_A2", "learning_loop_A2"]
RQ3GateLevel = Literal["not_relevant", "context_B", "core_B", "high_priority_B"]
RQ3FieldDimension = Literal[
    "temporal_evolution", "methodological_contribution", "thematic_field_contribution",
    "technology_shift", "community_practice_shift", "standards_platform_shift",
    "evaluation_benchmark_shift", "relation_to_rq1_rq2",
]
RQ3CTIFieldLink = Literal[
    "cti_field_evolution", "cti_method_shift", "cti_ai_ml_llm_shift",
    "cti_standard_practice_shift", "cti_definition_process_relation",
    "generic_cyber_only", "none",
]
TrackCombination = Literal["none", "A1", "A2", "B", "A1_A2", "A1_B", "A2_B", "A1_A2_B"]
Disposition = Literal["ANALYTIC_KEEP", "BACKGROUND_KEEP", "MANUAL_PENDING", "REPAIR_PENDING", "EXCLUDED"]
WorkflowStatus = Literal["READY", "PENDING_REVIEW", "PENDING_REPAIR", "STOPPED"]
AnalyticRoute = Literal["A1", "A2", "B"]


class PipelineMeta(StrictBaseModel):
    phase: Literal["phase1", "phase2", "phase3"]
    model: str
    service_tier: Literal["auto", "flex"]
    prompt_version: str
    timestamp_utc: str
    # L2 reproducibility fields written by slr_core.build_pipeline_meta.
    api_runtime_profile: str | None = None
    api_runtime_profile_sha256: str | None = None
    reasoning_effort: Literal["none", "low", "medium", "high", "xhigh", "max"] | None = None
    temperature: float | None = None
    top_p: float | None = None
    seed: int | None = None
    term_lists_version: str | None = None
    term_lists_sha256: str | None = None
    # D44 (Codebook 4.1): version of the deterministic Phase-1 guardrails, written by the Phase-1 import since 19.11.2026.
    # 22.11.2026 (full run): the field was missing here, so 04_phase1_validate rejected all 6,030 Phase-1 rows.
    phase1_guardrail_version: str | None = None


class Phase2Routing(StrictBaseModel):
    disposition: Disposition = "MANUAL_PENDING"
    analytic_routes: list[AnalyticRoute] = Field(default_factory=list)
    workflow_status: WorkflowStatus = "PENDING_REVIEW"
    to_phase3: bool = False
    to_workstream_a_core: bool = False
    to_workstream_b_mapping: bool = False
    to_rq1_corpus: bool = False
    to_rq2_corpus: bool = False
    to_rq3_corpus: bool = False
    to_a1_rq1_definition_corpus: bool = False
    to_a2_rq2_process_corpus: bool = False
    to_b_rq3_field_mapping_corpus: bool = False
    to_excluded_background: bool = False
    track_combination: TrackCombination = "none"


    @model_validator(mode="after")
    def canonical_route_aliases(self) -> "Phase2Routing":
        expected = []
        if self.to_rq1_corpus: expected.append("A1")
        if self.to_rq2_corpus: expected.append("A2")
        if self.to_rq3_corpus: expected.append("B")
        if self.analytic_routes != expected:
            raise ValueError(f"analytic_routes must equal canonical aliases: {expected}")
        if self.disposition == "ANALYTIC_KEEP" and not expected:
            raise ValueError("ANALYTIC_KEEP requires at least one analytic route")
        if expected and self.disposition != "ANALYTIC_KEEP":
            raise ValueError("analytic routes require disposition=ANALYTIC_KEEP")
        if self.to_phase3 != bool(expected):
            raise ValueError("to_phase3 must equal bool(analytic_routes)")
        return self


class Phase2EvidenceSupport(StrictBaseModel):
    s0_atom_ids: list[str] = Field(default_factory=list)
    exclusion_atom_ids: list[str] = Field(default_factory=list)
    rq1_atom_ids: list[str] = Field(default_factory=list)
    rq2_creation_atom_ids: list[str] = Field(default_factory=list)
    rq2_sharing_atom_ids: list[str] = Field(default_factory=list)
    rq2_usage_atom_ids: list[str] = Field(default_factory=list)
    rq2_feedback_atom_ids: list[str] = Field(default_factory=list)
    rq3_atom_ids: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def atom_ids_are_normalized(self) -> "Phase2EvidenceSupport":
        for field_name, values in self.model_dump().items():
            seen: set[str] = set()
            for item in values:
                if not item or not isinstance(item, str):
                    raise ValueError(f"{field_name} must contain non-empty strings")
                if len(item) > 40:
                    raise ValueError(f"{field_name} contains an atom ID longer than 40 characters: {item}")
                if item in seen:
                    raise ValueError(f"{field_name} contains duplicate atom ID: {item}")
                seen.add(item)
        return self


class Phase2FulltextGate(StrictBaseModel):
    I0_cyber_context: bool
    I1_cti_centrality: bool
    I2_scholarliness: bool
    S0_pass: bool
    S1_superseded: bool
    S2_hidden_cti: bool
    S3_standards_formats: bool
    S4_secondary_study: bool
    rq1_definition_substance: RQ1Substance
    rq2_process_substance: RQ2Substance
    rq2_creation_signal: bool
    rq2_sharing_signal: bool
    rq2_usage_signal: bool
    rq2_feedback_signal: bool
    rq2_structural_elements_detected: list[RQ2Element]
    workstream_a_keep: bool
    workstream_b_keep: bool
    workstream_b_reason: WorkstreamBReason
    rq3_relevance_type: list[RQ3RelevanceType]

    # Primary v7 A1/A2/B gate fields.
    rq1_gate_level: RQ1GateLevel = "not_eligible"
    rq2_gate_level: RQ2GateLevel = "not_eligible"
    rq3_gate_level: RQ3GateLevel = "not_relevant"
    rq3_field_dimensions_detected: list[RQ3FieldDimension] = Field(default_factory=list)
    rq3_cti_field_link: RQ3CTIFieldLink = "none"
    evidence_support: Phase2EvidenceSupport = Field(default_factory=Phase2EvidenceSupport)
    to_a1_rq1_definition_corpus: bool = False
    to_a2_rq2_process_corpus: bool = False
    to_b_rq3_field_mapping_corpus: bool = False
    track_combination: TrackCombination = "none"

    rq1_keep: bool
    rq2_keep: bool
    rq3_keep: bool
    exclude_code: ExcludeCode | None
    confidence: Confidence
    evidence_pages: list[int]
    evidence_window_ids: list[str]
    evidence_atom_ids: list[str]
    evidence_quotes: list[str]
    notes: str | None
    # Set by the import, never by the model: the model's exclusion code contradicts
    # its own I0-I2 judgment. Both stay in model_output_raw; the record goes to
    # manual review (MANUAL_PENDING) instead of being excluded or routed.
    judgment_conflict: str | None = None
    # Set by the import (rc4): atom citations outside the atom's packet groups ("A0005->rq2_usage_atom_ids").
    cross_group_citations: list[str] = Field(default_factory=list)

    @field_validator("evidence_pages")
    @classmethod
    def pages_are_positive(cls, value: list[int]) -> list[int]:
        bad = [p for p in value if not isinstance(p, int) or p < 1]
        if bad:
            raise ValueError(f"evidence_pages must contain positive 1-based pages; invalid={bad}")
        return value

    @field_validator("evidence_window_ids")
    @classmethod
    def window_ids_are_normalized(cls, value: list[str]) -> list[str]:
        for item in value:
            if not item or not isinstance(item, str):
                raise ValueError("evidence_window_ids must be non-empty strings")
            if len(item) > 40:
                raise ValueError(f"evidence_window_id too long: {item}")
        return value

    @field_validator("evidence_atom_ids")
    @classmethod
    def atom_ids_are_normalized(cls, value: list[str]) -> list[str]:
        for item in value:
            if not item or not isinstance(item, str):
                raise ValueError("evidence_atom_ids must be non-empty strings")
            if len(item) > 40:
                raise ValueError(f"evidence_atom_id too long: {item}")
        return value

    @model_validator(mode="after")
    def enforce_gate_invariants(self) -> "Phase2FulltextGate":
        expected_s0 = self.I0_cyber_context and self.I1_cti_centrality and self.I2_scholarliness
        if self.S0_pass != expected_s0:
            raise ValueError("S0_pass must equal I0_cyber_context AND I1_cti_centrality AND I2_scholarliness")
        if self.rq1_keep and self.rq1_definition_substance != "eligible":
            raise ValueError("rq1_keep=true requires rq1_definition_substance='eligible'")
        if self.rq2_keep and self.rq2_process_substance != "eligible":
            raise ValueError("rq2_keep=true requires rq2_process_substance='eligible'")
        if self.workstream_a_keep and not (self.rq1_keep or self.rq2_keep):
            raise ValueError("workstream_a_keep=true requires rq1_keep or rq2_keep")
        if self.workstream_b_keep and self.workstream_b_reason == "excluded_or_not_applicable":
            raise ValueError("workstream_b_keep=true conflicts with workstream_b_reason='excluded_or_not_applicable'")
        if self.S0_pass and self.exclude_code in {"EX1", "EX2", "EX3", "EX4", "EX5", "EX6", "EX7", "EX9"}:
            raise ValueError("S0_pass=true conflicts with hard terminal exclusion EX1-EX7/EX9")
        if self.S0_pass and self.exclude_code == "EX8" and self.workstream_b_keep and not self.rq3_keep:
            raise ValueError("EX8 must not suppress rq3_keep when S0_pass and workstream_b_keep are true")
        if not self.S0_pass and self.exclude_code is None:
            raise ValueError("S0_pass=false requires an exclusion code")
        if self.rq3_keep and "none" in self.rq3_relevance_type:
            raise ValueError("rq3_keep=true conflicts with rq3_relevance_type containing 'none'")

        # v7 A1/A2/B fields are authoritative after gate post-processing.
        if self.to_a1_rq1_definition_corpus != self.rq1_keep:
            raise ValueError("to_a1_rq1_definition_corpus must equal rq1_keep")
        if self.to_a2_rq2_process_corpus != self.rq2_keep:
            raise ValueError("to_a2_rq2_process_corpus must equal rq2_keep")
        if self.to_b_rq3_field_mapping_corpus != self.rq3_keep:
            raise ValueError("to_b_rq3_field_mapping_corpus must equal rq3_keep")

        if self.rq1_keep and self.rq1_gate_level not in {"deep_A1", "strong_A1"}:
            raise ValueError("rq1_keep=true requires rq1_gate_level deep_A1 or strong_A1")
        if self.rq2_keep and self.rq2_gate_level not in {"deep_A2", "integrated_A2", "learning_loop_A2"}:
            raise ValueError("rq2_keep=true requires an eligible A2 gate level")
        if self.rq3_keep:
            if self.rq3_gate_level not in {"core_B", "high_priority_B"}:
                raise ValueError("rq3_keep=true requires rq3_gate_level core_B or high_priority_B")
            if self.rq3_cti_field_link in {"generic_cyber_only", "none"}:
                raise ValueError("rq3_keep=true requires a CTI-specific rq3_cti_field_link")

        expected_parts: list[str] = []
        if self.rq1_keep:
            expected_parts.append("A1")
        if self.rq2_keep:
            expected_parts.append("A2")
        if self.rq3_keep:
            expected_parts.append("B")
        expected_track = "_".join(expected_parts) if expected_parts else "none"
        if self.track_combination != expected_track:
            raise ValueError(f"track_combination must be {expected_track!r} for the active A1/A2/B routes")
        if self.rq1_keep and not self.evidence_support.rq1_atom_ids:
            raise ValueError("rq1_keep=true requires rq1 evidence atoms")
        rq2_atoms = (self.evidence_support.rq2_creation_atom_ids + self.evidence_support.rq2_sharing_atom_ids + self.evidence_support.rq2_usage_atom_ids + self.evidence_support.rq2_feedback_atom_ids)
        if self.rq2_keep and not rq2_atoms:
            raise ValueError("rq2_keep=true requires RQ2 evidence atoms")
        if self.rq2_keep and not self.rq2_structural_elements_detected:
            raise ValueError("rq2_keep=true requires at least one structural element")
        if self.rq2_gate_level == "integrated_A2" and self.rq2_keep:
            if sum([self.rq2_creation_signal, self.rq2_sharing_signal, self.rq2_usage_signal, self.rq2_feedback_signal]) < 2:
                raise ValueError("integrated_A2 requires at least two explicit process-domain signals")
        if self.rq2_gate_level == "learning_loop_A2" and self.rq2_keep:
            if not (self.rq2_feedback_signal and self.evidence_support.rq2_feedback_atom_ids):
                raise ValueError("learning_loop_A2 requires explicit feedback signal and evidence")
        if self.rq3_keep and not self.evidence_support.rq3_atom_ids:
            raise ValueError("rq3_keep=true requires RQ3 evidence atoms")
        if self.exclude_code == "EX8" and (self.rq1_keep or self.rq2_keep):
            raise ValueError("EX8 may not route to A1/A2 deep synthesis")
        return self


class Phase2Response(StrictBaseModel):
    record_id: str
    fulltext_gate: Phase2FulltextGate


class Phase2MasterRecord(BaseModel):
    """Permissive outer record model for merged Phase-2 master rows.

    The authoritative model constraints are applied to the nested model output and
    routing/pipeline blocks. The bibliographic/Phase-1 metadata stays permissive
    because source exports vary.
    """
    model_config = ConfigDict(extra="allow")

    record_id: str
    fulltext_gate: Phase2FulltextGate
    routing: Phase2Routing | None = None
    pipeline: PipelineMeta | None = None
    validation_warnings: list[str] | None = None
    phase2_decision: dict[str, Any] | None = None
    normalization_log: list[str] | None = None


# Retrieval labels are intentionally permissive because Phase 2 uses RQ-balanced
# sub-buckets (rq2_creation, rq2_sharing, rq3_ai_ml_llm, ...).  The codebook
# constraints are enforced later at Phase-2/Phase-3 decision level, not by
# rejecting retrieval artifacts.
WindowRQHint = str
EvidenceWindowType = str
SemanticWindowType = str
SemanticQueryType = str


class EvidenceWindow(StrictBaseModel):
    window_id: str
    page: int = Field(ge=1)
    section_hint: str
    window_type: EvidenceWindowType
    rq_hint: WindowRQHint
    term: str = ""
    text: str = Field(min_length=80)
    char_len: int = Field(ge=80)
    est_tokens: int = Field(ge=1)

    @model_validator(mode="after")
    def check_lengths(self) -> "EvidenceWindow":
        if abs(self.char_len - len(self.text)) > max(10, int(len(self.text) * 0.10)):
            raise ValueError("char_len deviates too far from actual text length")
        return self


class EvidenceWindowStats(StrictBaseModel):
    record_id: str | None = None
    pdf_path: str | None = None
    pages_scanned: int = Field(ge=0)
    windows: int = Field(ge=0)
    backend: str | None = None


class EvidenceWindowsRecord(StrictBaseModel):
    record_id: str
    title: str | None = None
    pdf_path: str | None = None
    windows: list[EvidenceWindow]
    stats: EvidenceWindowStats

    @model_validator(mode="after")
    def stats_match_windows(self) -> "EvidenceWindowsRecord":
        if self.stats.windows != len(self.windows):
            raise ValueError("stats.windows must equal len(windows)")
        if self.stats.record_id not in {None, self.record_id}:
            raise ValueError("stats.record_id conflicts with record_id")
        return self


class SemanticWindow(StrictBaseModel):
    window_id: str
    query_type: SemanticQueryType
    query: str = Field(min_length=3)
    score: float
    score_breakdown: dict[str, float] = Field(default_factory=dict)
    retrieval_backend: str | None = None
    source_window_id: str
    page: int | None = Field(default=None, ge=1)
    section_hint: str | None = None
    window_type: SemanticWindowType
    rq_hint: SemanticQueryType
    text: str = Field(min_length=20)
    char_len: int = Field(ge=20)
    est_tokens: int = Field(ge=1)

    @model_validator(mode="after")
    def check_semantic_consistency(self) -> "SemanticWindow":
        if abs(self.char_len - len(self.text)) > max(10, int(len(self.text) * 0.10)):
            raise ValueError("char_len deviates too far from actual text length")
        return self


class SemanticWindowStats(StrictBaseModel):
    semantic_windows: int = Field(ge=0)
    backend: str
    query_profile: str | None = None
    raw_top_k: int | None = Field(default=None, ge=0)
    rerank_top_k: int | None = Field(default=None, ge=0)
    embedding_model: str | None = None
    reranker_model: str | None = None


class SemanticWindowsRecord(StrictBaseModel):
    record_id: str
    title: str | None = None
    pdf_path: str | None = None
    windows: list[SemanticWindow]
    stats: SemanticWindowStats

    @model_validator(mode="after")
    def stats_match_windows(self) -> "SemanticWindowsRecord":
        if self.stats.semantic_windows != len(self.windows):
            raise ValueError("stats.semantic_windows must equal len(windows)")
        return self


class AtomCitation(StrictBaseModel):
    """A reference cited inside an evidence atom (GROBID citation layer: callout resolved to the
    record bibliography). start/end: character offsets of the callout in the atom text."""
    marker: str
    ref_id: str
    start: int | None = Field(default=None, ge=0)
    end: int | None = Field(default=None, ge=0)
    match: str | None = None
    reference_number: int | None = Field(default=None, ge=1)
    author_year: str | None = None
    first_author_surname: str | None = None
    year: int | None = None
    title: str | None = None
    doi: str | None = None
    corpus_record_id: str | None = None


class EvidenceAtom(StrictBaseModel):
    atom_id: str
    source_window_id: str
    source_chunk_id: str | None = None
    page: int = Field(ge=1)
    section_hint: str | None = None
    document_quarter: str | None = None
    rq_hint: WindowRQHint | SemanticQueryType | str = "general"
    window_type: str | None = None
    atom_groups: list[str] = Field(default_factory=list)
    support_roles: list[str] = Field(default_factory=list)
    semantic_query_types: list[str] = Field(default_factory=list)
    semantic_query_ids: list[str] = Field(default_factory=list)
    semantic_scores: list[float] = Field(default_factory=list)
    selection_reasons: list[str] = Field(default_factory=list)
    # rc4: all quota groups of the atom (multi-label) and its selection score; absent before rc4
    quota_groups: list[str] = Field(default_factory=list)
    atom_score: float | None = None
    # rc5: atom of a reviewer-added or repair-protected chunk (kept outside the record cap)
    protected: bool | None = None
    text: str = Field(min_length=40)
    char_len: int = Field(ge=40)
    est_tokens: int = Field(ge=1)
    citations: list[AtomCitation] = Field(default_factory=list)

    @model_validator(mode="after")
    def check_atom_lengths(self) -> "EvidenceAtom":
        if abs(self.char_len - len(self.text)) > max(10, int(len(self.text) * 0.10)):
            raise ValueError("char_len deviates too far from actual text length")
        for cite in self.citations:
            if cite.start is not None and cite.end is not None and not (cite.start < cite.end <= len(self.text)):
                raise ValueError("citation offsets must lie inside the atom text")
        return self


class EvidenceAtomStats(StrictBaseModel):
    record_id: str | None = None
    atoms: int = Field(ge=0)
    source_evidence_windows: int = Field(ge=0)
    source_semantic_windows: int = Field(ge=0)
    source_candidate_windows: int | None = Field(default=None, ge=0)
    reviewer_added_chunks: int = Field(default=0, ge=0)
    # rc5: evidence retention per source chunk and the repair order applied to this record
    candidate_windows_without_atom: int | None = Field(default=None, ge=0)
    protected_chunks: int | None = Field(default=None, ge=0)
    protected_chunks_without_atom: int | None = Field(default=None, ge=0)
    protected_chunk_ids_without_atom: list[str] = Field(default_factory=list)
    atoms_protected: int | None = Field(default=None, ge=0)
    repair_override: dict[str, Any] | None = None
    atomizer_version: str | None = None
    backend: str = "evidence_atomizer_v1"
    retrieval_config_version: str | None = None
    retrieval_config_sha256: str | None = None


class EvidenceAtomsRecord(StrictBaseModel):
    record_id: str
    title: str | None = None
    pdf_path: str | None = None
    atoms: list[EvidenceAtom]
    stats: EvidenceAtomStats
    retrieval_provenance: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def stats_match_atoms(self) -> "EvidenceAtomsRecord":
        if self.stats.atoms != len(self.atoms):
            raise ValueError("stats.atoms must equal len(atoms)")
        if self.stats.record_id not in {None, self.record_id}:
            raise ValueError("stats.record_id conflicts with record_id")
        return self




# ---------------------------------------------------------------------------
# Complete local full-text indexing and semantic-candidate models (Way A)
# ---------------------------------------------------------------------------

class CitationCallout(StrictBaseModel):
    """In-text citation marker placed on a classic chunk by the GROBID citation layer
    (grobid_core.place_citations_on_chunks); start/end are offsets in the chunk text."""
    start: int = Field(ge=0)
    end: int = Field(ge=1)
    type: str
    targets: list[str] = Field(default_factory=list)
    text: str
    tei_text: str | None = None
    match: Literal["context", "left_context", "right_context", "reference_number", "reference_number_range"] | None = None


class FulltextChunk(StrictBaseModel):
    chunk_id: str
    page: int = Field(ge=1)
    section_hint: str
    document_order: int = Field(ge=1)
    text: str = Field(min_length=40)
    char_len: int = Field(ge=40)
    est_tokens: int = Field(ge=1)
    text_hash: str
    previous_chunk_id: str | None = None
    next_chunk_id: str | None = None
    document_quarter: Literal["Q1", "Q2", "Q3", "Q4"]
    is_first_page_anchor: bool = False
    is_last_page_anchor: bool = False
    # GROBID citation layer (feature/grobid-architecture); absent without it.
    citation_callouts: list[CitationCallout] = Field(default_factory=list)

    @model_validator(mode="after")
    def callouts_inside_text(self) -> "FulltextChunk":
        for callout in self.citation_callouts:
            if callout.end > len(self.text) or self.text[callout.start:callout.end] != callout.text:
                raise ValueError(f"citation callout {callout.text!r} does not match chunk text at {callout.start}:{callout.end}")
        return self

    @model_validator(mode="after")
    def chunk_lengths_match(self) -> "FulltextChunk":
        if abs(self.char_len - len(self.text)) > max(10, int(len(self.text) * 0.10)):
            raise ValueError("char_len deviates too far from actual chunk text length")
        return self


class FulltextChunkStats(StrictBaseModel):
    record_id: str | None = None
    pdf_path: str | None = None
    pages_total: int = Field(ge=0)
    pages_extracted: int = Field(ge=0)
    pages_with_text: int = Field(ge=0)
    pages_with_nonreference_text: int = Field(ge=0)
    pages_chunked: int = Field(ge=0)
    page_coverage_ratio: float = Field(ge=0.0, le=1.0)
    chunks_total: int = Field(ge=0)
    middle_chunks: int = Field(ge=0)
    reference_start_page: int | None = Field(default=None, ge=1)
    container_status: Literal["PASS", "REVIEW_REQUIRED"] = "PASS"
    container_signals: list[str] = Field(default_factory=list)
    references_heading_count: int = Field(default=0, ge=0)
    chapter_heading_count: int = Field(default=0, ge=0)
    abstract_heading_count: int = Field(default=0, ge=0)
    toc_detected: bool = False
    backend: str | None = None
    coverage_status: Literal["PASS", "REVIEW_REQUIRED"]
    # GROBID citation layer: "ok", or why it is missing for this record (the chunks do not depend on it).
    citation_layer_status: str | None = None
    grobid_status: str | None = None
    grobid_version: str | None = None
    grobid_text_ratio: float | None = Field(default=None, ge=0.0)
    grobid_identity_status: str | None = None
    grobid_title_similarity: float | None = None
    grobid_bibliography_entries: int | None = Field(default=None, ge=0)
    grobid_bibliography_in_corpus: int | None = Field(default=None, ge=0)
    grobid_tei_callouts: int | None = Field(default=None, ge=0)
    grobid_callouts_on_chunks: int | None = Field(default=None, ge=0)
    grobid_callouts_on_chunks_share: float | None = Field(default=None, ge=0.0, le=1.0)
    grobid_callouts_by_method: dict[str, int] = Field(default_factory=dict)
    grobid_callouts_without_target: int | None = Field(default=None, ge=0)
    grobid_reference_numbers: int | None = Field(default=None, ge=0)
    grobid_cited_references: int | None = Field(default=None, ge=0)
    # fulltext_chunker_v2 (rc4 package); absent in older chunk files.
    appendix_pages: list[int] = Field(default_factory=list)
    appendix_chunks: int = Field(default=0, ge=0)
    reference_like_chunks_dropped: int = Field(default=0, ge=0)
    # rc6: pages with text dropped by the reference filter; captions kept from that text
    reference_like_pages: list[int] = Field(default_factory=list)
    captions_kept_from_dropped_text: int = Field(default=0, ge=0)
    # rc7: caption coverage (captions found in the raw page text vs. present in the chunks)
    captions_in_raw_text: int = Field(default=0, ge=0)
    captions_in_chunks: int = Field(default=0, ge=0)
    captions_missing: list[dict[str, Any]] = Field(default_factory=list)
    captions_added_by_net: int = Field(default=0, ge=0)  # rc8 caption net
    short_segments_dropped: int = Field(default=0, ge=0)
    short_chunks_joined: int = Field(default=0, ge=0)  # rc9: chunks below 40 characters joined to a neighbour
    # 20.11.2026 (PR #87): publisher XML with only title, abstract and keywords (no article body) -> REVIEW_REQUIRED at 08b.
    # 22.11.2026: the field was missing here; such a record would have failed the chunk validation of step 08.
    xml_body_missing: bool = False
    pages_without_chunks: list[int] = Field(default_factory=list)
    # fulltext_chunker_v4: pages at which the reference or back-matter state ended (body text followed)
    reference_state_exits: list[int] = Field(default_factory=list)
    back_matter_exits: list[int] = Field(default_factory=list)
    # pages at which a bibliography without a recognised heading started the reference state (v4)
    reference_state_entries: list[int] = Field(default_factory=list)
    chunker_version: str | None = None
    # GROBID identity check: a DOI in the TEI header that differs from the record DOI.
    # Chunks stay usable; the record waits for a human decision in 08b (ACCEPT = right PDF,
    # REMAP_PDF = wrong PDF). Separate from coverage_status (see protocol/Human_Action_Manual).
    identity_review_required: bool = False
    identity_review_reason: str | None = None


class BibliographyEntry(StrictBaseModel):
    """One parsed reference of a record (GROBID listBibl); keys follow grobid_core._parse_biblstruct."""
    ref_id: str
    title: str | None = None
    venue: str | None = None
    authors: list[str] = Field(default_factory=list)
    first_author_surname: str | None = None
    year: int | None = None
    author_year: str | None = None
    doi: str | None = None
    arxiv: str | None = None
    url: str | None = None
    publisher: str | None = None
    raw_reference: str | None = None
    status: str | None = None
    page: int | None = None
    reference_number: int | None = Field(default=None, ge=1)
    corpus_record_id: str | None = None
    corpus_match_method: str | None = None
    corpus_match_score: float | None = None
    corpus_status: str | None = None


class FulltextChunksRecord(StrictBaseModel):
    record_id: str
    parent_record_id: str | None = None
    title: str | None = None
    year: Any | None = None
    doi: str | None = None
    venue: str | None = None
    pdf_path: str | None = None
    rq_hint: dict[str, Any] | None = None
    cti_role: dict[str, Any] | None = None
    screening: dict[str, Any] | None = None
    chunks: list[FulltextChunk]
    stats: FulltextChunkStats
    extraction_error: str | None = None
    bibliography: list[BibliographyEntry] = Field(default_factory=list)
    grobid: dict[str, Any] | None = None

    @model_validator(mode="after")
    def callout_targets_in_bibliography(self) -> "FulltextChunksRecord":
        if not self.bibliography:
            return self
        known = {b.ref_id for b in self.bibliography}
        for chunk in self.chunks:
            for callout in chunk.citation_callouts:
                missing = [t for t in callout.targets if t not in known]
                if missing:
                    raise ValueError(f"chunk {chunk.chunk_id}: callout targets {missing} not in the record bibliography")
        return self

    @model_validator(mode="after")
    def chunk_stats_match(self) -> "FulltextChunksRecord":
        if self.stats.chunks_total != len(self.chunks):
            raise ValueError("stats.chunks_total must equal len(chunks)")
        if self.stats.record_id not in {None, self.record_id}:
            raise ValueError("stats.record_id conflicts with record_id")
        ids=[c.chunk_id for c in self.chunks]
        if len(ids) != len(set(ids)):
            raise ValueError("chunk_id values must be unique within a record")
        return self


class SemanticCandidate(StrictBaseModel):
    window_id: str
    source_chunk_id: str
    page: int = Field(ge=1)
    section_hint: str | None = None
    document_order: int = Field(ge=1)
    document_quarter: Literal["Q1", "Q2", "Q3", "Q4"]
    window_type: str
    rq_hint: str
    matched_query_families: list[str] = Field(default_factory=list)
    matched_query_ids: list[str] = Field(default_factory=list)
    matched_queries: list[str] = Field(default_factory=list)
    score: float
    score_breakdown: dict[str, dict[str, Any]] = Field(default_factory=dict)
    selection_reasons: list[str] = Field(default_factory=list)
    previous_chunk_id: str | None = None
    next_chunk_id: str | None = None
    text: str = Field(min_length=40)
    char_len: int = Field(ge=40)
    est_tokens: int = Field(ge=1)

    @model_validator(mode="after")
    def candidate_lengths_match(self) -> "SemanticCandidate":
        if abs(self.char_len - len(self.text)) > max(10, int(len(self.text) * 0.10)):
            raise ValueError("char_len deviates too far from candidate text length")
        return self


class SemanticCandidateStats(StrictBaseModel):
    record_id: str | None = None
    chunks_scored: int = Field(ge=0)
    query_families: int = Field(ge=0)
    candidates: int = Field(ge=0)
    pages_selected: int = Field(ge=0)
    middle_candidates: int = Field(ge=0)
    first_anchor_pages: int = Field(default=0, ge=0)
    first_anchor_candidate_ratio: float = Field(ge=0.0, le=1.0)
    group_candidate_counts: dict[str, int] = Field(default_factory=dict)
    group_rescue_added: dict[str, int] = Field(default_factory=dict)
    group_rescue_shortfalls: dict[str, int] = Field(default_factory=dict)
    middle_rescue_added: dict[str, int] = Field(default_factory=dict)
    middle_rescue_shortfalls: dict[str, int] = Field(default_factory=dict)
    post_cap_group_shortfalls: dict[str, int] = Field(default_factory=dict)
    post_cap_middle_shortfalls: dict[str, int] = Field(default_factory=dict)
    candidate_cap: int = Field(default=0, ge=0)
    mandatory_candidate_overflow: int = Field(default=0, ge=0)
    highest_omitted_candidate_score: float | None = None
    coverage_status: Literal["PASS", "RETRIEVAL_DEGRADED", "MANUAL_EVIDENCE_REQUIRED"]
    coverage_reasons: list[str] = Field(default_factory=list)
    backend: str
    dense_used: bool
    query_profile: str
    embedding_model: str | None = None
    reranker_model: str | None = None
    effective_weights: dict[str, float] = Field(default_factory=dict)
    reranker_calibration: dict[str, Any] = Field(default_factory=dict)
    reranker_saturation_warning_families: list[str] = Field(default_factory=list)
    retrieval_config_version: str | None = None
    retrieval_config_sha256: str | None = None
    # rc4 coverage policy (semantic_retrieval_config ranking.coverage_policy)
    coverage_policy_added: dict[str, int] = Field(default_factory=dict)
    group_minima_effective: dict[str, int] = Field(default_factory=dict)
    chunks_without_candidate: int | None = Field(default=None, ge=0)


class SemanticCandidatesRecord(StrictBaseModel):
    record_id: str
    title: str | None = None
    pdf_path: str | None = None
    windows: list[SemanticCandidate]
    stats: SemanticCandidateStats
    retrieval_provenance: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def candidate_stats_match(self) -> "SemanticCandidatesRecord":
        if self.stats.candidates != len(self.windows):
            raise ValueError("stats.candidates must equal len(windows)")
        if self.stats.record_id not in {None, self.record_id}:
            raise ValueError("stats.record_id conflicts with record_id")
        return self


# ---------------------------------------------------------------------------
# Phase-1 v5.8 TKA screening models
# ---------------------------------------------------------------------------
# These models validate the enriched Phase-1 master output produced by
# phase1_screen_tka_v5_8.py. They are deliberately permissive at the outer
# bibliographic level but strict for the model/guardrail blocks.

Phase1Decision = Literal["include_candidate", "maybe_fulltext", "exclude"]
Phase1CyberContext = Literal["explicit", "probable", "absent"]
Phase1CTISignal = Literal[
    "explicit_cti", "explicit_ti_in_cyber_context", "indicator_sharing_only",
    "intel_adjacent", "absent",
]
Phase1Centrality = Literal["core", "substantial", "peripheral", "buzzword_only", "unclear"]
Phase1Scholarliness = Literal["scholarly", "authoritative_grey", "non_scholarly", "unclear"]
Phase1StudyNature = Literal[
    "empirical", "conceptual", "review", "design_science", "standard_spec", "mapping",
    "comparative_study", "measurement_study", "other", "unclear",
]
Phase1Priority = Literal["high", "medium", "low"]
Phase1Hint = Literal["likely", "possible", "unlikely", "none"]
Phase1CTIRoleValue = Literal[
    "central_object", "substantial_component", "process_or_sharing_focus",
    "standard_or_format_focus", "data_source_only", "background_only", "none",
]
Phase1Terminology = Literal[
    "exact_cti", "threat_intelligence", "cyber_intelligence", "security_intelligence",
    "functional_cti_without_term", "none",
]
Phase1AnalyticalUnit = Literal["paper_or_article", "book_chapter", "container_only", "ambiguous"]
Phase1ContainerIssue = Literal[
    "none", "possible_edited_volume", "possible_proceedings_volume", "possible_handbook",
    "possible_book_chapter", "unclear",
]
Phase1ParentChildAction = Literal[
    "none", "code_current_record_as_chapter", "split_parent_into_child_records",
    "locate_child_chapters", "manual_check",
]
Phase1PublicationType = Literal[
    "journal_article", "conference_paper", "workshop_paper", "book_chapter", "edited_volume",
    "preprint", "working_paper", "thesis", "report", "standard_spec", "whitepaper",
    "news_blog", "vendor_marketing", "dataset", "unknown",
]
Phase1PeerReviewStatus = Literal["peer_reviewed_likely", "not_peer_reviewed_likely", "unclear"]
Phase1EvidenceTier = Literal[
    "tier1_peer_reviewed", "tier2_scholarly_unclear", "tier3_authoritative_grey",
    "tier4_non_peer_reviewed_preprint", "tier5_non_scholarly", "unknown",
]
Phase1SourceConfidence = Literal["HIGH", "MEDIUM", "LOW"]
Phase1SourceAuthorityClass = Literal[
    "scholarly", "scholarly_unclear", "primary_authoritative_grey_candidate",
    "contextual_grey_or_source_review", "non_authoritative_or_marketing",
    "dataset_or_artifact", "unknown",
]
Phase1SoftExclusion = Literal[
    "possible_EX2_no_cti_context", "possible_EX3_pure_tech_or_adjacent_security",
    "possible_EX4_non_scholarly", "possible_EX8_low_extractability",
]
Phase1EvidenceSufficiency = Literal["strong", "moderate", "weak"]
Phase1ManualReviewReason = Literal[
    "cross_domain", "ambiguous_terminology", "unclear_cti_centrality", "possible_core_cti",
    "possible_rq1_definition", "standard_or_format", "secondary_study", "priority_conflict",
    "low_priority_spot_check",
]
Phase1IncludeStrength = Literal["clear", "plausible", "weak", "none"]


class Phase1Screening(StrictBaseModel):
    S1_cyber_context: Phase1CyberContext
    S2_cti_signal: Phase1CTISignal
    S3_cti_centrality_tka: Phase1Centrality
    S4_document_scholarliness: Phase1Scholarliness
    S5_study_nature_guess: Phase1StudyNature
    S6_secondary_study_guess: bool
    S7_hidden_cti_flag: bool
    S8_standards_format_flag: bool
    decision: Phase1Decision
    exclude_code: ExcludeCode | None = None
    confidence: Confidence
    evidence_title: list[str] = Field(default_factory=list, max_length=1)
    evidence_keywords: list[str] = Field(default_factory=list, max_length=5)
    evidence_abstract: list[str] = Field(default_factory=list, max_length=4)
    notes: str | None = None

    @model_validator(mode="after")
    def enforce_phase1_exclude_rules(self) -> "Phase1Screening":
        if self.decision == "exclude" and self.exclude_code != "EX1":
            raise ValueError("Phase 1 model hard exclude is restricted to EX1; EX6 is resolved by the deterministic formal metadata gate")
        if self.decision in {"include_candidate", "maybe_fulltext"} and self.exclude_code is not None:
            raise ValueError("include_candidate/maybe_fulltext requires exclude_code=None")
        return self


class Phase1Routing(StrictBaseModel):
    to_phase2: bool
    phase2_priority: Phase1Priority
    manual_review_needed: bool
    manual_review_reason: list[Phase1ManualReviewReason] = Field(default_factory=list)
    include_strength: Phase1IncludeStrength

    @model_validator(mode="after")
    def include_strength_matches_priority(self) -> "Phase1Routing":
        return self


class Phase1RQHint(StrictBaseModel):
    rq1_definition_hint: Phase1Hint
    rq2_process_hint: Phase1Hint
    rq3_trends_hint: Phase1Hint


class Phase1CTIRole(StrictBaseModel):
    role: Phase1CTIRoleValue
    terminology: Phase1Terminology


class Phase1Granularity(StrictBaseModel):
    analytical_unit: Phase1AnalyticalUnit
    container_issue: Phase1ContainerIssue
    requires_chapter_level_screening: bool
    parent_child_action: Phase1ParentChildAction


class Phase1SourceType(StrictBaseModel):
    publication_type: Phase1PublicationType
    peer_review_status: Phase1PeerReviewStatus
    evidence_tier: Phase1EvidenceTier
    source_type_confidence: Phase1SourceConfidence
    source_type_evidence: list[str] = Field(default_factory=list)
    source_type_notes: str | None = None
    source_authority_class: Phase1SourceAuthorityClass
    needs_authority_review: bool


class Phase1SemanticScores(StrictBaseModel):
    rq1_definition_score: float = Field(ge=0.0, le=1.0)
    rq2_process_score: float = Field(ge=0.0, le=1.0)
    rq3_mapping_score: float = Field(ge=0.0, le=1.0)
    cti_centrality_score: float = Field(ge=0.0, le=1.0)
    data_source_only_score: float = Field(ge=0.0, le=1.0)
    background_only_score: float = Field(ge=0.0, le=1.0)
    pure_tech_score: float = Field(ge=0.0, le=1.0)
    matched_terms_by_score: dict[str, list[str]] = Field(default_factory=dict)
    score_basis: str | None = None


class Phase1ScreeningSpan(StrictBaseModel):
    span_id: str
    source: Literal["title", "keywords", "abstract"]
    text: str = Field(min_length=1)
    matched_terms: list[str] = Field(default_factory=list)
    rq_hint: list[str] = Field(default_factory=list)
    screening_role: str


class Phase1Guardrails(StrictBaseModel):
    hard_exclude_allowed: list[str] = Field(default_factory=list)
    # Actual v5.8 script output uses soft_exclusion_only. Keep the older
    # soft_exclusion_pressure_only as optional backwards-compatible field.
    soft_exclusion_only: list[str] = Field(default_factory=list)
    soft_exclusion_pressure_only: list[str] = Field(default_factory=list)
    phase1_scope: str
    fulltext_evidence_windows_allowed: bool = False
    fulltext_evidence_atoms_allowed: bool = False
    rq_hints_are_nonbinding: bool = True


class Phase1Response(StrictBaseModel):
    record_id: str
    screening: Phase1Screening
    routing: Phase1Routing
    rq_hint: Phase1RQHint
    cti_role: Phase1CTIRole
    granularity: Phase1Granularity
    source_type: Phase1SourceType
    soft_exclusion_pressure: list[Phase1SoftExclusion] = Field(default_factory=list)
    phase1_evidence_sufficiency: Phase1EvidenceSufficiency
    phase1_semantic_scores: Phase1SemanticScores
    phase1_screening_spans: list[Phase1ScreeningSpan] = Field(default_factory=list)
    phase1_guardrails: Phase1Guardrails
    decision_rationale_auto: str | None = None


class Phase1MasterRecord(BaseModel):
    """Permissive outer Phase-1 master row.

    Bibliographic fields differ by source export, so only the screening/routing
    blocks are strict. This mirrors Phase2MasterRecord.
    """
    model_config = ConfigDict(extra="allow")

    record_id: str
    screening: Phase1Screening
    routing: Phase1Routing
    rq_hint: Phase1RQHint
    cti_role: Phase1CTIRole
    granularity: Phase1Granularity
    source_type: Phase1SourceType
    soft_exclusion_pressure: list[Phase1SoftExclusion] = Field(default_factory=list)
    phase1_evidence_sufficiency: Phase1EvidenceSufficiency
    phase1_semantic_scores: Phase1SemanticScores
    phase1_screening_spans: list[Phase1ScreeningSpan] = Field(default_factory=list)
    phase1_guardrails: Phase1Guardrails
    decision_rationale_auto: str | None = None
    pipeline: PipelineMeta | None = None
    validation_warnings: list[str] | None = None
    phase2_decision: dict[str, Any] | None = None
    normalization_log: list[str] | None = None

    @model_validator(mode="after")
    def routing_matches_decision(self) -> "Phase1MasterRecord":
        expected_to_phase2 = self.screening.decision in {"include_candidate", "maybe_fulltext"}
        if self.routing.to_phase2 != expected_to_phase2:
            raise ValueError("routing.to_phase2 must match Phase-1 decision")
        return self


MODEL_REGISTRY: dict[str, type[BaseModel]] = {
    "phase1_response": Phase1Response,
    "phase1_master": Phase1MasterRecord,
    "phase2_response": Phase2Response,
    "phase2_master": Phase2MasterRecord,
    "evidence_windows_record": EvidenceWindowsRecord,
    "semantic_windows_record": SemanticWindowsRecord,
    "fulltext_chunks_record": FulltextChunksRecord,
    "semantic_candidates_record": SemanticCandidatesRecord,
    "evidence_atoms_record": EvidenceAtomsRecord,
}


def schema_for(name: str) -> dict[str, Any]:
    if name not in MODEL_REGISTRY:
        raise KeyError(f"Unknown model schema: {name}. Known: {sorted(MODEL_REGISTRY)}")
    return MODEL_REGISTRY[name].model_json_schema()


def validation_errors_as_strings(exc: ValidationError) -> list[str]:
    out: list[str] = []
    for err in exc.errors():
        loc = ".".join(str(x) for x in err.get("loc", ())) or "<root>"
        msg = err.get("msg", "validation error")
        out.append(f"{loc}: {msg}")
    return out


def validate_or_error(model_name: str, obj: dict[str, Any]) -> tuple[bool, list[str]]:
    try:
        MODEL_REGISTRY[model_name].model_validate(obj)
        return True, []
    except ValidationError as exc:
        return False, validation_errors_as_strings(exc)

# ---------------------------------------------------------------------------
# RQ-balanced Phase-3 / Phase-4 models (reconstructed rigorous package)
# ---------------------------------------------------------------------------
class ExtraAllowModel(BaseModel):
    model_config = ConfigDict(extra="allow", validate_assignment=True)


class Phase3PaperMeta(ExtraAllowModel):
    title_extracted: str | None = None
    paper_type: str
    cti_centrality: str


class RQ1DefinitionInstance(ExtraAllowModel):
    id: int
    is_primary: bool
    definition_text: str
    candidate_statement_type: Literal[
        "cti_definition", "cti_boundary_definition", "intelligence_definition_applied_to_cti",
        "method_description", "tool_platform_description", "study_scope_or_inclusion_criteria",
        "contribution_or_result_claim", "adjacent_concept_definition", "other_non_definition",
    ]
    definition_explicitness: Literal["explicit", "strong_implicit"]
    definition_provenance: Literal["current_paper_statement", "cited_source", "composite_synthesis", "unresolved"]
    definition_gate_pass: bool = True
    definition_gate_reason: Literal[
        "explicit_definition", "implicit_object_purpose", "implicit_object_form",
        "implicit_object_process", "implicit_boundary_definition", "implicit_object_condition",
    ]
    core_elements_present_count: int = Field(ge=0, le=4)
    passes_2of4_audit: bool = False
    evidence_atom_ids: list[str] = Field(min_length=1)
    evidence_quote: str
    A1_object: list[str] = Field(default_factory=list)
    A2_form: list[str] = Field(default_factory=list)
    A4_purpose: list[str] = Field(default_factory=list)
    A6_process_link: list[str] = Field(default_factory=list)
    A7_scope: list[str] = Field(default_factory=list)
    A13_boundary: list[str] = Field(default_factory=list)
    intelligence_meaning: dict[str, Any] = Field(default_factory=dict)
    source_reported_levels: list[dict[str, Any]] = Field(default_factory=list)
    derived_level_projection: Literal["tactical", "operational", "strategic", "mixed", "not_projected"] = "not_projected"
    cell_evidence: list[dict[str, Any]] = Field(default_factory=list)

    @model_validator(mode="after")
    def gate_is_deterministic(self) -> "RQ1DefinitionInstance":
        if self.candidate_statement_type not in {"cti_definition", "cti_boundary_definition"}:
            raise ValueError("accepted definition instance must be deterministically classified as a CTI definition")
        expected = sum(bool(x) for x in [self.A1_object, self.A2_form, self.A4_purpose, self.A7_scope])
        if self.core_elements_present_count != expected:
            raise ValueError("core_elements_present_count must remain the legacy 2-of-4 audit count")
        if self.passes_2of4_audit != (expected >= 2):
            raise ValueError("passes_2of4_audit must equal legacy core_elements_present_count >= 2")
        if self.definition_gate_reason != "explicit_definition":
            substantive = bool(
                self.A1_object and (
                    self.A2_form or self.A4_purpose or self.A6_process_link or self.A13_boundary
                    or (set((self.intelligence_meaning or {}).get("necessary_conditions") or []) - {"none_stated"})
                )
            )
            if not substantive:
                raise ValueError("v4 implicit definition requires Object plus a substantive non-generic characteristic")
        return self


class Phase3RQ1Response(ExtraAllowModel):
    record_id: str
    paper_meta: Phase3PaperMeta
    definition_instances: list[RQ1DefinitionInstance] = Field(default_factory=list)
    intelligence_lineage_instances: list[dict[str, Any]] = Field(default_factory=list)
    boundary_concept_instances: list[dict[str, Any]] = Field(default_factory=list)
    rq1_notes: str | None = None

    @model_validator(mode="after")
    def one_primary(self) -> "Phase3RQ1Response":
        primaries = sum(bool(x.is_primary) for x in self.definition_instances)
        if self.definition_instances and primaries != 1:
            raise ValueError("exactly one primary definition is required when definitions exist")
        if not self.definition_instances and primaries:
            raise ValueError("no primary definition is allowed when no definitions exist")
        return self


class RQ2ProcessInstance(ExtraAllowModel):
    id: int
    domains_present: list[str] = Field(min_length=1)
    structural_elements_present: list[str] = Field(default_factory=list)
    pathway_type: str
    integrated_pathway_verified: bool = False
    learning_loop_verified: bool = False
    feedback_status: Literal["strict", "partial", "mention_only", "absent"] = "absent"
    process_relations: list[dict[str, Any]] = Field(default_factory=list)
    intended_consumers: list[str] = Field(default_factory=list)
    information_requirements: list[str] = Field(default_factory=list)
    requirement_types: list[str] = Field(default_factory=list)
    process_completeness: str
    feedback_sources: list[str] = Field(default_factory=list)
    feedback_mechanisms: list[str] = Field(default_factory=list)
    feedback_target: str | None = None
    evidence_atom_ids: list[str] = Field(min_length=1)
    cti_link_evidence_atom_ids: list[str] = Field(min_length=1)

    @model_validator(mode="after")
    def process_invariants(self) -> "RQ2ProcessInstance":
        if not set(self.domains_present) & {"creation", "sharing", "usage", "feedback"}:
            raise ValueError("RQ2 instance requires a substantive creation/sharing/usage/feedback domain")
        if "feedback" in self.domains_present and self.feedback_status != "strict":
            raise ValueError("feedback domain requires strict feedback status")
        if self.feedback_status == "strict" and not (self.feedback_sources and self.feedback_mechanisms and self.feedback_target):
            raise ValueError("strict feedback requires source, mechanism, and return target")
        if self.pathway_type == "integrated_csu_verified" and not self.integrated_pathway_verified:
            raise ValueError("integrated_csu_verified requires a verified relation chain")
        if self.pathway_type == "learning_loop_verified" and not self.learning_loop_verified:
            raise ValueError("learning_loop_verified requires a verified return relation")
        if self.learning_loop_verified and not self.integrated_pathway_verified:
            raise ValueError("learning loop requires a verified forward integration path")
        raw = self.model_dump()
        for key, value in raw.items():
            if isinstance(value, list) and "unknown_or_unspecified" in value and len(value) > 1:
                raise ValueError(f"{key} may not mix unknown_or_unspecified with concrete values")
        return self


class Phase3RQ2Response(ExtraAllowModel):
    record_id: str
    paper_meta: Phase3PaperMeta
    paper_level_process_summary: dict[str, Any]
    process_instances: list[RQ2ProcessInstance] = Field(default_factory=list)
    rq2_notes: str | None = None

    @model_validator(mode="after")
    def summary_matches_instances(self) -> "Phase3RQ2Response":
        count = self.paper_level_process_summary.get("process_instance_count")
        if count is not None and int(count) != len(self.process_instances):
            raise ValueError("paper-level process_instance_count must equal process_instances length")
        return self


class RQ3EvolutionInstance(ExtraAllowModel):
    id: int
    evidence_level: Literal["PAPER_CONTRIBUTION", "EXPLICIT_FIELD_CLAIM"]
    temporal_orientation: str
    temporal_basis: str
    time_period_or_years: str | None = None
    comparison_baseline: str | None = None
    evidence_base_count: int | None = Field(default=None, ge=1)
    evolution_direction: list[str] = Field(default_factory=list)
    field_maturity_signal: list[str] = Field(default_factory=list)
    research_method: list[str] = Field(default_factory=list)
    study_role: str
    ai_ml_llm_present: bool
    ai_ml_llm_role: list[str] = Field(default_factory=list)
    automation_target: list[str] = Field(default_factory=list)
    method_family: list[str] = Field(default_factory=list)
    data_source_type: list[str] = Field(default_factory=list)
    evaluation_depth: Literal["none", "technical_model", "representation_artifact", "interoperability_sharing", "analyst_user", "decision", "operational_outcome", "organizational_value"] = "none"
    representation_output_type: Literal["extracted_or_enriched_representation", "structured_knowledge_representation", "generated_representation", "decision_support_output", "quality_validation_output", "not_representation_focused"] = "not_representation_focused"
    evidence_atom_ids: list[str] = Field(min_length=1)
    relation_to_rq1_definition: list[str] = Field(default_factory=list)
    relation_to_rq2_process: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def rq3_evidence_invariants(self) -> "RQ3EvolutionInstance":
        if not self.ai_ml_llm_present:
            for vals in [self.ai_ml_llm_role, self.automation_target, self.method_family, self.data_source_type]:
                concrete = [x for x in vals if x not in {"not_applicable", "none", "unclear"}]
                if concrete:
                    raise ValueError("AI subfields must be not_applicable/empty when ai_ml_llm_present=false")
        if self.evidence_level == "PAPER_CONTRIBUTION":
            if self.field_maturity_signal:
                raise ValueError("paper contributions may not carry field maturity signals")
            concrete_directions = [x for x in self.evolution_direction if x not in {"no_direction_claim", "unclear"}]
            if concrete_directions:
                raise ValueError("paper contributions may not be reported as field evolution directions")
        if self.evidence_level == "EXPLICIT_FIELD_CLAIM":
            methods = set(self.research_method)
            secondary = self.study_role == "secondary_synthesis" or bool(methods & {"systematic_review", "scoping_review", "mapping_study", "bibliometric"})
            temporal = self.temporal_orientation in {"retrospective", "longitudinal", "predictive_future", "historical_origin"}
            comparative = self.temporal_basis != "none" and bool(self.time_period_or_years or self.comparison_baseline)
            # Match the RQ3 postprocessor: an explicit comparison may be stated in current-state wording.
            explicit_comparison = bool(self.comparison_baseline) and self.temporal_basis in {
                "explicit_year_comparison", "longitudinal_dataset", "bibliometric_time_series",
                "historical_comparison", "forecast_or_scenario", "other_explicit_comparison",
            }
            if not (secondary or temporal or explicit_comparison):
                raise ValueError("explicit field claim requires secondary-synthesis or temporal field design")
            if not comparative:
                raise ValueError("explicit field claim requires temporal/comparison basis")
            if secondary and (self.evidence_base_count is None or self.evidence_base_count < 2):
                raise ValueError("secondary field claim requires evidence_base_count >= 2")
        return self


class Phase3RQ3Response(ExtraAllowModel):
    record_id: str
    paper_meta: Phase3PaperMeta
    field_evolution_instances: list[RQ3EvolutionInstance] = Field(default_factory=list)
    rq3_notes: str | None = None


class CrossRQBridgeInstance(ExtraAllowModel):
    bridge_id: str
    record_id: str
    bridge_type: Literal["rq1_rq2", "rq1_rq3", "rq2_rq3", "rq1_rq2_rq3"]
    source_instance_ids: list[str] = Field(min_length=1)
    target_instance_ids: list[str] = Field(min_length=1)
    relation: str
    bridge_evidence_type: Literal[
        "direct_evidence_bridge", "shared_atom_bridge", "coded_relation_bridge",
        "deterministically_inferred_bridge",
    ]
    is_direct_evidence: bool
    direct_evidence_atom_ids: list[str] = Field(default_factory=list)
    supporting_evidence_atom_ids: list[str] = Field(min_length=1)
    evidence_atom_ids: list[str] = Field(min_length=1)
    inference_rule: str | None = None

    @model_validator(mode="after")
    def bridge_evidence_invariants(self) -> "CrossRQBridgeInstance":
        inferred = self.bridge_evidence_type == "deterministically_inferred_bridge"
        coded = self.bridge_evidence_type == "coded_relation_bridge"
        if inferred:
            if self.is_direct_evidence:
                raise ValueError("deterministically inferred bridge may not be marked direct")
            if self.direct_evidence_atom_ids:
                raise ValueError("deterministically inferred bridge may not claim direct relation atoms")
            if not self.inference_rule:
                raise ValueError("deterministically inferred bridge requires an explicit inference_rule")
        elif coded and getattr(self, "evidence_strength", None) == "model_coded_relation":
            # rc4 (F32): an RQ3 relation code is the model's coding, not a passage that states
            # the relation between two instances; it is not direct evidence.
            if self.is_direct_evidence:
                raise ValueError("model-coded relation bridge may not be marked direct")
            if self.direct_evidence_atom_ids:
                raise ValueError("model-coded relation bridge may not claim direct relation atoms")
            if self.inference_rule:
                raise ValueError("model-coded relation bridge must not carry an inference rule")
        else:
            if not self.is_direct_evidence:
                raise ValueError("direct/shared/coded bridge must be marked as direct evidence")
            if not self.direct_evidence_atom_ids:
                raise ValueError("direct/shared/coded bridge requires direct evidence atoms")
            if self.inference_rule:
                raise ValueError("direct/shared/coded bridge must not carry an inference rule")
        if not set(self.direct_evidence_atom_ids).issubset(set(self.supporting_evidence_atom_ids)):
            raise ValueError("direct evidence atoms must be a subset of supporting evidence atoms")
        expected = self.direct_evidence_atom_ids or self.supporting_evidence_atom_ids
        if self.evidence_atom_ids != expected:
            raise ValueError("evidence_atom_ids must equal direct atoms, or supporting atoms for inferred bridges")
        return self


class SharedConceptEvidence(ExtraAllowModel):
    concept_field: str
    concept_value: str
    source_instance_ids: list[str] = Field(min_length=1)
    evidence_atom_ids: list[str] = Field(min_length=1)


class SharedConceptVector(ExtraAllowModel):
    record_id: str
    vector_status: Literal["POPULATED", "SHARED_VECTOR_ZERO_RESULT"] = "POPULATED"
    source_rqs: list[Literal["RQ1", "RQ2", "RQ3"]] = Field(default_factory=list)
    concept_vector: dict[str, list[str]]
    concept_evidence: list[SharedConceptEvidence] = Field(default_factory=list)

    @model_validator(mode="after")
    def compact_matches_evidence(self) -> "SharedConceptVector":
        detailed: dict[str, set[str]] = {}
        for item in self.concept_evidence:
            detailed.setdefault(item.concept_field, set()).add(item.concept_value)
        for field, values in self.concept_vector.items():
            if set(values) != detailed.get(field, set()):
                raise ValueError(f"compact vector mismatch for {field}")
        if self.vector_status == "POPULATED" and not self.concept_evidence:
            raise ValueError("POPULATED shared vector requires concept evidence")
        if self.vector_status == "SHARED_VECTOR_ZERO_RESULT" and (self.concept_evidence or self.concept_vector):
            raise ValueError("zero-result shared vector must be empty")
        return self


class Phase3MergedMaster(ExtraAllowModel):
    record_id: str
    rq1_status: str
    rq2_status: str
    rq3_status: str
    rq1_definition_instances: list[dict[str, Any]] = Field(default_factory=list)
    rq2_process_instances: list[dict[str, Any]] = Field(default_factory=list)
    rq3_field_evolution_instances: list[dict[str, Any]] = Field(default_factory=list)


class Phase4RQ1RecordArtifact(ExtraAllowModel):
    record_id: str
    definition_instance_ids: list[str] = Field(default_factory=list)
    lineage_instance_ids: list[str] = Field(default_factory=list)
    boundary_concept_instance_ids: list[str] = Field(default_factory=list)
    concept_vector: dict[str, list[str]] = Field(default_factory=dict)
    intelligence_lineage_types: list[str] = Field(default_factory=list)
    boundary_relations: list[str] = Field(default_factory=list)
    intelligence_loci: list[str] = Field(default_factory=list)
    intelligence_status_conditions: list[str] = Field(default_factory=list)
    evidence_atom_ids: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def rq1_artifact_evidence_invariant(self) -> "Phase4RQ1RecordArtifact":
        any_instances = bool(
            self.definition_instance_ids
            or self.lineage_instance_ids
            or self.boundary_concept_instance_ids
        )
        if any_instances and not self.evidence_atom_ids:
            raise ValueError("RQ1 artifact with definition/lineage/boundary instances requires evidence atoms")
        return self


class Phase4RQ2RecordArtifact(ExtraAllowModel):
    record_id: str
    process_instance_ids: list[str] = Field(default_factory=list)
    pathway_types: list[str] = Field(default_factory=list)
    intended_consumers: list[str] = Field(default_factory=list)
    information_requirements: list[str] = Field(default_factory=list)
    requirement_types: list[str] = Field(default_factory=list)
    evidence_atom_ids: list[str] = Field(default_factory=list)


class Phase4RQ3RecordArtifact(ExtraAllowModel):
    record_id: str
    evolution_instance_ids: list[str] = Field(default_factory=list)
    maturity_signals: list[str] = Field(default_factory=list)
    evaluation_depths: list[str] = Field(default_factory=list)
    representation_output_types: list[str] = Field(default_factory=list)
    evidence_atom_ids: list[str] = Field(default_factory=list)


MODEL_REGISTRY.update({
    "phase3_rq1_response": Phase3RQ1Response,
    "phase3_rq2_response": Phase3RQ2Response,
    "phase3_rq3_response": Phase3RQ3Response,
    "phase3_merged_master": Phase3MergedMaster,
    "shared_concept_vector": SharedConceptVector,
    "cross_rq_bridge": CrossRQBridgeInstance,
    "phase4_rq1_record_artifact": Phase4RQ1RecordArtifact,
    "phase4_rq2_record_artifact": Phase4RQ2RecordArtifact,
    "phase4_rq3_record_artifact": Phase4RQ3RecordArtifact,
})
