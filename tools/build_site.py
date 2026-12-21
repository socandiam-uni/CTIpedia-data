#!/usr/bin/env python3
"""Build the static pages Data, Method, and Reproduce of the companion website (docs/).

Usage: python tools/build_site.py            (from the repository root; needs the package `markdown`)
Reads:  data/DATA_DICTIONARY.md, data/*.csv (row counts, sizes), METHOD.md, analysis/reproduced_numbers.json
        (run analysis/reproduce_from_data.py first), protocol/pipeline_overview.png.
Writes: docs/data.html, docs/method.html, docs/reproduce.html, docs/img/pipeline_overview.png.
The atlas itself (docs/index.html, main.js, data.js, corpus.js) is not touched.
"""
import csv
import html
import json
import re
import shutil
from pathlib import Path

import markdown

ROOT = Path(__file__).resolve().parent.parent
DOCS = ROOT / "docs"
REPO = "socandiam-uni/CTIpedia-data"
BLOB = f"https://github.com/{REPO}/blob/main/"
TREE = f"https://github.com/{REPO}/tree/main/"
RAW = f"https://raw.githubusercontent.com/{REPO}/main/"
ARTICLE = ("What Makes Intelligence in Cyber Threat Intelligence? A Concept-Centric Review of Definitions, Processes, "
           "and Field Evolution")
csv.field_size_limit(10**9)
esc = html.escape
ASSET_V = "20261221a"  # bump when style.css or site.css change, so browsers do not keep an old copy

BRAND = ('<a class="brand" href="index.html#ladder"><svg width="35" height="37" viewBox="0 0 36 36" fill="none" '
         'stroke="#078979" stroke-linejoin="round" stroke-width="2.8" aria-hidden="true"><path d="M2 11 18 3l16 8-16 8z" '
         'fill="#adf1de"/><path d="M2 18l16 8 16-8M2 25l16 8 16-8"/></svg>CTIpedia</a>')
NAV = [("index.html#ladder", "Intelligence Ladder"), ("index.html#definitions", "Definitions"),
       ("index.html#processes", "Processes"), ("index.html#field", "Field evolution"), ("index.html#map", "Paper map"),
       None, ("data.html", "Data"), ("method.html", "Method"), ("reproduce.html", "Reproduce")]


def page(slug, title, description, body):
    active = ' class="active" aria-current="page"'
    nav = "".join('<span class="navsep" aria-hidden="true"></span>' if x is None else
                  f'<a href="{x[0]}"{active if x[0] == slug else ""}>{x[1]}</a>' for x in NAV)
    return f"""<!doctype html>
<html lang="en"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex,nofollow"><meta name="description" content="{esc(description)}">
<title>{esc(title)} · CTIpedia</title><link rel="icon" href="data:image/svg+xml,%3Csvg xmlns=%27http://www.w3.org/2000/svg%27 viewBox=%270 0 36 36%27%3E%3Cpath d=%27M2 11 18 3l16 8-16 8z%27 fill=%27%23adf1de%27 stroke=%27%23078979%27 stroke-width=%272.8%27/%3E%3C/svg%3E"><link rel="stylesheet" href="style.css?v={ASSET_V}"><link rel="stylesheet" href="site.css?v={ASSET_V}"></head>
<body><header><div class="wrap top">{BRAND}<nav aria-label="Site">{nav}</nav></div></header>
<script>addEventListener('DOMContentLoaded',()=>{{const a=document.querySelector('header nav .active');if(a&&innerWidth<600)a.scrollIntoView({{inline:'center',block:'nearest'}})}})</script>
{BANNER}
<main class="wrap">{body}</main>
{FOOTER}
</body></html>
"""


BANNER = (f'<div class="banner"><div class="wrap"><span class="bl">Companion website to <i>{ARTICLE}</i> '
          '(Müller &amp; Pernul, submitted to <i>Computers &amp; Security</i>).</span>'
          '<span class="bs">Companion website to Müller &amp; Pernul, submitted to <i>Computers &amp; Security</i>.</span>'
          '<span>The counts are recomputed from the released data: <a href="reproduce.html">Reproduce</a></span></div></div>')
FOOTER = (f'<footer class="wrap sitefoot"><span>CTIpedia · Universität Regensburg, Chair of Information Systems · '
          f'<a href="mailto:mathis.mueller@ur.de">mathis.mueller@ur.de</a></span>'
          f'<span><a href="https://github.com/{REPO}">GitHub repository</a> · Data CC BY 4.0 · Code MIT · '
          f'<a href="data.html#cite">How to cite</a></span></footer>')


def intro(eyebrow, h1, lead):
    return f'<div class="intro"><div class="eyebrow">{eyebrow}</div><h1>{h1}</h1><p class="lead">{lead}</p></div>'


