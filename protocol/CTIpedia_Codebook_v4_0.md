# CTIpedia Codebook v4.0 — Transparency, Provenance, and Fidelity

**Status:** frozen, version **4.1** (2026-11-19) for the full-corpus run: 4.0-rc9 (2026-11-10, the S500 run) plus the S500 findings D42–D47 (freeze record `Codebook_v4_1_freeze_2026-11-19.md`). Before that: release candidate 4.0-rc9 (2026-11-10; rc8 of 2026-11-09 plus D41), for the S500 run. Applied: the M2 adjudication (rc2, `M2_adjudication_record_v4_rc2.md`), the two 24-paper L7 runs (rc3, `Codebook_v4_rc3_L7_pilot_decisions.md`; rc4, `Codebook_v4_rc4_pilot24_decisions.md`), stated-only coding D30–D33 (rc7, `Codebook_v4_rc7_stated_only_proposal.md`, tested in the A/B run), the RQ2 scope rules D34–D39 from the recall check (rc8, `Codebook_v4_rc8_recall_D34_D39.md`) the J7 vocabulary decision D40 and the RQ2 instance origin D41 (preflight audit). Freeze record: `Codebook_v4_rc9_freeze_2026-11-10.md` (rc9; basis `Codebook_v4_rc8_freeze_2026-11-09.md`). A change after the freeze needs version 4.1.  
**Effective date:** 2026-10-07 (rc2: 2026-10-16; rc3: 2026-10-24; rc4: 2026-10-27; rc7: 2026-11-05; rc8 and freeze: 2026-11-09; rc9: 2026-11-10).  
**Supersedes for new runs:** Codebook v3.1. The v3.1 DOCX remains an immutable historical artifact.

## M1 — One version contract
All normalized analytical outputs use v4 semantics. Numeric RQ2 pathway labels are retired from new analytical outputs; semantic labels are used instead. Legacy values may be accepted only at compatibility boundaries and must be normalized before synthesis. The machine-readable JSON next to this file is the normative codebook contract. Runtime enums in `pipeline/slr_core.py` must validate against it.

## M2 — Open-coding derivation pilot
Before v4 is frozen, 24 diverse papers are open-coded without consulting A1–A13. The four papers used during v4 development (Conti; Schlette et al.; Ainslie et al.; Friedman/Bouchard) are excluded. Emergent concepts are mapped to v4 only after open coding. Vocabulary additions/removals are documented, and the Other-rate audit is rerun.

**As executed (2026-10-16):** one LLM-assisted open-coding pass (Anthropic Claude, a different model family from the GPT extraction pipeline) without consulting A1–A13; 942 passages with page, exact quotation (each verified against the PDF), open code and memo. Consolidation into 15 inductive themes and an audit against v4 were AI-assisted (ChatGPT); the adjudication was made by the human reviewer (MM). No second independent open-coding pass was made. The pass is therefore a vocabulary challenge, not a reliability measure, and its codes are not result data. The adequacy of the revised vocabulary is tested empirically by the J7 Other-rate audit in the 24-paper L7 pilot.

## M3 — Definition gate
Explicit CTI definitions pass directly. A strong implicit definition requires **Object plus at least one substantive characteristic**: Form, Purpose, Process Link, Boundary, or Necessary Condition. Generic `cybersecurity_domain` scope is never sufficient as the second condition. The old 2-of-4 count is retained only as an audit statistic, not as an admission rule. Explicit and strong-implicit definitions remain separate in synthesis.

**Operationalization of “explicit” (rc2, review finding N8).** A statement is an explicit CTI definition when CTI is the grammatical subject (also as abbreviation or with an expansion in parentheses, e.g. “Cyber threat intelligence (CTI) is …”) and either
- a definitional verb is used: *is/can be defined, understood, described, characterized, conceptualized, seen, viewed, regarded or considered as*; *refers to*; *means*; *denotes*; *we/the authors/X define CTI*; or
- a copula (*is/are*) assigns CTI to a nominal genus: knowledge, information, data, intelligence, insight, evidence, product, process, practice, discipline, capability, service, function, activity, analysis, assessment, collection, set, body, form, type, kind, subset, understanding, awareness, output, outcome, result, term, concept, notion or means.

