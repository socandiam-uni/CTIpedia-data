#!/usr/bin/env python3
"""D41 origin validation (re-audit N04, 10.11.2026): how well does the pipeline tell the paper's own process from a
referenced work, a background description or an unclear case?

The S500 validation set (45 fresh papers, `ab_test/recall_check.py sample`) gets a separate, blinded review of the
origin of every RQ2 process instance of those papers. The reviewer sees the instance (description, type, cited atoms)
but not the pipeline's origin, reads the paper and decides the origin. The pipeline's answer (machine, and after the
gate-23 review if available) stays in a sealed key until the evaluation.

    sheet     build D41_ORIGIN_REVIEW_blinded.xlsx and _sealed/d41_origin_key_DO_NOT_OPEN.json
    evaluate  compare the review with the key: confusion matrix, referenced->own false positives, own processes missed,
              missing-name rate, Phase-4 own-process count before/after review

origin_metrics() is shared with the L1 validation (evaluate_validation_agreement.py, RQ2 sheet).
No API calls.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import random
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ORIGINS = ["own_contribution", "referenced_work", "background_description", "unclear"]
SEED = 20261110
WORKBOOK = "D41_ORIGIN_REVIEW_blinded.xlsx"
KEY = Path("_sealed") / "d41_origin_key_DO_NOT_OPEN.json"
SCHEMA = "d41_origin_validation_v1"

GUIDE = [
    "D41-Herkunftspruefung (Codebook v4.0-rc9) - verblindet",
    "",
    "Jede Zeile ist eine RQ2-Prozessinstanz, die die Pipeline aus einem Paper der Validierungsstichprobe extrahiert hat.",
    "Die Herkunft, die die Pipeline vergeben hat, steht NICHT in dieser Datei. Den Ordner _sealed nicht oeffnen.",
    "",
    "Aufgabe: Paper (PDF) an den genannten Atomen/Seiten lesen und die Herkunft der beschriebenen Prozessinstanz festlegen.",
    "Massgeblich ist das Paper, nicht die Formulierung der Beschreibung.",
    "",
    "reviewer_instance_origin:",
    "  own_contribution        Prozess, den das Paper selbst vorschlaegt, baut, beobachtet, befragt oder evaluiert.",
    "  referenced_work         Prozess eines zitierten Systems, Modells oder einer zitierten Studie (auch die Systeme, die ein Review beschreibt).",
    "  background_description  allgemeine Beschreibung von CTI oder eines Prozesstyps ohne konkrete Quelle.",
    "  unclear                 aus dem Paper nicht entscheidbar.",
    "reviewer_origin_reference: bei referenced_work der Name des zitierten Systems/Modells/der Studie, wie das Paper ihn nennt; sonst leer.",
    "reviewer_kommentar: optional (z. B. 'Instanz mischt eigenen und zitierten Prozess').",
    "",
    "Wer: eine Person oder eine frische KI, die weder Gate 23 des S500-Laufs noch die Recall-Annotation dieser Paper gemacht hat.",
    "Wann: nach der Recall-Annotation (die Annotation bleibt blind gegenueber der Pipeline).",
    "Danach: python pipeline\\d41_origin_validation.py evaluate --out-dir <dieser Ordner>",
]


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def prefix(rid: Any) -> str:
    return str(rid or "")[:5]


def load_jsonl(path: Path | None) -> list[dict[str, Any]]:
    if not path or not Path(path).exists():
        return []
    return [json.loads(x) for x in Path(path).read_text(encoding="utf-8-sig").splitlines() if x.strip()]


def sha256(path: Path | None) -> str | None:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest() if path and Path(path).exists() else None


def _instances(row: dict[str, Any]) -> list[dict[str, Any]]:
    return [p for p in (row.get("process_instances") or row.get("rq2_process_instances") or []) if isinstance(p, dict)]


def _iid(row: dict[str, Any], p: dict[str, Any], idx: int) -> str:
    return str(p.get("process_instance_id") or f"{row.get('record_id')}:P{int(p.get('id') or idx):03d}")


def _origin(p: dict[str, Any] | None, required: bool) -> str:
    """The pipeline's origin as it counts: missing in an rc9 answer = not own (N01), missing in legacy data = own."""
    if p is None:
        return "not_extracted"
    o = p.get("instance_origin")
    if o in ORIGINS:
        return str(o)
    return "unclear" if required else "legacy_without_origin"


