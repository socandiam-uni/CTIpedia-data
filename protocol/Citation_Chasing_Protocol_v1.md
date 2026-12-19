# CTIpedia Citation Chasing Protocol (Phase 2b) — v1.3

**Status:** implemented; pilot iteration 1 on the 24 M2 seeds run with GROBID 0.9.1 (2026-10-20)
**Changes in v1.3 (rc4, 2026-10-27):** runs inside the one-click pipeline as step 16s in waves (default 2, §14); new records go through year gate, Phase 1, full-text acquisition and Phase 2 of the same run; GROBID reference lists from the run's TEI cache; full texts from legal open-access sources and publisher APIs, the rest in a checklist (path or EX9)
**Changes in v1.2:** abstracts of new records via the shared enrichment module incl. Springer, IEEE, ScienceDirect and Scopus (§5a, see `Abstract_Enrichment_Policy.md`); grey merge of publisher tails after a full stop (§7); Semantic Scholar interval 1.2 s
**Changes in v1.1:** abstract enrichment for new records (§5a), Semantic Scholar response diagnostics (§12), tolerant grey clustering with noise flag (§7), Phase-1 cost estimate (§9a), duplicate output files removed (§9)
**Implementation:** `pipeline/phase2b_citation_chasing.py`, `pipeline/citation_chasing_core.py`
**Selftest:** `pipeline/citation_chasing_selftest.py` (offline, no API calls)
**Pilot launcher:** `pipeline/RUN_CITATION_CHASING_PILOT24.cmd`
**Methodological frame:** TARCiS statement (Hirt et al., 2024, *BMJ*, doi:10.1136/bmj-2023-078384); Wohlin (2014), guidelines for snowballing in systematic literature studies.

This protocol fills the search-protocol rows "Snowballing" and "Stopping rule" and addresses review findings S11 (recall evidence, grey literature), S12 (empty Snowballing_Log) and C6 (grey-literature criteria).

## 1. Position in the pipeline

Citation chasing runs **after the Phase-2 full-text decisions and before Phase 3**. Seeds are therefore final includes, and newly included records enter extraction together with all other records. This matches the two-stage order recommended for L1 validation (full run to Phase 2, validate, then Phase 3/4).

New records leave Phase 2b as a delta BibTeX and pass through the unchanged pipeline: Phase 0 (identity, append-only record IDs) → year gate → Phase 1 → Phase 2. Citation-searching finds are screened with exactly the same criteria, model and runtime profile as database records. Since v1.3 the one-click run does this itself (§14): the delta becomes Phase-1 input with record IDs from 70000 upward (registry, stable across reruns) and runs through year gate, Phase 1, full-text acquisition and Phase 2 as a wave of the same run.

## 2. Seeds

All records included after full text (TARCiS recommendation 4). No selection by centrality. Included prior reviews are seeds like any other record, so their reference lists are covered by the backward direction ("screening of prior reviews" in the search protocol).

For each seed, the run records DOI, OpenAlex ID, Semantic Scholar paperId, the method used to resolve each ID, the PDF used for GROBID and its SHA-256 (`cc_seeds_resolved.csv`).

Seed resolution: DOI lookup first. Without a DOI: Crossref `query.bibliographic` → DOI (accepted only at title similarity ≥ 0.90 and year ± 1) → OpenAlex; then OpenAlex title search; Semantic Scholar title match with the same acceptance rule.

## 3. Directions, indexes and tools

| Direction | Source | What it contributes |
|---|---|---|
| Backward | OpenAlex `referenced_works` | Reference list as resolved by OpenAlex |
| Backward | Semantic Scholar `/paper/{id}/references` | Second index (TARCiS recommendation 6) |
| Backward | GROBID `processReferences` on the seed PDF | Reference list as printed, including works neither index resolves |
| Forward | OpenAlex `filter=cites:{id}` | Citing works |
| Forward | Semantic Scholar `/paper/{id}/citations` | Second index |

**GROBID resolution cascade.** Each parsed reference is (1) linked to an index result of the same seed (same DOI, else title similarity ≥ 0.90 with year ± 1); (2) if it has a DOI, resolved through OpenAlex; (3) otherwise resolved through Crossref `query.bibliographic` under the same acceptance rule; (4) otherwise kept as an unresolved (grey) reference. A reference that another source resolved under the same normalised title is attached to that work.

