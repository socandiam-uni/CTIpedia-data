#requires -Version 5.1
<#
CTIpedia 30-record EX569 smoke-test One-Click Pipeline
Phase 0 identity/adjudication -> Phase 1 -> Phase 2 local -> Colab semantic interruption -> Phase 2 local -> Phase 3 -> Phase 4

Normal use:
  1. Edit only the CONFIG block below.
     For every manual Excel/checkpoint, follow protocol/Human_Action_Manual_v4.md
     plus the automatically generated companion *_GUIDE.md next to the XLSX.
  2. Double-click RUN_CTIpedia_30_ONECLICK_EX569.cmd.
  3. Review Excel sheets when opened. Edit exceptions, save and close.
  4. At the Colab checkpoint open notebooks/CTIpedia_Semantic_Retrieval_Colab.ipynb in Colab,
     upload the generated handoff files from results/<run_name>/_colab_handoff/UPLOAD_TO_COLAB,
     then extract the returned ZIP into RETURN_FROM_COLAB and resume the launcher.

The script is resumable. Completed steps are stored under <RUN>\_orchestrator\steps.
#>

param(
  [switch]$ResetState,
  [switch]$BuildReviewOnly,
  [switch]$SkipEnvironmentCheck
)

# =============================================================================
# CONFIG - EDIT THIS BLOCK
# =============================================================================
Write-Host "PROBE 1: Script gestartet"
$ErrorActionPreference = "Stop"

$PIPE = $PSScriptRoot
$REPO_ROOT = Split-Path -Parent $PIPE
$RUN_NAME = if ($env:CTIPEDIA_RUN_NAME) { $env:CTIPEDIA_RUN_NAME } else { "testrun_ex569_30" }
$RESULTS_ROOT = if ($env:CTIPEDIA_RESULTS_ROOT) { $env:CTIPEDIA_RESULTS_ROOT } else { Join-Path $REPO_ROOT "results" }
$SETUP_ROOT = Join-Path $RESULTS_ROOT "_setup"
$RUN = Join-Path $RESULTS_ROOT $RUN_NAME
$COMPARE_BASELINE_JSONL = ""  # optional previous Phase-3/Phase-2 master for record-level old-vs-new comparison

# Phase 0 - canonical identity and input preparation
$RUN_PHASE0 = $true
$PHASE0_BIB = Join-Path $REPO_ROOT "protocol\Literature\updated_v1_sanitized.bib"
$PHASE0_LEGACY_MASTER = if ($env:CTIPEDIA_LEGACY_MASTER) { $env:CTIPEDIA_LEGACY_MASTER } else { Join-Path $SETUP_ROOT "FINAL_INPUT\phase1_master_pdf_gate_EX569_ONLY.jsonl" }  # L7 pilot: build_l7_pilot_inputs.py
$PHASE0_TODO_XLSX = if ($env:CTIPEDIA_TODO_XLSX) { $env:CTIPEDIA_TODO_XLSX } else { Join-Path $RESULTS_ROOT "_inputs\download_todo_12._06.xlsx" }
$PHASE0_MANUAL_PDF_MAP = if ($env:CTIPEDIA_MANUAL_PDF_MAP) { $env:CTIPEDIA_MANUAL_PDF_MAP } else { Join-Path $SETUP_ROOT "FINAL_INPUT\phase2_manual_pdf_map_EX569_ONLY.csv" }
$PHASE0_IDS = if ($env:CTIPEDIA_IDS_FILE) { $env:CTIPEDIA_IDS_FILE } else { Join-Path $SETUP_ROOT "FINAL_INPUT\IDs_TEST_30.txt" }  # smoke/pilot subset
$PHASE0_IDENTITY_REVIEW_XLSX = ""       # optional reviewed Phase-0 identity workbook
$PHASE0_ADJUDICATION_REVIEW_XLSX = ""   # optional reviewed Phase-0 adjudication workbook
$PHASE0_CHECK_PDF_EXISTS = $true

# Phase 1 mode. With RUN_PHASE0=true the three handoff paths below are assigned
# automatically from <RUN>\00_phase0_identity.
$USE_EXISTING_PHASE1_MASTER = $false
$PHASE1_EXISTING_MASTER = ""
$PHASE1_INPUT = ""

# Selected corpus / PDFs
$IDS        = ""
$MANUAL_MAP = ""
$PDFDIR     = if ($env:CTIPEDIA_PDF_DIR) { $env:CTIPEDIA_PDF_DIR } else { Join-Path $REPO_ROOT "data\pdfs" }
$EXPECTED_INPUT_COUNT = 0

