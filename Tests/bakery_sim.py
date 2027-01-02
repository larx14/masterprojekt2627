"""
A small bakery for tests: ERPNext, the LLM and the process list in memory.

    Bakery   the few ERPNext functions the tools use (documents, stock,
             mappings), with the same drafts as the real system: technical
             fields, posting time, calculated amounts
    Robot    plays the LLM: a fixed plan per playbook, five proposals per
             step that copy the ERPNext drafts differently (like real models)
    Office   processes and chats in memory; a process the agent starts
             itself runs after the current one pauses (like the background
             threads of the server)

Used by Tests/test_processes.py. No network, no database, no LLM.
"""

import json
import re
import uuid
from copy import deepcopy
from decimal import Decimal
from types import SimpleNamespace

from langgraph.checkpoint.memory import MemorySaver

from Agent.models import Plan, PlanStep, PreparedAction
from Agent.tools import erp_map
from Governance.rule_context import StaticSource
from services.activity_service import ActivityService


STORE, WIP = "Raw Materials Store - MP", "Bakehouse WIP - MP"
BAKEHOUSE, BRANCH = "Finished Goods Bakehouse - MP", "Borbeck Branch - MP"

PREFIX = {"Material Request": "MAT-MR", "Purchase Order": "PUR-ORD", "Purchase Receipt": "MAT-PRE",
          "Purchase Invoice": "ACC-PINV", "Payment Entry": "ACC-PAY", "Sales Order": "SAL-ORD",
          "Work Order": "MFG-WO", "Stock Entry": "MAT-STE", "Delivery Note": "MAT-DN", "Sales Invoice": "ACC-SINV"}
RECIPES = {"FG-001": {"RM-001": 0.05, "RM-004": 0.0015},          # per piece
           "FG-003": {"RM-001": 0.06, "RM-004": 0.002}}
ITEMS = {
    "FG-001": ("Wheat Roll", "Nos", None), "FG-003": ("Soft Pretzel", "Nos", None),
    "RM-001": ("Wheat Flour Type 550", "Kg", ("Bag", 25)), "RM-004": ("Fresh Yeast", "Kg", ("Pack", 0.5)),
}


class NegativeStock(Exception):
    pass


# ------------------------------------------------------------------ ERPNext

