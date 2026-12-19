# Autonomy Loop – Integration Guide


Dieses Dokument beschreibt die Schnittstellen für die Integration von Chat, Kundenportal, Lageroberfläche, E-Mail, Forecast, Governance und weiteren Ereignisquellen. Es dient als Orientierung für die Gruppenmitglieder bei der Weiterentwicklung.


### Drei Arten von Triggern

| Trigger-Typ | Beispiel | Zuständigkeit |
| --- | --- | --- |
| `time` | Regelmäßiger Soll-Ist-Abgleich, Bestellpunkt unterschritten | Scheduler / Goal Monitor |
| `event` | Chatnachricht, Lieferantenmail, Kundenbestellung, Wareneingang | Chat / Mail / Web / External Event |
| `self_planned` | Der Agent plant eine Wiedervorlage | Agenda / Follow-up |

## 1. Prozessherkunft (`origin`)

Alle Prozesse verwenden weiterhin die gemeinsame Tabelle `public.process_list` in Supabase. Es gibt keine separate Prozessverwaltung für autonome Prozesse.

| Origin | Bedeutung |
| --- | --- |
| `human` | Manuell durch einen Mitarbeiter angelegt |
| `goal` | Durch eine erkannte Zielabweichung angelegt |
| `mail` | Durch eine E-Mail neu angelegt |
| `web` | Durch eine Weboberfläche neu angelegt |
| `followup` | Durch eine Wiedervorlage neu angelegt, falls erforderlich |
| `external` | Durch ein sonstiges externes Ereignis neu angelegt |
| `unknown` | Bestehender Altprozess mit unbekannter Herkunft |

Die Herkunft beschreibt, **warum der Prozess ursprünglich erstellt wurde**. Sie ändert sich bei der späteren Wiederaufnahme nicht. Die aktuelle Ursache eines Agentendurchlaufs wird separat über den Trigger-Kontext übergeben.

Beispiel: Ein Mitarbeiter erstellt eine Beschaffung (`origin=human`). Eine Lieferantenmail und später eine Wiedervorlage starten neue Durchläufe. Der Ursprung bleibt `human`, während die Trigger `mail` bzw. `followup` lauten.

### Datenbankfelder

| Feld | Bedeutung |
| --- | --- |
| `origin` | Ursprüngliche Prozessquelle |
| `goal_key` | Stabiler Schlüssel einer Zielabweichung; bei gewöhnlichen Prozessen NULL |
| `goal_resolved_at` | Zeitpunkt der Zielauflösung; NULL solange das Ziel offen ist |
| `autonomy_level` | L1, L2 oder L3; unabhängig von der Prozessquelle |

Alte Datensätze bleiben `unknown`. Ihre Herkunft wird nicht nachträglich anhand des Prozessnamens geraten.

## 2. Neue Prozesse erstellen

### 2.1 Normale Prozesse (Chat, Web, Mail und externe Ereignisse)

Schnittstelle: `services/process_service.py`.

```python
from services.process_service import ProcessService

process_id = ProcessService.create_process(
    process_name="Customer order: Lake Baldeney Hotel",
    description="Order received from the customer portal",
    autonomy_level="L1",
    origin="web",
)
```

- Bestehende Aufrufe ohne `origin` verwenden standardmäßig `human`.
- Ein Webportal muss `origin="web"` explizit setzen, wenn es einen neuen Prozess erzeugt.
- Die Herkunft wird serverseitig bestimmt; sie ist kein frei auswählbares Eingabefeld für Kunden.
- `create_process()` legt den Prozess an, startet aber nicht allein einen Agentendurchlauf.
- `origin="goal"` darf nicht über diese generische Schnittstelle angelegt werden.

### 2.2 Autonome Zielprozesse

Zielprozesse werden über `ProcessService.create_goal_process()` angelegt. Der Goal Runner übernimmt dies im normalen Betrieb.

```python
claim = ProcessService.create_goal_process(
    process_name="Review flour replenishment",
    goal_key="stock:Masterprojekt:RM-001",
    description="Inventory is below the reorder point.",
    autonomy_level="L1",
)

process_id = claim.process_id
created = claim.created
```

