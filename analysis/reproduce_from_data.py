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
  data/rq2_relations.csv               <- rq2_process_relations.xlsx (Table 2)
  data/rq1_definitions.csv             <- rq1_definition_origins.xlsx (cited or own definition)
  data/studies.csv                     <- publication year per study
"Stated" means support_status = definition_stated. The evaluation depth of a study is the highest depth over its
contributions. Descriptive counts only; no weighting.

Table 2 (round 31 of the article) counts every step by one rule. "Stated": the study relates the two elements in one
relation. "Followed": the same item can also be traced by its exact name from the previous step. "Returns": a relation
that leads from an outcome back to an earlier step; the wider reading adds processes whose feedback names incident
outcomes or response effectiveness as its source. Table 3 counts studies in every column. Numbers that need columns
outside data/ (venue class, study type, all 2,794 studies) are in analysis/run_aggregates.json; the paths under
similar names in analysis/path_sensitivity.py.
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
relations = rows("rq2_relations.csv")
origins = rows("rq1_definitions.csv")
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

# RQ2: the steps of Table 2, one relation per step (stated) and the same name across steps (followed)
AGENT = {"actor", "activity", "system"}


def name(v):
    return " ".join(str(v or "").split()).casefold()


proc = {r["process_instance_id"]: r for r in csu}
rel_by = defaultdict(list)
for r in relations:
    if r["source"] and r["target"] and r["evidence_atom_ids"]:
        rel_by[r["process_instance_id"]].append(r)
stated_step, followed_step = defaultdict(set), defaultdict(set)
for pid, rs in rel_by.items():
    d = dom(proc[pid])

    def pick(kinds, src=None, tgt=None):
        return [r for r in rs if r["relation"] in kinds and (src is None or r["source_type"] in src) and (tgt is None or r["target_type"] in tgt)]
    require = pick({"directs", "triggers", "governs", "constrains"}, {"requirement"})
    create = pick({"produces", "transforms"}, AGENT, {"artifact"})
    share = pick({"shares", "disseminates", "exchanges"})
    use = pick({"uses", "consumes"}, AGENT, {"artifact"})
    decide = pick({"supports_decision", "causes_action"}, {"artifact", "activity"}, {"outcome"})
    result = pick({"produces_outcome"}, {"artifact", "activity"}, {"outcome"})
    back = pick({"feeds_back_to", "updates", "validates", "revokes", "rescores"}, {"outcome"})
    if "creation" in d and require:
        stated_step["requirement"].add(pid)
        if any(r["target_type"] in AGENT and name(r["target"]) == name(c["source"]) for r in require for c in create):
            followed_step["requirement"].add(pid)
    if "creation" in d and create:
        stated_step["creation"].add(pid)
    if "sharing" in d and share:
        stated_step["sharing"].add(pid)
        for s in share:
            ways = [(s["source"], s["source_type"], s["target"], s["target_type"])]
            if s["relation"] == "exchanges":
                ways.append((s["target"], s["target_type"], s["source"], s["source_type"]))
            for a, a_type, b, b_type in ways:
                if a_type == "artifact" and b_type in AGENT:  # the artefact goes to a recipient
                    followed_step["sharing"].add(pid)
                    if "usage" in d and any(name(u["target"]) == name(a) and name(u["source"]) == name(b) for u in use):
                        followed_step["use"].add(pid)
                elif a_type in AGENT and b_type == "artifact":  # a sender shares the artefact
                    followed_step["sharing"].add(pid)
                elif a_type in AGENT and b_type in AGENT and name(a) != name(b):  # sender and recipient, artefact by name
                    held = {name(r["target"]) for r in create + use if name(r["source"]) == name(a)}
                    if len(held & {name(u["target"]) for u in use if name(u["source"]) == name(b)}) == 1:
                        followed_step["sharing"].add(pid)
                        if "usage" in d:
                            followed_step["use"].add(pid)
    if "usage" in d and decide:
        stated_step["decision"].add(pid)
    if "usage" in d and result:
        stated_step["outcome"].add(pid)
        if any(name(o["source"]) == name(x["target"]) for o in result for x in decide):
            followed_step["outcome"].add(pid)
    if back:
        stated_step["return"].add(pid)
        if any(name(b["source"]) == name(o["target"]) for b in back for o in result):
            followed_step["return"].add(pid)
returns_wide = stated_step["return"] | {r["process_instance_id"] for r in csu if {"incident_outcomes", "response_effectiveness"} & set(split(r["feedback_sources"]))}
decision_to_return = followed_step["outcome"] & followed_step["return"]


def studies_of(pids):
    return {proc[p]["record_id"] for p in pids}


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


