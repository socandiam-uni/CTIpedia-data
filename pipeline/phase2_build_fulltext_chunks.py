#!/usr/bin/env python3
from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
from collections import Counter
from pathlib import Path
from typing import Any

from slr_core import (
    PHASE2_MIN_ENGLISH_RATIO,
    check_document_for_phase2,
    extract_document_pages_for_evidence,
    guess_pdf_matches,
    load_jsonl,
    load_term_lists,
    save_jsonl,
    section_heading_words,
    split_at_boundaries,
    split_sentences,
    write_link_report,
    write_xlsx,
)
from slr_review import write_review_bundle
from slr_validate import write_validation_artifacts

# Heading numbering: "3", "3.2", "3.2)", Roman "IV." (IEEE), lettered "A." / "B)" (sub-sections,
# appendices). Lettered numbering needs the separator so that a heading word is not taken for
# an initial ("A Framework" stays a title).
_NUMBERING = r"(?:\d+(?:\.\d+)*[.)]?\s*|[IVXLC]{1,6}[.)]\s*|[A-Z][.)]\s+)"


def _word_alternatives(words: list[str]) -> str:
    alts = []
    for word in sorted(words, key=len, reverse=True):
        alts.append(re.escape(word).replace(r"\ \&\ ", r"\s*&\s*").replace(r"\ ", r"\s+"))
    return "|".join(alts)


def _heading_pattern(words: list[str]) -> re.Pattern[str]:
    """Full-line heading pattern: optional numbering, one heading word, optional colon."""
    return re.compile(rf"^\s*{_NUMBERING}?(?:{_word_alternatives(words)})\s*:?\s*$", re.I)


# Heading words come from term_lists.json (section_headings); the XML extractor
# in slr_core uses the same words. Order matters: the first matching type wins.
SECTION_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (section, _heading_pattern(words)) for section, words in section_heading_words()
]


def _structural_words() -> dict[str, list[str]]:
    spec = ((load_term_lists().get("section_headings") or {}).get("structural")) or {}
    return {key: [str(w).casefold() for w in spec.get(key) or []] for key in ("appendix", "back_matter")}


_STRUCTURAL = _structural_words()
# "Appendix", "APPENDIX A", "Appendix B: Interview guide", "A. Appendix", "Appendix. The ..."
APPENDIX_PATTERN = re.compile(
    rf"^\s*{_NUMBERING}?(?:{_word_alternatives(_STRUCTURAL['appendix'] or ['appendix'])})"
    r"(?:\s+(?:[A-Z]|[IVX]{1,4}|\d{1,2})(?:\.\d+)*)?\s*(?:[:.\-–—]\s*.*)?$", re.I)
BACK_MATTER_PATTERN = re.compile(
    rf"^\s*{_NUMBERING}?(?:{_word_alternatives(_STRUCTURAL['back_matter'] or ['acknowledgments'])})\s*[:.]?\s*$", re.I)
BACK_MATTER_MIN_POSITION = 0.6  # back matter headings count only in the last 40 % of a document
# v2 (rc4 package): appendix after references, back matter, Roman/lettered/letter-spaced
# headings, reference detection over a text window, chunk-level bibliography filter,
# coverage over content pages.
# v4 (full run 25.11.2026, gate 08b): the reference and back-matter states are left again when the text that
# follows is plainly body text (table column "References"/"Authors", chapter bibliographies, ACM appendices).
CHUNKER_VERSION = "fulltext_chunker_v4_reference_and_back_matter_exit"
# Schema minimum of a chunk text (slr_models.FulltextChunk, SemanticCandidate, EvidenceAtom).
SCHEMA_MIN_CHUNK_CHARS = 40

# rc6 (pilot 24, 03938 Fig. 2 and 00964 Fig. 8): a segment or chunk that the reference filter
# drops (dense years and numbers, e.g. a figure with F1 values) took its figure caption along.
# Rule (author, 31.10.2026): images are not evidence, captions are - they are the authors' own
# text. Captions inside dropped text are kept as chunks of their own (section figure_caption).
# rc7 (pilot 24): appendix and supplement numbering ("Fig. A1", "Table A.2", "Figure S3") is a
# caption as well; before, only digits and roman numerals were recognised (06628 Fig. A1).
CAPTION_START_RE = re.compile(r"^\s*(?:Fig\.?|Figure|FIGURE|Table|TABLE|Tab\.)\s*(?:[A-Z]{1,2}[.\-]?\s?\d+|\d+|[IVX]+)(?:\.\d+)?\s*[.:\u2013\u2014-]?\s", re.I)
# rc7b: a caption line with an explicit separator after its number ("Table 4. Participants.",
# "Table 5: Tasks") is a caption even when it is short; without the separator ("Table 4 shows
# ...") a line needs 40 characters, as before, because it may be running text.
CAPTION_WITH_SEPARATOR_RE = re.compile(r"^\s*(?:Fig\.?|Figure|FIGURE|Table|TABLE|Tab\.)\s*(?:[A-Z]{1,2}[.\-]?\s?\d+|\d+|[IVX]+)(?:\.\d+)?\s*[.:\u2013\u2014-]\s*\S", re.I)
MIN_SHORT_CAPTION_CHARS = 12


def salvage_captions_with_heads(text: str) -> list[tuple[str, str]]:
    """(caption, head) pairs: caption = the caption line plus up to three following lines until
    one ends a sentence (>= 40 characters, chunk minimum); head = the normalized caption line
    itself. The head decides whether a caption is already in the kept text: the following lines
    may belong to the next paragraph or heading and are not a reliable match (rc7)."""
    lines = [ln.strip() for ln in (text or "").splitlines()]
    out: list[tuple[str, str]] = []
    i = 0
    while i < len(lines):
        if CAPTION_START_RE.match(lines[i] + " "):
            parts = [lines[i]]
            j = i + 1
            while j < len(lines) and len(parts) < 4 and lines[j] and not parts[-1].endswith(".") and not CAPTION_START_RE.match(lines[j] + " "):
                parts.append(lines[j]); j += 1
            cap = normalize_text(" ".join(parts))
            if len(cap) >= 40 or (len(cap) >= MIN_SHORT_CAPTION_CHARS and CAPTION_WITH_SEPARATOR_RE.match(lines[i])):
                out.append((cap, normalize_text(lines[i])))
            i = j
        else:
            i += 1
    return out


def salvage_captions(text: str) -> list[str]:
    """Figure/table captions in a block of text (see salvage_captions_with_heads)."""
    return [cap for cap, _ in salvage_captions_with_heads(text)]


def normalize_text(text: str | None) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def approx_tokens(text: str | None) -> int:
    return int(math.ceil(len(text or "") / 4.0))


_LETTER_SPACED = re.compile(r"^\s*(?:\d+(?:\.\d+)*[.)]?\s+)?(?:[A-Za-z&]\s){2,}[A-Za-z&](?:\s{2,}(?:[A-Za-z&]\s){1,}[A-Za-z&])*\s*:?\s*$")


def collapse_letter_spacing(line: str) -> str:
    """'R E F E R E N C E S' -> 'REFERENCES', 'R E L A T E D  W O R K' -> 'RELATED WORK'.

    Only whole lines of single letters separated by single spaces (words by two or more
    spaces) are collapsed; running heads such as 'c o m p u t e r s & s e c u r i t y 7 2'
    keep their digits and are left alone.
    """
    if not line or not _LETTER_SPACED.match(line):
        return line
    stripped = line.strip()
    m = re.match(r"^(\d+(?:\.\d+)*[.)]?\s+)?(.*)$", stripped)
    prefix, body = (m.group(1) or ""), m.group(2)
    words = [w.replace(" ", "") for w in re.split(r"\s{2,}", body.rstrip(": "))]
    return (prefix + " ".join(words)).strip()


def _starts_upper(clean: str) -> bool:
    """Headings start (after their numbering) with a capital letter; 'sharing' or 'model' on a
    line of its own is a wrapped word or a figure label, not a heading."""
    body = re.sub(rf"^\s*{_NUMBERING}", "", clean)
    return bool(body[:1].isupper())


def classify_heading_line(line: str) -> tuple[str | None, bool]:
    """(section type, inline). inline = a paragraph label such as 'Evaluation & Feedback: ...'
    whose line carries body text that must stay in the chunk."""
    collapsed = collapse_letter_spacing(line)
    clean = normalize_text(collapsed)
    if not clean or len(clean) > 120 or (collapsed == line and not _starts_upper(clean)):
        return None, False
    for name, pat in SECTION_PATTERNS:
        if pat.match(clean):
            return name, False
    # Inline headings such as "Evaluation & Feedback: ..."
    m = re.match(rf"^\s*{_NUMBERING}?([A-Z][A-Za-z &/\-]{{2,50}})\s*:\s+\S", line)
    if m:
        candidate = normalize_text(m.group(1))
        for name, pat in SECTION_PATTERNS:
            if pat.match(candidate):
                return name, True
    return None, False


# Inline paragraph labels that summarise the preceding sub-section ("Summary: We note ...")
# do not start a new section.
INLINE_LABELS_WITHOUT_SECTION_CHANGE = {"conclusion", "references", "abstract"}


def classify_heading(line: str) -> str | None:
    return classify_heading_line(line)[0]


