#!/usr/bin/env python3
from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Iterable

from openpyxl import load_workbook

GUIDE_VERSION = "ctipedia_review_guide_v8_rc4"

EXCLUSION_CODES = {
    "EX1": "Non-Cyber Domain: Intelligence in einer anderen Domäne; kein Cyber-/Informationssicherheitsbezug.",
    "EX2": "No CTI Context: CTI/Threat Intelligence ist inhaltlich nicht substanziell, sondern Buzzword oder austauschbarer Hintergrund.",
    "EX3": "Pure Tech / Off-Topic: Security-Technik ohne CTI-Beitrag, z. B. reine IDS-/Malware-/Classifier-Arbeit ohne Intel-Kontext.",
    "EX4": "No Scholarly Contribution: nicht-wissenschaftlich bzw. nicht-authoritative Inhalte, Marketing, News, Editorial ohne belastbare Evidenz.",
    "EX5": "Duplicate: exakte Dublette. Die kanonische Zielpublikation muss erhalten bleiben.",
    "EX6": "Formal Criteria: z. B. falsche Sprache oder außerhalb des festgelegten Zeitraums.",
    "EX7": "Superseded: frühere Version durch spätere terminale/erweiterte Version ersetzt; Zielversion dokumentieren.",
    "EX8": "Insufficient Quality/Extractability for Deep Synthesis: S0 kann erfüllt sein, aber zu wenig Substanz für RQ1/RQ2; RQ3/B kann bestehen bleiben.",
    "EX9": "Not Accessible: kein nutzbarer Volltext verfügbar.",
}

COMMON_COLUMN_DESCRIPTIONS: dict[str, str] = {
    "record_id": "Kanonische, stabile Study-ID. Nicht ändern; sie verbindet alle Pipeline-Stufen.",
    "raw_id": "Quell-/BibTeX-Key oder historische Roh-ID; dient Identität und Provenienz.",
    "title": "Publikationstitel zur manuellen Orientierung.",
    "year": "Publikationsjahr aus den Metadaten.",
    "doi": "Normalisierte DOI, sofern vorhanden.",
    "step_id": "Review-Stufe, für die diese Entscheidung gilt.",
    "next_step": "Nächster Verarbeitungsschritt bei einer positiven Entscheidung.",
    "auto_continue_to_next_step": "Legacy-Feld aus älteren Bundles. In v5 nur read-only; wirksame Entscheidungen erfolgen über auto_recommendation/reviewer_action/author_override_action.",
    "auto_reason": "Begründung der automatischen Empfehlung. Nur lesen; gegen Evidenzberichte prüfen.",
    "reviewer_continue_to_next_step": "Veraltetes Legacy-Feld. Nicht verwenden; in v5 reviewer_action mit ACCEPT, MODIFY, REEXTRACT, EXCLUDE oder PENDING setzen.",
    "reviewer_reason": "Freitextbegründung. Bei Abweichung von der Automatik zwingend und evidenzbezogen ausfüllen.",
    "reviewer_name": "Name/Kürzel der prüfenden Person. Hat ein KI-Assistent die Entscheidung vorbereitet oder getroffen: AI_ASSISTED:<Werkzeug> (z. B. AI_ASSISTED:codex) – zählt nie als menschlicher Review, ein Routing-MODIFY wird AI_ASSISTED_MODIFIED. AUTO_ACCEPTED trägt nur [A] ein; damit ist kein MODIFY möglich.",
    "reviewer_timestamp": "Zeitpunkt der Prüfung, vorzugsweise ISO-8601, z. B. 2026-07-21T14:30:00+02:00.",
    "author_override_continue_to_next_step": "Veraltetes Legacy-Feld. Nicht verwenden; in v5 author_override_action setzen.",
    "author_override_reason": "Begründung des Author-Overrides; nur verwenden, wenn bewusst überstimmt wird.",
    "author_name": "Name/Kürzel der Person, die den finalen Override setzt.",
    "author_timestamp": "Zeitpunkt des Author-Overrides, vorzugsweise ISO-8601.",
    "screening__decision": "Phase-1-Modellentscheidung: include_candidate, maybe_fulltext oder exclude.",
    "screening__exclude_code": "Phase-1-Exklusionscode. In Phase 1 ist die einzige harte automatische Exklusion EX1; EX6 (Jahr) vergibt das formale Jahres-Gate vor Phase 1.",
    "routing__to_phase2": "Automatisches Phase-1-Routing in die Volltextstufe.",
    "routing__phase2_priority": "Priorität für Phase 2: high, medium oder low.",
    "routing__manual_review_needed": "Ob das Modell eine manuelle Prüfung verlangt.",
    "decision_rationale_auto": "Zusammengefasste automatische Begründung der Phase-1-Entscheidung.",
    "coverage_status": "PASS oder REVIEW_REQUIRED für Vollständigkeit/Abdeckung des Artefakts.",
    "coverage_reasons": "Konkrete Gründe für REVIEW_REQUIRED, z. B. Gruppen- oder Mittelteil-Shortfall.",
    "pdf_path": "Verwendeter lokaler PDF/XML-Pfad.",
    "pdf_match_method": "Wie der Volltext dem Record zugeordnet wurde, z. B. manual_map, existing_path oder Titelmatching.",
    "pdf_match_score": "Ähnlichkeits-/Sicherheitswert des automatischen Mappings; 1.0 ist ein exakter/gesetzter Treffer.",
    "pages_total": "Gesamtseitenzahl des Dokuments.",
    "pages_extracted": "Anzahl tatsächlich extrahierter Seiten.",
    "pages_with_text": "Seiten mit extrahierbarem Text.",
    "pages_with_nonreference_text": "Seiten mit Inhalt außerhalb des Literaturverzeichnisses.",
    "pages_chunked": "Seiten, aus denen Chunks erzeugt wurden.",
    "page_coverage_ratio": "Anteil der abgedeckten Seiten; niedrige Werte erfordern Ursachenprüfung.",
    "chunks_total": "Anzahl lokaler Volltext-Chunks für den Record.",
    "middle_chunks": "Chunks aus dem Dokumentmittelteil; wichtig gegen reine Intro/Conclusion-Verzerrung.",
    "reference_start_page": "Erkannter Beginn des Literaturverzeichnisses.",
    "container_status": "PASS oder REVIEW_REQUIRED für Bücher, Proceedings, Sammelbände oder verkettete Kapitel.",
    "container_signals": "Erkannte Strukturhinweise wie Inhaltsverzeichnis, mehrere Abstracts oder Referenzabschnitte.",
    "backend": "Verwendetes Extraktions- oder Retrieval-Backend.",
    "auto_continue": "Automatische record-basierte Fortsetzungsentscheidung des Erzeugungsschritts.",
    "auto_reason": "Automatische Begründung für Fortsetzung oder Stopp.",
    "chunk_id": "Eindeutige ID eines lokal gespeicherten Textchunks.",
    "source_chunk_id": "Ursprünglicher Chunk, aus dem ein Semantic Window oder Atom stammt.",
    "page": "1-basierte Quellseite im Volltext.",
    "section_hint": "Automatisch erkannter Abschnitt, z. B. abstract, definition_concepts, process_lifecycle, discussion.",
    "document_order": "Reihenfolge des Chunks im Dokument.",
    "document_quarter": "Dokumentviertel Q1–Q4; Q2/Q3 kennzeichnen den Mittelteil.",
    "is_first_page_anchor": "Chunk wurde als struktureller Anker aus den ersten Seiten aufgenommen.",
    "is_last_page_anchor": "Chunk wurde als struktureller Anker aus den letzten Seiten aufgenommen.",
    "previous_chunk_id": "Direkter Vorgängerchunk für Kontext.",
    "next_chunk_id": "Direkter Nachfolgerchunk für Kontext.",
    "char_len": "Zeichenlänge des Textartefakts.",
    "est_tokens": "Grobe Tokenschätzung.",
    "text_hash": "Hash zur Integritäts-/Duplikatprüfung des Chunktexts.",
    "text": "Exakter extrahierter Text. Nicht paraphrasiert; gegen PDF/XML prüfbar.",
    "chunks_scored": "Anzahl semantisch bewerteter Volltext-Chunks.",
    "query_families": "Anzahl aktiver RQ-/Audit-Abfragefamilien.",
    "candidates": "Anzahl ausgewählter Semantic Candidates/Windows.",
    "pages_selected": "Anzahl verschiedener Seiten mit ausgewählten Kandidaten.",
    "middle_candidates": "Kandidaten aus Q2/Q3 des Dokuments.",
    "first_anchor_candidate_ratio": "Anteil der Kandidaten aus den ersten Ankerseiten; hohe Konzentration kann eine Intro-Verzerrung anzeigen.",
    "group_candidate_counts": "Kandidatenzahlen je RQ-Gruppe: rq1, rq2, rq3, audit und support.",
    "group_rescue_shortfalls": "Nicht erfüllte Mindestabdeckung je RQ-Gruppe nach Rescue.",
    "middle_rescue_shortfalls": "Nicht erfüllte Mindestabdeckung im Dokumentmittelteil.",
    "post_cap_group_shortfalls": "Gruppenlücken nach Anwendung des finalen Kandidaten-Caps.",
    "post_cap_middle_shortfalls": "Mittelteil-Lücken nach Anwendung des Caps.",
    "dense_used": "Ob Dense Retrieval mit Embeddings tatsächlich verwendet wurde.",
    "retrieval_config_version": "Version der RQ-balancierten Retrieval-Konfiguration.",
    "retrieval_config_sha256": "Hash der Retrieval-Konfiguration für Reproduzierbarkeit.",
    "window_id": "ID des ausgewählten Semantic Window; normalerweise an einen Source Chunk gebunden.",
    "rq_hint": "Stärkste zugeordnete RQ-/Audit-Familie. Dies ist Retrieval-Hinweis, noch keine finale Codierung.",
    "matched_query_families": "Alle Query-Familien, über die der Chunk ausgewählt wurde, z. B. rq1_explicit_definition oder rq2_feedback.",
    "matched_query_ids": "Stabile IDs der konkret passenden Abfragen.",
    "matched_queries": "Abfragetexte, die den Kandidaten am stärksten stützen.",
    "score": "Finaler Retrieval-/Reranking-Score innerhalb des Records; nicht zwischen beliebigen Modellen absolut interpretieren.",
    "score_breakdown": "Lexical-, Dense-, Section-, Anchor-, Context- und Reranker-Anteile je Familie.",
    "selection_reasons": "Warum der Kandidat erhalten blieb, z. B. semantic_top_k, structural_anchor, group_minimum_rescue oder middle_document_rescue.",
    "atoms": "Anzahl erzeugter Evidence Atoms.",
    "source_candidate_windows": "Anzahl zugrunde liegender Semantic Candidates.",
    "group_counts": "Anzahl Atoms je rq1/rq2/rq3/audit/support/general.",
    "pages_with_atoms": "Anzahl verschiedener Seiten mit Atoms.",
    "middle_atoms": "Atoms aus Q2/Q3 des Dokuments.",
    "atom_id": "Record-lokale ID eines atomaren Evidenzsegments.",
    "source_window_id": "Semantic Window, aus dem das Atom extrahiert wurde.",
    "support_roles": "Rollen des Atoms, z. B. s0, exclusion, rq1_definition, rq2_creation oder rq3_field.",
    "semantic_query_types": "Query-Familien, die das Atom semantisch stützen.",
    "semantic_query_ids": "IDs der stützenden Queries.",
    "semantic_scores": "Zu den Query-Familien gehörende Scores.",
    "s0_pass": "Deterministisch: I0 Cyber-Kontext UND I1 CTI-Zentralität UND I2 Wissenschaftlichkeit.",
    "fulltext_gate__s0_pass": "Deterministischer S0-Mastergate: I0 ∧ I1 ∧ I2.",
    "fulltext_gate__exclude_code": "Phase-2-Code des Modells: EX1–EX4 (jeweils ein Kriterium I0–I2 nicht erfüllt), EX8 oder leer. EX5, EX6 und EX9 fallen vor dem Gate; EX7 entscheidet der Review (siehe S1_superseded). EX8 schließt B/RQ3 nicht automatisch aus.",
    "fulltext_gate__rq3_field_dimensions_detected": "Modellurteil: die RQ3-Dimensionen, die der Text für CTI explizit macht (Codebook E3). standards_platform_shift zählt zur thematischen, evaluation_benchmark_shift zur methodischen Dimension.",
    "fulltext_gate__rq3_cti_field_link": "Modellurteil: Bindung der RQ3-Relevanz an CTI; generic_cyber_only oder none = nicht CTI-gebunden, dann kein B.",
    "fulltext_gate__rq3_gate_level": "Abgeleitet nach Codebook E3 (nicht vom Modell): not_relevant, context_B (eine Dimension), core_B (zwei oder mehr), high_priority_B (zwei oder mehr bei Sekundärstudie, Standard/Format oder Benchmark).",
    "fulltext_gate__judgment_conflict": "Vom Import gesetzt: Der Exklusionscode des Modells widerspricht seinen eigenen Kriterien I0–I2 (z. B. EX3 bei I1=true). Weder Code noch Kriterium wurden übernommen; der Record steht auf MANUAL_PENDING und braucht deine Entscheidung (MODIFY mit Disposition/Routen oder EXCLUDE mit Code als Begründung). Die Originalantwort steht in model_output_raw.",
    "dropped_instance_count": "RQ3: Instanzen, die die Nachverarbeitung verworfen hat (no_cti_term_in_cited_atoms: kein Begriff aus cti_grounding in den zitierten Atoms; other_requires_note_v4: other ohne Notiz). Details in rq3_field_claim_downgrades. Die Regel ist deterministisch: REEXTRACT (gleiche Anfrage) ändert nichts. Bei Verdacht auf Fehlverwurf die Wortliste cti_grounding prüfen (Codeänderung, vor dem Lauf) oder fehlende Belege über review_rework_stage Atome 11 nachholen.",
    "dropped_instance_reasons": "Gründe der verworfenen RQ3-Instanzen.",
    "auto_removed_value_count": "RQ2/RQ3 (rc7, D30): Werte, die der Import entfernt hat, weil ihnen ein gültiger Zellbeleg (cell_evidence) fehlte. Welche, steht je Instanz in auto_corrections; zurückholen nur mit MODIFY und cell_evidence_add.",
    "relations_removed_by_rule_count": "RQ2 (rc7, D31): Relationen, deren Knotentypen zu keiner Rolle passen; aus dem Graphen entfernt, je Instanz in relations_removed_by_rule. Mit korrigierten Typen per MODIFY process_relations wiederherstellbar.",
    "audit_only_instance_count": "RQ2: Instanzen ohne Erstellung, Teilen, Nutzung oder Feedback (nur Input/Artefakt); sie stehen nur in rq2_audit_only_instances und zählen nicht als Prozessinstanz.",
    "uncited_value_count": "RQ2/RQ3 (rc7, D33): übrige Werte (Akteure, Artefakte, Methoden, Themen …) ohne Atom-Zitat in value_atoms. Sie bleiben stehen (kein automatisches Entfernen); prüfen und mit MODIFY + value_atoms_add zitieren oder den Wert korrigieren. Welche, steht je Instanz in uncited_values.",
    "value_atoms": "RQ2/RQ3 (rc7, D33): Atom-Zitate je Wert der übrigen Listenfelder (field, value, atom_ids). reviewer_added = vom Reviewer ergänzt.",
    "uncited_values": "RQ2/RQ3 (rc7, D33): codierte Werte der übrigen Listenfelder ohne gültiges Atom-Zitat; bleiben stehen, nur markiert.",
    "human_decision_required": "true, wenn die Pipeline nicht entscheiden konnte. Record-Zeile (Disposition MANUAL_PENDING): widersprüchliche Modellantwort oder S0 erfüllt ohne passende Route; ACCEPT ist dann nicht zulässig, MODIFY (review_disposition, review_analytic_routes) oder EXCLUDE mit Begründung. Definition_Instances: Die Textregeln haben die Aussage als CTI-Definition angenommen, das Modell nennt sie keine Definition (model_class_conflict); ACCEPT oder EXCLUDE mit Begründung. [A] lässt diese Zeilen offen.",
    "fulltext_gate__S4_secondary_study": "Modell-Flag (Protokoll S4): Survey, Review, Mapping-Studie oder SoK. Eine Sekundärstudie gehört nur mit ihrer eigenen neuen CTI-Definition in A1; zitierte oder übernommene Definitionen reichen nicht.",
    "fulltext_gate__rq1_definition_substance": "Modellurteil RQ1: eligible, wenn mindestens eine Aussage das Definitions-Gate besteht. Eine Ebenen-Typologie (strategic/operational/tactical/technical) allein ist keine Definition (Codebook rc3).",
    "fulltext_gate__rq1_gate_level": "not_eligible | weak | deep_A1 | strong_A1; A1 nur mit deep_A1 oder strong_A1.",
    "review_flags": "Hinweise der Pipeline zur Prüfung, z. B. S4_secondary_study_in_A1 (Sekundärstudie in A1: nur mit eigener neuer Definition behalten).",
    "rejected_candidate_id": "ID eines verworfenen RQ1-Definitionskandidaten (record_id:R001).",
    "rejection_reason": "Erster Verwerfungsgrund (Reihenfolge der Prüfungen).",
    "rejection_reasons": "Alle Verwerfungsgründe des Kandidaten, z. B. level_typology_not_cti_definition, cell_provenance_invalid, no_cti_definition_predication, tool_or_platform_is_definition_target.",
    "candidate_statement_type_deterministic": "Klasse nach den deterministischen Textregeln (maßgeblich); das Modell gibt nur einen Hinweis.",
    "model_candidate_statement_type": "Statement-Typ, den das Modell vergeben hat (nur Hinweis).",
    "model_class_conflict": "Das Modell nennt die angenommene Aussage keine CTI-Definition (z. B. intelligence_definition_applied_to_cti). Kein Veto: Person entscheidet ACCEPT oder EXCLUDE mit Begründung.",
    "cti_abbreviation_resolution": "Das Paper führt ein eigenes Kürzel für einen CTI-Namen ein (z. B. „threat intelligence (TI)“); Quelle und Seite der Einführung. Der Wortlaut bleibt unverändert.",
    "cell_evidence_derived": "Zellbelege, die als codierte Abwesenheit (none, none_stated, unspecified) mit support_status absent ergänzt wurden; positive Werte werden nie ergänzt.",
    "cell_provenance_errors": "Codierte Werte ohne Zellbeleg (M4). Wiederherstellen nur mit Beleg über cell_evidence_add.",
    "rejected_candidate_count": "Anzahl verworfener Definitionskandidaten des Records (Blatt Rejected_Definitions).",
    "rejected_candidate_reasons": "Alle Verwerfungsgründe der Kandidaten des Records.",
    "model_class_conflict_count": "Angenommene Definitionen, die das Modell anders klassifiziert hat; brauchen eine Entscheidung im Blatt Definition_Instances.",
    "rq1_definition_status": "Merge: definitions | no_definition (A1 ohne angenommene Definition, Route wird adjudiziert) | not_routed | Status eines fehlenden Ergebnisses.",
    "rq2_synthesis_status": "rc9 (D41, Re-Audit N03): own_process = mindestens ein eigener Prozess (zaehlt in der RQ2-Synthese); no_own_process = Instanzen extrahiert, aber alle referenced_work, background_description oder unclear: kein eigener Prozessbeitrag, kein technisches Nullergebnis (Liste phase3_rq2_no_own_process_ledger.xlsx; nur A2: nicht in der Integration, Grund rq2_no_own_process). Sonst der Merge-Status der Spur. Ist die Herkunft falsch, in der RQ2-Pruefung (Gate 23) instance_origin korrigieren.",
    "rq2_own_process_count": "rc9 (D41): Anzahl eigener Prozessinstanzen (instance_origin = own_contribution); nur sie gehen in Phase 4, Bruecken und Konzeptvektoren. process_instance_count zaehlt alle extrahierten Instanzen.",
    "own_process_instance_count": "rc9 (D41): Anzahl eigener Prozessinstanzen (instance_origin = own_contribution); nur sie gehen in die RQ2-Synthese. process_instance_count zaehlt alle.",
    "rq2_non_own_process_count": "rc9 (D41): Instanzen mit referenced_work, background_description oder unclear; gelistet in rq2_non_own_process_instances.xlsx, nicht gezaehlt.",
    "rq2_instance_origin_required": "Re-Audit N01: true = die RQ2-Antwort gehoert zu einer rc9-Anfrage; eine Instanz ohne instance_origin zaehlt dann nie als eigener Prozess (der Import stellt eine solche Antwort in Quarantaene). false = Altdaten vor rc9.",
    "rq2_request_prompt_version": "Re-Audit N01: Prompt-Version der Anfrage, auf die die RQ2-Antwort antwortet (aus der Batch-Anfragedatei).",
    "secondary_study_flag_conflict": "Phase 2 (S4) und RQ3 (is_secondary_study) beurteilen das Paper unterschiedlich als Sekundärstudie; S4 entscheidet über A1 – prüfen.",
    "fulltext_gate__S1_superseded": "Modell-Flag: Der Volltext zeigt, dass eine spätere, erweiterte Version dieses Paper ersetzt. Bei true prüfen, ob die spätere Version im Korpus ist; dann EXCLUDE mit Begründung „EX7: ersetzt durch <record_id>“.",
    "fulltext_gate__confidence": "HIGH, MEDIUM oder LOW gemäß Evidenzstärke.",
    "routing__to_a1_rq1_definition_corpus": "A1-Routing: codierbare Definition/Conceptualization für RQ1.",
    "routing__to_a2_rq2_process_corpus": "A2-Routing: substanzielle Prozessinstanz für RQ2.",
    "routing__to_b_rq3_field_mapping_corpus": "B-Routing: CTI-Feldentwicklung/Methoden/Trends/Standards für RQ3.",
    "fulltext_gate__rq2_creation_signal": "Explizite Evidenz für CTI-Erzeugung/Collection/Processing/Analysis/Production.",
    "fulltext_gate__rq2_sharing_signal": "Explizite Evidenz für Sharing/Dissemination/Exchange.",
    "fulltext_gate__rq2_usage_signal": "Explizite Evidenz für Nutzung, Entscheidung oder defensive Aktion.",
    "fulltext_gate__rq2_feedback_signal": "Explizite Rückkopplung in Anforderungen, Artefakte, Regeln, Modelle oder Prozesse; Evaluation allein reicht nicht.",
    "packet_status": "Status des API-Evidenzpakets; REVIEW_REQUIRED/Fehler vor API-Submit klären.",
    "atoms_available": "Alle verfügbaren Atoms für den Record.",
    "track_atoms_available": "Für den jeweiligen RQ-Track verfügbare Atoms.",
    "atoms_in_packet": "Tatsächlich in das API-Paket übernommene Atoms.",
    "packet_chars": "Zeichenumfang des Pakets; dient Budget- und Trunkierungsprüfung.",
    "rq1_status": "RQ1-Review: OK (mindestens eine angenommene Definition), NO_DEFINITION (nur Lineage-/Boundary-Instanzen; Route wird im Merge-Review adjudiziert) oder ZERO. Im Merge: extracted, routed_zero_instances, not_routed, review_excluded, missing_response oder invalid_response.",
    "rq2_status": "RQ2-Extraktionsstatus.",
    "rq3_status": "RQ3-Extraktionsstatus.",
    "definition_instance_ids": "IDs aller codierten RQ1-Definitionen des Records.",
    "lineage_instance_ids": "IDs von Intelligence-Lineage-Claims.",
    "boundary_concept_instance_ids": "IDs von RQ1-Abgrenzungsinstanzen.",
    "process_instance_ids": "IDs codierter RQ2-Prozessinstanzen.",
    "pathway_types": "v4 semantische RQ2-Pfade: creation_only, sharing_only, usage_only, creation_sharing, sharing_usage, creation_usage, co_present_csu_unlinked, integrated_csu_verified, learning_loop_verified oder partial_or_other.",
    "evolution_instance_ids": "IDs codierter RQ3-Feldentwicklungsinstanzen.",
    "maturity_signals": "Evidenzgestützte Reife-/Entwicklungssignale des Feldes.",
    "evidence_atom_ids": "Atom-IDs, auf die sich Codierung/Synthese stützt. Sie müssen im Record existieren.",
    "cross_rq_bridge_count": "Anzahl evidenzbasierter Verbindungen zwischen RQ1, RQ2 und RQ3.",
    "concept_vector": "Gemeinsamer CTI-Konzeptvektor über die drei RQs.",
    "pipeline_continue": "Ergebnis eines vorherigen Review-Gates; false bedeutet bereits gestoppt.",
    "pipeline_stop_reason": "Begründung des vorherigen Stops.",
}


