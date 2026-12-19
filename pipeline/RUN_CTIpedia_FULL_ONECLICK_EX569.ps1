#requires -Version 5.1
<#
CTIpedia FULL EX569 One-Click Pipeline
Phase 0 identity/adjudication -> Phase 1 -> Phase 2 local -> Colab semantic interruption -> Phase 2 local -> Phase 3 -> Phase 4

GROBID citation layer (branch feature/grobid-architecture, protocol/GROBID_Citation_Layer_v2.md):
GROBID 0.9.1 turns each PDF into TEI once (00c/07b, local Docker service or Colab handoff);
records still without a usable abstract after the API step 00b get the abstract of their
document before Phase 1 (00d, checkpoint 00e). Chunks, atoms and prompts are those of main
(classic extractor); step 08 adds the parsed reference list and places the citation callouts
of the TEI on the chunk text, so evidence atoms carry the cited references and RQ1 resolves the
origin of cited definitions from them (M5). Results go to results/<run_name>_grobid.
CTIPEDIA_GROBID_STAGE_MODE=off runs main without GROBID (results/<run_name>_grobid_off).

Normal use:
  1. Edit only the CONFIG block below.
     For every manual Excel/checkpoint, follow protocol/Human_Action_Manual_v4.md
     plus the automatically generated companion *_GUIDE.md next to the XLSX.
  2. Double-click RUN_CTIpedia_FULL_ONECLICK_EX569.cmd.
  3. Review Excel sheets when opened. Edit exceptions, save and close.
  4. At the Colab checkpoint open notebooks/CTIpedia_Semantic_Retrieval_Colab.ipynb in Colab,
     upload the generated handoff files from results/<run_name>/_colab_handoff/UPLOAD_TO_COLAB,
     then extract the returned ZIP into RETURN_FROM_COLAB and resume the launcher.

The script is resumable. Completed steps are stored under <RUN>\_orchestrator\steps.
#>

param(
  [switch]$ResetState,
  [switch]$BuildReviewOnly,
  [switch]$SkipEnvironmentCheck,
  # Set by the runner itself, never by hand: runs one snowball wave (Phase 1 -> full texts -> Phase 2)
  # as a child run in <RUN>\16s_snowballing\wave_<k>\run (rc4).
  [string]$SnowballWaveDir = ""
)

# =============================================================================
# CONFIG - EDIT THIS BLOCK
# =============================================================================
$ErrorActionPreference = "Stop"
# 21.11.2026 (full run, host): Python children read and write UTF-8 however the runner was started (START set it only
# in its self-test block; a restart without self-tests stopped the batch split on a raw-character record ID).
$env:PYTHONUTF8 = "1"; $env:PYTHONIOENCODING = "utf-8"
if ($PSVersionTable.PSVersion.Major -lt 7) {
  Write-Warning ("Windows PowerShell " + $PSVersionTable.PSVersion + " is not tested for this pipeline. Use PowerShell 7 (pwsh): " +
    "winget install --id Microsoft.PowerShell --source winget, then start the .cmd launcher again or run pwsh -File <runner>.")
}

$PIPE = $PSScriptRoot
$REPO_ROOT = Split-Path -Parent $PIPE
# GROBID architecture mode (see the GROBID block below): auto | service | colab | off.
# The run folder gets the suffix _grobid (_grobid_off for off), so the same L7_env.ps1 can run
# on main and on this branch without mixing the two runs.
# rc7: a resume needs the settings of the first start. They are environment variables of the
# window (CTIPEDIA_RUN_NAME, CTIPEDIA_IDS_FILE, CTIPEDIA_SNOWBALL_ITERATIONS, ...); a launcher started
# again by double-click does not have them and began another run (default name, whole corpus,
# default snowballing). Every start of a main run records them in <results>\_LAST_RUN.json; a start
# without CTIPEDIA_RUN_NAME offers to continue that run with them.
$RUN_SETTING_VARS = @("CTIPEDIA_RUN_NAME","CTIPEDIA_IDS_FILE","CTIPEDIA_SNOWBALL_ITERATIONS","CTIPEDIA_SNOWBALL_MODE","CTIPEDIA_GROBID_STAGE_MODE","CTIPEDIA_RESULTS_ROOT",
  "CTIPEDIA_TODO_XLSX","CTIPEDIA_PDF_DIR","CTIPEDIA_LEGACY_MASTER","CTIPEDIA_MANUAL_PDF_MAP","CTIPEDIA_REASONING_EFFORT","CTIPEDIA_SNOWBALL_FULLTEXT_DIR","CTIPEDIA_MAILTO","CTIPEDIA_SNOWBALL_EXTERNAL",
  "CTIPEDIA_MODEL_PHASE1","CTIPEDIA_MODEL_PHASE2","CTIPEDIA_MODEL_PHASE3","CTIPEDIA_VALUE_CITATIONS","CTIPEDIA_YEAR_OVERRIDES")
$LAST_RUN_FILE = Join-Path $(if ($env:CTIPEDIA_RESULTS_ROOT) { $env:CTIPEDIA_RESULTS_ROOT } else { Join-Path $REPO_ROOT "results" }) "_LAST_RUN.json"
if (-not $SnowballWaveDir -and -not $env:CTIPEDIA_RUN_NAME -and (Test-Path $LAST_RUN_FILE)) {
  $lastRun = $null
  try { $lastRun = Get-Content $LAST_RUN_FILE -Raw | ConvertFrom-Json } catch { $lastRun = $null }
  if ($lastRun -and [string]$lastRun.runner -eq (Split-Path $PSCommandPath -Leaf) -and -not $lastRun.completed -and $lastRun.settings -and $lastRun.settings.CTIPEDIA_RUN_NAME) {
    Write-Host ("Letzter Lauf " + [string]$lastRun.run_name + " (erster Start " + [string]$lastRun.first_start_utc + ") ist nicht abgeschlossen.") -ForegroundColor Yellow
    foreach ($p in $lastRun.settings.PSObject.Properties) { Write-Host ("  " + $p.Name + " = " + [string]$p.Value) -ForegroundColor DarkYellow }
    $resumeAnswer = Read-Host "[F] diesen Lauf mit diesen Einstellungen fortsetzen, [N] neuer Lauf mit den Standardwerten (Default=F)"
    if ([string]::IsNullOrWhiteSpace($resumeAnswer) -or $resumeAnswer.Trim().ToUpperInvariant() -ne "N") {
      foreach ($p in $lastRun.settings.PSObject.Properties) { if ([string]$p.Value) { Set-Item -Path ("Env:" + $p.Name) -Value ([string]$p.Value) } }
    }
  }
}
$GROBID_STAGE_MODE = if ($env:CTIPEDIA_GROBID_STAGE_MODE) { $env:CTIPEDIA_GROBID_STAGE_MODE.Trim().ToLowerInvariant() } else { "auto" }
if ($GROBID_STAGE_MODE -notin @("auto","service","colab","off")) { throw "CTIPEDIA_GROBID_STAGE_MODE must be auto, service, colab or off (is: $GROBID_STAGE_MODE)" }
$env:CTIPEDIA_GROBID_STAGE_MODE = $GROBID_STAGE_MODE  # environment check and child processes see the same mode
$USE_GROBID = $GROBID_STAGE_MODE -ne "off"
$RUN_NAME_BASE = if ($env:CTIPEDIA_RUN_NAME) { $env:CTIPEDIA_RUN_NAME } else { "fullrun_ex569" }
$RUN_NAME_SUFFIX = if ($USE_GROBID) { "_grobid" } else { "_grobid_off" }
$RUN_NAME = if ($RUN_NAME_BASE.EndsWith($RUN_NAME_SUFFIX)) { $RUN_NAME_BASE } else { $RUN_NAME_BASE + $RUN_NAME_SUFFIX }
$RESULTS_ROOT = if ($env:CTIPEDIA_RESULTS_ROOT) { $env:CTIPEDIA_RESULTS_ROOT } else { Join-Path $REPO_ROOT "results" }
$SETUP_ROOT = Join-Path $RESULTS_ROOT "_setup"
$RUN = Join-Path $RESULTS_ROOT $RUN_NAME
$COMPARE_BASELINE_JSONL = ""  # optional previous Phase-3/Phase-2 master for record-level old-vs-new comparison

# Phase 0 - canonical identity and input preparation
$RUN_PHASE0 = $true
$PHASE0_BIB = Join-Path $REPO_ROOT "protocol\Literature\updated_v1_sanitized.bib"
$PHASE0_LEGACY_MASTER = if ($env:CTIPEDIA_LEGACY_MASTER) { $env:CTIPEDIA_LEGACY_MASTER } else { Join-Path $SETUP_ROOT "FINAL_INPUT\phase1_master_pdf_gate_EX569_ONLY.jsonl" }  # rc7: canonical master + ID list (pipeline\ab_test\ab_test_rc7.py setup) until FINAL_INPUT exists
$PHASE0_TODO_XLSX = if ($env:CTIPEDIA_TODO_XLSX) { $env:CTIPEDIA_TODO_XLSX } else { Join-Path $RESULTS_ROOT "_inputs\download_todo_12._06.xlsx" }
$PHASE0_MANUAL_PDF_MAP = if ($env:CTIPEDIA_MANUAL_PDF_MAP) { $env:CTIPEDIA_MANUAL_PDF_MAP } else { Join-Path $SETUP_ROOT "FINAL_INPUT\phase2_manual_pdf_map_EX569_ONLY.csv" }
$PHASE0_IDS = if ($env:CTIPEDIA_IDS_FILE) { $env:CTIPEDIA_IDS_FILE } else { "" }  # empty = FULL current BibTeX corpus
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
# a human decision. Enter = [S] strict.
$REVIEWER_NAME = "Mathis Mueller"
$AUTO_OPEN_REVIEW_FILES = $true
$ACCEPT_AUTO_FOR_PENDING_BY_DEFAULT = $false
$UPDATE_LIVE_REVIEW_WORKBOOK_AFTER_EACH_GATE = $false  # full bundle only at final; avoids multi-minute review-resume stalls

# Python / installation
$PYTHON = "python"
$env:PYTHONUNBUFFERED = "1"  # live progress in the window and the step logs (piped Python output is block-buffered otherwise)
$INSTALL_DEPENDENCIES = $true

# Models - edit here or set CTIPEDIA_MODEL_PHASE1 / CTIPEDIA_MODEL_PHASE2 / CTIPEDIA_MODEL_PHASE3 (RQ1-RQ3).
# rc7 (05.11.2026): GPT-6 generation, Batch price per 1M tokens in/out: gpt-6-luna 0.05/0.25, gpt-6.1-terra 0.50/2.50,
# gpt-5.6-terra 1/6. A/B test result 09.11.2026 (protocol/AB_Test_rc7_Models_2026-11-05.md, decision record
# protocol/Model_Decisions_S500_2026-11-09.md): Phase 1 gpt-6-luna (R5), Phase 3 gpt-6.1-terra (R3), Phase 2 stays on
# gpt-5.6-terra (R6 KEEP CURRENT). The S500 run checks gpt-6.1-terra for Phase 2 on 100 identical packets
# (START_S500_RUN.ps1, pre-registered rule); only that check may move Phase 2 to gpt-6.1-terra for the full corpus.
# v4.1 D42 (19.11.2026, protocol/Codebook_v4_1_freeze_2026-11-19.md): the check gave KEEP (route agreement 0.83 < 0.85);
# the author adopts gpt-6.1-terra as a documented deviation: no false exclusion against 5 of gpt-5.6-terra in the 100 packets.
$MODEL_PHASE1 = if ($env:CTIPEDIA_MODEL_PHASE1) { $env:CTIPEDIA_MODEL_PHASE1 } else { "gpt-6-luna" }
$MODEL_PHASE2 = if ($env:CTIPEDIA_MODEL_PHASE2) { $env:CTIPEDIA_MODEL_PHASE2 } else { "gpt-6.1-terra" }
$MODEL_PHASE3_RQ1 = if ($env:CTIPEDIA_MODEL_PHASE3) { $env:CTIPEDIA_MODEL_PHASE3 } else { "gpt-6.1-terra" }
$MODEL_PHASE3_RQ2 = $MODEL_PHASE3_RQ1
$MODEL_PHASE3_RQ3 = $MODEL_PHASE3_RQ1
# rc7 D33 (value_atoms for the other RQ2/RQ3 list values): on by default; CTIPEDIA_VALUE_CITATIONS=0 turns it off
# (decision R2 of the A/B test, protocol/AB_Test_rc7_Models_2026-11-05.md). D30/D31 stay on.
$PHASE3_VALUE_CITATIONS = ($env:CTIPEDIA_VALUE_CITATIONS -ne "0")
$RQ23_VARIANT_ARGS = if ($PHASE3_VALUE_CITATIONS) { @() } else { @("--no-value-citations") }
$SERVICE_TIER = "auto"
$REASONING_EFFORT = "medium"
$RUNTIME_PROFILE = Join-Path $PIPE "API_RUNTIME_PROFILE_v4.json"
$HUMAN_ACTION_MANUAL = Join-Path $REPO_ROOT "protocol\Human_Action_Manual_v4.md"
$env:CTIPEDIA_REASONING_EFFORT = $REASONING_EFFORT
# Read as plain text. Get-Content attaches PSPath/PSDrive/PSProvider notes to the string, and
# Windows PowerShell 5.1 writes them into the fingerprint JSON below (-Depth 20 never finished:
# the runner hung before 00 PREFLIGHT). PowerShell 7 ignores them; the fingerprint is unchanged.
$RUNTIME_PROFILE_CONTENT = if (Test-Path $RUNTIME_PROFILE) { [IO.File]::ReadAllText($RUNTIME_PROFILE) } else { "MISSING" }

# Colab semantic models
$EMBEDDING_MODEL = "BAAI/bge-m3"
$RERANKER_MODEL = "cross-encoder/ms-marco-MiniLM-L-12-v2"
$SEMANTIC_RAW_TOP_K = 80
$SEMANTIC_RERANK_TOP_K = 12
$SEMANTIC_MAX_CANDIDATES = 120
$SEMANTIC_ENCODE_BATCH_SIZE = 64    # bge-m3 batch on the Colab GPU (before 2026-10-26: 16)
$SEMANTIC_RERANK_BATCH_SIZE = 128   # cross-encoder batch (before: 8)
$SEMANTIC_RERANK_CALLS = "per_record"  # one cross-encoder call per paper; "per_family" = one call per query family (before)

# Batch orchestration
$BATCH_MAX_EST_TOKENS = 350000
$BATCH_POLL_SECONDS = if ($env:CTIPEDIA_BATCH_POLL_SECONDS) { [int]$env:CTIPEDIA_BATCH_POLL_SECONDS } else { 60 }  # status check of the batches in flight; was 300 (a finished batch waited up to 5 min)
$BATCH_MAX_POLL_HOURS = 25
$BATCH_MAX_RETRY_ROUNDS = 3
# rc4 (G6): Batch parts in flight at the same time per batch (1 = one after the other, as before rc4) and an
# optional cap on their estimated input tokens (0 = none; set it to the organisation's enqueued-token limit
# for the model, see the Limits page of the OpenAI dashboard). 16.11.2026: 3 -> 6 (S500: an RQ track had ~23
# parts, so 3 at a time meant ~8 rounds of Batch turnaround); RQ1-RQ3 run side by side and share the cap
# (split evenly). A part the API refuses for the queue limit waits and is sent again, the concurrency adapts.
$BATCH_MAX_CONCURRENT_PARTS = 6
# 21.11.2026: START sets it with $BATCH_PARTS_PARALLEL; a value that is not a positive whole number is ignored
if ($env:CTIPEDIA_BATCH_MAX_CONCURRENT_PARTS -match '^\s*[1-9][0-9]*\s*$') { $BATCH_MAX_CONCURRENT_PARTS = [int]$env:CTIPEDIA_BATCH_MAX_CONCURRENT_PARTS }
elseif ($env:CTIPEDIA_BATCH_MAX_CONCURRENT_PARTS) { Write-Warning ("BATCH_PARTS_PARALLEL='" + $env:CTIPEDIA_BATCH_MAX_CONCURRENT_PARTS + "' is not a positive whole number; 6 batch parts at a time.") }
# rc5: a batch step that runs again (after a repair invalidated it) sends only requests that changed or were
# ordered for rework; identical requests reuse their earlier successful response (reuse report per step).
$BATCH_REUSE_IDENTICAL_REQUESTS = $true
# rc5 automatic rework (Nacharbeit): REEXTRACT at a review gate repeats the producing step for these records
# (review_rerun_params), invalidates what depends on it and restarts the runner; at most this many attempts
# per record and gate, then a person decides (pipeline_repair.py).
$REPAIR_MAX_ATTEMPTS = 2
$BATCH_MAX_INFLIGHT_EST_TOKENS = 0

# Phase 2 extraction
$MAX_PAGES_TO_SCAN = 80
$STANDARD_PAPER_MAX_PAGES = 80
$MIN_PAGE_COVERAGE = 0.95
# Phase-2 gate packet (export and import must use the same values). rc4: quotas raised (pilot: 1,170 of
# 2,390 atoms reached the packets) and the packet takes a group's atoms by relevance, spread over the pages.
$PHASE2_MAX_OUTPUT_TOKENS = 4500
$PHASE2_PACKET_ARGS = @("--max-packet-chars","90000","--max-atom-chars","1000",
  "--max-s0-atoms","30","--max-rq1-atoms","40","--max-rq2-creation-atoms","30","--max-rq2-sharing-atoms","30",
  "--max-rq2-usage-atoms","30","--max-rq2-feedback-atoms","20","--max-rq3-atoms","60","--max-general-atoms","20",
  "--round1-all-atoms")
# rc6 EVIDENCE LIMITS - one place, aligned over the whole pipeline. Rule: a later step never cuts what an
# earlier review released. Evidence is selected only up to the atoms (09 semantic ranking, 11 atoms; you
# review both at 10 and 11b, reviewer additions are protected). rc8 (F06, 09.11.2026): Phase 2 round 1 gets
# every released atom (--round1-all-atoms; the quotas above only order the packet groups), so no full-text
# exclusion rests on a sample. Round 2 then only runs for full rechecks a review asks for (REEXTRACT).
# Without the flag round 1 judges on the quota sample and round 2 adds the rest for records that stay.
# Phase 3 takes every released atom.
$PHASE2_ROUND2 = $true
# round 1 (all atoms) and round 2 never cut: a record above it stops the export with its name, before the API.
# Raise it with CTIPEDIA_PHASE2_MAX_PACKET_CHARS (START_S500_RUN: $PHASE2_MAX_PACKET_CHARS); it is part of the
# packet arguments, so export, import, round 2, second coder and the Phase-2 check rebuild the same packets.
$PHASE2_ROUND2_MAX_PACKET_CHARS = if ($env:CTIPEDIA_PHASE2_MAX_PACKET_CHARS) { [int]$env:CTIPEDIA_PHASE2_MAX_PACKET_CHARS } else { 300000 }
$PHASE2_PACKET_ARGS += @("--round2-max-packet-chars",[string]$PHASE2_ROUND2_MAX_PACKET_CHARS)
$PHASE3_MAX_ATOMS = 0                      # 0 = all released atoms of the record; a number > 0 cuts again (needs >= 180)
$ATOMS_MAX_PER_RECORD = 180
if (($PHASE3_MAX_ATOMS -ne 0) -and ($PHASE3_MAX_ATOMS -lt $ATOMS_MAX_PER_RECORD)) {
  throw "Evidenzgrenzen nicht ausgerichtet: PHASE3_MAX_ATOMS ($PHASE3_MAX_ATOMS) ist kleiner als die Atome je Record ($ATOMS_MAX_PER_RECORD). 0 = alle Atome."
}
if (-not $PHASE2_ROUND2) { Write-Warning "PHASE2_ROUND2 = false: Records, die in Phase 2 bleiben, werden nur auf der Stichprobe beurteilt." }

# GROBID architecture. Mode = CTIPEDIA_GROBID_STAGE_MODE (default auto):
#   auto    = GROBID at GROBID_URL; if it does not answer, the runner starts the Docker image
#             below; without Docker it writes a Colab handoff and pauses (GROBID_UPLOAD.zip)
#   service = GROBID must run locally (Docker); the run stops otherwise
#   colab   = always via notebooks/CTIpedia_GROBID_Colab.ipynb (no Docker needed)
#   off     = no GROBID: main without citation layer and document abstracts
$GROBID_URL = if ($env:GROBID_URL) { $env:GROBID_URL } else { "http://localhost:8070" }
$GROBID_IMAGE = "grobid/grobid:0.9.1-crf"
$GROBID_EXPECTED_VERSION = "0.9.1"
$START_GROBID_WITH_DOCKER = $true
$GROBID_WORKERS = 4
# rc4 (G7): transient GROBID errors (408/429/502-504, TIMEOUT, GENERAL) are retried automatically on up to
# three runs; $true also calls GROBID again for content errors (BAD_INPUT_DATA, NO_BLOCKS, ...) in the cache.
$GROBID_RETRY_ERRORS = if ($env:CTIPEDIA_GROBID_RETRY_ERRORS) { $env:CTIPEDIA_GROBID_RETRY_ERRORS -match '^(1|true|yes)$' } else { $false }
$GROBID_PREFETCH_ALL_CANDIDATES = $false  # $true: 00c makes TEI for every Phase-1 candidate (one GROBID/Colab round); $false: 00c only for records without abstract, 07b for the Phase-2 records
$GROBID_ABSTRACT_ENRICHMENT = $true  # 00d: abstract/keywords from the document only for records still without a usable abstract after 00b
$GROBID_CACHE_DIR = Join-Path $RESULTS_ROOT "_grobid_cache"  # TEI by PDF SHA-256, shared by all runs, never edited

# Snowballing (rc4): citation searching on the full-text includes inside this run, after the Phase-2
# decisions and before Phase 3. Wave 1 starts from the base includes, wave k from the includes of wave k-1.
# Every wave runs Phase 1 -> full texts -> Phase 2 with the same gates and reviews as the base corpus;
# Phase 3 then codes base + waves together. Full texts: open-access sources and the API keys of the
# environment (OPENALEX_API_KEY, S2_API_KEY, SPRINGER_API_KEY, ELSEVIER_API_KEY/ELSEVIER_INSTTOKEN,
# IEEE_API_KEY, CTIPEDIA_MAILTO for Unpaywall) automatically; the rest in a four-column checklist
# (record_id, titel, link, entscheidung = path to PDF/XML or EX9) that keeps the wave waiting until complete.
$SNOWBALL_ITERATIONS = if ($env:CTIPEDIA_SNOWBALL_ITERATIONS) { [int]$env:CTIPEDIA_SNOWBALL_ITERATIONS } else { 2 }  # 0 = no snowballing
$SNOWBALL_DIRECTIONS = "backward,forward"
# Codebook v4.1 D47 (19.11.2026): "count_only" runs the citation search of wave 1 and the identity check against the
# corpus, writes the counts (16s_snowballing\wave_1\SNOWBALL_COUNT_ONLY.json) and goes on to Phase 3 without the new
# records; "full" screens and codes them (rc4). The full-corpus start script sets count_only.
$SNOWBALL_MODE = if ($env:CTIPEDIA_SNOWBALL_MODE) { $env:CTIPEDIA_SNOWBALL_MODE.Trim().ToLowerInvariant() } else { "full" }
if ($SNOWBALL_MODE -notin @("full","count_only")) { throw "CTIPEDIA_SNOWBALL_MODE must be full or count_only, not $SNOWBALL_MODE" }
if ($SNOWBALL_MODE -eq "count_only" -and $SNOWBALL_ITERATIONS -gt 1) { throw "CTIPEDIA_SNOWBALL_MODE=count_only counts one wave; set CTIPEDIA_SNOWBALL_ITERATIONS=1" }
# 30.11.2026 (full run, Register 21.11): CTIPEDIA_SNOWBALL_EXTERNAL=1 counts the count_only wave outside the runner, so
# Phase 3 does not wait for the citation APIs (Semantic Scholar answered nearly every request with 429: about 10 s per
# seed, 20-30 h for 2,796 seeds). The runner writes the exact commands of the wave to
# 16s_snowballing\wave_1\EXTERNAL_SNOWBALL_JOB.json, records 16s_w1_external and goes on to Phase 3;
# START_SNOWBALL_EXTERNAL.ps1 runs the job in a second window and writes the same SNOWBALL_COUNT_ONLY.json. Not part of
# the configuration fingerprint: count_only adds nothing to Phase 3 or the audits, only the place of the counting changes.
# Once recorded, the wave stays external on every later start (delete steps\16s_w1_external.json to undo).
$SNOWBALL_EXTERNAL = ($env:CTIPEDIA_SNOWBALL_EXTERNAL -eq "1")
if ($SNOWBALL_EXTERNAL -and $SNOWBALL_ITERATIONS -gt 0 -and $SNOWBALL_MODE -ne "count_only") { throw "CTIPEDIA_SNOWBALL_EXTERNAL=1 needs CTIPEDIA_SNOWBALL_MODE=count_only (with full, Phase 3 codes the new records)" }
$SNOWBALL_USE_GROBID_REFERENCES = $true  # reference lists of the seed PDFs (TEI cache, else GROBID service; skipped without GROBID)
$SNOWBALL_FULLTEXT_DIR = if ($env:CTIPEDIA_SNOWBALL_FULLTEXT_DIR) { $env:CTIPEDIA_SNOWBALL_FULLTEXT_DIR } else { Join-Path $PDFDIR "_ctipedia_snowball" }  # outside the repository (L8)
$SNOWBALL_FULLTEXT_SOURCES = "openalex,unpaywall,semantic_scholar,arxiv,springer_oa,elsevier,ieee"
$FULLTEXT_API_CACHE = Join-Path $RESULTS_ROOT "_fulltext_cache"  # metadata API answers only, never full texts
$MAILTO = if ($env:CTIPEDIA_MAILTO) { $env:CTIPEDIA_MAILTO } else { "" }

# Independent validation package (does not block the technical run)
$GENERATE_VALIDATION_SAMPLE = $true
$VALIDATION_SAMPLE_SIZE = 400  # Human_Validation_Protocol_v2 default
$VALIDATION_MAX_INSTANCES_PER_TRACK = 120
$VALIDATION_SEED = 20260723
$VALIDATION_REVIEWER_A_COMPLETED = ""  # optional completed copy of validation_reviewer_A.xlsx
$VALIDATION_REVIEWER_B_COMPLETED = ""  # optional completed copy of validation_reviewer_B.xlsx
$VALIDATION_GOLD_WORKBOOK = ""          # optional adjudicated workbook for auto-vs-gold metrics

# Deterministic formal metadata gate
$YEAR_CUTOFF = 2025
# Optional CSV/JSON/JSONL with record_id, year_verified, year_source, verification_note (rows as in the generated
# year_manual_review_overrides.csv). 19.11.2026: set from the first start (START_FULL_RUN: results\_full_run\inputs\
# year_overrides.csv, may hold only the header). The path is part of the configuration, so setting it after a stop
# would trip the config guard; filling the file later only reruns the year gate. Never point it at the generated
# year_manual_review_overrides.csv: the gate rewrites that file on every run.
$YEAR_OVERRIDES = if ($env:CTIPEDIA_YEAR_OVERRIDES) { $env:CTIPEDIA_YEAR_OVERRIDES.Trim() } else { "" }
$YEAR_OVERRIDES_OPTIONAL = $false

# Step 00b: fill MISSING abstracts from bibliographic APIs before Phase 1. Existing abstracts
# are never changed; every filled record carries its source (abstract_enrichment). Free
# sources (Semantic Scholar, OpenAlex, Crossref) are always used; Springer, IEEE and Elsevier
# only when SPRINGER_API_KEY / IEEE_API_KEY / ELSEVIER_API_KEY are set. Scopus works only from
# the university network/VPN or with ELSEVIER_INSTTOKEN. Answers are cached across runs.
$ENRICH_ABSTRACTS = $true
$ABSTRACT_CACHE = Join-Path $RESULTS_ROOT "_abstract_cache"

# Child run of one snowball wave (rc4): input from the parent's wave folder, no Phase 0, no
# document abstracts before Phase 1 (no full texts yet), no nested snowballing; stops after 16.
$SNOWBALL_CORPUS_MASTER = ""
if (-not [string]::IsNullOrWhiteSpace($SnowballWaveDir)) {
  $SNOWBALL_WAVE_INPUT = Join-Path $SnowballWaveDir "input"
  $SNOWBALL_WAVE_META = Get-Content (Join-Path $SNOWBALL_WAVE_INPUT "wave.json") -Raw | ConvertFrom-Json
  $RUN_NAME = $RUN_NAME + "_snowball_w" + [string]$SNOWBALL_WAVE_META.wave
  $RUN = Join-Path $SnowballWaveDir "run"
  $RUN_PHASE0 = $false
  $USE_EXISTING_PHASE1_MASTER = $false
  $PHASE1_INPUT = Join-Path $SNOWBALL_WAVE_INPUT "phase1_snowball_candidates.jsonl"
  $IDS = Join-Path $SNOWBALL_WAVE_INPUT "IDs_snowball_candidates.txt"
  $MANUAL_MAP = Join-Path $SNOWBALL_WAVE_INPUT "phase2_manual_pdf_map_snowball.csv"
  $SNOWBALL_CORPUS_MASTER = [string]$SNOWBALL_WAVE_META.corpus_master
  $SNOWBALL_ITERATIONS = 0
  $INSTALL_DEPENDENCIES = $false
  $GROBID_ABSTRACT_ENRICHMENT = $false
  $GROBID_PREFETCH_ALL_CANDIDATES = $false
  $GENERATE_VALIDATION_SAMPLE = $false
  $COMPARE_BASELINE_JSONL = ""
  $waveYearOverrides = Join-Path $SnowballWaveDir "year_overrides.csv"
  # fixed path (19.11.2026): its existence must not change the configuration fingerprint (config guard)
  $YEAR_OVERRIDES = $waveYearOverrides
  $YEAR_OVERRIDES_OPTIONAL = $true
}

# A completed step is reusable only when this scientific/runtime configuration
# and all recorded input/review hashes are unchanged.
$CONFIG_FINGERPRINT_MATERIAL = [ordered]@{
  package="ctipedia_pipeline_v4_1_grobid_citation_layer_prefreeze"; run_name=$RUN_NAME; run_phase0=$RUN_PHASE0;
  model_phase1=$MODEL_PHASE1; model_phase2=$MODEL_PHASE2; model_rq1=$MODEL_PHASE3_RQ1;
  model_rq2=$MODEL_PHASE3_RQ2; model_rq3=$MODEL_PHASE3_RQ3; phase3_value_citations=$PHASE3_VALUE_CITATIONS; service_tier=$SERVICE_TIER;
  reasoning_effort=$REASONING_EFFORT;
  runtime_profile=$RUNTIME_PROFILE_CONTENT;
  embedding_model=$EMBEDDING_MODEL; reranker_model=$RERANKER_MODEL;
  semantic_raw_top_k=$SEMANTIC_RAW_TOP_K; semantic_rerank_top_k=$SEMANTIC_RERANK_TOP_K;
  semantic_max_candidates=$SEMANTIC_MAX_CANDIDATES; max_pages_to_scan=$MAX_PAGES_TO_SCAN;
  semantic_encode_batch_size=$SEMANTIC_ENCODE_BATCH_SIZE; semantic_rerank_batch_size=$SEMANTIC_RERANK_BATCH_SIZE;
  semantic_rerank_calls=$SEMANTIC_RERANK_CALLS;
  standard_paper_max_pages=$STANDARD_PAPER_MAX_PAGES; min_page_coverage=$MIN_PAGE_COVERAGE;
  generate_validation_sample=$GENERATE_VALIDATION_SAMPLE; validation_sample_size=$VALIDATION_SAMPLE_SIZE;
  validation_max_instances=$VALIDATION_MAX_INSTANCES_PER_TRACK; validation_seed=$VALIDATION_SEED;
  year_cutoff=$YEAR_CUTOFF; year_overrides=$YEAR_OVERRIDES; enrich_abstracts=$ENRICH_ABSTRACTS
  grobid_citation_layer=$USE_GROBID; grobid_expected_version=$GROBID_EXPECTED_VERSION; grobid_abstract_enrichment=$GROBID_ABSTRACT_ENRICHMENT
  snowball_iterations=$SNOWBALL_ITERATIONS; snowball_mode=$SNOWBALL_MODE; snowball_directions=$SNOWBALL_DIRECTIONS; snowball_fulltext_sources=$SNOWBALL_FULLTEXT_SOURCES
  snowball_grobid_references=$SNOWBALL_USE_GROBID_REFERENCES; snowball_wave_dir=$SnowballWaveDir
} | ConvertTo-Json -Compress -Depth 20
$shaObject = [Security.Cryptography.SHA256]::Create()
try { $PIPELINE_CONFIG_FINGERPRINT = ([BitConverter]::ToString($shaObject.ComputeHash([Text.Encoding]::UTF8.GetBytes($CONFIG_FINGERPRINT_MATERIAL)))).Replace("-","").ToLowerInvariant() }
finally { $shaObject.Dispose() }

