"""
Ausgangszustand für die Testläufe herstellen.

    python -m evaluation.reset setup     einmal vor dem ersten Test
    python -m evaluation.reset           direkt VOR jedem Test (und nach dem letzten)
    python -m evaluation.reset check     nur vergleichen, ändert nichts

setup  bucht Bestände und Einzahlung, schließt alte offene Bestellungen und
       merkt sich den Stand in Supabase (public.test_baseline, für alle gleich).
reset  sichert alle seit dem setup entstandenen Belege als Datei, storniert
       sie in umgekehrter Reihenfolge (Entwürfe: löschen), räumt wartende
       Meldungen in Supabase auf, stellt die Uhr auf die Startzeit und
       vergleicht alles mit dem gemerkten Stand.

Seit dem setup gilt JEDER neue Beleg in ERPNext als Testbeleg, auch von Hand
angelegte. Belege von vorher werden nie geändert; weichen sie ab, meldet das
Skript es. Decision Log und Chatverlauf bleiben immer erhalten.

Vor jeder Änderung zeigt das Skript, was es tut, und fragt nach (--ja: ohne
Frage). Fehler beim Stornieren: anhalten und Beleg nennen. Danach kann man
denselben Befehl einfach noch einmal starten.
"""

import argparse
import json
import os
import re
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import yaml

import config.load_variables  # noqa: F401  (lädt die .env)
from Agent.tools import erpnext_client as client
from Agent.tools.erpnext_client import ERPNextError
from config import clock


ROOT = Path(__file__).resolve().parents[1]
CONFIG = Path(__file__).with_name("ausgangszustand.yaml")
OUT_DIR = ROOT / "reports" / "testlaeufe"

MARKER = "Testlauf-Setup: Ausgangszustand"
TOLERANCE = 0.001
SETTLE_SECONDS = 60          # ERPNext rechnet Bestände nach einem Storno teils verzögert nach

# Belege und die Felder, an denen man eine Änderung an einem alten Beleg erkennt
DOCUMENTS: dict[str, list[str]] = {
    "Material Request": ["status", "per_ordered"],
    "Purchase Order": ["status", "grand_total", "per_received", "per_billed"],
    "Purchase Receipt": ["grand_total", "per_billed"],
    "Purchase Invoice": ["grand_total", "outstanding_amount"],
    "Quotation": ["grand_total"],
    "Sales Order": ["status", "grand_total", "per_delivered", "per_billed"],
    "Delivery Note": ["grand_total", "per_billed"],
    "Sales Invoice": ["grand_total", "outstanding_amount"],
    "Payment Entry": ["paid_amount"],
    "Journal Entry": ["total_debit"],
    "Work Order": ["status", "qty", "produced_qty"],
    "Stock Entry": [],
    "Stock Reconciliation": [],
}
PARTNERS = ("Supplier", "Customer")
# Nur diese Status zählen: andere ("Overdue", "Expired") ändert ERPNext mit dem Datum selbst.
FIXED_STATUS = {"Closed", "Stopped", "On Hold"}
DONE = ["Closed", "Completed", "Delivered", "Cancelled"]


class ResetError(Exception):
    """Der Ausgangszustand konnte nicht hergestellt werden."""


# ------------------------------------------------------------ Hilfen

def sql(query: str, params: tuple | None = None) -> list[tuple]:
    from config.db_connection import db
    return db.execute(query, params) or []


def table_exists(name: str) -> bool:
    rows = sql("SELECT to_regclass(%s) IS NOT NULL", (f"public.{name}",))
    return bool(rows and rows[0][0])


def confirm(question: str, yes: bool) -> None:
    if yes:
        return
    if input(f"\n{question} [j/n]: ").strip().lower() not in ("j", "ja"):
        raise ResetError("Abgebrochen, es wurde nichts weiter geändert.")


def load_config() -> dict[str, Any]:
    cfg = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))
    cfg["start"] = datetime.fromisoformat(str(cfg["start"])).replace(tzinfo=clock.TZ)
    return cfg


def _num(value: Any) -> float:
    return float(value or 0)


def _plain(value: Any) -> Any:
    """Wie nach dem Speichern in der Datenbank (Decimal, datetime -> Text/Zahl)."""
    return json.loads(json.dumps(value, default=str))


def _same(a: Any, b: Any) -> bool:
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return abs(a - b) <= TOLERANCE
    return a == b


