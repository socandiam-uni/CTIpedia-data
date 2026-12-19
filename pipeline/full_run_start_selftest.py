#!/usr/bin/env python3
"""Self-test: preparations for the full run of 19.11.2026 (offline).

- Year gate: the proposal for the 15 frame records without a year is well formed, the gate reads it as intended
  (11 x 2026 -> EX6, 3 PASS, 06750 stays open), START_FULL_RUN takes it over only on [B], the overrides path is fixed
  from the first start (config guard) and is never the template the gate rewrites.
- Resume: report files and .xlsx outputs count by existence; review decisions and other outputs by content
  (register 20.27: a report saved in Excel reran step 17 and reopened two gates).
- Colab: the score matrix (full run 15-20 GB, read by no step) no longer comes back; its manifest does. Wrapper,
  notebook and runner name the same seven files; the runner checks the manifest against the records.
- Report workbooks (slr_core.write_xlsx) are streamed: same content and layout, rows beyond Excel's limit go to a
  note sheet (register 20.28: full-run sizes, ~350,000 rows in the chunk and candidate reports).
"""
from __future__ import annotations

import csv
import importlib.util
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
sys.path.insert(0, str(HERE))
import formal_metadata_gate as fmg  # noqa: E402

RUNNER = HERE / "RUN_CTIpedia_FULL_ONECLICK_EX569.ps1"
START = REPO / "START_FULL_RUN.ps1"
PROPOSAL = REPO / "protocol" / "FULL_run" / "FULL_year_overrides_PROPOSAL.csv"
FAILS: list[str] = []


def ok(cond: bool, msg: str) -> None:
    print(("PASS " if cond else "FAIL ") + msg)
    if not cond:
        FAILS.append(msg)


def _text(p: Path) -> str:
    return p.read_text(encoding="ascii").replace("\r\n", "\n")


def _between(src: str, start: str, end: str) -> str:
    i = src.index(start)
    return src[i:src.index(end, i)]


def _function(src: str, name: str) -> str:
    i = src.index("function " + name)
    j = src.find("\nfunction ", i + 1)
    return src[i:j if j > 0 else len(src)]


def test_year_proposal() -> None:
    with PROPOSAL.open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        cols = reader.fieldnames
        rows = list(reader)
    ids = set((REPO / "protocol" / "FULL_run" / "FULL_ids.txt").read_text(encoding="utf-8").split())
    manifest = json.loads((REPO / "protocol" / "FULL_run" / "FULL_frame_manifest.json").read_text(encoding="utf-8"))
    ok(cols == ["record_id", "title", "year_raw", "year_verified", "year_source", "verification_note"],
       "proposal has the columns of the gate's template")
    ok(len(rows) == 15 == manifest["counts"].get("included_year_missing_to_manual_review"), f"15 rows, as many as frame records without a year ({len(rows)})")
    ok(all(r["record_id"] in ids for r in rows), "every proposed record is in FULL_ids.txt")
    filled = [r for r in rows if r["year_verified"]]
    ok(all(1989 <= int(r["year_verified"]) <= 2026 and r["year_source"] and "http" in r["verification_note"] for r in filled),
       "every proposed year has a source and a link")
    ok(not [r["record_id"][:5] for r in rows if not r["year_verified"]], "every record has a proposed year (06750 read from the PDF on 20.11.2026)")
    ov = fmg.load_overrides(PROPOSAL)
    recs = [{"record_id": r["record_id"], "title": r["title"], "year": None} for r in rows]
    annotated, _ = fmg.annotate_formal_year(recs, cutoff_year=2025, overrides=ov)
    st = [a["formal_metadata"]["formal_eligibility_status"] for a in annotated]
    ok(len(ov) == 15 and st.count(fmg.FORMAL_EX6_YEAR) == 11 and st.count(fmg.FORMAL_PASS) == 4 and st.count(fmg.FORMAL_REVIEW_YEAR) == 0,
       f"gate with the proposal: 11 EX6 (NDSS 2026), 4 PASS, none open ({st.count(fmg.FORMAL_EX6_YEAR)}/{st.count(fmg.FORMAL_PASS)}/{st.count(fmg.FORMAL_REVIEW_YEAR)})")