# Reviewer. [A] at a review gate fills open rows with the automatic recommendation,
# marked AUTO_ACCEPTED (not as this person's review), and never fills rows that need
# a human decision (except in the L2 replay). Enter = [S] strict.
$STABILITY_REPLAY_MODE = ($env:CTIPEDIA_STABILITY_REPLAY -eq "1")  # only for L2 repeated-run diagnostic; never for human gold/full review
$REVIEWER_NAME = if ($STABILITY_REPLAY_MODE) { "L2_STABILITY_AUTO" } else { "Mathis Mueller" }
$AUTO_OPEN_REVIEW_FILES = -not $STABILITY_REPLAY_MODE
$ACCEPT_AUTO_FOR_PENDING_BY_DEFAULT = $false
$UPDATE_LIVE_REVIEW_WORKBOOK_AFTER_EACH_GATE = $false  # full bundle only at final; avoids multi-minute review-resume stalls

# Python / installation
$PYTHON = "python"
$INSTALL_DEPENDENCIES = $true

# Models - edit here
$MODEL_PHASE1 = "gpt-5.6-luna"
$MODEL_PHASE2 = "gpt-5.6-terra"
$MODEL_PHASE3_RQ1 = "gpt-5.6-terra"
$MODEL_PHASE3_RQ2 = "gpt-5.6-terra"
$MODEL_PHASE3_RQ3 = "gpt-5.6-terra"
$SERVICE_TIER = "auto"
$REASONING_EFFORT = "medium"
$RUNTIME_PROFILE = Join-Path $PIPE "API_RUNTIME_PROFILE_v4.json"
$HUMAN_ACTION_MANUAL = Join-Path $REPO_ROOT "protocol\Human_Action_Manual_v4.md"
$env:CTIPEDIA_REASONING_EFFORT = $REASONING_EFFORT
$RUNTIME_PROFILE_CONTENT = if (Test-Path $RUNTIME_PROFILE) { Get-Content $RUNTIME_PROFILE -Raw } else { "MISSING" }

# Colab semantic models
$EMBEDDING_MODEL = "BAAI/bge-m3"
$RERANKER_MODEL = "cross-encoder/ms-marco-MiniLM-L-12-v2"
$SEMANTIC_RAW_TOP_K = 80
$SEMANTIC_RERANK_TOP_K = 12
$SEMANTIC_MAX_CANDIDATES = 120
$SEMANTIC_ENCODE_BATCH_SIZE = 16
$SEMANTIC_RERANK_BATCH_SIZE = 8

# Batch orchestration
$BATCH_MAX_EST_TOKENS = 350000
$BATCH_POLL_SECONDS = 300
$BATCH_MAX_POLL_HOURS = 25
$BATCH_MAX_RETRY_ROUNDS = 3

# Phase 2 extraction
$MAX_PAGES_TO_SCAN = 80
$STANDARD_PAPER_MAX_PAGES = 80
$MIN_PAGE_COVERAGE = 0.95

# Independent validation package (does not block the technical run)
$GENERATE_VALIDATION_SAMPLE = $true
$VALIDATION_SAMPLE_SIZE = 45
$VALIDATION_MAX_INSTANCES_PER_TRACK = 60
$VALIDATION_SEED = 20260723
$VALIDATION_REVIEWER_A_COMPLETED = ""  # optional completed copy of validation_reviewer_A.xlsx
$VALIDATION_REVIEWER_B_COMPLETED = ""  # optional completed copy of validation_reviewer_B.xlsx
$VALIDATION_GOLD_WORKBOOK = ""          # optional adjudicated workbook for auto-vs-gold metrics

# Deterministic formal metadata gate
$YEAR_CUTOFF = 2025
$YEAR_OVERRIDES = ""  # optional CSV/JSON/JSONL produced from year_manual_review_overrides.csv

# Step 00b: fill MISSING abstracts from bibliographic APIs before Phase 1. Existing abstracts
# are never changed; every filled record carries its source (abstract_enrichment). Free
# sources (Semantic Scholar, OpenAlex, Crossref) are always used; Springer, IEEE and Elsevier
# only when SPRINGER_API_KEY / IEEE_API_KEY / ELSEVIER_API_KEY are set. Scopus works only from
# the university network/VPN or with ELSEVIER_INSTTOKEN. Answers are cached across runs.
$ENRICH_ABSTRACTS = $true
$ABSTRACT_CACHE = Join-Path $RESULTS_ROOT "_abstract_cache"

