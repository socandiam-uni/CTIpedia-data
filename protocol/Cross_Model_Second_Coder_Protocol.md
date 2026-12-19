# CTIpedia Cross-Model Second-Coder Protocol (Claude) — v1 draft

**Status:** adopted for the 24-paper L7 pilot (2026-10-16; `pipeline/RUN_CLAUDE_SECOND_CODER.ps1`). Full-run coverage as in §4 is confirmed after the pilot has shown cost and agreement.  
**Models:** tier-matched to the primary run — Phase 1 `claude-haiku-5-5` (primary `gpt-5.6-luna`, smallest tier), Phases 2–3 `claude-sonnet-5-5` (primary `gpt-5.6-terra`, mid tier), effort `medium` like the primary `reasoning.effort`.  
**Addresses review points:** L6 (single-model dependence / correlated errors), supports L1 (validity) and L5 (faithfulness triage); does **not** replace L1  
**Tools:** `pipeline/claude_second_coder.py`, `pipeline/evaluate_cross_model_agreement.py`, `pipeline/cross_model_selftest.py`

## 1. Why a second model, and what it can and cannot show

The pipeline uses one model family for Phase 1, Phase 2 and Phase 3. A second, independent model family re-codes the *identical* requests. This yields four legitimate gains:

1. **Model-choice robustness (E1, E6):** do screening decisions, routes and the Phase-4 aggregates change when another model family codes the same evidence?
2. **Recall safety net (E4):** records on which the two models disagree about exclusion or routing are routed to human triage. Exclusions are the costliest errors of an SLR, and disagreement is a cheap, high-yield signal for them.
3. **Error structure (E3):** on the human reference sample (L1), how often are both models wrong *together*? This is what determines how much model agreement can be trusted.
4. **Precision at scale (E5):** machine labels on all records plus human labels on the L1 probability sample give design-based population estimates with valid confidence intervals (difference estimator, the stratified form of prediction-powered inference).

What it **cannot** show:

- **Agreement between two LLMs is not validity and not inter-rater reliability.** LLM errors are correlated across providers (Kim et al., ICML 2025). Two models can agree on the same wrong answer, and both see the same evidence packet, so a retrieval omission is invisible to both.
- A κ between GPT and Claude must be labelled *inter-model agreement* or *cross-model reliability*. It must never be reported as human inter-rater reliability. The analogous rule in `Human_Validation_Protocol_v2.md` §6 applies.
- Claude cannot replace a human reviewer in this design. A replacement claim would require the Alternative Annotator Test with at least three human annotators (Calderon, Reichart & Dror, ACL 2025). With the planned two humans, the test is reported descriptively only.

## 2. Terminology: second coder versus LLM-as-a-judge

| Mode | Claude sees | Output | Use in CTIpedia |
|---|---|---|---|
| **Independent second coder** (implemented) | the same system prompt, user prompt, evidence packet and schema as the primary model; **never** the primary output | a full, independent coding | κ/α/AC1 between models, disagreement triage, model sensitivity |
| **LLM-as-a-judge** (optional extension) | primary instance + its evidence | verdict, e.g. *supported / partially supported / unsupported* | faithfulness pre-screen (L5), validated against the human `evidence_support` labels before use |

A judge produces no independent rating, so it gives no κ. Judges are also vulnerable to anchoring on the shown answer, to position and verbosity effects (Zheng et al., NeurIPS 2023), and to self-preference when judging their own model family (Panickssery et al., NeurIPS 2024). Judge verdicts are therefore used only for triage. The scale of their own errors is estimated against human faithfulness labels.

## 3. Design rules

1. **Verbatim instrument.** Claude receives the primary request byte-identically. The only change is that JSON-schema keywords unsupported by Anthropic structured outputs (e.g. `maxItems`, `minimum`) are removed. These removals are logged per request (`export_audit.jsonl`), and the pipeline's own validators still enforce them on import.
   - **Nullable enums.** A field typed `["string", "null"]` with an enum is sent in the equivalent `anyOf` form. The API refuses the type list together with an enum ("Enum value 'EX1' does not match declared type"; A/B run 09.11.2026, Phase 1).
   - **Grammar size.** The grammar compiled from a schema has unpublished size limits, and the Phase-3 schemas exceed them. In the A/B run of 09.11.2026 the RQ1 schema (16 enum arrays, 257 enum values) was refused with "The compiled grammar is too large". It was refused again when all allowed values had been moved into the field descriptions, so the structure itself is too large.
     - Above 4 enum arrays or 150 enum values, the schema is therefore sent in the prompt (prompt-JSON fallback, `prompt_json_fallback_requests` in `export_manifest.json`).
     - The answer is checked on import against the unchanged schema of the primary run.
     - A fenced block or a sentence around the one JSON object is accepted and counted (`json_extracted_from_text` in the conversion report).
     - Phase 1 and Phase 2 keep the full grammar; RQ1–RQ3 use the prompt-JSON fallback.
     - Difference to the primary run: the output-format instruction and the schema are appended to the user message instead of being enforced by a grammar.
     - `CTIPEDIA_XMODEL_STRUCTURED=relaxed` (allowed values in the descriptions) and `on` (full grammar) remain available as explicit modes.
   - **A stage without a single usable answer stays open.** No converted file is written, and the run stops with the first API error.
