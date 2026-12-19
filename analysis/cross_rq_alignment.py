#!/usr/bin/env python3
"""Paper numbers for RQ1, RQ2 and the cross-RQ alignment (Sections 4 and 5), full run full_v4_1.

Reads the Phase-4 workbooks of the run (read-only exports in the Schreibpaket), writes cross_rq_numbers.json.
Usage: python -I cross_rq_alignment.py <folder with the six workbooks> <out.json>

Inputs (file name in the run -> name expected here):
  14_phase4_rq1_concept/rq1_intelligence_meaning_typology.xlsx      -> rq1_typology.xlsx
  15_phase4_rq2_production/rq2_creation_sharing_usage_feedback_matrix.xlsx -> rq2_csu.xlsx
  16_phase4_rq3_evolution/rq3_evaluation_maturity_matrix.xlsx       -> rq3_eval.xlsx
  16_phase4_rq3_evolution/rq3_temporal_evolution_matrix.xlsx        -> rq3_temporal.xlsx
  17_phase4_integrated/ctipedia_relational_intelligence_evidence_matrix.xlsx -> relational.xlsx
  17_phase4_integrated/ctipedia_rq1_rq2_rq3_integration_matrix.xlsx -> integration.xlsx
  optional: 14_phase4_rq1_concept/rq1_definition_instance_corpus.jsonl -> rq1_definitions.jsonl
            17_phase4_integrated/ctipedia_integrated_record_artifacts.jsonl -> integrated_records.jsonl
            (publication year per record: definitions first, as for Table 7 in round 17, then all studies of the
            synthesis; without them the year comes from the RQ3 tables and studies without RQ3 rows count as unknown)
Units: definitions (RQ1), own process instances or records (RQ2), RQ3 instances, records (alignment).
"Stated" = support_status definition_stated. Evaluation depth per record = highest depth over its RQ3 instances;
records without an RQ3 evaluation row count as none. Descriptive only; no weighting, no causal reading.

Round 23 of the paper: Table 7 rules as in round 17 (year from the definition corpus; AI split over studies with at
least one evaluated contribution; Activity also in the AI split); share of connected paths within the processes that
contain creation, sharing and use, overall and by period; IDs of the 11 studies and their overlap with the 3.
Not yet run on the run folder: compare the output with Table 7 before replacing cross_rq_numbers.json.
Not produced here: the "Connected" columns of Table 3 (RQ2 meta-model, 15_phase4_rq2_production), Table 4
(evaluation by period) and the evaluation column of Table 6 (contribution depths), computed from the run folder in
rounds 15 and 16.
"""
import hashlib
import json
import math
import sys
from collections import Counter, defaultdict
from pathlib import Path

from openpyxl import load_workbook

DIR, OUT = Path(sys.argv[1]), Path(sys.argv[2])
FILES = ["rq1_typology.xlsx", "rq2_csu.xlsx", "rq3_eval.xlsx", "rq3_temporal.xlsx", "relational.xlsx", "integration.xlsx"]


def rows(name):
    wb = load_workbook(DIR / name, read_only=True)
    it = wb.worksheets[0].iter_rows(values_only=True)
    h = next(it)
    out = [dict(zip(h, r)) for r in it]
    wb.close()
    return out


def split(v):
    return [x.strip() for x in str(v or "").split(";") if x.strip()]


def T(v):
    return str(v) == "True"


def wilson(k, n, z=1.959963984540054):
    if not n:
        return None
    p = k / n
    d = 1 + z * z / n
    c = p + z * z / (2 * n)
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return [round((c - h) / d, 4), round((c + h) / d, 4)]


def share(k, n):
    return {"k": k, "n": n, "pct": round(100 * k / n, 1) if n else None, "wilson95": wilson(k, n)}


res = {"inputs_sha256": {f: hashlib.sha256((DIR / f).read_bytes()).hexdigest() for f in FILES}}
typ, csu, ev = rows("rq1_typology.xlsx"), rows("rq2_csu.xlsx"), rows("rq3_eval.xlsx")
tem, rel = rows("rq3_temporal.xlsx"), {r["record_id"]: r for r in rows("relational.xlsx")}
integ = {r["record_id"]: r for r in rows("integration.xlsx")}

# ---------------- RQ1: meaning of intelligence per definition (stated in the definition)
defs = defaultdict(lambda: defaultdict(set))
def_rec = {}
for r in typ:
    defs[r["definition_instance_id"]][(r["dimension"], r["support_status"])].add(r["value"])
    def_rec[r["definition_instance_id"]] = r["record_id"]
N = len(defs)
AGENCY = ["human_analytic_judgment", "automated_inference", "human_ai_hybrid", "organizational_capability", "other"]


