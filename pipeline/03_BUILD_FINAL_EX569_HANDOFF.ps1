#requires -Version 5.1
$ErrorActionPreference = "Stop"
$PIPE = $PSScriptRoot
$REPO_ROOT = Split-Path -Parent $PIPE
$RESULTS_ROOT = if ($env:CTIPEDIA_RESULTS_ROOT) { $env:CTIPEDIA_RESULTS_ROOT } else { Join-Path $REPO_ROOT "results" }
$SETUP_ROOT = Join-Path $RESULTS_ROOT "_setup"
$Master = Join-Path $PIPE "RECHECK_INPUT\phase1_master_pdf_final_CANONICAL.jsonl"
$Audit = Join-Path $SETUP_ROOT "RECHECK_OUTPUT\02_pipeline_all\document_identity_pipeline.jsonl"
$Overrides = Join-Path $SETUP_ROOT "RECHECK_OUTPUT\IDENTITY_OVERRIDES.csv"
$Out = Join-Path $SETUP_ROOT "FINAL_INPUT"
if (!(Test-Path $Audit)) { throw "Run 02_RECHECK_ALL_PIPELINE_DOCUMENTS.ps1 first. Missing: $Audit" }
New-Item -ItemType Directory -Force -Path $Out | Out-Null
$argsList = @((Join-Path $PIPE "build_ex569_only_handoff.py"), "--master", $Master, "--pipeline-audit", $Audit, "--output-dir", $Out)
if (Test-Path $Overrides) { $argsList += @("--overrides", $Overrides) }
& python @argsList
if ($LASTEXITCODE -ne 0) { throw "EX569 handoff build failed. Resolve the listed blocked rows first." }
python (Join-Path $PIPE "validate_ex569_handoff.py") `
  --master (Join-Path $Out "phase1_master_pdf_gate_EX569_ONLY.jsonl") `
  --mapping (Join-Path $Out "phase2_manual_pdf_map_EX569_ONLY.csv")
if ($LASTEXITCODE -ne 0) { throw "EX569 final handoff validation failed." }
python (Join-Path $PIPE "build_test_ids_ex569.py") `
  --master (Join-Path $Out "phase1_master_pdf_gate_EX569_ONLY.jsonl") `
  --output (Join-Path $Out "IDs_TEST_30.txt") --count 30
if ($LASTEXITCODE -ne 0) { throw "Could not build 30-record smoke-test IDs." }
Write-Host ""
Write-Host "FINAL EX569 HANDOFF = PASS" -ForegroundColor Green
Write-Host (Join-Path $Out "phase1_master_pdf_gate_EX569_ONLY.jsonl")
Write-Host (Join-Path $Out "phase2_manual_pdf_map_EX569_ONLY.csv")
Write-Host (Join-Path $Out "IDs_TEST_30.txt")