def test_runner_year_text() -> None:
    src = _text(RUNNER)
    ok('$YEAR_OVERRIDES = if ($env:CTIPEDIA_YEAR_OVERRIDES)' in src and '"CTIPEDIA_YEAR_OVERRIDES")' in _between(src, "$RUN_SETTING_VARS = @(", ")\n") + ")",
       "runner: overrides from CTIPEDIA_YEAR_OVERRIDES, recorded with the run settings")
    wave = _between(src, '$waveYearOverrides = Join-Path $SnowballWaveDir "year_overrides.csv"', "\n}\n")
    ok("Test-Path" not in wave and "$YEAR_OVERRIDES = $waveYearOverrides" in wave and "$YEAR_OVERRIDES_OPTIONAL = $true" in wave,
       "snowball wave: fixed overrides path, existence does not change the configuration")
    gate = _between(src, "# FORMAL METADATA GATE", "$PHASE1_INPUT = Join-Path $P1_FORMAL")
    ok("-Inputs @($PHASE1_INPUT,$yearOverrideInput)" in gate and "elseif (-not $YEAR_OVERRIDES_OPTIONAL) { throw" in gate
       and "set YEAR_OVERRIDES to that file" not in gate and "rewritten on every run" in gate,
       "year gate: override file is an input when present, required in the main run; the stop names the right file")
    start = _text(START)
    ok("$env:CTIPEDIA_YEAR_OVERRIDES = $YEAR_FILE" in start and start.index("# --- 2a. Jahres-Gate") < start.index(". $envFile")
       and "year_overrides = [ordered]@{" in start, "START: overrides file set before the runner and recorded in the preflight report")


def test_start_year_block() -> None:
    pwsh = shutil.which("pwsh")
    if not pwsh:
        ok(False, "pwsh not found (START year block)")
        return
    block = _between(_text(START), "# --- 2a. Jahres-Gate", ". $envFile")
    with tempfile.TemporaryDirectory() as td:
        t = Path(td)
        (t / "protocol" / "FULL_run").mkdir(parents=True)
        shutil.copy2(PROPOSAL, t / "protocol" / "FULL_run" / PROPOSAL.name)
        harness = ("param([string]$Inputs)\n$ErrorActionPreference = 'Stop'\n$REPO = '" + str(t) + "'\n$INPUTS = $Inputs\n$started = $false\n"
                   "function Say([string]$Text, [string]$Color = 'Gray') { Write-Host $Text }\n"
                   # 20.11.2026 (host): Read-Host printed its prompt on the START window; the test answers through stdin
                   "function Read-Host { param([Parameter(Position = 0)][string]$Prompt) [Console]::In.ReadLine() }\n" + block + "\nWrite-Output ('ROWS=' + $yearRows)\n")
        (t / "h.ps1").write_text(harness, encoding="utf-8")
        res = {}
        for ans in ("B", "", "S"):
            inp = t / ("in_" + (ans or "empty"))
            p = subprocess.run([pwsh, "-NoProfile", "-File", str(t / "h.ps1"), "-Inputs", str(inp)], input=ans + "\n",
                               capture_output=True, text=True, timeout=120)
            last = (p.stdout.strip().splitlines() or [""])[-1]
            ov = fmg.load_overrides(inp / "year_overrides.csv") if (inp / "year_overrides.csv").exists() else None
            res[ans] = (last, ov, p.stderr)
        b_last, b_ov, b_err = res["B"]
        with PROPOSAL.open(encoding="utf-8-sig", newline="") as f:
            n_prop = sum(1 for r in csv.DictReader(f) if (r.get("year_verified") or "").strip())
        ok(b_last == f"ROWS={n_prop}" and b_ov is not None and len(b_ov) == n_prop == 15
           and all("bestaetigt" in (v.get("verification_note") or "") for v in b_ov.values()),
           f"START [B]: all {n_prop} proposed years taken over and marked as confirmed ({b_last} {b_err[:200]})")
        ok(all(res[a][0] == "ROWS=0" and res[a][1] == {} for a in ("", "S")), "START default or [S]: header only, nothing taken over")
        # second start: the file exists, no question, nothing overwritten
        p = subprocess.run([pwsh, "-NoProfile", "-File", str(t / "h.ps1"), "-Inputs", str(t / "in_B")], input="S\n",
                           capture_output=True, text=True, timeout=120)
        ok(p.stdout.strip().splitlines()[-1] == f"ROWS={n_prop}" and "Vorschlag mit Quellen" not in p.stdout, "START again: existing overrides file kept, no question")


