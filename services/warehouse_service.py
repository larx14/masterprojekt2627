"""
Warehouse UI (Lager, frontend/lager.*): the warehouse reports goods in and out
instead of the chat ("Ware ist eingetroffen", "Ware ist raus").

    inbound()                         orders whose process WAITS for the goods right now
    outbound()                        orders whose process WAITS for the shipment right now
    report(direction, document, …)    "Eingang/Ausgang freigeben" -> message to the
                                      process of the order; the agent books the
                                      Purchase Receipt / Delivery Note with exactly
                                      these quantities.

The UI never writes ERPNext documents itself. If the process is busy or waits
for an approval, the message waits (status pending) and the scheduler delivers
it later (deliver_pending). Table public.warehouse_events (sql/011).
"""

import json
import threading
from datetime import datetime, timezone
from typing import Any

from Agent.tools import erpnext_client as client
from services import process_documents, process_trigger
from services.trigger_context import TriggerContext, build_trigger_context
from services.cache import clear_all, pmap, ttl_cache

DIRECTIONS = {
    "in": {"doctype": "Purchase Order", "party": "supplier", "date": "schedule_date", "event": "goods_received",
           "done": "received_qty", "percent": "per_received",
           "status": ["To Receive and Bill", "To Receive"]},
    "out": {"doctype": "Sales Order", "party": "customer", "date": "delivery_date", "event": "goods_delivered",
            "done": "delivered_qty", "percent": "per_delivered",
            "status": ["To Deliver and Bill", "To Deliver"]},
}
COLUMNS = ("id", "process_id", "direction", "document", "items", "note", "message", "status", "created_at")
MAX_NOTE = 300


class WarehouseError(ValueError):
    """Wrong input of the warehouse user (HTTP 400)."""


# ============================================================ store

def _row(values) -> dict[str, Any]:
    row = dict(zip(COLUMNS, values))
    if isinstance(row.get("items"), str):
        row["items"] = json.loads(row["items"])
    for key in ("id", "process_id"):
        if row.get(key) is not None:
            row[key] = str(row[key])
    if isinstance(row.get("created_at"), datetime):
        row["created_at"] = row["created_at"].isoformat()
    return row


class PostgresBackend:

    def _db(self):
        from config.db_connection import db
        return db

    def add(self, process_id, direction, document, items, note, message, status) -> str:
        rows = self._db().execute(
            "INSERT INTO public.warehouse_events (process_id, direction, document, items, note, message, status) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id",
            (process_id, direction, document, json.dumps(items), note, message, status))
        return str(rows[0][0])

    def set_status(self, event_id, status) -> None:
        self._db().execute("UPDATE public.warehouse_events SET status = %s WHERE id = %s", (status, int(event_id)))

    def of_documents(self, documents) -> list[dict[str, Any]]:
        if not documents:
            return []
        rows = self._db().execute(
            f"SELECT {', '.join(COLUMNS)} FROM public.warehouse_events WHERE document = ANY(%s) "
            "ORDER BY created_at DESC LIMIT 300", (list(documents),))
        return [_row(r) for r in rows or []]

    def pending(self) -> list[dict[str, Any]]:
        rows = self._db().execute(
            f"SELECT {', '.join(COLUMNS)} FROM public.warehouse_events WHERE status = 'pending' ORDER BY id")
        return [_row(r) for r in rows or []]


class MemoryBackend:

    def __init__(self):
        self.rows: dict[str, dict[str, Any]] = {}

    def add(self, process_id, direction, document, items, note, message, status):
        event_id = str(len(self.rows) + 1)
        self.rows[event_id] = {"id": event_id, "process_id": process_id, "direction": direction,
                               "document": document, "items": json.loads(json.dumps(items)), "note": note,
                               "message": message, "status": status,
                               "created_at": datetime.now(timezone.utc).isoformat()}
        return event_id

    def set_status(self, event_id, status):
        self.rows[str(event_id)]["status"] = status

    def of_documents(self, documents):
        return [dict(r) for r in reversed(list(self.rows.values())) if r["document"] in documents]

    def pending(self):
        return [dict(r) for r in self.rows.values() if r["status"] == "pending"]


_backend = PostgresBackend()


def set_backend(backend) -> None:
    global _backend
    _backend = backend


def get_backend():
    return _backend


# ============================================================ lists

def waiting_processes(event: str) -> list[str]:
    """Processes whose run is paused at the waiting point for this event
    (goods_received / goods_delivered, services/material_supply.py:
    materials_available). In memory after the first look."""
    from services.agent_service import AgentService
    from services.process_service import ProcessService

    ids = [str(row[0]) for row in ProcessService.get_all_processes()]

    def waits(process_id: str) -> bool:
        try:
            waiting = AgentService.activity(process_id).get("waiting") or {}
        except Exception:
            return False
        return waiting.get("event") == event

    return [pid for pid, yes in zip(ids, pmap(waits, ids)) if yes]


