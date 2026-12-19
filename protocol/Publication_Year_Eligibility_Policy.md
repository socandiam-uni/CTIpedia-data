# CTIpedia Publication-Year Eligibility Policy

**Status:** frozen implementation rule for the next full run  
**Corpus cut-off:** 31 December 2025  
**Exclusion code:** EX6 (formal criteria)

## Decision rule

Publication-year eligibility is resolved before AI-assisted Phase 1 screening. The language model does not assign or override year-based EX6 decisions.

A record is eligible with respect to publication year when its verified publication year is 2025 or earlier. A record with a verified publication year of 2026 or later is excluded deterministically as EX6. A record whose publication year cannot be resolved is held as `MANUAL_REVIEW_YEAR` and is not sent to the Phase-1 model.

## Publication date convention

The review uses the earliest formal publication date of the version selected for analysis.

- Journal article: the citable publisher version or official online-first publication date counts when this predates later issue assignment.
- Conference/workshop paper: the publication year of the proceedings.
- Preprint and later final version: the work-version rule in the inclusion/exclusion protocol applies; the selected version supplies the year.
- Theses, standards, and reports: the formal publication/release year of the selected version.
- Database export/retrieval dates are never treated as publication years.

Where a source record conflicts with reliable bibliographic evidence, both the raw and verified values are retained.

## Provenance fields

Each record receives:

- `year_raw`
- `year_verified`
- `year_source`
- `year_verification_status`
- `year_verification_note`
- `formal_eligibility_status`
- `cutoff_year`

The original metadata value is never overwritten.

## Evidence hierarchy

Automated correction is allowed only when an internally auditable signal yields one unambiguous pre-cut-off year, such as:

1. an exact DOI match to another corpus record with a single consistent year;
2. an exact normalized-title match to another corpus record with a single consistent year;
3. a year encoded in a recognized DOI pattern used by the corpus (e.g., HICSS or ISD);
4. an explicit proceedings/event year in a source wrapper title.

Conflicting or unresolved evidence does not produce an automatic correction.

## AISeLibrary handling

The corpus contains a source-specific AISeLibrary export artifact in which numerous records carry `year=2026` although titles, DOI patterns, proceedings labels, or duplicate records indicate earlier publication years. Therefore:

- unambiguous internally supported corrections are applied with provenance;
- unresolved AISeLibrary 2026 records are held for manual verification;
- unresolved cases are not automatically excluded as 2026 publications.

Manual verification is recorded through the generated override file and becomes part of the audit trail.

## Manual overrides

`year_manual_review_overrides.csv` contains the unresolved records. Reviewers complete:

- `year_verified`
- `year_source`
- `verification_note`

The gate is then rerun with `--overrides`. Overrides are explicit input artefacts and are included in the run fingerprint/checkpoint provenance.

## Pipeline invariants

1. Phase 1 API export accepts only records with `formal_eligibility_status=PASS`.
2. Model-generated EX6 is forbidden in Phase 1.
3. Phase 2 accepts only records with a completed `PASS` formal-year gate.
4. `MANUAL_REVIEW_YEAR` stops the OneClick pipeline before any Phase-1 API request.
5. A regression self-test checks pre-cut-off, post-cut-off, AIS-artifact, missing-year, override, Phase-1 rejection, and Phase-2 rejection cases.
