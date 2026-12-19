#!/usr/bin/env python3
"""Offline test fixtures for the GROBID architecture (tests only, never used by the pipeline).

* make_paper(spec): a synthetic scholarly paper as PDF (PyMuPDF) plus the TEI that GROBID
  0.9.1 would return for it (same text, sentence coordinates, citation callouts, figure,
  table, footnote, annex, reference list). Callouts are written in the sentence text as
  {{b0|[1]}} -> PDF text "[1]", TEI <ref type="bibr" target="#b0">[1]</ref>.
* tei_from_pdf_text(path): a generic TEI built from the PDF text layer (for PDFs without a
  registered TEI): numbered headings become sections, "[n]" markers become callouts into
  the "References" list.
* MockGrobid: a local HTTP server with GROBID's REST API (/api/isalive, /api/version,
  /api/processFulltextDocument). It records the form fields of every request, serves the
  registered TEI by PDF SHA-256 (else tei_from_pdf_text), and can answer 503 once or a
  GROBID error code for chosen PDFs.
"""
from __future__ import annotations

import hashlib
import json
import re
import tempfile
import threading
from email.parser import BytesParser
from email.policy import default as email_default
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

CALLOUT_RE = re.compile(r"\{\{(b\d+)\|(.*?)\}\}")
TEI_NS = "http://www.tei-c.org/ns/1.0"


def _plain(text: str) -> str:
    """Sentence text as printed in the PDF (callout markup removed)."""
    return CALLOUT_RE.sub(lambda m: m.group(2), text)


def _tei_inline(text: str) -> str:
    out, pos = [], 0
    for m in CALLOUT_RE.finditer(text):
        out.append(escape(text[pos:m.start()]))
        out.append(f'<ref type="bibr" target="#{m.group(1)}">{escape(m.group(2))}</ref>')
        pos = m.end()
    out.append(escape(text[pos:]))
    return "".join(out)


def _s(text: str, page: int, y: int) -> str:
    return f'<s coords="{page},72.00,{y}.00,450.00,10.00">{_tei_inline(text)}</s>'


def _person(forename: str, surname: str) -> str:
    fn = f'<forename type="first">{escape(forename)}</forename>' if forename else ""
    return f"<persName>{fn}<surname>{escape(surname)}</surname></persName>"


