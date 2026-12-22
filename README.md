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
| `Mail/` | Postfach-Abruf; Rechnungen (PDF-Parser, Zuordnung) und Mail-Router für alle anderen Lieferanten-Mails |
| `autonomy/` | Wiedervorlagen (Agenda) |
| `config/` | .env, DB- und LLM-Verbindung |
| `sql/` | Migrationen (Decision Log, Rechnungen, Mails/Agenda/Notizen) |
| `Tests/` | Offline-Tests; `Tests/manual/` Live- und Handtests |

## Ablauf eines Chats

```
investigator -> planner -> plan_validator -> condition_evaluator -> event_wait -> action_preparer
        -> governance_gate -> executor -> evaluator -> (nächster Schritt | replanner)
        -> finalizer -> responder
```

Pausen (Checkpointer, `thread_id = process_id`):

- **human_review**: Freigabe oder fehlende Angabe (Governance)
- **event_wait**: Warten auf Wareneingang bzw. Rechnung (Prozess)

Die nächste Chatnachricht setzt den pausierten Lauf fort.

## Lage prüfen, Werkzeuge, Mail-Router

**Investigator** (`Agent/nodes/investigator_node.py`): Vor jedem Plan prüft der Agent
die Lage mit reinen Lese-Werkzeugen (ERPNext, Mails, Notizen, Wiedervorlagen), in
einer Schleife mit max. `INVESTIGATOR_MAX_STEPS` Abfragen. Ergebnis ist das
Lagebild `situation`, das Planner und Replanner sehen. Ausschalten: `INVESTIGATOR=off`.

**Abweichung vom Playbook**: Der Plan sagt `playbook_fit` (standard | deviation | none),
eigene Schritte haben `off_playbook: true`. Solche Schritte brauchen eine Freigabe
(harte Regel `off_playbook`, abschaltbar mit `rules.escalate_off_playbook` in
`Governance/config.yaml`). Beides steht im Decision Log (`sql/007`).

**Neue Werkzeuge** (`Agent/tools/`):

| Werkzeug | Was | Risiko |
|---|---|---|
| `mail_search`, `mail_read` | Mails suchen und lesen | read |
| `mail_draft` | Mail-Entwurf an Lieferanten (erscheint komplett im Chat und im Dashboard) | intern |
| `mail_send` | Entwurf per SMTP senden – **immer mit Freigabe** (Regel `outgoing_mail`), nur an `MAIL_ALLOWED_RECIPIENTS` | submit |
| `followup_create`, `followup_cancel`, `followup_list` | Wiedervorlagen | intern / read |
| `note_write`, `note_read` | Notizen (Gedächtnis über Prozesse hinweg) | intern / read |
| `erp_update_order` | Menge/Preis einer Bestellposition ändern (auch gebuchte Bestellung) | submit |

„Intern“ = ändert nur Daten des Agenten, nie ERPNext; läuft ohne Governance Gate.

**Mail-Router** (`Mail/router.py`): Jede Mail ohne Rechnungs-PDF geht an ihren Prozess
(Belegnummer im Text, Antwort auf frühere Mail, gleiches Gespräch) oder startet einen
neuen Prozess „E-Mail: <Betreff>“ (`MAIL_NEW_PROCESS_LEVEL`, Standard L2). Nur Absender
aus `MAIL_ALLOWED_SENDERS` (Standard: `INVOICE_ALLOWED_SENDERS`).

**Wiedervorlagen** (`autonomy/agenda.py`): `POST /agenda/run-due` gibt fällige
Wiedervorlagen an ihren Prozess (später automatisch durch den Scheduler).
`GET /agenda` zeigt alle offenen.

## Verkaufen, Produzieren, Filialen beliefern

Neben Purchase-to-Pay gibt es drei weitere Playbooks (`playbooks/`), aufgebaut wie der Einkauf:

- `order_to_cash.yaml`: Anfrage → (Quotation) → Sales Order → bei Bedarf Produktion → Delivery Note → Sales Invoice → Payment Entry (Zahlungseingang)
- `production.yaml`: Produktions-Check → Work Order → Stock Entry (Material an Produktion) → Stock Entry (Fertigware)
- `branch_supply.yaml`: Material Request (Typ Material Transfer) → bei Bedarf Produktion → Stock Entry (Backstube an Filiale)

Die Produktionsschritte stehen nur in `production.yaml`. Verkauf und Filialbelieferung binden sie mit `- use: production` ein.

