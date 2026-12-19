#!/usr/bin/env python3
"""Self-test for codebook 4.1 (D42-D47, 19.11.2026): the decisions are in the code the full run uses (offline)."""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))

FAILS: list[str] = []


def ok(cond: bool, msg: str) -> None:
    print(("PASS " if cond else "FAIL ") + msg)
    if not cond:
        FAILS.append(msg)


def test_d42_phase2_model() -> None:
    prof = json.loads((HERE / "API_RUNTIME_PROFILE_v4.json").read_text(encoding="utf-8"))["models"]
    ver = json.loads((HERE / "PIPELINE_VERSION_CURRENT.json").read_text(encoding="utf-8"))
    runner = (HERE / "RUN_CTIpedia_FULL_ONECLICK_EX569.ps1").read_text(encoding="ascii")
    ok(prof["phase2"] == ver["default_models"]["phase2"] == "gpt-6.1-terra"
       and 'else { "gpt-6.1-terra" }' in runner.split("$MODEL_PHASE2 =", 1)[1].split("\n", 1)[0],
       "D42: Phase 2 runs on gpt-6.1-terra (profile, version file, runner default)")
    cb = json.loads((ROOT / "protocol" / "CTIpedia_Codebook_v4_0.json").read_text(encoding="utf-8"))
    ok("deviation" in cb["decisions_4_1"]["D42"] and "468" in cb["decisions_4_1"]["D42"], "D42 is recorded as a deviation with its sensitivity analysis")


def test_d43_exclusion_codes() -> None:
    import phase2_fulltext_gate_v2_budgeted as p2
    line = next(x for x in p2.SYSTEM_PROMPT.splitlines() if x.startswith("- exclude_code:"))
    ok("replaceable input of another system (I1 false)" in line and "EX3 security technology or study without any threat-intelligence reference" in line,
       "D43: EX2 holds the replaceable-input case, EX3 only work without any threat-intelligence reference")
    i1 = next(x for x in p2.SYSTEM_PROMPT.splitlines() if x.startswith("- I1_cti_centrality:"))
    ok("False when threat intelligence is only a buzzword or background, or when a CTI feed, dataset or IoC list is only a replaceable input" in i1,
       "D43: I1 itself is unchanged")
    ok(p2.PROMPT_VERSION == "phase2_v14_v4_1_ex2_ex3" and p2.PROMPT_VERSION_ROUND2.startswith(p2.PROMPT_VERSION), "D43: prompt version v14 (round 2 follows)")


def _p1_answer(decision: str, code, evidence: str) -> dict:
    return {"record_id": "R", "screening": {"S1_cyber_context": "absent", "S2_cti_signal": "absent", "S3_cti_centrality_tka": "unclear",
                                            "S5_study_nature_guess": "unclear", "S6_secondary_study_guess": False, "S8_standards_format_flag": False,
                                            "decision": decision, "exclude_code": code, "confidence": "HIGH", "evidence_title": [], "evidence_keywords": [],
                                            "evidence_abstract": []},
            "routing": {"phase2_priority": "low", "manual_review_needed": False, "manual_review_reason": [], "include_strength": "none"},
            "rq_hint": {"rq1_definition_hint": "none", "rq2_process_hint": "none", "rq3_trends_hint": "none"},
            "cti_role": {"role": "none", "terminology": "none"},
            "granularity": {"analytical_unit": "paper_or_article", "container_issue": "none", "requires_chapter_level_screening": False, "parent_child_action": "none"},
            "soft_exclusion_pressure": [], "phase1_evidence_sufficiency": evidence}