_STEPDONE_CASE = r'''
param([string]$Dir)
$ErrorActionPreference = "Stop"
$STEP_DIR = Join-Path $Dir "steps"; New-Item -ItemType Directory -Force -Path $STEP_DIR | Out-Null
$PIPELINE_CONFIG_FINGERPRINT = "c"; $PIPELINE_CODE_FINGERPRINT = "k"; $ALLOW_RESUME_WITH_CHANGED_CODE = $false
function Get-Sha256([string]$Path) { (Get-FileHash $Path -Algorithm SHA256).Hash.ToLowerInvariant() }
function Save-HashCache { }
function Count-Jsonl([string]$Path) { @(Get-Content $Path | Where-Object { $_.Trim() }).Count }
function Get-ChangedCodeFiles([string]$x) { @() }
#FUNCS#
$f = @{}; foreach ($n in "in.jsonl","out.jsonl","out.xlsx","report.xlsx","review.xlsx") { $f[$n] = Join-Path $Dir $n; Set-Content $f[$n] "a" }
function Snap { Write-StepSnapshot -StepId "s" -Status "completed" -Inputs @($f["in.jsonl"]) -Outputs @($f["out.jsonl"],$f["out.xlsx"]) -ReviewFiles @($f["review.xlsx"]) -ReportFiles @($f["report.xlsx"]) }
$r = @()
Snap; $r += "base=" + (Test-StepDone "s")
Set-Content $f["out.xlsx"] "saved in Excel"; $r += "out_xlsx=" + (Test-StepDone "s")
Set-Content $f["report.xlsx"] "saved in Excel"; $r += "report=" + (Test-StepDone "s")
Remove-Item $f["report.xlsx"]; $r += "report_missing=" + (Test-StepDone "s"); Set-Content $f["report.xlsx"] "a"
Set-Content $f["review.xlsx"] "decision changed"; $r += "review=" + (Test-StepDone "s"); Snap
Set-Content $f["out.jsonl"] "b"; $r += "out_jsonl=" + (Test-StepDone "s"); Snap
Set-Content $f["in.jsonl"] "b"; $r += "input=" + (Test-StepDone "s")
$j = Get-Content (Join-Path $STEP_DIR "s.json") -Raw | ConvertFrom-Json
$r += "report_files=" + @($j.report_files).Count + ",review_files=" + @($j.review_files).Count
Write-Output ($r -join ";")
'''


