#!/usr/bin/env python3
"""CTIpedia GROBID layer: service client, TEI cache and TEI parsing in one place.

GROBID citation layer (branch feature/grobid-architecture)
----------------------------------------------------------
GROBID 0.9.1 (CRF models) turns each PDF into structured TEI once. The TEI is cached
by the SHA-256 of the PDF and the request parameters, so every later step reads the
same TEI and a re-run never calls GROBID again for an unchanged PDF.

The full text of the pipeline always comes from the classic slr_core extractor (text
layer, text-layer check, OCR, chunks, evidence atoms: the same as main). The TEI adds
  - the parsed reference list of every paper and its citation callouts, placed on the
    classic chunk text (place_citations_on_chunks, phase2_build_fulltext_chunks.py
    --citation-layer grobid), so RQ1 can resolve the origin of cited definitions
    deterministically (M5 definition genealogy),
  - a header-based identity check of the PDF (title/DOI against the record),
  - Phase-1 abstracts and keywords when the record still has none after the API step
    00b (phase1_enrich_abstracts_grobid.py).

GROBID never changes the text the models see. Without a usable TEI (missing, GROBID
error, text layer that needed OCR - GROBID cannot OCR - or TEI text with glyph errors the
classic text does not have) the record only has no citation layer and the reason is
recorded (stats.citation_layer_status).

GROBID itself runs either as a local service (Docker image grobid/grobid:0.9.1-crf,
started by the OneClick runner) or in Google Colab (COLAB_RUN_GROBID.py builds the
same tagged release from source). Consolidation (Crossref/biblio-glutton look-ups) is
always off: the TEI depends only on the PDF and the GROBID version.

This module only reads/writes the TEI cache; it never edits PDFs. Run it directly to
inspect a TEI file:  python grobid_core.py --tei paper.tei.xml
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import threading
import time
import unicodedata
import xml.etree.ElementTree as ET
from bisect import bisect_left
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable

GROBID_CORE_VERSION = "ctipedia_grobid_core_v1_1"
GROBID_EXPECTED_VERSION = "0.9.1"
GROBID_DOCKER_IMAGE = "grobid/grobid:0.9.1-crf"
GROBID_SOURCE_REPO = "https://github.com/grobidOrg/grobid.git"
GROBID_SOURCE_TAG = "0.9.1"
DEFAULT_GROBID_URL = "http://localhost:8070"

TEI_NS = "http://www.tei-c.org/ns/1.0"
XML_NS = "http://www.w3.org/XML/1998/namespace"
_T = "{%s}" % TEI_NS
_XML_ID = "{%s}id" % XML_NS

FULLTEXT_SERVICE = "processFulltextDocument"

# Request parameters of the one GROBID call per PDF. Changing anything here changes
# the cache key (params_hash) and therefore forces new TEI.
FULLTEXT_PARAMS: dict[str, Any] = {
    "consolidateHeader": "0",       # no Crossref/glutton call: TEI depends only on the PDF
    "consolidateCitations": "0",
    "consolidateFunders": "0",
    "includeRawCitations": "1",     # raw reference string kept for audit
    "includeRawAffiliations": "0",
    "segmentSentences": "1",        # <s> elements: sentence units with coordinates
    "teiCoordinates": ["s", "p", "head", "ref", "biblStruct", "figure", "note", "formula"],
}

# A sentence can be located on its page only when it has enough distinctive text.
_FOOT_MARKER_RE = re.compile(r"^foot_\d+$")
_NOISE_CHARS = dict.fromkeys(map(ord, "​‌‍﻿­"), None)
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
ABSTRACT_PLACEHOLDER_RE = re.compile(
    r"^\W*(?:no\s+abstract(?:\s+(?:is\s+)?available)?|abstract\s+(?:is\s+)?not\s+available|"
    r"n/?a|none|null|not\s+available|abstract)\W*$",
    re.I,
)


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------

def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def sha256_file(path: str | Path) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def clean_text(text: str | None) -> str:
    """GROBID text -> one normalized line (control/zero-width characters removed)."""
    value = unicodedata.normalize("NFC", str(text or "")).translate(_NOISE_CHARS)
    value = _CONTROL_RE.sub(" ", value)
    return re.sub(r"\s+", " ", value).strip()


def params_hash(service: str = FULLTEXT_SERVICE, params: dict[str, Any] | None = None) -> str:
    material = {"service": service, "params": params if params is not None else FULLTEXT_PARAMS}
    raw = json.dumps(material, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(raw.encode("ascii")).hexdigest()[:16]


def version_matches(found: str | None, expected: str | None = GROBID_EXPECTED_VERSION) -> bool:
    """'0.9.1', '0.9.1-SNAPSHOT' and '0.9.1-3-gabc' match 0.9.1; '0.9.10' does not."""
    if not expected:
        return True
    found = str(found or "").strip()
    return found == expected or found.startswith(expected + "-") or found.startswith(expected + "+")


def first_page_from_coords(coords: str | None) -> int | None:
    """GROBID coords: 'page,x,y,w,h;page,x,y,w,h' (page index starts at 1)."""
    for box in str(coords or "").split(";"):
        head = box.split(",", 1)[0].strip()
        if head.isdigit() and int(head) >= 1:
            return int(head)
    return None


def pages_from_coords(coords: str | None) -> list[int]:
    pages: list[int] = []
    for box in str(coords or "").split(";"):
        head = box.split(",", 1)[0].strip()
        if head.isdigit() and int(head) >= 1 and int(head) not in pages:
            pages.append(int(head))
    return pages


# ---------------------------------------------------------------------------
# TEI cache
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class CacheKey:
    pdf_sha256: str
    service: str = FULLTEXT_SERVICE
    phash: str = ""

    @property
    def stem(self) -> str:
        return f"{self.service}__{self.phash or params_hash(self.service)}"


def cache_paths(cache_dir: str | Path, key: CacheKey) -> tuple[Path, Path]:
    base = Path(cache_dir) / key.pdf_sha256
    return base / f"{key.stem}.tei.xml", base / f"{key.stem}.meta.json"


def read_cache(cache_dir: str | Path, key: CacheKey) -> dict[str, Any] | None:
    """Cached entry or None. An entry is a meta dict; status 'ok' entries carry tei_path."""
    tei_path, meta_path = cache_paths(cache_dir, key)
    if not meta_path.exists():
        return None
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if meta.get("status") == "ok":
        if not tei_path.exists():
            return None
        meta["tei_path"] = str(tei_path)
        if meta.get("tei_sha256") and sha256_file(tei_path) != meta["tei_sha256"]:
            meta["status"] = "corrupt"
            meta["error"] = "tei_sha256_mismatch"
    return meta


def write_cache(cache_dir: str | Path, key: CacheKey, *, status: str, tei_text: str | None,
                grobid_version: str | None, extra: dict[str, Any] | None = None) -> dict[str, Any]:
    tei_path, meta_path = cache_paths(cache_dir, key)
    tei_path.parent.mkdir(parents=True, exist_ok=True)
    meta: dict[str, Any] = {
        "grobid_core_version": GROBID_CORE_VERSION,
        "pdf_sha256": key.pdf_sha256,
        "service": key.service,
        "params_hash": key.phash or params_hash(key.service),
        "params": FULLTEXT_PARAMS if key.service == FULLTEXT_SERVICE else None,
        "grobid_version": grobid_version,
        "status": status,
        "created_utc": utc_now(),
        **(extra or {}),
    }
    if status == "ok" and tei_text is not None:
        tmp = tei_path.with_suffix(".tmp")
        tmp.write_text(tei_text, encoding="utf-8")
        tmp.replace(tei_path)
        meta["tei_sha256"] = sha256_file(tei_path)
        meta["tei_bytes"] = tei_path.stat().st_size
    tmp_meta = meta_path.with_suffix(".tmp")
    tmp_meta.write_text(json.dumps(meta, indent=2, ensure_ascii=False, sort_keys=True), encoding="utf-8")
    tmp_meta.replace(meta_path)
    if status == "ok":
        meta["tei_path"] = str(tei_path)
    return meta


def import_cache_entry(src_tei: Path | None, src_meta: Path, cache_dir: str | Path, *,
                       expected_version: str | None = GROBID_EXPECTED_VERSION,
                       allowed_shas: set[str] | None = None) -> tuple[bool, str]:
    """Copy one returned Colab entry into the cache after validation (no overwrite of ok entries)."""
    try:
        meta = json.loads(src_meta.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return False, f"unreadable_meta:{exc}"
    sha = str(meta.get("pdf_sha256") or "")
    if not re.fullmatch(r"[0-9a-f]{64}", sha):
        return False, "invalid_pdf_sha256"
    if allowed_shas is not None and sha not in allowed_shas:
        return False, "pdf_not_in_handoff_job"
    if meta.get("service") != FULLTEXT_SERVICE or meta.get("params_hash") != params_hash():
        return False, "params_hash_mismatch"
    if meta.get("status") == "ok" and not version_matches(meta.get("grobid_version"), expected_version):
        return False, f"grobid_version_mismatch:{meta.get('grobid_version')}"
    key = CacheKey(sha, FULLTEXT_SERVICE, params_hash())
    existing = read_cache(cache_dir, key)
    if existing and existing.get("status") == "ok":
        return True, "already_cached"
    if meta.get("status") == "ok":
        if src_tei is None or not src_tei.exists():
            return False, "missing_tei_file"
        tei_text = src_tei.read_text(encoding="utf-8")
        if meta.get("tei_sha256") and sha256_text(tei_text) != meta["tei_sha256"] and sha256_file(src_tei) != meta["tei_sha256"]:
            return False, "tei_sha256_mismatch"
        try:
            ET.fromstring(tei_text.encode("utf-8"))
        except ET.ParseError as exc:
            return False, f"tei_not_well_formed:{exc}"
        write_cache(cache_dir, key, status="ok", tei_text=tei_text, grobid_version=meta.get("grobid_version"),
                    extra={k: meta.get(k) for k in ("elapsed_s", "http_status", "source_name", "pdf_bytes", "processed_by") if k in meta}
                    | {"imported_from": str(src_meta.parent)})
        return True, "imported_ok"
    write_cache(cache_dir, key, status=str(meta.get("status") or "error"), tei_text=None,
                grobid_version=meta.get("grobid_version"),
                extra={k: meta.get(k) for k in ("error", "error_code", "http_status", "source_name", "processed_by") if k in meta}
                | {"imported_from": str(src_meta.parent)})
    return True, f"imported_{meta.get('status') or 'error'}"


# ---------------------------------------------------------------------------
# GROBID service client
# ---------------------------------------------------------------------------

class GrobidUnavailable(RuntimeError):
    pass


_ERROR_CODE_RE = re.compile(
    r"\b(BAD_INPUT_DATA|NO_BLOCKS|TOO_MANY_BLOCKS|TOO_MANY_TOKENS|TIMEOUT|TAGGING_ERROR|PARSING_ERROR|GENERAL|PDFALTO_CONVERSION_FAILURE)\b"
)

# rc4 (G7): server-side conditions that pass. Before, only 503 was retried within a call and every
# other error was cached for good; a rerun called GROBID again only with --retry-errors, which the
# runner never passed. Transient errors are now retried within the call and, if they persist, on
# up to MAX_AUTO_RETRY_RUNS later runs without --retry-errors; content errors (BAD_INPUT_DATA,
# NO_BLOCKS, PDFALTO_CONVERSION_FAILURE, ...) stay cached until --retry-errors.
TRANSIENT_HTTP = {408, 429, 502, 503, 504}
TRANSIENT_ERROR_CODES = {"TIMEOUT", "GENERAL"}
MAX_AUTO_RETRY_RUNS = 3


def error_is_transient(entry: dict[str, Any]) -> bool:
    """True for a cached error that a later call may not repeat (overload, timeout)."""
    if entry.get("status") != "error":
        return False
    if str(entry.get("error_class") or "") == "transient":
        return True
    http = entry.get("http_status")
    code = str(entry.get("error_code") or "")
    if isinstance(http, int) and http in TRANSIENT_HTTP:
        return True
    return code in TRANSIENT_ERROR_CODES or (code.startswith("HTTP_5") and code != "HTTP_500")


def auto_retry_due(entry: dict[str, Any]) -> bool:
    """A transient error is called again on the next run, at most MAX_AUTO_RETRY_RUNS times."""
    return error_is_transient(entry) and int(entry.get("attempts") or 1) < MAX_AUTO_RETRY_RUNS


class GrobidClient:
    """Minimal REST client for one GROBID server (requests is imported lazily).

    Each worker thread gets its own requests.Session; a session passed in (tests) is shared.
    """

    def __init__(self, url: str = DEFAULT_GROBID_URL, *, timeout: float = 300.0, retries: int = 6,
                 wait_503: float = 6.0, session: Any = None, sleep: Callable[[float], None] = time.sleep):
        self.url = str(url or DEFAULT_GROBID_URL).rstrip("/")
        self.timeout = float(timeout)
        self.retries = int(retries)
        self.wait_503 = float(wait_503)
        self._session = session
        self._local = threading.local()
        self._sleep = sleep
        self._version: str | None = None
        self.processed_by = f"service:{self.url}"  # recorded in the cache meta (Colab sets its own label)

    @property
    def session(self) -> Any:
        if self._session is not None:
            return self._session
        sess = getattr(self._local, "session", None)
        if sess is None:
            import requests  # noqa: PLC0415 - optional at import time

            sess = requests.Session()
            self._local.session = sess
        return sess

    def is_alive(self, timeout: float = 5.0) -> bool:
        try:
            resp = self.session.get(f"{self.url}/api/isalive", timeout=timeout)
        except Exception:  # noqa: BLE001 - any connection problem means "not alive"
            return False
        return resp.status_code == 200 and "true" in str(resp.text or "").lower()

    def version(self) -> str:
        if self._version:
            return self._version
        resp = self.session.get(f"{self.url}/api/version", timeout=15)
        text = str(resp.text or "").strip()
        version = text
        try:
            data = json.loads(text)
            if isinstance(data, dict):
                version = str(data.get("version") or data.get("Version") or text)
        except ValueError:
            pass
        self._version = version.strip()
        return self._version

    def process_fulltext(self, pdf_path: str | Path) -> tuple[int, str, float]:
        """(http_status, body, elapsed seconds). 408/429/502/503/504 are retried; other statuses are returned."""
        pdf = Path(pdf_path)
        data: list[tuple[str, str]] = []
        for name, value in FULLTEXT_PARAMS.items():
            for item in (value if isinstance(value, list) else [value]):
                data.append((name, str(item)))
        last_exc: Exception | None = None
        for attempt in range(self.retries + 1):
            start = time.monotonic()
            try:
                with pdf.open("rb") as fh:
                    resp = self.session.post(
                        f"{self.url}/api/{FULLTEXT_SERVICE}",
                        files={"input": (pdf.name, fh, "application/pdf")},
                        data=data,
                        headers={"Accept": "application/xml"},
                        timeout=self.timeout,
                    )
            except Exception as exc:  # noqa: BLE001 - connection errors are retried, then raised
                last_exc = exc
                self._sleep(min(60.0, self.wait_503 * (attempt + 1)))
                continue
            elapsed = round(time.monotonic() - start, 3)
            if resp.status_code in TRANSIENT_HTTP and attempt < self.retries:
                self._sleep(min(60.0, self.wait_503 * (attempt + 1)))
                continue
            resp.encoding = "utf-8"
            return resp.status_code, resp.text, elapsed
        raise GrobidUnavailable(f"GROBID at {self.url} not reachable: {last_exc}")


def ensure_tei(pdf_path: str | Path, cache_dir: str | Path, client: GrobidClient | None, *,
               expected_version: str | None = GROBID_EXPECTED_VERSION, retry_errors: bool = False,
               pdf_sha256: str | None = None) -> dict[str, Any]:
    """Return the cache entry for the PDF; call GROBID only if the entry is missing.

    status: ok | error | missing (no entry and no client) | stale_version | corrupt
    """
    sha = pdf_sha256 or sha256_file(pdf_path)
    key = CacheKey(sha, FULLTEXT_SERVICE, params_hash())
    cached = read_cache(cache_dir, key)
    if cached:
        if cached.get("status") == "ok" and not version_matches(cached.get("grobid_version"), expected_version):
            cached = {**cached, "status": "stale_version"}
        if cached.get("status") == "ok":
            return {**cached, "cache_hit": True}
        if cached.get("status") in {"error"} and not retry_errors and not (client is not None and auto_retry_due(cached)):
            return {**cached, "cache_hit": True}
    if client is None:
        base = cached or {"pdf_sha256": sha, "params_hash": key.phash}
        status = base.get("status") if base.get("status") in {"stale_version", "corrupt", "error"} else "missing"
        return {**base, "status": status, "cache_hit": bool(cached)}
    version = client.version()
    if not version_matches(version, expected_version):
        raise GrobidUnavailable(f"GROBID at {client.url} reports version {version!r}; expected {expected_version}")
    http_status, body, elapsed = client.process_fulltext(pdf_path)
    extra = {"elapsed_s": elapsed, "http_status": http_status, "source_name": Path(pdf_path).name,
             "pdf_bytes": Path(pdf_path).stat().st_size, "processed_by": client.processed_by}
    if http_status == 200 and body.strip().startswith("<"):
        try:
            ET.fromstring(body.encode("utf-8"))
        except ET.ParseError as exc:
            return {**write_cache(cache_dir, key, status="error", tei_text=None, grobid_version=version,
                                  extra={**extra, "error": f"tei_not_well_formed:{exc}"}), "cache_hit": False}
        return {**write_cache(cache_dir, key, status="ok", tei_text=body, grobid_version=version, extra=extra), "cache_hit": False}
    code = _ERROR_CODE_RE.search(body or "")
    err = "no_content_204" if http_status == 204 else (body or "")[:400]
    error_extra = {**extra, "error": err, "error_code": code.group(1) if code else f"HTTP_{http_status}"}
    error_extra["error_class"] = "transient" if error_is_transient({"status": "error", **error_extra}) else "permanent"
    previous = int((cached or {}).get("attempts") or 0) if (cached or {}).get("status") == "error" else 0
    error_extra["attempts"] = previous + 1
    return {**write_cache(cache_dir, key, status="error", tei_text=None, grobid_version=version, extra=error_extra),
            "cache_hit": False}


# ---------------------------------------------------------------------------
# TEI parsing
# ---------------------------------------------------------------------------

def _local(tag: Any) -> str:
    return tag.split("}", 1)[-1] if isinstance(tag, str) else ""


def _children(elem: ET.Element, name: str) -> list[ET.Element]:
    return [c for c in list(elem) if _local(c.tag) == name]


def _all_text(elem: ET.Element | None) -> str:
    return clean_text("".join(elem.itertext())) if elem is not None else ""


class _Builder:
    """Collects text pieces and callouts, normalizes whitespace and keeps exact offsets."""

    def __init__(self) -> None:
        self.parts: list[str] = []
        self.length = 0
        self.callouts: list[dict[str, Any]] = []
        self._space = True  # suppress leading whitespace

    def add(self, text: str) -> tuple[int, int]:
        text = unicodedata.normalize("NFC", text or "").translate(_NOISE_CHARS)
        text = _CONTROL_RE.sub(" ", text)
        start = None
        for ch in text:
            if ch.isspace():
                if not self._space:
                    self.parts.append(" ")
                    self.length += 1
                    self._space = True
                continue
            if start is None:
                start = self.length
            self.parts.append(ch)
            self.length += 1
            self._space = False
        if start is None:
            return self.length, self.length
        return start, self.length

    def finish(self) -> tuple[str, list[dict[str, Any]]]:
        text = "".join(self.parts)
        if text.endswith(" "):
            text = text[:-1]
        n = len(text)
        callouts = [c for c in self.callouts if c["start"] < c["end"] <= n + 1]
        for c in callouts:
            c["end"] = min(c["end"], n)
        return text, callouts


def _walk_inline(elem: ET.Element, builder: _Builder, *, include_tail: bool = False) -> None:
    if elem.text:
        builder.add(elem.text)
    for child in list(elem):
        name = _local(child.tag)
        if name == "ref":
            ref_text = "".join(child.itertext())
            ref_type = str(child.get("type") or "")
            targets = [t.lstrip("#") for t in str(child.get("target") or "").split() if t.strip("#")]
            if ref_type == "foot" and _FOOT_MARKER_RE.match(clean_text(ref_text)):
                pass  # GROBID placeholder text such as "foot_0" is not document text
            else:
                start, end = builder.add(ref_text)
                if end > start:
                    builder.callouts.append({"start": start, "end": end, "type": ref_type or "other",
                                             "targets": targets, "text": clean_text(ref_text)})
        elif name in {"s", "p"}:  # nested sentence inside another element: keep its text
            _walk_inline(child, builder)
            builder.add(" ")
        elif name in {"lb", "pb"}:
            builder.add(" ")
        elif name == "formula":
            builder.add(" " + "".join(child.itertext()) + " ")
        else:
            _walk_inline(child, builder)
        if child.tail:
            builder.add(child.tail)
    if include_tail and elem.tail:
        builder.add(elem.tail)


def sentence_boundaries(text: str) -> list[re.Match]:
    """The shared sentence rule of the pipeline (slr_core.sentence_boundaries: no break after
    "et al.", "e.g.", "Fig.", initials). Imported here only when a TEI paragraph has no <s>, so
    the Colab runner, which uses this module for the GROBID client only, needs no slr_core."""
    from slr_core import sentence_boundaries as shared  # noqa: PLC0415

    return shared(text)


def _sentence_units_from_p(p: ET.Element) -> list[dict[str, Any]]:
    """Sentences of one <p>/<item>: GROBID <s> when present, otherwise regex split."""
    p_coords = p.get("coords")
    sents = _children(p, "s")
    units: list[dict[str, Any]] = []
    if sents:
        for s in sents:
            b = _Builder()
            _walk_inline(s, b)
            text, callouts = b.finish()
            if text:
                coords = s.get("coords") or None
                units.append({"text": text, "callouts": callouts, "coords": coords,
                              "page": first_page_from_coords(coords) or first_page_from_coords(p_coords),
                              "page_source": "coords" if coords else ("paragraph_coords" if p_coords else None)})
        return units
    b = _Builder()
    _walk_inline(p, b)
    text, callouts = b.finish()
    if not text:
        return []
    bounds: list[tuple[int, int]] = []
    start = 0
    for m in sentence_boundaries(text):
        bounds.append((start, m.start()))
        start = m.end()
    bounds.append((start, len(text)))
    page = first_page_from_coords(p_coords)
    for a, z in bounds:
        seg = text[a:z]
        lead = len(seg) - len(seg.lstrip())
        seg = seg.strip()
        if not seg:
            continue
        a2 = a + lead
        z2 = a2 + len(seg)
        local = [{**c, "start": c["start"] - a2, "end": c["end"] - a2} for c in callouts if c["start"] >= a2 and c["end"] <= z2]
        units.append({"text": seg, "callouts": local, "coords": None, "page": page,
                      "page_source": "paragraph_coords" if page else None})
    return units


def _parse_person(pers: ET.Element) -> dict[str, str]:
    fores = [clean_text(f.text or "") for f in _children(pers, "forename")]
    sur = clean_text("".join(x for s in _children(pers, "surname") for x in s.itertext()))
    return {"forename": " ".join(x for x in fores if x), "surname": sur}


def _year_of(elem: ET.Element | None) -> int | None:
    if elem is None:
        return None
    for date in elem.iter(_T + "date"):
        for val in (date.get("when"), date.text):
            m = re.search(r"(?:18|19|20)\d{2}", str(val or ""))
            if m:
                return int(m.group(0))
    return None


def _parse_biblstruct(bs: ET.Element, index: int) -> dict[str, Any]:
    ref_id = bs.get(_XML_ID) or f"b{index}"
    analytic = next(iter(_children(bs, "analytic")), None)
    monogrs = _children(bs, "monogr")
    monogr = monogrs[0] if monogrs else None
    title = ""
    if analytic is not None:
        title = _all_text(next((t for t in _children(analytic, "title")), None))
    if not title and monogr is not None:
        title = _all_text(next((t for t in _children(monogr, "title") if t.get("level") in {"m", "s", None}), None))
    venue = ""
    if monogr is not None and analytic is not None:
        venue = _all_text(next((t for t in _children(monogr, "title")), None))
    authors: list[dict[str, str]] = []
    holder = analytic if (analytic is not None and _children(analytic, "author")) else monogr
    if holder is not None:
        for author in _children(holder, "author"):
            pers = next((c for c in author.iter(_T + "persName")), None)
            if pers is not None:
                authors.append(_parse_person(pers))
            else:
                org = _all_text(author)
                if org:
                    authors.append({"forename": "", "surname": org})
    doi = arxiv = url = ""
    for idno in bs.iter(_T + "idno"):
        kind = str(idno.get("type") or "").lower()
        val = clean_text(idno.text or "")
        if kind == "doi" and not doi:
            doi = val
        elif kind in {"arxiv", "arxivid"} and not arxiv:
            arxiv = val
        elif kind in {"url"} and not url:
            url = val
    for ptr in bs.iter(_T + "ptr"):
        if not url and ptr.get("target"):
            url = clean_text(ptr.get("target"))
    publisher = _all_text(next(iter(bs.iter(_T + "publisher")), None))
    raw = ""
    for note in bs.iter(_T + "note"):
        if str(note.get("type") or "") == "raw_reference":
            raw = _all_text(note)
    year = _year_of(monogr) or _year_of(bs)
    first = authors[0]["surname"] if authors else ""
    author_year = ""
    if first:
        author_year = f"{first}{' et al.' if len(authors) > 2 else (' and ' + authors[1]['surname'] if len(authors) == 2 else '')}"
        author_year += f" ({year})" if year else ""
    return {
        "ref_id": ref_id,
        "title": title or None,
        "venue": venue or None,
        "authors": [" ".join(x for x in (a["forename"], a["surname"]) if x) for a in authors],
        "first_author_surname": first or None,
        "year": year,
        "author_year": author_year or None,
        "doi": doi or None,
        "arxiv": arxiv or None,
        "url": url or None,
        "publisher": publisher or None,
        "raw_reference": raw or None,
        "status": bs.get("status") or None,
        "page": first_page_from_coords(bs.get("coords")),
    }


def _head_info(div: ET.Element) -> tuple[str | None, str | None, str | None]:
    heads = _children(div, "head")
    if not heads:
        return None, None, None
    head = heads[0]
    return _all_text(head) or None, (head.get("n") or None), head.get("coords") or None


def parse_tei(tei_text: str, *, section_classifier: Callable[[str, str], str] | None = None) -> dict[str, Any]:
    """Parse GROBID TEI into header, ordered text units and the bibliography.

    Each unit is one block of document text (body div, abstract, annex, figure or
    table caption, footnote) with its sentences; every sentence carries its text,
    page (from coordinates when available) and citation callouts with exact
    character offsets.
    """
    root = ET.fromstring(tei_text.encode("utf-8") if isinstance(tei_text, str) else tei_text)
    header = root.find(_T + "teiHeader")
    out: dict[str, Any] = {
        "grobid_version": None, "grobid_when": None, "header": {}, "units": [], "bibliography": {},
        "page_sizes": {}, "language": None,
    }
    if header is not None:
        for app in header.iter(_T + "application"):
            if str(app.get("ident") or "").upper() == "GROBID":
                out["grobid_version"] = app.get("version")
                out["grobid_when"] = app.get("when")
        out["language"] = header.get("{%s}lang" % XML_NS)
        title_el = None
        for t in header.iter(_T + "title"):
            if t.get("level") == "a" and t.get("type") == "main":
                title_el = t
                break
        source = next(iter(header.iter(_T + "sourceDesc")), None)
        doi = ""
        authors: list[str] = []
        if source is not None:
            for idno in source.iter(_T + "idno"):
                if str(idno.get("type") or "").lower() == "doi":
                    doi = clean_text(idno.text or "")
                    break
            analytic = next(iter(source.iter(_T + "analytic")), None)
            if analytic is not None:
                for author in _children(analytic, "author"):
                    pers = next(iter(author.iter(_T + "persName")), None)
                    if pers is not None:
                        p = _parse_person(pers)
                        name = " ".join(x for x in (p["forename"], p["surname"]) if x)
                        if name:
                            authors.append(name)
        abstract_units: list[dict[str, Any]] = []
        abstract_el = next(iter(header.iter(_T + "abstract")), None)
        if abstract_el is not None:
            paras = list(abstract_el.iter(_T + "p"))
            if not paras and _all_text(abstract_el):
                paras = [abstract_el]
            for p in paras:
                abstract_units.extend(_sentence_units_from_p(p))
        keywords = [clean_text("".join(t.itertext())) for t in header.iter(_T + "term")]
        keywords = [k for k in keywords if k and len(k) <= 120]
        out["header"] = {
            "title": _all_text(title_el) or None,
            "doi": doi or None,
            "authors": authors,
            "keywords": list(dict.fromkeys(keywords)),
            "abstract": " ".join(u["text"] for u in abstract_units).strip() or None,
            "date": _year_of(header),
        }
        if abstract_units:
            out["units"].append({"kind": "abstract", "head": "Abstract", "head_n": None, "section_hint": "abstract",
                                 "sentences": abstract_units, "unit_index": 0})
    facs = root.find(_T + "facsimile")
    if facs is not None:
        for surf in _children(facs, "surface"):
            try:
                out["page_sizes"][int(surf.get("n"))] = (float(surf.get("lrx")), float(surf.get("lry")))
            except (TypeError, ValueError):
                continue

    text_el = root.find(_T + "text")
    if text_el is None:
        return out
    classify = section_classifier or (lambda n, h: "unknown")
    labels_by_number: dict[str, str] = {}
    seen_captions: set[str] = set()

    state = {"last_label": "unknown"}

    def _section_for(head: str | None, head_n: str | None, fallback: str) -> str:
        """Section type of a heading; like the classic chunker, an unrecognized heading keeps the last type."""
        label = classify(head_n or "", head or "") if head else "unknown"
        if label == "unknown" and head_n:
            parts = head_n.strip(". ").split(".")
            while len(parts) > 1 and label == "unknown":
                parts = parts[:-1]
                label = labels_by_number.get(".".join(parts), "unknown")
        if label == "unknown":
            label = fallback if fallback != "unknown" else state["last_label"]
        if label != "unknown":
            state["last_label"] = label
            if head_n:
                labels_by_number[head_n.strip(". ")] = label
        return label

    def _add_div(div: ET.Element, kind: str, parent_section: str = "unknown") -> None:
        head, head_n, head_coords = _head_info(div)
        section = _section_for(head, head_n, parent_section) if head else (parent_section if parent_section != "unknown" else state["last_label"])
        sentences: list[dict[str, Any]] = []
        for child in list(div):
            name = _local(child.tag)
            if name == "p":
                sentences.extend(_sentence_units_from_p(child))
            elif name == "list":
                for item in child.iter(_T + "item"):
                    sentences.extend(_sentence_units_from_p(item))
            elif name == "div":
                if sentences:
                    out["units"].append({"kind": kind, "head": head, "head_n": head_n, "head_page": first_page_from_coords(head_coords),
                                         "section_hint": section, "sentences": sentences, "unit_index": len(out["units"])})
                    sentences = []
                _add_div(child, kind, section)
            elif name == "figure":
                _add_figure(child)
            elif name == "note":
                _add_note(child)
        if sentences:
            out["units"].append({"kind": kind, "head": head, "head_n": head_n, "head_page": first_page_from_coords(head_coords),
                                 "section_hint": section, "sentences": sentences, "unit_index": len(out["units"])})

    def _add_figure(fig: ET.Element) -> None:
        is_table = str(fig.get("type") or "") == "table"
        head = _all_text(next(iter(_children(fig, "head")), None))
        label = _all_text(next(iter(_children(fig, "label")), None))
        desc_b = _Builder()
        for desc in _children(fig, "figDesc"):
            _walk_inline(desc, desc_b)
            desc_b.add(" ")
        desc_text, desc_callouts = desc_b.finish()
        prefix = head or (("Table " if is_table else "Figure ") + label if label else "")
        caption = desc_text
        callouts = desc_callouts
        if prefix and not caption.lower().startswith(prefix.lower().rstrip(" .:")):
            sep = " " if prefix.rstrip()[-1:] in {".", ":"} else ": "
            shift = len(prefix) + len(sep)
            caption = f"{prefix}{sep}{caption}".strip() if caption else prefix
            callouts = [{**c, "start": c["start"] + shift, "end": c["end"] + shift} for c in desc_callouts]
        table_text = ""
        if is_table:
            rows = []
            for row in fig.iter(_T + "row"):
                cells = [clean_text("".join(c.itertext())) for c in _children(row, "cell")]
                line = " | ".join(c for c in cells)
                if line.strip(" |"):
                    rows.append(line)
            table_text = " ; ".join(dict.fromkeys(rows))[:4000]
        text = (caption + (" [TABLE] " + table_text if table_text else "")).strip()
        key = re.sub(r"\W+", " ", text.casefold()).strip()[:300]
        if not text or key in seen_captions:
            return
        seen_captions.add(key)
        coords = fig.get("coords")
        if not coords:
            graphic = next(iter(fig.iter(_T + "graphic")), None)
            coords = graphic.get("coords") if graphic is not None else None
        page = first_page_from_coords(coords)
        out["units"].append({"kind": "table" if is_table else "figure", "head": head or None, "head_n": None,
                             "section_hint": "unknown", "unit_index": len(out["units"]), "figure_id": fig.get(_XML_ID),
                             "sentences": [{"text": text, "callouts": callouts, "coords": coords, "page": page,
                                            "page_source": "coords" if page else None}]})

    def _add_note(note: ET.Element) -> None:
        place = str(note.get("place") or "")
        if str(note.get("type") or "") in {"raw_reference", "submission"}:
            return
        sentences: list[dict[str, Any]] = []
        ps = _children(note, "p")
        for p in ps or [note]:
            sentences.extend(_sentence_units_from_p(p))
        if not sentences:
            return
        page = first_page_from_coords(note.get("coords"))
        for s in sentences:
            if not s.get("page") and page:
                s["page"], s["page_source"] = page, "note_coords"
        out["units"].append({"kind": "footnote" if place in {"foot", "margin", "headnote"} else "note",
                             "head": None, "head_n": note.get("n"), "section_hint": "unknown",
                             "unit_index": len(out["units"]), "note_id": note.get(_XML_ID), "sentences": sentences})

    body = text_el.find(_T + "body")
    if body is not None:
        for child in list(body):
            name = _local(child.tag)
            if name == "div":
                _add_div(child, "body")
            elif name == "figure":
                _add_figure(child)
            elif name == "note":
                _add_note(child)
            elif name == "p":
                units = _sentence_units_from_p(child)
                if units:
                    out["units"].append({"kind": "body", "head": None, "head_n": None, "section_hint": "unknown",
                                         "sentences": units, "unit_index": len(out["units"])})
    back = text_el.find(_T + "back")
    if back is not None:
        for child in list(back):
            name = _local(child.tag)
            if name == "div":
                dtype = str(child.get("type") or "")
                if dtype == "references":
                    for i, bs in enumerate(child.iter(_T + "biblStruct")):
                        entry = _parse_biblstruct(bs, i)
                        out["bibliography"][entry["ref_id"]] = entry
                    continue
                kind = {"annex": "annex", "acknowledgement": "acknowledgement", "availability": "back_matter",
                        "funding": "back_matter"}.get(dtype, "back_matter")
                _add_div(child, kind)
            elif name == "figure":
                _add_figure(child)
            elif name == "note":
                _add_note(child)
            elif name == "listBibl":
                for i, bs in enumerate(child.iter(_T + "biblStruct")):
                    entry = _parse_biblstruct(bs, i)
                    out["bibliography"][entry["ref_id"]] = entry
    for i, unit in enumerate(out["units"]):
        unit["unit_index"] = i
    return out


# ---------------------------------------------------------------------------
# Citation layer: GROBID citation callouts placed on the classic chunk text
# ---------------------------------------------------------------------------
# GROBID reads the same text layer as the classic extractor. Chunks and evidence atoms stay
# those of the classic extractor (main); this layer places every reference callout of the TEI
# ("[12]", "Smith et al. (2019)") at its position in the chunk text, with its entry of the
# parsed reference list. A callout is found by its marker together with the text around it,
# compared on folded text (a-z and 0-9 only), which ignores line breaks, hyphenation,
# ligatures, spacing and punctuation. Numeric markers that the TEI does not carry at that place
# (a sentence GROBID did not keep, a column break inside the context) are added from the
# paper's own number -> reference map, which is built from GROBID's linked callouts only.
CITATION_LAYER_VERSION = "ctipedia_grobid_citation_layer_v1_0"
CITATION_CONTEXT_CHARS = 24    # folded characters of context on each side of a marker
CITATION_MIN_SIDE_CHARS = 16   # one-sided match (the other side is broken by a page or column break)
CITATION_MIN_KEY_CHARS = 20    # shortest key accepted for a two-sided match
NUMERIC_STYLE_MIN_SHARE = 0.8  # share of numeric markers before reference numbers are used
_SINGLE_NUMBER_MARKER_RE = re.compile(r"^[\[(]?\s*(\d{1,4})\s*[\]),;.]?$")
_NUMERIC_MARKER_RE = re.compile(r"^[\[\]()\d\s,;.–—-]+$")
_BRACKET_GROUP_RE = re.compile(r"\[(\s*\d{1,4}(?:\s*[,;–—-]\s*\d{1,4})*\s*)\]")
_GROUP_NUMBER_RE = re.compile(r"\d{1,4}")
_RANGE_RE = re.compile(r"(\d{1,4})\s*[\u2013\u2014-]\s*(\d{1,4})")


def fold_with_map(text: str | None) -> tuple[str, list[int]]:
    """Lower-case a-z0-9 of ``text`` and, for every folded character, its index in ``text``."""
    out: list[str] = []
    index: list[int] = []
    for i, ch in enumerate(text or ""):
        if ch.isascii():
            if ch.isalnum():
                out.append(ch.lower())
                index.append(i)
            continue
        for d in unicodedata.normalize("NFKD", ch).encode("ascii", "ignore").decode("ascii").lower():
            if d.isalnum():
                out.append(d)
                index.append(i)
    return "".join(out), index


def tei_citation_callouts(doc: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Every reference callout (type "bibr") of the TEI that points to a parsed reference, with
    its folded marker and the folded text before and after it (within its unit, across sentences)."""
    bib = doc.get("bibliography") or {}
    out: list[dict[str, Any]] = []
    stats = {"tei_bibr_callouts": 0, "tei_callouts_without_target": 0}
    for unit in doc.get("units") or []:
        sents = unit.get("sentences") or []
        folded = [fold_with_map(s.get("text")) for s in sents]
        offsets, pos = [], 0
        for f, _ in folded:
            offsets.append(pos)
            pos += len(f)
        stream = "".join(f for f, _ in folded)
        for si, sent in enumerate(sents):
            fmap = folded[si][1]
            for c in sent.get("callouts") or []:
                if c.get("type") != "bibr":
                    continue
                stats["tei_bibr_callouts"] += 1
                targets = [t for t in c.get("targets") or [] if t in bib]
                if not targets:
                    stats["tei_callouts_without_target"] += 1
                    continue
                fs, fe = bisect_left(fmap, int(c["start"])), bisect_left(fmap, int(c["end"]))
                if fe <= fs:
                    continue  # a marker without letters or digits ("*")
                a, b = offsets[si] + fs, offsets[si] + fe
                out.append({"targets": targets, "tei_text": clean_text(c.get("text")), "marker": stream[a:b],
                            "left": stream[max(0, a - CITATION_CONTEXT_CHARS):a], "right": stream[b:b + CITATION_CONTEXT_CHARS],
                            "page": sent.get("page"), "unit_kind": unit.get("kind")})
    return out, stats


