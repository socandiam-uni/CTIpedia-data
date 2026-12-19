# CTIpedia Phase 2b - citation chasing (backward + forward snowballing), PILOT on the 24 M2 seeds
# Writes everything to results\citation_chasing_pilot24\iter1\. Re-runs are free (API cache).

$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

# =============================================================================
# CONFIG - edit only this block
# =============================================================================
$PYTHON        = "python"
$SCRIPT_DIR    = Split-Path -Parent $MyInvocation.MyCommand.Path
$REPO_ROOT     = Split-Path -Parent $SCRIPT_DIR
$RESULTS_ROOT  = if ($env:CTIPEDIA_RESULTS_ROOT) { $env:CTIPEDIA_RESULTS_ROOT } else { Join-Path $REPO_ROOT "results" }

$SEEDS         = Join-Path $REPO_ROOT  "protocol\M2_open_coding_pilot_24_manifest.csv"
$CORPUS        = Join-Path $SCRIPT_DIR "RECHECK_INPUT\phase1_master_pdf_final_CANONICAL.jsonl"
$PDF_MAP       = Join-Path $SCRIPT_DIR "RECHECK_INPUT\phase2_manual_pdf_map_local_clean_FINAL.csv"
$PDF_DIR       = if ($env:CTIPEDIA_PDF_DIR) { $env:CTIPEDIA_PDF_DIR } else { "D:\Literatur" }
$PROTOCOL_XLSX = Join-Path $REPO_ROOT  "protocol\CTI_SLR_SearchProtocol_Template_EXTENDED.xlsx"
$OUT           = Join-Path $RESULTS_ROOT "citation_chasing_pilot24\iter1"
# Abstract lookups share one cache with step 00b of the main pipeline, so publisher quotas
# (Springer 500/day, IEEE 200/day) are spent only once per DOI.
$ABSTRACT_CACHE = Join-Path $RESULTS_ROOT "_abstract_cache"

# Contact e-mail for Crossref/OpenAlex polite use (not written to any output).
# Either fill in here or set once:  setx CTIPEDIA_MAILTO "name@uni.example"
$MAILTO        = if ($env:CTIPEDIA_MAILTO) { $env:CTIPEDIA_MAILTO } else { "" }

# API keys are read from the environment only (never stored in files). Set once, then open a new terminal:
#   setx OPENALEX_API_KEY "..."   (free: openalex.org -> Settings -> API)
#   setx S2_API_KEY "..."         (free: semanticscholar.org/product/api -> Request an API key)
# Optional abstract sources for new records: SPRINGER_API_KEY, IEEE_API_KEY, ELSEVIER_API_KEY
# (Scopus only from the university network/VPN or with ELSEVIER_INSTTOKEN).

$GROBID_URL    = if ($env:GROBID_URL) { $env:GROBID_URL } else { "http://localhost:8070" }
$GROBID_IMAGE  = "grobid/grobid:0.9.1-crf"
$START_GROBID_WITH_DOCKER = $true
# GROBID_MODE: "auto"     = use GROBID if it answers or can be started with Docker, otherwise continue
#                           WITHOUT the reference-list track (--no-grobid; recorded in cc_run_manifest.json)
#              "required" = stop if GROBID is not available
#              "off"      = never use GROBID
$GROBID_MODE   = if ($env:CTIPEDIA_GROBID_MODE) { $env:CTIPEDIA_GROBID_MODE } else { "auto" }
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
    if ($code -ne 0) { throw "Python command failed with exit code $code" }
}

function Test-DockerDaemon {
    $docker = Get-Command docker -ErrorAction SilentlyContinue
    if (-not $docker) { return $false }
    $old = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & docker info 2>&1 | Out-Null
        return ($LASTEXITCODE -eq 0)
    } catch {
        return $false
    } finally {
        $ErrorActionPreference = $old
    }
}

function Test-Grobid {
    try {
        $r = Invoke-WebRequest -Uri "$GROBID_URL/api/isalive" -UseBasicParsing -TimeoutSec 3
        return ($r.StatusCode -eq 200 -and $r.Content -match "true")
    } catch { return $false }
}