class Bakery:

    def __init__(self, stock):
        self.stock = dict(stock)                 # (item, warehouse) -> quantity
        self.docs, self.count = {}, {}
        self.created = []                        # DocTypes in order

    # ---- lists and documents
    def get_doc(self, doctype, name):
        if doctype == "BOM":
            item = name.removeprefix("BOM-")
            return {"name": name, "quantity": 1, "items": [
                {"item_code": c, "item_name": ITEMS[c][0], "stock_qty": q, "stock_uom": ITEMS[c][1]}
                for c, q in RECIPES[item].items()]}
        if doctype == "Item":
            _, unit, package = ITEMS[name]
            return {"name": name, "stock_uom": unit, "uoms": [
                {"uom": u, "conversion_factor": f} for u, f in [(unit, 1), *([package] if package else [])]]}
        return deepcopy(self.docs.get((doctype, name)))

    def get_list(self, doctype, filters, fields, limit=0):
        rows = self._rows(doctype)
        for f in filters:
            field, op, value = f[-3:]
            if len(f) == 4 or field not in (rows[0] if rows else {}):
                continue
            rows = [r for r in rows if {"=": r[field] == value, "in": op == "in" and r[field] in value}.get(op, True)]
        return deepcopy(rows)

    def _rows(self, doctype):
        if doctype == "Bin":
            return [{"item_code": c, "warehouse": w, "actual_qty": q, "projected_qty": q, "reserved_qty": 0,
                     "ordered_qty": 0} for (c, w), q in self.stock.items()]
        if doctype == "Item":
            return [{"name": c, "item_name": n, "stock_uom": u, "disabled": 0, "is_purchase_item": int(c[0] == "R"),
                     "default_bom": f"BOM-{c}" if c in RECIPES else None, "purchase_uom": p[0] if p else u,
                     "uom": p[0] if p else u, "conversion_factor": p[1] if p else 1}
                    for c, (n, u, p) in ITEMS.items()]
        if doctype == "Item Price":
            return [{"item_code": "RM-004", "price_list": "Ruhr Prices", "price_list_rate": 3.5, "buying": 1,
                     "supplier": "Ruhr Baking Supplies GmbH", "uom": "Kg"}]
        if doctype == "Price List":
            return [{"name": "Ruhr Prices"}]
        if doctype == "Supplier":
            return [{"name": "Ruhr Baking Supplies GmbH", "supplier_name": "Ruhr Baking Supplies GmbH",
                     "default_price_list": "Ruhr Prices", "minimum_order_value": 25, "disabled": 0}]
        return [d for (dt, _), d in self.docs.items() if dt == doctype]

    # ---- write
    def create_doc(self, doctype, data):
        n = self.count[doctype] = self.count.get(doctype, 0) + 1
        doc = {**deepcopy(data), "doctype": doctype, "name": f"{PREFIX[doctype]}-2026-{n:05d}", "docstatus": 0}
        if doctype == "Work Order":
            doc["required_items"] = [
                {"item_code": c, "item_name": ITEMS[c][0], "required_qty": round(q * doc["qty"], 6),
                 "transferred_qty": 0, "source_warehouse": STORE} for c, q in RECIPES[doc["production_item"]].items()]
            doc.update(status="Draft", produced_qty=0)
        for i, row in enumerate(doc.get("items") or []):
            row["name"] = f"{doc['name']}-{i + 1}"
        self.docs[(doctype, doc["name"])] = doc
        self.created.append(doctype)
        return deepcopy(doc)

    def submit_doc(self, doctype, name):
        doc = self.docs[(doctype, name)]
        if doctype in ("Stock Entry", "Delivery Note", "Purchase Receipt"):
            self._move(doctype, doc)
        doc.update(docstatus=1, status="Submitted")
        return deepcopy(doc)

    def _move(self, doctype, doc):
        for row in doc["items"]:
            source = row.get("s_warehouse") or (row.get("warehouse") if doctype == "Delivery Note" else None)
            target = row.get("t_warehouse") or (row.get("warehouse") if doctype == "Purchase Receipt" else None)
            if source:
                left = round(self.stock.get((row["item_code"], source), 0) - row["qty"], 6)
                if left < 0:
                    raise NegativeStock(f"{-left} units of {row['item_code']} needed in {source}")
                self.stock[(row["item_code"], source)] = left
            if target:
                self.stock[(row["item_code"], target)] = round(
                    self.stock.get((row["item_code"], target), 0) + row["qty"], 6)
        order = self.docs.get(("Work Order", doc.get("work_order")))
        if order and doc["purpose"] == "Manufacture":
            order["produced_qty"] += doc["fg_completed_qty"]
        elif order:
            for need in order["required_items"]:
                need["transferred_qty"] += sum(r["qty"] for r in doc["items"] if r["item_code"] == need["item_code"])

    # ---- mappings: complete drafts like ERPNext
    @staticmethod
    def _draft(doctype, items, **fields):
        return {"doctype": doctype, "docstatus": 0, "name": None, "owner": "agent@example.com", "company": "Masterprojekt",
                "posting_date": "2026-12-22", "posting_time": "18:26:00.123456", "set_posting_time": 0,
                "additional_costs": [], "total_amount": 1.234567, **fields,
                "items": [{"idx": i + 1, "basic_amount": 0.123, "parenttype": doctype, **row}
                          for i, row in enumerate(items)]}

    def call_method(self, method, data):
        assert method == erp_map.WORK_ORDER_METHOD
        order, qty = self.docs[("Work Order", data["work_order_id"])], data["qty"]
        assert order["docstatus"] == 1
        making = data["purpose"] == "Manufacture"
        rows = [{"item_code": n["item_code"], "qty": round(n["required_qty"] * qty / order["qty"], 6), "uom": "Kg",
                 "s_warehouse": WIP if making else STORE, "t_warehouse": None if making else WIP,
                 "is_finished_item": 0, "transfer_qty": 1, "basic_rate": 0.6} for n in order["required_items"]]
        if making:
            rows.append({"item_code": order["production_item"], "qty": qty, "uom": "Nos", "s_warehouse": None,
                         "t_warehouse": BAKEHOUSE, "is_finished_item": 1, "transfer_qty": qty, "basic_rate": 0.05})
        return self._draft("Stock Entry", rows, purpose=data["purpose"], stock_entry_type=data["purpose"],
                           work_order=order["name"], fg_completed_qty=qty, from_bom=1, bom_no="BOM",
                           from_warehouse=WIP if making else None, to_warehouse=BAKEHOUSE if making else WIP)

    def map_document(self, method, source_name, mapping_args=None):
        target = {"make_purchase_order": "Purchase Order", "make_purchase_receipt": "Purchase Receipt",
                  "make_purchase_invoice": "Purchase Invoice", "make_delivery_note": "Delivery Note",
                  "make_sales_invoice": "Sales Invoice", "make_stock_entry": "Stock Entry"}[method.split(".")[-1]]
        source = next(d for (_, n), d in self.docs.items() if n == source_name)
        assert source["docstatus"] == 1
        keep = ("item_code", "qty", "rate", "uom", "warehouse", "conversion_factor", "schedule_date")
        rows = [{k: r[k] for k in keep if k in r} for r in source["items"]]
        fields = {k: source[k] for k in ("supplier", "customer") if source.get(k)} | (mapping_args or {})
        if target == "Stock Entry":
            rows = [{"item_code": r["item_code"], "qty": r["qty"], "uom": "Nos", "s_warehouse": r.get("from_warehouse"),
                     "t_warehouse": r["warehouse"], "material_request": source_name, "material_request_item": r["name"],
                     "transfer_qty": r["qty"]} for r in source["items"]]
            fields = {"purpose": "Material Transfer", "stock_entry_type": "Material Transfer"}
        return self._draft(target, rows, **fields)

    def prepare_payment_entry(self, invoice_name, *, bank_account, reference_date=None, source_doctype="Purchase Invoice"):
        invoice = self.docs[(source_doctype, invoice_name)]
        amount = round(sum(r["qty"] * r["rate"] for r in invoice["items"]), 2)
        draft = self._draft("Payment Entry", [], payment_type="Pay" if invoice.get("supplier") else "Receive",
                            party=invoice.get("supplier") or invoice.get("customer"), paid_amount=amount,
                            party_type="Supplier" if invoice.get("supplier") else "Customer",
                            received_amount=amount, paid_from=bank_account, paid_to="3310 - Payables - MP",
                            paid_from_account_currency="EUR", paid_to_account_currency="EUR")
        draft["references"] = [{"reference_doctype": source_doctype, "reference_name": invoice_name,
                                "allocated_amount": amount}]
        return draft


