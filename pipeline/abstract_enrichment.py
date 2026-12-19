#!/usr/bin/env python3
"""CTIpedia abstract enrichment: fill MISSING abstracts from bibliographic APIs.

Shared by the main pipeline (enrich_abstracts.py, runner step 00b before Phase 1) and by
citation chasing (phase2b_citation_chasing.py, new records of the delta).

Rules
-----
- Only empty abstracts are filled. An existing abstract is never replaced or edited.
- Text comes verbatim from the source (markup and an "Abstract" heading are stripped,
  whitespace is normalised). Nothing is generated, translated or paraphrased.
- Every filled record carries its source; unfilled records carry the reason.
- Sources are tried in a fixed order; the first usable abstract wins:

    s2            Semantic Scholar /paper/batch (S2 paperId or DOI), then a conservative
                  title match for records without DOI (similarity >= 0.95, year +-1)
    openalex      OpenAlex by DOI (skipped for works OpenAlex already returned)
    springer      Springer Nature Meta API v2, DOI prefixes of Springer Nature
    ieee          IEEE Xplore Metadata API, IEEE DOI prefixes
    elsevier      ScienceDirect Article Retrieval, view META_ABS (unrestricted), 10.1016
    scopus        Scopus Search (any DOI); needs the institution's network, VPN or an
                  InstToken. One probe decides; without entitlement Scopus is switched off
                  for the run and the reason is reported.
    crossref      Crossref /works/{doi} (abstract only where the publisher deposited it)

- Every answer is cached (citation_chasing_core.CachedHttp), keys are never part of a
  cache key or written anywhere. Daily call budgets (Springer, IEEE) count real calls
  only, so a run that stops at a budget continues the next day where it stopped.
"""
from __future__ import annotations

import html
import json
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable
from urllib.parse import quote

import citation_chasing_core as cc

ENRICH_VERSION = "ctipedia_abstract_enrichment_v1_0"
SOURCE_ORDER = ("s2", "openalex", "springer", "ieee", "elsevier", "scopus", "crossref")
SOURCE_LABEL = {
    "s2": "s2_batch", "s2_title": "s2_title_match", "openalex": "openalex_doi", "springer": "springer",
    "ieee": "ieee", "elsevier": "elsevier_sciencedirect", "scopus": "scopus", "crossref": "crossref",
}
SPRINGER_PREFIXES = ("10.1007/", "10.1186/", "10.1038/", "10.1057/", "10.1140/", "10.1365/")
IEEE_PREFIXES = ("10.1109/", "10.23919/")
ELSEVIER_PREFIXES = ("10.1016/",)

SPRINGER_URL = "https://api.springernature.com/meta/v2/json"
IEEE_URL = "https://ieeexploreapi.ieee.org/api/v1/search/articles"
SD_URL = "https://api.elsevier.com/content/article/doi/"
SCOPUS_URL = "https://api.elsevier.com/content/search/scopus"

MIN_ABSTRACT_CHARS = 60
_PLACEHOLDER = re.compile(
    r"^(?:\[?\s*no abstract(?: is)? available\s*\]?|abstract not available|not available|n/?a|none|"
    r"abstract unavailable|no abstract)\.?$", re.I)


# ---------------------------------------------------------------------------
# Text
# ---------------------------------------------------------------------------

def _flatten_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        # Springer v2 may return {"h1": "Abstract", "p": "..."}; skip headings.
        parts = [_flatten_text(v) for k, v in value.items() if str(k).lower() not in {"h1", "h2", "title", "@xml:lang"}]
        return " ".join(p for p in parts if p)
    if isinstance(value, (list, tuple)):
        return " ".join(p for p in (_flatten_text(v) for v in value) if p)
    return str(value)


def clean_abstract(value: Any) -> str | None:
    """Plain text of an abstract as delivered; None for placeholders or fragments."""
    text = _flatten_text(value)
    if not text:
        return None
    text = html.unescape(re.sub(r"<[^>]+>", " ", text))
    text = re.sub(r"\s+", " ", text).strip()
    text = re.sub(r"^(?:abstract|summary)\s*[:.\-–—]?\s+", "", text, flags=re.I)
    text = re.sub(r"\s*(?:©|\(c\)|copyright)\s*\d{4}.*$", "", text, flags=re.I).strip()
    if not text or _PLACEHOLDER.match(text) or len(text) < MIN_ABSTRACT_CHARS:
        return None
    return text


# ---------------------------------------------------------------------------
# Publisher clients
# ---------------------------------------------------------------------------

