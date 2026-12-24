---
paths:
  - "werkbank/**"
  - "config/agents.yaml"
---

# KI-Werkbank

## Feature: KI-Werkbank (autonomes Agenten-Modul)

Spezifikation (v2, maßgeblich): `docs/werkbank-architecture.md`
Bauplan + Umsetzungsstand: `docs/werkbank-tasks.md`
Bestandsaufnahme, Tool-Inventar, Tool→Archetyp-Zuordnung: `docs/werkbank-v2-findings.md`

`/werkbank` ist `werkbank/v2/ui/page.py`, ein Lauf geht durch
`werkbank/v2/pipeline.py`, die Chat-Übergabe startet einen v2-Lauf. v1
(Orchestrator, Splitter, Kompaktierung, Task-Tabellen) ist gelöscht (0.20.0).
Außerhalb von `v2/` liegen nur noch geteilte Teile: `repository.py` (Archetypen),
`models.py`, `archetypes.py`, `settings_store.py`, `export.py` (`upload_pdf` für
den Chat), `llm_lane.py`, `ui/archetype_dialog.py`.

### v2 — nicht verhandelbar

Leitsatz: **Ehrlichkeit entsteht nicht durch Prompt-Anweisungen, sondern dadurch,
dass das Schema einen Platz für „weiß ich nicht" hat und deterministischer Code
prüft, was das LLM behauptet.** Alles Folgende ist eine Konsequenz daraus.

- **Der `Fact` ist das zitierfähige Substrat**, Prosa ist abgeleitet. `narrative`
  darf ausschließlich Fact-IDs referenzieren, sonst schreibt der Writer Prosa aus
  Prosa aus Prosa.
- **`gaps` ist ein First-Class-Feld.** Gibt es keinen gebahnten Weg für „nicht
  gefunden", nimmt das Modell den Weg zu „ja".
- **Diese Felder setzt nie das LLM:** `Source.trust`, `Source.hits`,
  `Fact.confidence`, `SelfCheck`. Sie kommen aus dem Tool-Log;
  `models.strip_llm_controlled()` entfernt sie beim Parsen, statt im Prompt
  darum zu bitten.
- **D1–D9 laufen vor dem LLM-Critic und sind nicht überstimmbar**
  (`werkbank/v2/checks.py`). Was die Checks verworfen haben, sieht der Critic
  nicht mehr.
- **Quote-Grounding braucht den Rohtext.** `execute_tool()` liefert nur die für
  das Modell formatierte Zeichenkette — v2 ruft Tools über eine eigene Schicht,
  die `raw_text` pro Call ablegt (`wb2_tool_calls`). Ohne die ist D2 tot.
- **Ein Ähnlichkeitsmaß allein reicht für Zitate nicht.** Ein getauschtes Wort
  oder eine getauschte Zahl lässt zwei Sätze zu >90 % übereinstimmen und dreht
  die Aussage um — deshalb zusätzlich `unsupported_tokens()`: Zahlen exakt,
  lange Wörter nahezu vollständig.
- **Ein Toolaufruf, der nicht lief, ist kein Beleg für Abwesenheit.** Jeder
  Aufruf wird als `ok` / `empty` / `failed` klassifiziert
  (`werkbank/v2/tools.classify`). `empty` heißt „gesucht, nichts da" — das *ist*
  Evidenz. `failed` heißt „nie gelaufen" (keine Zugangsdaten, blockierte
  Suchmaschine, Paywall-Stub, Exception) und trägt deshalb **kein** `hits`,
  **kein** Tool-Trust und **nichts Zitierfähiges**; Lücken dahinter werden zu
  `source_unavailable`. Die Klassifikation rät an Prosa, die in einem anderen
  Modul steht — deshalb ist jede reale Rückgabezeichenkette in
  `tests/test_werkbank_v2_tool_outcomes.py` festgenagelt. Wer eine Tool-Meldung
  umformuliert, bricht dort einen Test statt still „keine E-Mails vorhanden" zu
  berichten.
- **`hits` gibt es nur für Suchen** (`tools.SEARCH_TOOLS`), und zwar aus der
  Paginierungs-Gesamtzahl, nicht aus der Seitengröße. D3 akzeptiert
  Query+Hits als Beleg — eine aus dem Navigationsmenü einer Webseite gezählte
  Trefferzahl macht eine unbelegte Aussage prüfbar.
- **Trust hängt am Tool, nicht am Agenten und nicht am Speicher.** Eine
  Sidecar-Zusammenfassung (`get_document_details`) ist `derived`, nicht
  `authoritative` — sie ist die Paraphrase eines Modells, nicht der Wortlaut des
  Dokuments.
- **Kein Agent schreibt.** `create_note`, `remember_fact`, `create_deadline`,
  `update_brain_fact`, `delete_brain_fact` sind aus allen Archetypen
  ausgeschlossen; ein Rechercheauftrag verändert die Daten des Nutzers nicht.
- **Archetypen bleiben nutzerdefinierbar**, aber die v2-Defaults sind
  versioniert und jederzeit wiederherstellbar.
