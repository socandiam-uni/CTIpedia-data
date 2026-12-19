"""Build corpus.js (the RQ3 corpus for the CTIpedia companion) from the Schreibpaket exports.

Usage:
  python -I build_corpus.py <srcdir> <bib> <out corpus.js> <out report.json>

<srcdir> holds the read-only exports of run full_v4_1:
  rq3_temporal_evolution_matrix.xlsx    all 5,549 RQ3 entries (year, entry type, direction)
  rq3_evaluation_maturity_matrix.xlsx   the 2,400 entries with an evaluation object (full codes)
  rq3_explicit_field_claims.xlsx        the 367 claims about the field (full codes)
  ctipedia_rq1_rq2_rq3_integration_matrix.xlsx  titles of the 2,780 synthesis studies
  rq3_field_evolution_map.xlsx          optional: all 5,549 entries with full codes; used when present
<bib> is the deduplicated search bibliography (record number n = n-th entry).

Only bibliographic metadata and controlled codes are written: no abstracts, claims, quotes,
comparison baselines or other text taken from the studies.
"""
import difflib
import html
import hashlib
import json
import re
import sys
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path

from openpyxl import load_workbook

SRC, BIB, OUT, REPORT = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3]), Path(sys.argv[4])


def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def rows(path):
    wb = load_workbook(path, read_only=True)
    it = wb.worksheets[0].iter_rows(values_only=True)
    h = next(it)
    out = [dict(zip(h, r)) for r in it]
    wb.close()
    return out


def split(v):
    return [x.strip() for x in str(v or "").split(";") if x.strip()]


def slug(t):
    t = unicodedata.normalize("NFKD", str(t)).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "_", t).strip("_")


# ---------------------------------------------------------------- bibliography
LATEX = {r"\&": "&", r"\%": "%", r"\_": "_", r"\$": "$", "--": "–", "~": " "}
ACC = {"'": "\u0301", "`": "\u0300", '"': "\u0308", "^": "\u0302", "~": "\u0303", "c": "\u0327", "v": "\u030c", "=": "\u0304", "u": "\u0306", ".": "\u0307", "H": "\u030b", "k": "\u0328"}


def delatex(s):
    s = str(s or "")
    s = re.sub(r"\\([`'\"^~=.uvHck])\s*\{?\\?([a-zA-Z])\}?", lambda m: unicodedata.normalize("NFC", m.group(2) + ACC[m.group(1)]), s)
    s = re.sub(r"\\(?:textit|textbf|emph|textsc|mathrm|text)\{([^{}]*)\}", r"\1", s)
    for a, b in LATEX.items():
        s = s.replace(a, b)
    s = s.replace("{", "").replace("}", "")
    s = html.unescape(html.unescape(re.sub(r"<[^>]+>", "", s)))
    return re.sub(r"\s+", " ", s).strip()


def parse_bib(path):
    text = path.read_text(encoding="utf-8")
    entries = []
    for p in re.split(r"\n(?=@)", "\n" + text):
        p = p.strip()
        if not p.startswith("@") or p.lower().startswith(("@comment", "@string", "@preamble")):
            continue
        e = {}
        for m in re.finditer(r"^\s*([a-zA-Z_]+)\s*=\s*\{(.*?)\},?\s*$", p, re.M | re.S):
            e[m.group(1).lower()] = m.group(2)
        entries.append(e)
    return entries


PARTICLES = {"van", "von", "de", "der", "den", "da", "das", "del", "della", "di", "du", "la", "le", "dos", "ter", "ten", "al", "el", "bin", "ibn"}


def initials(first):
    out = []
    for tok in first.replace(".", ". ").split():
        parts = [x for x in tok.split("-") if x]
        ini = "-".join(x[0].upper() + "." for x in parts if x[0].isalpha())
        if ini:
            out.append(ini)
    return " ".join(out)


def person(name):
    name = delatex(name).strip().strip(",")
    if not name or name.lower() in ("others", "...", "pdf", "et al.", "et al") or (len(name) <= 2 and name.islower()):
        return None
    if "," in name:
        bits = [b.strip() for b in name.split(",")]
        last, first = bits[0], bits[-1] if len(bits) > 1 else ""
        first = re.sub(r"\b(Dr|Prof|PhD)\.?\s*", "", first).strip()
    else:
        toks = name.split()
        if len(toks) == 1:
            return toks[0].rstrip(".")  # organisation or single name: no comma, kept out of the co-author network
        i = next((k for k, t in enumerate(toks[:-1]) if t.lower() in PARTICLES and k > 0), len(toks) - 1)
        last, first = " ".join(toks[i:]), " ".join(toks[:i])
    ini = initials(first)
    return f"{last}, {ini}" if ini else last


