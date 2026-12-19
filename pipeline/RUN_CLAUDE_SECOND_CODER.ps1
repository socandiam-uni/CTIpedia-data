#requires -Version 5.1
<#
CTIpedia - independent Claude second coder + J7 Other-rate gate for one finished run.

Run this AFTER the primary run (RUN_CTIpedia_30_ONECLICK_EX569.ps1) has produced its
OpenAI request files and imported masters. For every stage it
  1. exports the byte-identical primary requests to Anthropic Message Batches,
  2. submits them, waits for the results and converts them,
  3. imports them with the unchanged phase script into <RUN>\xmodel_claude\<stage>\imported,
  4. compares the unreviewed primary and secondary masters (inter-model agreement).
Finally it runs the J7 Other-rate gate for the primary model (freeze basis),
for Claude (sensitivity) and for the reviewed Phase-4 audits.

Models are tier-matched per stage (see claude_second_coder.py):
  phase1 -> claude-haiku-5-5 (primary gpt-5.6-luna)
  phase2, phase3_rq1/2/3 -> claude-sonnet-5-5 (primary gpt-5.6-terra)
Effort is medium, like the primary reasoning.effort.

Requires ANTHROPIC_API_KEY. The script is resumable: finished steps are skipped.
Primary outputs are never modified.

Branch feature/grobid-architecture: the OneClick runner writes to <run_name>_grobid
(<run_name>_grobid_off with CTIPEDIA_GROBID_STAGE_MODE=off). Without -RunName this script
derives the same folder name from CTIPEDIA_RUN_NAME and CTIPEDIA_GROBID_STAGE_MODE. A run
folder without that suffix was produced on main: run its second coder on main, because the
import step re-uses the phase scripts of the checked-out code (RQ1 origin resolution differs).

Examples
  $env:ANTHROPIC_API_KEY = "<key>"
  .\pipeline\RUN_CLAUDE_SECOND_CODER.ps1 -RunName l7_e2e_pilot_24_grobid -DryRun
  .\pipeline\RUN_CLAUDE_SECOND_CODER.ps1 -RunName l7_e2e_pilot_24_grobid
  .\pipeline\RUN_CLAUDE_SECOND_CODER.ps1 -RunName l7_e2e_pilot_24_grobid -J7Only
  .\pipeline\RUN_CLAUDE_SECOND_CODER.ps1 -RunName l7_rc4_500 -SampleFraction 0.2 -SampleMinimum 150
#>
param(
  [string]$RunName = "",
  [string]$RunDirectory = "",
  [switch]$SkipSnowballWaves,
  [string[]]$Stages = @("phase1","phase2","phase3_rq1","phase3_rq2","phase3_rq3"),
  [string]$Python = "python",
  [switch]$DryRun,
  [switch]$J7Only,
  [switch]$SkipEnvironmentCheck,
  [double]$SampleFraction = 0.20,
  [int]$SampleMinimum = 150,
  [int]$PilotAllIfAtMost = 30,
  [int]$SampleSeed = 20261029,
  [switch]$FullSecondCoding
)