def test_d44_title_only() -> None:
    import phase1_screen_tka_v5_8 as p1
    title_only = {"record_id": "R", "title": "Large Language Models for Security Operations Centers: A Comprehensive Survey", "abstract": "", "keywords": []}
    # the model says maybe_fulltext; the strict EX1 rule (no cyber anchor in the term list) forces EX1 with strong evidence
    res, warn = p1.enforce_phase1_guardrails(json.loads(json.dumps(_p1_answer("maybe_fulltext", None, "moderate"))), title_only)
    ok(res["screening"]["decision"] == "maybe_fulltext" and res["routing"]["to_phase2"] is True and any("D44" in w for w in warn),
       "D44: a title-only record is not excluded in Phase 1 even when the strict EX1 rule fires")
    with_abstract = {"record_id": "R", "title": "Crop yield forecasting with satellite imagery",
                     "abstract": "We forecast wheat yields from multispectral satellite images and weather records across three growing seasons.", "keywords": []}
    res2, warn2 = p1.enforce_phase1_guardrails(json.loads(json.dumps(_p1_answer("exclude", "EX1", "strong"))), with_abstract)
    ok(res2["screening"]["decision"] == "exclude" and not any("D44" in w for w in warn2), "D44: a record with an abstract keeps its EX1")
    ok(p1.GUARDRAIL_VERSION == "phase1_guardrails_v4_1_title_only", "D44: guardrail version recorded")


