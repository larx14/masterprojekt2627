"""
Raw materials for the production: the agent checks the stock itself and,
if something is missing, starts its own purchase.

The stage material_transfer (playbooks/production.yaml) waits for the event
"materials_available". The waiting point (Agent/nodes/event_wait_node.py)
asks this module before every step of the stage:

    take_available()    enough raw materials in the warehouse for the Work
                        Orders of this run? -> the process goes on at once
    start_purchases()   something is missing -> one purchase process
                        (purchase_to_pay) per supplier, on the autonomy level
                        of the production; returns the sentence for the chat
    continue_waiting()  scheduler (autonomy/scheduler.py): continues every
                        production whose materials have arrived

The purchase is a normal process with its own chat: approvals, goods
receipt, invoice and payment work as always. The production goes on as soon
as the goods are booked into stock, it does not wait for the payment.

Nothing is bought twice: a production has at most one open purchase per
supplier (goal_key), and quantities the warehouse is already waiting for
are not ordered again.
"""

import re
import threading
from decimal import ROUND_CEILING, Decimal
from time import monotonic
from typing import Any

from Agent.playbooks import get_playbook, playbook_defaults
from Agent.tools import erpnext_client as client
from Agent.waiting import register_event_source
from Governance.scenario import with_scenario
from autonomy import kill_switch
from services.activity_service import ActivityService


EVENT = "materials_available"
WORK_ORDER = re.compile(r"\bMFG-WO-\d{4}-\d+\b", re.I)
CLOSED = ("Completed", "Stopped", "Closed", "Cancelled")
TOLERANCE = 1e-6
RETRY_SECONDS = 300         # how often a purchase that could not start is tried again


def _num(value: Any) -> float:
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def _qty(value: float) -> str:
    """7.5 -> '7.5', 25.0 -> '25' (at most three decimals)."""
    return f"{value:.3f}".rstrip("0").rstrip(".")


def _materials_text(lines: list[dict[str, Any]]) -> str:
    """'0,15 Kg Fresh Yeast, 2 Kg Butter' (chat text)."""
    return ", ".join(f"{_qty(l['missing']).replace('.', ',')} {l['uom']} {l['item_name']}".replace("  ", " ")
                     for l in lines)


# ------------------------------------------------------------ what is missing

def work_orders_of(state: dict[str, Any]) -> list[str]:
    """The Work Orders this run produces: created in this run, else named in the
    step or the message, else the last one of the process."""

    results = state.get("step_results") or {}
    names = []
    for step in state.get("plan") or []:
        record = results.get(step.get("id")) or {}
        result = record.get("result")
        if record.get("status") == "completed" and isinstance(result, dict) and result.get("doctype") == "Work Order":
            names.append(result.get("name"))

    plan, index = state.get("plan") or [], state.get("current_step") or 0
    step = plan[index] if 0 <= index < len(plan) else {}
    names += [n.upper() for n in WORK_ORDER.findall(step.get("description") or "")]
    names = names or [n.upper() for n in WORK_ORDER.findall(state.get("instruction") or "")]
    names = names or [((state.get("documents") or {}).get("Work Order") or {}).get("name")]
    return list(dict.fromkeys(n for n in names if n))