# Code and configuration that decide results: pipeline scripts (prompts and rules),
# term_lists.json, retrieval config, API runtime profile and codebook. A step that
# was completed with other files is not reused silently: the run stops (Test-StepDone).
$ALLOW_RESUME_WITH_CHANGED_CODE = ($env:CTIPEDIA_ALLOW_RESUME_WITH_CHANGED_CODE -eq "1")  # true = reuse such steps knowingly; each reuse is logged as a warning
$CODE_FINGERPRINT_FILES = @((Get-ChildItem -Path $PIPE -Filter "*.py" -File | Where-Object { $_.Name -notmatch "selftest|smoketest" }) + (Get-Item $PSCommandPath))
foreach ($extra in @((Join-Path $PIPE "term_lists.json"),(Join-Path $PIPE "semantic_retrieval_config_v4.json"),(Join-Path $PIPE "API_RUNTIME_PROFILE_v4.json"),(Join-Path $REPO_ROOT "protocol\CTIpedia_Codebook_v4_0.json"),(Join-Path $REPO_ROOT "protocol\RQ1_level_projection_rules_v4.json"))) {
  if (Test-Path $extra) { $CODE_FINGERPRINT_FILES += Get-Item $extra }
}
$CODE_MANIFEST_LINES = @($CODE_FINGERPRINT_FILES | Sort-Object Name | ForEach-Object { "{0}  {1}" -f (Get-FileHash -Algorithm SHA256 -Path $_.FullName).Hash.ToLowerInvariant(), $_.Name })
$shaObject = [Security.Cryptography.SHA256]::Create()
try { $PIPELINE_CODE_FINGERPRINT = ([BitConverter]::ToString($shaObject.ComputeHash([Text.Encoding]::UTF8.GetBytes(($CODE_MANIFEST_LINES -join "`n"))))).Replace("-","").ToLowerInvariant() }
finally { $shaObject.Dispose() }

# =============================================================================
# FIXED RUN LAYOUT
# =============================================================================
$CONFIG = Join-Path $PIPE "semantic_retrieval_config_v4.json"
$STATE_DIR = Join-Path $RUN "_orchestrator"
$STEP_DIR = Join-Path $STATE_DIR "steps"
$LOG_DIR = Join-Path $STATE_DIR "logs"
$REPAIRS_DIR = Join-Path $RUN "_repairs"
$ATOM_REPAIR_OVERRIDES = Join-Path $REPAIRS_DIR "atoms_record_overrides.json"
$REVIEW_DIR = Join-Path $RUN "_review"
$HANDOFF = Join-Path $RUN "_colab_handoff"
$COLAB_UPLOAD = Join-Path $HANDOFF "UPLOAD_TO_COLAB"
$COLAB_RETURN = Join-Path $HANDOFF "RETURN_FROM_COLAB"

$P0        = Join-Path $RUN "00_phase0_identity"
$P1_FORMAL = Join-Path $RUN "00a_formal_metadata_gate"
$P1_EXPORT = Join-Path $RUN "00_phase1_export"
$P1_IMPORT = Join-Path $RUN "00_phase1_import"
$P1_REVIEW = Join-Path $RUN "00_phase1_reviewed"
$INPUT150  = Join-Path $RUN "01_input_150"
$CHUNKS    = Join-Path $RUN "02_fulltext_chunks"
$CHUNKS_R  = Join-Path $RUN "02_fulltext_chunks_reviewed"
$CHUNKS_READY = Join-Path $RUN "02c_fulltext_chunks_ready"
$SEM       = Join-Path $RUN "03_semantic_candidates"
$SEM_R     = Join-Path $RUN "03_semantic_candidates_reviewed"
$ATOMS     = Join-Path $RUN "04_evidence_atoms"
$ATOMS_R   = Join-Path $RUN "04_evidence_atoms_reviewed"
$GATE      = Join-Path $RUN "05_phase2_gate_export"
$GATE_IMP  = Join-Path $RUN "06_phase2_gate_imported"
$P2_REVIEW = Join-Path $RUN "06_phase2_gate_reviewed"
$P2_FINAL  = Join-Path $RUN "07_phase2_final"
$RQ1       = Join-Path $RUN "08_phase3_rq1"
$RQ2       = Join-Path $RUN "09_phase3_rq2"
$RQ3       = Join-Path $RUN "10_phase3_rq3"
$P3_MERGE  = Join-Path $RUN "11_phase3_full_coverage"
$P3_MERGE_R = Join-Path $RUN "11_phase3_full_coverage_reviewed"
$BRIDGE     = Join-Path $RUN "12_phase3_cross_rq_bridge"
$BRIDGE_R   = Join-Path $RUN "12_phase3_cross_rq_bridge_reviewed"
$SHARED     = Join-Path $RUN "13_phase3_shared_concept_vector"
$SHARED_R   = Join-Path $RUN "13_phase3_shared_concept_vector_reviewed"
$P4_RQ1     = Join-Path $RUN "14_phase4_rq1_concept"
$P4_RQ1_R   = Join-Path $RUN "14_phase4_rq1_concept_reviewed"
$P4_RQ2     = Join-Path $RUN "15_phase4_rq2_production"
$P4_RQ2_R   = Join-Path $RUN "15_phase4_rq2_production_reviewed"
$P4_RQ3     = Join-Path $RUN "16_phase4_rq3_evolution"
$P4_RQ3_R   = Join-Path $RUN "16_phase4_rq3_evolution_reviewed"
$P4_INT     = Join-Path $RUN "17_phase4_integrated"
$P4_INT_R   = Join-Path $RUN "17_phase4_integrated_reviewed"
$VALIDATION = Join-Path $RUN "18_validation_sample"
$REGRESSION = Join-Path $RUN "19_regression_audit"
$COMPARISON = Join-Path $RUN "20_old_vs_new_comparison"
$P1_GROBID = Join-Path $RUN "00c_grobid_tei_phase1"
$P1_ENRICH = Join-Path $RUN "00d_document_abstract_enrichment"
$P2_GROBID = Join-Path $RUN "02a_grobid_tei_phase2"
$GROBID_HANDOFF = Join-Path $RUN "_grobid_handoff"
$SNOW = Join-Path $RUN "16s_snowballing"
$SNOW_MERGED = Join-Path $SNOW "merged"
$P1_FULLTEXT = Join-Path $RUN "05s_fulltext_acquisition"

if ($RUN_PHASE0) {
  $PHASE1_INPUT = Join-Path $P0 "phase1_api_candidates_selected.jsonl"
  $IDS = Join-Path $P0 "IDs_selected_phase1_candidates.txt"
  $MANUAL_MAP = Join-Path $P0 "phase2_manual_pdf_map_selected.csv"
}

$PHASE1_SOURCE_MASTER = if ($USE_EXISTING_PHASE1_MASTER) { $PHASE1_EXISTING_MASTER } else { Join-Path $P1_IMPORT "phase1_screening_master.jsonl" }
$PHASE1_REVIEW_XLSX = Join-Path $P1_REVIEW "review\phase1_master_review.xlsx"
$PHASE1_REVIEWED_MASTER = Join-Path $P1_REVIEW (([IO.Path]::GetFileNameWithoutExtension($PHASE1_SOURCE_MASTER)) + "_CONTINUE.jsonl")
# F07: machine decisions of every screened record (incl. EX1) for the validation sample; with snowballing the merged one
$PHASE1_MACHINE_MASTER = $PHASE1_SOURCE_MASTER
$EFFECTIVE_IDS = Join-Path $INPUT150 "phase2_effective_ids.txt"
$MASTER150 = Join-Path $INPUT150 "phase1_master_150_mapped.jsonl"
$PHASE2_REVIEW_XLSX = Join-Path $P2_REVIEW "review\phase2_gate_master_review.xlsx"
$PHASE2_REVIEWED_AUTO = Join-Path $P2_REVIEW "phase2_fulltext_master_CONTINUE.jsonl"
$PHASE2_FINAL = Join-Path $P2_FINAL "phase2_fulltext_master_FINAL.jsonl"
$PHASE3_MASTER = Join-Path $P3_MERGE_R "phase3_codebook_master_CONTINUE.jsonl"
$BRIDGE_MASTER = Join-Path $BRIDGE_R "phase3_codebook_master_with_cross_rq_bridge_CONTINUE.jsonl"
$SHARED_VECTORS = Join-Path $SHARED_R "phase3_shared_cti_concept_vectors_CONTINUE.jsonl"
$FINAL_CTIPEDIA = Join-Path $P4_INT_R "ctipedia_integrated_record_artifacts_CONTINUE.jsonl"
# Inputs of Phase 3 and of the final audits. After snowballing (16s) Set-SnowballMergedInputs replaces
# them, and PHASE2_FINAL / PHASE1_REVIEWED_MASTER, by base + waves.
$P3_ATOMS = Join-Path $ATOMS_R "phase2_evidence_atoms_CONTINUE.jsonl"
$FORMAL_MASTER = Join-Path $P1_FORMAL "formal_metadata_master.jsonl"
$AUDIT_FULLTEXT_CHUNKS = Join-Path $CHUNKS "phase2_fulltext_chunks.jsonl"
$AUDIT_FULLTEXT_READY = Join-Path $CHUNKS_READY "phase2_fulltext_chunks_READY.jsonl"
$AUDIT_RESCUE_LEDGER = Join-Path $CHUNKS_READY "phase2_fulltext_rescue_ledger.jsonl"
$AUDIT_SEMANTIC = Join-Path $SEM "phase2_semantic_candidates.jsonl"
$SNOWBALL_RECORDS_IN_AUDIT = 0

# GROBID citation layer for the classic chunks (08) and the rescue (08c); the chunk texts do not change
$GROBID_CORPUS_MASTER = if ($SnowballWaveDir -and $SNOWBALL_CORPUS_MASTER) { $SNOWBALL_CORPUS_MASTER } elseif ($RUN_PHASE0) { Join-Path $P0 "phase1_base_master_full.jsonl" } else { $PHASE0_LEGACY_MASTER }
$CITATION_LAYER_ARGS = @()
if ($USE_GROBID) {
  $CITATION_LAYER_ARGS = @("--citation-layer","grobid","--grobid-cache-dir",$GROBID_CACHE_DIR,"--grobid-url",$GROBID_URL,"--grobid-expected-version",$GROBID_EXPECTED_VERSION,"--corpus-master",$GROBID_CORPUS_MASTER)
}

$ALL_DIRS = @(
  $RUN,$STATE_DIR,$STEP_DIR,$LOG_DIR,$REVIEW_DIR,$HANDOFF,$COLAB_UPLOAD,$COLAB_RETURN,$P0,
  $P1_EXPORT,$P1_IMPORT,$P1_REVIEW,$INPUT150,$CHUNKS,$CHUNKS_R,$CHUNKS_READY,$SEM,$SEM_R,$ATOMS,$ATOMS_R,
  $GATE,$GATE_IMP,$P2_REVIEW,$P2_FINAL,$RQ1,$RQ2,$RQ3,$P3_MERGE,$P3_MERGE_R,$BRIDGE,$BRIDGE_R,
  $SHARED,$SHARED_R,$P4_RQ1,$P4_RQ1_R,$P4_RQ2,$P4_RQ2_R,$P4_RQ3,$P4_RQ3_R,$P4_INT,$P4_INT_R,$VALIDATION,$REGRESSION,$COMPARISON
)
foreach ($d in $ALL_DIRS) { New-Item -ItemType Directory -Force -Path $d | Out-Null }
# rc6: Phase-2 round 2 and the evidence policy file (input of every packet export: a changed limit re-exports)
$GATE2 = Join-Path $RUN "06b_phase2_gate_round2"
New-Item -ItemType Directory -Force -Path $GATE2 | Out-Null
$PHASE2_GATE_MASTER = Join-Path $GATE2 "phase2_fulltext_master.jsonl"
$EVIDENCE_POLICY_FILE = Join-Path $STATE_DIR "evidence_policy.json"
$evidencePolicyText = ([ordered]@{ version="rc6_evidence_policy_v1"; atoms_max_per_record=$ATOMS_MAX_PER_RECORD; atoms_min_per_window=1;
  phase2_packet_args=($PHASE2_PACKET_ARGS -join " "); phase2_round2=$PHASE2_ROUND2; phase2_round2_max_packet_chars=$PHASE2_ROUND2_MAX_PACKET_CHARS;
  phase3_max_atoms=$PHASE3_MAX_ATOMS } | ConvertTo-Json -Compress)
if (-not (Test-Path $EVIDENCE_POLICY_FILE) -or ([IO.File]::ReadAllText($EVIDENCE_POLICY_FILE).Trim() -ne $evidencePolicyText)) {
  [IO.File]::WriteAllText($EVIDENCE_POLICY_FILE, $evidencePolicyText)
}
$HASH_CACHE_PATH = Join-Path $STATE_DIR "artifact_fingerprint_cache.json"
$script:HashCache = @{}
if (Test-Path $HASH_CACHE_PATH) {
  try {
    $cached = Get-Content $HASH_CACHE_PATH -Raw | ConvertFrom-Json
    foreach ($prop in $cached.PSObject.Properties) { $script:HashCache[$prop.Name] = [string]$prop.Value }
  } catch { $script:HashCache = @{} }
}

if ($ResetState) {
  if (Test-Path $STATE_DIR) { Remove-Item $STATE_DIR -Recurse -Force }
  New-Item -ItemType Directory -Force -Path $STEP_DIR,$LOG_DIR | Out-Null
}

# Archive, per code version, the manifest of script/config hashes and a copy of the
# configuration files (term lists, retrieval config, runtime profile, codebook).
$CODE_SNAPSHOT_DIR = Join-Path $STATE_DIR ("code_" + $PIPELINE_CODE_FINGERPRINT.Substring(0,12))
if (-not (Test-Path $CODE_SNAPSHOT_DIR)) {
  New-Item -ItemType Directory -Force -Path $CODE_SNAPSHOT_DIR | Out-Null
  $CODE_MANIFEST_LINES | Set-Content -Path (Join-Path $CODE_SNAPSHOT_DIR "code_manifest_sha256.txt") -Encoding UTF8
  foreach ($f in @($CODE_FINGERPRINT_FILES | Where-Object { $_.Extension -eq ".json" })) { Copy-Item $f.FullName (Join-Path $CODE_SNAPSHOT_DIR $f.Name) -Force }
}

# rc7: a completed step is reused only with the configuration it was made with (Test-StepDone).
# A setting changed between two starts - typically an environment variable the new window does not
# have - re-ran every step without notice and reopened every review gate (the Colab copy step even
# overwrote the semantic review workbook). The run now stops and names the changed settings.
$CONFIG_MATERIAL_FILE = Join-Path $STATE_DIR ("config_" + $PIPELINE_CONFIG_FINGERPRINT.Substring(0,12) + ".json")
if (-not (Test-Path $CONFIG_MATERIAL_FILE)) { [IO.File]::WriteAllText($CONFIG_MATERIAL_FILE, $CONFIG_FINGERPRINT_MATERIAL) }
if (-not $BuildReviewOnly -and $env:CTIPEDIA_ALLOW_CONFIG_CHANGE -ne "1") {
  $completedConfigs = @(Get-ChildItem -Path $STEP_DIR -Filter "*.json" -File -ErrorAction SilentlyContinue | ForEach-Object {
      try { $s = Get-Content $_.FullName -Raw | ConvertFrom-Json; if ($s.status -eq "completed" -and $s.config_fingerprint) { [string]$s.config_fingerprint } } catch { }
    } | Select-Object -Unique)
  if ($completedConfigs.Count -gt 0 -and $completedConfigs -notcontains $PIPELINE_CONFIG_FINGERPRINT) {
    $currentConfig = $CONFIG_FINGERPRINT_MATERIAL | ConvertFrom-Json
    $changedSettings = @()
    foreach ($old in $completedConfigs) {
      $oldFile = Join-Path $STATE_DIR ("config_" + $old.Substring(0,12) + ".json")
      if (-not (Test-Path $oldFile)) { continue }
      $oldConfig = Get-Content $oldFile -Raw | ConvertFrom-Json
      foreach ($p in $currentConfig.PSObject.Properties) {
        $was = ConvertTo-Json -InputObject $oldConfig.($p.Name) -Compress -Depth 20
        $now = ConvertTo-Json -InputObject $p.Value -Compress -Depth 20
        if ($was -ne $now) { $changedSettings += ($p.Name + ": " + $was + " -> " + $now) }
      }
    }
    $changedText = if ($changedSettings.Count -gt 0) { ($changedSettings | Select-Object -Unique) -join "; " } else { "earlier settings not recorded (steps made before rc7)" }
    $guardMessage = ("Run $RUN_NAME was carried out with other settings. Changed: $changedText. Start again with the settings of the first start " +
      "(environment variables, see $(Join-Path $STATE_DIR 'RUN_SETTINGS.txt')), or set CTIPEDIA_ALLOW_CONFIG_CHANGE=1 to recompute every step " +
      "with the new settings (every review gate opens again).")
    # the transcript starts later: keep the stop in the run log (A/B check T4, audit)
    try { New-Item -ItemType Directory -Force -Path $LOG_DIR | Out-Null; ((Get-Date).ToUniversalTime().ToString("o") + " CONFIG GUARD STOP: " + $guardMessage) | Add-Content -Path (Join-Path $LOG_DIR "config_guard.log") -Encoding UTF8 } catch { }
    throw $guardMessage
  }
}

# rc7: record the settings of this start for the resume offer, only after the configuration check
# passed (a start with wrong settings must not overwrite the settings of the run)
if (-not $SnowballWaveDir -and -not $BuildReviewOnly) {
  $settingsLines = @("# Settings of run $RUN_NAME (paste into PowerShell before starting the runner by hand)")
  foreach ($v in $RUN_SETTING_VARS) { $val = [Environment]::GetEnvironmentVariable($v); if ($val) { $settingsLines += ('$env:' + $v + ' = "' + $val + '"') } }
  $settingsLines | Set-Content -Path (Join-Path $STATE_DIR "RUN_SETTINGS.txt") -Encoding UTF8
  $runSettings = [ordered]@{}
  foreach ($v in $RUN_SETTING_VARS) { $val = [Environment]::GetEnvironmentVariable($v); if ($val) { $runSettings[$v] = $val } }
  $firstStart = [DateTime]::UtcNow.ToString("o")
  if (Test-Path $LAST_RUN_FILE) {
    try { $prevLast = Get-Content $LAST_RUN_FILE -Raw | ConvertFrom-Json; if ([string]$prevLast.run_dir -eq $RUN -and $prevLast.first_start_utc) { $firstStart = [string]$prevLast.first_start_utc } } catch { }
  }
  New-Item -ItemType Directory -Force -Path $RESULTS_ROOT | Out-Null
  [ordered]@{ runner=(Split-Path $PSCommandPath -Leaf); run_name=$RUN_NAME; run_dir=$RUN; first_start_utc=$firstStart;
    last_start_utc=[DateTime]::UtcNow.ToString("o"); completed=$false; settings=$runSettings } | ConvertTo-Json -Depth 5 | Set-Content -Path $LAST_RUN_FILE -Encoding UTF8
}
Set-Location $PIPE
$TRANSCRIPT = Join-Path $LOG_DIR ("pipeline_" + (Get-Date -Format "yyyyMMdd_HHmmss") + ".log")
try { Start-Transcript -Path $TRANSCRIPT -Append | Out-Null } catch { }

# =============================================================================
# FUNCTIONS
# =============================================================================
function Write-Section([string]$Text) {
  Write-Host ""
  Write-Host ("=" * 90) -ForegroundColor DarkCyan
  Write-Host $Text -ForegroundColor Cyan
  Write-Host ("=" * 90) -ForegroundColor DarkCyan
}

function Count-Jsonl([string]$Path) {
  if (-not (Test-Path $Path)) { return 0 }
  $count = 0
  $reader = [IO.File]::OpenText($Path)
  try { while (($line = $reader.ReadLine()) -ne $null) { if (-not [string]::IsNullOrWhiteSpace($line)) { $count++ } } }
  finally { $reader.Dispose() }
  return $count
}

function Get-TextSha256([string]$Text) {
  $sha = [System.Security.Cryptography.SHA256]::Create()
  try { $bytes = $sha.ComputeHash([System.Text.Encoding]::UTF8.GetBytes($Text)) } finally { $sha.Dispose() }
  return (($bytes | ForEach-Object { $_.ToString("x2") }) -join "")
}

function Get-Sha256([string]$Path) {
  if (-not (Test-Path $Path)) { return $null }
  $fi = Get-Item $Path
  $key = (([IO.Path]::GetFullPath($Path)).ToLowerInvariant() + "|" + $fi.Length + "|" + $fi.LastWriteTimeUtc.Ticks)
  if ($script:HashCache.ContainsKey($key)) { return $script:HashCache[$key] }
  $hash = (Get-FileHash -Algorithm SHA256 -Path $Path).Hash.ToLowerInvariant()
  $script:HashCache[$key] = $hash
  return $hash
}

function Save-HashCache {
  try { $script:HashCache | ConvertTo-Json -Depth 4 | Set-Content -Path $HASH_CACHE_PATH -Encoding UTF8 } catch { }
}

function Get-FileSnapshot([string]$Path) {
  $item = [ordered]@{ path=$Path; exists=(Test-Path $Path) }
  if ($item.exists -and (Test-Path $Path -PathType Leaf)) {
    $fi = Get-Item $Path
    $item.bytes = $fi.Length
    $item.modified_utc = $fi.LastWriteTimeUtc.ToString("o")
    $item.sha256 = Get-Sha256 $Path
    if ($fi.Extension -eq ".jsonl") { $item.rows = Count-Jsonl $Path }
  }
  return [pscustomobject]$item
}

# rc4 (G9): name the files whose hash differs from the manifest of the code version that completed a step.
function Get-ChangedCodeFiles([string]$OldFingerprint) {
  if ([string]::IsNullOrWhiteSpace($OldFingerprint) -or $OldFingerprint.Length -lt 12) { return @("(step snapshot without code fingerprint)") }
  $oldManifest = Join-Path (Join-Path $STATE_DIR ("code_" + $OldFingerprint.Substring(0,12))) "code_manifest_sha256.txt"
  if (-not (Test-Path $oldManifest)) { return @("(no code manifest for " + $OldFingerprint.Substring(0,12) + ")") }
  $before = @{}; foreach ($l in Get-Content $oldManifest) { $p = $l -split '\s{2}',2; if ($p.Count -eq 2) { $before[$p[1].Trim()] = $p[0].Trim() } }
  $now = @{}; foreach ($l in $CODE_MANIFEST_LINES) { $p = $l -split '\s{2}',2; if ($p.Count -eq 2) { $now[$p[1].Trim()] = $p[0].Trim() } }
  $changed = @()
  foreach ($k in (@($before.Keys) + @($now.Keys) | Sort-Object -Unique)) {
    if (-not $before.ContainsKey($k)) { $changed += "$k (new)" } elseif (-not $now.ContainsKey($k)) { $changed += "$k (removed)" } elseif ($before[$k] -ne $now[$k]) { $changed += $k }
  }
  return $changed
}

function Test-StepDone([string]$StepId) {
  $p = Join-Path $STEP_DIR ($StepId + ".json")
  if (-not (Test-Path $p)) { return $false }
  try { $snapshot = Get-Content $p -Raw | ConvertFrom-Json } catch { return $false }
  if ($snapshot.status -ne "completed") { return $false }
  if ([string]$snapshot.config_fingerprint -ne $PIPELINE_CONFIG_FINGERPRINT) { return $false }
  if ([string]$snapshot.code_fingerprint -ne $PIPELINE_CODE_FINGERPRINT) {
    $changedFiles = @(Get-ChangedCodeFiles ([string]$snapshot.code_fingerprint))
    $changedText = (($changedFiles | Select-Object -First 15) -join ", ") + $(if ($changedFiles.Count -gt 15) { " (+" + ($changedFiles.Count - 15) + " more)" } else { "" })
    if (-not $ALLOW_RESUME_WITH_CHANGED_CODE) {
      throw "Step $StepId was completed with other pipeline code or configuration (scripts/prompts, term_lists.json, retrieval config, runtime profile or codebook changed since). Changed: $changedText. Start a new run with another RUN_NAME, or set ALLOW_RESUME_WITH_CHANGED_CODE = true to reuse the earlier results knowingly. Code manifests: $STATE_DIR"
    }
    Write-Warning "Step $StepId reused although it was completed with other pipeline code or configuration (ALLOW_RESUME_WITH_CHANGED_CODE). Changed: $changedText"
  }
  foreach ($f in @($snapshot.input_files) + @($snapshot.review_files)) {
    if (-not $f.path -or -not (Test-Path ([string]$f.path) -PathType Leaf)) { return $false }
    if ((Get-Sha256 ([string]$f.path)) -ne [string]$f.sha256) { return $false }
  }
  # 19.11.2026 (register 20.27): a report opened and saved in Excel made step 17 run again and reopened two gates.
  # Report files and .xlsx outputs (reports, or workbooks a person fills and a later gate reads as its own review
  # file) count by existence; decisions in review files and every other output still count by content.
  foreach ($f in @($snapshot.report_files)) {
    if ($f.path -and -not (Test-Path ([string]$f.path))) { return $false }
  }
  foreach ($f in @($snapshot.output_files)) {
    if ($f.path -and -not (Test-Path ([string]$f.path))) { return $false }
    if ($f.path -and $f.sha256 -and ([IO.Path]::GetExtension([string]$f.path) -ine ".xlsx") -and (Test-Path ([string]$f.path) -PathType Leaf)) {
      if ((Get-Sha256 ([string]$f.path)) -ne [string]$f.sha256) { return $false }
    }
  }
  return $true
}

function Write-StepSnapshot {
  param(
    [Parameter(Mandatory=$true)][string]$StepId,
    [Parameter(Mandatory=$true)][string]$Status,
    [string]$Description = "",
    [string[]]$Inputs = @(),
    [string[]]$Outputs = @(),
    [string[]]$ReviewFiles = @(),
    [string[]]$ReportFiles = @(),
    [hashtable]$Metrics = @{},
    [string[]]$Notes = @(),
    [string]$CommandLog = ""
  )
  $inputFiles = @($Inputs | Where-Object { -not [string]::IsNullOrWhiteSpace($_) } | Select-Object -Unique | ForEach-Object { Get-FileSnapshot $_ })
  $outputFiles = @($Outputs | Where-Object { -not [string]::IsNullOrWhiteSpace($_) } | Select-Object -Unique | ForEach-Object { Get-FileSnapshot $_ })
  $reviewSnapshots = @($ReviewFiles | Where-Object { -not [string]::IsNullOrWhiteSpace($_) } | Select-Object -Unique | ForEach-Object { Get-FileSnapshot $_ })
  $reportSnapshots = @($ReportFiles | Where-Object { -not [string]::IsNullOrWhiteSpace($_) } | Select-Object -Unique | ForEach-Object { Get-FileSnapshot $_ })
  $obj = [ordered]@{
    step_id = $StepId
    status = $Status
    description = $Description
    timestamp_utc = [DateTime]::UtcNow.ToString("o")
    config_fingerprint = $PIPELINE_CONFIG_FINGERPRINT
    code_fingerprint = $PIPELINE_CODE_FINGERPRINT
    input_files = $inputFiles
    output_files = $outputFiles
    review_files = $reviewSnapshots
    report_files = $reportSnapshots
    metrics = $Metrics
    notes = $Notes
    command_log = $CommandLog
  }
  $path = Join-Path $STEP_DIR ($StepId + ".json")
  $obj | ConvertTo-Json -Depth 100 | Set-Content -Path $path -Encoding UTF8
  Save-HashCache
  $txt = Join-Path $STEP_DIR ($StepId + ".txt")
  @(
    "STEP: $StepId", "STATUS: $Status", "TIME UTC: $($obj.timestamp_utc)",
    "CONFIG FINGERPRINT: $PIPELINE_CONFIG_FINGERPRINT", "CODE FINGERPRINT: $PIPELINE_CODE_FINGERPRINT", "DESCRIPTION: $Description",
    "METRICS: $($Metrics | ConvertTo-Json -Compress -Depth 20)",
    "NOTES:", ($Notes -join [Environment]::NewLine),
    "INPUTS:", (($inputFiles | Format-Table -AutoSize | Out-String).Trim()),
    "OUTPUTS:", (($outputFiles | Format-Table -AutoSize | Out-String).Trim()),
    "REVIEWS:", (($reviewSnapshots | Format-Table -AutoSize | Out-String).Trim()),
    "REPORTS (existence only):", (($reportSnapshots | Format-Table -AutoSize | Out-String).Trim())
  ) | Set-Content -Path $txt -Encoding UTF8
}

function Stop-ForResume([string]$StepId,[string]$Message) {
  Write-StepSnapshot -StepId $StepId -Status "waiting" -Description $Message
  Write-Host ""
  Write-Host $Message -ForegroundColor Yellow
  Write-Host "Der Lauf ist gespeichert. Starte RUN_CTIpedia_FULL_ONECLICK_EX569.cmd erneut, um fortzufahren (auch per Doppelklick: er bietet an, diesen Lauf mit seinen Einstellungen fortzusetzen)." -ForegroundColor Yellow
  try { Stop-Transcript | Out-Null } catch { }
  exit 0
}

function Show-BatchProgressLine([string]$Label,[string]$Line) {
  # 16.11.2026 (S500): during a batch the window stayed empty for hours (the orchestrator wrote only to its log).
  # Shown now: start, progress when it changes, expired/cancelled parts, queue-limit waits and the end.
  if ($Line -match '^\[progress\]') {
    if ($script:BATCH_LAST_PROGRESS[$Label] -eq $Line) { return }
    $script:BATCH_LAST_PROGRESS[$Label] = $Line
    Write-Host ("  {0} {1}: {2}" -f (Get-Date -Format "HH:mm"), $Label, $Line) -ForegroundColor DarkCyan
  } elseif ($Line -match '^\[(run|partial|requeue|wait|done)\]') {
    Write-Host ("  {0} {1}: {2}" -f (Get-Date -Format "HH:mm"), $Label, $Line) -ForegroundColor DarkCyan
  }
}
$script:BATCH_LAST_PROGRESS = @{}

function Invoke-PythonLogged {
  param(
    [Parameter(Mandatory=$true)][string]$StepId,
    [Parameter(Mandatory=$true)][string[]]$Arguments,
    [switch]$AllowFailure,
    [switch]$ShowProgress
  )
  $log = Join-Path $LOG_DIR ($StepId + ".log")
  Write-Host "PYTHON $($Arguments -join ' ')" -ForegroundColor DarkGray

  # Windows PowerShell 5.1 converts any text written by a native process to
  # stderr into an ErrorRecord. With the pipeline-wide ErrorActionPreference
  # set to Stop, harmless warnings (for example a stale pip-cache warning)
  # would otherwise terminate the complete CTIpedia run. Native command
  # success is therefore decided exclusively by its process exit code.
  $previousErrorActionPreference = $ErrorActionPreference
  $timer = [Diagnostics.Stopwatch]::StartNew()
  try {
    $ErrorActionPreference = "Continue"
    if ($ShowProgress) {
      & $PYTHON @Arguments 2>&1 | Tee-Object -FilePath $log -Append | ForEach-Object { Show-BatchProgressLine $StepId ([string]$_); $_ }
    } else {
      & $PYTHON @Arguments 2>&1 | Tee-Object -FilePath $log -Append
    }
    $code = $LASTEXITCODE
  }
  finally {
    $ErrorActionPreference = $previousErrorActionPreference
  }

  $timer.Stop()
  ("[TIMING] elapsed_seconds={0:N3}" -f $timer.Elapsed.TotalSeconds) | Tee-Object -FilePath $log -Append | Out-Null
  if (($code -ne 0) -and (-not $AllowFailure)) {
    throw "Python command failed ($code): $StepId. See $log"
  }
  return @{ ExitCode=$code; Log=$log; ElapsedSeconds=[Math]::Round($timer.Elapsed.TotalSeconds,3) }
}

function Ensure-ReviewGuide([string]$XlsxPath) {
  if ([IO.Path]::GetExtension($XlsxPath).ToLowerInvariant() -ne ".xlsx") { return $null }
  $guideScript = Join-Path $PIPE "ensure_review_guide.py"
  if (-not (Test-Path $guideScript)) { return $null }

  $previousErrorActionPreference = $ErrorActionPreference
  try {
    $ErrorActionPreference = "Continue"
    $output = & $PYTHON $guideScript "--xlsx" $XlsxPath "--force" 2>&1
    $code = $LASTEXITCODE
  }
  finally {
    $ErrorActionPreference = $previousErrorActionPreference
  }

  if ($code -ne 0) {
    Write-Warning "Could not create review guide for $XlsxPath"
    return $null
  }
  $candidate = $output | ForEach-Object { [string]$_ } | Where-Object { Test-Path $_ } | Select-Object -Last 1
  return $candidate
}

function Open-ReviewFiles([string[]]$Paths) {
  if (-not $AUTO_OPEN_REVIEW_FILES) { return }
  $openedGuides = @{}
  foreach ($p in $Paths) {
    if (-not (Test-Path $p)) { continue }
    if ([IO.Path]::GetExtension($p).ToLowerInvariant() -eq ".xlsx") {
      $guide = Ensure-ReviewGuide $p
      if ($guide -and -not $openedGuides.ContainsKey($guide)) {
        try { Start-Process $guide | Out-Null; $openedGuides[$guide] = $true }
        catch { Write-Warning "Could not open review guide $guide" }
      }
    }
    try { Start-Process $p | Out-Null } catch { Write-Warning "Could not open $p" }
  }
}