def test_start_xml_smoke_abort() -> None:
    """20.11.2026 (host): 2b failed for XML without the article body. After [A] the next start must rebuild step 2,
    otherwise the PDF mapping still names the XML that was replaced by the PDF; a started run keeps its inputs."""
    pwsh = shutil.which("pwsh")
    if not pwsh:
        ok(False, "pwsh not found (START 2b block)")
        return
    block = _between(_text(START), "# --- 2b. XML-Dokumente", "# --- 2a. Jahres-Gate")
    res = {}
    with tempfile.TemporaryDirectory() as td:
        t = Path(td)
        for started in ("$false", "$true"):
            d = t / ("s" if started == "$true" else "n")
            (d / "inputs").mkdir(parents=True)
            (d / "pre").mkdir()
            env = d / "inputs" / "L7_env.ps1"
            env.write_text("# env", encoding="utf-8")
            harness = ("$ErrorActionPreference = 'Stop'\n$REPO = '" + str(d) + "'\n$INPUTS = '" + str(d / "inputs") + "'\n$preDir = '"
                       + str(d / "pre") + "'\n$COMMIT = 'abc1234'\n$PDF_DIR = 'D:\\Literatur'\n$envFile = '" + str(env) + "'\n$started = "
                       + started + "\nfunction Say([string]$Text, [string]$Color = 'Gray') { Write-Host $Text }\n"
                       "function Read-Host { param([Parameter(Position = 0)][string]$Prompt) [Console]::In.ReadLine() }\n"
                       "function python { $global:LASTEXITCODE = 1 }\n" + block + "\nWrite-Output 'CONTINUED'\n")
            (d / "h.ps1").write_text(harness, encoding="utf-8")
            p = subprocess.run([pwsh, "-NoProfile", "-File", str(d / "h.ps1")], input="A\n", capture_output=True, text=True, timeout=120)
            res[started] = (p.returncode, env.exists(), "CONTINUED" in p.stdout, "NNNNN.pdf" in p.stdout)
    ok(res["$false"] == (1, False, False, True) and res["$true"] == (1, True, False, True),
       f"START 2b: [A] stops; before the run the PDF mapping is rebuilt next time, a started run keeps it; the XML hint is shown ({res})")