def _request_json(http: cc.CachedHttp, url: str, *, params: dict | None = None, headers: dict | None = None,
                  namespace: str, timeout: float = 60.0) -> tuple[int, Any, bool, str]:
    """(status, json body or None, from_cache, raw text excerpt)."""
    rec = http.request("GET", url, params=params, headers=headers, namespace=namespace, timeout=timeout)
    status = int(rec["status"])
    body = None
    if rec.get("text"):
        try:
            body = json.loads(rec["text"])
        except json.JSONDecodeError:
            body = None
    return status, body, bool(rec.get("from_cache")), str(rec.get("text") or "")[:300]


@dataclass
class ProviderState:
    name: str
    enabled: bool = True
    reason: str = ""
    budget: int | None = None
    calls: int = 0
    cache_hits: int = 0
    found: int = 0
    not_queried_budget: int = 0

    def spend(self, from_cache: bool) -> None:
        if from_cache:
            self.cache_hits += 1
        else:
            self.calls += 1

    def budget_left(self) -> bool:
        return self.budget is None or self.calls < self.budget

    def stop_on(self, exc: Exception, err: Callable[[str], None]) -> None:
        """Network or cache problem: switch this source off for the run; never fail the run."""
        self.enabled = False
        if isinstance(exc, cc.CacheMiss):
            self.reason = "offline replay: answer not in the cache"
        else:
            self.reason = f"not reachable ({str(exc)[:120]})"
            err(f"{self.name}: {str(exc)[:200]}")

    def as_dict(self) -> dict[str, Any]:
        return {k: getattr(self, k) for k in ("enabled", "reason", "budget", "calls", "cache_hits", "found",
                                              "not_queried_budget")}


class SpringerClient:
    """Springer Nature Meta API v2. Several DOIs per call (OR query); falls back to single DOIs."""

    def __init__(self, http: cc.CachedHttp, api_key: str, *, budget: int = 450, batch: int = 20):
        self.http = http
        self.key = api_key
        self.state = ProviderState("springer", budget=budget)
        self.batch = batch
        self.or_supported = True

    def _query(self, dois: list[str]) -> tuple[int, dict[str, str]]:
        q = " OR ".join(f'doi:"{d}"' for d in dois)
        status, body, cached, _ = _request_json(
            self.http, SPRINGER_URL, params={"q": q, "p": max(len(dois), 1), "s": 1, "api_key": self.key},
            namespace="springer")
        self.state.spend(cached)
        found: dict[str, str] = {}
        if status == 200:
            for rec in (body or {}).get("records") or []:
                d = cc.normalize_doi(rec.get("doi") or rec.get("identifier"))
                text = clean_abstract(rec.get("abstract"))
                if d in dois and text:
                    found[d] = text
        return status, found

    def fetch(self, dois: list[str], err: Callable[[str], None]) -> dict[str, str]:
        out: dict[str, str] = {}
        queue = sorted(set(dois))
        i = 0
        while i < len(queue) and self.state.enabled:
            if not self.state.budget_left():
                self.state.not_queried_budget += len(queue) - i
                self.state.reason = self.state.reason or "daily budget reached; rerun later continues from the cache"
                break
            chunk = queue[i:i + (self.batch if self.or_supported else 1)]
            try:
                status, found = self._query(chunk)
            except (cc.HttpError, cc.CacheMiss) as exc:
                self.state.stop_on(exc, err)
                break
            if status in (400, 414) and len(chunk) > 1:
                self.or_supported = False  # retry this chunk one DOI at a time
                continue
            if status in (401, 403):
                self.state.enabled, self.state.reason = False, f"key rejected ({status})"
                err(f"springer: key rejected ({status})")
                break
            if status == 429:
                self.state.enabled, self.state.reason = False, "rate limit (429) after retries"
                break
            if status not in (200, 404):
                err(f"springer: HTTP {status} for {len(chunk)} DOI(s)")
            out.update(found)
            i += len(chunk)
        self.state.found += len(out)
        return out


