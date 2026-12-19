# GROBID-Zitationsschicht v2 — Literaturverzeichnis und Zitate aus GROBID 0.9.1 auf den klassischen Chunks

Stand 2026-10-26 · Branch `feature/grobid-architecture` · Status: **Kandidat**, nicht gemergt. Über den Merge entscheidet der L7-Vergleich (Abschnitt 9). Ersetzt v1 (Chunks aus der GROBID-TEI, 20.–24.10.2026; Gründe in Abschnitt 1). Bedienung: `L7_Pilot_Anleitung_DE.md`, Abschnitt „GROBID-Zitationsschicht“; Review-Felder: `Human_Action_Manual_v4.md`, Abschnitt U.

## 1 Zweck und Grenzen

**Problem (M5, Definitionsgenealogie).** Auf main bleibt ein Zitatverweis wie „[12]“ oder „Smith et al. (2019)“ Text. Das Literaturverzeichnis steht nicht in den Evidence Atoms, und das Modell nennt die Quelle einer zitierten Definition nur so, wie sie im Satz steht. Im ersten L7-Lauf (24 Papers) trugen 8 von 24 Definitionskandidaten einen Verweis (sechsmal eine Nummer, zweimal nur „Gartner“), Autor/Jahr oder DOI der Quelle lieferte das Modell nie. PR #24 verhindert nur, dass gleiche Nummern verschiedener Papers zu einer Familie werden. Eine Genealogie über Papers hinweg ginge so nur von Hand.

**Lösung.** GROBID 0.9.1 erzeugt aus jedem PDF eine TEI mit dem zerlegten Literaturverzeichnis und Zitatverweisen, die auf dessen Einträge zeigen. Die Zitationsschicht legt diese Verweise auf den Text der klassischen Chunks (Abschnitt 5.2). Damit tragen die Evidence Atoms ihre Zitate, und RQ1 bestimmt die Herkunft zitierter Definitionen deterministisch (Abschnitt 5.4). Im Vortest auf den 24 echten L7-PDFs las GROBID alle 24 Literaturverzeichnisse (1.390 Einträge) und verknüpfte 1.975 von 2.037 Zitatverweisen (97 %).

**Was sich gegenüber main nicht ändert:** Textlayer, Textlayer-Prüfung, OCR, Chunks, Evidence Atoms, Prompts, Modelle, Schemas, Codebook, Validatoren und Review-Gates. Die Modelle bekommen dieselben Pakete wie auf main; die Zitatdaten gehen nicht in die Prompts. Schritt 00b (Abstracts aus den APIs) ist derselbe wie auf main. Zusätzlich ergänzt Schritt 00d Abstracts, die nach 00b noch fehlen oder abgeschnitten sind, aus dem Paper selbst (Abschnitt 5.1). Das Projekt bleibt ein Literaturreview; GROBID ist ein Werkzeug der Volltextaufbereitung wie der PDF-Extraktor.

**Warum nicht mehr die GROBID-Chunks von v1.**
- Im Vortest deckten die GROBID-Chunks bei 4 Papers weniger Seiten ab als der klassische Extraktor, der im ersten L7-Lauf alle 24 Papers getragen hat.
- GROBIDs Abschnittserkennung erreicht im eigenen PMC-Benchmark für Abschnittstitel F1 0,70–0,75; die RQ-Auswertung nutzt Abschnittsnamen nicht.
- In v1 hingen die Zitatdaten an den GROBID-Chunks. Fiel ein Paper auf den klassischen Extraktor zurück, fehlten sie. Im Vortest traf das 12 von 24 Papers, obwohl ihre Literaturverzeichnisse vollständig gelesen waren.

v2 behält den erprobten Extraktor für den Text und nutzt GROBID nur dort, wo es besser ist: Literaturverzeichnis, Zitatverknüpfung, Dokumentkopf. Die Regel „nur ein Extraktor“ bleibt eingehalten.

**Was GROBID nicht kann:** keine OCR (GROBID liest denselben Textlayer; Papers, deren Textlayer OCR braucht, bekommen keine Zitationsschicht); keine externen Abfragen (Konsolidierung ist ausgeschaltet, das Literaturverzeichnis enthält nur, was im PDF steht).

## 2 Version und feste Parameter