def make_tei(spec: dict[str, Any], *, version: str = "0.9.1") -> str:
    y = 100
    parts = ['<?xml version="1.0" encoding="UTF-8"?>',
             f'<TEI xml:space="preserve" xmlns="{TEI_NS}" xmlns:xlink="http://www.w3.org/1999/xlink">',
             '<teiHeader xml:lang="en"><fileDesc><titleStmt>',
             f'<title level="a" type="main">{escape(spec["title"])}</title></titleStmt>',
             '<publicationStmt><publisher/><availability status="unknown"><licence/></availability></publicationStmt>',
             '<sourceDesc><biblStruct><analytic>']
    for fn, sn in spec.get("authors") or []:
        parts.append(f"<author>{_person(fn, sn)}</author>")
    parts.append(f'<title level="a" type="main">{escape(spec["title"])}</title></analytic>')
    parts.append(f'<monogr><imprint><date type="published" when="{spec.get("year") or ""}"/></imprint></monogr>')
    if spec.get("doi"):
        parts.append(f'<idno type="DOI">{escape(spec["doi"])}</idno>')
    parts.append("</biblStruct></sourceDesc></fileDesc>")
    parts.append(f'<encodingDesc><appInfo><application version="{version}" ident="GROBID" when="2026-10-20T10:00+0000">'
                 '<desc>GROBID - A machine learning software for extracting information from scholarly documents</desc>'
                 '<ref target="https://github.com/kermitt2/grobid"/></application></appInfo></encodingDesc><profileDesc>')
    if spec.get("keywords"):
        parts.append("<textClass><keywords>" + "".join(f"<term>{escape(k)}</term>" for k in spec["keywords"]) + "</keywords></textClass>")
    if spec.get("abstract"):
        parts.append("<abstract><div><p>" + "".join(_s(t, 1, y + i * 12) for i, t in enumerate(spec["abstract"])) + "</p></div></abstract>")
    parts.append('</profileDesc></teiHeader><text xml:lang="en"><body>')

    def section(sec: dict[str, Any]) -> str:
        page = int(sec.get("page") or 1)
        head = f'<head n="{escape(sec["n"])}">{escape(sec["head"])}</head>' if sec.get("n") else f'<head>{escape(sec["head"])}</head>'
        body = "".join(f'<p coords="{page},72,100,450,100">' + "".join(_s(t, int(sec.get("page") or 1), 120 + i * 12) for i, t in enumerate(par)) + "</p>"
                       for par in sec.get("paragraphs") or [])
        subs = "".join(section(sub) for sub in sec.get("subsections") or [])
        return f"<div>{head}{body}{subs}</div>"

    for sec in spec.get("sections") or []:
        parts.append(section(sec))
    for fig in spec.get("figures") or []:
        ftype = ' type="table"' if fig.get("table") else ""
        rows = ""
        if fig.get("rows"):
            rows = "<table>" + "".join("<row>" + "".join(f"<cell>{escape(c)}</cell>" for c in row) + "</row>" for row in fig["rows"]) + "</table>"
        parts.append(f'<figure{ftype} xml:id="{fig["id"]}" coords="{fig["page"]},72,300,450,200"><head>{escape(fig["head"])}</head>'
                     f'<label>{escape(fig.get("label") or "")}</label><figDesc>{escape(fig["desc"])}</figDesc>{rows}</figure>')
    for note in spec.get("footnotes") or []:
        parts.append(f'<note place="foot" xml:id="foot_{note["n"]}" n="{note["n"]}" coords="{note["page"]},72,700,450,10">{escape(note["text"])}</note>')
    parts.append("</body><back>")
    if spec.get("acknowledgement"):
        parts.append(f'<div type="acknowledgement"><div><head>Acknowledgements</head><p><s>{escape(spec["acknowledgement"])}</s></p></div></div>')
    for sec in spec.get("annex") or []:
        parts.append(f'<div type="annex">{section(sec)}</div>')
    parts.append('<div type="references"><listBibl>')
    for ref in spec.get("references") or []:
        authors = "".join(f"<author>{_person(fn, sn)}</author>" for fn, sn in ref.get("authors") or [])
        idno = f'<idno type="DOI">{escape(ref["doi"])}</idno>' if ref.get("doi") else ""
        venue = f'<title level="j">{escape(ref["venue"])}</title>' if ref.get("venue") else ""
        parts.append(f'<biblStruct xml:id="{ref["id"]}"><analytic><title level="a" type="main">{escape(ref["title"])}</title>{authors}{idno}</analytic>'
                     f'<monogr>{venue}<imprint><date type="published" when="{ref.get("year") or ""}"/></imprint></monogr>'
                     f'<note type="raw_reference">{escape(ref.get("raw") or ref["title"])}</note></biblStruct>')
    parts.append("</listBibl></div></back></text></TEI>")
    return "".join(parts)


def _page_texts(spec: dict[str, Any]) -> dict[int, list[str]]:
    """What the PDF prints on every page (same text as the TEI, plus running head and page number)."""
    pages: dict[int, list[str]] = {}

    def add(page: int, text: str) -> None:
        pages.setdefault(int(page), []).append(text)

    add(1, spec["title"])
    add(1, ", ".join(f"{fn} {sn}".strip() for fn, sn in spec.get("authors") or []))
    if spec.get("abstract"):
        add(1, "Abstract. " + " ".join(_plain(t) for t in spec["abstract"]))
    if spec.get("keywords"):
        add(1, "Keywords: " + "; ".join(spec["keywords"]))

    def section(sec: dict[str, Any]) -> None:
        add(int(sec.get("page") or 1), f'{sec.get("n") or ""} {sec["head"]}'.strip())
        for par in sec.get("paragraphs") or []:
            add(int(sec.get("page") or 1), " ".join(_plain(t) for t in par))
        for sub in sec.get("subsections") or []:
            section(sub)

    for sec in spec.get("sections") or []:
        section(sec)
    for fig in spec.get("figures") or []:
        add(fig["page"], f'{fig["head"]} {fig["desc"]}')
        for row in fig.get("rows") or []:
            add(fig["page"], "   ".join(row))
    for note in spec.get("footnotes") or []:
        add(note["page"], f'{note["n"]} {note["text"]}')
    for sec in spec.get("annex") or []:
        section(sec)
    if spec.get("acknowledgement"):
        last = max(pages)
        add(last, "Acknowledgements " + spec["acknowledgement"])
    ref_page = max(pages) + 1 if spec.get("references_on_new_page", True) else max(pages)
    add(ref_page, "References")
    for i, ref in enumerate(spec.get("references") or [], 1):
        add(ref_page, f"[{i}] " + (ref.get("raw") or ref["title"]))
    return pages