def missing_materials(work_orders: list[str]) -> list[dict[str, Any]]:
    """Raw materials that are not in the warehouse for these Work Orders:
    [{item_code, item_name, uom, required, in_stock, missing}]."""

    default = playbook_defaults(get_playbook("production")).get("source_warehouse")
    need: dict[tuple[str, str], float] = {}
    for name in work_orders:
        doc = client.get_doc("Work Order", name) or {}
        if doc.get("docstatus") != 1 or doc.get("status") in CLOSED:
            continue
        for row in doc.get("required_items") or []:
            still_open = _num(row.get("required_qty")) - _num(row.get("transferred_qty"))
            if row.get("item_code") and still_open > TOLERANCE:
                key = (row["item_code"], row.get("source_warehouse") or doc.get("source_warehouse") or default)
                need[key] = need.get(key, 0.0) + still_open
    if not need:
        return []

    codes = sorted({code for code, _ in need})
    stock = {(row.get("item_code"), row.get("warehouse")): _num(row.get("actual_qty"))
             for row in client.get_list("Bin", [["item_code", "in", codes]],
                                        ["item_code", "warehouse", "actual_qty"], 0)}
    items = {row.get("name"): row for row in client.get_list(
        "Item", [["name", "in", codes]], ["name", "item_name", "stock_uom"], 0)}

    missing: dict[str, dict[str, Any]] = {}
    for (code, warehouse), required in need.items():
        in_stock = stock.get((code, warehouse), 0.0)
        if required - in_stock <= TOLERANCE:
            continue
        line = missing.setdefault(code, {
            "item_code": code, "item_name": (items.get(code) or {}).get("item_name") or code,
            "uom": (items.get(code) or {}).get("stock_uom") or "",
            "required": 0.0, "in_stock": 0.0, "missing": 0.0})
        line["required"] = round(line["required"] + required, 6)
        line["in_stock"] = round(line["in_stock"] + in_stock, 6)
        line["missing"] = round(line["missing"] + required - in_stock, 6)
    return list(missing.values())


def _on_the_way(codes: set[str]) -> tuple[dict[str, float], list[str]]:
    """What the warehouse is waiting for right now: ({item_code: quantity}, Purchase Orders)."""
    from services import warehouse_service

    expected: dict[str, float] = {}
    orders = []
    for order in warehouse_service.inbound():
        for item in order.get("items") or []:
            open_qty = _num(item.get("qty")) - _num(item.get("done"))
            if item.get("item_code") in codes and open_qty > 0:
                expected[item["item_code"]] = expected.get(item["item_code"], 0.0) + open_qty
                orders.append(order["name"])
    return expected, list(dict.fromkeys(orders))


# ------------------------------------------------------------ what to buy

def _whole_packages(qty: float, size: Any) -> float:
    """Suppliers only sell whole packages (0.15 kg yeast -> 1 pack = 0.5 kg)."""
    qty, size = Decimal(str(qty)), Decimal(str(size or 0))
    if size <= 0:
        return float(qty)
    return float((qty / size).to_integral_value(rounding=ROUND_CEILING) * size)