def _orders(direction: str) -> list[dict[str, Any]]:
    """Only what is waiting right now: orders whose process waits for exactly
    this goods movement - not every open order in ERPNext."""
    cfg = DIRECTIONS[direction]

    def load(process_id: str) -> dict[str, Any] | None:
        name = process_documents.documents_of(process_id).get(cfg["doctype"])
        doc = client.get_doc(cfg["doctype"], name) if name else None
        if not isinstance(doc, dict) or doc.get("docstatus") != 1:
            return None
        return {
            "name": doc["name"],
            "party": doc.get(cfg["party"]),
            "date": doc.get(cfg["date"]),
            "percent": round(float(doc.get(cfg["percent"]) or 0)),
            "items": [{"item_code": i.get("item_code"), "item_name": i.get("item_name"), "uom": i.get("uom"),
                       "qty": float(i.get("qty") or 0), "done": float(i.get(cfg["done"]) or 0)}
                      for i in doc.get("items") or []],
            "process_id": process_id,
        }

    orders = [o for o in pmap(load, waiting_processes(cfg["event"])) if o]
    try:
        events = _backend.of_documents([o["name"] for o in orders])
    except Exception:                            # sql/011 not run yet: show the orders anyway
        events = []
    for order in orders:
        last = next((e for e in events if e["document"] == order["name"]), None)
        order["last_report"] = {k: last[k] for k in ("status", "created_at", "items")} if last else None
    return sorted(orders, key=lambda o: str(o.get("date") or "9999"))


@ttl_cache(10)
def inbound() -> list[dict[str, Any]]:
    return _orders("in")


@ttl_cache(10)
def outbound() -> list[dict[str, Any]]:
    return _orders("out")


# ============================================================ report
#
# The process normally waits at "goods_received" / "goods_delivered" (playbooks,
# source: warehouse, manual: false): the report CONTINUES that waiting run, like
# the invoice e-mail continues the invoice wait (the chat cannot confirm it).
# If the process does not wait there, it gets the report as a new message.

def _run_in_background(process_id: str, event: str, value: dict[str, Any], announcement: str) -> None:
    from services.chat_service import ChatService
    threading.Thread(target=ChatService.run_event, args=(process_id, event, value, announcement),
                     daemon=True).start()


_runner = _run_in_background


def set_runner(runner) -> None:
    global _runner
    _runner = runner


def _announcement(direction: str, document: str, items: list[dict[str, Any]]) -> str:
    what = ", ".join(f"{i['qty']:g} {i.get('uom') or ''} {i.get('item_name') or i['item_code']}".replace("  ", " ")
                     for i in items)
    if direction == "in":
        return f"📥 Das Lager hat den Wareneingang zu {document} freigegeben: {what}. Ich buche ihn jetzt."
    return f"📤 Das Lager hat den Warenausgang zu {document} freigegeben: {what}. Ich buche den Lieferschein jetzt."


def _context(event_id: Any, direction: str | None, document: str | None) -> TriggerContext:
    """docs/autonomy_integration.md: trigger context of a warehouse report, set
    on the server. The id of the stored report keeps it stable when it is
    delivered later. The warehouse page has no login yet: actor_id is empty."""
    event_type = DIRECTIONS[direction]["event"] if direction in DIRECTIONS else "warehouse_report"
    return build_trigger_context(
        "web", event_type=event_type,
        event_id=f"warehouse-event:{event_id}:{document or '-'}"[:200],
        channel="warehouse_portal", actor_role="warehouse_employee")


def _deliver(process_id: str, message: str, direction: str | None = None,
             document: str | None = None, items: list | None = None,
             context: TriggerContext | None = None) -> str:
    context = context or _context("-", direction, document)
    try:
        if direction:
            from services.activity_service import ActivityService
            from services.agent_service import AgentService
            event = DIRECTIONS[direction]["event"]
            if not ActivityService.try_start(process_id, "Lager …"):
                return "busy"
            try:
                waiting = AgentService.waits_for(process_id, event)
            except Exception:
                waiting = False
            if waiting:
                _runner(process_id, event, {"text": message, "source": "warehouse",
                                            "event_data": {"document": document, "items": items},
                                            "trigger_context": context.model_dump(mode="json")},
                        _announcement(direction, document, items or []))
                return "delivered"
            ActivityService.finish(process_id)
        return process_trigger.deliver(process_id, message, trigger_context=context)
    except Exception as exc:
        if type(exc).__name__ == "ForeignKeyViolation" and "process_id" in str(exc):
            return "gone"                        # the process was deleted
        print(f"warehouse: deliver failed: {type(exc).__name__}: {exc}")
        return "busy"