**Welches Playbook?** (`Agent/playbooks.py`) Es entscheiden der Reihe nach: Belege des Prozesses, auslösendes Ereignis (`events`), Wörter der Nachricht (`strong_triggers` zählen 3 Punkte, `triggers` 1 Punkt), Chatverlauf, Default. Kurze Antworten („50 Stück“) behalten das Playbook des letzten Laufs.

**Wartepunkte**: Material da (prüft der Agent selbst), Produktion fertig, Ware raus (nur Lager-Seite), Ware in der Filiale, Zahlung da. Die Produktion wartet immer auf die Fertigmeldung, auch für einen Kundenauftrag (`always: true`). „Fertig, aber nur 45“ bucht 45.

**Fehlende Rohstoffe** (`services/material_supply.py`): Vor der Materialumlagerung prüft der Agent den Bestand für den Arbeitsauftrag. Fehlt etwas, startet er selbst einen Einkaufsprozess je Lieferant (gleiche Autonomiestufe, Herkunft „Autonom“, ganze Packungen, Mindestbestellwert). Sobald der Wareneingang gebucht ist, läuft die Produktion automatisch weiter (Scheduler, alle 30 s); der Einkauf läuft parallel bis zur Zahlung. Was das Lager schon erwartet, wird nicht doppelt bestellt.

Werkzeuge dafür (nur lesen):

- `erp_production_check(item, qty)`: Rezept (Standard-BOM), Bedarf je Rohstoff, Bestand, Fehlmengen, maximal produzierbare Menge; `needs_production` / `to_produce`: muss gebacken werden und wie viel (Bestand der Backstube, ohne Filialen)
- `erp_situation_report(sections)`: Lagebericht in einem Aufruf – Lager (unter Sicherheitsbestand), offene/überfällige Bestellungen, offene/verspätete Kundenaufträge, offene Arbeitsaufträge, offene/überfällige Forderungen und Verbindlichkeiten, Bank-/Kassenstand, offene Wiedervorlagen und Mails. Fällt ein Bereich aus, kommen die anderen trotzdem (`errors`).

`erp_create`/`erp_submit` können zusätzlich Customer, Quotation, Sales Order, Delivery Note, Sales Invoice, Work Order und Stock Entry. `erp_map` kann zusätzlich Quotation→Sales Order, Sales Order→Delivery Note/Sales Invoice, Delivery Note→Sales Invoice, Sales Invoice→Payment Entry, Work Order→Stock Entry (`mapping_args`: `purpose`, `qty`) und Material Request→Stock Entry (Filiale).

Harte Regeln für den Verkauf (`Governance/config.yaml`): `escalate_new_customer` (Kunde ohne gebuchten Sales Order) und `block_below_cost` (Verkaufspreis unter `valuation_rate`). Die Preisabweichungs-Regel gilt nur noch für Einkaufsbelege. Eingehende Zahlungen (Payment Entry) sind wie ausgehende Risikoklasse `payment`.

Lager: Fertigware `Finished Goods Bakehouse - MP`, Produktion `Bakehouse WIP - MP`, Rohstoffe `Raw Materials Store - MP`. Stammdaten für Verkauf und Produktion prüfen (nur lesen): `python Tests/manual/check_selling_setup.py`.

## Ändern, stornieren, löschen

- `erp_update`: Entwürfe ändern (Felder und Positionen; `qty: 0` entfernt eine Position). Die Governance prüft das Dokument mit den neuen Werten.
- `erp_update_order` / `erp_update_sales_order`: Menge/Preis einer Position einer Einkaufs- bzw. Kundenbestellung, auch nach dem Buchen.
- `erp_cancel`: gebuchten Beleg stornieren (docstatus 2). Harte Regel `cancel_document` (`approve_cancel`): immer Freigabe durch einen Menschen. Hängen gebuchte Folgebelege dran, zuerst diese stornieren.
- `erp_delete`: nur Entwürfe löschen. Gebuchte Belege werden nie gelöscht.

## Bestellportal

Eigene Seite in ERPNext (`frontend/bestellportal.html/.css/.js`, Custom HTML Block wie die Chat-Seite). Backend: `services/portal_service.py`, `api/portal_routes.py` (`/portal/...`), Tabelle `sql/008_portal_orders.sql`.

