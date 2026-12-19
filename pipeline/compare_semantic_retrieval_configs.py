#!/usr/bin/env python3
"""Compare semantic-retrieval configurations against the M2 open-coding quotes.

Why: Embedding model and reranker decide which chunks become evidence atoms and
therefore what the API model can see. The M2 open-coding pass (942 verbatim,
PDF-verified quotes from the 24 pilot papers) was produced without the retrieval
queries, so it is an independent reference for how much of the relevant text
survives retrieval. It is not a gold standard: it is one LLM-assisted pass and is
not exhaustive, so recall values are comparable between configurations, not
absolute.

What it does (no API calls):
1. runs the production scripts unchanged as subprocesses for every configuration
   (phase2_build_semantic_windows.py, then phase2_build_evidence_atoms.py with the
   runner's parameters);
2. rebuilds the Phase-2 gate packet and the Phase-3 RQ1/RQ2/RQ3 packets with the
   pipeline's own packet functions and the runner's caps;
3. locates every M2 quote in the chunks and reports, per configuration, how many
   quotes reach candidates, atoms, the Phase-2 packet and the Phase-3 packets.

Two subcommands:
  prepare-upload  (local, e.g. Windows) bundle pipeline code, config, M2 quotes and
                  the READY chunk file into one ZIP for Colab.
  run             (Colab with GPU) run all configurations and write the comparison.

Example (Colab):
  !unzip -o -q retrieval_comparison_upload.zip -d /content/rcmp
  !python /content/rcmp/compare_semantic_retrieval_configs.py run --root /content/rcmp
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import random
import re
import statistics
import subprocess
import sys
import time
import unicodedata
import zipfile
from argparse import Namespace
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent

EMBEDDING_MODEL = "BAAI/bge-m3"
# Configuration presets. A is the frozen runner configuration and the baseline.
PRESETS: dict[str, dict[str, Any]] = {
    "A_current": {
        "label": "bge-m3 + ms-marco-MiniLM-L-12-v2 (runner)",
        "backend": "hybrid_rerank",
        "embedding_model": EMBEDDING_MODEL,
        "reranker_model": "cross-encoder/ms-marco-MiniLM-L-12-v2",
    },
    "B_bge_reranker": {
        "label": "bge-m3 + bge-reranker-v2-m3",
        "backend": "hybrid_rerank",
        "embedding_model": EMBEDDING_MODEL,
        "reranker_model": "BAAI/bge-reranker-v2-m3",
        # sentence-transformers applies a sigmoid to single-logit cross-encoders unless the model
        # config says otherwise; v4's fixed "sigmoid" would then squash probabilities into
        # [0.5, 0.73]. "auto" keeps [0,1] outputs and applies sigmoid only to raw logits.
        "config_overrides": {"reranker_calibration": {"score_transform": "auto"}},
    },
    "C_no_reranker": {
        "label": "bge-m3 + TF-IDF, no reranker",
        "backend": "hybrid",
        "embedding_model": EMBEDDING_MODEL,
        "reranker_model": None,
    },
    "D_lexical_only": {
        "label": "TF-IDF only (floor)",
        "backend": "local_tfidf",
        "embedding_model": None,
        "reranker_model": None,
    },
}
DEFAULT_CONFIGS = ["A_current", "B_bge_reranker", "C_no_reranker", "D_lexical_only"]

# Runner parameters (RUN_CTIpedia_30_ONECLICK_EX569.ps1, steps 09, 11, 12, 17).
RUNNER_SEMANTIC = {"raw_top_k": 80, "rerank_top_k": 12, "max_candidates_per_record": 120,
                   "encode_batch_size": 16, "rerank_batch_size": 8}
RUNNER_ATOMS = ["--min-atom-chars", "140", "--max-atom-chars", "650",
                "--max-atoms-per-window", "4", "--max-atoms-per-record", "140"]
RUNNER_PHASE2_GATE = {"max_packet_chars": 75000, "max_atom_chars": 1000, "max_s0_atoms": 18,
                      "max_rq1_atoms": 22, "max_rq2_creation_atoms": 12, "max_rq2_sharing_atoms": 12,
                      "max_rq2_usage_atoms": 12, "max_rq2_feedback_atoms": 8, "max_rq3_atoms": 32,
                      "max_general_atoms": 10}
RUNNER_PHASE3_MAX_ATOMS = {"rq1": 100, "rq2": 130, "rq3": 130}
PHASE3_MAX_ATOM_CHARS = 1000

HEAD_TAIL = 40          # key characters used to detect quotes split across atoms/chunks
FUZZY_MIN = 90          # rapidfuzz partial_ratio for the fallback location
LEVELS = ["candidates", "atoms", "phase2_packet", "phase2_packet_by_score", "phase3_rq1", "phase3_rq2", "phase3_rq3", "phase3_any"]


# --------------------------------------------------------------------------- helpers

def text_key(text: str | None) -> str:
    """Letters and digits only: robust to hyphenation, ligatures, quotes and whitespace."""
    t = unicodedata.normalize("NFKC", text or "").casefold()
    return re.sub(r"[^0-9a-z]", "", t)


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    rows = []
    with path.open("r", encoding="utf-8-sig") as f:
        for line in f:
            if line.strip():
                rows.append(json.loads(line))
    return rows


def save_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def hf_revision(model: str | None) -> str | None:
    """Resolved Hugging Face commit of a model, for the reproducibility record."""
    if not model:
        return None
    try:
        from huggingface_hub import model_info
        return model_info(model).sha
    except Exception:
        return None


def jaccard(a: set, b: set) -> float | None:
    if not a and not b:
        return None
    return len(a & b) / len(a | b)


def mean_or_none(values: list[float | None]) -> float | None:
    vals = [v for v in values if v is not None]
    return round(statistics.mean(vals), 4) if vals else None


def paired_bootstrap(diffs: list[float], *, seed: int = 20261018, rounds: int = 4000) -> tuple[float, float, float] | None:
    """Mean per-paper difference with a percentile bootstrap 95% CI over papers."""
    if not diffs:
        return None
    rng = random.Random(seed)
    n = len(diffs)
    means = sorted(statistics.mean(rng.choice(diffs) for _ in range(n)) for _ in range(rounds))
    return statistics.mean(diffs), means[int(0.025 * rounds)], means[int(0.975 * rounds) - 1]


# --------------------------------------------------------------------------- quotes

def load_m2_quotes(path: Path) -> list[dict[str, Any]]:
    rows = list(csv.DictReader(path.open(encoding="utf-8-sig")))
    out = []
    for i, r in enumerate(rows, 1):
        quote = (r.get("exact_quote") or "").strip()
        key = text_key(quote)
        if not quote or len(key) < 15:
            continue
        out.append({
            "quote_no": i, "record_id": r["record_id"], "page": r.get("page"),
            "support_type": r.get("support_type") or "", "open_code": r.get("open_code") or "",
            "quote": quote, "key": key,
        })
    return out


def _explicit_definition_flag():
    """The codebook's explicit-definition rule (M3/N8), used only to label a quote subset."""
    try:
        from phase3_extract_rq1_definitions import _is_explicit_definition
        return _is_explicit_definition
    except Exception:
        return None