def has(d, dim, vals, statuses=("definition_stated",)):
    return any(v in vals for s in statuses for v in defs[d].get((dim, s), set()))


rq1 = {"definitions": N, "records": len(set(def_rec.values())), "stated": {}}
for label, dim, vals in [
    ("epistemic_information", "epistemic_status", ["information"]), ("epistemic_knowledge", "epistemic_status", ["knowledge"]),
    ("epistemic_contextualized", "epistemic_status", ["contextualized_information"]),
    ("epistemic_assessed", "epistemic_status", ["assessed_intelligence"]),
    ("epistemic_data_or_representation", "epistemic_status", ["raw_data", "representation"]),
    ("locus_process_collection_analysis", "locus", ["process", "collection", "analysis"]), ("locus_product", "locus", ["product"]),
    ("locus_consumer_context", "locus", ["consumer_context_relation"]),
    ("orientation_action_or_decision", "orientation", ["action", "decision"]), ("orientation_action", "orientation", ["action"]),
    ("orientation_decision", "orientation", ["decision"]), ("orientation_detection", "orientation", ["detection"]),
    ("orientation_anticipation", "orientation", ["anticipation"]), ("orientation_learning", "orientation", ["learning"]),
    ("condition_transformation_analysis", "necessary_conditions", ["transformation_analysis"]),
    ("condition_validation", "necessary_conditions", ["validation"]), ("condition_actionability", "necessary_conditions", ["actionability"]),
    ("condition_context", "necessary_conditions", ["context"]), ("condition_relevance_consumer_fit", "necessary_conditions", ["relevance", "consumer_fit"]),
    ("condition_timeliness", "necessary_conditions", ["timeliness"]), ("condition_human_judgment", "necessary_conditions", ["human_judgment"]),
    ("agency_any", "agency", AGENCY)]:
    rq1["stated"][label] = share(sum(1 for d in defs if has(d, dim, vals)), N)
rq1["stated"]["boundary_claim_any"] = share(sum(1 for d in defs if any(dim == "boundary_claim" and s == "definition_stated" for dim, s in defs[d])), N)
rq1["no_necessary_condition"] = share(sum(1 for d in defs if defs[d].get(("necessary_conditions", "absent"))), N)
rq1["locus_product_only_derived"] = share(sum(1 for d in defs if "product" in defs[d].get(("locus", "analytically_derived"), set())), N)
rq1["agency_context_stated"] = {v: sum(1 for d in defs if v in defs[d].get(("agency", "context_stated"), set())) for v in AGENCY}
res["rq1"] = rq1

# ---------------- RQ2: own process instances
n = len(csu)
dom = lambda r: set(split(r["domains_present"]))
rq2 = {"own_instances": n, "own_records": len({r["record_id"] for r in csu})}
rq2["domains_instances"] = {k: share(v, n) for k, v in Counter(x for r in csu for x in dom(r)).items()}
recdom = defaultdict(set)
for r in csu:
    recdom[r["record_id"]] |= dom(r)
rq2["domains_records"] = {k: share(v, len(recdom)) for k, v in Counter(x for s in recdom.values() for x in s).items()}
rq2["combinations"] = dict(Counter(";".join(sorted(x for x in dom(r) if x != "governance_barrier")) for r in csu).most_common())
for k in ("pathway_type", "intelligence_transformation_claim", "feedback_status", "process_instance_type", "process_scope"):
    rq2[k] = dict(Counter(str(r[k]) for r in csu).most_common())
pairs = {"creation_sharing": {"creation", "sharing"}, "sharing_usage": {"sharing", "usage"}, "creation_usage": {"creation", "usage"},
         "creation_sharing_usage": {"creation", "sharing", "usage"}}
rq2["co_present"] = {k: sum(1 for r in csu if v <= dom(r)) for k, v in pairs.items()}
rq2["co_present"]["usage_decision"] = sum(1 for r in csu if "usage" in dom(r) and split(r["decisions_actions"]))
rq2["co_present"]["decision_outcome"] = sum(1 for r in csu if split(r["decisions_actions"]) and split(r["outcomes"]))
rq2["co_present"]["outcome_feedback_any"] = sum(1 for r in csu if split(r["outcomes"]) and r["feedback_status"] != "absent")
integrated = sum(1 for r in csu if r["pathway_type"] in ("integrated_csu_verified", "learning_loop_verified"))
rq2["integrated_of_csu_present"] = share(integrated, rq2["co_present"]["creation_sharing_usage"])
for k in ("outcomes", "decisions_actions", "claimed_benefits", "usage_contexts", "sharing_mechanisms", "artifacts", "transformation_activities", "triggers"):
    rq2[k] = {"instances_nonempty": share(sum(1 for r in csu if split(r[k])), n),
              "top": dict(Counter(x for r in csu for x in split(r[k])).most_common(12))}
