# RQ2 amendment: locus and transitions instead of a process model (2026-11-20)

**Decision:** author, 20.11.2026. RQ2 is reworded and its analysis is fixed before any output of the full run (`full_v4_1`) exists. The extraction is not changed. The codebook stays at 4.1: no coding rule, prompt, schema or vocabulary changes. What changes is the research question and the Phase-4 analysis of the RQ2 data.

**Why:** the registered RQ2 (`protocol/RQs.docx`) asks how CTI "is conceptualized as a process of creation, sharing, and usage". Answered as asked, it produces one more CTI lifecycle. The S500 shows that the literature does not supply such a process. Most papers work in several domains at once; only 13 % stay in one. What is missing are the connections between the domains.

## Wording

Registered:
> RQ2: How is Cyber Threat Intelligence conceptualized as a process of creation, sharing, and usage (including triggers, transformation mechanisms, actors, artifacts, and feedback relations)?

Amended:
> **RQ2:** Where along the creation, sharing and usage of CTI do studies locate their contributions, and how do they substantiate the transitions between these domains (including the triggers, actors, artifacts and feedback relations that carry them)?
> - **RQ2a (locus):** Which domains does a study's own process cover, and at what scope (technical, socio-technical, intra-/inter-organisational)?
> - **RQ2b (transitions):** For each transition, is it linked through coded relations in the study's own process, only co-present, only narrated through cited or background processes, or absent? The transitions are requirement → creation, creation → sharing, sharing → use, creation → use, use → outcome, and feedback.
> - **RQ2c (carriers and conditions):** Which artifacts, actors, standards and conditions (governance, barriers, requirements) carry or block CTI across these transitions?

The domain order (creation, sharing, usage, feedback) is a coordinate system, not a claim about a process. The RQ2 meta-model already says this ("theoretical ordering scheme").

## Analysis (fixed)

**Unit:** the record (paper) with its RQ2 process instances. The D41 origin separates own processes from narrated ones (`referenced_work`, `background_description`).

**Evidence levels per record and transition:**

| Level | Meaning |
|---|---|
| L1 linked | In an own process instance, a path on the directed information flow of the coded relations connects the two sides (node names as in the pipeline: exact and case-insensitive). |
| L2 co-present | Both sides are coded in the own process (`domains_present`, requirements, outcomes, feedback status), but no path connects them. |
| L3 narrated | The transition appears only in referenced-work or background instances of the same paper. |
| L0 absent | — |

In addition, field-level change statements per domain come from RQ3 `relation_to_rq2_process`, for example `changes_sharing`.

**Linking rules.** The primary rule is R1–R3 below. The pipeline rule is its sensitivity analysis.
- **Base:** the pipeline rule of `phase3_extract_rq2_process_instances.py`. The same `FLOW_DIRECTION` applies. Creation is `produces`/`transforms`, sharing is `shares`/`disseminates`/`exchanges`, use is `uses`/`consumes`/`supports_decision`/`causes_action`, and outcome is `produces_outcome`. Feedback is `feedback_status = strict`.
- **R1 (sharing by the producer):** creation → sharing is linked if the actor or system that produces the CTI is the source of a sharing relation. Sharing relations often name only the parties, not the artifact; S500 06667 is an example.
- **R2 (requirement directs an activity):** requirement → creation is linked if a `directs` relation targets an activity, system or actor of a process with creation. In S500 06789, "organizational intelligence requirements directs intelligence collection" is a requirement steering collection.
- **R3 (situated use):** creation → use and sharing → use count only use by a person (`uses`/`consumes` with an actor as source) or a decision or action (`supports_decision`/`causes_action`). Consumption by the next processing step is reported separately as processing-chain consumption. It is not use in the sense of RQ2.
- **Sensitivities:**
  1. the pipeline rule without R1–R3;
  2. token-overlap node matching. This shows whether missing links are a naming artefact; in the S500 they are not: L1 rises by at most 3 per transition.

**Reporting:**
- **RQ2a** per record at domain level (UpSet-style combinations), with scope and the internal activity profile.
- **RQ2b** as a corpus-level transition matrix by evidence level. Each count is reported with its range over both coders and both rule variants. Linked transitions (L1) are described as cases. **Per-record L1 classifications are not reported as findings.** The reason is the S500 coder agreement on L1 for rare transitions (κ −0.07 to 0.25).
- **RQ2c** from the existing Phase-4 matrices: actor-artifact, requirements-consumers-use and governance-barrier. They are restricted to records with the transition at L1 or L2.
- **Narrated versus enacted:** the domains a paper narrates through others but does not cover itself.

**Validation:** a stratified human sample of about 40 full-run records that are not in the S500. The strata are transition × level: creation → sharing, sharing → use and situated use, each at L1 and L2. The sample measures how precise L1 and L2 are. It is drawn after the full run's Phase 4, with a fixed seed, before anyone looks at the sampled records.

**Tool:** `analysis/rq2_transition_ladder.py` (outside `pipeline/`, so not part of the run's code fingerprint). Usage: `python analysis/rq2_transition_ladder.py results/<run>_grobid <out-dir>`.

## Evidence from the S500 (development data; codebook rc9, Phase 2 gpt-5.6-terra, AI-assisted gates)

Counts are records out of 180 with RQ2 instances, under the primary rule R1–R3. Values in brackets are under the pipeline rule.

| Transition | L1 linked | L2 co-present | L3 narrated | L0 absent |
|---|---:|---:|---:|---:|
| requirement → creation | 15 (8) | 34 (38) | 18 (17) | 113 (117) |
| creation → sharing | 29 (19) | 48 (58) | 26 (26) | 77 (77) |
| sharing → use | 15 (17) | 59 (57) | 19 (19) | 87 (87) |
| creation → use (situated) | 57 (129, incl. processing chain) | 78 (24) | 24 (18) | 21 (9) |
| use → outcome | 8 (8) | 9 (9) | 8 (8) | 155 (155) |
| feedback (strict) | 20 | 56 | 14 | 90 |

- **Locus (168 records with an own process):**
  - creation + sharing + use 37 %;
  - creation + use 33 %;
  - creation only 12 %;
  - one domain only 13 %;
  - with feedback 12 %.
- **Narrated versus enacted:** 38 of 112 records narrate a creation–sharing–use sequence through others. Of these, 20 cover at most two domains themselves. The domains most often only narrated are sharing (24) and use (15).
- **Coder agreement, primary against Claude on 130 records:**

  | Measure | κ |
  |---|---|
  | Domain presence: creation | 0.78 |
  | Domain presence: sharing | 0.53 |
  | Domain presence: use | 0.55 |
  | Domain presence: feedback | 0.56 |
  | Transition present (L1 or L2) | 0.26–0.65 |
  | L1 for rare transitions | ≤ 0.25 |

  The corpus-level pattern holds for both coders and both rule variants. Requirement → creation, sharing → use and use → outcome are linked in at most about 10 % of records.
- **Consistency:** the pipeline's 12 records with `integrated_csu_verified` are all found.
- **Reading check:** three random records per cell, read with their relations, gave plausible L1 and L2 assignments. This is how the gaps that led to R1 and R2 were found.

Tables: `results/_exports/s500_paper_analysis/` on the author's machine. They are not in Git: `10_`–`13_` hold locus and robustness, `20_`–`23_` the ladder, examples and robustness.

**Limits:**
- The S500 informed this amendment, so it is development data, not a test of it.
- Linking depends on the relations coded at extraction. A transition the paper states but the model did not code as a relation counts as L2. The human sample measures how often that happens.