Der `goal_key` identifiziert das fachliche Ziel (hier: Versorgung eines bestimmten Artikels in einem Unternehmen). Ein partieller Unique Index verhindert mehrere gleichzeitig ungelöste Zielprozesse mit demselben Schlüssel. Existiert ein offener Prozess bereits, wird dieser zurückgegeben (`created=False`). Nach bestätigter Zielauflösung kann eine erneute Abweichung einen neuen Prozess erzeugen.

Die Zielauflösung ist nicht identisch mit einer erfolgreich angelegten Bestellung. Sie erfolgt erst bei einer erneuten Prüfung des Soll-Ist-Zustands und unter Berücksichtigung des Prozessabschlusses sowie noch offener Events und Wiedervorlagen. Ein unklarer oder abgebrochener Prozess kann weitere automatische Zielprozesse absichtlich verhindern; solche Fälle müssen geprüft werden.

**Grenze:** Der Goal Key verhindert doppelte Zielprozesse, garantiert aber nicht, dass eine externe ERPNext-Schreibaktion unter allen Fehlerbedingungen exakt einmal ausgeführt wird.

## 3. Ereignisschnittstelle für Kundenportal und Lageroberfläche

### 3.1 Trigger-Kontext erzeugen

Datei: `services/trigger_context.py`.

```python
from services.trigger_context import build_trigger_context

trigger_context = build_trigger_context(
    source="web",
    event_type="customer_order_received",
    event_id="customer-order:ORDER-001:received",
    channel="customer_portal",
    actor_role="customer",
    actor_id="CUSTOMER-001",
)
```

| Feld | Bedeutung |
| --- | --- |
| `source` | Quelle: human, goal, mail, web, followup, external |
| `trigger_type` | Wird aus der Quelle abgeleitet: time, event, self_planned |
| `event_type` | Fachlicher Ereignistyp, z. B. `goods_received` |
| `event_id` | Stabile, innerhalb der Quelle eindeutige Ereignis-ID |
| `channel` | Konkreter Kanal, z. B. `customer_portal` oder `warehouse_portal` |
| `actor_role` | Rolle des Auslösers |
| `actor_id` | Vertrauenswürdig identifizierter Auslöser |

`actor_role` ist ein Kontextfeld und ersetzt keine Authentifizierung oder Berechtigungsprüfung. Alle technischen Herkunftsdaten und Rollen müssen serverseitig gesetzt bzw. validiert werden. Wiederholte Zustellungen desselben Ereignisses müssen dieselbe `event_id` erhalten.

### 3.2 An einen Prozess übergeben

Datei: `services/process_trigger.py`.

Für einen gezielten Integrationstest eines bereits existierenden Prozesses:

```python
from services.process_trigger import deliver

result = deliver(
    process_id=process_id,
    message="A customer order has been received. Review the request.",
    trigger_context=trigger_context,
)
```

Die Schnittstelle speichert die Nachricht im Chat und übergibt sie bei erfolgreicher Zustellung an den Agenten. Sie berücksichtigt laufende Agentendurchläufe und ausstehende menschliche Entscheidungen.

| Ergebnis | Bedeutung |
| --- | --- |
| `delivered` | An den Agenten übergeben; noch kein Nachweis eines Geschäftserfolgs |
| `busy` | Prozess arbeitet gerade; später erneut zustellen |
| `waiting_review` | Prozess wartet auf eine menschliche Entscheidung; Ereignis nicht dazwischen ausführen |

Weitere Stop-/Fehlerzustände dürfen nicht als erfolgreiche Zustellung interpretiert werden. Der direkte Aufruf kann echte Agentenaktionen auslösen und ist nur mit geeigneter Testkonfiguration zu verwenden.

### 3.3 Persistente Event Queue bevorzugen

Für externe HTTP-Anfragen ist die persistente Warteschlange gegenüber einem direkten Hintergrund-Thread vorzuziehen.

Dateien:

- `autonomy/event_queue.py`: `enqueue_event()`, `claim_next_event()`, `finish_event()`, `defer_event()`
- `autonomy/event_dispatcher.py`: `dispatch_event()`, `dispatch_pending()`
- DB-Tabelle: `public.agent_events`

