#!/usr/bin/env python3
"""Recompute the headline numbers of the article from the released CSV files in data/.

Usage:  python analysis/reproduce_from_data.py            (from the repository root)
Output: a table on the console and analysis/reproduced_numbers.json (read by the website, docs/reproduce.html).

Only the Python standard library is needed. The rules are those of analysis/cross_rq_alignment.py, which computed the
numbers from the workbooks of run full_v4_1; here they are applied to the CSV exports of the same workbooks:
  data/rq1_meaning_typology.csv        <- rq1_intelligence_meaning_typology.xlsx
  data/rq2_processes.csv               <- rq2_creation_sharing_usage_feedback_matrix.xlsx
  data/rq3_contributions.csv           <- rq3_field_evolution_map.xlsx (evaluation depth, AI flag, year)
  data/synthesis_relational_evidence.csv, data/synthesis_integration.csv <- the two integration workbooks
  data/studies.csv                     <- publication year per study
"Stated" means support_status = definition_stated. The evaluation depth of a study is the highest depth over its
contributions. Descriptive counts only; no weighting.
"""
import csv
import json
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
csv.field_size_limit(10**9)


def rows(name):
    with open(DATA / name, encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def split(v):
    return [x.strip() for x in str(v or "").split(";") if x.strip()]


def T(v):
    return str(v).strip().lower() in ("true", "1", "yes")


def year_of(v):
    try:
        return int(str(v)[:4])
    except (TypeError, ValueError):
        return None


def period(y):
    if y is None:
        return "unknown"
    return "<=2015" if y <= 2015 else "2016-2019" if y <= 2019 else "2020-2022" if y <= 2022 else "2023-2025"


def pct(k, n):
    return round(100 * k / n, 1) if n else None


studies = rows("studies.csv")
integ = {r["record_id"] for r in rows("synthesis_integration.csv")}
rel = {r["record_id"]: r for r in rows("synthesis_relational_evidence.csv")}
typ = rows("rq1_meaning_typology.csv")
csu = rows("rq2_processes.csv")
rq3 = rows("rq3_contributions.csv")
claims = rows("rq3_field_claims.csv")
year = {r["record_id"]: year_of(r["year"]) for r in studies}

# RQ1: meaning of intelligence per definition
defs = defaultdict(lambda: defaultdict(set))
def_rec = {}
for r in typ:
    defs[r["definition_instance_id"]][(r["dimension"], r["support_status"])].add(r["value"])
    def_rec[r["definition_instance_id"]] = r["record_id"]


def stated(d, dim, vals):
    return any(v in vals for v in defs[d].get((dim, "definition_stated"), set()))


n_def = len(defs)
def_records = set(def_rec.values())
orient_defs = [d for d in defs if stated(d, "orientation", ["action", "decision"])]

# RQ2: own processes
dom = lambda r: set(split(r["domains_present"]))
csu3 = [r for r in csu if {"creation", "sharing", "usage"} <= dom(r)]
chain = [r for r in csu3 if r["pathway_type"] == "integrated_csu_verified"]
loop = [r for r in csu3 if r["pathway_type"] == "learning_loop_verified"]
conn_by_p = defaultdict(lambda: [0, 0])
for r in csu3:
    p = period(year.get(r["record_id"]))
    conn_by_p[p][1] += 1
    conn_by_p[p][0] += r["pathway_type"] in ("integrated_csu_verified", "learning_loop_verified")

# RQ3: contributions, AI share by year, highest evaluation per study
order = ["none", "other", "technical_model", "representation_artifact", "interoperability_sharing", "analyst_user",
         "operational_outcome", "organizational_value", "decision"]
rank = {v: i for i, v in enumerate(order)}
BEYOND = {"analyst_user", "operational_outcome", "organizational_value", "decision"}
OPER = {"operational_outcome", "organizational_value", "decision"}
rec_eval = defaultdict(lambda: "none")
ai_by = defaultdict(lambda: [0, 0])
for r in rq3:
    rid = r["record_id"]
    for v in split(r["evaluation_depth"]):
        if rank.get(v, 0) > rank[rec_eval[rid]]:
            rec_eval[rid] = v
    y = year_of(r["year"])
    key = "<=2015" if y is not None and y <= 2015 else "2016-2019" if y and y <= 2019 else "2020-2022" if y and y <= 2022 else str(y) if y else "unknown"
    ai_by[key][1] += 1
    ai_by[key][0] += T(r["ai_ml_llm_present"])
rq3_records = {r["record_id"] for r in rq3}
beyond_records = [r for r in rq3_records if rec_eval[r] in BEYOND]
ai_all = sum(T(r["ai_ml_llm_present"]) for r in rq3)

# Cross-question synthesis: the intelligence ladder (Section 5.5)
flags = defaultdict(lambda: defaultdict(bool))
for r in csu:
    f = flags[r["record_id"]]
    f["decision"] |= bool(split(r["decisions_actions"]))
    f["outcome"] |= bool(split(r["outcomes"]))
A = sorted({def_rec[d] for d in orient_defs} & integ)
A_beyond = [r for r in A if rec_eval[r] in BEYOND]
trip = [r for r in A if flags[r]["decision"] and rec_eval[r] in BEYOND]
strict = [r for r in A if flags[r]["outcome"] and rec_eval[r] in OPER]
top = sorted(set(strict) & set(trip))


def row(section, label, paper, value, show=None):
    return {"section": section, "label": label, "paper": paper, "reproduced": show if show is not None else value}


N = []
N.append(row("Abstract, 3.3", "Studies in the cross-question synthesis", "2,780", f"{len(integ):,}"))
N.append(row("4.1", "Definitions of CTI, and the studies that give them", "877 in 646 studies", f"{n_def:,} in {len(def_records):,} studies"))
N.append(row("Abstract", "Share of studies that define CTI (base: 2,780 studies)", "fewer than a quarter", f"{pct(len(def_records & integ), len(integ))}%"))
N.append(row("4.1", "Definitions that orient intelligence to action or decision", "45%", f"{pct(len(orient_defs), n_def)}%"))
N.append(row("4.2", "Own processes, and the studies that describe them", "3,566 in 2,545 studies", f"{len(csu):,} in {len({r['record_id'] for r in csu}):,} studies"))
N.append(row("Abstract, 4.2", "Processes that contain creation, sharing, and use", "1,067", f"{len(csu3):,}"))
N.append(row("Abstract, 4.2", "… of which connect them (chain + loop)", "173 (151 + 22)", f"{len(chain) + len(loop)} ({len(chain)} + {len(loop)})"))
for p, paper in (("2016-2019", "23% (45 of 195)"), ("2020-2022", "14%"), ("2023-2025", "15% (81 of 551)")):
    k, n = conn_by_p[p]
    N.append(row("4.3", f"Connected processes, {p.replace('-', '–')}", paper, f"{pct(k, n):.0f}% ({k} of {n})"))
N.append(row("4.3", "Contributions and claims about the field, and their studies", "5,549 in 2,583 studies", f"{len(rq3):,} in {len(rq3_records):,} studies"))
N.append(row("4.3", "… of which claims about the field", "367", f"{len(claims):,}"))
N.append(row("4.3", "Contributions involving AI, ML, or LLMs", "3,047 (55%)", f"{ai_all:,} ({pct(ai_all, len(rq3)):.0f}%)"))
for key, paper in (("<=2015", "20%"), ("2016-2019", "33%"), ("2020-2022", "43%"), ("2023", "55%"), ("2024", "63%"), ("2025", "70%")):
    k, n = ai_by[key]
    N.append(row("Abstract, 4.3", f"AI share, {key.replace('<=', 'up to ').replace('-', '–')}", paper, f"{pct(k, n):.0f}%"))
N.append(row("4.3", "Studies whose contributions are evaluated beyond technical performance", "5.5% of 2,583", f"{pct(len(beyond_records), len(rq3_records))}% ({len(beyond_records)} of {len(rq3_records):,})"))
N.append(row("Abstract, 5.5", "Studies whose definitions promise action or decision", "341", f"{len(A)}"))
N.append(row("Abstract, 5.5", "… of which evaluate beyond technical performance", "17", f"{len(A_beyond)}"))
N.append(row("5.5", "… of which also name a decision in their own process", "11", f"{len(trip)}"))
N.append(row("Abstract, 5.5", "… of which report an outcome of use and an operational or organisational evaluation", "3", f"{len(top)}", f"{len(top)} (records {', '.join(x.split('_')[0] for x in top)})"))


def same(paper, value):
    # A row matches when every number stated for the paper appears in the reproduced value (rounded as in the paper).
    import re
    nums = re.findall(r"\d[\d,]*\.?\d*", paper)
    got = value.replace(",", "")
    return all(x.replace(",", "") in got for x in nums) if nums else True


for r in N:
    r["match"] = same(r["paper"], r["reproduced"])
    if r["paper"] == "fewer than a quarter":
        r["match"] = float(r["reproduced"].rstrip("%")) < 25
out = {"generated_by": "analysis/reproduce_from_data.py", "inputs": sorted(p.name for p in DATA.glob("*.csv")), "numbers": N,
       "all_match": all(r["match"] for r in N)}
(ROOT / "analysis" / "reproduced_numbers.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
w = max(len(r["label"]) for r in N)
for r in N:
    print(f"{'OK ' if r['match'] else '?? '} {r['section']:14s} {r['label']:{w}s}  paper {r['paper']:24s} data {r['reproduced']}")
print("all numbers match" if out["all_match"] else "check the rows marked ??")
