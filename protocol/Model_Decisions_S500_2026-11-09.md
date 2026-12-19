# Model and prompt decisions for the S500 run (2026-11-09)

**Basis:** A/B test rc7 + GPT-6 models (`protocol/AB_Test_rc7_Models_2026-11-05.md`), report `results/_ab_rc7_20261105/AB_REPORT.md`, pre-registered rules `pipeline/ab_test/ab_decision_rules.json` (version `ab_rc7_models_rules_v2_2026-11-08`, SHA 2976a5a27039 at workbook build and at report). 20 fresh records, blinded AI-assisted review (Codex, GPT-6.1-sol, high reasoning), 0 open review rows.

**Where the settings live:** `pipeline/PIPELINE_VERSION_CURRENT.json` (`default_models`), `pipeline/API_RUNTIME_PROFILE_v4.json` (`models`), and the defaults of both runners (`$MODEL_PHASE1`, `$MODEL_PHASE2`, `$MODEL_PHASE3_RQ1`). `START_S500_RUN.ps1` reads the models from the version file and sets them for the run. `ab_test_selftest.py` checks that the three places agree.

## Results of the pre-registered rules

| Rule | Question | Result | Numbers |
|---|---|---|---|
| R1 | rc7 (D30/D31) instead of rc4 for RQ2/RQ3, both on gpt-5.6-terra? | KEEP CURRENT | error share incl. omissions A (rc4) 0.90, B (rc7) 0.77: −14 %, rule required −30 % |
| R2 | keep D33 (value atoms) on top of rc7? | ADOPT | C 0.36 vs D (without D33) 0.42 |
| R3 | gpt-6.1-terra instead of gpt-5.6-terra for Phase 3? | ADOPT | 0.43 vs 0.70 |
| R4 | gpt-6-luna instead of gpt-6.1-terra for Phase 3? | KEEP CURRENT | E 0.69 vs C 0.43 |
| R5 | gpt-6-luna instead of gpt-5.6-luna for Phase 1? | ADOPT | to_phase2 agreement 1.0; 2/3 correct each in the disagreements |
| R6 | gpt-6.1-terra instead of gpt-5.6-terra for Phase 2? | KEEP CURRENT | route agreement 0.95; correct in the 5 disagreements: gpt-5.6-terra 5/5, gpt-6.1-terra 4/5 |

## Settings for the S500 run

| Stage | Setting | Rule |
|---|---|---|
| Phase 1 | gpt-6-luna | R5 |
| Phase 2 | **gpt-5.6-terra**, plus the 100-packet check below | R6 |
| Phase 3 RQ1–RQ3 | gpt-6.1-terra | R3, R4 |
| D33 value atoms | on (`CTIPEDIA_VALUE_CITATIONS=1`) | R2 |
| RQ2/RQ3 prompts | rc7 rules D30–D33 plus codebook rc8 and rc9 (RQ2 `prompt8_rc9` = `prompt7_rc8` plus D41 instance origin, RQ3 `rc8_prompt6`) | **documented deviation from R1**, see below |
| Codebook | v4.0, rc9 (rc8 of 09.11. plus D41 of 10.11.), frozen | `Codebook_v4_rc9_freeze_2026-11-10.md` (basis and D40: `Codebook_v4_rc8_freeze_2026-11-09.md`) |
| Run name | `s500_wave1_rc9` | re-audit N05 (10.11.2026): named after the codebook it runs |
| Phase-2 round 1 | **every released atom** (`--round1-all-atoms`); round 2 only for review-requested full rechecks | F06, section below |
| Second coder | Claude (haiku-5-5 Phase 1, sonnet-5-5 Phases 2–3), effort medium | unchanged |

## Documented deviation from R1

**What R1 says.** R1 compared the rc7 prompt with the rc4 prompt on gpt-5.6-terra (arms A and B). The error share fell from 0.90 to 0.77, a relative drop of 14 %. The pre-registered threshold was 30 %, so R1 reads KEEP CURRENT: rc4 would stay the production prompt.

**Why the S500 run still uses rc7/rc8.**
1. R1 answers a question the production setting no longer asks. R3 moved Phase 3 to gpt-6.1-terra. The combination rc4 × gpt-6.1-terra was not part of the design, so no arm measured it. The only prompt evidence on the production model is arm C (rc7 × gpt-6.1-terra, 0.36) and arm D (rc7 without D33 × gpt-6.1-terra, 0.42). C is the best of all arms.
2. D30/D31 are codebook rules, not prompt wording. Stated-only coding with cell evidence, and the removal of relations whose types fit no role, implement the codebook's provenance principle (M4) for RQ2 and RQ3. With rc4 these safeguards are missing and every unsupported value has to be caught in the review.
3. The recall check (D34–D39) was run on rc7/rc8. Its result (element recall 94 % against the rc8 codebook in the final rerun) holds only for this prompt line. It is development evidence for rc8, not a validation of rc9: D41 (instance origin) was added after it and is validated in the S500 validation set (`d41_origin_validation.py`). A return to rc4 would need a release branch without #49 and a new recall check, with no evidence that it would do better on gpt-6.1-terra.