def classify_structural_heading(line: str) -> str | None:
    """appendix | back_matter | None (PDF lines; see term_lists section_headings.structural)."""
    clean = normalize_text(collapse_letter_spacing(line))
    if not clean or len(clean) > 120:
        return None
    if APPENDIX_PATTERN.match(clean):
        return "appendix"
    if BACK_MATTER_PATTERN.match(clean):
        return "back_matter"
    return None


# Signals of reference-list entries (bibliography), counted in a text window.
_REF_ENTRY_START = re.compile(r"(?:^|\n)\s*(?:\[\d{1,3}\]|\d{1,3}\.\s+(?=[A-Z][A-Za-z'’\-]+,?\s+(?:[A-Z]\.|[A-Z][a-z])))")
_REF_YEAR = re.compile(r"(?:\(|,\s|\.\s|;\s?)(?:19|20)\d{2}[a-z]?(?:\)|[.,;:]|\s*$)", re.M)
_REF_TOKEN = re.compile(
    r"\b(?:pp\.|vol\.|no\.|doi|proc\.|proceedings|journal|conference|symposium|workshop|transactions|"
    r"available(?: from| at)?:|accessed|retrieved|ieee|acm|springer|elsevier|arxiv|isbn|issn|et al\.|"
    r"in:|eds?\.|tech\. rep\.|https?://)", re.I)
_REF_AUTHOR_LIST = re.compile(
    r"\b[A-Z][a-z’'\-]+,?\s(?:[A-Z]\.\s?){1,3}(?:,|and\b)"      # Smith, J.,   Smith J. and
    r"|\b(?:[A-Z]\.\s?){1,3}[A-Z][a-z’'\-]+,"                    # J. Smith,
    r"|\b[A-Z][a-z’'\-]+\s[A-Z]{1,3}[,.](?=\s+[A-Z])")             # Ahrend JM, Jirotka M.


def reference_signals(text: str) -> dict[str, float]:
    """Counts of bibliography signals in a text, plus their density per 1,000 characters."""
    text = text or ""
    n = max(1, len(text))
    entries = len(_REF_ENTRY_START.findall(text))
    years = len(_REF_YEAR.findall(text))
    tokens = len(_REF_TOKEN.findall(text))
    authors = len(_REF_AUTHOR_LIST.findall(text))
    per_k = 1000.0 / n
    return {"entries": entries, "years": years, "tokens": tokens, "authors": authors,
            "years_per_k": years * per_k, "tokens_per_k": tokens * per_k, "authors_per_k": authors * per_k,
            "chars": len(text)}


def _looks_like_reference_section(lines: list[str], heading_index: int, page: int, total_pages: int, current_section: str) -> bool:
    """Distinguish a real bibliography heading from a table column named References.

    Looks at the text that follows the heading (about 1,500 characters, also across the
    fragmented one-word lines some PDFs have): a bibliography starts with numbered entries,
    or shows years, author lists and venue tokens at a density body text does not reach.
    """
    following: list[str] = []
    size = 0
    for raw in lines[heading_index + 1:]:
        clean = raw.strip()
        if not clean:
            continue
        following.append(clean)
        size += len(clean) + 1
        if size >= 1500:
            break
    window = "\n".join(following)
    sig = reference_signals(window)
    if sig["entries"] >= 2:
        return True
    if sig["chars"] >= 120 and sig["years"] >= 2 and (sig["tokens"] + sig["authors"]) >= 3:
        return True
    if sig["entries"] >= 1 and sig["years"] >= 1 and (sig["tokens"] + sig["authors"]) >= 1:
        return True
    late_document = total_pages > 0 and page / total_pages >= 0.75
    hits = sig["entries"] + sig["years"] + sig["tokens"]
    return bool(late_document and current_section in {"discussion", "conclusion", "future_work", "back_matter", "appendix"} and hits >= 2)


def looks_like_reference_list_text(text: str) -> bool:
    """Chunk-level safety net for bibliographies whose heading was not recognised.

    Body text, also dense related-work text in author-year style, stays below these
    densities; calibrated on the 24 L7 papers (pipeline_fulltext_indexed_selftest.py).
    """
    sig = reference_signals(text)
    if sig["chars"] < 200:
        return False
    if sig["entries"] >= 3 and sig["years"] >= 2:
        return True
    return bool(sig["years_per_k"] >= 4.0 and sig["tokens_per_k"] >= 4.0 and sig["authors_per_k"] >= 2.0)


# Section states of the page walker. "body" and "appendix" are chunked; "references" and
# "back_matter" are not. An appendix heading after the reference list resumes chunking.
CHUNKED_STATES = {"body", "appendix"}

# v4 (full run 25.11.2026, gate 08b review). Before v4 the reference state ended only at an appendix
# heading and the back-matter state only at a recognised heading, so everything after a false start was
# dropped while the page coverage stayed PASS (reference and back-matter pages do not count):
#   05107, 06101 - the column "References" of a review table (cells "[15-16]", "[9]") started the
#                  reference state on page 4 of 23 / 5 of 32; the rest of the paper was lost;
#   00862, 01008 - dissertations with a bibliography after every chapter lost all chapters after the first;
#   00319        - an ACM appendix ("A ...", no word "Appendix") after the references was lost;
#   06614, 00866 - the column "Authors" of a table started the back-matter state (whole tables lost);
#   07149, 05517 - a wrapped word "funding" on a line of its own did the same in running text.
# Rules: a reference heading counts only when the text after it is not plainly body text; the reference
# state is left at a section or chapter heading followed by body text, or at a page that is body text;
# a back-matter heading must start with a capital, must not continue a sentence and must not head a table
# row; the back-matter state is left at a page without back-matter wording.
STATE_EXIT_MIN_CHARS = 800
CHAPTER_HEADING_RE = re.compile(r"^\s*(?:chapter|kapitel)\s+(?:\d{1,2}|[IVXL]{1,5})\b", re.I)
BACK_MATTER_WORDING_RE = re.compile(
    r"acknowledg|thank|grateful|gratitude|fund|grant|sponsor|declar|conflicts? of interest|competing|contribution|"
    r"conceptuali[sz]ation|writing\s*[–-]|consent|ethic|approval|availab|biograph|received (?:the|his|her)|"
    r"is (?:currently |now )?(?:an?|the) (?:assistant |associate |full )?(?:professor|lecturer|researcher|student|doctoral|ph\.?d)|"
    r"research interests|interests include|member of|fellow|orcid|e-?mail|corresponding|licen[cs]|copyright|"
    r"rights reserved|permission|disclaimer|views (?:and|expressed)|supplementary|repository|github", re.I)


# Text after a reference list that is no body text of the paper: author biographies, licence and
# copyright notes, open peer-review reports (Open Research Europe, 01268), declarations. A page or a
# heading window with such wording does not end the reference state (regression run of v4 on 462 records).
AFTER_REFERENCES_NOT_BODY_RE = re.compile(
    r"acknowledg|thank|grateful|received (?:the|his|her)|\b(?:he|she) (?:is|was|has|holds|received|worked|joined|serves)\b|"
    r"research interests|interests include|biograph|about the author|licen[cs]|copyright|rights reserved|peer review|"
    r"reviewer report|referee|orcid|e-?mail|corresponding author|conflicts? of interest|competing interests?|"
    r"author contributions?|data availability|funding", re.I)


# Open peer review appended to the article (Open Research Europe, F1000): once such a page is reached in the
# reference state, the reports and the authors' responses that follow are never body text of the paper.
PEER_REVIEW_RE = re.compile(r"open peer review|reviewer report|referee report|peer review status", re.I)


def leaves_references(text: str) -> bool:
    """The reference state ends at text that starts as plain body text (its first part and the whole
    window) without biography, licence, peer-review or declaration wording."""
    head = (text or "")[:1500]
    return (text_is_plain_body(text) and text_is_plain_body(head)
            and not AFTER_REFERENCES_NOT_BODY_RE.search(head))


def _text_after(lines: list[str], index: int, limit: int = 1500) -> str:
    """The non-empty lines after lines[index], up to about `limit` characters."""
    out: list[str] = []
    size = 0
    for raw in lines[index + 1:]:
        clean = raw.strip()
        if not clean:
            continue
        out.append(clean)
        size += len(clean) + 1
        if size >= limit:
            break
    return "\n".join(out)


_BARE_CITATION_LINE_RE = re.compile(r"^\s*\[\d{1,3}(?:\s*[-–,]\s*\d{1,3})*\][,.;]?\s*$")


def text_is_plain_body(text: str) -> bool:
    """True for running text or table text that is plainly not a bibliography: enough text, and the
    bibliography signals (numbered entries, years, author lists) stay well below a reference list.
    A bare citation cell on a line of its own ("[17]", "[15-16],", the column "References" of a review
    table) is no reference entry and is left out of the count."""
    text = "\n".join(ln for ln in (text or "").splitlines() if not _BARE_CITATION_LINE_RE.match(ln))
    if len(normalize_text(text)) < STATE_EXIT_MIN_CHARS or looks_like_reference_list_text(text):
        return False
    sig = reference_signals(text)
    # tokens: URLs, "available at", venues - a list of web sources (07648, "CISA (2025) ... Available online at")
    return sig["entries"] < 3 and sig["years_per_k"] < 3.5 and sig["authors_per_k"] < 1.5 and sig["tokens_per_k"] < 4.0


