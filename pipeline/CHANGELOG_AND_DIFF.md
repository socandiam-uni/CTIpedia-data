# CTIpedia pipeline update — 2026-09-16

Basis: uploaded `...HARDENED_V5_RIS_PATCH1_EXTRACTION_OCR_PATCH2_EX569_GATE` package. This update keeps the RQ1/RQ2/RQ3 architecture and reviewer gates intact, integrates the semantic-noise fixes, blocks stale Phase-1 handoffs, updates runtime model defaults, and removes historical package clutter.

## Changed files — exact line ranges

| File | Exact old/new range | Why |
|---|---|---|
| `CHECK_OCR_RUNTIME.ps1` | insert: old after 6 -> new 7-15 | Adds explicit OCRmyPDF package/executable preflight because OCR_RETRY invokes the ocrmypdf CLI; Tesseract check remains mandatory. |
| `COLAB_RUN_SEMANTIC_V3.py` | insert: old after 39 -> new 40-63 | Adds V3 semantic-builder signature checks and SHA-256 output for builder/config provenance; prevents accidentally uploading an obsolete semantic builder. |
| `RUN_CTIpedia_30_ONECLICK_EX569.ps1` | replace: old 3-3 -> new 3-3<br>replace: old 8-8 -> new 8-8<br>replace: old 11-11 -> new 11-11<br>replace: old 69-73 -> new 69-73<br>replace: old 108-108 -> new 108-108<br>replace: old 326-326 -> new 326-326 | Corrects launcher/resume text, seven-file Colab handoff count, current model defaults, and configuration fingerprint so old resumable state is invalidated after this update. |
| `RUN_CTIpedia_FULL_ONECLICK_EX569.ps1` | replace: old 3-3 -> new 3-3<br>replace: old 8-8 -> new 8-8<br>replace: old 11-11 -> new 11-11<br>replace: old 69-73 -> new 69-73<br>replace: old 108-108 -> new 108-108<br>replace: old 326-326 -> new 326-326 | Same consistency/current-model/fingerprint changes as the 30-record runner, for the full corpus path. |
| `RUN_PHASE0_STANDALONE.cmd` | replace: old 3-3 -> new 3-3 | Fixes broken target: the CMD now launches the existing RUN_PHASE0_STANDALONE.ps1. |
| `RUN_PHASE0_STANDALONE.ps1` | replace: old 1-1 -> new 1-1<br>replace: old 47-47 -> new 47-47 | Uses the consolidated requirements_fulltext_indexed.txt instead of missing requirements_phase0.txt; updates wording from fixed 150 subset to generic subset. |
| `batch_orchestrator_selftest.py` | replace: old 20-20 -> new 20-20 | Updates test request model identifier to current GPT-5.6 family; still dry-run/no API. |
| `phase0_validate_outputs.py` | replace: old 111-111 -> new 111-111 | Updates Phase-1 export compatibility model identifier to gpt-5.6-luna. |
| `phase1_screen_tka_v5_8.py` | replace: old 2217-2217 -> new 2217-2217 | Updates default Phase-1 model to gpt-5.6-luna. Existing rigorous EX1/non-cyber guardrail is retained unchanged. |
| `phase2_build_semantic_windows.py` | replace: old 387-387 -> new 387-398 | Changes CTI context support so it uses lexical+dense semantic content only; section/anchor position can rank relevant text but can no longer manufacture CTI grounding. |
| `phase2_fulltext_gate_v2_budgeted.py` | replace: old 845-845 -> new 845-845 | Updates default Phase-2 gate model to gpt-5.6-terra; prompt/gates remain unchanged. |
| `phase3_extract_rq1_definitions.py` | replace: old 268-268 -> new 268-268 | Updates default RQ1 extraction model to gpt-5.6-terra; extraction schema/gates unchanged. |
| `phase3_extract_rq2_process_instances.py` | replace: old 196-196 -> new 196-196 | Updates default RQ2 extraction model to gpt-5.6-terra; process-instance rules unchanged. |
| `phase3_extract_rq3_field_evolution.py` | replace: old 379-379 -> new 379-379 | Updates default RQ3 extraction model to gpt-5.6-terra; field-evolution rules unchanged. |
| `pipeline_fulltext_indexed_selftest.py` | replace: old 45-45 -> new 45-45 | Updates the calibration assertion to the new configured sigmoid transform. |
| `pipeline_phase0_phase1_smoketest.py` | replace: old 150-150 -> new 150-150<br>replace: old 178-178 -> new 178-178 | Updates simulated/export model identifiers to gpt-5.6-luna; no API calls are introduced. |
| `prepare_phase2_150_input.py` | insert: old after 33 -> new 34-58<br>insert: old after 130 -> new 156-168 | Adds fail-fast detection for stale high-confidence non-cyber Phase-1 rows (absent S1/S2, no CTI role/terminology, maybe_fulltext, to_phase2=true). Such rows must be re-screened with current Phase 1 rather than silently entering Phase 2. |
| `requirements_fulltext_indexed.txt` | insert: old after 12 -> new 13-13 | Adds ocrmypdf>=17.11 because OCR_RETRY calls the ocrmypdf executable. |
| `semantic_retrieval_config_v3.json` | replace: old 90-90 -> new 90-90 | Changes reranker calibration from rank_percentile to sigmoid so the best of an irrelevant family is not automatically mapped to 1.0. |
| `slr_core.py` | insert: old after 1760 -> new 1761-1797<br>delete: old 1762-1762 -> new after 1798<br>replace: old 1765-1765 -> new 1801-1801<br>delete: old 1788-1788 -> new after 1823<br>replace: old 1790-1790 -> new 1825-1826<br>replace: old 1792-1803 -> new 1828-1847<br>delete: old 1810-1810 -> new after 1853<br>insert: old after 1811 -> new 1855-1855<br>replace: old 1814-1817 -> new 1858-1870<br>replace: old 1819-1819 -> new 1872-1872<br>replace: old 1822-1822 -> new 1875-1875<br>insert: old after 1823 -> new 1877-1877<br>replace: old 1825-1825 -> new 1879-1884 | Adds boundary-safe short-token matching (fixes CTI substring false positives), explicit CTI/functional-CTI grounding, and requires CTI grounding before generic RQ1/RQ2/RQ3 lexical cues or section nudges can create RQ roles. Audit/exclusion cues remain recall-protective. |