def reference_number_map(callouts: list[dict[str, Any]]) -> tuple[dict[int, str], dict[str, Any]]:
    """Reference number -> reference id of a paper with numeric citations, from GROBID's own links.

    Only single-number markers vote ("[18]", "18", "[2,", "3]"). A number with votes for two
    references, or a reference voted for by two numbers, is left out. Papers whose markers are
    not mostly numeric get no map (author-year styles).
    """
    votes: dict[int, Counter] = defaultdict(Counter)
    numeric = 0
    for co in callouts:
        text = str(co.get("tei_text") or "").strip()
        if text and _NUMERIC_MARKER_RE.match(text) and any(ch.isdigit() for ch in text):
            numeric += 1
        m = _SINGLE_NUMBER_MARKER_RE.match(text)
        if m and int(m.group(1)) >= 1 and len(co.get("targets") or []) == 1:
            votes[int(m.group(1))][co["targets"][0]] += 1
    share = numeric / len(callouts) if callouts else 0.0
    mapping = {n: next(iter(c)) for n, c in votes.items() if len(c) == 1}
    by_target = Counter(mapping.values())
    mapping = {n: t for n, t in mapping.items() if by_target[t] == 1}
    stats = {"numeric_marker_share": round(share, 4), "reference_numbers_mapped": len(mapping),
             "reference_number_conflicts": sum(1 for c in votes.values() if len(c) > 1) + sum(1 for v in by_target.values() if v > 1)}
    return (mapping if share >= NUMERIC_STYLE_MIN_SHARE else {}), stats