def page_starts_reference_list(text: str) -> bool:
    """A page that is a reference list from its first line on (the whole page and its first part look like a
    bibliography). Used to enter the reference state on a page without a heading."""
    text = text or ""
    if any(classify_heading(line) == "references" for line in text.splitlines()):
        return False   # a page with a reference heading is handled at that heading (body text above it stays)
    return (len(normalize_text(text)) >= STATE_EXIT_MIN_CHARS and looks_like_reference_list_text(text)
            and looks_like_reference_list_text(text[:600]))


def page_leaves_back_matter(text: str) -> bool:
    """A page reached in the back-matter state that holds plainly body text (no acknowledgment, funding,
    declaration or biography wording in its first part) ends that state."""
    head = (text or "")[:1500]
    return text_is_plain_body(text) and text_is_plain_body(head) and not BACK_MATTER_WORDING_RE.search(head)


_TABLE_HEADER_CELL_RE = re.compile(r"^[A-Za-z][A-Za-z &/()\-]*$")
AMBIGUOUS_BACK_MATTER_WORDS = {"authors", "funding"}


def _heads_table_row(lines: list[str], index: int) -> bool:
    """lines[index] is one cell of a table header row: at least two of the next three non-empty lines are
    short word-only cells ("Author", "Year", "Type of Study") and none of them is running text. Reference
    fragments ("[1] R.", "Bourgue,", "J.") carry brackets, commas or initials and do not count."""
    following = [ln.strip() for ln in lines[index + 1:] if ln.strip()][:3]
    if len(following) < 3 or any(len(ln) >= 60 for ln in following):
        return False
    cell = lambda ln: len(ln) < 25 and bool(_TABLE_HEADER_CELL_RE.match(ln))
    # the next header cell follows directly ("References / Author / Technology"); a list whose first
    # line is an entry ("[1] Verizon." followed by one-word lines, 00083) is no table header
    return cell(following[0]) and sum(1 for ln in following if cell(ln)) >= 2


def _back_matter_heading_in_context(lines: list[str], index: int) -> bool:
    """A back-matter word on a line of its own is a heading only when it starts with a capital (not a
    wrapped "funding"), the line before does not run on mid-sentence, and it does not head a table row
    ("Authors / Year / Type of study")."""
    clean = normalize_text(collapse_letter_spacing(lines[index]))
    if not _starts_upper(clean):
        return False
    if _heads_table_row(lines, index):
        return False
    body = re.sub(rf"^\s*{_NUMBERING}", "", clean).rstrip(" :.").casefold()
    if body in AMBIGUOUS_BACK_MATTER_WORDS and not clean.isupper():
        # "Authors" / "Funding" can be a wrapped word: the line before must end a sentence or be short
        # (00138: an OCR'd two-column page puts a line of the other column before "ACKNOWLEDGMENTS", so the
        # rule is kept to these two words and to mixed case)
        prev = next((lines[j].strip() for j in range(index - 1, -1, -1) if lines[j].strip()), "")
        if len(prev) >= 50 and re.search(r"[a-z,;]$", prev):
            return False
    return True


def split_page_into_section_segments(text: str, current_section: str, state: str | bool, *, page: int, total_pages: int,
                                     lookahead: str | None = None) -> tuple[list[tuple[str, str]], str, str]:
    """Split one page into (section_hint, text) segments; returns (segments, section, state).

    state: body | references | back_matter | appendix. (A bool is accepted for the old
    in_references flag.) References end only at an appendix heading; back matter ends at
    the next heading of any kind. lookahead = text of the next page, so that a reference
    heading at the foot of a page is judged by the entries that follow on the next page.
    """
    if isinstance(state, bool):
        state = "references" if state else "body"
    segments: list[tuple[str, str]] = []
    buf: list[str] = []
    section = current_section
    lines = (text or "").splitlines()
    window_lines = lines + (lookahead or "").splitlines()
    late = total_pages > 0 and page / max(1, total_pages) >= BACK_MATTER_MIN_POSITION

    def flush() -> None:
        nonlocal buf
        content = "\n".join(buf).strip()
        if content and state in CHUNKED_STATES:
            segments.append((section, content))
        buf = []

    for line_index, raw in enumerate(lines):
        structural = classify_structural_heading(raw)
        if structural == "appendix":
            flush()
            state, section = "appendix", "appendix"
            continue
        if structural == "back_matter" and late and state != "references" and _back_matter_heading_in_context(lines, line_index):
            flush()
            state, section = "back_matter", "back_matter"
            continue
        heading, inline = classify_heading_line(raw)
        if heading == "references":
            if state == "references":
                continue
            letter_spaced = collapse_letter_spacing(raw) != raw
            if ((not inline and _looks_like_reference_section(window_lines, line_index, page, total_pages, section)
                 and not (_heads_table_row(window_lines, line_index)
                          and not looks_like_reference_list_text(_text_after(window_lines, line_index)))
                 and not text_is_plain_body(_text_after(window_lines, line_index)))
                    or (letter_spaced and late)):
                flush()
                state, section = "references", "references"
                continue
            heading = None  # a table column or a sentence called "References"
        if state == "references" and not inline and (heading or CHAPTER_HEADING_RE.match(raw)) \
                and leaves_references(_text_after(window_lines, line_index)):
            # v4: a section or chapter heading followed by body text ends the reference list
            # (a dissertation's next chapter after a chapter bibliography, a false start)
            flush()
            state, section = "body", heading or "unknown"
            continue
        if heading and inline:
            # paragraph label ("Limitations: ..."): the line is body text and stays in the chunk
            if state in {"body", "back_matter"} and heading not in INLINE_LABELS_WITHOUT_SECTION_CHANGE:
                flush()
                section = heading
                state = "body"
            heading = None
        if heading:
            if state in {"references", "appendix"}:
                # a "Results" line inside a reference entry title; sub-headings of an appendix
                # keep the section hint appendix
                if state == "appendix" and raw.strip():
                    buf.append(raw.strip())
                continue
            flush()
            section = heading
            if state == "back_matter":
                state = "body"
            continue
        if state not in CHUNKED_STATES:
            continue
        if raw.strip():
            buf.append(raw.strip())
        elif buf:
            flush()
    flush()
    return segments, section, state


def sentence_units(text: str) -> list[str]:
    clean = normalize_text(text)
    if not clean:
        return []
    parts = [normalize_text(x) for x in split_sentences(clean) if normalize_text(x)]  # shared rule (slr_core)
    return parts or [clean]


def chunk_segment(text: str, *, target_chars: int, max_chars: int, overlap_sentences: int, min_chars: int) -> list[str]:
    sentences = sentence_units(text)
    if not sentences:
        return []
    chunks: list[str] = []
    start = 0
    prev_end = 0  # sentences[:prev_end] are already in an emitted chunk
    while start < len(sentences):
        buf: list[str] = []
        length = 0
        idx = start
        while idx < len(sentences):
            sent = sentences[idx]
            projected = length + (1 if buf else 0) + len(sent)
            if buf and projected > max_chars:
                break
            buf.append(sent)
            length = projected
            idx += 1
            if length >= target_chars:
                break
        if not buf:
            # a sentence longer than one chunk: split at clause or word boundaries (rc4; before,
            # fixed slices cut words and dropped a short remainder)
            pieces = split_at_boundaries(sentences[start], max_chars)
            if len(pieces) > 1 and len(pieces[-1]) < min_chars:
                pieces[-2] = pieces[-2] + " " + pieces.pop()
            chunks.extend(p for p in pieces if len(p) >= min(min_chars, 40))
            start += 1
            prev_end = max(prev_end, start)
            continue
        chunk = " ".join(buf).strip()
        if len(chunk) >= min_chars:
            chunks.append(chunk)
            prev_end = max(prev_end, idx)
        else:
            # rc8 (A/B T1b, 00027 "Table 4: Participant demographics."): a short unit next to a
            # sentence longer than one chunk (a table flattened into one line) formed a chunk of its
            # own below min_chars and was dropped. It now joins the next unit, or the previous chunk.
            fresh = sentences[max(start, prev_end):idx]
            if fresh and idx < len(sentences):
                sentences[idx] = " ".join(fresh + [sentences[idx]])
                start = prev_end = idx
                continue
            if fresh and chunks:
                chunks[-1] = chunks[-1] + " " + " ".join(fresh)
                prev_end = idx
        if idx >= len(sentences):
            # all sentences used: before v2 the overlap step started one more chunk that held
            # only the last sentence again (7.6 % duplicate chunks in the 24 pilot)
            break
        next_start = idx - max(0, overlap_sentences)
        if next_start <= start:
            next_start = start + 1
        start = next_start
    return chunks


def preserve_or_link(rows: list[dict[str, Any]], pdf_dir: str | Path | None, manual_map: str | Path | None) -> list[dict[str, Any]]:
    existing: list[dict[str, Any]] = []
    missing: list[dict[str, Any]] = []
    for row in rows:
        p = Path(str(row.get("pdf_path") or ""))
        if row.get("pdf_path") and p.exists():
            existing.append({**row, "pdf_path": str(p), "pdf_match_method": row.get("pdf_match_method") or "existing_path", "pdf_match_score": row.get("pdf_match_score") or 1.0})
        else:
            missing.append(row)
    linked_missing = guess_pdf_matches(missing, pdf_dir or ".", manual_map) if missing else []
    by_id = {str(r.get("record_id")): r for r in existing + linked_missing}
    return [by_id[str(r.get("record_id"))] for r in rows if str(r.get("record_id")) in by_id]