# ------------------------------------------------------------ Stand lesen

def read_documents() -> dict[str, dict[str, dict]]:
    """{DocType: {Name: Werte}} aller Belege, auch stornierter."""
    result = {}
    for doctype, fields in DOCUMENTS.items():
        rows = client.get_list(doctype, [], ["name", "docstatus", "creation", *fields], 0)
        for row in rows:
            if "status" in row and row["status"] not in FIXED_STATUS:
                row["status"] = ""
        result[doctype] = {row.pop("name"): row for row in rows}
    return result


def read_stock() -> dict[str, dict[str, float]]:
    rows = client.get_list(
        "Bin", [], ["item_code", "warehouse", "actual_qty", "ordered_qty", "reserved_qty"], 0)
    return {f"{r['item_code']} | {r['warehouse']}":
            {k: _num(r.get(k)) for k in ("actual_qty", "ordered_qty", "reserved_qty")} for r in rows}


def read_finance(cfg: dict[str, Any], day: date) -> dict[str, float]:
    from Governance.rule_context import ERPNextSource
    source = ERPNextSource()
    month = day.replace(day=1)
    following = (month + timedelta(days=32)).replace(day=1)
    return {
        "Bankguthaben": float(source.liquid_funds(cfg["firma"], day.isoformat())),
        "Budget verbraucht": float(source.monthly_procurement_commitments(
            cfg["firma"], month.isoformat(), following.isoformat())),
    }


FORECAST_FIELDS = ("base_per_day", "adjustment_factor", "per_day", "daily_standard_deviation",
                   "lead_time_days", "safety_stock", "reorder_point")


def read_forecast(cfg: dict[str, Any], week: date) -> dict[str, dict[str, float]]:
    rows = sql(f"SELECT item_code, {', '.join(FORECAST_FIELDS)} FROM public.forecast "
               "WHERE company = %s AND week_start = %s", (cfg["firma"], week))
    return {row[0]: dict(zip(FORECAST_FIELDS, map(float, row[1:]))) for row in rows}


def read_state(cfg: dict[str, Any], start: datetime) -> dict[str, Any]:
    day = start.astimezone(clock.TZ).date()
    return {
        "belege": read_documents(),
        "partner": {d: sorted(r["name"] for r in client.get_list(d, [], ["name"], 0)) for d in PARTNERS},
        "lager": read_stock(),
        "finanzen": read_finance(cfg, day),
        "prognose": read_forecast(cfg, day - timedelta(days=day.weekday())),
    }


def differences(target: dict[str, Any], current: dict[str, Any]) -> list[str]:
    """Abweichungen vom Ausgangszustand, als lesbare Zeilen."""
    found = []
    for doctype, old in target["belege"].items():
        now = current["belege"].get(doctype, {})
        for name, values in old.items():
            if name not in now:
                found.append(f"{doctype} {name} fehlt")
                continue
            for field, value in values.items():
                if not _same(value, now[name].get(field)):
                    found.append(f"alter Beleg {name}: {field} {value} -> {now[name].get(field)}")
    for doctype, name, _ in new_documents(target, current):
        found.append(f"{doctype} {name} ist noch da")
    empty = {"actual_qty": 0.0, "ordered_qty": 0.0, "reserved_qty": 0.0}
    for key in sorted({*target["lager"], *current["lager"]}):
        a, b = target["lager"].get(key, empty), current["lager"].get(key, empty)
        found += [f"Lager {key}: {f} {a[f]:g} -> {b[f]:g}" for f in empty if not _same(a[f], b[f])]
    for part in ("finanzen", "prognose"):
        for key in sorted({*target[part], *current[part]}):
            if part == "finanzen":
                a, b = target[part].get(key), current[part].get(key)
                if abs(_num(a) - _num(b)) > 0.01:
                    found.append(f"{key}: {a} -> {b}")
            elif target[part].get(key) != current[part].get(key):
                found.append(f"Prognose {key} ist anders")
    return found


def new_documents(target: dict[str, Any], current: dict[str, Any]) -> list[tuple[str, str, dict]]:
    """Neue, nicht stornierte Belege; der neueste zuerst."""
    rows = [(doctype, name, row)
            for doctype, docs in current["belege"].items() for name, row in docs.items()
            if name not in target["belege"].get(doctype, {}) and row.get("docstatus") in (0, 1)]
    return sorted(rows, key=lambda r: str(r[2].get("creation")), reverse=True)