def _unique_find(hay: str, key: str) -> int:
    """Position of the only occurrence of ``key`` in ``hay``; -1 none, -2 more than one."""
    i = hay.find(key)
    if i < 0:
        return -1
    return -2 if hay.find(key, i + 1) >= 0 else i


def _marker_span(text: str, start: int, end: int, tei_text: str) -> tuple[int, int]:
    """Widen [start, end) (letters/digits of the marker) to the marker as GROBID printed it
    ("[18]" instead of "18") when exactly that string covers the span in the chunk text."""
    if tei_text:
        j = text.find(tei_text, max(0, end - len(tei_text)), start + len(tei_text))
        if 0 <= j <= start and j + len(tei_text) >= end:
            return j, j + len(tei_text)
    return start, end


def place_citations_on_chunks(doc: dict[str, Any], chunks: list[dict[str, Any]]) -> tuple[dict[str, list[dict[str, Any]]], dict[str, Any]]:
    """Citation callouts of the TEI placed on classic chunk texts.

    Returns ({chunk_id: [callout, ...]}, stats). A callout has start/end in the chunk text,
    ``text`` = chunk_text[start:end], ``targets`` (reference ids of doc["bibliography"]),
    ``tei_text`` and ``match``:
      context          marker with folded text on both sides
      left_context     marker with the text before it (the text after it is broken by a page or
      right_context    column break, a running head or a footnote; or the reverse)
      reference_number numeric marker of the chunk ("[18]", "[2, 7]") mapped by reference_number_map
      reference_number_range  a member of a range such as "[10-14]" (11, 12, 13), placed on the range
    A key that occurs twice in one chunk is not used there; a position claimed by two different
    references is dropped. With a number map, every mapped reference of doc["bibliography"] gets
    its ``reference_number``.
    """
    callouts, stats = tei_citation_callouts(doc)
    numbers, number_stats = reference_number_map(callouts)
    folded = [(str(chunk.get("chunk_id")), str(chunk.get("text") or ""), *fold_with_map(chunk.get("text"))) for chunk in chunks]
    placed: dict[str, dict[tuple[int, int], dict[str, Any]]] = {cid: {} for cid, *_ in folded}
    conflicts: set[tuple[str, int, int]] = set()
    best_method: list[str | None] = []
    ambiguous = 0
    rank = {"context": 0, "left_context": 1, "right_context": 2}
    for co in callouts:
        left, marker, right = co["left"], co["marker"], co["right"]
        variants = []
        if len(left) + len(marker) + len(right) >= CITATION_MIN_KEY_CHARS:
            variants.append(("context", left + marker + right, len(left)))
        if len(left) >= CITATION_MIN_SIDE_CHARS:
            variants.append(("left_context", left + marker, len(left)))
        if len(right) >= CITATION_MIN_SIDE_CHARS:
            variants.append(("right_context", marker + right, 0))
        best: str | None = None
        for cid, text, ftext, fmap in folded:
            for method, key, offset in variants:
                pos = _unique_find(ftext, key)
                if pos == -1:
                    continue
                if pos == -2:
                    ambiguous += 1
                    break  # repeated text in this chunk: a shorter key would be even less certain
                fs = pos + offset
                start, end = _marker_span(text, fmap[fs], fmap[fs + len(marker) - 1] + 1, co["tei_text"])
                old = placed[cid].get((start, end))
                if old is None:
                    placed[cid][(start, end)] = {"start": start, "end": end, "type": "bibr", "targets": list(co["targets"]),
                                                 "text": text[start:end], "tei_text": co["tei_text"], "match": method}
                elif set(old["targets"]) != set(co["targets"]):
                    conflicts.add((cid, start, end))
                if best is None or rank[method] < rank[best]:
                    best = method
                break
        best_method.append(best)
    for cid, start, end in conflicts:
        placed[cid].pop((start, end), None)
    by_number = by_range = 0
    implied: dict[str, list[dict[str, Any]]] = {cid: [] for cid, *_ in folded}
    for cid, text, _, _ in folded if numbers else []:
        slot = placed[cid]
        spans = list(slot)
        for group in _BRACKET_GROUP_RE.finditer(text):
            base = group.start(1)
            # all or nothing per bracket: "[0, 1]" (an interval) is no citation when 0 maps to nothing
            todo = []
            for num in _GROUP_NUMBER_RE.finditer(group.group(1)):
                start, end = base + num.start(), base + num.end()
                if not any(s < end and start < e for s, e in spans):
                    todo.append((start, end, numbers.get(int(num.group(0)))))
            if any(target is None for _, _, target in todo):
                continue
            for start, end, target in todo:
                slot[(start, end)] = {"start": start, "end": end, "type": "bibr", "targets": [target],
                                      "text": text[start:end], "tei_text": None, "match": "reference_number"}
                spans.append((start, end))
                by_number += 1
            # "[10-14]": GROBID links 10, 11, ..., 14; the text prints only 10 and 14
            for rng in _RANGE_RE.finditer(group.group(1)):
                low, high = int(rng.group(1)), int(rng.group(2))
                if not 1 < high - low <= 20 or numbers.get(low) is None or numbers.get(high) is None:
                    continue
                start, end = base + rng.start(), base + rng.end()
                for n in range(low + 1, high):
                    if numbers.get(n):
                        implied[cid].append({"start": start, "end": end, "type": "bibr", "targets": [numbers[n]],
                                             "text": text[start:end], "tei_text": None, "match": "reference_number_range"})
                        by_range += 1
    per_chunk: dict[str, list[dict[str, Any]]] = {}
    for cid, *_ in folded:
        items = list(placed[cid].values()) + implied[cid]
        if items:
            per_chunk[cid] = sorted(items, key=lambda c: (c["start"], c["end"], c["targets"]))
    for n, ref in numbers.items():  # numeric citation style: every reference knows its number
        doc["bibliography"][ref]["reference_number"] = n
    by_number_targets = {t for items in per_chunk.values() for c in items if c["match"].startswith("reference_number") for t in c["targets"]}
    recovered = sum(1 for co, best in zip(callouts, best_method) if best is None and set(co["targets"]) & by_number_targets)
    methods = Counter(m for m in best_method if m)
    on_chunks = sum(methods.values()) + recovered
    stats.update({
        "citation_layer_version": CITATION_LAYER_VERSION,
        "tei_callouts": len(callouts),
        "callouts_placed_by_context": sum(methods.values()),
        "placed_by_method": dict(sorted(methods.items())),
        "callouts_recovered_by_number": recovered,
        "callouts_on_chunks": on_chunks,
        "callouts_on_chunks_share": round(on_chunks / len(callouts), 4) if callouts else None,
        "callouts_not_on_chunks": len(callouts) - on_chunks,
        "ambiguous_in_chunk": ambiguous,
        "conflicts_dropped": len(conflicts),
        "reference_number_callouts": by_number,
        "reference_range_members": by_range,
        **number_stats,
        "chunk_callouts": sum(len(v) for v in per_chunk.values()),
        "cited_references": len({t for items in per_chunk.values() for c in items for t in c["targets"]}),
    })
    return per_chunk, stats


