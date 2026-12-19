# Human Validation Protocol v2 – Addendum B8 (post-run validation)

**Status:** FROZEN, 07.12.2026, released by the author (Mathis Müller). Design: single reviewer, 25 % subset, pack 03 time-boxed to 4 h. Pack 01 was released at 08:01:45 UTC, shortly before the freeze; no row was coded before the freeze. Changes after this point only as a dated amendment below.
**Date:** 05.12.2026 · **Run:** `full_v4_1` · **Sample:** step 32, seed `20260723`, `study_sample_sha256 d87a8929…`

## 1. Why an addendum

Protocol v2 (Section 9) placed the human validation before the full run. The full run was completed first; step 32 drew the
registered sample afterwards (400 studies, 120 instances per track). The validation is therefore a **post-hoc measurement of
the run's error**, not a gate that could have stopped it. The addendum records this deviation and the procedure decided
under B8, and it declares the consequences of the results before any adjudicated result is seen (Section 9, last paragraph).

## 2. Unchanged

- Sample, strata, seed, inverse-sampling-fraction weights and the six step-32 files (hashes in the KI_32 protocol).
- Tasks and allowed values per stage (Section 4), adjudication (Section 5), metrics (Sections 6–8).
- Human-human reliability and machine-vs-human validity are reported separately; no value obtained by confirming a machine
  decision is called inter-rater reliability.

## 3. Release procedure (new)

The step-32 audit found two indirect hints at machine labels in the reviewer workbooks: shared record IDs across sheets
(a record in Phase 1 but missing from Phase 2 was excluded by the machine) and a Phase-3 row order that follows the sampling
criteria. The workbooks are therefore not handed out as they are. `pipeline/validation_release.py` derives six packs per
reviewer: formal year, Phase 1, Phase 2, RQ1, RQ2, RQ3.

1. **Sequential release.** A pack is released only after the previous pack was returned. Release and return are logged
   with UTC time and SHA-256 (`release_log.json`). A returned pack whose locked columns differ from the released pack is
   rejected.
2. **Order.** Rows are shuffled per reviewer and pack with a seed that does not depend on the strata (`20261205`).
3. **Pseudonymous study tasks.** Study packs carry task IDs instead of record IDs. The key stays with the project lead.
4. **Verified full-text access.** Phase-2 PDFs are resolved and copied under the task ID before release; a missing PDF
   blocks the release of pack 03.
5. **Prior exposure.** Each answered row records whether the reviewer saw the pipeline's decision on this record before
   (gate review, B7 reading, audits). Results are reported with and without exposed rows.

## 4. Reviewer design (decision B8)

**Chosen (author, 07.12.2026, binding once this file is frozen): single reviewer on a stratified 25 % subset (option b,
reduced coverage), with a time-boxed Phase-2 pack.**

| Element | Rule |
|---|---|
| Reviewer | Reviewer A = the author. One human reviewer. No human-human reliability is estimated; the paper says so. |
| Coverage | `prepare --subset-fraction 0.25 --subset-manifest validation_study_sample_manifest.jsonl`: 25 % per validation stratum (about 102 of 400 studies) and 25 % per track (30 of 120 instances each). Selection by hash with seed `20261205`, fixed before any row is seen. |
| Packs 01, 02, 04, 05, 06 | Coded completely. |
| Pack 03 (Phase 2, full PDF) | Time-boxed to **4 hours** of reading. The reviewer codes the rows in the order given (randomised, independent of the strata, Section 3) and stops when the time is used. The pack is returned with `--allow-incomplete` and the reason. No row is chosen or skipped by the reviewer, so the coded rows are a random part of the subset. |
| Prior exposure | The author released the gate decisions of the run. Exposure is recorded row by row (Section 3, item 5); results are reported with and without exposed rows. |
| Models | Not used as reviewers. The cross-model second coder is reported separately as model-model agreement. |

Options (a) as registered (two reviewers, full sample) and (c) partial double coding need a second reviewer who took no
part in the gates; none was available before the paper deadline (confirmed by the author on 07.12.2026). If one becomes
available later, reviewer B is added with the same tool and the design becomes (c); this addendum is then amended.

## 5. Estimation and pre-declared consequences

**Estimation (fixed before any coded row is seen):**

- Study gates: weighted by the inverse sampling fraction of step 32. Rows the reviewer did not code (outside the subset,
  beyond the time box) are left out; the coded rows of a stratum carry its weight (rows in sample / rows coded,
  `evaluate_validation_agreement.py`, 07.12.2026). Strata without a coded row are named; the estimate does not cover them.
- Phase 3: step 32 oversamples on purpose (critical instances 30 % of the sample; RQ2 non-own instances 15 %). In
  `full_v4_1`, critical instances are 47 % of RQ1, 17 % of RQ2 and 8 % of RQ3, and non-own instances 62 % of RQ2.
  Precision and evidence support are therefore weighted back to the track per sampling stratum (non-own, critical,
  routine). Population statements and the thresholds below use the weighted value; the unweighted value describes the sample.
- With about 30 instances per track the intervals are wide (27 of 30 correct: 95 % CI about 74–97 %). Consequences follow
  the point estimate; where the lower bound of the interval lies below a threshold, the paper names this uncertainty.

**Consequences:**

The run is not repeated because of the validation. The results decide how the findings are reported and which targeted
corrections are made.

| Quantity | Consequence |
|---|---|
| Every human-confirmed false exclusion (Phase 1 or Phase 2) | Read qualitatively (v2, Section 9.1). A recurring pattern leads to a targeted human re-review of the matching machine-excluded population, reported as a correction with counts. |
| Phase-1 retention recall, weighted | Below 0.95 (point estimate): all 254 machine EX1 records are screened by a person and the corpus counts are reported before and after. |
| Phase-2 analytic eligibility, recall | Below 0.90: the EX2 periphery analysis (part C) is promoted from exploratory to a reported sensitivity analysis. |
| Phase-2 routes A1/A2/B | Reported per route; no threshold. |
| Phase-3 precision per track | Below 0.80: the findings of that track are reported with the error rate next to every count, and the paper states that they are not corrected for it. |
| Phase-3 evidence support (full or partial) | Below 0.90: the evidence-binding claim of the method is qualified in the paper. |
| Reliability (κ, α, AC1) | Reported with *n*; no threshold. Values below 0.60 are discussed with the disagreement categories. |

## 6. Reporting

- Design, reviewers' roles, dates of release and return, and the prior-exposure share.
- Coverage per pack: rows in the subset, rows coded, time used for pack 03.
- Weighted and unweighted values side by side; for Phase 3 the counts per sampling stratum.
- Per task: *n*, raw and weighted metrics with 95 % Wilson intervals, as in v2 Sections 6–8.
- All deviations: timing (Section 1), design (Section 4), release procedure (Section 3).