$ErrorActionPreference = "Stop"
# "-Stages phase1,phase2" through pwsh -File arrives as one string; split it (START_S500_RUN calls the script that way)
$Stages = @($Stages | ForEach-Object { $_ -split "," } | ForEach-Object { $_.Trim() } | Where-Object { $_ })
$PIPE = $PSScriptRoot
$REPO_ROOT = Split-Path -Parent $PIPE
# Run folder naming of the OneClick runner on this branch (see RUN_CTIpedia_30_ONECLICK_EX569.ps1)
$GROBID_STAGE_MODE = if ($env:CTIPEDIA_GROBID_STAGE_MODE) { $env:CTIPEDIA_GROBID_STAGE_MODE.Trim().ToLowerInvariant() } else { "auto" }
$RUN_NAME_SUFFIX = if ($GROBID_STAGE_MODE -eq "off") { "_grobid_off" } else { "_grobid" }
# rc7 D33 off (CTIPEDIA_VALUE_CITATIONS=0, as in the run): the importers need the same schema as the requests
$RQ23_VARIANT_ARGS = if ($env:CTIPEDIA_VALUE_CITATIONS -eq "0") { @("--no-value-citations") } else { @() }
if ([string]::IsNullOrWhiteSpace($RunName)) {
  $base = if ($env:CTIPEDIA_RUN_NAME) { $env:CTIPEDIA_RUN_NAME } else { "l7_e2e_pilot_24" }
  $RunName = if ($base.EndsWith($RUN_NAME_SUFFIX)) { $base } else { $base + $RUN_NAME_SUFFIX }
}
if (-not $RunDirectory -and -not ($RunName.EndsWith("_grobid") -or $RunName.EndsWith("_grobid_off"))) {
  throw ("Run '" + $RunName + "' was not produced on branch feature/grobid-architecture (no _grobid / _grobid_off suffix). " +
    "Run the second coder for this run on main (git checkout main): the import step re-uses the phase scripts of the checked-out code.")
}
Write-Host "Second coder for run: $RunName" -ForegroundColor Cyan
$RESULTS_ROOT = if ($env:CTIPEDIA_RESULTS_ROOT) { $env:CTIPEDIA_RESULTS_ROOT } else { Join-Path $REPO_ROOT "results" }
$RUN = if ($RunDirectory) { [IO.Path]::GetFullPath($RunDirectory) } else { Join-Path $RESULTS_ROOT $RunName }
if (-not (Test-Path $RUN)) { throw "Run directory not found: $RUN" }
$PDFDIR = if ($env:CTIPEDIA_PDF_DIR) { $env:CTIPEDIA_PDF_DIR } else { Join-Path $REPO_ROOT "data\pdfs" }

# Same layout as RUN_CTIpedia_30_ONECLICK_EX569.ps1 (RUN_PHASE0 = true)
$P0        = Join-Path $RUN "00_phase0_identity"
$P1_EXPORT = Join-Path $RUN "00_phase1_export"
$P1_IMPORT = Join-Path $RUN "00_phase1_import"
$INPUT150  = Join-Path $RUN "01_input_150"
$ATOMS_R   = Join-Path $RUN "04_evidence_atoms_reviewed"
$GATE      = Join-Path $RUN "05_phase2_gate_export"
$GATE_IMP  = Join-Path $RUN "06_phase2_gate_imported"
$P2_FINAL  = Join-Path $RUN "07_phase2_final"
$RQ1       = Join-Path $RUN "08_phase3_rq1"
$RQ2       = Join-Path $RUN "09_phase3_rq2"
$RQ3       = Join-Path $RUN "10_phase3_rq3"
$P4_RQ1    = Join-Path $RUN "14_phase4_rq1_concept"
$P4_RQ3    = Join-Path $RUN "16_phase4_rq3_evolution"
$MANUAL_MAP   = Join-Path $P0 "phase2_manual_pdf_map_selected.csv"
# Snowball child run (wave_k\run): no Phase 0; its PDF map comes from the full-text acquisition (05s).
$SNOWBALL_CHILD_MAP = Join-Path $RUN "05s_fulltext_acquisition\phase2_manual_pdf_map_snowball.csv"
if (-not (Test-Path $MANUAL_MAP) -and (Test-Path $SNOWBALL_CHILD_MAP)) { $MANUAL_MAP = $SNOWBALL_CHILD_MAP }
$MASTER150    = Join-Path $INPUT150 "phase1_master_150_mapped.jsonl"
$PHASE2_FINAL = Join-Path $P2_FINAL "phase2_fulltext_master_FINAL.jsonl"
$ATOMS_JSONL  = Join-Path $ATOMS_R "phase2_evidence_atoms_CONTINUE.jsonl"
# Phase 3 of a run with snowball waves codes base + waves (16s_merge): the primary exported its RQ
# packets from the merged Phase-2 master and the merged atoms, so the import must use the same files,
# otherwise every wave record in Claude's sample is quarantined as unknown_record_id.
$P3_PHASE2_MASTER = $PHASE2_FINAL
$P3_ATOMS_JSONL = $ATOMS_JSONL
$SNOW_MERGE_SUMMARY = Join-Path $RUN "16s_snowballing\merged\snowball_merge_summary.json"
if (Test-Path $SNOW_MERGE_SUMMARY) {
  $snowMerged = (Get-Content $SNOW_MERGE_SUMMARY -Raw | ConvertFrom-Json).merged
  if ($snowMerged.phase2_final -and $snowMerged.atoms) {
    $P3_PHASE2_MASTER = [string]$snowMerged.phase2_final
    $P3_ATOMS_JSONL = [string]$snowMerged.atoms
    Write-Host "Phase 3 inputs: base + snowball waves ($P3_PHASE2_MASTER)" -ForegroundColor Cyan
  }
}
# rc6: import with exactly the packet settings of the primary run (evidence policy file of the run).
# Before, this script used its own older values (Phase 2: 75000 characters and smaller quotas; Phase 3:
# 100/130 atoms), so the import rebuilt smaller packets than the requests Claude had answered and atom
# citations outside them were lost. Phase 2 is compared on round 1 (primary 06_phase2_gate_imported):
# Claude answers the same round-1 requests; round 2 is not re-coded.
$POLICY_FILE = Join-Path $RUN "_orchestrator\evidence_policy.json"
if (Test-Path $POLICY_FILE) {
  $policy = Get-Content $POLICY_FILE -Raw | ConvertFrom-Json
  $P2_PACKET_ARGS = @(([string]$policy.phase2_packet_args) -split '\s+' | Where-Object { $_ })
  $P3_ATOMS_RQ1 = [string]$policy.phase3_max_atoms
  $P3_ATOMS_RQ23 = [string]$policy.phase3_max_atoms
} else {
  # run made before rc6: the primary runner's values of that time
  $P2_PACKET_ARGS = @("--max-packet-chars","90000","--max-atom-chars","1000","--max-s0-atoms","30","--max-rq1-atoms","40",
    "--max-rq2-creation-atoms","30","--max-rq2-sharing-atoms","30","--max-rq2-usage-atoms","30","--max-rq2-feedback-atoms","20",
    "--max-rq3-atoms","60","--max-general-atoms","20")
  $P3_ATOMS_RQ1 = "100"
  $P3_ATOMS_RQ23 = "130"
}
$XM  = Join-Path $RUN "xmodel_claude"
$LOG = Join-Path $XM "_logs"
New-Item -ItemType Directory -Force -Path $LOG | Out-Null