COMMON_COLUMN_DESCRIPTIONS.update({
    "venue": "Publikationsort bzw. Journal/Conference/Publisher aus den Metadaten.",
    "S1_cyber_context": "Cyber-Kontext im Title/Keyword/Abstract-Screening.",
    "S2_cti_signal": "Stärke und Art des CTI-/Threat-Intelligence-Signals.",
    "S3_cti_centrality_tka": "Zentralität von CTI im Paper: Kernthema, substanzieller Bestandteil, peripher oder nur Buzzword.",
    "S4_document_scholarliness": "Wissenschaftlichkeit bzw. authoritative Grey Literature; deterministisch aus dem Source Type, nicht vom Modell.",
    "S5_study_nature_guess": "Vermuteter Studientyp auf Basis der Metadaten.",
    "S6_secondary_study_guess": "Kennzeichnet Survey/Review/Mapping als möglichen RQ3-Sekundärbeitrag.",
    "S7_hidden_cti_flag": "Hidden CTI nach Protokoll S2: Der Record beschreibt CTI-Arbeit (S2_cti_signal, zentral oder substanziell), aber der Titel nennt CTI nicht (Liste cti_names_in_title). Abgeleitet, nicht vom Modell. Kein CTI-Begriff in Titel, Keywords und Abstract: cti_terminology=functional_cti_without_term.",
    "S8_standards_format_flag": "Kennzeichnet Standards-/Formatbezug wie STIX, TAXII, MISP, OpenIOC oder CybOX.",
    "decision": "Phase-1-Screeningentscheidung des Modells.",
    "exclude_code": "Exklusionscode. In Phase 1 ist die einzige automatische harte Exklusion EX1; EX6 (Jahr) vergibt das formale Jahres-Gate vor Phase 1.",
    "confidence": "Evidenzsicherheit der automatischen Codierung.",
    "to_phase2": "Ob der Record nach Phase 1 in die Volltextstufe geroutet wird; folgt deterministisch aus decision.",
    "phase2_priority": "Bearbeitungspriorität in Phase 2.",
    "manual_review_needed": "Zeigt an, ob ein menschlicher Review wegen Ambiguität erforderlich ist.",
    "manual_review_reason": "Kontrollierte Gründe für den manuellen Review.",
    "include_strength": "Stärke des positiven Inclusion-Signals.",
    "rq1_definition_hint": "Nichtbindender Hinweis auf mögliche Definition-/Conceptualization-Substanz für RQ1.",
    "rq2_process_hint": "Nichtbindender Hinweis auf mögliche Create/Share/Use/Feedback-Prozesssubstanz für RQ2.",
    "rq3_trends_hint": "Nichtbindender Hinweis auf Feldtrend-/Methoden-/AI/ML/LLM-Relevanz für RQ3.",
    "cti_role": "Rolle von CTI im Paper, getrennt von bloßer Terminologie.",
    "cti_terminology": "Verwendete CTI-/Intelligence-Terminologie oder funktionaler CTI-Bezug.",
    "analytical_unit": "Zu screenende Einheit: Paper/Artikel, Kapitel, Container oder unklar.",
    "container_issue": "Möglicher Sammelband-/Proceedings-/Handbook-/Kapitelkonflikt.",
    "requires_chapter_level_screening": "Ob statt des Gesamtcontainers einzelne Kapitel gescreent werden müssen.",
    "parent_child_action": "Empfohlene Behandlung von Parent-/Child-Dokumenten.",
    "publication_type": "Normalisierter Publikationstyp.",
    "peer_review_status": "Wahrscheinlicher Peer-Review-Status.",
    "evidence_tier": "Evidenz-/Quellenstufe von peer-reviewed bis nichtwissenschaftlich.",
    "source_authority_class": "Quellenautorität: wissenschaftlich, primär-authoritative Grey, Kontextquelle usw.",
    "needs_authority_review": "Ob die Autorität/Scholarliness manuell geprüft werden muss.",
    "source_type_confidence": "Sicherheit der Source-Type-Klassifikation.",
    "source_type_evidence": "Metadatenbelege für Source Type und Autorität.",
    "source_type_notes": "Zusätzliche automatische Hinweise zur Quellenklassifikation.",
    "cti_centrality_score": "Deterministischer Score 0–1 für CTI-Zentralität.",
    "rq1_definition_score": "Deterministischer Score 0–1 für RQ1-Signal.",
    "rq2_process_score": "Deterministischer Score 0–1 für RQ2-Signal.",
    "rq3_mapping_score": "Deterministischer Score 0–1 für RQ3-Signal.",
    "data_source_only_score": "Score 0–1 dafür, dass CTI nur als austauschbare Datenquelle verwendet wird.",
    "background_only_score": "Score 0–1 dafür, dass CTI nur Hintergrund/Buzzword ist.",
    "pure_tech_score": "Score 0–1 für reine technische Security-Arbeit ohne CTI-Substanz.",
    "phase1_screening_spans": "Exakte Title-/Keyword-/Abstract-Spans, die die Phase-1-Entscheidung stützen.",
    "phase1_scope": "Guardrail-Hinweis, dass Phase 1 nur Metadaten und noch keinen Volltext nutzt.",
    "soft_exclusion_pressure": "Nichtterminale Warnsignale; dürfen in Phase 1 nicht automatisch ausschließen.",
    "phase1_evidence_sufficiency": "Stärke der verfügbaren Metadatenevidenz.",
    "evidence_title": "Exakter Titelausschnitt als Beleg.",
    "evidence_keywords": "Ausgewählte Keyword-Belege.",
    "evidence_abstract": "Ausgewählte Abstract-Belege.",
    "notes": "Automatische Hinweise; nur lesen, sofern die Datei keine explizite editierbare Notes-Spalte ausweist.",
    "validation_warnings": "Schema-/Guardrail-Warnungen nach Import.",
    "phase1_model": "Verwendetes Modell für Phase 1.",
    "phase1_service_tier": "Verwendeter API-Service-Tier.",
    "phase1_prompt_version": "Version des Phase-1-Prompts.",
    "phase1_timestamp_utc": "Zeitpunkt der Phase-1-Auswertung in UTC.",
})