def review_allows(row: dict[str, Any]) -> bool:
    return row.get("pipeline_continue") is not False



def detect_container_signals(record: dict[str, Any], pages: list[dict[str, Any]]) -> dict[str, Any]:
    """Detect likely books, proceedings containers, or concatenated chapter collections.

    The detector is deliberately conservative: one weak signal does not block an
    article. Metadata declaring a container, or multiple independent structural
    signals, routes the document to manual chapter/container review.
    """
    reference_heading_count = 0
    chapter_heading_count = 0
    abstract_heading_count = 0
    toc_detected = False
    for page_obj in pages:
        page = int(page_obj.get("page") or 0)
        lines = str(page_obj.get("text") or "").splitlines()
        for idx, raw in enumerate(lines):
            clean = normalize_text(raw)
            if not clean:
                continue
            heading = classify_heading(raw)
            if heading == "references" and _looks_like_reference_section(lines, idx, page, len(pages), "unknown"):
                reference_heading_count += 1
            if heading == "abstract":
                abstract_heading_count += 1
            if re.match(r"^\s*(?:chapter|part)\s+(?:[ivxlcdm]+|\d+)\b", clean, re.I):
                chapter_heading_count += 1
            if page <= 12 and re.search(r"\b(?:table of contents|contents)\b", clean, re.I):
                toc_detected = True

    granularity = record.get("granularity") or {}
    hard_metadata_container = bool(
        granularity.get("analytical_unit") == "container_only"
        or granularity.get("requires_chapter_level_screening") is True
    )
    weak_metadata_container = bool(
        granularity.get("container_issue") in {"possible_edited_volume", "possible_proceedings_volume", "possible_handbook"}
    )
    signals: list[str] = []
    if hard_metadata_container:
        signals.append("phase1_container_metadata_hard")
    elif weak_metadata_container:
        signals.append("phase1_container_metadata_weak")
    if toc_detected:
        signals.append("table_of_contents_detected")
    if reference_heading_count >= 2:
        signals.append("multiple_reference_sections")
    if chapter_heading_count >= 3:
        signals.append("multiple_chapter_headings")
    if abstract_heading_count >= 3:
        signals.append("multiple_abstract_sections")
    structural_signals = [s for s in signals if not s.startswith("phase1_container_metadata_")]
    page_count = len(pages)
    # A weak Phase-1 "possible container" flag is not sufficient to block an
    # article-like document.  For <=80 pages require either hard metadata or at
    # least two independent structural signals.  Longer documents remain more
    # conservative: weak metadata + one structural signal is enough for review.
    if page_count <= 80:
        container_likely = bool(hard_metadata_container or len(structural_signals) >= 2)
    else:
        container_likely = bool(hard_metadata_container or len(structural_signals) >= 2 or (weak_metadata_container and len(structural_signals) >= 1))
    return {
        "container_status": "REVIEW_REQUIRED" if container_likely else "PASS",
        "container_signals": signals,
        "references_heading_count": reference_heading_count,
        "chapter_heading_count": chapter_heading_count,
        "abstract_heading_count": abstract_heading_count,
        "toc_detected": toc_detected,
    }

def join_short_chunks(chunks: list[dict[str, Any]], min_chars: int = SCHEMA_MIN_CHUNK_CHARS) -> tuple[list[dict[str, Any]], int, dict[int, list[str]], int]:
    """S500 15.11.2026 (step 08, 16 of 475 records invalid): a caption chunk can be shorter than the schema
    minimum of 40 characters. rc7b keeps short captions with a separator ("Table 4. Participants.", from
    12 characters) and the rc8 caption net adds them as chunks of their own; the chunk model, the semantic
    candidates and the atoms require 40. A chunk below the minimum now joins a neighbour, in this order:
    the previous chunk of the same page, the next chunk of the same page, the previous chunk, the next chunk.
    Nothing is dropped unless the record has no other chunk. Returns (chunks, joined, texts joined into a
    chunk of another page by their own page, dropped)."""
    out = list(chunks)
    joined = dropped = 0
    moved: dict[int, list[str]] = {}
    while True:
        idx = next((i for i, c in enumerate(out) if len(c["text"]) < min_chars), None)
        if idx is None:
            break
        short = out[idx]
        if len(out) == 1:
            out = []
            dropped += 1
            break
        page = int(short["page"])
        neighbours = [j for j in (idx - 1, idx + 1) if 0 <= j < len(out)]
        same_page = [j for j in neighbours if int(out[j]["page"]) == page]
        target = same_page[0] if same_page else neighbours[0]
        host = out[target]
        host["text"] = (host["text"] + " " + short["text"]) if target < idx else (short["text"] + " " + host["text"])
        host["char_len"] = len(host["text"])
        host["est_tokens"] = approx_tokens(host["text"])
        host["text_hash"] = hashlib.sha256(host["text"].encode("utf-8")).hexdigest()
        if int(host["page"]) != page:
            moved.setdefault(page, []).append(normalize_text(short["text"]))
        joined += 1
        del out[idx]
    for n, c in enumerate(out, 1):
        c["document_order"] = n
    return out, joined, moved, dropped


