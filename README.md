# AI Employee for ERPNext – Backend (aufgeräumte Version)

FastAPI-Backend mit LangGraph-Agent und Governance-Gate für den Fall
„Bäcker Peter“ (Purchase-to-Pay). Das bestehende ERPNext-Frontend
(Chat-Seite) funktioniert unverändert: gleiche Endpunkte, gleiche
Antwortformate.

## Starten

```powershell
# im Projektordner, mit aktivierter .venv
python -m pip install -r requirements.txt
uvicorn main:app --reload --port 8000
```

Die `.env` (ERPNext, Supabase, DeepSeek) liegt im Projektordner und
wird nicht eingecheckt.

## Tests

```powershell
python -m pytest              # ca. 460 Tests, ohne ERPNext, Supabase und DeepSeek
```

Live-Tests gegen die echten Systeme liegen in `Tests/manual/` und werden
von Hand gestartet (z. B. `python -m Tests.manual.live_llm_connection`).

## Ordnerstruktur

| Ordner | Inhalt |
|---|---|
| `api/` | FastAPI-Routen (Prozesse, Chat, Aktivität) |
| `services/` | ChatService, AgentService (startet/setzt den Graph fort), ProcessService, ActivityService, review_answer |
| `Agent/` | Graph, State, Playbook-Logik, Warte-Logik, Prompts |
| `Agent/nodes/` | ein Node pro Datei |
| `Agent/tools/` | ERPNext-Tools und Tool-Registry |
| `Governance/` | Konfidenz, Risiko, harte Regeln, Policy, Decision Log, Kalibrierung |
| `playbooks/` | Prozess-Playbooks (YAML), z. B. Purchase-to-Pay |
| `Mail/` | Rechnungen per E-Mail: Postfach-Abruf, PDF-Parser, Zuordnung zum Prozess |
| `config/` | .env, DB- und LLM-Verbindung |
| `sql/` | Migrationen für `public.decision_log` |
| `Tests/` | Offline-Tests; `Tests/manual/` Live- und Handtests |

## Ablauf eines Chats

```
planner -> plan_validator -> condition_evaluator -> event_wait -> action_preparer
        -> governance_gate -> executor -> evaluator -> (nächster Schritt | replanner)
        -> finalizer -> responder
```

Pausen (Checkpointer, `thread_id = process_id`):

- **human_review**: Freigabe oder fehlende Angabe (Governance)
- **event_wait**: Warten auf Wareneingang bzw. Rechnung (Prozess)

Die nächste Chatnachricht setzt den pausierten Lauf fort.

## Wartepunkte

Nach der Bestellung wartet der Agent auf die Ware, nach dem Wareneingang
auf die Rechnung. Im Chat erscheint z. B.:

```
Ich habe die Materialanforderung MAT-MR-2026-00131 und die Bestellung
PUR-ORD-2026-00117 angelegt. Sag mir Bescheid, wenn die Ware eingetroffen ist.
```

Dazu zeigt die Chatseite die Buttons „Ware ist da“ / „Abbrechen“
(`frontend/quick_replies.js`). Getippte Antworten funktionieren genauso:

| Antwort im Chat | Wirkung |
|---|---|
| „hab ich erhalten“, „ist angekommen“, „received“, „ja“ | weiter mit dem Wareneingang bzw. der Rechnung |
| „erhalten, nur 18 kg“ / „Rechnung da, Nr. KF-INV-4300“ | weiter; der Text geht als `employee_notes` an den Action Preparer |
| „noch nicht“, „nein“ | wartet weiter |
| „abbrechen“, „stop“ | Lauf endet, nichts weiter gebucht; später im selben Chat fortsetzbar |

Gewartet wird nur, wenn im selben Lauf schon etwas gebucht wurde. Texte
und Buttons stehen im Playbook (`waits_for`).

## Rechnung per E-Mail

Beim Wartepunkt vor der Rechnung zeigt die Chatseite „Ich warte auf die
Rechnung. Sobald sie im E-Mail-Postfach eingeht, mache ich automatisch
weiter.“ plus „Manuell freigeben“ / „Abbrechen“.

Ablauf: Postfach-Abruf (alle 30 s) → Absender erlaubt? → PDF lesen
(`Mail/RECHNUNGSFORMAT.md`) → Bestellnummer → Prozess
(`public.process_documents`) → wartet der Prozess? ja: weiter mit der
Rechnung, sonst parken (der Wartepunkt nimmt sie später). Rechnungsnummer
und -datum gehen in die Eingangsrechnung; der Dreifach-Abgleich
(Rechnung ↔ Bestellung/Wareneingang, `config.yaml` `invoice_match`) ist
eine harte Regel und eskaliert auch auf L3.

