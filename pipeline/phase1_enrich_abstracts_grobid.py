#!/usr/bin/env python3
"""Phase-1 abstract enrichment from the document header (GROBID architecture, step 00d).

Phase 1 screens title, keywords and abstract. Many records come from the databases
without an abstract (or with a cut-off one). Step 00b (enrich_abstracts.py, same as main)
first fills empty abstracts from bibliographic APIs. For the records that are still
without a usable abstract after 00b, this step takes the abstract (and, if the record has
none, the keywords) from the document itself:
  - PDF: the <abstract>/<keywords> of the GROBID TEI header (cache from grobid_stage.py)
  - XML: the abstract/keyword elements of the publisher XML (slr_core XML extractor)

Rules (deterministic, logged per record in document_abstract_report.*):
  - A record with a usable abstract is never changed: an abstract of the bibliographic
    record or one filled by step 00b from an API stays the primary source.
  - missing or placeholder abstract  -> filled from the document
  - truncated/short abstract (< 200 chars or starting with an ellipsis) -> replaced only
    if the document abstract has >= 300 chars, is >= 2x as long and contains >= 50 % of
    the words of the bibliographic text; the bibliographic text is kept in
    abstract_original
  - the document must belong to the record: DOI match, or title match (similarity >= 0.85
    or one title contains the other); a DOI conflict or an unclear title -> no change
  - the document abstract must look like an abstract: 200-4000 chars, English ratio >= 0.65
    (same threshold as the Phase-2 extraction gate), no broken text layer (slr_core text
    sanity), not the title, no copyright/licence notice
  - keywords are filled only for records whose abstract was filled/replaced here and only
    if the record has no keywords
  - record_ids listed in --reject-ids-file keep their bibliographic state (manual veto
    after the report checkpoint 00e)

Added record fields: abstract_source (bibliographic_record | the API source of step 00b,
e.g. s2_batch, openalex_doi, ieee | grobid_tei_header | jats_xml_front | null),
abstract_original (only when changed), keywords_source, abstract_enrichment_document
{action, reason, abstract_source_before, ...}. The field abstract_enrichment of step 00b
is passed through unchanged. Row order and all other fields stay unchanged.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

import grobid_core as gc  # noqa: E402

ENRICHMENT_VERSION = "ctipedia_document_abstract_enrichment_v1_0"
API_ENRICHMENT_FIELD = "abstract_enrichment"            # step 00b (enrich_abstracts.py); never written here
DOCUMENT_ENRICHMENT_FIELD = "abstract_enrichment_document"
MIN_ABSTRACT_CHARS = 200
MAX_ABSTRACT_CHARS = 4000
REPLACE_MIN_CHARS = 300
REPLACE_FACTOR = 2.0
MIN_CONTAINMENT = 0.5
MAX_KEYWORDS = 30
CONFIRMED_IDENTITY = {"doi_match", "title_match"}
CHANGED_ACTIONS = {"filled_missing", "filled_placeholder", "replaced_truncated"}
_LEADING_LABEL_RE = re.compile(r"^\s*(?:abstract|summary)\s*[—–\-:.]+\s*", re.I)
_COPYRIGHT_RE = re.compile(
    r"^\W*(?:©|\(c\)\s|copyright\b)|\ball rights reserved\b|\bpermission to make digital or hard copies\b|"
    r"\bthis (?:article|work) is licensed under\b|\bcreative commons attribution\b",
    re.I,
)
REPORT_COLUMNS = [
    "record_id", "title", "enrichment_action", "enrichment_reason", "abstract_status_before", "abstract_source_before", "document_source",
    "document_identity_status", "document_title_similarity", "chars_before", "chars_after", "english_ratio", "containment", "keywords_filled", "grobid_version",
    "abstract_before", "abstract_after",
]
REJECT_FILE_HEADER = (
    "# One record_id per line: do NOT use the document abstract for this record (it keeps its bibliographic state).\n"
    "# Lines starting with # are ignored. Saving this file makes the runner repeat step 00d.\n"
)
OUTPUT_JSONL = "phase1_input_document_abstracts.jsonl"
REPORT_JSONL = "document_abstract_report.jsonl"
REPORT_XLSX = "document_abstract_report.xlsx"
SUMMARY_JSON = "document_abstract_summary.json"


def _load_jsonl(path: Path) -> list[dict[str, Any]]:
    rows = []
    with path.open("r", encoding="utf-8-sig") as fh:
        for line in fh:
            if line.strip():
                rows.append(json.loads(line))
    return rows


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", gc.clean_text(text).lower())


def containment(short_text: str, long_text: str) -> float | None:
    """Share of the (inner) words of the short text found in the long text; None if too few words."""
    words = _words(short_text)
    if str(short_text or "").lstrip().startswith(("…", "...")):
        words = words[1:]
    words = words[:-1]  # the last word may be cut off
    if len(words) < 5:
        return None
    target = set(_words(long_text))
    return round(sum(1 for w in words if w in target) / len(words), 4)


def clean_abstract(text: str | None) -> str:
    return _LEADING_LABEL_RE.sub("", gc.clean_text(text)).strip()


def _xml_front(path: Path) -> dict[str, Any]:
    from slr_core import extract_pages_from_xml  # noqa: PLC0415 - the one XML extractor

    out: dict[str, Any] = {"title": None, "abstract": None, "keywords": []}
    pages = extract_pages_from_xml(path)
    front = next((p for p in pages if p.get("xml_section_id") == "front"), None)
    for block in str((front or {}).get("text") or "").split("\n\n"):
        head, _, body = block.partition("\n")
        if head == "Title":
            out["title"] = body.strip() or None
        elif head == "Abstract":
            out["abstract"] = body.strip() or None
        elif head == "Keywords":
            out["keywords"] = [k.strip() for k in body.split(";") if k.strip()]
    return out


def document_candidate(record: dict[str, Any], doc_path: str | None, cache_dir: Path, expected_version: str | None,
                       classifier: Any) -> dict[str, Any]:
    """Abstract/keywords of the record's own document plus identity evidence, or a reason why none."""
    if not doc_path or not Path(doc_path).is_file():
        return {"reason": "no_document"}
    path = Path(doc_path)
    if path.suffix.lower() in {".xml", ".nxml"}:
        try:
            front = _xml_front(path)
        except Exception as exc:  # noqa: BLE001 - unreadable XML only means: no enrichment
            return {"reason": f"xml_unreadable:{type(exc).__name__}"}
        identity = gc.identity_check({"header": {"title": front["title"], "doi": None}}, record)
        return {"source": "jats_xml_front", "abstract": front["abstract"], "keywords": front["keywords"],
                "identity": identity, "grobid_version": None}
    if path.suffix.lower() != ".pdf":
        return {"reason": "unsupported_document_type"}
    entry = gc.ensure_tei(path, cache_dir, None, expected_version=expected_version)
    if entry.get("status") != "ok":
        return {"reason": f"tei_{entry.get('status')}" + (f":{entry.get('error_code')}" if entry.get("error_code") else "")}
    doc = gc.parse_tei(Path(entry["tei_path"]).read_text(encoding="utf-8"), section_classifier=classifier)
    header = doc.get("header") or {}
    return {"source": "grobid_tei_header", "abstract": header.get("abstract"), "keywords": header.get("keywords") or [],
            "identity": gc.identity_check(doc, record), "grobid_version": entry.get("grobid_version") or doc.get("grobid_version"),
            "tei_sha256": entry.get("tei_sha256"), "pdf_sha256": entry.get("pdf_sha256")}