def build_chunks(record: dict[str, Any], pages: list[dict[str, Any]], args: argparse.Namespace) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    chunks: list[dict[str, Any]] = []
    current_section = "unknown"
    state = "body"
    pages_with_text: set[int] = set()
    pages_chunked: set[int] = set()
    content_pages: set[int] = set()  # pages with body or appendix text (coverage denominator)
    appendix_pages: set[int] = set()
    reference_pages: set[int] = set()
    reference_start_page: int | None = None
    reference_like_dropped: list[dict[str, Any]] = []
    raw_segments: list[dict[str, Any]] = []
    short_segments_dropped = 0

    total_pages = max([int(p.get("page") or 0) for p in pages] + [0])
    unfiltered_pages = {int(x) for x in (getattr(args, "unfiltered_pages", None) or ())}
    captions_kept: list[tuple[int, str, str]] = []
    raw_captions: list[tuple[int, str]] = []  # every caption found in the raw page text (coverage check)
    raw_caption_text: dict[tuple[int, str], str] = {}  # (page, head) -> caption with its following lines
    reference_like_pages: set[int] = set()
    reference_state_exits: list[int] = []
    back_matter_exits: list[int] = []
    reference_state_entries: list[int] = []
    peer_review_seen = False
    for page_index, page_obj in enumerate(pages):
        page = int(page_obj.get("page") or len(pages_with_text) + 1)
        raw_text = str(page_obj.get("text") or "")
        if normalize_text(raw_text):
            pages_with_text.add(page)
        if page not in unfiltered_pages:
            # v4: a page of plain body text ends a reference or back-matter state carried over from the
            # previous page (false start, chapter bibliography, appendix without the word "Appendix")
            if state == "references" and PEER_REVIEW_RE.search(raw_text[:600]):
                peer_review_seen = True   # 01268: reports and author responses follow until the end
            if state == "references" and not peer_review_seen and leaves_references(raw_text):
                state, current_section = "body", "unknown"
                reference_state_exits.append(page)
            elif state == "back_matter" and page_leaves_back_matter(raw_text):
                state, current_section = "body", "unknown"
                back_matter_exits.append(page)
            elif state == "body" and total_pages and page / total_pages >= 0.3 and page_starts_reference_list(raw_text):
                # v4: a bibliography page without a recognised heading (books: references after every chapter,
                # one entry per paragraph, each below the 200-character floor of the chunk filter; 01852, 02102)
                state, current_section = "references", "references"
                reference_state_entries.append(page)
        state_before = state
        next_text = str(pages[page_index + 1].get("text") or "") if page_index + 1 < len(pages) else None
        if page in unfiltered_pages:
            # rc6 rescue PROCESS_PAGES_NO_FILTER: the reviewer named this page; its whole text is
            # chunked, no heading, reference or back-matter filter, and the section state stays.
            segments = [("unfiltered_page" if current_section in {"references", "back_matter"} else current_section, raw_text)] if normalize_text(raw_text) else []
        else:
            segments, current_section, state = split_page_into_section_segments(raw_text, current_section, state, page=page, total_pages=total_pages, lookahead=next_text)
        if state == "references" or state_before == "references":
            reference_pages.add(page)
        if state == "references" and state_before != "references" and reference_start_page is None:
            reference_start_page = page
        for section, segment in segments:
            raw_segments.append({"page": page, "section": section, "text": segment})
        # rc7 (pilot 24, D26): a caption is evidence wherever it stands. Text in the states
        # references and back_matter never reached salvage_captions, so captions after the
        # reference list (06628 Fig. A1) or next to author notes (03938 Fig. 2) were lost although
        # the page coverage said 100 %. Every caption of the raw page that is not part of a kept
        # segment is now kept as a caption chunk; the de-duplication below skips captions that
        # end up inside a body chunk anyway.
        page_captions = salvage_captions_with_heads(raw_text)
        raw_captions.extend((page, head) for _, head in page_captions)
        for cap, head in page_captions:
            raw_caption_text.setdefault((page, head), cap)
        kept_text = normalize_text(" ".join(seg for _, seg in segments))
        for cap, head in page_captions:
            if head not in kept_text:
                captions_kept.append((page, "outside_body", cap))

    # A segment shorter than one chunk (a paragraph that continues from the previous page, or
    # the last lines before a heading) was dropped before v2. It now joins the previous
    # segment of the same section (or, failing that, the next one); only noise such as a bare
    # page number is left out.
    merged: list[dict[str, Any]] = []
    for seg in raw_segments:
        text = seg["text"].strip()
        if len(normalize_text(text)) >= args.min_chunk_chars or not merged or merged[-1]["section"] != seg["section"]:
            merged.append({**seg, "text": text, "short": len(normalize_text(text)) < args.min_chunk_chars})
            continue
        merged[-1]["text"] = merged[-1]["text"] + "\n" + text
    final_segments: list[dict[str, Any]] = []
    for idx, seg in enumerate(merged):
        if seg["short"] and len(normalize_text(seg["text"])) < args.min_chunk_chars:
            nxt = merged[idx + 1] if idx + 1 < len(merged) else None
            if nxt is not None and nxt["section"] == seg["section"]:
                nxt["text"] = seg["text"] + "\n" + nxt["text"]
                continue
            if len(re.findall(r"[A-Za-z]", seg["text"])) < 40:
                short_segments_dropped += 1
                continue
        final_segments.append(seg)

    for seg in final_segments:
        page, section, segment = seg["page"], seg["section"], seg["text"]
        if page not in unfiltered_pages and looks_like_reference_list_text(segment):
            reference_like_dropped.append({"page": page, "section_hint": section, "chars": len(segment)})
            reference_like_pages.add(page)
            captions_kept.extend((page, section, c) for c in salvage_captions(segment))
            reference_pages.add(page)
            if reference_start_page is None and total_pages and page / total_pages >= 0.5:
                reference_start_page = page
            continue
        if len(normalize_text(segment)) >= args.min_chunk_chars:
            content_pages.add(page)
        if section == "appendix":
            appendix_pages.add(page)
        for text in chunk_segment(
            segment,
            target_chars=args.target_chunk_chars,
            max_chars=args.max_chunk_chars,
            overlap_sentences=args.overlap_sentences,
            min_chars=min(args.min_chunk_chars, 40),
        ):
            if page not in unfiltered_pages and looks_like_reference_list_text(text):
                reference_like_dropped.append({"page": page, "section_hint": section, "chars": len(text)})
                reference_like_pages.add(page)
                captions_kept.extend((page, section, c) for c in salvage_captions(segment if "\n" in segment else text))
                continue
            pages_chunked.add(page)
            chunks.append({
                "chunk_id": "",
                "page": page,
                "section_hint": section or "unknown",
                "document_order": len(chunks) + 1,
                "text": text,
                "char_len": len(text),
                "est_tokens": approx_tokens(text),
                "text_hash": hashlib.sha256(text.encode("utf-8")).hexdigest(),
                "previous_chunk_id": None,
                "next_chunk_id": None,
                "document_quarter": "",
                "is_first_page_anchor": False,
                "is_last_page_anchor": False,
            })

    seen_caps = {normalize_text(c["text"]) for c in chunks}
    for page, section, cap in captions_kept:
        if cap in seen_caps or any(cap in normalize_text(c["text"]) for c in chunks if int(c["page"]) == page):
            continue
        seen_caps.add(cap)
        pages_chunked.add(page)
        chunks.append({
            "chunk_id": "", "page": page, "section_hint": "figure_caption", "document_order": 0,
            "text": cap, "char_len": len(cap), "est_tokens": approx_tokens(cap),
            "text_hash": hashlib.sha256(cap.encode("utf-8")).hexdigest(), "previous_chunk_id": None, "next_chunk_id": None,
            "document_quarter": "", "is_first_page_anchor": False, "is_last_page_anchor": False,
        })
    # rc8 caption net (A/B T1: 3 of 20 records needed a manual PROCESS_PAGES_NO_FILTER rescue,
    # T1b: 00027 Table 4): a caption whose head is not in a chunk of its own page - dropped as a
    # short unit, or carried to the previous page by the short-segment merge - is added as a
    # caption chunk of that page. captions_missing is then a real exception, not a routine review.
    page_text: dict[int, str] = {}
    for c in chunks:
        page_text[int(c["page"])] = page_text.get(int(c["page"]), "") + " " + normalize_text(c["text"])
    captions_added_by_net = 0
    for page, head in dict.fromkeys(raw_captions):
        if head in page_text.get(page, ""):
            continue
        cap = raw_caption_text.get((page, head)) or head
        captions_added_by_net += 1
        pages_chunked.add(page)
        page_text[page] = page_text.get(page, "") + " " + cap
        chunks.append({
            "chunk_id": "", "page": page, "section_hint": "figure_caption", "document_order": 0,
            "text": cap, "char_len": len(cap), "est_tokens": approx_tokens(cap),
            "text_hash": hashlib.sha256(cap.encode("utf-8")).hexdigest(), "previous_chunk_id": None, "next_chunk_id": None,
            "document_quarter": "", "is_first_page_anchor": False, "is_last_page_anchor": False,
        })
    if captions_kept or captions_added_by_net:
        chunks.sort(key=lambda c: (int(c["page"]), c["document_order"] or 10**9))
        for n, c in enumerate(chunks, 1):
            c["document_order"] = n
    caption_chunks = sum(1 for c in chunks if c.get("section_hint") == "figure_caption")
    chunks, short_chunks_joined, moved_text, short_dropped = join_short_chunks(chunks)
    short_segments_dropped += short_dropped

    chunk_pages = sorted({int(c["page"]) for c in chunks})
    first_anchor_pages = set(chunk_pages[:max(0, args.include_first_pages)])
    last_anchor_pages = set(chunk_pages[-max(0, args.include_last_pages):]) if args.include_last_pages else set()
    for idx, chunk in enumerate(chunks, 1):
        chunk["is_first_page_anchor"] = int(chunk["page"]) in first_anchor_pages
        chunk["is_last_page_anchor"] = int(chunk["page"]) in last_anchor_pages
        cid = f"C{idx:05d}"
        chunk["chunk_id"] = cid
        chunk["previous_chunk_id"] = f"C{idx-1:05d}" if idx > 1 else None
        chunk["next_chunk_id"] = f"C{idx+1:05d}" if idx < len(chunks) else None
        if total_pages <= 3:
            chunk["document_quarter"] = "Q1" if chunk["page"] == 1 else "Q4"
        else:
            fraction = (chunk["page"] - 0.5) / max(1, total_pages)
            chunk["document_quarter"] = "Q1" if fraction <= .25 else "Q2" if fraction <= .50 else "Q3" if fraction <= .75 else "Q4"

    # Coverage counts the pages that carry body or appendix text (pages that only hold the
    # reference list, acknowledgments or author notes do not count), so appendix pages after
    # the reference list must be chunked as well.
    covered = content_pages & pages_chunked
    coverage = len(covered) / max(1, len(content_pages))
    uncovered_text_pages = sorted(p for p in pages_with_text if p not in pages_chunked and p not in reference_pages and p not in content_pages)
    middle_chunks = sum(1 for c in chunks if c["document_quarter"] in {"Q2", "Q3"})
    # rc7: caption coverage next to page coverage - page coverage alone reported 100 % while
    # captions were missing (pilot 24: 03938, 06628, 00964).
    chunk_text_by_page: dict[int, str] = {}
    for c in chunks:
        chunk_text_by_page[int(c["page"])] = chunk_text_by_page.get(int(c["page"]), "") + " " + normalize_text(c["text"])
    unique_raw_captions = list(dict.fromkeys(raw_captions))
    # a short caption joined into a chunk of another page is in the chunk text all the same
    captions_missing = [{"page": p, "caption": cap[:120]} for p, cap in unique_raw_captions
                        if cap not in chunk_text_by_page.get(p, "") and not any(cap in t for t in moved_text.get(p, []))]
    stats = {
        "record_id": record.get("record_id"),
        "pdf_path": record.get("pdf_path"),
        "pages_total": total_pages,
        "pages_extracted": len(pages),
        "pages_with_text": len(pages_with_text),
        "pages_with_nonreference_text": len(content_pages),
        "pages_chunked": len(covered),
        "page_coverage_ratio": round(coverage, 4),
        "chunks_total": len(chunks),
        "middle_chunks": middle_chunks,
        "reference_start_page": reference_start_page,
        "appendix_pages": sorted(appendix_pages),
        "appendix_chunks": sum(1 for c in chunks if c.get("section_hint") == "appendix"),
        "reference_like_chunks_dropped": len(reference_like_dropped),
        # rc6: pages whose text the reference filter dropped (candidates for PROCESS_PAGES_NO_FILTER)
        # and captions kept from that text
        "reference_like_pages": sorted(reference_like_pages),
        "captions_kept_from_dropped_text": caption_chunks,
        "captions_in_raw_text": len(unique_raw_captions),
        "captions_in_chunks": len(unique_raw_captions) - len(captions_missing),
        "captions_missing": captions_missing,
        "captions_added_by_net": captions_added_by_net,
        "short_segments_dropped": short_segments_dropped,
        "short_chunks_joined": short_chunks_joined,
        "pages_without_chunks": uncovered_text_pages,
        "chunker_version": CHUNKER_VERSION,
        "backend": record.get("fulltext_extraction_backend"),
        "coverage_status": "PASS" if chunks and coverage >= args.min_page_coverage else "REVIEW_REQUIRED",
    }
    # v4: pages at which a reference or back-matter state ended because body text followed. Only written
    # when there are any, so that the record of an unaffected paper stays identical to v3 and its 08b
    # decision is carried over (pipeline_repair carry-review compares the record content).
    if reference_state_exits:
        stats["reference_state_exits"] = reference_state_exits
    if back_matter_exits:
        stats["back_matter_exits"] = back_matter_exits
    if reference_state_entries:
        stats["reference_state_entries"] = reference_state_entries
    # 20.11.2026 (full run, XML smoke test): an Elsevier full-text response without the article body (no ce:section
    # with paragraphs; the text only as xocs:rawtext) yields just title, abstract and keywords, which page coverage
    # counts as complete. That is not a full text: it goes to 08b for the PDF.
    if pages and all(p.get("xml_section_id") == "front" for p in pages):
        stats["xml_body_missing"] = True
        stats["coverage_status"] = "REVIEW_REQUIRED"
    return chunks, stats