2. **Stage-conditional, not a parallel pipeline.** For each stage, Claude codes the same inputs the primary model saw, e.g. Phase-2 packets built from the primary Phase-1 routing. Differences therefore measure the stage-specific model effect and do not compound across stages.
3. **Blinding.** Claude never sees primary outputs. Human L1 reviewers never see either model's labels or the disagreement status before their independent coding is frozen.
4. **Freeze before looking.** Model IDs (`claude-haiku-5-5` for Phase 1, `claude-sonnet-5-5` for Phases 2–3; current Claude IDs are pinned snapshots), effort, `max_tokens` rule, prompts (hash-identical to the primary run), decision rules and analysis code are fixed before any agreement statistic is inspected. Prompts must not be tuned to raise agreement: that would optimise agreement, not validity.
5. **Pre-specified production rule.** The combined rule (§5) is decided before the L1 adjudicated results are opened. L1 then evaluates the pipeline as actually run, i.e. GPT + Claude + human triage, rather than GPT alone.
6. **Provenance.** Configured and returned model IDs, token usage, request hashes and conversion/quarantine reports are retained, in line with the 2025 Cochrane/Campbell/JBI/CEE position statement on AI in evidence synthesis and its RAISE recommendations.
7. **Same evidence limits (rc6).** The import re-builds the packets with the primary run's limits, read from `<run>\_orchestrator\evidence_policy.json` (before rc6 the script used older, smaller limits, so atom citations outside them were lost on import). Phase 2 is compared on round 1, the request both models answer; round 2 (all remaining atoms for records that stay) is not re-coded, so agreement on Phase 2 refers to the sampled round-1 packet. Phase 3 packets contain all released atoms for both models.

## 4. Coverage

| Stage | Claude coverage | Reason |
|---|---|---|
| Phase 1 (TKA) | **100 %** of records sent to the primary model | exclusions are rare and decisive; κ for rare classes is imprecise unless coverage is complete (see table below); cost is low |
| Phase 2 (full-text gate) | **100 %** of Phase-2 records | the same reasoning; EX2/EX8 and route decisions determine the analytic corpus |
| Phase 3 RQ1–RQ3 | (a) every record in the L1 instance validation sample, and (b) a stratified random sample of routed records (≥ 20 % and ≥ 150 records per RQ, seed fixed) | instance-level agreement and aggregate sensitivity; full duplication is expensive |

Precision of κ depends strongly on prevalence. In a simulation with two coders who are each 95 % accurate and err independently, the 95 % interval half-widths were:

| prevalence of the positive class | n = 200 | n = 400 | n = 800 | n = 1600 | n = 6500 |
|---|---|---|---|---|---|
| 0.50 (κ ≈ 0.81) | ±0.080 | ±0.057 | ±0.040 | ±0.028 | ±0.015 |
| 0.80 (κ ≈ 0.73) | ±0.115 | ±0.078 | ±0.056 | ±0.040 | ±0.019 |
| 0.95 (κ ≈ 0.44) | ±0.215 | ±0.149 | ±0.107 | ±0.074 | ±0.036 |

The same per-coder accuracy produces κ between 0.81 and 0.44 depending only on prevalence (the κ paradox). κ is therefore always reported together with percent agreement, Gwet's AC1, PABAK and the prevalence and bias indices, and is never compared across tasks with different prevalence.

## 5. Pre-specified decision rules (proposal)