def check_candidate_abstract(text: str, title: str | None, *, min_english_ratio: float) -> tuple[str | None, dict[str, Any]]:
    """(reject_reason or None, metrics)."""
    from slr_core import _text_sanity_metrics, estimate_english_ratio  # noqa: PLC0415 - same gates as Phase 2

    metrics: dict[str, Any] = {"chars": len(text)}
    if not text:
        return "no_abstract_in_document", metrics
    if gc.abstract_status(text) == "placeholder":
        return "document_abstract_placeholder", metrics
    if len(text) < MIN_ABSTRACT_CHARS:
        return "document_abstract_too_short", metrics
    if len(text) > MAX_ABSTRACT_CHARS:
        return "document_abstract_too_long", metrics
    if title and gc.clean_text(title).casefold().strip(" .") == text.casefold().strip(" ."):
        return "document_abstract_equals_title", metrics
    if _COPYRIGHT_RE.search(text):
        return "copyright_or_licence_text", metrics
    ratio = estimate_english_ratio(text)
    metrics["english_ratio"] = ratio
    if ratio < min_english_ratio:
        return "document_abstract_not_english", metrics
    # Word pairs such as "finger/wrist" and mixed-case identifiers such as "&Quality" are not
    # counted as broken glyphs by the shared check itself since 2026-10-26
    # (slr_core._text_sanity_metrics); a broken font layer still fails.
    sanity = _text_sanity_metrics(text, pages_count=1, english_ratio=ratio)
    flags = list(sanity.get("sanity_flags") or [])
    if sanity.get("slash_word_pairs_ignored"):
        metrics["slash_word_pairs_ignored"] = True
    if sanity.get("mixed_case_runs_ignored"):
        metrics["mixed_case_runs_ignored"] = True
    if flags:
        return "document_abstract_text_sanity:" + ",".join(flags), metrics
    return None, metrics