# ---------------------------------------------------------------------------
# GROBID citation layer on the classic chunks (feature/grobid-architecture)
# ---------------------------------------------------------------------------
# Chunks are always those of the classic extractor (main). With --citation-layer grobid the
# TEI of the same PDF adds the parsed reference list (record field "bibliography"), the
# GROBID provenance and identity check (record field "grobid") and the citation callouts,
# placed on the classic chunk text (chunk field "citation_callouts",
# grobid_core.place_citations_on_chunks). Evidence atoms and RQ1 read the callouts from
# there; the chunk texts, and thus atoms and prompts, are the same as on main.
CITATION_LAYERS = ("none", "grobid")


class GrobidContext:
    """Everything the citation layer needs for one run: TEI cache, optional live service, corpus index."""

    def __init__(self, *, cache_dir: str | Path, url: str | None, expected_version: str | None,
                 corpus_master: str | Path | None):
        import grobid_core as gc  # noqa: PLC0415

        self.gc = gc
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        # "any" disables the version check (tests with archived TEI only; never for a real run)
        self.expected_version = None if expected_version == "any" else (expected_version or gc.GROBID_EXPECTED_VERSION)
        self.client = None
        self.service_status = "cache_only"
        if url:
            client = gc.GrobidClient(url)
            if client.is_alive():
                version = client.version()
                if not gc.version_matches(version, self.expected_version):
                    raise SystemExit(f"GROBID at {url} reports version {version!r}; this pipeline expects {self.expected_version}.")
                self.client = client
                self.service_status = f"service:{url}:{version}"
            else:
                self.service_status = f"service_unreachable:{url}:cache_only"
        self.corpus_index = gc.load_corpus_index(corpus_master)
        self.corpus_master = str(corpus_master) if corpus_master else None

    @classmethod
    def from_args(cls, args: argparse.Namespace) -> "GrobidContext | None":
        if getattr(args, "citation_layer", "none") != "grobid":
            return None
        if not getattr(args, "grobid_cache_dir", None):
            raise SystemExit("--citation-layer grobid requires --grobid-cache-dir")
        return cls(cache_dir=args.grobid_cache_dir, url=getattr(args, "grobid_url", None),
                   expected_version=getattr(args, "grobid_expected_version", None),
                   corpus_master=getattr(args, "corpus_master", None))


def _grobid_text_quality(doc: dict[str, Any], classic_pages: list[dict[str, Any]], selected_pages: set[int] | None = None) -> dict[str, Any]:
    """Sanity of the TEI text, judged against the classic text of the same PDF.

    GROBID reads the same text layer as the classic extractor (it cannot OCR), so a
    sanity flag counts only when the TEI shows a problem the classic text does not
    have. With selected pages (rescue PROCESS_SELECTED_PAGES) only sentences on those
    pages count.
    """
    from slr_core import _text_sanity_metrics, estimate_english_ratio  # noqa: PLC0415

    sentences = [s for u in doc.get("units") or [] for s in u.get("sentences") or []
                 if not selected_pages or not s.get("page") or int(s.get("page") or 0) in selected_pages]
    text = " ".join(s["text"] for s in sentences)
    pages = {int(s.get("page") or 1) for s in sentences}
    english = estimate_english_ratio(text)
    sanity = _text_sanity_metrics(text, pages_count=max(1, len(pages)), english_ratio=english)
    classic_text = "\n".join(str(p.get("text") or "") for p in classic_pages)
    classic = _text_sanity_metrics(classic_text, pages_count=max(1, len(classic_pages)))
    new_flags = []
    for flag in sanity.get("sanity_flags") or []:
        if flag in (classic.get("sanity_flags") or []):
            continue
        if flag == "suspected_encoded_glyph_runs" and int(sanity.get("encoded_glyph_run_count") or 0) <= int(classic.get("encoded_glyph_run_count") or 0):
            continue
        new_flags.append(flag)
    return {"chars": len(text), "english_ratio": english, **sanity, "new_sanity_flags": new_flags,
            "classic_sanity_flags": classic.get("sanity_flags") or []}


def extract_record_chunks(rec: dict[str, Any], pdf_path: str, args: argparse.Namespace, grobid: GrobidContext | None, *,
                          pages: list[dict[str, Any]], backend: str | None, error: str | None,
                          selected_pages: set[int] | None = None) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, Any]]:
    """Classic chunks of one document plus, with the GROBID citation layer, its citations.

    Returns (chunks, stats, record_extras). Chunk texts never depend on GROBID. The layer is
    left out (citation_layer_status = reason) when the PDF is publisher XML, when the text
    layer needed OCR (GROBID reads the broken layer and cannot OCR), when no usable TEI exists,
    or when the TEI text shows sanity problems the classic text does not have.
    """
    if selected_pages:
        pages = [p for p in pages if int(p.get("page") or 0) in selected_pages]
    rec2 = {**rec, "pdf_path": pdf_path, "fulltext_extraction_backend": backend}
    chunks, stats = build_chunks(rec2, pages, args)
    if grobid is None:
        return chunks, stats, {}
    gc = grobid.gc
    info: dict[str, Any] = {"citation_layer_status": None, "grobid_status": None, "grobid_version": None}
    extras: dict[str, Any] = {}

    def without(reason: str) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, Any]]:
        info["citation_layer_status"] = reason
        stats.update(info)
        return chunks, stats, extras

    if Path(str(pdf_path)).suffix.lower() != ".pdf":
        info["grobid_status"] = "not_applicable_xml"
        return without("structured_xml_source")
    if str(backend or "").startswith("ocr_tesseract") or "extraction_sanity_failed" in str(error or ""):
        info["grobid_status"] = "skipped_text_layer"
        return without("text_layer_requires_ocr")
    try:
        entry = gc.ensure_tei(pdf_path, grobid.cache_dir, grobid.client, expected_version=grobid.expected_version)
    except gc.GrobidUnavailable as exc:
        info["grobid_status"] = "service_unavailable"
        return without(f"grobid_service_unavailable:{exc}"[:300])
    info["grobid_status"] = entry.get("status")
    info["grobid_version"] = entry.get("grobid_version")
    extras["grobid"] = {
        "pdf_sha256": entry.get("pdf_sha256"), "tei_sha256": entry.get("tei_sha256"), "params_hash": entry.get("params_hash"),
        "grobid_version": entry.get("grobid_version"), "cache_status": entry.get("status"),
        "error_code": entry.get("error_code"), "grobid_core_version": gc.GROBID_CORE_VERSION,
        "citation_layer_version": gc.CITATION_LAYER_VERSION, "service": grobid.service_status,
    }
    if entry.get("status") != "ok":
        return without(f"grobid_{entry.get('status')}" + (f":{entry.get('error_code')}" if entry.get("error_code") else ""))
    doc = gc.parse_tei(Path(entry["tei_path"]).read_text(encoding="utf-8"))
    identity = gc.identity_check(doc, rec)
    bib = doc.get("bibliography") or {}
    in_corpus = gc.match_bibliography_to_corpus(bib, grobid.corpus_index)
    quality = _grobid_text_quality(doc, pages, selected_pages=selected_pages)
    classic_chars = sum(len(str(p.get("text") or "")) for p in pages)
    ratio = round(quality["chars"] / max(1, classic_chars), 4)
    info.update({
        "grobid_text_ratio": ratio, "grobid_identity_status": identity["identity_status"],
        "grobid_title_similarity": identity.get("title_similarity"),
        "grobid_bibliography_entries": len(bib), "grobid_bibliography_in_corpus": in_corpus,
    })
    extras["grobid"].update({"identity": identity, "header_title": (doc.get("header") or {}).get("title"),
                             "header_doi": (doc.get("header") or {}).get("doi"), "text_ratio_vs_classic": ratio,
                             "text_sanity_flags": quality.get("sanity_flags") or [],
                             "new_text_sanity_flags": quality.get("new_sanity_flags") or []})
    if identity["identity_status"] == "doi_mismatch":
        # Another paper's PDF, or a DOI typo / a DOI of the preprint in the PDF header? The chunks
        # stay usable (coverage unchanged); 08b asks a person: ACCEPT = right PDF, REEXTRACT with
        # review_repair_action=REMAP_PDF = wrong PDF. (Before rc4 this set coverage_status to
        # REVIEW_REQUIRED, and ACCEPT was then refused as "non-ready".)
        stats["identity_review_required"] = True
        stats["identity_review_reason"] = (
            f"GROBID header DOI {(doc.get('header') or {}).get('doi')!r} differs from the record DOI {rec.get('doi')!r}"
            + (f" (title similarity {identity.get('title_similarity')})" if identity.get("title_similarity") is not None else ""))
    if quality.get("new_sanity_flags"):
        return without("grobid_text_sanity_failed:" + ",".join(quality["new_sanity_flags"]))
    per_chunk, layer = gc.place_citations_on_chunks(doc, chunks)
    for chunk in chunks:
        callouts = per_chunk.get(str(chunk.get("chunk_id")))
        if callouts:
            chunk["citation_callouts"] = callouts
    info.update({
        "citation_layer_status": "ok",
        "grobid_tei_callouts": layer["tei_callouts"], "grobid_callouts_on_chunks": layer["callouts_on_chunks"],
        "grobid_callouts_on_chunks_share": layer["callouts_on_chunks_share"],
        "grobid_callouts_by_method": {**layer["placed_by_method"], "recovered_by_number": layer["callouts_recovered_by_number"]},
        "grobid_callouts_without_target": layer["tei_callouts_without_target"],
        "grobid_reference_numbers": layer["reference_numbers_mapped"],
        "grobid_cited_references": layer["cited_references"],
    })
    extras["grobid"]["citation_layer"] = layer
    extras["bibliography"] = [bib[k] for k in sorted(bib, key=lambda x: (len(x), x))]
    stats.update(info)
    return chunks, stats, extras