COMMON_COLUMN_DESCRIPTIONS.update({
    "review_action": "Manuelle Auflösung eines Identity-Konflikts.",
    "review_record_id": "Kanonische Ziel-record_id für review_action=map_existing.",
    "review_notes": "Manuelle Begründung, Quellenvergleich oder Verweis auf Zielrecord/EX-Entscheidung.",
    "review_final_ex_code": "Finaler normalisierter Exklusionscode für eine manuelle Adjudikation.",
    "bib_key": "Eindeutiger Citation Key des BibTeX-Eintrags.",
    "bib_order": "Position des Eintrags in der aktuellen BIB-Datei.",
    "candidate_record_ids": "Bestehende kanonische Records, die als mögliche Identitätsziele gefunden wurden.",
    "candidate_details": "Metadaten der möglichen Identitätsziele zur manuellen Gegenprüfung.",
    "match_method": "Identitäts-/Matchingmethode, z. B. raw_id_exact, doi_exact oder ambiguous_exact_identity.",
    "detected_ex_codes": "Alle aus der Quellnotiz erkannten EX-Codes.",
    "manual_ex_raw": "Unveränderte manuelle Exklusionsnotiz aus der Quell-Todo-Datei.",
    "manual_ex_code_final": "Aktuell automatisch oder manuell aufgelöster EX-Code.",
    "terminal_manual_exclusion": "true für terminale EX1–EX7/EX9.",
    "nonterminal_manual_restriction": "true für EX8; Deep Synthesis kann beschränkt sein, RQ3/B aber bestehen.",
    "supersession_or_duplicate_targets": "Kanonische Zielrecords bei EX5/EX7, sofern erkannt.",
    "review_required": "Ob die Zeile vor Phase 1 manuell aufgelöst werden muss.",
    "review_status": "Status der automatischen/manuellen Adjudikation.",
    "definition_instance_id": "Stabile ID einer einzelnen codierten CTI-Definition.",
    "is_primary": "Kennzeichnet die Definition, auf die sich das Paper primär stützt.",
    "definition_text": "Kurzer, exakter definitorischer Textauszug.",
    "definition_type": "Legacy-Feld aus älteren Runs. In v4 nicht zur fachlichen Interpretation verwenden; v4 trennt definition_explicitness und definition_provenance.",
    "definition_explicitness": "v4: explicit oder strong_implicit. Beschreibt, ob die Konzeptualisierung ausdrücklich definiert oder nur als starke implizite Definition zugelassen wurde.",
    "definition_provenance": "v4 Herkunft der Definition: current_paper_statement, cited_source, composite_synthesis oder unresolved.",
    "definition_family_id": "Kandidaten-ID einer genealogisch zusammengehörigen Definition; dient der Trennung von Definitionsinstanzen und eindeutigen Definitionsfamilien.",
    "cell_evidence": "v4 Evidenz pro codiertem Wert mit Dimension, Wert, support_status und Evidence-Atom-IDs.",
    "source_reported_levels": "Vom Quelltext ausdrücklich berichtete CTI-Level/-Typen; technical bleibt erhalten, wenn die Quelle es als Level/Typ/Kategorie bezeichnet.",
    "derived_level_projection": "Separat abgeleitete T/O/S-Projektion; darf source_reported_levels nicht überschreiben.",
    "definition_gate_reason": "v4 Gate-Grund: explicit_definition oder ein starker impliziter Object+Substanz-Pfad; der alte 2-of-4-Wert ist nur Audit und kein Zulassungsgate. Explizit (rc2/N8) = Definitionsverb (is defined as, refers to, means, denotes, is understood/described as …) oder Kopula mit nominalem Oberbegriff (CTI is knowledge/information/the process …); 'is important', 'is used to', 'comprises' sind nicht explizit.",
    "core_elements_present_count": "Legacy 2-of-4-Auditzahl für Object/Form/Purpose/Scope (0–4); in v4 nicht entscheidungswirksam.",
    "evidence_quote": "Deterministisch materialisiertes exaktes Quellzitat.",
    "A1_object": "Was CTI ist: Daten, Information, Wissen, Produkt, Prozess, Capability, System oder Repräsentation.",
    "A2_form": "Form des CTI-Artefakts, z. B. IOC, TTP, Report, Feed, Regel, Graph oder strukturiertes Objekt.",
    "A3_subject": "Gegenstand von CTI, z. B. Akteur, Kampagne, Malware, Vulnerability, Infrastruktur oder Verhalten.",
    "A4_purpose": "Zweck von CTI, z. B. Detection, Response, Hunting, Priorisierung, Entscheidung oder Forecasting.",
    "A5_consumer": "Adressat/Konsument des CTI-Artefakts oder der Capability.",
    "A6_process_link": "v4 kanonischer Prozessbezug: collection, processing, analysis, production, dissemination_sharing, application_use oder feedback_learning.",
    "A7_scope": "Domänen-, Organisations-, Sektor-, strategischer/taktischer oder Governance-Kontext.",
    "A8_sources": "Daten-/Informationsquellen, aus denen CTI erzeugt wird.",
    "A9_quality": "Explizit genannte Qualitätsdimensionen wie timely, relevant, accurate, contextualized oder provenance. confidence_uncertainty (rc2) = ausgewiesene Gewissheit/Konfidenz/Unsicherheit der Intelligence selbst; Vertrauen in die Quelle bleibt trusted.",
    "other_notes": "rc2: Pflichtnotiz zu jedem Escape-Wert other (Achse, kurze Beschreibung in den Worten der Quelle, Evidence-Atom-IDs). Grundlage des J7-Other-Rate-Audits; nicht löschen, sondern prüfen, ob wirklich kein vorhandener Wert passt.",
    "other_audit_flags": "rc2: automatisch gesetzte Hinweise, z. B. other_without_note:A9_quality. Ein other ohne Notiz zählt im J7-Audit, liefert aber keine Substanz für das implizite Definitions-Gate.",
    "A10_actionability": "Ob Actionability explizit, implizit oder nicht vorhanden ist.",
    "A11_temporality": "Zeitbezug: predictive, current/near-real-time, retrospective oder unspecified.",
    "A12_level": "Legacy-/Projektionsfeld. In v4 quellenberichtete Level stehen separat in source_reported_levels; derived_level_projection ist davon getrennt.",
    "A13_boundary": "Explizite Abgrenzung von CTI zu Daten, Analytics, Competitive Intelligence, OSINT oder Indicators-only.",
    "intelligence_meaning": "Explizite/implizite Bedeutung von Intelligence, z. B. judgment, contextualized knowledge, decision support, product/process/capability.",
    "process_instance_id": "Stabile ID einer einzelnen RQ2-Prozessinstanz.",
    "process_instance_type": "Typ der Prozessinstanz bzw. des beschriebenen Workflows/Modells.",
    "process_scope": "Geltungsbereich der Prozessinstanz.",
    "domains_present": "Welche Prozessdomänen Creation, Sharing, Usage und Feedback explizit vorhanden sind.",
    "pathway_type": "v4 semantischer Prozesspfad, z. B. creation_only, creation_sharing, co_present_csu_unlinked, integrated_csu_verified oder learning_loop_verified.",
    "process_completeness": "Abdeckungsgrad der Create/Share/Use/Feedback-Kette.",
    "intelligence_transformation_claim": "Expliziter Claim, wodurch Daten/Information zu Intelligence werden.",
    "transformation_modes": "Mechanismen wie Kontextualisierung, Analyse, Validierung, Judgment oder Automation.",
    "structural_elements_present": "Explizit vorhandene Trigger, Inputs, Aktivitäten, Artefakte, Akteure, Mechanismen, Governance, Barrieren, Outcomes oder Feedback.",
    "triggers": "Auslöser der CTI-Erzeugung oder Prozessinstanz.",
    "input_sources": "Eingangsquellen des Prozesses.",
    "transformation_activities": "Verarbeitungsschritte von Collection bis Production/Packaging.",
    "artifacts": "Erzeugte oder geteilte CTI-Artefakte.",
    "actors": "Akteure/Rollen im Prozess.",
    "sharing_mechanisms": "Technische/organisatorische Kanäle für Austausch und Dissemination.",
    "governance_conditions": "Trust, Access Control, TLP, Privacy, Agreements, Provenance oder Quality Control.",
    "barriers": "Explizite Hindernisse für Creation, Sharing oder Usage.",
    "usage_contexts": "Kontexte, in denen CTI verwendet wird.",
    "decisions_actions": "Aus CTI folgende Entscheidungen oder defensive Aktionen.",
    "outcomes": "Explizit behauptete oder gemessene Ergebnisse des CTI-Einsatzes.",
    "instance_origin": "rc9 (D41): Herkunft der Prozessinstanz. own_contribution = Prozess, den das Paper selbst vorschlaegt, baut, beobachtet, befragt oder evaluiert (zaehlt in der RQ2-Synthese); referenced_work = Prozess eines zitierten Systems, Modells oder einer zitierten Studie, auch die Systeme, die ein Review beschreibt (zaehlt nicht, eigene Liste rq2_referenced_works); background_description = allgemeine Beschreibung von CTI oder eines Prozesstyps ohne konkrete Quelle (zaehlt nicht); unclear = nicht entscheidbar (zaehlt nicht). Bei falscher Herkunft MODIFY mit reviewer_corrected_codes, z. B. {\"instance_origin\": \"referenced_work\", \"origin_reference\": \"Name des Systems\"}.",
    "origin_reference": "rc9 (D41): bei referenced_work der Name des zitierten Systems, Modells oder der Studie, wie das Paper ihn nennt (fuer die Zusammenfassung gleicher Quellen); sonst leer.",
    "claimed_benefits": "rc8 (D34): Nutzen, den das Paper fuer sein eigenes Artefakt, seine Methode oder seinen Prozess behauptet (auch erwartet, auch nur in Abstract/Einleitung/Fazit); gleiche Werte wie outcomes, aber kein beobachteter Effekt. Allgemeiner Nutzen von CTI gehoert nicht hierher.",
    "feedback_sources": "Quelle eines Rückflusses, z. B. Detection Results, False Positives, Incidents oder Consumer Feedback.",
    "feedback_mechanisms": "Mechanismus des Rückflusses, z. B. Correction, Rescoring, Rule Update oder Requirements Update.",
    "feedback_target": "Frühere Prozesskomponente/Artefakt/Anforderung, die durch Feedback verändert wird.",
    "process_relations": "Explizite Kanten/Relationen zwischen Prozesselementen.",
    "cti_link_evidence_atom_ids": "Atoms, die die CTI-Spezifität der Prozessinstanz belegen.",
    "field_evolution_instance_id": "Stabile ID einer einzelnen RQ3-Feldentwicklungsinstanz.",
    "claim": "Exakter oder eng paraphrasierter Feldentwicklungsclaim, der durch Evidenz belegt ist.",
    "study_role": "Rolle des Papers für RQ3, z. B. Survey, Mapping, Method Contribution, Standard oder empirischer Trendbeleg.",
    "research_method": "Im Paper verwendete Forschungsmethode(n).",
    "contribution_type": "Art des Beitrags zum CTI-Feld.",
    "thematic_focus": "CTI-spezifische Themenfelder des Entwicklungsclaims.",
    "temporal_orientation": "Zeitliche Orientierung des Claims.",
    "time_period_or_years": "Explizit genannter Zeitraum oder Vergleichsjahre.",
    "evolution_direction": "Richtung der beschriebenen Entwicklung.",
    "field_maturity_signal": "Evidenzgestütztes Signal für Reife, Fragmentierung, Standardisierung, Operationalisierung oder Evaluationsstand.",
    "standards_platforms_communities": "Genannte Standards, Plattformen, ISACs/CERTs/Communities oder Praxisinfrastrukturen.",
    "ai_ml_llm_present": "Ob AI/ML/LLM im CTI-spezifischen Entwicklungsclaim vorkommt.",
    "ai_ml_llm_role": "Rolle von AI/ML/LLM in Creation, Sharing, Usage, Evaluation oder Representation.",
    "automation_target": "Welcher CTI-Schritt oder welches Artefakt automatisiert wird.",
    "method_family": "Methodenfamilie, z. B. NLP, ML, Knowledge Graph, Bibliometric, Survey oder Benchmark.",
    "data_source_type": "Datenbasis der RQ3-Studie bzw. des Feldclaims.",
    "evaluation_object": "Was bewertet wird: technische Leistung, Repräsentations-/Artefaktqualität, Sharing, Analystenarbeit, Entscheidung oder Operational Value.",
    "evaluation_depth": "Deterministisch abgeleitete Evaluationstiefe von technical_model bis organizational_value; keine Reifeaussage.",
    "representation_output_type": "Art des automatisiert erzeugten Outputs: extrahierte, strukturierte oder generierte Repräsentation, Decision Support usw.",
    "intended_consumers": "Explizit genannte Empfänger/Nutzer der CTI; nicht aus typischen Rollen ableiten.",
    "information_requirements": "Explizit formulierte Informations- oder Intelligence Requirements, die Collection/Analysis/Use ausrichten.",
    "requirement_types": "Kontrollierte Anforderungskategorie, z. B. priority intelligence, operational, detection, risk oder consumer requirement.",
    "claimed_shift": "Explizit beschriebener Wechsel im Feld, in Methoden, Artefakten oder Prozessen.",
    "relation_to_rq1_definition": "Expliziter Bezug des Feldshifts darauf, was als CTI/Intelligence gilt.",
    "relation_to_rq2_process": "Expliziter Bezug des Feldshifts auf Creation, Sharing, Usage oder Feedback.",
    "definitional_shift_claim": "Ob eine Definitionsverschiebung behauptet und belegt wird.",
    "processual_shift_claim": "Ob eine Prozessverschiebung behauptet und belegt wird.",
    "operational_value_evidence_present": "Ob reale operative/organisatorische Wert- oder Wirkungsevidenz vorhanden ist.",
    "bridge_id": "Stabile ID einer Cross-RQ-Verbindung.",
    "bridge_type": "Typ der Verbindung zwischen RQ1-, RQ2- und RQ3-Instanzen.",
    "source_instance_ids": "Quellinstanzen der Bridge.",
    "target_instance_ids": "Zielinstanzen der Bridge.",
    "relation": "Semantische Relation der Bridge.",
    "bridge_evidence_type": "Direkte gemeinsame Evidenz oder deterministisch abgeleitete Verbindung.",
    "is_direct_evidence": "true, wenn die Relation direkt durch gemeinsame Text-/Atom-Evidenz belegt ist.",
    "direct_evidence_atom_ids": "Atoms mit direkter Relationsaussage.",
    "supporting_evidence_atom_ids": "Zusätzliche stützende Atoms.",
    "inference_rule": "Versionierte deterministische Regel, falls keine direkte Relation vorliegt.",
    "concept_layer_present": "Ob valide RQ1-Instanzen im finalen Record-Artefakt vorhanden sind.",
    "production_layer_present": "Ob valide RQ2-Prozessinstanzen vorhanden sind.",
    "evolution_layer_present": "Ob valide RQ3-Feldentwicklungsinstanzen vorhanden sind.",
    "bridge_count": "Anzahl Cross-RQ-Bridges im integrierten Record-Artefakt.",
    "evidence_atom_count": "Anzahl eindeutiger Atoms im integrierten Evidenzlayer.",
})

COLUMN_OPTIONS: dict[str, str] = {
    "S1_cyber_context": "explicit | probable | absent",
    "S2_cti_signal": "explicit_cti | explicit_ti_in_cyber_context | indicator_sharing_only | intel_adjacent | absent",
    "S3_cti_centrality_tka": "core | substantial | peripheral | buzzword_only | unclear",
    "S4_document_scholarliness": "scholarly | authoritative_grey | non_scholarly | unclear",
    "S5_study_nature_guess": "empirical | conceptual | review | design_science | standard_spec | mapping | comparative_study | measurement_study | other | unclear",
    "S6_secondary_study_guess": "true | false",
    "S7_hidden_cti_flag": "true | false",
    "S8_standards_format_flag": "true | false",
    "decision": "include_candidate | maybe_fulltext | exclude",
    "exclude_code": "leer | EX1 in Phase 1; Phase 2 unterstützt EX1–EX9",
    "confidence": "HIGH | MEDIUM | LOW",
    "to_phase2": "true | false",
    "phase2_priority": "high | medium | low",
    "manual_review_needed": "true | false",
    "include_strength": "clear | plausible | weak | none",
    "rq1_definition_hint": "likely | possible | unlikely | none",
    "rq2_process_hint": "likely | possible | unlikely | none",
    "rq3_trends_hint": "likely | possible | unlikely | none",
    "cti_role": "central_object | substantial_component | process_or_sharing_focus | standard_or_format_focus | data_source_only | background_only | none",
    "cti_terminology": "exact_cti | threat_intelligence | cyber_intelligence | security_intelligence | functional_cti_without_term | none",
    "analytical_unit": "paper_or_article | book_chapter | container_only | ambiguous",
    "container_issue": "none | possible_edited_volume | possible_proceedings_volume | possible_handbook | possible_book_chapter | unclear",
    "requires_chapter_level_screening": "true | false",
    "parent_child_action": "none | code_current_record_as_chapter | split_parent_into_child_records | locate_child_chapters | manual_check",
    "publication_type": "journal_article | conference_paper | workshop_paper | book_chapter | edited_volume | preprint | working_paper | thesis | report | standard_spec | whitepaper | news_blog | vendor_marketing | dataset | unknown",
    "peer_review_status": "peer_reviewed_likely | not_peer_reviewed_likely | unclear",
    "evidence_tier": "tier1_peer_reviewed | tier2_scholarly_unclear | tier3_authoritative_grey | tier4_non_peer_reviewed_preprint | tier5_non_scholarly | unknown",
    "source_authority_class": "scholarly | scholarly_unclear | primary_authoritative_grey_candidate | contextual_grey_or_source_review | non_authoritative_or_marketing | dataset_or_artifact | unknown",
    "needs_authority_review": "true | false",
    "source_type_confidence": "HIGH | MEDIUM | LOW",
    "soft_exclusion_pressure": "possible_EX2_no_cti_context | possible_EX3_pure_tech_or_adjacent_security | possible_EX4_non_scholarly | possible_EX8_low_extractability; Liste kann leer sein",
    "phase1_evidence_sufficiency": "strong | moderate | weak",
    "cti_centrality_score": "0.0–1.0",
    "rq1_definition_score": "0.0–1.0",
    "rq2_process_score": "0.0–1.0",
    "rq3_mapping_score": "0.0–1.0",
    "data_source_only_score": "0.0–1.0",
    "background_only_score": "0.0–1.0",
    "pure_tech_score": "0.0–1.0",
    "coverage_status": "PASS | REVIEW_REQUIRED",
    "container_status": "PASS | REVIEW_REQUIRED",
    "document_quarter": "Q1 | Q2 | Q3 | Q4",
    "dense_used": "true | false",
    "fulltext_gate__s0_pass": "true | false",
    "fulltext_gate__exclude_code": "leer | EX1 | EX2 | EX3 | EX4 | EX8",
    "fulltext_gate__S1_superseded": "true | false",
    "fulltext_gate__S4_secondary_study": "true | false",
    "fulltext_gate__rq1_definition_substance": "eligible | not_eligible",
    "fulltext_gate__rq1_gate_level": "not_eligible | weak | deep_A1 | strong_A1",
    "rq1_definition_status": "definitions | no_definition | not_routed | routed_zero_instances | review_excluded | missing_response | invalid_response",
    "rq2_synthesis_status": "own_process | no_own_process | not_routed | routed_zero_instances | review_excluded | missing_response | invalid_response",
    "model_class_conflict": "leer | method_description | tool_platform_description | study_scope_or_inclusion_criteria | contribution_or_result_claim | adjacent_concept_definition | other_non_definition | intelligence_definition_applied_to_cti",
    "fulltext_gate__judgment_conflict": "leer | <Code> sent with <Kriterium>=true",
    "fulltext_gate__rq3_gate_level": "not_relevant | context_B | core_B | high_priority_B",
    "fulltext_gate__rq3_cti_field_link": "cti_field_evolution | cti_method_shift | cti_ai_ml_llm_shift | cti_standard_practice_shift | cti_definition_process_relation | generic_cyber_only | none",
    "human_decision_required": "true | false",
    "fulltext_gate__confidence": "HIGH | MEDIUM | LOW",
    "routing__to_a1_rq1_definition_corpus": "true | false",
    "routing__to_a2_rq2_process_corpus": "true | false",
    "routing__to_b_rq3_field_mapping_corpus": "true | false",
    "fulltext_gate__rq2_creation_signal": "true | false",
    "fulltext_gate__rq2_sharing_signal": "true | false",
    "fulltext_gate__rq2_usage_signal": "true | false",
    "fulltext_gate__rq2_feedback_signal": "true | false",
    "pipeline_continue": "true | false",
    "definition_type": "LEGACY: author | cited | implicit",
    "definition_explicitness": "explicit | strong_implicit",
    "definition_provenance": "current_paper_statement | cited_source | composite_synthesis | unresolved",
    "definition_gate_reason": "explicit_definition | implicit_object_purpose | implicit_object_form | implicit_object_process | implicit_boundary_definition | implicit_object_condition",
    "is_primary": "true | false",
    "core_elements_present_count": "0 | 1 | 2 | 3 | 4 (nur Audit)",
    "A10_actionability": "explicit | implicit | none",
    "A11_temporality": "predictive | current_near_real_time | retrospective | unspecified",
    "source_reported_levels": "technical | tactical | operational | strategic | other (nur quellenberichtet)",
    "derived_level_projection": "tactical | operational | strategic | mixed | not_projected",
    "feedback_status": "strict | partial | mention_only | absent",
    "evaluation_scope": "none | self_evaluation_of_proposed_artifact | evaluation_of_existing_cti_process_or_model | comparative_evaluation | field_level_evaluation | unclear",
    "ai_ml_llm_present": "true | false",
    "definitional_shift_claim": "true | false",
    "processual_shift_claim": "true | false",
    "operational_value_evidence_present": "true | false",
    "is_direct_evidence": "true | false",
    "concept_layer_present": "true | false",
    "production_layer_present": "true | false",
    "evolution_layer_present": "true | false",
}