Der Portal-Adapter soll das validierte Ereignis zusammen mit Prozess-ID, Nachricht und Trigger-Kontext persistent einstellen. Der Dispatcher übernimmt die Zustellung. Die konkreten Argumente von `enqueue_event()` sind dem aktuellen Code zu entnehmen; dieses Dokument definiert bewusst keine neue HTTP-API oder zusätzliche Funktionssignatur. Lokal lässt sich die Signatur prüfen mit:

```powershell
python -c "from inspect import signature; from autonomy.event_queue import enqueue_event; print(signature(enqueue_event))"
```

Die Kombination aus `source` und `event_id` identifiziert ein Queue-Ereignis eindeutig. Beanspruchungen werden atomar in Postgres durchgeführt. Typische Queue-Zustände sind `pending`, `running`, `handed_over`, `failed` und `uncertain`.

`handed_over` bedeutet nur, dass der Agent das Ereignis übernommen hat. `uncertain` muss vor einer erneuten Ausführung manuell abgeglichen werden, um doppelte Geschäftstransaktionen zu vermeiden. Ein UI-Erfolg darf erst aus einem bestätigten fachlichen Ergebnis abgeleitet werden, nicht aus dem Queue-Status allein.

### 3.4 Kundenportal: neuer Auftrag

1. HTTP-Anfrage authentifizieren, Berechtigung und Nutzdaten validieren.
2. Einen stabilen externen Auftragsschlüssel bzw. Idempotency Key verwenden.
3. Prüfen, ob dem Auftrag bereits ein Agentenprozess zugeordnet ist. Eine wiederholte POST-Anfrage darf keinen weiteren Prozess erzeugen.
4. Falls erforderlich, `ProcessService.create_process(..., origin="web")` aufrufen und die Zuordnung dauerhaft speichern.
5. Einen Trigger-Kontext mit `source="web"`, `channel="customer_portal"` und eindeutiger `event_id` erstellen.
6. Ereignis in die Queue einstellen; die API kann nach erfolgreicher persistenter Annahme eine Annahmebestätigung (z. B. HTTP 202) zurückgeben. Eine solche API ist noch zu implementieren bzw. anzubinden.
7. Status und Geschäftsergebnis separat anzeigen.

**Wichtig:** Die eindeutige Queue-Ereignis-ID verhindert nicht automatisch doppelte Prozessanlage vor dem Enqueue. Die Portal-Zuordnung benötigt deshalb einen eigenen atomaren Idempotenzmechanismus (z. B. eine eindeutige externe Auftrags-ID in einer Zuordnungstabelle).

### 3.5 Lageroberfläche: Wareneingang oder Abweichung

Ein Wareneingang sollte nach Möglichkeit einem bereits vorhandenen Beschaffungsprozess zugeordnet werden. Dafür können ERPNext-Belegreferenzen verwendet werden; die Zuordnung muss serverseitig eindeutig und autorisiert sein.

```python
trigger_context = build_trigger_context(
    source="web",
    event_type="goods_received",
    event_id="warehouse-receipt:MAT-PRE-001:confirmed",
    channel="warehouse_portal",
    actor_role="warehouse_employee",
    actor_id="EMPLOYEE-001",
)
```

Wenn der Wareneingang bereits in ERPNext verbucht wurde, muss der Agent diese Tatsache prüfen und darf keinen zweiten Wareneingang erzeugen. Falls nur eine Meldung vorliegt, muss die weitere Aktion über die gewöhnliche Agenten- und Governance-Kette laufen. Ein Wareneingangstrigger setzt weder das ursprüngliche `origin` des Prozesses zurück noch stellt er eine menschliche Freigabe weiterer Schritte dar.

## 4. Scheduler und Betriebsablauf

Der Scheduler wird mit dem FastAPI-Backend gestartet. Er verwendet eine lokale und datenbankseitige Sperre, um parallele Scheduler-Runden zu vermeiden. Die Event Queue beansprucht einzelne Ereignisse ebenfalls atomar.

Die Jobs umfassen:

1. Fällige Wiedervorlagen prüfen.
2. Fehlende oder ungültige Wochen-Forecasts erkennen und aktualisieren, sofern aktiviert.
3. Soll-Ist-Abgleich durchführen, sofern aktiviert und das fachliche Regelwerk eingeschaltet ist.
4. Persistente Events an den Agenten übergeben, sofern der Dispatcher aktiviert ist.

`SCHEDULER_SECONDS` bezeichnet das technische Prüfintervall. `GOAL_MONITOR_HOURS` bestimmt dagegen, wie oft der fachliche Soll-Ist-Abgleich fällig ist. Die erste aktivierte Prüfung kann bereits beim Backendstart erfolgen.

**Betriebsgrenze:** Für die aktuelle Implementierung nur einen aktiven Backend-Worker pro Testumgebung verwenden. Die Scheduler-Sperre und die Queue-Sperren machen die gesamte Hintergrundausführung nicht automatisch multi-worker-sicher; insbesondere ist `ActivityService` lokal im Prozess. Mehrere gleichzeitig aktive lokale Backends gegen eine gemeinsame Datenbank sollten vermieden oder ausdrücklich koordiniert werden.

### 4.1 Monitor und Goal Runner

| Modul | Aufgabe / Schnittstelle |
| --- | --- |
| `autonomy/monitor.py` | `scan_inventory(company, item_codes, ...)`: rein lesender Soll-Ist-Abgleich |
| `autonomy/goal_runner.py` | `run_goal_monitor(company, item_codes, autonomy_level=...)`: Zielprozesse und Events anlegen, erledigte Ziele prüfen |
| `Agent/tools/business_tools.py` | Agenten-Tool `erp_inventory_goal` zur erneuten Prüfung des aktuellen Artikelzustands |

Der Monitor vergleicht Bestände und offene Bestellmengen mit Forecast-Werten. Ein möglicher Befund ist `replenishment_required`. Bei niedrigem tatsächlichem Bestand trotz offener Bestellung kann ein `delivery_review_required` entstehen.

Der Monitor entscheidet nicht, bei welchem Lieferanten oder mit welcher konkreten Menge bestellt wird. Der Agent soll zuerst aktuelle Fakten erheben, offene Maßnahmen berücksichtigen und anschließend eine regelkonforme Lösung planen. Der Monitor ist derzeit kein vollständiger Materialbedarfsplaner: Reservierungen, zeitgenaue Bedarfe und zukünftige Liefertermine können zusätzliche Berechnungen erfordern.

### 4.2 Wiedervorlagen und Wartefristen

- `autonomy/agenda.py`: persistent gespeicherte Wiedervorlagen.
- `autonomy/wait_deadlines.py`: automatische Fristen für wartende Prozesse, sofern aktiviert.
- Jede fällige Wiedervorlage kann den bestehenden Prozess erneut prüfen lassen (`source=followup`, `trigger_type=self_planned`).
- Eine Wiedervorlage bestätigt weder einen tatsächlichen Wareneingang noch eine menschliche Freigabe.
- Automatische Wartefristen werden an den jeweiligen Warte-Checkpoint gebunden. Veraltete Fristen sollen keinen neuen Durchlauf für einen bereits verlassenen Wartezustand starten.
- Offene menschliche Entscheidungen dürfen nicht durch Hintergrundereignisse überschrieben werden.

Die automatische Wiedervorlage ist keine Garantie für eine beliebig oft wiederholte Erinnerung; unklare Zustellungen und abgebrochene Prozesse benötigen einen Abgleich.

## 5. Forecast und Governance

### 5.1 Gemeinsamer Forecast

- `autonomy/forecast_service.py`: `refresh_forecasts()` – statistischer Grundverbrauch, Lieferzeit, Kontext und LLM-Anpassung; optional persistieren.
- `autonomy/forecast_repository.py`: `load_weekly_forecasts(company, item_codes, as_of, ...)` – Wochenwerte für Monitor und Governance laden.
- `autonomy/forecast_job.py`: fehlende oder ungültige Forecasts automatisch aktualisieren.

Die zentrale Forecast-Tabelle befindet sich in Supabase. Typische Felder sind `item_code`, `stock_uom`, `week_start`, `base_per_day`, `adjustment_factor`, `per_day`, `lead_time_days`, `safety_stock`, `reorder_point`, `reason`, `calculated_at`.