# ---------------------------------------------------------------------------
# Bibliography -> corpus, identity, abstract
# ---------------------------------------------------------------------------

def match_bibliography_to_corpus(bibliography: dict[str, dict[str, Any]], corpus_index: Any) -> int:
    """Annotate reference entries that are themselves corpus records (DOI, exact or near-exact title)."""
    matched = 0
    if corpus_index is None:
        return 0
    for entry in bibliography.values():
        dois = [entry["doi"]] if entry.get("doi") else []
        hit = corpus_index.match(dois, entry.get("title"), entry.get("year"))
        if hit:
            entry["corpus_record_id"] = hit.get("record_id")
            entry["corpus_match_method"] = hit.get("method")
            entry["corpus_match_score"] = hit.get("score")
            entry["corpus_status"] = hit.get("status")
            matched += 1
    return matched


def load_corpus_index(master_jsonl: str | Path | None, fuzzy_threshold: float = 0.95) -> Any:
    if not master_jsonl or not Path(master_jsonl).exists():
        return None
    from citation_chasing_core import CorpusIndex  # noqa: PLC0415 - shared normalisation (Phase 0 rules)

    rows: list[dict[str, Any]] = []
    with Path(master_jsonl).open("r", encoding="utf-8-sig") as fh:
        for line in fh:
            if line.strip():
                rows.append(json.loads(line))
    return CorpusIndex(rows, fuzzy_threshold=fuzzy_threshold)