Compositional verbs (*comprises, consists of, includes, involves, encompasses*), evaluative or functional predicates (*is important*, *is used to*) and negated predicates (*is not merely data*) are not explicit; such statements can pass only through the strong-implicit path. Explicitness describes the form of the statement, not its richness: “CTI is a cybersecurity capability” is explicit, and its thinness shows in the axis coverage. Copula definitions such as Gartner's (“Threat intelligence is evidence-based knowledge …”) are explicit.

**rc3 clarifications (first L7 run, `Codebook_v4_rc3_L7_pilot_decisions.md`).**
- *Grammatical subject.* A non-restrictive relative clause on a CTI name counts as CTI being the subject (“Cyber threat intelligence (CTI), which involves …”; “… referred to as TI, which can be defined as …”): with a definitional verb or copula + genus it is explicit, otherwise it can pass only the strong-implicit path. A CTI name that is the object of a preposition (“examples of CTI include …”), the head of a level subtype (“strategic threat intelligence means …”) or a modifier of another noun (“threat intelligence sharing platforms”, “CTI teams”) is not the subject. *is referred to as* is a definitional verb; *provision* is a genus.
- *Characterizing predicates.* “CTI focuses on / deals with / concerns / covers / describes / captures …” states what CTI is about and opens the strong-implicit path (never explicit).
- *Units of CTI.* A definition of one unit (“a piece of CTI refers to …”) is a strong-implicit candidate, never explicit.
- *Level typologies.* A statement that divides CTI into levels or types (strategic, operational, tactical, technical) is level information (M6), not a definition of CTI, and does not on its own make a paper eligible for A1.
- *The paper's own abbreviation.* An abbreviation that the paper itself introduces for a CTI name (“actionable threat intelligence (TI)”) counts as that name in that paper only, for RQ1 and RQ3; the introducing passage is recorded with the instance and the wording is never changed. A bare “TI” is never read as CTI globally.
- *The model's statement type is advisory.* The deterministic rules above decide. When the model calls an accepted statement a non-definition, the instance is kept with `model_class_conflict` and a person decides in the review.

## M4 — Cell-level provenance
Every coded value in a definition instance has its own evidence mapping:
- `definition_stated`: supported by the definition statement itself;
- `context_stated`: supported elsewhere in the paper and explicitly linked to the definition/conceptualization;
- `analytically_derived`: deterministic researcher/pipeline projection from supported source codes;
- `absent`: the dimension/value is explicitly coded as absent or unspecified; no positive source claim is implied.

The strict definition matrix contains only `definition_stated` values. The extended conceptualization matrix may additionally contain `context_stated` values. Analytical derivations are reported separately.

rc3: the single values of A10 and A11 need their own entry like every other value. A coded absence (`none`, `none_stated`, `unspecified`) whose entry is missing is derived as `absent` (recorded in `cell_evidence_derived`); a positive value is never derived. A candidate that fails a check is kept with its full coding and all failed checks (`rejection_reasons`), shown in the RQ1 review, and passes the gate again only when a reviewer supplies the missing evidence.

## M5 — Definition genealogy
`definition_explicitness` and `definition_provenance` are orthogonal. Provenance distinguishes current-paper statements, cited definitions, composite syntheses, and unresolved origins. Origin resolution follows DOI → BibTeX key → normalized author/year → text-similarity candidate. Similarity alone never establishes identity. Results are reported both as definition instances and as unique definition families.

## M6 — Source-reported levels
Source-reported labels are preserved losslessly, including `technical`. Source level, attribution, source citation and evidence atoms are retained separately from `derived_level_projection` (tactical/operational/strategic/mixed/not_projected). A source's use of the adjective “technical” is not enough; it must explicitly denote a level/type/category. A level typology is recorded here, on the paper's definition, and never as a definition of its own (rc3).

## RQ2 contribution and evaluation semantics
A paper may contribute by applying, extending, proposing, critiquing, or evaluating CTI processes/models. These are multi-valued contribution modes. **Validation or expert evaluation of the paper's own newly proposed artifact does not by itself make `evaluates` a CTI contribution.** Such cases are recorded as `evaluation_present=true` with `evaluation_scope=self_evaluation_of_proposed_artifact`. `evaluates` is reserved for a substantive evaluation of existing CTI processes/models/workflows, a comparative evaluation, or evaluation as an independent paper-level contribution.