# A completed step is reusable only when this scientific/runtime configuration
# and all recorded input/review hashes are unchanged.
Write-Host "PROBE 2: Konfiguration geladen"
$CONFIG_FINGERPRINT_MATERIAL = [ordered]@{
  package="ctipedia_pipeline_v4_0_prefreeze"; run_name=$RUN_NAME; run_phase0=$RUN_PHASE0;
  model_phase1=$MODEL_PHASE1; model_phase2=$MODEL_PHASE2; model_rq1=$MODEL_PHASE3_RQ1;
  model_rq2=$MODEL_PHASE3_RQ2; model_rq3=$MODEL_PHASE3_RQ3; service_tier=$SERVICE_TIER;
  reasoning_effort=$REASONING_EFFORT; stability_replay_mode=$STABILITY_REPLAY_MODE;
  runtime_profile=$RUNTIME_PROFILE_CONTENT;
  embedding_model=$EMBEDDING_MODEL; reranker_model=$RERANKER_MODEL;
  semantic_raw_top_k=$SEMANTIC_RAW_TOP_K; semantic_rerank_top_k=$SEMANTIC_RERANK_TOP_K;
  semantic_max_candidates=$SEMANTIC_MAX_CANDIDATES; max_pages_to_scan=$MAX_PAGES_TO_SCAN;
  standard_paper_max_pages=$STANDARD_PAPER_MAX_PAGES; min_page_coverage=$MIN_PAGE_COVERAGE;
  generate_validation_sample=$GENERATE_VALIDATION_SAMPLE; validation_sample_size=$VALIDATION_SAMPLE_SIZE;
  validation_max_instances=$VALIDATION_MAX_INSTANCES_PER_TRACK; validation_seed=$VALIDATION_SEED;
  year_cutoff=$YEAR_CUTOFF; year_overrides=$YEAR_OVERRIDES; enrich_abstracts=$ENRICH_ABSTRACTS
} | ConvertTo-Json -Compress -Depth 20
Write-Host "PROBE 2A: JSON-Konvertierung fertig"
$shaObject = [Security.Cryptography.SHA256]::Create()
Write-Host "PROBE 2B: SHA-Berechnung beginnt"
try { $PIPELINE_CONFIG_FINGERPRINT = ([BitConverter]::ToString($shaObject.ComputeHash([Text.Encoding]::UTF8.GetBytes($CONFIG_FINGERPRINT_MATERIAL)))).Replace("-","").ToLowerInvariant() }
finally { $shaObject.Dispose() }

# Code and configuration that decide results: pipeline scripts (prompts and rules),
# term_lists.json, retrieval config, API runtime profile and codebook. A step that
# was completed with other files is not reused silently: the run stops (Test-StepDone).
$ALLOW_RESUME_WITH_CHANGED_CODE = $false  # true = reuse such steps knowingly; each reuse is logged as a warning
Write-Host "PROBE 3: Konfigurations-Hash fertig"
$CODE_FINGERPRINT_FILES = @(Get-ChildItem -Path $PIPE -Filter "*.py" -File | Where-Object { $_.Name -notmatch "selftest|smoketest" })
foreach ($extra in @((Join-Path $PIPE "term_lists.json"),(Join-Path $PIPE "semantic_retrieval_config_v4.json"),(Join-Path $PIPE "API_RUNTIME_PROFILE_v4.json"),(Join-Path $REPO_ROOT "protocol\CTIpedia_Codebook_v4_0.json"),(Join-Path $REPO_ROOT "protocol\RQ1_level_projection_rules_v4.json"))) {
  if (Test-Path $extra) { $CODE_FINGERPRINT_FILES += Get-Item $extra }
}
Write-Host "PROBE 4: Berechne Datei-Hashes"
$CODE_MANIFEST_LINES = @($CODE_FINGERPRINT_FILES | Sort-Object Name | ForEach-Object { "{0}  {1}" -f (Get-FileHash -Algorithm SHA256 -Path $_.FullName).Hash.ToLowerInvariant(), $_.Name })
$shaObject = [Security.Cryptography.SHA256]::Create()
try { $PIPELINE_CODE_FINGERPRINT = ([BitConverter]::ToString($shaObject.ComputeHash([Text.Encoding]::UTF8.GetBytes(($CODE_MANIFEST_LINES -join "`n"))))).Replace("-","").ToLowerInvariant() }
finally { $shaObject.Dispose() }

# =============================================================================
Write-Host "PROBE 5: Initialisierung erfolgreich"
Write-Host "RUN: $RUN"
Write-Host "RESULTS_ROOT: $RESULTS_ROOT"
Write-Host "CODE_HASH: $PIPELINE_CODE_FINGERPRINT"
