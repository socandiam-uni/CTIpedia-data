# CTIpedia Phase 0 - canonical identity and subset input preparation
# This script is intentionally separate from the Phase-1-to-4 pipeline.

$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

# =============================================================================
# CONFIG - edit only this block
# =============================================================================
$PYTHON       = "python"
$SCRIPT_DIR   = Split-Path -Parent $MyInvocation.MyCommand.Path
$REPO_ROOT    = Split-Path -Parent $SCRIPT_DIR
$RESULTS_ROOT = if ($env:CTIPEDIA_RESULTS_ROOT) { $env:CTIPEDIA_RESULTS_ROOT } else { Join-Path $REPO_ROOT "results" }
$SETUP_ROOT   = Join-Path $RESULTS_ROOT "_setup"

$BIB           = Join-Path $REPO_ROOT "protocol\Literature\updated_v1_sanitized.bib"
$LEGACY_MASTER = Join-Path $SETUP_ROOT "FINAL_INPUT\phase1_master_pdf_gate_EX569_ONLY.jsonl"
$TODO_XLSX     = if ($env:CTIPEDIA_TODO_XLSX) { $env:CTIPEDIA_TODO_XLSX } else { Join-Path $RESULTS_ROOT "_inputs\download_todo_12._06.xlsx" }
$MANUAL_MAP    = Join-Path $SETUP_ROOT "FINAL_INPUT\phase2_manual_pdf_map_EX569_ONLY.csv"
$IDS_150       = Join-Path $SETUP_ROOT "FINAL_INPUT\IDs_TEST_30.txt"
$OUT           = Join-Path $RESULTS_ROOT "phase0_standalone"
$REVIEWER      = "Mathis Mueller"
$CHECK_PDF_EXISTS = $true

# Optional for the later full run after you edit the generated review workbooks.
$IDENTITY_REVIEW_XLSX      = ""
$ADJUDICATION_REVIEW_XLSX  = ""
# =============================================================================

function Invoke-Python {
    param([Parameter(Mandatory=$true)][string[]]$Arguments)
    Write-Host "PYTHON $($Arguments -join ' ')" -ForegroundColor Cyan
    $oldPreference = $ErrorActionPreference
    $global:LASTEXITCODE = 0
    try {
        $ErrorActionPreference = "Continue"
        & $PYTHON @Arguments
        $code = $LASTEXITCODE
    }
    finally {
        $ErrorActionPreference = $oldPreference
    }
    if ($code -ne 0) {
        throw "Python command failed with exit code $code"
    }
}

try {
    New-Item -ItemType Directory -Force -Path $OUT | Out-Null
    Invoke-Python @("-m", "pip", "install", "-r", (Join-Path $SCRIPT_DIR "requirements_fulltext_indexed.txt"))

    $args = @(
        (Join-Path $SCRIPT_DIR "phase0_prepare_corpus.py"),
        "--bib", $BIB,
        "--legacy-master", $LEGACY_MASTER,
        "--todo-xlsx", $TODO_XLSX,
        "--manual-pdf-map", $MANUAL_MAP,
        "--ids", $IDS_150,
        "--output-dir", $OUT,
        "--reviewer-name", $REVIEWER
    )
    if (-not $CHECK_PDF_EXISTS) { $args += "--no-check-pdf-exists" }
    if ($IDENTITY_REVIEW_XLSX.Trim()) {
        $args += @("--identity-review-xlsx", $IDENTITY_REVIEW_XLSX)
    }
    if ($ADJUDICATION_REVIEW_XLSX.Trim()) {
        $args += @("--adjudication-review-xlsx", $ADJUDICATION_REVIEW_XLSX)
    }

    Invoke-Python $args
    Invoke-Python @(
        (Join-Path $SCRIPT_DIR "phase0_validate_outputs.py"),
        "--output-dir", $OUT,
        "--expected-subset-count", "150"
    )

    Write-Host "";
    Write-Host "PHASE 0 COMPLETED" -ForegroundColor Green
    Write-Host "Review workbook:" (Join-Path $OUT "PHASE0_REVIEW_FULL.xlsx")
    Write-Host "Phase-1 input for 150 test:" (Join-Path $OUT "phase1_api_candidates_150.jsonl")
    Write-Host "Canonical IDs:" (Join-Path $OUT "IDs_150_canonical.txt")
    Write-Host "Current 150 PDF map:" (Join-Path $OUT "phase2_manual_pdf_map_150.csv")
    Write-Host ""
    Write-Host "Open the review workbook now? [Y/N]" -ForegroundColor Yellow
    $answer = Read-Host
    if ($answer -match '^[YyJj]') {
        $reviewXlsx = Join-Path $OUT "PHASE0_REVIEW_FULL.xlsx"
        $guideOutput = & $PYTHON (Join-Path $SCRIPT_DIR "ensure_review_guide.py") --xlsx $reviewXlsx --step-id "phase0_selected_corpus" --force 2>&1
        if ($LASTEXITCODE -ne 0) {
            throw "Could not create Phase-0 review guide: $($guideOutput -join [Environment]::NewLine)"
        }
        $guidePath = @($guideOutput | Where-Object { $_ -and (Test-Path $_) } | Select-Object -Last 1)
        if ($guidePath.Count -gt 0) { Start-Process $guidePath[0] | Out-Null }
        Start-Process $reviewXlsx | Out-Null
    }
}
catch {
    Write-Host "";
    Write-Host "PHASE 0 STOPPED: $($_.Exception.Message)" -ForegroundColor Red
    Write-Host "Fix the issue and start this script again. Existing outputs are overwritten deterministically."
    exit 1
}