## RQ2 requirements, pathways and feedback
Requirements/Direction remain structural elements rather than a fifth Create–Share–Use domain. `directs` and `triggers` are valid forward relations. New outputs use semantic pathway labels: `input_only`, `creation_only`, `sharing_only`, `usage_only`, `creation_sharing`, `sharing_usage`, `creation_usage`, `co_present_csu_unlinked`, `integrated_csu_verified`, `learning_loop_verified`, and `partial_or_other`.

Strict feedback requires source, mechanism, return target, and an evidence-supported return relation. Two-of-three component evidence is retained as `partial`; a generic feedback mention is `mention_only`. Only strict, connected feedback can establish a learning loop: `learning_loop_verified` requires `integrated_csu_verified` in the same process instance and strict feedback whose return relation shares a node with a forward relation of that instance (rc3). Strict feedback without an integrated pathway stays `feedback_status=strict`; it is not a learning loop.

Pathways are linked through identical node names (case-insensitive). Names are not matched approximately; `co_present_csu_unlinked` instances are checked in the RQ2 review.

## RQ3 fidelity
RQ3 remains a full analytical track. Paper-level technical evaluation or validation is not automatically evidence that CTI as a field has been evaluated or matured. Field claims require explicit CTI-field evidence plus the temporal/comparative gate.

A secondary study is a survey, review, systematization of knowledge (SoK), mapping or bibliometric study, not a questionnaire or interview study (`paper_type=survey` means a literature survey). Only `is_secondary_study` makes a paper a high-priority secondary study in the RQ3 gate (rc3); a disagreement with the Phase-2 flag S4 is shown in the review (`secondary_study_flag_conflict`), because S4 restricts A1.

## RQ1 vocabulary changes in rc2 (M2 adjudication)
- **A9 `confidence_uncertainty`** (new): the definition or its explicitly linked context requires CTI to carry a statement of epistemic certainty, confidence or uncertainty about the intelligence itself (confidence levels, likelihood estimates, certainty scores). Not trust in a source (`trusted`), traceability of origin (`provenance`) or verification status (`validated_verifiable`). Evidence: 01786 p. 7 separates the certainty of a piece of information from trust in its source; 02092 p. 23; 02878 p. 2.
- **Escape value `other`** (new) on A1–A9, A13 and the six `intelligence_meaning` dimensions. Before rc2 no RQ1 axis contained `other`, so the strict output schema made the J7 audit structurally 0. A10 and A11 remain closed scales.
- **Decision rules instead of new values:** a shared model of adversary behaviour is A2 `ttp`, or `structured_object` when it is a formal machine-readable model (M2-05). Published vendor or APT threat reports and security blogs are A8 `osint`; subscription vendor intelligence is `vendor_feeds`; reports about the organisation's own incidents are `incident_reports` (M2-06). Indicator lifetime/decay is not a temporality; it is coded as A9 `timely` where the definition requires freshness, and A11 stays unchanged (M2-07). No `actionability_basis` axis: `locus=consumer_context_relation`, `necessary_conditions=consumer_fit` and RQ2 usage represent it (M2-04).
- **Deferred:** A9 `clarity_interpretability`. The pilot evidence is effectively one text family (06628 p. 9 = 04963 p. 18, a general data-quality list); 01195 p. 5 concerns interoperability across organisations. Added only if J7 shows it.