# ----------------------------------------------------------------------------------------------
# metrics
# ----------------------------------------------------------------------------------------------
def wilson_ci(k: float, n: float, z: float = 1.959963984540054) -> list[float] | None:
    if n <= 0:
        return None
    p = k / n
    den = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / den
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return [round(max(0.0, centre - half), 6), round(min(1.0, centre + half), 6)]


def _rate(k: int, n: int) -> dict[str, Any]:
    return {"count": k, "of": n, "rate": round(k / n, 6) if n else None, "ci95": wilson_ci(k, n)}


def _kappa(pairs: list[tuple[str, str]]) -> float | None:
    n = len(pairs)
    if not n:
        return None
    po = sum(a == b for a, b in pairs) / n
    ca, cb = Counter(a for a, _ in pairs), Counter(b for _, b in pairs)
    pe = sum(ca[k] * cb[k] for k in set(ca) | set(cb)) / (n * n)
    return round((po - pe) / (1 - pe), 6) if pe < 1 else None


def _counted_own(origin: str) -> bool:
    return origin in {"own_contribution", "legacy_without_origin"}


def origin_metrics(rows: list[dict[str, Any]], auto_key: str = "auto_origin", gold_key: str = "gold_origin",
                   auto_ref_key: str = "auto_reference", gold_ref_key: str = "gold_reference") -> dict[str, Any]:
    """Machine (or gate-reviewed) origin against the independent review. Rows without a gold origin (empty, PENDING)
    are open. The dangerous error is a non-own process counted as own (referenced_work -> own_contribution): it enters
    the Phase-4 synthesis."""
    done = [r for r in rows if str(r.get(gold_key) or "") in ORIGINS]
    open_rows = len(rows) - len(done)
    labels_auto = ORIGINS + ["legacy_without_origin", "not_extracted"]
    confusion = {a: {g: 0 for g in ORIGINS} for a in labels_auto}
    for r in done:
        confusion.setdefault(str(r.get(auto_key)), {g: 0 for g in ORIGINS})[str(r[gold_key])] += 1
    confusion = {a: v for a, v in confusion.items() if sum(v.values()) or a in ORIGINS}
    pairs = [(str(r.get(auto_key)), str(r[gold_key])) for r in done if str(r.get(auto_key)) in ORIGINS]
    auto_own = [r for r in done if _counted_own(str(r.get(auto_key)))]
    gold_own = [r for r in done if r[gold_key] == "own_contribution"]
    gold_ref = [r for r in done if r[gold_key] == "referenced_work"]
    auto_ref = [r for r in done if r.get(auto_key) == "referenced_work"]
    m_own = sum(1 for r in done if _counted_own(str(r.get(auto_key))))
    g_own = len(gold_own)
    return {
        "n_reviewed": len(done), "n_open": open_rows,
        "confusion_auto_rows_gold_columns": confusion,
        "accuracy": round(sum(a == b for a, b in pairs) / len(pairs), 6) if pairs else None,
        "cohen_kappa": _kappa(pairs),
        # share of the processes the synthesis counts that are not the paper's own (the false positives of D41)
        "counted_own_but_not_own": _rate(sum(1 for r in auto_own if r[gold_key] != "own_contribution"), len(auto_own)),
        "referenced_work_counted_as_own": _rate(sum(1 for r in gold_ref if _counted_own(str(r.get(auto_key)))), len(gold_ref)),
        "referenced_work_among_counted_own": _rate(sum(1 for r in auto_own if r[gold_key] == "referenced_work"), len(auto_own)),
        "own_process_missed": _rate(sum(1 for r in gold_own if not _counted_own(str(r.get(auto_key)))), len(gold_own)),
        "missing_name_rate_auto": _rate(sum(1 for r in auto_ref if not str(r.get(auto_ref_key) or "").strip()), len(auto_ref)),
        "missing_name_rate_gold": _rate(sum(1 for r in gold_ref if not str(r.get(gold_ref_key) or "").strip()), len(gold_ref)),
        "phase4_own_process_count": {"pipeline": m_own, "after_independent_review": g_own, "delta": g_own - m_own,
                                     "relative_delta": round((g_own - m_own) / m_own, 6) if m_own else None},
    }


# ----------------------------------------------------------------------------------------------
# sheet
# ----------------------------------------------------------------------------------------------
def _atom_text(atoms: dict[str, dict[str, Any]], ids: list[str]) -> str:
    out = []
    for aid in ids:
        a = atoms.get(str(aid))
        if a:
            out.append(f"{aid} | S. {a.get('page') or ''} | {a.get('section_hint') or ''} :: {a.get('text') or ''}")
    return "\n".join(out)