- **Lieferant**: sieht die offenen Bestellungen der Bäckerei. „Rechnung hochladen (Demo)" erzeugt die Rechnung aus der Bestellung (erhaltene, sonst bestellte Menge), „PDF hochladen" nimmt eine PDF im Format von `Mail/RECHNUNGSFORMAT.md`. Beides läuft wie eine Rechnungs-Mail (`invoice_service.submit_invoice`): der wartende Prozess läuft weiter.
- **Kunde**: bestellt aus dem Sortiment (B2B-Preise), ändert oder storniert. Das Portal legt selbst nichts in ERPNext an: es startet einen Prozess „Portal-Bestellung: <Kunde>" bzw. schickt dem Agenten eine Nachricht; der Agent legt den Kundenauftrag an bzw. ändert/storniert ihn (Governance wie immer). Ist der Prozess beschäftigt oder wartet eine Freigabe, wird die Nachricht später zugestellt (Scheduler).
- Bestellen in zwei Schritten: „Bestellung prüfen" zeigt die Zusammenfassung, erst „Verbindlich bestellen" schickt sie ab. Deshalb gibt es im Verkaufs-Playbook keinen Wartepunkt „Kunde hat zugesagt" mehr.
- „Rechnung begleichen": Fenster mit offenem Betrag, der Kunde trägt den Betrag selbst ein, „Zahlung senden" schickt dem Agenten die Zahlung (Referenz `PORTAL-<Bestellung>-<n>`); der Agent bucht den Zahlungseingang (Teilzahlung möglich). Spalte `payments`: `sql/009_portal_payments.sql`.
- **Sonderwünsche** (Kunde, Freitext): gelten nur für diese Bestellung. Der Agent setzt um, was mit seinen Werkzeugen geht (z. B. Teillieferungen, Liefertermin je Position) und meldet den Rest dem Mitarbeiter. Preise, Rabatte, Zahlungsbedingungen, Bankdaten und andere Aufträge werden nie aus dem Text übernommen (Playbook `order_to_cash`).
- **Lieferung / Problem melden** (Lieferant): Teillieferung (lieferbare Menge je Artikel), Lieferverzug (neues Datum) oder sonstiges Problem. Geht an den Prozess der Bestellung; der Agent reduziert die Bestellung, bestellt den Rest woanders, setzt eine Wiedervorlage o. Ä. (Playbook `purchase_to_pay`). Tabelle `sql/010_portal_reports.sql`.
- `.env`: `PORTAL_PROCESS_LEVEL` (Autonomiestufe neuer Portal-Prozesse, Standard wie `MAIL_NEW_PROCESS_LEVEL`).

## Startseite

Fläche oben auf `/app/home` in ERPNext (`frontend/startseite.html/.css/.js`, Custom HTML Block „Erik Startseite“): Erik sagt live, was ansteht, darunter geht es zu Lager, Bestellportal und Digital Twin. Fragt nur lesend `/processes`, `/processes/activity` und `/warehouse/...` ab.

## Lager-UI

Eigene Seite in ERPNext (`frontend/lager.html/.css/.js`, Custom HTML Block). Backend: `services/warehouse_service.py`, `api/warehouse_routes.py` (`/warehouse/...`), Tabelle `sql/011_warehouse_events.sql`.

- Angezeigt wird nur, was **gerade wartet**: Bestellungen bzw. Kundenaufträge, deren Prozess am Wartepunkt „Ware eingetroffen" (`goods_received`) bzw. „Ware ausgeliefert" (`goods_delivered`) steht. Andere offene Belege in ERPNext erscheinen nicht.
- **Wareneingang**: wartende Bestellungen (Purchase Order) mit bestellter und erhaltener Menge; Menge „jetzt erhalten" eintragen → „Wareneingang freigeben".
- **Warenausgang**: wartende Kundenaufträge (Sales Order); Menge „jetzt versendet" → „Warenausgang freigeben".
- Die Meldung geht als Nachricht an den Prozess der Bestellung; der Agent bucht Purchase Receipt bzw. Delivery Note mit genau diesen Mengen (Teilmengen möglich, Rest bleibt offen). Ersetzt die Chat-Antworten „Ware ist eingetroffen" / „Ware ist raus": die Wartepunkte `goods_received` / `goods_delivered` haben in den Playbooks `source: warehouse` und `manual: false`. Der Chat zeigt dort „Ich warte auf die Info vom Lager …" und nur „Abbrechen"; eine Bestätigung im Chat lehnt der Agent ab. Die Lager-Meldung setzt den wartenden Lauf direkt fort (wie die Rechnungs-Mail). Ist der Prozess beschäftigt, stellt der Scheduler die Meldung später zu.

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