def authors(field):
    raw = re.split(r"\s+and\s+", str(field or ""))
    out, more = [], False
    for a in raw:
        if a.strip().lower() == "others":
            more = True
            continue
        p = person(a)
        if p:
            out.append(p)
    return out, more


# ---------------------------------------------------------------- codes
DEPTH = ["none", "technical_model", "representation_artifact", "interoperability_sharing", "analyst_user", "operational_outcome", "organizational_value", "decision"]
SINGLE = ["temporal_orientation", "temporal_basis", "study_role", "evidence_origin"]
MULTI = ["evolution_direction", "contribution_type", "method_family", "thematic_focus", "ai_ml_llm_role", "evaluation_object", "data_source_type", "research_method"]
FULL_FROM_TEMPORAL = {"evolution_direction", "temporal_orientation", "temporal_basis"}

src_files = {
    "temporal": SRC / "rq3_temporal_evolution_matrix.xlsx",
    "evaluation": SRC / "rq3_evaluation_maturity_matrix.xlsx",
    "claims": SRC / "rq3_explicit_field_claims.xlsx",
    "integration": SRC / "ctipedia_rq1_rq2_rq3_integration_matrix.xlsx",
}
fmap = SRC / "rq3_field_evolution_map.xlsx"
if fmap.exists():
    src_files["field_evolution_map"] = fmap

tem = rows(src_files["temporal"])
coded = {}
for key in ("evaluation", "claims"):
    for r in rows(src_files[key]):
        coded[r["field_evolution_instance_id"]] = r
if "field_evolution_map" in src_files:
    for r in rows(fmap):
        coded[r["field_evolution_instance_id"]] = r
ev_depth = {r["field_evolution_instance_id"]: r["evaluation_depth"] for r in rows(src_files["evaluation"])}
titles = {r["record_id"]: r["title"] for r in rows(src_files["integration"])}
bib = parse_bib(BIB)
# journal abbreviations -> full names, learned from entries that carry both fields
abbr = defaultdict(Counter)
for e in bib:
    if e.get("journal") and e.get("fjournal"):
        abbr[delatex(e["journal"])][delatex(e["fjournal"])] += 1
ABBR = {k: c.most_common(1)[0][0] for k, c in abbr.items()}

vocab = {k: [] for k in SINGLE + MULTI}
vocab["evidence_level"] = ["PAPER_CONTRIBUTION", "EXPLICIT_FIELD_CLAIM"]
vocab["evaluation_depth"] = DEPTH


def idx(field, value):
    v = vocab[field]
    if value not in v:
        v.append(value)
    return v.index(value)


# ---------------------------------------------------------------- records
rec_ids = sorted({r["record_id"] for r in tem})
rec_year = {}
for r in tem:
    try:
        rec_year.setdefault(r["record_id"], int(str(r["year"])[:4]))
    except (TypeError, ValueError):
        rec_year.setdefault(r["record_id"], None)

report = {"bib_mismatch": [], "title_from": Counter()}
records, rindex = [], {}
for rid in rec_ids:
    n = int(rid[:5])
    e = bib[n - 1] if 0 < n <= len(bib) else {}
    bt = delatex(e.get("title", ""))
    s_rec, s_bib = rid[6:], slug(bt)[: len(rid) - 6]
    ratio = difflib.SequenceMatcher(None, s_rec, s_bib).ratio() if bt else 0
    if ratio < 0.85:
        report["bib_mismatch"].append([rid, bt[:90], round(ratio, 2)])
        e = {}
    title = (titles.get(rid) or "").strip() or bt or rid[6:].replace("_", " ")
    report["title_from"]["integration" if titles.get(rid) else "bib" if bt else "slug"] += 1
    au, more = authors(e.get("author", "")) if e else ([], False)
    venue = delatex(e.get("fjournal") or e.get("journal") or e.get("booktitle") or e.get("series") or e.get("publisher") or "")
    venue = ABBR.get(venue, venue)[:140]
    title = re.sub(r"(?<![A-Z])\.$", "", title.strip())
    doi = str(e.get("doi") or "").strip().lower()
    doi = re.sub(r"^(https?://(dx\.)?doi\.org/|doi:)", "", doi)
    rindex[rid] = len(records)
    records.append([rid[:5], rec_year.get(rid), delatex(title), au[:15] + (["et al."] if more or len(au) > 15 else []), venue, doi])