The share of GROBID references not found in either index is reported per seed (`grobid_share_not_in_indexes`) as a coverage diagnostic for the indexes.

## 4. Deduplication

1. **Within citation searching** (TARCiS recommendation 7): observations merge into one work by DOI, OpenAlex ID, S2 paperId or arXiv ID. A merge on normalised title alone additionally requires compatible years (± 1), an overlap of author surnames when both sides list authors, and an author overlap when two different DOIs are involved (preprint vs. published version). Generic titles therefore do not merge distinct works.
2. **Against the corpus:** DOI, exact normalised title (year ± 1), then fuzzy title (ratio ≥ 0.95, year ± 1). The corpus includes excluded records, so a previously excluded paper is not re-screened. The match method and the record's current status are kept.
3. **Against seeds and earlier iterations** (`--prior-candidates`).

Title and DOI normalisation is identical to Phase 0 (asserted by the selftest), so Phase 0 identity matching and this deduplication agree.

## 5. Deterministic gates before screening

Only formal criteria are applied before Phase 1; every content decision stays with Phase 1/2.

| Gate | Rule | Where it goes |
|---|---|---|
| Publication year | Year > 2025 (Publication-Year Eligibility Policy) | `cc_post_cutoff_for_update_run.csv` (kept for the update search) |
| Year unknown | — | Delta; Phase 0 holds it as `MANUAL_REVIEW_YEAR` |
| Document type | OpenAlex types `paratext`, `erratum`, `retraction`, `peer-review`, `supplementary-materials` | Counted, not screened |
| No title | Not screenable | Counted |

## 5a. Abstracts for new records

Phase 1 screens title, keywords and abstract. New records that go to screening without an abstract are filled by the module shared with step 00b of the main pipeline (`pipeline/abstract_enrichment.py`; rules, sources and order in `protocol/Abstract_Enrichment_Policy.md`): Semantic Scholar → OpenAlex (only for works OpenAlex did not already return) → Springer → IEEE → ScienceDirect → Scopus → Crossref. Only missing abstracts are fetched; nothing is generated or paraphrased. The source is recorded per record (`abstract_source`), counts and source status in `cc_run_manifest.json` (`abstract_enrichment`, `abstract_sources`). The pilot launcher shares the cache with step 00b (`results/_abstract_cache/`). Records that remain without abstract are screened on title and metadata, as in the main corpus.

Pilot iteration 1 (with GROBID, before publisher sources): 403 of 1,412 new records had no abstract; the free sources filled 26 (S2 12, OpenAlex 13, Crossref 1). The remaining 377 are mostly Springer (160) and Elsevier (56).

## 6. Indirect signals (reported, never used as exclusion filters)

- `cited_by_n_seeds` — number of seeds citing the work (co-citation strength within the seed set).
- `cites_n_seeds` — number of seeds the work cites.
- Bibliographic coupling via OpenAlex `referenced_works`: `bc_max_shared` (largest number of references shared with one seed), `bc_max_salton` (shared / √(|A|·|B|)), `bc_n_seeds_coupled` (seeds with ≥ 2 shared references).

These reproduce the idea behind similarity tools such as Connected Papers deterministically and transparently. They support prioritisation and discussion; inclusion is decided only in Phase 1/2.

## 7. Grey literature track

References that no source resolves are clustered and typed heuristically (standard/agency, industry report, white paper, report, web, thesis, book, academic), with issuing organisation where recognisable (NIST, IETF, ISO/IEC, ENISA, Europol, CISA, NCSC, MITRE, OASIS, FIRST, ETSI, DHS, ODNI, Gartner, SANS, vendors).

**Clustering.** Titles are normalised as in Phase 0 and additionally cleaned of trademark marks, a leading year, document-number prefixes (e.g. "NIST Special Publication 800-150:", "RFC 6545") and trailing URL or access-date fragments; references without a title cluster on their raw string. Clusters whose cleaned titles are near-identical (similarity ≥ 0.92) and whose years are compatible (± 1) are merged; candidate pairs are restricted to clusters sharing one of their two rarest title tokens. Merged keys are kept (`merged_keys`).

Titles that differ only by a publisher or series tail after a full stop ("Threat intelligence: Collecting, analysing, evaluating. MWR InfoSecurity, CPNI") are merged with the shorter title; subtitles after a colon are not.