STEP_GUIDES: dict[str, dict[str, Any]] = {
    "phase1_master": {
        "title": "Phase 1 – Title/Keyword/Abstract Screening",
        "purpose": "Prüfen, welche Records in Phase 2 zur Volltextanalyse gehen. Phase 1 ist bewusst sensitiv; unklare CTI-Fälle sollen nicht vorschnell ausgeschlossen werden.",
        "yes": "Record geht in PDF-Mapping und Volltextprüfung. ACCEPT bei zentralem/substanziellem CTI, Hidden CTI, Standards/Formaten oder RQ3-relevanten Sekundärstudien; im Zweifel bei schwacher Metadatenlage ebenfalls ACCEPT.",
        "no": "Record wird vor Phase 2 gestoppt. In Phase 1 primär nur bei klarem EX1 oder EX6 bzw. eindeutig unbrauchbarem/dupliziertem Record verwenden. EX2/EX3/EX4/EX8-Druck ist normalerweise kein sicherer Phase-1-Hard-Exclude.",
        "questions": [
            "I0: Liegt ein expliziter Cyber-/Informationssicherheitskontext vor?",
            "I1: Ist CTI Hauptgegenstand oder wesentlicher Lösungsteil – nicht nur Buzzword/Inputfeed?",
            "I2: Ist die Quelle wissenschaftlich oder primäre authoritative Grey Literature?",
            "Kann Hidden CTI vorliegen, obwohl CTI nicht im Titel steht (IOCs/TTPs/Sharing/Intel-Prozess)?",
            "Ist es ein Standard-/Formatpaper oder eine Sekundärstudie mit RQ3-Wert?",
        ],
        "granularity": "Die Entscheidung gilt für den gesamten Record. Phase-1-Felder im Review-Sheet sind Kontext und werden nicht direkt umcodiert.",
    },
    "phase2_fulltext_chunks": {
        "title": "Phase 2 – Fulltext Mapping und Chunk Coverage",
        "purpose": "Prüfen, ob der richtige Volltext vollständig und hinreichend sauber in lokale Chunks zerlegt wurde, bevor semantisches Retrieval beginnt.",
        "yes": "ACCEPT nur bei korrekter Zuordnung, verwertbarer Extraktion und PASS-Abdeckung. Sonst REEXTRACT/MODIFY mit einer technisch materialisierbaren Rescue-Aktion.",
        "no": "EXCLUDE nur bei fachlich begründetem terminalem Ausschluss. Extraktions-, OCR-, Mapping-, Längen- oder Containerprobleme werden über Rescue-Aktionen repariert und nicht als Studieninhaltsexklusion behandelt.",
        "questions": [
            "Stimmen Titel/DOI/Record und PDF/XML überein?",
            "Ist Text extrahiert oder handelt es sich um Image-only/OCR-Fehler/Gibberish?",
            "Sind Abstract, Mittelteil, Diskussion und Schluss in den Chunks repräsentiert?",
            "Ist das Dokument ein einzelner Artikel oder versehentlich ein Proceedings-/Buchcontainer?",
            "Beginnt das Literaturverzeichnis plausibel und dominiert es nicht die Chunks?",
        ],
        "granularity": "Die Review-XLSX entscheidet record-basiert. Einzelne Chunks können hier nicht separat ausgeschlossen oder editiert werden. Bei wenigen fehlerhaften Chunks: Ursache im Flat-Report prüfen; bei systematischem Fehler upstream reparieren und neu erzeugen.",
    },
    "phase2_semantic_candidates": {
        "title": "Phase 2 – RQ-balanced Semantic Candidates",
        "purpose": "Prüfen, ob aus allen Volltext-Chunks eine RQ-balancierte, auditierbare Kandidatenmenge für RQ1, RQ2, RQ3 und Exklusionsaudit selektiert wurde.",
        "yes": "ACCEPT bei PASS oder begründetem RETRIEVAL_DEGRADED mit nutzbaren Kandidaten. Einzelne Fehlkandidaten sind kein Ausschlussgrund.",
        "no": "Bei fehlender Abdeckung REEXTRACT beziehungsweise manuelle Evidenz/Fallback-Retrieval wählen. Retrievalversagen allein darf niemals als Studienexklusion interpretiert werden.",
        "questions": [
            "RQ1: Gibt es Definition, Intelligence-Meaning oder Boundary-Kandidaten, falls das Paper diese Substanz besitzt?",
            "RQ2: Sind Creation, Sharing, Usage und echtes Feedback relational abgedeckt – nicht nur einzelne Wörter?",
            "RQ3: Sind Feldtrend, Methode, Standard/Plattform, Community oder CTI-spezifischer AI/ML/LLM-Shift vorhanden?",
            "Audit: Gibt es CTI-Zentralitäts-/Exklusionskandidaten zur Kontrolle von EX2/EX3/EX8?",
            "Sind Q2/Q3 des Dokuments vertreten und nicht nur die ersten Seiten?",
        ],
        "granularity": "Semantic Windows sind ausgewählte Original-Chunks, keine LLM-Zusammenfassungen. Das Review-Gate ist record-basiert; einzelne Windows können in dieser XLSX nicht gelöscht werden. Bei wenigen Fehlkandidaten ACCEPT; bei systematischer Fehlselektion REEXTRACT und Retrieval-Konfiguration/Chunks korrigieren. Niemals EXCLUDE nur wegen Retrieval-Shortfall.",
    },
    "phase2_evidence_atoms": {
        "title": "Phase 2 – Evidence Atoms",
        "purpose": "Prüfen, ob kurze, exakte und RQ-balancierte Evidenzsegmente für das Phase-2-Gate vorliegen.",
        "yes": "ACCEPT, wenn Atoms texttreu sind und mindestens Audit plus relevante RQ-Gruppen abdecken.",
        "no": "REEXTRACT bei beschädigten/nicht quellentreuen oder unzureichenden Atoms; EXCLUDE nur bei fachlich terminalem Ausschluss.",
        "questions": [
            "Ist jeder Atomtext wortgetreu aus dem Quellchunk und ohne Halluzination?",
            "Sind Seite, source_chunk_id und source_window_id plausibel?",
            "Gibt es Audit-Atoms für S0/Exklusion sowie RQ1/RQ2/RQ3-Atoms entsprechend der Papersubstanz?",
            "Enthalten RQ2-Atoms echte Prozessrelationen und Feedback-Rückflüsse statt bloßer Schlagwörter?",
            "Sind Mittelteil und zentrale Abschnitte vertreten?",
        ],
        "granularity": "Die Standard-Review-XLSX entscheidet über den gesamten Record. Einzelne Atoms können darin nicht separat verworfen werden. Einzelne schwache Atoms sind tolerierbar, sofern genügend starke Atoms bleiben; bei systematischer Atomfehlerhaftigkeit upstream neu erzeugen.",
    },
    "phase2_gate_master": {
        "title": "Phase 2 – Finales Fulltext Gate und A1/A2/B Routing",
        "purpose": "Final prüfen, ob S0, Exklusionscode und getrennte RQ-Routen fachlich mit Evidence Atoms und Codebook übereinstimmen.",
        "yes": "ACCEPT/MODIFY nur, wenn mindestens ein gültiger Synthese-/Mappingpfad besteht. Prüfe A1 (RQ1), A2 (RQ2) und B (RQ3) getrennt.",
        "no": "EXCLUDE beendet Phase 3 für den Record. Nicht EXCLUDE wählen, nur weil A1/A2 fehlen, wenn ein belastbarer B/RQ3-Pfad besteht; dann auf B routen.",
        "questions": [
            "S0 = I0 ∧ I1 ∧ I2 korrekt?",
            "A1 nur bei v4-codierbarer Definition: explizite CTI-Definition oder starke implizite Konzeptualisierung mit Object plus substantieller Form, Purpose, Process Link, Boundary oder Necessary Condition. Eigene, übernommene und zitierte Definitionen zählen; bloße Erwähnung von CTI oder generic cybersecurity scope reicht nicht. Sekundärstudien nur mit eigener neuer Definition (Protokoll S4).",
            "A2 nur bei substanziellem CTI-Prozess; CTI als bloßer Inputfeed/Datensatz reicht nicht.",
            "B wird nach Codebook E3 abgeleitet: mindestens zwei CTI-gebundene RQ3-Dimensionen (rq3_field_dimensions_detected, rq3_cti_field_link) mit RQ3-Atoms; eine Dimension = context_B (Hintergrund, kein B). B trotzdem: nur eine Person mit OVERRIDE_KEEP und Begründung.",
            "EX8 darf A1/A2 beschränken, aber B/RQ3 bei S0 und Feldrelevanz bestehen lassen.",
            "S4_secondary_study=true (Survey, Review, Mapping-Studie, SoK) mit A1 (review_flags): Hat das Paper eine eigene neue CTI-Definition? Sonst MODIFY ohne A1 (Protokoll S4). Eine Ebenen-Typologie (strategic/operational/tactical/technical) allein ist keine Definition.",
            "S1_superseded=true: Ist die spätere, erweiterte Version im Korpus? Dann EXCLUDE mit Begründung „EX7: ersetzt durch <record_id>“.",
            "human_decision_required=true (Disposition MANUAL_PENDING): widersprüchliche Modellantwort (judgment_conflict) oder S0 ohne Route. Entscheiden mit MODIFY (Disposition/Routen) oder EXCLUDE; ACCEPT ist hier nicht zulässig.",
            "Feedback nur bei Rückrelation in Creation/Sharing/Usage/Governance/Artefakte/Anforderungen; Modell-Evaluation allein ist kein Feedback.",
        ],
        "granularity": "Die XLSX setzt Disposition und Routen; einzelne Gate-Felder des Modells ändert sie nicht. Das Modell hat in Runde 1 alle Atome gesehen (F06): REEXTRACT schickt an diesem Gate dieselbe Anfrage noch einmal und ist nur bei technischem Mangel zulässig (review_rerun_params cause=...). Routen, die das Gate stützt: MODIFY mit ANALYTIC_KEEP. Aufnahme gegen die Modellbewertung (S0 false, EX2/EX3, EX8, B mit einer Dimension): MODIFY mit review_disposition OVERRIDE_KEEP, Routen und Begründung - nur durch eine Person (reviewer_name einer Person oder author_override_action); die Modellbewertung bleibt erhalten, die Entscheidung wird als HUMAN_OVERRIDE geführt.",
    },
    "phase3_rq1_packet": {
        "title": "Phase 3 RQ1 – API-Paketprüfung",
        "purpose": "Prüfen, ob genügend exakte Definition-/Intelligence-Meaning-/Boundary-Evidenz für die RQ1-Extraktion im Paket liegt.",
        "yes": "Paket enthält passende Atoms und ist nicht leer/trunkiert.",
        "no": "Paket nicht an die API geben, wenn der RQ1-Track falsch geroutet oder Evidenz unzureichend ist.",
        "questions": ["Definition-Gate erkennbar?", "Object/Form/Purpose/Scope belegbar?", "Intelligence-Meaning und Abgrenzung vorhanden, sofern im Paper?"],
        "granularity": "Record-/Paketentscheidung; einzelne Atoms im Paket werden hier nicht editiert.",
    },
    "phase3_rq2_packet": {
        "title": "Phase 3 RQ2 – API-Paketprüfung",
        "purpose": "Prüfen, ob das Paket relationale Prozessbelege für Create, Share, Use und Feedback enthält.",
        "yes": "Mindestens eine echte Prozessinstanz mit strukturellen Elementen/Relationen ist evidenzbasiert extrahierbar.",
        "no": "Kein API-Submit bei bloßem CTI-Inputfeed, isolierten Begriffen oder fehlender Prozessrelation.",
        "questions": ["Trigger/Input/Aktivität/Artefakt/Akteur/Mechanismus vorhanden?", "Create→Share→Use-Beziehungen explizit?", "Feedback als Rückfluss belegt?"],
        "granularity": "Record-/Paketentscheidung.",
    },
    "phase3_rq3_packet": {
        "title": "Phase 3 RQ3 – API-Paketprüfung",
        "purpose": "Prüfen, ob Feldentwicklungs-, Methoden-, Trend-, Reife- oder CTI-spezifische AI/ML/LLM-Evidenz vorliegt.",
        "yes": "Paket stützt mindestens eine RQ3-Dimension und deren CTI-Bindung.",
        "no": "Kein RQ3-Submit bei generischem Cyber-/ML-Paper ohne Beitrag zur CTI-Feldentwicklung.",
        "questions": ["Expliziter Feld-/Methoden-/Themenshift?", "CTI-spezifische Standards/Community/Plattform?", "Relation zu RQ1/RQ2 belegt?"],
        "granularity": "Record-/Paketentscheidung.",
    },
    "phase3_rq1_extraction": {
        "title": "Phase 3 RQ1 – Definition Instances",
        "purpose": "Prüfen, ob alle codierbaren Definitionen, Intelligence-Meaning-, Lineage- und Boundary-Instanzen evidenzgetreu extrahiert wurden und ob verworfene Kandidaten zu Recht verworfen sind.",
        "yes": "RQ1-Ergebnis des Records ist für die Concept Matrix nutzbar. NO_DEFINITION (nur Lineage/Boundary) bleibt erhalten; die A1-Route wird im Merge-Review adjudiziert.",
        "no": "Stoppen, wenn Definitionen erfunden, falsch abgegrenzt oder nicht durch Atom-IDs/Quotes belegt sind.",
        "questions": [
            "Definitionseinheit statt bloßes Paper-Thema?", "Definition-Gate erfüllt?", "Primary/Secondary korrekt?", "Codes A1–A13 und Intelligence Meaning durch Text belegt?",
            "Definition_Instances mit model_class_conflict (human_decision_required=true): Ist die Aussage eine CTI-Definition nach Codebook M3? ACCEPT oder EXCLUDE mit Begründung.",
            "Rejected_Definitions: Zu Recht verworfen? Fehlt nur ein Zellbeleg (cell_provenance_invalid), MODIFY mit reviewer_corrected_codes {\"cell_evidence_add\": [...]} – der Kandidat durchläuft dann das Gate erneut. Sonst ACCEPT (bleibt verworfen).",
            "Ebenen-Typologien (level_typology_not_cti_definition) und Definitionen von CTI-Werkzeugen/-Plattformen sind keine CTI-Definitionen.",
        ],
        "granularity": "Record-Entscheidung im Blatt review_decisions; Instanzentscheidungen in Definition_Instances, Lineage_Instances, Boundary_Instances und Rejected_Definitions (MODIFY nur mit Zellbelegen für neue oder geänderte Codes).",
    },
    "phase3_rq2_extraction": {
        "title": "Phase 3 RQ2 – Process Instances",
        "purpose": "Prüfen, ob eigenständige Prozessinstanzen und ihre Relationen über Create, Share, Use und Feedback korrekt codiert sind.",
        "yes": "Mindestens die im Paper tatsächlich vorhandenen Prozesselemente sind relational und evidenzbasiert erfasst.",
        "no": "Stoppen bei erfundenen Phasen, bloßer Keyword-Liste ohne Relation oder fehlender Atomverankerung.",
        "questions": ["Unit of analysis = konkrete Prozessinstanz?", "Strukturelemente und Beziehungen explizit?", "Feedbackziel/Rückfluss korrekt?", "Keine Annahmen aus allgemeinem CTI-Wissen?"],
        "granularity": "Record-basierte Entscheidung; einzelne Prozessinstanzen nicht direkt in der Review-XLSX ändern.",
    },
    "phase3_rq3_extraction": {
        "title": "Phase 3 RQ3 – Field Evolution Instances",
        "purpose": "Prüfen, ob zeitliche, methodische, thematische und technologische Feldentwicklungsclaims CTI-spezifisch und evidenzbasiert sind.",
        "yes": "RQ3-Instanzen belegen Feldentwicklung oder korrektes zero-instance-Ergebnis.",
        "no": "Stoppen, wenn generisches AI/ML/Security-Thema fälschlich als CTI-Feldentwicklung codiert wurde.",
        "questions": ["Claim über Feld/Methodik/Theme statt nur Implementierung?", "AI/ML/LLM verändert CTI-spezifische Creation/Sharing/Use/Evaluation?", "Relation zu RQ1/RQ2 explizit oder sauber als nicht vorhanden markiert?",
                      "secondary_study_flag_conflict=true: Ist das Paper eine Sekundärstudie (Survey, Review, Mapping, SoK)? Bei Abweichung zu S4 die A1-Route im Phase-2-Ergebnis prüfen."],
        "granularity": "Record-basierte Entscheidung.",
    },
    "phase3_merged_master": {
        "title": "Phase 3 – Vollständigkeits- und Coverage-Merge",
        "purpose": "Prüfen, ob Routing und RQ-spezifische Extraktionen ohne Record-Verlust zusammengeführt wurden.",
        "yes": "Record ist vollständig repräsentiert; routed-zero-instances sind bewusst und plausibel.",
        "no": "Stoppen/klären bei fehlendem Response, invalidem Output, unerwartetem zero-instance oder falscher RQ-Zuordnung.",
        "questions": ["Alle Phase-2-Routen im Merge sichtbar?", "Keine gerouteten Records verloren?", "Zero instances fachlich plausibel?", "Ungültige/fehlende Antworten quarantänisiert?",
                      "A1 mit rq1_definition_status=no_definition (Zero-Ledger routed_no_definition): Route falsch (REMOVE_ROUTE), Definition fehlt zu Recht (MANUAL_ACCEPT_ZERO) oder fehlen Belege (review_rework_stage Atome 11)? REEXTRACT (gleiche Anfrage an RQ1-RQ3) nur mit technischer Ursache in review_rerun_params (cause=missing_response oder invalid_response)."],
        "granularity": "Record-basierte Entscheidung.",
    },
    "phase3_cross_rq_bridge": {
        "title": "Phase 3 – Cross-RQ Bridges",
        "purpose": "Prüfen, ob Beziehungen zwischen CTI-Konzept (RQ1), Produktionsprozess (RQ2) und Feldentwicklung (RQ3) aus gemeinsamer Evidenz oder klaren deterministischen Regeln folgen.",
        "yes": "Bridges sind evidence-grounded und überdehnen keine Gemeinsamkeiten.",
        "no": "Stoppen, wenn Bridge nur aus thematischer Nähe, ohne gemeinsame Atoms/Instanzen oder mit falscher Richtung erzeugt wurde.",
        "questions": ["Gemeinsame Atom-/Instance-Basis?", "Richtung und Relation semantisch korrekt?", "Keine bloße Co-Occurrence als Kausalität?"],
        "granularity": "Record-basierte Entscheidung; einzelne Bridges nicht direkt editierbar.",
    },
    "phase3_shared_concept_vector": {
        "title": "Phase 3 – Shared CTI Concept Vector",
        "purpose": "Prüfen, ob der gemeinsame Vektor die evidenzgestützten RQ1/RQ2/RQ3-Merkmale des Records korrekt verdichtet.",
        "yes": "Vektor bildet vorhandene Konzepte ohne neue unbelegte Kategorien ab.",
        "no": "Stoppen bei falscher Verdichtung, fehlenden Quelleninstanzen oder erfundenen Merkmalen.",
        "questions": ["Jeder Vektorwert auf Instance-/Atom-IDs zurückführbar?", "Keine Gleichsetzung von data, information, knowledge und intelligence?", "Prozess- und Evolutionsmerkmale korrekt getrennt?"],
        "granularity": "Record-basierte Entscheidung.",
    },
    "phase4_rq1_concept_matrix": {
        "title": "Phase 4 RQ1 – CTI Concept Matrix",
        "purpose": "Prüfen, ob Definitionen, Intelligence-Meaning, Boundaries und Lineages korrekt in die Concept Matrix aggregiert wurden.",
        "yes": "Record-Artefakt trägt valide RQ1-Evidenz zur Synthese bei.",
        "no": "Record-Artefakt aus der RQ1-Synthese entfernen, wenn Aggregation oder Evidenz falsch ist.",
        "questions": ["Object/Form/Purpose/Context korrekt?", "Intelligence-Meaning sichtbar?", "Konflikte/Co-Occurrences nicht überinterpretiert?"],
        "granularity": "Record-basierte Syntheseentscheidung.",
    },
    "phase4_rq2_intelligence_production_model": {
        "title": "Phase 4 RQ2 – CTI Intelligence Production Model",
        "purpose": "Prüfen, ob Prozessinstanzen zu einem evidenzbasierten Create–Share–Use–Feedback-Metamodell verdichtet wurden.",
        "yes": "Record-Artefakt stützt Aktivitäten, Akteure, Artefakte, Governance, Outcomes oder Rückkopplungen.",
        "no": "Aus RQ2-Synthese entfernen, wenn Relation/Komplettheit falsch oder nur allgemeines CTI-Wissen verwendet wurde.",
        "questions": ["Prozesspfad aus Instanzen ableitbar?", "Create/Share/Use nicht erzwungen?", "Feedback nur als echte Rückrelation?", "Outcome nicht aus Aktivität allein inferiert?"],
        "granularity": "Record-basierte Syntheseentscheidung.",
    },
    "phase4_rq3_field_evolution_map": {
        "title": "Phase 4 RQ3 – Field Evolution Map",
        "purpose": "Prüfen, ob zeitliche, methodische, thematische, Standard-/Community- und AI/ML/LLM-Entwicklungen des CTI-Feldes korrekt aggregiert wurden.",
        "yes": "Record-Artefakt ist CTI-spezifisch und trägt zur Feldentwicklungs-/Reifesynthese bei.",
        "no": "Aus RQ3-Synthese entfernen, wenn generische Cybertrends oder unbelegte Reifeclaims enthalten sind.",
        "questions": ["Feldclaim statt bloßer Papergegenstand?", "Zeit-/Methodenrichtung korrekt?", "AI/ML/LLM-Rolle CTI-spezifisch?", "Bezug zu Definitions-/Prozessverschiebung belegt?"],
        "granularity": "Record-basierte Syntheseentscheidung.",
    },
    "phase4_cross_rq_integration": {
        "title": "Phase 4 – Finale CTIpedia Cross-RQ Integration",
        "purpose": "Final prüfen, ob Concept Layer, Intelligence Production Layer und Field Evolution Layer konsistent und evidenzbasiert integriert sind.",
        "yes": "Integriertes Record-Artefakt ist vollständig, traceable und ohne unbelegte Cross-RQ-Inferenz.",
        "no": "Aus finalem CTIpedia-Artefakt entfernen, wenn Layer fehlen/falsch verknüpft oder Quellenbezug verloren ist.",
        "questions": ["RQ1→RQ2-Verbindung plausibel?", "RQ2→RQ3-Shift evidenzbasiert?", "RQ1→RQ3-Definitionsverschiebung belegt?", "Alle Atom-/Instance-IDs auflösbar?"],
        "granularity": "Finale Record-basierte Entscheidung.",
    },
}

