"""
Tests for the checks before a write step (Agent/write_checks.py) and their
use in the Condition Evaluator: a supplier the employee named that does not
exist stops the run with a question before anything is written.
"""

from Agent.nodes.condition_evaluator_node import condition_evaluator
from Agent.write_checks import named_supplier_missing, questions_before_write

TOOLS = [{"name": "erp_buying_options", "risk": "read"},
         {"name": "erp_create", "risk": "draft"},
         {"name": "erp_search", "risk": "read"}]


def options_result(found, similar=()):
    row = {"name": "RM-005", "item_code": "RM-005", "item_name": "Salt",
           "named_supplier": "Müller GmbH", "supplier_found": found, "offers": []}
    if not found:
        row["similar_suppliers"] = [{"name": s, "supplier_name": s} for s in similar]
    return {"status": "completed", "result": {"found": True, "count": 1, "name": "RM-005", "data": [row]}}


def state(step_tool="erp_create", found=False, similar=(), plan_extra=None):
    plan = [{"id": "s1", "tool": "erp_buying_options", "description": "Buying options for salt",
             "depends_on": [], "execution_condition": None, "status": "completed"},
            {"id": "s2", "tool": step_tool, "description": "Create a draft Material Request for 10 kg salt",
             "depends_on": ["s1"], "execution_condition": None, "status": "pending"}]
    return {"plan_valid": True, "current_step": 1, "plan": plan + (plan_extra or []),
            "available_tools": TOOLS, "step_results": {"s1": options_result(found, similar)}}


def test_question_names_the_supplier_and_similar_ones():
    question = named_supplier_missing(state(similar=["Rhineland Mill GmbH"]))
    assert question.startswith("supplier: 'Müller GmbH' does not exist in ERPNext.")
    assert "Similar suppliers: Rhineland Mill GmbH." in question and "created as a new supplier" in question
    assert "another existing supplier" in named_supplier_missing(state())


def test_no_question_if_the_supplier_exists():
    assert questions_before_write(state(found=True)) == []


def test_no_question_if_the_plan_creates_the_supplier():
    create = [{"id": "s0", "tool": "erp_create", "description": "Create the new supplier Müller GmbH (Raw Materials)",
               "depends_on": [], "execution_condition": None, "status": "pending"}]
    assert questions_before_write(state(plan_extra=create)) == []
    # a Purchase Order "from Müller GmbH" is no supplier creation
    order = [{"id": "s3", "tool": "erp_create", "description": "Create a draft Purchase Order for salt from Müller GmbH supplier",
              "depends_on": [], "execution_condition": None, "status": "pending"}]
    assert len(questions_before_write(state(plan_extra=order))) == 1


def test_condition_evaluator_stops_before_the_write_step():
    result = condition_evaluator(state())
    assert result["condition_result"] == "unknown" and result["status"] == "needs_human"
    assert result["missing_info"][0].startswith("supplier: 'Müller GmbH'")


def test_read_steps_still_run():
    result = condition_evaluator(state(step_tool="erp_search"))
    assert result["condition_result"] == "true"


def test_write_step_runs_if_the_supplier_exists():
    assert condition_evaluator(state(found=True))["condition_result"] == "true"