def merge_overlapping(a: str, b: str) -> str:
    """Join two consecutive chunk keys without doubling the overlap sentence."""
    for n in range(min(len(a), len(b)), 0, -1):
        if a.endswith(b[:n]):
            return a + b[n:]
    return a + b


def pair_keys(chunk_keys: list[str]) -> list[str]:
    return [merge_overlapping(chunk_keys[i], chunk_keys[i + 1]) for i in range(len(chunk_keys) - 1)]


def locate_quote(q: dict[str, Any], chunks: list[dict[str, Any]], chunk_keys: list[str],
                 merged_pairs: list[str] | None = None) -> tuple[list[str], str]:
    """Return the chunk IDs that contain the quote and the location method."""
    key = q["key"]
    hits = [c["chunk_id"] for c, k in zip(chunks, chunk_keys) if key in k]
    if hits:
        return hits, "exact"
    merged_pairs = merged_pairs if merged_pairs is not None else pair_keys(chunk_keys)
    for i, joined in enumerate(merged_pairs):
        if key in joined:
            return [chunks[i]["chunk_id"], chunks[i + 1]["chunk_id"]], "split_across_chunks"
    try:
        from rapidfuzz import fuzz
    except Exception:
        return [], "not_located"
    best, best_i = 0.0, -1
    for i, k in enumerate(chunk_keys):
        score = fuzz.partial_ratio(key, k) if len(key) <= len(k) else fuzz.partial_ratio(k, key)
        if score > best:
            best, best_i = score, i
    if best >= FUZZY_MIN and best_i >= 0:
        return [chunks[best_i]["chunk_id"]], f"fuzzy_{int(best)}"
    return [], "not_located"


def atom_hit(q: dict[str, Any], atoms: list[dict[str, Any]]) -> str:
    """'full' if the quote is inside the atoms of one chunk, 'partial' if its head or tail is, else ''."""
    if not atoms:
        return ""
    key = q["key"]
    by_chunk: dict[str, list[str]] = {}
    for a in atoms:  # atoms are in document order; contiguous sentences concatenate cleanly
        by_chunk.setdefault(str(a.get("source_chunk_id") or a.get("source_window_id")), []).append(text_key(a.get("text")))
    joined = ["".join(v) for v in by_chunk.values()]
    if any(key in j for j in joined):
        return "full"
    if len(key) >= 2 * HEAD_TAIL:
        head, tail = key[:HEAD_TAIL], key[-HEAD_TAIL:]
        if any(head in j or tail in j for j in joined):
            return "partial"
    return ""