def cmd_sheet(a: argparse.Namespace) -> None:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.worksheet.datavalidation import DataValidation
    run, out = Path(a.run_dir), Path(a.out_dir)
    machine_p = Path(a.rq2_master) if a.rq2_master else run / "09_phase3_rq2" / "phase3_rq2_process_master.jsonl"
    reviewed_p = Path(a.rq2_reviewed) if a.rq2_reviewed else run / "09_phase3_rq2" / "reviewed" / "phase3_rq2_process_master_CONTINUE.jsonl"
    atoms_p = Path(a.atoms) if a.atoms else run / "04_evidence_atoms_reviewed" / "phase2_evidence_atoms_CONTINUE.jsonl"
    if not machine_p.exists():
        raise SystemExit(f"RQ2-Master fehlt: {machine_p} (der Lauf muss Schritt 21, RQ2-Import, abgeschlossen haben)")
    wb_path = out / WORKBOOK
    if wb_path.exists() and not a.force:
        raise SystemExit(f"{wb_path} existiert (Review hat evtl. begonnen); --force zum Neubau")
    ids = [x.strip() for x in Path(a.ids_file).read_text(encoding="utf-8-sig").splitlines() if x.strip()]
    want = {prefix(x) for x in ids}
    machine = {prefix(r.get("record_id")): r for r in load_jsonl(machine_p) if prefix(r.get("record_id")) in want}
    reviewed = {prefix(r.get("record_id")): r for r in load_jsonl(reviewed_p) if prefix(r.get("record_id")) in want} if reviewed_p.exists() else {}
    atoms = {prefix(r.get("record_id")): {str(x.get("atom_id")): x for x in r.get("atoms") or []} for r in load_jsonl(atoms_p)
             if prefix(r.get("record_id")) in want}
    rows, key = [], {}
    for p in sorted(set(machine) | set(reviewed)):
        m_row, r_row = machine.get(p) or {}, reviewed.get(p) or {}
        m_inst = {_iid(m_row, x, i): x for i, x in enumerate(_instances(m_row), 1)}
        r_inst = {_iid(r_row, x, i): x for i, x in enumerate(_instances(r_row), 1)}
        for iid in sorted(set(m_inst) | set(r_inst)):
            inst = m_inst.get(iid) or r_inst[iid]
            ev = [str(x) for x in inst.get("evidence_atom_ids") or []]
            rows.append({"instance_id": iid, "record_id": (m_row or r_row).get("record_id"), "title": (m_row or r_row).get("title"),
                         "process_instance_type": inst.get("process_instance_type"), "instance_description": inst.get("instance_description"),
                         "evidence_atom_ids": ", ".join(ev), "evidence_text": _atom_text(atoms.get(p, {}), ev)})
            key[iid] = {"record_id": (m_row or r_row).get("record_id"),
                        "machine_origin": _origin(m_inst.get(iid), bool(m_row.get("rq2_instance_origin_required"))),
                        "machine_reference": (m_inst.get(iid) or {}).get("origin_reference"),
                        "gate_review_origin": _origin(r_inst.get(iid), bool(r_row.get("rq2_instance_origin_required"))) if reviewed else None,
                        "gate_review_reference": (r_inst.get(iid) or {}).get("origin_reference") if reviewed else None,
                        "request_prompt_version": m_row.get("rq2_request_prompt_version") or r_row.get("rq2_request_prompt_version")}
    rng = random.Random(a.seed)
    rng.shuffle(rows)
    out.mkdir(parents=True, exist_ok=True)
    (out / KEY).parent.mkdir(parents=True, exist_ok=True)
    meta = {"schema": SCHEMA, "created_utc": now(), "seed": a.seed, "ids_file": str(a.ids_file), "ids_sha256": sha256(Path(a.ids_file)),
            "papers_in_ids": len(want), "papers_with_rq2": len(set(machine) | set(reviewed)), "instances": len(rows),
            "rq2_master": str(machine_p), "rq2_master_sha256": sha256(machine_p),
            "rq2_reviewed": str(reviewed_p) if reviewed else None, "rq2_reviewed_sha256": sha256(reviewed_p) if reviewed else None}
    (out / KEY).write_text(json.dumps({**meta, "key": key}, indent=2, ensure_ascii=False), encoding="utf-8")
    wb = Workbook()
    ws = wb.active
    ws.title = "Anleitung"
    for line in GUIDE:
        ws.append([line])
    ws.column_dimensions["A"].width = 140
    ws["A1"].font = Font(bold=True, size=13)
    wr = wb.create_sheet("Instanzen")
    cols = ["nr", "instance_id", "record_id", "title", "process_instance_type", "instance_description", "evidence_atom_ids", "evidence_text",
            "reviewer_instance_origin", "reviewer_origin_reference", "reviewer_kommentar"]
    wr.append(cols)
    for i, r in enumerate(rows, 1):
        wr.append([i] + [r.get(c) for c in cols[1:8]] + ["", "", ""])
    for c in wr[1]:
        c.font = Font(bold=True)
    yellow = PatternFill("solid", fgColor="FFF2CC")
    for row in wr.iter_rows(min_row=2):
        for c in row:
            c.alignment = Alignment(wrap_text=True, vertical="top")
        for c in row[8:]:
            c.fill = yellow
    for col, width in zip("ABCDEFGHIJK", (5, 22, 16, 40, 20, 60, 16, 90, 24, 24, 40)):
        wr.column_dimensions[col].width = width
    wr.freeze_panes = "B2"
    if rows:
        dv = DataValidation(type="list", formula1='"' + ",".join(ORIGINS) + '"', allow_blank=True)
        wr.add_data_validation(dv)
        dv.add(f"I2:I{len(rows) + 1}")
    wm = wb.create_sheet("_meta")
    for k, v in meta.items():
        wm.append([k, json.dumps(v) if isinstance(v, (dict, list)) else v])
    wm.sheet_state = "hidden"
    wb.save(wb_path)
    print(f"{len(rows)} Instanzen aus {meta['papers_with_rq2']} von {len(want)} Papern -> {wb_path}")
    print(f"Schluessel (nicht oeffnen): {out / KEY}")


