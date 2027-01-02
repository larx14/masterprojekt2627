"""evaluation/reset.py: ein simulierter Testlauf ohne ERPNext und ohne Supabase."""

from datetime import timedelta
from itertools import count

import pytest

from Agent.tools import read_tools
from Agent.tools.erpnext_client import ERPNextError
from config import clock
from evaluation import reset as r


STORE = "Raw Materials Store - MP"


class FakeERP:
    """So viel ERPNext wie nötig: Belege, Lager, Stornieren nur ohne Folgebeleg."""

    def __init__(self):
        self.docs, self.bins, self.calls, self._n = {}, {}, [], count(1)

    def add(self, doctype, name, docstatus=1, link=None, move=None, ordered=None, **fields):
        self.docs[(doctype, name)] = {"doctype": doctype, "name": name, "docstatus": docstatus, "link": link,
                                      "move": move, "ordered": ordered,
                                      "creation": f"2027-01-04 08:00:{next(self._n):02d}", **fields}
        if docstatus == 1:
            self._book(move, ordered, 1)

    def _book(self, move, ordered, sign):
        for change, field in ((move, "actual_qty"), (ordered, "ordered_qty")):
            if change:
                row = self.bins.setdefault((change[0], STORE), {"actual_qty": 0, "ordered_qty": 0})
                row[field] += sign * change[1]

    def get_list(self, doctype, filters, fields, limit=0):
        if doctype == "Bin":
            return [{"item_code": i, "warehouse": w, **v} for (i, w), v in self.bins.items()]
        return [{f: d.get(f) for f in fields} for (t, _), d in self.docs.items() if t == doctype]

    def get_doc(self, doctype, name):
        return self.docs.get((doctype, name))

    def cancel_doc(self, doctype, name):
        if any(d["link"] == name and d["docstatus"] == 1 for d in self.docs.values()):
            raise ERPNextError("HTTP 417: LinkExistsError")
        doc = self.docs[(doctype, name)]
        doc["docstatus"] = 2
        self._book(doc["move"], doc["ordered"], -1)
        self.calls.append(("cancel", name))

    def delete_doc(self, doctype, name):
        if any(d["link"] == name for d in self.docs.values()):
            raise ERPNextError("HTTP 417: LinkExistsError")
        del self.docs[(doctype, name)]
        self.calls.append(("delete", name))

    def call_method(self, method, data):
        assert method == "frappe.client.rename_doc"
        doc = self.docs.pop((data["doctype"], data["old_name"]))
        doc["name"] = data["new_name"]
        self.docs[(data["doctype"], data["new_name"])] = doc
        return data["new_name"]

    def update_doc(self, doctype, name, data):
        self.docs[(doctype, name)].update(data)


@pytest.fixture
def world(monkeypatch, tmp_path):
    erp = FakeERP()
    erp.add("Purchase Order", "PO-ALT", status="Closed", grand_total=100)
    erp.add("Supplier", "Rhineland Mill", docstatus=0)
    erp.bins[("RM-001", STORE)] = {"actual_qty": 4000, "ordered_qty": 0}
    for name in ("get_list", "get_doc", "cancel_doc", "delete_doc", "call_method", "update_doc"):
        monkeypatch.setattr(r.client, name, getattr(erp, name))

    queries, clock_calls = [], []
    monkeypatch.setattr(r, "sql", lambda q, p=None: queries.append((q, p)) or [])
    monkeypatch.setattr(r, "table_exists", lambda name: True)
    monkeypatch.setattr(r, "check_environment", lambda: None)
    monkeypatch.setattr(r, "hints", lambda: [])
    monkeypatch.setattr(r, "read_finance", lambda cfg, day: {"Bankguthaben": 10000.0, "Budget verbraucht": 0.0})
    monkeypatch.setattr(r, "read_forecast", lambda cfg, week: {"RM-001": {f: 1.0 for f in r.FORECAST_FIELDS}})
    monkeypatch.setattr(r, "run_processes", lambda t: [{"id": "p1", "name": "T01 Einkauf", "stufe": "L2"}])
    monkeypatch.setattr(r, "read_notes", lambda t: [])
    monkeypatch.setattr(r, "set_clock", lambda *a, **k: clock_calls.append((a, k)))
    monkeypatch.setattr(r, "ROOT", tmp_path)
    monkeypatch.setattr(r, "OUT_DIR", tmp_path / "runs")
    monkeypatch.setattr(r, "SETTLE_SECONDS", 0)

    cfg = r.load_config()
    baseline = r._plain({"firma": cfg["firma"], "start": cfg["start"].isoformat(), "tempo": 1,
                         **r.read_state(cfg, cfg["start"]), "datenbank": {"prozesse": [], "letzte_notiz": 0}})
    monkeypatch.setattr(r, "load_baseline", lambda: baseline)
    erp.queries, erp.clock_calls, erp.cfg, erp.tmp = queries, clock_calls, cfg, tmp_path
    return erp