def decide(record: dict[str, Any], cand: dict[str, Any], *, rejected_ids: set[str], min_english_ratio: float) -> dict[str, Any]:
    rid = str(record.get("record_id"))
    before = gc.clean_text(record.get("abstract"))
    status_before = gc.abstract_status(before)
    result: dict[str, Any] = {"action": None, "reason": None, "abstract_status_before": status_before, "new_abstract": None,
                              "metrics": {}, "containment": None}
    if status_before == "present":
        result.update(action="unchanged_bibliographic", reason="bibliographic_abstract_present")
        return result
    if rid in rejected_ids:
        result.update(action="kept_bibliographic", reason="manual_reject_list")
        return result
    if cand.get("reason"):
        result.update(action="kept_bibliographic", reason=cand["reason"])
        return result
    identity = cand.get("identity") or {}
    if identity.get("identity_status") not in CONFIRMED_IDENTITY:
        result.update(action="kept_bibliographic", reason=f"identity_unconfirmed:{identity.get('identity_status')}")
        return result
    text = clean_abstract(cand.get("abstract"))
    reject, metrics = check_candidate_abstract(text, record.get("title"), min_english_ratio=min_english_ratio)
    result["metrics"] = metrics
    if reject:
        result.update(action="kept_bibliographic", reason=reject)
        return result
    if status_before == "missing":
        result.update(action="filled_missing", reason="no_bibliographic_abstract", new_abstract=text)
    elif status_before == "placeholder":
        result.update(action="filled_placeholder", reason="bibliographic_placeholder", new_abstract=text)
    else:  # truncated_or_short
        cont = containment(before, text)
        result["containment"] = cont
        if len(text) < REPLACE_MIN_CHARS or len(text) < REPLACE_FACTOR * len(before):
            result.update(action="kept_bibliographic", reason="document_abstract_not_substantially_longer")
        elif cont is not None and cont < MIN_CONTAINMENT:
            result.update(action="kept_bibliographic", reason="bibliographic_text_not_in_document_abstract")
        else:
            result.update(action="replaced_truncated", reason="bibliographic_abstract_truncated_or_short", new_abstract=text)
    return result


def _has_keywords(value: Any) -> bool:
    if isinstance(value, list):
        return any(str(v or "").strip() for v in value)
    return bool(str(value or "").strip())