**What this costs.** Prompt and model are confounded in the comparison of C with A. The error reduction from A (0.90) to C (0.36) cannot be split into a prompt part and a model part. B (0.77) suggests that the prompt alone gives part of it on the old model. The methods section reports R1 with its numbers, the deviation and these reasons.

## Phase 2, round 1: every atom (F06)

**Finding F06 (external audit 06.11.2026).** Round 1 of the full-text gate judged on a quota sample of a record's atoms (per question group: S0 30, RQ1 40, RQ2 30/30/30/20, RQ3 60, general 20, at most 90,000 characters, by relevance and page spread). Round 2 added the remaining atoms only for records that stayed. A record excluded in round 1 never saw the rest. In the A/B run, round-1 packets held 72 % of the atoms (range 47–100 %); 4 of 20 records were excluded in round 1, two of them on 58 % and 61 % of their atoms (73/125, 82/135).

**Decision (author, 09.11.2026).** Round 1 gets every released atom, up to the round-2 ceiling of 300,000 characters, never cut silently. Title, abstract and keywords were judged in Phase 1; a full-text exclusion on a sample of the full text is a weaker screening step than the review reports. Round 2 then sends nothing, except full rechecks a review asks for.

**Cost.** On the A/B inputs the packets grow from 34,000 to 47,000 characters on average (largest 124,000). Round 1 costs about 25 % more, but round 2 falls away for the records that stay, so Phase 2 costs about the same.

**Invariant (audit 10.11.2026).** With `--round1-all-atoms` no atom ever leaves a packet: above the ceiling (300,000 characters, `CTIPEDIA_PHASE2_MAX_PACKET_CHARS`) the export stops before the API with the records named; round 2 behaves the same. The ceiling is part of the packet arguments, so every rebuild uses it. Largest all-atom packet so far: 124,154 characters (A/B, 04694, 235 atoms); pilot 24: 189,844 (02092, full atom rework).

**What "every atom" means (re-audit 10.11.2026).** The invariant is checked on atom IDs: every atom the evidence step released for the record is in the packet. It is not a claim that the model read every character of the full text: the atoms are the evidence units built from the chunks (650 characters by default, merged when short), and the packet caps an atom's text at 1,000 characters (`--max-atom-chars`), which a normal atom does not reach. Reports say "all released atoms", not "the whole full text".

**Where.** The runners pass `--round1-all-atoms` in `$PHASE2_PACKET_ARGS`. Export, import, round 2, the evidence policy and the second coder use the same arguments. The retention check now names, for each exclusion, how much of the evidence it rests on. Test: `pre500_selftest.py`, `test_f06_round1_all_atoms`.

## Phase 2: the 100-packet check (model and packet)

**Why.** R6 rests on 5 disagreement records, too few to fix the Phase-2 model for about 7,000 records. gpt-6.1-terra costs about half as much per Phase-2 record (batch prices per 1M tokens in/out: gpt-5.6-terra 1/6, gpt-6.1-terra 0.50/2.50; A/B: about 0.0095 $ per record with gpt-6.1-terra). For Phase 2 of the full corpus that is roughly 75 $ instead of 160 $ (projection with the A/B per-record cost, 94 % Phase-1 pass rate and 20 % rework).

**How.** `pipeline/ab_test/phase2_model_check.py`, rule `pipeline/ab_test/phase2_model_check_rule.json` (v2), written and committed before the S500 run.
- Sample: 100 of the run's Phase-2 round-1 requests, seed 20261109.
- Model comparison: gpt-6.1-terra gets the run's request lines byte for byte (every atom); only the model changes.
- Packet comparison (measurement of F06, no decision): gpt-5.6-terra gets the old quota-sample packet of the same atoms. Every request equals the run's request except the packet; the check verifies this.
- The check stops if the run re-exports Phase 2 afterwards.
- Every record whose S0 decision, exclusion code or routes differ goes into a blinded workbook per comparison (answers X/Y, random order per record) with every atom of the record.
- Reviewer: a person, or a fresh AI reviewer that did not do the S500 gate reviews.

**Rule.** ADOPT gpt-6.1-terra for the full-corpus run only if all four hold:
- A1: route agreement at least 0.85, as in R6.
- A2: gpt-6.1-terra is right in the disagreements at least as often as gpt-5.6-terra.
- A3: gpt-6.1-terra has no more false exclusions than gpt-5.6-terra (S0 false, marked WRONG).
- A4: no technical failures.

Otherwise the full run keeps gpt-5.6-terra. An incomplete review of either workbook gives OPEN; a changed rule file gives INVALID. The packet comparison reports agreement, the records whose quota sample lacked atoms, and the false exclusions of each packet variant.

**What it does not do.** The check never changes the S500 run: its Phase-2 decisions stay those of gpt-5.6-terra. It writes only into `results\_phase2_model_check_<run>`, outside the run folder.

**Cost.** About 2–3 $ (100 requests per comparison).