# ------------------------------------------------------------ gespeicherter Stand

def save_baseline(data: dict[str, Any]) -> None:
    sql("CREATE TABLE IF NOT EXISTS public.test_baseline ("
        "id integer PRIMARY KEY CHECK (id = 1), created_at timestamptz NOT NULL DEFAULT now(), "
        "data jsonb NOT NULL)")
    sql("ALTER TABLE public.test_baseline ENABLE ROW LEVEL SECURITY")
    sql("INSERT INTO public.test_baseline (id, data) VALUES (1, %s::jsonb) "
        "ON CONFLICT (id) DO UPDATE SET data = EXCLUDED.data, created_at = now()",
        (json.dumps(data, default=str),))


def load_baseline() -> dict[str, Any] | None:
    if not table_exists("test_baseline"):
        return None
    rows = sql("SELECT data FROM public.test_baseline WHERE id = 1")
    return rows[0][0] if rows else None


# ------------------------------------------------------------ ERPNext zurücksetzen

def remove_document(doctype: str, name: str, docstatus: int) -> None:
    """Gebucht -> stornieren, Entwurf -> löschen. Prüft das Ergebnis in ERPNext."""
    error = ""
    try:
        if docstatus == 1:
            client.cancel_doc(doctype, name)
        else:
            client.delete_doc(doctype, name)
    except ERPNextError as exc:          # z. B. Timeout: kann trotzdem geklappt haben
        error = str(exc)
    doc = client.get_doc(doctype, name)
    if doc is None or doc.get("docstatus") == 2:
        return
    raise ResetError(f"{doctype} {name} ließ sich nicht {'stornieren' if docstatus == 1 else 'löschen'}.\n"
                     f"{error or 'ERPNext hat keinen Fehler gemeldet.'}\n"
                     "Bitte in ERPNext ansehen und den Reset danach noch einmal starten.")


def retire_partner(doctype: str, name: str, stamp: str) -> str:
    """Neuer Lieferant/Kunde: löschen. Hängen stornierte Belege daran, geht das nicht:
    dann umbenennen und deaktivieren, damit der Name im nächsten Lauf wieder frei ist."""
    try:
        client.delete_doc(doctype, name)
        return "gelöscht"
    except ERPNextError:
        if client.get_doc(doctype, name) is None:
            return "gelöscht"
    try:
        new = client.call_method("frappe.client.rename_doc", {
            "doctype": doctype, "old_name": name, "new_name": f"{name} (Test {stamp})"})
        new = new if isinstance(new, str) else f"{name} (Test {stamp})"
        client.update_doc(doctype, new, {"disabled": 1, f"{doctype.lower()}_name": new})
    except ERPNextError as exc:
        raise ResetError(f"{doctype} {name} ließ sich weder löschen noch deaktivieren: {exc}") from exc
    return f"umbenannt in „{new}“ und deaktiviert"


# ------------------------------------------------------------ Supabase zurücksetzen

def clean_queues() -> dict[str, int]:
    """Alles, was noch wartet, abschließen. Kein Eintrag wird hier gelöscht."""
    statements = {
        "agenda": "UPDATE public.agenda SET status = 'cancelled', done_at = now(), result = 'Testlauf-Reset' "
                  "WHERE status IN ('pending', 'running') RETURNING id",
        "agent_events": "UPDATE public.agent_events SET status = 'failed', finished_at = now(), "
                        "last_error = 'Testlauf-Reset' WHERE status IN ('pending', 'running', 'uncertain') "
                        "RETURNING id",
        "portal_orders": "UPDATE public.portal_orders SET pending = '[]'::jsonb, updated_at = now() "
                         "WHERE pending <> '[]'::jsonb RETURNING id",
        "portal_reports": "UPDATE public.portal_reports SET status = 'discarded' "
                          "WHERE status = 'pending' RETURNING id",
        "warehouse_events": "UPDATE public.warehouse_events SET status = 'discarded' "
                            "WHERE status = 'pending' RETURNING id",
        "inbound_invoices": "UPDATE public.inbound_invoices SET status = 'discarded', updated_at = now() "
                            "WHERE status IN ('parked', 'matched', 'unmatched') RETURNING id",
        "mail_messages": "UPDATE public.mail_messages SET status = 'discarded', updated_at = now() "
                         "WHERE status IN ('matched', 'delivering', 'draft') RETURNING id",
    }
    return {name: len(sql(query)) for name, query in statements.items() if table_exists(name)}