CLIENT = ("get_list", "get_doc", "create_doc", "submit_doc", "call_method", "map_document", "prepare_payment_entry")


# ------------------------------------------------------------------ LLM

def step(sid, tool, stage, description, depends_on=(), when=None):
    return PlanStep(id=sid, tool=tool, stage=stage, description=description, depends_on=list(depends_on),
                    reason="plan", execution_condition=when)


def document(sid, stage, doctype, source=None, after=(), when=None):
    """create -> submit, with a source: map -> create -> submit"""
    steps = []
    if source:
        steps.append(step(f"{sid}_map", "erp_map_document", stage, f"Prepare the {doctype} from the {source}", after))
        after = [f"{sid}_map"]
    steps.append(step(f"{sid}_new", "erp_create", stage, f"Create the {doctype}", after, when))
    steps.append(step(f"{sid}_book", "erp_submit", stage, f"Submit the {doctype}", [f"{sid}_new"]))
    return steps


class Robot:
    """plans: {playbook_id: [PlanStep]}, answers: {step id: args or function(ctx) -> args}
    with ctx.name(step id), ctx.draft(step id), ctx.message, ctx.facts, ctx.change, ctx.sample. Without an
    answer: submit the document of the step before, or copy the draft of ERPNext."""

    def __init__(self, plans, answers):
        self.plans, self.answers = plans, answers
        self.asked = []                          # step ids the Action Preparer asked the models about

    # ---- Planner
    def with_structured_output(self, *args, **kwargs):
        return self

    def invoke(self, prompt):
        if "TOOL SPECIFICATION:" not in prompt and "AVAILABLE TOOLS:" not in prompt:
            return SimpleNamespace(content="Fertig.")                     # Responder
        playbook = re.search(r"^id: (\w+)$", prompt, re.M).group(1)
        return {"parsed": Plan(goal="done", steps=deepcopy(self.plans[playbook])), "parsing_error": None}

    # ---- Action Preparer: five models, five habits
    def batch(self, prompts, return_exceptions=False):
        def part(begin, end):
            return prompts[0].split(begin)[1].split(end)[0]

        current = json.loads(part("CURRENT PLAN STEP:", "TOOL SPECIFICATION:"))
        self.asked.append(current["id"])
        results = json.loads(part("RESULTS OF PREVIOUS STEPS:", "\n\nINVESTIGATION CONTEXT:"))
        ctx = SimpleNamespace(
            name=lambda sid: results[sid]["result"]["name"],
            draft=lambda sid: deepcopy(results[sid]["result"]["data"]),
            message=part("EMPLOYEE MESSAGE:", "BUSINESS GOAL:"),
            facts=part("KNOWN FACTS (", "EMPLOYEE CHOICES FOR"),
            change=part("CHANGE REQUESTED FOR THIS STEP", "COMPANY DEFAULTS ("))
        return [{"parsed": PreparedAction(tool=current["tool"], args=self._args(current, ctx, i),
                                          reason="r", confidence=0.9), "parsing_error": None}
                for i in range(len(prompts))]

    def _args(self, current, ctx, sample):
        own, before = self.answers.get(current["id"]), (current["depends_on"] or [None])[0]
        ctx.sample = sample                      # 0-4, to let the models disagree
        if own is not None:
            return own(ctx) if callable(own) else deepcopy(own)
        doctype = current["description"].removeprefix("Submit the ").removeprefix("Create the ")
        if current["tool"] == "erp_submit":
            return {"doctype": doctype, "name": ctx.name(before)}
        return {"doctype": doctype, "data": self._copy(ctx.draft(before), sample)}

    @staticmethod
    def _copy(draft, sample):
        """How different models copy the draft of ERPNext."""
        doctype = draft["doctype"]
        if sample % 5 == 0:
            return draft                                                  # everything, with name and docstatus
        for key in ("doctype", "name", "docstatus", "owner"):
            draft.pop(key, None)
        if sample % 5 == 1:
            draft.update(posting_time="18:26:00", set_posting_time=1)      # an old booking time
        if sample % 5 == 2:
            for key in ("posting_date", "posting_time", "set_posting_time", "additional_costs", "total_amount"):
                draft.pop(key, None)
        if sample % 5 == 3 and doctype == "Stock Entry":
            draft.update(from_warehouse=draft.get("from_warehouse") or STORE, total_amount=1.23)
        if sample % 5 == 4:
            draft["items"] = [{k: v for k, v in r.items() if v is not None} for r in draft["items"]]
        return draft