def md_inline(s):
    s = esc(s)
    s = re.sub(r"`([^`]+)`", r"<code>\1</code>", s)
    return re.sub(r"\*\*([^*]+)\*\*", r"<b>\1</b>", s)


# ---------------------------------------------------------------- Data
def dictionary():
    text = (ROOT / "data" / "DATA_DICTIONARY.md").read_text(encoding="utf-8")
    out = {}
    for block in re.split(r"\n## ", text)[1:]:
        name, _, rest = block.partition("\n")
        paras = [p.strip() for p in rest.strip().split("\n\n") if p.strip()]
        d = {"desc": paras[0] if paras else "", "columns": "", "dropped": ""}
        for p in paras[1:]:
            if p.startswith("Columns:"):
                d["columns"] = p[len("Columns:"):].strip()
            elif p.startswith("Not shared"):
                d["dropped"] = p.split(":", 1)[1].strip()
        out[name.strip()] = d
    return out


GROUPS = [("Studies and cross-question synthesis", ["studies.csv", "synthesis_integration.csv", "synthesis_relational_evidence.csv"]),
          ("RQ1 · Definitions", ["rq1_definitions.csv", "rq1_meaning_typology.csv", "rq1_definition_families.csv"]),
          ("RQ2 · Processes", ["rq2_processes.csv", "rq2_relations.csv", "rq2_feedback.csv", "rq2_requirements_consumers.csv"]),
          ("RQ3 · Field evolution", ["rq3_contributions.csv", "rq3_field_claims.csv"])]
PROTOCOL = [("protocol/CTIpedia_Codebook_v4_0.md", "Codebook (readable)"), ("protocol/CTIpedia_Codebook_v4_0.json", "Codebook (machine-readable)"),
            ("protocol/Codebook_v4_1_freeze_2026-11-19.md", "Codebook 4.1 freeze record and decisions D42–D47"),
            ("protocol/RQ2_Amendment_2026-11-20.md", "RQ2 amendment"), ("protocol/Exploratory_Track_Amendment_2026-11-27.md", "Exploratory track amendment"),
            ("protocol/CTI_SLR_SearchProtocol_Template_EXTENDED.xlsx", "Search log: every executed query and its hits"),
            ("protocol/Publication_Year_Eligibility_Policy.md", "Year eligibility policy"), ("protocol/Abstract_Enrichment_Policy.md", "Abstract enrichment policy"),
            ("protocol/Cross_Model_Second_Coder_Protocol.md", "Second-coder protocol"), ("protocol/Human_Validation_Protocol_v2.md", "Human validation protocol"),
            ("protocol/Human_Validation_Protocol_v2_Addendum_B8.md", "Human validation, addendum"), ("protocol/Citation_Chasing_Protocol_v1.md", "Citation chasing protocol"),
            ("protocol/Model_Decisions_S500_2026-11-09.md", "Model decisions (comparison with rules fixed in advance)"),
            ("protocol/L8_Copyright_TDM_Assessment.md", "Copyright and text-and-data-mining assessment")]


def nrows(f):
    with open(f, encoding="utf-8", newline="") as fh:
        return sum(1 for _ in csv.reader(fh)) - 1


