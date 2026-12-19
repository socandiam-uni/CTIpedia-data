#!/usr/bin/env python3
"""CTIpedia environment check: is this PC (and this PowerShell window) ready to run the pipeline?

requirements_*.txt can only list Python packages.  This script checks everything else
the runners need and that pip cannot install or verify:

  python    Python version; every package in the requirements file installed in a
            matching version; packages with native parts actually import.
  keys      OPENAI_API_KEY / ANTHROPIC_API_KEY: set in THIS window, plausible format
            (no quotes, spaces, placeholder, wrong provider), where they are stored
            (window only vs. user variable), and - unless --offline - accepted by the
            API, configured models available, Batch API readable.  These calls are
            free (no tokens).  Citation chasing: S2_API_KEY, OPENALEX_API_KEY, GROBID.
            Abstract sources (step 00b and citation chasing, all optional):
            SPRINGER_API_KEY, IEEE_API_KEY, ELSEVIER_API_KEY (+ Scopus entitlement of
            this network), ELSEVIER_INSTTOKEN, WOS_API_KEY (noted, not used).
            GROBID architecture (pipeline): CTIPEDIA_GROBID_STAGE_MODE, GROBID 0.9.1 at
            GROBID_URL, else Docker (runner starts the image) or the Colab handoff.
  mail      CTIPEDIA_MAILTO (Crossref/OpenAlex polite pool): valid address, no placeholder.
  ocr       Tesseract program on PATH (not just the pytesseract package), version,
            English language data, a real OCR of a generated test image; ocrmypdf
            program on PATH and a real OCR run on a generated image-only PDF with the
            same options as OCR_RETRY (Ghostscript is optional for OCRmyPDF 17).
  windows   PowerShell execution policy incl. Group Policy, pipeline scripts blocked
            as "downloaded from the internet", .xlsx/.md file associations.
  paths     CTIPEDIA_* input paths exist, L7_env.ps1 loaded, results folder writable,
            free disk space, leftover CTIPEDIA_STABILITY_REPLAY.

Profiles decide what is required:
  all               (default) everything the full workflow needs
  pipeline          OneClick runners: OpenAI key and OCR required, Anthropic optional
  second-coder      RUN_CLAUDE_SECOND_CODER.ps1: Anthropic key required
  citation-chasing  RUN_CITATION_CHASING_PILOT24.ps1: mail, S2/OpenAlex, GROBID

Exit code 0 = READY (warnings allowed), 1 = something must be fixed first.
The JSON report never contains key values or the mail address.

  python pipeline\\check_environment.py
  python pipeline\\check_environment.py --profile pipeline --offline
  python pipeline\\check_environment.py --only ocr
"""
from __future__ import annotations

import argparse
import ast
import contextlib
import datetime as _dt
import importlib
import io
import json
import os
import platform
import re
import shutil
import struct
import subprocess
import sys
import sysconfig
import tempfile
import threading
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

PIPE = Path(__file__).resolve().parent
REPO = PIPE.parent
IS_WINDOWS = os.name == "nt"

PROFILES = ("all", "pipeline", "second-coder", "citation-chasing")
SECTIONS = ("python", "keys", "mail", "ocr", "windows", "paths")
SECTIONS_BY_PROFILE = {
    "all": SECTIONS,
    "pipeline": SECTIONS,
    "second-coder": ("python", "keys", "windows", "paths"),
    "citation-chasing": ("python", "keys", "mail", "windows"),
}
REQUIREMENTS_BY_PROFILE = {
    "all": ("requirements_fulltext_indexed.txt", "requirements_citation_chasing.txt"),
    "pipeline": ("requirements_fulltext_indexed.txt",),
    "second-coder": ("requirements_fulltext_indexed.txt",),
    "citation-chasing": ("requirements_citation_chasing.txt",),
}
MIN_PYTHON = (3, 10)
OCR_LANG = "eng"  # slr_core / check_pdf_identity_gate OCR language
OCR_RETRY_ARGS = ["--skip-text", "--deskew", "--jobs", "1", "--use-threads"]  # phase2_apply_fulltext_rescue.py OCR_RETRY
MIN_FREE_GB = 5.0
OCR_TEST_LINES = ("CTIPEDIA OCR CHECK", "THREAT INTELLIGENCE REPORT")
OCR_TEST_WORDS = ("CTIPEDIA", "OCR", "CHECK", "THREAT", "INTELLIGENCE", "REPORT")
# distribution name (lower case) -> module whose import proves the package works
IMPORT_PROBES = {
    "pydantic": "pydantic", "openpyxl": "openpyxl", "pymupdf": "fitz", "pdfplumber": "pdfplumber",
    "scikit-learn": "sklearn", "openai": "openai", "anthropic": "anthropic", "tiktoken": "tiktoken",
    "bibtexparser": "bibtexparser", "pillow": "PIL.Image", "pytesseract": "pytesseract",
    "ocrmypdf": "ocrmypdf", "requests": "requests",
}  # sentence-transformers is not imported: it loads torch (slow) and only Colab needs it
PLACEHOLDER_MAIL_DOMAINS = re.compile(r"(^|\.)(example(\.(com|org|net))?|invalid|test|localhost|local)$", re.I)
PLACEHOLDER_KEY = re.compile(r"\.\.\.|<|>|your[_-]?(api[_-]?)?key|x{8,}|changeme|placeholder", re.I)

LEVELS = ("FIX", "WARN", "NOTE", "OK", "SKIP")


# =============================================================================
# result collection
# =============================================================================
class Report:
    def __init__(self, profile: str) -> None:
        self.profile = profile
        self.items: List[Dict[str, Any]] = []
        self.details: Dict[str, Any] = {}

    def add(self, section: str, name: str, level: str, message: str, fix: str = "",
            console_extra: str = "") -> None:
        """console_extra is printed but never written to the JSON report (e.g. a mail domain)."""
        assert level in LEVELS, level
        self.items.append({"section": section, "name": name, "level": level, "message": message,
                           "fix": fix, "_console_extra": console_extra})

    def need(self, required: bool) -> str:
        return "FIX" if required else "WARN"

    def count(self, level: str) -> int:
        return sum(1 for i in self.items if i["level"] == level)

    @property
    def status(self) -> str:
        return "FIX_FIRST" if self.count("FIX") else "READY"

    def to_json(self) -> Dict[str, Any]:
        return {
            "status": self.status, "profile": self.profile,
            "generated_at": _dt.datetime.now().astimezone().isoformat(timespec="seconds"),
            "counts": {lvl.lower(): self.count(lvl) for lvl in LEVELS},
            "checks": [{k: v for k, v in i.items() if not k.startswith("_")} for i in self.items],
            "details": self.details,
        }


def _run(cmd: List[str], timeout: float = 30.0) -> Tuple[int, str, str]:
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                           encoding="utf-8", errors="replace")
        return p.returncode, p.stdout or "", p.stderr or ""
    except FileNotFoundError as exc:
        return 127, "", str(exc)
    except subprocess.TimeoutExpired:
        return 124, "", f"timed out after {timeout:.0f} s"
    except OSError as exc:
        return 126, "", str(exc)


def _tail(text: str, lines: int = 4) -> str:
    rows = [r.strip() for r in (text or "").strip().splitlines() if r.strip()]
    return " | ".join(rows[-lines:])[:600]


def _with_timeout(fn: Callable[[], Any], seconds: float) -> Tuple[bool, Any]:
    box: Dict[str, Any] = {}

    def target() -> None:
        try:
            box["value"] = fn()
        except BaseException as exc:  # noqa: BLE001 - reported to the user
            box["error"] = exc

    t = threading.Thread(target=target, daemon=True)
    t.start()
    t.join(seconds)
    if t.is_alive():
        return False, TimeoutError(f"no answer within {seconds:.0f} s")
    if "error" in box:
        return False, box["error"]
    return True, box.get("value")