def identity_check(doc: dict[str, Any], record: dict[str, Any]) -> dict[str, Any]:
    """Compare the TEI header with the record. Only a DOI conflict is treated as a mismatch.

    title_match: similarity >= 0.85, or one normalized title (>= 20 characters) contains the
    other (record title without the subtitle that the PDF prints, or the reverse).
    """
    from citation_chasing_core import normalize_doi, normalize_title, title_similarity  # noqa: PLC0415

    hdr = doc.get("header") or {}
    rec_doi = normalize_doi(record.get("doi"))
    tei_doi = normalize_doi(hdr.get("doi"))
    sim = round(title_similarity(record.get("title"), hdr.get("title")), 4) if hdr.get("title") and record.get("title") else None
    na, nb = normalize_title(record.get("title")), normalize_title(hdr.get("title"))
    contained = bool(na and nb and min(len(na), len(nb)) >= 20 and (na in nb or nb in na))
    if rec_doi and tei_doi:
        status = "doi_match" if rec_doi == tei_doi else "doi_mismatch"
    elif sim is None:
        status = "unknown"
    elif sim >= 0.85 or contained:
        status = "title_match"
    elif sim >= 0.5:
        status = "title_partial"
    else:
        status = "title_mismatch_check"
    return {"identity_status": status, "tei_title": hdr.get("title"), "tei_doi": hdr.get("doi"),
            "title_similarity": sim, "title_contained": contained, "record_doi": record.get("doi") or None}