COMMON_COLUMN_DESCRIPTIONS.update({
    "titel": "Titel des Records (Volltext-Checkliste der Schneeballsuche).",
    "link": "Bester bekannter Link zum Volltext: offene Fundstelle, Verlagsseite, DOI-Resolver oder Suchlink.",
    "entscheidung": "Pfad zur PDF-/XML-Datei des Volltexts oder EX9 (kein Volltext zugänglich); leer = offen, die Welle wartet.",
})

FILE_ROLE_PATTERNS: list[tuple[re.Pattern[str], dict[str, Any]]] = [
    # rc4 snowballing (16s / 05s)
    (re.compile(r"fulltext_checklist\.xlsx$", re.I), {
        "title": "Schneeballsuche – Volltext-Checkliste der Welle",
        "purpose": "Volltexte, die keine offene Quelle und keine Verlags-API geliefert hat. Die Welle wartet, bis jede Zeile entschieden ist.",
        "action": "Spalte entscheidung: vollständiger Pfad zu einer PDF- oder XML-Datei (aus einer legalen Quelle, z. B. Bibliothekszugang, Fernleihe, Autor) "
                  "oder EX9, wenn kein Volltext zugänglich ist. Die anderen Spalten nicht ändern. Speichern, Excel schließen, im Fenster [C].",
    }),
    (re.compile(r"fulltext_acquisition_report\.xlsx$", re.I), {
        "title": "Schneeballsuche – Volltextbeschaffung (Bericht)",
        "purpose": "Read-only: je Record die gefundene Quelle (openalex, unpaywall, semantic_scholar, arxiv, springer_oa, elsevier, ieee), "
                   "die geprüfte Datei und die erfolglosen Versuche (tried).",
        "action": "Nicht bearbeiten. Offene Records stehen in fulltext_checklist.xlsx.",
    }),
    (re.compile(r"cc_report\.xlsx$", re.I), {
        "title": "Schneeballsuche – Zitationssuche einer Welle (Bericht)",
        "purpose": "Read-only: Seeds, gefundene Werke, Dubletten zum Korpus, neue Kandidaten für Phase 1, Phase-1-Kostenschätzung und graue Literatur.",
        "action": "Prüfen, ob Anzahl und Kosten plausibel sind. Graue Literatur nur über das Blatt Grey_review (review_action=include_for_screening), "
                  "gespeichert als cc_grey_decisions.csv im Wellenordner.",
    }),
    (re.compile(r"snowball_prisma_other_methods\.xlsx$", re.I), {
        "title": "Schneeballsuche – PRISMA 2020 andere Methoden",
        "purpose": "Read-only: Zählungen je Welle von der Zitationssuche bis zu den neu eingeschlossenen Studien (für das PRISMA-Flussdiagramm).",
        "action": "Nicht bearbeiten; Zahlen in das PRISMA-Diagramm übernehmen.",
    }),
    (re.compile(r"phase1_normalized_records\.xlsx$", re.I), {
        "title": "Phase 1 – Normalisierte Metadaten vor API-Submit",
        "purpose": "Read-only Pre-Submit-Prüfung von Titel, Abstract, Keywords, Autoren, Jahr, Venue, DOI und stabiler record_id.",
        "action": "Nicht in dieser XLSX korrigieren. Fehler in Phase 0/BIB/Quellmapping beheben und Phase 1 neu exportieren.",
    }),
    (re.compile(r"phase1_screening_master\.xlsx$", re.I), {
        "title": "Phase 1 – Screening-Ergebnisbericht",
        "purpose": "Read-only Detailbericht der Modell- und Guardrail-Ausgaben. Die wirksame Record-Entscheidung erfolgt in phase1_master_review.xlsx über die v5-Aktionsfelder.",
        "action": "Prüfe insbesondere CTI-Zentralität, source_type, Granularity, Soft Exclusion Pressure und Evidenzspans.",
    }),
    (re.compile(r"phase2_fulltext_pdf_link_report\.xlsx$|phase2_pdf_link_report\.xlsx$", re.I), {
        "title": "Phase 2 – PDF/XML Mapping Report",
        "purpose": "Read-only Kontrolle, ob jeder Record mit dem richtigen Volltext verknüpft ist.",
        "action": "Bei falschem Pfad MANUAL_MAP korrigieren und Mapping/Chunks neu erzeugen; nicht nur die Reportzelle überschreiben.",
    }),
    (re.compile(r"phase2_fulltext_chunks_report\.xlsx$", re.I), {
        "title": "Phase 2 – Chunk Coverage Report",
        "purpose": "Read-only Recordübersicht zu Seitenabdeckung, Extraktionsqualität, Containern und Chunkzahlen.",
        "action": "Nutze den Report gemeinsam mit phase2_fulltext_chunks_flat.xlsx für die Entscheidung im Chunk-Review.",
    }),
    (re.compile(r"phase2_fulltext_chunks_flat\.xlsx$", re.I), {
        "title": "Phase 2 – Volltext-Chunks im Detail",
        "purpose": "Read-only Liste aller lokalen Originaltext-Chunks mit Seite, Abschnitt, Reihenfolge und Text.",
        "action": "Einzelne Chunks können hier nicht wirksam ausgeschlossen werden. Nicht Zeilen löschen; bei Fehlern Extraktion upstream korrigieren.",
    }),
    (re.compile(r"phase2_semantic_candidates_report\.xlsx$", re.I), {
        "title": "Phase 2 – Semantic Coverage Report",
        "purpose": "Read-only Recordübersicht zur RQ-/Audit-Abdeckung, Rescue-Shortfalls, Mittelteilabdeckung und Modellprovenienz.",
        "action": "Nutze Shortfalls und Counts zur Recordentscheidung in phase2_semantic_candidates_review.xlsx.",
    }),
    (re.compile(r"phase2_semantic_candidates_flat\.xlsx$", re.I), {
        "title": "Phase 2 – Semantic Windows/Candidates im Detail",
        "purpose": "Read-only Liste ausgewählter Original-Chunks und ihrer Query-Familien, Scores und Auswahlgründe.",
        "action": "Nicht löschen/editieren; Einzelwindow-Ausschluss ist nicht an die Pipeline angebunden. Bei wenigen Fehlfenstern Record behalten, bei systematischem Fehler Retrieval neu laufen lassen.",
    }),
    (re.compile(r"phase2_evidence_atoms_report\.xlsx$", re.I), {
        "title": "Phase 2 – Evidence Atom Coverage Report",
        "purpose": "Read-only Übersicht zu Atomanzahl, RQ-/Audit-Gruppen und Seitenverteilung.",
        "action": "Nutze ihn für die record-basierte Entscheidung in phase2_evidence_atoms_review.xlsx.",
    }),
    (re.compile(r"phase2_evidence_atoms_flat\.xlsx$", re.I), {
        "title": "Phase 2 – Evidence Atoms im Detail",
        "purpose": "Read-only atomare Quellzitate mit Provenienz und RQ-Rollen.",
        "action": "Atomtexte gegen PDF/XML prüfen. Einzelne Zeilen nicht löschen; Änderungen würden die JSONL nicht verändern.",
    }),
    (re.compile(r"phase2_packet_report\.xlsx$", re.I), {
        "title": "Phase 2 – LLM Evidence Packet Report",
        "purpose": "Pre-Submit-Prüfung von Paketstatus, Atomabdeckung und Paketgröße.",
        "action": "Bei fehlenden/zu wenigen RQ- oder Audit-Atoms Batch nicht absenden; Atom-/Packet-Erzeugung korrigieren.",
    }),
    (re.compile(r"phase2_fulltext_master\.xlsx$", re.I), {
        "title": "Phase 2 – Fulltext Gate Master Report",
        "purpose": "Read-only Detailbericht zu S0, EX-Codes, A1/A2/B, RQ2-Signalen und Evidenzbindung.",
        "action": "Die finale Recordentscheidung erfolgt in phase2_gate_master_review.xlsx.",
    }),
    (re.compile(r"phase3_rq[123]_packet_report\.xlsx$", re.I), {
        "title": "Phase 3 – RQ-spezifischer Packet Report",
        "purpose": "Read-only Prüfung, ob geroutete Records hinreichende track-spezifische Atoms im API-Paket haben.",
        "action": "Ein Paket mit fehlender Evidence nicht absenden; Routing/Atoms upstream prüfen.",
    }),
    (re.compile(r"phase3_rq1_definitions\.xlsx$", re.I), {
        "title": "Phase 3 RQ1 – Definition Instance Report",
        "purpose": "Read-only Detailansicht der Definitionen, A1–A13-Codes, Intelligence Meaning und Evidenz.",
        "action": "Entscheidung in phase3_rq1_extraction_review.xlsx; Zeilenänderungen hier wirken nicht auf JSONL.",
    }),
    (re.compile(r"phase3_rq2_process_instances\.xlsx$", re.I), {
        "title": "Phase 3 RQ2 – Process Instance Report",
        "purpose": "Read-only Detailansicht der Prozessinstanzen, Relationen, Pfade und Evidenz.",
        "action": "Entscheidung in phase3_rq2_extraction_review.xlsx.",
    }),
    (re.compile(r"phase3_rq3_field_evolution\.xlsx$", re.I), {
        "title": "Phase 3 RQ3 – Field Evolution Instance Report",
        "purpose": "Read-only Detailansicht der Feldentwicklungsclaims, Methoden, Themen, Reife- und AI/ML/LLM-Codes.",
        "action": "Entscheidung in phase3_rq3_extraction_review.xlsx.",
    }),
    (re.compile(r"phase3_coverage_matrix\.xlsx$", re.I), {
        "title": "Phase 3 – RQ Coverage Matrix",
        "purpose": "Read-only Vollständigkeitskontrolle: Routing versus extrahierte Instanzen je RQ.",
        "action": "Geroutete Records mit unerwartet null Instanzen oder fehlenden Antworten gezielt prüfen.",
    }),
    (re.compile(r"phase3_cross_rq_bridges\.xlsx$", re.I), {
        "title": "Phase 3 – Cross-RQ Bridge Report",
        "purpose": "Read-only Detailansicht der Beziehungen zwischen Definition, Prozess und Feldentwicklung.",
        "action": "Entscheidung in phase3_cross_rq_bridge_review.xlsx.",
    }),
    (re.compile(r"phase3_shared_cti_concept_vectors\.xlsx$", re.I), {
        "title": "Phase 3 – Shared Concept Vector Report",
        "purpose": "Read-only flache Darstellung der gemeinsamen CTI-Konzeptwerte und Quelleninstanzen.",
        "action": "Entscheidung in phase3_shared_concept_vector_review.xlsx.",
    }),
    # Match integration reports before the generic rq1_ substring in their filenames.
    (re.compile(r"ctipedia_(?:.*integration.*|relational_intelligence_evidence_matrix)\.xlsx$", re.I), {
        "title": "Phase 4 – Cross-RQ Integration Matrix",
        "purpose": "Read-only finale Integration der RQ1-, RQ2- und RQ3-Layer.",
        "action": "Finale Entscheidung im phase4_cross_rq_integration_review.xlsx.",
    }),
    (re.compile(r"rq1_.*\.xlsx$", re.I), {
        "title": "Phase 4 RQ1 – Concept Synthesis Report",
        "purpose": "Read-only Synthesematrix zu Definitionen, Intelligence Meaning, Boundaries, Lineages oder Konflikten.",
        "action": "Reviewentscheidung im zugehörigen phase4_rq1_concept_matrix_review.xlsx.",
    }),
    (re.compile(r"rq2_.*\.xlsx$", re.I), {
        "title": "Phase 4 RQ2 – Process Synthesis Report",
        "purpose": "Read-only Synthesematrix des CTI Intelligence Production Models.",
        "action": "Reviewentscheidung im zugehörigen phase4_rq2_intelligence_production_model_review.xlsx.",
    }),
    (re.compile(r"rq3_.*\.xlsx$", re.I), {
        "title": "Phase 4 RQ3 – Field Evolution Synthesis Report",
        "purpose": "Read-only Synthesematrix zu Trends, Methoden, Reife, Standards und AI/ML/LLM.",
        "action": "Reviewentscheidung im zugehörigen phase4_rq3_field_evolution_map_review.xlsx.",
    }),
    (re.compile(r"CTIpedia_.*FULL_REVIEW_.*\.xlsx$", re.I), {
        "title": "Konsolidiertes CTIpedia Review Bundle",
        "purpose": "Read-only Auditbundle mit Run-Status, Dateiinventar, Record-Coverage und allen Reviewentscheidungen.",
        "action": "Nicht als primäre Entscheidungsdatei verwenden. Entscheidungen werden in den einzelnen geschützten Review-XLSX gesetzt.",
    }),
]