def read_database() -> dict[str, Any]:
    notes = sql("SELECT COALESCE(max(id), 0) FROM public.agent_notes") if table_exists("agent_notes") else []
    return {"prozesse": [str(r[0]) for r in sql("SELECT id FROM public.process_list")],
            "letzte_notiz": int(notes[0][0]) if notes else 0}


def run_processes(target: dict[str, Any]) -> list[dict[str, Any]]:
    """Prozesse des letzten Laufs: seit dem setup entstanden und noch aktiv."""
    rows = sql("SELECT id, name, autonomy_level FROM public.process_list "
               "WHERE status = 'ACTIVE' AND NOT (id::text = ANY(%s)) ORDER BY created_at",
               (target["datenbank"]["prozesse"],))
    return [{"id": str(r[0]), "name": r[1], "stufe": r[2]} for r in rows]


def read_notes(target: dict[str, Any]) -> list[dict[str, Any]]:
    if not table_exists("agent_notes"):
        return []
    rows = sql("SELECT id, subject_type, subject, text FROM public.agent_notes WHERE id > %s ORDER BY id",
               (target["datenbank"]["letzte_notiz"],))
    return [dict(zip(("id", "subject_type", "subject", "text"), r)) for r in rows]


def clean_database(target: dict[str, Any], processes: list[dict[str, Any]]) -> None:
    clean_queues()
    if table_exists("agent_notes"):
        sql("DELETE FROM public.agent_notes WHERE id > %s", (target["datenbank"]["letzte_notiz"],))
    if processes:
        ids = [p["id"] for p in processes]
        sql("UPDATE public.process_list SET status = 'INACTIVE' WHERE id::text = ANY(%s)", (ids,))
        sql("UPDATE public.process_list SET goal_resolved_at = now() "
            "WHERE id::text = ANY(%s) AND goal_key IS NOT NULL AND goal_resolved_at IS NULL", (ids,))


def restore_forecast(cfg: dict[str, Any], start: datetime, forecast: dict[str, dict]) -> None:
    """Die Prognose bleibt in allen Läufen dieselbe und ist vor der Startzeit berechnet."""
    day = start.astimezone(clock.TZ).date()
    week = day - timedelta(days=day.weekday())
    for item, values in forecast.items():
        sql(f"UPDATE public.forecast SET {', '.join(f'{f} = %s' for f in FORECAST_FIELDS)}, "
            "calculated_at = LEAST(calculated_at, %s) "
            "WHERE company = %s AND item_code = %s AND week_start = %s",
            (*[values[f] for f in FORECAST_FIELDS], start - timedelta(hours=1), cfg["firma"], item, week))


# ------------------------------------------------------------ Uhr und Hinweise

def set_clock(moment: datetime, speed: float, paused: bool) -> None:
    clock.set_clock(set_time=moment, speed=speed, paused=paused)
    sql("UPDATE public.sim_clock SET active = TRUE WHERE id = 1")


def check_environment() -> None:
    if not clock.sim_enabled():
        raise ResetError("In deiner .env fehlt SIM_CLOCK=on. Ohne die simulierte Uhr bucht der Agent "
                         "mit dem echten Datum. Bitte bei allen eintragen und das Backend neu starten.")
    if clock.state(fresh=True) is None:
        raise ResetError("Die Tabelle public.sim_clock fehlt (sql/014_sim_clock.sql in Supabase ausführen).")


def hints() -> list[str]:
    """Einstellungen auf diesem Rechner, die den Test verfälschen können."""
    from Governance.config import get_config
    found = []
    cfg = get_config()
    sampling = cfg.get("sampling") or {}
    mode = (os.getenv("SAMPLING_MODE") or sampling.get("mode") or "").lower()
    if mode != "ensemble":
        found.append(f"SAMPLING_MODE ist „{mode}“, nicht „ensemble“")
    for name in sampling.get("ensemble") or []:
        key = ((cfg.get("models") or {}).get(name) or {}).get("api_key_env") or f"{name.upper()}_API_KEY"
        if not os.getenv(key):
            found.append(f"{key} fehlt in der .env (Modell {name})")
    for name in ("FORECAST_AUTO", "SIMULATION_DAILY_AUTO", "GOAL_MONITOR"):
        if (os.getenv(name) or "off").lower() == "on":
            found.append(f"{name}=on: der Agent startet von selbst etwas (nur an, wenn der Testfall es braucht)")
    return found


