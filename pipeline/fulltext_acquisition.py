#!/usr/bin/env python3
"""Full texts for the Phase-2 records of a snowball wave (rc4): legal sources, then a checklist.

fetch  For every record that Phase 1 sends to Phase 2, look for a full text in this order and
       save the first one that validates as <pdf-dir>/<record_id>.pdf (or .xml):

         openalex          best_oa_location / OA locations with pdf_url   (OPENALEX_API_KEY optional)
         unpaywall         best_oa_location / oa_locations url_for_pdf    (CTIPEDIA_MAILTO required)
         semantic_scholar  openAccessPdf                                  (S2_API_KEY optional)
         arxiv             arXiv ID from the indexes or the DOI 10.48550/arXiv.*
         springer_oa       Springer Nature Open Access API, JATS XML      (SPRINGER_API_KEY)
         elsevier          ScienceDirect Article Retrieval API, full-text XML when the
                           institution is entitled (ELSEVIER_API_KEY, ELSEVIER_INSTTOKEN optional)
         ieee              IEEE Xplore API: open-access articles only     (IEEE_API_KEY)

       Only open-access copies and publisher APIs used under the institution's entitlement are
       queried; no shadow libraries, no scraping behind log-ins. API keys come from the
       environment and never reach a cache file, log or output. Full texts are written only to
       --pdf-dir (outside the repository, L8); API answers that carry full text are not cached.

       Records without a validated full text go to fulltext_checklist.xlsx with four columns:
       record_id | titel | link | entscheidung.

apply  Reads the checklist. Every row needs an entscheidung: the path of a PDF or XML file
       (it must exist and be one) or EX9 (no full text accessible). Exit 0 when complete: the
       PDF map, the Phase-2 ID list, the EX9 list and the summary are written. Exit 2 with a
       list of open rows (cells) otherwise; the runner keeps the wave waiting until the
       checklist is complete.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parent))

import citation_chasing_core as cc  # noqa: E402

ACQ_VERSION = "ctipedia_fulltext_acquisition_rc4_v1"
SOURCE_ORDER = ["openalex", "unpaywall", "semantic_scholar", "arxiv", "springer_oa", "elsevier", "ieee"]
CHECKLIST_COLUMNS = ["record_id", "titel", "link", "entscheidung"]
DOCUMENT_SUFFIXES = {".pdf", ".xml", ".nxml"}
MIN_PDF_BYTES = 10_000
MAX_DOWNLOAD_BYTES = 120_000_000
MIN_XML_TEXT_CHARS = 3_000

# fetch_binary(url, headers, timeout) -> (status, headers, content bytes)
BinaryFetch = Callable[[str, dict, float], tuple[int, dict, bytes]]


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def read_jsonl(path: str | Path) -> list[dict[str, Any]]:
    if not path:
        return []
    p = Path(path)
    if not p.is_file():
        return []
    with p.open(encoding="utf-8-sig") as fh:
        return [json.loads(x) for x in fh if x.strip()]


def write_jsonl(path: str | Path, rows: list[dict[str, Any]]) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    tmp.replace(p)


def write_json(path: str | Path, obj: Any) -> None:
    Path(path).write_text(json.dumps(obj, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def requests_binary_fetch(user_agent: str) -> BinaryFetch:
    import requests  # noqa: PLC0415 - lazy: the selftest injects a fake

    session = requests.Session()

    def _fetch(url: str, headers: dict, timeout: float) -> tuple[int, dict, bytes]:
        hdrs = {"User-Agent": user_agent, "Accept": "application/pdf,application/xml;q=0.9,*/*;q=0.5", **(headers or {})}
        with session.get(url, headers=hdrs, timeout=timeout, stream=True, allow_redirects=True) as resp:
            chunks, total = [], 0
            for chunk in resp.iter_content(1 << 16):
                total += len(chunk)
                if total > MAX_DOWNLOAD_BYTES:
                    return 413, dict(resp.headers), b""
                chunks.append(chunk)
            return resp.status_code, dict(resp.headers), b"".join(chunks)

    return _fetch


# ---------------------------------------------------------------------------
# validation of a full text
# ---------------------------------------------------------------------------

def pdf_check(data: bytes) -> tuple[bool, str, int | None]:
    head = data[:1024].lstrip(b"\xef\xbb\xbf \t\r\n")
    if not head.startswith(b"%PDF"):
        return False, "not_a_pdf", None
    if len(data) < MIN_PDF_BYTES:
        return False, "pdf_too_small", None
    pages = None
    try:
        import fitz  # noqa: PLC0415 - PyMuPDF, installed with the pipeline requirements

        with fitz.open(stream=data, filetype="pdf") as doc:
            pages = doc.page_count
            if pages < 1:
                return False, "pdf_without_pages", pages
    except ImportError:
        pass
    except Exception as exc:  # noqa: BLE001 - a PDF the parser cannot open is not usable
        return False, f"pdf_unreadable:{type(exc).__name__}", None
    return True, "ok", pages


def _xml_text_length(root: ET.Element) -> int:
    return sum(len(t.strip()) for t in root.itertext())


def xml_check(data: bytes) -> tuple[bool, str]:
    """A full-text article: JATS with <body> or Elsevier XML with sections or raw text."""
    try:
        root = ET.fromstring(data)
    except ET.ParseError as exc:
        return False, f"xml_not_well_formed:{exc}"
    local = {el.tag.split("}", 1)[-1] for el in root.iter()}
    if not ({"body", "sections", "rawtext"} & local):
        return False, "xml_without_body"
    if _xml_text_length(root) < MIN_XML_TEXT_CHARS:
        return False, "xml_text_too_short"
    return True, "ok"


def file_check(path: Path) -> tuple[bool, str]:
    if not path.is_file():
        return False, "file_not_found"
    suffix = path.suffix.lower()
    if suffix not in DOCUMENT_SUFFIXES:
        return False, f"unsupported_extension:{suffix or '-'}"
    data = path.read_bytes()
    if suffix == ".pdf":
        ok, why, _ = pdf_check(data)
        return ok, why
    return xml_check(data)


# ---------------------------------------------------------------------------
# sources
# ---------------------------------------------------------------------------

class Finder:
    """Collects full-text locations of one record from the configured sources."""

    def __init__(self, http: cc.CachedHttp, keys: dict[str, str], sources: list[str], log: Callable[[str], None]):
        self.http, self.keys, self.sources, self.log = http, keys, sources, log

    # every method returns a list of (kind, url, note, headers, use_cache_for_body)
    def openalex(self, rec: dict[str, Any]) -> list[dict[str, Any]]:
        doi = cc.normalize_doi(rec.get("doi"))
        oa_ids = (rec.get("snowball") or {}).get("oa_ids") or []
        ident = f"doi:{doi}" if doi else (oa_ids[0] if oa_ids else "")
        if not ident:
            return []
        params = {"select": "id,doi,open_access,best_oa_location,locations"}
        if self.keys.get("openalex"):
            params["api_key"] = self.keys["openalex"]
        if self.keys.get("mailto"):
            params["mailto"] = self.keys["mailto"]
        status, body, _ = self.http.get_json(f"{cc.OA_BASE}/works/{quote(ident, safe=':/')}", params=params, namespace="ft_openalex")
        if status != 200 or not body:
            return []
        out, links = [], []
        locs = [body.get("best_oa_location") or {}] + list(body.get("locations") or [])
        for loc in locs:
            if not loc or not loc.get("is_oa", True):
                continue
            if loc.get("pdf_url"):
                out.append({"kind": "pdf", "url": loc["pdf_url"], "note": f"openalex:{loc.get('version') or ''}"})
            if loc.get("landing_page_url"):
                links.append(loc["landing_page_url"])
        oa_url = (body.get("open_access") or {}).get("oa_url")
        if oa_url:
            links.append(oa_url)
        return out + [{"kind": "link", "url": u, "note": "openalex_landing"} for u in links]

    def unpaywall(self, rec: dict[str, Any]) -> list[dict[str, Any]]:
        doi = cc.normalize_doi(rec.get("doi"))
        if not doi or not self.keys.get("mailto"):
            return []
        status, body, _ = self.http.get_json(f"https://api.unpaywall.org/v2/{quote(doi, safe='/')}",
                                             params={"email": self.keys["mailto"]}, namespace="ft_unpaywall")
        if status != 200 or not body:
            return []
        out, links = [], []
        for loc in [body.get("best_oa_location") or {}] + list(body.get("oa_locations") or []):
            if loc.get("url_for_pdf"):
                out.append({"kind": "pdf", "url": loc["url_for_pdf"], "note": f"unpaywall:{loc.get('host_type') or ''}"})
            if loc.get("url_for_landing_page"):
                links.append(loc["url_for_landing_page"])
        return out + [{"kind": "link", "url": u, "note": "unpaywall_landing"} for u in links]

    def semantic_scholar(self, rec: dict[str, Any]) -> list[dict[str, Any]]:
        doi = cc.normalize_doi(rec.get("doi"))
        s2 = (rec.get("snowball") or {}).get("s2_ids") or []
        ident = f"DOI:{doi}" if doi else (s2[0] if s2 else "")
        if not ident:
            return []
        headers = {"x-api-key": self.keys["s2"]} if self.keys.get("s2") else {}
        status, body, _ = self.http.get_json(f"{cc.S2_BASE}/paper/{quote(ident, safe=':/')}",
                                             params={"fields": "openAccessPdf,externalIds"}, headers=headers, namespace="ft_s2")
        if status != 200 or not body:
            return []
        out = []
        pdf = (body.get("openAccessPdf") or {}).get("url")
        if pdf:
            out.append({"kind": "pdf", "url": pdf, "note": "semantic_scholar_oa"})
        arx = (body.get("externalIds") or {}).get("ArXiv")
        if arx:
            rec.setdefault("_arxiv_ids", []).append(arx)
        return out

    def arxiv(self, rec: dict[str, Any]) -> list[dict[str, Any]]:
        ids = list((rec.get("snowball") or {}).get("arxiv_ids") or []) + list(rec.get("_arxiv_ids") or [])
        m = re.match(r"10\.48550/arxiv\.(.+)$", cc.normalize_doi(rec.get("doi")) or "", re.I)
        if m:
            ids.append(m.group(1))
        seen, out = set(), []
        for x in ids:
            x = cc.normalize_arxiv(x) or str(x).strip()
            if x and x not in seen:
                seen.add(x)
                out.append({"kind": "pdf", "url": f"https://arxiv.org/pdf/{x}", "note": "arxiv"})
        return out

    def springer_oa(self, rec: dict[str, Any]) -> list[dict[str, Any]]:
        doi = cc.normalize_doi(rec.get("doi"))
        if not doi or not self.keys.get("springer"):
            return []
        # the JATS document is the full text: fetched like a download, never cached
        return [{"kind": "xml", "url": "https://api.springernature.com/openaccess/jats",
                 "params": {"q": f"doi:{doi}", "api_key": self.keys["springer"]}, "note": "springer_open_access_jats"}]

    def elsevier(self, rec: dict[str, Any]) -> list[dict[str, Any]]:
        doi = cc.normalize_doi(rec.get("doi"))
        if not doi or not doi.startswith("10.1016/") or not self.keys.get("elsevier"):
            return []
        headers = {"X-ELS-APIKey": self.keys["elsevier"], "Accept": "text/xml"}
        if self.keys.get("elsevier_insttoken"):
            headers["X-ELS-Insttoken"] = self.keys["elsevier_insttoken"]
        return [{"kind": "xml", "url": f"https://api.elsevier.com/content/article/doi/{quote(doi, safe='/')}",
                 "params": {"view": "FULL"}, "headers": headers, "note": "elsevier_article_retrieval"}]

    def ieee(self, rec: dict[str, Any]) -> list[dict[str, Any]]:
        doi = cc.normalize_doi(rec.get("doi"))
        if not doi or not doi.startswith("10.1109/") or not self.keys.get("ieee"):
            return []
        status, body, _ = self.http.get_json("https://ieeexploreapi.ieee.org/api/v1/search/articles",
                                             params={"doi": doi, "apikey": self.keys["ieee"], "max_records": 1}, namespace="ft_ieee")
        if status != 200 or not body:
            return []
        out = []
        for art in body.get("articles") or []:
            access = str(art.get("access_type") or "").upper()
            for key in ("pdf_url", "html_url"):
                if art.get(key):
                    # Xplore serves the PDF behind a viewer page: tried, and listed as link if it fails
                    out.append({"kind": "pdf" if key == "pdf_url" and access == "OPEN_ACCESS" else "link",
                                "url": art[key], "note": f"ieee:{access.lower() or 'unknown_access'}"})
        return out

    def locations(self, rec: dict[str, Any]) -> tuple[list[dict[str, Any]], list[str]]:
        found, errors = [], []
        for name in self.sources:
            try:
                for loc in getattr(self, name)(rec):
                    found.append({"source": name, **loc})
            except (cc.HttpError, cc.CacheMiss) as exc:
                errors.append(f"{name}:{self.http.redact(str(exc))[:160]}")
        return found, errors


# ---------------------------------------------------------------------------
# fetch
# ---------------------------------------------------------------------------

def _binary(http: cc.CachedHttp, fetch: BinaryFetch, loc: dict[str, Any], timeout: float) -> tuple[int, bytes]:
    url = loc["url"]
    params = loc.get("params") or {}
    if params:
        url = url + ("&" if "?" in url else "?") + "&".join(f"{k}={quote(str(v), safe=':')}" for k, v in params.items())
    host = re.sub(r"^https?://([^/]+).*$", r"\1", url)
    http._throttle(host)  # same politeness intervals as the index APIs
    status, _hdrs, data = fetch(url, dict(loc.get("headers") or {}), timeout)
    return status, data


def best_link(rec: dict[str, Any], locs: list[dict[str, Any]]) -> str:
    for loc in locs:
        if loc.get("kind") in {"pdf", "link"} and not loc.get("params"):
            return str(loc["url"])
    doi = cc.normalize_doi(rec.get("doi"))
    if doi:
        return f"https://doi.org/{doi}"
    if rec.get("url"):
        return str(rec["url"])
    return "https://scholar.google.com/scholar?q=" + quote(str(rec.get("title") or ""))


def acquire(rec: dict[str, Any], finder: Finder, fetch: BinaryFetch, pdf_dir: Path, timeout: float) -> dict[str, Any]:
    rid = str(rec["record_id"])
    row: dict[str, Any] = {"record_id": rid, "title": rec.get("title"), "doi": cc.normalize_doi(rec.get("doi")) or None,
                           "status": "manual_needed", "source": None, "kind": None, "url": None, "path": None,
                           "sha256": None, "bytes": None, "pages": None, "tried": [], "errors": []}
    for suffix in (".pdf", ".xml"):
        existing = pdf_dir / f"{rid}{suffix}"
        if existing.is_file() and file_check(existing)[0]:
            data = existing.read_bytes()
            row.update(status="auto", source="existing_file", kind=suffix[1:], path=str(existing),
                       sha256=sha256_bytes(data), bytes=len(data))
            row["link"] = best_link(rec, [])
            return row
    locs, errors = finder.locations(rec)
    row["errors"] = errors
    for loc in locs:
        if loc["kind"] not in {"pdf", "xml"}:
            continue
        try:
            status, data = _binary(finder.http, fetch, loc, timeout)
        except Exception as exc:  # noqa: BLE001 - one failed location never stops the record
            row["tried"].append(f"{loc['source']}:{type(exc).__name__}")
            continue
        if status != 200 or not data:
            row["tried"].append(f"{loc['source']}:http_{status}")
            continue
        if loc["kind"] == "pdf":
            ok, why, pages = pdf_check(data)
        else:
            (ok, why), pages = xml_check(data), None
        row["tried"].append(f"{loc['source']}:{why}")
        if not ok:
            continue
        pdf_dir.mkdir(parents=True, exist_ok=True)
        dest = pdf_dir / f"{rid}.{loc['kind']}"
        tmp = dest.with_suffix(dest.suffix + ".part")
        tmp.write_bytes(data)
        tmp.replace(dest)
        row.update(status="auto", source=loc["source"], kind=loc["kind"], url=None if loc.get("params") else loc["url"],
                   path=str(dest), sha256=sha256_bytes(data), bytes=len(data), pages=pages, note=loc.get("note"))
        break
    row["link"] = best_link(rec, locs)
    return row


def phase2_records(path: str | Path) -> list[dict[str, Any]]:
    """Records Phase 1 sends to Phase 2. An applied review decides (pipeline_continue); the automatic routing only
    without one (S500 15.11.2026: a reviewer ACCEPT of an automatic EX1 keeps routing.to_phase2=false)."""
    out = []
    for r in read_jsonl(path):
        routing = r.get("routing") or {}
        if r.get("pipeline_continue") is False:
            continue
        if r.get("pipeline_continue") is not True and routing.get("to_phase2") is False:
            continue
        out.append(r)
    return out


def write_checklist(path: Path, rows: list[dict[str, Any]], previous: dict[str, str]) -> None:
    from openpyxl import Workbook  # noqa: PLC0415
    from openpyxl.styles import Alignment, Font, PatternFill  # noqa: PLC0415

    wb = Workbook()
    ws = wb.active
    ws.title = "checkliste"
    for c, name in enumerate(CHECKLIST_COLUMNS, 1):
        cell = ws.cell(1, c, name)
        cell.font = Font(bold=True)
        cell.fill = PatternFill("solid", fgColor="D9EAF7")
    for r, row in enumerate(rows, 2):
        ws.cell(r, 1, row["record_id"])
        ws.cell(r, 2, row.get("title") or "")
        link = ws.cell(r, 3, row.get("link") or "")
        if row.get("link"):
            link.hyperlink = row["link"]
            link.font = Font(color="0563C1", underline="single")
        decision = ws.cell(r, 4, previous.get(row["record_id"], ""))
        decision.number_format = "@"
        decision.fill = PatternFill("solid", fgColor="FFF2CC")
        for c in (2, 3):
            ws.cell(r, c).alignment = Alignment(wrap_text=True, vertical="top")
    for col, width in zip("ABCD", (34, 70, 50, 60)):
        ws.column_dimensions[col].width = width
    ws.freeze_panes = "A2"
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)


def read_checklist(path: Path) -> list[dict[str, Any]]:
    from openpyxl import load_workbook  # noqa: PLC0415

    wb = load_workbook(path, data_only=True)
    ws = wb["checkliste"] if "checkliste" in wb.sheetnames else wb.active
    headers = [str(ws.cell(1, c).value or "").strip().lower() for c in range(1, ws.max_column + 1)]
    missing = [c for c in CHECKLIST_COLUMNS if c not in headers]
    if missing:
        raise SystemExit(f"{path}: columns missing: {missing}")
    out = []
    for r in range(2, ws.max_row + 1):
        row = {h: ws.cell(r, i + 1).value for i, h in enumerate(headers) if h}
        if row.get("record_id"):
            row["_row"] = r
            out.append(row)
    return out


def cmd_fetch(a: argparse.Namespace) -> int:
    out = Path(a.output_dir)
    out.mkdir(parents=True, exist_ok=True)
    pdf_dir = Path(a.pdf_dir)
    keys = {"openalex": os.environ.get("OPENALEX_API_KEY", ""), "s2": os.environ.get("S2_API_KEY") or os.environ.get("SEMANTIC_SCHOLAR_API_KEY", ""),
            "springer": os.environ.get("SPRINGER_API_KEY", ""), "elsevier": os.environ.get("ELSEVIER_API_KEY", ""),
            "elsevier_insttoken": os.environ.get("ELSEVIER_INSTTOKEN", ""), "ieee": os.environ.get("IEEE_API_KEY", ""),
            "mailto": a.mailto or os.environ.get("CTIPEDIA_MAILTO", "")}
    sources = [s.strip() for s in a.sources.split(",") if s.strip()]
    bad = [s for s in sources if s not in SOURCE_ORDER]
    if bad:
        raise SystemExit(f"unknown sources: {bad}")
    # three retries (about 7 s): a source that is down must not hold up a wave for hours
    http = cc.CachedHttp(Path(a.cache_dir), transport=getattr(a, "_transport", None), offline=a.offline,
                         secrets=[v for v in keys.values() if v], log=print, max_retries=3,
                         intervals={"api.openalex.org": 0.04 if keys["openalex"] else 0.12, "api.unpaywall.org": 0.12,
                                    "arxiv.org": 3.0, "export.arxiv.org": 3.0})
    finder = Finder(http, keys, sources, print)
    fetch = getattr(a, "_fetch", None) or requests_binary_fetch(f"CTIpedia-fulltext/{ACQ_VERSION}" + (f" (mailto:{keys['mailto']})" if keys["mailto"] else ""))
    records = phase2_records(a.phase1_master)
    rows = [acquire(r, finder, fetch, pdf_dir, a.timeout) for r in records]
    for r in rows:  # secrets never reach an output
        r["errors"] = [http.redact(e) for e in r.get("errors") or []]
    write_jsonl(out / "fulltext_acquisition.jsonl", rows)
    manual = [r for r in rows if r["status"] != "auto"]
    checklist = out / "fulltext_checklist.xlsx"
    previous = {}
    if checklist.exists():
        previous = {str(r["record_id"]): str(r.get("entscheidung") or "") for r in read_checklist(checklist)}
    write_checklist(checklist, manual, previous)
    try:
        from slr_core import write_xlsx  # noqa: PLC0415

        cols = ["record_id", "title", "doi", "status", "source", "kind", "path", "bytes", "pages", "link", "tried", "errors"]
        write_xlsx(rows, out / "fulltext_acquisition_report.xlsx", [(c, c) for c in cols], sheet_name="acquisition")
    except Exception as exc:  # noqa: BLE001
        print(f"[fulltext] report workbook not written: {exc}", file=sys.stderr)
    stats = {"version": ACQ_VERSION, "records": len(rows), "auto": len(rows) - len(manual), "manual_needed": len(manual),
             "by_source": {s: sum(1 for r in rows if r.get("source") == s) for s in SOURCE_ORDER + ["existing_file"]},
             "sources": sources, "keys_present": {k: bool(v) for k, v in keys.items()}, "created_utc": utc_now()}
    write_json(out / "fulltext_fetch_summary.json", stats)
    print(json.dumps({k: stats[k] for k in ("records", "auto", "manual_needed")}))
    return 0


def _clean_path(value: Any) -> str:
    return str(value or "").strip().strip('"').strip("'").strip()


def cmd_apply(a: argparse.Namespace) -> int:
    from openpyxl.utils import get_column_letter  # noqa: PLC0415

    out = Path(a.output_dir)
    rows = read_jsonl(out / "fulltext_acquisition.jsonl")
    if not rows and not (out / "fulltext_acquisition.jsonl").exists():
        raise SystemExit("fulltext_acquisition.jsonl missing: run fetch first")
    checklist = out / "fulltext_checklist.xlsx"
    entries = read_checklist(checklist) if checklist.exists() else []
    manual_ids = {r["record_id"] for r in rows if r["status"] != "auto"}
    listed = {str(e["record_id"]) for e in entries}
    problems = []
    if manual_ids - listed:
        problems.append(f"Zeilen fehlen in der Checkliste: {sorted(manual_ids - listed)[:10]}")
    col = get_column_letter(CHECKLIST_COLUMNS.index("entscheidung") + 1)
    decided: dict[str, dict[str, Any]] = {}
    for e in entries:
        rid = str(e["record_id"])
        if rid not in manual_ids:
            continue
        value = _clean_path(e.get("entscheidung"))
        cell = f"checkliste!{col}{e['_row']}"
        if not value:
            problems.append(f"OFFEN  {cell}: {rid} - Pfad zu PDF/XML oder EX9 eintragen")
            continue
        if value.upper() == "EX9":
            decided[rid] = {"decision": "EX9"}
            continue
        ok, why = file_check(Path(value))
        if not ok:
            problems.append(f"PRUEFEN {cell}: {rid} - {value!r}: {why} (Pfad zu einer PDF-/XML-Datei oder EX9)")
            continue
        decided[rid] = {"decision": "path", "path": str(Path(value))}
    if problems:
        text = f"Checkliste: {checklist}\n" + "\n".join(problems) + "\n"
        (out / "fulltext_checklist_open_items.txt").write_text(text, encoding="utf-8")
        print(text, file=sys.stderr)
        return 2
    pdf_map, ex9, ids = [], [], []
    for r in rows:
        rid = r["record_id"]
        if r["status"] == "auto":
            pdf_map.append({"record_id": rid, "pdf_path": r["path"], "source": r["source"]})
            ids.append(rid)
        elif decided[rid]["decision"] == "EX9":
            ex9.append({"record_id": rid, "title": r.get("title"), "doi": r.get("doi"), "exclude_code": "EX9",
                        "reason": "Not Accessible: kein nutzbarer Volltext (Checkliste)", "tried": r.get("tried")})
        else:
            pdf_map.append({"record_id": rid, "pdf_path": decided[rid]["path"], "source": "checklist"})
            ids.append(rid)
    import csv  # noqa: PLC0415

    with (out / "phase2_manual_pdf_map_snowball.csv").open("w", encoding="utf-8-sig", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["record_id", "pdf_path"], extrasaction="ignore")
        w.writeheader()
        w.writerows(pdf_map)
    (out / "IDs_phase2_snowball.txt").write_text("".join(x + "\n" for x in ids), encoding="utf-8")
    write_jsonl(out / "fulltext_ex9.jsonl", ex9)
    summary = {"version": ACQ_VERSION, "reports_sought": len(rows), "auto": sum(1 for r in rows if r["status"] == "auto"),
               "checklist_path": sum(1 for x in pdf_map if x["source"] == "checklist"), "not_retrieved_EX9": len(ex9),
               "to_phase2": len(ids), "ex9_record_ids": [x["record_id"] for x in ex9], "applied_utc": utc_now()}
    write_json(out / "fulltext_acquisition_summary.json", summary)
    (out / "fulltext_checklist_open_items.txt").write_text("Checkliste vollstaendig.\n", encoding="utf-8")
    print(json.dumps({k: summary[k] for k in ("reports_sought", "auto", "checklist_path", "not_retrieved_EX9", "to_phase2")}))
    return 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="Full texts of a snowball wave: legal sources, then a four-column checklist.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fetch")
    f.add_argument("--phase1-master", required=True, help="reviewed Phase-1 CONTINUE master of the wave")
    f.add_argument("--pdf-dir", required=True, help="where full texts are saved (outside the repository)")
    f.add_argument("--output-dir", required=True)
    f.add_argument("--cache-dir", required=True, help="cache of metadata API answers (no full texts)")
    f.add_argument("--sources", default=",".join(SOURCE_ORDER))
    f.add_argument("--mailto", default="")
    f.add_argument("--timeout", type=float, default=90.0)
    f.add_argument("--offline", action="store_true", help="replay cached API answers only")
    p = sub.add_parser("apply")
    p.add_argument("--output-dir", required=True)
    return ap


def main(argv: list[str] | None = None, *, transport: Any = None, fetch: BinaryFetch | None = None) -> int:
    a = build_parser().parse_args(argv)
    a._transport, a._fetch = transport, fetch
    return {"fetch": cmd_fetch, "apply": cmd_apply}[a.cmd](a)


if __name__ == "__main__":
    raise SystemExit(main())