function Confirm-ReportCheckpoint {
  param([string]$StepId,[string]$Description,[string[]]$Files,[string]$RedoFromStep = "",[string]$RedoHint = "")
  if (Test-StepDone $StepId) { return }
  Open-ReviewFiles $Files
  Write-Host ""
  Write-Host $Description -ForegroundColor Yellow
  Write-Host "PRUEFPUNKT: In diesen Report-Dateien nichts ausfuellen." -ForegroundColor DarkYellow
  if ($RedoFromStep) {
    # rc6: a correction at a checkpoint no longer means 'delete steps by hand and restart'
    Write-Host "Korrektur: $RedoHint Danach [R]: Schritt $RedoFromStep und alles danach wird automatisch neu gerechnet." -ForegroundColor DarkYellow
  }
  Write-Host "Anleitung: $HUMAN_ACTION_MANUAL" -ForegroundColor DarkYellow
  $prompt = if ($RedoFromStep) { "Pruefen. [C] weiter, [R] Korrektur uebernehmen und neu rechnen, [X] beenden und spaeter fortsetzen" } else { "Pruefen. [C] weiter, [X] beenden und spaeter fortsetzen" }
  $answer = if ($STABILITY_REPLAY_MODE) { "C" } else { Read-Host $prompt }
  if ($answer.Trim().ToUpperInvariant() -eq "X") { Stop-ForResume $StepId $Description }
  if ($RedoFromStep -and $answer.Trim().ToUpperInvariant() -eq "R") {
    $null = Reset-StepsFrom -ProducerSteps @($RedoFromStep) -BackupDir (Join-Path $REPAIRS_DIR ("redo_" + $StepId + "_" + (Get-Date -Format "yyyyMMdd_HHmmss")))
    Restart-RunnerAfterRepair ("Korrektur an $StepId -> ab $RedoFromStep neu")
  }
  $checkpointNote = if ($STABILITY_REPLAY_MODE) { "Auto-confirmed for L2 stability replay; no human coding." } else { "Manual checkpoint confirmed by $REVIEWER_NAME" }
  Write-StepSnapshot -StepId $StepId -Status "completed" -Description $Description -ReportFiles $Files -Notes @($checkpointNote)
}

# rc5: automatic rework (Nacharbeit) at review gates - see pipeline_repair.py and Human Action Manual, section W.
$REPAIRABLE_APPLY_STEPS = @("phase1_master","phase2_semantic_candidates","phase2_evidence_atoms","phase2_gate_master","phase3_rq1_extraction","phase3_rq2_extraction","phase3_rq3_extraction","phase3_merged_master")

function Get-SnapshotTime($Snapshot) {
  $t = $Snapshot.timestamp_utc
  if ($t -is [DateTime]) { return $t.ToUniversalTime() }
  return [DateTime]::Parse([string]$t, [Globalization.CultureInfo]::InvariantCulture, [Globalization.DateTimeStyles]::RoundtripKind).ToUniversalTime()
}

function Save-GateForCarryOver {
  param([string]$GateStepId,[string]$InputJsonl,[string]$ReviewFile,[string]$BackupDir,[string]$RepairedIds = "",[string]$OrderPath = "")
  if (-not (Test-Path $ReviewFile) -or -not (Test-Path $InputJsonl)) { return }
  $dir = Join-Path $BackupDir $GateStepId
  New-Item -ItemType Directory -Force -Path $dir | Out-Null
  $oldReview = Join-Path $dir ([IO.Path]::GetFileName($ReviewFile))
  $oldInput = Join-Path $dir ([IO.Path]::GetFileName($InputJsonl))
  Copy-Item $InputJsonl $oldInput -Force
  Move-Item $ReviewFile $oldReview -Force   # the producer (or a conditional creator) writes a fresh workbook for the new content
  $marker = Join-Path $REPAIRS_DIR ("carryover_" + $GateStepId + ".json")
  if (Test-Path $marker) {
    # an earlier carry-over for this gate was not applied yet: keep its decisions as the source
    $prev = Get-Content $marker -Raw | ConvertFrom-Json
    if ((Test-Path ([string]$prev.old_review)) -and (Test-Path ([string]$prev.old_input))) { $oldReview = [string]$prev.old_review; $oldInput = [string]$prev.old_input }
    if (-not $RepairedIds -and $prev.repaired_ids) { $RepairedIds = [string]$prev.repaired_ids; $OrderPath = [string]$prev.order }
  }
  [ordered]@{ gate_step=$GateStepId; old_review=$oldReview; old_input=$oldInput; repaired_ids=$RepairedIds; order=$OrderPath; created_utc=[DateTime]::UtcNow.ToString("o") } |
    ConvertTo-Json | Set-Content -Path $marker -Encoding UTF8
}

# Phase-3 tracks: batch, import and review of one RQ depend on nothing of the other two tracks.
$P3_TRACK_STEPS = [ordered]@{
  rq1 = @("18_rq1_batch","21_rq1_import","22_rq1_review")
  rq2 = @("19_rq2_batch","21_rq2_import","23_rq2_review")
  rq3 = @("20_rq3_batch","21_rq3_import","24_rq3_review")
}

# Steps a reset may leave in place: when every producer is a Phase-3 batch, the batch, import and review
# of the other tracks (and the J7 audit, which reads only RQ1 and RQ3, when neither changes) stay done.
# A/B run 07./08.11.2026: an RQ2 REEXTRACT reset the RQ1 and RQ3 steps as well; their folders were
# rewritten and their gates reopened. Merge and every later step depend on all tracks and are reset.
function Get-TrackKeepSteps([string[]]$ProducerSteps) {
  $batchToTrack = @{}
  foreach ($t in $P3_TRACK_STEPS.Keys) { $batchToTrack[$P3_TRACK_STEPS[$t][0]] = $t }
  $tracks = @()
  foreach ($p in $ProducerSteps) {
    if (-not $batchToTrack.ContainsKey($p)) { return @() }   # a producer outside the Phase-3 batches: linear reset
    $tracks += $batchToTrack[$p]
  }
  $keep = @()
  foreach ($t in $P3_TRACK_STEPS.Keys) { if ($tracks -notcontains $t) { $keep += $P3_TRACK_STEPS[$t] } }
  if (($tracks -notcontains "rq1") -and ($tracks -notcontains "rq3")) { $keep += "21a_j7_primary" }
  return $keep
}

# Invalidate the producing step(s) and every step completed after them (the run is linear, except the
# independent Phase-3 tracks, see Get-TrackKeepSteps); review gates among them keep their decisions
# for a carry-over when they open again.
function Reset-StepsFrom {
  param([string[]]$ProducerSteps,[string]$BackupDir,[string]$ExceptGate = "")
  $times = @()
  foreach ($p in $ProducerSteps) {
    $f = Join-Path $STEP_DIR ($p + ".json")
    if (Test-Path $f) { $times += Get-SnapshotTime (Get-Content $f -Raw | ConvertFrom-Json) }
  }
  if ($times.Count -eq 0) { throw "Nacharbeit: kein abgeschlossener Schritt $($ProducerSteps -join ', ') in $STEP_DIR" }
  $from = ($times | Sort-Object | Select-Object -First 1)
  $stepBackup = Join-Path $BackupDir "steps"
  New-Item -ItemType Directory -Force -Path $stepBackup | Out-Null
  $keep = @(Get-TrackKeepSteps $ProducerSteps)
  $reset = @()
  foreach ($f in @(Get-ChildItem -Path $STEP_DIR -Filter "*.json" -File)) {
    try { $snap = Get-Content $f.FullName -Raw | ConvertFrom-Json } catch { continue }
    if ((Get-SnapshotTime $snap) -lt $from) { continue }
    $id = [string]$snap.step_id
    if ($keep -contains $id) { continue }
    if ($id -and $id -ne $ExceptGate) {
      $gateReview = @($snap.review_files | Where-Object { [string]$_.path -like "*_review.xlsx" } | Select-Object -Last 1)
      $gateInput = @($snap.input_files | Where-Object { [string]$_.path -like "*.jsonl" } | Select-Object -First 1)
      if ($gateReview.Count -gt 0 -and $gateInput.Count -gt 0) {
        Save-GateForCarryOver -GateStepId $id -InputJsonl ([string]$gateInput[0].path) -ReviewFile ([string]$gateReview[0].path) -BackupDir (Join-Path $BackupDir "gates")
      }
    }
    Move-Item $f.FullName (Join-Path $stepBackup $f.Name) -Force
    $txt = [IO.Path]::ChangeExtension($f.FullName, ".txt")
    if (Test-Path $txt) { Move-Item $txt (Join-Path $stepBackup ([IO.Path]::GetFileName($txt))) -Force }
    $reset += $id
  }
  Write-Host ("Invalidiert (laufen erneut, Antworten identischer API-Anfragen werden wiederverwendet): " + ($reset -join ", ")) -ForegroundColor DarkCyan
  return $reset
}

function Restart-RunnerAfterRepair([string]$Reason) {
  $depth = 0
  if ($env:CTIPEDIA_REPAIR_RESTART_DEPTH) { $depth = [int]$env:CTIPEDIA_REPAIR_RESTART_DEPTH }
  if ($depth -ge 25) { Stop-ForResume "repair_restart" "Nacharbeit vorbereitet ($Reason). Bitte den Lauf neu starten." }
  $env:CTIPEDIA_REPAIR_RESTART_DEPTH = [string]($depth + 1)
  Write-Host ""
  Write-Host "NACHARBEIT vorbereitet: $Reason" -ForegroundColor Cyan
  Write-Host "Der Lauf startet jetzt neu und setzt bei den invalidierten Schritten fort (kein Abbruch, kein Handgriff noetig)." -ForegroundColor Cyan
  try { Stop-Transcript | Out-Null } catch { }
  $exe = (Get-Process -Id $PID).Path
  $argList = @("-NoProfile","-ExecutionPolicy","Bypass","-File",$PSCommandPath,"-SkipEnvironmentCheck")
  if ($SnowballWaveDir) { $argList += @("-SnowballWaveDir",$SnowballWaveDir) }
  & $exe @argList
  exit $LASTEXITCODE
}

function Invoke-PendingCarryOver([string]$StepId,[string]$InputJsonl,[string]$ReviewFile) {
  $marker = Join-Path $REPAIRS_DIR ("carryover_" + $StepId + ".json")
  if (-not (Test-Path $marker)) { return }
  $m = Get-Content $marker -Raw | ConvertFrom-Json
  $text = Join-Path $REPAIRS_DIR ($StepId + "_carryover.txt")
  $carryArgs = @((Join-Path $PIPE "pipeline_repair.py"),"carry-review","--old-review",[string]$m.old_review,"--old-input",[string]$m.old_input,
    "--new-review",$ReviewFile,"--new-input",$InputJsonl,"--out-text",$text)
  if ($m.repaired_ids) { $carryArgs += @("--repaired-ids",[string]$m.repaired_ids) }
  Invoke-PythonLogged -StepId ($StepId + "_carryover") -Arguments $carryArgs | Out-Null
  if ($m.order -and (Test-Path ([string]$m.order))) {
    Invoke-PythonLogged -StepId ($StepId + "_repair_outcome") -Arguments @((Join-Path $PIPE "pipeline_repair.py"),"outcome","--order",[string]$m.order,
      "--before",[string]$m.old_input,"--after",$InputJsonl,"--repairs-dir",$REPAIRS_DIR,"--out-text",(Join-Path $REPAIRS_DIR ($StepId + "_repair_outcome.txt"))) | Out-Null
  }
  Move-Item $marker ($marker + ".applied_" + (Get-Date -Format "yyyyMMdd_HHmmss")) -Force
}

# Any re-run of a review gate (input changed after a code change, a reset, a resend) regenerates its
# workbook. The decisions of the last completed pass are archived and carried over for records whose
# content is unchanged. A/B run 07.11.2026: after a re-import with changed code every decision came back
# PENDING. Only fills an empty workbook (decisions made since are never overwritten).
function Get-GateArchiveDir([string]$StepId) { return (Join-Path (Join-Path $REPAIRS_DIR "gate_archive") $StepId) }

function Save-GateArchive([string]$StepId,[string]$InputJsonl,[string]$ReviewFile) {
  if (-not (Test-Path $ReviewFile) -or -not (Test-Path $InputJsonl)) { return }
  $dir = Get-GateArchiveDir $StepId
  New-Item -ItemType Directory -Force -Path $dir | Out-Null
  Copy-Item $ReviewFile (Join-Path $dir "review.xlsx") -Force
  Copy-Item $InputJsonl (Join-Path $dir "input.jsonl") -Force
}

function Invoke-ArchiveCarryOver([string]$StepId,[string]$InputJsonl,[string]$ReviewFile) {
  $dir = Get-GateArchiveDir $StepId
  $oldReview = Join-Path $dir "review.xlsx"; $oldInput = Join-Path $dir "input.jsonl"
  if (-not (Test-Path $oldReview) -or -not (Test-Path $oldInput) -or -not (Test-Path $ReviewFile)) { return }
  if ((Get-Sha256 $oldReview) -eq (Get-Sha256 $ReviewFile)) { return }   # same workbook: nothing was regenerated
  $text = Join-Path $REPAIRS_DIR ($StepId + "_carryover_archive.txt")
  Invoke-PythonLogged -StepId ($StepId + "_carryover_archive") -Arguments @((Join-Path $PIPE "pipeline_repair.py"),"carry-review","--only-if-empty",
    "--old-review",$oldReview,"--old-input",$oldInput,"--new-review",$ReviewFile,"--new-input",$InputJsonl,"--out-text",$text) | Out-Null
  if (Test-Path $text) { Get-Content $text | Select-Object -First 4 | ForEach-Object { Write-Host $_ -ForegroundColor DarkCyan } }
}

# rc6: a packet export made before rc6 (no evidence policy among its inputs) is recomputed once, also
# when an older run is continued with CTIPEDIA_ALLOW_RESUME_WITH_CHANGED_CODE=1
function Reset-IfOlderEvidencePolicy([string]$StepId) {
  $f = Join-Path $STEP_DIR ($StepId + ".json")
  if (-not (Test-Path $f)) { return }
  $snap = Get-Content $f -Raw | ConvertFrom-Json
  if (@($snap.input_files | Where-Object { [string]$_.path -eq $EVIDENCE_POLICY_FILE }).Count -gt 0) { return }
  Write-Host "rc6: $StepId wurde mit aelteren Evidenzgrenzen erzeugt und wird jetzt neu gerechnet (Entscheidungen unveraenderter Records bleiben)." -ForegroundColor Cyan
  $null = Reset-StepsFrom -ProducerSteps @($StepId) -BackupDir (Join-Path $REPAIRS_DIR ("policy_" + $StepId + "_" + (Get-Date -Format "yyyyMMdd_HHmmss")))
}

# rc6: automatic evidence check before every API submit; a gap stops before the API with the records named
function Invoke-EvidenceRetentionCheck {
  param([string]$StepId,[string[]]$Arguments)
  $r = Invoke-PythonLogged -StepId $StepId -AllowFailure -Arguments (@((Join-Path $PIPE "evidence_retention_check.py")) + $Arguments)
  if (@($r.ExitCode)[-1] -ne 0) {
    throw "Evidenz-Pruefung ${StepId}: freigegebene Atome fehlen im Paket (Programmfehler, kein Review-Fall). Details: $(@($r.Log)[-1])"
  }
}

function Invoke-ReviewRepair {
  param([string]$StepId,[string]$ApplyStepId,[string]$InputJsonl,[string]$ReviewFile,[string]$StopJsonl,[switch]$AllowExclude)
  New-Item -ItemType Directory -Force -Path $REPAIRS_DIR | Out-Null
  $planText = Join-Path $REPAIRS_DIR ($StepId + "_plan.txt")
  $planArgs = @((Join-Path $PIPE "pipeline_repair.py"),"plan","--step-id",$ApplyStepId,"--gate-step",$StepId,"--stop-jsonl",$StopJsonl,
    "--repairs-dir",$REPAIRS_DIR,"--max-attempts",[string]$REPAIR_MAX_ATTEMPTS,"--overrides-json",$ATOM_REPAIR_OVERRIDES,"--out-text",$planText)
  if ($AllowExclude) { $planArgs += "--allow-exclude" }
  $plan = Invoke-PythonLogged -StepId ($StepId + "_repair_plan") -AllowFailure -Arguments $planArgs
  if (@($plan.ExitCode)[-1] -ne 0) {
    if (Test-Path $planText) { Get-Content $planText | ForEach-Object { Write-Host $_ -ForegroundColor Yellow } }
    return "escalated"
  }
  $orderPath = (Get-Content (Join-Path (Join-Path $REPAIRS_DIR $StepId) "LATEST_ORDER.txt") -Raw).Trim()
  $order = Get-Content $orderPath -Raw | ConvertFrom-Json
  $attemptDir = [string]$order.attempt_dir
  $ids = Join-Path $attemptDir "repair_ids.txt"
  if (@($order.kinds) -contains "semantic_convert") {
    # rc6: semantic review - REEXTRACT becomes MODIFY + nachgetragene Chunks; applied at once, no restart
    Invoke-PythonLogged -StepId ($StepId + "_repair_convert") -Arguments @((Join-Path $PIPE "pipeline_repair.py"),"convert-semantic","--order",$orderPath,
      "--review-file",$ReviewFile,"--out-text",(Join-Path $attemptDir "convert.txt")) | Out-Null
    return "reapply"
  }
  $batchStep = @{ phase1="03_phase1_batch"; phase2_r2="14b_phase2_round2_export"; rq1="18_rq1_batch"; rq2="19_rq2_batch"; rq3="20_rq3_batch" }
  $batchMerged = @{ phase1=(Join-Path $P1_EXPORT "phase1_openai_batch_results.jsonl"); phase2_r2=(Join-Path $GATE2 "phase2_openai_batch_results.jsonl");
    rq1=(Join-Path $RQ1 "phase3_rq1_batch_results.jsonl"); rq2=(Join-Path $RQ2 "phase3_rq2_batch_results.jsonl"); rq3=(Join-Path $RQ3 "phase3_rq3_batch_results.jsonl") }
  $producers = @()
  if ($order.local_atoms) { $producers += "11_atoms" }
  foreach ($b in @($order.batches)) {
    $b = [string]$b
    $producers += $batchStep[$b]
    $bIds = @(Get-Content (Join-Path $attemptDir ("repair_ids_" + $b + ".txt")) | Where-Object { $_.Trim() })
    $forceFiles = @($batchMerged[$b] + ".force_resend_ids.txt")
    if ($b -eq "phase2_r2") { $forceFiles += (Join-Path $GATE2 "force_round2_ids.txt") }  # full recheck with all atoms
    foreach ($force in $forceFiles) {
      $existing = if (Test-Path $force) { @(Get-Content $force) } else { @() }
      @($existing + $bIds) | Where-Object { $_.Trim() } | Sort-Object -Unique | Set-Content -Path $force -Encoding UTF8
    }
    # rc7: a new repair order is a new attempt even when the request itself is unchanged; the tag gives
    # the resend its own folder (pilot 24: RQ2 attempt 2 found attempt 1's download and sent nothing)
    Set-Content -Path ($batchMerged[$b] + ".force_resend_attempt.txt") -Value (Split-Path $attemptDir -Leaf) -Encoding ASCII
  }
  Save-GateForCarryOver -GateStepId $StepId -InputJsonl $InputJsonl -ReviewFile $ReviewFile -BackupDir (Join-Path $attemptDir "before") -RepairedIds $ids -OrderPath $orderPath
  $null = Reset-StepsFrom -ProducerSteps $producers -BackupDir (Join-Path $attemptDir "invalidated") -ExceptGate $StepId
  Restart-RunnerAfterRepair ("$StepId -> " + ($producers -join ", ") + " fuer " + ((@(Get-Content $ids) | Where-Object { $_.Trim() }) -join ", "))
  return "restarted"
}

function Invoke-ReviewGate {
  param(
    [Parameter(Mandatory=$true)][string]$StepId,
    [Parameter(Mandatory=$true)][string]$InputJsonl,
    [Parameter(Mandatory=$true)][string]$ReviewFile,
    [Parameter(Mandatory=$true)][string]$OutputDir,
    [Parameter(Mandatory=$true)][string]$ApplyStepId,
    [string[]]$Reports = @(),
    [string]$Description = "Manual review",
    [switch]$RequireNoStoppedRecords
  )
  if (Test-StepDone $StepId) { return }
  if (-not (Test-Path $InputJsonl)) { throw "Review input missing: $InputJsonl" }
  if (-not (Test-Path $ReviewFile)) { throw "Review workbook missing: $ReviewFile" }
  # rc5: after a rework, decisions of records with unchanged content come back; repaired records are PENDING
  Invoke-PendingCarryOver -StepId $StepId -InputJsonl $InputJsonl -ReviewFile $ReviewFile
  Invoke-ArchiveCarryOver -StepId $StepId -InputJsonl $InputJsonl -ReviewFile $ReviewFile
  $repairable = $REPAIRABLE_APPLY_STEPS -contains $ApplyStepId
  Open-ReviewFiles ($Reports + $ReviewFile)
  $autoApply = $false
  while ($true) {
    Write-Host ""
    Write-Host $Description -ForegroundColor Yellow
    Write-Host "Bearbeite nur die gelben Reviewer-/Author-Spalten, speichere und schliesse Excel." -ForegroundColor Yellow
    if ($repairable) { Write-Host "Nacharbeit: REEXTRACT + Begruendung (+ optional review_rerun_params) wiederholt den Schritt nur fuer diese Records; der Lauf bricht nicht ab." -ForegroundColor DarkYellow }
    Write-Host "Pflichtfelder/Werte stehen im automatisch geoeffneten *_GUIDE.md; Gesamtanleitung: $HUMAN_ACTION_MANUAL" -ForegroundColor DarkYellow
    $defaultHint = if ($ACCEPT_AUTO_FOR_PENDING_BY_DEFAULT) { "A" } else { "S" }
    $answer = if ($autoApply) { $autoApply = $false; "S" } elseif ($STABILITY_REPLAY_MODE) {
      Write-Host "L2 STABILITY REPLAY: no human coding; accepting deterministic auto recommendations for comparability." -ForegroundColor Magenta
      "A"
    } else {
      Read-Host "[A] offene PENDING-Zeilen automatisch uebernehmen, [S] strikt anwenden, [O] erneut oeffnen, [X] spaeter fortsetzen (Default=$defaultHint)"
    }
    if ([string]::IsNullOrWhiteSpace($answer)) { $answer = $defaultHint }
    $answer = $answer.Trim().ToUpperInvariant()
    if ($answer -eq "X") { Stop-ForResume $StepId $Description }
    if ($answer -eq "O") { Open-ReviewFiles ($Reports + $ReviewFile); continue }
    if ($answer -eq "A") {
      $fillArgs = @((Join-Path $PIPE "fill_pending_review_with_auto.py"),"--review-file",$ReviewFile,"--reviewer-name",$REVIEWER_NAME)
      if ($STABILITY_REPLAY_MODE) { $fillArgs += "--all" }  # L2 replay: no human decisions at all
      Invoke-PythonLogged -StepId ($StepId + "_fill_auto") -Arguments $fillArgs | Out-Null
    }
    if ($answer -notin @("A","S")) { Write-Warning "Unbekannte Eingabe."; continue }
    New-Item -ItemType Directory -Force -Path $OutputDir | Out-Null
    # Exit code 2 = rows still PENDING (for example human_decision_required): reopen and ask again.
    $applyResult = Invoke-PythonLogged -StepId ($StepId + "_apply") -AllowFailure -Arguments @(
      (Join-Path $PIPE "slr_apply_review.py"),
      "--input-jsonl",$InputJsonl,
      "--review-file",$ReviewFile,
      "--step-id",$ApplyStepId,
      "--require-all-reviewed",
      "--output-dir",$OutputDir
    )
    $applyCode = @($applyResult.ExitCode)[-1]
    if (($applyCode -ne 0) -and ($applyCode -ne 2)) {
      # rc4 (F24): a decision that cannot be applied (e.g. ACCEPT on a zero-result record, a missing
      # reason, rc5: invalid review_rerun_params) is shown and the workbook reopens.
      $applyLog = @($applyResult.Log)[-1]
      $errLine = @(Get-Content $applyLog -ErrorAction SilentlyContinue | Where-Object { $_ -match "(Error|SystemExit):" } | Select-Object -Last 1)
      Write-Warning "Review-Entscheidungen nicht anwendbar ($applyCode, $StepId): $errLine"
      Write-Host "Eintrag korrigieren, speichern, schliessen, dann [S] (oder [X] spaeter fortsetzen). Log: $applyLog" -ForegroundColor Yellow
      Open-ReviewFiles @($ReviewFile)
      continue
    }
    $stem = [IO.Path]::GetFileNameWithoutExtension($InputJsonl)
    $reviewed = Join-Path $OutputDir ($stem + "_REVIEWED.jsonl")
    $continue = Join-Path $OutputDir ($stem + "_CONTINUE.jsonl")
    $stop = Join-Path $OutputDir ($stem + "_STOP.jsonl")
    $unmatched = Join-Path $OutputDir ($stem + "_review_unmatched.jsonl")
    $inputCount = Count-Jsonl $InputJsonl
    $reviewedCount = Count-Jsonl $reviewed
    $continueCount = Count-Jsonl $continue
    $stopCount = Count-Jsonl $stop
    $unmatchedCount = Count-Jsonl $unmatched
    # rc4 (F24): slr_apply_review names the cells that keep the gate open and the decisions that stop records
    $openItems = Join-Path $OutputDir ($stem + "_review_open_items.txt")
    if (($unmatchedCount -eq 0) -and ($reviewedCount -eq $inputCount) -and (($continueCount + $stopCount) -eq $inputCount)) {
      $reextract = 0
      if ($stopCount -gt 0) {
        foreach ($line in [IO.File]::ReadLines($stop)) {
          if ([string]::IsNullOrWhiteSpace($line)) { continue }
          if ([string](($line | ConvertFrom-Json).review_current.action) -eq "REEXTRACT") { $reextract++ }
        }
      }
      $needsRepair = ($stopCount -gt 0) -and ($RequireNoStoppedRecords -or ($repairable -and $reextract -gt 0))
      if ($needsRepair) {
        if (Test-Path $openItems) { Get-Content $openItems | ForEach-Object { Write-Host $_ -ForegroundColor Yellow } }
        if ($reextract -gt 0) {
          Write-Host "$reextract Record(s) mit REEXTRACT. [R] = Nacharbeit jetzt automatisch: Schritt nur fuer diese Records wiederholen, abhaengige Schritte neu, Review wieder oeffnen." -ForegroundColor Cyan
          $choice = if ($STABILITY_REPLAY_MODE) { "R" } else { Read-Host "[R] Nacharbeit ausfuehren, [O] Workbook oeffnen und Entscheidung aendern, [X] spaeter fortsetzen (Default=R)" }
          if ([string]::IsNullOrWhiteSpace($choice)) { $choice = "R" }
          $choice = $choice.Trim().ToUpperInvariant()
          if ($choice -eq "X") { Stop-ForResume $StepId $Description }
          if ($choice -eq "R") {
            $repairResult = Invoke-ReviewRepair -StepId $StepId -ApplyStepId $ApplyStepId -InputJsonl $InputJsonl -ReviewFile $ReviewFile -StopJsonl $stop -AllowExclude:(-not $RequireNoStoppedRecords)
            if ($repairResult -eq "reapply") { $autoApply = $true; continue }
            # only reached when no repair order could be made (escalation): the reasons were printed
            if ($STABILITY_REPLAY_MODE) { throw "L2 replay: rework escalated at $StepId (see $REPAIRS_DIR); no human decision available in replay mode." }
          }
        } else {
          Write-Host "Dieses Gate entfernt Records nicht still (EXCLUDE: $stopCount). Bewusst entscheiden: ACCEPT/MODIFY mit Begruendung, REEXTRACT fuer Nacharbeit." -ForegroundColor Yellow
        }
        Write-Host "Entscheidungen anpassen, speichern, schliessen, dann [S]. Details: $openItems" -ForegroundColor Yellow
        Open-ReviewFiles @($ReviewFile)
        continue
      }
      Write-StepSnapshot -StepId $StepId -Status "completed" -Description $Description `
        -Inputs @($InputJsonl) -Outputs @($reviewed,$continue,$stop,$unmatched) -ReviewFiles @($ReviewFile) -ReportFiles $Reports `
        -Metrics @{ input=$inputCount; reviewed=$reviewedCount; continue=$continueCount; stop=$stopCount; unmatched=$unmatchedCount }
      Save-GateArchive -StepId $StepId -InputJsonl $InputJsonl -ReviewFile $ReviewFile
      if ($UPDATE_LIVE_REVIEW_WORKBOOK_AFTER_EACH_GATE) { Build-PipelineReviewBundle -Live }
      return
    }
    Write-Warning "Review unvollstaendig: input=$inputCount reviewed=$reviewedCount continue=$continueCount stop=$stopCount unmatched=$unmatchedCount"
    if (Test-Path $openItems) { Get-Content $openItems | ForEach-Object { Write-Host $_ -ForegroundColor Yellow } }
    Write-Host "Offene Zeilen entscheiden (human_decision_required=true fuellt [A] nie aus), speichern, schliessen, dann [S]. Details: $openItems" -ForegroundColor Yellow
    Open-ReviewFiles @($ReviewFile)
  }
}

function New-EffectiveIdFile([string]$Master,[string]$OriginalIds,[string]$Output) {
  $keep = @{}
  Get-Content $Master | ForEach-Object {
    if (-not [string]::IsNullOrWhiteSpace($_)) {
      $o = $_ | ConvertFrom-Json
      if ($o.record_id) { $keep[[string]$o.record_id] = $true }
    }
  }
  $ordered = @()
  if (Test-Path $OriginalIds) {
    foreach ($id in Get-Content $OriginalIds) {
      $v = $id.Trim()
      if ($v -and $keep.ContainsKey($v)) { $ordered += $v }
    }
  } else { $ordered = $keep.Keys | Sort-Object }
  $ordered | Set-Content -Path $Output -Encoding UTF8
  return $ordered.Count
}

function Invoke-CTIBatchCore {
  param(
    [Parameter(Mandatory=$true)][string]$StepId,
    [Parameter(Mandatory=$true)][string]$InputJsonl,
    [Parameter(Mandatory=$true)][string]$MergedOutput,
    [Parameter(Mandatory=$true)][string]$JobPrefix
  )
  if (-not (Test-Path $InputJsonl)) { throw "Batch input not found: $InputJsonl" }

  Invoke-PythonLogged -StepId ($StepId + "_dryrun") -Arguments @(
    (Join-Path $PIPE "run_openai_batch_parts_orchestrator.py"),
    "--input-jsonl",$InputJsonl,"--job-prefix",$JobPrefix,"--merged-output",$MergedOutput,
    "--max-est-input-tokens",[string]$BATCH_MAX_EST_TOKENS,"--poll-seconds",[string]$BATCH_POLL_SECONDS,
    "--max-poll-hours",[string]$BATCH_MAX_POLL_HOURS,"--dry-run"
  ) | Out-Null

  $result = Invoke-PythonLogged -StepId $StepId -AllowFailure -ShowProgress -Arguments @(
    (Join-Path $PIPE "run_openai_batch_parts_orchestrator.py"),
    "--input-jsonl",$InputJsonl,"--job-prefix",$JobPrefix,"--merged-output",$MergedOutput,
    "--max-est-input-tokens",[string]$BATCH_MAX_EST_TOKENS,"--poll-seconds",[string]$BATCH_POLL_SECONDS,
    "--max-poll-hours",[string]$BATCH_MAX_POLL_HOURS,
    "--max-concurrent-parts",[string]$BATCH_MAX_CONCURRENT_PARTS,"--max-inflight-est-tokens",[string]$BATCH_MAX_INFLIGHT_EST_TOKENS
  )

  $successFiles = [System.Collections.Generic.List[string]]::new()
  $stem = [IO.Path]::GetFileNameWithoutExtension($MergedOutput)
  $dir = Split-Path $MergedOutput -Parent
  $partial = Join-Path $dir ($stem + "_PARTIAL.jsonl")
  $retryInput = Join-Path $dir ($stem + "_retry_requests.jsonl")
  if (Test-Path $partial) { $successFiles.Add($partial) }

  if (($result.ExitCode -ne 0) -or (-not (Test-Path $MergedOutput))) {
    # 21.11.2026 (full run): a retry round that an earlier start already finished (its result or its own retry requests
    # exist) does not count against the rounds of this start. Before, a restart after BATCH_MAX_RETRY_ROUNDS rounds with
    # expired batches resumed the same finished rounds, sent nothing new and stopped again at the reconciliation.
    $roundLimit = $BATCH_MAX_RETRY_ROUNDS; $retryDone = $false
    for ($round=1; $round -le $roundLimit; $round++) {
      if ((Count-Jsonl $retryInput) -eq 0) { $retryDone = $true; break }
      $retryMerged = Join-Path $dir ($stem + ("_retry_{0:D2}_results.jsonl" -f $round))
      $retryJob = $JobPrefix + ("_retry_{0:D2}" -f $round)
      $finishedBefore = (Test-Path $retryMerged) -or (Test-Path (Join-Path $dir ([IO.Path]::GetFileNameWithoutExtension($retryMerged) + "_retry_requests.jsonl")))
      if ($finishedBefore) {
        $roundLimit++
        Write-Host "Batch ${JobPrefix}: retry round $round was finished by an earlier start; its results are reused, it does not count as a new round." -ForegroundColor DarkGray
      } else {
        Write-Warning "Batch $JobPrefix has failed/missing requests. Automatic retry round $round starts."
      }
      $rr = Invoke-PythonLogged -StepId ($StepId + ("_retry_{0:D2}" -f $round)) -AllowFailure -ShowProgress -Arguments @(
        (Join-Path $PIPE "run_openai_batch_parts_orchestrator.py"),
        "--input-jsonl",$retryInput,"--job-prefix",$retryJob,"--merged-output",$retryMerged,
        "--max-est-input-tokens",[string]$BATCH_MAX_EST_TOKENS,"--poll-seconds",[string]$BATCH_POLL_SECONDS,
        "--max-poll-hours",[string]$BATCH_MAX_POLL_HOURS,
        "--max-concurrent-parts",[string]$BATCH_MAX_CONCURRENT_PARTS,"--max-inflight-est-tokens",[string]$BATCH_MAX_INFLIGHT_EST_TOKENS
      )
      if (Test-Path $retryMerged) { $successFiles.Add($retryMerged); $retryDone = $true; break }
      $retryStem = [IO.Path]::GetFileNameWithoutExtension($retryMerged)
      $retryPartial = Join-Path $dir ($retryStem + "_PARTIAL.jsonl")
      $nextRetry = Join-Path $dir ($retryStem + "_retry_requests.jsonl")
      if (Test-Path $retryPartial) { $successFiles.Add($retryPartial) }
      $retryInput = $nextRetry
    }
    $stillOpen = if ($retryDone) { 0 } else { Count-Jsonl $retryInput }
    if ($stillOpen -gt 0) {
      Write-Warning ("Batch ${JobPrefix}: $stillOpen request(s) still without an answer after $BATCH_MAX_RETRY_ROUNDS new retry round(s) of this start " +
        "(often expired batches). Start the run again (no code change needed): the answers so far are kept and the rest goes out in new rounds.")
    }
    if ($successFiles.Count -gt 0) {
      $reconcileArgs = [System.Collections.Generic.List[string]]::new()
      $reconcileArgs.Add((Join-Path $PIPE "reconcile_batch_retry_outputs.py"))
      $reconcileArgs.Add("--input-jsonl"); $reconcileArgs.Add($InputJsonl)
      foreach ($sf in $successFiles) { $reconcileArgs.Add("--success-jsonl"); $reconcileArgs.Add($sf) }
      $reconcileArgs.Add("--output"); $reconcileArgs.Add($MergedOutput); $reconcileArgs.Add("--json")
      Invoke-PythonLogged -StepId ($StepId + "_reconcile") -Arguments $reconcileArgs.ToArray() | Out-Null
    }
  }

  $coverage = $MergedOutput + ".coverage.json"
  if (-not (Test-Path $MergedOutput)) { throw "Canonical merged batch output missing after retries: $MergedOutput" }
  if (-not (Test-Path $coverage)) { throw "Batch coverage file missing: $coverage" }
  $cov = Get-Content $coverage -Raw | ConvertFrom-Json
  if (-not $cov.strict_pass) { throw "Batch coverage is not strict PASS: $coverage" }
  if ([int]$cov.expected_requests -ne [int]$cov.success_requests) { throw "Batch request coverage mismatch: $coverage" }
  return $cov
}

