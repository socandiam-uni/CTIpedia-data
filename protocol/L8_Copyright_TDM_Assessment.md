# L8 — Copyright, TDM and provider terms for sending full texts to LLM APIs

**Date:** 2026-10-16  
**Status:** working assessment by the review team, not legal advice. A short written confirmation from the university's legal office or library copyright service is recommended before the full run (Section 5).  
**Scope:** the L7 pilot and the full run send full-text evidence packets (selected passages of copyrighted papers) to the OpenAI API (primary coder) and the Anthropic API (second coder). The paper and the replication package quote and reference these papers.

## 1. Legal basis: § 60d UrhG (scientific TDM)

- **TDM:** the pipeline analyses the papers automatically to extract information (definition, process and field-evolution instances). This fits the statutory definition of text and data mining, “die automatisierte Analyse von einzelnen oder mehreren digitalen oder digitalisierten Werken, um daraus Informationen insbesondere über Muster, Trends und Korrelationen zu gewinnen” (§ 44b Abs. 1 UrhG), applied for scientific research under § 60d UrhG.
- **Who:** research organisations and individual researchers without commercial purpose (§ 60d Abs. 2, 3). A university doctoral project qualifies, unless a private company has a determining influence on the research and preferential access to its results (§ 60d Abs. 2 S. 3).
- **Lawful access is a precondition.** § 60d grants no access right; every PDF must come from a lawful source (university licence, open access, author-provided copy, publisher site). Copies from shadow libraries are not covered.
- **Licence terms cannot restrict it.** Contract clauses that limit or prohibit uses permitted by §§ 60a–60f cannot be invoked by the rights holder (§ 60g Abs. 1 UrhG). Publisher clauses against “uploading to AI tools” therefore do not bar TDM under § 60d. Machine-readable opt-outs (§ 44b Abs. 3) apply only to the general TDM exception, not to § 60d.
- **Sharing and storage:** reproductions may be made available to a defined circle for joint research and to individual third parties for verifying research quality, for as long as needed (§ 60d Abs. 4). Research organisations may keep them with adequate protection against unauthorised use for as long as research or verification requires (§ 60d Abs. 5). The corpus may not be published.
- **Case law:** OLG Hamburg, 10 Dec 2025, 5 U 104/24 (Kneschke v. LAION) read § 60d broadly for building a dataset that is later used for AI; commercial follow-up use did not exclude it without a company's determining influence. Revision to the BGH is allowed, so the decision is not final.

**Open point:** no court has decided whether sending the text to a commercial cloud model provider is still the researcher's own TDM reproduction. The defensible reading is that the provider acts as a technical service provider that processes the copies only on the researcher's behalf. This holds when the provider does not use the copies for its own purposes (no training, no other use) and keeps them no longer than needed. The measures in Section 3 are designed to meet exactly this condition.

## 2. Provider terms (checked 2026-10-16)

| | OpenAI API | Anthropic API |
|---|---|---|
| Training on inputs/outputs | not by default (“data sent to the OpenAI API is not used to train or improve OpenAI models” unless opted in) | not permitted (“Anthropic may not train models on Customer Content from Services”, Commercial Terms, Section B) |
| Abuse-monitoring logs | up to 30 days | inputs/outputs deleted within 30 days by default; up to 2 years if flagged for usage-policy violations |
| Batch data | Batch input files stored **until deleted**; Batch output files deleted 30 days after completion | Message Batch requests/results stored up to 29 days; batches can be deleted after processing |
| Zero data retention | available on approval; **not** for Batches/Files | available by agreement |
| User obligation | user must hold the rights to the input | customer warrants “all rights and permissions required to submit Inputs” (Section L.1) |
| Data processing | DPA available | DPA incorporated into the Commercial Terms (Section C) |

The pipeline sends Responses requests with `store=false`.

## 3. Measures in the pipeline

1. **Delete provider-side batch copies after download:** `pipeline/delete_provider_copies.py --run-dir <run> --execute` deletes the OpenAI Batch input, output and error files (only where the local output exists and its SHA-256 matches) and the Anthropic message batches (only where the results are downloaded). Run it after each run, once the imports have succeeded; the default is a dry run.
2. **Only API access, no consumer chat products** for corpus processing. Consumer chat apps may use uploads for model training depending on their privacy settings. For the PDFs already uploaded to ChatGPT or Claude chats (M2 pilot), check that model training on chats is switched off in the privacy settings of both accounts.
3. **Minimal transfer:** Phase 2/3 send selected evidence atoms (bounded passages), not whole PDFs; Phase 1 sends bibliographic metadata and abstracts.
4. **No publication of full texts or packets:** chunk corpora, evidence packets, batch request/response files and the M2 quotation table stay in access-controlled storage (private repository, local disk).
5. **Replication package:** record IDs, DOIs, page references, evidence-atom IDs and hashes, codes and short quotations of the analysed definitions (§ 51 UrhG quotation right). Not the full texts.
6. **Retention:** keep the local corpus with access control for verification (good scientific practice: typically 10 years for research organisations); individual researchers outside a research organisation must delete after the project.

## 4. Assessment

With the conditions above met, sending the evidence packets to both APIs is a covered use for non-commercial research. The remaining legal uncertainty concerns only the unresolved question in Section 1 and is low, because neither provider may use the content for its own purposes and the provider-side copies are deleted after retrieval.

Conditions that would change the assessment:
- the project has a commercial purpose, or a company with determining influence gets preferential access to results;
- PDFs from sources without lawful access;
- publishing full texts, packets or large verbatim excerpts;
- using a provider product that trains on inputs.

## 5. Recommended confirmation (one e-mail)

Ask the university's legal office or library copyright service to confirm in writing that (a) the doctoral project qualifies under § 60d UrhG, (b) processing licensed full-text passages via the OpenAI and Anthropic APIs under the terms in Section 2 with deletion after retrieval is acceptable, and (c) whether university rules on cloud services or data protection require an approval or DPA registration for these providers.

## Sources

- University of Bremen, Urheberrecht Wissensplattform, “Sonderfall: Text und Data Mining” (Rechtsstand Oktober 2024): https://www.uni-bremen.de/urheberrecht/wissensplattform/7-sonderfall-text-und-data-mining
- § 60d UrhG: https://dejure.org/gesetze/UrhG/60d.html
- OLG Hamburg, 10.12.2025, 5 U 104/24: https://www.ra-plutte.de/olg-hamburg-erlaubt-fotonutzung-fuer-ki-training/
- OpenAI, “Your data”: https://developers.openai.com/api/docs/guides/your-data ; Batch guide: https://developers.openai.com/api/docs/guides/batch
- Anthropic Commercial Terms (effective 17 June 2025): https://www.anthropic.com/legal/commercial-terms
- Anthropic Privacy Center, “How long do you store my organization's data?” (updated 1 July 2026): https://privacy.claude.com/en/articles/7996866-how-long-do-you-store-my-data
- Anthropic, Batch processing: https://platform.claude.com/docs/en/build-with-claude/batch-processing
