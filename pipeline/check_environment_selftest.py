#!/usr/bin/env python3
"""Offline selftest for check_environment.py (no network, no API call, no OCR run)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_environment as ce  # noqa: E402

GOOD_OPENAI = "sk-proj-" + "Qw8RtY2uIo9PaS3dF5gH7jK1lZ4xC6vBnM0" * 2
GOOD_ANTHROPIC = "sk-ant-api03-" + "Qw8RtY2uIo9PaS3dF5gH7jK1lZ4xC6vBnM0" * 2


def test_key_formats() -> None:
    assert ce.classify_key("openai", GOOD_OPENAI)[0] == "OK"
    assert "project key" in ce.classify_key("openai", GOOD_OPENAI)[1]
    assert ce.classify_key("anthropic", GOOD_ANTHROPIC)[0] == "OK"
    bad = {
        ("openai", GOOD_OPENAI + "\n"): "spaces",
        ("openai", f'"{GOOD_OPENAI}"'): "quotation",
        ("openai", "sk-..."): "placeholder",
        ("openai", "sk-proj-xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx"): "placeholder",
        ("openai", GOOD_ANTHROPIC): "Anthropic key",
        ("openai", "sk-admin-" + "a1B2c3D4e5" * 4): "admin",
        ("openai", "pk-" + "a1B2c3D4e5" * 4): "sk-",
        ("anthropic", "sk-ant-admin01-" + "a1B2c3D4e5" * 4): "admin",
        ("anthropic", GOOD_OPENAI): "OpenAI key",
    }
    for (provider, value), needle in bad.items():
        level, msg, fix = ce.classify_key(provider, value)
        assert level == "FIX" and needle in msg, (provider, value[:12], level, msg)
        assert fix, msg


def test_mail() -> None:
    assert ce.classify_mail("mathis.mueller@uni-stuttgart.de")[0] == "OK"
    assert ce.classify_mail("a.b+c@googlemail.com")[0] == "OK"
    for value in ("name@uni.example", "you@uni.example", "x@example.com", "x@host.test", "no-at-sign",
                  "a@b", " a@uni.de", '"a@uni.de"', "a@uni.de\n"):
        assert ce.classify_mail(value)[0] == "FIX", value


def test_execution_policy() -> None:
    def ev(pol: dict, blocked: int = 0) -> list:
        return [(n, lvl) for n, lvl, _m, _f in ce.evaluate_execution_policy(pol, blocked)]

    assert ev({"MachinePolicy": "AllSigned", "Effective": "AllSigned"}) == [("execution policy", "FIX")]
    assert ev({"UserPolicy": "Restricted", "Effective": "Restricted"}) == [("execution policy", "FIX")]
    assert ev({"MachinePolicy": "Undefined", "Effective": "Restricted"}) == [("execution policy", "WARN")]
    assert ev({"Effective": "Undefined"}) == [("execution policy", "WARN")]
    assert ev({"Effective": "RemoteSigned"}) == [("execution policy", "OK")]
    assert ev({"Effective": "RemoteSigned"}, 3) == [("execution policy", "OK"), ("blocked scripts", "FIX")]
    assert ev({"Effective": "Bypass"}, 3) == [("execution policy", "OK"), ("blocked scripts", "NOTE")]
    assert ev({"MachinePolicy": "RemoteSigned", "Effective": "RemoteSigned"}, 1)[-1] == ("blocked scripts", "FIX")


def test_powershell_exe_prefers_pwsh() -> None:
    """2026-10-26: pwsh (PowerShell 7) first, Windows PowerShell 5.1 only as fallback, like the .cmd launchers."""
    orig = ce.shutil.which
    try:
        found = {"pwsh": r"C:\Program Files\PowerShell\7\pwsh.exe", "powershell": r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"}
        ce.shutil.which = lambda name: found.get(name)
        assert ce.powershell_exe() == (found["pwsh"], True)
        found.pop("pwsh")
        assert ce.powershell_exe() == (found["powershell"], False)
        found.clear()
        assert ce.powershell_exe() == (None, False)
    finally:
        ce.shutil.which = orig


def test_requirements_parsing() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        req = Path(tmp) / "req.txt"
        req.write_text("# comment\n\npip>=1.0  # inline\n-r other.txt\nsurely-not-installed-pkg-ctipedia>=1\n", encoding="utf-8")
        specs = ce.parse_requirements(req)
        assert specs == ["pip>=1.0", "surely-not-installed-pkg-ctipedia>=1"], specs
    assert ce.check_requirement("pip>=1.0")[0] in ("ok", "unknown")
    assert ce.check_requirement("pip<1.0")[0] in ("mismatch", "unknown")
    assert ce.check_requirement("surely-not-installed-pkg-ctipedia>=1")[0] == "missing"
    for fname in set(sum(ce.REQUIREMENTS_BY_PROFILE.values(), ())):
        assert (ce.PIPE / fname).exists(), fname


def test_single_source_models() -> None:
    openai_models = ce.runner_openai_models()
    assert openai_models and all(m.startswith("gpt-") for m in openai_models), openai_models
    claude_models = ce.second_coder_models()
    assert claude_models and all(m.startswith("claude-") for m in claude_models), claude_models


def test_env_source_logic() -> None:
    saved = ce.IS_WINDOWS, ce.registry_env
    try:
        ce.IS_WINDOWS = True
        ce.registry_env = lambda name: {"user": "stored-value"}
        rep = ce.Report("all")
        assert ce.env_source_check(rep, "keys", "X", "", True) == "missing_here"
        assert rep.items[-1]["level"] == "FIX" and "NEW PowerShell window" in rep.items[-1]["fix"]
        rep = ce.Report("all")
        ce.env_source_check(rep, "keys", "X", "other-value", True)
        assert rep.items[-1]["level"] == "WARN", rep.items
        ce.registry_env = lambda name: {}
        rep = ce.Report("all")
        ce.env_source_check(rep, "keys", "X", "session-only", True)
        assert rep.items[-1]["level"] == "NOTE"
    finally:
        ce.IS_WINDOWS, ce.registry_env = saved


def test_registry_ignored_in_tests() -> None:
    """Host run 10.11.2026: keys saved with setx (registry) leaked into the key tests. With
    CTIPEDIA_ENV_CHECK_IGNORE_REGISTRY=1 the registry is not read at all (winreg is never imported)."""
    saved_win, saved_env = ce.IS_WINDOWS, os.environ.get("CTIPEDIA_ENV_CHECK_IGNORE_REGISTRY")
    try:
        ce.IS_WINDOWS = True
        os.environ["CTIPEDIA_ENV_CHECK_IGNORE_REGISTRY"] = "1"
        assert ce.registry_env("ELSEVIER_API_KEY") == {}
    finally:
        ce.IS_WINDOWS = saved_win
        if saved_env is None:
            os.environ.pop("CTIPEDIA_ENV_CHECK_IGNORE_REGISTRY", None)
        else:
            os.environ["CTIPEDIA_ENV_CHECK_IGNORE_REGISTRY"] = saved_env
    import inspect
    for fn in (test_report_has_no_secrets_and_profiles, test_abstract_source_keys):
        assert "CTIPEDIA_ENV_CHECK_IGNORE_REGISTRY" in inspect.getsource(fn), f"{fn.__name__} must run without the registry"


def test_ocr_word_matching() -> None:
    assert ce.ocr_words_found("ctipedia ocr check\nThreat Intelligence report.") == list(ce.OCR_TEST_WORDS)
    assert ce.ocr_words_found("C T I P E D I A") == []


def test_report_has_no_secrets_and_profiles() -> None:
    mail = "secret.person@private-domain.de"
    with tempfile.TemporaryDirectory() as tmp:
        report = Path(tmp) / "r.json"
        base_env = {k: v for k, v in os.environ.items() if k not in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "CTIPEDIA_MAILTO")}
        env = {**base_env, "OPENAI_API_KEY": GOOD_OPENAI, "CTIPEDIA_MAILTO": mail, "CTIPEDIA_RESULTS_ROOT": tmp,
               "CTIPEDIA_ENV_CHECK_IGNORE_REGISTRY": "1"}  # keys saved with setx on the host must not leak into the test
        cmd = [sys.executable, str(ce.PIPE / "check_environment.py"), "--profile", "pipeline", "--only", "keys", "mail",
               "--offline", "--report", str(report)]
        p = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=120)
        assert p.returncode == 0, p.stdout + p.stderr  # Anthropic missing is only a warning in the pipeline profile
        text = report.read_text(encoding="utf-8")
        assert GOOD_OPENAI[10:30] not in text and mail not in text and "private-domain" not in text
        data = json.loads(text)
        levels = {c["name"]: c["level"] for c in data["checks"]}
        assert levels["OPENAI_API_KEY"] == "OK" and levels["ANTHROPIC_API_KEY"] == "WARN", levels
        assert GOOD_OPENAI[10:30] not in p.stdout and mail not in p.stdout

        env.pop("OPENAI_API_KEY")
        p = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=120)
        assert p.returncode == 1 and "STATUS: FIX_FIRST" in p.stdout, p.stdout
        cmd2 = [sys.executable, str(ce.PIPE / "check_environment.py"), "--profile", "second-coder", "--only", "keys",
                "--offline", "--report", str(report)]
        p = subprocess.run(cmd2, capture_output=True, text=True, env=env, timeout=120)
        levels = {c["name"]: c["level"] for c in json.loads(report.read_text(encoding="utf-8"))["checks"]}
        assert p.returncode == 1 and levels.get("ANTHROPIC_API_KEY") == "FIX" and "OPENAI_API_KEY" not in levels, levels


def test_abstract_source_keys() -> None:
    assert ce.classify_plain_key("38tsycyd9qmfbvb4wp3xabcd")[0] == "OK"
    for bad in ("<key>", "dein-key", "short", " 38tsycyd9qmfbvb4wp3xabcd", '"38tsycyd9qmfbvb4wp3xabcd"', "..."):
        assert ce.classify_plain_key(bad)[0] == "FIX", bad
    with tempfile.TemporaryDirectory() as tmp:
        report = Path(tmp) / "r.json"
        secret = "SPRINGERSECRET1234567890"
        env = {k: v for k, v in os.environ.items() if k not in ("SPRINGER_API_KEY", "IEEE_API_KEY", "ELSEVIER_API_KEY",
                                                                   "ELSEVIER_INSTTOKEN", "WOS_API_KEY")}
        env.update({"SPRINGER_API_KEY": secret, "IEEE_API_KEY": "<key>", "WOS_API_KEY": "WOSSECRET1234567890",
                    "CTIPEDIA_RESULTS_ROOT": tmp, "CTIPEDIA_ENV_CHECK_IGNORE_REGISTRY": "1"})
        cmd = [sys.executable, str(ce.PIPE / "check_environment.py"), "--profile", "citation-chasing", "--only", "keys",
               "--offline", "--report", str(report)]
        p = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=120)
        text = report.read_text(encoding="utf-8")
        levels = {c["name"]: c["level"] for c in json.loads(text)["checks"]}
        assert levels.get("SPRINGER_API_KEY") == "OK" and levels.get("IEEE_API_KEY") == "FIX", levels
        assert levels.get("ELSEVIER_API_KEY") == "NOTE" and levels.get("WOS_API_KEY") == "NOTE", levels
        assert p.returncode == 1, p.stdout  # the placeholder IEEE key must be fixed first
        assert secret not in text and secret not in p.stdout and "WOSSECRET" not in text


def main() -> int:
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for t in tests:
        t()
        print(f"ok  {t.__name__}")
    print(f"check_environment selftest: {len(tests)} passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
