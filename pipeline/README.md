## Human checkpoints

Every manual pipeline checkpoint must be handled with two layers of instructions:

1. `protocol/Human_Action_Manual_v4.md` — workflow-level explanation of what the human is deciding, which fields are required/conditional, and which values/free-text inputs are allowed.
2. the automatically generated `*_REVIEW_GUIDE.md` next to each review XLSX — file-specific editable columns, obligation rules, allowed values, and the effect on the next step.

Read-only packet/mapping checkpoints are explicitly labelled as read-only in the OneClick terminal. Do not edit report files to repair upstream problems.

At a review gate, Enter applies the review strictly (`S`); rows that are still open reopen the workbook. `A` fills open rows with the automatic recommendation and marks them `AUTO_ACCEPTED`: the review apply records them as source `auto_accepted`, never as a human review. Rows with `human_decision_required=TRUE` (Phase-2 `MANUAL_PENDING`) are never filled; ACCEPT is not allowed there, the reviewer sets MODIFY or EXCLUDE.

## L2/L7 pre-full-run audit

`protocol/L2_L7_Reproducibility_Stability_Pilot.md` defines the deliberately small pre-full-run audit: one 24-paper end-to-end pilot reusing the M2 manifest and a deterministic six-paper repeated-run stability subset. This is a reproducibility check for the SLR pipeline, not a separate LLM evaluation study.

The API runtime contract is `API_RUNTIME_PROFILE_v4.json`; the configured reasoning effort is part of the run fingerprint.

## Cross-model second coder (adopted for the L7 pilot)

`RUN_CLAUDE_SECOND_CODER.ps1 -RunName <run>` runs the whole second-coder path for a finished run and ends with the J7 Other-rate gate (`j7_other_rate_gate.py`). Models are tier-matched to the primary run: Phase 1 `claude-haiku-5-5` (primary `gpt-5.6-luna`), Phases 2–3 `claude-sonnet-5-5` (primary `gpt-5.6-terra`), effort `medium`.

After every run, `delete_provider_copies.py --run-dir <run> --execute` deletes the OpenAI Batch files and Anthropic message batches that hold full-text packets (dry run without `--execute`; see `protocol/L8_Copyright_TDM_Assessment.md`).

`protocol/Cross_Model_Second_Coder_Protocol.md` describes an independent re-coding of the identical Phase-1/2/3 requests by a second model family (Claude). `claude_second_coder.py` converts the primary batch requests verbatim, submits/downloads Anthropic batches and converts results back into the import format of the unchanged phase scripts; `evaluate_cross_model_agreement.py` reports inter-model agreement (not inter-rater reliability), correlated errors, combined decision rules, model-assisted estimates and the Alternative Annotator Test. `cross_model_selftest.py` runs without API calls.

## Abstract enrichment before Phase 1 (step 00b)

`protocol/Abstract_Enrichment_Policy.md` defines the rule: only empty abstracts are filled, verbatim from the source, with the source recorded per record. `enrich_abstracts.py` runs in both OneClick runners after the formal year gate (`$ENRICH_ABSTRACTS`, default on) and uses Semantic Scholar, OpenAlex and Crossref, plus Springer, IEEE and Elsevier/Scopus when `SPRINGER_API_KEY`, `IEEE_API_KEY`, `ELSEVIER_API_KEY` are set (Scopus only from the university network/VPN or with `ELSEVIER_INSTTOKEN`). Answers are cached in `results/_abstract_cache/`. `check_environment.py` tests the keys; `abstract_enrichment_selftest.py` runs offline.

## Phase 2b citation chasing (backward/forward snowballing)

`protocol/Citation_Chasing_Protocol_v1.md` defines the procedure (TARCiS-based). `phase2b_citation_chasing.py` takes the Phase-2 full-text includes as seeds, queries OpenAlex and Semantic Scholar in both directions, parses each seed PDF's reference list with a local GROBID service, deduplicates against the complete corpus, fills missing abstracts of new records, and writes a delta BibTeX for Phase 0 plus the Snowballing_Log rows, PRISMA "other methods" counts and a Phase-1 cost estimate. `citation_chasing_selftest.py` runs offline. Pilot on the 24 M2 seeds: `RUN_CITATION_CHASING_PILOT24.cmd` (needs Docker Desktop for GROBID; optional free API keys in `OPENALEX_API_KEY` and `S2_API_KEY`).

## GROBID citation layer (branch `feature/grobid-architecture`, candidate for v4.1)