# rc5: a batch step that runs again after a repair sends only what changed or was ordered for rework.
# Identical requests (same custom_id and byte-identical request line, compared with the request snapshot
# of the earlier completion) reuse their earlier successful response; forced records
# (<merged>.force_resend_ids.txt, written by a repair order) always go to the API again.
function Invoke-CTIBatch {
  param(
    [Parameter(Mandatory=$true)][string]$StepId,
    [Parameter(Mandatory=$true)][string]$InputJsonl,
    [Parameter(Mandatory=$true)][string]$MergedOutput,
    [Parameter(Mandatory=$true)][string]$JobPrefix
  )
  if (Test-StepDone $StepId) { return }
  if (-not (Test-Path $InputJsonl)) { throw "Batch input not found: $InputJsonl" }
  $requestSnapshot = $MergedOutput + ".request_snapshot.jsonl"
  $force = $MergedOutput + ".force_resend_ids.txt"
  $metrics = @{}
  if ($BATCH_REUSE_IDENTICAL_REQUESTS -and (Test-Path $MergedOutput)) {
    $snapArg = $null
    if (Test-Path $requestSnapshot) { $snapArg = $requestSnapshot }
    elseif (Test-Path ($MergedOutput + ".coverage.json")) {
      # completed before rc5: the earlier results belong to this exact input when the coverage names its hash
      $prevCov = Get-Content ($MergedOutput + ".coverage.json") -Raw | ConvertFrom-Json
      if ([string]$prevCov.input_sha256 -eq (Get-Sha256 $InputJsonl)) { $snapArg = $InputJsonl }
    }
    $work = Join-Path (Split-Path $MergedOutput -Parent) "_resend"
    New-Item -ItemType Directory -Force -Path $work | Out-Null
    $reusedTmp = Join-Path $work "reused_results.tmp.jsonl"
    $pendingTmp = Join-Path $work "pending_requests.tmp.jsonl"
    $reuseArgs = @((Join-Path $PIPE "pipeline_repair.py"),"batch-reuse","--input-jsonl",$InputJsonl,"--previous-results",$MergedOutput,"--reused-out",$reusedTmp,"--pending-out",$pendingTmp)
    if ($snapArg) { $reuseArgs += @("--snapshot",$snapArg) }
    if (Test-Path $force) { $reuseArgs += @("--force-ids",$force) }
    Invoke-PythonLogged -StepId ($StepId + "_reuse") -Arguments $reuseArgs | Out-Null
    $reusedCount = Count-Jsonl $reusedTmp
    $pendingCount = Count-Jsonl $pendingTmp
    $successFiles = @()
    if ($reusedCount -gt 0) {
      $reusedStable = Join-Path $work ("reused_" + (Get-Sha256 $reusedTmp).Substring(0,12) + ".jsonl")
      Copy-Item $reusedTmp $reusedStable -Force
      $successFiles += $reusedStable
    }
    Write-Host "Batch ${StepId}: $pendingCount Anfrage(n) an die API, $reusedCount identische Anfrage(n) mit vorhandener Antwort" -ForegroundColor Cyan
    if ($pendingCount -gt 0) {
      if ([string]::IsNullOrWhiteSpace($env:OPENAI_API_KEY)) { throw "OPENAI_API_KEY is not set." }
      # same pending set after an interruption = same folder, the orchestrator resumes; rc7: a repair order
      # (attempt tag) gets a folder of its own, so an unchanged request is really sent again
      $hFull = Get-Sha256 $pendingTmp
      $attemptTag = $MergedOutput + ".force_resend_attempt.txt"
      if (Test-Path $attemptTag) { $hFull = Get-TextSha256 ($hFull + "|" + (Get-Content $attemptTag -Raw).Trim()) }
      $h = $hFull.Substring(0,12)
      $pDir = Join-Path $work ("resend_" + $h)
      New-Item -ItemType Directory -Force -Path $pDir | Out-Null
      $pIn = Join-Path $pDir ("resend_requests_" + $h + ".jsonl")
      if (-not (Test-Path $pIn)) { Copy-Item $pendingTmp $pIn -Force }
      $pOut = Join-Path $pDir ("resend_results_" + $h + ".jsonl")
      $null = Invoke-CTIBatchCore -StepId ($StepId + "_resend") -InputJsonl $pIn -MergedOutput $pOut -JobPrefix ($JobPrefix + "_r" + $h.Substring(0,6))
      $successFiles += $pOut
    }
    $prevDir = Join-Path $work ("previous_" + (Get-Date -Format "yyyyMMdd_HHmmss"))
    New-Item -ItemType Directory -Force -Path $prevDir | Out-Null
    foreach ($f in @($MergedOutput,($MergedOutput + ".coverage.json"),$requestSnapshot)) { if (Test-Path $f) { Copy-Item $f $prevDir -Force } }
    $reconcileArgs = @((Join-Path $PIPE "reconcile_batch_retry_outputs.py"),"--input-jsonl",$InputJsonl)
    foreach ($sf in $successFiles) { $reconcileArgs += @("--success-jsonl",$sf) }
    $reconcileArgs += @("--output",$MergedOutput,"--json")
    Invoke-PythonLogged -StepId ($StepId + "_reuse_reconcile") -Arguments $reconcileArgs | Out-Null
    if (Test-Path $force) { Move-Item $force (Join-Path $prevDir "force_resend_ids.txt") -Force }
    $doneTag = $MergedOutput + ".force_resend_attempt.txt"
    if (Test-Path $doneTag) { Move-Item $doneTag (Join-Path $prevDir "force_resend_attempt.txt") -Force }
    Copy-Item ([IO.Path]::ChangeExtension($pendingTmp, ".reuse_report.json")) (Join-Path $prevDir "reuse_report.json") -Force -ErrorAction SilentlyContinue
    $cov = Get-Content ($MergedOutput + ".coverage.json") -Raw | ConvertFrom-Json
    if (-not $cov.strict_pass) { throw "Batch coverage is not strict PASS after reuse: $MergedOutput" }
    $metrics = @{ reused=$reusedCount; resent=$pendingCount }
  } else {
    if ([string]::IsNullOrWhiteSpace($env:OPENAI_API_KEY)) { throw "OPENAI_API_KEY is not set." }
    $cov = Invoke-CTIBatchCore -StepId $StepId -InputJsonl $InputJsonl -MergedOutput $MergedOutput -JobPrefix $JobPrefix
  }
  Copy-Item $InputJsonl $requestSnapshot -Force
  $coverage = $MergedOutput + ".coverage.json"
  Write-StepSnapshot -StepId $StepId -Status "completed" -Description "Coverage-safe OpenAI Batch" `
    -Inputs @($InputJsonl) -Outputs @($MergedOutput,$coverage) `
    -Metrics (@{ expected=[int]$cov.expected_requests; success=[int]$cov.success_requests; failed=[int]$cov.failed_requests; missing=[int]$cov.missing_requests } + $metrics)
}

function ConvertTo-ProcessArgumentString([string[]]$Arguments) {
  # one command line for Start-Process, quoted by the Windows rules (CommandLineToArgvW); .NET parses it the same way on Linux
  ($Arguments | ForEach-Object {
    $a = [string]$_
    if ($a -eq "") { '""' }
    elseif ($a -notmatch '[\s"]') { $a }
    else { '"' + (($a -replace '(\\*)"', '$1$1\"') -replace '(\\+)$', '$1$1') + '"' }
  }) -join ' '
}

# 16.11.2026 (S500): RQ1, RQ2 and RQ3 do not depend on each other, but their batch steps ran one after the other,
# so RQ2 and RQ3 (180 requests each) waited for hours behind the last RQ1 part. Now the batches of all steps given
# here run side by side: one orchestrator per step in the background (--no-merge, its own log and progress file),
# progress shown here. The batch steps afterwards (Invoke-CTIBatch, unchanged) find the downloads, merge, run the
# retry rounds and write their snapshots. Not started here: a step already done, and a step that runs again after
# a repair (it sends only changed requests). Each orchestrator locks its work folder, so a later call of the same
# batch waits for it instead of touching the same parts. The queue budget (BATCH_MAX_INFLIGHT_EST_TOKENS) is split.
function Invoke-CTIBatchParallel {
  param([Parameter(Mandatory=$true)][object[]]$Specs)
  $todo = @($Specs | Where-Object { (Test-Path $_.InputJsonl) -and (-not ($BATCH_REUSE_IDENTICAL_REQUESTS -and (Test-Path $_.MergedOutput))) -and (-not (Test-StepDone $_.StepId)) })
  if ($todo.Count -lt 2) { return }
  if ([string]::IsNullOrWhiteSpace($env:OPENAI_API_KEY)) { throw "OPENAI_API_KEY is not set." }
  $orch = Join-Path $PIPE "run_openai_batch_parts_orchestrator.py"
  $budget = if ($BATCH_MAX_INFLIGHT_EST_TOKENS -gt 0) { [int][Math]::Floor($BATCH_MAX_INFLIGHT_EST_TOKENS / $todo.Count) } else { 0 }
  $running = @()
  foreach ($s in $todo) {
    Invoke-PythonLogged -StepId ($s.StepId + "_dryrun") -Arguments @(
      $orch,"--input-jsonl",$s.InputJsonl,"--job-prefix",$s.JobPrefix,"--merged-output",$s.MergedOutput,
      "--max-est-input-tokens",[string]$BATCH_MAX_EST_TOKENS,"--poll-seconds",[string]$BATCH_POLL_SECONDS,
      "--max-poll-hours",[string]$BATCH_MAX_POLL_HOURS,"--dry-run"
    ) | Out-Null
    $out = Join-Path $LOG_DIR ($s.StepId + "_parallel.log")
    $err = Join-Path $LOG_DIR ($s.StepId + "_parallel.err.log")
    $progress = Join-Path $LOG_DIR ($s.StepId + "_progress.txt")
    $argList = @("-u",$orch,"--input-jsonl",$s.InputJsonl,"--job-prefix",$s.JobPrefix,"--merged-output",$s.MergedOutput,
      "--max-est-input-tokens",[string]$BATCH_MAX_EST_TOKENS,"--poll-seconds",[string]$BATCH_POLL_SECONDS,
      "--max-poll-hours",[string]$BATCH_MAX_POLL_HOURS,"--max-concurrent-parts",[string]$BATCH_MAX_CONCURRENT_PARTS,
      "--max-inflight-est-tokens",[string]$budget,"--progress-file",$progress,"--no-merge")
    $proc = Start-Process -FilePath $PYTHON -ArgumentList (ConvertTo-ProcessArgumentString $argList) -RedirectStandardOutput $out -RedirectStandardError $err -NoNewWindow -PassThru
    $null = $proc.Handle  # keeps the exit code readable after the process has ended
    $running += [pscustomobject]@{ StepId=$s.StepId; Process=$proc; Out=$out; Err=$err; Progress=$progress; Shown=@{} }
  }
  Write-Host ""
  Write-Host ("Batches laufen parallel: " + (($running | ForEach-Object { $_.StepId }) -join ", ") + ". Fortschritt erscheint hier; Details: $LOG_DIR\<Schritt>_parallel.log") -ForegroundColor Cyan
  $pause = if ($env:CTIPEDIA_BATCH_PARALLEL_WAIT_SECONDS) { [int]$env:CTIPEDIA_BATCH_PARALLEL_WAIT_SECONDS } else { 30 }
  $lastBeat = Get-Date
  while ($true) {
    $open = @($running | Where-Object { -not $_.Process.HasExited })
    foreach ($e in $running) {
      $lines = @()
      try { if (Test-Path $e.Progress) { $lines = @(Get-Content $e.Progress -ErrorAction Stop) } } catch { $lines = @() }
      foreach ($line in $lines) {
        $text = ([string]$line) -replace '^\d\d:\d\d ', ''
        if ($text -match '^\[progress\]') { Show-BatchProgressLine $e.StepId $text }
        elseif (-not $e.Shown.ContainsKey([string]$line)) { $e.Shown[[string]$line] = $true; Show-BatchProgressLine $e.StepId $text }
      }
    }
    if ($open.Count -eq 0) { break }
    if (((Get-Date) - $lastBeat).TotalMinutes -ge 30) {
      Write-Host ("  {0} noch offen: {1}" -f (Get-Date -Format "HH:mm"), (($open | ForEach-Object { $_.StepId }) -join ", ")) -ForegroundColor DarkCyan
      $lastBeat = Get-Date
    }
    Start-Sleep -Seconds $pause
  }
  foreach ($e in $running) {
    $e.Process.WaitForExit()
    $code = $e.Process.ExitCode
    if ($code -eq 0) {
      Write-Host "  $($e.StepId): alle Teile heruntergeladen" -ForegroundColor Green
    } else {
      # not fatal: the batch step itself resumes from the same work folder (expired parts, retry rounds, stops)
      Write-Warning "$($e.StepId): paralleler Batch endete mit Code $code; der Schritt setzt dort fort. Log: $($e.Out)"
      try { Get-Content $e.Err -Tail 5 -ErrorAction Stop | ForEach-Object { Write-Host "    $_" -ForegroundColor DarkYellow } } catch { }
    }
  }
}

function Write-ColabHandoff {
  New-Item -ItemType Directory -Force -Path $COLAB_UPLOAD,$COLAB_RETURN | Out-Null
  $files = @(
    @{Source=(Join-Path $CHUNKS_READY "phase2_fulltext_chunks_READY.jsonl");Name="phase2_fulltext_chunks_READY.jsonl"},
    @{Source=(Join-Path $PIPE "phase2_build_semantic_windows.py");Name="phase2_build_semantic_windows.py"},
    @{Source=(Join-Path $PIPE "slr_review.py");Name="slr_review.py"},
    @{Source=(Join-Path $PIPE "pipeline_contracts.py");Name="pipeline_contracts.py"},
    @{Source=(Join-Path $PIPE "review_guides.py");Name="review_guides.py"},
    @{Source=(Join-Path $PIPE "human_guides.py");Name="human_guides.py"},  # rc6: imported by slr_review / review_guides
    @{Source=(Join-Path $PIPE "slr_validate.py");Name="slr_validate.py"},
    @{Source=(Join-Path $PIPE "slr_core.py");Name="slr_core.py"},
    @{Source=(Join-Path $PIPE "slr_models.py");Name="slr_models.py"},
    @{Source=$CONFIG;Name="semantic_retrieval_config_v4.json"},
    @{Source=(Join-Path $PIPE "COLAB_RUN_SEMANTIC_V4.py");Name="COLAB_RUN_SEMANTIC_V4.py"},
    # 28.11.2026 (full run): notebook cell 5c finishes a complete checkpoint without GPU and with little memory
    @{Source=(Join-Path $PIPE "colab_finalize_semantic.py");Name="colab_finalize_semantic.py"}
  )
  foreach ($f in $files) {
    if (-not (Test-Path $f.Source)) { throw "Colab handoff source missing: $($f.Source)" }
    Copy-Item $f.Source (Join-Path $COLAB_UPLOAD $f.Name) -Force
  }
  [ordered]@{
    embedding_model=$EMBEDDING_MODEL; reranker_model=$RERANKER_MODEL;
    raw_top_k=$SEMANTIC_RAW_TOP_K; rerank_top_k=$SEMANTIC_RERANK_TOP_K;
    max_candidates_per_record=$SEMANTIC_MAX_CANDIDATES;
    encode_batch_size=$SEMANTIC_ENCODE_BATCH_SIZE; rerank_batch_size=$SEMANTIC_RERANK_BATCH_SIZE;
    rerank_calls=$SEMANTIC_RERANK_CALLS
  } | ConvertTo-Json | Set-Content (Join-Path $COLAB_UPLOAD "colab_job_config.json") -Encoding UTF8
  $colabInstructions = @"
CTIpedia Colab Handoff
1. Open notebooks/CTIpedia_Semantic_Retrieval_Colab.ipynb in Google Colab with a GPU runtime.
2. In the notebook, upload every file from this UPLOAD_TO_COLAB folder.
3. Run the notebook cells in order. It validates the handoff and creates RETURN_FROM_COLAB.zip.
4. Download and extract RETURN_FROM_COLAB.zip into:
   $COLAB_RETURN
5. Return to the PowerShell window and press Enter, or close it and double-click the launcher again.
"@
  $colabInstructions | Set-Content -LiteralPath (Join-Path $HANDOFF "COLAB_INSTRUCTIONS.txt") -Encoding UTF8
}

function Receive-ColabResults {
  # 19.11.2026 (full run): the score matrix (about 15-20 GB, read by no later step) stays in Colab and in the Drive
  # checkpoint; its manifest (size, SHA-256, rows) comes back instead. A returned matrix is still taken over.
  $required = @(
    "phase2_semantic_candidates.jsonl",
    "phase2_semantic_score_matrix_MANIFEST.json",
    "phase2_semantic_candidates_flat.xlsx",
    "phase2_semantic_candidates_report.xlsx",
    "phase2_semantic_candidates_review.xlsx",
    "phase2_semantic_candidates_review_REVIEW_GUIDE.md",
    "phase2_semantic_candidates_validation_summary.json"
  )
  while ($true) {
    $missing = @($required | Where-Object { -not (Test-Path (Join-Path $COLAB_RETURN $_)) })
    if ($missing.Count -eq 0) { break }
    Write-ColabHandoff
    Open-ReviewFiles @($COLAB_UPLOAD,$COLAB_RETURN,(Join-Path $HANDOFF "COLAB_INSTRUCTIONS.txt"))
    Write-Host ""
    Write-Host "COLAB CHECKPOINT" -ForegroundColor Magenta
    Write-Host "Instructions: $(Join-Path $HANDOFF 'COLAB_INSTRUCTIONS.txt')" -ForegroundColor DarkYellow
    Write-Host "Upload folder: $COLAB_UPLOAD" -ForegroundColor DarkYellow
    Write-Host "Return folder: $COLAB_RETURN" -ForegroundColor DarkYellow
    Write-Host "Missing returned files: $($missing -join ', ')" -ForegroundColor Yellow
    $answer = Read-Host "Put files into RETURN_FROM_COLAB. [R] recheck, [X] close and resume later"
    if ($answer.Trim().ToUpperInvariant() -eq "X") { Stop-ForResume "09_colab_semantic_handoff" "Waiting for Colab semantic outputs" }
  }
  New-Item -ItemType Directory -Force -Path (Join-Path $SEM "review"),(Join-Path $SEM "validation") | Out-Null
  Copy-Item (Join-Path $COLAB_RETURN "phase2_semantic_candidates.jsonl") (Join-Path $SEM "phase2_semantic_candidates.jsonl") -Force
  Copy-Item (Join-Path $COLAB_RETURN "phase2_semantic_score_matrix_MANIFEST.json") (Join-Path $SEM "phase2_semantic_score_matrix_MANIFEST.json") -Force
  $semMatrix = Join-Path $SEM "phase2_semantic_score_matrix.jsonl"
  if (Test-Path (Join-Path $COLAB_RETURN "phase2_semantic_score_matrix.jsonl")) { Copy-Item (Join-Path $COLAB_RETURN "phase2_semantic_score_matrix.jsonl") $semMatrix -Force }
  elseif (Test-Path $semMatrix) { Remove-Item $semMatrix -Force }  # a matrix of an earlier handoff must not stand next to this result
  Copy-Item (Join-Path $COLAB_RETURN "phase2_semantic_candidates_flat.xlsx") (Join-Path $SEM "phase2_semantic_candidates_flat.xlsx") -Force
  Copy-Item (Join-Path $COLAB_RETURN "phase2_semantic_candidates_report.xlsx") (Join-Path $SEM "phase2_semantic_candidates_report.xlsx") -Force
  Copy-Item (Join-Path $COLAB_RETURN "phase2_semantic_candidates_review.xlsx") (Join-Path $SEM "review\phase2_semantic_candidates_review.xlsx") -Force
  Copy-Item (Join-Path $COLAB_RETURN "phase2_semantic_candidates_review_REVIEW_GUIDE.md") (Join-Path $SEM "review\phase2_semantic_candidates_review_REVIEW_GUIDE.md") -Force
  Copy-Item (Join-Path $COLAB_RETURN "phase2_semantic_candidates_validation_summary.json") (Join-Path $SEM "validation\phase2_semantic_candidates_validation_summary.json") -Force
  $sum = Get-Content (Join-Path $SEM "validation\phase2_semantic_candidates_validation_summary.json") -Raw | ConvertFrom-Json
  if ([int]$sum.invalid -ne 0) { throw "Colab semantic validation invalid=$($sum.invalid)" }
  $inputCount = Count-Jsonl (Join-Path $CHUNKS_READY "phase2_fulltext_chunks_READY.jsonl")
  $semCount = Count-Jsonl (Join-Path $SEM "phase2_semantic_candidates.jsonl")
  if ($inputCount -ne $semCount) { throw "Semantic record count mismatch: chunks=$inputCount semantic=$semCount" }
  $matrixManifest = Get-Content (Join-Path $SEM "phase2_semantic_score_matrix_MANIFEST.json") -Raw | ConvertFrom-Json
  if ([int64]$matrixManifest.rows -ne [int64]$semCount) { throw "Score-matrix manifest: rows=$($matrixManifest.rows), semantic records=$semCount (handoff and return do not belong together)" }
  Write-StepSnapshot -StepId "09_colab_semantic_handoff" -Status "completed" -Description "Colab semantic outputs received and validated" `
    -Inputs @((Join-Path $CHUNKS_READY "phase2_fulltext_chunks_READY.jsonl")) `
    -Outputs @((Join-Path $SEM "phase2_semantic_candidates.jsonl"),(Join-Path $SEM "phase2_semantic_score_matrix_MANIFEST.json"),$(if (Test-Path $semMatrix) { $semMatrix })) `
    -Metrics @{ chunks=$inputCount; semantic_records=$semCount; invalid=[int]$sum.invalid; score_matrix_bytes=[int64]$matrixManifest.bytes; score_matrix_returned=[bool]$matrixManifest.returned }
}

function Test-GrobidAlive {
  try {
    $r = Invoke-WebRequest -Uri ($GROBID_URL.TrimEnd("/") + "/api/isalive") -UseBasicParsing -TimeoutSec 3
    return ($r.StatusCode -eq 200 -and ([string]$r.Content) -match "true")
  } catch { return $false }
}

function Test-DockerDaemon {
  if (-not (Get-Command docker -ErrorAction SilentlyContinue)) { return $false }
  $previousErrorActionPreference = $ErrorActionPreference
  try {
    $ErrorActionPreference = "Continue"
    & docker info 2>&1 | Out-Null
    return ($LASTEXITCODE -eq 0)
  } catch { return $false }
  finally { $ErrorActionPreference = $previousErrorActionPreference }
}

function Resolve-GrobidStageMode {
  # Mode for grobid_stage.py on this start: "service" (GROBID answers) or "colab" (handoff).
  if ($GROBID_STAGE_MODE -eq "colab") { return "colab" }
  if (Test-GrobidAlive) { return "service" }
  $defaultUrl = $GROBID_URL -match "^https?://(localhost|127\.0\.0\.1):8070/?$"
  if ($START_GROBID_WITH_DOCKER -and $defaultUrl -and (Test-DockerDaemon)) {
    Write-Host "GROBID laeuft nicht - starte $GROBID_IMAGE mit Docker (erster Start laedt ca. 500 MB)." -ForegroundColor DarkYellow
    $previousErrorActionPreference = $ErrorActionPreference
    try {
      $ErrorActionPreference = "Continue"
      & docker run -d --rm --init --ulimit core=0 -p 8070:8070 --name ctipedia-grobid $GROBID_IMAGE 2>&1 | Out-Null
    } finally { $ErrorActionPreference = $previousErrorActionPreference }
    $deadline = (Get-Date).AddMinutes(5)
    while (-not (Test-GrobidAlive) -and (Get-Date) -lt $deadline) { Start-Sleep -Seconds 3 }
    if (Test-GrobidAlive) { return "service" }
    Write-Warning "Der GROBID-Container antwortet nicht unter $GROBID_URL."
  }
  if ($GROBID_STAGE_MODE -eq "service") {
    throw "GROBID ist unter $GROBID_URL nicht erreichbar (CTIPEDIA_GROBID_STAGE_MODE=service). Docker Desktop starten oder: docker run --rm --init --ulimit core=0 -p 8070:8070 $GROBID_IMAGE"
  }
  Write-Host "Kein lokales GROBID (Docker nicht verfuegbar): GROBID laeuft ueber Colab." -ForegroundColor DarkYellow
  return "colab"
}

function Invoke-GrobidStage {
  param(
    [Parameter(Mandatory=$true)][string]$StepId,
    [Parameter(Mandatory=$true)][string]$InputJsonl,
    [Parameter(Mandatory=$true)][string]$OutputDir,
    [Parameter(Mandatory=$true)][string]$HandoffDir,
    [Parameter(Mandatory=$true)][string]$Select,
    [Parameter(Mandatory=$true)][string]$StageLabel
  )
  if (Test-StepDone $StepId) { return }
  if (-not (Test-Path $InputJsonl)) { throw "GROBID stage input missing: $InputJsonl" }
  $stageMode = Resolve-GrobidStageMode
  $notes = @("grobid_stage mode: $stageMode")
  while ($true) {
    Invoke-PythonLogged -StepId $StepId -Arguments (@(
      (Join-Path $PIPE "grobid_stage.py"),"--input-jsonl",$InputJsonl,"--manual-pdf-map",$MANUAL_MAP,"--pdf-dir",$PDFDIR,
      "--select",$Select,"--stage-label",$StageLabel,"--cache-dir",$GROBID_CACHE_DIR,"--output-dir",$OutputDir,
      "--handoff-dir",$HandoffDir,"--mode",$stageMode,"--grobid-url",$GROBID_URL,"--workers",[string]$GROBID_WORKERS,
      "--max-pages",[string]$STANDARD_PAPER_MAX_PAGES,"--expected-version",$GROBID_EXPECTED_VERSION
    ) + $(if ($GROBID_RETRY_ERRORS) { @("--retry-errors") } else { @() })) | Out-Null
    $summary = Get-Content (Join-Path $OutputDir "grobid_stage_summary.json") -Raw | ConvertFrom-Json
    if ($summary.action_required -ne "colab_grobid_handoff") { break }
    $instructions = Join-Path $HandoffDir "GROBID_COLAB_INSTRUCTIONS.txt"
    Open-ReviewFiles @($instructions)
    Write-Host ""
    Write-Host ("GROBID COLAB CHECKPOINT (" + $StageLabel + "): " + [string]$summary.handoff.handoff_pdfs + " PDF(s) ohne TEI") -ForegroundColor Magenta
    Write-Host "Anleitung:    $instructions" -ForegroundColor DarkYellow
    Write-Host ("Upload-Datei: " + (Join-Path $HandoffDir "GROBID_UPLOAD.zip")) -ForegroundColor DarkYellow
    Write-Host ("Rueckgabe:    GROBID_RETURN.zip unveraendert nach " + (Join-Path $HandoffDir "RETURN_FROM_COLAB")) -ForegroundColor DarkYellow
    $answer = Read-Host "[R] Rueckgabe pruefen und importieren, [W] ohne TEI fuer diese PDFs weiter (ohne Zitationsschicht), [X] beenden und spaeter fortsetzen"
    $answer = ([string]$answer).Trim().ToUpperInvariant()
    if ($answer -eq "X") { Stop-ForResume $StepId ("Waiting for GROBID TEI from Colab (" + $StageLabel + ")") }
    if ($answer -eq "W") {
      $notes += ("continued without TEI for " + [string]$summary.handoff.handoff_pdfs + " PDF(s) by decision of " + $REVIEWER_NAME + "; these records have no citation layer")
      break
    }
  }
  $summary = Get-Content (Join-Path $OutputDir "grobid_stage_summary.json") -Raw | ConvertFrom-Json
  $counts = $summary.status_counts
  Write-Host ("GROBID " + $StageLabel + ": tei_ready=" + [int]$counts.tei_ready + " grobid_error=" + [int]$counts.grobid_error + " tei_missing=" + [int]$counts.tei_missing + " skipped_long_document=" + [int]$counts.skipped_long_document) -ForegroundColor Cyan
  Write-StepSnapshot -StepId $StepId -Status "completed" -Description ("GROBID TEI (" + $StageLabel + ")") `
    -Inputs @($InputJsonl,$MANUAL_MAP) -Outputs @((Join-Path $OutputDir "grobid_stage_report.jsonl"),(Join-Path $OutputDir "grobid_stage_summary.json")) `
    -Metrics @{ records=[int]$summary.records; selected=[int]$summary.selected_records; tei_ready=[int]$counts.tei_ready; grobid_error=[int]$counts.grobid_error; tei_missing=[int]$counts.tei_missing; skipped_long_document=[int]$counts.skipped_long_document } `
    -Notes $notes
}

# rc4 snowballing: Phase 3 and the final audits read base + waves once the merge (16s_merge) exists.
function Set-SnowballMergedInputs {
  $summaryPath = Join-Path $SNOW_MERGED "snowball_merge_summary.json"
  if (-not (Test-Path $summaryPath)) { return $false }
  $s = Get-Content $summaryPath -Raw | ConvertFrom-Json
  $script:PHASE2_FINAL = [string]$s.merged.phase2_final
  $script:P3_ATOMS = [string]$s.merged.atoms
  $script:PHASE1_REVIEWED_MASTER = [string]$s.merged.phase1_reviewed
  if ($s.merged.phase1_master) { $script:PHASE1_MACHINE_MASTER = [string]$s.merged.phase1_master }
  $script:FORMAL_MASTER = [string]$s.merged.formal_master
  $script:AUDIT_FULLTEXT_CHUNKS = [string]$s.merged.fulltext_chunks
  $script:AUDIT_FULLTEXT_READY = [string]$s.merged.fulltext_ready
  $script:AUDIT_RESCUE_LEDGER = [string]$s.merged.rescue_ledger
  $script:AUDIT_SEMANTIC = [string]$s.merged.semantic
  $script:SNOWBALL_RECORDS_IN_AUDIT = [int]$s.snowball_records_in_fulltext_accounting
  return $true
}