class IEEEClient:
    """IEEE Xplore Metadata API, one DOI per call (default key limit: 200 calls per day)."""

    def __init__(self, http: cc.CachedHttp, api_key: str, *, budget: int = 190):
        self.http = http
        self.key = api_key
        self.state = ProviderState("ieee", budget=budget)

    def fetch(self, dois: list[str], err: Callable[[str], None]) -> dict[str, str]:
        out: dict[str, str] = {}
        queue = sorted(set(dois))
        for i, d in enumerate(queue):
            if not self.state.enabled:
                break
            if not self.state.budget_left():
                self.state.not_queried_budget += len(queue) - i
                self.state.reason = self.state.reason or "daily budget reached; rerun later continues from the cache"
                break
            try:
                status, body, cached, text = _request_json(
                    self.http, IEEE_URL, params={"apikey": self.key, "format": "json", "doi": d, "max_records": 1},
                    namespace="ieee")
            except (cc.HttpError, cc.CacheMiss) as exc:
                self.state.stop_on(exc, err)
                break
            self.state.spend(cached)
            if status == 200:
                for art in (body or {}).get("articles") or []:
                    if cc.normalize_doi(art.get("doi")) in ("", d):
                        abstract = clean_abstract(art.get("abstract"))
                        if abstract:
                            out[d] = abstract
                            break
            elif status == 403 and re.search(r"limit|rate|over", text, re.I):
                self.state.enabled, self.state.reason = False, "IEEE daily limit reached"
            elif status in (401, 403):
                self.state.enabled, self.state.reason = False, f"key rejected ({status})"
                err(f"ieee: key rejected ({status})")
            elif status == 429:
                self.state.enabled, self.state.reason = False, "rate limit (429) after retries"
            elif status != 404:
                err(f"ieee: HTTP {status} for {d}")
        self.state.found += len(out)
        return out


class ElsevierClient:
    """ScienceDirect META_ABS (Elsevier journals, unrestricted view) and Scopus Search (entitled)."""

    def __init__(self, http: cc.CachedHttp, api_key: str, *, insttoken: str = "", budget: int = 5000,
                 scopus_batch: int = 25):
        self.http = http
        self.headers = {"X-ELS-APIKey": api_key, "Accept": "application/json"}
        if insttoken:
            self.headers["X-ELS-Insttoken"] = insttoken
        self.sd = ProviderState("elsevier", budget=budget)
        self.scopus = ProviderState("scopus", budget=budget)
        self.scopus_batch = scopus_batch
        self.scopus_checked = False

    def fetch_sciencedirect(self, dois: list[str], err: Callable[[str], None]) -> dict[str, str]:
        out: dict[str, str] = {}
        queue = sorted(set(dois))
        for i, d in enumerate(queue):
            if not self.sd.enabled:
                break
            if not self.sd.budget_left():
                self.sd.not_queried_budget += len(queue) - i
                self.sd.reason = self.sd.reason or "budget reached"
                break
            try:
                status, body, cached, _ = _request_json(
                    self.http, SD_URL + quote(d, safe="/"), params={"view": "META_ABS"}, headers=self.headers,
                    namespace="elsevier")
            except (cc.HttpError, cc.CacheMiss) as exc:
                self.sd.stop_on(exc, err)
                break
            self.sd.spend(cached)
            if status == 200:
                core = ((body or {}).get("full-text-retrieval-response") or {}).get("coredata") or {}
                text = clean_abstract(core.get("dc:description"))
                if text:
                    out[d] = text
            elif status in (401, 403):
                self.sd.enabled, self.sd.reason = False, f"key rejected or not entitled ({status})"
                err(f"elsevier sciencedirect: HTTP {status}")
            elif status == 429:
                self.sd.enabled, self.sd.reason = False, "quota or rate limit (429)"
            elif status != 404:
                err(f"elsevier sciencedirect: HTTP {status} for {d}")
        self.sd.found += len(out)
        return out

    def fetch_scopus(self, dois: list[str], err: Callable[[str], None]) -> dict[str, str]:
        out: dict[str, str] = {}
        # Scopus DOI() syntax breaks on parentheses, quotes and spaces; such DOIs are skipped.
        queue = sorted({d for d in dois if not re.search(r"[()\"\s]", d)})
        i = 0
        while i < len(queue) and self.scopus.enabled:
            if not self.scopus.budget_left():
                self.scopus.not_queried_budget += len(queue) - i
                self.scopus.reason = self.scopus.reason or "budget reached"
                break
            chunk = queue[i:i + self.scopus_batch]
            params = {"query": " OR ".join(f"DOI({d})" for d in chunk), "field": "prism:doi,dc:description",
                      "view": "COMPLETE", "count": len(chunk)}
            try:
                status, body, cached, _ = _request_json(self.http, SCOPUS_URL, params=params, headers=self.headers,
                                                        namespace="scopus")
            except (cc.HttpError, cc.CacheMiss) as exc:
                self.scopus.stop_on(exc, err)
                break
            self.scopus.spend(cached)
            self.scopus_checked = True
            if status in (401, 403):
                self.scopus.enabled = False
                self.scopus.reason = ("not entitled from this network (Scopus needs the university network, "
                                      "VPN or an InstToken)")
                break
            if status == 429:
                self.scopus.enabled, self.scopus.reason = False, "quota or rate limit (429)"
                break
            if status == 200:
                for entry in ((body or {}).get("search-results") or {}).get("entry") or []:
                    d = cc.normalize_doi(entry.get("prism:doi"))
                    text = clean_abstract(entry.get("dc:description"))
                    if d in chunk and text:
                        out[d] = text
            elif status != 404:
                err(f"scopus: HTTP {status} for {len(chunk)} DOI(s)")
            i += len(chunk)
        self.scopus.found += len(out)
        return out


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------

