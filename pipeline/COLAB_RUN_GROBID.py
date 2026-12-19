#!/usr/bin/env python3
"""CTIpedia - run GROBID 0.9.1 (CRF) in Google Colab for a GROBID handoff.

Used when GROBID cannot run locally (no Docker). The notebook
notebooks/CTIpedia_GROBID_Colab.ipynb calls this script; it can also run on any
Linux machine with internet access.

What it does
 1. checks the handoff (grobid_job.json written by grobid_stage.py; same grobid_core
    version and request parameters as the pipeline; SHA-256 of every PDF)
 2. installs OpenJDK 21 (apt; fallback: Eclipse Temurin 21 from api.adoptium.net) and the
    native libraries of pdfalto (libxml2, libfontconfig1)
 3. clones the official GROBID repository at tag 0.9.1 and builds it like the official
    CRF Docker image (Dockerfile.crf: same clean-up, ./gradlew assemble, unpacked
    grobid-service + grobid-home distributions, default grobid.yaml = CRF/Wapiti models)
 4. starts the GROBID service on localhost:8070 and checks /api/version == 0.9.1
 5. sends every PDF once to processFulltextDocument with the pipeline's parameters
    (grobid_core.FULLTEXT_PARAMS: no consolidation, sentence segmentation, coordinates)
 6. writes GROBID_RETURN.zip: grobid_tei/<pdf sha256>/processFulltextDocument__<params>.tei.xml
    + .meta.json for every PDF (also GROBID errors, so they are not retried blindly) and
    grobid_colab_run_summary.json

Re-running is safe: finished PDFs are kept in --work-dir (put it on Google Drive to
survive a Colab reset) and are not sent again; the build is reused if present.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import time
import urllib.request
import zipfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import grobid_core as gc  # noqa: E402  (the copy shipped in the handoff)

COLAB_RUNNER_VERSION = "ctipedia_colab_grobid_v1_0"
ADOPTIUM_JDK21 = "https://api.adoptium.net/v3/binary/latest/21/ga/linux/x64/jdk/hotspot/normal/eclipse"
SERVICE_OPTS = ("--add-opens java.base/java.lang=ALL-UNNAMED --add-opens java.base/sun.nio.ch=ALL-UNNAMED "
                "--add-opens java.base/java.io=ALL-UNNAMED")  # as in Dockerfile.crf
# Dockerfile.crf removes these before ./gradlew assemble (x86_64 image without deep-learning models)
DOCKERFILE_CLEANUP = [
    "grobid-home/pdf2xml", "grobid-home/pdfalto/win-*", "grobid-home/pdfalto/mac-64", "grobid-home/pdfalto/mac_arm-64",
    "grobid-home/pdfalto/lin-32", "grobid-home/lib/win-*", "grobid-home/lib/mac-64", "grobid-home/lib/mac_arm-64",
    "grobid-home/lib/lin-32", "grobid-home/pdfalto/lin_arm-64", "grobid-home/lib/lin_arm-64", "grobid-home/models/*-BidLSTM_*",
]


def log(msg: str) -> None:
    print(f"[colab-grobid] {msg}", flush=True)


def run(cmd: list[str], *, cwd: Path | None = None, env: dict[str, str] | None = None, logfile: Path | None = None) -> None:
    log("$ " + " ".join(cmd))
    if logfile is None:
        subprocess.run(cmd, cwd=cwd, env=env, check=True)
        return
    with logfile.open("a", encoding="utf-8") as fh:
        proc = subprocess.run(cmd, cwd=cwd, env=env, stdout=fh, stderr=subprocess.STDOUT)
    if proc.returncode != 0:
        tail = logfile.read_text(encoding="utf-8", errors="replace").splitlines()[-40:]
        raise RuntimeError(f"command failed ({proc.returncode}): {' '.join(cmd)}\n" + "\n".join(tail))


def java_major(java_bin: Path) -> int | None:
    try:
        out = subprocess.run([str(java_bin), "-version"], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return None
    m = re.search(r'version "(\d+)(?:\.(\d+))?', (out.stderr or "") + (out.stdout or ""))
    if not m:
        return None
    major = int(m.group(1))
    return int(m.group(2) or 0) if major == 1 else major


def _jdk21_at(home: Path) -> bool:
    return (home / "bin" / "javac").exists() and java_major(home / "bin" / "java") == 21


def ensure_jdk21(work: Path) -> Path:
    """JAVA_HOME of a JDK 21 (GROBID's Gradle toolchain requires exactly Java 21)."""
    candidates = [Path(os.environ["JAVA_HOME"])] if os.environ.get("JAVA_HOME") else []
    candidates += sorted(Path("/usr/lib/jvm").glob("*21*")) if Path("/usr/lib/jvm").exists() else []
    candidates += sorted(work.glob("jdk-21*"))
    for home in candidates:
        if _jdk21_at(home):
            log(f"JDK 21 found: {home}")
            return home
    if shutil.which("apt-get"):
        try:
            run(["apt-get", "update", "-qq"])
            run(["apt-get", "install", "-y", "-qq", "openjdk-21-jdk-headless"])
            for home in sorted(Path("/usr/lib/jvm").glob("*21*")):
                if _jdk21_at(home):
                    log(f"JDK 21 installed with apt: {home}")
                    return home
        except Exception as exc:  # noqa: BLE001 - fall back to the Temurin archive
            log(f"apt could not install OpenJDK 21 ({exc}); downloading Eclipse Temurin 21")
    archive = work / "temurin-jdk21.tar.gz"
    log(f"download {ADOPTIUM_JDK21}")
    urllib.request.urlretrieve(ADOPTIUM_JDK21, archive)  # noqa: S310 - fixed https URL
    with tarfile.open(archive) as tf:
        try:
            tf.extractall(work, filter="data")  # noqa: S202 - official Temurin archive
        except TypeError:  # Python < 3.12 without extraction filters
            tf.extractall(work)  # noqa: S202
    for home in sorted(work.glob("jdk-21*")):
        if _jdk21_at(home):
            log(f"JDK 21 (Temurin): {home}")
            return home
    raise RuntimeError("No JDK 21 available; install OpenJDK 21 and set JAVA_HOME.")


def ensure_native_libraries() -> None:
    """pdfalto needs libxml2 and fontconfig (the official runtime image installs exactly these)."""
    if not shutil.which("apt-get"):
        return
    try:
        run(["apt-get", "install", "-y", "-qq", "libxml2", "libfontconfig1", "unzip", "git"])
    except Exception as exc:  # noqa: BLE001 - usually already present in Colab
        log(f"note: apt-get install libxml2/libfontconfig1 failed ({exc}); continuing")


def java_env(java_home: Path) -> dict[str, str]:
    env = os.environ.copy()
    env["JAVA_HOME"] = str(java_home)
    env["PATH"] = f"{java_home / 'bin'}:{env.get('PATH', '')}"
    return env


def build_grobid(work: Path, java_home: Path, tag: str, repo: str) -> dict[str, Any]:
    dist = work / "grobid_dist"
    info_path = dist / "BUILD_INFO.json"
    if info_path.exists() and (dist / "grobid-service" / "bin" / "grobid-service").exists():
        info = json.loads(info_path.read_text(encoding="utf-8"))
        if info.get("tag") == tag:
            log(f"reusing GROBID build {info.get('tag')} ({info.get('commit')})")
            return info
    src = work / "grobid_src"
    if src.exists():
        shutil.rmtree(src)
    build_log = work / "grobid_build.log"
    run(["git", "clone", "--depth", "1", "--branch", tag, repo, str(src)], logfile=build_log)
    commit = subprocess.run(["git", "-C", str(src), "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
    for pattern in DOCKERFILE_CLEANUP:
        for path in src.glob(pattern):
            if path.is_dir():
                shutil.rmtree(path, ignore_errors=True)
            else:
                path.unlink(missing_ok=True)
    env = java_env(java_home)
    log("building GROBID with Gradle (about 5-10 minutes; log: grobid_build.log)")
    start = time.monotonic()
    run(["./gradlew", "assemble", "--no-daemon", "--stacktrace"], cwd=src, env=env, logfile=build_log)
    if dist.exists():
        shutil.rmtree(dist)
    dist.mkdir(parents=True)
    service_zip = sorted((src / "grobid-service" / "build" / "distributions").glob("grobid-service-*.zip"))
    home_zip = sorted((src / "grobid-home" / "build" / "distributions").glob("grobid-home-*.zip"))
    if not service_zip or not home_zip:
        raise RuntimeError("Gradle build did not produce grobid-service/grobid-home distributions; see grobid_build.log")
    for archive in (service_zip[-1], home_zip[-1]):
        if shutil.which("unzip"):  # keeps the file modes, like the Dockerfile
            run(["unzip", "-o", "-q", str(archive), "-d", str(dist)], logfile=build_log)
        else:
            with zipfile.ZipFile(archive) as zf:
                zf.extractall(dist)
    unpacked_service = next(p for p in dist.glob("grobid-service*") if p.is_dir())
    if unpacked_service.name != "grobid-service":
        unpacked_service.rename(dist / "grobid-service")
    for path in (dist / "grobid-home" / "pdfalto").rglob("*"):
        path.chmod(0o755)
    (dist / "grobid-service" / "bin" / "grobid-service").chmod(0o755)
    info = {"tag": tag, "commit": commit, "repo": repo, "java_home": str(java_home),
            "java_major": java_major(java_home / "bin" / "java"), "build_seconds": round(time.monotonic() - start, 1),
            "built_utc": gc.utc_now(), "dockerfile_cleanup": DOCKERFILE_CLEANUP}
    info_path.write_text(json.dumps(info, indent=2), encoding="utf-8")
    shutil.rmtree(src, ignore_errors=True)
    return info


def start_service(work: Path, java_home: Path, url: str, timeout_s: int = 420) -> subprocess.Popen:
    dist = work / "grobid_dist"
    env = java_env(java_home)
    env["LD_LIBRARY_PATH"] = "grobid-home/lib/lin-64"
    env["GROBID_SERVICE_OPTS"] = SERVICE_OPTS
    service_log = (work / "grobid_service.log").open("a", encoding="utf-8")
    log("starting GROBID service (log: grobid_service.log)")
    proc = subprocess.Popen(["./grobid-service/bin/grobid-service"], cwd=dist, env=env, stdout=service_log, stderr=subprocess.STDOUT)
    client = gc.GrobidClient(url)
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            tail = (work / "grobid_service.log").read_text(encoding="utf-8", errors="replace").splitlines()[-40:]
            raise RuntimeError("GROBID service stopped during start:\n" + "\n".join(tail))
        if client.is_alive(timeout=3):
            log(f"GROBID is alive at {url}")
            return proc
        time.sleep(3)
    raise RuntimeError(f"GROBID did not answer at {url} within {timeout_s} s; see grobid_service.log")


def load_job(upload: Path) -> dict[str, Any]:
    job_path = upload / "grobid_job.json"
    if not job_path.exists():
        raise SystemExit(f"grobid_job.json not found in {upload} - upload GROBID_UPLOAD.zip from the handoff folder")
    job = json.loads(job_path.read_text(encoding="utf-8"))
    problems = []
    if job.get("grobid_core_version") != gc.GROBID_CORE_VERSION:
        problems.append(f"grobid_core version {job.get('grobid_core_version')} != {gc.GROBID_CORE_VERSION}")
    if job.get("params_hash") != gc.params_hash() or job.get("service") != gc.FULLTEXT_SERVICE:
        problems.append("request parameters of the job differ from grobid_core.py")
    if problems:
        raise SystemExit("Handoff does not match its grobid_core.py: " + "; ".join(problems))
    return job


def pdf_for(upload: Path, item: dict[str, Any]) -> Path | None:
    for cand in (upload / str(item.get("file") or ""), upload / f"{item['pdf_sha256']}.pdf", upload / "pdfs" / f"{item['pdf_sha256']}.pdf"):
        if cand.is_file():
            return cand
    return None


def process(job: dict[str, Any], upload: Path, cache: Path, url: str, workers: int, expected: str | None, label: str) -> list[dict[str, Any]]:
    client = gc.GrobidClient(url)
    client.processed_by = label
    version = client.version()
    if not gc.version_matches(version, expected):
        raise SystemExit(f"GROBID reports version {version!r}; the pipeline expects {expected}")
    log(f"GROBID {version}: {len(job['pdfs'])} PDF(s), {workers} worker(s)")
    rows: list[dict[str, Any]] = []
    todo: list[tuple[dict[str, Any], Path]] = []
    for item in job["pdfs"]:
        pdf = pdf_for(upload, item)
        if pdf is None:
            rows.append({"pdf_sha256": item["pdf_sha256"], "status": "pdf_missing_in_upload"})
        elif gc.sha256_file(pdf) != item["pdf_sha256"]:
            rows.append({"pdf_sha256": item["pdf_sha256"], "status": "pdf_sha256_mismatch"})
        else:
            todo.append((item, pdf))

    def work(pair: tuple[dict[str, Any], Path]) -> dict[str, Any]:
        item, pdf = pair
        entry = gc.ensure_tei(pdf, cache, client, expected_version=expected, pdf_sha256=item["pdf_sha256"])
        return {"pdf_sha256": item["pdf_sha256"], "record_ids": item.get("record_ids"), "status": entry.get("status"),
                "error_code": entry.get("error_code"), "elapsed_s": entry.get("elapsed_s"), "cache_hit": entry.get("cache_hit")}

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        for done, row in enumerate(pool.map(work, todo), start=1):
            rows.append(row)
            if row["status"] != "ok" or done % 10 == 0 or done == len(todo):
                log(f"{done}/{len(todo)}  {str((row.get('record_ids') or ['?'])[0])[:5]}  {row['status']} {row.get('error_code') or ''}")
    return rows


def package(work: Path, cache: Path, summary: dict[str, Any], zip_path: Path) -> Path:
    (work / "grobid_colab_run_summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    shas = {r["pdf_sha256"] for r in summary["pdfs"]}
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.write(work / "grobid_colab_run_summary.json", "grobid_colab_run_summary.json")
        for sha in sorted(shas):
            for f in sorted((cache / sha).glob(f"{gc.FULLTEXT_SERVICE}__*")):
                if f.name.endswith((".tei.xml", ".meta.json")):
                    zf.write(f, f"grobid_tei/{sha}/{f.name}")
    return zip_path


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--upload-dir", default=str(HERE), help="unpacked GROBID_UPLOAD.zip (grobid_job.json, pdfs/)")
    ap.add_argument("--work-dir", default="/content/ctipedia_grobid_work", help="build, logs and finished TEI (Drive path = survives resets)")
    ap.add_argument("--return-zip", default="/content/GROBID_RETURN.zip")
    ap.add_argument("--grobid-url", default=gc.DEFAULT_GROBID_URL)
    ap.add_argument("--workers", type=int, default=2, help="parallel requests (Colab CPU runtime: 2)")
    ap.add_argument("--use-running-service", action="store_true", help="do not build/start; use the GROBID already answering at --grobid-url")
    args = ap.parse_args(argv)

    upload = Path(args.upload_dir)
    work = Path(args.work_dir)
    work.mkdir(parents=True, exist_ok=True)
    cache = work / "grobid_tei"
    job = load_job(upload)
    expected = job.get("expected_grobid_version") or gc.GROBID_EXPECTED_VERSION
    tag = job.get("grobid_source_tag") or gc.GROBID_SOURCE_TAG
    repo = job.get("grobid_source_repo") or gc.GROBID_SOURCE_REPO
    log(f"{COLAB_RUNNER_VERSION}: job {job.get('stage')} with {len(job['pdfs'])} PDF(s); GROBID {tag}; params {gc.params_hash()}")

    started = time.monotonic()
    build_info: dict[str, Any] = {}
    proc = None
    if args.use_running_service or gc.GrobidClient(args.grobid_url).is_alive():
        log(f"using the GROBID service already running at {args.grobid_url}")
    else:
        java_home = ensure_jdk21(work)
        ensure_native_libraries()
        build_info = build_grobid(work, java_home, tag, repo)
        proc = start_service(work, java_home, args.grobid_url)
    try:
        rows = process(job, upload, cache, args.grobid_url, args.workers, expected, f"colab:grobid-{tag}-source-build")
    finally:
        if proc is not None:
            log("GROBID service keeps running for a re-run of this cell; restart the runtime to stop it")
    counts = Counter(r["status"] for r in rows)
    summary = {
        "runner_version": COLAB_RUNNER_VERSION, "grobid_core_version": gc.GROBID_CORE_VERSION, "stage": job.get("stage"),
        "expected_grobid_version": expected, "grobid_version_reported": gc.GrobidClient(args.grobid_url).version(),
        "params_hash": gc.params_hash(), "build": build_info, "status_counts": dict(counts), "pdfs": rows,
        "elapsed_s": round(time.monotonic() - started, 1), "created_utc": gc.utc_now(),
    }
    zip_path = package(work, cache, summary, Path(args.return_zip))
    log(f"status: {dict(counts)}")
    log(f"return file: {zip_path}  ({round(zip_path.stat().st_size / 1_048_576, 2)} MB)")
    missing = sum(v for k, v in counts.items() if k not in {"ok", "error"})
    if missing:
        log(f"WARNING: {missing} PDF(s) without a GROBID result (see summary); the pipeline will list them as tei_missing")
    return 0 if not missing else 1


if __name__ == "__main__":
    raise SystemExit(main())