# rc4 snowballing, child run: hand the wave's results to the parent run (WAVE_COMPLETE.json) and end.
function Complete-SnowballWave([string]$Reason = "phase2_final") {
  $ex9 = @()
  $ftSummary = Join-Path $P1_FULLTEXT "fulltext_acquisition_summary.json"
  if (Test-Path $ftSummary) { $ex9 = @((Get-Content $ftSummary -Raw | ConvertFrom-Json).ex9_record_ids | Where-Object { $_ }) }
  $withPhase2 = ($Reason -eq "phase2_final") -and (Test-Path $PHASE2_FINAL)
  $candidates = [ordered]@{
    phase1_input = (Join-Path $SNOWBALL_WAVE_INPUT "phase1_snowball_candidates.jsonl")
    formal_master = (Join-Path $P1_FORMAL "formal_metadata_master.jsonl")
    phase1_master = $PHASE1_SOURCE_MASTER
    phase1_reviewed = $PHASE1_REVIEWED_MASTER
    pdf_map = $MANUAL_MAP
  }
  if ($withPhase2) {
    $candidates.fulltext_chunks = $AUDIT_FULLTEXT_CHUNKS
    $candidates.fulltext_ready = $AUDIT_FULLTEXT_READY
    $candidates.rescue_ledger = $AUDIT_RESCUE_LEDGER
    $candidates.semantic = $AUDIT_SEMANTIC
    $candidates.phase2_final = $PHASE2_FINAL
    $candidates.atoms = $P3_ATOMS
  }
  $files = [ordered]@{}
  foreach ($k in $candidates.Keys) { $files[$k] = if ($candidates[$k] -and (Test-Path $candidates[$k])) { [string]$candidates[$k] } else { $null } }
  $marker = [ordered]@{
    wave = [int]$SNOWBALL_WAVE_META.wave; run = $RUN; reason = $Reason; completed_utc = (Get-Date).ToUniversalTime().ToString("o")
    ex9_record_ids = @($ex9); cc_prisma = (Join-Path $SnowballWaveDir "cc\cc_prisma_other_methods.json"); files = $files
  }
  $marker | ConvertTo-Json -Depth 6 | Set-Content -Path (Join-Path $SnowballWaveDir "WAVE_COMPLETE.json") -Encoding UTF8
  Write-Host ("Schneeball-Welle " + [string]$SNOWBALL_WAVE_META.wave + " abgeschlossen (" + $Reason + "); zurueck zum Hauptlauf.") -ForegroundColor Green
  try { Stop-Transcript | Out-Null } catch { }
  exit 0
}

function Get-ReviewSourcesManifest {
  $sources = @(
    @{name="Phase0_Selected";sheet_name="Phase0_Selected";path=(Join-Path $P0 "phase1_base_master_selected.jsonl");kind="jsonl";include_in_record_json=$true},
    @{name="Phase0_Review";sheet_name="Phase0_Review";path=(Join-Path $P0 "PHASE0_REVIEW_FULL.xlsx");kind="review_xlsx";include_in_record_json=$false},
    @{name="GROBID_Phase1";sheet_name="GROBID_Phase1";path=(Join-Path $P1_GROBID "grobid_stage_report.jsonl");kind="jsonl";include_in_record_json=$true},
    @{name="Document_Abstracts";sheet_name="Document_Abstracts";path=(Join-Path $P1_ENRICH "document_abstract_report.jsonl");kind="jsonl";include_in_record_json=$true},
    @{name="Phase1_Master";sheet_name="Phase1_Master";path=$PHASE1_REVIEWED_MASTER;kind="jsonl";include_in_record_json=$true},
    @{name="Phase1_Review";sheet_name="Phase1_Review";path=$PHASE1_REVIEW_XLSX;kind="review_xlsx";include_in_record_json=$false},
    @{name="PDF_Mapping";sheet_name="PDF_Mapping";path=(Join-Path $INPUT150 "phase1_master_150_mapping_audit.csv");kind="csv";include_in_record_json=$true},
    @{name="GROBID_Phase2";sheet_name="GROBID_Phase2";path=(Join-Path $P2_GROBID "grobid_stage_report.jsonl");kind="jsonl";include_in_record_json=$true},
    @{name="Chunk_Review";sheet_name="Chunk_Review";path=(Join-Path $CHUNKS "review\phase2_fulltext_chunks_review.xlsx");kind="review_xlsx";include_in_record_json=$false},
    @{name="Fulltext_Chunks";sheet_name="Fulltext_Chunks";path=(Join-Path $CHUNKS_READY "phase2_fulltext_chunks_READY.jsonl");kind="jsonl";include_in_record_json=$false;include_in_json=$false;include_in_xlsx=$false},
    @{name="Fulltext_Rescue_Ledger";sheet_name="Fulltext_Rescue_Ledger";path=(Join-Path $CHUNKS_READY "phase2_fulltext_rescue_ledger.jsonl");kind="jsonl";include_in_record_json=$false},
    @{name="Semantic_Review";sheet_name="Semantic_Review";path=(Join-Path $SEM "review\phase2_semantic_candidates_review.xlsx");kind="review_xlsx";include_in_record_json=$false},
    @{name="Semantic_Candidates";sheet_name="Semantic_Candidates";path=(Join-Path $SEM_R "phase2_semantic_candidates_CONTINUE.jsonl");kind="jsonl";include_in_record_json=$false;include_in_json=$false;include_in_xlsx=$false},
    @{name="Atom_Review";sheet_name="Atom_Review";path=(Join-Path $ATOMS "review\phase2_evidence_atoms_review.xlsx");kind="review_xlsx";include_in_record_json=$false},
    @{name="Evidence_Atoms";sheet_name="Evidence_Atoms";path=$P3_ATOMS;kind="jsonl";include_in_record_json=$true;include_in_xlsx=$false},
    @{name="Phase2_Review";sheet_name="Phase2_Review";path=$PHASE2_REVIEW_XLSX;kind="review_xlsx";include_in_record_json=$false},
    @{name="Phase2_Final";sheet_name="Phase2_Final";path=$PHASE2_FINAL;kind="jsonl";include_in_record_json=$true},
    @{name="RQ1_Review";sheet_name="RQ1_Review";path=(Join-Path $RQ1 "review\phase3_rq1_extraction_review.xlsx");kind="review_xlsx";include_in_record_json=$false},
    @{name="RQ1_Master";sheet_name="RQ1_Master";path=(Join-Path $RQ1 "reviewed\phase3_rq1_definitions_master_CONTINUE.jsonl");kind="jsonl";include_in_record_json=$true},
    @{name="RQ2_Review";sheet_name="RQ2_Review";path=(Join-Path $RQ2 "review\phase3_rq2_extraction_review.xlsx");kind="review_xlsx";include_in_record_json=$false},
    @{name="RQ2_Master";sheet_name="RQ2_Master";path=(Join-Path $RQ2 "reviewed\phase3_rq2_process_master_CONTINUE.jsonl");kind="jsonl";include_in_record_json=$true},
    @{name="RQ3_Review";sheet_name="RQ3_Review";path=(Join-Path $RQ3 "review\phase3_rq3_extraction_review.xlsx");kind="review_xlsx";include_in_record_json=$false},
    @{name="RQ3_Master";sheet_name="RQ3_Master";path=(Join-Path $RQ3 "reviewed\phase3_rq3_field_evolution_master_CONTINUE.jsonl");kind="jsonl";include_in_record_json=$true},
    @{name="Phase3_Coverage";sheet_name="Phase3_Coverage";path=$PHASE3_MASTER;kind="jsonl";include_in_record_json=$true},
    @{name="Bridge_Review";sheet_name="Bridge_Review";path=(Join-Path $BRIDGE "review\phase3_cross_rq_bridge_review.xlsx");kind="review_xlsx";include_in_record_json=$false},
    @{name="Cross_RQ_Bridges";sheet_name="Cross_RQ_Bridges";path=(Join-Path $BRIDGE "phase3_cross_rq_bridges.jsonl");kind="jsonl";include_in_record_json=$false},
    @{name="Bridge_Master";sheet_name="Bridge_Master";path=$BRIDGE_MASTER;kind="jsonl";include_in_record_json=$true},
    @{name="Shared_Review";sheet_name="Shared_Review";path=(Join-Path $SHARED "review\phase3_shared_concept_vector_review.xlsx");kind="review_xlsx";include_in_record_json=$false},
    @{name="Shared_Vector";sheet_name="Shared_Vector";path=$SHARED_VECTORS;kind="jsonl";include_in_record_json=$true},
    @{name="P4_RQ1_Review";sheet_name="P4_RQ1_Review";path=(Join-Path $P4_RQ1 "review\phase4_rq1_concept_matrix_review.xlsx");kind="review_xlsx";include_in_record_json=$false},
    @{name="P4_RQ1";sheet_name="P4_RQ1";path=(Join-Path $P4_RQ1_R "rq1_record_artifacts_CONTINUE.jsonl");kind="jsonl";include_in_record_json=$true},
    @{name="P4_RQ2_Review";sheet_name="P4_RQ2_Review";path=(Join-Path $P4_RQ2 "review\phase4_rq2_intelligence_production_model_review.xlsx");kind="review_xlsx";include_in_record_json=$false},
    @{name="P4_RQ2";sheet_name="P4_RQ2";path=(Join-Path $P4_RQ2_R "rq2_record_artifacts_CONTINUE.jsonl");kind="jsonl";include_in_record_json=$true},
    @{name="P4_RQ3_Review";sheet_name="P4_RQ3_Review";path=(Join-Path $P4_RQ3 "review\phase4_rq3_field_evolution_map_review.xlsx");kind="review_xlsx";include_in_record_json=$false},
    @{name="P4_RQ3";sheet_name="P4_RQ3";path=(Join-Path $P4_RQ3_R "rq3_record_artifacts_CONTINUE.jsonl");kind="jsonl";include_in_record_json=$true},
    @{name="Integration_Review";sheet_name="Integration_Review";path=(Join-Path $P4_INT "review\phase4_cross_rq_integration_review.xlsx");kind="review_xlsx";include_in_record_json=$false},
    @{name="CTIpedia_Final";sheet_name="CTIpedia_Final";path=$FINAL_CTIPEDIA;kind="jsonl";include_in_record_json=$true},
    @{name="Validation_Sample";sheet_name="Validation_Sample";path=(Join-Path $VALIDATION "validation_study_sample_manifest.jsonl");kind="jsonl";include_in_record_json=$false},
    @{name="Validation_Summary";sheet_name="Validation_Summary";path=(Join-Path $VALIDATION "validation_sampling_audit.json");kind="json";include_in_record_json=$false},
    @{name="Validation_Agreement";sheet_name="Validation_Agreement";path=(Join-Path $VALIDATION "agreement\validation_agreement_summary.json");kind="json";include_in_record_json=$false},
    @{name="Regression_Audit";sheet_name="Regression_Audit";path=(Join-Path $REGRESSION "pipeline_regression_audit_failures.jsonl");kind="jsonl";include_in_record_json=$false}
  )
  $manifest = [ordered]@{
    pipeline_config = [ordered]@{
      pipeline_dir=$PIPE;run_dir=$RUN;expected_input_count=$EXPECTED_INPUT_COUNT;reviewer_name=$REVIEWER_NAME;
      run_phase0=$RUN_PHASE0;phase0_bib=$PHASE0_BIB;phase0_legacy_master=$PHASE0_LEGACY_MASTER;
      use_existing_phase1_master=$USE_EXISTING_PHASE1_MASTER;models=[ordered]@{phase1=$MODEL_PHASE1;phase2=$MODEL_PHASE2;rq1=$MODEL_PHASE3_RQ1;rq2=$MODEL_PHASE3_RQ2;rq3=$MODEL_PHASE3_RQ3;embedding=$EMBEDDING_MODEL;reranker=$RERANKER_MODEL}
    }
    sources = $sources
  }
  $path = Join-Path $REVIEW_DIR "review_sources_manifest.json"
  $manifest | ConvertTo-Json -Depth 20 | Set-Content $path -Encoding UTF8
  return $path
}

function Build-PipelineReviewBundle {
  param([switch]$Live)
  $manifest = Get-ReviewSourcesManifest
  $suffix = if ($Live) { "LIVE" } else { "FINAL" }
  $json = Join-Path $REVIEW_DIR ("CTIpedia_150_FULL_REVIEW_" + $suffix + ".json")
  $xlsx = Join-Path $REVIEW_DIR ("CTIpedia_150_FULL_REVIEW_" + $suffix + ".xlsx")
  Invoke-PythonLogged -StepId ("review_bundle_" + $suffix.ToLowerInvariant()) -Arguments @(
    (Join-Path $PIPE "build_pipeline_review_bundle.py"),
    "--run-dir",$RUN,"--state-dir",$STATE_DIR,"--sources-manifest",$manifest,
    "--output-json",$json,"--output-xlsx",$xlsx,"--reviewer-name",$REVIEWER_NAME,"--hash-cache",(Join-Path $STATE_DIR "artifact_fingerprint_cache_bundle.json")
  ) | Out-Null
}

# Global failure handler: preserve diagnostics and allow the next double-click to resume.
trap {
  $message = $_.Exception.Message
  $fatalId = "FATAL_" + (Get-Date -Format "yyyyMMdd_HHmmss")
  try {
    Write-StepSnapshot -StepId $fatalId -Status "failed" -Description $message -Notes @($_.ScriptStackTrace)
    # Do not rebuild the full multi-sheet bundle on failure; it is intentionally final-only.
  } catch { }
  Write-Host ""
  Write-Host "PIPELINE STOPPED: $message" -ForegroundColor Red
  Write-Host "Fix the reported issue and run the launcher again. Completed checkpoints will be skipped." -ForegroundColor Yellow
  try { Stop-Transcript | Out-Null } catch { }
  exit 1
}

# =============================================================================
# BUILD REVIEW ONLY MODE
# =============================================================================
if ($BuildReviewOnly) {
  Write-Section "BUILD FINAL REVIEW BUNDLE ONLY"
  Set-SnowballMergedInputs | Out-Null
  Build-PipelineReviewBundle
  Write-Host "Review JSON/XLSX created in $REVIEW_DIR" -ForegroundColor Green
  try { Stop-Transcript | Out-Null } catch { }
  exit 0
}

# =============================================================================
# 00 PREFLIGHT
# =============================================================================
Write-Section "00 PREFLIGHT"
if (-not (Test-StepDone "00_preflight")) {
  $required = @(
    "phase0_prepare_corpus.py","phase0_validate_outputs.py","formal_metadata_gate.py","formal_metadata_gate_selftest.py","assert_formal_metadata_pass.py","enrich_abstracts.py","abstract_enrichment.py","citation_chasing_core.py","phase1_screen_tka_v5_8.py","phase2_build_fulltext_chunks.py","phase2_apply_fulltext_rescue.py","phase2_build_semantic_windows.py",
    "phase2_build_evidence_atoms.py","phase2_fulltext_gate_v2_budgeted.py","phase2_merge_auto_manual_master.py",
    "phase3_extract_rq1_definitions.py","phase3_extract_rq2_process_instances.py","phase3_extract_rq3_field_evolution.py",
    "phase3_merge_codebook_master.py","phase3_build_cross_rq_bridge.py","phase3_build_shared_concept_vector.py",
    "phase4_rq1_build_concept_matrix.py","phase4_rq2_build_intelligence_production_model.py",
    "phase4_rq3_build_field_evolution_map.py","phase4_build_cross_rq_integration.py","slr_apply_review.py",
    "create_generic_review_bundle.py","fill_pending_review_with_auto.py","build_pipeline_review_bundle.py","jsonl_to_xlsx_report.py","pipeline_contracts.py","pipeline_regression_audit.py","compare_pipeline_runs.py",
    "build_validation_sample.py","evaluate_validation_agreement.py","d41_origin_validation.py","pipeline_hardening_v5_selftest.py",
    "review_guides.py","human_guides.py","ensure_review_guide.py","codebook_v4_selftest.py","pipeline_repair.py","evidence_retention_check.py",
    "run_openai_batch_parts_orchestrator.py","reconcile_batch_retry_outputs.py","prepare_phase2_150_input.py",
    "COLAB_RUN_SEMANTIC_V4.py","semantic_retrieval_config_v4.json","term_lists.json","term_lists_selftest.py","prompt_selftest.py",
    "grobid_core.py","grobid_stage.py","phase1_enrich_abstracts_grobid.py","COLAB_RUN_GROBID.py","grobid_fulltext_selftest.py",
    "phase2b_citation_chasing.py","snowballing.py","fulltext_acquisition.py"
  )
  foreach ($name in $required) { if (-not (Test-Path (Join-Path $PIPE $name))) { throw "Missing pipeline file: $name" } }
  if ($RUN_PHASE0) {
    foreach ($source in @($PHASE0_BIB,$PHASE0_LEGACY_MASTER,$PHASE0_TODO_XLSX,$PHASE0_MANUAL_PDF_MAP)) {
      if ([string]::IsNullOrWhiteSpace($source) -or -not (Test-Path $source)) { throw "Phase-0 source missing: $source" }
    }
    if (-not [string]::IsNullOrWhiteSpace($PHASE0_IDS) -and -not (Test-Path $PHASE0_IDS)) { throw "Phase-0 IDs file missing: $PHASE0_IDS" }
    if (-not [string]::IsNullOrWhiteSpace($PHASE0_IDENTITY_REVIEW_XLSX) -and -not (Test-Path $PHASE0_IDENTITY_REVIEW_XLSX)) { throw "Phase-0 identity review file missing: $PHASE0_IDENTITY_REVIEW_XLSX" }
    if (-not [string]::IsNullOrWhiteSpace($PHASE0_ADJUDICATION_REVIEW_XLSX) -and -not (Test-Path $PHASE0_ADJUDICATION_REVIEW_XLSX)) { throw "Phase-0 adjudication review file missing: $PHASE0_ADJUDICATION_REVIEW_XLSX" }
  } else {
    if (-not (Test-Path $IDS)) { throw "IDS file missing: $IDS" }
    if (-not (Test-Path $MANUAL_MAP)) { throw "Manual PDF map missing: $MANUAL_MAP" }
    if (-not $USE_EXISTING_PHASE1_MASTER -and -not (Test-Path $PHASE1_INPUT)) { throw "Phase-1 input missing: $PHASE1_INPUT" }
  }
  if (-not (Test-Path $PDFDIR)) { throw "PDF directory missing: $PDFDIR" }
  if ($INSTALL_DEPENDENCIES) {
    Invoke-PythonLogged -StepId "00_pip" -Arguments @("-m","pip","install","-U","pip") | Out-Null
    Invoke-PythonLogged -StepId "00_requirements" -Arguments @("-m","pip","install","-r",(Join-Path $PIPE "requirements_fulltext_indexed.txt")) | Out-Null
  }
  Invoke-PythonLogged -StepId "00_config_validation" -Arguments @((Join-Path $PIPE "validate_semantic_config.py"),$CONFIG) | Out-Null
  Invoke-PythonLogged -StepId "00_term_lists_validation" -Arguments @((Join-Path $PIPE "term_lists_selftest.py")) | Out-Null
  Invoke-PythonLogged -StepId "00_prompt_validation" -Arguments @((Join-Path $PIPE "prompt_selftest.py")) | Out-Null
  Invoke-PythonLogged -StepId "00_codebook_selftest" -Arguments @((Join-Path $PIPE "codebook_v4_selftest.py")) | Out-Null
  Invoke-PythonLogged -StepId "00_formal_year_selftest" -Arguments @((Join-Path $PIPE "formal_metadata_gate_selftest.py")) | Out-Null
  Invoke-PythonLogged -StepId "00_grobid_selftest" -Arguments @((Join-Path $PIPE "grobid_fulltext_selftest.py")) | Out-Null
  if ($SNOWBALL_ITERATIONS -gt 0) { Invoke-PythonLogged -StepId "00_snowball_selftest" -Arguments @((Join-Path $PIPE "snowballing_selftest.py")) | Out-Null }
  if ($USE_GROBID -and -not (Test-Path (Join-Path $REPO_ROOT "notebooks\CTIpedia_GROBID_Colab.ipynb"))) { throw "Missing notebooks\CTIpedia_GROBID_Colab.ipynb (GROBID Colab path)" }
  $preflightInputs = @($CONFIG,$PDFDIR)
  if ($RUN_PHASE0) { $preflightInputs += @($PHASE0_BIB,$PHASE0_LEGACY_MASTER,$PHASE0_TODO_XLSX,$PHASE0_MANUAL_PDF_MAP,$PHASE0_IDS) } else { $preflightInputs += @($PHASE1_INPUT,$PHASE1_EXISTING_MASTER,$IDS,$MANUAL_MAP) }
  Write-StepSnapshot -StepId "00_preflight" -Status "completed" -Description "Dependencies, Phase-0/Phase-1 sources and semantic config validated" -Inputs $preflightInputs
}

# =============================================================================
# 00 ENVIRONMENT CHECK - on every start, also after a pause: API keys, OCR and
# PowerShell settings belong to this window and PC, not to the run.
# Checks: check_environment.py --profile pipeline (skip with -SkipEnvironmentCheck)
# =============================================================================
if (-not $SkipEnvironmentCheck) {
  Write-Section "00 ENVIRONMENT CHECK"
  $envCheckReport = Join-Path $STATE_DIR "ENVIRONMENT_CHECK.json"
  $envCheckArgs = @((Join-Path $PIPE "check_environment.py"),"--profile","pipeline","--report",$envCheckReport,"--grobid-url",$GROBID_URL)
  foreach ($model in (@($MODEL_PHASE1,$MODEL_PHASE2,$MODEL_PHASE3_RQ1,$MODEL_PHASE3_RQ2,$MODEL_PHASE3_RQ3) | Select-Object -Unique)) { $envCheckArgs += @("--openai-model",$model) }
  Write-Host "PYTHON $($envCheckArgs -join ' ')" -ForegroundColor DarkGray
  $previousErrorActionPreference = $ErrorActionPreference
  try {
    $ErrorActionPreference = "Continue"
    & $PYTHON @envCheckArgs 2>&1 | Tee-Object -FilePath (Join-Path $LOG_DIR "00_environment_check.log") -Append | Out-Host
    $envCheckCode = $LASTEXITCODE
  }
  finally {
    $ErrorActionPreference = $previousErrorActionPreference
  }
  if ($envCheckCode -ne 0) { throw "Environment check failed: fix the FIX lines above, then start the launcher again. Report: $envCheckReport" }
}

# =============================================================================
# PHASE 0 - IDENTITY, MANUAL ADJUDICATION, AND PIPELINE HANDOFF
# =============================================================================
if ($RUN_PHASE0) {
  Write-Section "PHASE 0 - CANONICAL IDENTITY AND INPUT PREPARATION"
  if (-not (Test-StepDone "00_phase0_identity")) {
    $phase0Args = @(
      (Join-Path $PIPE "phase0_prepare_corpus.py"),
      "--bib",$PHASE0_BIB,
      "--legacy-master",$PHASE0_LEGACY_MASTER,
      "--todo-xlsx",$PHASE0_TODO_XLSX,
      "--manual-pdf-map",$PHASE0_MANUAL_PDF_MAP,
      "--output-dir",$P0,
      "--reviewer-name",$REVIEWER_NAME
    )
    if (-not [string]::IsNullOrWhiteSpace($PHASE0_IDS)) { $phase0Args += @("--ids",$PHASE0_IDS) }
    if (-not [string]::IsNullOrWhiteSpace($PHASE0_IDENTITY_REVIEW_XLSX)) { $phase0Args += @("--identity-review-xlsx",$PHASE0_IDENTITY_REVIEW_XLSX) }
    if (-not [string]::IsNullOrWhiteSpace($PHASE0_ADJUDICATION_REVIEW_XLSX)) { $phase0Args += @("--adjudication-review-xlsx",$PHASE0_ADJUDICATION_REVIEW_XLSX) }
    if ($PHASE0_CHECK_PDF_EXISTS) { $phase0Args += "--check-pdf-exists" } else { $phase0Args += "--no-check-pdf-exists" }
    Invoke-PythonLogged -StepId "00_phase0_prepare" -Arguments $phase0Args | Out-Null

    $phase0SummaryPath = Join-Path $P0 "PHASE0_REVIEW_SUMMARY.json"
    if (-not (Test-Path $phase0SummaryPath)) { throw "Phase-0 summary missing: $phase0SummaryPath" }
    $phase0Summary = Get-Content $phase0SummaryPath -Raw | ConvertFrom-Json
    if ($phase0Summary.selection_status -ne "PASS") {
      Open-ReviewFiles @((Join-Path $P0 "PHASE0_REVIEW_FULL.xlsx"),(Join-Path $P0 "phase0_identity_conflicts_review.xlsx"),(Join-Path $P0 "phase0_manual_adjudications_review.xlsx"))
      Stop-ForResume "00_phase0_identity" "Phase 0 requires identity/adjudication review. Save reviewed workbooks, set their CONFIG paths, and restart."
    }
    $candidateCount = [int]$phase0Summary.counts.selected_api_candidates
    if ($candidateCount -le 0) { throw "Phase 0 produced no Phase-1 API candidates." }
    Invoke-PythonLogged -StepId "00_phase0_validate" -Arguments @(
      (Join-Path $PIPE "phase0_validate_outputs.py"),
      "--output-dir",$P0,
      "--expected-candidate-count",[string]$candidateCount
    ) | Out-Null
    Write-StepSnapshot -StepId "00_phase0_identity" -Status "completed" -Description "Canonical BibTeX identities, manual exclusions and PDF handoff prepared" `
      -Inputs @($PHASE0_BIB,$PHASE0_LEGACY_MASTER,$PHASE0_TODO_XLSX,$PHASE0_MANUAL_PDF_MAP,$PHASE0_IDS) `
      -Outputs @($PHASE1_INPUT,$IDS,$MANUAL_MAP,$phase0SummaryPath,(Join-Path $P0 "PHASE0_VALIDATION.json")) `
      -ReportFiles @((Join-Path $P0 "PHASE0_REVIEW_FULL.xlsx")) `
      -Metrics @{selected=[int]$phase0Summary.counts.selected_records;candidates=$candidateCount;terminal=[int]$phase0Summary.counts.selected_terminal_manual_exclusions;held=[int]$phase0Summary.counts.selected_held_for_manual_review}
  }
  $phase0Summary = Get-Content (Join-Path $P0 "PHASE0_REVIEW_SUMMARY.json") -Raw | ConvertFrom-Json
  $EXPECTED_INPUT_COUNT = [int]$phase0Summary.counts.selected_api_candidates
  if ((Count-Jsonl $PHASE1_INPUT) -ne $EXPECTED_INPUT_COUNT) { throw "Phase-0 handoff count mismatch: expected=$EXPECTED_INPUT_COUNT actual=$(Count-Jsonl $PHASE1_INPUT)" }
  if ((Get-Content $IDS | Where-Object { -not [string]::IsNullOrWhiteSpace($_) }).Count -ne $EXPECTED_INPUT_COUNT) { throw "Phase-0 candidate ID count mismatch." }
}

# =============================================================================
# FORMAL METADATA GATE - deterministic publication-year eligibility
# =============================================================================
if (-not $USE_EXISTING_PHASE1_MASTER) {
  Write-Section "FORMAL METADATA GATE - PUBLICATION YEAR"
  if (-not (Test-StepDone "00a_formal_year_gate")) {
    $formalArgs = @((Join-Path $PIPE "formal_metadata_gate.py"),"--input",$PHASE1_INPUT,"--output-dir",$P1_FORMAL,"--cutoff-year",[string]$YEAR_CUTOFF)
    $yearOverrideInput = ""
    if (-not [string]::IsNullOrWhiteSpace($YEAR_OVERRIDES)) {
      if (Test-Path $YEAR_OVERRIDES) { $formalArgs += @("--overrides",$YEAR_OVERRIDES); $yearOverrideInput = $YEAR_OVERRIDES }
      elseif (-not $YEAR_OVERRIDES_OPTIONAL) { throw "Year override file missing: $YEAR_OVERRIDES" }
    }
    Invoke-PythonLogged -StepId "00a_formal_year_gate" -Arguments $formalArgs | Out-Null
    $formalSummary = Get-Content (Join-Path $P1_FORMAL "year_metadata_summary.json") -Raw | ConvertFrom-Json
    Write-StepSnapshot -StepId "00a_formal_year_gate" -Status "completed" -Description "Deterministic publication-year normalization and EX6 gate" -Inputs @($PHASE1_INPUT,$yearOverrideInput) -Outputs @((Join-Path $P1_FORMAL "formal_metadata_master.jsonl"),(Join-Path $P1_FORMAL "formal_metadata_phase1_eligible.jsonl"),(Join-Path $P1_FORMAL "formal_metadata_ex6_year.jsonl"),(Join-Path $P1_FORMAL "year_metadata_audit.xlsx"),(Join-Path $P1_FORMAL "year_metadata_summary.json")) -ReportFiles @((Join-Path $P1_FORMAL "year_manual_review.xlsx"),(Join-Path $P1_FORMAL "year_manual_review_overrides.csv")) -Metrics @{checked=[int]$formalSummary.records_checked;eligible=[int]$formalSummary.pass;ex6_year=[int]$formalSummary.deterministic_ex6_year;manual_review=[int]$formalSummary.manual_review_year;ais_raw_2026=[int]$formalSummary.ais_raw_2026;ais_corrected=[int]$formalSummary.ais_corrected_export_artifact}
  }
  $formalSummary = Get-Content (Join-Path $P1_FORMAL "year_metadata_summary.json") -Raw | ConvertFrom-Json
  if ([int]$formalSummary.manual_review_year -gt 0) {
    $yearHow = if ($SnowballWaveDir) { ", save it as " + (Join-Path $SnowballWaveDir "year_overrides.csv") + " (snowball wave), delete " + (Join-Path $STEP_DIR "00a_formal_year_gate.json") + " and restart the launcher." } elseif ($YEAR_OVERRIDES) { " (template, rewritten on every run): enter year_verified, year_source and verification_note of these records in " + $YEAR_OVERRIDES + " (same columns), save, and restart; the year gate runs again by itself." } else { " (template, rewritten on every run): copy the completed rows into a CSV of their own and set CTIPEDIA_YEAR_OVERRIDES to it; on a run that has already started this changes the configuration (CTIPEDIA_ALLOW_CONFIG_CHANGE=1, every step runs again)." }
    Stop-ForResume "00a_formal_year_review" ("Publication-year metadata needs manual review for " + [string]$formalSummary.manual_review_year + " records. Fill " + (Join-Path $P1_FORMAL "year_manual_review_overrides.csv") + $yearHow)
  }
  $PHASE1_INPUT = Join-Path $P1_FORMAL "formal_metadata_phase1_eligible.jsonl"
}

# =============================================================================
# 00b ABSTRACT ENRICHMENT - fill missing abstracts before Phase 1
# =============================================================================
if (-not $USE_EXISTING_PHASE1_MASTER -and $ENRICH_ABSTRACTS) {
  Write-Section "00b ABSTRACT ENRICHMENT - MISSING ABSTRACTS ONLY"
  $P1_ABSTRACTS = Join-Path $RUN "00b_abstract_enrichment"
  $ABSTRACTS_OUT = Join-Path $P1_ABSTRACTS "phase1_input_abstracts_enriched.jsonl"
  $ABSTRACTS_REPORT = Join-Path $P1_ABSTRACTS "abstract_enrichment_report.json"
  if (-not (Test-StepDone "00b_abstract_enrichment")) {
    Invoke-PythonLogged -StepId "00b_abstract_enrichment" -Arguments @(
      (Join-Path $PIPE "enrich_abstracts.py"),"--input",$PHASE1_INPUT,"--output",$ABSTRACTS_OUT,
      "--report-dir",$P1_ABSTRACTS,"--cache-dir",$ABSTRACT_CACHE
    ) | Out-Null
    $absSummary = Get-Content $ABSTRACTS_REPORT -Raw | ConvertFrom-Json
    Write-StepSnapshot -StepId "00b_abstract_enrichment" -Status "completed" -Description "Missing abstracts filled from bibliographic APIs (existing abstracts unchanged, source per record)" -Inputs @($PHASE1_INPUT) -Outputs @($ABSTRACTS_OUT,$ABSTRACTS_REPORT,(Join-Path $P1_ABSTRACTS "abstract_enrichment_still_missing.csv")) -Metrics @{records=[int]$absSummary.records;missing_before=[int]$absSummary.missing_before;filled=[int]$absSummary.filled_total;still_missing=[int]$absSummary.still_missing}
  }
  if ((Count-Jsonl $ABSTRACTS_OUT) -ne (Count-Jsonl $PHASE1_INPUT)) { throw "Abstract enrichment changed the record count: $ABSTRACTS_OUT" }
  $PHASE1_INPUT = $ABSTRACTS_OUT
}

