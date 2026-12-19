#!/usr/bin/env python3
"""CTIpedia citation chasing core (backward / forward snowballing).

Library module used by ``phase2b_citation_chasing.py``. It has no side effects at
import time and needs only ``requests`` at runtime (the offline selftest injects a
fake transport and needs nothing beyond the standard library).

What lives here
---------------
- Normalisation that mirrors Phase 0 (``normalize_title`` / ``normalize_doi``), so
  deduplication here and identity matching in Phase 0 agree.
- ``CachedHttp``: every API answer is cached on disk, keyed without secrets. Re-runs
  are free, interruptible and reproducible (``offline=True`` replays the cache only).
  429/5xx are retried with backoff and Retry-After is honoured.
- Thin clients for OpenAlex, Semantic Scholar Graph API, Crossref and a local GROBID.
- A GROBID TEI parser for ``/api/processReferences`` output.
- ``CandidateRegistry``: merges observations from all indexes into one candidate per
  work (DOI > OpenAlex ID > S2 paperId > arXiv > guarded title match).
- ``CorpusIndex``: deduplication against the full corpus, including excluded records.
- Indirect signals: co-citation within the seed set (``cited_by_n_seeds``), citing
  several seeds (``cites_n_seeds``) and bibliographic coupling via OpenAlex
  ``referenced_works``.
- Grey-literature clustering of references that no index resolves.
- A BibTeX writer whose output round-trips through Phase 0's parser.

Methodological frame: TARCiS (Hirt et al., 2024, BMJ, doi:10.1136/bmj-2023-078384)
and Wohlin (2014). See protocol/Citation_Chasing_Protocol_v1.md.
"""
from __future__ import annotations

import hashlib
import html
import json
import math
import re
import threading
import time
import unicodedata
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from datetime import datetime, timezone
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Callable, Iterable
from urllib.parse import quote, urlparse

CC_VERSION = "ctipedia_citation_chasing_v1_2"

OA_BASE = "https://api.openalex.org"
S2_BASE = "https://api.semanticscholar.org/graph/v1"
CR_BASE = "https://api.crossref.org/works"

OA_SELECT = (
    "id,doi,title,display_name,publication_year,type,primary_location,"
    "authorships,abstract_inverted_index,referenced_works,cited_by_count,ids"
)
S2_NODE_FIELDS = "paperId,externalIds,title,year,venue,journal,abstract,authors,publicationTypes"
S2_SEED_FIELDS = "paperId,externalIds,title,year,referenceCount,citationCount"
CR_SELECT = "DOI,title,issued,type,container-title,author,score"

# Never part of a cache key, never written to disk or logs.
REDACT_PARAMS = {"api_key", "apikey", "mailto", "email"}  # apikey: IEEE Xplore; email: Unpaywall (fulltext_acquisition)
INDEX_PRIORITY = {"openalex": 0, "s2": 1, "crossref": 2, "grobid": 3}


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def short_hash(text: str, n: int = 12) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:n]


def clean_text(value: Any) -> str | None:
    if value is None:
        return None
    text = re.sub(r"\s+", " ", str(value)).strip()
    return text or None


# ---------------------------------------------------------------------------
# Normalisation (mirrors phase0_prepare_corpus.py; the selftest asserts equality)
# ---------------------------------------------------------------------------

def decode_excel_xml_escapes(text: str) -> str:
    out = str(text or "")
    pat = re.compile(r"_x([0-9A-Fa-f]{4})_")
    for _ in range(4):
        new = pat.sub(lambda m: chr(int(m.group(1), 16)), out)
        if new == out:
            break
        out = new
    return out


def ascii_fold(text: Any) -> str:
    value = decode_excel_xml_escapes(str(text or ""))
    value = unicodedata.normalize("NFKD", value)
    return value.encode("ascii", "ignore").decode("ascii")


def strip_latex(text: Any) -> str:
    s = str(text or "")
    s = re.sub(r"\\(?:textit|textbf|emph|mathrm|mathbf|operatorname)\s*\{([^{}]*)\}", r"\1", s)
    s = re.sub(r"\\[\"'`^~=\.uvHckbdtr]\s*\{?([A-Za-z])\}?", r"\1", s)
    s = re.sub(r"\\[A-Za-z]+\*?(?:\[[^\]]*\])?", " ", s)
    return s.replace("{", "").replace("}", "")


def normalize_title(text: Any) -> str:
    s = ascii_fold(strip_latex(text)).lower()
    return " ".join(re.findall(r"[a-z0-9]+", s))


def normalize_doi(value: Any) -> str:
    """Phase-0 DOI normalisation plus NFKC (repairs ligature-corrupted DOIs)."""
    s = unicodedata.normalize("NFKC", str(value or "")).strip().lower()
    s = re.sub(r"^https?://(?:dx\.)?doi\.org/", "", s)
    s = re.sub(r"^doi\s*:\s*", "", s)
    s = s.rstrip(" .;,")
    return s if re.match(r"^10\.\d{3,9}/\S+$", s) else ""


def normalize_arxiv(value: Any) -> str:
    s = str(value or "").strip().lower()
    s = re.sub(r"^(arxiv:)", "", s)
    s = re.sub(r"v\d+$", "", s)
    return s


def parse_year(value: Any) -> int | None:
    m = re.search(r"(?:18|19|20)\d{2}", str(value or ""))
    return int(m.group(0)) if m else None


def years_compatible(a: int | None, b: int | None, tol: int = 1) -> bool:
    if a is None or b is None:
        return True
    return abs(int(a) - int(b)) <= tol