# ------------------------------------------------------------------ processes and chats

class Office:
    """The process list, the chats and the background runs in memory."""

    def __init__(self, monkeypatch, bakery, robot, level="L3"):
        from Agent.graph import build_planning_graph
        from Agent.nodes import action_preparer_node, planner_node, responder_node
        from Agent.tools import erpnext_client
        from Governance import rule_context
        from services import agent_service, material_supply, process_trigger, warehouse_service
        from services.chat_service import ChatService
        from services.process_service import GoalProcessClaim, ProcessService

        self.bakery, self.level = bakery, level
        self.processes, self.chats, self.goals, self.runs = {}, {}, {}, []

        for name in CLIENT:
            monkeypatch.setattr(erpnext_client, name, getattr(bakery, name))
        monkeypatch.setattr(planner_node, "llm", robot)
        monkeypatch.setattr(responder_node, "llm", robot)
        monkeypatch.setattr(action_preparer_node, "get_deepseek", lambda temperature=0: robot)

        graph = build_planning_graph(checkpointer=MemorySaver())
        monkeypatch.setattr(agent_service, "get_graph", lambda: graph)
        monkeypatch.setattr(agent_service, "_load_context", lambda pid: {
            "chat_history": [], **agent_service._process_fields(self.row(pid))})

        def create_goal_process(process_name, goal_key, description=None, autonomy_level="L1"):
            if goal_key in self.goals:
                return GoalProcessClaim(process_id=self.goals[goal_key], created=False)
            self.goals[goal_key] = self.new(process_name, description, autonomy_level)
            return GoalProcessClaim(process_id=self.goals[goal_key], created=True)

        def close_goals(prefix):
            self.goals = {k: v for k, v in self.goals.items() if not k.startswith(prefix)}

        for name, function in {
            "create_goal_process": create_goal_process, "close_goals": close_goals,
            "open_goals": lambda prefix: [v for k, v in self.goals.items() if k.startswith(prefix)],
            "get_all_processes": lambda: [(pid,) for pid in self.processes],
        }.items():
            monkeypatch.setattr(ProcessService, name, staticmethod(function))
        monkeypatch.setattr(ChatService, "save_message", staticmethod(
            lambda pid, role, text: self.chats[pid].append((role, text))))
        monkeypatch.setattr(ChatService, "get_messages", staticmethod(lambda pid: self.chats[pid]))

        # Background threads of the server: run one after the other (work)
        def later(function, *args, **kwargs):
            self.runs.append(lambda: function(*args, **kwargs))

        monkeypatch.setattr(process_trigger, "_runner", lambda pid, text, context: later(
            ChatService.run_agent, pid, text, new_run=True, trigger_context=context))
        for module in (material_supply, warehouse_service):
            monkeypatch.setattr(module, "_runner", lambda *args: later(ChatService.run_event, *args))

        rule_context.set_source(_Rules(bakery))

    def new(self, name, description=None, level=None):
        pid = str(uuid.uuid4())
        self.processes[pid] = {"name": name, "description": description, "level": level or self.level}
        self.chats[pid] = []
        return pid

    def row(self, pid):
        """Like ProcessService.get_process."""
        p = self.processes[pid]
        return (pid, p["name"], p["description"], "ACTIVE", None, p["level"], "human")

    def work(self):
        """Everything the server does in the background until all processes wait."""
        from services.cache import clear_all
        while self.runs:
            clear_all()
            self.runs.pop(0)()
        clear_all()

    def say(self, pid, text):
        """A message in the chat, like POST /processes/{id}/messages."""
        from services.chat_service import ChatService
        ActivityService.start(pid)
        ChatService.save_message(pid, "user", text)
        ChatService.run_agent(pid, text)
        self.work()
        return self.last(pid)

    def warehouse(self, direction, name):
        """The warehouse page releases an order completely."""
        from services import warehouse_service
        orders = {o["name"]: o for o in getattr(warehouse_service, f"{direction}bound")()}
        items = [{"item_code": i["item_code"], "qty": i["qty"]} for i in orders[name]["items"]]
        result = warehouse_service.report(direction, name, items)
        self.work()
        return result

    def scheduler(self):
        """One round of the scheduler (every 30 s)."""
        from services import material_supply
        count = material_supply.continue_waiting()
        self.work()
        return count

    def last(self, pid):
        return next(text for role, text in reversed(self.chats[pid]) if role == "assistant")

    def waits_for(self, pid):
        return (ActivityService.get(pid).get("waiting") or {}).get("event")

    def decisions(self):
        from Governance import decision_log
        return list(decision_log.get_backend().records.values())