# =============================================================================
# Windows helpers (registry, PowerShell)
# =============================================================================
def registry_env(name: str) -> Dict[str, str]:
    """Persisted values of an environment variable: {'user': ..., 'machine': ...}.
    CTIPEDIA_ENV_CHECK_IGNORE_REGISTRY=1 (selftests only): the keys saved with setx on this computer are ignored, so a
    test sees exactly the environment it builds (host run 10.11.2026: a saved ELSEVIER_API_KEY changed the result)."""
    if not IS_WINDOWS or os.environ.get("CTIPEDIA_ENV_CHECK_IGNORE_REGISTRY") == "1":
        return {}
    import winreg  # type: ignore

    out: Dict[str, str] = {}
    for scope, root, sub in (
        ("user", winreg.HKEY_CURRENT_USER, r"Environment"),
        ("machine", winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"),
    ):
        try:
            with winreg.OpenKey(root, sub) as key:
                value, _ = winreg.QueryValueEx(key, name)
                if str(value).strip():
                    out[scope] = str(value)
        except OSError:
            pass
    return out


def _registry_default(root_name: str, sub: str, value_name: str = "") -> Optional[str]:
    if not IS_WINDOWS:
        return None
    import winreg  # type: ignore

    root = getattr(winreg, root_name)
    try:
        with winreg.OpenKey(root, sub) as key:
            value, _ = winreg.QueryValueEx(key, value_name)
            return str(value) if value else None
    except OSError:
        return None


def env_source_check(rep: Report, section: str, name: str, session_value: str, required: bool) -> str:
    """Where the variable lives.  Returns 'missing_here' if only persisted, else ''."""
    if not IS_WINDOWS:
        return ""
    persisted = registry_env(name)
    if not session_value and persisted:
        rep.add(section, f"{name} (window)", rep.need(required),
                f"{name} is saved as {'/'.join(sorted(persisted))} variable, but this window does not see it "
                "(setx only affects windows opened afterwards).",
                "Open a NEW PowerShell window and start again there.")
        return "missing_here"
    if session_value and not persisted:
        rep.add(section, f"{name} (stored)", "NOTE",
                f"{name} exists only in this window or your PowerShell profile. Launchers started by double-click "
                "(-NoProfile) will not see it.",
                f"Start launchers from this window, or store it once: setx {name} \"<value>\" and open a new window.")
    elif session_value and persisted:
        stored = persisted.get("user") or persisted.get("machine") or ""
        if stored.strip() != session_value.strip():
            rep.add(section, f"{name} (stored)", "WARN",
                    f"{name} in this window differs from the saved {'user' if 'user' in persisted else 'machine'} "
                    "variable (changed with setx after this window was opened?). This window uses its own value.",
                    "If the saved value is the right one, open a new PowerShell window.")
    return ""


def powershell_exe() -> Tuple[Optional[str], bool]:
    """(path, is PowerShell 7): pwsh first, like the .cmd launchers since 2026-10-26.

    Windows PowerShell 5.1 started from a pwsh window inherits pwsh's PSModulePath and cannot
    load Get-ExecutionPolicy (CouldNotAutoloadMatchingModule); pwsh also keeps its own policy.
    """
    for name, is_pwsh in (("pwsh", True), ("pwsh.exe", True), ("powershell", False), ("powershell.exe", False)):
        exe = shutil.which(name)
        if exe:
            return exe, is_pwsh
    return None, False


def powershell_policies() -> Optional[Dict[str, str]]:
    exe = powershell_exe()[0]
    if not exe:
        return None
    code, out, err = _run([exe, "-NoProfile", "-NonInteractive", "-Command",
                           "Get-ExecutionPolicy -List | ForEach-Object { $_.Scope.ToString() + '=' + $_.ExecutionPolicy.ToString() }; "
                           "'Effective=' + (Get-ExecutionPolicy).ToString()"], timeout=30)
    if code != 0:
        return {"_error": _tail(err or out)}
    pol: Dict[str, str] = {}
    for line in out.splitlines():
        if "=" in line:
            k, v = line.strip().split("=", 1)
            pol[k.strip()] = v.strip()
    return pol


def evaluate_execution_policy(pol: Dict[str, str], blocked_files: int) -> List[Tuple[str, str, str, str]]:
    """Pure decision logic (unit-tested): list of (name, level, message, fix)."""
    out: List[Tuple[str, str, str, str]] = []
    gpo_scope = next((s for s in ("MachinePolicy", "UserPolicy") if pol.get(s, "Undefined") != "Undefined"), None)
    gpo = pol.get(gpo_scope, "") if gpo_scope else ""
    effective = pol.get("Effective", "Undefined")
    if gpo in ("Restricted", "AllSigned"):
        out.append(("execution policy", "FIX", f"Group Policy ({gpo_scope}) enforces '{gpo}'. Unsigned scripts cannot run, not even through the "
                           ".cmd launchers: Group Policy overrides -ExecutionPolicy Bypass.",
                    "Ask IT to allow RemoteSigned for your account, or use a PC without this policy."))
        return out
    if effective in ("Restricted", "AllSigned", "Undefined"):
        out.append(("execution policy", "WARN", f"Execution policy in this window is '{effective}'. The .cmd launchers still work (they pass "
                            "-ExecutionPolicy Bypass), but .ps1 files cannot be started directly and "
                            "'. .\\results\\_setup\\L7_INPUT\\L7_env.ps1' fails.",
                    "This window only: Set-ExecutionPolicy -Scope Process Bypass -Force   "
                    "permanently: Set-ExecutionPolicy -Scope CurrentUser RemoteSigned"))
    elif effective in ("Bypass", "Unrestricted"):
        out.append(("execution policy", "OK", f"Execution policy '{effective}': scripts can run.", ""))
    else:  # RemoteSigned
        out.append(("execution policy", "OK", f"Execution policy '{effective}': local scripts can run.", ""))
    if blocked_files:
        level = "NOTE" if effective in ("Bypass", "Unrestricted") and not gpo else "FIX"
        out.append(("blocked scripts", level, f"{blocked_files} pipeline script(s) are marked as downloaded from the internet "
                           "(Zone.Identifier). Under RemoteSigned they are refused.",
                    "Get-ChildItem -Recurse .\\pipeline | Unblock-File"))
    return out


def zone_blocked_scripts() -> List[str]:
    if not IS_WINDOWS:
        return []
    blocked = []
    for p in sorted(list(PIPE.glob("*.ps1")) + list(PIPE.glob("*.cmd"))):
        try:
            with open(str(p) + ":Zone.Identifier", "r", encoding="utf-8", errors="replace") as f:
                m = re.search(r"ZoneId\s*=\s*(\d+)", f.read())
            if m and int(m.group(1)) >= 3:  # 3 = internet, 4 = restricted
                blocked.append(p.name)
        except OSError:
            continue
    return blocked


# =============================================================================
# python + requirements
# =============================================================================
def _packaging():
    try:
        from packaging.requirements import Requirement  # type: ignore
        from packaging.version import Version  # type: ignore
        return Requirement, Version
    except Exception:
        try:
            from pip._vendor.packaging.requirements import Requirement  # type: ignore
            from pip._vendor.packaging.version import Version  # type: ignore
            return Requirement, Version
        except Exception:
            return None, None


def parse_requirements(path: Path) -> List[str]:
    lines = []
    for raw in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw.split(" #", 1)[0].strip()
        if not line or line.startswith("#") or line.startswith("-"):
            continue
        lines.append(line)
    return lines


def check_requirement(spec: str) -> Tuple[str, str, Optional[str]]:
    """(state, text, installed_version); state in ok | missing | mismatch | unknown."""
    from importlib import metadata

    Requirement, Version = _packaging()
    if Requirement is None:
        name = re.split(r"[<>=!~ \[;]", spec, maxsplit=1)[0]
        try:
            return "unknown", f"{name} {metadata.version(name)} (version rule not checked)", metadata.version(name)
        except metadata.PackageNotFoundError:
            return "missing", f"{name} not installed", None
    req = Requirement(spec)
    try:
        installed = metadata.version(req.name)
    except metadata.PackageNotFoundError:
        return "missing", f"{req.name} not installed (needs {spec})", None
    if req.specifier and not req.specifier.contains(Version(installed), prereleases=True):
        return "mismatch", f"{req.name} {installed} installed, needs {spec}", installed
    return "ok", f"{req.name} {installed}", installed


def check_python(rep: Report, profile: str) -> None:
    sec = "python"
    bits = struct.calcsize("P") * 8
    ver = sys.version_info
    rep.details["python"] = {"version": platform.python_version(), "bits": bits, "executable": sys.executable,
                             "platform": platform.platform()}
    if ver[:2] < MIN_PYTHON:
        rep.add(sec, "python", "FIX", f"Python {platform.python_version()} is too old (needs {MIN_PYTHON[0]}.{MIN_PYTHON[1]}+).",
                "Install Python 3.12 from python.org (tick 'Add python.exe to PATH').")
    else:
        rep.add(sec, "python", "OK" if bits == 64 else "WARN",
                f"Python {platform.python_version()} ({bits}-bit)" + ("" if bits == 64 else ": 32-bit Python cannot install torch."),
                "" if bits == 64 else "Install the 64-bit Python from python.org.", console_extra=f"  {sys.executable}")

    versions: Dict[str, Any] = {}
    for fname in REQUIREMENTS_BY_PROFILE[profile]:
        path = PIPE / fname
        if not path.exists():
            rep.add(sec, fname, "FIX", f"{fname} not found next to this script.")
            continue
        bad, unknown = [], 0
        specs = parse_requirements(path)
        for spec in specs:
            state, text, installed = check_requirement(spec)
            versions[re.split(r"[<>=!~ \[;]", spec, maxsplit=1)[0]] = installed
            if state in ("missing", "mismatch"):
                bad.append(text)
            unknown += state == "unknown"
        if bad:
            optional = profile == "all" and fname == "requirements_citation_chasing.txt"  # separate, optional workflow
            rep.add(sec, fname, "WARN" if optional else "FIX",
                    f"{fname}: {len(bad)} of {len(specs)} not as required: " + "; ".join(bad)
                    + (" (only citation chasing needs them)" if optional else ""),
                    f"python -m pip install -r pipeline\\{fname}")
        else:
            rep.add(sec, fname, "OK", f"{fname}: all {len(specs)} packages installed"
                    + (" (versions not compared: 'packaging' missing)" if unknown else " in matching versions"))
    rep.details["packages"] = versions

    broken = []
    for dist, module in IMPORT_PROBES.items():
        if not any(k.lower() == dist for k, v in versions.items() if v):
            continue
        try:
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                importlib.import_module(module)  # silences e.g. PyMuPDF's 'fitz API is deprecated' notice
        except Exception as exc:  # noqa: BLE001
            broken.append(f"{module}: {type(exc).__name__}: {str(exc)[:160]}")
    if broken:
        rep.add(sec, "imports", "FIX", "installed but not importable: " + " | ".join(broken),
                "Reinstall the package: python -m pip install --force-reinstall <package>")
    elif versions:
        rep.add(sec, "imports", "OK", "packages with native parts import correctly (PyMuPDF, pdfplumber, Pillow, ...)")


def check_tiktoken(rep: Report, offline: bool) -> None:
    if offline:
        return
    try:
        import tiktoken  # type: ignore
    except Exception:
        return
    ok, val = _with_timeout(lambda: tiktoken.get_encoding("o200k_base").encode("CTIpedia"), 45)
    if ok:
        rep.add("python", "tiktoken", "OK", "tiktoken encoding o200k_base available (exact token estimates for batch splitting)")
    else:
        rep.add("python", "tiktoken", "WARN",
                f"tiktoken cannot load its encoding ({type(val).__name__}: {str(val)[:120]}). Batch splitting falls back to "
                "a characters-per-token estimate (more, smaller parts).",
                "Usually a network block of openaipublic.blob.core.windows.net; run once on an open network to fill the cache.")


# =============================================================================
# API keys
# =============================================================================
def classify_key(provider: str, value: str) -> Tuple[str, str, str]:
    """Pure format check (unit-tested). provider in openai|anthropic.  Returns (level, message, fix)."""
    if value != value.strip():
        return "FIX", "contains leading/trailing spaces or a line break", "Set it again without spaces."
    v = value
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
        return "FIX", "is wrapped in quotation marks (the quotes became part of the key)", "Set it again without the quotes inside the value."
    if PLACEHOLDER_KEY.search(v) or len(v) < 30:
        return "FIX", "looks like a placeholder or is too short", "Copy the full key from the provider console."
    if provider == "openai":
        if v.startswith("sk-ant-"):
            return "FIX", "is an Anthropic key, not an OpenAI key", "Put the sk-ant-... key into ANTHROPIC_API_KEY and the OpenAI key here."
        if v.startswith("sk-admin-"):
            return "FIX", "is an OpenAI admin key; it cannot call models or the Batch API", "Create a normal project key (sk-proj-...)."
        if not v.startswith("sk-"):
            return "FIX", "does not start with 'sk-'", "Copy the key from platform.openai.com > API keys."
        kind = "project key" if v.startswith("sk-proj-") else ("service-account key" if v.startswith("sk-svcacct-") else "user key")
        return "OK", f"set, format plausible ({kind})", ""
    if provider == "anthropic":
        if v.startswith("sk-ant-admin"):
            return "FIX", "is an Anthropic admin key; it cannot send messages or batches", "Create a normal API key (sk-ant-api...)."
        if not v.startswith("sk-ant-"):
            hint = " (looks like an OpenAI key)" if v.startswith("sk-") else ""
            return "FIX", f"does not start with 'sk-ant-'{hint}", "Copy the key from console.anthropic.com > API keys."
        return "OK", "set, format plausible", ""
    return "OK", "set", ""


def _connection_hint() -> str:
    proxy = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
    return f"Check network/VPN/firewall{' and the proxy ' + proxy if proxy else ''}; the run itself needs the same access."


def openai_online(key: str, models: List[str]) -> Tuple[str, str, str]:
    try:
        import openai  # type: ignore
    except Exception as exc:  # noqa: BLE001
        return "FIX", f"cannot test online: package openai not importable ({exc})", "python -m pip install -r pipeline\\requirements_fulltext_indexed.txt"
    client = openai.OpenAI(api_key=key, timeout=20.0, max_retries=1)
    missing: List[str] = []
    step = "models"
    try:
        for m in models:
            try:
                client.models.retrieve(m)
            except openai.NotFoundError:
                missing.append(f"{m} (404 unknown or not enabled)")
            except openai.PermissionDeniedError:
                missing.append(f"{m} (403 no permission)")
        step = "batch"
        client.batches.list(limit=1)
    except openai.AuthenticationError:
        return "FIX", "rejected by api.openai.com (401: invalid, revoked, or OPENAI_ORG_ID/OPENAI_PROJECT_ID do not match)", \
            "Create a new key at platform.openai.com > API keys and set it again."
    except openai.PermissionDeniedError:
        return "FIX", "accepted, but not allowed to use the Batch API (restricted key permissions)", \
            "Give the key 'All' permissions or at least Batch + Files write in the project's API key settings."
    except openai.RateLimitError:
        return "WARN", f"rate-limited during the {step} test (429); key itself looks valid", "Try again in a minute."
    except openai.APIConnectionError as exc:
        return "WARN", f"api.openai.com not reachable: {str(exc)[:120]}", _connection_hint()
    except openai.APIStatusError as exc:
        return "WARN", f"api.openai.com answered {exc.status_code} during the {step} test", "Try again later."
    if missing:
        return "FIX", f"accepted, but model(s) not available for this key/project: {', '.join(missing)}", \
            "Check the model names in the runner CONFIG block and the project's model access."
    return "OK", f"accepted by api.openai.com; models available: {', '.join(models) or '-'}; Batch API readable", ""


def anthropic_online(key: str, models: List[str]) -> Tuple[str, str, str]:
    try:
        import anthropic  # type: ignore
    except Exception as exc:  # noqa: BLE001
        return "FIX", f"cannot test online: package anthropic not importable ({exc})", "python -m pip install -r pipeline\\requirements_fulltext_indexed.txt"
    client = anthropic.Anthropic(api_key=key, timeout=20.0, max_retries=1)
    missing: List[str] = []
    step = "models"
    try:
        for m in models:
            try:
                client.models.retrieve(m)
            except anthropic.NotFoundError:
                missing.append(f"{m} (404 unknown or not enabled)")
            except anthropic.PermissionDeniedError:
                missing.append(f"{m} (403 no permission)")
        step = "batch"
        client.messages.batches.list(limit=1)
    except anthropic.AuthenticationError:
        return "FIX", "rejected by api.anthropic.com (401: invalid or revoked)", \
            "Create a new key at console.anthropic.com > API keys and set it again."
    except anthropic.PermissionDeniedError:
        return "FIX", "accepted, but not allowed to use Message Batches (403)", "Check the workspace permissions of the key."
    except anthropic.RateLimitError:
        return "WARN", f"rate-limited during the {step} test (429); key itself looks valid", "Try again in a minute."
    except anthropic.APIConnectionError as exc:
        return "WARN", f"api.anthropic.com not reachable: {str(exc)[:120]}", _connection_hint()
    except anthropic.APIStatusError as exc:
        return "WARN", f"api.anthropic.com answered {exc.status_code} during the {step} test", "Try again later."
    if missing:
        return "FIX", f"accepted, but model(s) not available: {', '.join(missing)}", "Check the model names in claude_second_coder.py."
    return "OK", f"accepted by api.anthropic.com; models available: {', '.join(models) or '-'}; Message Batches readable", ""


def runner_openai_models() -> List[str]:
    path = PIPE / "RUN_CTIpedia_30_ONECLICK_EX569.ps1"
    if not path.exists():
        return []
    # plain assignment ($MODEL_X = "gpt-...") or, since rc7, the default of an environment override
    # ($MODEL_X = if ($env:CTIPEDIA_MODEL_...) { ... } else { "gpt-..." })
    found = re.findall(r'^\$MODEL_[A-Z0-9_]+\s*=\s*(?:if\s*\(.*\)\s*\{.*\}\s*else\s*\{\s*)?"([^"]+)"', path.read_text(encoding="utf-8", errors="replace"), re.M)
    return sorted(set(found))


def second_coder_models() -> List[str]:
    path = PIPE / "claude_second_coder.py"
    if not path.exists():
        return []
    tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(getattr(t, "id", "") == "STAGE_DEFAULT_MODELS" for t in node.targets):
            try:
                return sorted(set(ast.literal_eval(node.value).values()))
            except Exception:
                return []
    return []


def check_llm_key(rep: Report, provider: str, name: str, required: bool, offline: bool, models: List[str]) -> None:
    sec = "keys"
    value = os.environ.get(name, "")
    if env_source_check(rep, sec, name, value, required) == "missing_here":
        return
    if not value:
        example = "sk-proj-..." if provider == "openai" else "sk-ant-..."
        what = "required" if required else "needed later for the Claude second coder"
        rep.add(sec, name, rep.need(required), f"{name} is not set in this window ({what}).",
                f"setx {name} \"{example}\"  then open a NEW PowerShell window")
        return
    level, msg, fix = classify_key(provider, value)
    if level != "OK":
        rep.add(sec, name, rep.need(required), f"{name} {msg}.", fix)
        return
    for extra in (("OPENAI_BASE_URL", "OPENAI_ORG_ID", "OPENAI_PROJECT_ID") if provider == "openai" else ("ANTHROPIC_BASE_URL",)):
        if os.environ.get(extra):
            rep.add(sec, extra, "NOTE", f"{extra} is set; the SDK uses it for every call.",
                    f"Remove it if you did not set it on purpose: Remove-Item Env:\\{extra}")
    if offline:
        rep.add(sec, name, "OK", f"{name} {msg} (online test skipped: --offline)")
        return
    fn = openai_online if provider == "openai" else anthropic_online
    level, online_msg, fix = fn(value, models)
    if level == "FIX" and not required:
        level = "WARN"
    rep.add(sec, name, level, f"{name} {msg}; {online_msg}", fix)


def check_citation_services(rep: Report, profile: str, offline: bool, grobid_url: str) -> None:
    sec = "keys"
    focus = profile == "citation-chasing"
    s2_name = "S2_API_KEY" if os.environ.get("S2_API_KEY") else ("SEMANTIC_SCHOLAR_API_KEY" if os.environ.get("SEMANTIC_SCHOLAR_API_KEY") else "S2_API_KEY")
    services = (
        (s2_name, "Semantic Scholar shared pool, slow retries",
         "https://api.semanticscholar.org/graph/v1/paper/DOI:10.1145/2994539.2994542?fields=title", "x-api-key"),
        ("OPENALEX_API_KEY", "OpenAlex forward citations limited to 100 per seed",
         "https://api.openalex.org/works?per-page=1&select=id", "api_key"),
    )
    for name, consequence, url, how in services:
        value = os.environ.get(name, "")
        env_source_check(rep, sec, name, value, False)
        if not value:
            rep.add(sec, name, "WARN" if focus else "NOTE", f"{name} not set: {consequence}.",
                    f"setx {name} \"<key>\"  then open a NEW PowerShell window")
            continue
        if value != value.strip() or (len(value) > 1 and value[0] == value[-1] and value[0] in "\"'"):
            rep.add(sec, name, "FIX", f"{name} contains spaces or quotation marks.", "Set it again without them.")
            continue
        if offline:
            rep.add(sec, name, "OK", f"{name} set (online test skipped: --offline)")
            continue
        req_url = url + (f"&api_key={value}" if how == "api_key" else "")
        req = urllib.request.Request(req_url, headers={**{"User-Agent": "CTIpedia-environment-check"}, **({how: value} if how != "api_key" else {})})
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                code = resp.status
        except urllib.error.HTTPError as exc:
            code = exc.code
        except Exception as exc:  # noqa: BLE001
            rep.add(sec, name, "WARN", f"{name}: service not reachable ({type(exc).__name__}).", _connection_hint())
            continue
        if code == 200:
            rep.add(sec, name, "OK", f"{name} set and accepted")
        elif code in (401, 403):
            rep.add(sec, name, "FIX", f"{name} rejected ({code}).", "Request a new key and set it again.")
        elif code == 429:
            rep.add(sec, name, "WARN", f"{name}: rate-limited (429) during the test.", "Try again in a minute.")
        else:
            rep.add(sec, name, "WARN", f"{name}: service answered {code}.", "Try again later.")
    if offline or profile == "pipeline":  # the pipeline profile checks GROBID in check_grobid_architecture
        return
    try:
        with urllib.request.urlopen(grobid_url.rstrip("/") + "/api/isalive", timeout=4) as resp:
            alive = resp.status == 200 and "true" in resp.read().decode("utf-8", "replace").lower()
    except Exception:  # noqa: BLE001
        alive = False
    if alive:
        rep.add(sec, "GROBID", "OK", f"GROBID answers at {grobid_url}")
    else:
        rep.add(sec, "GROBID", "WARN" if focus else "NOTE",
                f"GROBID not reachable at {grobid_url} (needed only for citation chasing).",
                "RUN_CITATION_CHASING_PILOT24 starts it with Docker; otherwise start Docker Desktop first.")


GROBID_STAGE_MODES = ("auto", "service", "colab", "off")


def _grobid_probe(grobid_url: str) -> Tuple[bool, str]:
    """(alive, reported version) of the GROBID server at grobid_url."""
    base = grobid_url.rstrip("/")
    try:
        with urllib.request.urlopen(base + "/api/isalive", timeout=4) as resp:
            alive = resp.status == 200 and "true" in resp.read().decode("utf-8", "replace").lower()
    except Exception:  # noqa: BLE001
        return False, ""
    version = ""
    try:
        with urllib.request.urlopen(base + "/api/version", timeout=6) as resp:
            text = resp.read().decode("utf-8", "replace").strip()
        try:
            data = json.loads(text)
            version = str(data.get("version") or text) if isinstance(data, dict) else text
        except ValueError:
            version = text
    except Exception:  # noqa: BLE001
        pass
    return alive, version.strip()


def check_grobid_architecture(rep: Report, offline: bool, grobid_url: str) -> None:
    """GROBID architecture: where the OneClick runner gets the TEI from (local service, Docker or Colab)."""
    sec = "keys"
    name = "GROBID (pipeline)"
    try:
        from grobid_core import GROBID_DOCKER_IMAGE, GROBID_EXPECTED_VERSION, version_matches  # noqa: PLC0415
    except Exception as exc:  # noqa: BLE001
        rep.add(sec, name, "FIX", f"grobid_core.py cannot be imported ({type(exc).__name__}).", "Use a complete checkout of the GROBID branch.")
        return
    mode = (os.environ.get("CTIPEDIA_GROBID_STAGE_MODE") or "auto").strip().lower()
    if mode not in GROBID_STAGE_MODES:
        rep.add(sec, name, "FIX", f"CTIPEDIA_GROBID_STAGE_MODE={mode!r} is not one of auto, service, colab, off.",
                "$env:CTIPEDIA_GROBID_STAGE_MODE = 'auto'  (or remove the variable)")
        return
    if mode == "off":
        rep.add(sec, name, "NOTE", "CTIPEDIA_GROBID_STAGE_MODE=off: classic extractor only (architecture of main); "
                "the run folder gets the suffix _grobid_off.")
        return
    if offline:
        rep.add(sec, name, "NOTE", f"GROBID test skipped (--offline); mode {mode}.")
        return
    alive, version = _grobid_probe(grobid_url)
    if alive and version_matches(version, GROBID_EXPECTED_VERSION):
        rep.add(sec, name, "OK", f"GROBID {version} answers at {grobid_url} (mode {mode})")
        return
    if alive:
        rep.add(sec, name, "FIX", f"GROBID at {grobid_url} reports version {version or 'unknown'}; the pipeline needs {GROBID_EXPECTED_VERSION}.",
                f"Stop that GROBID (docker ps / docker stop <container>) so that the runner can start {GROBID_DOCKER_IMAGE}, or set GROBID_URL.")
        return
    code, _, _ = _run(["docker", "info"], timeout=25) if shutil.which("docker") else (1, "", "")
    if mode == "colab":
        rep.add(sec, name, "NOTE", "GROBID runs in Colab (notebooks/CTIpedia_GROBID_Colab.ipynb); the runner pauses for the handoff.")
    elif code == 0:
        rep.add(sec, name, "NOTE", f"GROBID is not running; the runner starts {GROBID_DOCKER_IMAGE} with Docker (first start downloads about 500 MB).")
    elif mode == "service":
        rep.add(sec, name, "FIX", f"GROBID not reachable at {grobid_url} and Docker is not available (CTIPEDIA_GROBID_STAGE_MODE=service).",
                "Start Docker Desktop, or use $env:CTIPEDIA_GROBID_STAGE_MODE = 'colab'.")
    else:
        rep.add(sec, name, "NOTE", "No local GROBID and no Docker: the runner prepares a Colab handoff "
                "(notebooks/CTIpedia_GROBID_Colab.ipynb) and pauses until GROBID_RETURN.zip is back.")


# =============================================================================
# abstract sources (Springer Nature, IEEE Xplore, Elsevier/Scopus)
# =============================================================================
ABSTRACT_SOURCE_KEYS = (
    ("SPRINGER_API_KEY", "Springer Nature abstracts"),
    ("IEEE_API_KEY", "IEEE Xplore abstracts"),
    ("ELSEVIER_API_KEY", "Elsevier (ScienceDirect) and Scopus abstracts"),
)
_PLACEHOLDER_KEY = re.compile(r"^(?:<.*>|\.{3,}|x{6,}|your[-_ ]?key|dein[-_ ]?key|key|api[-_ ]?key|changeme)$", re.I)


def classify_plain_key(value: str) -> Tuple[str, str]:
    """Pure check (unit-tested) for keys without a known prefix: (level, message)."""
    if value != value.strip():
        return "FIX", "contains spaces or a line break"
    if len(value) > 1 and value[0] == value[-1] and value[0] in "\"'":
        return "FIX", "is wrapped in quotation marks"
    if _PLACEHOLDER_KEY.match(value) or len(value) < 12:
        return "FIX", "looks like a placeholder, not a key"
    if re.search(r"\s", value):
        return "FIX", "contains spaces"
    return "OK", "set"


def _http_status(url: str, headers: Optional[Dict[str, str]] = None, timeout: int = 20) -> Tuple[Optional[int], str]:
    req = urllib.request.Request(url, headers={"User-Agent": "CTIpedia-environment-check", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read(400).decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        try:
            body = exc.read(400).decode("utf-8", "replace")
        except Exception:  # noqa: BLE001
            body = ""
        return exc.code, body
    except Exception as exc:  # noqa: BLE001
        return None, type(exc).__name__


def check_abstract_sources(rep: Report, profile: str, offline: bool) -> None:
    """Optional publisher keys for filling missing abstracts. A missing key is only a note."""
    sec = "keys"
    test_doi_springer, test_doi_ieee, test_doi_elsevier = "10.1007/978-3-319-73951-9_1", "10.1109/MITP.2015.93", "10.1016/j.cose.2017.09.001"
    token = os.environ.get("ELSEVIER_INSTTOKEN", "")
    for name, purpose in ABSTRACT_SOURCE_KEYS:
        value = os.environ.get(name, "")
        if env_source_check(rep, sec, name, value, False) == "missing_here":
            continue
        if not value:
            rep.add(sec, name, "NOTE", f"{name} not set: {purpose} are not fetched (the other sources are still used).",
                    f"setx {name} \"<key>\"  then open a NEW PowerShell window")
            continue
        level, msg = classify_plain_key(value)
        if level == "FIX":
            rep.add(sec, name, "FIX", f"{name} {msg}.", f"Set it again: setx {name} \"<key>\" (or remove the variable).")
            continue
        if offline:
            rep.add(sec, name, "OK", f"{name} set (online test skipped: --offline)")
            continue
        if name == "SPRINGER_API_KEY":
            url = ("https://api.springernature.com/meta/v2/json?p=1&q="
                   + urllib.parse.quote(f'doi:"{test_doi_springer}"') + "&api_key=" + urllib.parse.quote(value))
            code, body = _http_status(url)
            headers = None
        elif name == "IEEE_API_KEY":
            url = ("https://ieeexploreapi.ieee.org/api/v1/search/articles?format=json&max_records=1&doi="
                   + urllib.parse.quote(test_doi_ieee) + "&apikey=" + urllib.parse.quote(value))
            code, body = _http_status(url)
        else:
            headers = {"X-ELS-APIKey": value, "Accept": "application/json", **({"X-ELS-Insttoken": token} if token else {})}
            code, body = _http_status("https://api.elsevier.com/content/article/doi/" + test_doi_elsevier + "?view=META_ABS", headers)
        if code is None:
            rep.add(sec, name, "WARN", f"{name}: service not reachable ({body}).", _connection_hint())
            continue
        if code == 200:
            extra = " (1 of the 200 daily IEEE calls used)" if name == "IEEE_API_KEY" else ""
            rep.add(sec, name, "OK", f"{name} set and accepted{extra}")
        elif code == 403 and name == "IEEE_API_KEY" and re.search(r"limit|over", body, re.I):
            rep.add(sec, name, "WARN", f"{name}: daily call limit reached.", "IEEE abstracts continue tomorrow (cached answers are kept).")
        elif code in (401, 403):
            rep.add(sec, name, "FIX", f"{name} rejected ({code}).", "Check the key in the provider's portal and set it again.")
        elif code == 429:
            rep.add(sec, name, "WARN", f"{name}: rate-limited (429) during the test.", "Try again in a minute.")
        else:
            rep.add(sec, name, "WARN", f"{name}: service answered {code}.", "Try again later.")
        if name == "ELSEVIER_API_KEY" and code == 200:
            q = urllib.parse.quote(f"DOI({test_doi_elsevier})")
            scode, _ = _http_status("https://api.elsevier.com/content/search/scopus?count=1&view=COMPLETE&field=dc:description&query=" + q,
                                    {"X-ELS-APIKey": value, "Accept": "application/json", **({"X-ELS-Insttoken": token} if token else {})})
            if scode == 200:
                rep.add(sec, "Scopus", "OK", "Scopus abstracts available from this network" + (" (InstToken)" if token else ""))
            elif scode in (401, 403):
                rep.add(sec, "Scopus", "NOTE", "Scopus abstracts are not available from this network; Elsevier journal "
                        "abstracts still are.", "Run from the university network or VPN, or ask the library for an InstToken "
                        "(ELSEVIER_INSTTOKEN).")
            else:
                rep.add(sec, "Scopus", "NOTE", f"Scopus test answered {scode}.", "Try again later.")
    if token:
        level, msg = classify_plain_key(token)
        rep.add(sec, "ELSEVIER_INSTTOKEN", "OK" if level == "OK" else "FIX", f"ELSEVIER_INSTTOKEN {msg}" +
                (" (sent with every Elsevier request)" if level == "OK" else "."),
                "" if level == "OK" else "Set it again without spaces or quotation marks.")
    if os.environ.get("WOS_API_KEY"):
        rep.add(sec, "WOS_API_KEY", "NOTE", "WOS_API_KEY set; not used by the pipeline (Web of Science is not an abstract "
                "or citation source here).")


# =============================================================================
# mail
# =============================================================================
def classify_mail(value: str) -> Tuple[str, str]:
    """Pure check (unit-tested): (level, message)."""
    v = value
    if v != v.strip():
        return "FIX", "contains spaces or a line break"
    if len(v) > 1 and v[0] == v[-1] and v[0] in "\"'":
        return "FIX", "is wrapped in quotation marks"
    m = re.fullmatch(r"[A-Za-z0-9._%+\-]+@([A-Za-z0-9\-]+(\.[A-Za-z0-9\-]+)*\.[A-Za-z]{2,})", v)
    if not m:
        return "FIX", "is not a valid e-mail address"
    domain = m.group(1)
    if PLACEHOLDER_MAIL_DOMAINS.search(domain) or domain.lower().endswith(".example"):
        return "FIX", "is still the example placeholder"
    return "OK", "set, valid address"


def check_mail(rep: Report, profile: str) -> None:
    sec = "mail"
    name = "CTIPEDIA_MAILTO"
    value = os.environ.get(name, "")
    if env_source_check(rep, sec, name, value, False) == "missing_here":
        return
    if not value:
        rep.add(sec, name, "WARN" if profile in ("all", "citation-chasing") else "NOTE",
                f"{name} not set: Crossref/OpenAlex requests do not use the polite pool (slower, more 429s) in citation chasing, "
                "and the snowball full-text step cannot ask Unpaywall.",
                f"setx {name} \"<your university address>\"  then open a NEW PowerShell window")
        return
    level, msg = classify_mail(value)
    if level == "FIX" and profile not in ("all", "citation-chasing"):
        level = "WARN"  # the OneClick runners do not send the address anywhere
    domain = value.rsplit("@", 1)[-1] if "@" in value else ""
    rep.add(sec, name, level, f"{name} {msg}.", "" if level == "OK" else f"setx {name} \"<your real address>\"",
            console_extra=f"  (...@{domain})" if level == "OK" and domain else "")


# =============================================================================
# OCR
# =============================================================================
def _font(size: int):
    from PIL import ImageFont  # type: ignore

    try:
        return ImageFont.load_default(size=size), 1  # Pillow >= 10.1 with FreeType
    except TypeError:
        pass
    except Exception:
        pass
    for name in ("arial.ttf", "Arial.ttf", "DejaVuSans.ttf", "LiberationSans-Regular.ttf"):
        try:
            return ImageFont.truetype(name, size), 1
        except Exception:
            continue
    return ImageFont.load_default(), 6  # tiny bitmap font, scaled up afterwards


def make_test_image():
    from PIL import Image, ImageDraw  # type: ignore

    font, scale = _font(64)
    w, h = (1800, 420) if scale == 1 else (300, 70)
    img = Image.new("L", (w, h), 255)
    draw = ImageDraw.Draw(img)
    y = 60 if scale == 1 else 10
    for line in OCR_TEST_LINES:
        draw.text((60 if scale == 1 else 10, y), line, fill=0, font=font)
        y += 150 if scale == 1 else 25
    if scale != 1:
        img = img.resize((w * scale, h * scale), Image.NEAREST)
    return img


def ocr_words_found(text: str) -> List[str]:
    tokens = set(re.sub(r"[^A-Z0-9]+", " ", (text or "").upper()).split())
    return [w for w in OCR_TEST_WORDS if w in tokens]


def windows_program_candidates(patterns: List[str]) -> List[str]:
    if not IS_WINDOWS:
        return []
    import glob

    roots = [os.environ.get("ProgramFiles", r"C:\Program Files"), os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"),
             os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs")]
    hits: List[str] = []
    for root in roots:
        for pat in patterns:
            hits.extend(sorted(glob.glob(os.path.join(root, pat)), reverse=True))
    return hits


def _path_fix(folder: str) -> str:
    return ("Add the folder to PATH (once), then open a NEW window:  "
            "$p=[Environment]::GetEnvironmentVariable('Path','User'); "
            f"[Environment]::SetEnvironmentVariable('Path', \"$p;{folder}\", 'User')")


def check_ocr(rep: Report, profile: str, smoke: bool) -> None:
    sec = "ocr"
    required = profile in ("all", "pipeline")
    need = rep.need(required)
    info: Dict[str, Any] = {}
    rep.details["ocr"] = info

    # --- Tesseract program (pytesseract only wraps it) ---------------------------------------
    tess = shutil.which("tesseract")
    info["tesseract_path"] = tess
    if not tess:
        found = windows_program_candidates([r"Tesseract-OCR\tesseract.exe"])
        if found:
            rep.add(sec, "tesseract", need, f"Tesseract is installed ({found[0]}) but not on PATH; pytesseract and "
                    "ocrmypdf cannot find it.", _path_fix(str(Path(found[0]).parent)))
        else:
            rep.add(sec, "tesseract", need, "Tesseract program not found. The Python package pytesseract is only a "
                    "wrapper and does not contain OCR.",
                    "Install 'Tesseract OCR for Windows' (UB Mannheim build, github.com/UB-Mannheim/tesseract/wiki) "
                    "with English language data, then open a NEW window.")
        tess_ok = False
    else:
        code, out, err = _run([tess, "--version"], timeout=30)
        first = (out or err).strip().splitlines()[0] if (out or err).strip() else ""
        m = re.search(r"(\d+)\.(\d+)", first)
        info["tesseract_version"] = first
        if code != 0 or not m:
            rep.add(sec, "tesseract", need, f"'tesseract --version' failed: {_tail(err or out)}",
                    "Reinstall Tesseract OCR.")
            tess_ok = False
        elif int(m.group(1)) < 4:
            rep.add(sec, "tesseract", need, f"{first} is too old (OCRmyPDF needs 4.1+).", "Install a current Tesseract 5.")
            tess_ok = False
        else:
            rep.add(sec, "tesseract", "OK", f"{first} on PATH", console_extra=f"  {tess}")
            tess_ok = True
    if tess_ok:
        code, out, err = _run([tess, "--list-langs"], timeout=30)
        langs = [ln.strip() for ln in (out + "\n" + err).splitlines()[1:] if ln.strip() and " " not in ln.strip()]
        info["tesseract_languages"] = langs
        if OCR_LANG not in langs:
            prefix = os.environ.get("TESSDATA_PREFIX")
            rep.add(sec, "tesseract languages", need,
                    f"English language data '{OCR_LANG}' missing (found: {', '.join(langs) or 'none'})"
                    + (f"; TESSDATA_PREFIX={prefix} may point to the wrong folder" if prefix else "") + ".",
                    "Re-run the Tesseract installer and tick English, or put eng.traineddata into the tessdata folder.")
            tess_ok = False
        else:
            rep.add(sec, "tesseract languages", "OK", f"language data: {', '.join(langs)}")

    # --- real OCR through pytesseract (the call slr_core makes) --------------------------------
    img = None
    if smoke and tess_ok:
        try:
            import pytesseract  # type: ignore

            img = make_test_image()
            text = pytesseract.image_to_string(img, lang=OCR_LANG, config="--psm 3")
            hits = ocr_words_found(text)
            info["pytesseract_smoke_words"] = hits
            if len(hits) >= len(OCR_TEST_WORDS) - 1:
                rep.add(sec, "pytesseract OCR test", "OK", f"test image recognised ({len(hits)}/{len(OCR_TEST_WORDS)} words)")
            else:
                rep.add(sec, "pytesseract OCR test", need,
                        f"test image not recognised ({len(hits)}/{len(OCR_TEST_WORDS)} words; got: {text.strip()[:80]!r})",
                        "Reinstall Tesseract with English language data.")
        except Exception as exc:  # noqa: BLE001
            rep.add(sec, "pytesseract OCR test", need, f"OCR test failed: {type(exc).__name__}: {str(exc)[:200]}",
                    "python -m pip install pytesseract Pillow; check Tesseract on PATH.")
    elif not smoke:
        rep.add(sec, "pytesseract OCR test", "SKIP", "skipped (--no-ocr-smoke)")

    # --- ocrmypdf program (OCR_RETRY calls it via shutil.which) --------------------------------
    ocrmypdf = shutil.which("ocrmypdf")
    info["ocrmypdf_path"] = ocrmypdf
    gs = next((p for p in (shutil.which(n) for n in ("gswin64c", "gswin32c", "gs")) if p), None)
    info["ghostscript_path"] = gs
    if gs:
        code, out, err = _run([gs, "--version"], timeout=20)
        info["ghostscript_version"] = (out or err).strip()[:40]
    if not ocrmypdf:
        scheme_user = "nt_user" if IS_WINDOWS else "posix_user"
        script_dirs = [sysconfig.get_path("scripts") or ""]
        try:
            script_dirs.append(sysconfig.get_path("scripts", scheme_user) or "")  # pip install --user
        except KeyError:
            pass
        exe_name = "ocrmypdf.exe" if IS_WINDOWS else "ocrmypdf"
        scripts = next((d for d in script_dirs if d and (Path(d) / exe_name).exists()), "")
        if scripts:
            rep.add(sec, "ocrmypdf", need, f"ocrmypdf is installed in {scripts}, but that folder is not on PATH; "
                    "OCR_RETRY cannot start it.", _path_fix(scripts))
        else:
            rep.add(sec, "ocrmypdf", need, "ocrmypdf program not found (needed for the OCR_RETRY rescue action).",
                    "python -m pip install -r pipeline\\requirements_fulltext_indexed.txt")
        return
    code, out, err = _run([ocrmypdf, "--version"], timeout=60)
    info["ocrmypdf_version"] = (out or err).strip()[:40]
    rep.add(sec, "ocrmypdf", "OK" if code == 0 else need,
            f"ocrmypdf {(out or err).strip()[:20]} on PATH" if code == 0 else f"'ocrmypdf --version' failed: {_tail(err or out)}",
            console_extra=f"  {ocrmypdf}" if code == 0 else "")
    if not smoke:
        rep.add(sec, "ocrmypdf OCR test", "SKIP", "skipped (--no-ocr-smoke)")
        return
    if not tess_ok:
        rep.add(sec, "ocrmypdf OCR test", "SKIP", "skipped: Tesseract is not usable (see above)")
        return
    try:
        import fitz  # type: ignore

        img = img or make_test_image()
        with tempfile.TemporaryDirectory(prefix="ctipedia_ocr_check_") as tmp:
            src, dst = Path(tmp) / "scan_only.pdf", Path(tmp) / "scan_ocr.pdf"
            img.convert("RGB").save(src, "PDF", resolution=200.0)
            code, out, err = _run([sys.executable, "-m", "ocrmypdf", *OCR_RETRY_ARGS, str(src), str(dst)], timeout=240)
            text = ""
            if code == 0 and dst.exists():
                with fitz.open(str(dst)) as doc:
                    text = "".join(page.get_text() for page in doc)
        hits = ocr_words_found(text)
        info["ocrmypdf_smoke_words"] = hits
        if code == 0 and len(hits) >= len(OCR_TEST_WORDS) - 1:
            rep.add(sec, "ocrmypdf OCR test", "OK",
                    f"image-only PDF got a text layer ({len(hits)}/{len(OCR_TEST_WORDS)} words, options {' '.join(OCR_RETRY_ARGS)}); "
                    + (f"Ghostscript {info.get('ghostscript_version', '')}" if gs else
                       "Ghostscript not installed, which OCRmyPDF 17 does not need (it then writes a normal PDF instead of PDF/A)"))
        else:
            detail = _tail(err or out)
            gs_hint = "ghostscript" in detail.lower() or "gswin" in detail.lower()
            fix = ("Install Ghostscript (64-bit, ghostscript.com/releases), make sure gswin64c.exe is on PATH, open a NEW window."
                   if gs_hint else "Run the command from the message by hand to see the full error.")
            if gs_hint and not gs:
                found = windows_program_candidates([r"gs\gs*\bin\gswin64c.exe"])
                if found:
                    fix = f"Ghostscript is installed ({found[0]}) but not on PATH. " + _path_fix(str(Path(found[0]).parent))
            rep.add(sec, "ocrmypdf OCR test", need,
                    f"ocrmypdf {' '.join(OCR_RETRY_ARGS)} failed (exit {code}): {detail or 'no text layer produced'}", fix)
    except Exception as exc:  # noqa: BLE001
        rep.add(sec, "ocrmypdf OCR test", need, f"OCR test could not run: {type(exc).__name__}: {str(exc)[:200]}")


# =============================================================================
# Windows settings
# =============================================================================
def check_windows(rep: Report, profile: str) -> None:
    sec = "windows"
    if not IS_WINDOWS:
        rep.add(sec, "windows", "SKIP", "not Windows: execution policy and file associations not checked")
        return
    exe, is_pwsh = powershell_exe()
    if is_pwsh:
        rep.add(sec, "PowerShell 7", "OK", f"pwsh found; the .cmd launchers use it  {exe}")
    elif exe:
        rep.add(sec, "PowerShell 7", "WARN", "PowerShell 7 (pwsh) not found: the .cmd launchers fall back to Windows "
                "PowerShell 5.1, which is not tested for this pipeline.",
                "winget install --id Microsoft.PowerShell --source winget  then open a NEW window and start with pwsh")
    pol = powershell_policies()
    blocked = zone_blocked_scripts()
    if pol is None:
        rep.add(sec, "execution policy", "WARN", "Neither pwsh nor powershell.exe found on PATH; the .cmd launchers need one of them.",
                "Install PowerShell 7 (winget install --id Microsoft.PowerShell --source winget).")
    elif "_error" in pol:
        rep.add(sec, "execution policy", "WARN", f"could not read the execution policy: {pol['_error']}")
    else:
        rep.details["execution_policy"] = pol
        for name, level, msg, fix in evaluate_execution_policy(pol, len(blocked)):
            rep.add(sec, name, level, msg, fix)
    if profile in ("all", "pipeline"):
        xlsx = _registry_default("HKEY_CLASSES_ROOT", ".xlsx") or _registry_default(
            "HKEY_CURRENT_USER", r"Software\Microsoft\Windows\CurrentVersion\Explorer\FileExts\.xlsx\UserChoice", "ProgId")
        rep.add(sec, ".xlsx", "OK" if xlsx else "WARN",
                f".xlsx opens with {xlsx}" if xlsx else "No program is registered for .xlsx: review workbooks will not open automatically.",
                "" if xlsx else "Install Excel or LibreOffice Calc.")
        md = _registry_default("HKEY_CLASSES_ROOT", ".md") or _registry_default(
            "HKEY_CURRENT_USER", r"Software\Microsoft\Windows\CurrentVersion\Explorer\FileExts\.md\UserChoice", "ProgId")
        if not md:
            rep.add(sec, ".md", "NOTE", "No program is registered for .md: the *_GUIDE.md next to each review workbook will not "
                    "open automatically (the runner only warns).", "Right-click a .md file > Open with > Notepad > Always.")


# =============================================================================
# paths and run settings
# =============================================================================
def check_paths(rep: Report, profile: str) -> None:
    sec = "paths"
    results = Path(os.environ.get("CTIPEDIA_RESULTS_ROOT") or (REPO / "results"))
    try:
        results.mkdir(parents=True, exist_ok=True)
        probe = results / ".ctipedia_write_test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        free_gb = shutil.disk_usage(results).free / 1024 ** 3
        rep.details["free_disk_gb"] = round(free_gb, 1)
        rep.add(sec, "results", "OK" if free_gb >= MIN_FREE_GB else "WARN",
                f"results folder writable, {free_gb:.1f} GB free" + ("" if free_gb >= MIN_FREE_GB else f" (less than {MIN_FREE_GB:.0f} GB)"),
                "" if free_gb >= MIN_FREE_GB else "Free disk space or set CTIPEDIA_RESULTS_ROOT to another drive.",
                console_extra=f"  {results}")
    except OSError as exc:
        rep.add(sec, "results", "FIX", f"results folder not writable: {exc}",
                "Set CTIPEDIA_RESULTS_ROOT to a writable folder (not a read-only or synced-offline location).")
    if profile not in ("all", "pipeline"):
        return

    l7_env = results / "_setup" / "L7_INPUT" / "L7_env.ps1"
    path_vars = ("CTIPEDIA_IDS_FILE", "CTIPEDIA_LEGACY_MASTER", "CTIPEDIA_MANUAL_PDF_MAP", "CTIPEDIA_TODO_XLSX")
    if l7_env.exists() and not any(os.environ.get(v) for v in path_vars):
        rep.add(sec, "L7_env.ps1", "WARN", "L7_env.ps1 exists, but its variables are not set in this window: the runner would "
                "use the old 30-record defaults instead of the L7 pilot.",
                "Set-ExecutionPolicy -Scope Process Bypass -Force; . .\\results\\_setup\\L7_INPUT\\L7_env.ps1")
    for var in path_vars:
        val = os.environ.get(var)
        if val and not Path(val).is_file():
            rep.add(sec, var, "FIX", f"{var} points to a file that does not exist: {val}",
                    "Fix the path, or rebuild the inputs (build_l7_pilot_inputs.py) and load L7_env.ps1 again.")
        elif val and var == "CTIPEDIA_IDS_FILE":
            n = sum(1 for ln in Path(val).read_text(encoding="utf-8-sig", errors="replace").splitlines() if ln.strip())
            rep.add(sec, var, "OK" if n else "FIX", f"{var}: {n} record IDs" if n else f"{var} is empty: {val}")
        elif val:
            rep.add(sec, var, "OK", f"{var} exists", console_extra=f"  {val}")
    pdf_var = os.environ.get("CTIPEDIA_PDF_DIR")
    pdf_dir = Path(pdf_var) if pdf_var else REPO / "data" / "pdfs"
    if pdf_dir.is_dir():
        n = sum(1 for _ in pdf_dir.glob("*.pdf"))
        rep.add(sec, "PDF folder", "OK" if n else "WARN", f"PDF folder has {n} PDF files" + ("" if pdf_var else " (default data/pdfs)"),
                "" if n else "Check CTIPEDIA_PDF_DIR.", console_extra=f"  {pdf_dir}")
    else:
        rep.add(sec, "PDF folder", "FIX" if pdf_var else "WARN",
                f"PDF folder not found: {pdf_dir}" + ("" if pdf_var else " (default; CTIPEDIA_PDF_DIR not set)"),
                "Set CTIPEDIA_PDF_DIR to the folder with the NNNNN.pdf files (L7_env.ps1 does this).")
    if os.environ.get("CTIPEDIA_STABILITY_REPLAY") == "1":
        rep.add(sec, "CTIPEDIA_STABILITY_REPLAY", "WARN",
                "CTIPEDIA_STABILITY_REPLAY=1 is set: review gates are auto-accepted as L2_STABILITY_AUTO. Only for the L2 diagnostic.",
                "Remove-Item Env:\\CTIPEDIA_STABILITY_REPLAY")
    run_name = os.environ.get("CTIPEDIA_RUN_NAME")
    rep.add(sec, "run name", "NOTE", f"run name: {run_name}" if run_name else "CTIPEDIA_RUN_NAME not set: the runner uses its default run name")


# =============================================================================
# main
# =============================================================================
def run_checks(args: argparse.Namespace) -> Report:
    rep = Report(args.profile)
    sections = [s for s in SECTIONS_BY_PROFILE[args.profile] if not args.only or s in args.only]
    if "python" in sections:
        check_python(rep, args.profile)
        if args.profile in ("all", "pipeline"):
            check_tiktoken(rep, args.offline)
    if "keys" in sections:
        if args.profile in ("all", "pipeline"):
            check_llm_key(rep, "openai", "OPENAI_API_KEY", True, args.offline, args.openai_model or runner_openai_models())
        if args.profile in ("all", "pipeline", "second-coder"):
            check_llm_key(rep, "anthropic", "ANTHROPIC_API_KEY", args.profile != "pipeline", args.offline,
                          args.anthropic_model or second_coder_models())
        if any(i["level"] == "OK" and i["name"] in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY") and "accepted" in i["message"] for i in rep.items):
            rep.add("keys", "credit", "NOTE", "Credit balance cannot be tested without a paid call; a missing balance shows up "
                    "at the first batch submission.")
        # rc4: the one-click run snowballs (16s), so its profile reports the citation indexes as well
        if args.profile in ("all", "pipeline", "citation-chasing"):
            check_citation_services(rep, args.profile, args.offline, args.grobid_url)
        if args.profile in ("all", "pipeline", "citation-chasing"):
            check_abstract_sources(rep, args.profile, args.offline)
        if args.profile in ("all", "pipeline"):
            check_grobid_architecture(rep, args.offline, args.grobid_url)
    if "mail" in sections:
        check_mail(rep, args.profile)
    if "ocr" in sections:
        check_ocr(rep, args.profile, not args.no_ocr_smoke)
    if "windows" in sections:
        check_windows(rep, args.profile)
    if "paths" in sections:
        check_paths(rep, args.profile)
    return rep


TITLES = {"python": "Python and packages", "keys": "API keys and services", "mail": "Mail address",
          "ocr": "OCR (Tesseract, OCRmyPDF, Ghostscript)", "windows": "Windows / PowerShell settings", "paths": "Paths and run settings"}


def print_report(rep: Report, report_path: Optional[Path]) -> None:
    print(f"CTIpedia environment check  (profile: {rep.profile})")
    for sec in SECTIONS:
        items = [i for i in rep.items if i["section"] == sec]
        if not items:
            continue
        print(f"\n{TITLES[sec]}")
        for i in items:
            print(f"  {i['level']:<5} {i['message']}{i['_console_extra']}")
            if i["fix"] and i["level"] in ("FIX", "WARN", "NOTE"):
                print(f"        -> {i['fix']}")
    print(f"\nSTATUS: {rep.status}  ({rep.count('FIX')} to fix, {rep.count('WARN')} warnings)")
    if report_path:
        print(f"Report: {report_path}")


def main(argv: Optional[List[str]] = None) -> int:
    try:
        sys.stdout.reconfigure(errors="replace")  # type: ignore[attr-defined]
    except Exception:
        pass
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--profile", choices=PROFILES, default="all")
    ap.add_argument("--only", nargs="+", choices=SECTIONS, help="run only these sections")
    ap.add_argument("--offline", action="store_true", help="no network: key formats only, no API/tiktoken/GROBID test")
    ap.add_argument("--no-ocr-smoke", action="store_true", help="do not run the two real OCR tests")
    ap.add_argument("--openai-model", action="append", help="model to verify (repeatable); default: models in the 30-record runner")
    ap.add_argument("--anthropic-model", action="append", help="model to verify (repeatable); default: claude_second_coder.py")
    ap.add_argument("--grobid-url", default=os.environ.get("GROBID_URL", "http://localhost:8070"))
    ap.add_argument("--report", help="JSON report path (default: <results>/_setup/ENVIRONMENT_CHECK.json)")
    args = ap.parse_args(argv)

    rep = run_checks(args)
    report_path: Optional[Path] = None
    try:
        default_name = "ENVIRONMENT_CHECK" + ("_" + "_".join(args.only) if args.only else "") + ".json"
        report_path = Path(args.report) if args.report else Path(os.environ.get("CTIPEDIA_RESULTS_ROOT") or (REPO / "results")) / "_setup" / default_name
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(json.dumps(rep.to_json(), indent=2, ensure_ascii=False), encoding="utf-8")
    except OSError:
        report_path = None
    print_report(rep, report_path)
    return 0 if rep.status == "READY" else 1


if __name__ == "__main__":
    raise SystemExit(main())