**Noise.** Strings that reference parsers mistake for references are flagged `noise` with a reason and never proposed for checking: licence/copyright boilerplate, questionnaire items ("Q16 … ?"), conference header lines ("ARES 2023, August …"), and pure author lists. The rules are deliberately narrow; flagged rows stay in the file, sorted last, for audit.

**Rule:** a non-noise cluster cited by **≥ 2 seeds** is marked `check_manually`; single mentions are logged only. The reviewer records the decision in `cc_grey_references.csv` or in the sheet `Grey_review` of `cc_report.xlsx` (`review_action` = `include_for_screening`, `ignore` or `already_in_corpus`, plus `review_note`). Re-running with `--grey-decisions <that file>` adds approved items to the delta, where they are screened like every other record.

This replaces the case-by-case "field-defining authoritative grey literature" judgement with a reproducible entry criterion. The threshold k = 2 is a protocol choice; report it and, if needed, the sensitivity at k = 3.

## 8. Iteration and stopping rule

Iteration *k+1* uses the new full-text includes of iteration *k* as seeds and passes all earlier candidate files via `--prior-candidates`.

**Stopping rule (protocol text):** *Citation chasing is repeated until an iteration yields no new full-text includes (TARCiS recommendation 8; Wohlin, 2014).*

In the one-click run the number of waves is capped (`SNOWBALL_ITERATIONS`, default 2); the run stops earlier when a wave yields no new seed, no new record or no Phase-2 record. If the last wave still yields new includes, this is reported with the PRISMA counts and the cap is a documented deviation (or the run is continued with a higher cap).

## 9. Reporting (TARCiS recommendation 10)

| TARCiS item | Output |
|---|---|
| Seed references | `cc_seeds_resolved.csv` |
| Direction | `cc_edges.csv`, `cc_snowballing_log_rows.csv` |
| Dates | `cc_run_manifest.json`, `run_date` in edges and log |
| Number of iterations | `--iteration`, one output folder per iteration |
| Indexes and tools (with versions) | `cc_run_manifest.json` (GROBID version, script version) |
| Deduplication method | Section 4; counts in `cc_prisma_other_methods.json` |
| Screening method | Phase 1/2 of the main pipeline, unchanged |
| PRISMA 2020 counts | `cc_prisma_other_methods.json` ("Identification of studies via other methods") |

The rows of `cc_snowballing_log_rows.csv` match the columns of the protocol sheet `Snowballing_Log`; `--protocol-xlsx` writes an updated **copy** of the workbook. Fill "New Included" after the delta has passed Phase 2.

Each piece of information is written once: machine-readable files (`cc_candidates.jsonl`, `cc_edges.csv`, `cc_seeds_resolved.csv`, `cc_grey_references.csv`) plus one human-readable workbook (`cc_report.xlsx`). The bib key of every delta record is stored in `cc_candidates.jsonl` (`bib_key`). The API cache (`results/**/_cc_cache/`) is not versioned.

## 9a. Phase-1 cost estimate

Each run estimates the cost of screening the delta with the unchanged Phase-1 request. Input tokens are counted on the real Phase-1 prompt (system prompt, JSON schema and user prompt built from each record) with tiktoken where installed, else with the pipeline's chars-per-token fallback (3.0, conservative). The upper bound assumes `max_output_tokens` (1,600, incl. reasoning) for every record. With `--phase1-usage-from <earlier Phase-1 results>` the observed mean output and cache-hit share give a calibrated figure. Prices: built-in list price of the Phase-1 model from `API_RUNTIME_PROFILE_v4.json` (gpt-5.6-luna: 0.20 / 0.02 cached / 1.20 USD per 1M tokens, checked 2026-10-18), Batch API discount 50 % (assumption, `--phase1-batch-discount`). Pilot iteration 1 (1,378 new records): upper bound 3.94 USD list price, 1.97 USD batch.

## 10. Recall indicator

`corpus_overlap_share_raw` is the share of all found works already in the corpus. The meaningful indicator for the database search is computed after screening the delta:

*relevant already in corpus / (relevant already in corpus + relevant new)*

Citation network and indexing are not independent (well-indexed papers are also well-cited), so the indicator is optimistic. Report it as a lower bound on missed studies, not as an unbiased recall estimate.

## 11. Reproducibility