| | |
|---|---|
| GROBID | 0.9.1, CRF-Modelle (Wapiti) |
| lokal | Docker-Image `grobid/grobid:0.9.1-crf` |
| ohne Docker | Google Colab baut Tag `0.9.1` von `github.com/grobidOrg/grobid` (JDK 21, `./gradlew assemble`, Standardkonfiguration = CRF wie das Image) |
| Dienst | `processFulltextDocument` |
| Parameter | `consolidateHeader=0`, `consolidateCitations=0`, `consolidateFunders=0`, `includeRawCitations=1`, `includeRawAffiliations=0`, `segmentSentences=1`, `teiCoordinates=s,p,head,ref,biblStruct,figure,note,formula` |
| Parameter-Hash | `8979329bfdb037fa` (der Selftest schlägt fehl, wenn sich die Parameter ändern; jede Änderung macht den TEI-Cache ungültig) |
| Versionsprüfung | Die Pipeline nimmt nur TEI und Dienste an, die 0.9.1 melden (`stale_version` sonst). |
| Code | `grobid_core.py` (`ctipedia_grobid_core_v1_1`, Zitationsschicht `ctipedia_grobid_citation_layer_v1_0`), `grobid_stage.py`, `phase1_enrich_abstracts_grobid.py`, `COLAB_RUN_GROBID.py`, `notebooks/CTIpedia_GROBID_Colab.ipynb` |

Die TEI des Vortests und von v1 bleiben gültig: Parameter und Cache-Schlüssel sind unverändert.

## 3 TEI-Cache

- Ort: `results/_grobid_cache/<SHA-256 des PDFs>/processFulltextDocument__8979329bfdb037fa.tei.xml` und `.meta.json` (Version, Status, Fehlercode, TEI-Prüfsumme, `processed_by`, Laufzeit).
- Schlüssel ist der Inhalt des PDFs: dieselbe Datei hat in jedem Lauf dieselbe TEI. Alle Läufe teilen den Cache; GROBID läuft je PDF einmal.
- Einträge werden nie überschrieben oder von Hand geändert. Ein Fehler von GROBID (z. B. `NO_BLOCKS` bei Bild-PDFs) wird gespeichert und nicht blind wiederholt (`--retry-errors` nur bewusst).
- Rückgaben aus Colab werden nur nach Prüfung übernommen: PDF-Hash gehört zum Auftrag, gleiche Parameter, Version 0.9.1, Prüfsumme stimmt, XML wohlgeformt.
- Cache, Colab-Übergaben und der Vortest-Ordner sind in `.gitignore` (Volltext, L8).

## 4 Ablauf im OneClick-Runner

Der Modus steht in `CTIPEDIA_GROBID_STAGE_MODE`: `auto` (Standard: lokales GROBID, sonst Docker-Start, sonst Colab), `service` (nur lokal), `colab` (immer Colab), `off` (main ohne GROBID). Der Lauf-Ordner bekommt die Endung `_grobid` bzw. `_grobid_off`, sodass dieselbe `L7_env.ps1` auf main und auf dem Branch verwendet werden kann.

