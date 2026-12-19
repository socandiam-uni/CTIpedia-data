#requires -Version 5.1
$ErrorActionPreference = "Stop"
$PIPE = $PSScriptRoot
$REPO_ROOT = Split-Path -Parent $PIPE
$RESULTS_ROOT = if ($env:CTIPEDIA_RESULTS_ROOT) { $env:CTIPEDIA_RESULTS_ROOT } else { Join-Path $REPO_ROOT "results" }
$SETUP_ROOT = Join-Path $RESULTS_ROOT "_setup"
$Master = Join-Path $PIPE "RECHECK_INPUT\phase1_master_pdf_final_CANONICAL.jsonl"
$BaseMap = Join-Path $PIPE "RECHECK_INPUT\phase2_manual_pdf_map_local_clean_FINAL.csv"
$PdfDir = if ($env:CTIPEDIA_PDF_DIR) { $env:CTIPEDIA_PDF_DIR } else { Join-Path $REPO_ROOT "data\pdfs" }
$Out = Join-Path $SETUP_ROOT "RECHECK_OUTPUT\02_pipeline_all"
New-Item -ItemType Directory -Force -Path $Out | Out-Null
python (Join-Path $PIPE "recheck_pipeline_documents_ex569.py") `
  --master $Master --pdf-dir $PdfDir --existing-mapping $BaseMap --output-dir $Out `
  --scope pipeline --max-pages 3 --ocr-max-pages 3
$code = $LASTEXITCODE
Write-Host ""
Write-Host "Summary: " (Join-Path $Out "document_identity_pipeline_summary.json")
Write-Host "Blocked: " (Join-Path $Out "document_identity_pipeline_blocked.csv")
Write-Host "Missing: " (Join-Path $Out "document_identity_pipeline_missing.csv")
if ($code -eq 2) {
  Write-Host "NOT PIPELINE-GO YET: at least one non-EX5/EX6/EX9 record is not PASS_HIGH/PASS_MEDIUM." -ForegroundColor Yellow
  Write-Host "Fix/remap the files or create $(Join-Path $SETUP_ROOT 'RECHECK_OUTPUT\IDENTITY_OVERRIDES.csv') after manual verification."
  exit 2
}
if ($code -ne 0) { throw "Full identity recheck failed with exit code $code" }
Write-Host "PIPELINE DOCUMENT IDENTITY = GO" -ForegroundColor Green