class _Rules(StaticSource):
    """The data of the governance rules (policy/rules.yaml) from the simulated ERPNext."""

    def __init__(self, bakery):
        company = "Masterprojekt"
        super().__init__(
            procurement_commitments=[], sales_orders=[], weights={c: 0.06 for c in RECIPES},
            sales_invoices=[{"company": company, "docstatus": 1, "posting_date": f"2026-{m:02d}-15",
                             "base_net_total": 30000} for m in range(1, 13)],
            liquid_balances={company: 50000}, unbilled_commitments={company: {}},
            packaging={"RM-001": 25, "RM-004": 0.5}, minimum_order_values={"Ruhr Baking Supplies GmbH": 25},
            consumption={company: {"RM-001": 493, "RM-004": 28}})
        self.bakery = bakery

    def get_doc(self, doctype, name):
        return self.bakery.get_doc(doctype, name)

    def open_purchase_liabilities(self, company, as_of):
        return {n: _total(d) for (dt, n), d in self.bakery.docs.items()
                if dt == "Purchase Invoice" and d["docstatus"] == 1}

    def stock_quantities(self, company, item_codes):
        return {c: {"actual_qty": Decimal(str(self.bakery.stock.get((c, STORE), 0))), "ordered_qty": Decimal(0)}
                for c in item_codes}


def _total(doc):
    return Decimal(str(round(sum(r["qty"] * r["rate"] for r in doc["items"]), 2)))