STEP_ALIASES = {
    "phase2_gate_master": "phase2_gate_master",
    "phase1_master": "phase1_master",
    "phase2_fulltext_chunks": "phase2_fulltext_chunks",
    "phase2_semantic_candidates": "phase2_semantic_candidates",
    "phase2_evidence_atoms": "phase2_evidence_atoms",
    "phase3_rq1_extraction": "phase3_rq1_extraction",
    "phase3_rq2_extraction": "phase3_rq2_extraction",
    "phase3_rq3_extraction": "phase3_rq3_extraction",
    "phase3_merged_master": "phase3_merged_master",
    "phase3_cross_rq_bridge": "phase3_cross_rq_bridge",
    "phase3_shared_concept_vector": "phase3_shared_concept_vector",
    "phase4_rq1_concept_matrix": "phase4_rq1_concept_matrix",
    "phase4_rq2_intelligence_production_model": "phase4_rq2_intelligence_production_model",
    "phase4_rq3_field_evolution_map": "phase4_rq3_field_evolution_map",
    "phase4_cross_rq_integration": "phase4_cross_rq_integration",
}


def guide_path_for(xlsx_path: str | Path) -> Path:
    path = Path(xlsx_path)
    return path.with_name(f"{path.stem}_REVIEW_GUIDE.md")


def _normalise_column(name: str) -> str:
    return str(name or "").strip().replace(".", "__")


def _humanize(name: str) -> str:
    text = _normalise_column(name).replace("__", " / ").replace("_", " ")
    return text[:1].upper() + text[1:]


def column_description(name: str) -> str:
    key = _normalise_column(name)
    leaf = key.split("__")[-1]
    # Context columns keep the field's case (fulltext_gate__S0_pass); some keys are lower case.
    for candidate in (key, key.lower(), leaf, leaf.lower()):
        if candidate in COMMON_COLUMN_DESCRIPTIONS:
            return COMMON_COLUMN_DESCRIPTIONS[candidate]
    return f"Read-only Pipelinefeld: {_humanize(key)}. Bedeutung im zugehörigen Report/JSON-Kontext prüfen; nicht direkt in der XLSX umcodieren."


def infer_step_id(path: str | Path, explicit: str | None = None) -> str | None:
    if explicit and explicit in STEP_GUIDES:
        return explicit
    stem = Path(path).stem
    stem = re.sub(r"_review$", "", stem, flags=re.I)
    if stem in STEP_GUIDES:
        return stem
    for alias, step in STEP_ALIASES.items():
        if alias.lower() in stem.lower():
            return step
    if "rq1_packet" in stem:
        return "phase3_rq1_packet"
    if "rq2_packet" in stem:
        return "phase3_rq2_packet"
    if "rq3_packet" in stem:
        return "phase3_rq3_packet"
    return None


COMMON_COLUMN_DESCRIPTIONS.update({
    "auto_recommendation": "Automatische Empfehlung: ACCEPT, REEXTRACT oder EXCLUDE. Sie ist kein fachlicher Reviewerentscheid.",
    "reviewer_action": "Revieweraktion für den gesamten Record: ACCEPT, MODIFY, REEXTRACT, EXCLUDE oder PENDING.",
    "author_override_action": "Finaler Author-Override mit denselben strikt validierten Aktionen.",
    "review_disposition": "Bei MODIFY: ANALYTIC_KEEP, BACKGROUND_KEEP, MANUAL_PENDING, REPAIR_PENDING oder EXCLUDED. Nur Phase-2-Gate 15: OVERRIDE_KEEP = Aufnahme durch eine Person gegen die Modellbewertung (mit Routen und Begründung, nie AI_ASSISTED).",
    "review_analytic_routes": "Bei ANALYTIC_KEEP: A1, A2 und/oder B, durch Semikolon getrennt.",
    "review_repair_action": "Technisch auszuführende Rescue-Aktion vor der nächsten Stufe.",
    "review_page_ranges": "Für PROCESS_SELECTED_PAGES und PROCESS_PAGES_NO_FILTER (rc6): 1-basierte Seiten/Bereiche, z. B. 1-20;45-60. Die Spalte ist als Text formatiert; hat Excel einen Bereich trotzdem in ein Datum verwandelt (z. B. 1-20 → 20. Jan.), lehnt die Pipeline den Wert ab: mit Apostroph eingeben ('1-20).",
    "review_pdf_path": "Für REMAP_PDF/OCR/Selected Pages: existierender lokaler Volltextpfad.",
    "review_child_manifest": "Für SPLIT_CONTAINER: JSON/JSONL/CSV mit Child-IDs und Seitenbereichen.",
    "disposition": "Kanonische inhaltliche Disposition; getrennt vom technischen Workflowstatus.",
    "analytic_routes": "Kanonische Deep-Synthesis-Routen A1/RQ1, A2/RQ2 und B/RQ3.",
    "workflow_status": "READY, PENDING_REVIEW, PENDING_REPAIR oder STOPPED.",
    "evidence_level": "RQ3-Evidenzebene: PAPER_CONTRIBUTION oder EXPLICIT_FIELD_CLAIM; SLR_DERIVED_TREND entsteht erst in Phase 4.",
    "temporal_basis": "Explizite Basis eines RQ3-Feldclaims, z. B. Längsschnitt, Bibliometrie oder Mapping-Synthese.",
    "comparison_baseline": "Expliziter Vergleichsmaßstab eines Feldentwicklungsclaims.",
    "evidence_base_count": "Anzahl unabhängiger Quellen/Beobachtungen, auf denen der Feldclaim beruht.",
    "integrated_pathway_verified": "true nur bei evidenzgestützter Creation→Sharing→Usage-Relationskette; v4-Ausgabelabel integrated_csu_verified.",
    "learning_loop_verified": "true nur bei integrierter CSU-Kette plus strict feedback und expliziter Rückrelation; v4-Ausgabelabel learning_loop_verified.",
    "feedback_status": "v4 Feedback-Evidenz: strict, partial, mention_only oder absent. Nur strict kann einen Learning Loop tragen.",
    "evaluation_scope": "v4 trennt self_evaluation_of_proposed_artifact von Evaluation bestehender CTI-Prozesse/Modelle, vergleichender oder Field-Level-Evaluation.",
    "contribution_modes": "Mehrwertige Paper-Contribution in RQ2: applies_existing, extends, proposes_new, critiques, evaluates. Self-Evaluation des eigenen Artefakts erzeugt nicht automatisch evaluates.",
    "vector_status": "POPULATED oder SHARED_VECTOR_ZERO_RESULT; Nullresultate erfordern Adjudikation.",
})
COLUMN_OPTIONS.update({
    "auto_recommendation": "ACCEPT | REEXTRACT | EXCLUDE",
    "reviewer_action": "ACCEPT | MODIFY | REEXTRACT | EXCLUDE | PENDING",
    "author_override_action": "ACCEPT | MODIFY | REEXTRACT | EXCLUDE | PENDING",
    "review_disposition": "ANALYTIC_KEEP | OVERRIDE_KEEP (nur Gate 15, nur Person) | BACKGROUND_KEEP | MANUAL_PENDING | REPAIR_PENDING | EXCLUDED",
    "review_analytic_routes": "leer | A1 | A2 | B | A1;A2 | A1;B | A2;B | A1;A2;B",
    "review_repair_action": "PROCESS_STANDARD | PROCESS_FULL_DOCUMENT | PROCESS_SELECTED_PAGES | PROCESS_PAGES_NO_FILTER | SPLIT_CONTAINER | OCR_RETRY | REMAP_PDF | BACKGROUND_ONLY | EXCLUDE | MANUAL_PENDING",
    "evidence_level": "PAPER_CONTRIBUTION | EXPLICIT_FIELD_CLAIM",
    "vector_status": "POPULATED | SHARED_VECTOR_ZERO_RESULT",
    "coverage_status": "PASS | RETRIEVAL_DEGRADED | MANUAL_EVIDENCE_REQUIRED | REVIEW_REQUIRED",
})

