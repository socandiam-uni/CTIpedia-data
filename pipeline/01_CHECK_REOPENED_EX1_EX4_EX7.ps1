#requires -Version 5.1
$ErrorActionPreference = "Stop"
$PIPE = $PSScriptRoot
$REPO_ROOT = Split-Path -Parent $PIPE
$RESULTS_ROOT = if ($env:CTIPEDIA_RESULTS_ROOT) { $env:CTIPEDIA_RESULTS_ROOT } else { Join-Path $REPO_ROOT "results" }
$SETUP_ROOT = Join-Path $RESULTS_ROOT "_setup"
$Master = Join-Path $PIPE "RECHECK_INPUT\phase1_master_pdf_final_CANONICAL.jsonl"
$BaseMap = Join-Path $PIPE "RECHECK_INPUT\phase2_manual_pdf_map_local_clean_FINAL.csv"
$PdfDir = if ($env:CTIPEDIA_PDF_DIR) { $env:CTIPEDIA_PDF_DIR } else { Join-Path $REPO_ROOT "data\pdfs" }
$Out = Join-Path $SETUP_ROOT "RECHECK_OUTPUT\01_reassess_EX1_EX4_EX7"
New-Item -ItemType Directory -Force -Path $Out | Out-Null
python (Join-Path $PIPE "recheck_pipeline_documents_ex569.py") `
  --master $Master --pdf-dir $PdfDir --existing-mapping $BaseMap --output-dir $Out `
  --scope reassess --max-pages 3 --ocr-max-pages 3
if ($LASTEXITCODE -ne 0) { throw "Reassess check failed with exit code $LASTEXITCODE" }
Write-Host ""
Write-Host "DONE. Check these files:" -ForegroundColor Green
Write-Host (Join-Path $Out "document_identity_reassess_summary.json")
Write-Host (Join-Path $Out "document_identity_reassess_missing.csv")
Write-Host (Join-Path $Out "document_identity_reassess_blocked.csv")
