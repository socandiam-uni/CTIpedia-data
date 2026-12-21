# The CTIpedia evidence pipeline: method description for reuse

This document describes the method behind the review *What Makes Intelligence in Cyber Threat Intelligence?* (Müller and Pernul, submitted to *Computers & Security*) so that it can be applied to other reviews. The article reports what the literature says; its Supplementary Material documents how this particular review was carried out; this file explains how the pipeline works in general and which files of this package implement each step.

**In one sentence:** language models apply one codebook to thousands of full texts, every coded value must cite the passage of the study it rests on, automated validators reject values that do not, and the first author releases the decisions at fixed review points.

What the method adds to established review practice:

- Every coded value cites a passage of its study, so each disagreement can be traced and checked.
- A study routed to a research question receives either coded values or an explicit null result, and each value records whether the defining sentence states it or only its context, so that absence can be reported rather than assumed.
- Model dependence is measured with a second model family that receives byte-identical requests.

The method builds on the steps of a systematic review (Okoli, 2015), the concept-centric review (Webster and Watson, 2002), theoretical concept synthesis (Okoli, 2022), and PRISMA 2020 reporting (Page et al., 2021).

![Phases of the evidence pipeline with review points](protocol/pipeline_overview.png)

## Steps and the files that implement them

Paths refer to `pipeline/` unless stated otherwise. The launchers (`RUN_CTIpedia_FULL_ONECLICK_EX569.ps1`, `RUN_CTIpedia_30_ONECLICK_EX569.ps1` for a 30-record smoke test) run the steps in order, stop at each review point, and resume after it. `pipeline/README.md` explains installation and the run order.

| Step | What happens | Main files |
|---|---|---|
| 1 Protocol and codebook | Research questions, eligibility, codebook, prompts, and schemas are fixed and versioned | `protocol/CTIpedia_Codebook_v4_0.json`, `protocol/Codebook_v4_1_freeze_2026-11-19.md`, `pipeline_contracts.py`, prompts inside the phase scripts |
| 2 One record per work (Phase 0) | Merge, deduplicate, identity check, year and language, link full texts | `phase0_prepare_corpus.py`, `check_identity_decisions.py`, `formal_metadata_gate.py`, `fulltext_acquisition.py`, `enrich_abstracts.py` |
| 3 Full text to passages | GROBID extraction, OCR repair, passages with page and section, evidence selection for long documents | `grobid_stage.py`, `grobid_core.py`, `phase2_build_fulltext_chunks.py`, `phase2_build_evidence_atoms.py`, `phase2_build_semantic_windows.py`, `semantic_retrieval_config_v4.json` |
| 4 Screening for recall (Phase 1) | Title, keywords, abstract; exclude only clear cases | `phase1_screen_tka_v5_8.py` |
| 5 Centrality and routing (Phase 2) | Full-text decision and routing to the research questions | `phase2_fulltext_gate_v2_budgeted.py`, `phase2_apply_fulltext_rescue.py`, `phase2_merge_auto_manual_master.py` |
| 6 Passage-bound extraction (Phase 3) | One prompt per research question, structured output, validators | `phase3_extract_rq1_definitions.py`, `phase3_extract_rq2_process_instances.py`, `phase3_extract_rq3_field_evolution.py`, `phase3_rq_common.py`, `phase3_merge_codebook_master.py` |
| 7 Deterministic synthesis (Phase 4) | Counts, cross-tabulations, links study by study | `phase4_*.py`, `analysis/cross_rq_alignment.py` |
| 8 Review points | Workbook per gate with evidence, decision, and reason | `slr_review.py`, `slr_apply_review.py`, `review_guides.py`, `human_guides.py` |
| 9 Second model family | Byte-identical requests to another model family; agreement | `claude_second_coder.py`, `evaluate_cross_model_agreement.py`, `RUN_CLAUDE_SECOND_CODER.ps1`, `protocol/Cross_Model_Second_Coder_Protocol.md` |
| 10 Data handling | Provider copies deleted after download; no full texts shared | `delete_provider_copies.py`, `protocol/L8_Copyright_TDM_Assessment.md` |
| Human validation | Stratified sample, recall and precision weighted to the corpus | `build_validation_sample.py`, `evaluate_validation_agreement.py`, `protocol/Human_Validation_Protocol_v2.md` and its addendum |
| Citation chasing (optional) | Backward and forward snowballing from the included studies | `phase2b_citation_chasing.py`, `protocol/Citation_Chasing_Protocol_v1.md` |

### Step 1: Protocol and codebook

Before any run, the research questions, eligibility criteria, and a codebook are fixed and versioned. For each research question, the codebook defines the unit of extraction (here: a definition, an own process, a contribution), the fields to code, their controlled vocabularies, and the evidence each value needs. Three distinctions proved decisive:

- A value is marked by whether the defining sentence itself states it or only the surrounding text does (*stated* versus *context*).
- A process is marked by whether it is the study's own or one it describes from other work; only own processes enter the synthesis.
- A step of a process counts as *stated* when the study relates two elements, such as an actor who shares with a recipient, and as *followed* when the same item can also be traced by name into the next step. Counting every step by one rule matters: exact names often change within a study, so followed steps are lower bounds, and a missing link is not evidence that the activity is absent.

Prompts, schemas, and the codebook carry version identifiers. A changed rule requires a new version and is reported as a deviation.

### Step 2: One record per work and its full text (Phase 0)

Exported records are merged in a reference manager, duplicates are removed with an active-learning tool and a manual review, and every work receives a stable identifier. An identity check merges remaining duplicates and superseded versions. Each record is then linked to its full text from lawful sources (university licences, open access, publisher sites). Records without an obtainable or matching full text are reported as such in the PRISMA flow. Publication year and language are verified; records without a year are held at a formal gate for a person.

### Step 3: From full text to passages

Each full text is extracted completely with GROBID 0.9.1, repaired where necessary (for instance by OCR), and split into passages that keep their page and section. Every passage receives an identifier and a hash. For most studies, all passages become evidence. For long documents such as theses and books, the passages ranked most relevant to the research questions by a union of lexical and semantic search become the evidence (BAAI/bge-m3 embeddings, cross-encoder re-ranker ms-marco-MiniLM-L-12-v2, codebook questions as queries). The share of the extracted text that becomes evidence is recorded for every study, so that coverage can be reported and incomplete documents identified.

### Step 4: Screening for recall (Phase 1)

Phase 1 reads title, keywords, and abstract and asks whether a study concerns the domain and whether the topic could be central to it. The prompt instructs the model to exclude only clear cases; anything uncertain goes on to the full text, because an abstract often does not show what a paper does with a concept. A record with a title only is never excluded in this phase. The proposed exclusions are reviewed at a gate.

### Step 5: Centrality and routing on the full evidence (Phase 2)

On the passages of a study, the model decides whether the topic is central to it and to which research questions it can contribute. Routing decides which extraction a study receives, not whether it counts: a study can inform the question on the development of the field without containing a definition or a process of its own, and a literature review enters the question on definitions only with a definition of its own. A second round rechecks the rows that the review requests. Exclusions and routes are reviewed at gates.

### Step 6: Passage-bound extraction (Phase 3)

Each research question has its own extraction prompt under the common codebook and returns structured output that follows a schema. Every coded value must cite the identifiers of the passages on which it rests, and a study routed to a question receives either coded values or an explicit null result. Automated validators reject values without a passage reference, references to passages outside the study, and values outside the controlled vocabularies; rejected rows go back to the model or to a gate.

### Step 7: Deterministic synthesis (Phase 4)

Scripts count, cross-tabulate, and link the coded values study by study; they add no judgement of their own. Shares carry Wilson 95% intervals. Cross-question indicators (for instance, whether a study whose definition claims decision relevance describes a decision in its own process) are computed on records, not on model output, and each script records the hashes of its inputs.

### Step 8: Review points

At each gate, the run writes a workbook with the decisions of the phase, their evidence, and fields for the reviewer's decision and reason. In the CTI review, language models checked each gate under a written brief and prepared the decisions, and the first author released them; of the 53,498 decisions recorded at 15 gates with their provenance, he set 571 himself. Overrides are applied by the pipeline, not by editing its output.

### Step 9: Second model family

All requests of Phase 1 and samples of Phases 2 and 3 are sent, byte-identical and with the same passages, to a model of another family, matched in size tier. The second coder never sees the primary output. Agreement (Cohen's κ, raw agreement, Gwet's AC1) is reported as a robustness indicator, not as inter-rater reliability.

### Step 10: Data handling

Full-text passages are sent to the model providers only through their APIs, with storage switched off where the API allows it, and the provider-side batch files are deleted after the results have been downloaded and checked. Under German law, the processing rests on the exception for text and data mining for scientific research (§ 60d UrhG). Full texts and passages are not published; the shared data identify each study by its bibliographic record and each value by its passage identifier.

## Models in the CTI review