# ---------------------------------------------------------------- entries
entries = []
for r in tem:
    iid = r["instance_id"]
    c = coded.get(iid)
    level = vocab["evidence_level"].index(r["evidence_level"])
    depth = ev_depth.get(iid) or (c or {}).get("evaluation_depth") or "none"
    depth = depth if depth in DEPTH else "none"
    ai = None if c is None else (1 if str(c.get("ai_ml_llm_present")) == "True" else 0)
    e = {"r": rindex[r["record_id"]], "id": iid.split(":")[-1], "l": level, "d": DEPTH.index(depth), "ai": ai}
    for f in SINGLE:
        v = r.get(f) if f in FULL_FROM_TEMPORAL else (c or {}).get(f)
        e[f] = None if v in (None, "") else idx(f, str(v))
    for f in MULTI:
        src = r if f in FULL_FROM_TEMPORAL else c
        if src is None:
            e[f] = None
        else:
            m = 0
            for v in split(src.get(f)):
                m |= 1 << idx(f, v)
            e[f] = m
    if c is not None and c.get("doi") and not records[e["r"]][5]:
        records[e["r"]][5] = str(c["doi"]).strip().lower()
    entries.append(e)

for f in vocab:
    assert len(vocab[f]) <= 31, (f, len(vocab[f]))

cols = ["r", "id", "l", "d", "ai"] + SINGLE + MULTI
data = {
    "meta": {
        "built": "2026-12-19",
        "run": "full_v4_1",
        "sources": {k: {"file": p.name, "sha256": sha(p)} for k, p in src_files.items()} | {"bibliography": {"file": BIB.name, "sha256": sha(BIB)}},
        "coded_entries": sum(1 for e in entries if e["ai"] is not None),
    },
    "vocab": vocab,
    "cols": cols,
    "records": records,
    "entries": [[e[c] for c in cols] for e in entries],
}
OUT.write_text("const corpus=" + json.dumps(data, ensure_ascii=False, separators=(",", ":")) + ";\n", encoding="utf-8")

# ---------------------------------------------------------------- checks against the manuscript
def period(y):
    if y is None:
        return "undated"
    return "up to 2015" if y <= 2015 else "2016-2019" if y <= 2019 else "2020-2022" if y <= 2022 else str(y)


BEYOND = {"analyst_user", "operational_outcome", "organizational_value", "decision"}
per = defaultdict(Counter)
for e in entries:
    p = period(records[e["r"]][1])
    d = DEPTH[e["d"]]
    per[p]["n"] += 1
    per[p]["none" if d == "none" else "technical" if d == "technical_model" else "representation" if d == "representation_artifact" else "beyond" if d in BEYOND else "interop"] += 1
tab = {p: {"n": c["n"], **{k: round(100 * c[k] / c["n"], 1) for k in ("none", "technical", "representation", "beyond")}} for p, c in sorted(per.items())}
rec_max = defaultdict(int)
for e in entries:
    rec_max[e["r"]] = max(rec_max[e["r"]], e["d"])
report.update({
    "records": len(records),
    "entries": len(entries),
    "by_level": dict(Counter(vocab["evidence_level"][e["l"]] for e in entries)),
    "depth_totals": dict(Counter(DEPTH[e["d"]] for e in entries)),
    "period_table": tab,
    "record_max_depth": dict(Counter(DEPTH[v] for v in rec_max.values())),
    "records_beyond_technical": sum(1 for v in rec_max.values() if DEPTH[v] in BEYOND),
    "coded_entries": data["meta"]["coded_entries"],
    "ai_true_in_coded": sum(1 for e in entries if e["ai"] == 1),
    "records_with_authors": sum(1 for r in records if r[3]),
    "records_with_doi": sum(1 for r in records if r[5]),
    "records_without_year": sum(1 for r in records if r[1] is None),
    "year_range": [min(r[1] for r in records if r[1]), max(r[1] for r in records if r[1])],
    "vocab_sizes": {k: len(v) for k, v in vocab.items()},
    "bytes": OUT.stat().st_size,
})
report["title_from"] = dict(report["title_from"])
REPORT.write_text(json.dumps(report, indent=1, ensure_ascii=False), encoding="utf-8")
print(json.dumps({k: v for k, v in report.items() if k != "bib_mismatch"}, indent=1, ensure_ascii=False))
print("bib mismatches:", len(report["bib_mismatch"]), report["bib_mismatch"][:10])