def show_hints() -> None:
    lines = hints()
    if lines:
        print("\nHinweise zu deiner .env:")
        for line in lines:
            print(f"  ! {line}")


# ------------------------------------------------------------ reset

def save_run(processes: list[dict], documents: list[tuple[str, str, dict]], partners: list[tuple[str, str]],
             notes: list[dict]) -> Path:
    label = "_".join(f"{p['name']}-{p['stufe']}" for p in processes[:2]) or "ohne-Prozess"
    label = re.sub(r"[^\w-]+", "-", label)[:60]
    folder = OUT_DIR / f"{clock.real_now().astimezone(clock.TZ):%Y-%m-%d_%H%M%S_%f}_{label}"
    folder.mkdir(parents=True)
    data = {"prozesse": processes, "notizen": notes,
            "belege": [client.get_doc(doctype, name) for doctype, name, _ in documents],
            "partner": [client.get_doc(doctype, name) for doctype, name in partners]}
    path = folder / "belege.json"
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    return path


def compare_until_settled(cfg, start, target) -> list[str]:
    deadline = time.monotonic() + SETTLE_SECONDS
    while True:
        found = differences(target, _plain(read_state(cfg, start)))
        if not found or time.monotonic() >= deadline:
            return found
        print("  ERPNext rechnet noch nach, ich prüfe gleich noch einmal ...")
        time.sleep(5)


def require_baseline() -> dict[str, Any]:
    target = load_baseline()
    if target is None:
        raise ResetError("Es gibt noch keinen Ausgangszustand. Zuerst: python -m evaluation.reset setup")
    return target


def reset(cfg: dict[str, Any], yes: bool = False) -> None:
    check_environment()
    target = require_baseline()
    start = datetime.fromisoformat(target["start"])
    cfg = {**cfg, "firma": target["firma"]}

    print("Lese den aktuellen Stand ...")
    current = _plain(read_state(cfg, start))
    documents = new_documents(target, current)
    partners = [(d, n) for d in PARTNERS for n in current["partner"][d] if n not in target["partner"][d]
                and not re.search(r" \(Test \d{6}-\d{6}\)$", n)]
    processes = run_processes(target)
    notes = read_notes(target)

    print("\nProzesse des letzten Laufs:")
    for p in processes or [{"name": "keine", "stufe": "-"}]:
        print(f"  {p['name']} ({p['stufe']})")
    print(f"Wird storniert bzw. gelöscht ({len(documents) + len(partners)}):")
    for doctype, name, row in documents:
        print(f"  {'stornieren' if row['docstatus'] == 1 else 'löschen   '}  {doctype}  {name}")
    for doctype, name in partners:
        print(f"  entfernen   {doctype}  {name}")
    confirm("Ist der letzte Test fertig und testet gerade niemand sonst? Dann zurücksetzen", yes)

    if documents or partners or processes or notes:
        print(f"\nGesichert: {save_run(processes, documents, partners, notes).relative_to(ROOT)}")
    for doctype, name, row in [*[d for d in documents if d[2]["docstatus"] == 0],
                               *[d for d in documents if d[2]["docstatus"] == 1]]:
        remove_document(doctype, name, row["docstatus"])
        print(f"  ok  {name}")
    stamp = f"{clock.real_now().astimezone(clock.TZ):%y%m%d-%H%M%S}"
    for doctype, name in partners:
        print(f"  ok  {name}: {retire_partner(doctype, name, stamp)}")

    clean_database(target, processes)
    restore_forecast(cfg, start, target["prognose"])
    print("Vergleiche mit dem Ausgangszustand ...")
    found = compare_until_settled(cfg, start, target)
    if found:
        report_differences(found)
        raise ResetError("Der Ausgangszustand stimmt nicht. Bitte nicht testen, bevor das geklärt ist.")

    set_clock(start, target["tempo"], paused=False)
    show_hints()
    if clock.real_now() < start:
        print("  ! Die Startzeit liegt noch in der Zukunft. ERPNext kann Wareneingänge bis dahin ablehnen.")
    print(f"\nBEREIT. Die Uhr läuft ab {clock.local_text(start)}. Der nächste Test kann starten.")