def purchase(erp, n):
    erp.add("Purchase Order", f"PO-{n}", status="To Bill", grand_total=300, ordered=("RM-001", 500))
    erp.add("Purchase Receipt", f"PR-{n}", link=f"PO-{n}", move=("RM-001", 500), grand_total=300)
    erp.add("Purchase Invoice", f"PI-{n}", link=f"PR-{n}", grand_total=300, outstanding_amount=300)
    erp.add("Payment Entry", f"PE-{n}", docstatus=0, link=f"PI-{n}", paid_amount=300)


def test_same_purchase_twice_ends_in_the_same_state(world, capsys):
    for n in (1, 2):
        purchase(world, n)
        assert world.bins[("RM-001", STORE)]["actual_qty"] == 4500
        r.reset(world.cfg, yes=True)
        assert world.bins[("RM-001", STORE)] == {"actual_qty": 4000, "ordered_qty": 0}
        assert world.calls[-4:] == [("delete", f"PE-{n}"), ("cancel", f"PI-{n}"),
                                    ("cancel", f"PR-{n}"), ("cancel", f"PO-{n}")]
    assert world.docs[("Purchase Order", "PO-ALT")]["docstatus"] == 1
    assert "BEREIT" in capsys.readouterr().out
    assert world.clock_calls[-1] == ((world.cfg["start"], 1), {"paused": False})
    assert len(list(world.tmp.rglob("belege.json"))) == 2


def test_measurement_data_is_never_deleted(world):
    purchase(world, 1)
    r.reset(world.cfg, yes=True)
    text = " ".join(q for q, _ in world.queries)
    assert "decision_log" not in text and "chat_messages" not in text
    assert "DELETE FROM public.process_list" not in text


def test_nothing_changes_without_yes(world, monkeypatch):
    purchase(world, 1)
    monkeypatch.setattr("builtins.input", lambda _: "n")
    with pytest.raises(r.ResetError):
        r.reset(world.cfg)
    assert world.calls == [] and world.clock_calls == []


def test_stops_at_failed_cancel_and_names_it(world):
    world.add("Purchase Order", "PO-9", status="", ordered=("RM-001", 5))
    world.docs[("Purchase Order", "PO-ALT")]["link"] = "PO-9"
    with pytest.raises(r.ResetError, match="PO-9"):
        r.reset(world.cfg, yes=True)
    assert world.clock_calls == []


def test_changed_old_document_blocks_the_next_test(world, capsys):
    world.docs[("Purchase Order", "PO-ALT")]["grand_total"] = 50
    with pytest.raises(r.ResetError, match="nicht testen"):
        r.reset(world.cfg, yes=True)
    assert "PO-ALT" in capsys.readouterr().out and world.clock_calls == []


def test_new_supplier_frees_its_name(world):
    world.add("Supplier", "Neu GmbH", docstatus=0)
    world.add("Purchase Order", "PO-5", link="Neu GmbH", status="")
    r.reset(world.cfg, yes=True)
    assert ("Supplier", "Neu GmbH") not in world.docs
    renamed = [d for (t, n), d in world.docs.items() if t == "Supplier" and n.startswith("Neu GmbH (Test")]
    assert renamed[0]["disabled"] == 1
    r.reset(world.cfg, yes=True)                       # wird nicht noch einmal angefasst