- **Phase 1:** a record is hard-excluded (EX1) only if **both** models exclude it. Otherwise it proceeds to Phase 2. This union rule costs a few extra full-text assessments and protects recall.
- **Phase 2:** records where the models disagree on `analytic_keep`, the exclusion code or any A1/A2/B route go to a human triage queue (`cross_model_phase2_human_triage.xlsx`). The human decision is final and is recorded with a reason.
- **Phase 3:** disagreements on critical fields (RQ1 explicitness/provenance, RQ2 pathway/feedback/learning loop, RQ3 evidence level) and zero-versus-non-zero instance counts are flagged in the existing review gates. They are not auto-resolved.
- Records outside the L1 sample may be triaged as part of production review. Records inside the L1 sample are triaged only after the independent human coding has been frozen.

## 6. Statistics

**E1 inter-model agreement** (`evaluate_cross_model_agreement.py`): percent agreement, Cohen's κ, nominal Krippendorff's α, Gwet's AC1 (category set fixed per field), PABAK, prevalence index and bias index. All come with 95 % percentile bootstrap intervals that resample records. For multi-label code sets, per-label binary agreement is reported with macro averages. Phase-3 instances are aligned per record by maximum-weight matching on evidence-atom overlap (text similarity as a fallback), reported as an instance-match F1.

**E2 validity** against the adjudicated L1 reference, per model: precision, recall, specificity, NPV and F1 with Wilson intervals. Paired correctness is compared with an exact McNemar test.

**E3 correlated errors:** the both-wrong count compared with its independence expectation, P(secondary wrong | primary wrong), and the error rate among model-agreement cases. The weighted version uses inverse sampling fractions with Kish's effective n for the interval.

**E4 decision rules:** keep-if-either-keeps, keep-only-if-both-keep, and disagreements-to-human. For each, report performance against the reference and the human triage share.

**E5 model-assisted estimation** for population proportions, e.g. the share of Phase-2 records that are truly ANALYTIC_KEEP:

θ̂ = (1/N) Σ_h [ Σ_{i∈U_h} f_i + N_h · mean_{i∈s_h}(y_i − f_i) ],  Var = (1/N²) Σ_h N_h² (1 − n_h/N_h) s²_{d,h} / n_h

This estimator is unbiased for any model bias because the L1 sample is a stratified probability sample. It is reported next to the model-only and sample-only estimates. A stratum without human labels is flagged, because its bias cannot be corrected.

**E6 aggregate sensitivity:** for every concept label, the record-level share under each model and their difference with a bootstrap interval. These are the inputs of the RQ1–RQ3 matrices.

**E7 Alternative Annotator Test:** winning rate ω and advantage probability ρ, with ε = 0.2 for expert annotators and Benjamini–Yekutieli correction. A pass is claimed only with ≥ 3 independent human annotators.

## 7. Execution recipe (after the primary export step of each stage)

```powershell
# 1) export the identical requests (no API call)
python .\pipeline\claude_second_coder.py export --stage phase2 `
  --openai-batch-jsonl .\results\fullrun_ex569\05_phase2_gate_export\phase2_openai_batch.jsonl `
  --output-dir .\results\fullrun_ex569\xmodel_claude\phase2 --effort medium   # model: stage default (phase2 -> claude-sonnet-5-5)
python .\pipeline\claude_second_coder.py submit --output-dir .\results\fullrun_ex569\xmodel_claude\phase2 --dry-run

# 2) submit and download (requires ANTHROPIC_API_KEY)
python .\pipeline\claude_second_coder.py submit   --output-dir .\results\fullrun_ex569\xmodel_claude\phase2
python .\pipeline\claude_second_coder.py download --output-dir .\results\fullrun_ex569\xmodel_claude\phase2 --wait
python .\pipeline\claude_second_coder.py convert  --output-dir .\results\fullrun_ex569\xmodel_claude\phase2

# 3) import with the unchanged phase script into a SEPARATE directory
python .\pipeline\phase2_fulltext_gate_v2_budgeted.py <same input arguments as step 14_phase2_import> `
  --output-dir .\results\fullrun_ex569\xmodel_claude\phase2\imported --mode import-responses `
  --responses-jsonl .\results\fullrun_ex569\xmodel_claude\phase2\secondary_responses_openai_compatible.jsonl `
  --model claude-sonnet-5-5

# 4) compare unreviewed masters; add --gold-xlsx/--manifest/--phase1-jsonl/--phase2-jsonl once L1 is adjudicated
python .\pipeline\evaluate_cross_model_agreement.py --stage phase2 `
  --primary-jsonl   .\results\fullrun_ex569\06_phase2_gate_imported\phase2_fulltext_master.jsonl `
  --secondary-jsonl .\results\fullrun_ex569\xmodel_claude\phase2\imported\phase2_fulltext_master.jsonl `
  --output-dir      .\results\fullrun_ex569\xmodel_claude\phase2\agreement
```

