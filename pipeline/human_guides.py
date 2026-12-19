#!/usr/bin/env python3
"""Plain-language guidance for people (rc6).

The *_GUIDE.md files and review workbooks were written for an AI reviewer: column codes, rc
numbers, decision IDs. This module adds, for every review gate and checkpoint, what a person
checks, what they can choose, and what the pipeline then does on its own. It is shown

- as the first sheet "So_gehts" of every review workbook (slr_review.write_review_bundle), and
- at the top of the companion *_GUIDE.md (review_guides.render_guide).

Texts in German, short sentences, no internal codes beyond the column names a person types into.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

# Choices: (Eintrag in der Excel, was es bedeutet, was danach automatisch passiert)
_ACCEPT = ("ACCEPT", "Passt so.", "Der Record geht zum naechsten Schritt.")
_EXCLUDE = ("EXCLUDE + Begruendung, optional review_exclusion_category",
            "Record raus. Kategorie WISSENSCHAFTLICH (Standard) oder NUR_TESTLAUF.",
            "Der Record verlaesst den Lauf; die Kategorie steht in den Berichten (NUR_TESTLAUF zaehlt nicht als Studienausschluss).")
_COMMON_END = [
    "Gelbe Spalten ausfuellen, speichern, Excel schliessen, im Fenster [S] druecken.",
    "[A] uebernimmt offene Zeilen mit der automatischen Empfehlung (gilt nicht als menschliches Review).",
    "KI-gestuetzte Entscheidungen: reviewer_name = AI_ASSISTED:<Werkzeug>.",
    "Eine Nacharbeit (REEXTRACT) bricht den Lauf nicht ab: [R] im Fenster startet sie. Hoechstens zwei Nacharbeiten je Record, danach entscheidest du.",
]

# Pruefmassstab: the same standard for every reviewer, human or AI (Codex, Claude). Without it an
# exhaustive reviewer reports every known design limit as a new finding (pilot 24, audits 01-05).
STANDARD = [
    "Blockierend (REEXTRACT, MODIFY oder EXCLUDE noetig): falsches PDF; Text des Papers fehlt oder ist Zeichensalat; "
    "eine Entscheidung widerspricht dem Text; die automatische Evidenz-Pruefung meldet FAIL.",
    "Nicht blockierend, sondern gewollte Grenzen (im Paper als Limitation berichtet): Bilder werden nicht gelesen, nur "
    "Bildunterschriften; Beschriftungen innerhalb von Grafiken koennen fehlen; das Literaturverzeichnis ist keine Evidenz; "
    "Phase 2 Runde 1 sieht nur eine Stichprobe der Atome (Records, die bleiben, sehen in Runde 2 alle); bei Papers mit mehr "
    "als 120 Chunks waehlt die Semantik aus (fehlende Stellen werden nachgetragen, nicht beanstandet).",
    "Fehlt etwas Wichtiges, ist die Antwort eine Nacharbeit (REEXTRACT oder Nachtrag), nie der Ausschluss des Papers.",
    "REEXTRACT an den API-Gates (Phase 1, RQ1-RQ3) nur bei technischem Mangel der Antwort (review_rerun_params cause=...): dieselbe Anfrage geht noch einmal an das Modell, die Begruendung erreicht es nicht. Inhaltliche Fehler korrigierst du direkt: MODIFY mit reviewer_corrected_codes (mit Zellbeleg) oder EXCLUDE der Instanz.",
    "Inhaltliche Kodierfragen (Codebook) sind kein Pipeline-Fehler: im Review mit Begruendung entscheiden; sie werden fuer "
    "die Codebook-Entscheidung (J7, Freeze) gesammelt.",
]

# Warum so: the reasons behind each step, so that another reviewer or an AI reviewer does not
# report a deliberate rule as a defect.
IMAGES_WHY = ("Bilder werden nicht gelesen: Jede Kodierung braucht ein woertliches Zitat aus dem Paper, und ein Bild kann man "
              "nicht zitieren. Was ein Modell in ein Bild hineinliest, ist seine Deutung und schwankt zwischen Modellen und "
              "Laeufen. Was eine Abbildung zeigt, muss der Text des Papers selbst einfuehren. Bildunterschriften sind Text der "
              "Autoren und werden immer behalten, auch wenn der Text um sie herum verworfen wird.")
WHY: dict[str, list[str]] = {
    "phase1_master": ["Phase 1 sucht breit: Ein faelschlich behaltenes Paper kostet eine Volltextpruefung, ein faelschlich "
                      "ausgeschlossenes ist fuer das Review verloren. Deshalb schliesst das Modell automatisch nur EX1 aus."],
    "phase2_fulltext_chunks": [
        "Evidenz muss woertlich zitierbar sein; das kann nur Text.", IMAGES_WHY,
        "Beschriftungen innerhalb von Grafiken kommen oft als zerhackte Wortlisten aus dem PDF (Pilot: 00855) und werden "
        "nicht gebraucht.",
        "Das Literaturverzeichnis wird nicht gechunkt: Es ist keine Aussage des Papers; Zitate werden ueber GROBID getrennt verknuepft."],
    "phase2_semantic_candidates": [
        "Papers mit mehr als 120 Chunks werden je Forschungsfrage nach Relevanz vorsortiert (GPU-Zeit); mindestens eine Stelle "
        "je Seite bleibt, keine Luecke ueber 4 Chunks.",
        "Ein Nachtrag ist der sichere Weg, eine Stelle bis in jeden Prompt zu bringen: Nachgetragene Stellen sind geschuetzt."],
    "phase2_evidence_atoms": [
        "Die Modelle sehen nur Atome und waehlen nur deren IDs; Python setzt die Zitate woertlich ein. Was kein Atom ist, kann kein Beleg werden.",
        "Bis 180 Atome je Record; jedes Kandidatenfenster behaelt mindestens ein Atom, Nachtraege behalten alle. Die Grenze "
        "kuerzt Tiefe, keine ganzen Passagen."],
    "phase2_gate_master": [
        "Runde 1 nutzt eine Stichprobe der Atome, um API-Kosten zu sparen. Das ist vertretbar, weil du jeden Ausschluss hier "
        "pruefst und mit REEXTRACT eine Pruefung mit allen Atomen ausloest.",
        "Records, die bleiben, sehen in Runde 2 alle uebrigen Atome: Routen werden auf vollstaendiger Evidenz entschieden.",
        "round2_conflict braucht eine Person, weil Runde 2 eine Entscheidung aus Runde 1 zum Nachteil des Papers geaendert hat."],
    "phase3_rq1_extraction": [
        "Jedes RQ-Paket enthaelt alle freigegebenen Atome des Papers; es gibt keine Kappung mehr. Belege muessen aus diesen Atomen kommen.",
        "Phase 3 prueft nicht, ob das Paper zu einer RQ gehoert; das hat Phase 2 entschieden. Eine leere Route wird in 25b entfernt.",
        "Inhaltliche Fehler werden im Review korrigiert, nicht neu angefragt: Im Pilot ging dieselbe RQ2-Anfrage dreimal an die API und behob die Fehler nicht."],
    "phase3_merged_master": ["Nullbefunde werden sichtbar entschieden, damit keine Route still wegfaellt."],
    "phase3_cross_rq_bridge": [
        "Diese Stufe rechnet deterministisch aus geprueften Ergebnissen; ein Neulauf ohne geaenderte Eingabe ergibt dasselbe. "
        "Deshalb geht eine Korrektur an die Stufe, in der die Ursache liegt (review_rework_stage)."],
    "phase2_packets": ["Runde 1 ist eine Stichprobe (Kosten); dass trotzdem nichts Geschuetztes fehlt, prueft die Pipeline "
                       "automatisch. Fehlende Atome sind kein Befund: Records, die bleiben, bekommen sie in Runde 2.",
                       "Das Zeichenbudget (90.000) begrenzt nur die Stichprobe. Geschuetzte Atome gehen immer vollstaendig mit, auch ueber "
                       "dem Budget; erst ueber der Grenze von Runde 2 (300.000) stoppt der Export mit dem Record."],
    "phase3_packets": ["Keine Kappung: Das Paket enthaelt alle freigegebenen Atome der Route."],
    "retention": ["Ersetzt die manuelle Wortfolgen-Pruefung der Pakete (Pruefbericht 05)."],
    "round2": ["Runde 2 kostet nur fuer Records, die nach Runde 1 bleiben."],
}
for _k in ("phase3_rq2_extraction", "phase3_rq3_extraction"):
    WHY[_k] = WHY["phase3_rq1_extraction"]
for _k in ("phase3_shared_concept_vector", "phase4_rq1_concept_matrix", "phase4_rq2_intelligence_production_model",
           "phase4_rq3_field_evolution_map", "phase4_cross_rq_integration"):
    WHY[_k] = WHY["phase3_cross_rq_bridge"]

HUMAN_GUIDES: dict[str, dict[str, Any]] = {
    "phase1_master": {
        "title": "Phase 1: Titel, Keywords, Abstract",
        "about": "Bleibt das Paper im Rennen? Im Zweifel ja: Phase 1 sortiert nur klar Fremdes aus.",
        "check": ["Ist das Thema Cyber-Sicherheit mit Bezug zu Threat Intelligence (auch versteckt)?",
                  "Ausschluss nur, wenn es klar nicht passt (z. B. kein Cyber-Bezug)."],
        "choices": [_ACCEPT, _EXCLUDE,
                    ("REEXTRACT + review_rerun_params cause=missing_response|invalid_response|truncated_response|refusal|empty_response|packet_defect", "Die Antwort ist technisch defekt.",
                     "Dieselbe Phase-1-Anfrage geht noch einmal an die API; das Review oeffnet wieder. Inhaltlich falsch: selbst entscheiden (ACCEPT/EXCLUDE).")],
    },
    "phase2_fulltext_chunks": {
        "title": "Volltext: ist der Text des PDFs vollstaendig und richtig?",
        "about": "Hier pruefst du nur die Technik: richtiges PDF, lesbarer Text, alle Seiten. Inhaltlich wird spaeter entschieden.",
        "check": ["Richtiges PDF (Titel, DOI)?", "Text lesbar (kein Zeichensalat)?",
                  "Fehlt Text? Die Spalte reference_like_pages nennt Seiten, auf denen der Literaturfilter Text verworfen hat.",
                  "Abbildungen: Das Bild selbst zaehlt nicht als Evidenz, die Bildunterschrift schon (sie wird immer behalten). "
                  "Die Spalte captions_missing nennt Bild-/Tabellenunterschriften des PDFs, die nicht in den Chunks stehen (sollte leer sein)."],
        "choices": [_ACCEPT,
                    ("REEXTRACT + review_repair_action OCR_RETRY", "Text ist Zeichensalat.", "Das PDF wird per OCR neu gelesen."),
                    ("REEXTRACT + REMAP_PDF + review_pdf_path", "Falsches PDF.", "Das richtige PDF wird eingelesen."),
                    ("REEXTRACT + PROCESS_PAGES_NO_FILTER + review_page_ranges (z. B. 3; 13)",
                     "Auf diesen Seiten fehlt Text (z. B. Abbildungsunterschrift, Tabelle).",
                     "Das Dokument wird neu gechunkt, die genannten Seiten vollstaendig ohne Filter."),
                    ("REEXTRACT + PROCESS_SELECTED_PAGES + review_page_ranges", "Nur bestimmte Seiten gehoeren zum Paper.", "Nur diese Seiten werden gechunkt."),
                    ("REEXTRACT + PROCESS_FULL_DOCUMENT", "Langes Dokument (> 80 Seiten) vollstaendig lesen.", "Alle Seiten werden gechunkt."),
                    _EXCLUDE],
    },
    "phase2_semantic_candidates": {
        "title": "Semantik: hat die Suche die wichtigen Stellen gefunden?",
        "about": "Die GPU-Suche waehlt bei langen Papers bis zu 120 Stellen aus. Fehlt etwas Wichtiges, traegst du es nach.",
        "check": ["Sind die zentralen Passagen (Definitionen, Prozess, Entwicklung des Feldes) dabei?",
                  "Bei langen Papers: fehlen ganze Abschnitte?"],
        "choices": [_ACCEPT,
                    ("MODIFY + review_add_chunk_ids (z. B. C00025-C00034; C00040 oder ALL) + Begruendung",
                     "Diese Stellen fehlen.", "Die Stellen werden nachgetragen und sind bis in jeden Prompt geschuetzt."),
                    ("REEXTRACT (optional review_rerun_params protect=...)", "Auswahl unbrauchbar.",
                     "Wird automatisch zu MODIFY mit allen Chunks (oder den genannten); kein neuer Colab-Lauf."),
                    _EXCLUDE],
    },
    "phase2_evidence_atoms": {
        "title": "Evidenz-Atome: sind die Belegstellen vollstaendig?",
        "about": "Atome sind woertliche Textstuecke, die die Modelle sehen. Was hier fehlt, sieht kein Modell.",
        "check": ["Stehen die wichtigen Aussagen im Wortlaut in den Atomen (Flat-Datei filtern)?",
                  "Spalten candidate_windows_without_atom und protected_chunks_without_atom sollten 0 sein."],
        "choices": [_ACCEPT,
                    ("REEXTRACT (+ optional review_rerun_params)", "Es fehlen Belegstellen.",
                     "Die Atome dieses Records werden neu gebildet (ohne Angabe: alle Atome aller Stellen), die Folgeschritte neu gerechnet, das Review oeffnet wieder."),
                    ("review_rerun_params: max_atoms=400 | per_window=6 | protect=C00049,C00053 | full=true",
                     "Feinsteuerung der Nacharbeit.", "protect = diese Chunks behalten alle Atome.")],
    },
    "phase2_gate_master": {
        "title": "Phase 2: Volltext-Entscheidung",
        "about": "Das Modell hat entschieden: Einschluss (S0), Ausschluesse (EX2/EX3/EX8) und Routen A1 (RQ1), A2 (RQ2), B (RQ3). Es hat dabei schon in Runde 1 alle Atome gesehen.",
        "check": ["Stimmen Einschluss und Routen?", "Spalte review_flags: round2_conflict heisst, Runde 2 hat gegen das Paper entschieden - bitte selbst pruefen.",
                  "Ausschluss wirkt falsch? Eine neue Anfrage hilft nicht (gleiche Atome, gleiche Frage) - eine Person entscheidet mit OVERRIDE_KEEP."],
        "choices": [_ACCEPT,
                    ("MODIFY + review_disposition ANALYTIC_KEEP + review_analytic_routes + Begruendung", "Routen aendern, die das Modell-Gate stuetzt (z. B. A1 streichen).", "Wird so uebernommen."),
                    ("MODIFY + review_disposition OVERRIDE_KEEP + review_analytic_routes + Begruendung", "Eine Person nimmt den Record gegen die Modellbewertung auf (EX2/EX3, EX8, B mit einer Dimension). Nur mit Personenname oder als Author-Override, nie AI_ASSISTED.",
                     "Routen gelten; die Modellbewertung bleibt sichtbar; im Lauf als HUMAN_OVERRIDE gefuehrt und im Audit gezaehlt."),
                    ("REEXTRACT + review_rework_stage Atome 11", "Ursache: es fehlen Belegstellen.", "Atome werden neu gebildet, dann Phase 2 neu."),
                    ("REEXTRACT + review_rerun_params cause=...", "Nur bei technischem Mangel der Antwort (fehlend, abgeschnitten, ungueltig).", "Die Anfrage geht erneut an die API; das Review oeffnet wieder."),
                    _EXCLUDE],
    },
    "phase3_rq1_extraction": {
        "title": "RQ1: CTI-Definitionen",
        "about": "Je Paper die gefundenen Definitionen mit Belegen. Jede Zeile in den Instanz-Blaettern ist eine Definition.",
        "check": ["Ist es wirklich eine Definition von CTI (nicht von einer Plattform oder Ebene)?", "Stimmt die Herkunft (eigene, zitierte)?"],
        "choices": [_ACCEPT, ("MODIFY (Instanzblatt) + reviewer_corrected_codes", "Codes korrigieren (mit Zellbeleg).", "Wird uebernommen."),
                    ("REEXTRACT + review_rerun_params cause=missing_response|invalid_response|truncated_response|refusal|empty_response|packet_defect", "Nur bei technischem Mangel der Antwort.",
                     "Dieselbe Anfrage geht noch einmal an die API (ohne deine Begruendung); Review oeffnet wieder. Ohne cause wird REEXTRACT abgelehnt."),
                    ("REEXTRACT + review_rework_stage Atome 11", "Ursache: Belegstellen fehlen.", "Atome neu, danach alles bis hierher neu."),
                    _EXCLUDE],
    },
    "phase3_merged_master": {
        "title": "Zusammenfuehrung: Nullbefunde und Vollstaendigkeit",
        "about": "Hier siehst du je Record alle Routen; eine Route ohne Ergebnis (Nullbefund) muss entschieden werden.",
        "check": ["Nullbefund plausibel (das Paper sagt dazu wirklich nichts)?"],
        "choices": [("MODIFY + review_zero_result_action REMOVE_ROUTE", "Route ist leer, Route entfernen.", "Die Route faellt weg, die anderen bleiben."),
                    ("MODIFY + MANUAL_ACCEPT_ZERO", "Null ist richtig, Route bleibt.", "Wird so uebernommen."),
                    ("REEXTRACT + review_rework_stage (+ cause=... bei RQ1 18, RQ2 19, RQ3 20)", "Ursache in einer frueheren Stufe (Atome: fehlende Belege; RQ-Extraktion: nur technischer Mangel).",
                     "Automatische Nacharbeit dort, danach neu bis hierher.")],
    },
    "phase3_cross_rq_bridge": {
        "title": "Bruecken zwischen den RQs",
        "about": "Verbindungen zwischen Definition, Prozess und Feldentwicklung, je mit Evidenzstaerke.",
        "check": ["Ist die Bruecke durch das gemeinsame Atom bzw. die Relation getragen?"],
        "choices": [_ACCEPT, ("EXCLUDE (Blatt Bridges)", "Bruecke nicht getragen.", "Bruecke faellt weg."),
                    ("REEXTRACT + review_rework_stage (Atome 11, RQ1 18, RQ2 19, RQ3 20)", "Ursache liegt in einer frueheren Stufe.",
                     "Nacharbeit in dieser Stufe, danach automatisch neu bis hierher. Ohne Stufe ist REEXTRACT hier wirkungslos.")],
    },
}
for _k, _src in (("phase3_rq2_extraction", "RQ2: Prozessinstanzen (Create, Share, Use, Feedback)"),
                 ("phase3_rq3_extraction", "RQ3: Entwicklung des Feldes")):
    HUMAN_GUIDES[_k] = {**HUMAN_GUIDES["phase3_rq1_extraction"], "title": _src,
                        "about": "Je Paper die gefundenen Instanzen mit Belegen. Jede Zeile in den Instanz-Blaettern ist eine Instanz.",
                        "check": ["Ist die Instanz durch die zitierten Atome getragen?", "Bei RQ2: Rueckfluss (Feedback) wirklich genannt?",
                                  "Spalte cell_evidence: jeder codierte Wert der geprueften Felder hat einen Zellbeleg (Atom + context_stated oder "
                                  "analytically_derived mit basis). Spalte auto_corrections: Werte ohne Zellbeleg und RQ2-Relationen mit "
                                  "unzulaessigen Rollen (relations_removed_by_rule) hat die Pipeline entfernt. Zurueckholen nur mit MODIFY "
                                  "(reviewer_corrected_codes mit cell_evidence_add bzw. korrigierten Typen in process_relations).",
                                  "Spalte uncited_values: uebrige Werte (Akteure, Artefakte, Methoden ...) ohne Atom-Zitat in value_atoms. "
                                  "Sie bleiben stehen; pruefen und entweder zitieren (MODIFY mit value_atoms_add) oder den Wert korrigieren.",
                                  "Inhaltlich falsche Werte direkt mit MODIFY korrigieren; eine erneute Anfrage (REEXTRACT) behebt sie nicht."]}
for _k, _t in (("phase3_shared_concept_vector", "Gemeinsamer Konzeptvektor"), ("phase4_rq1_concept_matrix", "Synthese RQ1"),
               ("phase4_rq2_intelligence_production_model", "Synthese RQ2"), ("phase4_rq3_field_evolution_map", "Synthese RQ3"),
               ("phase4_cross_rq_integration", "Integration ueber alle RQs")):
    HUMAN_GUIDES[_k] = {**HUMAN_GUIDES["phase3_cross_rq_bridge"], "title": _t,
                        "about": "Deterministische Zusammenfassung aus gepruefter Evidenz. Ein Neulauf ergibt dasselbe; Korrekturen gehen an die Stufe, in der die Ursache liegt.",
                        "check": ["Passen die Zeilen zu den geprueften Ergebnissen aus Phase 3?"]}

# Checkpoints (read only; [C] weiter, [R] where a correction exists, [X] spaeter)
CHECKPOINTS: dict[str, dict[str, Any]] = {
    "phase1_packets": {"title": "Pruefpunkt 02: Phase-1-Anfragen vor dem API-Aufruf",
                       "about": "Nur ansehen: Titel, Abstracts, Prompts. Nichts ausfuellen.",
                       "check": ["Sind Abstracts vorhanden und richtig?"], "then": "[C] sendet die Anfragen an die API."},
    "document_abstracts": {"title": "Pruefpunkt 00e: Abstracts aus dem PDF",
                           "about": "Fuer Records ohne brauchbares Abstract wurde es aus dem PDF gelesen.",
                           "check": ["Passt das Abstract zum Paper?"],
                           "then": "Falsches Abstract: record_id in document_abstract_reject_ids.txt eintragen, speichern, [C] - Schritt 00d laeuft automatisch neu."},
    "phase2_packets": {"title": "Pruefpunkt 12b: Phase-2-Pakete (Runde 1)",
                       "about": "Runde 1 ist eine Stichprobe der Atome. Records, die bleiben, bekommen in Runde 2 automatisch alle uebrigen Atome.",
                       "check": ["retention_check: PASS (jedes geschuetzte Atom ist im Paket)", "missing_reason: excluded_earlier ist gewollt, missing_atoms_unexpected nicht.",
                                 "packet_over_budget = TRUE ist gewollt: Die geschuetzten Atome dieses Records (z. B. nach einer vollstaendigen Atom-Nacharbeit) "
                                 "sind allein groesser als das Budget der Stichprobe und gehen vollstaendig an die API."],
                       "then": "[C] sendet die Anfragen an die API."},
    "phase3_packets": {"title": "Pruefpunkt 17b: RQ-Pakete",
                       "about": "Jedes RQ-Paket enthaelt alle freigegebenen Atome seiner Route (keine Kappung mehr).",
                       "check": ["phase3_retention_check: PASS"], "then": "[C] sendet die Anfragen an die API."},
    "retention": {"title": "Automatische Evidenz-Pruefung",
                  "about": "Prueft vor jedem API-Aufruf, dass nichts Freigegebenes fehlt.",
                  "check": ["status PASS in jeder Zeile"], "then": "Bei FAIL stoppt der Lauf vor der API; das ist ein Programmfehler, kein Review-Fall."},
    "round2": {"title": "Phase 2, Runde 2: Nachlieferung",
               "about": "Welche Records Runde 2 bekommen haben und wie viele Atome nachgeliefert wurden.",
               "check": ["round2 = supplement (Nachlieferung) oder full_recheck (deine REEXTRACT-Entscheidung)."], "then": "Nur lesen."},
    "snowball": {"title": "Pruefpunkt 16s: Schneeballsuche",
                 "about": "Neue Kandidaten aus zitierten und zitierenden Arbeiten; Kostenschaetzung fuer Phase 1.",
                 "check": ["Blatt Summary: Anzahl und Kosten plausibel?", "Blatt Grey_review: graue Literatur aufnehmen?"],
                 "then": "Graue Literatur: Blatt Grey_review als cc_grey_decisions.csv speichern, dann [R] - die Welle rechnet automatisch neu."},
}


def human_key(path: str | Path, step_id: str | None) -> tuple[str, dict[str, Any]] | None:
    stem = Path(path).stem.lower()
    if step_id in HUMAN_GUIDES:
        return step_id, HUMAN_GUIDES[step_id]
    for pattern, key in (("retention_check", "retention"), ("phase2_round2", "round2"), ("phase2_packet_report", "phase2_packets"),
                         ("phase2_pdf_link_report", "phase2_packets"), ("phase1_normalized_records", "phase1_packets"),
                         ("_packet_report", "phase3_packets"), ("prepared_records", "phase3_packets"),
                         ("document_abstract", "document_abstracts"), ("cc_report", "snowball")):
        if pattern in stem:
            return key, CHECKPOINTS[key]
    return None


def human_block_markdown(path: str | Path, step_id: str | None) -> list[str]:
    found = human_key(path, step_id)
    if not found:
        return []
    key, g = found
    lines = ["## So geht's", "", f"**{g['title'].rstrip('.')}{'' if g['title'].endswith(('?', '!')) else '.'}** {g['about']}", "", "**Was du pruefst:**"]
    lines += [f"- {x}" for x in g.get("check") or []]
    if WHY.get(key):
        lines += ["", "**Warum so:**"] + [f"- {x}" for x in WHY[key]]
    if g.get("choices"):
        lines += ["", "**Was du waehlen kannst:**", "", "| Eintrag | Bedeutung | Was danach automatisch passiert |", "| --- | --- | --- |"]
        lines += [f"| {a} | {b} | {c} |" for a, b, c in g["choices"]]
        lines += [""] + [f"- {x}" for x in _COMMON_END]
    if g.get("then"):
        lines += ["", f"**Danach:** {g['then']}"]
    lines += ["", "**Pruefmassstab (fuer jede Person und jeden KI-Reviewer gleich):**"] + [f"- {x}" for x in STANDARD]
    return lines + ["", "---", ""]


def add_human_sheet(wb: Any, step_id: str) -> None:
    """First sheet 'So_gehts' of a review workbook (openpyxl Workbook)."""
    g = HUMAN_GUIDES.get(step_id)
    if not g:
        return
    from openpyxl.styles import Alignment, Font
    ws = wb.create_sheet("So_gehts", 0)
    ws.column_dimensions["A"].width = 46
    ws.column_dimensions["B"].width = 46
    ws.column_dimensions["C"].width = 62
    rows: list[tuple[str, str, str]] = [(g["title"], "", ""), (g["about"], "", ""), ("", "", ""), ("Was du pruefst", "", "")]
    rows += [("- " + x, "", "") for x in g.get("check") or []]
    if WHY.get(step_id):
        rows += [("", "", ""), ("Warum so", "", "")] + [("- " + x, "", "") for x in WHY[step_id]]
    rows += [("", "", ""), ("Eintrag in review_decisions", "Bedeutung", "Was danach automatisch passiert")]
    rows += list(g.get("choices") or [])
    rows += [("", "", "")] + [(x, "", "") for x in _COMMON_END]
    rows += [("", "", ""), ("Pruefmassstab (fuer jede Person und jeden KI-Reviewer gleich)", "", "")] + [("- " + x, "", "") for x in STANDARD]
    for r, (a, b, c) in enumerate(rows, start=1):
        for col, val in enumerate((a, b, c), start=1):
            cell = ws.cell(r, col, val)
            cell.alignment = Alignment(wrap_text=True, vertical="top")
        if a and not b and not c and len(a) > 60:
            ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=3)  # long explanations over the full width
        if r == 1 or a in {"Was du pruefst", "Eintrag in review_decisions", "Warum so"} or a.startswith("Pruefmassstab"):
            for col in (1, 2, 3):
                ws.cell(r, col).font = Font(bold=True, size=13 if r == 1 else 11)
    wb.active = 0