## J7 — Other-rate audit
`other` is an escape hatch, not a default category. It is used only when the passage states a characteristic on that axis that no listed value represents without semantic distortion, never for uncertainty, absence or an undecided value. Every use requires an `other_notes` entry (axis, short description in the source's terms, evidence atom IDs); an un-noted `other` is flagged (`other_audit_flags`) and never supplies implicit-gate substance. For each axis:
[
OtherRate_f = \frac{\text{instances with other on }f}{\text{instances with non-empty }f}
]
Audited axes: A1–A9, A13, the six `intelligence_meaning` dimensions, and the RQ3 axes whose vocabulary contains `other`. If the rate exceeds 5%, the vocabulary must be reviewed before the next freeze. Counts are always reported with the rate, because on sparsely populated axes a single `other` can exceed 5%. Freeze basis is the unreviewed primary-model Phase-3 output of the L7 pilot (`pipeline/j7_other_rate_gate.py`); the reviewed Phase-4 audit and the Claude second coder are reported as sensitivity.

## Reproducibility
New Phase-3/4 outputs carry codebook, schema, prompt, retrieval-configuration and pipeline revision provenance. The v4 pilot is a pre-freeze validation step; any changes emerging from the 24-paper adjudication are applied as explicit follow-up commits before the v4.0 freeze. The rc2 and rc3 changes are such commits; outputs carry `codebook_release_candidate`.

## Review provenance (rc3)
Review decisions record their source: `reviewer` (a person), `author_override`, `ai_assisted` (an AI assistant prepared or made the decision; `reviewer_name` = `AI_ASSISTED:<tool>`) and `auto_accepted` (taken over by [A]). Only `reviewer` and `author_override` count as human review; `ai_assisted` is never human gold. A routing MODIFY is stored as `HUMAN_MODIFIED` or `AI_ASSISTED_MODIFIED` accordingly. Phase-2 gate judgments are changed only through the review workbook or by re-extraction, never by editing pipeline files.

## Changes in rc4 (second L7 run, 2026-10-27)
The RQ1/RQ3 vocabularies are unchanged; the J7 proposals from the second run are decided after the rc4 run. Rules (details and cases: `Codebook_v4_rc4_pilot24_decisions.md`):
- **D12** zero results are kept by the extraction and resolved at the merged master (MODIFY + REMOVE_ROUTE for extracted-but-empty tracks, which [A] may apply).
- **D13/D14** RQ2 relation ends are typed with fixed roles; integrated pathways and learning loops are checked on the directed information flow; delivery to a consumer or defensive system is not feedback; feedback has a scope (local correction vs process level).
- **D15** RQ3 instances state their evidence origin; only a claim of change over time (`temporal_change`) is temporal, a claim about the current state (`field_state`) is not; operational value needs an operational, decision or organisational effect.
- **D16–D18** cross-RQ bridges carry their evidence strength (RQ3 relation codes are never direct evidence); RQ3 corpus syntheses are prevalence, recurring field claim or temporal change (publication years are no temporal evidence); relational labels need one linking process instance.
- **D19** cited definition sentences are not the paper's own statement; lineage and boundary instances outside A1 are context; families are candidates until adjudicated.
- **D20** citation searching (snowballing) runs inside the pipeline in waves; new records pass the same gates; inaccessible full texts are EX9.

## Changes in rc5–rc8 and the freeze (2026-11-09)
rc5 and rc6 changed only the machinery (repair ledger, carry-over of review decisions, one evidence policy: no later step cuts what an earlier review released). Rules and vocabulary:
- **D30** RQ2/RQ3 values of the cell-guarded fields need `cell_evidence`, an atom that states the value. A value without valid evidence is removed at import and logged in `auto_corrections` (stated-only coding).
- **D31** RQ2 relations whose node types fit no role of the relation are removed at import.
- **D32** REEXTRACT at an API review gate only for a technical defect; content is corrected in the review.
- **D33** every other RQ2/RQ3 list value cites its atoms (`value_atoms`, soft: flagged, not removed).
- **D34** `claimed_benefits` (RQ2 instance): benefits a paper claims for its own artifact, method or process, also expected ones or ones stated only in abstract, introduction or conclusion. Same values as `outcomes`, a D30 field. Never the usage domain, never a structural outcome, never `concept_outcome`; own concept `concept_claimed_benefit`. `outcomes` stay effects reported for the process.
- **D35** handing CTI to a system of the same organisation or pipeline is usage, not sharing.
- **D36** people checking, correcting, linking, curating, approving or publishing CTI inside a tool are process steps; checking or curating is creation, not a decision; publishing to other platform or community users is sharing.
- **D37** performance figures and development-time comparisons are evaluation, neither outcome nor feedback.
- **D38** `information_requirements` are consumer information needs only; requirements on platforms, tools, formats or exchange are governance conditions or barriers.
- **D39** `intended_consumers` are the users the paper names for its own artifact or process, also when named only in the motivation.
- **D40** (J7 on the unreviewed primary answers of the A/B run: RQ3 `research_method` other 5/31, `claimed_shift` other 2/31) new values: `research_method` `conceptual_argumentation` (this paper's own work is argument, conceptual analysis or a proposed concept or framework, without collecting or analysing data) and `comparative_artifact_analysis` (this paper compares existing tools, platforms, standards or formats on stated features or criteria); `claimed_shift` `from_reactive_to_proactive`. The RQ1 axes above 5 % have denominators below 20 (one `other` each); they keep `other` and are reported with counts.

- **D41** (preflight audit 10.11.2026: in the A/B run 11–13 of 31 RQ2 instances were not the paper's own process, but cited systems, the systems a review describes, or generic CTI descriptions, and Phase 4 counted all) every RQ2 instance names its origin: `own_contribution` (a process the paper proposes, designs, implements, observes, surveys or evaluates as its own object of study), `referenced_work` (the process of a cited system, model, platform, standard or study the paper only describes; `origin_reference` = its name), `background_description` (a general description without a specific source) or `unclear`. Only `own_contribution` enters the RQ2 synthesis, the cross-RQ bridges, the concept vectors and the integration; the others are listed apart, referenced works grouped by name. Extraction is unchanged otherwise: nothing a paper describes is dropped.

**Freeze.** v4.0 is frozen with rc9 (rc8 plus D41, before any S500 answer existed). The J7 audit of the S500 run is reported with the results; what it finds goes into 4.1, not into the running v4.0.

## Version 4.1 (2026-11-19): S500 findings for the full-corpus run

Freeze record: `Codebook_v4_1_freeze_2026-11-19.md`. Unchanged: the inclusion criteria I0–I2, the RQ2 extraction (`prompt8_rc9`, D30–D41) and the RQ3 coding rules apart from D46.

- **D42** Phase-2 model `gpt-6.1-terra` for the full corpus, as a documented deviation from the pre-registered S500 check rule (KEEP: route agreement 0.83 < 0.85). In the blinded review of the 35 disagreements `gpt-6.1-terra` had no false exclusion and 5 false inclusions, `gpt-5.6-terra` 5 false exclusions. A missed paper is lost; a wrongly kept one can still leave at Gate 15 or 25b. The full run processes the S500 records again, so both models' Phase-2 decisions are reported for 468 records (sensitivity).
- **D43** Phase-2 exclusion codes: `EX2` threat intelligence is present but not central (only a buzzword or background, or a CTI feed, dataset or IoC list used as a replaceable input of another system); `EX3` security technology or study without any threat-intelligence reference. I1 is unchanged; only the reported reason is sharpened (S500: the models swapped EX2 and EX3 in 71 records both excluded).
- **D44** Phase 1: a title-only record (abstract under five words, no keywords) is never excluded in Phase 1 and goes to the full-text check (S500: 7 title-only records, 5 of them analytic in the end).
- **D45** M3 candidate rules: past tense and attribution verbs followed by "as" and a nominal genus ("Gartner defined/considers CTI as evidence-based knowledge"), an apposition between the CTI name and the definitional verb (explicit); "known as"/"referred to as" with a genus before or the content after, a genus apposition right after the CTI name ("CTI, the practice of …"), the participle "referring to", the predicates "entails" and "centers on", an adverb before the predicate, a relative clause after a dash (strong-implicit path); the broken form "- CTI)" is read as "(CTI)" for the classification. S500: 13 of 32 candidates rejected for lack of definitional predication pass; all 44 accepted definitions stay accepted. Pronoun subjects ("It involves …") stay outside (limitation).
- **D46** RQ3 `research_method` `narrative_review` (S500 J7: 22 of 24 `other` were non-systematic literature reviews). It is not a systematic secondary design for explicit field claims, as before.
- **D47** Snowballing in the full run: one wave, counted and reported; whether the new candidates are screened is decided after the counts.