def _empty_record(rec: dict[str, Any], check: dict[str, Any], reason: str, container_check: dict[str, Any] | None = None) -> dict[str, Any]:
    cc = container_check or {}
    stats = {
        "record_id": rec.get("record_id"), "pdf_path": rec.get("pdf_path"),
        "pages_total": int(check.get("pages_total") or 0), "pages_extracted": int(check.get("pages_checked") or 0),
        "pages_with_text": 0, "pages_with_nonreference_text": 0, "pages_chunked": 0,
        "page_coverage_ratio": 0.0, "chunks_total": 0, "middle_chunks": 0,
        "reference_start_page": None, "container_status": cc.get("container_status") or "REVIEW_REQUIRED",
        "container_signals": cc.get("container_signals") or [],
        "references_heading_count": int(cc.get("references_heading_count") or 0),
        "chapter_heading_count": int(cc.get("chapter_heading_count") or 0),
        "abstract_heading_count": int(cc.get("abstract_heading_count") or 0),
        "toc_detected": bool(cc.get("toc_detected")), "backend": check.get("backend") or None,
        "coverage_status": "REVIEW_REQUIRED",
    }
    return {"record_id": rec.get("record_id"), "title": rec.get("title"), "year": rec.get("year"),
        "doi": rec.get("doi"), "venue": rec.get("venue"), "pdf_path": rec.get("pdf_path"),
        "rq_hint": rec.get("rq_hint"), "cti_role": rec.get("cti_role"), "screening": rec.get("screening"),
        "chunks": [], "stats": stats, "extraction_error": reason}


# Automatic recommendation of 08b per record: (keep, reason, extras). extras["repair_action"] is
# the rescue action that [A] writes into review_repair_action together with REEXTRACT, so that
# [A] never leaves a REEXTRACT without a rescue action (before rc4 the apply step stopped
# there). extras["human_reason"] marks rows [A] leaves to a person.
_TEXT_LAYER_REASONS = ("ocr_or_replace_bad_text_layer", "extraction_sanity_failed", "repair_or_exclude_no_extractable_or_nonenglish_text")


def fulltext_auto_decision(row: dict[str, Any]) -> tuple[bool, str, dict[str, Any]]:
    st = row.get("stats") or {}
    chunks = row.get("chunks") or []
    reason = str(row.get("extraction_error") or "")
    if st.get("identity_review_required"):
        return False, (f"{st.get('identity_review_reason') or 'PDF identity differs from the record'}: if the PDF is this paper "
                       "(DOI typo, preprint DOI) ACCEPT with a reason; if it is another paper REEXTRACT with "
                       "review_repair_action=REMAP_PDF and review_pdf_path"), {"human_reason": "pdf_identity"}
    if st.get("xml_body_missing"):
        return False, ("XML holds only title, abstract and keywords (publisher response without the article body): REEXTRACT "
                       "with REMAP_PDF and review_pdf_path to the PDF, or EXCLUDE (EX9 full text not available)"), {"human_reason": "xml_body_missing"}
    if chunks and st.get("coverage_status") == "PASS":
        missing_caps = st.get("captions_missing") or []
        if missing_caps:
            # rc7: not blocking (D29) - the chunks are usable; the reviewer can add the pages
            pages = sorted({int(x.get("page")) for x in missing_caps if isinstance(x, dict) and x.get("page")})
            return True, (f"complete page coverage, but {len(missing_caps)} figure/table caption(s) of the PDF are not in the chunks "
                          f"(pages {pages}); to keep them: REEXTRACT with PROCESS_PAGES_NO_FILTER and these pages"), {}
        return True, reason or "complete local chunk coverage", {}
    if chunks:
        missing = st.get("pages_without_chunks") or []
        return False, (f"page coverage {st.get('page_coverage_ratio')} below threshold"
                       + (f"; pages without chunks: {missing}" if missing else "")
                       + "; PROCESS_STANDARD keeps the chunks (check the pages), OCR_RETRY if the text layer is broken"), {"repair_action": "PROCESS_STANDARD"}
    if any(x in reason for x in _TEXT_LAYER_REASONS):
        return False, f"{reason}: OCR_RETRY (ocrmypdf) is tried automatically", {"repair_action": "OCR_RETRY"}
    if reason == "missing_pdf":
        return False, "no PDF linked: REEXTRACT with REMAP_PDF and review_pdf_path, or EXCLUDE (EX9 full text not available)", {"human_reason": "missing_pdf"}
    if "container" in reason or "split_chapter" in reason or "collection" in reason:
        return False, f"{reason}: SPLIT_CONTAINER with a child manifest, PROCESS_FULL_DOCUMENT if it is one article, or EXCLUDE", {"human_reason": "container"}
    if "long_document" in reason:
        return False, f"{reason}: PROCESS_FULL_DOCUMENT if article-like, PROCESS_SELECTED_PAGES with review_page_ranges, or EXCLUDE", {"human_reason": "long_document"}
    return False, f"{reason or 'no chunks'}: decide the rescue action (OCR_RETRY, REMAP_PDF, PROCESS_FULL_DOCUMENT, EXCLUDE)", {"human_reason": "no_chunks"}