# =============================================================================
# GROBID ARCHITECTURE - TEI FOR THE PHASE-1 CANDIDATES (00c) AND ABSTRACTS FROM
# THE DOCUMENT FOR RECORDS STILL WITHOUT A USABLE ABSTRACT AFTER 00b (00d, 00e)
# =============================================================================
if ($USE_GROBID -and -not $USE_EXISTING_PHASE1_MASTER -and -not $SnowballWaveDir) {
  Write-Section "GROBID - TEI FOR THE PHASE-1 CANDIDATES (MODE $GROBID_STAGE_MODE)"
  $phase1GrobidSelect = if ($GROBID_PREFETCH_ALL_CANDIDATES) { "all" } else { "abstract_needed" }
  Invoke-GrobidStage -StepId "00c_grobid_tei_phase1" -InputJsonl $PHASE1_INPUT -OutputDir $P1_GROBID -HandoffDir (Join-Path $GROBID_HANDOFF "00c_phase1") -Select $phase1GrobidSelect -StageLabel "00c_phase1_candidates"
  if ($GROBID_ABSTRACT_ENRICHMENT) {
    Write-Section "PHASE-1 INPUT - ABSTRACTS FROM THE DOCUMENT FOR RECORDS STILL WITHOUT ONE"
    $enrichRejectFile = Join-Path $P1_ENRICH "document_abstract_reject_ids.txt"
    $enrichJsonl = Join-Path $P1_ENRICH "phase1_input_document_abstracts.jsonl"
    $enrichReport = Join-Path $P1_ENRICH "document_abstract_report.xlsx"
    while ($true) {
      if (-not (Test-StepDone "00d_document_abstract_enrichment")) {
        Invoke-PythonLogged -StepId "00d_document_abstract_enrichment" -Arguments @(
          (Join-Path $PIPE "phase1_enrich_abstracts_grobid.py"),"--input-jsonl",$PHASE1_INPUT,"--manual-pdf-map",$MANUAL_MAP,"--pdf-dir",$PDFDIR,
          "--cache-dir",$GROBID_CACHE_DIR,"--output-dir",$P1_ENRICH,"--reject-ids-file",$enrichRejectFile,"--expected-version",$GROBID_EXPECTED_VERSION
        ) | Out-Null
        $enrichSummary = Get-Content (Join-Path $P1_ENRICH "document_abstract_summary.json") -Raw | ConvertFrom-Json
        if ((Count-Jsonl $enrichJsonl) -ne (Count-Jsonl $PHASE1_INPUT)) { throw "Document abstract enrichment changed the record count: $enrichJsonl" }
        Write-StepSnapshot -StepId "00d_document_abstract_enrichment" -Status "completed" -Description "Abstract and keywords from the document for records still without a usable abstract after 00b" `
          -Inputs @($PHASE1_INPUT,$enrichRejectFile,(Join-Path $P1_GROBID "grobid_stage_summary.json")) `
          -Outputs @($enrichJsonl,$enrichReport,(Join-Path $P1_ENRICH "document_abstract_summary.json")) `
          -Metrics @{ records=[int]$enrichSummary.records; changed=[int]$enrichSummary.changed_records; keywords_filled=[int]$enrichSummary.keywords_filled }
      }
      Confirm-ReportCheckpoint -StepId "00e_document_abstract_review" -Description "Abstracts aus dem Dokument vor Phase 1 pruefen: Zeilen mit filled_* oder replaced_truncated mit dem PDF vergleichen. Falsches Abstract: record_id in document_abstract_reject_ids.txt eintragen und speichern, dann C (Schritt 00d laeuft sofort neu) oder X." -Files @($enrichReport,$enrichRejectFile)
      if (Test-StepDone "00d_document_abstract_enrichment") { break }
      Write-Warning "document_abstract_reject_ids.txt wurde geaendert: Schritt 00d laeuft erneut, danach erneute Pruefung."
      Remove-Item (Join-Path $STEP_DIR "00e_document_abstract_review.json") -ErrorAction SilentlyContinue
    }
    $PHASE1_INPUT = $enrichJsonl
  }
}

# =============================================================================
# PHASE 1
# =============================================================================
if ($SnowballWaveDir -and ((Count-Jsonl $PHASE1_INPUT) -eq 0)) { Complete-SnowballWave "no_record_after_year_gate" }
Write-Section "PHASE 1 - TITLE / KEYWORD / ABSTRACT"
if ($USE_EXISTING_PHASE1_MASTER) {
  if (-not (Test-StepDone "01_phase1_source")) {
    if (-not (Test-Path $PHASE1_EXISTING_MASTER)) { throw "Existing Phase-1 master missing: $PHASE1_EXISTING_MASTER" }
    Invoke-PythonLogged -StepId "01_phase1_formal_gate_assert" -Arguments @(
      (Join-Path $PIPE "assert_formal_metadata_pass.py"),"--input-jsonl",$PHASE1_EXISTING_MASTER
    ) | Out-Null
    Invoke-PythonLogged -StepId "01_phase1_validate" -Arguments @(
      (Join-Path $PIPE "slr_validate.py"),"--input",$PHASE1_EXISTING_MASTER,"--model","phase1_master",
      "--output-dir",(Join-Path $RUN "00_phase1_existing_validation"),"--prefix","phase1_existing_master"
    ) | Out-Null
    Write-StepSnapshot -StepId "01_phase1_source" -Status "completed" -Description "Existing Phase-1 master selected and validated" -Inputs @($PHASE1_EXISTING_MASTER) -Metrics @{rows=(Count-Jsonl $PHASE1_EXISTING_MASTER)}
  }
} else {
  if (-not (Test-StepDone "01_phase1_export")) {
    Invoke-PythonLogged -StepId "01_phase1_export" -Arguments @(
      (Join-Path $PIPE "phase1_screen_tka_v5_8.py"),"--input",$PHASE1_INPUT,"--output-dir",$P1_EXPORT,
      "--mode","export","--write-batch-jsonl","--model",$MODEL_PHASE1,"--service-tier",$SERVICE_TIER,"--max-output-tokens","3500"
    ) | Out-Null
    Write-StepSnapshot -StepId "01_phase1_export" -Status "completed" -Description "Phase-1 API packets exported" `
      -Inputs @($PHASE1_INPUT) -Outputs @((Join-Path $P1_EXPORT "phase1_normalized_records.jsonl"),(Join-Path $P1_EXPORT "phase1_openai_batch.jsonl")) `
      -Metrics @{normalized=(Count-Jsonl (Join-Path $P1_EXPORT "phase1_normalized_records.jsonl"));requests=(Count-Jsonl (Join-Path $P1_EXPORT "phase1_openai_batch.jsonl"))}
  }
  Confirm-ReportCheckpoint -StepId "02_phase1_packet_review" -Description "Phase-1 normalized records and prompts before API submit" -Files @((Join-Path $P1_EXPORT "phase1_normalized_records.xlsx"),(Join-Path $P1_EXPORT "prompts"))
  Invoke-CTIBatch -StepId "03_phase1_batch" -InputJsonl (Join-Path $P1_EXPORT "phase1_openai_batch.jsonl") -MergedOutput (Join-Path $P1_EXPORT "phase1_openai_batch_results.jsonl") -JobPrefix "ctipedia_phase1_150"
  if (-not (Test-StepDone "04_phase1_import")) {
    Invoke-PythonLogged -StepId "04_phase1_import" -Arguments @(
      (Join-Path $PIPE "phase1_screen_tka_v5_8.py"),"--input",(Join-Path $P1_EXPORT "phase1_normalized_records.jsonl"),
      "--output-dir",$P1_IMPORT,"--mode","import-responses","--responses-jsonl",(Join-Path $P1_EXPORT "phase1_openai_batch_results.jsonl"),
      "--request-jsonl",(Join-Path $P1_EXPORT "phase1_openai_batch.jsonl"),"--model",$MODEL_PHASE1,"--service-tier",$SERVICE_TIER,"--max-output-tokens","3500"
    ) | Out-Null
    Invoke-PythonLogged -StepId "04_phase1_validate" -Arguments @(
      (Join-Path $PIPE "slr_validate.py"),"--input",(Join-Path $P1_IMPORT "phase1_screening_master.jsonl"),"--model","phase1_master",
      "--output-dir",(Join-Path $P1_IMPORT "validation"),"--prefix","phase1_screening_master"
    ) | Out-Null
    Write-StepSnapshot -StepId "04_phase1_import" -Status "completed" -Description "Phase-1 responses imported and validated" -Outputs @((Join-Path $P1_IMPORT "phase1_screening_master.jsonl"),(Join-Path $P1_IMPORT "phase1_screening_master.xlsx")) -Metrics @{rows=(Count-Jsonl (Join-Path $P1_IMPORT "phase1_screening_master.jsonl"))}
  }
}

if (-not (Test-Path $PHASE1_REVIEW_XLSX)) {
  Invoke-PythonLogged -StepId "05_phase1_review_create" -Arguments @(
    (Join-Path $PIPE "create_generic_review_bundle.py"),"--input-jsonl",$PHASE1_SOURCE_MASTER,"--output-dir",$P1_REVIEW,
    "--step-id","phase1_master","--filename-prefix","phase1_master","--next-step","phase2_mapping",
    "--auto-path","routing.to_phase2","--yes-value","true",
    "--context-field","screening.decision","--context-field","screening.exclude_code","--context-field","routing.to_phase2",
    "--context-field","routing.phase2_priority","--context-field","routing.manual_review_needed","--context-field","decision_rationale_auto",
    "--context-field","abstract_source"
  ) | Out-Null
}
Invoke-ReviewGate -StepId "05_phase1_review" -InputJsonl $PHASE1_SOURCE_MASTER -ReviewFile $PHASE1_REVIEW_XLSX -OutputDir $P1_REVIEW `
  -ApplyStepId "phase1_master" -Reports @((Join-Path (Split-Path $PHASE1_SOURCE_MASTER -Parent) "phase1_screening_master.xlsx")) `
  -Description "Phase-1 master review: CTI centrality, exclusion, source authority and routing"

# =============================================================================
# SNOWBALL WAVE ONLY - FULL TEXTS FOR THE PHASE-2 RECORDS (rc4)
# Legal sources and API keys automatically; the rest in fulltext_checklist.xlsx
# (record_id | titel | link | entscheidung = path to PDF/XML or EX9). The wave waits
# until every row is decided; EX9 records leave before Phase 2 (PRISMA: not retrieved).
# =============================================================================
if ($SnowballWaveDir) {
  Write-Section "SNOWBALL WAVE - FULL TEXTS FOR THE PHASE-2 RECORDS"
  $ftChecklist = Join-Path $P1_FULLTEXT "fulltext_checklist.xlsx"
  if (-not (Test-StepDone "05s_fulltext_fetch")) {
    $ftArgs = @((Join-Path $PIPE "fulltext_acquisition.py"),"fetch","--phase1-master",$PHASE1_REVIEWED_MASTER,"--pdf-dir",$SNOWBALL_FULLTEXT_DIR,
      "--output-dir",$P1_FULLTEXT,"--cache-dir",$FULLTEXT_API_CACHE,"--sources",$SNOWBALL_FULLTEXT_SOURCES)
    if ($MAILTO) { $ftArgs += @("--mailto",$MAILTO) }
    Invoke-PythonLogged -StepId "05s_fulltext_fetch" -Arguments $ftArgs | Out-Null
    $ftFetch = Get-Content (Join-Path $P1_FULLTEXT "fulltext_fetch_summary.json") -Raw | ConvertFrom-Json
    Write-StepSnapshot -StepId "05s_fulltext_fetch" -Status "completed" -Description "Full texts of the wave from open-access sources and publisher APIs" `
      -Inputs @($PHASE1_REVIEWED_MASTER) -Outputs @((Join-Path $P1_FULLTEXT "fulltext_acquisition.jsonl"),(Join-Path $P1_FULLTEXT "fulltext_acquisition_report.xlsx"),$ftChecklist) `
      -Metrics @{records=[int]$ftFetch.records;auto=[int]$ftFetch.auto;manual_needed=[int]$ftFetch.manual_needed}
  }
  while (-not (Test-StepDone "05s_fulltext_checklist")) {
    $ftApply = Invoke-PythonLogged -StepId "05s_fulltext_checklist_apply" -AllowFailure -Arguments @((Join-Path $PIPE "fulltext_acquisition.py"),"apply","--output-dir",$P1_FULLTEXT)
    $ftCode = @($ftApply.ExitCode)[-1]
    if ($ftCode -eq 0) {
      $ftSummary = Get-Content (Join-Path $P1_FULLTEXT "fulltext_acquisition_summary.json") -Raw | ConvertFrom-Json
      Write-StepSnapshot -StepId "05s_fulltext_checklist" -Status "completed" -Description "Full-text checklist complete (path or EX9 for every record without automatic full text)" `
        -Inputs @((Join-Path $P1_FULLTEXT "fulltext_acquisition.jsonl")) -ReviewFiles @($ftChecklist) `
        -Outputs @((Join-Path $P1_FULLTEXT "phase2_manual_pdf_map_snowball.csv"),(Join-Path $P1_FULLTEXT "IDs_phase2_snowball.txt"),(Join-Path $P1_FULLTEXT "fulltext_ex9.jsonl")) `
        -Metrics @{sought=[int]$ftSummary.reports_sought;auto=[int]$ftSummary.auto;checklist=[int]$ftSummary.checklist_path;ex9=[int]$ftSummary.not_retrieved_EX9}
      break
    }
    if ($ftCode -ne 2) { throw "Full-text checklist could not be read ($ftCode). See $(@($ftApply.Log)[-1])" }
    $openItems = Join-Path $P1_FULLTEXT "fulltext_checklist_open_items.txt"
    if (Test-Path $openItems) { Get-Content $openItems | ForEach-Object { Write-Host $_ -ForegroundColor Yellow } }
    Open-ReviewFiles @($ftChecklist,(Join-Path $P1_FULLTEXT "fulltext_acquisition_report.xlsx"))
    Write-Host "Spalte entscheidung: Pfad zur PDF-/XML-Datei oder EX9 (kein Volltext zugaenglich). Speichern, Excel schliessen." -ForegroundColor Yellow
    $ftAnswer = Read-Host "[C] Checkliste gespeichert - pruefen, [X] spaeter fortsetzen"
    if ($ftAnswer.Trim().ToUpperInvariant() -eq "X") { Stop-ForResume "05s_fulltext_checklist" "Volltext-Checkliste der Schneeball-Welle offen: $ftChecklist" }
  }
  $MANUAL_MAP = Join-Path $P1_FULLTEXT "phase2_manual_pdf_map_snowball.csv"
  $IDS = Join-Path $P1_FULLTEXT "IDs_phase2_snowball.txt"
  if (@(Get-Content $IDS | Where-Object { -not [string]::IsNullOrWhiteSpace($_) }).Count -eq 0) { Complete-SnowballWave "no_record_for_phase2" }
}

# =============================================================================
# PHASE 2 MAPPING + FULLTEXT CHUNKS
# =============================================================================
Write-Section "PHASE 2 - PDF MAPPING AND FULLTEXT CHUNKS"
if (-not (Test-StepDone "06_phase2_mapping")) {
  $effectiveCount = New-EffectiveIdFile -Master $PHASE1_REVIEWED_MASTER -OriginalIds $IDS -Output $EFFECTIVE_IDS
  if ($effectiveCount -eq 0) { throw "No Phase-1 reviewed records remain for Phase 2." }
  Invoke-PythonLogged -StepId "06_phase2_mapping" -Arguments @(
    (Join-Path $PIPE "prepare_phase2_150_input.py"),"--master",$PHASE1_REVIEWED_MASTER,"--ids",$EFFECTIVE_IDS,
    "--manual-pdf-map",$MANUAL_MAP,"--expected-count",[string]$effectiveCount,"--output-dir",$INPUT150
  ) | Out-Null
  $mapSummary = Get-Content (Join-Path $INPUT150 "phase1_master_150_mapping_summary.json") -Raw | ConvertFrom-Json
  Write-StepSnapshot -StepId "06_phase2_mapping" -Status "completed" -Description "Reviewed Phase-1 records mapped to local full texts" `
    -Inputs @($PHASE1_REVIEWED_MASTER,$EFFECTIVE_IDS,$MANUAL_MAP) -Outputs @($MASTER150,(Join-Path $INPUT150 "phase1_master_150_mapping_audit.csv")) `
    -Metrics @{selected=[int]$mapSummary.selected_rows;missing_pdf=[int]$mapSummary.missing_or_nonexistent_pdf;manual_override=[int]$mapSummary.mapped_by_manual_override}
}
Confirm-ReportCheckpoint -StepId "07_mapping_review" -Description "PDF-Zuordnung pruefen (mapping_audit.csv)." -RedoFromStep "06_phase2_mapping" -RedoHint "Falsches PDF: Pfad in der MANUAL_MAP ($MANUAL_MAP) korrigieren und speichern (alternativ spaeter an 08b REMAP_PDF mit Pfad)." -Files @((Join-Path $INPUT150 "phase1_master_150_mapping_audit.csv"),(Join-Path $INPUT150 "phase1_master_150_mapping_summary.json"))

if ($USE_GROBID) {
  Write-Section "GROBID - TEI FOR THE PHASE-2 RECORDS"
  Invoke-GrobidStage -StepId "07b_grobid_tei_phase2" -InputJsonl $MASTER150 -OutputDir $P2_GROBID -HandoffDir (Join-Path $GROBID_HANDOFF "07b_phase2") -Select "all" -StageLabel "07b_phase2_records"
}

if (-not (Test-StepDone "08_fulltext_chunks")) {
  $chunkArgs = @(
    (Join-Path $PIPE "phase2_build_fulltext_chunks.py"),"--phase1-master",$MASTER150,"--pdf-dir",$PDFDIR,"--manual-pdf-map",$MANUAL_MAP,"--ids",$EFFECTIVE_IDS,
    "--output-dir",$CHUNKS,"--pdf-backend","auto","--max-pages-to-scan",[string]$MAX_PAGES_TO_SCAN,
    "--standard-paper-max-pages",[string]$STANDARD_PAPER_MAX_PAGES,"--target-chunk-chars","950","--max-chunk-chars","1250",
    "--min-chunk-chars","120","--overlap-sentences","1","--include-first-pages","4","--include-last-pages","2",
    "--min-page-coverage",[string]$MIN_PAGE_COVERAGE
  ) + $CITATION_LAYER_ARGS
  Invoke-PythonLogged -StepId "08_fulltext_chunks" -Arguments $chunkArgs | Out-Null
  $layerSummaryPath = Join-Path $CHUNKS "phase2_citation_layer_summary.json"
  if ($USE_GROBID -and (Test-Path $layerSummaryPath)) {
    $layerSummary = Get-Content $layerSummaryPath -Raw | ConvertFrom-Json
    Write-Host ("Zitationsschicht je Record: " + ($layerSummary.records_by_citation_layer_status | ConvertTo-Json -Compress) + "; Zitatverweise auf dem Chunktext: " + [string]$layerSummary.callouts_on_chunks + " von " + [string]$layerSummary.tei_callouts) -ForegroundColor Cyan
    if (@($layerSummary.identity_doi_mismatch).Count -gt 0) { Write-Host ("DOI im PDF passt nicht zum Record (08b pruefen): " + (@($layerSummary.identity_doi_mismatch) -join ", ")) -ForegroundColor DarkYellow }
  }
  Write-StepSnapshot -StepId "08_fulltext_chunks" -Status "completed" -Description "Complete local fulltext chunk corpus created" `
    -Inputs @($MASTER150) -Outputs @((Join-Path $CHUNKS "phase2_fulltext_chunks.jsonl"),(Join-Path $CHUNKS "phase2_fulltext_chunks_report.xlsx"),(Join-Path $CHUNKS "phase2_fulltext_pdf_link_report.xlsx")) `
    -Metrics @{records=(Count-Jsonl (Join-Path $CHUNKS "phase2_fulltext_chunks.jsonl"))}
}
function Invoke-FulltextReviewAndRescue {
  # S500 review 15.11.2026: a rescue action that cannot be carried out (wrong page range, PDF path, an OCR retry that
  # does not restore the coverage) stopped the run at 08c (exit 2) with no way back to 08b except deleting its step
  # file by hand. Now 08c names the records and their errors and the 08b review opens again for another decision.
  while ($true) {
    Invoke-ReviewGate -StepId "08b_fulltext_review" -InputJsonl (Join-Path $CHUNKS "phase2_fulltext_chunks.jsonl") `
      -ReviewFile (Join-Path $CHUNKS "review\phase2_fulltext_chunks_review.xlsx") -OutputDir $CHUNKS_R -ApplyStepId "phase2_fulltext_chunks" `
      -Reports @((Join-Path $CHUNKS "phase2_fulltext_pdf_link_report.xlsx"),(Join-Path $CHUNKS "phase2_fulltext_chunks_report.xlsx"),(Join-Path $CHUNKS "phase2_fulltext_chunks_flat.xlsx")) `
      -Description "Fulltext extraction review: mapping, OCR, containers, language and page coverage"
    if (Test-StepDone "08c_fulltext_rescue") { return }
    $rescueArgs = @(
      (Join-Path $PIPE "phase2_apply_fulltext_rescue.py"),
      "--reviewed-fulltext-jsonl",(Join-Path $CHUNKS_R "phase2_fulltext_chunks_REVIEWED.jsonl"),
      "--output-dir",$CHUNKS_READY,"--max-pages-to-scan",[string]$MAX_PAGES_TO_SCAN,
      "--min-page-coverage",[string]$MIN_PAGE_COVERAGE
    ) + $CITATION_LAYER_ARGS
    $rescue = Invoke-PythonLogged -StepId "08c_fulltext_rescue" -AllowFailure -Arguments $rescueArgs
    $rescueCode = @($rescue.ExitCode)[-1]
    if ($rescueCode -eq 0) {
      Write-StepSnapshot -StepId "08c_fulltext_rescue" -Status "completed" -Description "Reviewed fulltext rescue decisions materialized before semantic retrieval" `
        -Inputs @((Join-Path $CHUNKS_R "phase2_fulltext_chunks_REVIEWED.jsonl")) `
        -Outputs @((Join-Path $CHUNKS_READY "phase2_fulltext_chunks_READY.jsonl"),(Join-Path $CHUNKS_READY "phase2_fulltext_rescue_ledger.xlsx")) `
        -Metrics @{ready=(Count-Jsonl (Join-Path $CHUNKS_READY "phase2_fulltext_chunks_READY.jsonl"));ledger=(Count-Jsonl (Join-Path $CHUNKS_READY "phase2_fulltext_rescue_ledger.jsonl"))}
      return
    }
    if ($rescueCode -ne 2) { throw "08c_fulltext_rescue failed ($rescueCode). Log: $(@($rescue.Log)[-1])" }
    $failedRescues = @(Get-Content (Join-Path $CHUNKS_READY "phase2_fulltext_rescue_failures.jsonl") -ErrorAction SilentlyContinue | Where-Object { $_.Trim() } | ForEach-Object { $_ | ConvertFrom-Json })
    Write-Warning ("08c: " + $failedRescues.Count + " Rettungsaktion(en) liessen sich nicht ausfuehren; das Review 08b oeffnet erneut.")
    foreach ($f in $failedRescues) { Write-Host ("  " + [string]$f.record_id + ": " + [string]$f.action + " -> " + [string]$f.error) -ForegroundColor Yellow }
    Write-Host ("In diesen Zeilen eine andere Entscheidung eintragen (z. B. PROCESS_STANDARD, PROCESS_FULL_DOCUMENT, PROCESS_SELECTED_PAGES mit Seiten, REMAP_PDF mit Pfad, EXCLUDE), speichern, schliessen, dann [S]. Protokoll: " + (Join-Path $CHUNKS_READY "phase2_fulltext_rescue_ledger.xlsx")) -ForegroundColor Yellow
    foreach ($ext in ".json",".txt") { Remove-Item (Join-Path $STEP_DIR ("08b_fulltext_review" + $ext)) -ErrorAction SilentlyContinue }
  }
}
Invoke-FulltextReviewAndRescue

# =============================================================================
# COLAB HANDOFF
# =============================================================================
Write-Section "COLAB GPU - SEMANTIC RANKING"
if (-not (Test-StepDone "09_colab_semantic_handoff")) { Receive-ColabResults }
Invoke-ReviewGate -StepId "10_semantic_review" -InputJsonl (Join-Path $SEM "phase2_semantic_candidates.jsonl") `
  -ReviewFile (Join-Path $SEM "review\phase2_semantic_candidates_review.xlsx") -OutputDir $SEM_R -ApplyStepId "phase2_semantic_candidates" `
  -Reports @((Join-Path $SEM "phase2_semantic_candidates_report.xlsx"),(Join-Path $SEM "phase2_semantic_candidates_flat.xlsx"),(Join-Path $SEM "validation\phase2_semantic_candidates_validation_summary.json")) `
  -Description "Semantic retrieval review: RQ balance, middle-document coverage, audit signals and CTI context" -RequireNoStoppedRecords

# =============================================================================
# EVIDENCE ATOMS + PHASE 2 GATE
# =============================================================================
Write-Section "PHASE 2 - EVIDENCE ATOMS AND FULLTEXT GATE"
if (-not (Test-StepDone "11_atoms")) {
  $atomArgs = @(
    (Join-Path $PIPE "phase2_build_evidence_atoms.py"),"--candidate-windows-jsonl",(Join-Path $SEM_R "phase2_semantic_candidates_CONTINUE.jsonl"),
    "--retrieval-config",$CONFIG,"--output-dir",$ATOMS,"--min-atom-chars","140","--max-atom-chars","650",
    "--max-atoms-per-window","4","--max-atoms-per-record","180",
    # READY chunks: GROBID citation callouts (if any) and chunks a reviewer added at 10 (review_add_chunk_ids)
    "--fulltext-chunks-jsonl",(Join-Path $CHUNKS_READY "phase2_fulltext_chunks_READY.jsonl"),"--min-atoms-per-window","1"
  )
  # rc5: per-record settings from repair orders of the atom review (REEXTRACT + review_rerun_params)
  $atomInputs = @((Join-Path $SEM_R "phase2_semantic_candidates_CONTINUE.jsonl"))
  if (Test-Path $ATOM_REPAIR_OVERRIDES) { $atomArgs += @("--record-overrides-json",$ATOM_REPAIR_OVERRIDES); $atomInputs += $ATOM_REPAIR_OVERRIDES }
  Invoke-PythonLogged -StepId "11_atoms" -Arguments $atomArgs | Out-Null
  Write-StepSnapshot -StepId "11_atoms" -Status "completed" -Description "Evidence atoms generated" -Inputs $atomInputs -Outputs @((Join-Path $ATOMS "phase2_evidence_atoms.jsonl"),(Join-Path $ATOMS "phase2_evidence_atoms_report.xlsx")) -Metrics @{records=(Count-Jsonl (Join-Path $ATOMS "phase2_evidence_atoms.jsonl"))}
}
Invoke-ReviewGate -StepId "11b_atom_review" -InputJsonl (Join-Path $ATOMS "phase2_evidence_atoms.jsonl") `
  -ReviewFile (Join-Path $ATOMS "review\phase2_evidence_atoms_review.xlsx") -OutputDir $ATOMS_R -ApplyStepId "phase2_evidence_atoms" `
  -Reports @((Join-Path $ATOMS "phase2_evidence_atoms_report.xlsx"),(Join-Path $ATOMS "phase2_evidence_atoms_flat.xlsx")) `
  -Description "Evidence atom review: quote fidelity, RQ relevance, process evidence and exclusion audit" -RequireNoStoppedRecords

Reset-IfOlderEvidencePolicy "12_phase2_export"
if (-not (Test-StepDone "12_phase2_export")) {
  Invoke-PythonLogged -StepId "12_phase2_export" -Arguments (@(
    (Join-Path $PIPE "phase2_fulltext_gate_v2_budgeted.py"),"--phase1-master",$MASTER150,"--pdf-dir",$PDFDIR,"--manual-pdf-map",$MANUAL_MAP,
    "--evidence-atoms-jsonl",(Join-Path $ATOMS_R "phase2_evidence_atoms_CONTINUE.jsonl"),"--output-dir",$GATE,"--mode","export","--write-batch-jsonl",
    "--model",$MODEL_PHASE2,"--service-tier",$SERVICE_TIER,"--max-output-tokens",[string]$PHASE2_MAX_OUTPUT_TOKENS,
    # rc6: deliberate earlier exclusions (with category) are told apart from unexpected gaps
    "--stage-exclusions-jsonl",(Join-Path $CHUNKS_R "phase2_fulltext_chunks_REVIEWED.jsonl"),
    "--stage-exclusions-jsonl",(Join-Path $SEM_R "phase2_semantic_candidates_REVIEWED.jsonl"),
    "--stage-exclusions-jsonl",(Join-Path $ATOMS_R "phase2_evidence_atoms_REVIEWED.jsonl")
  ) + $PHASE2_PACKET_ARGS) | Out-Null
  Invoke-EvidenceRetentionCheck -StepId "12_retention" -Arguments @("--stage","phase2_round1","--atoms-jsonl",(Join-Path $ATOMS_R "phase2_evidence_atoms_CONTINUE.jsonl"),
    "--round1-prepared",(Join-Path $GATE "phase2_prepared_records.jsonl"),"--output-dir",$GATE)
  Write-StepSnapshot -StepId "12_phase2_export" -Status "completed" -Description "Phase-2 gate packets exported" -Inputs @((Join-Path $ATOMS_R "phase2_evidence_atoms_CONTINUE.jsonl"),$EVIDENCE_POLICY_FILE,$MASTER150) -Outputs @((Join-Path $GATE "phase2_openai_batch.jsonl")) -Metrics @{requests=(Count-Jsonl (Join-Path $GATE "phase2_openai_batch.jsonl"))}
}
Confirm-ReportCheckpoint -StepId "12b_phase2_packet_review" -Description "Phase-2-Pakete vor dem API-Aufruf ansehen. Die Pipeline hat bereits automatisch geprueft, dass jedes geschuetzte Atom im Paket ist (phase2_round1_retention_check.xlsx: PASS). Fehlende Atome bekommen Records, die bleiben, in Runde 2." -Files @((Join-Path $GATE "phase2_round1_retention_check.xlsx"),(Join-Path $GATE "phase2_packet_report.xlsx"),(Join-Path $GATE "phase2_pdf_link_report.xlsx"),(Join-Path $GATE "prompts"))
Invoke-CTIBatch -StepId "13_phase2_batch" -InputJsonl (Join-Path $GATE "phase2_openai_batch.jsonl") -MergedOutput (Join-Path $GATE "phase2_openai_batch_results.jsonl") -JobPrefix "ctipedia_phase2_150"

if (-not (Test-StepDone "14_phase2_import")) {
  Invoke-PythonLogged -StepId "14_phase2_import" -Arguments (@(
    (Join-Path $PIPE "phase2_fulltext_gate_v2_budgeted.py"),"--phase1-master",$MASTER150,"--pdf-dir",$PDFDIR,"--manual-pdf-map",$MANUAL_MAP,
    "--evidence-atoms-jsonl",(Join-Path $ATOMS_R "phase2_evidence_atoms_CONTINUE.jsonl"),"--output-dir",$GATE_IMP,"--mode","import-responses",
    "--responses-jsonl",(Join-Path $GATE "phase2_openai_batch_results.jsonl"),"--model",$MODEL_PHASE2,"--service-tier",$SERVICE_TIER,"--max-output-tokens",[string]$PHASE2_MAX_OUTPUT_TOKENS
  ) + $PHASE2_PACKET_ARGS) | Out-Null
  Invoke-PythonLogged -StepId "14_phase2_validate" -Arguments @(
    (Join-Path $PIPE "slr_validate.py"),"--input",(Join-Path $GATE_IMP "phase2_fulltext_master.jsonl"),"--model","phase2_master",
    "--output-dir",(Join-Path $GATE_IMP "validation"),"--prefix","phase2_fulltext_master"
  ) | Out-Null
  Write-StepSnapshot -StepId "14_phase2_import" -Status "completed" -Description "Phase-2 gate responses imported and validated" -Inputs @((Join-Path $GATE "phase2_openai_batch_results.jsonl"),(Join-Path $ATOMS_R "phase2_evidence_atoms_CONTINUE.jsonl")) -Outputs @((Join-Path $GATE_IMP "phase2_fulltext_master.jsonl"),(Join-Path $GATE_IMP "phase2_fulltext_master.xlsx")) -Metrics @{records=(Count-Jsonl (Join-Path $GATE_IMP "phase2_fulltext_master.jsonl"))}
}
# -----------------------------------------------------------------------------
# rc6 PHASE-2 LOOP, ROUND 2: records that stay after round 1 (S0 holds, no exclusion other than EX8) get
# the atoms round 1 did not show, with their round-1 assessment; REEXTRACT at review 15 = full recheck
# with all atoms. API cost only for these records. Round 2 never cuts text.
# -----------------------------------------------------------------------------
$GATE2_BATCH = Join-Path $GATE2 "phase2_openai_batch.jsonl"
$GATE2_RESULTS = Join-Path $GATE2 "phase2_openai_batch_results.jsonl"
$GATE2_FORCE = Join-Path $GATE2 "force_round2_ids.txt"
$ROUND2_COMMON = @((Join-Path $PIPE "phase2_fulltext_gate_v2_budgeted.py"),"--phase1-master",$MASTER150,"--pdf-dir",$PDFDIR,"--manual-pdf-map",$MANUAL_MAP,
  "--evidence-atoms-jsonl",(Join-Path $ATOMS_R "phase2_evidence_atoms_CONTINUE.jsonl"),"--output-dir",$GATE2,"--round","2",
  "--round1-master",(Join-Path $GATE_IMP "phase2_fulltext_master.jsonl"),"--round1-prepared",(Join-Path $GATE "phase2_prepared_records.jsonl"),
  "--round2-max-packet-chars",[string]$PHASE2_ROUND2_MAX_PACKET_CHARS,"--model",$MODEL_PHASE2,"--service-tier",$SERVICE_TIER,
  "--max-output-tokens",[string]$PHASE2_MAX_OUTPUT_TOKENS) + $PHASE2_PACKET_ARGS