# ---------------------------------------------------------------------------
# GROBID citation layer (branch feature/grobid-architecture)
# ---------------------------------------------------------------------------
COMMON_COLUMN_DESCRIPTIONS.update({
    "citation_layer_status": "GROBID-Zitationsschicht des Records: ok = Literaturverzeichnis und Zitatverweise aus der GROBID-TEI liegen auf den (klassischen) Chunks; sonst der Grund, warum sie fehlt: structured_xml_source, text_layer_requires_ocr (GROBID liest den kaputten Textlayer und kann kein OCR), grobid_service_unavailable, grobid_missing, grobid_error:<Code>, grobid_stale_version, grobid_corrupt, grobid_text_sanity_failed:<Flags>. Die Chunks selbst sind in jedem Fall die des klassischen Extraktors; ohne Schicht fehlen nur die Zitate (RQ1: no_citation_data).",
    "grobid_text_ratio": "Textmenge der TEI geteilt durch den Seitentext des klassischen Extraktors (nur zur Information, die Chunks hängen nicht davon ab). Werte um 0,6–0,9 sind normal; deutlich darunter fehlen GROBID Teile des Texts, dort lassen sich weniger Zitate übertragen.",
    "grobid_tei_callouts": "Zitatverweise in der TEI, die GROBID mit einem Eintrag des Literaturverzeichnisses verknüpft hat.",
    "grobid_callouts_on_chunks": "Davon auf den Chunktext übertragen: über ihren Textzusammenhang oder, bei nummerierten Zitaten, über die Referenznummer.",
    "grobid_callouts_on_chunks_share": "Anteil der TEI-Zitatverweise auf dem Chunktext (0–1). Deutlich unter 0,8: Stichprobe ansehen; RQ1 bekommt dort seltener eine Herkunft.",
    "grobid_callouts_by_method": "Wie die Verweise übertragen wurden: context (Marker mit Text davor und danach), left_context/right_context (nur eine Seite, die andere durch Seiten- oder Spaltenumbruch gestört), recovered_by_number (über die Referenznummer, auch Mitglieder eines Bereichs wie [10–14]).",
    "grobid_callouts_without_target": "Zitatverweise der TEI ohne Ziel im Literaturverzeichnis (GROBID konnte sie nicht verknüpfen; sie werden nicht übertragen).",
    "grobid_reference_numbers": "Bei nummerierten Zitaten: Zahl der Referenznummern, die eindeutig einem Eintrag zugeordnet sind (aus GROBIDs eigenen Verknüpfungen).",
    "grobid_cited_references": "Anzahl verschiedener Einträge des Literaturverzeichnisses, auf die Zitate im Chunktext verweisen.",
    "reference_number": "Nummer des Eintrags im Literaturverzeichnis bei nummerierten Zitaten (z. B. 12 für [12]); leer bei Autor-Jahr-Zitaten.",
    "citation_callouts": "Zitatverweise im Chunktext mit Zeichenposition, Ziel im Literaturverzeichnis (z. B. [12] → b11) und Übertragungsart (match: context, left_context, right_context, reference_number, reference_number_range).",
    "citations": "Im Atomtext zitierte Literaturstellen, aufgelöst über das Literaturverzeichnis des Papers (Marker, Referenznummer, Autor/Jahr, Titel, DOI, ggf. record_id im Korpus, Übertragungsart). Grundlage der Herkunftsauflösung von RQ1-Definitionen.",
    "origin_resolution_status": "RQ1-Herkunft über die Zitate im Definitionssatz: resolved, ambiguous (mehrere Kandidaten), unresolved, not_applicable_current_paper (eigene Definition des Papers), no_citation_data (die Belegatome enthalten keine Zitatverweise: Paper ohne Zitationsschicht oder Definition ohne Verweis) oder reviewer_set (im RQ1-Review per MODIFY gesetzt, wird nicht neu aufgelöst).",
    "grobid_status": "Status der GROBID-TEI im Cache: ok, error (GROBID konnte das PDF nicht verarbeiten, z. B. NO_BLOCKS bei Bild-PDFs), missing (keine TEI vorhanden), stale_version (andere GROBID-Version), corrupt (Prüfsumme falsch).",
    "grobid_version": "GROBID-Version, die die TEI erzeugt hat (erwartet 0.9.1).",
    "grobid_identity_status": "Abgleich TEI-Kopf mit dem Record: doi_match oder title_match = passt; title_partial/title_mismatch_check = Titel weicht ab (PDF prüfen); doi_mismatch = andere DOI im PDF, coverage_status wird REVIEW_REQUIRED (falsches PDF? dann REMAP_PDF); unknown = TEI ohne Titel/DOI.",
    "grobid_title_similarity": "Ähnlichkeit 0–1 zwischen Record-Titel und Titel im TEI-Kopf.",
    "grobid_bibliography_entries": "Anzahl der von GROBID gelesenen Einträge im Literaturverzeichnis.",
    "grobid_bibliography_in_corpus": "Davon Einträge, die selbst Records des Korpus sind (DOI oder nahezu gleicher Titel).",
    "selected_for_grobid": "Ob der Record in diesem Schritt an GROBID ging (abstract_needed: nur Records, die nach Schritt 00b noch ohne brauchbares Abstract sind; all: alle).",
    "abstract_status": "Zustand des Abstracts nach Schritt 00b (bibliografisch oder aus den APIs): present, missing, placeholder (z. B. 'No abstract available') oder truncated_or_short (unter 200 Zeichen oder mit Auslassungszeichen beginnend).",
    "stage_status": "Ergebnis des GROBID-Schritts: tei_ready, grobid_error, tei_missing (noch keine TEI, z. B. Colab ausstehend), not_selected, missing_document, not_pdf_structured_xml, skipped_long_document (über 80 Seiten, manueller Pfad).",
    "tei_status": "Status des TEI-Cache-Eintrags (ok, error, missing, stale_version, corrupt).",
    "error_code": "Fehlercode des Verarbeitungsschritts; bei GROBID z. B. NO_BLOCKS (kein Textlayer), TOO_MANY_BLOCKS, TIMEOUT oder HTTP_<Status>.",
    "processed_by": "Wo GROBID lief: service:<URL> (lokaler Docker-Dienst) oder colab:grobid-0.9.1-source-build.",
    "elapsed_s": "Verarbeitungszeit von GROBID für das PDF in Sekunden.",
    "pdf_sha256": "SHA-256 des PDFs; Schlüssel des TEI-Caches.",
    "enrichment_action": "Was mit dem Abstract geschah: unchanged_bibliographic (brauchbares Abstract aus dem Record oder aus Schritt 00b vorhanden, unverändert), filled_missing/filled_placeholder (aus dem Dokument ergänzt), replaced_truncated (abgeschnittenes Abstract ersetzt, Original in abstract_original), kept_bibliographic (nicht ergänzt, Grund in enrichment_reason).",
    "enrichment_reason": "Begründung zu enrichment_action, z. B. identity_unconfirmed:<Status>, document_abstract_too_short, document_abstract_not_english, document_abstract_text_sanity:<Flags>, copyright_or_licence_text, manual_reject_list, tei_missing.",
    "abstract_status_before": "Zustand des Abstracts vor Schritt 00d, also nach Schritt 00b (present, missing, placeholder, truncated_or_short).",
    "abstract_source_before": "Herkunft dieses Abstracts: bibliographic_record (stand im Record), die API-Quelle aus Schritt 00b (z. B. s2_batch, ieee) oder leer (kein brauchbares Abstract).",
    "document_source": "Quelle des Dokument-Abstracts: grobid_tei_header (Kopf der GROBID-TEI des PDFs) oder jats_xml_front (Verlags-XML).",
    "document_identity_status": "Gehört das Dokument zum Record? doi_match oder title_match = bestätigt (nur dann wird ergänzt); title_partial, title_mismatch_check, doi_mismatch, unknown = nicht bestätigt.",
    "document_title_similarity": "Ähnlichkeit 0–1 zwischen Record-Titel und Dokumenttitel.",
    "chars_before": "Zeichen des Abstracts vor der Ergänzung.",
    "chars_after": "Zeichen des Abstracts nach der Ergänzung.",
    "english_ratio": "Englisch-Anteil 0–1 des Textes (Schwelle 0,65 wie im Phase-2-Extraktions-Gate); im Abstract-Bericht: des Dokument-Abstracts.",
    "containment": "Nur bei truncated_or_short: Anteil der Wörter des bibliografischen Kurztexts, die im Dokument-Abstract vorkommen (mindestens 0,5 für den Ersatz).",
    "keywords_filled": "true, wenn die Keywords aus dem Dokument übernommen wurden (nur bei ergänztem Abstract und fehlenden Keywords).",
    "abstract_before": "Abstract vor Schritt 00d (aus dem Record oder aus Schritt 00b).",
    "abstract_after": "Abstract, das Phase 1 jetzt sieht (nur bei Änderung gefüllt).",
    "abstract_source": "Herkunft des Abstracts im Phase-1-Input: bibliographic_record (stand im Record), die API-Quelle aus Schritt 00b (s2_batch, s2_title_match, openalex_doi, springer, ieee, elsevier_sciencedirect, scopus, crossref), grobid_tei_header oder jats_xml_front (aus dem Dokument, Schritt 00d) oder leer (kein Abstract).",
    "abstract_original": "Abstract vor Schritt 00d (aus dem Record oder aus Schritt 00b; nur bei Records, deren Abstract 00d ersetzt hat).",
    "keywords_source": "Herkunft der Keywords: bibliographic_record, grobid_tei_header, jats_xml_front oder leer.",
    "abstract_enrichment": "Schritt 00b (Abstracts aus den APIs, wie auf main), nur bei Records, die ohne Abstract kamen: status filled (source = Quelle, match) oder missing (reason), Datum, Werkzeugversion.",
    "abstract_enrichment_document": "Protokoll von Schritt 00d (Abstract aus dem Dokument) je Record: Aktion, Grund, Zustand und Herkunft vorher, Identität, Längen, GROBID-Version, Hashes.",
    "origin_resolution_method": "Wie die Quelle bestimmt wurde: single_citation_in_definition_sentence, definition_sentence_citation_named_by_model, evidence_citation_named_by_model.",
    "origin_ref_id": "ID des Eintrags im Literaturverzeichnis des Papers (GROBID, z. B. b11).",
    "origin_title": "Titel der zitierten Quelle laut Literaturverzeichnis.",
    "origin_record_id": "record_id der zitierten Quelle, wenn sie selbst im Korpus ist.",
    "origin_review_flags": "Hinweise zur Prüfung, z. B. provenance_review:current_paper_statement_with_citation_in_definition_sentence (Modell sagt eigene Definition, der Satz zitiert aber eine Quelle) oder origin_review:model_names_another_reference.",
    "definition_sentence_citations": "Literaturstellen, die im Satz der Definition zitiert werden.",
    "origin_candidates": "Mögliche Quellen, wenn die Herkunft nicht eindeutig ist (ambiguous/unresolved).",
    "origin_model_values": "Ursprüngliche Modellangaben (cited_source, origin_bib_key, origin_doi, origin_author_year), falls die Auflösung Felder ergänzt hat.",
    "origin_titles": "Titel der zitierten Quelle(n) der Definitionsfamilie.",
    "origin_dois": "DOI(s) der zitierten Quelle(n) der Definitionsfamilie.",
    "origin_record_ids": "Korpus-record_id(s) der zitierten Quelle(n).",
    "origin_resolution_methods": "Methoden, mit denen die Herkunft der Familie bestimmt wurde.",
})
COLUMN_OPTIONS.update({
    "grobid_status": "ok | error | missing | stale_version | corrupt",
    "grobid_identity_status": "doi_match | title_match | title_partial | title_mismatch_check | doi_mismatch | unknown",
    "citation_layer_status": "ok | structured_xml_source | text_layer_requires_ocr | grobid_service_unavailable:… | grobid_missing | grobid_error:<Code> | grobid_stale_version | grobid_corrupt | grobid_text_sanity_failed:<Flags>",
    "stage_status": "tei_ready | grobid_error | tei_missing | not_selected | missing_document | not_pdf_structured_xml | skipped_long_document",
    "enrichment_action": "unchanged_bibliographic | filled_missing | filled_placeholder | replaced_truncated | kept_bibliographic",
    "abstract_source": "bibliographic_record | s2_batch | s2_title_match | openalex_doi | springer | ieee | elsevier_sciencedirect | scopus | crossref | grobid_tei_header | jats_xml_front | leer",
})
STEP_GUIDES["phase2_fulltext_chunks"]["questions"] = list(STEP_GUIDES["phase2_fulltext_chunks"]["questions"]) + [
    "GROBID-Zitationsschicht: citation_layer_status = ok? Sonst den Grund lesen; das ist kein Ausschlussgrund, die Chunks sind dieselben, es fehlen nur die Zitate für RQ1. grobid_identity_status = doi_match/title_match? Bei doi_mismatch das PDF prüfen (REMAP_PDF). grobid_callouts_on_chunks_share deutlich unter 0,8: im Kopf behalten, RQ1-Herkünfte dieses Papers stichprobenartig prüfen.",
]
FILE_ROLE_PATTERNS[0:0] = [
    (re.compile(r"grobid_stage_report\.xlsx$", re.I), {
        "title": "GROBID – TEI je PDF (Zitationsschicht und Dokument-Abstracts)",
        "purpose": "Read-only: Für welche PDFs liegt eine GROBID-TEI vor (stage_status tei_ready), wo gab es GROBID-Fehler, welche Records gehen ohne TEI weiter (ohne Zitationsschicht).",
        "action": "Nichts ausfüllen. grobid_error/tei_missing sind kein Ausschluss; diese Records laufen in Phase 2 wie immer, nur ohne Zitationsschicht (RQ1 ohne Herkunft aus dem Literaturverzeichnis). tei_missing nach einer Colab-Übergabe: GROBID_RETURN.zip in RETURN_FROM_COLAB legen und den Launcher neu starten.",
    }),
    (re.compile(r"document_abstract_report\.xlsx$", re.I), {
        "title": "Phase 1 – Abstract aus dem Dokument (GROBID, Schritt 00d)",
        "purpose": "Read-only Prüfung vor dem Phase-1-Export: Für Records, die nach Schritt 00b (Abstracts aus den APIs) noch ohne brauchbares Abstract sind, wurde das Abstract aus dem Dokumentkopf übernommen (enrichment_action filled_*/replaced_truncated). Records mit Abstract aus dem Record oder aus 00b bleiben unverändert (abstract_source_before).",
        "action": "Für jede Zeile mit filled_* oder replaced_truncated abstract_after mit dem PDF vergleichen (gleiches Paper? wirklich das Abstract?). Falls falsch: die record_id als eigene Zeile in die Datei document_abstract_reject_ids.txt im selben Ordner schreiben und speichern, dann im Launcher C (Schritt 00d läuft sofort neu, der Prüfpunkt 00e erscheint erneut) oder X (00d läuft beim nächsten Start neu); dieser Record behält sein bisheriges Abstract. Die Liste muss vor dem Phase-1-Batch endgültig sein. In der XLSX selbst nichts ändern.",
    }),
    (re.compile(r"rq1_definition_origins\.xlsx$", re.I), {
        "title": "Phase 4 RQ1 – Herkunft der Definitionen (Genealogie, M5)",
        "purpose": "Read-only: je Definition die Modellangabe zur Quelle neben der Auflösung über die zitierten Literaturstellen (GROBID).",
        "action": "Zeilen mit origin_review_flags oder origin_resolution_status ambiguous prüfen; Korrekturen im RQ1-Review (phase3_rq1_extraction_review.xlsx) bzw. in der Adjudikation, nicht in dieser Datei.",
    }),
]


def infer_file_role(path: str | Path) -> dict[str, Any] | None:
    name = Path(path).name
    for pattern, info in FILE_ROLE_PATTERNS:
        if pattern.search(name):
            return info
    return None


def inspect_workbook(path: str | Path) -> list[dict[str, Any]]:
    p = Path(path)
    if not p.exists():
        return []
    wb = load_workbook(p, read_only=True, data_only=False)
    sheets: list[dict[str, Any]] = []
    try:
        for ws in wb.worksheets:
            header_row = 1
            headers: list[str] = []
            # 20.11.2026 (full run, 00d): workbooks streamed by slr_core.write_xlsx (write-only) carry no <dimension>, so a
            # read-only sheet reports max_row/max_column as None. Read the first rows in one pass and count rows when needed.
            for r, vals in enumerate(ws.iter_rows(min_row=1, max_row=8, values_only=True), start=1):
                vals = list(vals)
                nonempty = [v for v in vals if v not in (None, "")]
                if len(nonempty) >= 2:
                    header_row = r
                    headers = [str(v).strip() if v not in (None, "") else "" for v in vals]
                    while headers and not headers[-1]:
                        headers.pop()
                    break
            total = ws.max_row if isinstance(ws.max_row, int) else sum(1 for _ in ws.iter_rows(values_only=True))
            sheets.append({"name": ws.title, "header_row": header_row, "headers": headers, "rows": max(0, total - header_row)})
    finally:
        wb.close()
    return sheets


def _editable_info(column: str, path: Path, sheet_name: str) -> tuple[str, str]:
    key = _normalise_column(column)
    if key in {"reviewer_action", "author_override_action"}:
        return "JA", "ACCEPT | MODIFY | REEXTRACT | EXCLUDE | PENDING"
    if key in {"review_disposition", "review_analytic_routes", "review_repair_action", "review_page_ranges", "review_pdf_path", "review_child_manifest"}:
        return "JA", COLUMN_OPTIONS.get(key, "Freitext gemäß Reviewaktion")
    if key == "reviewer_instance_action":
        return "JA", "ACCEPT | MODIFY | REEXTRACT | EXCLUDE | PENDING"
    if key == "reviewer_corrected_codes":
        return "JA", "Nur bei MODIFY: valides JSON mit den korrigierten Feldern/Werten; neue/geänderte Codewerte brauchen Zell-Evidenz über \"cell_evidence_add\": [{dimension, value, support_status, evidence_atom_ids}]; sonst leer"
    if key == "review_zero_result_action":
        return "JA", "REEXTRACT | REMOVE_ROUTE | MANUAL_ACCEPT_ZERO"
    if key == "entscheidung" and "fulltext_checklist" in path.stem.lower():
        return "JA", "Pfad zu PDF/XML (Datei muss existieren) | EX9"
    if key == "review_add_chunk_ids":
        return "JA", "Chunk-IDs/Bereiche, z. B. C00025-C00034; C00040, oder ALL (alle READY-Chunks); nur mit MODIFY und Begründung"
    if key == "review_rerun_params":
        return "JA", "Nur mit REEXTRACT (Nacharbeit). Atome: max_atoms=<n>; per_window=<n>; min_per_window=<n>; protect=<Chunk-IDs/Bereiche/ALL>; full=true|false. Leer = Standard (Atome: alle Atome aller Fenster). API-Gates: leer lassen (erneute Anfrage)"
    if key == "review_repair_note":
        return "NEIN", "Hinweis nach automatischer Nacharbeit (vorherige Entscheidung); nur lesen"
    if key in {"reviewer_reason", "reviewer_name", "reviewer_timestamp", "author_override_reason", "author_name", "author_timestamp"}:
        return "JA", "Freitext; Timestamp vorzugsweise ISO-8601"
    if key == "review_action" and ("identity" in path.stem.lower() or "identity" in sheet_name.lower()):
        return "JA", "map_existing | new_record | ignore_source_alias"
    if key == "review_record_id" and ("identity" in path.stem.lower() or "identity" in sheet_name.lower()):
        return "JA", "existierende kanonische record_id; nur bei map_existing"
    if key == "review_final_ex_code" and ("adjudication" in path.stem.lower() or "adjudication" in sheet_name.lower()):
        return "JA", "EX1 | EX2 | EX3 | EX4 | EX5 | EX6 | EX7 | EX8 | EX9"
    if key == "review_notes" and ("phase0" in path.stem.lower() or "identity" in sheet_name.lower() or "adjudication" in sheet_name.lower()):
        return "JA", "Freitext; Entscheidung und Evidenz/Verweis dokumentieren"
    leaf = key.split("__")[-1]
    option = next((COLUMN_OPTIONS[c] for c in (key, key.lower(), leaf, leaf.lower()) if c in COLUMN_OPTIONS), "Nur lesen")
    return "NEIN", option


def _required_info(column: str, path: Path, sheet_name: str) -> str:
    """Human-facing obligation rule for editable workbook fields."""
    key = _normalise_column(column)
    if key == "entscheidung" and "fulltext_checklist" in path.stem.lower():
        return "JA – jede Zeile (Pfad oder EX9)"
    if key == "review_add_chunk_ids":
        return "BEDINGT – nur MODIFY an der Semantik-Review, mit Begründung"
    if key == "review_rerun_params":
        return "NEIN – optional bei REEXTRACT; ohne Eintrag gilt der Standard der Nacharbeit"
    if key == "reviewer_action":
        return "JA – jede ungelöste Record-Zeile"
    if key == "reviewer_reason":
        return "BEDINGT – Pflicht bei MODIFY/REEXTRACT/EXCLUDE oder Abweichung von Automatik"
    if key in {"reviewer_name", "reviewer_timestamp"}:
        return "JA – sobald eine manuelle Entscheidung gesetzt wird"
    if key == "author_override_action":
        return "NEIN – nur bei bewusster Überstimmung"
    if key in {"author_override_reason", "author_name", "author_timestamp"}:
        return "BEDINGT – nur wenn Author-Override verwendet wird"
    if key in {"review_disposition", "review_analytic_routes"}:
        return "BEDINGT – bei MODIFY des finalen Routing/Disposition"
    if key == "review_repair_action":
        return "BEDINGT – bei technischer Reparatur/REEXTRACT"
    if key == "review_page_ranges":
        return "BEDINGT – nur PROCESS_SELECTED_PAGES und PROCESS_PAGES_NO_FILTER"
    if key == "review_pdf_path":
        return "BEDINGT – nur REMAP_PDF"
    if key == "review_child_manifest":
        return "BEDINGT – nur SPLIT_CONTAINER"
    if key == "review_zero_result_action":
        return "BEDINGT – bei routed zero/missing Phase-3 result"
    if key == "reviewer_instance_action":
        return "JA – jede zu prüfende Instance/Relation"
    if key == "reviewer_corrected_codes":
        return "BEDINGT – nur bei MODIFY; JSON"
    if key == "review_action" and ("identity" in path.stem.lower() or "identity" in sheet_name.lower()):
        return "JA – jede Konfliktzeile"
    if key == "review_record_id" and ("identity" in path.stem.lower() or "identity" in sheet_name.lower()):
        return "BEDINGT – nur map_existing"
    if key == "review_final_ex_code":
        return "JA – jede Adjudikationszeile"
    if key == "review_notes" and ("phase0" in path.stem.lower() or "identity" in sheet_name.lower() or "adjudication" in sheet_name.lower()):
        return "JA – Entscheidung/Evidenz dokumentieren"
    if key.startswith("reviewer_"):
        return "Gemäß Sheet-Regel/Companion Guide"
    return "–"


def _phase0_special(path: Path) -> dict[str, Any] | None:
    low = path.name.lower()
    if low == "phase0_identity_conflicts_review.xlsx":
        return {
            "title": "Phase 0 – Identity Conflict Review",
            "purpose": "Mehrdeutige BibTeX-Einträge eindeutig einem bestehenden kanonischen Record zuordnen, als neuen Record deklarieren oder als reine Quellalias-Zeile ignorieren.",
            "instructions": [
                "map_existing: review_record_id mit exakt einer existierenden kanonischen ID befüllen.",
                "new_record: nur wenn es tatsächlich eine neue Publikation und keine Dublette/Alias ist; review_record_id leer lassen.",
                "ignore_source_alias: nur wenn die Bib-Zeile keinen eigenen kanonischen Record bilden soll.",
                "Titel, DOI, Autoren, Jahr und candidate_details gemeinsam prüfen; DOI allein nicht blind verwenden, wenn Metadaten widersprüchlich sind.",
            ],
        }
    if low == "phase0_manual_adjudications_review.xlsx":
        return {
            "title": "Phase 0 – Manual Exclusion Adjudication Review",
            "purpose": "Mehrdeutige oder ungelöste manuelle Exklusionsnotizen auf genau einen finalen EX-Code normalisieren.",
            "instructions": [
                "review_final_ex_code muss genau einen Code EX1–EX9 enthalten.",
                "EX8 ist nicht terminal für RQ3/B: es beschränkt Deep Synthesis A1/A2, sofern dort Substanz fehlt.",
                "EX5/EX7 nur mit dokumentierter kanonischer bzw. terminaler Zielpublikation verwenden.",
                "Bei nicht im aktuellen BIB-Corpus vorhandenen Alt-Records nichts erzwingen; out_of_scope_not_in_current_bib beachten.",
            ],
        }
    if low == "phase0_review_full.xlsx":
        return {
            "title": "Phase 0 – Vollständiges Identity/Adjudication/PDF Auditbundle",
            "purpose": "Gesamtprüfung der kanonischen Identität, Bib-Aliase, manuellen EX-Codes, aktuellen PDF-Pfade und ausgewählten Phase-1-Kandidaten.",
            "instructions": [
                "Nur die gelb markierten Felder in Identity Conflicts und Manual Adjudications sind editierbar.",
                "Änderungen werden erst wirksam, wenn diese XLSX als Phase-0 Review-Input konfiguriert und Phase 0 neu ausgeführt wird.",
                "Selected Corpus kontrollieren: terminale EX1–EX7/EX9 dürfen keine Phase-1-Kandidaten sein; EX8 kann als nichtterminale Restriktion bestehen.",
                "Current PDF Map ist Audit; falsche Pfade in der Quell-Mapping-CSV korrigieren.",
            ],
        }
    return None