def report(direction: str, document: str, items: Any, note: Any = "") -> dict[str, Any]:
    """Goods received (in) or shipped (out) for one order, with the quantities."""
    if direction not in DIRECTIONS:
        raise WarehouseError("Richtung muss 'in' oder 'out' sein.")
    cfg = DIRECTIONS[direction]
    doc = client.get_doc(cfg["doctype"], document)
    if not isinstance(doc, dict) or doc.get("docstatus") != 1:
        raise WarehouseError(f"{document} gibt es nicht oder ist nicht gebucht.")
    process_id = process_documents.find_process(cfg["doctype"], document)
    if not process_id:
        raise WarehouseError(f"Zu {document} gibt es keinen Agenten-Prozess – bitte direkt in ERPNext buchen.")

    lines = {i.get("item_code"): i for i in doc.get("items") or []}
    booked = []
    for entry in items or []:
        code, qty = (entry or {}).get("item_code"), (entry or {}).get("qty")
        if code not in lines:
            raise WarehouseError(f"Artikel {code} ist nicht in {document}.")
        if not isinstance(qty, (int, float)) or isinstance(qty, bool) or qty < 0:
            raise WarehouseError(f"{code}: Menge muss eine Zahl ≥ 0 sein.")
        line = lines[code]
        open_qty = float(line.get("qty") or 0) - float(line.get(cfg["done"]) or 0)
        if qty > open_qty + 1e-9:
            raise WarehouseError(f"{code}: höchstens {open_qty:g} {line.get('uom') or ''} offen.")
        if qty > 0:
            booked.append({"item_code": code, "item_name": line.get("item_name"), "qty": float(qty),
                           "uom": line.get("uom"), "open": open_qty})
    if not booked:
        raise WarehouseError("Bitte bei mindestens einem Artikel eine Menge > 0 eintragen.")

    complete = all(abs(b["qty"] - b["open"]) < 1e-9 for b in booked) and len(booked) == len(
        [l for l in lines.values() if float(l.get("qty") or 0) - float(l.get(cfg["done"]) or 0) > 1e-9])
    note_text = " ".join(str(note or "").split())[:MAX_NOTE]
    lines_text = "\n".join(f"- {b['qty']:g} {b['uom'] or ''} {b['item_code']} {b['item_name'] or ''}"
                           + ("" if abs(b["qty"] - b["open"]) < 1e-9 else f" (offen waren {b['open']:g})")
                           for b in booked)
    if direction == "in":
        message = (f"📥 Lager meldet Wareneingang zur Bestellung {document} ({doc.get('supplier')}), "
                   f"{'vollständig' if complete else 'TEILLIEFERUNG'}:\n{lines_text}\n"
                   "Buche den Wareneingang (Purchase Receipt) mit genau diesen Mengen.")
    else:
        message = (f"📤 Lager meldet Warenausgang zum Kundenauftrag {document} ({doc.get('customer')}), "
                   f"{'vollständig' if complete else 'TEILLIEFERUNG'}:\n{lines_text}\n"
                   "Buche den Lieferschein (Delivery Note) mit genau diesen Mengen.")
    if note_text:
        message += f"\nNotiz des Lagers (Information): „{note_text}“"

    waiting = [e for e in _backend.pending() if e["process_id"] == process_id]
    event_id = _backend.add(process_id, direction, document, booked, note_text, message, "pending")
    clear_all()                                  # the lists show the report at once
    outcome = "busy" if waiting else _deliver(process_id, message, direction, document, booked,
                                              _context(event_id, direction, document))
    if outcome == "delivered":
        _backend.set_status(event_id, "delivered")
    texts = {"delivered": "An den Agenten übergeben – er bucht es jetzt.",
             "busy": "Der Agent ist beschäftigt – die Meldung wird gleich zugestellt.",
             "waiting_review": "Beim Prozess wartet eine Freigabe – die Meldung wird danach zugestellt."}
    return {"event_id": event_id, "delivery": outcome, "message": texts.get(outcome, outcome),
            "complete": complete, "items": booked}


def deliver_pending() -> int:
    """Waiting warehouse messages: oldest first, one per process and round (scheduler)."""
    delivered, seen = 0, set()
    for event in sorted(_backend.pending(), key=lambda e: int(e["id"])):
        if event["process_id"] in seen:
            continue
        seen.add(event["process_id"])
        outcome = _deliver(event["process_id"], event["message"], event.get("direction"), event.get("document"),
                           event.get("items"),
                           _context(event["id"], event.get("direction"), event.get("document")))
        if outcome == "gone":
            print(f"warehouse: process {event['process_id']} was deleted, message #{event['id']} discarded")
            _backend.set_status(event["id"], "discarded")
        elif outcome == "delivered":
            _backend.set_status(event["id"], "delivered")
            delivered += 1
    return delivered