def purchase_plan(missing: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """
    One purchase per supplier: [{"supplier", "lines": [{..., "qty"}]}].

    The company rules of purchase_to_pay.yaml: the cheapest supplier whose
    minimum order the quantity reaches, else the cheapest; whole packages;
    the order as a whole reaches the minimum order value of the supplier.
    """
    from Agent.tools.buying_tools import buying_options

    groups: dict[str, dict[str, Any]] = {}
    for line in missing:
        option = next((o for o in buying_options(line["item_code"]) if o["item_code"] == line["item_code"]), {})
        size = (option.get("packaging") or {}).get("size")
        qty = _whole_packages(line["missing"], size)
        offers = option.get("offers") or []
        offer = next((o for o in offers if qty >= _num(o.get("minimum_order_qty"))), offers[0] if offers else {})
        group = groups.setdefault(offer.get("supplier") or "", {
            "supplier": offer.get("supplier"), "minimum": _num(offer.get("minimum_order_value")), "lines": []})
        group["lines"].append({**line, "qty": qty, "size": size, "rate": _num(offer.get("rate"))})

    for group in groups.values():
        value = sum(line["qty"] * line["rate"] for line in group["lines"])
        first = group["lines"][0]
        if value < group["minimum"] and first["rate"] > 0:
            extra = (group["minimum"] - value) / first["rate"]
            first["qty"] = _whole_packages(round(first["qty"] + extra, 6), first["size"])
    return list(groups.values())


def purchase_message(work_orders: list[str], supplier: str | None, lines: list[dict[str, Any]]) -> str:
    """The order for the purchase process (first message in its chat)."""
    items = "\n".join(f"- {_qty(l['qty'])} {l['uom']} {l['item_code']} {l['item_name']}" for l in lines)
    return (f"🏭 Automatisch gestartet: Für die Produktion ({', '.join(work_orders)}) fehlen Rohstoffe.\n"
            f"Beschaffe{f' bei {supplier}' if supplier else ''}:\n{items}\n"
            "Bestelle genau diese Mengen (ganze Packungen und Mindestbestellwert sind schon berücksichtigt) "
            "und führe den Einkauf komplett durch, von der Materialanforderung bis zur Zahlung.")


# ------------------------------------------------------------ own purchase processes

def _goal_prefix(process_id: str) -> str:
    return f"materials:{process_id}:"


def _hand_over(purchase_id: str, message: str, process_id: str) -> str:
    from services.process_trigger import deliver
    from services.trigger_context import build_trigger_context
    return deliver(purchase_id, message, trigger_context=build_trigger_context(
        "goal", event_type="materials_missing", event_id=f"materials:{process_id}"[:200],
        channel="production"))


def _started(purchase_id: str) -> bool:
    from services.chat_service import ChatService
    return bool(ChatService.get_messages(purchase_id))


def _received(purchase_id: str) -> bool:
    """The goods of this purchase are booked into stock (it is over for the production)."""
    from services.agent_service import AgentService
    receipt = (AgentService.state_of(purchase_id).get("documents") or {}).get("Purchase Receipt") or {}
    return receipt.get("docstatus") == 1


def _ended(purchase_id: str) -> bool:
    """The purchase neither works nor waits any more (e.g. the employee cancelled it)."""
    from services.agent_service import AgentService
    return not ActivityService.is_running(purchase_id) and AgentService.pending_interrupt(purchase_id) is None


def _purchase(state: dict[str, Any], work_orders: list[str], group: dict[str, Any]) -> tuple[str, str]:
    """(name of the purchase process, "started" | "running" | "ended").
    One open purchase per production and supplier."""
    from services.process_service import ProcessService

    process_id, supplier, lines = state["process_id"], group["supplier"], group["lines"]
    # In a test run (T01 ...) the purchase belongs to the same test case
    name = with_scenario(state.get("scenario_id"), f"Einkauf: {', '.join(l['item_name'] for l in lines)}")[:80]
    parent = (state.get("process_context") or {}).get("name") or process_id
    goal_key = f"{_goal_prefix(process_id)}{supplier or '-'}"[:500]

    def claim_process():
        return ProcessService.create_goal_process(
            process_name=name,
            goal_key=goal_key,
            description=(f"Automatisch gestartet vom Prozess „{parent}“: Rohstoffe für {', '.join(work_orders)}"
                         f"{f', Lieferant {supplier}' if supplier else ''}."),
            autonomy_level=state.get("autonomy_level") or "L1",
        )

    claim = claim_process()
    if not claim.created and _received(claim.process_id):
        ProcessService.close_goals(goal_key)     # delivered, but it was not enough: buy the rest
        claim = claim_process()
    if not claim.created and _started(claim.process_id):
        return name, "ended" if _ended(claim.process_id) else "running"
    _hand_over(claim.process_id, purchase_message(work_orders, supplier, lines), process_id)
    return name, "started"


PURCHASE_TEXTS = {
    "started": ("Ich habe den Einkauf dafür selbst gestartet: {names} "
                "(eigener Prozess in der Liste, dort siehst du auch mögliche Freigaben)."),
    "running": "Der Einkauf dafür läuft schon: {names}.",
    "ended": "Der Einkauf dafür ist beendet, ohne dass Ware gekommen ist: {names}. Schau bitte dort nach.",
}


def start_purchases(state: dict[str, Any], stage: dict[str, Any] | None = None) -> str:
    """Buys what is missing (once) and returns the sentence for the chat."""

    work_orders = work_orders_of(state)
    missing = missing_materials(work_orders)
    if not missing:
        return ""
    text = f"Für die Produktion fehlt noch Material: {_materials_text(missing)}."

    expected, orders = _on_the_way({line["item_code"] for line in missing})
    to_buy = [{**line, "missing": round(line["missing"] - expected.get(line["item_code"], 0.0), 6)}
              for line in missing]
    to_buy = [line for line in to_buy if line["missing"] > TOLERANCE]
    if not to_buy:
        return f"{text} Es ist schon bestellt ({', '.join(orders)})."
    if not state.get("process_id"):
        return text
    if kill_switch.is_stopped():
        return text + " Der Agent ist gerade angehalten; ich kaufe es ein, sobald er wieder läuft."

    purchases: dict[str, list[str]] = {}
    for group in purchase_plan(to_buy):
        name, status = _purchase(state, work_orders, group)
        purchases.setdefault(status, []).append(
            f"„{name}“" + (f" bei {group['supplier']}" if group["supplier"] else ""))
    return " ".join([text, *(PURCHASE_TEXTS[status].format(names=" und ".join(names))
                             for status, names in purchases.items())])


# ------------------------------------------------------------ waiting point

def take_available(state: dict[str, Any], stage: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """Event source of the waiting point: None as long as raw materials are missing."""

    work_orders = work_orders_of(state)
    if missing_materials(work_orders):
        return None
    return {"text": "Das Material ist im Lager.", "source": "stock", "event_data": {"work_orders": work_orders}}


register_event_source(EVENT, take_available, explain=start_purchases)


# ------------------------------------------------------------ scheduler

def _run_in_background(process_id: str, event: str, value: dict[str, Any], announcement: str) -> None:
    from services.chat_service import ChatService
    threading.Thread(target=ChatService.run_event, args=(process_id, event, value, announcement),
                     daemon=True).start()


_runner = _run_in_background
_last_try: dict[str, float] = {}


def _retry_purchase(process_id: str, state: dict[str, Any]) -> None:
    """A purchase that could not start (emergency stop, ERPNext not reachable): try again."""
    from services.process_service import ProcessService

    if monotonic() - _last_try.get(process_id, -RETRY_SECONDS) < RETRY_SECONDS:
        return
    _last_try[process_id] = monotonic()
    if not any(_started(pid) for pid in ProcessService.open_goals(_goal_prefix(process_id))):
        start_purchases(state)


def _continue(process_id: str) -> bool:
    """Continues one waiting production if its raw materials are in stock now."""
    from services.agent_service import AgentService
    from services.process_service import ProcessService

    state = AgentService.state_of(process_id)
    answer = take_available(state)
    if answer is None:
        _retry_purchase(process_id, state)
        return False

    # Exactly one run per process (chat message, scheduler of another round)
    if not ActivityService.try_start(process_id, "Material ist da …"):
        return False
    try:
        if not AgentService.waits_for(process_id, EVENT):
            ActivityService.finish(process_id, AgentService.pending_wait(process_id))
            return False
        ProcessService.close_goals(_goal_prefix(process_id))
        names = ", ".join(answer["event_data"]["work_orders"])
        _runner(process_id, EVENT, answer,
                f"📦 Das Material für {names} ist im Lager. Ich mache mit der Produktion weiter.")
        return True
    except Exception:
        ActivityService.finish(process_id)       # known again at the next look (checkpointer)
        raise


def continue_waiting() -> int:
    """Continues every production whose raw materials are in stock now (scheduler)."""
    from services.warehouse_service import waiting_processes

    continued = 0
    for process_id in waiting_processes(EVENT):
        try:
            continued += _continue(process_id)
        except Exception as exc:                 # one process must not stop the others
            print(f"material supply {process_id}: {type(exc).__name__}: {exc}")
    return continued
