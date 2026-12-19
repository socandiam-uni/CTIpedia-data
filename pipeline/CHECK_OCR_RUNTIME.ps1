# CTIpedia OCR runtime check - kept for old instructions.
# The full check (API keys, mail, PowerShell settings, packages, paths) is:
#   python .\pipeline\check_environment.py
# This script runs only its OCR part: Tesseract program on PATH, English language
# data, a real OCR test, the ocrmypdf program and a real OCRmyPDF run.
$ErrorActionPreference = "Stop"
& python (Join-Path $PSScriptRoot "check_environment.py") --only ocr
exit $LASTEXITCODE