if (Test-Path $GATE2_FORCE) { $ROUND2_COMMON += @("--force-round2-ids",$GATE2_FORCE) }
if (-not (Test-StepDone "14b_phase2_round2_export")) {
  $r2Inputs = @((Join-Path $GATE_IMP "phase2_fulltext_master.jsonl"),(Join-Path $ATOMS_R "phase2_evidence_atoms_CONTINUE.jsonl"),$EVIDENCE_POLICY_FILE)
  if (Test-Path $GATE2_FORCE) { $r2Inputs += $GATE2_FORCE }
  if ($PHASE2_ROUND2 -or (Test-Path $GATE2_FORCE)) {
    Invoke-PythonLogged -StepId "14b_phase2_round2_export" -Arguments ($ROUND2_COMMON + @("--mode","export")) | Out-Null
  } else {
    [IO.File]::WriteAllText($GATE2_BATCH, "")
  }
  if ($PHASE2_ROUND2) {
    Invoke-EvidenceRetentionCheck -StepId "14b_retention" -Arguments @("--stage","phase2_complete","--atoms-jsonl",(Join-Path $ATOMS_R "phase2_evidence_atoms_CONTINUE.jsonl"),
      "--round1-prepared",(Join-Path $GATE "phase2_prepared_records.jsonl"),"--round1-master",(Join-Path $GATE_IMP "phase2_fulltext_master.jsonl"),
      "--round2-prepared",(Join-Path $GATE2 "phase2_round2_prepared_records.jsonl"),"--output-dir",$GATE2)
  }
  Write-StepSnapshot -StepId "14b_phase2_round2_export" -Status "completed" -Description "Phase-2 round 2: remaining atoms for records that stay" `
    -Inputs $r2Inputs -Outputs @($GATE2_BATCH) -Metrics @{requests=(Count-Jsonl $GATE2_BATCH)}
}
$round2Requests = Count-Jsonl $GATE2_BATCH
if ($round2Requests -gt 0) {
  Invoke-CTIBatch -StepId "13b_phase2_round2_batch" -InputJsonl $GATE2_BATCH -MergedOutput $GATE2_RESULTS -JobPrefix "ctipedia_phase2_round2"
}
if (-not (Test-StepDone "14c_phase2_round2_import")) {
  $r2Import = $ROUND2_COMMON + @("--mode","import-responses")
  if ($round2Requests -gt 0) { $r2Import += @("--responses-jsonl",$GATE2_RESULTS) }
  Invoke-PythonLogged -StepId "14c_phase2_round2_import" -Arguments $r2Import | Out-Null
  Invoke-PythonLogged -StepId "14c_phase2_round2_validate" -Arguments @(
    (Join-Path $PIPE "slr_validate.py"),"--input",$PHASE2_GATE_MASTER,"--model","phase2_master",
    "--output-dir",(Join-Path $GATE2 "validation"),"--prefix","phase2_fulltext_master_round2"
  ) | Out-Null
  $r2ImpInputs = @((Join-Path $GATE_IMP "phase2_fulltext_master.jsonl"),$GATE2_BATCH)
  if ($round2Requests -gt 0) { $r2ImpInputs += $GATE2_RESULTS }
  Write-StepSnapshot -StepId "14c_phase2_round2_import" -Status "completed" -Description "Phase-2 master after round 2 (round-2 decisions replace round 1)" `
    -Inputs $r2ImpInputs -Outputs @($PHASE2_GATE_MASTER) -Metrics @{records=(Count-Jsonl $PHASE2_GATE_MASTER);round2=$round2Requests}
}
if (-not (Test-Path $PHASE2_REVIEW_XLSX)) {
  Invoke-PythonLogged -StepId "15_phase2_review_create" -Arguments @(
    (Join-Path $PIPE "create_generic_review_bundle.py"),"--input-jsonl",$PHASE2_GATE_MASTER,"--output-dir",$P2_REVIEW,
    "--step-id","phase2_gate_master","--filename-prefix","phase2_gate_master","--next-step","phase3_rq_extraction","--default-auto","YES",
    "--context-field","fulltext_gate.S0_pass","--context-field","fulltext_gate.exclude_code","--context-field","fulltext_gate.S1_superseded","--context-field","fulltext_gate.S4_secondary_study","--context-field","fulltext_gate.rq1_definition_substance","--context-field","fulltext_gate.rq1_gate_level","--context-field","routing.disposition","--context-field","fulltext_gate.judgment_conflict","--context-field","fulltext_gate.rq3_field_dimensions_detected","--context-field","fulltext_gate.rq3_cti_field_link","--context-field","fulltext_gate.rq3_gate_level","--context-field","fulltext_gate.confidence",
    "--context-field","routing.to_a1_rq1_definition_corpus","--context-field","routing.to_a2_rq2_process_corpus","--context-field","routing.to_b_rq3_field_mapping_corpus",
    "--context-field","fulltext_gate.rq2_creation_signal","--context-field","fulltext_gate.rq2_sharing_signal","--context-field","fulltext_gate.rq2_usage_signal","--context-field","fulltext_gate.rq2_feedback_signal"
  ) | Out-Null
}
Invoke-ReviewGate -StepId "15_phase2_master_review" -InputJsonl $PHASE2_GATE_MASTER -ReviewFile $PHASE2_REVIEW_XLSX `
  -OutputDir $P2_REVIEW -ApplyStepId "phase2_gate_master" -Reports @((Join-Path $GATE2 "phase2_fulltext_master.xlsx"),(Join-Path $GATE2 "phase2_round2_report.xlsx")) `
  -Description "Phase-2 master review: EX2/EX3/EX8, B-only, RQ2 input-only, feedback and RQ3 routing"

if (-not (Test-StepDone "16_phase2_final")) {
  Invoke-PythonLogged -StepId "16_phase2_final" -Arguments @(
    (Join-Path $PIPE "phase2_merge_auto_manual_master.py"),"--auto-phase2-master",$PHASE2_REVIEWED_AUTO,"--output-dir",$P2_FINAL
  ) | Out-Null
  Invoke-PythonLogged -StepId "16_phase2_final_validate" -Arguments @(
    (Join-Path $PIPE "slr_validate.py"),"--input",$PHASE2_FINAL,"--model","phase2_master","--output-dir",(Join-Path $P2_FINAL "validation"),"--prefix","phase2_fulltext_master_FINAL"
  ) | Out-Null
  Write-StepSnapshot -StepId "16_phase2_final" -Status "completed" -Description "Reviewed final Phase-2 master created" -Outputs @($PHASE2_FINAL) -Metrics @{records=(Count-Jsonl $PHASE2_FINAL)}
}
if ($SnowballWaveDir) { Complete-SnowballWave "phase2_final" }