def make_pdf(spec: dict[str, Any], path: str | Path) -> Path:
    import fitz  # noqa: PLC0415 - PyMuPDF is a pipeline requirement

    path = Path(path)
    doc = fitz.open()
    pages = _page_texts(spec)
    for number in range(1, max(pages) + 1):
        page = doc.new_page(width=595, height=842)
        page.insert_text((72, 40), f'{spec.get("running_head") or "Journal of Synthetic Test Papers"}', fontsize=8)
        rect = fitz.Rect(72, 60, 523, 800)
        text = "\n\n".join(pages.get(number) or [""])
        rc = page.insert_textbox(rect, text, fontsize=9, fontname="helv")
        if rc < 0:
            raise ValueError(f"text does not fit on page {number} of {path.name}; shorten the spec")
        page.insert_text((290, 820), str(number), fontsize=8)
    doc.set_metadata({"title": spec["title"]})
    path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(path))
    doc.close()
    return path


def make_paper(spec: dict[str, Any], pdf_path: str | Path, *, version: str = "0.9.1") -> tuple[Path, str, str]:
    """(pdf path, pdf sha256, TEI text)."""
    pdf = make_pdf(spec, pdf_path)
    return pdf, hashlib.sha256(pdf.read_bytes()).hexdigest(), make_tei(spec, version=version)


