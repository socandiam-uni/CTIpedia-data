# CTIpedia Human Validation Protocol v2

**Status:** pre-full-run validation protocol  
**Review issue addressed:** L1 (blocker) and part of L5  
**Codebook:** CTIpedia v4.0 pre-freeze

## 1. Purpose

This protocol validates decisions that can remove records or determine analytical routing. It deliberately separates:

1. formal publication-year eligibility;
2. Phase-1 title/keyword/abstract screening;
3. Phase-2 full-text eligibility and RQ routing;
4. Phase-3 instance extraction and evidence faithfulness.

Human-human reliability and machine-vs-human validity are different quantities and are reported separately.

## 2. Study-level sample

The default study-level reference sample contains 400 records. Sampling is deterministic and stratified to ensure that automatic exclusions are sufficiently represented rather than being overwhelmed by retained records.

Default allocation:

| Stratum | n |
|---|---:|
| deterministic EX6 year | 50 |
| Phase-1 EX1 | 100 |
| Phase-1 retained but absent from Phase 2 | 25 |
| Phase-2 EX2 | 50 |
| Phase-2 EX8 | 50 |
| Phase-2 ANALYTIC_KEEP | 100 |
| other Phase-2 non-analytic outcomes | 25 |

If a stratum contains fewer records than requested, the shortfall is redistributed deterministically across remaining eligible records. Population size, realized sample size, sampling fraction, and inverse sampling-fraction analysis weight are retained per stratum.

The sampling seed is fixed in the sample manifest. Reviewer workbooks are blinded to machine labels, validation strata, and sampling weights.

## 3. Evidence available to reviewers

### Formal year
Reviewers see raw and verified year metadata plus the recorded year source/provenance. They judge only publication-year eligibility under the frozen cut-off policy.

### Phase 1
Reviewers see only the same information available to the Phase-1 decision: title, keywords, abstract, and bibliographic metadata. Full text and machine decisions are not shown.

### Phase 2
Reviewers judge the full paper using the linked PDF/full-text locator. They are not restricted to semantic windows or evidence atoms for the eligibility/routing decision.

### Phase 3
Reviewers evaluate candidate instances against the supplied evidence and may add missed instances. Evidence-support coding is separate from candidate inclusion.

## 4. Independent coding

Two human reviewers code independently before seeing machine labels or each other's decisions.

Study-level tasks:
- formal-year eligible: YES / NO / UNCLEAR;
- Phase-1: INCLUDE_CANDIDATE / MAYBE_FULLTEXT / EXCLUDE;
- Phase-1 exclusion code where applicable;
- Phase-2 disposition: ANALYTIC_KEEP / BACKGROUND_KEEP / EXCLUDED / MANUAL_PENDING / REPAIR_PENDING;
- Phase-2 routes: A1 / A2 / B;
- Phase-2 exclusion code where applicable.

Instance-level tasks:
- candidate INCLUDE / EXCLUDE;
- evidence support YES / PARTIAL / NO;
- coded values in reviewer_codes_json when the unit is included;
- missed instances in the corresponding *_Added sheet.

## 5. Adjudication

After independent coding, disagreements are exported. Reviewers resolve disagreements using the frozen inclusion/exclusion protocol and Codebook v4. The adjudicated workbook becomes the human reference.

Adjudication must not modify the machine output. Every adjudicated change is attributable to a reviewer disagreement or an added human instance.

## 6. Human-human reliability

Before adjudication report, per task:
- number of jointly codable observations;
- percent agreement;
- Cohen's kappa;
- nominal Krippendorff's alpha;
- Gwet AC1;
- route-set exact agreement and mean Jaccard for multilabel routing.

No value obtained by manual confirmation of a machine decision is labelled inter-rater reliability.

## 7. Machine-vs-human validity

Against the adjudicated human reference report separately:

### Formal-year gate
- precision;
- recall;
- specificity;
- negative predictive value;
- F1;
- 95% Wilson confidence intervals.

### Phase-1 retention
Positive class = retained for further assessment. The key safety quantity is **recall**, because a false negative is an incorrectly excluded potentially relevant record.

### Phase-2 analytic eligibility
Positive class = ANALYTIC_KEEP. Report the same metrics.

### Phase-2 EX2 and EX8
Treat each exclusion code as its own binary classifier and report precision/recall/specificity/NPV/F1.

### Phase-2 routes
Report separate binary validity for A1, A2 and B.

Because exclusions and rare strata are deliberately oversampled, both raw validation-sample metrics and inverse-sampling-fraction weighted descriptive estimates are retained. The weighting does not replace stratum-specific reporting.

## 8. Phase-3 validity and faithfulness

For each of RQ1, RQ2 and RQ3:
- precision of machine-proposed instances against human adjudication;
- recall based on human-added missed instances;
- F1;
- evidence-support rate among included machine instances;
- full-support and full-or-partial-support rates.

This directly distinguishes evidence existence from evidence faithfulness.

## 9. Decision rule before full run

The protocol does not define a single universal kappa/accuracy threshold that would conceal task-specific errors. Before the full run:

1. every false exclusion in Phase 1 and Phase 2 is reviewed qualitatively;
2. systematic error patterns require a rule/prompt/code change and re-validation;
3. any change that affects an eligibility gate invalidates the corresponding prior validity estimate;
4. the full run starts only after the validation sample and analysis code are frozen.

Final quantitative acceptance thresholds, if used, must be declared before examining the adjudicated aggregate results.

## 10. Files produced

- validation_study_sample_manifest.jsonl/xlsx
- validation_auto_reference.jsonl
- validation_sampling_audit.json
- validation_reviewer_A.xlsx
- validation_reviewer_B.xlsx
- validation_disagreements.jsonl/xlsx
- validation_agreement_summary.json
- validation_agreement_metrics.xlsx
- adjudicated human-reference workbook

All artefacts retain source hashes and a fixed sample seed.