function Invoke-Py {
  param([Parameter(Mandatory=$true)][string]$Name, [Parameter(Mandatory=$true)][string[]]$Arguments)
  $logFile = Join-Path $LOG ($Name + ".log")
  Write-Host "PYTHON $($Arguments -join ' ')" -ForegroundColor DarkGray
  $previous = $ErrorActionPreference
  try {
    $ErrorActionPreference = "Continue"
    & $Python @Arguments 2>&1 | Tee-Object -FilePath $logFile -Append
    $code = $LASTEXITCODE
  } finally { $ErrorActionPreference = $previous }
  if ($code -ne 0) { throw "Python step failed ($code): $Name. See $logFile" }
}

function Require-File([string]$Path, [string]$What) {
  if (-not (Test-Path $Path)) { throw "Missing $What : $Path (has the primary run reached this stage?)" }
}

# stage -> primary request file, primary unreviewed master, import command
$STAGE_CFG = @{
  "phase1" = @{
    request = (Join-Path $P1_EXPORT "phase1_openai_batch.jsonl")
    primary = (Join-Path $P1_IMPORT "phase1_screening_master.jsonl")
    master  = "phase1_screening_master.jsonl"
    import  = { param($out, $resp, $model) @((Join-Path $PIPE "phase1_screen_tka_v5_8.py"),"--input",(Join-Path $P1_EXPORT "phase1_normalized_records.jsonl"),
                "--output-dir",$out,"--mode","import-responses","--responses-jsonl",$resp,"--request-jsonl",(Join-Path $P1_EXPORT "phase1_openai_batch.jsonl"),
                "--model",$model,"--service-tier","auto","--max-output-tokens","3500") }
  }
  "phase2" = @{
    request = (Join-Path $GATE "phase2_openai_batch.jsonl")
    primary = (Join-Path $GATE_IMP "phase2_fulltext_master.jsonl")
    master  = "phase2_fulltext_master.jsonl"
    import  = { param($out, $resp, $model) @((Join-Path $PIPE "phase2_fulltext_gate_v2_budgeted.py"),"--phase1-master",$MASTER150,"--pdf-dir",$PDFDIR,"--manual-pdf-map",$MANUAL_MAP,
                "--evidence-atoms-jsonl",$ATOMS_JSONL,"--output-dir",$out,"--mode","import-responses","--responses-jsonl",$resp,
                "--model",$model,"--service-tier","auto","--max-output-tokens","4500") + $P2_PACKET_ARGS }
  }
  "phase3_rq1" = @{
    request = (Join-Path $RQ1 "phase3_rq1_openai_batch.jsonl")
    primary = (Join-Path $RQ1 "phase3_rq1_definitions_master.jsonl")
    master  = "phase3_rq1_definitions_master.jsonl"
    import  = { param($out, $resp, $model) @((Join-Path $PIPE "phase3_extract_rq1_definitions.py"),"--phase2-master",$P3_PHASE2_MASTER,"--evidence-atoms-jsonl",$P3_ATOMS_JSONL,
                "--output-dir",$out,"--mode","import-responses","--responses-jsonl",$resp,"--model",$model,"--service-tier","auto",
                "--max-atoms",$P3_ATOMS_RQ1,"--max-atom-chars","1000","--max-output-tokens","9000") }
  }
  "phase3_rq2" = @{
    request = (Join-Path $RQ2 "phase3_rq2_openai_batch.jsonl")
    primary = (Join-Path $RQ2 "phase3_rq2_process_master.jsonl")
    master  = "phase3_rq2_process_master.jsonl"
    import  = { param($out, $resp, $model) (@((Join-Path $PIPE "phase3_extract_rq2_process_instances.py"),"--phase2-master",$P3_PHASE2_MASTER,"--evidence-atoms-jsonl",$P3_ATOMS_JSONL,
                "--output-dir",$out,"--mode","import-responses","--responses-jsonl",$resp,"--model",$model,"--service-tier","auto",
                "--max-atoms",$P3_ATOMS_RQ23,"--max-atom-chars","1000","--max-output-tokens","14000",
                "--requests-jsonl",(Join-Path $RQ2 "phase3_rq2_openai_batch.jsonl")) + $RQ23_VARIANT_ARGS) }
  }
  "phase3_rq3" = @{
    request = (Join-Path $RQ3 "phase3_rq3_openai_batch.jsonl")
    primary = (Join-Path $RQ3 "phase3_rq3_field_evolution_master.jsonl")
    master  = "phase3_rq3_field_evolution_master.jsonl"
    import  = { param($out, $resp, $model) (@((Join-Path $PIPE "phase3_extract_rq3_field_evolution.py"),"--phase2-master",$P3_PHASE2_MASTER,"--evidence-atoms-jsonl",$P3_ATOMS_JSONL,
                "--output-dir",$out,"--mode","import-responses","--responses-jsonl",$resp,"--model",$model,"--service-tier","auto",
                "--max-atoms",$P3_ATOMS_RQ23,"--max-atom-chars","1000","--max-output-tokens","12000") + $RQ23_VARIANT_ARGS) }
  }
}