def title_similarity(a: Any, b: Any) -> float:
    na, nb = normalize_title(a), normalize_title(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    return SequenceMatcher(None, na, nb).ratio()


def surname_of(name: Any) -> str:
    s = clean_text(name) or ""
    if "," in s:
        s = s.split(",", 1)[0]
    else:
        parts = s.split()
        s = parts[-1] if parts else ""
    return normalize_title(s).replace(" ", "")


def surnames(authors: Iterable[Any] | None) -> set[str]:
    return {sn for sn in (surname_of(a) for a in (authors or [])) if len(sn) >= 2}


def oa_short(value: Any) -> str:
    s = str(value or "").strip()
    m = re.search(r"(W\d+)$", s, flags=re.I)
    return m.group(1).upper() if m else ""


def reconstruct_abstract(inverted: dict[str, list[int]] | None) -> str | None:
    if not inverted:
        return None
    positions: list[tuple[int, str]] = []
    for word, idxs in inverted.items():
        for i in idxs or []:
            positions.append((int(i), word))
    if not positions:
        return None
    positions.sort()
    return clean_text(" ".join(w for _, w in positions))


# ---------------------------------------------------------------------------
# HTTP with disk cache, throttling and retries
# ---------------------------------------------------------------------------

class CacheMiss(Exception):
    """Offline mode and no cached answer."""


class HttpError(Exception):
    def __init__(self, status: int, url: str, detail: str = ""):
        super().__init__(f"HTTP {status} for {url} {detail}".strip())
        self.status = status
        self.url = url


# transport(method, url, params, headers, files, data, timeout) -> (status, headers, text)
Transport = Callable[[str, str, dict, dict, Any, Any, float], tuple[int, dict, str]]


def requests_transport() -> Transport:
    import requests  # imported lazily so the offline selftest needs no third-party package

    session = requests.Session()

    def _transport(method, url, params, headers, files, data, timeout):
        resp = session.request(method, url, params=params, headers=headers, files=files, data=data, timeout=timeout)
        return resp.status_code, dict(resp.headers), resp.text

    return _transport


DEFAULT_INTERVALS = {
    "api.openalex.org": 0.12,          # keyless limit is 10 req/s
    "api.semanticscholar.org": 1.2,    # keyed limit is 1 req/s (1.05 s still drew 429s); keyless is a shared pool
    "api.crossref.org": 0.25,
    "api.springernature.com": 0.7,     # 100 requests per minute
    "ieeexploreapi.ieee.org": 0.25,
    "api.elsevier.com": 0.15,
}


class CachedHttp:
    def __init__(
        self,
        cache_dir: Path,
        *,
        transport: Transport | None = None,
        offline: bool = False,
        refresh: bool = False,
        intervals: dict[str, float] | None = None,
        max_retries: int = 6,
        backoff_base: float = 2.0,
        backoff_cap: float = 120.0,
        user_agent: str = f"CTIpedia-citation-chasing/{CC_VERSION}",
        sleep: Callable[[float], None] = time.sleep,
        secrets: Iterable[str] = (),
        log: Callable[[str], None] | None = None,
    ):
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self._transport = transport
        self.offline = offline
        self.refresh = refresh
        self.intervals = dict(DEFAULT_INTERVALS)
        self.intervals.update(intervals or {})
        self.max_retries = max_retries
        self.backoff_base = backoff_base
        self.backoff_cap = backoff_cap
        self.user_agent = user_agent
        self.sleep = sleep
        self.secrets = [s for s in secrets if s]
        self.log = log or (lambda msg: None)
        self._last: dict[str, float] = {}
        self._locks: dict[str, threading.Lock] = defaultdict(threading.Lock)
        self.stats: Counter = Counter()

    @property
    def transport(self) -> Transport:
        if self._transport is None:
            self._transport = requests_transport()
        return self._transport

    def redact(self, text: str) -> str:
        out = str(text)
        for s in self.secrets:
            out = out.replace(s, "<redacted>")
        return out

    def _cache_key(self, method: str, url: str, params: dict | None, body_fingerprint: str | None) -> str:
        p = {k: str(v) for k, v in sorted((params or {}).items()) if k not in REDACT_PARAMS}
        raw = json.dumps([method.upper(), url, p, body_fingerprint], sort_keys=True)
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def _throttle(self, host: str) -> None:
        interval = self.intervals.get(host, 0.0)
        if interval <= 0:
            return
        with self._locks[host]:
            wait = self._last.get(host, 0.0) + interval - time.monotonic()
            if wait > 0:
                self.sleep(wait)
            self._last[host] = time.monotonic()

    def request(
        self,
        method: str,
        url: str,
        *,
        params: dict | None = None,
        headers: dict | None = None,
        files: Any = None,
        data: Any = None,
        timeout: float = 60.0,
        body_fingerprint: str | None = None,
        namespace: str = "http",
        use_cache: bool = True,
        cache_statuses: tuple[int, ...] = (200, 204, 400, 404),
        max_retries: int | None = None,
    ) -> dict[str, Any]:
        host = urlparse(url).netloc
        key = self._cache_key(method, url, params, body_fingerprint)
        path = self.cache_dir / namespace / key[:2] / f"{key}.json"
        if use_cache and not self.refresh and path.exists():
            self.stats[f"cache_hit:{host}"] += 1
            return json.loads(path.read_text(encoding="utf-8")) | {"from_cache": True}
        if self.offline:
            self.stats[f"cache_miss_offline:{host}"] += 1
            raise CacheMiss(self.redact(f"{method} {url} {params or ''}"))

        hdrs = {"User-Agent": self.user_agent}
        hdrs.update(headers or {})
        attempt = 0
        status, rhdrs, text = 0, {}, ""
        while True:
            self._throttle(host)
            try:
                status, rhdrs, text = self.transport(method, url, params or {}, hdrs, files, data, timeout)
                self.stats[f"request:{host}"] += 1
            except Exception as exc:  # connection errors, timeouts
                status, rhdrs, text = 0, {}, f"{type(exc).__name__}: {exc}"
                self.stats[f"transport_error:{host}"] += 1
            retryable = status == 0 or status == 429 or status >= 500
            if not retryable or attempt >= (self.max_retries if max_retries is None else max_retries):
                break
            retry_after = None
            for k, v in (rhdrs or {}).items():
                if k.lower() == "retry-after":
                    try:
                        retry_after = float(v)
                    except (TypeError, ValueError):
                        retry_after = None
            wait = retry_after if retry_after is not None else min(self.backoff_cap, self.backoff_base ** attempt)
            self.stats[f"retry:{host}:{status}"] += 1
            self.log(f"[http] {host} status={status} retry {attempt + 1} in {wait:.1f}s")
            self.sleep(wait)
            attempt += 1

        record = {
            "method": method.upper(),
            "url": url,
            "params": {k: v for k, v in sorted((params or {}).items()) if k not in REDACT_PARAMS},
            "status": status,
            "retrieved_utc": utc_now(),
            "text": text,
        }
        if status == 0:
            raise HttpError(0, self.redact(url), self.redact(text)[:300])
        if use_cache and status in cache_statuses:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(self.redact(json.dumps(record, ensure_ascii=False)), encoding="utf-8")
            tmp.replace(path)
        return record | {"from_cache": False}

    def get_json(self, url: str, *, params: dict | None = None, headers: dict | None = None,
                 namespace: str = "http", timeout: float = 60.0) -> tuple[int, Any, str]:
        rec = self.request("GET", url, params=params, headers=headers, namespace=namespace, timeout=timeout)
        status = int(rec["status"])
        body = None
        if status == 200 and rec.get("text"):
            try:
                body = json.loads(rec["text"])
            except json.JSONDecodeError:
                body = None
        return status, body, rec.get("retrieved_utc") or ""


# ---------------------------------------------------------------------------
# Node builders: one common shape per index
# ---------------------------------------------------------------------------

def node_from_openalex(w: dict[str, Any]) -> dict[str, Any]:
    loc = w.get("primary_location") or {}
    src = loc.get("source") or {}
    authors = []
    for a in (w.get("authorships") or [])[:60]:
        name = ((a or {}).get("author") or {}).get("display_name") or (a or {}).get("raw_author_name")
        if name:
            authors.append(name)
    return {
        "index": "openalex",
        "oa_id": oa_short(w.get("id")),
        "s2_id": "",
        "doi": normalize_doi(w.get("doi")),
        "arxiv": "",
        "title": clean_text(w.get("title") or w.get("display_name")),
        "year": parse_year(w.get("publication_year")),
        "type": clean_text(w.get("type")),
        "venue": clean_text(src.get("display_name")),
        "authors": authors,
        "abstract": reconstruct_abstract(w.get("abstract_inverted_index")),
        "referenced_works": [oa_short(x) for x in (w.get("referenced_works") or []) if oa_short(x)],
        "cited_by_count": w.get("cited_by_count"),
        "url": clean_text(loc.get("landing_page_url")),
    }


def node_from_s2(p: dict[str, Any]) -> dict[str, Any]:
    ext = p.get("externalIds") or {}
    journal = p.get("journal") or {}
    return {
        "index": "s2",
        "oa_id": "",
        "s2_id": clean_text(p.get("paperId")) or "",
        "doi": normalize_doi(ext.get("DOI")),
        "arxiv": normalize_arxiv(ext.get("ArXiv")),
        "title": clean_text(p.get("title")),
        "year": parse_year(p.get("year")),
        "type": ",".join(p.get("publicationTypes") or []) or None,
        "venue": clean_text(p.get("venue") or journal.get("name")),
        "authors": [a.get("name") for a in (p.get("authors") or []) if a and a.get("name")],
        "abstract": clean_text(p.get("abstract")),
        "referenced_works": [],
        "cited_by_count": None,
        "url": None,
    }


def node_from_crossref(item: dict[str, Any]) -> dict[str, Any]:
    titles = item.get("title") or []
    cont = item.get("container-title") or []
    issued = ((item.get("issued") or {}).get("date-parts") or [[None]])[0]
    authors = []
    for a in item.get("author") or []:
        name = " ".join(x for x in [a.get("given"), a.get("family")] if x) or a.get("name")
        if name:
            authors.append(name)
    return {
        "index": "crossref",
        "oa_id": "",
        "s2_id": "",
        "doi": normalize_doi(item.get("DOI")),
        "arxiv": "",
        "title": clean_text(titles[0] if titles else None),
        "year": parse_year(issued[0] if issued else None),
        "type": clean_text(item.get("type")),
        "venue": clean_text(cont[0] if cont else None),
        "authors": authors,
        "abstract": None,
        "referenced_works": [],
        "cited_by_count": None,
        "url": None,
    }


# ---------------------------------------------------------------------------
# API clients
# ---------------------------------------------------------------------------

class OpenAlexClient:
    def __init__(self, http: CachedHttp, *, api_key: str | None = None, mailto: str | None = None, per_page: int = 100):
        self.http = http
        self.api_key = api_key or None
        self.mailto = mailto or None
        self.per_page = max(1, min(int(per_page), 100))
        self._id_filter = "ids.openalex"
        self.batch_errors: list[str] = []

    def _params(self, extra: dict[str, Any]) -> dict[str, Any]:
        p = dict(extra)
        if self.api_key:
            p["api_key"] = self.api_key
        if self.mailto:
            p["mailto"] = self.mailto
        return p

    def _get(self, url: str, params: dict[str, Any]) -> tuple[int, Any, str]:
        status, body, when = self.http.get_json(url, params=self._params(params), namespace="openalex")
        if status not in (200, 404):
            raise HttpError(status, url)
        return status, body, when

    def work_by_doi(self, doi: str) -> dict[str, Any] | None:
        d = normalize_doi(doi)
        if not d:
            return None
        status, body, _ = self._get(f"{OA_BASE}/works/doi:{quote(d, safe='/')}", {"select": OA_SELECT})
        return body if status == 200 else None

    def work(self, oa_id: str) -> dict[str, Any] | None:
        status, body, _ = self._get(f"{OA_BASE}/works/{oa_short(oa_id)}", {"select": OA_SELECT})
        return body if status == 200 else None

    def works_by_ids(self, ids: Iterable[str]) -> dict[str, dict[str, Any]]:
        wanted = sorted({oa_short(i) for i in ids if oa_short(i)}, key=lambda x: int(x[1:]))
        out: dict[str, dict[str, Any]] = {}
        for start in range(0, len(wanted), 100):
            chunk = wanted[start:start + 100]
            params = {"filter": f"{self._id_filter}:{'|'.join(chunk)}", "per-page": 100, "select": OA_SELECT}
            try:
                try:
                    _, body, _ = self._get(f"{OA_BASE}/works", params)
                except HttpError as exc:
                    if exc.status == 400 and self._id_filter == "ids.openalex":
                        self._id_filter = "openalex"
                        params["filter"] = f"openalex:{'|'.join(chunk)}"
                        _, body, _ = self._get(f"{OA_BASE}/works", params)
                    else:
                        raise
            except (HttpError, CacheMiss) as exc:
                # Keep the other chunks; the caller reports these as errors.
                self.batch_errors.append(f"chunk {start // 100 + 1} ({chunk[0]}..{chunk[-1]}): {exc}")
                continue
            for w in (body or {}).get("results") or []:
                sid = oa_short(w.get("id"))
                if sid:
                    out[sid] = w
        return out

    def abstracts_by_dois(self, dois: Iterable[str]) -> dict[str, str]:
        """DOI -> reconstructed abstract, for works OpenAlex has an abstract for (list calls, 100 per call)."""
        wanted = sorted({normalize_doi(d) for d in dois if normalize_doi(d)})
        # Characters with a meaning in OpenAlex filter syntax go through single-work lookups instead.
        batchable = [d for d in wanted if not re.search(r"[,|:;<>]", d)]
        out: dict[str, str] = {}
        for start in range(0, len(batchable), 50):
            chunk = batchable[start:start + 50]
            params = {"filter": f"doi:{'|'.join(chunk)}", "per-page": 100, "select": "id,doi,abstract_inverted_index"}
            try:
                _, body, _ = self._get(f"{OA_BASE}/works", params)
            except (HttpError, CacheMiss) as exc:
                self.batch_errors.append(f"abstract chunk {start // 50 + 1}: {exc}")
                continue
            for w in (body or {}).get("results") or []:
                d = normalize_doi(w.get("doi"))
                text = reconstruct_abstract(w.get("abstract_inverted_index"))
                if d and text:
                    out[d] = text
        for d in sorted(set(wanted) - set(batchable)):
            try:
                w = self.work_by_doi(d)
            except (HttpError, CacheMiss) as exc:
                self.batch_errors.append(f"abstract {d}: {exc}")
                continue
            text = reconstruct_abstract((w or {}).get("abstract_inverted_index"))
            if text:
                out[d] = text
        return out

    def search_title(self, title: str, year: int | None = None, n: int = 5) -> list[dict[str, Any]]:
        q = " ".join(re.findall(r"[A-Za-z0-9]+", ascii_fold(title)))[:250]
        if not q:
            return []
        flt = f"title.search:{q}"
        if year:
            flt += f",publication_year:{year - 1}-{year + 1}"
        _, body, _ = self._get(f"{OA_BASE}/works", {"filter": flt, "per-page": n, "select": OA_SELECT})
        return (body or {}).get("results") or []

    def citing(self, oa_id: str, max_results: int | None = None) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        sid = oa_short(oa_id)
        results: list[dict[str, Any]] = []
        cursor = "*"
        total = None
        truncated_reason = ""
        while cursor:
            params = {"filter": f"cites:{sid}", "per-page": self.per_page, "select": OA_SELECT, "cursor": cursor}
            _, body, _ = self._get(f"{OA_BASE}/works", params)
            body = body or {}
            meta = body.get("meta") or {}
            if total is None:
                total = meta.get("count")
            results.extend(body.get("results") or [])
            cursor = meta.get("next_cursor")
            if not (body.get("results") or []):
                break
            if max_results and len(results) >= max_results:
                results = results[:max_results]
                truncated_reason = "max_forward_per_seed" if (total or 0) > len(results) else ""
                break
            if cursor and not self.api_key:
                truncated_reason = "openalex_no_api_key_first_page_only"
                break
        if not truncated_reason and total is not None and total > len(results):
            truncated_reason = "openalex_incomplete"
        return results, {"total_reported": total, "retrieved": len(results), "truncated": truncated_reason}


class SemanticScholarClient:
    def __init__(self, http: CachedHttp, *, api_key: str | None = None, page_limit: int = 1000, offset_cap: int = 9999):
        self.http = http
        self.api_key = api_key or None
        self.page_limit = page_limit
        self.offset_cap = offset_cap

    def _headers(self) -> dict[str, str]:
        return {"x-api-key": self.api_key} if self.api_key else {}

    def _get(self, url: str, params: dict[str, Any], ok: tuple[int, ...] = (200, 404)) -> tuple[int, Any]:
        status, body, _ = self.http.get_json(url, params=params, headers=self._headers(), namespace="s2")
        if status not in ok:
            raise HttpError(status, url)
        return status, body

    def paper(self, ident: str, fields: str = S2_SEED_FIELDS) -> dict[str, Any] | None:
        status, body = self._get(f"{S2_BASE}/paper/{quote(ident, safe=':/')}", {"fields": fields})
        return body if status == 200 else None

    def match_title(self, title: str, fields: str = S2_SEED_FIELDS) -> dict[str, Any] | None:
        q = clean_text(title)
        if not q:
            return None
        status, body = self._get(f"{S2_BASE}/paper/search/match", {"query": q[:300], "fields": fields})
        if status != 200:
            return None
        data = (body or {}).get("data") or []
        return data[0] if data else None

    def batch_abstracts(self, ids: Iterable[str], chunk_size: int = 500) -> tuple[dict[str, str], list[str]]:
        """POST /paper/batch. ids are S2 paperIds or 'DOI:...' strings. Returns (id -> abstract, errors)."""
        wanted = sorted({i for i in ids if i})
        out: dict[str, str] = {}
        errors: list[str] = []
        headers = {"Content-Type": "application/json", **self._headers()}
        for start in range(0, len(wanted), chunk_size):
            chunk = wanted[start:start + chunk_size]
            payload = json.dumps({"ids": chunk})
            try:
                rec = self.http.request(
                    "POST", f"{S2_BASE}/paper/batch", params={"fields": "paperId,externalIds,abstract"},
                    headers=headers, data=payload, body_fingerprint=payload, namespace="s2", timeout=120,
                )
            except (HttpError, CacheMiss) as exc:
                errors.append(f"s2 batch chunk {start // chunk_size + 1}: {exc}")
                continue
            if int(rec["status"]) != 200:
                errors.append(f"s2 batch chunk {start // chunk_size + 1}: HTTP {rec['status']}")
                continue
            try:
                items = json.loads(rec.get("text") or "[]")
            except json.JSONDecodeError:
                errors.append(f"s2 batch chunk {start // chunk_size + 1}: invalid JSON")
                continue
            # The response is aligned with the request order; unknown ids come back as null.
            for ident, item in zip(chunk, items if isinstance(items, list) else []):
                text = clean_text((item or {}).get("abstract"))
                if text:
                    out[ident] = text
        return out, errors

    def _edges(self, pid: str, kind: str, key: str, max_results: int | None) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        """Pages through references/citations.

        meta reports raw_items (entries the API returned), empty_items (entries whose
        paper object carries neither id, DOI nor title) and response keys other than
        data/offset/next, so that an empty list can be told apart from missing data.
        """
        out: list[dict[str, Any]] = []
        offset = 0
        truncated = ""
        raw_items = 0
        empty_items = 0
        extra: dict[str, Any] = {}
        while True:
            if offset > self.offset_cap:
                truncated = "s2_offset_cap"
                break
            limit = self.page_limit
            if offset + limit > self.offset_cap + 1:
                limit = self.offset_cap + 1 - offset
            status, body = self._get(
                f"{S2_BASE}/paper/{quote(pid, safe=':')}/{kind}",
                {"fields": S2_NODE_FIELDS, "limit": limit, "offset": offset},
                ok=(200, 400, 404),
            )
            if status == 400:
                truncated = "s2_offset_cap" if offset else "s2_bad_request"
                break
            if status == 404:
                break
            if isinstance(body, dict):
                for k2, v2 in body.items():
                    if k2 not in {"data", "offset", "next", "citingPaperInfo"} and k2 not in extra:
                        extra[k2] = str(v2)[:300]
            for item in (body or {}).get("data") or []:
                raw_items += 1
                paper = (item or {}).get(key)
                if not paper or not (paper.get("paperId") or (paper.get("externalIds") or {}).get("DOI") or paper.get("title")):
                    empty_items += 1
                if paper:
                    out.append(paper)
            nxt = (body or {}).get("next")
            if max_results and len(out) >= max_results:
                out = out[:max_results]
                truncated = "max_forward_per_seed" if nxt is not None else ""
                break
            if nxt is None:
                break
            offset = int(nxt)
        return out, {"retrieved": len(out), "truncated": truncated, "raw_items": raw_items,
                     "empty_items": empty_items, "extra": extra}

    def references(self, pid: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        return self._edges(pid, "references", "citedPaper", None)

    def citations(self, pid: str, max_results: int | None = None) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        return self._edges(pid, "citations", "citingPaper", max_results)


class CrossrefClient:
    def __init__(self, http: CachedHttp, *, mailto: str | None = None):
        self.http = http
        self.mailto = mailto or None

    def bibliographic(self, query: str, rows: int = 3) -> list[dict[str, Any]]:
        q = clean_text(query)
        if not q:
            return []
        params: dict[str, Any] = {"query.bibliographic": q[:600], "rows": rows, "select": CR_SELECT}
        if self.mailto:
            params["mailto"] = self.mailto
        status, body, _ = self.http.get_json(CR_BASE, params=params, namespace="crossref")
        if status != 200:
            if status == 404:
                return []
            raise HttpError(status, CR_BASE)
        return ((body or {}).get("message") or {}).get("items") or []

    def work(self, doi: str) -> dict[str, Any] | None:
        d = normalize_doi(doi)
        if not d:
            return None
        params: dict[str, Any] = {"mailto": self.mailto} if self.mailto else {}
        url = f"{CR_BASE}/{quote(d, safe='/')}"
        status, body, _ = self.http.get_json(url, params=params, namespace="crossref")
        if status == 404:
            return None
        if status != 200:
            raise HttpError(status, url)
        return (body or {}).get("message") or None


def clean_jats(text: Any) -> str | None:
    """Crossref abstracts are JATS XML fragments; keep the plain text."""
    if not text:
        return None
    s = html.unescape(re.sub(r"<[^>]+>", " ", str(text)))
    s = re.sub(r"^\s*abstract[\s:.-]*", "", clean_text(s) or "", flags=re.I)
    return clean_text(s)


class GrobidClient:
    def __init__(self, http: CachedHttp, base_url: str = "http://localhost:8070", *, timeout: float = 300.0,
                 consolidate_citations: int = 0):
        self.http = http
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.consolidate = int(consolidate_citations)
        self._version: str | None = None

    def is_alive(self) -> bool:
        try:
            rec = self.http.request("GET", f"{self.base_url}/api/isalive", use_cache=False, timeout=10, max_retries=0)
        except (HttpError, CacheMiss):
            return False
        return int(rec["status"]) == 200 and "true" in str(rec.get("text", "")).lower()

    def version(self) -> str:
        if self._version is None:
            try:
                rec = self.http.request("GET", f"{self.base_url}/api/version", use_cache=False, timeout=10,
                                        max_retries=0)
                self._version = clean_text(rec.get("text")) if int(rec["status"]) == 200 else "unknown"
            except (HttpError, CacheMiss):
                self._version = "unknown"
        return self._version or "unknown"

    def process_references(self, pdf_path: Path, *, version_hint: str | None = None) -> tuple[str, str]:
        """Returns (tei_text, retrieved_utc). Cached by PDF hash + GROBID version + parameters."""
        data_bytes = Path(pdf_path).read_bytes()
        fingerprint = json.dumps({
            "pdf_sha256": sha256_bytes(data_bytes),
            "grobid_version": version_hint or self.version(),
            "consolidateCitations": self.consolidate,
            "includeRawCitations": 1,
        }, sort_keys=True)
        rec = self.http.request(
            "POST",
            f"{self.base_url}/api/processReferences",
            files={"input": (Path(pdf_path).name, data_bytes, "application/pdf")},
            data={"consolidateCitations": str(self.consolidate), "includeRawCitations": "1"},
            timeout=self.timeout,
            body_fingerprint=fingerprint,
            namespace="grobid",
            cache_statuses=(200, 204),
        )
        status = int(rec["status"])
        if status == 204:
            return "", rec.get("retrieved_utc") or ""
        if status != 200:
            raise HttpError(status, f"{self.base_url}/api/processReferences", str(rec.get("text", ""))[:200])
        return rec.get("text") or "", rec.get("retrieved_utc") or ""


# ---------------------------------------------------------------------------
# GROBID TEI parsing and reference typing
# ---------------------------------------------------------------------------

TEI = "http://www.tei-c.org/ns/1.0"
XML_ID = "{http://www.w3.org/XML/1998/namespace}id"


def _t(tag: str) -> str:
    return f"{{{TEI}}}{tag}"


def _text(el: ET.Element | None) -> str | None:
    if el is None:
        return None
    return clean_text("".join(el.itertext()))


def _title(parent: ET.Element | None) -> str | None:
    if parent is None:
        return None
    titles = parent.findall(_t("title"))
    for t in titles:
        if t.get("type") == "main" and _text(t):
            return _text(t)
    for t in titles:
        if _text(t):
            return _text(t)
    return None


def _authors(parent: ET.Element | None) -> tuple[list[str], list[str]]:
    people: list[str] = []
    orgs: list[str] = []
    if parent is None:
        return people, orgs
    for author in parent.findall(_t("author")):
        pers = author.find(_t("persName"))
        if pers is not None:
            fore = " ".join(_text(f) or "" for f in pers.findall(_t("forename"))).strip()
            sur = _text(pers.find(_t("surname"))) or ""
            name = clean_text(f"{fore} {sur}")
            if name:
                people.append(name)
        for org in author.findall(_t("orgName")):
            if _text(org):
                orgs.append(_text(org) or "")
    return people, orgs


def _reference_biblstructs(root: ET.Element) -> list[ET.Element]:
    """biblStructs of the reference list, never the source document's own header."""
    in_lists = [bs for lb in root.iter(_t("listBibl")) for bs in lb.iter(_t("biblStruct"))]
    if in_lists:
        return in_lists
    parent = {child: p for p in root.iter() for child in p}
    out = []
    for bs in root.iter(_t("biblStruct")):
        node, inside_header = bs, False
        while node in parent:
            node = parent[node]
            if node.tag in (_t("sourceDesc"), _t("teiHeader")):
                inside_header = True
                break
        if not inside_header:
            out.append(bs)
    return out


def parse_grobid_tei(tei_text: str) -> list[dict[str, Any]]:
    if not (tei_text or "").strip():
        return []
    root = ET.fromstring(tei_text.encode("utf-8"))
    refs: list[dict[str, Any]] = []
    for n, bs in enumerate(_reference_biblstructs(root)):
        analytic = bs.find(_t("analytic"))
        monogr = bs.find(_t("monogr"))
        monogr_title_el = monogr.find(_t("title")) if monogr is not None else None
        monogr_level = monogr_title_el.get("level") if monogr_title_el is not None else None
        title_a = _title(analytic)
        title_m = _title(monogr)
        people, orgs = _authors(analytic)
        if not people and not orgs:
            people, orgs = _authors(monogr)
        imprint = monogr.find(_t("imprint")) if monogr is not None else None
        year = None
        if imprint is not None:
            for d in imprint.findall(_t("date")):
                year = parse_year(d.get("when")) or parse_year(_text(d))
                if year:
                    break
        ids: dict[str, str] = {}
        for idno in bs.iter(_t("idno")):
            typ = (idno.get("type") or "").lower()
            val = _text(idno)
            if typ and val and typ not in ids:
                ids[typ] = val
        url = None
        for ptr in bs.iter(_t("ptr")):
            if ptr.get("target"):
                url = ptr.get("target")
                break
        raw = None
        for note in bs.iter(_t("note")):
            if note.get("type") == "raw_reference":
                raw = _text(note)
                break
        publisher = _text(imprint.find(_t("publisher"))) if imprint is not None else None
        refs.append({
            "index": "grobid",
            "grobid_id": bs.get(XML_ID) or f"b{n}",
            "oa_id": "",
            "s2_id": "",
            "doi": normalize_doi(ids.get("doi")),
            "arxiv": normalize_arxiv(ids.get("arxiv")),
            "title": title_a or title_m,
            "year": year,
            "type": "analytic" if title_a else monogr_level,
            "venue": title_m if title_a else None,
            "authors": people,
            "org_authors": orgs,
            "publisher": publisher,
            "url": url,
            "raw": raw,
            "abstract": None,
            "referenced_works": [],
            "cited_by_count": None,
        })
    return refs


ORG_PATTERNS: list[tuple[str, str, str]] = [
    (r"\bnist\b|national institute of standards|\bsp\s*800[- ]?\d+|\bnistir\b|\bfips\b", "standard_or_agency", "NIST"),
    (r"\brfc\s*\d{3,5}\b|\bietf\b", "standard", "IETF"),
    (r"\biso\s*/\s*iec\b|\biso\s*\d{4,5}\b", "standard", "ISO/IEC"),
    (r"\benisa\b|european union agency for (?:network and information|cyber)security", "agency_report", "ENISA"),
    (r"\beuropol\b", "agency_report", "Europol"),
    (r"\bcisa\b|\bus-cert\b|cybersecurity and infrastructure security agency", "agency_report", "CISA/US-CERT"),
    (r"\bncsc\b|\bcpni\b", "agency_report", "NCSC/CPNI"),
    (r"\bmitre\b", "framework_or_standard", "MITRE"),
    (r"\boasis\b", "standard", "OASIS"),
    (r"\bfirst\.org\b|forum of incident response", "standard", "FIRST"),
    (r"\betsi\b", "standard", "ETSI"),
    (r"\bdhs\b|department of homeland security", "agency_report", "DHS"),
    (r"\bodni\b|director of national intelligence", "agency_report", "ODNI"),
    (r"\bgartner\b", "industry_report", "Gartner"),
    (r"\bforrester\b", "industry_report", "Forrester"),
    (r"\bsans\b", "industry_report", "SANS"),
    (r"\bmandiant\b|\bfireeye\b", "industry_report", "Mandiant/FireEye"),
    (r"\bcrowdstrike\b", "industry_report", "CrowdStrike"),
    (r"\brecorded future\b", "industry_report", "Recorded Future"),
    (r"lockheed martin", "industry_report", "Lockheed Martin"),
    (r"\bverizon\b", "industry_report", "Verizon"),
    (r"\bponemon\b", "industry_report", "Ponemon"),
    (r"\bkaspersky\b|\bsymantec\b|\bmcafee\b|\btrend micro\b|\bpalo alto\b", "industry_report", "Security vendor"),
    (r"\bcrest\b|\bmwr\b", "industry_report", "CREST/MWR"),
]
TYPE_PATTERNS: list[tuple[str, str]] = [
    (r"ph\.?\s*d\.?\s*thesis|dissertation|master'?s thesis|\bthesis\b", "thesis"),
    (r"white\s*paper", "white_paper"),
    (r"technical report|tech\.\s*rep|\breport\b", "report"),
    (r"https?://|\baccessed\b|\bonline\b|retrieved from|\bblog\b|\[online\]", "web"),
]


def classify_reference(ref: dict[str, Any]) -> tuple[str, list[str]]:
    hay = " ".join(str(x) for x in [
        ref.get("raw"), ref.get("title"), ref.get("venue"), ref.get("publisher"),
        " ".join(ref.get("org_authors") or []), ref.get("url"),
    ] if x).lower()
    orgs: list[str] = []
    org_type = None
    for pat, typ, name in ORG_PATTERNS:
        if re.search(pat, hay):
            orgs.append(name)
            org_type = org_type or typ
    if org_type:
        return org_type, sorted(set(orgs))
    for pat, typ in TYPE_PATTERNS:
        if re.search(pat, hay):
            return typ, orgs
    if ref.get("venue") or ref.get("doi"):
        return "academic", orgs
    if ref.get("type") == "m" or (ref.get("publisher") and not ref.get("venue")):
        return "book", orgs
    return "unknown", orgs


def accept_crossref_match(ref: dict[str, Any], item: dict[str, Any], threshold: float = 0.90) -> tuple[bool, float]:
    node = node_from_crossref(item)
    if not node["doi"] or not node["title"]:
        return False, 0.0
    if not years_compatible(ref.get("year"), node.get("year"), 1):
        return False, 0.0
    if ref.get("title"):
        sim = title_similarity(ref["title"], node["title"])
        return sim >= threshold, sim
    raw_norm = normalize_title(ref.get("raw"))
    cr_norm = normalize_title(node["title"])
    ok = len(cr_norm) >= 20 and cr_norm in raw_norm
    return ok, 1.0 if ok else 0.0


# ---------------------------------------------------------------------------
# Candidate registry: union of observations into works
# ---------------------------------------------------------------------------

def strong_keys(node: dict[str, Any]) -> list[str]:
    keys = []
    if node.get("doi"):
        keys.append(f"doi:{node['doi']}")
    if node.get("oa_id"):
        keys.append(f"oa:{node['oa_id']}")
    if node.get("s2_id"):
        keys.append(f"s2:{node['s2_id']}")
    if node.get("arxiv"):
        keys.append(f"arxiv:{node['arxiv']}")
    return keys


def title_key(title: Any, min_tokens: int = 3, min_chars: int = 20) -> str | None:
    t = normalize_title(title)
    if len(t.split()) >= min_tokens and len(t) >= min_chars:
        return f"t:{t}"
    return None


class CandidateRegistry:
    """Observations (one per seed x direction x index x found work) merged into works."""

    def __init__(self) -> None:
        self.obs: list[dict[str, Any]] = []
        self.parent: list[int] = []
        self.key_owner: dict[str, int] = {}

    def _find(self, i: int) -> int:
        while self.parent[i] != i:
            self.parent[i] = self.parent[self.parent[i]]
            i = self.parent[i]
        return i

    def _union(self, a: int, b: int) -> None:
        ra, rb = self._find(a), self._find(b)
        if ra != rb:
            if ra < rb:
                self.parent[rb] = ra
            else:
                self.parent[ra] = rb

    def add(self, node: dict[str, Any], *, seed_record_id: str, direction: str, index: str,
            iteration: int, retrieved_utc: str = "", resolution: str = "") -> int:
        i = len(self.obs)
        self.obs.append({
            "node": node, "seed_record_id": seed_record_id, "direction": direction, "index": index,
            "iteration": iteration, "retrieved_utc": retrieved_utc, "resolution": resolution or index,
        })
        self.parent.append(i)
        for k in strong_keys(node):
            if k in self.key_owner:
                self._union(i, self.key_owner[k])
            else:
                self.key_owner[k] = i
        return i

    def link(self, a: int, b: int) -> None:
        self._union(a, b)

    def cluster_members(self) -> dict[int, list[int]]:
        groups: dict[int, list[int]] = defaultdict(list)
        for i in range(len(self.obs)):
            groups[self._find(i)].append(i)
        return groups

    @staticmethod
    def title_merge_allowed(pa: dict[str, set], pb: dict[str, set]) -> bool:
        """Same normalised title is not enough on its own (generic titles exist).

        Required: compatible years (+-1 or unknown); if both sides carry author
        surnames they must overlap; two disjoint DOI sets merge only with an
        author overlap (preprint vs. published version of one work).
        """
        years_ok = (not pa["years"] or not pb["years"] or
                    any(abs(x - y) <= 1 for x in pa["years"] for y in pb["years"]))
        if not years_ok:
            return False
        both_names = bool(pa["names"]) and bool(pb["names"])
        if both_names and not (pa["names"] & pb["names"]):
            return False
        if pa["dois"] and pb["dois"] and not (pa["dois"] & pb["dois"]) and not both_names:
            return False
        return True

    def merge_by_title(self) -> int:
        """Guarded title merge across clusters (single pass, incremental profiles)."""
        profiles: dict[int, dict[str, set]] = {}
        by_title: dict[str, set[int]] = defaultdict(set)
        for root, members in self.cluster_members().items():
            years, dois, names = set(), set(), set()
            for m in members:
                n = self.obs[m]["node"]
                if n.get("year"):
                    years.add(int(n["year"]))
                if n.get("doi"):
                    dois.add(n["doi"])
                names |= surnames(n.get("authors"))
                tk = title_key(n.get("title"))
                if tk:
                    by_title[tk].add(root)
            profiles[root] = {"years": years, "dois": dois, "names": names}
        merges = 0
        for tk in sorted(by_title):
            roots = sorted(by_title[tk])
            for i in range(len(roots)):
                for j in range(i + 1, len(roots)):
                    ra, rb = self._find(roots[i]), self._find(roots[j])
                    if ra == rb:
                        continue
                    pa, pb = profiles[ra], profiles[rb]
                    if not self.title_merge_allowed(pa, pb):
                        continue
                    self._union(ra, rb)
                    root = self._find(ra)
                    other = rb if root == ra else ra
                    profiles[root] = {k: pa[k] | pb[k] for k in pa}
                    profiles.pop(other, None)
                    merges += 1
        return merges

    def consolidate(self) -> tuple[list[dict[str, Any]], dict[int, str]]:
        """Returns (candidates sorted by key, obs_index -> candidate_key)."""
        candidates: list[dict[str, Any]] = []
        obs_to_key: dict[int, str] = {}
        for _, members in self.cluster_members().items():
            nodes = [self.obs[m]["node"] for m in members]
            ordered = sorted(members, key=lambda m: (INDEX_PRIORITY.get(self.obs[m]["node"].get("index"), 9), m))
            best = self.obs[ordered[0]]["node"]
            dois = sorted({n["doi"] for n in nodes if n.get("doi")})
            oa_ids = sorted({n["oa_id"] for n in nodes if n.get("oa_id")}, key=lambda x: int(x[1:]))
            s2_ids = sorted({n["s2_id"] for n in nodes if n.get("s2_id")})
            arxiv = sorted({n["arxiv"] for n in nodes if n.get("arxiv")})
            if dois:
                ckey = f"doi:{dois[0]}"
            elif oa_ids:
                ckey = f"oa:{oa_ids[0]}"
            elif s2_ids:
                ckey = f"s2:{s2_ids[0]}"
            elif arxiv:
                ckey = f"arxiv:{arxiv[0]}"
            else:
                basis = "|".join([
                    normalize_title(best.get("title")) or normalize_title(best.get("raw")),
                    str(best.get("year") or ""),
                    sorted(surnames(best.get("authors")))[0] if surnames(best.get("authors")) else "",
                ])
                ckey = f"t:{short_hash(basis)}"

            def first(field: str) -> Any:
                for m in ordered:
                    v = self.obs[m]["node"].get(field)
                    if v:
                        return v
                return None

            refs: set[str] = set()
            for n in nodes:
                refs.update(n.get("referenced_works") or [])
            years = sorted({int(n["year"]) for n in nodes if n.get("year")})
            seeds_bw = sorted({self.obs[m]["seed_record_id"] for m in members if self.obs[m]["direction"] == "backward"})
            seeds_fw = sorted({self.obs[m]["seed_record_id"] for m in members if self.obs[m]["direction"] == "forward"})
            candidates.append({
                "candidate_key": ckey,
                "dois": dois,
                "oa_ids": oa_ids,
                "s2_ids": s2_ids,
                "arxiv_ids": arxiv,
                "title": first("title"),
                "year": first("year"),
                "years_observed": years,
                "venue": first("venue"),
                "type": first("type"),
                "authors": first("authors") or [],
                "abstract": first("abstract"),
                "url": first("url"),
                "referenced_works": sorted(refs, key=lambda x: int(x[1:])),
                "cited_by_count": first("cited_by_count"),
                "indexes": sorted({self.obs[m]["index"] for m in members}),
                "directions": sorted({self.obs[m]["direction"] for m in members}),
                "resolutions": sorted({self.obs[m]["resolution"] for m in members}),
                "seeds_backward": seeds_bw,
                "seeds_forward": seeds_fw,
                "cited_by_n_seeds": len(seeds_bw),
                "cites_n_seeds": len(seeds_fw),
                "n_observations": len(members),
            })
            candidates[-1]["_members"] = sorted(members)
        # Title-hash keys can collide for distinct works that the guard kept apart.
        candidates.sort(key=lambda c: (c["candidate_key"], c["_members"][0]))
        seen: Counter = Counter()
        for cand in candidates:
            seen[cand["candidate_key"]] += 1
            if seen[cand["candidate_key"]] > 1:
                cand["candidate_key"] = f"{cand['candidate_key']}-{seen[cand['candidate_key']]}"
            for m in cand.pop("_members"):
                obs_to_key[m] = cand["candidate_key"]
        candidates.sort(key=lambda c: c["candidate_key"])
        return candidates, obs_to_key


# ---------------------------------------------------------------------------
# Corpus index for deduplication
# ---------------------------------------------------------------------------

_STOP = {"using", "based", "towards", "toward", "approach", "analysis", "study", "system", "systems",
         "cyber", "threat", "threats", "intelligence", "security", "information", "sharing", "framework"}


def corpus_status_of(record: dict[str, Any]) -> str:
    pr = record.get("pdf_resolution") or {}
    if isinstance(pr, dict) and pr.get("final_decision"):
        return str(pr["final_decision"])
    scr = record.get("screening") or {}
    if isinstance(scr, dict) and scr.get("decision"):
        return str(scr["decision"])
    return str(record.get("decision") or "")


class CorpusIndex:
    def __init__(self, records: Iterable[dict[str, Any]], fuzzy_threshold: float = 0.95):
        self.fuzzy_threshold = fuzzy_threshold
        self.by_doi: dict[str, list[dict[str, Any]]] = defaultdict(list)
        self.by_title: dict[str, list[dict[str, Any]]] = defaultdict(list)
        self.token_index: dict[str, list[int]] = defaultdict(list)
        self.entries: list[dict[str, Any]] = []
        self.df: Counter = Counter()
        for r in records:
            rid = str(r.get("record_id") or "")
            entry = {
                "record_id": rid,
                "title_norm": normalize_title(r.get("title")),
                "year": parse_year(r.get("year")),
                "status": corpus_status_of(r),
            }
            idx = len(self.entries)
            self.entries.append(entry)
            d = normalize_doi(r.get("doi"))
            if d:
                self.by_doi[d].append(entry)
            if entry["title_norm"]:
                self.by_title[entry["title_norm"]].append(entry)
                toks = {t for t in entry["title_norm"].split() if len(t) >= 5 and t not in _STOP}
                for t in toks:
                    self.token_index[t].append(idx)
                    self.df[t] += 1

    def match(self, dois: Iterable[str], title: Any, year: int | None) -> dict[str, Any] | None:
        for d in dois or []:
            hit = self.by_doi.get(normalize_doi(d))
            if hit:
                return {"method": "doi", "record_id": hit[0]["record_id"], "status": hit[0]["status"], "score": 1.0}
        tn = normalize_title(title)
        if not tn:
            return None
        for e in self.by_title.get(tn, []):
            if years_compatible(year, e["year"], 1) and len(tn.split()) >= 3:
                return {"method": "title_exact", "record_id": e["record_id"], "status": e["status"], "score": 1.0}
        toks = sorted({t for t in tn.split() if len(t) >= 5 and t not in _STOP and self.df.get(t)},
                      key=lambda t: (self.df[t], t))[:3]
        cand_idx: set[int] = set()
        for t in toks:
            cand_idx.update(self.token_index.get(t, []))
        best = None
        for ci in sorted(cand_idx):
            e = self.entries[ci]
            if not years_compatible(year, e["year"], 1):
                continue
            score = SequenceMatcher(None, tn, e["title_norm"]).ratio()
            if score >= self.fuzzy_threshold and (best is None or score > best["score"]):
                best = {"method": "title_fuzzy", "record_id": e["record_id"], "status": e["status"], "score": round(score, 4)}
        return best


# ---------------------------------------------------------------------------
# Indirect signals
# ---------------------------------------------------------------------------

def coupling_metrics(cand_refs: Iterable[str], seed_refs: dict[str, set[str]], min_shared: int = 2) -> dict[str, Any]:
    a = set(cand_refs or [])
    if not a:
        return {"bc_max_shared": None, "bc_max_salton": None, "bc_best_seed": None, "bc_n_seeds_coupled": None}
    best_shared, best_salton, best_seed, n_coupled = 0, 0.0, None, 0
    for sid in sorted(seed_refs):
        b = seed_refs[sid]
        if not b:
            continue
        shared = len(a & b)
        if shared >= min_shared:
            n_coupled += 1
        salton = shared / math.sqrt(len(a) * len(b)) if shared else 0.0
        if shared and (shared > best_shared or (shared == best_shared and salton > best_salton)):
            best_shared, best_salton, best_seed = shared, salton, sid
    return {
        "bc_max_shared": best_shared,
        "bc_max_salton": round(best_salton, 4),
        "bc_best_seed": best_seed,
        "bc_n_seeds_coupled": n_coupled,
    }


# ---------------------------------------------------------------------------
# Grey literature clustering
# ---------------------------------------------------------------------------

_DOCNUM_PREFIX = re.compile(
    r"^(?:nist\s+(?:special\s+publication|sp|ir)|nistir|fips(?:\s+pub)?|rfc|iso\s+iec|iso|ietf\s+rfc)"
    r"(?:\s+\d+[a-z]?)+\s+"
)
_TRAILING_JUNK = re.compile(r"\s+(?:available\s+online|accessed\s+on|retrieved\s+from|online\s+available|https?|www)\b.*$")
_MONTHS = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*"
# Words that occur in titles but hardly ever in personal names; guards the author-list rule.
_TOPICAL = re.compile(
    r"\b(?:intelligence|threat|security|cyber\w*|analysis|analytics|detection|data|information|network\w*"
    r"|system\w*|model\w*|learning|attack\w*|malware|sharing|framework|approach|survey|review|response"
    r"|management|privacy|trust|defen[cs]e|incident\w*|risk\w*|ontolog\w*|standard\w*|platform\w*)\b"
)


def grey_title_norm(title: Any) -> str:
    """Normalised title for grey clustering: drops TM marks, a leading year, document-number
    prefixes (NIST SP 800-150, RFC 6545, ...) and trailing URL/access-date fragments."""
    t = normalize_title(title)
    if not t:
        return ""
    t = re.sub(r"\btm\b", " ", t)
    t = re.sub(r"^(?:19|20)\d{2}\s+", "", t)
    t = _TRAILING_JUNK.sub("", t)
    stripped = _DOCNUM_PREFIX.sub("", t)
    if len(stripped.split()) >= 3:
        t = stripped
    return re.sub(r"\s+", " ", t).strip()


def grey_cluster_key(node: dict[str, Any]) -> str | None:
    t = grey_title_norm(node.get("title"))
    if len(t.split()) >= 2:
        return f"t:{t}"
    r = normalize_title(node.get("raw"))
    return f"r:{r[:80]}" if r else None


def noise_reason(title: Any, raw: Any = None) -> str | None:
    """Conservative detector for strings that reference parsers mistake for references."""
    original = clean_text(title) or ""
    low = original.lower()
    hay = f"{low} {str(raw or '').lower()}"
    if re.search(r"open access article distributed under|creative commons|licensee mdpi|all rights reserved"
                 r"|this work is licensed under|permission to make digital or hard copies", hay):
        return "licence_or_copyright_boilerplate"
    if re.match(r"^q\d{1,3}\s+\S.*\?$", low):
        return "questionnaire_item"
    if re.match(rf"^[a-z]{{2,8}}\s*['’]?\s*(?:19|20)?\d{{2}}\s*,\s*{_MONTHS}\b", low):
        return "conference_header_line"
    chunks = [c.strip() for c in re.split(r",|\band\b", original) if c.strip()]
    if (len(chunks) >= 3 and not _TOPICAL.search(low)
            and all(1 < len(c.split()) <= 4 and all(w[:1].isupper() for w in c.split()) for c in chunks)):
        return "author_list_only"
    return None


def _years_overlap(a: set[int], b: set[int], tol: int = 1) -> bool:
    return not a or not b or any(abs(x - y) <= tol for x in a for y in b)


def build_grey_clusters(grey_obs: list[dict[str, Any]], corpus: CorpusIndex | None, min_seeds: int,
                        fuzzy_threshold: float = 0.92) -> list[dict[str, Any]]:
    """Clusters unresolved references.

    Step 1 groups by the cleaned title key; step 2 merges title groups whose cleaned
    titles are near-identical (ratio >= fuzzy_threshold) and whose years are compatible.
    Candidate pairs are restricted to groups sharing one of their two rarest tokens, so the
    cost stays near-linear for large runs.
    """
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for o in grey_obs:
        key = grey_cluster_key(o["node"])
        if key:
            groups[key].append(o)
    keys = sorted(groups)
    parent = {k: k for k in keys}

    def find(k: str) -> str:
        while parent[k] != k:
            parent[k] = parent[parent[k]]
            k = parent[k]
        return k

    years_of = {k: {int(m["node"]["year"]) for m in groups[k] if m["node"].get("year")} for k in keys}
    title_keys = [k for k in keys if k.startswith("t:")]
    df: Counter = Counter()
    toks_of: dict[str, list[str]] = {}
    for k in title_keys:
        toks = sorted({t for t in k[2:].split() if len(t) >= 4})
        toks_of[k] = toks
        df.update(toks)
    block: dict[str, list[str]] = defaultdict(list)
    for k in title_keys:
        for t in sorted(toks_of[k], key=lambda t: (df[t], t))[:2]:
            block[t].append(k)
    for t in sorted(block):
        members = block[t]
        for i in range(len(members)):
            for j in range(i + 1, len(members)):
                a, b = members[i], members[j]
                ra, rb = find(a), find(b)
                if ra == rb:
                    continue
                if not _years_overlap(years_of[a], years_of[b]):
                    continue
                if SequenceMatcher(None, a[2:], b[2:]).ratio() >= fuzzy_threshold:
                    parent[max(ra, rb)] = min(ra, rb)

    # Publisher or series tail after a full stop ("Title. MWR InfoSecurity, CPNI"): the part
    # before the first ". " is looked up as its own cluster. Subtitles after a colon are not
    # touched, so "Topic: a survey" never merges into "Topic".
    key_set = set(title_keys)
    for k in title_keys:
        for m in groups[k]:
            title = clean_text(m["node"].get("title")) or ""
            head = re.split(r"\.\s+(?=\S)", title, maxsplit=1)[0]
            if head == title:
                continue
            hk = grey_cluster_key({"title": head})
            if hk and hk != k and hk in key_set and len(hk) - 2 >= 12:
                if _years_overlap(years_of[k], years_of[hk]):
                    ra, rb = find(k), find(hk)
                    if ra != rb:
                        parent[max(ra, rb)] = min(ra, rb)

    merged: dict[str, list[str]] = defaultdict(list)
    for k in keys:
        merged[find(k)].append(k)

    clusters = []
    for root in sorted(merged):
        member_keys = sorted(merged[root])
        members = [m for k in member_keys for m in groups[k]]
        # Stable representative: the key with most mentions, then the shortest/lexicographic one.
        rep_key = sorted(member_keys, key=lambda k: (-len(groups[k]), len(k), k))[0]
        nodes = [m["node"] for m in members]
        seeds = sorted({m["seed_record_id"] for m in members})
        titles = Counter(n.get("title") for n in nodes if n.get("title"))
        types, orgs = Counter(), set()
        for n in nodes:
            typ, org = classify_reference(n)
            types[typ] += 1
            orgs.update(org)
        title = titles.most_common(1)[0][0] if titles else None
        years = sorted({int(n["year"]) for n in nodes if n.get("year")})
        year = Counter(int(n["year"]) for n in nodes if n.get("year")).most_common(1)[0][0] if years else None
        noise = noise_reason(title, next((n.get("raw") for n in nodes if n.get("raw")), None))
        match = corpus.match([], title, year) if (corpus and title and not noise) else None
        top_type = "noise" if noise else (types.most_common(1)[0][0] if types else "unknown")
        if noise:
            action = "noise"
        elif match:
            action = "already_in_corpus"
        elif len(seeds) >= min_seeds:
            action = "check_manually"
        else:
            action = "log_only"
        clusters.append({
            "grey_id": f"grey_{short_hash(rep_key)}",
            "cluster_key": rep_key,
            "merged_keys": member_keys if len(member_keys) > 1 else [],
            "title": title,
            "year": year,
            "years_observed": years,
            "cited_by_n_seeds": len(seeds),
            "seeds": seeds,
            "n_mentions": len(members),
            "ref_type_guess": top_type,
            "noise_reason": noise or "",
            "organisations": sorted(orgs),
            "venue": Counter(n.get("venue") for n in nodes if n.get("venue")).most_common(1)[0][0]
            if any(n.get("venue") for n in nodes) else None,
            "authors": next((n.get("authors") or n.get("org_authors") for n in nodes
                             if n.get("authors") or n.get("org_authors")), []),
            "urls": sorted({n["url"] for n in nodes if n.get("url")})[:3],
            "indexes": sorted({m["index"] for m in members}),
            "raw_examples": [str(n.get("raw"))[:300] for n in nodes if n.get("raw")][:3],
            "in_corpus_record_id": match["record_id"] if match else "",
            "in_corpus_method": match["method"] if match else "",
            "suggested_action": action,
        })
    clusters.sort(key=lambda c: (c["suggested_action"] == "noise", -c["cited_by_n_seeds"], -c["n_mentions"], c["grey_id"]))
    return clusters


def grey_key_index(clusters: list[dict[str, Any]]) -> dict[str, str]:
    """Every member key of every cluster -> grey_id (for mapping observations to clusters)."""
    out: dict[str, str] = {}
    for c in clusters:
        for k in (c.get("merged_keys") or [c["cluster_key"]]):
            out[k] = c["grey_id"]
    return out


# ---------------------------------------------------------------------------
# BibTeX writer (round-trips through phase0_prepare_corpus.parse_bib)
# ---------------------------------------------------------------------------

def bib_value(value: Any) -> str:
    s = str(value or "")
    s = s.replace("\\", " ").replace("{", "(").replace("}", ")")
    s = re.sub(r"\s+", " ", s).strip()
    return s


def bib_entry_type(cand: dict[str, Any]) -> tuple[str, str]:
    typ = str(cand.get("type") or "").lower()
    venue = str(cand.get("venue") or "").lower()
    if "proceedings" in typ or "conference" in typ or re.search(r"proceedings|conference|symposium|workshop", venue):
        return "inproceedings", "booktitle"
    if "chapter" in typ:
        return "incollection", "booktitle"
    if typ in {"book", "monograph"}:
        return "book", "publisher"
    if "report" in typ or "white_paper" in typ or "standard" in typ or "agency" in typ:
        return "techreport", "institution"
    if "dissertation" in typ or "thesis" in typ:
        return "phdthesis", "school"
    if "article" in typ or "journal" in typ or venue:
        return "article", "journal"
    return "misc", "howpublished"


def bib_entry(key: str, cand: dict[str, Any], note: str) -> str:
    etype, venue_field = bib_entry_type(cand)
    fields: list[tuple[str, Any]] = [
        ("title", cand.get("title")),
        ("author", " and ".join(bib_value(a) for a in (cand.get("authors") or [])[:60] if a)),
        ("year", cand.get("year")),
        (venue_field, cand.get("venue")),
        ("doi", (cand.get("dois") or [None])[0]),
        ("url", cand.get("url") or (f"https://doi.org/{cand['dois'][0]}" if cand.get("dois") else None)),
        ("abstract", cand.get("abstract")),
        ("note", note),
    ]
    if venue_field in {"institution", "howpublished", "school"}:
        fields.insert(4, ("publisher", cand.get("venue")))  # Phase 0 reads venue from journal/booktitle/publisher
    lines = [f"@{etype}{{{key},"]
    for name, value in fields:
        v = bib_value(value)
        if v:
            lines.append(f"  {name} = {{{v}}},")
    lines.append("}")
    return "\n".join(lines)