def cti_paper_spec(title: str, *, doi: str | None = None, year: int = 2020, cited_definition: bool = True,
                   seed: int = 0) -> dict[str, Any]:
    """A short CTI paper: abstract, four sections over three pages, figure, table, footnote,
    annex and three references (one of them MISP, which is a corpus record)."""
    defin = ("Cyber threat intelligence (CTI) is evidence-based knowledge about existing or emerging threats "
             "that can be used to inform decisions {{b0|[1]}}.") if cited_definition else (
             "We define cyber threat intelligence as analysed information about adversaries that supports defensive decisions.")
    variants = ["organizations", "security teams", "analysts", "sharing communities"]
    v = variants[seed % len(variants)]
    return {
        "title": title, "doi": doi, "year": year, "authors": [("Alice", "Example"), ("Bob", "Tester")],
        "keywords": ["cyber threat intelligence", "information sharing"],
        "abstract": [f"Cyber threat intelligence sharing helps {v} to defend against attacks.",
                     "This paper studies how threat intelligence is produced, shared and used, and which barriers occur in practice.",
                     "We report results from a study with practitioners and derive recommendations for sharing platforms.",
                     "The findings show that timeliness, trust between partners and feedback from consumers decide whether shared intelligence is used.",
                     "We discuss implications for the design of threat intelligence platforms and for future research on intelligence sharing."],
        "sections": [
            {"n": "1", "head": "Introduction", "page": 1, "paragraphs": [[
                defin,
                "Threat intelligence platforms collect indicators and reports from many sources and distribute them to consumers.",
                "Several platforms support the exchange of indicators between " + v + " {{b1|[2,}}{{b2|3]}}.",
                "However, the quality of shared intelligence and the trust between partners remain open problems.",
            ]]},
            {"n": "2", "head": "Related Work", "page": 2, "paragraphs": [[
                "Prior studies of threat intelligence platforms compare formats such as STIX and TAXII and their adoption.",
                "Wagner et al. describe the design of a collaborative threat intelligence sharing platform {{b1|[2]}}.",
                "Surveys of technical threat intelligence summarise indicator types and their limits {{b2|[3]}}.",
            ]], "subsections": [{"n": "2.1", "head": "Sharing models", "page": 2, "paragraphs": [[
                "Peer-to-peer and hub-and-spoke sharing models differ in their trust assumptions and governance.",
                "Communities such as ISACs act as intermediaries that validate and redistribute intelligence.",
            ]]}]},
            {"n": "3", "head": "Method", "page": 3, "paragraphs": [[
                "We interviewed twelve security analysts from different sectors about their intelligence processes.",
                "The interviews covered collection, analysis, dissemination and the use of intelligence in decisions.",
                "Each interview lasted about one hour and was transcribed and coded by two researchers.",
            ]]},
            {"n": "4", "head": "Results and Discussion", "page": 3, "paragraphs": [[
                "Analysts reported that shared indicators are often outdated when they arrive.",
                "Feedback from consumers is rarely returned to the producers of intelligence.",
                "Organisations that integrate intelligence into detection rules report the highest value.",
            ]]},
        ],
        "figures": [
            {"id": "fig_0", "page": 2, "head": "Fig. 1.", "label": "1", "desc": "Overview of the threat intelligence sharing process."},
            {"id": "tab_0", "page": 3, "head": "Table 1", "label": "1", "desc": "Comparison of sharing platforms.", "table": True,
             "rows": [["Platform", "Format"], ["MISP", "MISP JSON"], ["OpenCTI", "STIX 2.1"]]},
        ],
        "footnotes": [{"n": "1", "page": 1, "text": "See the documentation of the platforms for details."}],
        "annex": [{"head": "Appendix A", "page": 4, "paragraphs": [[
            "The appendix lists the interview questions about threat intelligence sharing and use.",
        ]]}],
        "acknowledgement": "We thank the interview partners for their time.",
        "references": [
            {"id": "b0", "title": "Definition: Threat Intelligence", "authors": [("Rob", "McMillan")], "year": 2013,
             "venue": "Gartner Research", "raw": "R. McMillan. Definition: Threat Intelligence. Gartner, 2013."},
            {"id": "b1", "title": "MISP: The Design and Implementation of a Collaborative Threat Intelligence Sharing Platform",
             "authors": [("Cynthia", "Wagner"), ("Alexandre", "Dulaunoy"), ("Gerard", "Wagener"), ("Andras", "Iklody")],
             "year": 2016, "doi": "10.1145/2994539.2994542", "venue": "Proceedings of the 2016 ACM Workshop on Information Sharing and Collaborative Security",
             "raw": "C. Wagner, A. Dulaunoy, G. Wagener, A. Iklody. MISP: The design and implementation of a collaborative threat intelligence sharing platform. WISCS 2016."},
            {"id": "b2", "title": "A survey on technical threat intelligence in the age of sophisticated cyber attacks",
             "authors": [("Wiem", "Tounsi"), ("Helmi", "Rais")], "year": 2018, "venue": "Computers & Security",
             "raw": "W. Tounsi, H. Rais. A survey on technical threat intelligence in the age of sophisticated cyber attacks. Computers & Security 72, 2018."},
        ],
    }


# ---------------------------------------------------------------------------
# generic TEI from a PDF text layer (PDFs without a registered TEI)
# ---------------------------------------------------------------------------
_HEADING_RE = re.compile(r"^(\d+(?:\.\d+)*)\.?\s+([A-Z][^.]{2,80})$")
_MARKER_RE = re.compile(r"\[(\d{1,3})\]")


def tei_from_pdf_text(pdf_path: str | Path, *, version: str = "0.9.1") -> str:
    import fitz  # noqa: PLC0415

    from slr_core import split_sentences  # noqa: PLC0415

    with fitz.open(str(pdf_path)) as doc:
        pages = [(i + 1, doc[i].get_text("text") or "") for i in range(len(doc))]
        meta_title = (doc.metadata or {}).get("title") or ""
    lines = [(p, ln.strip()) for p, text in pages for ln in text.splitlines() if ln.strip()]
    title = meta_title or (lines[0][1] if lines else "Untitled")
    refs: list[str] = []
    body: list[tuple[str | None, str | None, list[tuple[int, str]]]] = [(None, None, [])]
    in_refs = False
    for page, line in lines:
        if line.lower() == "references":
            in_refs = True
            continue
        if in_refs:
            m = re.match(r"^\[(\d+)\]\s*(.+)$", line)
            if m:
                refs.append(m.group(2))
            elif refs:
                refs[-1] += " " + line
            continue
        h = _HEADING_RE.match(line)
        if h:
            body.append((h.group(1), h.group(2), []))
        else:
            body[-1][2].append((page, line))
    spec_sections = []
    for n, head, plines in body:
        if not plines:
            continue
        by_page: dict[int, list[str]] = {}
        for page, line in plines:
            by_page.setdefault(page, []).append(line)
        for i, (page, chunk) in enumerate(sorted(by_page.items())):
            sents = [s for s in split_sentences(" ".join(chunk)) if s.strip()]  # GROBID does not break after "et al." either
            sents = [_MARKER_RE.sub(lambda m: f"{{{{b{int(m.group(1)) - 1}|[{m.group(1)}]}}}}" if int(m.group(1)) <= len(refs) else m.group(0), s)
                     for s in sents]
            sec: dict[str, Any] = {"head": head or "Text", "page": page, "paragraphs": [sents]}
            if n and i == 0:
                sec["n"] = n
            spec_sections.append(sec)
    spec = {"title": title, "authors": [], "year": None, "sections": spec_sections,
            "references": [{"id": f"b{i}", "title": r[:200], "raw": r, "authors": []} for i, r in enumerate(refs)]}
    return make_tei(spec, version=version)