`protocol/GROBID_Citation_Layer_v2.md` describes it; `protocol/L7_Pilot_Anleitung_DE.md` (section "GROBID-Zitationsschicht") the L7 run; `protocol/Human_Action_Manual_v4.md` section U the checkpoints. GROBID 0.9.1 (`grobid/grobid:0.9.1-crf`, or a source build in Colab) turns each PDF once into TEI, cached by PDF SHA-256 under `results/_grobid_cache/` with fixed request parameters (`grobid_core.FULLTEXT_PARAMS`, hash `8979329bfdb037fa`, no consolidation, no external calls).

- Step 00b (`enrich_abstracts.py`, above) runs first, unchanged from main.
- `grobid_stage.py` (runner steps 00c, 07b): TEI for the Phase-1 candidates and the Phase-2 records, from a local service or through a Colab handoff (`COLAB_RUN_GROBID.py`, `notebooks/CTIpedia_GROBID_Colab.ipynb`).
- `phase1_enrich_abstracts_grobid.py` (00d, checkpoint 00e): abstract and keywords from the document only for records that are still without a usable abstract after 00b, after an identity check; manual veto file `document_abstract_reject_ids.txt`. The provenance of 00b (`abstract_enrichment`) is kept; this step writes `abstract_enrichment_document`.
- `phase2_build_fulltext_chunks.py --citation-layer grobid` (08, rescue 08c): the chunks are the classic ones (same as main); the TEI of the same PDF adds the parsed reference list (`bibliography`, matched against the corpus) and its citation callouts, placed on the chunk text (`citation_callouts`, `grobid_core.place_citations_on_chunks`: marker with context on folded text, numeric markers and ranges via the paper's own reference numbers). Without a usable TEI only the layer is missing (`stats.citation_layer_status`). A DOI in the TEI header that differs from the record sets the record to REVIEW_REQUIRED (wrong PDF?).
- `phase2_build_evidence_atoms.py --fulltext-chunks-jsonl` (11): the atoms of main, each with the cited references inside it (`citations`).
- `phase3_extract_rq1_definitions.py`: the origin of a cited definition is resolved from these citations after the import (no extra API call, prompt unchanged). Phase 4 writes `rq1_definition_origins.xlsx`. The family rules for bare reference numbers and DOIs and the sentence rule (`slr_core.split_sentences`) are the same as on main (PR #24).
- `CTIPEDIA_GROBID_STAGE_MODE` = `auto` (default) | `service` | `colab` | `off`; run folders get the suffix `_grobid` (`_grobid_off`), so main and the branch never share a run folder. `off` reproduces main without GROBID.
- `grobid_fulltext_selftest.py` (offline, runner step 00), `grobid_l7_pretest.py` (free pre-test on the real pilot PDFs before the paid run), `compare_l7_architectures.py` (L7 run of main vs. the run with the citation layer: identical chunks, atoms and Phase-2/3 requests; citation layer; origins).

# CTIpedia SLR Pipeline — v4.0 pre-freeze (2026-10-07)

This is the cleaned current package for the CTIpedia SLR pipeline. It preserves the Phase 0 → Phase 1 → Phase 2 → Phase 3 → Phase 4 workflow and the Codebook v4.0 transparency/provenance implementation. Codebook status: release candidate v4.0-rc2 (M2 adjudication applied 2026-10-16); frozen after the 24-paper L7 pilot and the J7 Other-rate gate. Historical patch folders, old configs, duplicate launchers, cached bytecode, old reports, and prior test outputs were removed.

## Repository-portable paths

The launchers no longer contain user-specific Windows or OneDrive paths.

Default locations are derived from the repository root:

- PDF corpus: `data/pdfs/` (local only; ignored by Git).
- Pipeline results and run state: `results/`.
- Setup/recheck outputs: `results/_setup/`.
- Additional Phase-0 runtime input: `results/_inputs/download_todo_12._06.xlsx`.
- Canonical bibliography: `protocol/Literature/updated_v1_sanitized.bib`.

Optional environment overrides:

- `CTIPEDIA_PDF_DIR`
- `CTIPEDIA_RESULTS_ROOT`
- `CTIPEDIA_TODO_XLSX`

## Recommended run order

1. Install **PowerShell 7** (`winget install --id Microsoft.PowerShell --source winget`) and run everything in a PowerShell 7 (`pwsh`) window. The `.cmd` launchers use `pwsh` when it is installed and fall back to Windows PowerShell 5.1 with a warning; 5.1 is not tested (until 2026-10-26 the runners hung there before `00 PREFLIGHT`). With Windows Defender controlled folder access on, allow `pwsh.exe` separately from `powershell.exe`.
2. Install Python dependencies:
   `python -m pip install -r requirements_fulltext_indexed.txt`
3. Install **Tesseract OCR for Windows** separately and ensure `tesseract.exe` is on `PATH`. OCRmyPDF is installed through the requirements file; Ghostscript is optional for OCRmyPDF 17.
4. Put the local PDF corpus in `data/pdfs/` or set `CTIPEDIA_PDF_DIR`.
5. Put `download_todo_12._06.xlsx` in `results/_inputs/` or set `CTIPEDIA_TODO_XLSX`.
6. Run `python check_environment.py` (see below) until it reports `STATUS: READY`.
7. Run `02_RECHECK_ALL_PIPELINE_DOCUMENTS.ps1`, resolve any identity issues/overrides under `results/_setup/RECHECK_OUTPUT/`, then run `03_BUILD_FINAL_EX569_HANDOFF.ps1`.
8. For the smoke test, run `RUN_CTIpedia_30_ONECLICK_EX569.cmd`. Its complete run directory is `results/testrun_ex569_30/`.
9. After the smoke test is accepted, run `RUN_CTIpedia_FULL_ONECLICK_EX569.cmd`. Its complete run directory is `results/fullrun_ex569/`.
10. At the semantic checkpoint, open `notebooks/CTIpedia_Semantic_Retrieval_Colab.ipynb` in Colab, upload the files from the run's `_colab_handoff/UPLOAD_TO_COLAB/` folder, and extract the returned ZIP into `_colab_handoff/RETURN_FROM_COLAB/`.
   For long runs the notebook shows live progress (paper, step, time per paper, remaining time, GPU, estimated compute units) and saves every finished paper to Google Drive. After a disconnect or the Colab time limit, run cells 1–4 with `HANDOFF_SOURCE = 'drive'` and cell 5 again: finished papers are skipped, and the result is identical to an uninterrupted run. `STATUS.txt` in the Drive run folder shows the progress from any device. The builder options behind this (`--status-json`, `--status-text`, `--checkpoint-dir`, `--stop-file`, `--time-budget-hours`) are optional and do not change any output; `semantic_progress_checkpoint_selftest.py` checks this.
   GPU settings for the Colab step are set in the runner: `$SEMANTIC_ENCODE_BATCH_SIZE = 64`, `$SEMANTIC_RERANK_BATCH_SIZE = 128` and `$SEMANTIC_RERANK_CALLS = "per_record"` (one cross-encoder call per paper; before 2026-10-26: 16 / 8 / `per_family`). They are part of the configuration fingerprint. Larger batches can change scores in the last digit; notebook cell 4b runs a few papers with both settings on the Colab GPU and reports speed, GPU utilisation and the differences. Query embeddings are computed once per run (results unchanged).

## Environment check

`check_environment.py` checks what `requirements_*.txt` cannot: whether this PC and this PowerShell window can run the pipeline. The OneClick runners call it with `--profile pipeline` on every start, also after a pause (step `00 ENVIRONMENT CHECK`, report `results/<run_name>/_orchestrator/ENVIRONMENT_CHECK.json`); `RUN_CLAUDE_SECOND_CODER.ps1` and `RUN_CITATION_CHASING_PILOT24.ps1` call it with their own profile. A `FIX` line stops the runner, `WARN` and `NOTE` do not.

| Area | What is checked |
|---|---|
| Python | version 3.10+, 64-bit; every package of the requirements file installed in a matching version; packages with native parts import |
| API keys | `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`: set in this window, no quotes/spaces/placeholder, right provider, not an admin key; stored only in this window or as user variable (`setx` needs a new window); accepted by the API, configured models available, Batch API readable. These calls are free. Credit balance cannot be checked without a paid call. |
| Citation chasing | `S2_API_KEY`, `OPENALEX_API_KEY` accepted; GROBID reachable |
| GROBID (pipeline) | `CTIPEDIA_GROBID_STAGE_MODE` valid; GROBID 0.9.1 answers at `GROBID_URL`, otherwise whether the runner can start the Docker image or will use the Colab handoff; another GROBID version on the port is a `FIX` |
| Mail | `CTIPEDIA_MAILTO` is a valid address and not the example placeholder |
| OCR | Tesseract program on `PATH` (not only the `pytesseract` package), version 4.1+, English language data, a real OCR of a generated image; `ocrmypdf` program on `PATH` and a real OCRmyPDF run on a generated image-only PDF with the `OCR_RETRY` options |
| Windows | PowerShell 7 (`pwsh`) installed; execution policy (of `pwsh`, else Windows PowerShell) including Group Policy, pipeline scripts blocked as downloaded from the internet, programs for `.xlsx`/`.md` |
| Paths | `CTIPEDIA_*` input files exist, `L7_env.ps1` loaded, PDF folder, results folder writable, free disk space, leftover `CTIPEDIA_STABILITY_REPLAY` |

```powershell
python .\pipeline\check_environment.py                   # everything (profile all)
python .\pipeline\check_environment.py --offline         # no network calls
python .\pipeline\check_environment.py --only ocr keys   # selected areas
```

Key values and the mail address are never written to the report. In an emergency a runner can be started with `-SkipEnvironmentCheck`.

The One-Click runners are resumable. All canonical run inputs, checkpoints, reviews, outputs, and Colab handoff directories remain below the corresponding `results/<run_name>/` directory.

A completed step is reused only with the same code and configuration: besides the run settings, the step records a code fingerprint over the pipeline scripts (prompts and rules), `term_lists.json`, the retrieval config, the API runtime profile and the codebook. If one of them changed since the step was completed, the run stops instead of reusing or silently recomputing it (paid API steps): start a new run with another `RUN_NAME`, or set `$ALLOW_RESUME_WITH_CHANGED_CODE = $true` to reuse the earlier results knowingly (each reuse is logged). Every code version's hash manifest and a copy of its configuration files are archived under `_orchestrator/code_<fingerprint>/`.

## Current model defaults

- Phase 1: `gpt-5.6-luna`
- Phase 2 gate: `gpt-5.6-terra`
- Phase 3 RQ1/RQ2/RQ3: `gpt-5.6-terra`
- Codebook: `CTIpedia Codebook v4.0 — Transparency, Provenance, and Fidelity` (pre-freeze, release candidate 4.0-rc3; decisions from the first L7 run in `protocol/Codebook_v4_rc3_L7_pilot_decisions.md`)
- Second coder: Phase 1 `claude-haiku-5-5`, Phases 2–3 `claude-sonnet-5-5`
- Semantic configuration: `ctipedia_semantic_retrieval_v4`
- Semantic embedding: `BAAI/bge-m3`
- Semantic reranker: `cross-encoder/ms-marco-MiniLM-L-12-v2`

## Word lists and example sentences

The word lists give candidate signals, not decisions: in Phase 1 they only raise or lower priorities and hints (never an exclusion beyond the EX1 guardrail), in Phase 2 they only decide in which group an atom is shown; inclusion, routes and codes are the model's judgment, checked by people. The one hard lexical filter is the RQ3 check that cited atoms contain a CTI term; its drops are recorded (`rq3_field_claim_downgrades`). Every change to `term_lists.json` needs an entry in its `changelog` (see below).

- `term_lists.json` is the only place for the word lists the pipeline compares text against: the CTI vocabulary, cyber anchors and non-cyber domains, the weighted RQ and exclusion cues, the Phase-1 screening groups, section headings, label routing, RQ2 model groups and source-type signals. Phase 1, Phase 2 and Phase 3 read the same lists through `slr_core.py`; for example Phase-1 CTI centrality, Phase-2 passage grounding and the Phase-3 RQ3 filter all use `cti_grounding`. The matching rule (whole words, `*` stems, phrases) is stated at the top of the file.
- `semantic_retrieval_config_v4.json` holds the example questions and sentences and the ranking weights for the semantic step.
- `term_lists_selftest.py` fails when a list is unused, when a module defines its own copy of vocabulary terms, when Phase 1 stops covering the Phase-2 cue words, or when the vocabulary changed without a `changelog` entry. Edit the JSON, raise `term_lists_version`, add an entry (version, date, change, reason, `effect_type`: recall, precision, source_classification or normalization, measured_effect, `lists_sha256`; the selftest prints the hash to paste), then run the selftest. The runner's preflight runs it too. The file's version and SHA-256 are written into the run metadata of every phase.
- The examples a prompt names (cyber anchors, CTI standards, communities) are under `prompt_examples` in `term_lists.json`; each must be a term of its list.
- Also in `term_lists.json`: the source-type signals and entry types (journal, conference, thesis, chapter, container, whitepaper, preprint, dataset), the RQ2 model groups and process model types, and the Phase-1 spelled-out forms of CTI (built from `cti_full_names` and `cti_acronyms`).
- Kept in code on purpose: the RQ1 definition grammar (copula + genus patterns, relative clauses, characterizing predicates, units of CTI, level typologies, the non-subject positions of a CTI name; Codebook v4.0-rc3) in `phase3_extract_rq1_definitions.py`, whose CTI names come from the shared lists; the detection of the abbreviation a paper introduces for a CTI name (`phase3_rq_common.document_cti_abbreviations`, from `cti_full_names` and `cti_short_names`); the chapter and table-of-contents patterns of the chunk builder (document structure, not vocabulary); text repair helpers (protected hyphen compounds, question-word detection for old configs); the sentence rule `slr_core.split_sentences` (abbreviations and initials after which a period does not end a sentence, such as "et al.", "e.g.", "Fig.", "J. Smith"; used by the Phase-1 abstract units, the full-text chunks and the evidence atoms); the prompt texts in the phase scripts, with the research questions in `slr_core.RESEARCH_QUESTIONS`.

## Model prompts

Every model step has the same structure. The system prompt states the task, the input, the rules and the meaning of the output fields that need one. The user message holds only the data. The output schema enforces the JSON form, so no prompt repeats it, and fields that the pipeline sets itself are not model output.

| Step | Input in the user message | Prompt version |
|---|---|---|
| Phase 1 | record_id, entry_type, venue, publisher, title, keywords, abstract | `phase1_v5_10` |
| Phase 2 gate | record_id, title, venue, publication_type, source_authority_class, then the atoms grouped by the evidence list they may be cited in | `phase2_v12_s4_sok_typology` |
| Phase 3 RQ1/RQ2/RQ3 | record_id, title, then the atoms of the track | `phase3_rq1_definitions_v4_rc3_prompt3`, `phase3_rq2_process_instances_v4_prompt3`, `phase3_rq3_field_evolution_v4_prompt3` |

- Not sent any more: the publication year (the formal year gate runs before Phase 1), DOI, PDF file matching, the Phase-1 hints in the Phase-2 packet, the Phase-2 routing and gate judgments in the Phase-3 packet, and the retrieval labels on each atom.
- Atoms appear in one form in Phase 2 and Phase 3: `ID | p.<page> | section=<section> :: text` (`slr_core.format_atom_line`).
- Phase 2 keeps the grouped packet (group quotas and citation groups unchanged), but shows each atom's text once, in the first group that holds it; later groups list its ID after `also:`. Before, most atoms appeared in several groups and about half of each packet was repeated text. Export and import use the same packet caps (the gate defaults are the run configuration), because the import rebuilds the packet to resolve the cited atom IDs.
- The research questions are quoted from `slr_core.RESEARCH_QUESTIONS` (wording of `protocol/RQs.docx`).
- Phase-1 `S7_hidden_cti_flag` follows protocol S2 (hidden CTI: the record describes CTI work, but the title does not name CTI) and is derived from the title (`cti_names_in_title`) and the model's `S2_cti_signal`/`S3_cti_centrality_tka`; it is no longer model output (`phase1_v5_10`). The stricter case, no CTI term anywhere in title, keywords and abstract, is `cti_role.terminology=functional_cti_without_term`.
- Phase 2 (`phase2_v10_codebook_gate_levels`, now `phase2_v11_rq3_derived`): the A1 rule and the gate levels follow Codebook v3.1 section E with the v4 definition gate (M3). A definition the paper states, adopts or cites passes; a mere mention of CTI does not; surveys, reviews and mapping studies need their own new definition (protocol S4). Before, the prompt excluded "definitions cited only in passing", which neither the protocol nor the codebook does. 
- RQ3/B (Codebook v3.1 E3, `phase2_v11_rq3_derived`): the model gives only `rq3_field_dimensions_detected` and `rq3_cti_field_link`. `rq3_gate_level`, `rq3_relevance_type` and `workstream_b_reason` are derived (`pipeline_contracts.derive_rq3_fields`): not CTI-bound or no dimension = not_relevant; one dimension = context_B (kept as background when no other route applies); two or more = core_B; high_priority_B when the paper is also a secondary study (S4), a standard/format paper (S3) or a benchmark. The six codebook dimensions count once each (`standards_platform_shift` with the thematic, `evaluation_benchmark_shift` with the methodological dimension). Answers to older prompts keep their own values in `model_output_raw`; the derivation decides and notes differences in `validation_warnings`. A review MODIFY re-derives the fields with the reviewer's disposition; a route the gate does not support (e.g. B with one dimension) is refused at the review apply with a message, not at the final validation.
- A2 (Codebook v3.1 E2): `integrated_A2` needs creation, sharing and usage; `learning_loop_A2` also feedback with feedback atoms. A claimed level that the signals do not carry is lowered (noted in `validation_warnings`) and the A2 route stays; before, such papers lost A2 altogether.
- Removed from the model output because the pipeline always sets them: Phase-1 `S4_document_scholarliness`, `S7_hidden_cti_flag` and `routing.to_phase2`, Phase-2 `rq3_gate_level`, `rq3_relevance_type` and `workstream_b_reason`, RQ1 `definition_explicitness`, and `paper_meta.title_extracted` and the RQ3 source-authority fields (taken from the record and its Phase-1 source type).
- The Phase-2 model chooses only exclusion codes it can judge from the full text: EX1-EX4, each of which means one inclusion criterion is false, and EX8. EX5, EX6 and EX9 are decided before the gate. For EX7 the model flags `S1_superseded`, which is a column of the Phase-2 review workbook and report; the reviewer excludes the record with the reason "EX7: superseded by <record_id>". The `Phase2FulltextGate` contract forbids `S0_pass=true` with any of EX1-EX7/EX9, so EX6 or EX7 for a paper that meets I0-I2 had no valid form and aborted the import.
- If an answer has a hard exclusion code (EX1-EX4 from the model; EX5-EX7 or EX9 only from older or edited responses) while all three criteria are true, it contradicts itself. The import applies neither judgment: the criteria stay as reported, the code goes to `fulltext_gate.judgment_conflict` (the full answer stays in `model_output_raw`), and the record goes to manual review (`MANUAL_PENDING`, `human_decision_required`). Before, one such answer aborted the import of the whole batch. Phase-1 evidence lists are cut to the schema limits (the second coder's schema has no `maxItems`).
- RQ3 instances whose cited atoms contain no term of `cti_grounding` are still dropped, but now recorded in `rq3_field_claim_downgrades` (reason `no_cti_term_in_cited_atoms`) and counted in the RQ3 review (`dropped_instance_count`). The Phase-3 reproducibility record carries `term_lists_version` and `term_lists_sha256`.
- `prompt_selftest.py` fails when a prompt names a field that its schema does not have, when the input a prompt describes differs from the user message, when atoms are shown in another form, when a prompt again mentions the year, DOI, PDF details, EX5/EX9 or JSON-format reminders, when answers that follow the prompt fail the validations at the end of Phase 1 (`Phase1MasterRecord`) or Phase 2 (`Phase2MasterRecord`), or when a flag the prompt leaves to the review (`S1_superseded`) is missing from the review workbook, the report or the review guide.

## Current semantic safeguards

- boundary-safe CTI/IOC/TTP/etc. matching;
- local CTI/functional-CTI grounding before generic RQ lexical signals become RQ evidence;
- CTI-context bonus based on lexical+dense content, not abstract/page position;
- sigmoid reranker calibration instead of family-local rank percentile;
- context neighbors retained for relational RQ2 evidence;
- Phase 2 remains the authoritative A1/A2/B semantic gate;
- stale pre-v5.8 Phase-1 non-cyber `maybe_fulltext` states are blocked before Phase 2.

## Status and package audit files

Kept current with the code:

- `PIPELINE_VERSION_CURRENT.json` — package date, models, prompt versions, term list version, codebook and validation status (L2/L7).
- `TEST_REPORT_CURRENT.json` — offline test summary and dry-run scope of the current state, and what has not been run.

These files describe the 2026-09-16 package build and are kept for audit; later changes are documented in the Git history.

- `CHANGELOG_AND_DIFF.md` — exact changed lines and rationale.
- `PATCH_CURRENT.diff` — unified code/config diff against the uploaded source package.
- `PRUNE_MANIFEST.csv` — files removed during cleanup.
- `PACKAGE_SHA256SUMS.txt` — hashes for the final cleaned package.

## Scientific reference documents

`protocol/CTIpedia_Codebook_v4_0.json` and `protocol/CTIpedia_Codebook_v4_0.md` are the normative v4 analytical contract. `protocol/M2_open_coding_pilot_24_manifest.csv` fixes the pre-freeze pilot sample.

`reference_docs/` retains historical/source documents:
- `RQs.docx`
- `Inclusion_and_Exclusion_Criteria.docx`
- historical codebook binaries retained for audit only; they are not the normative contract for new v4 runs.