Phase 1 uses `phase1_openai_batch.jsonl` and the step-04 import arguments, including `--request-jsonl` pointing to the primary request file; the custom IDs are preserved. Phase 3 uses `phase3_rq{1,2,3}_openai_batch.jsonl` with `--ids-file` for the sampled records, the step-21 import arguments, and `--stage phase3_rq1|rq2|rq3`.

## 8. Reporting text (draft for the methods section)

> To assess the dependence of AI-assisted decisions on a single model family, all Phase-1 and Phase-2 requests, and a stratified sample of Phase-3 requests, were re-coded independently by a second model family (Anthropic Claude: claude-haiku-5-5 for Phase 1 and claude-sonnet-5-5 for Phases 2 and 3, matching the size tiers of the primary models; effort medium; run date …) using byte-identical prompts, evidence packets and output schemas. The second coder never saw the primary output. We report inter-model agreement (percent agreement, Cohen's κ, Krippendorff's α, Gwet's AC1, with record-level bootstrap intervals) as a robustness indicator, not as inter-rater reliability. Records with conflicting exclusion or routing decisions were resolved by a human reviewer under a pre-specified rule. Validity of each model and of the combined rule was estimated against the adjudicated two-reviewer reference sample, including the rate of errors shared by both models.

## 9. Threats and constraints

- **Correlated errors and shared inputs:** high inter-model agreement is compatible with shared mistakes. E3 must be reported whenever E1 is reported.
- **Prompt–model fit:** prompts were developed with the primary model. Lower agreement may partly reflect prompt transfer rather than coding difficulty. This is reported, not tuned away.
- **Pretraining overlap:** both models know canonical CTI definitions (Gartner, NIST). Agreement on "textbook" definitions is therefore expected and weak evidence.
- **Licensing and data protection:** sending full-text evidence packets to a second provider requires the same TDM/licence check as for the primary provider (review L8). Provider data-retention terms must be checked before submission.
- **Cost (order of magnitude, Batch API at 50 % discount, prices checked 2026-10-16, https://platform.claude.com/docs/en/about-claude/pricing):** Phase 1 for all 7,946 records is about 46 M input tokens. With Haiku 5.5 (USD 0.05 / 0.25 per M tokens in batch; prompts above 100,000 tokens pay USD 0.25 / 1.25) that is about USD 2–3 input plus USD 2–4 output, instead of roughly USD 170–250 with Opus 5.5. Phases 2–3 with Sonnet 5.5 cost half of the Opus figures (Phase 2 for all records: low hundreds of USD; full Phase-3 duplication still several hundred USD, hence the sample). The 24-paper pilot costs a few USD. Claude 4.7+ tokenizers produce about 30 % more tokens for the same text; `convert` reports the actual per-request cost.

## References

- Angelopoulos, A. N., Bates, S., Fannjiang, C., Jordan, M. I., & Zrnic, T. (2023). Prediction-powered inference. *Science*.
- Bavaresco, A., et al. (2025). LLMs instead of Human Judges? A Large Scale Empirical Study across 20 NLP Evaluation Tasks. *ACL 2025 (short)*.
- Calderon, N., Reichart, R., & Dror, R. (2025). The Alternative Annotator Test for LLM-as-a-Judge: How to Statistically Justify Replacing Human Annotators with LLMs. *ACL 2025*.
- Egami, N., Hinck, M., Stewart, B., & Wei, H. (2023). Using Imperfect Surrogates for Downstream Inference: Design-based Supervised Learning for Social Science Applications of LLMs. *NeurIPS 2023*.
- Flemyng, E., et al. (2025). Position statement on artificial intelligence (AI) use in evidence synthesis across Cochrane, the Campbell Collaboration, JBI and the Collaboration for Environmental Evidence. *JBI Evidence Synthesis* 23(11).
- Gligorić, K., Zrnic, T., Lee, C., Candès, E., & Jurafsky, D. (2025). Can Unconfident LLM Annotations Be Used for Confident Conclusions? arXiv:2408.15204.
- Kim, E., Garg, A., Peng, K., & Garg, N. (2025). Correlated Errors in Large Language Models. arXiv:2506.07962.
- Panickssery, A., Bowman, S., & Feng, S. (2024). LLM Evaluators Recognize and Favor Their Own Generations. *NeurIPS 2024*.
- Zheng, L., et al. (2023). Judging LLM-as-a-Judge with MT-Bench and Chatbot Arena. *NeurIPS 2023 Datasets & Benchmarks*.
