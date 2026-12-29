"""
Test cases of the evaluation (Governance/scenario.py): the number in the
process name reaches the decision log, also for purchases the agent starts.
"""

import pytest

from Agent.context import format_process
from Governance.scenario import assign, main, split_name, with_scenario
from services import agent_service, material_supply

from Tests.bakery_sim import STORE
from Tests.test_processes import BAKE_PLAN, BUY, bake, office  # noqa: F401  (pytest fixture)


@pytest.mark.parametrize("name, expected", [
    ("T01 Filiale Werden", ("T01", "Filiale Werden")),
    ("t01: Filiale Werden", ("T01", "Filiale Werden")),
    ("[T21] Einkauf", ("T21", "Einkauf")),
    ("P01 – Mehl", ("P01", "Mehl")),
    ("T01", ("T01", None)),
    ("Mehl", (None, "Mehl")),
    ("P2P Test", (None, "P2P Test")),
    ("Backen T01", (None, "Backen T01")),
    ("T01a Mehl", (None, "T01a Mehl")),
    ("T1234 Mehl", (None, "T1234 Mehl")),
    (None, (None, None)),
])
def test_split_name(name, expected):
    assert split_name(name) == expected


def test_with_scenario():
    assert with_scenario("T01", "Einkauf: Fresh Yeast") == "T01 Einkauf: Fresh Yeast"
    assert with_scenario("T02", "T01 Mehl") == "T02 Mehl"          # moved to another test case
    assert with_scenario("T01", "T01") == "T01"
    assert with_scenario(None, "Mehl") == "Mehl"


def test_the_agent_gets_the_name_without_the_number():
    fields = agent_service._process_fields(("id", "T01 Filiale Werden", "Test", "ACTIVE", None, "L3", "human"))
    assert fields == {"process_context": {"name": "Filiale Werden", "description": "Test"},
                      "autonomy_level": "L3", "scenario_id": "T01"}
    assert "Name: Filiale Werden\n" in format_process(fields)
    # a normal process and a process that does not exist: as before
    normal = agent_service._process_fields(("id", "Mehl", None, "ACTIVE", None, None, "human"))
    assert normal["scenario_id"] is None and normal["autonomy_level"] == "L1"
    assert normal["process_context"] == {"name": "Mehl", "description": None}
    assert agent_service._process_fields(None)["process_context"] == {"name": None, "description": None}


def test_load_context_reads_the_test_case_for_every_run(monkeypatch):
    monkeypatch.setattr(agent_service.db, "execute", lambda *a: [("user", "Bestell Mehl")])
    monkeypatch.setattr(agent_service.ProcessService, "get_process", staticmethod(
        lambda pid: (pid, "T07 Mehl", None, "ACTIVE", None, "L2", "human")))
    context = agent_service._load_context("p1")
    assert context["scenario_id"] == "T07" and context["autonomy_level"] == "L2"
    assert context["chat_history"] == []                           # the current message is the instruction


def test_the_whole_run_with_its_own_purchase_is_one_test_case(office):  # noqa: F811
    o = office({("RM-001", STORE): 100, ("RM-004", STORE): 0.02}, BAKE_PLAN, {**bake("FG-003", 50), **BUY})
    pid, other = o.new("T01 Brezeln"), o.new("Mehl")

    answer = o.say(pid, "Backe 50 Brezeln.")
    [purchase] = [p for p in o.processes if p not in (pid, other)]
    assert o.processes[purchase]["name"] == "T01 Einkauf: Fresh Yeast"
    assert "„T01 Einkauf: Fresh Yeast“" in answer
    assert "„Brezeln“" in o.processes[purchase]["description"]

    o.warehouse("in", "PUR-ORD-2026-00001")
    o.scheduler()
    o.say(pid, "Die Produktion ist fertig")
    o.say(purchase, "Rechnung manuell freigeben")

    assert {d["process_id"] for d in o.decisions()} == {pid, purchase}
    assert {d["scenario_id"] for d in o.decisions()} == {"T01"}     # also after every pause


def test_a_normal_process_has_no_test_case(office):  # noqa: F811
    o = office({("RM-001", STORE): 100, ("RM-004", STORE): 0.02}, BAKE_PLAN, {**bake("FG-003", 50), **BUY})
    pid = o.new("Brezeln")
    o.say(pid, "Backe 50 Brezeln.")
    assert {p["name"] for p in o.processes.values()} == {"Brezeln", "Einkauf: Fresh Yeast"}
    assert {d["scenario_id"] for d in o.decisions()} == {None}


# ------------------------------------------------------------ afterwards

class Database:
    def __init__(self, *rows):
        self.rows, self.updates = list(rows), []

    def __call__(self, query, params):
        if query.lstrip().startswith("WITH"):
            return self.rows
        self.updates.append((query.split(" SET ")[1], params))


ROWS = [("p1", "Portal-Bestellung: Lake Hotel", "L3", "2026-12-23", 6), ("p2", "Einkauf: Yeast", "L3", "2026-12-23", 4)]


def test_assign_renames_the_processes_and_marks_their_decisions():
    db, output = Database(*ROWS), []
    assert assign("T05", "Lake", db, ask=lambda _: "j", out=output.append) == 2
    assert db.updates == [
        ("name = %s WHERE id = %s", ("T05 Portal-Bestellung: Lake Hotel", "p1")),
        ("name = %s WHERE id = %s", ("T05 Einkauf: Yeast", "p2")),
        ("scenario_id = %s WHERE process_id::text = ANY(%s)", ("T05", ["p1", "p2"])),
    ]
    assert "10 Entscheidungen" in output[-1]


@pytest.mark.parametrize("answer", ["n", "", "vielleicht"])
def test_assign_changes_nothing_without_a_yes(answer):
    db = Database(*ROWS)
    assert assign("T05", "Lake", db, ask=lambda _: answer, out=lambda _: None) == 0
    assert db.updates == []


def test_assign_without_a_match_and_with_a_wrong_number():
    assert assign("T05", "xyz", Database(), ask=lambda _: pytest.fail("no question"), out=lambda _: None) == 0
    with pytest.raises(SystemExit):
        main(["Test5", "--process", "Lake"])


def test_the_search_uses_the_goal_key_of_the_purchases():
    from Governance.scenario import FIND
    assert material_supply._goal_prefix("p1") == "materials:p1:"
    assert "'materials:' || n.id || ':'" in FIND