| Step | Model or tool |
|---|---|
| Merging, deduplication | Zotero; ASReview; Rayyan |
| Full-text extraction | GROBID 0.9.1, OCR repair where needed |
| Passage ranking for long documents | BAAI/bge-m3, ms-marco-MiniLM-L-12-v2, lexical search |
| Phase 1 | OpenAI gpt-6-luna, reasoning effort medium |
| Phases 2 and 3 | OpenAI gpt-6.1-terra, reasoning effort medium (Phase 2: decision D42 in `protocol/Codebook_v4_1_freeze_2026-11-19.md`) |
| Second coder | Anthropic claude-haiku-5-5 (Phase 1), claude-sonnet-5-5 (Phases 2–3), effort medium |
| Synthesis | Python scripts, deterministic |

The model ID returned with every response is logged. The choice of models rests on a comparison with decision rules fixed in advance (`protocol/Model_Decisions_S500_2026-11-09.md`).

## Adapting the pipeline to another review

1. Write the research questions, eligibility criteria, and codebook for your topic, and replace the domain terms in `term_lists.json` and the retrieval queries in `semantic_retrieval_config_v4.json`.
2. Adapt the prompts and output schemas of Phases 1–3 to your codebook; keep the passage reference as a required field of every value and the explicit null result.
3. Run the self-tests (`*_selftest.py`, `check_environment.py`) and a small smoke run before the full run, and fix the codebook version before the full run starts.
4. Plan the review points and the validation sample before the run, and decide in advance which rules would change a model or prompt.
5. Check the legal basis for sending full texts to model providers; where none exists, use local models.

## Validation in the CTI review

From 16,379 exported records, 7,946 remained after deduplication, 6,030 were screened, 5,813 full texts were assessed, and 2,794 studies were coded. The evidence covers the entire extracted text for 74% of them and at least 90% for 90%. In review, 89 of the 254 exclusions proposed in Phase 1 were reversed, which shows that the gate is needed and that the screen errs towards caution.

| Check | Result | Reading |
|---|---|---|
| Screening, second model (6,030 records) | κ 0.99 | selection model-independent |
| Defines the concept, among studies routed to the question, second model (250) | κ 0.80 | robust |
| Definitions missed by routing, pattern search in 1,437 primary studies | 4 found; the patterns match 69% of the coded definitions | robust |
| Own process, second model | κ 0.75 | robust |
| AI involved; method family, second model | κ 0.91; 0.73 | robust |
| Followed steps not supported, passages read by a model | 2/40 | robust |
| Path from creation through sharing to use, three readings | 13%, 16%, 21% of 1,067 processes | few in every reading |
| Established venues only (1,735 studies) | main shares hardly differ | robust |
| Coded evaluation confirmed; contradicted, passages read by a model | 38/50; 0/50 | robust |
| Centrality, second model (150 full texts) | κ 0.47 | sensitive |
| Unit splitting (definitions, processes, contributions) | F1 0.79, 0.38, 0.36 | sensitive |
| Fine-grained categories; process path | κ 0.12–0.16; 0.37 | sensitive |

Decisions at the level of a study are robust. Sensitive are the boundary of centrality (the second model is stricter), the splitting of a study into units, and fine-grained categories, where in 95% of disagreements only the primary model codes a value; results that rest on these should be reported as descriptions, not as precise counts. During development, an element-level recall check against the codebook reached 94%. The human validation of the full run (recall of the exclusion gates; precision and evidence support of the extraction, weighted to the corpus) follows `protocol/Human_Validation_Protocol_v2.md`; its results will be added here when complete.

## Limitations

- The method makes the coding traceable, not correct. Fine-grained categories and the splitting of studies into units depend on the model.
- Extraction does not read figures, so process models shown only in diagrams are missed; together with the rule that an item must keep its name across steps, followed steps are undercounted.
- For long documents, the evidence is a selection; in the CTI review, the 283 longest documents were covered at a median of 69%.
- The human validation was carried out by one reviewer who had approved many of the gate decisions; prior exposure is recorded per row, but no reliability between two humans is estimated.
- The method requires lawful access to full texts and a legal basis for sending passages to model providers.
- Model versions change: the returned model IDs are logged, but a rerun with other models is a new measurement, not a replication.

## References

- Okoli, C. (2015). A guide to conducting a standalone systematic literature review. *Communications of the Association for Information Systems*, 37, 879–910. https://doi.org/10.17705/1CAIS.03743
- Okoli, C. (2022). Developing theory from literature reviews with theoretical concept synthesis: Topical, propositional and confirmatory approaches. SSRN. https://doi.org/10.2139/ssrn.3452134
- Page, M. J., et al. (2021). The PRISMA 2020 statement: An updated guideline for reporting systematic reviews. *BMJ*, 372, n71. https://doi.org/10.1136/bmj.n71
- Webster, J., Watson, R. T. (2002). Analyzing the past to prepare for the future: Writing a literature review. *MIS Quarterly*, 26(2), xiii–xxiii.
