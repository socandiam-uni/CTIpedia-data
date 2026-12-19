# CTIpedia Abstract Enrichment Policy — v1.0

**Status:** implemented (step `00b` of the OneClick runners; abstracts of new citation-chasing records)
**Implementation:** `pipeline/abstract_enrichment.py` (shared), `pipeline/enrich_abstracts.py` (main corpus)
**Selftest:** `pipeline/abstract_enrichment_selftest.py` (offline)

## Why

Phase 1 screens title, keywords and abstract. In the corpus master, 1,479 of 7,946 records have no abstract; 1,128 of them go to Phase 1 (PROCEED). Without an abstract, Phase 1 can only judge the title. Most of these records are Springer (352), IEEE (290) or Elsevier (70) publications whose abstracts the open indexes do not deliver.

## Rule

1. Only empty abstracts are filled. An existing abstract is never replaced, shortened or edited.
2. The text is taken verbatim from the source. Markup, an "Abstract" heading and a trailing copyright line are removed and whitespace is normalised. Nothing is generated, translated or paraphrased.
3. Placeholders ("No abstract available") and fragments shorter than 60 characters are not accepted.
4. Every record that had no abstract carries `abstract_enrichment`: `status` (`filled` or `missing`), `source` or `reason`, date and tool version. The field travels into the Phase-1 records.
5. The step runs after the formal year gate and before Phase 1, so only records that Phase 1 will screen are looked up.

## Sources and order

The first usable abstract wins.

| # | Source | Records | Access |
|---|---|---|---|
| 1 | Semantic Scholar `/paper/batch` | all with S2 id or DOI | free; `S2_API_KEY` recommended |
| 1b | Semantic Scholar title match | records without DOI; similarity ≥ 0.95 and year ± 1 | as above |
| 2 | OpenAlex by DOI | all with DOI | free; `OPENALEX_API_KEY` recommended |
| 3 | Springer Nature Meta API v2 | DOI prefixes 10.1007, 10.1186, 10.1038, 10.1057, 10.1140, 10.1365 | `SPRINGER_API_KEY`; 500 calls/day, several DOIs per call |
| 4 | IEEE Xplore Metadata API | 10.1109, 10.23919 | `IEEE_API_KEY`; 200 calls/day, one DOI per call |
| 5 | ScienceDirect, view `META_ABS` | 10.1016 | `ELSEVIER_API_KEY`; unrestricted view |
| 6 | Scopus Search | every remaining DOI | `ELSEVIER_API_KEY` **and** university network/VPN or `ELSEVIER_INSTTOKEN`; one probe decides, otherwise switched off for the run |
| 7 | Crossref `/works/{doi}` | every remaining DOI | free; abstract only where the publisher deposited it |

Web of Science is not used as a source.

## Quotas, caching, reproducibility

Every answer is cached (`results/_abstract_cache/`, shared by the main pipeline and citation chasing, not versioned). Daily budgets count real calls only (defaults: Springer 450, IEEE 190 per run). When a budget is reached, the remaining records are reported (`not_queried_due_to_budget`), and the next run continues from the cache. Answers 401/403 are not cached, so a later run from the university network re-tests Scopus. API keys are never written to a cache, report or record.

## Outputs (step 00b)

- `00b_abstract_enrichment/phase1_input_abstracts_enriched.jsonl`: Phase-1 input, same records, same order
- `abstract_enrichment_report.json`: counts by source and DOI prefix (before/after), source status, budgets, errors
- `abstract_enrichment_still_missing.csv`: records that remain without abstract, with reason

Switch the step off with `$ENRICH_ABSTRACTS = $false` in the runner. The setting is part of the configuration fingerprint.

## GROBID citation layer (branch `feature/grobid-architecture`)

This policy covers step 00b and is the same on main and on the branch. On the branch, step 00d afterwards takes the abstract from the paper itself for records that are still without a usable abstract after 00b (missing, placeholder, truncated or short), after an identity check and with a manual checkpoint (00e); see `GROBID_Citation_Layer_v2.md`, section 5.1. The field `abstract_enrichment` of step 00b is passed through unchanged; step 00d records its own provenance in `abstract_enrichment_document`, and `abstract_source` names the source of the abstract Phase 1 sees.

## Terms of use

Publisher APIs are used only to fill missing abstracts of records that are being screened. Results stay local; the cache is not shared or published. The IEEE Xplore API terms restrict bulk retrieval and storage after the licence ends.

## Methods text (draft)

> Records without an abstract in the exported metadata were enriched before title/abstract screening. Abstracts were retrieved, in this order, from Semantic Scholar, OpenAlex, the Springer Nature Meta API, the IEEE Xplore Metadata API, ScienceDirect, Scopus and Crossref, matched by DOI (records without DOI: Semantic Scholar title match, similarity ≥ 0.95). Only missing abstracts were filled; existing abstracts were not modified, and the source was recorded per record. [n] of [N] records remained without abstract and were screened on title and metadata.