def report_differences(found: list[str]) -> None:
    print(f"\n{len(found)} Abweichung(en) vom Ausgangszustand:")
    for line in found[:40]:
        print(f"  - {line}")
    if len(found) > 40:
        print(f"  ... und {len(found) - 40} weitere")


def check(cfg: dict[str, Any]) -> None:
    target = require_baseline()
    found = differences(target, _plain(read_state(
        {**cfg, "firma": target["firma"]}, datetime.fromisoformat(target["start"]))))
    if found:
        report_differences(found)
        raise ResetError("Es gibt Abweichungen. Zurücksetzen: python -m evaluation.reset")
    print("Alles im Ausgangszustand.")


# ------------------------------------------------------------ setup

def open_orders(cfg: dict[str, Any]) -> list[dict[str, Any]]:
    return client.get_list(
        "Purchase Order", [["company", "=", cfg["firma"]], ["docstatus", "=", 1], ["status", "not in", DONE]],
        ["name", "supplier", "status", "grand_total"], 0)


def stock_lines(cfg: dict[str, Any]) -> tuple[list[dict[str, Any]], list[str]]:
    """Zeilen der Bestandskorrektur (nur was abweicht) und Rohstoffe in anderen Lagern."""
    codes = list(cfg["bestaende"])
    items = {r["name"]: r for r in client.get_list(
        "Item", [["name", "in", codes]],
        ["name", "item_name", "stock_uom", "valuation_rate", "last_purchase_rate", "standard_rate"], 0)}
    missing = [c for c in codes if c not in items]
    if missing:
        raise ResetError(f"Artikel nicht in ERPNext gefunden: {', '.join(missing)}")
    if client.get_doc("Warehouse", cfg["lager"]) is None:
        raise ResetError(f"Lager „{cfg['lager']}“ nicht in ERPNext gefunden.")
    bins = client.get_list("Bin", [["item_code", "in", codes]],
                           ["item_code", "warehouse", "actual_qty", "valuation_rate"], 0)
    here = {b["item_code"]: b for b in bins if b["warehouse"] == cfg["lager"]}
    lines = []
    for code, qty in cfg["bestaende"].items():
        item, stock = items[code], here.get(code, {})
        if abs(_num(stock.get("actual_qty")) - qty) <= TOLERANCE:
            continue
        rate = next((_num(v) for v in (stock.get("valuation_rate"), item.get("valuation_rate"),
                                       item.get("last_purchase_rate"), item.get("standard_rate")) if _num(v) > 0), 0)
        if qty and not rate:
            raise ResetError(f"{code} hat in ERPNext keinen Preis, der Bestand lässt sich nicht bewerten.")
        lines.append({"item_code": code, "item_name": item["item_name"], "uom": item["stock_uom"],
                      "alt": _num(stock.get("actual_qty")), "qty": float(qty), "rate": rate})
    other = [f"{b['item_code']}: {_num(b['actual_qty']):g} in {b['warehouse']}"
             for b in bins if b["warehouse"] != cfg["lager"] and abs(_num(b["actual_qty"])) > TOLERANCE]
    return lines, other


def booking_time(cfg: dict[str, Any]) -> datetime:
    """Kurz vor der Startzeit, aber nie in der Zukunft und nach der letzten alten Lagerbuchung."""
    moment = min(cfg["start"] - timedelta(minutes=30), clock.real_now().astimezone(clock.TZ))
    day, at = moment.date().isoformat(), moment.strftime("%H:%M:%S")
    rows = client.get_list("Stock Ledger Entry", [["company", "=", cfg["firma"]], ["is_cancelled", "=", 0],
                                                  ["posting_date", ">=", day]],
                           ["voucher_type", "voucher_no", "posting_date", "posting_time"], 0)
    later = sorted({f"{r['voucher_type']} {r['voucher_no']} ({r['posting_date']})" for r in rows
                    if str(r["posting_date"]) > day or str(r["posting_time"]).zfill(8 if "." not in str(
                        r["posting_time"]) else 15) > at})
    if later:
        raise ResetError("Diese Lagerbelege liegen nach dem Zeitpunkt der Einrichtung "
                         f"({day} {at}):\n  " + "\n  ".join(later[:20]) +
                         "\nBitte in evaluation/ausgangszustand.yaml einen späteren Start eintragen.")
    return moment