## Important scientific/semantic changes

1. **CTI token bug fixed.** Short acronyms now require token boundaries; `protection`, `abstraction`, etc. no longer satisfy `CTI`.
2. **RQ labels require CTI grounding.** Generic `definition`, `analysis`, `sharing`, `feedback`, `trend`, etc. do not become RQ1/RQ2/RQ3 evidence unless the passage itself is grounded in CTI/functional CTI. Audit/exclusion signals remain available without CTI grounding.
3. **CTI semantic context is content-based.** Abstract/first-page/last-page bonuses are no longer allowed to act as CTI grounding. They remain ranking features after content relevance exists.
4. **Reranker calibration is absolute enough to reject bad families.** `rank_percentile` was replaced by `sigmoid`; a family whose raw reranker scores are all bad no longer gets a synthetic 1.0 winner merely because one item is least bad.
5. **Phase 2 remains authoritative.** No RQ gate was weakened or bypassed. Semantic labels are still retrieval hints; the Phase-2 gate decides A1/A2/B from evidence text/atoms.
6. **Phase 1 stale-state barrier added.** The current Phase-1 EX1 guardrail already removes clear non-cyber records. The new Phase-2-preparation invariant prevents an older reused master from smuggling the obsolete `absent/absent/none + maybe_fulltext + HIGH` state into Phase 2.

## Version/currentness alignment

- Current default model IDs are now `gpt-5.6-luna` for Phase 1 and `gpt-5.6-terra` for Phase 2 and Phase 3. The runner still records model names in pipeline metadata for reproducibility.
- `semantic_retrieval_config_v3.json` is the only semantic retrieval config retained.
- The obsolete `RUN_CTIpedia_150_ONECLICK.*` pair was removed because its PS1 was byte-identical to the 30-record EX569 runner, including the same run name and 30-ID input.
- `RUN_PHASE0_STANDALONE.cmd` previously pointed to a non-existent `RUN_PHASE0_PREPARE_150.ps1`; this is fixed.
- The package reference codebook actually identifies itself internally as **Codebook v2.1 — Relational Intelligence Status Extension**. It is retained because the current Phase-3/Phase-4 code implements that extension, and the file is renamed to `Codebook_RQbalanced_v2_1_RELATIONAL.docx` so the filename is truthful. RQs and Inclusion/Exclusion Criteria are unchanged.

## Pruning

Removed **252 historical/generated files**. Detailed paths are in `PRUNE_MANIFEST.csv`.
- `historical_or_generated_directory`: 169
- `historical_documentation_diff_or_build_artifact`: 39
- `obsolete_duplicate_or_historical_artifact`: 38
- `obsolete_semantic_config`: 4
- `obsolete_misleading_150_runner_duplicate_of_30`: 2

Removed categories include old `PATCH_DIFFS*`, `baselines/`, `legacy_sources/`, `original_sources/`, old test outputs, cached `.pyc`, stale version manifests/inventories, old semantic configs, and historical Markdown reports. Current runtime scripts, current reference documents, EX569 inputs/preflight scripts, and maintenance selftests remain.

## Internal test result

- Python compile: PASS (57 retained top-level Python files).
- Semantic config validation: PASS (20 families, 115 queries, weight sums = 1.0).
- Fulltext/semantic/evidence-atom selftest: PASS (18 checks).
- Relational-status selftest: PASS.
- Hardening selftest: PASS (9 checks).
- Batch orchestrator selftest: PASS 10/10, including dry-run without API.
- Targeted semantic grounding tests: PASS (CTI boundary, generic definition/process rejection, CTI definition/process acceptance).
- Phase-1 non-cyber guardrail direct test: PASS; the Pandemic/eco-friendly style record is forced to `EX1`, `to_phase2=false`.
- Static source dependency scan: PASS; no retained launcher/script references a missing local source file.
- Full Phase0→Phase1 subprocess smoke: **not executed in this sandbox** because `bibtexparser==1.4.1` is not installed and this sandbox cannot reach PyPI. The dependency is present in `requirements_fulltext_indexed.txt`; this limitation is environmental, not a test failure.
- No OpenAI/API calls were made.

## Diff artifacts

- `PATCH_CURRENT.diff`: unified diff for all retained changed text/code files.
- `PRUNE_MANIFEST.csv`: every removed path and removal reason.
- `TEST_REPORT_CURRENT.json`: machine-readable test summary.