# ---------------------------------------------------------------------------
# mock GROBID service
# ---------------------------------------------------------------------------
class MockGrobid:
    def __init__(self, *, version: str = "0.9.1", tei_by_sha: dict[str, str] | None = None,
                 errors: dict[str, str] | None = None, busy_once: set[str] | None = None, synthesize: bool = True,
                 port: int = 0):
        self.port = int(port)
        self.version = version
        self.tei_by_sha = dict(tei_by_sha or {})
        self.errors = dict(errors or {})  # sha -> GROBID error code (answered with HTTP 500)
        self.busy_once = set(busy_once or set())
        self.synthesize = synthesize
        self.requests: list[dict[str, Any]] = []
        self.lock = threading.Lock()
        self.server: ThreadingHTTPServer | None = None
        self.thread: threading.Thread | None = None

    @property
    def url(self) -> str:
        assert self.server is not None
        return f"http://127.0.0.1:{self.server.server_address[1]}"

    def __enter__(self) -> "MockGrobid":
        mock = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:  # quiet
                return

            def _send(self, code: int, body: str, ctype: str = "text/plain") -> None:
                data = body.encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self) -> None:  # noqa: N802
                if self.path.startswith("/api/isalive"):
                    self._send(200, "true")
                elif self.path.startswith("/api/version"):
                    self._send(200, json.dumps({"version": mock.version, "revision": "mock"}), "application/json")
                else:
                    self._send(404, "not found")

            def do_POST(self) -> None:  # noqa: N802
                if not self.path.startswith("/api/processFulltextDocument"):
                    self._send(404, "not found")
                    return
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length)
                msg = BytesParser(policy=email_default).parsebytes(
                    b"Content-Type: " + self.headers["Content-Type"].encode("latin-1") + b"\r\n\r\n" + raw)
                fields: dict[str, list[str]] = {}
                pdf = b""
                for part in msg.iter_parts():
                    name = part.get_param("name", header="content-disposition")
                    payload = part.get_payload(decode=True) or b""
                    if name == "input":
                        pdf = payload
                    else:
                        fields.setdefault(str(name), []).append(payload.decode("utf-8"))
                sha = hashlib.sha256(pdf).hexdigest()
                with mock.lock:
                    mock.requests.append({"sha": sha, "fields": fields, "bytes": len(pdf)})
                    if sha in mock.busy_once:
                        mock.busy_once.discard(sha)
                        self._send(503, "busy")
                        return
                if sha in mock.errors:
                    self._send(500, f"[{mock.errors[sha]}] mock error for {sha[:8]}")
                    return
                tei = mock.tei_by_sha.get(sha)
                if tei is None and mock.synthesize:
                    with tempfile.TemporaryDirectory() as tmpdir:
                        tmp = Path(tmpdir) / "upload.pdf"
                        tmp.write_bytes(pdf)
                        tei = tei_from_pdf_text(tmp, version=mock.version)
                if tei is None:
                    self._send(500, "[NO_BLOCKS] no text")
                    return
                self._send(200, tei, "application/xml")

        self.server = ThreadingHTTPServer(("127.0.0.1", self.port), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        return self

    def __exit__(self, *exc: Any) -> None:
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()