# Claimed benefit and evaluation in the same study (Section 5.3), and the baseline of Section 5.2
benefit = {r["record_id"] for r in csu if split(r["claimed_benefits"])}
benefit_beyond = [r for r in benefit if rec_eval[r] in BEYOND]
no_def = integ - def_records
no_def_outcome = [r for r in no_def if flags[r]["outcome"]]
no_def_beyond = [r for r in no_def if rec_eval[r] in BEYOND]
A_outcome = [r for r in A if flags[r]["outcome"]]

# Table 3: every column in shares of studies
stated_by = defaultdict(set)
for r in typ:
    if r["support_status"] == "definition_stated":
        stated_by[(r["dimension"], r["value"])].add(r["record_id"])
depths = defaultdict(set)
for r in rq3:
    for v in split(r["evaluation_depth"]):
        depths[v].add(r["record_id"])


def d_share(dim, *vals):
    return pct(len(set().union(*(stated_by[(dim, v)] for v in vals))), len(def_records))


def e_share(*vals):
    return pct(len(set().union(*(depths[v] for v in vals))), len(rq3_records))


def s_share(col):
    return pct(sum(T(r[col]) for r in rel.values()), len(rel))


evaluated = set().union(*(v for k, v in depths.items() if k not in ("none", "other")))
low = [r for r in evaluated if rec_eval[r] not in BEYOND]

# Section 5.4: purpose of cited and own definitions
orient_set = set(orient_defs)
purpose = defaultdict(lambda: [0, 0])
for r in origins:
    k = ("own" if r["definition_provenance"] == "current_paper_statement" else "cited", period(year.get(r["record_id"])))
    purpose[k][1] += 1
    purpose[k][0] += r["definition_instance_id"] in orient_set


def row(section, label, paper, value, show=None):
    return {"section": section, "label": label, "paper": paper, "reproduced": show if show is not None else value}


def step(k):
    return f"{len(stated_step[k]):,} in {len(studies_of(stated_step[k])):,} studies", f"{len(followed_step[k]):,}"


N = []
N.append(row("3.3, 5", "Studies in the cross-question synthesis", "2,780", f"{len(integ):,}"))
N.append(row("4.1", "Definitions of CTI, and the studies that give them", "877 in 646 studies", f"{n_def:,} in {len(def_records):,} studies"))
N.append(row("Abstract, 4.1", "Share of studies that define CTI (base: 2,780 studies)", "about a quarter (23%)", f"{pct(len(def_records & integ), len(integ))}%"))
N.append(row("Highlights, 4.1", "Definitions that orient intelligence to action or decision", "45%", f"{pct(len(orient_defs), n_def)}%"))
N.append(row("4.2", "Own processes, and the studies that describe them", "3,566 in 2,545 studies", f"{len(csu):,} in {len({r['record_id'] for r in csu}):,} studies"))
N.append(row("4.2", "Processes that contain creation, sharing, and use", "1,067", f"{len(csu3):,}"))
N.append(row("4.2", "… of which form a path that can be followed (with a loop back)", "173 (22)", f"{len(chain) + len(loop)} ({len(loop)})"))
for k, label, st, fo in (("requirement", "Requirement directs creation", "249 in 228 studies", "127"),
                         ("creation", "Creation yields an artefact", "3,011 in 2,362 studies", None),
                         ("sharing", "CTI is shared", "1,225 in 991 studies", "82"),
                         ("use", "Recipient uses what was shared", None, "75"),
                         ("decision", "Use leads to a decision or action", "1,064 in 951 studies", None),
                         ("outcome", "Decision or action has an outcome", "146 in 131 studies", "6"),
                         ("return", "Result returns to an earlier step", "54 in 54 studies", "1")):
    a, b = step(k)
    if st:
        N.append(row("Table 2", f"{label}: stated", st, a))
    if fo:
        N.append(row("Table 2", f"{label}: followed by name", fo, b))
N.append(row("Highlights", "Processes in which a result returns to an earlier step, stated and widest reading", "under 3%",
             f"{pct(len(stated_step['return']), len(csu))}% and {pct(len(returns_wide), len(csu))}%"))