# ----------------------------------------------------------------------------------------------
# evaluate
# ----------------------------------------------------------------------------------------------
def read_review(path: Path) -> dict[str, dict[str, Any]]:
    from openpyxl import load_workbook
    ws = load_workbook(path, data_only=True)["Instanzen"]
    it = ws.iter_rows(values_only=True)
    head = [str(h or "") for h in next(it)]
    out = {}
    for vals in it:
        r = dict(zip(head, vals))
        if r.get("instance_id"):
            out[str(r["instance_id"])] = r
    return out


def cmd_evaluate(a: argparse.Namespace) -> None:
    out = Path(a.out_dir)
    key = json.loads((out / KEY).read_text(encoding="utf-8"))
    review = read_review(out / WORKBOOK)
    missing = sorted(set(key["key"]) - set(review))
    if missing:
        raise SystemExit(f"{len(missing)} Instanz(en) des Schluessels fehlen in der Review-Datei (Zeilen geloescht?): {missing[:5]}")
    rows = []
    for iid, k in key["key"].items():
        r = review[iid]
        gold = str(r.get("reviewer_instance_origin") or "").strip()
        rows.append({"instance_id": iid, "record_id": k["record_id"], "gold_origin": gold, "gold_reference": r.get("reviewer_origin_reference"),
                     "machine_origin": k["machine_origin"], "machine_reference": k["machine_reference"],
                     "gate_review_origin": k.get("gate_review_origin"), "gate_review_reference": k.get("gate_review_reference")})
    bad = sorted({x["gold_origin"] for x in rows if x["gold_origin"] and x["gold_origin"] not in ORIGINS})
    if bad:
        raise SystemExit(f"unbekannte Werte in reviewer_instance_origin: {bad} (erlaubt: {ORIGINS})")
    res = {"schema": SCHEMA, "created_utc": now(), "key_created_utc": key.get("created_utc"),
           "review_sha256": sha256(out / WORKBOOK), "instances": len(rows),
           "machine_vs_review": origin_metrics(rows, "machine_origin", "gold_origin", "machine_reference", "gold_reference")}
    if key.get("rq2_reviewed"):
        res["gate23_vs_review"] = origin_metrics([x for x in rows if x["gate_review_origin"] not in (None, "not_extracted")],
                                                 "gate_review_origin", "gold_origin", "gate_review_reference", "gold_reference")
    res["status"] = "OPEN" if res["machine_vs_review"]["n_open"] else "COMPLETE"
    (out / "D41_ORIGIN_RESULT.json").write_text(json.dumps(res, indent=2, ensure_ascii=False), encoding="utf-8")
    from openpyxl import Workbook
    wo = Workbook()
    ws = wo.active
    ws.title = "Instanzen"
    cols = list(rows[0].keys()) if rows else ["instance_id"]
    ws.append(cols)
    for x in rows:
        ws.append([x.get(c) for c in cols])
    wo.save(out / "D41_ORIGIN_RESULT.xlsx")
    m = res["machine_vs_review"]

    def fmt(r: dict[str, Any]) -> str:
        return f"{r['count']}/{r['of']}" + (f" = {r['rate']:.0%} (95 % CI {r['ci95'][0]:.0%}-{r['ci95'][1]:.0%})" if r["of"] else "")
    md = [f"# D41-Herkunft: Pipeline gegen unabhaengiges Review ({res['created_utc']})", "",
          f"Instanzen: {len(rows)}, bewertet: {m['n_reviewed']}, offen: {m['n_open']} -> Status **{res['status']}**.", "",
          "| Kennzahl | Maschine | nach Gate 23 |", "|---|---|---|"]
    g = res.get("gate23_vs_review")
    for label, k in (("Gezaehlt als eigen, laut Review nicht eigen", "counted_own_but_not_own"),
                     ("Zitierte Arbeit als eigen gezaehlt (von allen zitierten)", "referenced_work_counted_as_own"),
                     ("Eigener Prozess nicht gezaehlt (von allen eigenen)", "own_process_missed"),
                     ("referenced_work ohne Namen (Pipeline)", "missing_name_rate_auto"),
                     ("referenced_work ohne Namen (Review)", "missing_name_rate_gold")):
        md.append(f"| {label} | {fmt(m[k])} | {fmt(g[k]) if g else '-'} |")
    md += [f"| Uebereinstimmung / Cohen's kappa | {m['accuracy']} / {m['cohen_kappa']} | " + (f"{g['accuracy']} / {g['cohen_kappa']}" if g else "-") + " |",
           f"| Eigene Prozesse in Phase 4: Pipeline -> Review | {m['phase4_own_process_count']['pipeline']} -> {m['phase4_own_process_count']['after_independent_review']} "
           f"(Delta {m['phase4_own_process_count']['delta']}) | " + (f"{g['phase4_own_process_count']['pipeline']} -> {g['phase4_own_process_count']['after_independent_review']}" if g else "-") + " |",
           "", "## Konfusionsmatrix (Zeilen: Pipeline, Spalten: Review)", "", "| Pipeline \\ Review | " + " | ".join(ORIGINS) + " |",
           "|---|" + "---|" * len(ORIGINS)]
    for auto, cnt in m["confusion_auto_rows_gold_columns"].items():
        md.append(f"| {auto} | " + " | ".join(str(cnt[x]) for x in ORIGINS) + " |")
    md += ["", "Lesehilfe: Der gefaehrliche Fehler ist ein nicht eigener Prozess, der als eigen gezaehlt wird (erste Zeile): er geht in "
           "Matrizen, Pfade und Kanten von Phase 4 ein. Ein uebersehener eigener Prozess fehlt dort. Die Zahlen gelten fuer die "
           "Validierungspaper (Vollerhebung ihrer Instanzen), nicht fuer die Entwicklungsdaten."]
    (out / "D41_ORIGIN_RESULT.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    print("\n".join(md[:12]))


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("sheet", help="blinded review workbook for the validation papers")
    s.add_argument("--run-dir", required=True)
    s.add_argument("--ids-file", required=True, help="ids of the validation set (recall_check sample: recall_ids.txt)")
    s.add_argument("--out-dir", required=True)
    s.add_argument("--rq2-master", help="default: <run>/09_phase3_rq2/phase3_rq2_process_master.jsonl (machine answer)")
    s.add_argument("--rq2-reviewed", help="default: <run>/09_phase3_rq2/reviewed/phase3_rq2_process_master_CONTINUE.jsonl (after gate 23)")
    s.add_argument("--atoms", help="default: <run>/04_evidence_atoms_reviewed/phase2_evidence_atoms_CONTINUE.jsonl")
    s.add_argument("--seed", type=int, default=SEED)
    s.add_argument("--force", action="store_true")
    e = sub.add_parser("evaluate", help="compare the review with the sealed key")
    e.add_argument("--out-dir", required=True)
    a = ap.parse_args(argv)
    {"sheet": cmd_sheet, "evaluate": cmd_evaluate}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