def test_utf8_environment() -> None:
    """21.11.2026 (host): the first restart of the full run on the same commit skipped the self-tests, and with them the
    only place that set UTF-8 for Python; the batch split then stopped on a raw-character record ID (cp1252). Both START
    scripts and the runner now set it at the top, outside any condition; the batch parallelism can be set in START."""
    line = '$env:PYTHONUTF8 = "1"; $env:PYTHONIOENCODING = "utf-8"'
    res = {}
    for path, before in ((START, "# --- 1."), (REPO / "START_S500_RUN.ps1", "# --- 1."), (RUNNER, "$BATCH_MAX_CONCURRENT_PARTS")):
        src = _text(path).replace("\r\n", "\n")
        top = [i for i, l in enumerate(src.split("\n")) if l == line]
        res[path.name] = bool(top) and src.index("\n" + line + "\n") < src.index(before)
    ok(all(res.values()), f"START, START_S500 and the runner set UTF-8 for Python at the top, before any step ({res})")
    # the Python that runs this test: on Windows, "python3" on PATH can be the Microsoft Store alias, which only prints an
    # install hint and exits 9009 (host 21.11.2026: both harness runs 9009)
    pwsh, py = shutil.which("pwsh"), sys.executable.replace("'", "''")
    if not pwsh:
        ok(False, "pwsh not found (UTF-8 check)")
        return
    out = {}
    with tempfile.TemporaryDirectory() as td:
        for name, setline in (("without", ""), ("with", line)):
            h = Path(td) / f"{name}.ps1"
            h.write_text("$env:PYTHONIOENCODING = 'cp1252'; $env:PYTHONUTF8 = '0'\n" + setline + "\n"
                         f"& '{py}' -c \"import json; print(json.dumps({{'id': '07990_\\uabcd'}}, ensure_ascii=False))\" > '{Path(td) / (name + '.txt')}'\n"
                         "exit $LASTEXITCODE\n", encoding="utf-8")
            r = subprocess.run([pwsh, "-NoProfile", "-File", str(h)], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
            out[name] = r.returncode
            if r.returncode not in (0, 1):
                out[name + "_stderr"] = (r.stderr or r.stdout)[-300:]
    ok(out["without"] == 1 and out["with"] == 0,
       f"a raw character in printed JSON: fails under the Windows code page, passes with the line of START ({out})")
    st = _text(START)
    rsrc = _text(RUNNER).replace("\r\n", "\n")
    block = rsrc[rsrc.index("$BATCH_MAX_CONCURRENT_PARTS = 6\n"):]
    block = "\n".join(block.split("\n")[:4])
    got = {}
    with tempfile.TemporaryDirectory() as td:
        for val in ("12", "", "abc", " 8 "):
            h = Path(td) / "par.ps1"
            h.write_text(f"$env:CTIPEDIA_BATCH_MAX_CONCURRENT_PARTS = '{val}'\n" + block + "\n'PARTS ' + $BATCH_MAX_CONCURRENT_PARTS\n", encoding="utf-8")
            r = subprocess.run([pwsh, "-NoProfile", "-File", str(h)], capture_output=True, text=True, timeout=120)
            got[val] = [x for x in r.stdout.splitlines() if x.startswith("PARTS ")] + (["WARN"] if "not a positive whole number" in r.stdout + r.stderr else [])
    ok("$env:CTIPEDIA_BATCH_MAX_CONCURRENT_PARTS = $BATCH_PARTS_PARALLEL" in st
       and got == {"12": ["PARTS 12"], "": ["PARTS 6"], "abc": ["PARTS 6", "WARN"], " 8 ": ["PARTS 8"]},
       f"batch parts in flight: START setting reaches the runner, default 6, a wrong value warns and keeps 6 ({got})")


def test_stepdone_reports() -> None:
    src = _text(RUNNER)
    ok("-ReportFiles $Files -Notes" in _function(src, "Confirm-ReportCheckpoint") and "-ReviewFiles @($ReviewFile) -ReportFiles $Reports" in src
       and '-ReportFiles @((Join-Path $P0 "PHASE0_REVIEW_FULL.xlsx"))' in src and '-ReportFiles @((Join-Path $P1_FORMAL "year_manual_review.xlsx")' in src,
       "report checkpoints, gate reports, Phase-0 and year-gate reports are report files; the gate's decision workbook stays a review file")
    pwsh = shutil.which("pwsh")
    if not pwsh:
        ok(False, "pwsh not found (Test-StepDone)")
        return
    funcs = "\n".join(_function(src, n) for n in ("Get-FileSnapshot", "Test-StepDone", "Write-StepSnapshot"))
    with tempfile.TemporaryDirectory() as td:
        t = Path(td)
        (t / "c.ps1").write_text(_STEPDONE_CASE.replace("#FUNCS#", funcs), encoding="utf-8")
        p = subprocess.run([pwsh, "-NoProfile", "-File", str(t / "c.ps1"), "-Dir", str(t)], capture_output=True, text=True, timeout=120)
        got = (p.stdout.strip().splitlines() or [""])[-1]
        want = "base=True;out_xlsx=True;report=True;report_missing=False;review=False;out_jsonl=False;input=False;report_files=1,review_files=1"
        ok(got == want, f"Test-StepDone: saved report or .xlsx output keeps the step; missing report, changed decision, output or input rerun it ({got} {p.stderr[:300]})")


def test_colab_return() -> None:
    spec = importlib.util.spec_from_file_location("colab_run", HERE / "COLAB_RUN_SEMANTIC_V4.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    with tempfile.TemporaryDirectory() as td:
        t = Path(td)
        m = t / "phase2_semantic_score_matrix.jsonl"
        m.write_text('{"a": 1}\n{"a": 2}\n{"a": 3}\n', encoding="utf-8")
        ns = type("A", (), {"checkpoint_dir": str(t / "ck")})()
        man = mod.write_score_matrix_manifest(m, t / "man.json", ns, returned=False)
        disk = json.loads((t / "man.json").read_text(encoding="utf-8"))
        import hashlib
        ok(man == disk and disk["rows"] == 3 and disk["bytes"] == m.stat().st_size and disk["sha256"] == hashlib.sha256(m.read_bytes()).hexdigest()
           and disk["returned"] is False and disk["checkpoint_dir"].endswith("ck"), "Colab: manifest with size, SHA-256, rows and the checkpoint folder")
    wrapper = (HERE / "COLAB_RUN_SEMANTIC_V4.py").read_text(encoding="utf-8")
    block = _between(wrapper, "    outputs = [", "    matrix = out /")
    wrap_names = re.findall(r'"(phase2_semantic_[A-Za-z_]+\.(?:jsonl|xlsx|md|json))"', block) + ["phase2_semantic_score_matrix_MANIFEST.json"]
    runner = _text(RUNNER)
    req = _between(_function(runner, "Receive-ColabResults"), "$required = @(", ")")
    run_names = re.findall(r'"([^"]+)"', req)
    nb = json.loads((REPO / "notebooks" / "CTIpedia_Semantic_Retrieval_Colab.ipynb").read_text(encoding="utf-8"))
    cell = next("".join(c["source"]) for c in nb["cells"] if "".join(c["source"]).startswith("expected = ["))
    nb_names = re.findall(r"'([^']+)'", _between(cell, "expected = [", "]"))
    ok(sorted(wrap_names) == sorted(run_names) == sorted(nb_names) and len(run_names) == 7 and "phase2_semantic_score_matrix.jsonl" not in run_names,
       f"wrapper, notebook and runner expect the same seven files, the matrix not among them ({len(wrap_names)}/{len(run_names)}/{len(nb_names)})")
    ok("--return-score-matrix" in wrapper and "if args.return_score_matrix:\n        returned.append(matrix)" in wrapper,
       "the matrix comes back only on request (--return-score-matrix)")


_COLAB_CASE = r'''
param([string]$Dir, [int]$ManifestRows)
$ErrorActionPreference = "Stop"
$COLAB_RETURN = Join-Path $Dir "ret"; $SEM = Join-Path $Dir "sem"; $CHUNKS_READY = Join-Path $Dir "chunks"
New-Item -ItemType Directory -Force -Path $COLAB_RETURN,$SEM,$CHUNKS_READY | Out-Null
Set-Content (Join-Path $CHUNKS_READY "phase2_fulltext_chunks_READY.jsonl") "{}`n{}"
Set-Content (Join-Path $SEM "phase2_semantic_score_matrix.jsonl") "old"   # left over from an earlier handoff
foreach ($n in "phase2_semantic_candidates_flat.xlsx","phase2_semantic_candidates_report.xlsx","phase2_semantic_candidates_review.xlsx","phase2_semantic_candidates_review_REVIEW_GUIDE.md") { Set-Content (Join-Path $COLAB_RETURN $n) "x" }
Set-Content (Join-Path $COLAB_RETURN "phase2_semantic_candidates.jsonl") "{}`n{}"
Set-Content (Join-Path $COLAB_RETURN "phase2_semantic_candidates_validation_summary.json") '{"invalid": 0}'
Set-Content (Join-Path $COLAB_RETURN "phase2_semantic_score_matrix_MANIFEST.json") ('{"rows": ' + $ManifestRows + ', "bytes": 99, "returned": false}')
function Write-ColabHandoff { throw "handoff should not be rebuilt" }
function Open-ReviewFiles($x) { }
function Stop-ForResume($a, $b) { throw "stop" }
function Write-StepSnapshot { param([string]$StepId,[string]$Status,[string]$Description,[string[]]$Inputs,[string[]]$Outputs,[hashtable]$Metrics)
  $script:snapOut = @($Outputs | Where-Object { $_ } | ForEach-Object { Split-Path $_ -Leaf }) -join "," }
#FUNCS#
try { Receive-ColabResults; Write-Output ("OK " + $script:snapOut + " matrix_left=" + (Test-Path (Join-Path $SEM "phase2_semantic_score_matrix.jsonl"))) }
catch { Write-Output ("ERR " + $_.Exception.Message) }
'''


def test_colab_receive() -> None:
    pwsh = shutil.which("pwsh")
    if not pwsh:
        ok(False, "pwsh not found (Receive-ColabResults)")
        return
    src = _text(RUNNER)
    funcs = _function(src, "Count-Jsonl") + "\n" + _function(src, "Receive-ColabResults")
    out = {}
    with tempfile.TemporaryDirectory() as td:
        t = Path(td)
        (t / "c.ps1").write_text(_COLAB_CASE.replace("#FUNCS#", funcs), encoding="utf-8")
        for rows in (2, 3):
            d = t / f"r{rows}"
            d.mkdir()
            p = subprocess.run([pwsh, "-NoProfile", "-File", str(t / "c.ps1"), "-Dir", str(d), "-ManifestRows", str(rows)],
                               capture_output=True, text=True, timeout=120)
            out[rows] = (p.stdout.strip().splitlines() or [""])[-1] + p.stderr[:200]
    ok(out[2] == "OK phase2_semantic_candidates.jsonl,phase2_semantic_score_matrix_MANIFEST.json matrix_left=False",
       f"runner takes the return without the matrix, removes an old matrix, records the manifest ({out[2]})")
    ok(out[3].startswith("ERR Score-matrix manifest: rows=3"), f"a manifest of another handoff is refused ({out[3][:120]})")


def test_xlsx_stream() -> None:
    import slr_core
    from openpyxl import load_workbook
    rows = [{"a": i, "b": {"c": "x" * (i * 7)}, "t": "line\x01one" if i == 2 else f"r{i}"} for i in range(5)]
    cols = [("a", "A"), ("b.c", "Nested"), ("t", "Text")]
    with tempfile.TemporaryDirectory() as td:
        f = Path(td) / "r.xlsx"
        slr_core.write_xlsx(rows, f, cols, sheet_name="rep")
        wb = load_workbook(f)
        ws = wb["rep"]
        vals = [[c.value for c in r] for r in ws.iter_rows()]
        ok(wb.sheetnames == ["rep"] and vals[0] == ["A", "Nested", "Text"] and vals[3] == ["2", "x" * 14, "line one"] and len(vals) == 6
           and ws.freeze_panes == "A2" and ws.auto_filter.ref == "A1:C6" and ws["A1"].font.b and ws["B2"].alignment.wrap_text
           and ws.column_dimensions["B"].width == 28, "report writer (streamed): values, header style, wrap, widths, freeze, filter as before")
        # 20.11.2026 (host, 00d): a streamed workbook has no <dimension>; read-only readers (review guide) saw max_row None
        import review_guides
        try:
            guide = review_guides.write_review_guide(f, force=True)
            sheets = review_guides.inspect_workbook(f)
            good = Path(guide).exists() and sheets[0]["headers"] == ["A", "Nested", "Text"] and sheets[0]["rows"] == 5
            err = ""
        except Exception as exc:
            good, err = False, f"{type(exc).__name__}: {exc}"
        ok(good, f"review guide for a streamed report: headers and row count from a read-only sheet without dimension {err}")
        old = slr_core.XLSX_MAX_DATA_ROWS
        slr_core.XLSX_MAX_DATA_ROWS = 3
        try:
            slr_core.write_xlsx(rows, f, cols, sheet_name="rep")
        finally:
            slr_core.XLSX_MAX_DATA_ROWS = old
        wb = load_workbook(f)
        ok(wb.sheetnames == ["rep", "XLSX_TRUNCATED"] and wb["rep"].max_row == 4 and "5 rows" in str(wb["XLSX_TRUNCATED"]["A1"].value),
           "rows beyond the Excel limit: note sheet instead of an invalid workbook")


def main() -> int:
    for t in (test_xlsx_stream, test_year_proposal, test_runner_year_text, test_start_year_block, test_start_xml_smoke_abort, test_utf8_environment, test_stepdone_reports, test_colab_return, test_colab_receive):
        try:
            t()
        except Exception as exc:  # a crash is a failure of that test, the others still run
            ok(False, f"{t.__name__} crashed: {type(exc).__name__}: {exc}")
    print("full_run_start_selftest:", "FAIL" if FAILS else "PASS")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