if (-not $J7Only) {
  if (-not $DryRun -and -not $env:ANTHROPIC_API_KEY) { throw "ANTHROPIC_API_KEY is not set (use -DryRun to export without API calls)" }
  if (-not $DryRun -and -not $SkipEnvironmentCheck) {
    # key format, key accepted by Anthropic, models and Message Batches available (free calls, no tokens)
    Invoke-Py "00_environment_check" @((Join-Path $PIPE "check_environment.py"),"--profile","second-coder","--report",(Join-Path $XM "ENVIRONMENT_CHECK.json"))
  }
  foreach ($stageName in $Stages) {
    if (-not $STAGE_CFG.ContainsKey($stageName)) { throw "Unknown stage: $stageName" }
    $cfg = $STAGE_CFG[$stageName]
    $dir = Join-Path $XM $stageName
    $converted = Join-Path $dir "secondary_responses_openai_compatible.jsonl"
    $imported = Join-Path $dir "imported"
    Write-Host ""
    Write-Host "=== $stageName ===" -ForegroundColor Cyan
    Require-File $cfg.request "primary request file"

    # Stage-conditional deterministic sample (record IDs, never primary output values).
    # Never silently reuse an old export with a different source or sampling manifest.
    $idsFile = Join-Path $dir "selected_ids.txt"
    $sampleManifest = Join-Path $dir "sample_manifest.json"
    if (-not $FullSecondCoding) {
      Invoke-Py "${stageName}_sample" @((Join-Path $PIPE "claude_sample_records.py"),"--request-jsonl",$cfg.request,"--stage",$stageName,"--output-dir",$dir,
        "--fraction",[string]$SampleFraction,"--minimum",[string]$SampleMinimum,"--pilot-all-if-at-most",[string]$PilotAllIfAtMost,"--seed",[string]$SampleSeed,
        # protocol section 4: Phase-3 samples include every record of the run's L1 validation sample (step 32)
        "--l1-reference-jsonl",(Join-Path $RUN "18_validation_sample\validation_auto_reference.jsonl"))
    }
    $exportPath = Join-Path $dir "export_manifest.json"
    if (Test-Path $exportPath) {
      $old = Get-Content $exportPath -Raw | ConvertFrom-Json
      $srcSha = (Get-FileHash -Algorithm SHA256 -Path $cfg.request).Hash.ToLowerInvariant()
      if ($old.source_sha256 -ne $srcSha) { throw "Claude export's primary requests changed for $stageName; use a new run/output directory" }
      if (-not $FullSecondCoding) {
        $idsSha = (Get-FileHash -Algorithm SHA256 -Path $idsFile).Hash.ToLowerInvariant()
        if ($old.ids_file_sha256 -ne $idsSha) { throw "Claude sample changed for $stageName; use a new run/output directory" }
      } elseif ($old.ids_file_sha256) { throw "Previously sampled Claude output cannot be silently reused for full second coding" }
    } else {
      $exportArgs = @((Join-Path $PIPE "claude_second_coder.py"),"export","--stage",$stageName,"--openai-batch-jsonl",$cfg.request,"--output-dir",$dir,"--effort","medium")
      if (-not $FullSecondCoding) { $exportArgs += @("--ids-file",$idsFile) }
      Invoke-Py "${stageName}_export" $exportArgs
    }
    if ($DryRun) {
      Invoke-Py "${stageName}_submit_dryrun" @((Join-Path $PIPE "claude_second_coder.py"),"submit","--output-dir",$dir,"--dry-run")
      continue
    }
    if (-not (Test-Path $converted)) {
      if (-not (Test-Path (Join-Path $dir "anthropic_batch_ids.json"))) {
        Invoke-Py "${stageName}_submit" @((Join-Path $PIPE "claude_second_coder.py"),"submit","--output-dir",$dir)
      }
      Invoke-Py "${stageName}_download" @((Join-Path $PIPE "claude_second_coder.py"),"download","--output-dir",$dir,"--wait")
      Invoke-Py "${stageName}_convert" @((Join-Path $PIPE "claude_second_coder.py"),"convert","--output-dir",$dir)
    }
    $model = (Get-Content (Join-Path $dir "export_manifest.json") -Raw | ConvertFrom-Json).secondary_model
    $secondaryMaster = Join-Path $imported $cfg.master
    if (-not (Test-Path $secondaryMaster)) {
      $importArgs = & $cfg.import $imported $converted $model
      Invoke-Py "${stageName}_import" $importArgs
    }
    Require-File $cfg.primary "primary unreviewed master"
    $agreement = Join-Path $dir "agreement"
    New-Item -ItemType Directory -Force -Path $agreement | Out-Null
    Invoke-Py "${stageName}_agreement" @((Join-Path $PIPE "evaluate_cross_model_agreement.py"),"--stage",$stageName,"--primary-jsonl",$cfg.primary,"--secondary-jsonl",$secondaryMaster,"--output-dir",$agreement)
  }
}