def render_guide(
    xlsx_path: str | Path,
    *,
    step_id: str | None = None,
    next_step: str | None = None,
    description: str | None = None,
    context_fields: Iterable[str] | None = None,
) -> str:
    path = Path(xlsx_path)
    sheets = inspect_workbook(path)
    resolved_step = infer_step_id(path, step_id)
    step = STEP_GUIDES.get(resolved_step or "")
    phase0 = _phase0_special(path)
    role = infer_file_role(path)

    title = (phase0 or step or role or {}).get("title") or f"Review Guide – {path.name}"
    purpose = description or (phase0 or step or role or {}).get("purpose") or "Diese Datei ist ein Pipelinebericht. Prüfe die Spalten gemäß dem zugehörigen Review-Schritt."

    lines = [
        f"# {title}",
        "",
        f"**Guide-Version:** `{GUIDE_VERSION}`  ",
        f"**XLSX:** `{path.name}`  ",
        f"**Pfad:** `{path.resolve()}`  ",
    ]
    # rc6: plain-language block for people first (what you check, what you can choose, what happens next)
    from human_guides import human_block_markdown
    human = human_block_markdown(path, resolved_step)
    if human:
        lines[1:1] = [""] + human
    if resolved_step:
        lines.append(f"**Pipeline-Step:** `{resolved_step}`  ")
    if next_step:
        lines.append(f"**Nächster Step bei ACCEPT/MODIFY:** `{next_step}`  ")
    lines += ["", "## Zweck", "", purpose, "",
        "## Übergreifende Anleitung", "",
        "Für alle manuellen Pipeline-Aktionen siehe `protocol/Human_Action_Manual_v4.md`. "
        "Dieser Companion Guide ist für die konkrete XLSX maßgeblich und listet unten jede editierbare Spalte, Pflichtbedingung und erlaubte Eingabe.",
        ""
    ]

    standard_review = any("reviewer_action" in (sheet.get("headers") or []) for sheet in sheets)
    if standard_review:
        lines += [
            "## Entscheidungslogik und Priorität",
            "",
            "Die Entscheidung gilt für den **gesamten Record**, nicht für einzelne Chunks, Windows, Atoms oder Instances.",
            "",
            "1. `author_override_action` hat höchste Priorität.",
            "2. Sonst gilt `reviewer_action`.",
            "3. Nur wenn beide PENDING sind, gilt die automatische Empfehlung; im strikten Gate müssen PENDING-Zeilen vor Fortsetzung aufgelöst werden.",
            "   `[A]` trägt die automatische Empfehlung als `AUTO_ACCEPTED` ein (nicht unter deinem Namen); solche Zeilen zählen als automatisch übernommen, nicht als menschlicher Review. Zeilen mit `human_decision_required=true` füllt `[A]` nie aus.",
            "   Entscheidungen, die ein KI-Assistent vorbereitet oder getroffen hat, tragen `reviewer_name = AI_ASSISTED:<Werkzeug>` (z. B. `AI_ASSISTED:codex`); sie zählen nie als menschlicher Review.",
            "4. ACCEPT bestätigt den vorhandenen Zustand. MODIFY verlangt konkrete Disposition/Routen/Rescue-Felder. REEXTRACT stoppt zur erneuten Extraktion. EXCLUDE beendet den Record.",
            "",
            "### Was soll eingetragen werden?",
            "",
            "- Normaler manueller Review: Reviewer-Spalten ausfüllen; Author-Spalten auf PENDING lassen.",
            "- Author-Override nur bei bewusster finaler Überstimmung verwenden.",
            "- Bei jeder Abweichung von `auto_recommendation` sowie bei MODIFY, REEXTRACT oder EXCLUDE eine konkrete, evidenzbezogene Begründung eintragen.",
            "- Zeilen niemals löschen, sortieren ist erlaubt. `record_id` niemals ändern.",
            "",
        ]

    if step:
        if standard_review:
            lines += [
                "## Fachliche Review-Regel", "",
                f"**ACCEPT/MODIFY:** {step['yes']}", "",
                f"**REEXTRACT/EXCLUDE:** {step['no']}", "",
                "Prüffragen:",
            ]
        else:
            lines += ["## Fachliche Review-Regel", "", f"**Behalten:** {step['yes']}", "", f"**Stoppen:** {step['no']}", "", "Prüffragen:"]
        for q in step.get("questions", []):
            lines.append(f"- {q}")
        lines += ["", f"**Granularität:** {step.get('granularity', '')}", ""]
    elif phase0:
        lines += ["## Fachliche Review-Regel", ""]
        for item in phase0.get("instructions", []):
            lines.append(f"- {item}")
        lines.append("")
    elif role:
        lines += ["## Verwendung", "", role.get("action", "Nur lesen und als Evidenz für das zugehörige Review-Gate verwenden."), ""]
    else:
        lines += ["## Verwendung", "", "Diese XLSX besitzt keine bekannte editierbare Review-Schnittstelle. Behandle sie als read-only Report; wirksame Entscheidungen nur in Dateien mit `reviewer_action` bzw. den expliziten Phase-0-Reviewspalten setzen.", ""]

    if resolved_step == "phase1_master":
        lines += ["## Phase-1 Inclusion/Exclusion Guardrail", "", "- Im Zweifel `ACCEPT`: Phase 1 soll Recall erhalten und Fulltextprüfung ermöglichen.", "- EX1 und EX6 sind die primären sicheren Phase-1-Hard-Excludes.", "- Standards/Formate und Hidden CTI nicht als Pure Tech ausschließen.", "- Sekundärstudien für RQ3 behalten; RQ1 nur bei eigener Definition.", ""]
    if resolved_step == "phase2_gate_master" or "adjudication" in path.name.lower():
        lines += ["## EX-Code-Referenz", ""]
        for code, meaning in EXCLUSION_CODES.items():
            lines.append(f"- **{code}:** {meaning}")
        lines.append("")

    lines += ["## Spaltenbeschreibung", ""]
    if not sheets:
        lines += ["Die XLSX konnte beim Erstellen des Guides nicht gelesen werden.", ""]
    for sheet in sheets:
        lines += [f"### Sheet `{sheet['name']}`", "", f"- Datenzeilen: {sheet['rows']}", f"- Erkannte Kopfzeile: {sheet['header_row']}", ""]
        headers = [h for h in sheet.get("headers") or [] if h]
        if not headers:
            lines += ["Keine tabellarische Kopfzeile erkannt.", ""]
            continue
        lines += ["| Spalte | Bedeutung | Bearbeiten? | Pflicht / wann? | Erlaubte Werte / Eingabe |", "|---|---|---|---|---|"]
        for header in headers:
            editable, options = _editable_info(header, path, sheet["name"])
            required = _required_info(header, path, sheet["name"]) if editable == "JA" else "–"
            desc = column_description(header).replace("|", "\\|")
            options_md = str(options).replace("|", "\\|")
            required_md = required.replace("|", "\\|")
            lines.append(f"| `{header}` | {desc} | **{editable}** | {required_md} | {options_md} |")
        lines.append("")

    if context_fields:
        missing_context = [str(f) for f in context_fields if all(_normalise_column(f) not in [_normalise_column(h) for h in (s.get('headers') or [])] for s in sheets)]
        if missing_context:
            lines += ["## Erwartete Kontextfelder, die nicht als Spalte erkannt wurden", ""]
            for field in missing_context:
                lines.append(f"- `{field}`")
            lines.append("")

    lines += [
        "## Abschluss vor dem Fortsetzen",
        "",
        "- Datei speichern und schließen.",
        "- Keine Zeilen, Header oder `record_id` verändern.",
        "- Bei strikter Anwendung darf keine relevante Reviewer- und Author-Entscheidung gleichzeitig PENDING bleiben.",
        "- Bei Upstream-Fehlern (falsche PDF, defekte Extraktion, falsches Routing) nicht durch kosmetische Zelländerungen im Report reparieren; die verursachende Stufe korrigieren und neu erzeugen.",
        "",
    ]
    return "\n".join(lines)


def write_review_guide(
    xlsx_path: str | Path,
    *,
    step_id: str | None = None,
    next_step: str | None = None,
    description: str | None = None,
    context_fields: Iterable[str] | None = None,
    force: bool = True,
) -> Path:
    xlsx = Path(xlsx_path)
    guide = guide_path_for(xlsx)
    if guide.exists() and not force:
        return guide
    text = render_guide(
        xlsx,
        step_id=step_id,
        next_step=next_step,
        description=description,
        context_fields=context_fields,
    )
    guide.write_text(text, encoding="utf-8", newline="\n")
    return guide


# ---------------------------------------------------------------------------
# rc4 package (review of the second L7 run, protocol/CTIpedia_Pilot24_Review_rc4.md)
# ---------------------------------------------------------------------------
COMMON_COLUMN_DESCRIPTIONS.update({
    "auto_recommendation": "Automatische Empfehlung: ACCEPT, MODIFY (rc4: Nullergebnis-Route entfernen), REEXTRACT oder EXCLUDE. Sie ist kein fachlicher Reviewerentscheid.",
    "auto_repair_action": "rc4: Rescue-Aktion der automatischen Empfehlung (PROCESS_STANDARD, OCR_RETRY); [A] übernimmt sie mit REEXTRACT.",
    "auto_zero_result_action": "rc4 (D12): REMOVE_ROUTE für eine extrahierte, aber leere Spur; [A] darf sie anwenden (AUTO_ZERO_RESULT_ROUTE_REMOVED).",
    "auto_disposition": "rc4: Disposition der automatischen MODIFY-Empfehlung (ANALYTIC_KEEP mit den verbleibenden Routen).",
    "auto_analytic_routes": "rc4: Routen, die nach dem Entfernen der leeren Spur bleiben.",
    "review_add_chunk_ids": "rc4: Bei MODIFY an der Semantik-Review: Chunks, die das Retrieval verfehlt hat (IDs oder Bereiche, z. B. C00025-C00034; C00040), mit Begründung. Textzelle.",
    "review_rerun_params": "rc5: Einstellungen der automatischen Nacharbeit bei REEXTRACT. Der Lauf bricht nicht mehr ab: Die Pipeline wiederholt den Schritt nur für diese Records mit diesen Einstellungen, invalidiert die abhängigen Schritte, startet sich neu und öffnet dieses Review wieder (unveränderte Records behalten ihre Entscheidung). Atome: max_atoms=400; per_window=6; min_per_window=2; protect=C00049,C00053 C00150-C00152 (oder ALL); full=true. Leer = Atome vollständig (alle Atome aller Kandidatenfenster). Höchstens 2 Nacharbeiten je Record und Gate, danach entscheidet eine Person.",
    "review_repair_note": "rc5: Nach einer automatischen Nacharbeit neu zu prüfen; zeigt die vorherige Entscheidung. Nur lesen.",
    "identity_review_required": "rc4: Die DOI im PDF-Kopf weicht vom Record ab. Eine Person entscheidet: ACCEPT nach Prüfung (z. B. Preprint-DOI) oder MODIFY mit REMAP_PDF.",
    "review_flags": "Prüfhinweise der Pipeline. Blockierend (human_decision_required): S4_secondary_study_in_A1, S4_signal_conflict, feedback_signal_unsupported in einer Learning-Loop-Route; nur Information: A1_without_definitional_statement, S4_signal_info, cross_group_citations.",
    "cross_group_citations": "rc4: Atom-Zitate außerhalb der Paketgruppen des Atoms; behalten und gezählt (Gruppen sind Hinweise, keine Grenzen).",
    "coding_consistency_flags": "rc4 (D19): Codes ohne passende Evidenz in den zitierten Atomen. Mit MODIFY und cell_evidence_add korrigieren oder begründet akzeptieren; nie automatisch geändert.",
    "source_type": "rc4 (D13): Knotentyp der Quelle einer RQ2-Relation (actor, activity, system, artifact, requirement, outcome, unspecified).",
    "target_type": "rc4 (D13): Knotentyp des Ziels einer RQ2-Relation.",
    "direction_normalized": "rc4: Die Relation wurde umgedreht, weil ihre typisierten Enden nur in umgekehrter Rolle passen (protokolliert).",
    "role_mismatch": "rc4: Die typisierten Enden passen in keiner Richtung zur Relation; prüfen.",
    "forward_delivery_not_feedback": "rc4 (D14): feeds_back_to von einem Artefakt an ein System oder einen Akteur ist Weitergabe/Nutzung, kein Feedback.",
    "feedback_scope": "rc4 (D14): Reichweite des Feedbacks: artifact_correction, model_or_tool_calibration, analyst_knowledge, requirements_or_planning, operational_tuning, governance_policy, unspecified, none.",
    "learning_loop_scope_class": "rc4: local_correction (nur Artefakt- oder Modellkorrektur) oder process_level.",
    "relation_integrity_status": "rc4: COMPLETE (alle Relationen mit beiden Enden und Atomen, jede vorhandene Domäne mit eigener Relation), PARTIAL oder MISSING.",
    "relation_normalization_log": "rc4: Protokoll der Richtungs- und Rollenprüfung der Relationen.",
    "feedback_target_matches_relation": "rc4: Das codierte feedback_target ist Ziel einer Rückrelation (diagnostisch, ändert keinen Status).",
    "evidence_origin": "rc4 (D15): own_data, reported_from_cited_study, mixed oder not_applicable. Berichtete Ergebnisse einer zitierten Studie sind keine Primärdaten dieses Papers.",
    "evidence_role": "rc4: own_primary oder reported_secondary (abgeleitet aus evidence_origin).",
    "field_claim_kind": "rc4 (D15): temporal_change (Veränderung über die Zeit) oder field_state (aktueller Stand des Feldes). Nur temporal_change trägt die zeitliche Dimension.",
    "user_or_sharing_evaluation_present": "rc4: Evaluation von Analystenleistung oder Sharing-Wirksamkeit; kein operativer Wertnachweis.",
    "operational_value_evidence_present": "rc4: nur bei Evaluationsobjekt decision_quality, operational_outcome oder organizational_value.",
    "rc4_rule_log": "rc4: Protokoll der deterministischen RQ3-Regeln (z. B. study_role → secondary_synthesis).",
    "standard_date_notes": "rc4: Jahr eines CTI-Standards weicht vom Veröffentlichungsdatum ab (nur Hinweis, nichts geändert).",
    "review_checks": "rc4: Prüfhinweise, z. B. knowledge_graph ohne Beleg im Zitat, Evidenzbasis ohne Sekundärdesign.",
    "evidence_strength": "rc4 (D16): shared_atom (direkte Evidenz), model_coded_relation (Code des Modells, nie direkt) oder rule_derived.",
    "target_level": "rc4: instance oder construct (RQ3-Relationscodes zielen auf das Konstrukt des Papers).",
    "claim_status": "rc4: stated oder proposed_or_future (Vorschlag für künftige Arbeit, keine beobachtete Beziehung).",
    "evidence_atom_refs": "rc4: atom-IDs mit record_id (record_id#atom_id), eindeutig über Papers hinweg.",
    "synthesis_kind": "rc4 (D17): CORPUS_PREVALENCE, RECURRING_FIELD_CLAIM oder TEMPORAL_CHANGE.",
    "evidence_level": "RQ3-Evidenzebene: PAPER_CONTRIBUTION oder EXPLICIT_FIELD_CLAIM; Korpus-Synthesen (SLR_DERIVED_CORPUS_PREVALENCE, _RECURRING_FIELD_CLAIM, _TEMPORAL_CHANGE) entstehen erst in Phase 4.",
})
COLUMN_OPTIONS.update({
    "auto_recommendation": "ACCEPT | MODIFY | REEXTRACT | EXCLUDE",
    "review_add_chunk_ids": "Chunk-IDs/Bereiche, z. B. C00025-C00034; C00040 (nur mit MODIFY und Begründung)",
    "feedback_scope": "artifact_correction | model_or_tool_calibration | analyst_knowledge | requirements_or_planning | operational_tuning | governance_policy | unspecified | none",
    "evidence_origin": "own_data | reported_from_cited_study | mixed | not_applicable",
    "field_claim_kind": "temporal_change | field_state",
    "evidence_strength": "shared_atom | model_coded_relation | rule_derived",
    "synthesis_kind": "CORPUS_PREVALENCE | RECURRING_FIELD_CLAIM | TEMPORAL_CHANGE",
})
