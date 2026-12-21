# CTIpedia data package

**Website: https://socandiam-uni.github.io/CTIpedia-data/** (the intelligence ladder, the results per research question, the data, the method, and every headline number recomputed from the data)

Coded evidence, analysis scripts, protocol, and the interactive **CTIpedia Intelligence Atlas** for

> Müller, M., Pernul, G. *What Makes Intelligence in Cyber Threat Intelligence? A Concept-Centric Review of Definitions, Processes, and Field Evolution.* Submitted to *Computers & Security*, 2026.

`METHOD.md` describes the evidence pipeline for reuse in other reviews: its steps, the files that implement them, and its validation.

**Status:** run `full_v4_1` (Phase-4 outputs of 3 December 2026); manuscript version of 21 December 2026 (round 31). A Zenodo release with a DOI follows with the submission. The human validation of the run is reported in the article when complete.

## Contents

| Folder | What |
|---|---|
| `data/` | CSV exports of the coded evidence: 2,780 studies of the synthesis (`studies.csv`), 877 definitions (RQ1), 3,566 own processes and 22,091 relations (RQ2), 5,549 contributions and 367 field statements (RQ3), and the cross-question tables. `DATA_DICTIONARY.md` lists the columns; `MANIFEST.json` the SHA-256 of every source and output. |
| `docs/` | The website (GitHub Pages): the CTIpedia Intelligence Atlas (`index.html`: ladder, definitions, processes, field evolution with a browser for all 2,583 RQ3 studies, paper map) and the pages `data.html`, `method.html`, and `reproduce.html`. `docs/tools/build_corpus.py` rebuilds `corpus.js`; `tools/build_site.py` rebuilds the three pages. |
| `analysis/` | `reproduce_from_data.py` recomputes the headline numbers of the article from `data/` (standard library only) and writes `reproduced_numbers.json`; `path_sensitivity.py` repeats the creation–sharing–use path with similar names; `run_aggregates.json` lists the counts of the article that need columns outside `data/` (venue class, study type, all 2,794 studies); `cross_rq_alignment.py` and its output `cross_rq_numbers.json` computed them from the workbooks of the run; corpus counts. |
| `METHOD.md` | Method description of the evidence pipeline for reuse: steps 1–10 with the files that implement them, models, how to adapt it, validation, limitations. |
| `protocol/` | Codebook 4.1 (machine-readable and freeze record), amendments (RQ2, exploratory track), second-coder and human-validation protocols, citation-chasing protocol, eligibility and year policies, the search log with every executed query (`CTI_SLR_SearchProtocol_Template_EXTENDED.xlsx`), and the copyright assessment (`L8_Copyright_TDM_Assessment.md`). Several working documents are in German. |
| `pipeline/` | Code of the evidence pipeline (Phases 0–4, prompts, schemas, validators, self-tests) at commit `0634d11` of the development repository. Test fixtures and inputs that contain text from the studies are not included. |
| `tools/` | `build_data_package.py`, which writes `data/` from the run folder; `build_site.py`, which writes the pages Data, Method, and Reproduce of the website. |

## What is not shared, and why

The studies were processed under the exception for text and data mining for scientific research (§ 60d UrhG); see `protocol/L8_Copyright_TDM_Assessment.md`. The package therefore contains **no** full texts, passages, evidence quotes, abstracts, model batch files, or database exports. Each study is identified by its bibliographic record and DOI, and each coded value by the identifiers of the passages it rests on (`evidence_atom_ids`, with pages and sections). The only text taken from the studies are the definition sentences of RQ1, which are quoted with their source (quotation right, § 51 UrhG). Columns that held text from or about the studies (claims, descriptions, notes, comparison baselines, citation sentences) were dropped; `data/DATA_DICTIONARY.md` names them per file.

## Reproducing the numbers

```
python analysis/reproduce_from_data.py
```

recomputes the headline numbers of the article from the CSV files in `data/` and compares them with the article (all match; table on the website under Reproduce): the headline counts, Table 2, Table 3, and the comparisons of Sections 5.2 to 5.5.

```
python analysis/path_sensitivity.py
```

repeats the path from creation through sharing to use (173 of 1,067 processes) with similar instead of identical names (224).

**How Table 2 counts.** A step is *stated* when the study relates the two elements in one relation, and *followed* when the same item can also be traced by its exact name from the previous step. Names often change within a study, so the followed counts are lower bounds. The columns `pathway_type` and `process_completeness` in `data/` hold the stricter codes of the run.

 `analysis/cross_rq_alignment.py` reads the Phase-4 workbooks of the run (names in its header) and writes `cross_rq_numbers.json`; the inputs used are listed with their SHA-256 in that file and match `data/MANIFEST.json`. The CSV files in `data/` hold the same rows and code columns as these workbooks.

## Licence

Data and documentation under CC BY 4.0 (`LICENSE`), code under the MIT licence (`LICENSE-CODE`). Quoted definitions remain the works of their authors.

## Citation

See `CITATION.cff`. Please cite the article and this data package.
