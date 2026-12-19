#!/usr/bin/env python3
"""Automatic rework (Nacharbeit) at the review gates (rc5).

Before rc5 a REEXTRACT at an extraction gate (atoms 11b, RQ reviews 22-24, merge review 25b)
stopped the whole run (Invoke-ReviewGate -RequireNoStoppedRecords). There was no way to say
"repeat this step for these records with these settings"; a repeated run with the same
parameters reproduced the same gap, and swapping result files by hand was undone by the
step snapshots (pilot 24, audit 04: 00359, 06628, 04963, 02092).

Now a REEXTRACT is a repair order:

1. ``plan``: the runner calls it with the STOP records of the gate. Each record gets an
   attempt number (ledger ``<run>/_repairs/repair_ledger.jsonl``) and the parameters from the
   review column ``review_rerun_params`` (validated per stage; without parameters the stage
   default applies, e.g. full coverage for atoms). After ``--max-attempts`` attempts a record
   is escalated: REEXTRACT is refused and a person decides (ACCEPT/MODIFY with reason or
   EXCLUDE). A deterministic stage never repeats with identical parameters.
2. The runner backs up the review, invalidates the producing step and everything completed
   after it, and restarts itself. Local stages rebuild with the overrides
   (``--record-overrides-json``); API stages resend only the named records (``batch-reuse``:
   unchanged requests reuse their earlier response, forced records go to the API again).
3. ``carry-review``: when the gate opens again, the decisions of records whose content did
   not change are copied from the backed-up workbook; repaired records start at PENDING with
   the previous decision in ``review_repair_note``. Nothing is decided automatically.

Exit codes of ``plan``: 0 repair order written, 3 nothing to repair (only EXCLUDE), 4
escalation (attempts exhausted or stage without automatic repair) - the workbook reopens.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

REPAIR_VERSION = "ctipedia_review_repair_v2_rc6"

# rc7 (pilot 24): an API REEXTRACT sends the same request again - the review reason is not part
# of the prompt. In the pilot the RQ2 rework sent byte-identical requests three times (same input
# SHA, 48 % of the RQ2 input tokens) and did not fix content errors; the reviewer corrected the
# instances in the end anyway. A new request only helps when the answer was technically defective.
# So at API gates that resend the same request, REEXTRACT needs a technical cause; content errors
# are corrected with MODIFY (reviewer_corrected_codes) or EXCLUDE.
TECHNICAL_CAUSES: dict[str, str] = {
    "missing_response": "keine Antwort fuer den Record",
    "invalid_response": "Antwort verletzt Schema oder Validator / Quarantaene",
    "truncated_response": "Antwort abgeschnitten (max_output_tokens, status incomplete)",
    "refusal": "Modell hat die Antwort verweigert",
    "empty_response": "Antwort ohne verwertbaren Inhalt, obwohl die Atome eindeutig Inhalt tragen",
    "packet_defect": "Paket fehlerhaft (falscher Record, Atome fehlen wegen Pipeline-Fehler)",
}

# apply step id (slr_apply_review --step-id) -> repair kind
STAGES: dict[str, dict[str, Any]] = {
    # rc6: Phase-1 review (05): REEXTRACT sends the record's Phase-1 request again
    "phase1_master": {"kind": "api", "batches": ["phase1"], "label": "Phase 1 (03)", "requires_technical_cause": True},
    # rc6: semantic review (10): REEXTRACT becomes MODIFY + review_add_chunk_ids (ALL or the
    # named chunks) in the workbook; no Colab rerun, the run goes on
    "phase2_semantic_candidates": {"kind": "semantic_convert", "label": "Semantik-Kandidaten (10)"},
    "phase2_evidence_atoms": {"kind": "local_atoms", "label": "Evidence Atoms (11)"},
    # rc6: Phase-2 review (15): REEXTRACT = full recheck with all atoms (Phase-2 round 2). Since F06
    # (09.11.2026) round 1 already sends every atom, so for such a record the recheck is the same
    # request again (S500 gate 15, 16.11.2026: 35 rows); then it needs a technical cause like the
    # other API gates (phase2_recheck_adds_nothing). A record whose round 1 lacked atoms still gets it.
    "phase2_gate_master": {"kind": "api", "batches": ["phase2_r2"], "label": "Phase-2-Gate, Pruefung mit allen Atomen (13b)",
                           "technical_cause_unless_new_atoms": True},
    "phase3_rq1_extraction": {"kind": "api", "batches": ["rq1"], "label": "RQ1-Extraktion (18)", "requires_technical_cause": True},
    "phase3_rq2_extraction": {"kind": "api", "batches": ["rq2"], "label": "RQ2-Extraktion (19)", "requires_technical_cause": True},
    "phase3_rq3_extraction": {"kind": "api", "batches": ["rq3"], "label": "RQ3-Extraktion (20)", "requires_technical_cause": True},
    "phase3_merged_master": {"kind": "api", "batches": ["rq1", "rq2", "rq3"], "label": "RQ-Extraktionen (18-20)", "requires_technical_cause": True},
}

# review_rerun_params keys per repair kind: name -> (type, min, max, override key)
PARAMS: dict[str, dict[str, tuple[str, int, int, str]]] = {
    "local_atoms": {
        "max_atoms": ("int", 1, 5000, "max_atoms_per_record"),
        "per_window": ("int", 1, 50, "max_atoms_per_window"),
        "min_per_window": ("int", 0, 50, "min_atoms_per_window"),
        "protect": ("chunks", 0, 0, "protect_chunk_ids"),
        "full": ("bool", 0, 0, "full_coverage"),
    },
    "api": {"cause": ("cause", 0, 0, "cause")},
    "semantic_convert": {"protect": ("chunks", 0, 0, "protect_chunk_ids")},
}
DEFAULT_PARAMS = {"local_atoms": {"full_coverage": True}, "api": {"resend": True}, "semantic_convert": {"protect_chunk_ids": ["ALL"]}}

# rc6: "the cause lies in stage ..." (review_rework_stage) - a decision at a later gate sends the
# rework to the stage that produced the problem; everything after it is recomputed.
REWORK_STAGES: dict[str, str] = {
    "Atome 11": "phase2_evidence_atoms",
    "Phase-2-Gate 15": "phase2_gate_master",
    "RQ1 18": "phase3_rq1_extraction",
    "RQ2 19": "phase3_rq2_extraction",
    "RQ3 20": "phase3_rq3_extraction",
}
REWORK_STAGE_GATES = {"phase2_gate_master", "phase3_rq1_extraction", "phase3_rq2_extraction", "phase3_rq3_extraction",
                      "phase3_merged_master", "phase3_cross_rq_bridge", "phase3_shared_concept_vector",
                      "phase4_rq1_concept_matrix", "phase4_rq2_intelligence_production_model",
                      "phase4_rq3_field_evolution_map", "phase4_cross_rq_integration"}
EXCLUSION_CATEGORIES = ("WISSENSCHAFTLICH", "NUR_TESTLAUF")


def rework_target(value: Any) -> str | None:
    """review_rework_stage cell -> target apply step id (None when empty)."""
    raw = str(value or "").strip()
    if not raw:
        return None
    for label, step in REWORK_STAGES.items():
        if raw.casefold() == label.casefold() or raw.casefold() == step.casefold():
            return step
    raise ValueError(f"review_rework_stage {raw!r} unbekannt (erlaubt: {', '.join(REWORK_STAGES)})")

_CHUNK_ID_RE = re.compile(r"^C(\d{1,6})$")
_VOLATILE_KEY_RE = re.compile(r"(_at_utc$|timestamp|^created_at|^imported_at|^applied_at|^pipeline_meta$|^review_history$|^review_current$)", re.I)
_EDITABLE_RECORD = [
    "reviewer_action", "reviewer_reason", "reviewer_name", "reviewer_timestamp",
    "author_override_action", "author_override_reason", "author_name", "author_timestamp",
    "review_disposition", "review_analytic_routes", "review_repair_action",
    "review_page_ranges", "review_pdf_path", "review_child_manifest",
    "review_zero_result_action", "review_add_chunk_ids", "review_rerun_params",
    "review_rework_stage", "review_exclusion_category",
]
_EDITABLE_INSTANCE = ["reviewer_instance_action", "reviewer_corrected_codes", "reviewer_reason", "reviewer_name", "reviewer_timestamp"]


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def iter_jsonl(path: str | Path) -> Iterator[dict[str, Any]]:
    """read_jsonl one row at a time (28.11.2026, full run: gate inputs of several GB)."""
    p = Path(path)
    if not p.exists():
        return
    with p.open(encoding="utf-8-sig") as f:
        for x in f:
            if x.strip():
                yield json.loads(x)


def read_jsonl(path: str | Path) -> list[dict[str, Any]]:
    return list(iter_jsonl(path))


def write_jsonl(path: str | Path, rows: list[dict[str, Any]]) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    tmp.replace(p)


def canonical(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _strip_volatile(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {k: _strip_volatile(v) for k, v in obj.items() if not _VOLATILE_KEY_RE.search(str(k))}
    if isinstance(obj, list):
        return [_strip_volatile(x) for x in obj]
    return obj


def content_hash(row: dict[str, Any]) -> str:
    """Hash of a record without timestamps/run metadata: equal hash = the reviewer saw the same content."""
    return hashlib.sha256(canonical(_strip_volatile(row)).encode("utf-8")).hexdigest()


# Provenance only (versions, hashes, model/prompt settings): a code change alters them without changing
# what the reviewer judged. A/B run 07.11.2026: after a re-import with changed code every decision of
# the gate came back PENDING.
_PROVENANCE_KEY_RE = re.compile(r"(^reproducibility$|^pipeline$|_sha256$|^sha256$|_version$|^api_runtime_profile$)", re.I)


def _strip_provenance(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {k: _strip_provenance(v) for k, v in obj.items() if not _PROVENANCE_KEY_RE.search(str(k))}
    if isinstance(obj, list):
        return [_strip_provenance(x) for x in obj]
    return obj


def review_content_hash(row: dict[str, Any]) -> str:
    """content_hash without provenance fields: equal = the coded content is the same."""
    return hashlib.sha256(canonical(_strip_provenance(_strip_volatile(row))).encode("utf-8")).hexdigest()


# Columns of a review workbook that are no paper content: decisions, hints of the automatic check, step
# names and provenance. The rest is what the reviewer saw for a record.
_VIEW_SKIP_RE = re.compile(r"(^auto_|^human_decision_required$|^step_id$|^next_step$|^review_repair_note$|timestamp|_at_utc$|_sha256$|_version$|^model$)", re.I)


def _record_views(wb, editable_record: list[str], editable_instance: list[str]) -> dict[str, dict[str, Any]]:
    """record_id -> sheet -> (header of shown columns, rows of shown values) over all record sheets."""
    views: dict[str, dict[str, Any]] = {}
    for name in wb.sheetnames:
        if name.startswith("_"):
            continue
        header, rows = _sheet_table(wb[name])
        if "record_id" not in header:
            continue
        editable = set(editable_record if name == "review_decisions" else editable_instance)
        shown = [i for i, h in enumerate(header) if h and h not in editable and not _VIEW_SKIP_RE.search(h)]
        for r in rows:
            rid = str(r[header.index("record_id")])
            entry = views.setdefault(rid, {}).setdefault(name, {"header": [header[i] for i in shown], "rows": []})
            entry["rows"].append(["" if r[i] is None else str(r[i]) for i in shown])
    return views


def _same_view(old: dict[str, Any] | None, new: dict[str, Any] | None) -> bool:
    """The reviewer saw the same content: same sheets, same rows, equal values in the shared columns, and no
    filled column that only the new workbook has (content the reviewer has not seen)."""
    if not old or not new or set(old) != set(new):
        return False
    for sheet, nv in new.items():
        ov = old[sheet]
        if len(ov["rows"]) != len(nv["rows"]):
            return False
        common = [c for c in nv["header"] if c in ov["header"]]
        extra = [c for c in nv["header"] if c not in ov["header"]]
        for orow, nrow in zip(ov["rows"], nv["rows"]):
            if any(orow[ov["header"].index(c)] != nrow[nv["header"].index(c)] for c in common):
                return False
            if any(nrow[nv["header"].index(c)] for c in extra):
                return False
    return True


def record_id_from_custom_id(custom_id: str) -> str:
    return re.sub(r"^(?:phase1|phase2|rq1|rq2|rq3|record):", "", str(custom_id or ""))


# ---------------------------------------------------------------------------------------------
# review_rerun_params
# ---------------------------------------------------------------------------------------------
def parse_chunk_ids(value: str) -> list[str]:
    out: list[str] = []
    for part in re.split(r"[;,\s]+", str(value or "").strip()):
        if not part:
            continue
        if part.upper() == "ALL":
            if "ALL" not in out:
                out.append("ALL")
            continue
        if "-" in part:
            a, b = part.split("-", 1)
            ma, mb = _CHUNK_ID_RE.match(a.strip().upper()), _CHUNK_ID_RE.match(b.strip().upper())
            if not ma or not mb or int(ma.group(1)) > int(mb.group(1)):
                raise ValueError(f"ungueltiger Chunk-Bereich {part!r} (z. B. C00025-C00034)")
            ids = [f"C{n:05d}" for n in range(int(ma.group(1)), int(mb.group(1)) + 1)]
        else:
            if not _CHUNK_ID_RE.match(part.upper()):
                raise ValueError(f"ungueltige Chunk-ID {part!r} (z. B. C00040)")
            ids = [part.upper()]
        out.extend(x for x in ids if x not in out)
    return out


def parse_rerun_params(step_id: str, value: Any) -> dict[str, Any]:
    """'max_atoms=400; protect=C00049,C00053 C00150-C00152; full=false' -> override dict.

    Separators between pairs: ';' or newline. Unknown keys and bad values raise ValueError with
    the allowed keys, so the workbook reopens with a readable message."""
    raw = str(value or "").strip()
    stage = STAGES.get(step_id)
    if not raw:
        return {}
    if not stage:
        raise ValueError(f"review_rerun_params gibt es an diesem Gate ({step_id}) nicht")
    allowed = PARAMS[stage["kind"]]
    if not allowed:
        raise ValueError(f"{stage['label']}: Nacharbeit = erneute API-Anfrage ohne Parameter; review_rerun_params leer lassen")
    if stage["kind"] == "api" and not (stage.get("requires_technical_cause") or stage.get("technical_cause_unless_new_atoms")):
        raise ValueError(f"{stage['label']}: Nacharbeit = Pruefung mit allen Atomen; review_rerun_params leer lassen")
    out: dict[str, Any] = {}
    for pair in re.split(r"[;\n]+", raw):
        pair = pair.strip()
        if not pair:
            continue
        if "=" not in pair:
            raise ValueError(f"review_rerun_params: {pair!r} ist kein schluessel=wert (erlaubt: {', '.join(allowed)})")
        key, val = (x.strip() for x in pair.split("=", 1))
        key = key.lower()
        if key not in allowed:
            raise ValueError(f"review_rerun_params: unbekannter Schluessel {key!r} (erlaubt: {', '.join(allowed)})")
        typ, lo, hi, target = allowed[key]
        if typ == "int":
            if not re.fullmatch(r"\d+", val):
                raise ValueError(f"review_rerun_params: {key} braucht eine ganze Zahl, nicht {val!r}")
            n = int(val)
            if not lo <= n <= hi:
                raise ValueError(f"review_rerun_params: {key}={n} ausserhalb {lo}..{hi}")
            out[target] = n
        elif typ == "bool":
            if val.lower() not in {"true", "false", "ja", "nein", "1", "0"}:
                raise ValueError(f"review_rerun_params: {key} braucht true/false, nicht {val!r}")
            out[target] = val.lower() in {"true", "ja", "1"}
        elif typ == "cause":
            if val.lower() not in TECHNICAL_CAUSES:
                raise ValueError(f"review_rerun_params: cause={val!r} ist kein technischer Mangel (erlaubt: {', '.join(TECHNICAL_CAUSES)}). "
                                 "Inhaltliche Fehler: MODIFY mit reviewer_corrected_codes oder EXCLUDE.")
            out[target] = val.lower()
        else:
            out[target] = parse_chunk_ids(val)
    return out


def phase2_recheck_adds_nothing(item: dict[str, Any]) -> bool:
    """True when a Phase-2 full recheck (round 2, all atoms) would send the request the model already
    answered: round 1 held every atom (F06), or the record already had a full recheck. After a round-2
    supplement the full recheck is a new request (all atoms in one packet), so it is allowed."""
    mode = str((item.get("phase2_round2_meta") or {}).get("mode") or "")
    if mode == "full_recheck":
        return True
    if mode:
        return False
    packet = item.get("phase2_packet") or {}
    try:
        available = int(packet.get("atoms_available") or 0)
        missing = int(packet.get("atoms_not_in_packet") or 0)
    except (TypeError, ValueError):
        return False
    return available > 0 and missing == 0


def phase2_recheck_message(rid: str) -> str:
    return (f"GLEICHE ANFRAGE {rid}: Runde 1 hatte schon alle Atome. REEXTRACT an Gate 15 schickt dieselbe Anfrage noch einmal "
            "(die Begruendung erreicht das Modell nicht). Entscheiden: MODIFY mit review_disposition ANALYTIC_KEEP (Routen, die das "
            "Gate stuetzt) oder OVERRIDE_KEEP (Aufnahme gegen die Modellbewertung, nur durch eine Person, mit Begruendung), oder EXCLUDE. "
            "Fehlen Belegstellen: review_rework_stage Atome 11. Nur bei technischem Mangel: review_rerun_params cause="
            + "|".join(TECHNICAL_CAUSES) + ".")


# ---------------------------------------------------------------------------------------------
# plan
# ---------------------------------------------------------------------------------------------
def load_ledger(repairs_dir: Path) -> list[dict[str, Any]]:
    return read_jsonl(repairs_dir / "repair_ledger.jsonl")


def attempts_for(ledger: list[dict[str, Any]], gate: str, rid: str) -> list[dict[str, Any]]:
    return [x for x in ledger if x.get("gate_step") == gate and x.get("record_id") == rid and x.get("event") == "planned"]


def cmd_plan(a: argparse.Namespace) -> int:
    repairs = Path(a.repairs_dir)
    repairs.mkdir(parents=True, exist_ok=True)
    stop = read_jsonl(a.stop_jsonl)
    lines: list[str] = []
    ledger = load_ledger(repairs)
    order_records: list[dict[str, Any]] = []
    escalated: list[str] = []
    excluded: list[str] = []
    for item in stop:
        rid = str(item.get("record_id"))
        cur = item.get("review_current") or {}
        action = str(cur.get("action") or "").upper()
        if action != "REEXTRACT":
            if not a.allow_exclude:
                excluded.append(rid)
            continue
        target = cur.get("rework_stage") or a.step_id
        stage = STAGES.get(target)
        if not stage:
            if a.step_id in REWORK_STAGE_GATES:
                escalated.append(f"URSACHE FEHLT {rid}: An diesem Gate wiederholt ein Neulauf dasselbe Ergebnis. In review_rework_stage die Stufe waehlen, "
                                 f"in der die Ursache liegt ({', '.join(REWORK_STAGES)}); die Pipeline arbeitet dort nach und rechnet bis hierher neu.")
            else:
                escalated.append(f"KEINE NACHARBEIT {rid}: an diesem Gate ({a.step_id}) gibt es keine automatische Nacharbeit; "
                                 "ACCEPT/MODIFY mit Begruendung oder EXCLUDE.")
            continue
        params = dict(cur.get("repair_params") or {})
        if stage.get("technical_cause_unless_new_atoms") and not params.get("cause") and phase2_recheck_adds_nothing(item):
            escalated.append(phase2_recheck_message(rid))
            continue
        if stage.get("requires_technical_cause") and not params.get("cause"):
            escalated.append(f"KEIN TECHNISCHER MANGEL {rid}: REEXTRACT an {stage['label']} schickt dieselbe Anfrage noch einmal "
                             "(die Begruendung erreicht das Modell nicht) und behebt keine inhaltlichen Fehler. "
                             "Technischer Mangel: review_rerun_params cause=" + "|".join(TECHNICAL_CAUSES) + ". "
                             "Inhaltlicher Fehler: im Instanzblatt MODIFY mit reviewer_corrected_codes (mit Zellbeleg) oder EXCLUDE; "
                             "fehlen Belegstellen: review_rework_stage Atome 11.")
            continue
        previous = attempts_for(ledger, a.gate_step, rid)
        attempt = len(previous) + 1
        if attempt > a.max_attempts:
            escalated.append(f"ESKALATION {rid}: {len(previous)} Nacharbeit(en) ohne Abschluss (max. {a.max_attempts}). REEXTRACT ist gesperrt;"
                             f" Person entscheidet: ACCEPT/MODIFY mit Begruendung (Restmangel benennen) oder EXCLUDE.")
            continue
        effective = {**DEFAULT_PARAMS[stage["kind"]], **params}
        if stage["kind"] == "local_atoms" and params and "full_coverage" not in params:
            effective["full_coverage"] = False  # explicit settings replace the full-coverage default
        if stage["kind"] in {"local_atoms", "semantic_convert"} and previous and canonical(previous[-1].get("params")) == canonical(effective):
            escalated.append(f"ABGELEHNT {rid}: Nacharbeit {attempt} haette dieselben Parameter wie Versuch {attempt-1} ({canonical(effective)})."
                             " Ein deterministischer Schritt liefert damit dasselbe Ergebnis. Andere review_rerun_params setzen oder ACCEPT/EXCLUDE.")
            continue
        order_records.append({"record_id": rid, "attempt": attempt, "reason": cur.get("reason"), "source": cur.get("source"),
                              "reviewer": cur.get("reviewer"), "params": effective, "target_step": target,
                              "kind": stage["kind"], "batches": stage.get("batches", []), "stage_label": stage["label"]})
    if excluded:
        lines.append("EXCLUDE an einem Extraktions-/Synthese-Gate entfernt den Record nicht still; bitte bewusst entscheiden: " + ", ".join(excluded))
    if escalated or excluded:
        _write_lines(Path(a.out_text), lines + escalated)
        return 4
    if not order_records:
        _write_lines(Path(a.out_text), ["Keine REEXTRACT-Zeilen."])
        return 3
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    attempt_dir = repairs / a.gate_step / f"attempt_{ts}"
    attempt_dir.mkdir(parents=True, exist_ok=True)
    kinds = sorted({r["kind"] for r in order_records})
    batches = sorted({b for r in order_records for b in r["batches"]})
    order = {"version": REPAIR_VERSION, "created_at_utc": now(), "gate_step": a.gate_step, "step_id": a.step_id,
             "kind": kinds[0] if len(kinds) == 1 else "mixed", "kinds": kinds, "batches": batches,
             "local_atoms": any(r["kind"] == "local_atoms" for r in order_records), "records": order_records,
             "attempt_dir": str(attempt_dir)}
    (attempt_dir / "repair_order.json").write_text(json.dumps(order, ensure_ascii=False, indent=2), encoding="utf-8")
    (attempt_dir / "repair_ids.txt").write_text("\n".join(r["record_id"] for r in order_records) + "\n", encoding="utf-8")
    for b in batches:
        (attempt_dir / f"repair_ids_{b}.txt").write_text("\n".join(r["record_id"] for r in order_records if b in r["batches"]) + "\n", encoding="utf-8")
    (repairs / a.gate_step / "LATEST_ORDER.txt").write_text(str(attempt_dir / "repair_order.json"), encoding="utf-8")
    atoms_records = [r for r in order_records if r["kind"] == "local_atoms"]
    if atoms_records:
        ov_path = Path(a.overrides_json)
        ov = json.loads(ov_path.read_text(encoding="utf-8")) if ov_path.exists() else {"version": REPAIR_VERSION, "records": {}}
        for r in atoms_records:
            ov["records"][r["record_id"]] = {**r["params"], "_attempt": r["attempt"], "_gate": a.gate_step}
        ov["updated_at_utc"] = now()
        ov_path.parent.mkdir(parents=True, exist_ok=True)
        ov_path.write_text(json.dumps(ov, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
    with (repairs / "repair_ledger.jsonl").open("a", encoding="utf-8") as f:
        for r in order_records:
            f.write(json.dumps({"event": "planned", "gate_step": a.gate_step, "step_id": a.step_id, "target_step": r["target_step"],
                                "record_id": r["record_id"], "attempt": r["attempt"], "params": r["params"], "reason": r["reason"],
                                "at_utc": now(), "attempt_dir": str(attempt_dir)}, ensure_ascii=False) + "\n")
    lines.append(f"NACHARBEIT am Gate {a.gate_step} - Auftrag {attempt_dir}")
    for r in order_records:
        lines.append(f"  {r['record_id']}  in Stufe {r['stage_label']}  Versuch {r['attempt']}/{a.max_attempts}  Parameter {canonical(r['params'])}  Grund: {r['reason'] or '-'}")
    _write_lines(Path(a.out_text), lines)
    print(json.dumps({"attempt_dir": str(attempt_dir), "kinds": kinds, "batches": batches,
                      "records": [r["record_id"] for r in order_records]}))
    return 0


def cmd_convert_semantic(a: argparse.Namespace) -> int:
    """Semantic review: REEXTRACT -> MODIFY + review_add_chunk_ids in the workbook (no Colab rerun)."""
    from openpyxl import load_workbook
    order = json.loads(Path(a.order).read_text(encoding="utf-8"))
    todo = {r["record_id"]: r for r in order["records"] if r["kind"] == "semantic_convert"}
    wb = load_workbook(a.review_file)
    ws = wb["review_decisions"]
    h = [c.value for c in ws[1]]
    col = {k: h.index(k) + 1 for k in h if k}
    done = []
    for r in range(2, ws.max_row + 1):
        rid = str(ws.cell(r, col["record_id"]).value or "")
        if rid not in todo:
            continue
        ids = todo[rid]["params"].get("protect_chunk_ids") or ["ALL"]
        actor = "author_override" if str(ws.cell(r, col["author_override_action"]).value or "").upper() == "REEXTRACT" else "reviewer"
        act_col = "author_override_action" if actor == "author_override" else "reviewer_action"
        reason_col = "author_override_reason" if actor == "author_override" else "reviewer_reason"
        ws.cell(r, col[act_col]).value = "MODIFY"
        ws.cell(r, col["review_add_chunk_ids"]).value = "; ".join(ids)
        old_reason = str(ws.cell(r, col[reason_col]).value or "")
        ws.cell(r, col[reason_col]).value = f"Nacharbeit (automatisch aus REEXTRACT, Chunks {'; '.join(ids)}): {old_reason}"[:32000]
        if "review_rerun_params" in col:
            ws.cell(r, col["review_rerun_params"]).value = None
        done.append(rid)
    wb.save(a.review_file)
    _write_lines(Path(a.out_text), [f"Semantik-Nacharbeit: {', '.join(done)} -> MODIFY mit nachgetragenen Chunks; wird jetzt angewendet."])
    return 0


def _write_lines(path: Path, lines: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines), file=sys.stderr)


# ---------------------------------------------------------------------------------------------
# batch-reuse: resend only what changed or was ordered
# ---------------------------------------------------------------------------------------------
def cmd_batch_reuse(a: argparse.Namespace) -> int:
    """Split a batch input into requests whose earlier response is reused (identical request,
    successful response, not forced) and requests that go to the API."""
    from batch_orchestrator_common import classify_batch_result_row, custom_id_of
    current = read_jsonl(a.input_jsonl)
    snapshot = {str(custom_id_of(r)): canonical(r) for r in read_jsonl(a.snapshot)} if a.snapshot else {}
    previous = {}
    for r in read_jsonl(a.previous_results) if a.previous_results else []:
        if classify_batch_result_row(r) == "success":
            previous[str(custom_id_of(r))] = r
    force = set()
    for f in a.force_ids or []:
        if Path(f).exists():
            force |= {x.strip() for x in Path(f).read_text(encoding="utf-8-sig").splitlines() if x.strip()}
    reused, pending, reasons = [], [], {"identical_reused": 0, "forced": 0, "changed": 0, "no_previous": 0}
    for r in current:
        cid = str(custom_id_of(r))
        rid = record_id_from_custom_id(cid)
        if cid in force or rid in force:
            pending.append(r); reasons["forced"] += 1
        elif cid not in snapshot or cid not in previous:
            pending.append(r); reasons["no_previous"] += 1
        elif snapshot[cid] != canonical(r):
            pending.append(r); reasons["changed"] += 1
        else:
            reused.append(previous[cid]); reasons["identical_reused"] += 1
    write_jsonl(a.reused_out, reused)
    write_jsonl(a.pending_out, pending)
    report = {"version": REPAIR_VERSION, "created_at_utc": now(), "input_jsonl": a.input_jsonl, **reasons,
              "reused": len(reused), "pending": len(pending), "forced_ids": sorted(force)}
    Path(a.pending_out).with_suffix(".reuse_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False))
    return 0


# ---------------------------------------------------------------------------------------------
# carry-review: keep decisions for unchanged records
# ---------------------------------------------------------------------------------------------
def _sheet_table(ws) -> tuple[list[str], list[list[Any]]]:
    rows = list(ws.iter_rows(values_only=True))
    if not rows:
        return [], []
    return [str(h) if h is not None else "" for h in rows[0]], [list(r) for r in rows[1:]]


def _has_decisions(wb) -> bool:
    """True when any record row carries a reviewer or author decision other than PENDING."""
    if "review_decisions" not in wb.sheetnames:
        return False
    header, rows = _sheet_table(wb["review_decisions"])
    cols = [header.index(c) for c in ("reviewer_action", "author_override_action") if c in header]
    return any(str(r[i] or "").strip().upper() not in {"", "PENDING"} for r in rows for i in cols)


def cmd_carry_review(a: argparse.Namespace) -> int:
    from openpyxl import load_workbook
    old_rows = {str(r.get("record_id")): review_content_hash(r) for r in iter_jsonl(a.old_input)}
    new_rows = {str(r.get("record_id")): review_content_hash(r) for r in iter_jsonl(a.new_input)}
    repaired = set()
    if a.repaired_ids and Path(a.repaired_ids).exists():
        repaired = {x.strip() for x in Path(a.repaired_ids).read_text(encoding="utf-8-sig").splitlines() if x.strip()}
    old_wb = load_workbook(a.old_review)
    new_wb = load_workbook(a.new_review)
    if getattr(a, "only_if_empty", False) and _has_decisions(new_wb):
        # the gate's current workbook already holds decisions (made after it was regenerated): never overwrite them
        _write_lines(Path(a.out_text), [f"Keine Uebernahme aus {a.old_review}: das aktuelle Workbook enthaelt schon Entscheidungen."])
        return 0
    # unchanged: same coded content (hash without provenance) or, when derived fields differ only outside the
    # workbook, the same view (every value the reviewer saw is equal). Repaired records always go back to review.
    by_hash = {rid for rid, h in new_rows.items() if old_rows.get(rid) == h and rid not in repaired}
    old_views = _record_views(old_wb, _EDITABLE_RECORD, _EDITABLE_INSTANCE)
    new_views = _record_views(new_wb, _EDITABLE_RECORD, _EDITABLE_INSTANCE)
    by_view = {rid for rid in new_rows if rid not in by_hash and rid not in repaired and rid in old_rows
               and _same_view(old_views.get(rid), new_views.get(rid))}
    unchanged = by_hash | by_view
    copied, reset, notes = 0, 0, []
    for name in new_wb.sheetnames:
        if name.startswith("_") or name not in old_wb.sheetnames:
            continue
        ows, nws = old_wb[name], new_wb[name]
        oh, orows = _sheet_table(ows)
        nh, nrows = _sheet_table(nws)
        if "record_id" not in oh or "record_id" not in nh:
            continue
        editable = _EDITABLE_RECORD if name == "review_decisions" else _EDITABLE_INSTANCE
        cols = [c for c in editable if c in oh and c in nh]
        if "review_repair_note" not in nh and name == "review_decisions":
            col = nws.max_column + 1
            nws.cell(1, col).value = "review_repair_note"
            nh.append("review_repair_note")
        old_by_rid: dict[str, list[list[Any]]] = {}
        for r in orows:
            old_by_rid.setdefault(str(r[oh.index("record_id")]), []).append(r)
        seen: dict[str, int] = {}
        for i, r in enumerate(nrows, start=2):
            rid = str(r[nh.index("record_id")])
            k = seen.get(rid, 0); seen[rid] = k + 1
            prev = old_by_rid.get(rid) or []
            if rid in unchanged and k < len(prev) and len(prev) == sum(1 for x in nrows if str(x[nh.index("record_id")]) == rid):
                for c in cols:
                    nws.cell(i, nh.index(c) + 1).value = prev[k][oh.index(c)]
                copied += 1
            elif name == "review_decisions" and prev:
                p = prev[0]
                before = " / ".join(f"{c}={p[oh.index(c)]}" for c in ("reviewer_action", "reviewer_reason", "reviewer_name") if c in oh and p[oh.index(c)])
                note = ("NACH NACHARBEIT neu pruefen. " if rid in repaired else "INHALT GEAENDERT (abhaengige Neuberechnung), neu pruefen. ") + (f"Vorher: {before}" if before else "")
                nws.cell(i, nh.index("review_repair_note") + 1).value = note[:32000]
                reset += 1
                notes.append(f"{rid}: {note}")
    new_wb.save(a.new_review)
    lines = [f"Review uebernommen aus {a.old_review}", f"Entscheidungen uebernommen (Inhalt unveraendert): {copied} Zeilen",
             f"  Records unveraendert: {len(by_hash)} (gleicher Inhalt), {len(by_view)} (nur Herkunft/abgeleitete Felder ausserhalb des Workbooks geaendert)",
             f"Neu zu pruefen: {reset} Records"] + [f"  {n}" for n in notes]
    _write_lines(Path(a.out_text), lines)
    return 0


# ---------------------------------------------------------------------------------------------
# outcome: what changed for the ordered records (ledger + console)
# ---------------------------------------------------------------------------------------------
def cmd_outcome(a: argparse.Namespace) -> int:
    order = json.loads(Path(a.order).read_text(encoding="utf-8"))
    wanted = {str(r["record_id"]) for r in order["records"]}  # only the ordered records are compared
    before = {str(r.get("record_id")): r for r in iter_jsonl(a.before) if str(r.get("record_id")) in wanted}
    after = {str(r.get("record_id")): r for r in iter_jsonl(a.after) if str(r.get("record_id")) in wanted}
    lines = [f"ERGEBNIS NACHARBEIT {order['gate_step']}"]
    with (Path(a.repairs_dir) / "repair_ledger.jsonl").open("a", encoding="utf-8") as f:
        for r in order["records"]:
            rid = r["record_id"]
            b, n = before.get(rid), after.get(rid)
            changed = (review_content_hash(b) != review_content_hash(n)) if b and n else None
            extra = ""
            if n and isinstance(n.get("atoms"), list):
                st = n.get("stats") or {}
                extra = (f"atoms {len((b or {}).get('atoms') or [])} -> {len(n['atoms'])}, ohne Atom: Kandidatenfenster "
                         f"{st.get('candidate_windows_without_atom')}, geschuetzte Chunks {st.get('protected_chunks_without_atom')}")
            lines.append(f"  {rid}: {'geaendert' if changed else 'UNVERAENDERT' if changed is False else 'fehlt im Ergebnis'}; {extra}")
            f.write(json.dumps({"event": "outcome", "gate_step": order["gate_step"], "record_id": rid, "attempt": r["attempt"],
                                "changed": changed, "detail": extra, "at_utc": now()}, ensure_ascii=False) + "\n")
    _write_lines(Path(a.out_text), lines)
    return 0


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("plan")
    p.add_argument("--step-id", required=True); p.add_argument("--gate-step", required=True)
    p.add_argument("--stop-jsonl", required=True); p.add_argument("--repairs-dir", required=True)
    p.add_argument("--max-attempts", type=int, default=2); p.add_argument("--overrides-json", default="")
    p.add_argument("--allow-exclude", action="store_true", help="gate where EXCLUDE legitimately ends a record (Phase-2 master review)")
    p.add_argument("--out-text", required=True)
    b = sub.add_parser("batch-reuse")
    b.add_argument("--input-jsonl", required=True); b.add_argument("--snapshot"); b.add_argument("--previous-results")
    b.add_argument("--force-ids", action="append"); b.add_argument("--reused-out", required=True); b.add_argument("--pending-out", required=True)
    c = sub.add_parser("carry-review")
    c.add_argument("--only-if-empty", action="store_true",
                   help="do nothing when the new workbook already holds decisions (archive carry-over after any re-run)")
    c.add_argument("--old-review", required=True); c.add_argument("--old-input", required=True)
    c.add_argument("--new-review", required=True); c.add_argument("--new-input", required=True)
    c.add_argument("--repaired-ids"); c.add_argument("--out-text", required=True)
    o = sub.add_parser("outcome")
    o.add_argument("--order", required=True); o.add_argument("--before", required=True); o.add_argument("--after", required=True)
    o.add_argument("--repairs-dir", required=True); o.add_argument("--out-text", required=True)
    cs = sub.add_parser("convert-semantic")
    cs.add_argument("--order", required=True); cs.add_argument("--review-file", required=True); cs.add_argument("--out-text", required=True)
    v = sub.add_parser("check-params", help="validate a review_rerun_params value (for the guide/tests)")
    v.add_argument("--step-id", required=True); v.add_argument("value")
    a = ap.parse_args()
    if a.cmd == "plan":
        raise SystemExit(cmd_plan(a))
    if a.cmd == "batch-reuse":
        raise SystemExit(cmd_batch_reuse(a))
    if a.cmd == "carry-review":
        raise SystemExit(cmd_carry_review(a))
    if a.cmd == "outcome":
        raise SystemExit(cmd_outcome(a))
    if a.cmd == "convert-semantic":
        raise SystemExit(cmd_convert_semantic(a))
    print(json.dumps(parse_rerun_params(a.step_id, a.value), ensure_ascii=False))


if __name__ == "__main__":
    main()