def source_before(record: dict[str, Any]) -> str | None:
    """Where the abstract of the input record came from, before this step.

    The API source recorded by step 00b (abstract_enrichment.status == "filled", e.g.
    s2_batch), an abstract_source the record already carries, bibliographic_record for an
    abstract of the record itself, or None when there is no usable text (missing/placeholder).
    """
    if gc.abstract_status(record.get("abstract")) not in {"present", "truncated_or_short"}:
        return None
    api = record.get(API_ENRICHMENT_FIELD)
    if isinstance(api, dict) and api.get("status") == "filled" and str(api.get("source") or "").strip():
        return str(api["source"]).strip()
    prior = str(record.get("abstract_source") or "").strip()
    return prior or "bibliographic_record"


def enrich_record(record: dict[str, Any], cand: dict[str, Any], res: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    out = dict(record)  # keeps abstract_enrichment of step 00b unchanged
    changed = res["action"] in CHANGED_ACTIONS
    keywords_filled = False
    before_source = source_before(record)
    if changed:
        out["abstract_original"] = record.get("abstract")
        out["abstract"] = res["new_abstract"]
        out["abstract_source"] = cand.get("source")
        doc_keywords = [gc.clean_text(k) for k in (cand.get("keywords") or []) if gc.clean_text(k) and len(gc.clean_text(k)) <= 120]
        if not _has_keywords(record.get("keywords")) and doc_keywords:
            out["keywords"] = list(dict.fromkeys(doc_keywords))[:MAX_KEYWORDS]
            out["keywords_source"] = cand.get("source")
            keywords_filled = True
    else:
        out["abstract_source"] = before_source
    if "keywords_source" not in out:
        out["keywords_source"] = "bibliographic_record" if _has_keywords(record.get("keywords")) else None
    identity = cand.get("identity") or {}
    out[DOCUMENT_ENRICHMENT_FIELD] = {
        "enrichment_version": ENRICHMENT_VERSION,
        "action": res["action"],
        "reason": res["reason"],
        "abstract_status_before": res["abstract_status_before"],
        "abstract_source_before": before_source,
        "source": cand.get("source") if changed else None,
        "identity_status": identity.get("identity_status"),
        "title_similarity": identity.get("title_similarity"),
        "grobid_version": cand.get("grobid_version") if changed else None,
        "tei_sha256": cand.get("tei_sha256") if changed else None,
        "pdf_sha256": cand.get("pdf_sha256") if changed else None,
        "chars_before": len(gc.clean_text(record.get("abstract"))),
        "chars_after": len(gc.clean_text(out.get("abstract"))),
        "english_ratio": (res.get("metrics") or {}).get("english_ratio"),
        "containment": res.get("containment"),
        "keywords_filled": keywords_filled,
    }
    return out, keywords_filled


def read_reject_ids(path: Path | None) -> set[str]:
    if path is None:
        return set()
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(REJECT_FILE_HEADER, encoding="utf-8")
        return set()
    ids = set()
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        value = line.split("#", 1)[0].strip().strip(",;")
        if value:
            ids.add(value)
    return ids


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--input-jsonl", required=True, help="Phase-1 candidates after the formal metadata gate")
    ap.add_argument("--manual-pdf-map", default=None)
    ap.add_argument("--pdf-dir", default=".")
    ap.add_argument("--cache-dir", required=True, help="TEI cache written by grobid_stage.py")
    ap.add_argument("--output-dir", required=True)
    ap.add_argument("--reject-ids-file", default=None, help="record_ids whose document abstract must not be used (created if missing)")
    ap.add_argument("--expected-version", default=gc.GROBID_EXPECTED_VERSION, help="'any' only for tests")
    ap.add_argument("--min-english-ratio", type=float, default=0.65)
    args = ap.parse_args(argv)

    from grobid_stage import link_documents  # noqa: PLC0415 - same document resolver as Phase 2
    try:
        from slr_core import _infer_xml_section_hint as classifier  # noqa: PLC0415
    except Exception:  # noqa: BLE001
        classifier = None

    out_dir = Path(args.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    expected = None if args.expected_version == "any" else args.expected_version
    records = _load_jsonl(Path(args.input_jsonl))
    ids = [str(r.get("record_id")) for r in records]
    if len(ids) != len(set(ids)):
        raise SystemExit("duplicate record_id in input; enrichment needs one row per record_id")
    rejected = read_reject_ids(Path(args.reject_ids_file) if args.reject_ids_file else None)
    unknown_rejects = sorted(rejected - set(ids))
    paths = link_documents(records, args.pdf_dir, args.manual_pdf_map)

    enriched: list[dict[str, Any]] = []
    report: list[dict[str, Any]] = []
    for rec in records:
        rid = str(rec.get("record_id"))
        needs = gc.abstract_status(rec.get("abstract")) != "present"
        cand = document_candidate(rec, paths.get(rid), Path(args.cache_dir), expected, classifier) if needs else {}
        res = decide(rec, cand, rejected_ids=rejected, min_english_ratio=args.min_english_ratio)
        row, kw = enrich_record(rec, cand, res)
        enriched.append(row)
        info = row[DOCUMENT_ENRICHMENT_FIELD]
        report.append({
            "record_id": rid, "title": rec.get("title"), "enrichment_action": info["action"], "enrichment_reason": info["reason"],
            "abstract_status_before": info["abstract_status_before"], "abstract_source_before": info["abstract_source_before"],
            "document_source": cand.get("source"),
            "document_identity_status": info["identity_status"], "document_title_similarity": info["title_similarity"],
            "chars_before": info["chars_before"], "chars_after": info["chars_after"], "english_ratio": info["english_ratio"],
            "containment": info["containment"], "keywords_filled": kw, "grobid_version": cand.get("grobid_version"),
            "abstract_before": rec.get("abstract"), "abstract_after": row.get("abstract") if info["action"] in CHANGED_ACTIONS else None,
        })

    with (out_dir / OUTPUT_JSONL).open("w", encoding="utf-8") as fh:
        for row in enriched:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    with (out_dir / REPORT_JSONL).open("w", encoding="utf-8") as fh:
        for row in report:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    actions = Counter(r["enrichment_action"] for r in report)
    reasons = Counter(r["enrichment_reason"] for r in report if r["enrichment_action"] == "kept_bibliographic")
    summary = {
        "enrichment_version": ENRICHMENT_VERSION, "grobid_core_version": gc.GROBID_CORE_VERSION,
        "expected_grobid_version": expected, "records": len(records),
        "abstract_status_before": dict(Counter(r["abstract_status_before"] for r in report)),
        "abstract_source_before": dict(Counter(str(r["abstract_source_before"] or "none") for r in report)),
        "abstract_source_after": dict(Counter(str(row.get("abstract_source") or "none") for row in enriched)),
        "actions": dict(actions), "changed_records": sum(actions[a] for a in CHANGED_ACTIONS),
        "keywords_filled": sum(1 for r in report if r["keywords_filled"]), "kept_reasons": dict(reasons),
        "manual_reject_ids": sorted(rejected), "manual_reject_ids_not_in_input": unknown_rejects,
        "rules": {"min_chars": MIN_ABSTRACT_CHARS, "max_chars": MAX_ABSTRACT_CHARS, "replace_min_chars": REPLACE_MIN_CHARS,
                  "replace_factor": REPLACE_FACTOR, "min_containment": MIN_CONTAINMENT, "min_english_ratio": args.min_english_ratio,
                  "confirmed_identity": sorted(CONFIRMED_IDENTITY)},
        "created_utc": gc.utc_now(),
    }
    (out_dir / SUMMARY_JSON).write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    from slr_core import write_xlsx  # noqa: PLC0415

    write_xlsx(report, out_dir / REPORT_XLSX, [(c, c) for c in REPORT_COLUMNS], sheet_name="document_abstracts")
    print(json.dumps({k: summary[k] for k in ("records", "abstract_status_before", "abstract_source_before", "actions", "keywords_filled", "kept_reasons")},
                     indent=2, ensure_ascii=False), flush=True)
    if unknown_rejects:
        print(f"[document-abstracts] WARNING: reject list contains record_ids that are not in the input: {unknown_rejects}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