def build_data():
    dic = dictionary()
    parts = [intro("Data", "The coded evidence",
                   "Every table of the review as CSV, one row per unit, list values separated by <code>; </code>. "
                   "Each row carries the study's <code>record_id</code>, and each coded value the identifiers of the passages it rests on "
                   "(<code>evidence_atom_ids</code>, with pages and sections). The column definitions are in "
                   f'<a href="{BLOB}data/DATA_DICTIONARY.md">DATA_DICTIONARY.md</a>, the SHA-256 of every source in '
                   f'<a href="{BLOB}data/MANIFEST.json">MANIFEST.json</a>.')]
    for title, files in GROUPS:
        cards = []
        for name in files:
            f = ROOT / "data" / name
            d = dic.get(name, {})
            desc = re.sub(r"\s*Source: .*$", "", d.get("desc", ""))
            src = re.search(r"Source: `([^`]+)`", d.get("desc", ""))
            with open(f, encoding="utf-8", newline="") as fh:
                header = next(csv.reader(fh))
            ncol = len(header)
            if not d.get("columns"):
                d["columns"] = ", ".join(f"`{c}`" for c in header) + "."
            meta = f"{nrows(f):,} rows · {ncol} columns · {f.stat().st_size / 1e6:.1f} MB"
            src_txt = f" · from <code>{esc(src.group(1).split('/')[-1])}</code>" if src else ""
            cols = f"<details><summary>Columns</summary>{md_inline(d['columns'])}</details>" if d.get("columns") else ""
            drop = f"<details><summary>Not shared</summary>{md_inline(d['dropped'])} (text from or about the studies)</details>" if d.get("dropped") else ""
            cards.append(f'<article class="card"><h3>{esc(name)}</h3><p>{md_inline(desc)}</p><div class="meta">{meta}{src_txt}</div>'
                         f'{cols}{drop}<div class="links"><a class="btn small" href="{BLOB}data/{name}">View on GitHub</a>'
                         f'<a class="btn small" href="{RAW}data/{name}" download>Download CSV</a></div></article>')
        parts.append(f'<h2>{title}</h2><div class="cards">{"".join(cards)}</div>')
    plist = "".join(f'<li><a href="{BLOB}{p}">{esc(t)}</a> <small><code>{esc(p.split("/")[-1])}</code></small></li>'
                    for p, t in PROTOCOL if (ROOT / p).exists())
    parts.append(f"""<div class="doc">
<h2>Protocol and codebook</h2><ul>{plist}</ul>
<p>Analysis scripts are in <a href="{TREE}analysis">analysis/</a>, the code of the evidence pipeline in <a href="{TREE}pipeline">pipeline/</a>,
and the script that writes <code>data/</code> from the run folder in <a href="{BLOB}tools/build_data_package.py">tools/build_data_package.py</a>.
The whole package can be downloaded as a <a href="https://github.com/{REPO}/archive/refs/heads/main.zip">ZIP file</a>.</p>
<h2>What is not shared, and why</h2>
<p>The studies were processed under the exception for text and data mining for scientific research (§ 60d German Copyright Act;
<a href="{BLOB}protocol/L8_Copyright_TDM_Assessment.md">assessment</a>). The package therefore contains no full texts, passages, evidence quotes,
abstracts, model batch files, or database exports. Each study is identified by its bibliographic record and DOI, and each coded value by the
identifiers, pages, and sections of the passages it rests on, so that it can be checked against the published study. The only text taken
from the studies are the definition sentences of RQ1, quoted with their source (§ 51 German Copyright Act).</p>
<h2 id="cite">How to cite</h2>
<p>Please cite the article and this data package:</p>
<div class="cite">Müller, M., Pernul, G. (2026). {esc(ARTICLE)}. Submitted to <i>Computers &amp; Security</i>.</div>
<div class="cite">Müller, M., Pernul, G. (2026). CTIpedia: Coded Evidence, Analysis Scripts, and Intelligence Atlas of a Systematic Review of
Cyber Threat Intelligence [dataset]. <a href="https://github.com/{REPO}">github.com/{REPO}</a>. A Zenodo DOI follows with the first release.</div>
<p>Licences: data and documentation <a href="{BLOB}LICENSE">CC BY 4.0</a>, code <a href="{BLOB}LICENSE-CODE">MIT</a>.
Quoted definitions remain the works of their authors. Machine-readable citation: <a href="{BLOB}CITATION.cff">CITATION.cff</a>.</p>
</div>""")
    return page("data.html", "Data", "Coded evidence of a systematic review of cyber threat intelligence: CSV tables, codebook, protocol.",
                "".join(parts))


# ---------------------------------------------------------------- Method
def link_code(htm):
    files = {p.name: p.relative_to(ROOT).as_posix() for p in ROOT.rglob("*") if p.is_file() and ".git" not in p.parts}

    def repl(m):
        name = html.unescape(m.group(1))
        if name in files:
            return f'<a href="{BLOB}{files[name]}"><code>{m.group(1)}</code></a>'
        if (ROOT / name).exists():
            return f'<a href="{(TREE if (ROOT / name).is_dir() else BLOB)}{name.rstrip("/")}"><code>{m.group(1)}</code></a>'
        if "*" in name and list(ROOT.glob("pipeline/" + name)):
            return f'<a href="{TREE}pipeline"><code>{m.group(1)}</code></a>'
        return m.group(0)
    return re.sub(r"(?<!<pre>)<code>([^<]+)</code>", repl, htm)


def build_method():
    text = (ROOT / "METHOD.md").read_text(encoding="utf-8")
    title = text.splitlines()[0].lstrip("# ").strip()
    body_md = "\n".join(text.splitlines()[1:]).replace("](protocol/pipeline_overview.png)", "](img/pipeline_overview.png)")
    body_md = body_md.replace("this file explains how", "this page explains how")
    md = markdown.Markdown(extensions=["tables", "toc", "fenced_code"])
    htm = link_code(md.convert(body_md))
    htm = re.sub(r"<table>", '<div class="tblwrap"><table>', htm).replace("</table>", "</table></div>")
    toc = "".join(f'<a href="#{t["id"]}">{esc(t["name"])}</a>' for t in md.toc_tokens if t["level"] == 2)
    (DOCS / "img").mkdir(exist_ok=True)
    shutil.copyfile(ROOT / "protocol" / "pipeline_overview.png", DOCS / "img" / "pipeline_overview.png")
    body = (intro("Method", "How the evidence was coded", esc(title.split(":", 1)[-1].strip()).capitalize() + ". "
                  f'Source: <a href="{BLOB}METHOD.md">METHOD.md</a>.')
            + f'<nav class="toc" aria-label="On this page">{toc}</nav><div class="doc">{htm}</div>')
    return page("method.html", "Method", "The evidence pipeline of the CTIpedia review: steps, code, models, validation, limitations.", body)