def test_d44_master_passes_validation() -> None:
    """22.11.2026, full run, step 04_phase1_validate: all 6,030 Phase-1 rows were invalid ("pipeline.phase1_guardrail_version:
    Extra inputs are not permitted"). The import has written the D44 guardrail version since 19.11.2026, but the schema of
    the pipeline block did not know the field. This runs the runner's import and validation commands on the committed
    A/B Phase-1 data (20 records)."""
    ab = ROOT / "results" / "ab_rc7_20261105_grobid" / "00_phase1_export"
    with tempfile.TemporaryDirectory() as d:
        t = Path(d)
        imp = subprocess.run([sys.executable, str(HERE / "phase1_screen_tka_v5_8.py"), "--input", str(ab / "phase1_normalized_records.jsonl"),
                              "--output-dir", str(t / "imp"), "--mode", "import-responses", "--responses-jsonl", str(ab / "phase1_openai_batch_results.jsonl"),
                              "--request-jsonl", str(ab / "phase1_openai_batch.jsonl"), "--model", "gpt-6-luna", "--service-tier", "auto",
                              "--max-output-tokens", "3500"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600)
        val = subprocess.run([sys.executable, str(HERE / "slr_validate.py"), "--input", str(t / "imp" / "phase1_screening_master.jsonl"),
                              "--model", "phase1_master", "--output-dir", str(t / "val"), "--prefix", "phase1_screening_master"],
                             capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600)
        summ = json.loads((t / "val" / "phase1_screening_master_validation_summary.json").read_text(encoding="utf-8")) if (t / "val" / "phase1_screening_master_validation_summary.json").exists() else {}
        rows = [json.loads(x) for x in (t / "imp" / "phase1_screening_master.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()] if (t / "imp" / "phase1_screening_master.jsonl").exists() else []
    ok(imp.returncode == 0 and val.returncode == 0 and summ.get("rows") == 20 and summ.get("valid") == 20
       and all((r.get("pipeline") or {}).get("phase1_guardrail_version") == "phase1_guardrails_v4_1_title_only" for r in rows),
       f"D44: the Phase-1 master with the guardrail version passes 04_phase1_validate ({summ.get('valid')}/{summ.get('rows')} valid; {(val.stdout + val.stderr)[-200:] if val.returncode else ''})")


def test_d45_m3() -> None:
    import phase3_extract_rq1_definitions as r1
    passes = [
        "Gartner defined threat intelligence as evidence-based knowledge that includes context, mechanisms, indicators, implications, and actionable advice.",
        "Seker characterizes threat intelligence as understanding the motivations, intentions, and methods of the adversary to protect critical assets.",
        "Another definition given by Gartner considers CTI as evidence-based knowledge that includes context and mechanisms.",
        "Security specialists share threat-related information better known as Cyber Threat Intelligence (CTI) to prevent attacks.",
        "To provide situational awareness, known as Cyber Threat Intelligence (CTI)- knowledge about cyber attacks and emerging threats is distributed.",
        "Cyber Threat Intelligence (CTI), the practice of collecting and assessing information to anticipate and combat cyber threats.",
        "CTI, the collection and analysis of information regarding cyber threats, aims to enable organizations to respond.",
        "Cyber Threat Intelligence has emerged as a crucial component of proactive cyber defense, referring to the collection and analysis of information.",
        "Threat intelligence, the acquisition of knowledge about threats (Threat Intelligence) is defined as a set of knowledge built on observations.",
        "Cyber threat intelligence - CTI) is knowledge, skills, and experience-based information concerning threats.",
        "Threat intelligence entails gathering different data forms such as compromise indicators and threat actors.",
    ]
    rejects = [
        "CTI addresses this need by systematically collecting, transforming, and analyzing threat-related data.",
        "Cyber Threat Intelligence (CTI) plays an indispensable role in providing evidence-based knowledge.",
        "Researchers consider CTI as important for defense.",
        "We define CTI sharing platforms as tools for exchange.",
        "It involves collecting, analyzing, and disseminating information about potential threats.",
    ]
    got = [r1._candidate_class(r1._norm(t))[1] is None for t in passes]
    ok(all(got), f"D45: the S500 definition forms pass the candidate rules ({sum(got)}/{len(got)})")
    bad = [t for t in rejects if r1._candidate_class(r1._norm(t))[1] is None]
    ok(not bad, f"D45: functional statements, genus-less attributions, tool definitions and pronoun subjects stay rejected ({bad})")
    ok(r1._is_explicit_definition(r1._norm(passes[0])) and r1._is_explicit_definition(r1._norm(passes[8]))
       and not r1._is_explicit_definition(r1._norm(passes[5])), "D45: attribution and inserted apposition are explicit, the genus apposition is strong-implicit")
    ok(r1.M3_RULES_VERSION == "m3_v4_1_attribution_apposition_known_as", "D45: rule version recorded")


def test_d46_vocabulary() -> None:
    import phase3_extract_rq3_field_evolution as rq3
    cb = json.loads((ROOT / "protocol" / "CTIpedia_Codebook_v4_0.json").read_text(encoding="utf-8"))
    ok("narrative_review" in rq3.METHOD and cb["rq3"]["research_methods"] == rq3.METHOD and "narrative_review:" in rq3.SYSTEM_PROMPT,
       "D46: narrative_review in extractor, schema enum, prompt and codebook")
    ok("narrative_review" in json.dumps(rq3.schema()), "D46: the strict schema allows narrative_review")


def _d47_block() -> str:
    runner = (HERE / "RUN_CTIpedia_FULL_ONECLICK_EX569.ps1").read_text(encoding="ascii")
    start = runner.index("if ($SNOWBALL_ITERATIONS -gt 0) {", runner.index("# 16s SNOWBALLING"))
    end = runner.index("if (Set-SnowballMergedInputs) {", start)
    return runner[start:end]


def _d47_harness(t: Path, block: str, external: bool) -> str:
    """The runner's snowball block with stubs: Python calls of the wave are recorded (arguments too), seeds and the
    citation search are faked, the identity check and the counts run for real."""
    cand = t / "cand.jsonl"
    return f"""
$ErrorActionPreference = 'Stop'
$PIPE = '{HERE}'
$SNOW = '{t / 'snow'}'
$SNOWBALL_ITERATIONS = 1
$SNOWBALL_MODE = 'count_only'
$SNOWBALL_DIRECTIONS = 'backward,forward'
$SNOWBALL_USE_GROBID_REFERENCES = $false
$SNOWBALL_EXTERNAL = {'$true' if external else '$false'}
$USE_GROBID = $false
$PHASE2_FINAL = '{t / 'phase2_final.jsonl'}'
$MANUAL_MAP = 'map.csv'; $GROBID_CORPUS_MASTER = 'corpus.jsonl'; $PDFDIR = 'pdf'; $ABSTRACT_CACHE = 'ac'; $YEAR_CUTOFF = 2025
$RUNTIME_PROFILE = 'prof.json'; $MODEL_PHASE1 = 'gpt-6-luna'; $GROBID_URL = ''; $GROBID_CACHE_DIR = ''; $MAILTO = 'me@example.org'; $RUN = '{t}'
$STEP_DIR = '{t / 'steps'}'; $PYTHON = 'python'; $RUN_NAME = 't_grobid'; $REPO_ROOT = '{ROOT}'
$PIPELINE_CONFIG_FINGERPRINT = 'cfg'; $PIPELINE_CODE_FINGERPRINT = 'code'
$global:calls = @(); $global:snaps = @(); $global:argLog = [ordered]@{{}}
function Write-Section([string]$Text) {{ }}
function Test-StepDone([string]$StepId) {{ return $false }}
function Count-Jsonl([string]$Path) {{ return 0 }}
function Write-StepSnapshot {{ param([string]$StepId,[string]$Status,[string]$Description,$Inputs,$Outputs,$Metrics) $global:snaps += $StepId }}
function Confirm-ReportCheckpoint {{ param([string]$StepId) throw "checkpoint $StepId must not stop a count_only wave" }}
function Stop-ForResume([string]$StepId,[string]$Message) {{ throw "stop $StepId" }}
function Open-ReviewFiles($f) {{ }}
function Invoke-PythonLogged {{
  param([string]$StepId,[switch]$AllowFailure,$Arguments)
  $global:calls += $StepId
  $global:argLog[$StepId] = @($Arguments | ForEach-Object {{ [string]$_ }})
  $script = Split-Path -Leaf $Arguments[0]
  if ($script -eq 'snowballing.py' -and $Arguments[1] -eq 'seeds') {{ Set-Content -Path $Arguments[-1] -Value "record_id`n00001_x`n00002_y" }}
  elseif ($script -eq 'snowballing.py' -and $Arguments[1] -eq 'corpus') {{ Set-Content -Path $Arguments[-1] -Value '{{"record_id":"00001_x","title":"Seed paper","doi":"10.1/seed"}}' }}
  elseif ($script -eq 'phase2b_citation_chasing.py') {{
    $out = $Arguments[[array]::IndexOf($Arguments,'--output-dir') + 1]
    Copy-Item '{cand}' (Join-Path $out 'cc_candidates.jsonl')
    Set-Content -Path (Join-Path $out 'cc_prisma_other_methods.json') -Value '{{"records_identified_citation_searching": 9, "unique_works_after_merging": 3, "new_records_for_screening": 2}}'
    Set-Content -Path (Join-Path $out 'cc_report.xlsx') -Value 'x'
  }}
  elseif ($script -eq 'snowball_citation_audit.py') {{ }}
  else {{ & python @Arguments | Out-Host; if ($LASTEXITCODE -ne 0 -and -not $AllowFailure) {{ throw "python failed: $script" }} }}
  return [pscustomobject]@{{ ExitCode = $LASTEXITCODE }}
}}
{block}
"done:" + ($global:calls -join ',') + "|snaps:" + ($global:snaps -join ',')
"ARGS:" + ($global:argLog | ConvertTo-Json -Depth 4 -Compress)
"""


def _d47_setup(t: Path) -> None:
    (t / "snow").mkdir(exist_ok=True)
    (t / "steps").mkdir(exist_ok=True)
    (t / "phase2_final.jsonl").write_text('{"record_id":"00001_x"}\n', encoding="utf-8")
    (t / "cand.jsonl").write_text("\n".join(json.dumps(x) for x in [
        {"candidate_key": "doi:10.1/new", "title": "A new paper", "year": 2023, "dois": ["10.1/new"], "dedup_status": "new", "for_screening": True},
        {"candidate_key": "doi:10.1/seed", "title": "Seed paper", "year": 2020, "dois": ["10.1/seed"], "dedup_status": "new", "for_screening": True},
        {"candidate_key": "doi:10.1/old", "title": "Already known", "year": 2019, "dois": ["10.1/old"], "dedup_status": "in_corpus", "for_screening": False},
    ]) + "\n", encoding="utf-8")


def _d47_run(pwsh: str, t: Path, external: bool, name: str) -> tuple[int, str, dict]:
    (t / name).write_text(_d47_harness(t, _d47_block(), external), encoding="utf-8")
    p = subprocess.run([pwsh, "-NoProfile", "-File", str(t / name)], capture_output=True, text=True, cwd=str(t))
    out = p.stdout + p.stderr
    args_line = [x for x in p.stdout.splitlines() if x.startswith("ARGS:")]
    return p.returncode, out, (json.loads(args_line[-1][5:]) if args_line else {})


def test_d47_snowball_count_only() -> None:
    """The runner's snowball block with count_only: search, identity check, counts, then on to Phase 3 (pwsh)."""
    pwsh = shutil.which("pwsh")
    if not pwsh:
        ok(False, "D47: pwsh not found")
        return
    with tempfile.TemporaryDirectory() as td:
        t = Path(td)
        _d47_setup(t)
        code, out, _ = _d47_run(pwsh, t, False, "h.ps1")
        summary_path = t / "snow" / "wave_1" / "SNOWBALL_COUNT_ONLY.json"
        ok(code == 0 and "done:" in out, f"D47: count_only wave runs through without a stop ({out[-600:] if code else ''})")
        summary = json.loads(summary_path.read_text(encoding="utf-8")) if summary_path.exists() else {}
        ok(summary.get("records_identified_citation_searching") == 9 and summary.get("new_records_for_screening") == 2 and summary.get("seeds") == 2
           and summary.get("identity_check_available") is True, f"D47: counts written ({summary})")
        ok("16s_w1_delta" not in out and "16s_w1_count_only" in out.split("snaps:")[-1], "D47: no record IDs allocated, no child run; the wave is recorded as counted")


def test_d47_snowball_external() -> None:
    """30.11.2026 (Register 21.11): CTIPEDIA_SNOWBALL_EXTERNAL=1 hands the count_only wave to START_SNOWBALL_EXTERNAL.ps1
    with exactly the commands the runner would run, records it, goes on to Phase 3 and stays external on later starts."""
    pwsh = shutil.which("pwsh")
    if not pwsh:
        ok(False, "D47 external: pwsh not found")
        return
    runner = (HERE / "RUN_CTIpedia_FULL_ONECLICK_EX569.ps1").read_text(encoding="ascii").replace("\r\n", "\n")
    material = runner[runner.index("$CONFIG_FINGERPRINT_MATERIAL = [ordered]@{"):runner.index("} | ConvertTo-Json -Compress -Depth 20", runner.index("$CONFIG_FINGERPRINT_MATERIAL = [ordered]@{"))]
    settings = runner[runner.index("$RUN_SETTING_VARS = @("):runner.index(")\n", runner.index("$RUN_SETTING_VARS = @("))]
    ok("EXTERNAL" not in material and '"CTIPEDIA_SNOWBALL_EXTERNAL"' in settings,
       "D47 external: not in the configuration fingerprint (a running run keeps its completed steps), recorded with the run settings")
    guard = runner[runner.index("$SNOWBALL_EXTERNAL = ($env:CTIPEDIA_SNOWBALL_EXTERNAL"):]
    guard = guard[:guard.index("\n", guard.index("if ($SNOWBALL_EXTERNAL -and")) + 1]
    res = {}
    for mode, env in (("count_only", "1"), ("full", "1"), ("full", "")):
        script = f"$ErrorActionPreference='Stop'; $env:CTIPEDIA_SNOWBALL_EXTERNAL='{env}'; $SNOWBALL_ITERATIONS=1; $SNOWBALL_MODE='{mode}'\n{guard}\n'ok ' + $SNOWBALL_EXTERNAL"
        p = subprocess.run([pwsh, "-NoProfile", "-Command", script], capture_output=True, text=True)
        res[(mode, env)] = "ok True" if "ok True" in p.stdout else ("ok False" if "ok False" in p.stdout else ("throw" if "needs CTIPEDIA_SNOWBALL_MODE=count_only" in p.stdout + p.stderr else p.stderr[-200:]))
    ok(res == {("count_only", "1"): "ok True", ("full", "1"): "throw", ("full", ""): "ok False"}, f"D47 external: only with count_only; full refuses it ({res})")
    with tempfile.TemporaryDirectory() as td:
        t = Path(td)
        _d47_setup(t)
        code, out, args_ext = _d47_run(pwsh, t, True, "ext.ps1")
        job_path = t / "snow" / "wave_1" / "EXTERNAL_SNOWBALL_JOB.json"
        job = json.loads(job_path.read_text(encoding="utf-8-sig")) if job_path.exists() else {}
        calls = out.split("done:")[-1].split("|snaps:")[0] if "done:" in out else ""
        snaps = out.split("|snaps:")[-1].splitlines()[0] if "|snaps:" in out else ""
        ok(code == 0 and calls == "16s_w1_seeds" and snaps == "16s_w1_seeds,16s_w1_external" and "START_SNOWBALL_EXTERNAL.cmd" in out
           and not (t / "snow" / "wave_1" / "SNOWBALL_COUNT_ONLY.json").exists(),
           f"D47 external: the runner makes only the seeds, writes the job, records 16s_w1_external and goes on ({code} {calls} {snaps} {out[-400:] if code else ''})")
        ids = [s.get("id") for s in job.get("steps", [])]
        ok(job.get("job_version") == "snowball_external_v1" and ids == ["16s_w1_corpus", "16s_w1_citation_chasing", "16s_w1_citation_audit", "16s_w1_dedup_preflight", "16s_w1_count_only"]
           and [s.get("allow_failure") for s in job["steps"]] == [False, False, False, True, False] and job.get("seeds") == 2
           and job.get("result", "").endswith("SNOWBALL_COUNT_ONLY.json") and set(job.get("environment_present", {})) == {"OPENALEX_API_KEY", "S2_API_KEY", "SEMANTIC_SCHOLAR_API_KEY"},
           f"D47 external: the job lists the five steps of the wave in order, the dedup check may fail as in the runner ({ids})")
        # the same block without the switch runs the wave itself: the job must hold exactly those commands
        code2, out2, args_in = _d47_run(pwsh, t, False, "in.ps1")
        same = {sid: (args_in.get(sid) == s["args"]) for sid, s in ((s["id"], s) for s in job.get("steps", []))}
        ok(code2 == 0 and same and all(same.values()) and "--mailto" in job["steps"][1]["args"],
           f"D47 external: every command in the job is byte for byte the command the runner runs itself ({same})")
        # a later start without the switch: the recorded wave stays external, the job is not rewritten, the counts are shown
        (t / "steps" / "16s_w1_external.json").write_text('{"step_id": "16s_w1_external", "status": "completed"}', encoding="utf-8")
        before = job_path.read_bytes()
        code3, out3, _ = _d47_run(pwsh, t, False, "again.ps1")
        calls3 = out3.split("done:")[-1].split("|snaps:")[0] if "done:" in out3 else ""
        ok(code3 == 0 and calls3 == "16s_w1_seeds" and job_path.read_bytes() == before and "16s_w1_external" not in out3.split("|snaps:")[-1]
           and "nur gezaehlt, extern" in out3 and "9 Treffer" in out3,
           f"D47 external: a later start keeps the wave external (no search in the runner), keeps the job and shows the counts ({calls3} {out3[-300:]})")


def test_d47_snowball_external_script() -> None:
    """START_SNOWBALL_EXTERNAL.ps1 runs the job in order, logs, skips finished steps on a restart, continues after a
    failure, lets the dedup check fail as the runner does, refuses a second window and asks before running without keys."""
    pwsh = shutil.which("pwsh")
    if not pwsh:
        ok(False, "D47 external script: pwsh not found")
        return
    script = ROOT / "START_SNOWBALL_EXTERNAL.ps1"
    ok(b"\r\n" in script.read_bytes() and b"\r\n" in (ROOT / "START_SNOWBALL_EXTERNAL.cmd").read_bytes()
       and "START_SNOWBALL_EXTERNAL.ps1 text eol=crlf" in (ROOT / ".gitattributes").read_text(encoding="utf-8"),
       "D47 external script: Windows line ends like the other start scripts")
    with tempfile.TemporaryDirectory() as td:
        t = Path(td)
        wave = t / "results" / "x_grobid" / "16s_snowballing" / "wave_1"
        (wave / "cc").mkdir(parents=True)
        flag = t / "flag"
        cc_fake = t / "cc_fake.py"
        cc_fake.write_text(
            "import sys, pathlib\n"
            "print('[cc] iteration 1: 2 seeds'); print('[seed 1/2] 00001_x oa=W1 s2=- pdf=yes')\n"
            "print('[http] api.semanticscholar.org status=429 retry 1 in 1.0s'); print('  ! 00002_y resolve_s2: HTTP 429')\n"
            "print('[seed 2/2] 00002_y oa=W2 s2=b pdf=yes')\n"
            f"if not pathlib.Path(r'{flag}').exists():\n    print('network down', file=sys.stderr); sys.exit(3)\n"
            f"pathlib.Path(r'{wave / 'cc' / 'cc_candidates.jsonl'}').write_text('{{}}')\nprint('[cc] errors 1, warnings 0')\n", encoding="utf-8")
        count = wave / "SNOWBALL_COUNT_ONLY.json"
        py = sys.executable
        steps = [
            {"id": "16s_w1_corpus", "allow_failure": False, "args": ["-c", f"open(r'{wave / 'cc_corpus.jsonl'}','w').write('x'); print('corpus ok')"], "outputs": [str(wave / "cc_corpus.jsonl")]},
            {"id": "16s_w1_citation_chasing", "allow_failure": False, "args": [str(cc_fake), "--grobid-url", ""], "outputs": [str(wave / "cc" / "cc_candidates.jsonl")]},
            {"id": "16s_w1_citation_audit", "allow_failure": False, "args": ["-c", "print('audit ok')"], "outputs": []},
            {"id": "16s_w1_dedup_preflight", "allow_failure": True, "args": ["-c", "import sys; sys.exit(2)"], "outputs": []},
            {"id": "16s_w1_count_only", "allow_failure": False, "args": ["-c", f"import json; json.dump({{'seeds': 2, 'records_identified_citation_searching': 9, 'new_records_for_screening': 2, 'new_after_identity_check': 1, 'unclear_duplicates': 0}}, open(r'{count}','w'))"], "outputs": [str(count)]},
        ]
        job = {"job_version": "snowball_external_v1", "run_name": "x", "wave": 1, "seeds": 2, "python": py, "result": str(count),
               "environment_present": {"S2_API_KEY": False}, "steps": steps}
        job_file = wave / "EXTERNAL_SNOWBALL_JOB.json"
        job_file.write_text(json.dumps(job), encoding="utf-8")
        env = dict(**{k: v for k, v in __import__("os").environ.items() if k not in ("S2_API_KEY", "CTIPEDIA_RESULTS_ROOT")})

        def run(extra_env=None, args=()):
            e = dict(env, **(extra_env or {}))
            return subprocess.run([pwsh, "-NoProfile", "-File", str(script), *args], capture_output=True, text=True, env=e,
                                  stdin=subprocess.DEVNULL, timeout=120)
        ext = wave / "_external"
        p1 = run({"CTIPEDIA_RESULTS_ROOT": str(t / "results")})
        ok(p1.returncode == 1 and "16s_w1_citation_chasing ist fehlgeschlagen (Exit 3)" in p1.stdout and (ext / "16s_w1_corpus.done.json").exists()
           and not (ext / "16s_w1_citation_chasing.done.json").exists() and not (ext / "RUNNING.json").exists(),
           f"D47 external script: finds the job under results, stops at a failed search, keeps the finished step, frees the lock ({p1.returncode} {p1.stdout[-300:]})")
        flag.write_text("x")
        p2 = run(args=("-JobFile", str(job_file)))
        cc_log = (ext / "logs" / "16s_w1_citation_chasing.log").read_text(encoding="utf-8") if (ext / "logs" / "16s_w1_citation_chasing.log").exists() else ""
        ok(p2.returncode == 0 and "fertig:  16s_w1_corpus" in p2.stdout and "Seed 2/2" in p2.stdout and "[http]" not in p2.stdout
           and "1 Meldung(en) mit '!'" in p2.stdout and "status=429" in cc_log and "network down" in cc_log
           and "mit Exit 2 beendet" in p2.stdout and "9 Treffer" in p2.stdout and "1 neu nach der Identitaetspruefung" in p2.stdout
           and all((ext / f"{s['id']}.done.json").exists() for s in steps) and not (ext / "RUNNING.json").exists(),
           f"D47 external script: a restart skips the finished step, continues, shows seeds but not each retry, logs everything, prints the counts ({p2.returncode} {p2.stdout[-500:]})")
        p3 = run(args=("-JobFile", str(job_file)))
        ok(p3.returncode == 0 and all(f"fertig:  {s['id']}" in p3.stdout for s in steps), "D47 external script: a finished job only shows its counts again")
        sleeper = subprocess.Popen([pwsh, "-NoProfile", "-Command", "Start-Sleep -Seconds 60"])
        try:
            (ext / "RUNNING.json").write_text(json.dumps({"pid": sleeper.pid, "started_utc": "now"}), encoding="utf-8")
            p4 = run(args=("-JobFile", str(job_file)))
        finally:
            sleeper.kill()
        (ext / "RUNNING.json").write_text(json.dumps({"pid": 999999, "started_utc": "earlier"}), encoding="utf-8")
        p5 = run(args=("-JobFile", str(job_file)))
        ok(p4.returncode == 1 and "laeuft schon in einem anderen Fenster" in p4.stdout and p5.returncode == 0,
           "D47 external script: a second window is refused, a lock left by an ended window is not")
        job["environment_present"] = {"S2_API_KEY": True}
        job_file.write_text(json.dumps(job), encoding="utf-8")
        p6 = run(args=("-JobFile", str(job_file)))
        ok(p6.returncode == 1 and "S2_API_KEY" in p6.stdout and "abgebrochen" in p6.stdout and not (ext / "RUNNING.json").exists(),
           "D47 external script: a key the runner had but this window lacks is named; the default is to stop")


def main() -> int:
    for test in (test_d42_phase2_model, test_d43_exclusion_codes, test_d44_title_only, test_d44_master_passes_validation, test_d45_m3, test_d46_vocabulary, test_d47_snowball_count_only,
                 test_d47_snowball_external, test_d47_snowball_external_script):
        try:
            test()
        except Exception as exc:  # noqa: BLE001
            ok(False, f"{test.__name__}: {type(exc).__name__}: {exc}")
    print("codebook_v4_1_selftest:", "FAIL" if FAILS else "PASS")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