Every API answer is cached on disk without secrets, keyed by request; GROBID output is cached by PDF hash, GROBID version and parameters. `--offline` replays a run from the cache without network access; the selftest asserts that the replay is byte-identical. Input files are hashed in the run manifest. API keys and the contact e-mail are never written to cache, outputs or logs.

## 12. Known limitations

- Index coverage differs by publisher and venue; GROBID covers what the PDF prints but can misparse references.
- Without an OpenAlex API key, forward citations are limited to the first page (100 per seed) and flagged as truncated. Semantic Scholar caps citation paging at about 10,000 per paper (flagged).
- The Crossref acceptance rule is conservative on purpose; borderline references stay in the grey list instead of being resolved wrongly.
- Grey typing is heuristic and only orders the manual check.
- Semantic Scholar returned no usable references for 16 of 23 pilot seeds although it reports reference counts. v1.0 did not distinguish an empty list from placeholder entries without id, DOI or title; v1.1 records both (`s2_ref_items_raw`, `s2_ref_items_empty`, `s2_backward_status`), also when replaying the cached answers. The API does not document the cause; publisher restrictions are likely. Backward coverage for those seeds rests on OpenAlex and GROBID.
- Forward citation searching dominates the volume (pilot: 832 of 1,378 new records came only from the forward direction, mainly from highly cited seeds).

## 13. Methods text (draft)

> Backward and forward citation searching followed the TARCiS recommendations. All records included after full-text screening served as seeds. For each seed, references and citing records were retrieved from two citation indexes (OpenAlex and the Semantic Scholar Academic Graph); in addition, the reference list of each seed PDF was parsed with GROBID [version] and resolved via DOI (OpenAlex) or bibliographic matching (Crossref). Results were deduplicated within citation searching and against the complete search corpus, including previously excluded records. Records published after the 2025 cut-off were set aside for the update search. All remaining new records were screened with the same Phase-1/2 procedure as database records. Unresolved references cited by at least two seeds were checked manually as candidate grey literature. Citation searching was repeated with newly included records as seeds until an iteration yielded no new includes ([n] iterations; searches run on [dates]).

## 14. In-run integration (v1.3, rc4)

Step **16s** of `RUN_CTIpedia_FULL_ONECLICK_EX569.ps1` / `RUN_CTIpedia_30_ONECLICK_EX569.ps1`, after `16_phase2_final` and before Phase 3 (decision D20 in `Codebook_v4_rc4_pilot24_decisions.md`; human actions: `Human_Action_Manual_v4.md` V6).

| Part | Implementation |
|---|---|
| Seeds | `snowballing.py seeds`: ANALYTIC_KEEP records of the base corpus (wave 1) or of the previous wave; PDF paths from the PDF maps |
| Dedup corpus | `snowballing.py corpus`: base corpus master (all records incl. excluded) + the snowball records of all earlier waves; `--prior-candidates` of all earlier waves |
| Chasing | `phase2b_citation_chasing.py --iteration k`, backward + forward, `--grobid-tei-cache` (reference lists from the run's full-text TEI; the GROBID service only for PDFs without TEI; only the reference list is written to `grobid_tei/`) |
| Checkpoint | `cc_report.xlsx` before Phase 1 (counts, Phase-1 cost estimate); grey literature through `cc_grey_decisions.csv` |
| Delta | `snowballing.py delta`: Phase-1 input records (title, abstract with source, authors, year, venue, DOI, entry type, snowball provenance), stable IDs 70000+ |
| Wave run | the runner itself with `-SnowballWaveDir`: year gate, abstracts (00b), Phase 1 + review, full texts, Phase 2 + all reviews and the Colab step; `WAVE_COMPLETE.json` hands the results back |
| Full texts | `fulltext_acquisition.py`: OpenAlex, Unpaywall, Semantic Scholar, arXiv (open access), Springer Nature OA (JATS), Elsevier article retrieval and IEEE open access (keys from the environment); validated PDF or full-text XML, saved outside the repository; the rest in `fulltext_checklist.xlsx` (`record_id`, `titel`, `link`, `entscheidung` = path or EX9); EX9 records leave before Phase 2 |
| Merge | `snowballing.py merge`: base + waves for Phase 3, validation sample, regression audit and review bundle; `snowball_prisma_other_methods.json/.xlsx` per wave |