- **`config/agents.yaml` ist die einzige Quelle der Default-Archetypen.**
  `werkbank/archetypes.py` seedet daraus; die vier v1-Archetypen (`retriever`,
  `researcher`, `secretary`, `writer`) sind entfernt, unveränderte Zeilen werden
  beim ersten Seed gelöscht. Zwei Default-Sätze in derselben Tabelle hieß: der
  Planner sah neun Agenten, vier davon ohne Prompt-Datei und damit ohne
  Belegregeln. Eine vom Nutzer *überschriebene* v1-Zeile bleibt — als sein
  eigener Archetyp.
- **Ein editierter Shipped-Agent verliert sein `requires` nicht.** Der
  Capability-Filter ist das, was den Planner davon abhält, `comms_researcher`
  ohne Mail-Konto zu vergeben; eine Prompt-Änderung darf ihn nicht abschalten.
  Übernommen werden nur Tools, Beschreibung und Prompt (`prompt_text` schlägt
  `prompt_file`).
- **Rollen-Prompts sind editierbar, Checks nicht.** `werkbank/v2/prompts.py`
  legt einen Nutzer-Override über den ausgelieferten Prompt; ein Override ändert,
  was eine Rolle *gefragt* wird. Was *geprüft* wird, liegt in `checks.py` und ist
  von dort nicht erreichbar — deshalb ist das Freigeben der Prompts überhaupt
  vertretbar. `checks.py` importiert weder `settings_store` noch `prompts`, und
  ein Test hält das fest.
- **Fortschritt kommt aus dem Store, nicht aus einem Callback.** Ein Lauf
  überlebt den Tab, der ihn gestartet hat; ein `progress`-Callback erreicht nur
  diese eine Sitzung. Die Seite pollt.
- **Nach einem Neustart ist ein Lauf fortsetzbar, nie automatisch fortgesetzt.**
  Jeder Subtask kostet Modellaufrufe, also entscheidet der Nutzer, nicht der
  Prozessstart (`store.reset_stale_runs()`).

### Prinzipien aus v1 (gelten in v2 weiter)

- **Der Orchestrator ist deterministischer Python-Code, kein LLM.** Steuerung
  (Reihenfolge, Status, Retries, Fehler) ist Python; kognitive Arbeit nur innerhalb
  der Rollen. Das LLM dirigiert sich nie selbst.
- **Scoped Prompts + Tool-Subsets pro Rolle.** Kein Agent bekommt alle Tools —
  Tool-Überladung degradiert lokale Modelle.
- **Isolierte Kontexte + Kompaktierung.** Nachgelagerte Sub-Tasks sehen nur die
  kompaktierten Summaries der Abhängigkeiten, nie rohe Tool-Outputs.
- **Review-vor-Persist.** Niemals Web-/abgeleitete Inhalte automatisch in den
  `documents`-Index — das würde die Verlässlichkeit des Dokumenten-Gehirns
  untergraben. In v2 gehen Berichte gar nicht mehr nach Paperless (kein
  „Save to Paperless"), sondern als Notiz in den Vault (`vault/research.py`,
  siehe *Research notes*).
- **User-Scoping auf JEDER Repository-Query.** `user_id` liegt auf jeder Tabelle
  (`agent_archetypes`, `wb2_*`, auch denormalisiert als Defense-in-Depth).

### Architektur-Entscheidungen mit Begründung

- **Persistenz = SQLite (WAL), nicht Chroma.** Kanban-State ist strukturierte
  relationale Daten ohne Ähnlichkeitsbezug. Chroma bleibt für Vektoren.
- **Nebenläufigkeit = per-Backend-Lanes.** Lokale Ollama-Instanz = `Semaphore(1)`;
  Claude-API = `Semaphore(N)`. Limitierende Ressource ist die GPU, nicht "ein Task
  global".
- **Sub-Tasks = DAG via `depends_on`.** Subsumiert die lineare Kette. Ready-Set-Walk:
  ausführbar, wenn alle Abhängigkeiten `DONE`.
- **System-Rollen (Briefer/Planner/Critics/Writer) vs. Worker-Archetypen.**
  Erstere: Prompts in Settings überschreibbar (`werkbank/v2/prompts.py`). Letztere:
  Nutzer-CRUD in SQLite, Defaults aus `config/agents.yaml`.
- **Failed-Policy = weitermachen.** Gescheiterter Sub-Task → Platzhalter, Synthesizer
  vermerkt die Lücke. Kein Gesamt-Abbruch.
- **Stop/Resume durch Persistenz.** Jedes Sub-Task-Ergebnis wird sofort gespeichert;
  Stop pausiert nach aktuellem Sub-Task, Resume macht beim ersten nicht-`DONE` weiter.

### Projektspezifische Fakten (gelten ggf. projektweit)

- Embedding-Modell: vom Admin gewählt (`services/embedding_registry.py`),
  Start mit `intfloat/multilingual-e5-large-instruct`. Die Anfrage bekommt die
  Instruktion des Modells (`query_prompt`), gespeicherter Text nie — sonst
  sinkt die Retrieval-Qualität und Distanzen werden untrennscharf.
- Lokale Inferenz über Ollama; per-User Claude-API-Key liegt verschlüsselt pro User
  (vorhandene Datei), nie Klartext in SQLite.
- Bestehende Komponenten anbinden, nicht neu bauen: LLM-Client, Tool-Registry,
  Chroma-Zugriff, Paperless-Client, Embedding-Service, Settings, Auth/User-Kontext.
