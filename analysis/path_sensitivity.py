#!/usr/bin/env python3
"""How many own processes connect creation, sharing, and use if similar names count as the same item? (Section 4.2)

Usage:  python analysis/path_sensitivity.py            (from the repository root; standard library only)
Output: a table on the console and analysis/path_sensitivity.json

The run counts a path from creation through sharing to use only if the same item keeps exactly the same name in every
relation it passes through (pathway_type in data/rq2_processes.csv). This script rebuilds the path from
data/rq2_relations.csv and repeats it with a lenient reading of names: two names denote the same item if, without
articles and function words, the words of one are contained in the other ("STIX report" and "report"). The lenient
reading over-joins; it is an upper estimate, not a correction.
"""
import csv
import json
import re
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
csv.field_size_limit(10**9)
FLOW = {"produces": "f", "transforms": "f", "consumes": "r", "uses": "r", "shares": "f", "disseminates": "f",
        "exchanges": "b", "directs": "f", "triggers": "f", "supports_decision": "f", "causes_action": "f",
        "produces_outcome": "f", "feeds_back_to": "f", "updates": "f", "revokes": "f", "rescores": "f"}
CREATE = {"transforms", "produces"}
SHARE = {"shares", "disseminates", "exchanges"}
USE = {"uses", "supports_decision", "causes_action", "produces_outcome", "consumes"}
STOP = {"the", "a", "an", "of", "and", "or", "in", "for", "to", "from", "with", "new", "shared", "their", "its"}


def rows(name):
    with open(ROOT / "data" / name, encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def exact(v):
    return str(v or "").strip().casefold()


def words(s):
    return frozenset(t[:-1] if t.endswith("s") and len(t) > 3 else t for t in re.findall(r"[a-z0-9&/+-]+", s) if t not in STOP)


def same_item(names, lenient):
    """Map every name to a representative; names that denote the same item share one."""
    names = sorted(set(names))
    parent = {n: n for n in names}

    def find(x):
        while parent[x] != x:
            x = parent[x]
        return x
    if lenient:
        w = {n: words(n) for n in names}
        for i, a in enumerate(names):
            for b in names[i + 1:]:
                if w[a] and w[b] and (w[a] <= w[b] or w[b] <= w[a]):
                    parent[find(a)] = find(b)
    return {n: find(n) for n in names}


def connected(rel, lenient):
    item = same_item([exact(r[k]) for r in rel for k in ("source", "target")], lenient)

    def I(v):
        return item[exact(v)]
    create = [r for r in rel if r["relation"] in CREATE]
    share = [r for r in rel if r["relation"] in SHARE]
    use = [r for r in rel if r["relation"] in USE]
    if not (create and share and use):
        return False
    graph = defaultdict(set)
    for r in rel:
        flow, a, b = FLOW.get(r["relation"]), I(r["source"]), I(r["target"])
        if flow in ("f", "b"):
            graph[a].add(b)
        if flow in ("r", "b"):
            graph[b].add(a)

    def reach(start):
        seen, todo = {start}, [start]
        while todo:
            for n in graph.get(todo.pop(), ()):
                if n not in seen:
                    seen.add(n)
                    todo.append(n)
        return seen
    used = [{I(u["source"]), I(u["target"])} for u in use]
    artefacts = {I(r["target"]) for r in create} | {I(r[k]) for r in rel for k in ("source", "target") if r[k + "_type"] == "artifact"}
    for c in create:
        from_creation = reach(I(c["target"]))
        for s in share:
            if not ({I(s["source"]), I(s["target"])} & from_creation):
                continue
            start = {I(s["target"])} | ({I(s["source"])} & artefacts)
            from_sharing = set().union(*(reach(n) for n in start))
            if any(u & from_sharing for u in used):
                return True
    return False


rel = defaultdict(list)
for r in rows("rq2_relations.csv"):
    if r["source"] and r["target"]:
        rel[r["process_instance_id"]].append(r)
csu = [r for r in rows("rq2_processes.csv")
       if {"creation", "sharing", "usage"} <= {x.strip() for x in r["domains_present"].split(";")}]
coded = {r["process_instance_id"] for r in csu if r["pathway_type"] in ("integrated_csu_verified", "learning_loop_verified")}
out = {"generated_by": "analysis/path_sensitivity.py", "processes_with_all_three_steps": len(csu), "coded_by_the_run": len(coded)}
for name, lenient in (("exact_names", False), ("similar_names", True)):
    k = {r["process_instance_id"] for r in csu if connected(rel[r["process_instance_id"]], lenient)}
    out[name] = {"k": len(k), "pct": round(100 * len(k) / len(csu), 1), "same_as_run": len(k & coded)}
(ROOT / "analysis" / "path_sensitivity.json").write_text(json.dumps(out, indent=1) + "\n", encoding="utf-8")
print(json.dumps(out, indent=1))