# ---------------------------------------------------------------- J7 Other-rate gate
$J7 = Join-Path $RUN "j7_other_rate_gate"
New-Item -ItemType Directory -Force -Path $J7 | Out-Null
$primaryRq1 = $STAGE_CFG["phase3_rq1"].primary
$primaryRq3 = $STAGE_CFG["phase3_rq3"].primary
if ((Test-Path $primaryRq1) -and (Test-Path $primaryRq3)) {
  Invoke-Py "j7_primary" @((Join-Path $PIPE "j7_other_rate_gate.py"),"--rq1-master",$primaryRq1,"--rq3-master",$primaryRq3,"--label","primary_gpt","--output-dir",$J7)
} else { Write-Host "J7 primary skipped: Phase-3 masters not found" -ForegroundColor Yellow }
$xmRq1 = Join-Path $XM "phase3_rq1\imported\phase3_rq1_definitions_master.jsonl"
$xmRq3 = Join-Path $XM "phase3_rq3\imported\phase3_rq3_field_evolution_master.jsonl"
if ((Test-Path $xmRq1) -and (Test-Path $xmRq3)) {
  Invoke-Py "j7_secondary" @((Join-Path $PIPE "j7_other_rate_gate.py"),"--rq1-master",$xmRq1,"--rq3-master",$xmRq3,"--label","secondary_claude","--output-dir",$J7)
}
$a1 = Join-Path $P4_RQ1 "rq1_other_rate_audit.json"
$a3 = Join-Path $P4_RQ3 "rq3_other_rate_audit.json"
if ((Test-Path $a1) -and (Test-Path $a3)) {
  Invoke-Py "j7_reviewed" @((Join-Path $PIPE "j7_other_rate_gate.py"),"--rq1-audit",$a1,"--rq3-audit",$a3,"--label","primary_reviewed_phase4","--output-dir",$J7)
}
Write-Host ""
Write-Host "Done. Cross-model outputs: $XM" -ForegroundColor Green
Write-Host "J7 gate: $J7 (freeze basis = j7_other_rate_gate_primary_gpt.json)" -ForegroundColor Green
# Snowballing produces independent Phase-1 and Phase-2 child runs. Re-code these too,
# while keeping separate stage-conditional cohorts and distinct agreement reports.
if (-not $J7Only -and -not $DryRun -and -not $SkipSnowballWaves) {
  $snowRoot = Join-Path $RUN "16s_snowballing"
  if (Test-Path $snowRoot) {
    foreach ($wave in @(Get-ChildItem -Path $snowRoot -Directory | Where-Object { $_.Name -match '^wave_[0-9]+$' } | Sort-Object Name)) {
      $childRun = Join-Path $wave.FullName "run"
      $childP1 = Join-Path $childRun "00_phase1_export\phase1_openai_batch.jsonl"
      $childP2 = Join-Path $childRun "05_phase2_gate_export\phase2_openai_batch.jsonl"
      if (-not (Test-Path $childRun) -or (-not (Test-Path $childP1) -and -not (Test-Path $childP2))) { continue }
      $waveStages = @()
      if (Test-Path $childP1) { $waveStages += "phase1" }
      if (Test-Path $childP2) { $waveStages += "phase2" }
      Write-Host ("Snowball child run secondary coding: " + $childRun + " stages=" + ($waveStages -join ",")) -ForegroundColor Cyan
      foreach ($waveStage in $waveStages) {
        $childArgs = @("-NoProfile","-ExecutionPolicy","Bypass","-File",$PSCommandPath,"-RunDirectory",$childRun,
          "-Stages",$waveStage,"-Python",$Python,"-SampleFraction",[string]$SampleFraction,
          "-SampleMinimum",[string]$SampleMinimum,"-PilotAllIfAtMost",[string]$PilotAllIfAtMost,
          "-SampleSeed",[string]$SampleSeed,"-SkipEnvironmentCheck","-SkipSnowballWaves")
        if ($FullSecondCoding) { $childArgs += "-FullSecondCoding" }
        & (Get-Process -Id $PID).Path @childArgs
        if ($LASTEXITCODE -ne 0) { throw "Claude child-wave second coder failed in $childRun ($waveStage)" }
      }
    }
  }
}