def main() -> None:
    ap = argparse.ArgumentParser(description="Build a complete local, section-aware full-text chunk corpus before any semantic or token-limiting selection.")
    ap.add_argument("--phase1-master", required=True)
    ap.add_argument("--pdf-dir", default=".")
    ap.add_argument("--manual-pdf-map")
    ap.add_argument("--ids", help="Optional newline-separated record IDs")
    ap.add_argument("-o", "--output-dir", required=True)
    ap.add_argument("--pdf-backend", choices=["auto", "pymupdf", "pdfplumber", "ocr"], default="auto")
    ap.add_argument("--citation-layer", choices=list(CITATION_LAYERS), default="none",
                    help="grobid = reference list and citation callouts from the GROBID TEI, placed on the classic chunks (chunk texts unchanged)")
    ap.add_argument("--grobid-cache-dir", help="TEI cache filled by grobid_stage.py (required with --citation-layer grobid)")
    ap.add_argument("--grobid-url", help="optional live GROBID service for PDFs that have no TEI in the cache yet")
    ap.add_argument("--grobid-expected-version", default=None, help="default: grobid_core.GROBID_EXPECTED_VERSION")
    ap.add_argument("--corpus-master", help="corpus master JSONL: cited references that are corpus records are marked (RQ1 genealogy)")
    ap.add_argument("--max-pages-to-scan", type=int, default=80)
    ap.add_argument("--standard-paper-max-pages", type=int, default=80)
    ap.add_argument("--include-long-documents", action="store_true")
    ap.add_argument("--allow-container-documents", action="store_true", help="Allow likely book/proceedings containers after manual chapter-level confirmation.")
    ap.add_argument("--min-chars", type=int, default=1000)
    ap.add_argument("--min-english-ratio", type=float, default=PHASE2_MIN_ENGLISH_RATIO)
    ap.add_argument("--target-chunk-chars", type=int, default=950)
    ap.add_argument("--max-chunk-chars", type=int, default=1250)
    ap.add_argument("--min-chunk-chars", type=int, default=120)
    ap.add_argument("--overlap-sentences", type=int, default=1)
    ap.add_argument("--include-first-pages", type=int, default=4)
    ap.add_argument("--include-last-pages", type=int, default=2)
    ap.add_argument("--min-page-coverage", type=float, default=0.95)
    args = ap.parse_args()

    out = Path(args.output_dir); out.mkdir(parents=True, exist_ok=True)
    grobid = GrobidContext.from_args(args)
    if grobid is not None:
        print(f"[fulltext] GROBID citation layer: cache={grobid.cache_dir} service={grobid.service_status} "
              f"expects GROBID {grobid.expected_version} ({grobid.gc.GROBID_CORE_VERSION}, {grobid.gc.CITATION_LAYER_VERSION}, params {grobid.gc.params_hash()})", flush=True)
    rows = [r for r in load_jsonl(args.phase1_master) if review_allows(r)]
    if args.ids:
        ids={x.strip() for x in Path(args.ids).read_text(encoding="utf-8-sig").splitlines() if x.strip()}
        rows=[r for r in rows if str(r.get("record_id")) in ids]
    linked = preserve_or_link(rows, args.pdf_dir, args.manual_pdf_map)
    save_jsonl(out / "phase2_fulltext_linked_candidates.jsonl", linked)
    write_link_report(linked, out / "phase2_fulltext_pdf_link_report.xlsx")

    records=[]; flat=[]; report=[]; failures=[]
    for rec in linked:
        rid=str(rec.get("record_id") or "")
        pdf_path=rec.get("pdf_path")
        check=check_document_for_phase2(
            pdf_path, record=rec, backend=args.pdf_backend,
            max_pages_to_check=args.max_pages_to_scan,
            min_chars=args.min_chars, min_english_ratio=args.min_english_ratio,
            standard_paper_max_pages=args.standard_paper_max_pages,
        )
        eligible=bool(check.get("standard_auto_eligible") or args.include_long_documents)
        if not pdf_path or not Path(str(pdf_path)).exists() or not eligible:
            reason="missing_pdf" if not pdf_path or not Path(str(pdf_path)).exists() else str(check.get("recommended_action") or "manual_review")
            failures.append({"record_id":rid,"title":rec.get("title"),"pdf_path":pdf_path,"status":"REVIEW_REQUIRED","reason":reason,**check})
            records.append(_empty_record(rec, check, reason))
            keep, auto_reason, extra = fulltext_auto_decision(records[-1])
            report.append({"record_id":rid,"title":rec.get("title"),"pdf_path":pdf_path,"coverage_status":"REVIEW_REQUIRED","auto_continue":False,"auto_reason":auto_reason,"auto_repair_action":extra.get("repair_action"),"human_decision_required":bool(extra.get("human_reason")),"chunks_total":0,"page_coverage_ratio":0.0})
            continue
        pages,backend,error=extract_document_pages_for_evidence(pdf_path,max_pages_to_scan=args.max_pages_to_scan,backend=args.pdf_backend,min_chars=args.min_chars,min_english_ratio=args.min_english_ratio)
        container_check=detect_container_signals(rec,pages)
        if container_check["container_status"] == "REVIEW_REQUIRED" and not args.allow_container_documents:
            reason="container_or_multi_chapter_document_requires_review"
            failures.append({"record_id":rid,"title":rec.get("title"),"pdf_path":pdf_path,"status":"REVIEW_REQUIRED","reason":reason,**check,**container_check})
            records.append(_empty_record(rec, check, reason, container_check))
            keep, auto_reason, extra = fulltext_auto_decision(records[-1])
            report.append({"record_id":rid,"title":rec.get("title"),"pdf_path":pdf_path,"coverage_status":"REVIEW_REQUIRED","auto_continue":False,"auto_reason":auto_reason,"auto_repair_action":extra.get("repair_action"),"human_decision_required":bool(extra.get("human_reason")),"chunks_total":0,"page_coverage_ratio":0.0,**container_check})
            continue
        chunks,stats,extras=extract_record_chunks(rec,str(pdf_path),args,grobid,pages=pages,backend=backend,error=error)
        stats.update(container_check)
        row={"record_id":rid,"title":rec.get("title"),"year":rec.get("year"),"doi":rec.get("doi"),"venue":rec.get("venue"),"pdf_path":pdf_path,"rq_hint":rec.get("rq_hint"),"cti_role":rec.get("cti_role"),"screening":rec.get("screening"),"chunks":chunks,"stats":stats,"extraction_error":error,**extras}
        records.append(row)
        flat.extend({"record_id":rid,"title":rec.get("title"),"pdf_path":pdf_path,**c} for c in chunks)
        keep, auto_reason, extra = fulltext_auto_decision(row)
        report.append({"record_id":rid,"title":rec.get("title"),"pdf_path":pdf_path,**stats,"auto_continue":keep,"auto_reason":auto_reason,
                       "auto_repair_action":extra.get("repair_action"),"human_decision_required":bool(extra.get("human_reason"))})

    save_jsonl(out / "phase2_fulltext_chunks.jsonl", records)
    save_jsonl(out / "phase2_fulltext_chunks_flat.jsonl", flat)
    save_jsonl(out / "phase2_fulltext_chunk_failures.jsonl", failures)
    grobid_report_cols = ["citation_layer_status","grobid_status","grobid_version","grobid_identity_status","grobid_title_similarity","grobid_bibliography_entries","grobid_bibliography_in_corpus","grobid_tei_callouts","grobid_callouts_on_chunks","grobid_callouts_on_chunks_share","grobid_callouts_by_method","grobid_cited_references","grobid_text_ratio"] if grobid is not None else []
    write_xlsx(report, out / "phase2_fulltext_chunks_report.xlsx", [(k,k) for k in ["record_id","title","pdf_path","coverage_status","pages_total","pages_extracted","pages_with_text","pages_with_nonreference_text","pages_chunked","page_coverage_ratio","chunks_total","middle_chunks","reference_start_page","container_status","container_signals","references_heading_count","chapter_heading_count","abstract_heading_count","toc_detected","appendix_pages","appendix_chunks","reference_like_chunks_dropped","pages_without_chunks","identity_review_required","identity_review_reason","backend",*grobid_report_cols,"auto_continue","auto_reason","auto_repair_action","human_decision_required"]], sheet_name="chunk_coverage")
    grobid_flat_cols = ["citation_callouts"] if grobid is not None else []
    write_xlsx(flat, out / "phase2_fulltext_chunks_flat.xlsx", [(k,k) for k in ["record_id","title","chunk_id","page","section_hint",*grobid_flat_cols,"document_order","document_quarter","is_first_page_anchor","is_last_page_anchor","previous_chunk_id","next_chunk_id","char_len","est_tokens","text_hash","text"]], sheet_name="fulltext_chunks")
    grobid_context = ["stats.citation_layer_status","stats.grobid_identity_status","stats.grobid_bibliography_entries","stats.grobid_callouts_on_chunks_share"] if grobid is not None else []
    write_review_bundle(
        records, out, step_id="phase2_fulltext_chunks", next_step="phase2_fulltext_rescue",
        auto_decision=fulltext_auto_decision,
        context_fields=["stats.coverage_status","stats.identity_review_required","stats.identity_review_reason","stats.pages_without_chunks","stats.reference_like_pages","stats.captions_kept_from_dropped_text","stats.captions_in_raw_text","stats.captions_missing","stats.appendix_pages","stats.pages_total","stats.pages_extracted","stats.pages_chunked","stats.page_coverage_ratio","stats.chunks_total","stats.middle_chunks","stats.container_status","stats.container_signals",*grobid_context,"pdf_path","extraction_error"],
    )
    if grobid is not None:
        layer = Counter(str((r.get("stats") or {}).get("citation_layer_status") or "not_extracted") for r in records)
        ok = [r.get("stats") or {} for r in records if (r.get("stats") or {}).get("citation_layer_status") == "ok"]
        tei = sum(int(s.get("grobid_tei_callouts") or 0) for s in ok)
        placed = sum(int(s.get("grobid_callouts_on_chunks") or 0) for s in ok)
        layer_summary = {
            "grobid_core_version": grobid.gc.GROBID_CORE_VERSION, "citation_layer_version": grobid.gc.CITATION_LAYER_VERSION,
            "grobid_expected_version": grobid.expected_version, "params_hash": grobid.gc.params_hash(), "service": grobid.service_status,
            "cache_dir": str(grobid.cache_dir), "corpus_master": grobid.corpus_master,
            "records_by_citation_layer_status": dict(sorted(layer.items())),
            "tei_callouts": tei, "callouts_on_chunks": placed, "callouts_on_chunks_share": round(placed / tei, 4) if tei else None,
            "bibliography_entries": sum(int(s.get("grobid_bibliography_entries") or 0) for s in ok),
            "bibliography_in_corpus": sum(int(s.get("grobid_bibliography_in_corpus") or 0) for s in ok),
            "identity_doi_mismatch": sorted(str(r.get("record_id")) for r in records if (r.get("stats") or {}).get("grobid_identity_status") == "doi_mismatch"),
        }
        (out / "phase2_citation_layer_summary.json").write_text(json.dumps(layer_summary, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"[fulltext] citation layer per record: {dict(sorted(layer.items()))}; callouts on the chunk text: {placed} of {tei}", flush=True)
    summary=write_validation_artifacts(input_path=out/"phase2_fulltext_chunks.jsonl",model_name="fulltext_chunks_record",output_dir=out/"validation",prefix="phase2_fulltext_chunks")
    print(json.dumps({"records_input":len(rows),"records_chunked":len(records),"chunks":len(flat),"failures_or_manual":len(failures),"validation":summary},ensure_ascii=False,indent=2))
    if summary.get("invalid"):
        raise RuntimeError(f"Fulltext chunk validation failed: {summary}")

if __name__ == "__main__":
    main()