res["rq2"] = rq2

# ---------------- RQ3 evaluation depth per record
order = ["none", "other", "technical_model", "representation_artifact", "interoperability_sharing", "analyst_user",
         "operational_outcome", "organizational_value", "decision"]
rank = {v: i for i, v in enumerate(order)}
BEYOND = {"analyst_user", "operational_outcome", "organizational_value", "decision"}
OPER = {"operational_outcome", "organizational_value", "decision"}
rec_eval = defaultdict(lambda: "none")
rec_ai = defaultdict(bool)
ev_recs = set()
rec_ai_any = defaultdict(bool)  # AI flag over all RQ3 rows of a record (only reported for comparison with Table 7)
for r in ev:
    rid = r["record_id"]
    rec_ai_any[rid] |= T(r["ai_ml_llm_present"])
    depths = split(r["evaluation_depth"])
    for v in depths:
        if rank.get(v, 0) > rank[rec_eval[rid]]:
            rec_eval[rid] = v
    if any(v != "none" for v in depths):  # Table 7 (round 17): studies with at least one evaluated contribution
        ev_recs.add(rid)
        rec_ai[rid] |= T(r["ai_ml_llm_present"])
res["rq3_record_max_depth"] = dict(Counter(rec_eval[r] for r in integ).most_common())

# ---------------- cross-RQ alignment (records)
rec_flags = defaultdict(lambda: defaultdict(bool))
for r in csu:
    f = rec_flags[r["record_id"]]
    f["use"] |= "usage" in dom(r)
    f["decision"] |= bool(split(r["decisions_actions"]))
    f["outcome"] |= bool(split(r["outcomes"]))
    f["benefit"] |= bool(split(r["claimed_benefits"]))
own = set(rec_flags)
orient = {def_rec[d] for d in defs if has(d, "orientation", ["action", "decision"])}
A = sorted(r for r in orient if r in integ)
al = {"records_with_definition": len({r for r in def_rec.values() if r in integ}), "definition_action_or_decision": len(A)}
al["A_definition_process"] = {
    "own_process": share(sum(1 for r in A if r in own), len(A)),
    "own_process_reaches_use": share(sum(1 for r in A if rec_flags[r]["use"]), len(A)),
    "own_process_names_decision_or_action": share(sum(1 for r in A if rec_flags[r]["decision"]), len(A)),
    "own_process_reports_outcome": share(sum(1 for r in A if rec_flags[r]["outcome"]), len(A)),
    "outcome_linked_profile": share(sum(1 for r in A if "outcome_linked" in str(rel[r]["profile_labels"])), len(A)),
    "evaluation_beyond_technical": share(sum(1 for r in A if rec_eval[r] in BEYOND), len(A)),
    "operational_outcome_evaluation": share(sum(1 for r in A if T(rel[r]["operational_outcome_evaluation_evidence"])), len(A)),
}
B = sorted(r for r in own if rec_flags[r]["benefit"])
al["B_process_evaluation"] = {
    "own_process_records": len(own), "claiming_benefit": share(len(B), len(own)),
    "max_depth": dict(Counter(rec_eval[r] for r in B).most_common()),
    "evaluation_beyond_technical": share(sum(1 for r in B if rec_eval[r] in BEYOND), len(B)),
    "operational_organisational_decision": share(sum(1 for r in B if rec_eval[r] in OPER), len(B)),
    "own_process_reports_outcome": share(sum(1 for r in B if rec_flags[r]["outcome"]), len(B)),
}
def year_of(v):
    try:
        return int(str(v)[:4])
    except (TypeError, ValueError):
        return None