# --------------------------------------------------------------------------- packets

def phase2_packet_atoms(atoms: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Atoms visible in the Phase-2 gate packet, using the gate's own packet builder."""
    from phase2_fulltext_gate_v2_budgeted import build_evidence_packet
    if not atoms:
        return []
    packet, stats = build_evidence_packet({"record_id": "x"}, atoms, Namespace(**RUNNER_PHASE2_GATE))
    by_id = {a.get("atom_id"): a for a in atoms}
    ids = [aid for aid in stats.get("numbered_atom_ids") or [] if f"\n{aid} | " in packet]
    return [by_id[i] for i in dict.fromkeys(ids) if i in by_id]


def phase2_packet_atoms_by_score(atoms: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """What-if: the gate keeps the top-N atoms per group by semantic score (not the first N
    in document order). Simulates the proposed fix; packet presentation order is unchanged.
    Groups and caps are the gate's own PACKET_GROUPS."""
    from phase2_fulltext_gate_v2_budgeted import PACKET_GROUPS, atom_roles
    order = {id(a): i for i, a in enumerate(atoms)}
    chosen: dict[int, dict[str, Any]] = {}
    for _heading, roles, cap_key in PACKET_GROUPS:
        members = [a for a in atoms if atom_roles(a) & roles]
        members.sort(key=lambda a: (-max([float(x) for x in a.get("semantic_scores") or []] + [0.0]), order[id(a)]))
        for a in members[:RUNNER_PHASE2_GATE[cap_key]]:
            chosen[id(a)] = a
    return sorted(chosen.values(), key=lambda a: order[id(a)])


def phase3_packet_atoms(atoms: list[dict[str, Any]], track: str) -> list[dict[str, Any]]:
    from phase3_rq_common import format_atoms
    if not atoms:
        return []
    _, amap = format_atoms(atoms, track=track, max_atoms=RUNNER_PHASE3_MAX_ATOMS[track], max_atom_chars=PHASE3_MAX_ATOM_CHARS)
    by_id = {a.get("atom_id"): a for a in atoms}
    return [by_id[i] for i in amap if i in by_id]


# --------------------------------------------------------------------------- run configs

def run_cmd(cmd: list[str], cwd: Path, log: Path) -> None:
    log.parent.mkdir(parents=True, exist_ok=True)
    print("RUN:", " ".join(cmd), flush=True)
    t0 = time.time()
    with log.open("w", encoding="utf-8") as f:
        proc = subprocess.run(cmd, cwd=str(cwd), stdout=f, stderr=subprocess.STDOUT)
    if proc.returncode != 0:
        tail = log.read_text(encoding="utf-8", errors="ignore")[-3000:]
        raise RuntimeError(f"Command failed ({proc.returncode}), see {log}\n{tail}")
    print(f"     done in {time.time() - t0:.0f}s", flush=True)


def run_config(name: str, preset: dict[str, Any], *, pipe: Path, chunks: Path, cfg: Path, out: Path,
               job: dict[str, Any], skip_existing: bool) -> dict[str, Any]:
    sem_dir, atom_dir = out / name / "semantic", out / name / "atoms"
    sem_file, atom_file = sem_dir / "phase2_semantic_candidates.jsonl", atom_dir / "phase2_evidence_atoms.jsonl"
    t0 = time.time()
    if preset.get("config_overrides"):
        data = json.loads(cfg.read_text(encoding="utf-8"))
        for key, value in preset["config_overrides"].items():
            data["ranking"].setdefault(key, {}).update(value)
        cfg = out / name / "retrieval_config_override.json"
        cfg.parent.mkdir(parents=True, exist_ok=True)
        cfg.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    if not (skip_existing and sem_file.exists()):
        cmd = [sys.executable, str(pipe / "phase2_build_semantic_windows.py"),
               "--fulltext-chunks-jsonl", str(chunks), "--output-dir", str(sem_dir),
               "--retrieval-config", str(cfg), "--query-profile", "phase2", "--backend", preset["backend"],
               "--raw-top-k", str(job["raw_top_k"]), "--rerank-top-k", str(job["rerank_top_k"]),
               "--max-candidates-per-record", str(job["max_candidates_per_record"]),
               "--encode-batch-size", str(job["encode_batch_size"]), "--rerank-batch-size", str(job["rerank_batch_size"]),
               "--strict-dependencies"]
        if preset.get("embedding_model"):
            cmd += ["--embedding-model", preset["embedding_model"]]
        if preset.get("reranker_model"):
            cmd += ["--reranker-model", preset["reranker_model"]]
        run_cmd(cmd, pipe, out / name / "semantic.log")
    if not (skip_existing and atom_file.exists()):
        cmd = [sys.executable, str(pipe / "phase2_build_evidence_atoms.py"),
               "--candidate-windows-jsonl", str(sem_file), "--retrieval-config", str(cfg),
               "--output-dir", str(atom_dir), *RUNNER_ATOMS]
        run_cmd(cmd, pipe, out / name / "atoms.log")
    return {"semantic": sem_file, "atoms": atom_file, "seconds": round(time.time() - t0, 1),
            "retrieval_config": str(cfg), "retrieval_config_sha256": sha256_file(cfg)}


# --------------------------------------------------------------------------- analysis

def _rq1_slot_reach(atoms: list[dict[str, Any]]) -> float | None:
    """Last page reached by the gate's A1/RQ1 section (first N RQ1-role atoms), relative to the paper."""
    from phase2_fulltext_gate_v2_budgeted import atom_roles
    section = [a for a in atoms if "rq1_definition" in atom_roles(a)][:RUNNER_PHASE2_GATE["max_rq1_atoms"]]
    last = max([int(a.get("page") or 0) for a in atoms] + [0])
    pages = [int(a.get("page") or 0) for a in section]
    return round(max(pages) / last, 3) if pages and last else None


def reranker_query_types(windows: list[dict[str, Any]]) -> dict[str, int]:
    counts = {"question": 0, "statement": 0}
    for w in windows:
        if "semantic_top_k" not in (w.get("selection_reasons") or []):
            continue
        for fam, sb in (w.get("score_breakdown") or {}).items():
            rq = (sb or {}).get("rerank_query") or {}
            if rq.get("type") in counts and sb.get("rerank_probability") is not None:
                counts[rq["type"]] += 1
    return counts


def analyse(configs: list[str], outputs: dict[str, dict[str, Any]], chunk_records: list[dict[str, Any]],
            quotes: list[dict[str, Any]]) -> dict[str, Any]:
    is_explicit = _explicit_definition_flag()
    chunks_by_rid = {r["record_id"]: list(r.get("chunks") or []) for r in chunk_records}
    rids = [r["record_id"] for r in chunk_records]

    # 1) locate every quote once (configuration independent)
    keys_by_rid = {rid: [text_key(c.get("text")) for c in chunks_by_rid[rid]] for rid in rids}
    pairs_by_rid = {rid: pair_keys(keys_by_rid[rid]) for rid in rids}
    for q in quotes:
        if q["record_id"] in chunks_by_rid:
            rid = q["record_id"]
            q["chunk_ids"], q["located_by"] = locate_quote(q, chunks_by_rid[rid], keys_by_rid[rid], pairs_by_rid[rid])
        else:
            q["chunk_ids"], q["located_by"] = [], "record_not_in_chunks"
        q["explicit_definition_rule"] = bool(is_explicit and is_explicit(q["quote"]))

    # 2) per configuration: candidate and atom sets, packets
    data: dict[str, dict[str, Any]] = {}
    for name in configs:
        cand = {r["record_id"]: r for r in load_jsonl(outputs[name]["semantic"])}
        atoms = {r["record_id"]: r.get("atoms") or [] for r in load_jsonl(outputs[name]["atoms"])}
        per = {}
        for rid in rids:
            a = atoms.get(rid, [])
            p3 = {t: phase3_packet_atoms(a, t) for t in ("rq1", "rq2", "rq3")}
            per[rid] = {
                "windows": (cand.get(rid) or {}).get("windows") or [],
                "stats": (cand.get(rid) or {}).get("stats") or {},
                "atoms": a,
                "phase2_packet": phase2_packet_atoms(a),
                "phase2_packet_by_score": phase2_packet_atoms_by_score(a),
                **{f"phase3_{t}": v for t, v in p3.items()},
            }
        data[name] = per

    # 3) quote hits
    hit_rows = []
    for q in quotes:
        row = {k: q[k] for k in ("quote_no", "record_id", "page", "support_type", "open_code", "located_by", "explicit_definition_rule")}
        row["quote"] = q["quote"][:400]
        located = bool(q["chunk_ids"])
        for name in configs:
            per = data[name].get(q["record_id"])
            if not located or per is None:
                for lvl in LEVELS:
                    row[f"{name}:{lvl}"] = ""
                continue
            cand_ids = {w.get("source_chunk_id") for w in per["windows"]}
            row[f"{name}:candidates"] = "full" if any(c in cand_ids for c in q["chunk_ids"]) else ""
            for lvl in ("atoms", "phase2_packet", "phase2_packet_by_score", "phase3_rq1", "phase3_rq2", "phase3_rq3"):
                row[f"{name}:{lvl}"] = atom_hit(q, per[lvl])
            p3 = [row[f"{name}:phase3_{t}"] for t in ("rq1", "rq2", "rq3")]
            row[f"{name}:phase3_any"] = "full" if "full" in p3 else ("partial" if "partial" in p3 else "")
        hit_rows.append(row)

    located_rows = [r for r in hit_rows if r["located_by"] not in ("not_located", "record_not_in_chunks")]

    def recall(rows: list[dict[str, Any]], name: str, lvl: str, *, full_only: bool) -> float | None:
        if not rows:
            return None
        ok = sum(1 for r in rows if r[f"{name}:{lvl}"] == "full" or (not full_only and r[f"{name}:{lvl}"] == "partial"))
        return ok / len(rows)

    # 4) per record table
    record_rows = []
    for rid in rids:
        rq = [r for r in located_rows if r["record_id"] == rid]
        n_chunks = len(chunks_by_rid[rid])
        row = {"record_id": rid, "chunks": n_chunks,
               "m2_quotes": sum(1 for q in quotes if q["record_id"] == rid), "m2_located": len(rq)}
        for name in configs:
            per = data[name][rid]
            row[f"{name}:candidates_n"] = len(per["windows"])
            row[f"{name}:candidate_share"] = round(len(per["windows"]) / n_chunks, 3) if n_chunks else None
            row[f"{name}:atoms_n"] = len(per["atoms"])
            row[f"{name}:coverage_status"] = per["stats"].get("coverage_status")
            for lvl in LEVELS:
                v = recall(rq, name, lvl, full_only=False)
                row[f"{name}:recall_{lvl}"] = round(v, 3) if v is not None else None
        record_rows.append(row)

    # 5) summary per configuration
    summary_rows = []
    subsets = {
        "all": located_rows,
        "direct": [r for r in located_rows if r["support_type"] == "direct"],
        "cited": [r for r in located_rows if r["support_type"] == "cited"],
        "empirical": [r for r in located_rows if r["support_type"] == "empirical"],
        "explicit_definition_rule": [r for r in located_rows if r["explicit_definition_rule"]],
    }
    base = configs[0]
    for name in configs:
        per_all = data[name]
        qt = {"question": 0, "statement": 0}
        sat = 0
        raw_lo: list[float] = []
        raw_hi: list[float] = []
        transforms: set[str] = set()
        for rid in rids:
            c = reranker_query_types(per_all[rid]["windows"])
            qt["question"] += c["question"]
            qt["statement"] += c["statement"]
            sat += len(per_all[rid]["stats"].get("reranker_saturation_warning_families") or [])
            for cal in (per_all[rid]["stats"].get("reranker_calibration") or {}).values():
                if cal.get("count"):
                    raw_lo.append(float(cal["raw_min"])); raw_hi.append(float(cal["raw_max"]))
                    transforms.add(str(cal.get("transform")))
        s = {
            "config": name, "label": PRESETS[name]["label"], "seconds": outputs[name]["seconds"],
            "candidates_mean": mean_or_none([len(per_all[r]["windows"]) for r in rids]),
            "candidate_share_mean": mean_or_none([len(per_all[r]["windows"]) / max(1, len(chunks_by_rid[r])) for r in rids]),
            "atoms_mean": mean_or_none([len(per_all[r]["atoms"]) for r in rids]),
            "phase2_packet_atoms_mean": mean_or_none([len(per_all[r]["phase2_packet"]) for r in rids]),
            "records_retrieval_degraded": sum(1 for r in rids if per_all[r]["stats"].get("coverage_status") != "PASS"),
            "reranker_query_statement_share": round(qt["statement"] / max(1, qt["statement"] + qt["question"]), 3) if (qt["statement"] + qt["question"]) else None,
            "reranker_saturation_warnings": sat,
            # raw output range of the cross-encoder: within [0,1] means the library already applied
            # a sigmoid; together with a fixed "sigmoid" transform that is a double sigmoid
            "reranker_raw_min": round(min(raw_lo), 4) if raw_lo else None,
            "reranker_raw_max": round(max(raw_hi), 4) if raw_hi else None,
            "reranker_transform": ",".join(sorted(transforms)) or None,
            "retrieval_config_sha256": outputs[name]["retrieval_config_sha256"],
        }
        for sub, rows in subsets.items():
            for lvl in LEVELS:
                v = recall(rows, name, lvl, full_only=False)
                s[f"{sub}:{lvl}:micro"] = round(v, 3) if v is not None else None
            s[f"{sub}:n"] = len(rows)
        # macro recall over papers (each paper counts once)
        for lvl in ("atoms", "phase2_packet", "phase2_packet_by_score", "phase3_any"):
            per_paper = [recall([r for r in located_rows if r["record_id"] == rid], name, lvl, full_only=False) for rid in rids]
            s[f"all:{lvl}:macro"] = mean_or_none(per_paper)
        # lost at the Phase-2 gate: in atoms, missing from the Phase-2 packet
        in_atoms = [r for r in located_rows if r[f"{name}:atoms"]]
        s["quotes_in_atoms_but_not_phase2_packet"] = sum(1 for r in in_atoms if not r[f"{name}:phase2_packet"])
        s["quotes_in_atoms_but_not_phase2_packet_by_score"] = sum(1 for r in in_atoms if not r[f"{name}:phase2_packet_by_score"])
        # where the Phase-2 RQ1 slots come from: last page of a kept RQ1 atom relative to the paper
        s["phase2_rq1_slots_last_page_share_mean"] = mean_or_none([_rq1_slot_reach(per_all[r]["atoms"]) for r in rids])
        # overlap with the baseline
        if name != base:
            s["atom_jaccard_vs_baseline"] = mean_or_none([
                jaccard({text_key(a["text"]) for a in per_all[r]["atoms"]}, {text_key(a["text"]) for a in data[base][r]["atoms"]}) for r in rids])
            s["candidate_jaccard_vs_baseline"] = mean_or_none([
                jaccard({w.get("source_chunk_id") for w in per_all[r]["windows"]}, {w.get("source_chunk_id") for w in data[base][r]["windows"]}) for r in rids])
            for lvl in ("atoms", "phase3_any"):
                diffs = []
                for rid in rids:
                    rows = [r for r in located_rows if r["record_id"] == rid]
                    a, b = recall(rows, name, lvl, full_only=False), recall(rows, base, lvl, full_only=False)
                    if a is not None and b is not None:
                        diffs.append(a - b)
                bs = paired_bootstrap(diffs)
                if bs:
                    s[f"delta_vs_baseline:{lvl}:mean"] = round(bs[0], 4)
                    s[f"delta_vs_baseline:{lvl}:ci95"] = f"[{bs[1]:+.3f}, {bs[2]:+.3f}]"
        summary_rows.append(s)

    # 6) quotes whose atom-level status differs from the baseline
    diff_rows = []
    for name in configs[1:]:
        for r in located_rows:
            b, c = bool(r[f"{base}:atoms"]), bool(r[f"{name}:atoms"])
            if b != c:
                diff_rows.append({"config": name, "change": "gained" if c else "lost", "record_id": r["record_id"],
                                  "page": r["page"], "support_type": r["support_type"], "open_code": r["open_code"],
                                  "quote": r["quote"]})

    location = {}
    for r in hit_rows:
        k = r["located_by"].split("_")[0] if r["located_by"].startswith("fuzzy") else r["located_by"]
        location[k] = location.get(k, 0) + 1
    return {"summary": summary_rows, "records": record_rows, "hits": hit_rows, "diffs": diff_rows,
            "quote_location": location, "data": data}


# --------------------------------------------------------------------------- output

def write_workbook(path: Path, sheets: list[tuple[str, list[dict[str, Any]]]]) -> None:
    from openpyxl import Workbook
    from openpyxl.styles import Font
    wb = Workbook()
    wb.remove(wb.active)
    for title, rows in sheets:
        ws = wb.create_sheet(title[:31])
        if not rows:
            ws.append(["(no rows)"])
            continue
        cols = list(dict.fromkeys(k for r in rows for k in r))
        ws.append(cols)
        for c in ws[1]:
            c.font = Font(bold=True)
        for r in rows:
            ws.append([json.dumps(v, ensure_ascii=False) if isinstance(v, (list, dict)) else v for v in (r.get(k) for k in cols)])
        ws.freeze_panes = "B2"
    wb.save(path)


NOTES = [
    {"Hinweis": "Referenz: M2-Open-Coding (942 am PDF verifizierte Zitate, 24 Pilot-Papers). Unabhängig von den Retrieval-Queries, aber kein Goldstandard: ein LLM-gestützter Durchgang, nicht erschöpfend. Recall-Werte sind zwischen Konfigurationen vergleichbar, nicht absolut."},
    {"Hinweis": "Nenner: Zitate, die in den Chunks gefunden wurden (located_by != not_located). Nicht gefundene Zitate liegen z. B. im Literaturverzeichnis, in Abbildungen oder auf ausgeschlossenen Seiten."},
    {"Hinweis": "Treffer zählt 'full' (Zitat vollständig in Atomen eines Chunks) und 'partial' (Anfang oder Ende des Zitats, je 40 Buchstaben)."},
    {"Hinweis": "Ebenen: candidates = semantische Kandidaten; atoms = nach 140er-Kappung; phase2_packet = sichtbar im Phase-2-Gate (Runner-Caps); phase3_* = sichtbar im Phase-3-Paket (RQ1 100, RQ2/RQ3 130 Atome)."},
    {"Hinweis": "phase2_packet_by_score ist eine Simulation, keine Pipeline-Ebene: Das Gate behielte pro Gruppe die N Atome mit dem höchsten Score statt der ersten N in Dokumentreihenfolge. Zeigt, was diese Korrektur brächte."},
    {"Hinweis": "phase2_rq1_slots_last_page_share_mean: Seite des letzten Atoms im A1/RQ1-Abschnitt des Phase-2-Pakets geteilt durch die letzte Atom-Seite des Papers (1,0 = RQ1-Plätze reichen bis zum Ende)."},
    {"Hinweis": "micro = alle Zitate gepoolt (zwei Surveys mit je ~120 Zitaten dominieren); macro = Mittel über Papers. delta_vs_baseline = Mittel der Paper-Differenzen mit Bootstrap-95%-KI über Papers."},
    {"Hinweis": "reranker_raw_min/max: Rohwerte des Cross-Encoders. Liegen sie alle in [0,1], hat sentence-transformers schon eine Sigmoid angewandt; mit der festen 'sigmoid'-Transformation der Config v4 wäre das eine doppelte Sigmoid (Werte nur noch 0,5 bis 0,73). B läuft deshalb mit score_transform 'auto'."},
    {"Hinweis": "reranker_query_statement_share = Anteil der semantischen Top-k-Treffer, bei denen der Reranker einen Beispielsatz statt einer Frage bewertet hat. Laut Config-Beschreibung sind Fragen für den Reranker gedacht."},
]


def cmd_run(args: argparse.Namespace) -> None:
    root = Path(args.root).resolve() if args.root else None
    pipe = Path(args.pipeline_dir).resolve() if args.pipeline_dir else (root or HERE)
    chunks_src = Path(args.chunks_jsonl) if args.chunks_jsonl else (root or HERE) / "phase2_fulltext_chunks_READY.jsonl"
    m2 = Path(args.m2_csv) if args.m2_csv else ((root / "M2_open_coding_pilot_24_coded.csv") if root else HERE.parent / "protocol" / "M2_open_coding_pilot_24_coded.csv")
    cfg = Path(args.retrieval_config) if args.retrieval_config else pipe / "semantic_retrieval_config_v4.json"
    out = Path(args.output_dir) if args.output_dir else (root or Path.cwd()) / "comparison_out"
    out.mkdir(parents=True, exist_ok=True)
    sys.path.insert(0, str(pipe))

    job = dict(RUNNER_SEMANTIC)
    job_path = Path(args.job_config) if args.job_config else ((root / "colab_job_config.json") if root else None)
    if job_path and job_path.exists():
        jc = json.loads(job_path.read_text(encoding="utf-8-sig"))
        for k in job:
            if k in jc:
                job[k] = jc[k]
        if jc.get("embedding_model") and jc["embedding_model"] != EMBEDDING_MODEL:
            print(f"WARNING: handoff embedding model {jc['embedding_model']} differs from {EMBEDDING_MODEL}")

    configs = [c.strip() for c in args.configs.split(",") if c.strip()]
    unknown = [c for c in configs if c not in PRESETS]
    if unknown:
        raise SystemExit(f"Unknown configs {unknown}; known: {sorted(PRESETS)}")
    if configs[0] != "A_current" and "A_current" in configs:
        configs.remove("A_current")
        configs.insert(0, "A_current")

    needs_gpu = any(PRESETS[c]["backend"] != "local_tfidf" for c in configs)
    if needs_gpu and not args.allow_cpu:
        try:
            import torch
            if not torch.cuda.is_available():
                raise SystemExit("No GPU. In Colab: Runtime > Change runtime type > GPU. (Or --allow-cpu, slow.)")
            print("GPU:", torch.cuda.get_device_name(0))
        except ImportError:
            raise SystemExit("torch/sentence-transformers missing: pip install sentence-transformers")

    quotes = load_m2_quotes(m2)
    m2_ids = {q["record_id"] for q in quotes}
    all_records = [r for r in load_jsonl(chunks_src) if r.get("pipeline_continue") is not False]
    records = [r for r in all_records if r.get("record_id") in m2_ids and r.get("chunks")]
    missing = sorted(m2_ids - {r["record_id"] for r in records})
    if not records:
        raise SystemExit("None of the M2 pilot records has chunks in the input file.")
    chunks = out / "_input" / "chunks_m2_records.jsonl"
    save_jsonl(chunks, records)
    print(f"Records with chunks: {len(records)} of {len(m2_ids)} M2 papers; missing: {len(missing)}")

    outputs = {}
    for name in configs:
        print(f"\n=== {name}: {PRESETS[name]['label']}")
        outputs[name] = run_config(name, PRESETS[name], pipe=pipe, chunks=chunks, cfg=cfg, out=out,
                                   job=job, skip_existing=args.skip_existing)

    result = analyse(configs, outputs, records, quotes)
    provenance = {
        "created": time.strftime("%Y-%m-%dT%H:%M:%S"), "configs": {c: PRESETS[c] for c in configs},
        "model_revisions": {m: hf_revision(m) for c in configs for m in (PRESETS[c].get("embedding_model"), PRESETS[c].get("reranker_model")) if m},
        "retrieval_config": str(cfg), "retrieval_config_sha256": sha256_file(cfg),
        "semantic_builder_sha256": sha256_file(pipe / "phase2_build_semantic_windows.py"),
        "atom_builder_sha256": sha256_file(pipe / "phase2_build_evidence_atoms.py"),
        "chunks_input": str(chunks_src), "chunks_input_sha256": sha256_file(chunks_src),
        "m2_csv_sha256": sha256_file(m2), "job_parameters": job, "phase2_gate_caps": RUNNER_PHASE2_GATE,
        "phase3_max_atoms": RUNNER_PHASE3_MAX_ATOMS, "records": len(records), "m2_records_missing": missing,
        "quote_location": result["quote_location"],
    }
    write_workbook(out / "retrieval_comparison.xlsx", [
        ("Summary", result["summary"]), ("Per_Record", result["records"]),
        ("Quote_Hits", result["hits"]), ("Diff_vs_Baseline", result["diffs"]),
        ("Hinweise", NOTES), ("Provenance", [{"key": k, "value": v} for k, v in provenance.items()]),
    ])
    (out / "retrieval_comparison_summary.json").write_text(
        json.dumps({"provenance": provenance, "summary": result["summary"]}, ensure_ascii=False, indent=2), encoding="utf-8")

    print("\nQuote location:", result["quote_location"])
    for s in result["summary"]:
        print(f"{s['config']:<16} atoms={s['all:atoms:micro']} p2={s['all:phase2_packet:micro']} "
              f"p3={s['all:phase3_any:micro']} macro_atoms={s['all:atoms:macro']} "
              f"stmt_share={s['reranker_query_statement_share']} d_atoms={s.get('delta_vs_baseline:atoms:mean')} "
              f"{s.get('delta_vs_baseline:atoms:ci95', '')}")
    if args.zip_results:
        zpath = out.parent / "retrieval_comparison_results.zip"
        with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as z:
            for name in ("retrieval_comparison.xlsx", "retrieval_comparison_summary.json"):
                z.write(out / name, name)
            for c in configs:
                for sub in ("semantic/phase2_semantic_candidates_report.xlsx", "atoms/phase2_evidence_atoms_report.xlsx"):
                    p = out / c / sub
                    if p.exists():
                        z.write(p, f"{c}/{Path(sub).name}")
        print("RESULTS ZIP:", zpath)
    print("WROTE:", out / "retrieval_comparison.xlsx")


def cmd_prepare(args: argparse.Namespace) -> None:
    pipe = Path(args.pipeline_dir).resolve() if args.pipeline_dir else HERE
    chunks = Path(args.chunks_jsonl).resolve()
    m2 = Path(args.m2_csv).resolve() if args.m2_csv else pipe.parent / "protocol" / "M2_open_coding_pilot_24_coded.csv"
    for p in (chunks, m2):
        if not p.exists():
            raise SystemExit(f"Missing input: {p}")
    zpath = Path(args.output_zip).resolve()
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as z:
        for p in sorted(pipe.glob("*.py")) + sorted(pipe.glob("*.json")):
            z.write(p, p.name)
        z.write(m2, "M2_open_coding_pilot_24_coded.csv")
        z.write(chunks, "phase2_fulltext_chunks_READY.jsonl")
        if args.job_config:
            z.write(Path(args.job_config), "colab_job_config.json")
    print(f"Wrote {zpath} ({zpath.stat().st_size / 1e6:.1f} MB). Upload it to Colab.")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="command", required=True)
    p = sub.add_parser("prepare-upload", help="Bundle code, config, M2 quotes and chunks into one ZIP for Colab.")
    p.add_argument("--chunks-jsonl", required=True, help="phase2_fulltext_chunks_READY.jsonl of the pilot run")
    p.add_argument("--m2-csv")
    p.add_argument("--job-config", help="Optional colab_job_config.json from UPLOAD_TO_COLAB")
    p.add_argument("--pipeline-dir")
    p.add_argument("--output-zip", default="retrieval_comparison_upload.zip")
    r = sub.add_parser("run", help="Run all configurations and write the comparison workbook.")
    r.add_argument("--root", help="Folder with the unzipped upload (Colab: /content/rcmp)")
    r.add_argument("--pipeline-dir")
    r.add_argument("--chunks-jsonl")
    r.add_argument("--m2-csv")
    r.add_argument("--retrieval-config")
    r.add_argument("--job-config")
    r.add_argument("--output-dir")
    r.add_argument("--configs", default=",".join(DEFAULT_CONFIGS), help=f"Comma list from {sorted(PRESETS)}")
    r.add_argument("--skip-existing", action="store_true", help="Reuse finished configuration outputs")
    r.add_argument("--allow-cpu", action="store_true")
    r.add_argument("--zip-results", action="store_true", default=True)
    args = ap.parse_args()
    {"prepare-upload": cmd_prepare, "run": cmd_run}[args.command](args)


if __name__ == "__main__":
    main()