| Schritt | Was passiert | Eingriff |
|---|---|---|
| 00 | Selftest `grobid_fulltext_selftest.py` (offline), Umgebungsprüfung meldet, woher GROBID kommt | keiner |
| 00b `00b_abstract_enrichment` | wie main (PR #25): leere Abstracts aus den APIs, Antworten im gemeinsamen Cache `results/_abstract_cache` | keiner |
| 00c `00c_grobid_tei_phase1` | TEI vor Phase 1: im 30er/L7-Runner für alle Kandidaten (`$GROBID_PREFETCH_ALL_CANDIDATES = $true`), im Full-Runner nur für Records, die nach 00b noch ohne brauchbares Abstract sind (der Rest in 07b) | ohne lokales GROBID: Colab-Übergabe (4.1) |
| 00d `00d_document_abstract_enrichment` | Abstract und Keywords aus dem Paper für Records, die nach 00b noch ohne brauchbares Abstract sind | keiner |
| 00e `00e_document_abstract_review` | Prüfpunkt vor Phase 1, nur lesen: `document_abstract_report.xlsx` | falsches Abstract: record_id in `document_abstract_reject_ids.txt`, speichern, `C` |
| 01–05 | Phase 1 wie bisher, mit dem ergänzten Input | wie bisher |
| 07b `07b_grobid_tei_phase2` | TEI für die Phase-2-Records; normalerweise schon aus 00c im Cache | keiner |
| 08 | klassische Chunks wie auf main, dazu die Zitationsschicht (`--citation-layer grobid`); Zeile „Zitationsschicht je Record …; Zitatverweise auf dem Chunktext: x von y“ | keiner |
| 08b | Volltext-Review wie auf main, dazu Spalten der Zitationsschicht | wie bisher; `doi_mismatch` prüfen |
| 08c | Rescue mit derselben Funktion | wie bisher |
| 09–10 | Colab-Semantik unverändert | wie bisher |
| 11 | Evidence Atoms von main, jedes mit seinen Zitaten | wie bisher |
| 17–24 | Phase 3; RQ1 bestimmt die Herkunft zitierter Definitionen deterministisch aus den Zitaten | RQ1-Review: Herkunftsspalten |
| 25 ff. | Phase 4; `rq1_definition_origins.xlsx` | Phase-4-Review |

Die Reject-Liste muss in 00e endgültig sein: Wird sie nach dem Phase-1-Batch geändert, verweigert der Batch-Orchestrator die alten Ergebnisteile (Schutz gegen gemischte Eingaben); dann den Lauf-Ordner löschen und neu starten.

### 4.1 Colab-Übergabe (ohne Docker)

Der Runner schreibt `results/<lauf>/_grobid_handoff/<schritt>/GROBID_UPLOAD.zip` (PDFs unter ihrem SHA-256, Auftrag, `grobid_core.py`, `COLAB_RUN_GROBID.py`) und hält an. In Colab `notebooks/CTIpedia_GROBID_Colab.ipynb` öffnen (CPU genügt), die ZIP hochladen, alle Zellen ausführen (Build 5–10 Minuten), `GROBID_RETURN.zip` herunterladen und unverändert nach `RETURN_FROM_COLAB` legen, im Fenster `R`. Die PDFs verlassen den Rechner nur für diese Colab-Sitzung; danach in Colab/Drive löschen. Für den Full Run (Tausende PDFs) ist Docker der vorgesehene Weg; Colab dort nur mit der ZIP auf Google Drive (`UPLOAD_ZIP_ON_DRIVE`, `WORK_DIR` auf Drive, damit ein Abbruch der Laufzeit nichts verliert).

## 5 Regeln

### 5.1 Abstract aus dem Dokument (00d)

- Schritt 00d liest die Ausgabe von 00b. Ein Record mit brauchbarem Abstract (`present`) bleibt unverändert, egal ob es aus dem Record stammt oder in 00b aus einer API kam. Bibliografische Abstracts bleiben die Primärquelle.
- `missing` oder Platzhalter („No abstract available“) → Abstract aus dem TEI-Kopf (PDF) bzw. aus der Verlags-XML.
- `truncated_or_short` (unter 200 Zeichen oder mit Auslassungszeichen am Anfang) → ersetzt nur, wenn das Dokument-Abstract mindestens 300 Zeichen hat, mindestens doppelt so lang ist und mindestens 50 % der Wörter des Kurztexts enthält. Das Original bleibt in `abstract_original`.
- Das Dokument muss zum Record gehören: DOI gleich, oder Titel gleich (Ähnlichkeit ≥ 0,85 oder ein Titel enthält den anderen). DOI-Konflikt oder unklarer Titel → keine Änderung.
- Das Dokument-Abstract muss wie ein Abstract aussehen: 200–4.000 Zeichen, Englischanteil ≥ 0,65 (dieselbe Schwelle wie das Phase-2-Extraktions-Gate), kein defekter Textlayer (dieselbe Prüfung wie Phase 2, `slr_core._text_sanity_metrics`), nicht der Titel, kein Copyright- oder Lizenztext.
- Keywords werden nur für Records ergänzt, deren Abstract hier ergänzt wurde, und nur wenn der Record keine hat.
- Felder: `abstract_source`, `abstract_original`, `keywords_source`, `abstract_enrichment_document` (Aktion, Grund, Zustand und Herkunft vorher, Identität, Längen, Version `ctipedia_document_abstract_enrichment_v1_0`, Hashes). Das Feld `abstract_enrichment` gehört zu 00b und wird unverändert durchgereicht. Reihenfolge und alle anderen Felder bleiben gleich; die Zahl der Records muss gleich bleiben (der Runner prüft das).

### 5.2 Zitationsschicht (08, 08c)

**Voraussetzungen.** Die Schicht entsteht nur, wenn
- das Dokument ein PDF ist (sonst `structured_xml_source`),
- der klassische Extraktor den Textlayer ohne OCR nutzen konnte (sonst `text_layer_requires_ocr`: GROBID liest den kaputten Layer und kann kein OCR),
- eine TEI 0.9.1 im Cache liegt (sonst `grobid_missing`, `grobid_error:<Code>`, `grobid_stale_version`, `grobid_corrupt`, `grobid_service_unavailable:…`),
- der TEI-Text keine Textfehler zeigt, die der klassische Text nicht hat (sonst `grobid_text_sanity_failed:<Flags>`).

Fehlt eine Voraussetzung, fehlt nur die Schicht; der Grund steht in `stats.citation_layer_status`, die Chunks sind dieselben.

**Literaturverzeichnis.** Alle `biblStruct` der TEI (Autoren, Jahr, Titel, Venue, DOI, Rohtext), abgeglichen mit dem Korpus (DOI oder nahezu gleicher Titel, `corpus_record_id`). Recordfeld `bibliography`.

**Übertragung der Verweise.** Jeder Verweis `<ref type="bibr">` mit Ziel im Literaturverzeichnis wird im Chunktext gesucht: sein Marker zusammen mit 24 Zeichen Text davor und danach (innerhalb seines Abschnitts, über Satzgrenzen). Verglichen wird gefalteter Text (nur a–z und 0–9), damit Zeilenumbrüche, Silbentrennung, Ligaturen, Leerzeichen und Satzzeichen keine Rolle spielen. Reihenfolge:
1. `context`: Marker mit Text auf beiden Seiten (mindestens 20 Zeichen insgesamt);
2. `left_context` oder `right_context`: eine Seite mit mindestens 16 Zeichen, wenn die andere durch einen Seiten- oder Spaltenumbruch, eine Kopfzeile oder ein Fußnotenzeichen gestört ist.

Kommt ein Schlüssel in einem Chunk zweimal vor, wird er dort nicht verwendet. Beanspruchen zwei Verweise mit verschiedenem Ziel dieselbe Stelle, entfallen beide. Ein Verweis im Überlappungssatz zweier Chunks steht in beiden.

**Nummerierte Zitate.** Sind mindestens 80 % der Marker Nummern, entsteht aus GROBIDs eigenen Verknüpfungen eine Zuordnung Nummer → Eintrag (nur Nummern mit genau einem Ziel, nur Einträge mit genau einer Nummer). Damit werden ergänzt:
- Nummern in eckigen Klammern, die die TEI an dieser Stelle nicht trägt (`reference_number`), aber nur wenn alle Nummern der Klammer zugeordnet sind, also nicht `[0, 1]`;
- die Mitglieder eines Bereichs wie [10–14] (11, 12, 13), die GROBID verknüpft, die aber nicht im Text stehen; sie liegen auf dem Bereich (`reference_number_range`).

Jeder Eintrag bekommt seine `reference_number`. Bei Autor-Jahr-Zitaten gibt es keine Nummern.

**Ergebnis.**
- Chunkfeld `citation_callouts`: Position im Chunktext, `text` (= der Chunktext an dieser Stelle), `targets`, `tei_text`, `match`. Chunks ohne Verweis bekommen das Feld nicht.
- Recordfelder `bibliography` und `grobid` (Provenienz, Identität, Kennzahlen der Schicht).
- `stats`: `citation_layer_status`, `grobid_identity_status`, `grobid_bibliography_entries`, `grobid_bibliography_in_corpus`, `grobid_tei_callouts` (verknüpfte Verweise der TEI), `grobid_callouts_on_chunks` und `_share` (davon auf dem Chunktext, auch über die Nummer), `grobid_callouts_by_method`, `grobid_reference_numbers`, `grobid_cited_references`, `grobid_text_ratio` (nur Information).
- `phase2_citation_layer_summary.json` mit den Summen.

**Identität.** Weicht die DOI im TEI-Kopf von der des Records ab (`doi_mismatch`), wird `coverage_status` `REVIEW_REQUIRED`: falsches PDF? → `REMAP_PDF` in 08b. Die Schicht bleibt.

**Rescue (08c).** Dieselbe Funktion. Bei `OCR_RETRY` erzeugt ein laufender GROBID-Dienst die TEI des neuen PDFs; ohne Dienst bleibt der Record ohne Schicht (`grobid_missing`). Bei `PROCESS_SELECTED_PAGES` kommen nur die Verweise auf diesen Seiten auf den Text.

**Geprüft an echter GROBID-Ausgabe** (TEI von GROBID 0.6.1 aus den Testdaten von `grobid_client_python` mit ihrem PDF, 9 Seiten, 55 klassische Chunks): alle 57 verknüpften Verweise liegen auf dem Chunktext (37 `context`, 4 `left_context`, 6 `right_context`, 10 über die Referenznummer: Mitglieder von Bereichen wie [10–14] und eine geschriebene Nummer, deren Kontext ein Fußnotenzeichen unterbricht); alle 49 Einträge sind zitiert; 14 ms je Paper.

### 5.3 Evidence Atoms mit Zitaten (11)

Der Atom-Builder ist derselbe wie in main, die Atome sind dieselben. Danach erhält jedes Atom die Verweise, die vollständig in seinem Text liegen, mit Marker, Position, `match`, Referenznummer und Eintrag des Literaturverzeichnisses (Autor/Jahr, Titel, DOI) und, falls die Quelle selbst im Korpus ist, ihrer record_id (`citations`). Der Validator prüft, dass jede Position im Atomtext liegt.

### 5.4 RQ1-Herkunft und Definitionsfamilien

Nach dem Import (ohne zusätzlichen API-Aufruf, die Modellausgabe bleibt unverändert):

- Steht im Satz der Definition genau ein Zitat → diese Quelle (`single_citation_in_definition_sentence`). Mehrere → die, die das Modell in `cited_source`/`origin_*` nennt: über Nachname und Jahr, über die Nummer im Marker oder über die Referenznummer des Eintrags („[12]“ benennt Eintrag 12 auch innerhalb von „[10–14]“). Keins im Satz → ein Zitat im Atom, das das Modell nennt. Sonst `ambiguous` oder `unresolved` mit Kandidaten.
- `origin_author_year` und eine fehlende `origin_doi` werden aus dem Literaturverzeichnis gesetzt; eine abweichende DOI des Modells bleibt und wird markiert. Die ursprünglichen Modellwerte stehen in `origin_model_values`.
- Die Provenienz-Entscheidung des Modells wird nie überschrieben. Widersprüche (Modell: eigene Definition, der Satz zitiert aber eine Quelle) werden als `origin_review_flags` zur Prüfung markiert.
- Familien-Schlüssel in dieser Reihenfolge: DOI, Korpus-record_id, aufgelöster Literatureintrag (Nachname, Jahr, Titel), BibTeX-Schlüssel, Autor/Jahr. Eine bloße Referenznummer wie „[12]“ gilt nur innerhalb ihres Papers (`record_local_citation_marker`); sonst wie bisher der normalisierte Zitattext als Kandidat, der adjudiziert werden muss. Eigene Definitionen des Papers: DOI bzw. record_id des Papers. Diese Regel und „eine DOI = eine Familie“ kommen aus main (PR #24); der Branch ergänzt nur die Schlüssel aus der Herkunftsauflösung.
- `origin_resolution_status = no_citation_data`: die Belegatome enthalten keine Zitatverweise (Paper ohne Zitationsschicht oder Definition ohne Verweis); alle Modellfelder bleiben wie bisher.
- Phase 4 schreibt `rq1_definition_origins.xlsx`; die Familien-Tabelle zeigt Titel, DOI und Korpus-record_id der Quellen.

## 6 Vergleichbarkeit mit main

- `CTIPEDIA_GROBID_STAGE_MODE=off` ist main ohne GROBID.
- Mit GROBID sind Chunk-Texte, Atome und die Anfragen für Phase 2 und 3 dieselben wie auf main. Unterschiede sind nur zusätzliche Felder (`bibliography`, `grobid`, `citation_callouts`, Atom-`citations`, Herkunftsfelder, Kennzahlen in `stats`), die Phase-1-Eingabe der Records mit Abstract aus dem Dokument (00d) und `REVIEW_REQUIRED` in 08b bei `doi_mismatch`.
- Der L7-Vergleich zeigt das direkt (`compare_l7_architectures.py`): Chunk- und Atom-Texte je Record, Anfragen je Stufe (gleich, verschieden, nur in einem Lauf). Bei gleicher Anfrage sind Unterschiede in den Antworten Modellvarianz (Test-Retest).
- Offline-Generalprobe (Mock-Dienste, gleiche 24 IDs, gemeinsamer Abstract-Cache): siehe Abschnitt 7.
- Damit beide Läufe denselben Phase-1-Input bekommen, brauchen sie dieselben API-Antworten in 00b: dieselben Keys auf beiden Rechnern und am besten eine Kopie von `results/_abstract_cache` des ersten Laufs, bevor der zweite Schritt 00b erreicht.

## 7 Geprüft, nicht geprüft, offene Punkte

- **Geprüft:** alle Selftests, darunter 26 Offline-Tests der GROBID-Schicht (`grobid_fulltext_selftest.py`): Chunks mit und ohne Schicht gleich, Gründe für eine fehlende Schicht, Übertragung der Verweise (Silbentrennung, Ligatur, Seitenumbruch mit Kopfzeile, Überlappung, Nummern, Bereiche, Intervall, Autor-Jahr, Mehrdeutigkeit, Konflikt), Atome mit und ohne Schicht gleich, RQ1-Herkunft auch über die Referenznummer, Vortest, Runner. Die Übertragung an echter GROBID-Ausgabe (Abschnitt 5.2). Generalprobe des ganzen Runners (Ergebnis im PR und in `pipeline/TEST_REPORT_CURRENT.json`).
- **Nicht geprüft:** ein echter GROBID-0.9.1-Lauf auf den L7-PDFs mit der neuen Schicht (in der Entwicklungsumgebung weder Docker noch Maven erreichbar). Deshalb vor dem bezahlten Lauf der kostenlose Vortest `grobid_l7_pretest.py`; er misst je Paper, wie viele Verweise auf den Chunktext kommen.
- **Risiken der Übertragung:** andere Lesereihenfolge bei mehrspaltigen Layouts (an Spaltengrenzen hilft die einseitige Suche), hochgestellte Nummern ohne Klammern (keine Nummernergänzung), Sätze, die GROBID verwirft (bei Nummern-Stil über die Nummer ergänzt). Die Herkunft jeder Definition des L7-Piloten wird einmal von Hand am PDF geprüft (Human Action Manual U6).
- GROBID liest Titel manchmal falsch (z. B. Zeitschriftenname als Titel). Die DOI-Prüfung fängt das ab; Records ohne DOI mit falsch gelesenem Titel bekommen kein Dokument-Abstract (`kept_bibliographic`).
- PDFs über 80 Seiten gehen nicht an GROBID (manueller Langdokument-Pfad wie bisher).

## 8 Provenienz und L8

Je Record: `pdf_sha256`, `tei_sha256`, `params_hash`, `grobid_version`, `grobid_core_version`, `citation_layer_version`, `processed_by` (`service:<URL>` oder `colab:grobid-0.9.1-source-build`), Status der Schicht. TEI-Cache, Übergaben und Vortest-Ordner gehen nicht nach Git. Der Vergleichsbericht und der Vortest-Bericht enthalten keine Volltexte.

## 9 L7-Vergleich und Merge-Entscheidung

Reihenfolge: (1) L7 auf main, (2) Vortest auf dem Branch, (3) L7 auf dem Branch, (4) `compare_l7_architectures.py`; (1) und (2)/(3) können auf zwei Rechnern parallel laufen (L7-Anleitung, „Zwei Rechner“).

Vorschlag für die Entscheidung (die Entscheidung trifft der Autor):
- Chunk- und Atom-Texte in beiden Läufen gleich, kein Record verloren;
- Anfragen für Phase 2 und 3 gleich, wo beide Läufe denselben Record dorthin schicken;
- Zitationsschicht `ok` für jedes PDF mit TEI und ohne OCR-Bedarf;
- mindestens 80 % der verknüpften Verweise auf dem Chunktext (über alle Papers);
- Handprüfung aller Herkünfte in `rq1_definition_origins.xlsx` am PDF: Anteil richtig aufgelöster Herkünfte als Validierung für M5 (im Paper berichtet), falsche Auflösungen mit Ursache.

Nach einem Merge gilt v4.1 mit Zitationsschicht; L2 und der Freeze laufen dann auf dieser Fassung.
