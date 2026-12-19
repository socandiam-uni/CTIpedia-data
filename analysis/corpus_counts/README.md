# Corpus counts used in the introduction

Input: the deduplicated source bibliography of the search (7,990 records), kept in the pipeline repository
`socandiam-uni/CTIpedia-CoSe` at `protocol/Literature/updated_v1_sanitized.bib`
(SHA-256 `43795fe9630d2626b6cf5ed5653675edf2d44d16d4e4fa47087ce5550ab179d6`, 12.8 MB; not copied here to keep the Overleaf project small).

- `python bibstats.py <bib>`: records per year with "threat intelligence" or "CTI" in the title (e.g. 2025: 539; 2015–2020: 411) and LLM-related counts.
- `python reviews.py <bib>`: literature reviews with "threat intelligence" or "CTI" in the title.

The cross-RQ figures of Sections 4 and 5 come from `../cross_rq_alignment.py` (inputs and hashes in `../cross_rq_numbers.json`).