Einrichtung:

1. `sql/004_email_invoices.sql` im Supabase SQL-Editor ausführen.
2. Gmail: 2-Faktor-Anmeldung an, App-Passwort erzeugen, IMAP an.
3. `.env`:
   ```
   GMAIL_ADDRESS=...@gmail.com
   GMAIL_APP_PASSWORD=xxxx xxxx xxxx xxxx
   INVOICE_ALLOWED_SENDERS=deine.private@adresse.de
   INVOICE_POLL_SECONDS=30
   ```
4. Testrechnung: `python -m Mail.make_test_invoice PUR-ORD-2026-00117`
   (Option `--price-factor 1.2` für eine falsche Rechnung) und das PDF
   von der erlaubten Adresse an das Gmail-Postfach schicken.

API: `GET /mail/status`, `POST /mail/poll` (sofort abrufen),
`GET /mail/invoices` (Protokoll).

## Konfidenz: ein Modell oder mehrere (umschaltbar)

In `Governance/config.yaml`:

```yaml
sampling:
  mode: single            # single = alle Samples von single_model (Self-Consistency)
  single_model: deepseek  # ensemble = Samples reihum von den Modellen in ensemble
  ensemble: [deepseek, openai, anthropic]
models:                   # Modellkatalog (Provider, Modellname, API-Schlüssel aus .env)
```

Bei `ensemble` und n=5: DeepSeek, OpenAI, Anthropic, DeepSeek, OpenAI;
Nachsampeln setzt die Reihenfolge fort. Fingerprint, Konfidenz, Gate und
Schwellen bleiben gleich. Fehlt ein API-Schlüssel, zählen nur die Samples
dieses Modells als ungültig.

Einrichtung für `ensemble`: `sql/005_decision_log_sampling.sql` ausführen,
`OPENAI_API_KEY` / `ANTHROPIC_API_KEY` in die `.env`, Modellnamen im
Katalog prüfen. Das Decision Log speichert `sampling_mode` und pro Modell,
wie viele Samples es hatte und wie viele davon für die gewählte Aktion
gestimmt haben (`sample_models`).

Vergleich: `python -m Governance.report --mode single` bzw. `--mode ensemble`
(ebenso `Governance.plot` und `Governance.label_tool`).

## Chat-Texte

- Sprache: `CHAT_LANGUAGE` in der `.env` (`de` Standard, `en`).
- Fortschritt: steht nur in der Statuszeile, aus dem `speech`-Satz, den
  der Planner pro Schritt schreibt („Ich lege die Bestellung an (6/9)“).
  Mit `CHAT_PROGRESS=on` kommt zusätzlich nach jedem Schritt eine
  Chatnachricht.
- Die Abschlussantwort (Responder) ist kurz und natürlich, auch zum
  Vorlesen geeignet.

## Wichtigste Änderungen gegenüber der alten Version

- **Autonomie nur im Governance Gate**: Plan, Playbook und Auswahlregeln
  sind auf L1, L2 und L3 identisch. Die Stufe entscheidet nur, ob eine
  vorbereitete Aktion ohne Freigabe läuft (saubere Variable für RQ1).
- **Playbook-Auswahl robust**: einmal pro Lauf (`playbook_id` im State,
  geloggt als `run_started`), zusätzliche Trigger („beschaff“, „erhalten“
  …) und ein Default-Playbook. Behebt „Beschaffe 20 kg Mehl“ auf L3, wo
  nach dem Lager gefragt wurde.
- **process_id im State**: Decision Log bekommt die Prozess-ID.
- **Prozessgedächtnis**: `documents` (vom Evaluator verifizierte Belege)
  und `facts` bleiben über Läufe im selben Chat erhalten und stehen in
  den Prompts („DOCUMENTS OF THIS PROCESS“).
- **Prompts konsolidiert**: gemeinsame Regeln in `Agent/prompts.py`,
  P2P-Spezifisches (erp_buying_options, erp_next_number) ins Playbook.
- **Finalizer ändert `process_list.status` nicht mehr** (ein Chat läuft
  über mehrere Läufe; ACTIVE/INACTIVE steuert das Frontend).
- **Aufgeräumt**: alter auskommentierter Graph und Evaluator,
  `Process/process_manager.py`, `Agent/tools/tool_registry.py` (in
  `register_tools.py` aufgegangen), `Governance/governance.py`, leere
  Testdatei; manuelle Tests nach `Tests/manual/`.
- **DB und LLM verbinden sich erst bei Bedarf**: Import und Tests laufen
  ohne Supabase/DeepSeek.