# =============================================================================
# 16s SNOWBALLING - CITATION SEARCHING ON THE FULL-TEXT INCLUDES (rc4)
# Seeds: ANALYTIC_KEEP records (wave 1: base corpus, wave k: wave k-1). Backward and forward
# via OpenAlex + Semantic Scholar (+ GROBID reference lists), deduplicated against the corpus and
# all earlier waves; each wave runs Phase 1 -> full texts -> Phase 2 as a child run in
# 16s_snowballing\wave_<k>\run. Phase 3 then codes base + waves (16s_merge).
# =============================================================================
if ($SNOWBALL_ITERATIONS -gt 0) {
  Write-Section ("16s SNOWBALLING - " + [string]$SNOWBALL_ITERATIONS + " WAVE(S), " + $SNOWBALL_DIRECTIONS)
  $snowRegistry = Join-Path $SNOW "snowball_record_registry.jsonl"
  $snowMarkers = @(); $snowPriorCandidates = @(); $snowWaveInputs = @(); $snowWaveMaps = @()
  $seedPhase2 = $PHASE2_FINAL
  $pwshExe = (Get-Process -Id $PID).Path
  for ($k = 1; $k -le $SNOWBALL_ITERATIONS; $k++) {
    $waveDir = Join-Path $SNOW ("wave_" + $k)
    $ccDir = Join-Path $waveDir "cc"
    $waveInput = Join-Path $waveDir "input"
    New-Item -ItemType Directory -Force -Path $waveDir,$ccDir,$waveInput | Out-Null
    $seedsCsv = Join-Path $waveDir "seeds.csv"
    if (-not (Test-StepDone "16s_w${k}_seeds")) {
      $seedArgs = @((Join-Path $PIPE "snowballing.py"),"seeds","--phase2-final",$seedPhase2,"--pdf-map",$MANUAL_MAP,"--output",$seedsCsv)
      foreach ($m in $snowWaveMaps) { $seedArgs += @("--pdf-map",$m) }
      Invoke-PythonLogged -StepId "16s_w${k}_seeds" -Arguments $seedArgs | Out-Null
      Write-StepSnapshot -StepId "16s_w${k}_seeds" -Status "completed" -Description "Snowball seeds of wave $k (full-text includes)" -Inputs @($seedPhase2) -Outputs @($seedsCsv)
    }
    $seedCount = @(Import-Csv $seedsCsv).Count
    if ($seedCount -eq 0) { Write-Host "Welle ${k}: keine Seeds (keine neuen Volltext-Einschluesse) - Schneeballsuche beendet." -ForegroundColor Cyan; break }
    $ccCandidates = Join-Path $ccDir "cc_candidates.jsonl"
    $waveCorpus = Join-Path $waveDir "cc_corpus.jsonl"
    # the commands of the wave, built once: run here, or handed to START_SNOWBALL_EXTERNAL.ps1 unchanged (30.11.2026)
    $corpusArgs = @((Join-Path $PIPE "snowballing.py"),"corpus","--base-corpus",$GROBID_CORPUS_MASTER,"--output",$waveCorpus)
    foreach ($w in $snowWaveInputs) { $corpusArgs += @("--wave-input",$w) }
    $ccArgs = @((Join-Path $PIPE "phase2b_citation_chasing.py"),"--seeds",$seedsCsv,"--corpus",$waveCorpus,"--output-dir",$ccDir,
      "--iteration",[string]$k,"--directions",$SNOWBALL_DIRECTIONS,"--pdf-dir",$PDFDIR,"--pdf-map",$MANUAL_MAP,
      "--cache-dir",(Join-Path $SNOW "_cc_cache"),"--abstract-cache-dir",$ABSTRACT_CACHE,"--year-max",[string]$YEAR_CUTOFF,
      "--runtime-profile",$RUNTIME_PROFILE,"--phase1-model",$MODEL_PHASE1,"--grobid-url",$GROBID_URL)
    if ($USE_GROBID -and $SNOWBALL_USE_GROBID_REFERENCES) { $ccArgs += @("--allow-missing-grobid","--grobid-tei-cache",$GROBID_CACHE_DIR) } else { $ccArgs += "--no-grobid" }
    if ($MAILTO) { $ccArgs += @("--mailto",$MAILTO) }
    if ($snowPriorCandidates.Count -gt 0) { $ccArgs += "--prior-candidates"; $ccArgs += $snowPriorCandidates }
    $greyDecisions = Join-Path $waveDir "cc_grey_decisions.csv"
    if (Test-Path $greyDecisions) { $ccArgs += @("--grey-decisions",$greyDecisions) }
    $citationAudit = Join-Path $waveDir "citation_audit"
    $auditArgs = @((Join-Path $PIPE "snowball_citation_audit.py"),
      "--candidates",$ccCandidates,"--edges",(Join-Path $ccDir "cc_edges.csv"),
      "--seeds",(Join-Path $ccDir "cc_seeds_resolved.csv"),
      "--manifest",(Join-Path $ccDir "cc_run_manifest.json"),"--output-dir",$citationAudit)
    $countDir = Join-Path $waveDir "dedup_preflight"
    $countFile = Join-Path $waveDir "SNOWBALL_COUNT_ONLY.json"
    $countPreflightArgs = @((Join-Path $PIPE "snowball_dedup_preflight.py"),"--candidates",$ccCandidates,"--corpus",$waveCorpus,"--output-dir",$countDir)
    $countArgs = @((Join-Path $PIPE "snowballing.py"),"count-summary","--wave",[string]$k,"--seeds",$seedsCsv,
      "--cc-prisma",(Join-Path $ccDir "cc_prisma_other_methods.json"),"--dedup-summary",(Join-Path $countDir "preflight_summary.json"),"--output",$countFile)
    # 30.11.2026 (Register 21.11): count_only wave outside the runner (CTIPEDIA_SNOWBALL_EXTERNAL=1, or recorded at an earlier start)
    $extSnapshot = Join-Path $STEP_DIR ("16s_w${k}_external.json")
    $extRecorded = $false
    if (Test-Path $extSnapshot) { try { $extRecorded = ((Get-Content $extSnapshot -Raw | ConvertFrom-Json).status -eq "completed") } catch { $extRecorded = $false } }
    if ($SNOWBALL_MODE -eq "count_only" -and ($SNOWBALL_EXTERNAL -or $extRecorded) -and -not (Test-StepDone "16s_w${k}_count_only")) {
      $jobFile = Join-Path $waveDir "EXTERNAL_SNOWBALL_JOB.json"
      if (-not $extRecorded -or -not (Test-Path $jobFile)) {
        $keysPresent = [ordered]@{}
        foreach ($v in @("OPENALEX_API_KEY","S2_API_KEY","SEMANTIC_SCHOLAR_API_KEY")) { $keysPresent[$v] = [bool][Environment]::GetEnvironmentVariable($v) }
        [ordered]@{
          job_version = "snowball_external_v1"; created_utc = [DateTime]::UtcNow.ToString("o"); run_name = $RUN_NAME; run_dir = $RUN
          wave = $k; mode = $SNOWBALL_MODE; seeds = $seedCount; python = $PYTHON; repo = $REPO_ROOT
          config_fingerprint = $PIPELINE_CONFIG_FINGERPRINT; code_fingerprint = $PIPELINE_CODE_FINGERPRINT
          environment_present = $keysPresent; result = $countFile
          steps = @(
            [ordered]@{ id = "16s_w${k}_corpus"; allow_failure = $false; args = $corpusArgs; outputs = @($waveCorpus) },
            [ordered]@{ id = "16s_w${k}_citation_chasing"; allow_failure = $false; args = $ccArgs
                        outputs = @($ccCandidates,(Join-Path $ccDir "cc_report.xlsx"),(Join-Path $ccDir "cc_prisma_other_methods.json")) },
            [ordered]@{ id = "16s_w${k}_citation_audit"; allow_failure = $false; args = $auditArgs; outputs = @() },
            [ordered]@{ id = "16s_w${k}_dedup_preflight"; allow_failure = $true; args = $countPreflightArgs; outputs = @() },
            [ordered]@{ id = "16s_w${k}_count_only"; allow_failure = $false; args = $countArgs; outputs = @($countFile) }
          )
        } | ConvertTo-Json -Depth 8 | Set-Content -Path $jobFile -Encoding utf8
        Write-StepSnapshot -StepId "16s_w${k}_external" -Status "completed" -Description "Snowball wave $k counted only (v4.1 D47), run outside the runner by START_SNOWBALL_EXTERNAL.ps1 beside Phase 3" `
          -Inputs @($seedsCsv) -Outputs @($jobFile) -Metrics @{seeds=$seedCount}
      }
      if (Test-Path $countFile) {
        $cnt = Get-Content $countFile -Raw | ConvertFrom-Json
        Write-Host ("Schneeball Welle ${k} (nur gezaehlt, extern): " + $cnt.seeds + " Seeds, " + $cnt.records_identified_citation_searching + " Treffer, " + $cnt.new_records_for_screening + " neu nach der Suche, " + $cnt.new_after_identity_check + " neu nach der Identitaetspruefung (" + $cnt.unclear_duplicates + " unklar). Details: " + $countFile) -ForegroundColor Cyan
      } else {
        Write-Host ("Schneeball Welle ${k} (nur gezaehlt, D47) laeuft ausserhalb des Runners, parallel zu Phase 3:") -ForegroundColor Cyan
        Write-Host ("  in einem zweiten Fenster START_SNOWBALL_EXTERNAL.cmd im Repo-Ordner starten (laeuft es schon, nichts tun).") -ForegroundColor Cyan
        Write-Host ("  Auftrag: " + $jobFile) -ForegroundColor Cyan
        Write-Host ("  Ergebnis: " + $countFile) -ForegroundColor Cyan
      }
      Write-Host "Der Lauf geht ohne diese Records weiter zu Phase 3; ob sie gescreent werden, entscheidest du spaeter." -ForegroundColor Cyan
      break
    }
    if (-not (Test-StepDone "16s_w${k}_citation_chasing")) {
      Invoke-PythonLogged -StepId "16s_w${k}_corpus" -Arguments $corpusArgs | Out-Null
      Invoke-PythonLogged -StepId "16s_w${k}_citation_chasing" -Arguments $ccArgs | Out-Null
      $ccPrisma = Get-Content (Join-Path $ccDir "cc_prisma_other_methods.json") -Raw | ConvertFrom-Json
      Write-StepSnapshot -StepId "16s_w${k}_citation_chasing" -Status "completed" -Description "Citation chasing wave $k (backward/forward)" `
        -Inputs (@($seedsCsv,$waveCorpus) + $(if (Test-Path $greyDecisions) { @($greyDecisions) } else { @() })) -Outputs @($ccCandidates,(Join-Path $ccDir "cc_report.xlsx"),(Join-Path $ccDir "cc_prisma_other_methods.json")) `
        -Metrics @{seeds=$seedCount;identified=[int]$ccPrisma.records_identified_citation_searching;new_for_screening=[int]$ccPrisma.new_records_for_screening}
    }
    # Structural citation integrity and per-candidate identity/provenance audit.
    Invoke-PythonLogged -StepId "16s_w${k}_citation_audit" -Arguments $auditArgs | Out-Null
    if ($SNOWBALL_MODE -eq "count_only") {
      # v4.1 D47: identity check against the corpus without stopping for unclear duplicates; counts only, no new records
      if (-not (Test-StepDone "16s_w${k}_count_only")) {
        Invoke-PythonLogged -StepId "16s_w${k}_dedup_preflight" -AllowFailure -Arguments $countPreflightArgs | Out-Null
        Invoke-PythonLogged -StepId "16s_w${k}_count_only" -Arguments $countArgs | Out-Null
        $cnt = Get-Content $countFile -Raw | ConvertFrom-Json
        Write-StepSnapshot -StepId "16s_w${k}_count_only" -Status "completed" -Description "Snowball wave $k counted only (v4.1 D47); main run continues without the new records" `
          -Inputs @($seedsCsv,$ccCandidates,$waveCorpus) -Outputs @($countFile,(Join-Path $ccDir "cc_report.xlsx"),(Join-Path $countDir "identity_audit.csv")) `
          -Metrics @{seeds=[int]$cnt.seeds;identified=[int]$cnt.records_identified_citation_searching;new_after_citation_search=[int]$cnt.new_records_for_screening;new_after_identity_check=[int]$cnt.new_after_identity_check;unclear=[int]$cnt.unclear_duplicates}
      }
      $cnt = Get-Content $countFile -Raw | ConvertFrom-Json
      Write-Host ("Schneeball Welle ${k} (nur gezaehlt): " + $cnt.seeds + " Seeds, " + $cnt.records_identified_citation_searching + " Treffer, " + $cnt.new_records_for_screening + " neu nach der Suche, " + $cnt.new_after_identity_check + " neu nach der Identitaetspruefung (" + $cnt.unclear_duplicates + " unklar). Details: " + $countFile) -ForegroundColor Cyan
      Write-Host "Der Lauf geht ohne diese Records weiter zu Phase 3; ob sie gescreent werden, entscheidest du spaeter." -ForegroundColor Cyan
      break
    }
    Confirm-ReportCheckpoint -StepId "16s_w${k}_cc_review" -Description ("Schneeballsuche Welle ${k}: neue Kandidaten und Phase-1-Kostenschaetzung pruefen (cc_report.xlsx, Blatt Summary).") -RedoFromStep "16s_w${k}_citation_chasing" -RedoHint ("Graue Literatur aufnehmen: Blatt Grey_review als " + (Join-Path $waveDir "cc_grey_decisions.csv") + " (review_action=include_for_screening) speichern.") -Files @((Join-Path $ccDir "cc_report.xlsx"),(Join-Path $citationAudit "citation_identity_review.csv"))
    # Fail-closed independent identity audit against ALL corpus records, including prior exclusions and waves.
    $dedupDir = Join-Path $waveDir "dedup_preflight"
    $dedupCandidates = Join-Path $dedupDir "candidates_checked.jsonl"
    $dedupReview = Join-Path $waveDir "dedup_review.csv"
    $dedupArgs = @((Join-Path $PIPE "snowball_dedup_preflight.py"),"--candidates",$ccCandidates,"--corpus",$waveCorpus,"--output-dir",$dedupDir,"--fail-on-review")
    if (Test-Path $dedupReview) { $dedupArgs += @("--review-csv",$dedupReview) }
    # rc6: unclear duplicates no longer stop the run: fill dedup_review.csv, [R] checks again
    while ($true) {
      $dedupArgs = @((Join-Path $PIPE "snowball_dedup_preflight.py"),"--candidates",$ccCandidates,"--corpus",$waveCorpus,"--output-dir",$dedupDir,"--fail-on-review")
      if (Test-Path $dedupReview) { $dedupArgs += @("--review-csv",$dedupReview) }
      $dedupRun = Invoke-PythonLogged -StepId "16s_w${k}_dedup_preflight" -AllowFailure -Arguments $dedupArgs
      if (@($dedupRun.ExitCode)[-1] -eq 0) { break }
      Open-ReviewFiles @((Join-Path $dedupDir "identity_audit.csv"),$dedupReview)
      Write-Host "Unklare Dubletten in Welle ${k}: in $dedupReview je offene Zeile review_action und review_note eintragen, speichern, Excel schliessen." -ForegroundColor Yellow
      $dedupAnswer = Read-Host "[R] erneut pruefen, [X] spaeter fortsetzen"
      if ($dedupAnswer.Trim().ToUpperInvariant() -eq "X") { Stop-ForResume "16s_w${k}_dedup_review" "Dubletten der Schneeball-Welle ${k} offen: $dedupReview" }
    }
    Confirm-ReportCheckpoint -StepId "16s_w${k}_dedup_review" -Description "Identity audit before allocating snowball record IDs; resolve MANUAL_PENDING in dedup_review.csv with review_action and review_note." -Files @((Join-Path $dedupDir "identity_audit.csv"),(Join-Path $ccDir "cc_report.xlsx"))
    if (-not (Test-StepDone "16s_w${k}_delta")) {
      $deltaArgs = @((Join-Path $PIPE "snowballing.py"),"delta","--candidates",$dedupCandidates,"--grey",(Join-Path $ccDir "cc_grey_references.csv"),"--corpus",$waveCorpus,
        "--wave",[string]$k,"--registry",$snowRegistry,"--existing-ids-from",$waveCorpus,"--output-dir",$waveInput)
      Invoke-PythonLogged -StepId "16s_w${k}_delta" -Arguments $deltaArgs | Out-Null
      [ordered]@{ wave=$k; parent_run=$RUN; corpus_master=$waveCorpus; seeds=$seedsCsv; created_utc=(Get-Date).ToUniversalTime().ToString("o") } |
        ConvertTo-Json | Set-Content -Path (Join-Path $waveInput "wave.json") -Encoding UTF8
      Write-StepSnapshot -StepId "16s_w${k}_delta" -Status "completed" -Description "New records of wave $k as Phase-1 input (stable record IDs)" `
        -Inputs @($dedupCandidates) -Outputs @((Join-Path $waveInput "phase1_snowball_candidates.jsonl"),(Join-Path $waveInput "IDs_snowball_candidates.txt"),(Join-Path $waveInput "wave.json"))
    }
    $deltaCount = Count-Jsonl (Join-Path $waveInput "phase1_snowball_candidates.jsonl")
    if ($deltaCount -eq 0) { Write-Host "Welle ${k}: keine neuen Records - Schneeballsuche beendet." -ForegroundColor Cyan; break }
    $marker = Join-Path $waveDir "WAVE_COMPLETE.json"
    if (-not (Test-Path $marker)) {
      Write-Section ("SNOWBALL WAVE " + $k + ": PHASE 1 -> FULL TEXTS -> PHASE 2 FOR " + $deltaCount + " NEW RECORD(S)")
      try { Stop-Transcript | Out-Null } catch { }
      $childArgs = @("-NoProfile","-ExecutionPolicy","Bypass","-File",$PSCommandPath,"-SnowballWaveDir",$waveDir,"-SkipEnvironmentCheck")
      & $pwshExe @childArgs
      $childCode = $LASTEXITCODE
      try { Start-Transcript -Path $TRANSCRIPT -Append | Out-Null } catch { }
      if (-not (Test-Path $marker)) {
        if ($childCode -ne 0) { throw "Snowball wave $k stopped with an error (exit $childCode). Logs: $(Join-Path $waveDir 'run\_orchestrator\logs')" }
        Stop-ForResume "16s_w${k}_wave" "Schneeball-Welle $k wartet (Review, Colab oder Volltext-Checkliste in $waveDir). Danach den Launcher neu starten: die Welle setzt dort fort."
      }
    }
    $waveResult = Get-Content $marker -Raw | ConvertFrom-Json
    $snowMarkers += $marker
    $snowPriorCandidates += $ccCandidates
    $snowWaveInputs += (Join-Path $waveInput "phase1_snowball_candidates.jsonl")
    if ($waveResult.files.pdf_map) { $snowWaveMaps += [string]$waveResult.files.pdf_map }
    if (-not $waveResult.files.phase2_final) { Write-Host "Welle ${k}: kein Record in Phase 2 - keine neuen Seeds." -ForegroundColor Cyan; break }
    $seedPhase2 = [string]$waveResult.files.phase2_final
  }
  if ($snowMarkers.Count -gt 0) {
    if (-not (Test-StepDone "16s_merge")) {
      $mergeArgs = @((Join-Path $PIPE "snowballing.py"),"merge","--output-dir",$SNOW_MERGED,
        "--base-phase1-reviewed",$PHASE1_REVIEWED_MASTER,"--base-phase1-master",$PHASE1_MACHINE_MASTER,"--base-formal-master",$FORMAL_MASTER,"--base-fulltext-chunks",$AUDIT_FULLTEXT_CHUNKS,
        "--base-fulltext-ready",$AUDIT_FULLTEXT_READY,"--base-rescue-ledger",$AUDIT_RESCUE_LEDGER,"--base-semantic",$AUDIT_SEMANTIC,
        "--base-phase2-final",$PHASE2_FINAL,"--base-atoms",$P3_ATOMS)
      foreach ($m in $snowMarkers) { $mergeArgs += @("--wave-marker",$m) }
      Invoke-PythonLogged -StepId "16s_merge" -Arguments $mergeArgs | Out-Null
      Write-StepSnapshot -StepId "16s_merge" -Status "completed" -Description "Base corpus and snowball waves merged for Phase 3; PRISMA other-methods counts" `
        -Inputs (@($PHASE2_FINAL,$P3_ATOMS) + $snowMarkers) -Outputs @((Join-Path $SNOW_MERGED "snowball_merge_summary.json"),(Join-Path $SNOW_MERGED "snowball_prisma_other_methods.json"),(Join-Path $SNOW_MERGED "snowball_prisma_other_methods.xlsx"))
    }
  }
}
if (Set-SnowballMergedInputs) {
  Write-Host ("Phase 3 liest Basis + Schneeball-Wellen: " + $PHASE2_FINAL) -ForegroundColor Cyan
}

# =============================================================================
# PHASE 3 RQ-SPECIFIC EXTRACTION
# =============================================================================
Write-Section "PHASE 3 - RQ1 / RQ2 / RQ3"
Reset-IfOlderEvidencePolicy "17_phase3_export"
if (-not (Test-StepDone "17_phase3_export")) {
  Invoke-PythonLogged -StepId "17_rq1_export" -Arguments @((Join-Path $PIPE "phase3_extract_rq1_definitions.py"),"--phase2-master",$PHASE2_FINAL,"--evidence-atoms-jsonl",$P3_ATOMS,"--output-dir",$RQ1,"--mode","export","--write-batch-jsonl","--model",$MODEL_PHASE3_RQ1,"--service-tier",$SERVICE_TIER,"--max-atoms",[string]$PHASE3_MAX_ATOMS,"--max-atom-chars","1000","--max-output-tokens","9000") | Out-Null
  Invoke-PythonLogged -StepId "17_rq2_export" -Arguments (@((Join-Path $PIPE "phase3_extract_rq2_process_instances.py"),"--phase2-master",$PHASE2_FINAL,"--evidence-atoms-jsonl",$P3_ATOMS,"--output-dir",$RQ2,"--mode","export","--write-batch-jsonl","--model",$MODEL_PHASE3_RQ2,"--service-tier",$SERVICE_TIER,"--max-atoms",[string]$PHASE3_MAX_ATOMS,"--max-atom-chars","1000","--max-output-tokens","14000") + $RQ23_VARIANT_ARGS) | Out-Null
  Invoke-PythonLogged -StepId "17_rq3_export" -Arguments (@((Join-Path $PIPE "phase3_extract_rq3_field_evolution.py"),"--phase2-master",$PHASE2_FINAL,"--evidence-atoms-jsonl",$P3_ATOMS,"--output-dir",$RQ3,"--mode","export","--write-batch-jsonl","--model",$MODEL_PHASE3_RQ3,"--service-tier",$SERVICE_TIER,"--max-atoms",[string]$PHASE3_MAX_ATOMS,"--max-atom-chars","1000","--max-output-tokens","12000") + $RQ23_VARIANT_ARGS) | Out-Null
  Invoke-PythonLogged -StepId "17_rq1_packet_report" -Arguments @((Join-Path $PIPE "jsonl_to_xlsx_report.py"),"--input-jsonl",(Join-Path $RQ1 "phase3_rq1_prepared_records.jsonl"),"--output-xlsx",(Join-Path $RQ1 "phase3_rq1_prepared_records.xlsx"),"--sheet-name","rq1_packets","--full-text-dir",(Join-Path $RQ1 "prompts")) | Out-Null
  Invoke-PythonLogged -StepId "17_rq2_packet_report" -Arguments @((Join-Path $PIPE "jsonl_to_xlsx_report.py"),"--input-jsonl",(Join-Path $RQ2 "phase3_rq2_prepared_records.jsonl"),"--output-xlsx",(Join-Path $RQ2 "phase3_rq2_prepared_records.xlsx"),"--sheet-name","rq2_packets","--full-text-dir",(Join-Path $RQ2 "prompts")) | Out-Null
  Invoke-PythonLogged -StepId "17_rq3_packet_report" -Arguments @((Join-Path $PIPE "jsonl_to_xlsx_report.py"),"--input-jsonl",(Join-Path $RQ3 "phase3_rq3_prepared_records.jsonl"),"--output-xlsx",(Join-Path $RQ3 "phase3_rq3_prepared_records.xlsx"),"--sheet-name","rq3_packets","--full-text-dir",(Join-Path $RQ3 "prompts")) | Out-Null
  Invoke-EvidenceRetentionCheck -StepId "17_retention" -Arguments @("--stage","phase3","--atoms-jsonl",$P3_ATOMS,
    "--phase3-prepared",("rq1=" + (Join-Path $RQ1 "phase3_rq1_prepared_records.jsonl")),"--phase3-prepared",("rq2=" + (Join-Path $RQ2 "phase3_rq2_prepared_records.jsonl")),
    "--phase3-prepared",("rq3=" + (Join-Path $RQ3 "phase3_rq3_prepared_records.jsonl")),"--output-dir",$RQ1)
  Write-StepSnapshot -StepId "17_phase3_export" -Status "completed" -Description "RQ1/RQ2/RQ3 API packets exported" -Inputs @($PHASE2_FINAL,$P3_ATOMS,$EVIDENCE_POLICY_FILE) -Outputs @((Join-Path $RQ1 "phase3_rq1_openai_batch.jsonl"),(Join-Path $RQ2 "phase3_rq2_openai_batch.jsonl"),(Join-Path $RQ3 "phase3_rq3_openai_batch.jsonl"),(Join-Path $RQ1 "phase3_rq1_packet_report.xlsx"),(Join-Path $RQ2 "phase3_rq2_packet_report.xlsx"),(Join-Path $RQ3 "phase3_rq3_packet_report.xlsx"),(Join-Path $RQ1 "phase3_rq1_prepared_records.xlsx"),(Join-Path $RQ2 "phase3_rq2_prepared_records.xlsx"),(Join-Path $RQ3 "phase3_rq3_prepared_records.xlsx")) -Metrics @{rq1=(Count-Jsonl (Join-Path $RQ1 "phase3_rq1_openai_batch.jsonl"));rq2=(Count-Jsonl (Join-Path $RQ2 "phase3_rq2_openai_batch.jsonl"));rq3=(Count-Jsonl (Join-Path $RQ3 "phase3_rq3_openai_batch.jsonl"))}
}
Confirm-ReportCheckpoint -StepId "17b_phase3_packet_review" -Description "RQ-Pakete vor den API-Aufrufen ansehen. Automatisch geprueft: jedes freigegebene Atom ist im Paket seiner Route (phase3_retention_check.xlsx: PASS)." -Files @((Join-Path $RQ1 "phase3_retention_check.xlsx"),(Join-Path $RQ1 "phase3_rq1_packet_report.xlsx"),(Join-Path $RQ2 "phase3_rq2_packet_report.xlsx"),(Join-Path $RQ3 "phase3_rq3_packet_report.xlsx"))
# 16.11.2026: the three tracks are sent side by side (Invoke-CTIBatchParallel); the steps then merge and check as before
$PHASE3_BATCHES = @(
  @{ StepId="18_rq1_batch"; InputJsonl=(Join-Path $RQ1 "phase3_rq1_openai_batch.jsonl"); MergedOutput=(Join-Path $RQ1 "phase3_rq1_batch_results.jsonl"); JobPrefix="ctipedia_phase3_rq1_150" },
  @{ StepId="19_rq2_batch"; InputJsonl=(Join-Path $RQ2 "phase3_rq2_openai_batch.jsonl"); MergedOutput=(Join-Path $RQ2 "phase3_rq2_batch_results.jsonl"); JobPrefix="ctipedia_phase3_rq2_150" },
  @{ StepId="20_rq3_batch"; InputJsonl=(Join-Path $RQ3 "phase3_rq3_openai_batch.jsonl"); MergedOutput=(Join-Path $RQ3 "phase3_rq3_batch_results.jsonl"); JobPrefix="ctipedia_phase3_rq3_150" }
)
Invoke-CTIBatchParallel -Specs $PHASE3_BATCHES
foreach ($b in $PHASE3_BATCHES) { Invoke-CTIBatch @b }

# One import step per track (a repair of one track re-imports only that track); 21_phase3_import marks
# that all three are imported (waited for by helpers and checks). The review workbook the import writes
# is no snapshot output: the reviewer edits it, and a changed output would re-run the import.
$P3_IMPORTS = @(
  @{ step="21_rq1_import"; track="rq1"; results=(Join-Path $RQ1 "phase3_rq1_batch_results.jsonl"); master=(Join-Path $RQ1 "phase3_rq1_definitions_master.jsonl");
     quarantine=(Join-Path $RQ1 "phase3_rq1_invalid_quarantine.jsonl");
     args=@((Join-Path $PIPE "phase3_extract_rq1_definitions.py"),"--phase2-master",$PHASE2_FINAL,"--evidence-atoms-jsonl",$P3_ATOMS,"--output-dir",$RQ1,"--mode","import-responses","--responses-jsonl",(Join-Path $RQ1 "phase3_rq1_batch_results.jsonl"),"--model",$MODEL_PHASE3_RQ1,"--service-tier",$SERVICE_TIER,"--max-atoms",[string]$PHASE3_MAX_ATOMS,"--max-atom-chars","1000","--max-output-tokens","9000") },
  @{ step="21_rq2_import"; track="rq2"; results=(Join-Path $RQ2 "phase3_rq2_batch_results.jsonl"); master=(Join-Path $RQ2 "phase3_rq2_process_master.jsonl");
     quarantine=(Join-Path $RQ2 "phase3_rq2_invalid_quarantine.jsonl");
     args=(@((Join-Path $PIPE "phase3_extract_rq2_process_instances.py"),"--phase2-master",$PHASE2_FINAL,"--evidence-atoms-jsonl",$P3_ATOMS,"--output-dir",$RQ2,"--mode","import-responses","--responses-jsonl",(Join-Path $RQ2 "phase3_rq2_batch_results.jsonl"),"--model",$MODEL_PHASE3_RQ2,"--service-tier",$SERVICE_TIER,"--max-atoms",[string]$PHASE3_MAX_ATOMS,"--max-atom-chars","1000","--max-output-tokens","14000") + $RQ23_VARIANT_ARGS) },
  @{ step="21_rq3_import"; track="rq3"; results=(Join-Path $RQ3 "phase3_rq3_batch_results.jsonl"); master=(Join-Path $RQ3 "phase3_rq3_field_evolution_master.jsonl");
     quarantine=(Join-Path $RQ3 "phase3_rq3_invalid_quarantine.jsonl");
     args=(@((Join-Path $PIPE "phase3_extract_rq3_field_evolution.py"),"--phase2-master",$PHASE2_FINAL,"--evidence-atoms-jsonl",$P3_ATOMS,"--output-dir",$RQ3,"--mode","import-responses","--responses-jsonl",(Join-Path $RQ3 "phase3_rq3_batch_results.jsonl"),"--model",$MODEL_PHASE3_RQ3,"--service-tier",$SERVICE_TIER,"--max-atoms",[string]$PHASE3_MAX_ATOMS,"--max-atom-chars","1000","--max-output-tokens","12000") + $RQ23_VARIANT_ARGS) }
)
# a run started before the split has one combined, completed import: adopt it instead of importing again
$P3_LEGACY_IMPORT = (-not (Test-Path (Join-Path $STEP_DIR "21_rq1_import.json"))) -and (Test-StepDone "21_phase3_import")
foreach ($imp in $P3_IMPORTS) {
  if (Test-StepDone $imp.step) { continue }
  if ($P3_LEGACY_IMPORT -and (Test-Path $imp.master)) {
    Write-StepSnapshot -StepId $imp.step -Status "completed" -Description "$($imp.track.ToUpper()) responses imported (adopted from the combined import of this run)" -Inputs @($imp.results,$PHASE2_FINAL,$P3_ATOMS) -Outputs @($imp.master) -Notes @("adopted: 21_phase3_import of an older runner version")
    continue
  }
  Invoke-PythonLogged -StepId $imp.step -Arguments $imp.args | Out-Null
  $q = Count-Jsonl $imp.quarantine
  if ($q -ne 0) { throw "Phase-3 invalid quarantine is not empty: $($imp.track)=$q ($($imp.quarantine))" }
  Write-StepSnapshot -StepId $imp.step -Status "completed" -Description "$($imp.track.ToUpper()) responses imported" -Inputs @($imp.results,$PHASE2_FINAL,$P3_ATOMS) -Outputs @($imp.master) -Metrics @{quarantine=$q}
}
if (-not (Test-StepDone "21_phase3_import")) {
  Write-StepSnapshot -StepId "21_phase3_import" -Status "completed" -Description "RQ1/RQ2/RQ3 responses imported (all three track imports done)" -Inputs @($P3_IMPORTS | ForEach-Object { $_.master }) -Metrics @{rq1=(Count-Jsonl $P3_IMPORTS[0].master);rq2=(Count-Jsonl $P3_IMPORTS[1].master);rq3=(Count-Jsonl $P3_IMPORTS[2].master)}
}
# J7 pre-freeze audit: primary unreviewed Phase-3 answers, before human adjudication.
# This is a review trigger (5% 'other'), not an automatic vocabulary change.
$J7_RUN = Join-Path $RUN "21a_j7_primary"
if (-not (Test-StepDone "21a_j7_primary")) {
  Invoke-PythonLogged -StepId "21a_j7_primary" -Arguments @((Join-Path $PIPE "j7_other_rate_gate.py"),
    "--rq1-master",(Join-Path $RQ1 "phase3_rq1_definitions_master.jsonl"),
    "--rq3-master",(Join-Path $RQ3 "phase3_rq3_field_evolution_master.jsonl"),
    "--label","primary_gpt","--output-dir",$J7_RUN) | Out-Null
  Write-StepSnapshot -StepId "21a_j7_primary" -Status "completed" -Description "J7 pre-freeze other-rate review on unreviewed primary responses" -Inputs @((Join-Path $RQ1 "phase3_rq1_definitions_master.jsonl"),(Join-Path $RQ3 "phase3_rq3_field_evolution_master.jsonl")) -Outputs @((Join-Path $J7_RUN "j7_other_rate_gate_primary_gpt.json"),(Join-Path $J7_RUN "j7_other_rate_gate_primary_gpt.xlsx"))
}
Invoke-ReviewGate -StepId "22_rq1_review" -InputJsonl (Join-Path $RQ1 "phase3_rq1_definitions_master.jsonl") -ReviewFile (Join-Path $RQ1 "review\phase3_rq1_extraction_review.xlsx") -OutputDir (Join-Path $RQ1 "reviewed") -ApplyStepId "phase3_rq1_extraction" -Reports @((Join-Path $RQ1 "phase3_rq1_definitions.xlsx")) -Description "RQ1 instance review: definitions, intelligence meaning, lineages and boundaries" -RequireNoStoppedRecords
Invoke-ReviewGate -StepId "23_rq2_review" -InputJsonl (Join-Path $RQ2 "phase3_rq2_process_master.jsonl") -ReviewFile (Join-Path $RQ2 "review\phase3_rq2_extraction_review.xlsx") -OutputDir (Join-Path $RQ2 "reviewed") -ApplyStepId "phase3_rq2_extraction" -Reports @((Join-Path $RQ2 "phase3_rq2_process_instances.xlsx")) -Description "RQ2 instance review: creation, sharing, usage, feedback, pathways and relations" -RequireNoStoppedRecords
Invoke-ReviewGate -StepId "24_rq3_review" -InputJsonl (Join-Path $RQ3 "phase3_rq3_field_evolution_master.jsonl") -ReviewFile (Join-Path $RQ3 "review\phase3_rq3_extraction_review.xlsx") -OutputDir (Join-Path $RQ3 "reviewed") -ApplyStepId "phase3_rq3_extraction" -Reports @((Join-Path $RQ3 "phase3_rq3_field_evolution.xlsx")) -Description "RQ3 instance review: evolution, maturity, methods, AI/ML/LLM and cross-RQ relations" -RequireNoStoppedRecords

# =============================================================================
# PHASE 3 MERGE / BRIDGE / SHARED VECTOR
# =============================================================================
Write-Section "PHASE 3.4-3.6 - COVERAGE, BRIDGES, SHARED VECTOR"
if (-not (Test-StepDone "25_phase3_merge")) {
  Invoke-PythonLogged -StepId "25_phase3_merge" -Arguments @(
    (Join-Path $PIPE "phase3_merge_codebook_master.py"),"--phase2-master",$PHASE2_FINAL,
    "--rq1-master",(Join-Path $RQ1 "reviewed\phase3_rq1_definitions_master_CONTINUE.jsonl"),
    "--rq2-master",(Join-Path $RQ2 "reviewed\phase3_rq2_process_master_CONTINUE.jsonl"),
    "--rq3-master",(Join-Path $RQ3 "reviewed\phase3_rq3_field_evolution_master_CONTINUE.jsonl"),
    "--rq1-invalid",(Join-Path $RQ1 "phase3_rq1_invalid_quarantine.jsonl"),"--rq2-invalid",(Join-Path $RQ2 "phase3_rq2_invalid_quarantine.jsonl"),"--rq3-invalid",(Join-Path $RQ3 "phase3_rq3_invalid_quarantine.jsonl"),
    "--output-dir",$P3_MERGE
  ) | Out-Null
  if ((Count-Jsonl (Join-Path $P3_MERGE "phase3_codebook_master.jsonl")) -eq 0) { throw "Phase-3 analytic merge is empty" }
  Write-StepSnapshot -StepId "25_phase3_merge" -Status "completed" -Description "Full-coverage Phase-3 master built" -Outputs @((Join-Path $P3_MERGE "phase3_codebook_master.jsonl"),(Join-Path $P3_MERGE "phase3_coverage_matrix.xlsx")) -Metrics @{records=(Count-Jsonl (Join-Path $P3_MERGE "phase3_codebook_master.jsonl"))}
}
Invoke-ReviewGate -StepId "25b_phase3_merge_review" -InputJsonl (Join-Path $P3_MERGE "phase3_codebook_master.jsonl") -ReviewFile (Join-Path $P3_MERGE "review\phase3_merged_master_review.xlsx") -OutputDir $P3_MERGE_R -ApplyStepId "phase3_merged_master" -Reports @((Join-Path $P3_MERGE "phase3_coverage_matrix.xlsx")) -Description "Phase-3 full-coverage review: routing, zero instances, missing and invalid responses" -RequireNoStoppedRecords

if (-not (Test-StepDone "26_bridge")) {
  Invoke-PythonLogged -StepId "26_bridge" -Arguments @((Join-Path $PIPE "phase3_build_cross_rq_bridge.py"),"--phase3-master",$PHASE3_MASTER,"--output-dir",$BRIDGE) | Out-Null
  Invoke-PythonLogged -StepId "26_bridge_validate" -Arguments @((Join-Path $PIPE "slr_validate.py"),"--input",(Join-Path $BRIDGE "phase3_cross_rq_bridges.jsonl"),"--model","cross_rq_bridge","--output-dir",(Join-Path $BRIDGE "validation"),"--prefix","phase3_cross_rq_bridges") | Out-Null
  Write-StepSnapshot -StepId "26_bridge" -Status "completed" -Description "Cross-RQ bridges generated and validated" -Outputs @((Join-Path $BRIDGE "phase3_cross_rq_bridges.jsonl"),(Join-Path $BRIDGE "phase3_codebook_master_with_cross_rq_bridge.jsonl"))
}
Invoke-ReviewGate -StepId "26b_bridge_review" -InputJsonl (Join-Path $BRIDGE "phase3_codebook_master_with_cross_rq_bridge.jsonl") -ReviewFile (Join-Path $BRIDGE "review\phase3_cross_rq_bridge_review.xlsx") -OutputDir $BRIDGE_R -ApplyStepId "phase3_cross_rq_bridge" -Reports @((Join-Path $BRIDGE "phase3_cross_rq_bridges.xlsx")) -Description "Cross-RQ bridge review: shared atoms, coded relations and deterministic inference rules" -RequireNoStoppedRecords

if (-not (Test-StepDone "27_shared")) {
  Invoke-PythonLogged -StepId "27_shared" -Arguments @((Join-Path $PIPE "phase3_build_shared_concept_vector.py"),"--phase3-master",$BRIDGE_MASTER,"--output-dir",$SHARED) | Out-Null
  Invoke-PythonLogged -StepId "27_shared_validate" -Arguments @((Join-Path $PIPE "slr_validate.py"),"--input",(Join-Path $SHARED "phase3_shared_cti_concept_vectors.jsonl"),"--model","shared_concept_vector","--output-dir",(Join-Path $SHARED "validation"),"--prefix","phase3_shared_concept_vectors") | Out-Null
  Write-StepSnapshot -StepId "27_shared" -Status "completed" -Description "Shared CTI Concept Vectors generated" -Outputs @((Join-Path $SHARED "phase3_shared_cti_concept_vectors.jsonl"))
}
Invoke-ReviewGate -StepId "27b_shared_review" -InputJsonl (Join-Path $SHARED "phase3_shared_cti_concept_vectors.jsonl") -ReviewFile (Join-Path $SHARED "review\phase3_shared_concept_vector_review.xlsx") -OutputDir $SHARED_R -ApplyStepId "phase3_shared_concept_vector" -Reports @((Join-Path $SHARED "phase3_shared_cti_concept_vectors.xlsx")) -Description "Shared concept vector review across RQ1, RQ2 and RQ3" -RequireNoStoppedRecords
if ((Count-Jsonl $BRIDGE_MASTER) -ne (Count-Jsonl $SHARED_VECTORS)) { throw "Shared Concept Vector coverage mismatch for adjudicated analytic records" }

# =============================================================================
# PHASE 4
# =============================================================================
Write-Section "PHASE 4 - SYNTHESIS"
if (-not (Test-StepDone "28_p4_rq1")) {
  Invoke-PythonLogged -StepId "28_p4_rq1" -Arguments @((Join-Path $PIPE "phase4_rq1_build_concept_matrix.py"),"--phase3-master",$BRIDGE_MASTER,"--output-dir",$P4_RQ1) | Out-Null
  Invoke-PythonLogged -StepId "28_p4_rq1_validate" -Arguments @((Join-Path $PIPE "slr_validate.py"),"--input",(Join-Path $P4_RQ1 "rq1_record_artifacts.jsonl"),"--model","phase4_rq1_record_artifact","--output-dir",(Join-Path $P4_RQ1 "validation"),"--prefix","phase4_rq1_record_artifacts") | Out-Null
  Write-StepSnapshot -StepId "28_p4_rq1" -Status "completed" -Description "RQ1 Concept Matrix and framework built" -Outputs @((Join-Path $P4_RQ1 "rq1_record_artifacts.jsonl"),(Join-Path $P4_RQ1 "rq1_cti_concept_matrix.xlsx"))
}
Invoke-ReviewGate -StepId "28b_p4_rq1_review" -InputJsonl (Join-Path $P4_RQ1 "rq1_record_artifacts.jsonl") -ReviewFile (Join-Path $P4_RQ1 "review\phase4_rq1_concept_matrix_review.xlsx") -OutputDir $P4_RQ1_R -ApplyStepId "phase4_rq1_concept_matrix" -Reports @((Join-Path $P4_RQ1 "rq1_cti_concept_matrix.xlsx"),(Join-Path $P4_RQ1 "rq1_intelligence_meaning_typology.xlsx"),(Join-Path $P4_RQ1 "rq1_intelligence_status_conditions.xlsx"),(Join-Path $P4_RQ1 "rq1_boundary_and_lineage_map.xlsx")) -Description "Phase-4 RQ1 synthesis review" -RequireNoStoppedRecords

if (-not (Test-StepDone "29_p4_rq2")) {
  Invoke-PythonLogged -StepId "29_p4_rq2" -Arguments @((Join-Path $PIPE "phase4_rq2_build_intelligence_production_model.py"),"--phase3-master",$BRIDGE_MASTER,"--output-dir",$P4_RQ2) | Out-Null
  Invoke-PythonLogged -StepId "29_p4_rq2_validate" -Arguments @((Join-Path $PIPE "slr_validate.py"),"--input",(Join-Path $P4_RQ2 "rq2_record_artifacts.jsonl"),"--model","phase4_rq2_record_artifact","--output-dir",(Join-Path $P4_RQ2 "validation"),"--prefix","phase4_rq2_record_artifacts") | Out-Null
  Write-StepSnapshot -StepId "29_p4_rq2" -Status "completed" -Description "RQ2 Intelligence Production Meta-Model built" -Outputs @((Join-Path $P4_RQ2 "rq2_record_artifacts.jsonl"),(Join-Path $P4_RQ2 "rq2_cti_intelligence_production_meta_model.json"))
}
Invoke-ReviewGate -StepId "29b_p4_rq2_review" -InputJsonl (Join-Path $P4_RQ2 "rq2_record_artifacts.jsonl") -ReviewFile (Join-Path $P4_RQ2 "review\phase4_rq2_intelligence_production_model_review.xlsx") -OutputDir $P4_RQ2_R -ApplyStepId "phase4_rq2_intelligence_production_model" -Reports @((Join-Path $P4_RQ2 "rq2_creation_sharing_usage_feedback_matrix.xlsx"),(Join-Path $P4_RQ2 "rq2_actor_artifact_activity_matrix.xlsx"),(Join-Path $P4_RQ2 "rq2_requirements_consumers_use_matrix.xlsx"),(Join-Path $P4_RQ2 "rq2_feedback_evidence_matrix.xlsx"),(Join-Path $P4_RQ2 "rq2_pathway_typology.xlsx"),(Join-Path $P4_RQ2 "rq2_actor_cooccurrence_only.xlsx")) -Description "Phase-4 RQ2 synthesis review" -RequireNoStoppedRecords

if (-not (Test-StepDone "30_p4_rq3")) {
  Invoke-PythonLogged -StepId "30_p4_rq3" -Arguments @((Join-Path $PIPE "phase4_rq3_build_field_evolution_map.py"),"--phase3-master",$BRIDGE_MASTER,"--output-dir",$P4_RQ3) | Out-Null
  Invoke-PythonLogged -StepId "30_p4_rq3_validate" -Arguments @((Join-Path $PIPE "slr_validate.py"),"--input",(Join-Path $P4_RQ3 "rq3_record_artifacts.jsonl"),"--model","phase4_rq3_record_artifact","--output-dir",(Join-Path $P4_RQ3 "validation"),"--prefix","phase4_rq3_record_artifacts") | Out-Null
  Write-StepSnapshot -StepId "30_p4_rq3" -Status "completed" -Description "RQ3 Field Evolution and Maturity Model built" -Outputs @((Join-Path $P4_RQ3 "rq3_record_artifacts.jsonl"),(Join-Path $P4_RQ3 "rq3_cti_evolution_and_maturity_model.json"))
}
Invoke-ReviewGate -StepId "30b_p4_rq3_review" -InputJsonl (Join-Path $P4_RQ3 "rq3_record_artifacts.jsonl") -ReviewFile (Join-Path $P4_RQ3 "review\phase4_rq3_field_evolution_map_review.xlsx") -OutputDir $P4_RQ3_R -ApplyStepId "phase4_rq3_field_evolution_map" -Reports @((Join-Path $P4_RQ3 "rq3_field_evolution_map.xlsx"),(Join-Path $P4_RQ3 "rq3_temporal_evolution_matrix.xlsx"),(Join-Path $P4_RQ3 "rq3_evaluation_maturity_matrix.xlsx"),(Join-Path $P4_RQ3 "rq3_representation_evaluation_depth_matrix.xlsx"),(Join-Path $P4_RQ3 "rq3_slr_derived_trends.xlsx"),(Join-Path $P4_RQ3 "rq3_synthesis_author_review.xlsx")) -Description "Phase-4 RQ3 synthesis review" -RequireNoStoppedRecords

if (-not (Test-StepDone "31_p4_integration")) {
  Invoke-PythonLogged -StepId "31_p4_integration" -Arguments @(
    (Join-Path $PIPE "phase4_build_cross_rq_integration.py"),"--phase3-master-with-bridge",$BRIDGE_MASTER,"--shared-concept-vectors",$SHARED_VECTORS,
    "--rq1-record-artifacts-reviewed",(Join-Path $P4_RQ1_R "rq1_record_artifacts_CONTINUE.jsonl"),
    "--rq2-record-artifacts-reviewed",(Join-Path $P4_RQ2_R "rq2_record_artifacts_CONTINUE.jsonl"),
    "--rq3-record-artifacts-reviewed",(Join-Path $P4_RQ3_R "rq3_record_artifacts_CONTINUE.jsonl"),
    "--rq3-syntheses",(Join-Path $P4_RQ3 "rq3_slr_derived_trends.jsonl"),"--output-dir",$P4_INT
  ) | Out-Null
  Write-StepSnapshot -StepId "31_p4_integration" -Status "completed" -Description "Integrated CTIpedia artifact built" -Outputs @((Join-Path $P4_INT "ctipedia_integrated_record_artifacts.jsonl"),(Join-Path $P4_INT "ctipedia_integrated_dsr_artifact.json"),(Join-Path $P4_INT "ctipedia_rq1_rq2_rq3_integration_matrix.xlsx"),(Join-Path $P4_INT "ctipedia_relational_intelligence_evidence_matrix.xlsx"))
}
Invoke-ReviewGate -StepId "31b_p4_integration_review" -InputJsonl (Join-Path $P4_INT "ctipedia_integrated_record_artifacts.jsonl") -ReviewFile (Join-Path $P4_INT "review\phase4_cross_rq_integration_review.xlsx") -OutputDir $P4_INT_R -ApplyStepId "phase4_cross_rq_integration" -Reports @((Join-Path $P4_INT "ctipedia_rq1_rq2_rq3_integration_matrix.xlsx"),(Join-Path $P4_INT "ctipedia_relational_intelligence_evidence_matrix.xlsx"),(Join-Path $P4_INT "ctipedia_integrated_dsr_artifact.json")) -Description "Final cross-RQ CTIpedia integration review" -RequireNoStoppedRecords
if ((Count-Jsonl $FINAL_CTIPEDIA) -eq 0) { throw "Integrated CTIpedia artifact is empty" }
if ((Count-Jsonl $FINAL_CTIPEDIA) -gt (Count-Jsonl $BRIDGE_MASTER)) { throw "Integrated artifact contains more records than adjudicated analytic master" }

# =============================================================================
# INDEPENDENT VALIDATION SAMPLE (NON-BLOCKING FOR TECHNICAL PIPELINE)
# =============================================================================
if ($GENERATE_VALIDATION_SAMPLE -and -not (Test-StepDone "32_validation_sample")) {
  Invoke-PythonLogged -StepId "32_validation_sample" -Arguments @(
    (Join-Path $PIPE "build_validation_sample.py"),
    "--formal-master",$FORMAL_MASTER,
    "--phase1-master",$PHASE1_MACHINE_MASTER,
    "--phase1-continue",$PHASE1_REVIEWED_MASTER,
    "--phase2-final",$PHASE2_FINAL,
    "--phase2-machine",$PHASE2_GATE_MASTER,
    "--phase3-master",$BRIDGE_MASTER,
    "--evidence-atoms",$P3_ATOMS,
    "--study-sample-size",[string]$VALIDATION_SAMPLE_SIZE,
    "--instances-per-track",[string]$VALIDATION_MAX_INSTANCES_PER_TRACK,
    "--seed",[string]$VALIDATION_SEED,
    "--output-dir",$VALIDATION
  ) | Out-Null
  Write-StepSnapshot -StepId "32_validation_sample" -Status "completed" -Description "Deterministic stratified two-reviewer validation package created" `
    -Inputs @($PHASE1_MACHINE_MASTER,$PHASE1_REVIEWED_MASTER,$PHASE2_GATE_MASTER,$PHASE2_FINAL,$BRIDGE_MASTER,$P3_ATOMS) `
    -Outputs @((Join-Path $VALIDATION "validation_study_sample_manifest.jsonl"),(Join-Path $VALIDATION "validation_reviewer_A.xlsx"),(Join-Path $VALIDATION "validation_reviewer_B.xlsx"))
}

if (-not [string]::IsNullOrWhiteSpace($VALIDATION_REVIEWER_A_COMPLETED) -and -not [string]::IsNullOrWhiteSpace($VALIDATION_REVIEWER_B_COMPLETED)) {
  if (-not (Test-Path $VALIDATION_REVIEWER_A_COMPLETED)) { throw "Completed validation reviewer A workbook missing: $VALIDATION_REVIEWER_A_COMPLETED" }
  if (-not (Test-Path $VALIDATION_REVIEWER_B_COMPLETED)) { throw "Completed validation reviewer B workbook missing: $VALIDATION_REVIEWER_B_COMPLETED" }
  if (-not (Test-StepDone "32b_validation_agreement")) {
    $agreementArgs = @(
      (Join-Path $PIPE "evaluate_validation_agreement.py"),
      "--reviewer-a",$VALIDATION_REVIEWER_A_COMPLETED,
      "--reviewer-b",$VALIDATION_REVIEWER_B_COMPLETED,
      "--auto-reference",(Join-Path $VALIDATION "validation_auto_reference.jsonl"),
      "--sample-manifest",(Join-Path $VALIDATION "validation_study_sample_manifest.jsonl"),
      "--output-dir",(Join-Path $VALIDATION "agreement")
    )
    if (-not [string]::IsNullOrWhiteSpace($VALIDATION_GOLD_WORKBOOK)) {
      if (-not (Test-Path $VALIDATION_GOLD_WORKBOOK)) { throw "Validation gold workbook missing: $VALIDATION_GOLD_WORKBOOK" }
      $agreementArgs += @("--gold-workbook",$VALIDATION_GOLD_WORKBOOK)
    }
    Invoke-PythonLogged -StepId "32b_validation_agreement" -Arguments $agreementArgs | Out-Null
    Write-StepSnapshot -StepId "32b_validation_agreement" -Status "completed" -Description "Independent-review agreement and optional auto-vs-gold validity metrics calculated" `
      -Inputs @($VALIDATION_REVIEWER_A_COMPLETED,$VALIDATION_REVIEWER_B_COMPLETED) `
      -Outputs @((Join-Path $VALIDATION "agreement\validation_agreement_summary.json"),(Join-Path $VALIDATION "agreement\validation_agreement_metrics.xlsx"))
  }
}

# =============================================================================
# REGRESSION AUDIT + OPTIONAL OLD/NEW COMPARISON
# =============================================================================
if (-not (Test-StepDone "33_regression_audit")) {
  $auditArgs = @(
    (Join-Path $PIPE "pipeline_regression_audit.py"),
    "--phase1-master",$PHASE1_REVIEWED_MASTER,
    "--fulltext-chunks",$AUDIT_FULLTEXT_CHUNKS,
    "--fulltext-ready",$AUDIT_FULLTEXT_READY,
    "--rescue-ledger",$AUDIT_RESCUE_LEDGER,
    "--semantic",$AUDIT_SEMANTIC,
    "--phase2-final",$PHASE2_FINAL,
    # rc4 (F41): the adjudicated master that vectors and integration use, not the pre-review merge
    "--phase3-master",$BRIDGE_MASTER,
    "--bridges",(Join-Path $BRIDGE "phase3_cross_rq_bridges.jsonl"),
    "--shared-vectors",$SHARED_VECTORS,
    "--integrated",$FINAL_CTIPEDIA,
    "--output-dir",$REGRESSION,
    # S500 review 15.11.2026: Phase-1 exclusions count as input; 25b route removals leave the analytic corpus
    "--phase1-stop",(Join-Path $P1_REVIEW (([IO.Path]::GetFileNameWithoutExtension($PHASE1_SOURCE_MASTER)) + "_STOP.jsonl")),
    "--phase3-merged-reviewed",(Join-Path $P3_MERGE_R "phase3_codebook_master_REVIEWED.jsonl")
  )
  # rc4: snowball records that reached the full-text accounting count as input records as well
  if ($EXPECTED_INPUT_COUNT -gt 0) { $auditArgs += @("--expected-input-count",[string]($EXPECTED_INPUT_COUNT + $SNOWBALL_RECORDS_IN_AUDIT)) }
  foreach ($reviewPath in @(
    (Join-Path $CHUNKS "review\phase2_fulltext_chunks_review.xlsx"),
    (Join-Path $SEM "review\phase2_semantic_candidates_review.xlsx"),
    $PHASE2_REVIEW_XLSX,
    (Join-Path $RQ1 "review\phase3_rq1_extraction_review.xlsx"),
    (Join-Path $RQ2 "review\phase3_rq2_extraction_review.xlsx"),
    (Join-Path $RQ3 "review\phase3_rq3_extraction_review.xlsx"),
    (Join-Path $P3_MERGE "review\phase3_merged_master_review.xlsx")
  )) { if (Test-Path $reviewPath) { $auditArgs += @("--review-workbook",$reviewPath) } }
  Invoke-PythonLogged -StepId "33_regression_audit" -Arguments $auditArgs | Out-Null
  Write-StepSnapshot -StepId "33_regression_audit" -Status "completed" -Description "P0/P1 regression invariants passed" `
    -Inputs @($PHASE1_REVIEWED_MASTER,$PHASE2_FINAL,(Join-Path $P3_MERGE "phase3_codebook_master.jsonl"),$FINAL_CTIPEDIA) `
    -Outputs @((Join-Path $REGRESSION "pipeline_regression_audit_summary.json"),(Join-Path $REGRESSION "pipeline_regression_audit_failures.xlsx"))
}

if (-not [string]::IsNullOrWhiteSpace($COMPARE_BASELINE_JSONL) -and (Test-Path $COMPARE_BASELINE_JSONL) -and -not (Test-StepDone "34_old_vs_new_compare")) {
  Invoke-PythonLogged -StepId "34_old_vs_new_compare" -Arguments @(
    (Join-Path $PIPE "compare_pipeline_runs.py"),"--old-jsonl",$COMPARE_BASELINE_JSONL,
    "--new-jsonl",(Join-Path $P3_MERGE "phase3_codebook_master.jsonl"),"--output-dir",$COMPARISON
  ) | Out-Null
  Write-StepSnapshot -StepId "34_old_vs_new_compare" -Status "completed" -Description "Record-level old-vs-new comparison created" `
    -Inputs @($COMPARE_BASELINE_JSONL,(Join-Path $P3_MERGE "phase3_codebook_master.jsonl")) `
    -Outputs @((Join-Path $COMPARISON "pipeline_run_comparison.xlsx"),(Join-Path $COMPARISON "pipeline_run_comparison_summary.json"))
}

# =============================================================================
# FINAL REVIEW BUNDLE
# =============================================================================
Write-Section "FINAL REVIEW JSON + XLSX"
Build-PipelineReviewBundle
Write-StepSnapshot -StepId "35_final_review_bundle" -Status "completed" -Description "Consolidated review JSON and multi-sheet XLSX created" -Outputs @((Join-Path $REVIEW_DIR "CTIpedia_150_FULL_REVIEW_FINAL.json"),(Join-Path $REVIEW_DIR "CTIpedia_150_FULL_REVIEW_FINAL.xlsx")) -Metrics @{final_records=(Count-Jsonl $FINAL_CTIPEDIA)}
if (-not $SnowballWaveDir -and (Test-Path $LAST_RUN_FILE)) {
  try { $lr = Get-Content $LAST_RUN_FILE -Raw | ConvertFrom-Json; if ([string]$lr.run_dir -eq $RUN) { $lr.completed = $true; $lr | ConvertTo-Json -Depth 5 | Set-Content -Path $LAST_RUN_FILE -Encoding UTF8 } } catch { }
}

Write-Host ""
Write-Host "PIPELINE COMPLETE" -ForegroundColor Green
Write-Host "Final CTIpedia records: $FINAL_CTIPEDIA" -ForegroundColor Green
Write-Host "Review JSON: $(Join-Path $REVIEW_DIR 'CTIpedia_150_FULL_REVIEW_FINAL.json')" -ForegroundColor Green
Write-Host "Review XLSX: $(Join-Path $REVIEW_DIR 'CTIpedia_150_FULL_REVIEW_FINAL.xlsx')" -ForegroundColor Green
# Explicit opt-in for external Anthropic API calls after a complete primary run.
if ($env:CTIPEDIA_RUN_CLAUDE_SECOND_CODER -eq "1") {
  Write-Section "CROSS-MODEL SECOND CODER (Anthropic; external API)"
  & (Get-Process -Id $PID).Path -NoProfile -ExecutionPolicy Bypass -File (Join-Path $PIPE "RUN_CLAUDE_SECOND_CODER.ps1") -RunName $RUN_NAME
  if ($LASTEXITCODE -ne 0) { throw "Claude second coder failed; primary outputs remain intact" }
}
Write-Host "Validation sample: $(Join-Path $VALIDATION 'validation_sample_summary.json')" -ForegroundColor Green
Write-Host "Regression audit: $(Join-Path $REGRESSION 'pipeline_regression_audit_summary.json')" -ForegroundColor Green
# All canonical run artifacts already live under results/<run_name>; no secondary sync path is used.
Open-ReviewFiles @((Join-Path $REVIEW_DIR "CTIpedia_150_FULL_REVIEW_FINAL.xlsx"),(Join-Path $REVIEW_DIR "CTIpedia_150_FULL_REVIEW_FINAL.json"))
try { Stop-Transcript | Out-Null } catch { }