# ---------------------------------------------------------------- Reproduce
def build_reproduce():
    res = json.loads((ROOT / "analysis" / "reproduced_numbers.json").read_text(encoding="utf-8"))
    trs = "".join(f'<tr><td class="num">{esc(r["section"])}</td><td>{esc(r["label"])}</td><td class="num">{esc(r["paper"])}</td>'
                  f'<td class="num">{esc(r["reproduced"])}</td><td class="{"ok" if r["match"] else "bad"}">{"✓" if r["match"] else "check"}</td></tr>'
                  for r in res["numbers"])
    status = ("All headline numbers of the article are reproduced exactly from the CSV files." if res["all_match"]
              else "Some rows differ from the article; see the rows marked “check”.")
    body = intro("Reproduce", "Every headline number, recomputed from the released data",
                 f"{status} The script needs only Python 3 and its standard library; it applies the same rules as the analysis of the run.")
    body += f"""<div class="doc">
<h2>Run it yourself</h2>
<ol class="steps">
<li>Download the package (<a href="https://github.com/{REPO}/archive/refs/heads/main.zip">ZIP</a>) or clone it:
<pre><code>git clone https://github.com/{REPO}.git
cd CTIpedia-data</code></pre></li>
<li>Recompute the numbers:<pre><code>python analysis/reproduce_from_data.py</code></pre></li>
<li>Compare the console table, or <a href="{BLOB}analysis/reproduced_numbers.json">analysis/reproduced_numbers.json</a>, with the article.
The rules are documented in the script header (<a href="{BLOB}analysis/reproduce_from_data.py">reproduce_from_data.py</a>).</li>
<li>Optional: <code>python analysis/path_sensitivity.py</code> repeats the path from creation through sharing to use with similar instead of identical names.</li>
</ol>
<h2>The numbers</h2>
<p>Section refers to the article. Shares are rounded as in the article. A few counts need columns that are not released, such as the venue class;
they are listed in <a href="{BLOB}analysis/run_aggregates.json">run_aggregates.json</a>.</p></div>
<div class="tblwrap"><table class="tbl"><thead><tr><th>Section</th><th>What</th><th>Article</th><th>From the data</th><th></th></tr></thead><tbody>{trs}</tbody></table></div>
<div class="doc">
<h2>From a number to its evidence</h2>
<p>Every row in <code>data/</code> names its study (<code>record_id</code>; bibliographic data in <code>studies.csv</code>), and every coded value
names the passages it rests on (<code>evidence_atom_ids</code>, with <code>evidence_pages</code> and <code>evidence_sections</code>). The passages
themselves are not published for copyright reasons, but page and section let anyone check a value against the published study. In the atlas,
each RQ3 study opens with its codes; the three studies at the top of the ladder, for example, are records
<a href="index.html#study/01105">01105</a>, <a href="index.html#study/01423">01423</a>, and <a href="index.html#study/02936">02936</a>.</p>
<h2>The full analysis and the pipeline</h2>
<p>The numbers in the article were computed from the workbooks of run <code>full_v4_1</code> with
<a href="{BLOB}analysis/cross_rq_alignment.py">analysis/cross_rq_alignment.py</a>; its output and the SHA-256 of its inputs are in
<a href="{BLOB}analysis/cross_rq_numbers.json">cross_rq_numbers.json</a> and match <a href="{BLOB}data/MANIFEST.json">MANIFEST.json</a>.
The CSV files hold the same rows and code columns as these workbooks. Rerunning the coding itself needs the full texts and access to the
language models; the code is in <a href="{TREE}pipeline">pipeline/</a>, and <a href="method.html">Method</a> explains each step.</p>
</div>"""
    return page("reproduce.html", "Reproduce", "Headline numbers of the CTIpedia review recomputed from the released CSV files.", body)


if __name__ == "__main__":
    for name, fn in (("data.html", build_data), ("method.html", build_method), ("reproduce.html", build_reproduce)):
        (DOCS / name).write_text(fn(), encoding="utf-8")
        print("wrote docs/" + name)