@dataclass
class Item:
    key: str
    doi: str = ""
    s2_id: str = ""
    title: str = ""
    year: int | None = None
    has_openalex_record: bool = False  # OpenAlex already answered without abstract


@dataclass
class EnrichmentResult:
    found: dict[str, dict[str, str]] = field(default_factory=dict)  # key -> {abstract, source, match}
    stats: Counter = field(default_factory=Counter)
    providers: dict[str, dict[str, Any]] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)
    unfilled_reason: dict[str, str] = field(default_factory=dict)


class AbstractEnricher:
    def __init__(self, *, s2: cc.SemanticScholarClient | None = None, oa: cc.OpenAlexClient | None = None,
                 cr: cc.CrossrefClient | None = None, springer: SpringerClient | None = None,
                 ieee: IEEEClient | None = None, elsevier: ElsevierClient | None = None,
                 sources: Iterable[str] = SOURCE_ORDER, title_match: bool = True, title_threshold: float = 0.95,
                 log: Callable[[str], None] | None = None):
        self.s2, self.oa, self.cr = s2, oa, cr
        self.springer, self.ieee, self.elsevier = springer, ieee, elsevier
        self.sources = [s for s in SOURCE_ORDER if s in set(sources)]
        self.title_match = title_match
        self.title_threshold = title_threshold
        self.log = log or (lambda msg: None)

    def run(self, items: list[Item]) -> EnrichmentResult:
        res = EnrichmentResult()
        res.stats["targets"] = len(items)
        open_items = {it.key: it for it in items}

        def done(key: str, text: str, source: str, match: str = "doi") -> None:
            res.found[key] = {"abstract": text, "source": SOURCE_LABEL[source], "match": match}
            res.stats[SOURCE_LABEL[source]] += 1
            open_items.pop(key, None)

        def err(msg: str) -> None:
            res.errors.append(msg)

        def by_doi(prefixes: tuple[str, ...] | None = None) -> dict[str, list[str]]:
            m: dict[str, list[str]] = {}
            for it in open_items.values():
                if it.doi and (prefixes is None or it.doi.startswith(prefixes)):
                    m.setdefault(it.doi, []).append(it.key)
            return m

        if "s2" in self.sources and self.s2:
            id_of = {}
            for it in open_items.values():
                ident = it.s2_id or (f"DOI:{it.doi}" if it.doi else "")
                if ident:
                    id_of[it.key] = ident
            if id_of:
                found, errs = self.s2.batch_abstracts(id_of.values())
                res.errors.extend(errs)
                for key, ident in list(id_of.items()):
                    text = clean_abstract(found.get(ident))
                    if text:
                        done(key, text, "s2")
            if self.title_match:
                for it in [i for i in open_items.values() if not i.doi and not i.s2_id and i.title]:
                    try:
                        hit = self.s2.match_title(it.title, fields="paperId,title,year,abstract")
                    except (cc.HttpError, cc.CacheMiss) as exc:
                        err(f"s2 title match: {exc}")
                        continue
                    if not hit:
                        continue
                    sim = cc.title_similarity(it.title, hit.get("title"))
                    if sim >= self.title_threshold and cc.years_compatible(it.year, cc.parse_year(hit.get("year")), 1):
                        text = clean_abstract(hit.get("abstract"))
                        if text:
                            res.found[it.key] = {"abstract": text, "source": SOURCE_LABEL["s2_title"],
                                                 "match": f"title_similarity={sim:.3f}"}
                            res.stats[SOURCE_LABEL["s2_title"]] += 1
                            open_items.pop(it.key, None)

        if "openalex" in self.sources and self.oa:
            m = {d: keys for d, keys in by_doi().items()
                 if not all(open_items[k].has_openalex_record for k in keys)}
            if m:
                before = len(self.oa.batch_errors)
                found = self.oa.abstracts_by_dois(m.keys())
                res.errors.extend(self.oa.batch_errors[before:])
                for d, keys in m.items():
                    text = clean_abstract(found.get(d))
                    for k in keys:
                        if text and k in open_items:
                            done(k, text, "openalex")

        for name, client, prefixes, fetch in (
            ("springer", self.springer, SPRINGER_PREFIXES, lambda c, ds: c.fetch(ds, err)),
            ("ieee", self.ieee, IEEE_PREFIXES, lambda c, ds: c.fetch(ds, err)),
            ("elsevier", self.elsevier, ELSEVIER_PREFIXES, lambda c, ds: c.fetch_sciencedirect(ds, err)),
            ("scopus", self.elsevier, None, lambda c, ds: c.fetch_scopus(ds, err)),
        ):
            if name not in self.sources or client is None:
                continue
            m = by_doi(prefixes)
            if not m:
                continue
            self.log(f"[abstracts] {name}: {len(m)} DOI(s)")
            found = fetch(client, list(m))
            for d, keys in m.items():
                if d in found:
                    for k in keys:
                        if k in open_items:
                            done(k, found[d], name)

        if "crossref" in self.sources and self.cr:
            for d, keys in sorted(by_doi().items()):
                try:
                    work = self.cr.work(d)
                except (cc.HttpError, cc.CacheMiss) as exc:
                    err(f"crossref {d}: {exc}")
                    continue
                text = clean_abstract(cc.clean_jats((work or {}).get("abstract")))
                if text:
                    for k in keys:
                        if k in open_items:
                            done(k, text, "crossref")

        for key, it in open_items.items():
            res.unfilled_reason[key] = "no_doi_no_match" if not it.doi else "not_found_in_queried_sources"
        for client in (self.springer, self.ieee):
            if client and client.state.not_queried_budget:
                res.stats[f"not_queried_budget_{client.state.name}"] = client.state.not_queried_budget
        res.stats["still_missing"] = len(open_items)
        res.providers = self.provider_status()
        return res

    def provider_status(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        out["s2"] = {"enabled": self.s2 is not None and "s2" in self.sources}
        out["openalex"] = {"enabled": self.oa is not None and "openalex" in self.sources}
        out["crossref"] = {"enabled": self.cr is not None and "crossref" in self.sources}
        out["springer"] = self.springer.state.as_dict() if self.springer else {"enabled": False, "reason": "no SPRINGER_API_KEY"}
        out["ieee"] = self.ieee.state.as_dict() if self.ieee else {"enabled": False, "reason": "no IEEE_API_KEY"}
        if self.elsevier:
            out["elsevier"] = self.elsevier.sd.as_dict()
            out["scopus"] = self.elsevier.scopus.as_dict()
            if not self.elsevier.scopus_checked and self.elsevier.scopus.enabled:
                out["scopus"]["reason"] = "not needed (no remaining DOIs)"
        else:
            out["elsevier"] = {"enabled": False, "reason": "no ELSEVIER_API_KEY"}
            out["scopus"] = {"enabled": False, "reason": "no ELSEVIER_API_KEY"}
        return out


def build_enricher(http: cc.CachedHttp, *, s2_key: str = "", openalex_key: str = "", mailto: str = "",
                   springer_key: str = "", ieee_key: str = "", elsevier_key: str = "", elsevier_insttoken: str = "",
                   sources: Iterable[str] = SOURCE_ORDER, title_match: bool = True,
                   springer_budget: int = 450, ieee_budget: int = 190, elsevier_budget: int = 5000,
                   s2: cc.SemanticScholarClient | None = None, oa: cc.OpenAlexClient | None = None,
                   cr: cc.CrossrefClient | None = None, log: Callable[[str], None] | None = None) -> AbstractEnricher:
    """Clients for every source; publisher sources only when their key is set."""
    sources = list(sources)
    return AbstractEnricher(
        s2=s2 or (cc.SemanticScholarClient(http, api_key=s2_key) if "s2" in sources else None),
        oa=oa or (cc.OpenAlexClient(http, api_key=openalex_key, mailto=mailto) if "openalex" in sources else None),
        cr=cr or (cc.CrossrefClient(http, mailto=mailto) if "crossref" in sources else None),
        springer=SpringerClient(http, springer_key, budget=springer_budget) if springer_key and "springer" in sources else None,
        ieee=IEEEClient(http, ieee_key, budget=ieee_budget) if ieee_key and "ieee" in sources else None,
        elsevier=(ElsevierClient(http, elsevier_key, insttoken=elsevier_insttoken, budget=elsevier_budget)
                  if elsevier_key and ({"elsevier", "scopus"} & set(sources)) else None),
        sources=sources, title_match=title_match, log=log,
    )


def doi_prefix(doi: str) -> str:
    return doi.split("/", 1)[0] if doi else "(no DOI)"
