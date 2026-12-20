# CTIpedia data package

Coded evidence, analysis scripts, protocol, and the interactive **CTIpedia Intelligence Atlas** for

> Müller, M., Pernul, G. *What Makes Intelligence in Cyber Threat Intelligence? A Concept-Centric Review of Definitions, Processes, and Field Evolution.* Submitted to *Computers & Security*, 2026.

`METHOD.md` describes the evidence pipeline for reuse in other reviews: its steps, the files that implement them, and its validation.

**Status:** private until submission; then public and archived on Zenodo with a DOI. Run: `full_v4_1` (results folder `full_v4_1_grobid`, Phase-4 outputs of 3 December 2026). Manuscript: round 28 (`socandiam-uni/CTIpedia_paperOnly`).

## Contents

| Folder | What |
|---|---|
| `data/` | CSV exports of the coded evidence: 2,780 studies of the synthesis (`studies.csv`), 877 definitions (RQ1), 3,566 own processes and 22,091 relations (RQ2), 5,549 contributions and 367 field statements (RQ3), and the cross-question tables. `DATA_DICTIONARY.md` lists the columns; `MANIFEST.json` the SHA-256 of every source and output. |
| `docs/` | CTIpedia Intelligence Atlas (version 2): static web page with the ladder, definitions, processes, field evolution, and a browser for all 2,583 RQ3 studies. Open `docs/index.html`; once the repository is public, GitHub Pages can serve `docs/`. `docs/tools/build_corpus.py` rebuilds `corpus.js`. |
| `analysis/` | `cross_rq_alignment.py` and its output `cross_rq_numbers.json` (numbers of Sections 4 and 5 of the article), corpus counts. |
| `METHOD.md` | Method description of the evidence pipeline for reuse: steps 1–10 with the files that implement them, models, how to adapt it, validation, limitations. |
| `protocol/` | Codebook 4.1 (machine-readable and freeze record), amendments (RQ2, exploratory track), second-coder and human-validation protocols, citation-chasing protocol, eligibility and year policies, the search log with every executed query (`CTI_SLR_SearchProtocol_Template_EXTENDED.xlsx`), and the copyright assessment (`L8_Copyright_TDM_Assessment.md`). Several working documents are in German. |
| `pipeline/` | Code of the evidence pipeline (Phases 0–4, prompts, schemas, validators, self-tests) at commit `0634d11` of the development repository. Test fixtures and inputs that contain text from the studies are not included. |
| `tools/` | `build_data_package.py`, which writes `data/` from the run folder. |

## What is not shared, and why

The studies were processed under the exception for text and data mining for scientific research (§ 60d UrhG); see `protocol/L8_Copyright_TDM_Assessment.md`. The package therefore contains **no** full texts, passages, evidence quotes, abstracts, model batch files, or database exports. Each study is identified by its bibliographic record and DOI, and each coded value by the identifiers of the passages it rests on (`evidence_atom_ids`, with pages and sections). The only text taken from the studies are the definition sentences of RQ1, which are quoted with their source (quotation right, § 51 UrhG). Columns that held text from or about the studies (claims, descriptions, notes, comparison baselines, citation sentences) were dropped; `data/DATA_DICTIONARY.md` names them per file.

## Reproducing the numbers

`analysis/cross_rq_alignment.py` reads the Phase-4 workbooks of the run (names in its header) and writes `cross_rq_numbers.json`; the inputs used are listed with their SHA-256 in that file and match `data/MANIFEST.json`. The CSV files in `data/` hold the same rows and code columns as these workbooks.

## Licence

Proposed, to be confirmed by the authors before release: data and documentation under CC BY 4.0 (`LICENSE`), code under the MIT licence (`LICENSE-CODE`). Quoted definitions remain the works of their authors.

## Citation

See `CITATION.cff`. Please cite the article and this data package.