def test_booking_is_before_the_start_and_not_in_the_future(world, monkeypatch):
    monkeypatch.setattr(r.client, "get_list", lambda *a: [])
    start = world.cfg["start"]
    monkeypatch.setattr(clock, "real_now", lambda: start + timedelta(days=1))
    assert r.booking_time(world.cfg) == start - timedelta(minutes=30)
    monkeypatch.setattr(clock, "real_now", lambda: start - timedelta(days=1))
    assert r.booking_time(world.cfg) == start - timedelta(days=1)


def test_later_stock_document_stops_setup(world, monkeypatch):
    monkeypatch.setattr(clock, "real_now", lambda: world.cfg["start"] + timedelta(hours=3))
    monkeypatch.setattr(r.client, "get_list", lambda *a: [
        {"voucher_type": "Stock Entry", "voucher_no": "STE-1", "posting_date": "2027-01-04", "posting_time": "9:00:00"}])
    with pytest.raises(r.ResetError, match="STE-1"):
        r.booking_time(world.cfg)


@pytest.mark.parametrize("filters, hidden", [
    ([["supplier", "=", "X"]], True),
    ([["docstatus", "=", 2]], False),
    ([["status", "=", "Cancelled"]], False),
])
def test_agent_search_hides_cancelled_documents(monkeypatch, filters, hidden):
    seen = []
    monkeypatch.setattr(read_tools.client, "get_list", lambda d, f, *a: seen.append(f) or [])
    read_tools.run_read_tool("erp_search", {"doctype": "Purchase Order", "filters": filters})
    assert (["docstatus", "!=", 2] in seen[0]) is hidden


def test_setup_books_once_and_saves_the_state(world, monkeypatch, capsys):
    """setup: Bestand, Einzahlung, alte Bestellung, Geschäftsjahr; danach gespeicherter Stand."""
    cfg = {**world.cfg, "bestaende": {"RM-001": 4000, "RM-002": 1000}}
    created, submitted, closed, saved = [], [], [], []
    stock = {"RM-001": 16348.0, "RM-002": 82.0}

    def get_list(doctype, filters, fields, limit=0):
        if doctype == "Item":
            return [{"name": c, "item_name": c, "stock_uom": "Kg", "valuation_rate": 0.6} for c in stock]
        if doctype == "Bin":
            return [{"item_code": c, "warehouse": STORE, "actual_qty": q, "valuation_rate": 0.6}
                    for c, q in stock.items()]
        if doctype == "Account":
            return [{"name": "Eigenkapital - MP"}]
        if doctype == "Purchase Order" and "supplier" in fields and not closed:
            return [{"name": "PO-ALT", "supplier": "X", "status": "To Receive", "grand_total": 1}]
        return []

    def create(doctype, data):
        created.append((doctype, data))
        return {"name": f"NEU-{doctype}"}

    def submit(doctype, name):
        submitted.append(doctype)
        if doctype == "Stock Reconciliation":
            stock.update({i["item_code"]: i["qty"] for i in created[-1][1]["items"]})

    monkeypatch.setattr(r.client, "get_list", get_list)
    monkeypatch.setattr(r.client, "get_doc", lambda d, n: {"name": n})
    monkeypatch.setattr(r.client, "create_doc", create)
    monkeypatch.setattr(r.client, "submit_doc", submit)
    monkeypatch.setattr(r.client, "call_method", lambda m, d: closed.append(d))
    monkeypatch.setattr(r, "load_baseline", lambda: None)
    monkeypatch.setattr(r, "save_baseline", saved.append)
    monkeypatch.setattr(r, "read_database", lambda: {"prozesse": [], "letzte_notiz": 0})
    monkeypatch.setattr(r, "prepare_forecast", lambda c: [])
    r.setup(cfg, yes=True)

    assert [d for d, _ in created] == ["Fiscal Year", "Stock Reconciliation", "Journal Entry"]
    assert submitted == ["Stock Reconciliation", "Journal Entry"]
    assert closed == [{"status": "Closed", "name": "PO-ALT"}]
    assert stock == {"RM-001": 4000, "RM-002": 1000}
    assert len(saved) == 1 and "FERTIG" in capsys.readouterr().out


def test_setup_runs_only_once(world):
    with pytest.raises(r.ResetError, match="schon eingerichtet"):
        r.setup(world.cfg, yes=True)