- Monitor und Governance verwenden dieselbe Forecast-Datenbasis.
- Der Forecast darf keine menschlich definierten harten Regeln ändern.
- Fehlende, veraltete, zukünftige oder unplausible Werte sowie Einheitenkonflikte werden nicht durch erfundene Werte ersetzt.
- Der automatische Forecast arbeitet derzeit mit der Verbrauchshistorie der Datenquelle `Simulation`. Automatische Übernahme neuer Geschäftsinformationen aus E-Mails in den Forecast ist noch kein vollständiger Integrationspfad.
- Der aktuelle Monitor prüft die Gültigkeit für die Geschäftswoche. Die Historie muss deshalb bei fortschreitender Geschäftszeit entsprechend fortgeschrieben werden.

### 5.2 Harte Regeln und Autonomielevel

Die fachlichen Regeln werden durch `policy/rules.yaml` und `Governance/config.yaml` konfiguriert. Neue Tools und alternative Schnittstellen müssen die bestehenden Prüfpfade von Governance und Executor berücksichtigen. Keine direkte ERPNext-Schreibaktion als Umgehung des Agenten-Governance-Pfades für autonome Entscheidungen implementieren.

Beispiele harter Regeln sind Budget, Mindestliquidität, maximale Lagerreichweite, Verpackungseinheiten, Auslieferkapazität (Sales Order, nicht Purchase Order), freigegebene Ersatzartikel und Schutz vor Änderungen der Bankdaten. Auf L3 entfällt nicht die Durchsetzung harter Regeln. Zahlungen benötigen in der aktuellen Policy nicht grundsätzlich eine Freigabe; andere harte Regeln und die Governance-Entscheidung gelten weiterhin.

Die kontrollierte Agentenausführung ist von regulären menschlichen ERPNext-Buchungen zu unterscheiden. Ob und wie ein externes Portal selbst direkt ERPNext-Dokumente erzeugt, muss gesondert abgestimmt und abgesichert werden.

### 5.3 Not-Aus

- `autonomy/kill_switch.py`: zentraler Kontrollzustand in `public.agent_control`.
- Neue autonome Starts und schreibende Agentenaktionen werden bei aktivem Not-Aus verhindert, auch bei L3 oder bereits erteilter menschlicher Freigabe.
- Reine Leseaktionen sind grundsätzlich weiterhin möglich; Aktionen mit internen Seiteneffekten zählen nicht als reine Leseaktionen.
- Bereits laufende externe HTTP-Anfragen können nicht rückwirkend verhindert werden. Ein gestoppter Run ist nicht automatisch ein wiederaufnehmbarer Checkpoint.

Status und Bedienmöglichkeiten der CLI prüfen:

```powershell
python -m autonomy.kill_switch --help
```

Der Not-Aus gilt zentral für die verbundene Datenbank. Die Gruppe darf ihn nicht unkoordiniert deaktivieren. Ein Admin-Dashboard zur sicheren Schaltung ist noch separat zu integrieren.


## 6. Zuständigkeiten und noch offene Integrationen

| Bereich | Was bei der Integration zu beachten ist |
| --- | --- |
| Kundenportal | `origin=web` bei neuen Prozessen, autorisierte Prozesszuordnung, persistente Event Queue und Idempotenz |
| Lageroberfläche | Vorhandene Prozesse fortführen, korrekte Belegzuordnung, keine doppelte Verbuchung |
| Mail | `origin=mail` nur bei Neuanlage, sonst vorhandenen Prozess fortführen |
| ERPNext-Stammdaten | Einheiten, Gewicht, Historie, Finanzdaten und Lieferzeiten vervollständigen |
| Frontend | Prozessquelle und autonome Starts sichtbar machen; Metadaten-API prüfen |
| Governance / neue Tools | Prüfpfade, Autonomielevel, Not-Aus und Audit nicht umgehen |
| Simulation | Gemeinsame Geschäftszeit, reproduzierbare Zustände und Zeitfortschritt |
| Evaluation | Gleiche Szenarien je Autonomielevel; vorgeschlagene und ausgeführte Aktionen getrennt bewerten |