def choose_contra_account(cfg: dict[str, Any], yes: bool) -> str:
    if cfg.get("gegenkonto"):
        return cfg["gegenkonto"]
    rows = client.get_list("Account", [["company", "=", cfg["firma"]], ["root_type", "=", "Equity"],
                                       ["is_group", "=", 0], ["disabled", "=", 0]], ["name"], 0)
    names = sorted(r["name"] for r in rows)
    if len(names) == 1:
        return names[0]
    if not names or yes:
        raise ResetError("Bitte in evaluation/ausgangszustand.yaml ein gegenkonto für die Einzahlung eintragen.")
    print("\nGegenkonto für die Einzahlung:")
    for number, name in enumerate(names, 1):
        print(f"  {number}  {name}")
    answer = input("Nummer: ").strip()
    if not answer.isdigit() or not 1 <= int(answer) <= len(names):
        raise ResetError("Keine gültige Nummer. Es wurde nichts geändert.")
    return names[int(answer) - 1]


def prepare_forecast(cfg: dict[str, Any]) -> list[str]:
    """Fehlende Wochenprognosen einmal berechnen (Uhr steht dabei kurz vor der Startzeit)."""
    from autonomy.forecast_job import run_due_forecasts
    from policy.loader import load_rules
    items = sorted(load_rules()["supply"]["max_stock_coverage_days"])
    results = run_due_forecasts(cfg["firma"], items)
    return [f"{item}: {results.get(item, 'nicht berechnet (Not-Aus aktiv?)')}" for item in items
            if results.get(item) not in ("current", "refreshed")]


def setup(cfg: dict[str, Any], yes: bool = False, renew: bool = False) -> None:
    check_environment()
    old = load_baseline()
    if old and not renew:
        raise ResetError("Der Ausgangszustand ist schon eingerichtet. Zurücksetzen: python -m evaluation.reset\n"
                         "Wirklich neu einrichten: python -m evaluation.reset setup --neu")
    if old:
        left = new_documents(old, _plain({"belege": read_documents()}))
        if left:
            raise ResetError(f"Es gibt noch {len(left)} Testbelege. Zuerst: python -m evaluation.reset")

    start, day = cfg["start"], cfg["start"].date()
    print("Lese ERPNext (ändert noch nichts) ...")
    moment = booking_time(cfg)
    lines, other = stock_lines(cfg)
    orders = open_orders(cfg) if cfg["alte_bestellungen_schliessen"] else []
    years = client.get_list("Fiscal Year", [["year_start_date", "<=", day.isoformat()],
                                            ["year_end_date", ">=", day.isoformat()]], ["name"], 0)
    deposit = _num(cfg.get("einzahlung"))
    if deposit and client.get_list("Journal Entry", [["user_remark", "=", MARKER], ["docstatus", "=", 1]],
                                   ["name"], 1):
        deposit = 0
        print("  Die Einzahlung ist schon gebucht.")
    contra = choose_contra_account(cfg, yes) if deposit else None

    print(f"\nDas wird EINMALIG geändert (Buchungsdatum {moment:%d.%m.%Y %H:%M}):")
    if not years:
        print(f"  Geschäftsjahr {day.year} anlegen")
    for line in lines:
        print(f"  Bestand {line['item_code']} {line['item_name']}: {line['alt']:g} -> {line['qty']:g} {line['uom']}")
    if deposit:
        print(f"  Einzahlung {deposit:g} EUR auf {cfg['bankkonto']}, Gegenkonto {contra}")
    print(f"  {len(orders)} alte offene Bestellungen auf „Closed“ setzen")
    print("  Alle noch wartenden Wiedervorlagen und Meldungen in Supabase beenden")
    print(f"  Uhr für ALLE auf {start:%d.%m.%Y %H:%M} stellen, Tempo {cfg['tempo']}")
    if other:
        print("\n  ! Diese Rohstoffe liegen in anderen Lagern und bleiben dort (die 30-Tage-Regel zählt sie mit):")
        for text in other:
            print(f"    {text}")
    confirm("Ist ein Backup gemacht und testet gerade niemand? Dann einrichten", yes)

    if not years:
        client.create_doc("Fiscal Year", {"year": str(day.year), "year_start_date": f"{day.year}-01-01",
                                          "year_end_date": f"{day.year}-12-31"})
        print("  ok  Geschäftsjahr")
    for order in orders:
        client.call_method("erpnext.buying.doctype.purchase_order.purchase_order.update_status",
                           {"status": "Closed", "name": order["name"]})
    still_open = {o["name"] for o in open_orders(cfg)} & {o["name"] for o in orders}
    if still_open:
        raise ResetError(f"Nicht geschlossen: {', '.join(sorted(still_open))}")
    print(f"  ok  {len(orders)} Bestellungen geschlossen")

    company = client.get_doc("Company", cfg["firma"]) or {}
    posting = {"company": cfg["firma"], "posting_date": moment.date().isoformat()}
    if lines:
        doc = client.create_doc("Stock Reconciliation", {
            **posting, "purpose": "Stock Reconciliation", "set_posting_time": 1,
            "posting_time": moment.strftime("%H:%M:%S"),
            "expense_account": company.get("stock_adjustment_account"), "cost_center": company.get("cost_center"),
            "items": [{"item_code": l["item_code"], "warehouse": cfg["lager"], "qty": l["qty"],
                       "valuation_rate": l["rate"]} for l in lines]})
        client.submit_doc("Stock Reconciliation", doc["name"])
        print(f"  ok  Bestände ({doc['name']})")
    if deposit:
        doc = client.create_doc("Journal Entry", {
            **posting, "voucher_type": "Journal Entry", "user_remark": MARKER,
            "accounts": [{"account": cfg["bankkonto"], "debit_in_account_currency": deposit},
                         {"account": contra, "credit_in_account_currency": deposit}]})
        client.submit_doc("Journal Entry", doc["name"])
        print(f"  ok  Einzahlung ({doc['name']})")

    clean_queues()
    set_clock(start - timedelta(hours=1), cfg["tempo"], paused=True)
    problems = prepare_forecast(cfg)
    if problems:
        print("\n  ! Prognose fehlt, die 30-Tage-Regel kann diese Artikel dann nicht prüfen:")
        for text in problems:
            print(f"    {text}")
        confirm("Trotzdem ohne diese Prognosen weitermachen", False)

    lines, _ = stock_lines(cfg)
    if lines:
        raise ResetError("Die Bestände stimmen noch nicht: " + ", ".join(l["item_code"] for l in lines) +
                         ". In ERPNext prüfen und setup noch einmal starten.")
    state = read_state(cfg, start)
    restore_forecast(cfg, start, state["prognose"])
    save_baseline({"firma": cfg["firma"], "start": start.isoformat(), "tempo": cfg["tempo"],
                   **state, "datenbank": read_database()})
    set_clock(start, cfg["tempo"], paused=True)
    for name, value in state["finanzen"].items():
        print(f"  {name}: {value:.2f} EUR")
    show_hints()
    print("\nFERTIG. Vor jedem Test jetzt: python -m evaluation.reset")