def sha_file(p):
    h = hashlib.sha256()
    with open(p, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


year = {}
year_source = Counter()
for opt in ("rq1_definitions.jsonl", "integrated_records.jsonl"):
    if (DIR / opt).exists():
        res["inputs_sha256"][opt] = sha_file(DIR / opt)
        with open(DIR / opt, encoding="utf-8") as fh:
            for line in fh:
                if not line.strip():
                    continue
                o = json.loads(line)
                rid, y = o.get("record_id"), year_of(o.get("year"))
                if rid and y is not None and rid not in year:
                    year[rid] = y
                    year_source[opt] += 1
for r in tem + ev:
    y = year_of(r["year"])
    if y is not None and r["record_id"] not in year:
        year[r["record_id"]] = y
        year_source["rq3_tables"] += 1
res["year_sources_records"] = dict(year_source)


def period(y):
    if y is None:
        return "unknown"
    return "<=2015" if y <= 2015 else "2016-2019" if y <= 2019 else "2020-2022" if y <= 2022 else "2023-2025"


by_p = defaultdict(list)
for d, rid in def_rec.items():
    by_p[period(year.get(rid))].append(d)
C = {}
for p, ds in sorted(by_p.items()):
    C[p] = {"definitions": len(ds)}
    for label, dim, vals in [("information", "epistemic_status", ["information"]), ("knowledge", "epistemic_status", ["knowledge"]),
                             ("process_locus", "locus", ["process", "collection", "analysis"]),
                             ("action_or_decision", "orientation", ["action", "decision"]), ("agency_stated", "agency", AGENCY)]:
        C[p][label] = share(sum(1 for d in ds if has(d, dim, vals)), len(ds))
    C[p]["automated_inference_in_context"] = share(sum(1 for d in ds if "automated_inference" in defs[d].get(("agency", "context_stated"), set())), len(ds))
for lab, ds in (("ai_records", [d for d, r in def_rec.items() if r in ev_recs and rec_ai[r]]),
                ("non_ai_records", [d for d, r in def_rec.items() if r in ev_recs and not rec_ai[r]])):
    C[lab] = {"definitions": len(ds)}
    for label, dim, vals in [("information", "epistemic_status", ["information"]), ("knowledge", "epistemic_status", ["knowledge"]),
                             ("process_locus", "locus", ["process", "collection", "analysis"]),
                             ("action_or_decision", "orientation", ["action", "decision"]), ("agency_stated", "agency", AGENCY)]:
        C[lab][label] = share(sum(1 for d in ds if has(d, dim, vals)), len(ds))
C["note"] = ("Periods by publication year (definition corpus first). AI split: definitions from studies with at least one "
             "evaluated contribution (depth other than none); AI flag from those rows. Paper r17: 613 = 421 AI + 192 other.")
C["ai_split_flag_from_all_rows"] = {"ai": sum(1 for d, r in def_rec.items() if r in ev_recs and rec_ai_any[r]),
                                    "non_ai": sum(1 for d, r in def_rec.items() if r in ev_recs and not rec_ai_any[r])}
al["C_concept_technology"] = C
trip = [r for r in A if rec_flags[r]["decision"] and rec_eval[r] in BEYOND]
strict = [r for r in A if rec_flags[r]["outcome"] and rec_eval[r] in OPER]
al["D_intelligence_alignment"] = {"claim_process_evaluation_beyond_technical": share(len(trip), len(A)),
                                  "claim_outcome_operational_evaluation": share(len(strict), len(A)), "strict_records": strict}
funnel = {}
for k in ["representation_evidence", "transformation_evidence", "consumer_evidence", "situated_use_evidence", "requirement_evidence",
          "feedback_evidence", "outcome_evidence", "feedback_strict_evidence", "operational_outcome_evaluation_evidence", "learning_loop_evidence"]:
    funnel[k] = share(sum(1 for r in rel.values() if T(r[k])), len(rel))
funnel["outcome_linked_profile"] = share(sum(1 for r in rel.values() if "outcome_linked" in str(r["profile_labels"])), len(rel))
funnel["relationally_evidenced_profile"] = share(sum(1 for r in rel.values() if "relationally_evidenced" in str(r["profile_labels"])), len(rel))
al["relational_presence"] = funnel
# Round 23: the 11 studies (claim, decision in the own process, evaluation beyond technical) and the 3 within them;
# connected paths within the processes that contain creation, sharing and use, overall and by period
al["D_intelligence_alignment"]["trip_records"] = trip
al["D_intelligence_alignment"]["strict_in_trip"] = sorted(set(strict) & set(trip))
conn = {"integrated_csu_verified", "learning_loop_verified"}
csu3 = [r for r in csu if {"creation", "sharing", "usage"} <= dom(r)]
rq2["connected_all_processes"] = sum(1 for r in csu if r["pathway_type"] in conn)
rq2["connected_within_csu3"] = share(sum(1 for r in csu3 if r["pathway_type"] in conn), len(csu3))
byp = defaultdict(list)
for r in csu3:
    byp[period(year.get(r["record_id"]))].append(r)
rq2["connected_by_period"] = {p: share(sum(1 for r in g if r["pathway_type"] in conn), len(g)) for p, g in sorted(byp.items())}
res["alignment"] = al
OUT.write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
print(json.dumps({k: res["alignment"][k] for k in ("A_definition_process", "D_intelligence_alignment")}, indent=1)[:3000])