def abstract_status(text: str | None) -> str:
    value = clean_text(text)
    if not value:
        return "missing"
    if ABSTRACT_PLACEHOLDER_RE.match(value):
        return "placeholder"
    if value.startswith(("…", "...")) or len(value) < 200:
        return "truncated_or_short"
    return "present"


# ---------------------------------------------------------------------------
# CLI for inspection
# ---------------------------------------------------------------------------

def _summary(doc: dict[str, Any]) -> dict[str, Any]:
    units = doc.get("units") or []
    sentences = [s for u in units for s in u.get("sentences") or []]
    callouts = [c for s in sentences for c in s.get("callouts") or []]
    return {
        "grobid_version": doc.get("grobid_version"),
        "title": (doc.get("header") or {}).get("title"),
        "doi": (doc.get("header") or {}).get("doi"),
        "abstract_chars": len((doc.get("header") or {}).get("abstract") or ""),
        "keywords": (doc.get("header") or {}).get("keywords"),
        "units_by_kind": {k: sum(1 for u in units if u["kind"] == k) for k in sorted({u["kind"] for u in units})},
        "sections": sorted({u["section_hint"] for u in units}),
        "sentences": len(sentences),
        "sentences_with_coords": sum(1 for s in sentences if s.get("coords")),
        "text_chars": sum(len(s["text"]) for s in sentences),
        "callouts": len(callouts),
        "bibr_callouts": sum(1 for c in callouts if c["type"] == "bibr"),
        "bibr_callouts_with_target": sum(1 for c in callouts if c["type"] == "bibr" and c["targets"]),
        "bibliography_entries": len(doc.get("bibliography") or {}),
        "bibliography_with_doi": sum(1 for b in (doc.get("bibliography") or {}).values() if b.get("doi")),
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tei", required=True, help="GROBID TEI file to inspect")
    ap.add_argument("--units", action="store_true", help="print every unit with its first sentence")
    args = ap.parse_args(argv)
    try:
        from slr_core import _infer_xml_section_hint as classifier  # noqa: PLC0415
    except Exception:  # noqa: BLE001 - inspection works without the pipeline vocabulary
        classifier = None
    doc = parse_tei(Path(args.tei).read_text(encoding="utf-8"), section_classifier=classifier)
    print(f"{GROBID_CORE_VERSION}  expects GROBID {GROBID_EXPECTED_VERSION}  params_hash={params_hash()}")
    print(json.dumps(_summary(doc), indent=2, ensure_ascii=False))
    if args.units:
        for u in doc["units"]:
            first = (u["sentences"][0]["text"] if u["sentences"] else "")[:100]
            print(f"[{u['unit_index']:03d}] {u['kind']:<15} {u['section_hint']:<18} {str(u.get('head') or '')[:40]:<40} {first}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