# ------------------------------------------------------------ Aufruf

def main() -> int:
    parser = argparse.ArgumentParser(description="Ausgangszustand für die Testläufe herstellen")
    parser.add_argument("befehl", nargs="?", default="reset", choices=("reset", "setup", "check"))
    parser.add_argument("--ja", action="store_true", help="ohne Rückfrage")
    parser.add_argument("--neu", action="store_true", help="setup: den gespeicherten Stand ersetzen")
    args = parser.parse_args()

    client.TIMEOUT = 120                 # Stornieren kann länger dauern als eine Abfrage
    try:
        cfg = load_config()
        if args.befehl == "check":
            check(cfg)
            return 0
        # Dieselbe Sperre wie der Scheduler: solange das Skript läuft, arbeitet
        # kein Scheduler und niemand sonst kann gleichzeitig zurücksetzen.
        from autonomy.scheduler_lock import scheduler_lock
        for attempt in range(7):
            with scheduler_lock() as acquired:
                if acquired:
                    if args.befehl == "setup":
                        setup(cfg, args.ja, args.neu)
                    else:
                        reset(cfg, args.ja)
                    return 0
            if attempt == 0:
                print("Ein Backend oder ein anderer Reset arbeitet gerade, ich warte ...")
            time.sleep(5)
        raise ResetError("Die Sperre ist nicht frei. Andere Backends beenden und noch einmal starten.")
    except (ResetError, ERPNextError) as exc:
        print(f"\nSTOPP: {exc}")
        if isinstance(exc, ERPNextError):
            print("Ist das VPN an? Stimmen die Rechte des API-Nutzers?")
        return 1
    except KeyboardInterrupt:
        print("\nSTOPP: abgebrochen. Den Befehl einfach noch einmal starten.")
        return 1


if __name__ == "__main__":
    sys.exit(main())