N.append(row("4.2, 5.3", "… in the widest reading, and the share of studies", "91 (3.3%)", f"{len(returns_wide)} ({pct(len(studies_of(returns_wide)), len(integ))}%)"))
N.append(row("4.2, 5.3", "Outcomes that can be followed from the decision back into production", "none", str(len(decision_to_return))))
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
N.append(row("Table 3", "Define CTI by: data or representation", "2.6%", f"{d_share('epistemic_status', 'raw_data', 'representation')}%"))
N.append(row("Table 3", "… information or knowledge", "71%", f"{d_share('epistemic_status', 'information', 'knowledge'):.0f}%"))
N.append(row("Table 3", "… analysis required; validation required", "31%; 26%", f"{d_share('necessary_conditions', 'transformation_analysis'):.0f}%; {d_share('necessary_conditions', 'validation'):.0f}%"))
N.append(row("Table 3", "… action or decision; relation to a consumer", "53%; 4.0%", f"{d_share('orientation', 'action', 'decision'):.0f}%; {d_share('locus', 'consumer_context_relation')}%"))
N.append(row("Table 3", "… learning", "0.3%", f"{d_share('orientation', 'learning')}%"))
N.append(row("Table 3", "Describe: representation; transformation", "91%; 90%", f"{s_share('representation_evidence'):.0f}%; {s_share('transformation_evidence'):.0f}%"))
N.append(row("Table 3", "… consumer; use situation; consumer requirement", "76%; 74%; 27%", f"{s_share('consumer_evidence'):.0f}%; {s_share('situated_use_evidence'):.0f}%; {100 * sum(T(r['requirement_evidence']) for r in rel.values()) / len(rel):.0f}%"))
N.append(row("Table 3", "… outcome of use; result returned to an earlier step", "8.7%; 1.9–3.3%", f"{s_share('outcome_evidence')}%; {pct(len(studies_of(stated_step['return'])), len(integ))}–{pct(len(studies_of(returns_wide)), len(integ))}%"))
N.append(row("Table 3", "Evaluate: representation or interoperability; technical performance", "28%; 41%", f"{e_share('representation_artifact', 'interoperability_sharing'):.0f}%; {e_share('technical_model'):.0f}%"))
N.append(row("Table 3", "… effects on analysts or users; operational outcome, value, or decision", "3.3%; 2.3%", f"{e_share('analyst_user')}%; {e_share(*OPER)}%"))
N.append(row("5.1", "Studies that evaluate a contribution, and those that stay on the lower two rungs", "1,753 (92%)", f"{len(evaluated):,} ({pct(len(low), len(evaluated)):.0f}%)"))
N.append(row("5.2", "Studies whose definitions promise action or decision", "341", f"{len(A)}"))
N.append(row("5.2", "… of which report an outcome of use; evaluate beyond technical performance", "26 (7.6%); 17 (5.0%)", f"{len(A_outcome)} ({pct(len(A_outcome), len(A))}%); {len(A_beyond)} ({pct(len(A_beyond), len(A))}%)"))
N.append(row("5.2", "Studies that do not define CTI: report an outcome; evaluate beyond technical performance", "2,134: 7.7%; 4.8%", f"{len(no_def):,}: {pct(len(no_def_outcome), len(no_def))}%; {pct(len(no_def_beyond), len(no_def))}%"))
N.append(row("Abstract, 5.3", "Studies that claim a benefit for their own process", "1,840", f"{len(benefit):,}"))
N.append(row("Abstract, 5.3", "… of which evaluate beyond technical performance", "88 (4.8%)", f"{len(benefit_beyond)} ({pct(len(benefit_beyond), len(benefit))}%)"))
benefit_oper = [r for r in benefit if rec_eval[r] in OPER]
N.append(row("5.3", "… of which evaluate an operational outcome, organisational value, or a decision", "23 (1.2%)", f"{len(benefit_oper)} ({pct(len(benefit_oper), len(benefit))}%)"))
for who, paper in (("cited", "57–58%"), ("own", "28–37%")):
    v = [round(100 * purpose[(who, p)][0] / purpose[(who, p)][1]) for p in ("2016-2019", "2020-2022", "2023-2025")]
    N.append(row("5.4", f"Action or decision in {'cited' if who == 'cited' else chr(34) + 'own' + chr(34)} definitions, range over the three periods".replace(chr(34), ""), paper, f"{min(v)}–{max(v)}%"))
N.append(row("5.5", "Studies that also name a decision in their own process and evaluate beyond technical performance", "11", f"{len(trip)}"))
N.append(row("5.5", "… of which report an outcome of use and an operational or organisational evaluation", "3", f"{len(top)}", f"{len(top)} (records {', '.join(x.split('_')[0] for x in top)})"))


def same(paper, value):
    # A row matches when every number stated for the paper appears in the reproduced value (rounded as in the paper).
    import re
    nums = re.findall(r"\d[\d,]*\.?\d*", paper)
    got = value.replace(",", "")
    return all(x.replace(",", "") in got for x in nums) if nums else True


for r in N:
    r["match"] = same(r["paper"], r["reproduced"])
    if r["paper"] == "under 3%":
        r["match"] = all(float(x.strip().rstrip("%")) < 3 for x in r["reproduced"].split("and"))
    if r["paper"] == "none":
        r["match"] = r["reproduced"] == "0"
out = {"generated_by": "analysis/reproduce_from_data.py", "inputs": sorted(p.name for p in DATA.glob("*.csv")), "numbers": N,
       "all_match": all(r["match"] for r in N)}
(ROOT / "analysis" / "reproduced_numbers.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
w = max(len(r["label"]) for r in N)
for r in N:
    print(f"{'OK ' if r['match'] else '?? '} {r['section']:14s} {r['label']:{w}s}  paper {r['paper']:24s} data {r['reproduced']}")
print("all numbers match" if out["all_match"] else "check the rows marked ??")