try {
    New-Item -ItemType Directory -Force -Path $OUT | Out-Null
    Invoke-Python @("-m", "pip", "install", "-r", (Join-Path $SCRIPT_DIR "requirements_citation_chasing.txt"))
    # Mail address, S2/OpenAlex keys (accepted?), GROBID; GROBID itself is started below if needed
    if ($MAILTO) { $env:CTIPEDIA_MAILTO = $MAILTO }
    Invoke-Python @((Join-Path $SCRIPT_DIR "check_environment.py"), "--profile", "citation-chasing", "--grobid-url", $GROBID_URL)

    Write-Host "`n[1/3] Offline selftest (no network, no GROBID needed)" -ForegroundColor Yellow
    Invoke-Python @((Join-Path $SCRIPT_DIR "citation_chasing_selftest.py"))

    Write-Host "`n[2/3] GROBID at $GROBID_URL (mode: $GROBID_MODE)" -ForegroundColor Yellow
    if ($GROBID_MODE -notin @("auto", "required", "off")) { throw "GROBID_MODE must be auto, required or off (is: $GROBID_MODE)" }
    $useGrobid = $GROBID_MODE -ne "off"
    if ($useGrobid -and -not (Test-Grobid)) {
        if ($START_GROBID_WITH_DOCKER -and (Test-DockerDaemon)) {
            Write-Host "GROBID not running - starting $GROBID_IMAGE (first start downloads ~500 MB)"
            $old = $ErrorActionPreference
            $ErrorActionPreference = "Continue"
            try { & docker run -d --rm --init --ulimit core=0 -p 8070:8070 --name ctipedia-grobid $GROBID_IMAGE 2>&1 | Out-Null }
            finally { $ErrorActionPreference = $old }
            $deadline = (Get-Date).AddMinutes(4)
            while (-not (Test-Grobid) -and (Get-Date) -lt $deadline) { Start-Sleep -Seconds 3 }
        } else {
            Write-Host "Docker is not running or not installed (hardware virtualization off?)." -ForegroundColor DarkYellow
        }
        if (-not (Test-Grobid)) {
            if ($GROBID_MODE -eq "required") {
                throw "GROBID is not reachable. Start Docker Desktop, then run:`n  docker run --rm --init --ulimit core=0 -p 8070:8070 $GROBID_IMAGE"
            }
            Write-Host "GROBID not available - continuing WITHOUT the reference-list track (--no-grobid)." -ForegroundColor DarkYellow
            Write-Host "Grey literature then comes only from Semantic Scholar leftovers. Re-run once Docker works;" -ForegroundColor DarkYellow
            Write-Host "API answers are cached, so only the GROBID part is new." -ForegroundColor DarkYellow
            $useGrobid = $false
        }
    }
    if ($useGrobid) { Write-Host "GROBID is alive." }

    if (-not $env:OPENALEX_API_KEY) { Write-Host "Note: OPENALEX_API_KEY not set - OpenAlex forward citations limited to 100 per seed." -ForegroundColor DarkYellow }
    if (-not $env:S2_API_KEY -and -not $env:SEMANTIC_SCHOLAR_API_KEY) { Write-Host "Note: S2_API_KEY not set - Semantic Scholar shared pool, expect slow retries." -ForegroundColor DarkYellow }
    if (-not $MAILTO) { Write-Host "Note: no MAILTO set - Crossref polite pool not used." -ForegroundColor DarkYellow }

    Write-Host "`n[3/3] Citation chasing, iteration 1, 24 seeds" -ForegroundColor Yellow
    $ccArgs = @(
        (Join-Path $SCRIPT_DIR "phase2b_citation_chasing.py"),
        "--seeds", $SEEDS,
        "--corpus", $CORPUS,
        "--pdf-dir", $PDF_DIR,
        "--pdf-map", $PDF_MAP,
        "--grobid-url", $GROBID_URL,
        "--protocol-xlsx", $PROTOCOL_XLSX,
        "--iteration", "1",
        "--abstract-cache-dir", $ABSTRACT_CACHE,
        "--output-dir", $OUT
    )
    if ($MAILTO) { $ccArgs += @("--mailto", $MAILTO) }
    if (-not $useGrobid) { $ccArgs += @("--no-grobid") }
    Invoke-Python $ccArgs

    Write-Host "`nDone. Start with: $OUT\cc_report.xlsx (sheet Summary)" -ForegroundColor Green
}
catch {
    Write-Host "`nERROR: $($_.Exception.Message)" -ForegroundColor Red
    exit 1
}
