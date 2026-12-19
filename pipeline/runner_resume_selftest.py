"""Selftest: a run is resumed with the settings of its first start (rc7).

Before rc7 a changed setting between two starts (typically an environment variable such as
CTIPEDIA_SNOWBALL_ITERATIONS that a window started by double-click does not have) made every
step look unfinished (Test-StepDone compares the configuration fingerprint) and the run computed
everything again and reopened every review gate. A missing CTIPEDIA_RUN_NAME started another run.

Checks on both runners:
- the configuration of every fingerprint is stored (config_<hash>.json) and a start with other
  settings stops and names them, unless CTIPEDIA_ALLOW_CONFIG_CHANGE=1;
- every start of a main run records its CTIPEDIA_* settings in <results>/_LAST_RUN.json and a
  start without CTIPEDIA_RUN_NAME offers to continue that run with them; completion is marked;
- with pwsh on PATH, the guard and the resume offer are executed on a temporary folder.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
RUNNERS = ("RUN_CTIpedia_FULL_ONECLICK_EX569.ps1", "RUN_CTIpedia_30_ONECLICK_EX569.ps1")
PASSED: list[str] = []


def ok(name: str) -> None:
    PASSED.append(name)
    print("PASS", name)


def _text(name: str) -> str:
    return (HERE / name).read_text(encoding="ascii").replace("\r\n", "\n")


def _between(src: str, start: str, end: str) -> str:
    i = src.index(start)
    return src[i:src.index(end, i)]


def test_runner_text() -> None:
    for name in RUNNERS:
        src = _text(name)
        offer = src.index("# rc7: a resume needs the settings")
        assert offer < src.index("$GROBID_STAGE_MODE = if ($env:CTIPEDIA_GROBID_STAGE_MODE)") < src.index("$RUN_NAME_BASE = if"), name
        record = src.index("# rc7: record the settings of this start")
        assert src.count("# rc7: record the settings of this start") == 1, name
        assert src.index("$RUN = Join-Path $RESULTS_ROOT $RUN_NAME") < record, name
        guard = src.index("# rc7: a completed step is reused only with the configuration")
        assert src.index("$CODE_SNAPSHOT_DIR = Join-Path $STATE_DIR") < guard < src.index("# FUNCTIONS"), name
        # the settings are recorded only after the configuration check passed: a start with wrong
        # settings must not overwrite the settings the resume offer uses
        assert guard < record < src.index("# FUNCTIONS"), name
        assert "CTIPEDIA_ALLOW_CONFIG_CHANGE" in src and "RUN_SETTINGS.txt" in src, name
        # RUN_SETTINGS.txt (named in the stop message) also keeps the settings of the run: written after the guard
        assert src.index('"RUN_SETTINGS.txt") -Encoding') > record, name
        assert 'Join-Path $LOG_DIR "config_guard.log"' in _between(src, "# rc7: a completed step is reused only", "# rc7: record the settings"), name
        final = src.index('Write-StepSnapshot -StepId "35_final_review_bundle"')
        assert src.index("$lr.completed = $true", final) > final, name
        for var in ("CTIPEDIA_RUN_NAME", "CTIPEDIA_IDS_FILE", "CTIPEDIA_SNOWBALL_ITERATIONS", "CTIPEDIA_GROBID_STAGE_MODE"):
            assert f'"{var}"' in _between(src, "$RUN_SETTING_VARS = @(", ")\n"), (name, var)
    ok("both runners: resume offer before the run name, config guard after the code snapshot, settings (_LAST_RUN, RUN_SETTINGS) recorded after the guard, guard stop logged, completion marked")


_GUARD_CASE = r'''
param([string]$Case, [string]$Dir)
$ErrorActionPreference = "Stop"
$SnowballWaveDir = ""; $BuildReviewOnly = $false; $RUN_NAME = "t_grobid"
$STATE_DIR = Join-Path $Dir ("state_" + $Case); $STEP_DIR = Join-Path $STATE_DIR "steps"; $LOG_DIR = Join-Path $STATE_DIR "logs"
New-Item -ItemType Directory -Force -Path $STEP_DIR | Out-Null
$RUN_SETTING_VARS = @("CTIPEDIA_RUN_NAME")
function Mat($snow) { [ordered]@{ package="p"; run_name=$RUN_NAME; snowball_iterations=$snow } | ConvertTo-Json -Compress -Depth 20 }
function Fp($m) { $sha=[Security.Cryptography.SHA256]::Create(); ([BitConverter]::ToString($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($m)))).Replace("-","").ToLowerInvariant() }
$oldM = Mat 0; $oldFp = Fp $oldM
[IO.File]::WriteAllText((Join-Path $STATE_DIR ("config_" + $oldFp.Substring(0,12) + ".json")), $oldM)
@{ step_id="01"; status="completed"; config_fingerprint=$oldFp } | ConvertTo-Json | Set-Content (Join-Path $STEP_DIR "01.json")
$CONFIG_FINGERPRINT_MATERIAL = if ($Case -eq "same") { $oldM } else { Mat 2 }
$PIPELINE_CONFIG_FINGERPRINT = Fp $CONFIG_FINGERPRINT_MATERIAL
if ($Case -eq "allow") { $env:CTIPEDIA_ALLOW_CONFIG_CHANGE = "1" }
$env:CTIPEDIA_RUN_NAME = "t"
try { . (Join-Path $Dir "guard.ps1"); "NO_STOP" } catch { "STOP " + $_.Exception.Message + " LOGGED=" + (Test-Path (Join-Path $LOG_DIR "config_guard.log")) }
'''

_RESUME_CASE = r'''
param([string]$Dir)
$ErrorActionPreference = "Stop"
$SnowballWaveDir = ""; $REPO_ROOT = $Dir
$env:CTIPEDIA_RESULTS_ROOT = Join-Path $Dir "results"; New-Item -ItemType Directory -Force -Path $env:CTIPEDIA_RESULTS_ROOT | Out-Null
[ordered]@{ runner="offer.ps1"; run_name="s500_grobid"; run_dir="x"; first_start_utc="2026-11-05"; completed=$false;
  settings=[ordered]@{ CTIPEDIA_RUN_NAME="s500"; CTIPEDIA_IDS_FILE="ids.txt"; CTIPEDIA_SNOWBALL_ITERATIONS="0" } } | ConvertTo-Json -Depth 5 | Set-Content (Join-Path $env:CTIPEDIA_RESULTS_ROOT "_LAST_RUN.json")
Remove-Item Env:\CTIPEDIA_RUN_NAME, Env:\CTIPEDIA_IDS_FILE, Env:\CTIPEDIA_SNOWBALL_ITERATIONS -ErrorAction SilentlyContinue
# the test answers through stdin; Read-Host would print its prompt on the console of the S500 start window
# (host run 10.11.2026: the [F]/[N] prompt appeared three times between the selftest lines)
function Read-Host { param([Parameter(Position = 0)][string]$Prompt) [Console]::In.ReadLine() }
. (Join-Path $Dir "offer.ps1")
"ENV " + $env:CTIPEDIA_RUN_NAME + "|" + $env:CTIPEDIA_IDS_FILE + "|" + $env:CTIPEDIA_SNOWBALL_ITERATIONS
'''


def test_runner_blocks_execute() -> None:
    pwsh = shutil.which("pwsh")
    if not pwsh:
        ok("pwsh not on PATH: execution check skipped (text checks above passed)")
        return
    src = _text(RUNNERS[0])
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        (d / "guard.ps1").write_text(_between(src, "# rc7: a completed step is reused only", "# rc7: record the settings of this start"), encoding="ascii")
        (d / "offer.ps1").write_text(_between(src, "# rc7: a resume needs the settings", "$GROBID_STAGE_MODE = if"), encoding="ascii")
        (d / "case_guard.ps1").write_text(_GUARD_CASE, encoding="ascii")
        (d / "case_resume.ps1").write_text(_RESUME_CASE, encoding="ascii")
        out = {}
        for case in ("changed", "same", "allow"):
            p = subprocess.run([pwsh, "-NoProfile", "-File", str(d / "case_guard.ps1"), "-Case", case, "-Dir", str(d)],
                               capture_output=True, text=True, timeout=120)
            out[case] = p.stdout.strip().splitlines()[-1]
        assert out["changed"].startswith("STOP") and "snowball_iterations: 0 -> 2" in out["changed"], out
        assert out["changed"].endswith("LOGGED=True"), out
        assert out["same"] == "NO_STOP" and out["allow"] == "NO_STOP", out
        for answer, expected in (("F", "ENV s500|ids.txt|0"), ("N", "ENV ||"), ("", "ENV s500|ids.txt|0")):
            p = subprocess.run([pwsh, "-NoProfile", "-File", str(d / "case_resume.ps1"), "-Dir", str(d)],
                               input=answer + "\n", capture_output=True, text=True, timeout=120)
            assert p.stdout.strip().splitlines()[-1] == expected, (answer, p.stdout, p.stderr)
    ok("pwsh: other settings stop the run, are named and logged; same settings or CTIPEDIA_ALLOW_CONFIG_CHANGE=1 go on; resume offer sets the recorded settings")


def main() -> None:
    for t in (test_runner_text, test_runner_blocks_execute):
        t()
    print(json.dumps({"suite": "runner_resume_selftest", "passed": len(PASSED), "status": "PASS"}))


if __name__ == "__main__":
    main()
