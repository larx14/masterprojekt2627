"""
Tests for the employee's choices after a question (Agent/employee_choices.py),
the choices of the playbook per autonomy level and the suggestion list.
"""

from Agent.employee_choices import apply_choices, choices_for_step
from Agent.nodes.action_preparer_node import _revalidated
from Agent.playbooks import load_playbooks, playbook_choices
from Governance.chat_format import collect_suggestions, format_escalation

PARAMETERS = {"doctype": "str", "data": "dict"}


def mr(item=None, missing=None):
    row = {"qty": 10, "warehouse": "Raw Materials Store - MP"}
    if item is not None:
        row["item_code"] = item
    return {"tool": "erp_create", "valid": not missing, "errors": [], "missing_info": missing or [],
            "args": {"doctype": "Material Request",
                     "data": {"material_request_type": "Purchase", "company": "Masterprojekt", "items": [row]}}}


def state(info, step_id="s4", action="provide_info"):
    return {"governance": {"step_id": step_id, "human_action": action, "provided_info": info}}


def test_choice_only_for_the_step_that_asked():
    assert choices_for_step(state({"item_code": "RM-001"}), "s4") == {"item_code": "RM-001"}
    assert choices_for_step(state({"item": "RM-001"}), "s4") == {"item_code": "RM-001"}
    assert choices_for_step(state({"item_code": "RM-001"}), "s5") == {}
    assert choices_for_step(state({"item_code": "RM-001"}, action="approve"), "s4") == {}
    assert choices_for_step(state({"answer": "the first one"}), "s4") == {}


def test_sample_that_still_reports_the_chosen_field_gets_the_choice():
    # Bug 04.12.: "1" -> item_code RM-001, but most samples still said "item missing"
    sample = mr(missing=["item_code: several items match 'flour'"])
    fixed = _revalidated(apply_choices(sample, {"item_code": "RM-001"}), "erp_create", PARAMETERS)
    assert fixed["missing_info"] == [] and fixed["valid"] is True
    assert fixed["args"]["data"]["items"][0]["item_code"] == "RM-001"
    assert sample["args"]["data"]["items"][0].get("item_code") is None      # original unchanged


def test_value_set_by_the_sample_is_kept():
    sample = mr(item="RM-002", missing=["item_code: several items match"])
    fixed = apply_choices(sample, {"item_code": "RM-001"})
    assert fixed["args"]["data"]["items"][0]["item_code"] == "RM-002"
    assert fixed["missing_info"] == []


def test_other_missing_information_stays_missing():
    sample = mr(missing=["item_code: several items match", "qty: quantity unknown"])
    assert apply_choices(sample, {"item_code": "RM-001"}) is sample
    assert apply_choices(mr(missing=["supplier: unknown"]), {"item_code": "RM-001"})["missing_info"]


def test_complete_sample_is_not_changed():
    sample = mr(item="RM-001")
    assert apply_choices(sample, {"item_code": "RM-003"}) is sample
    assert _revalidated(sample, "erp_create", PARAMETERS) is sample


def test_playbook_choices_are_the_same_on_every_level():
    # The autonomy level only decides in the Governance Gate.
    playbook = next(p for p in load_playbooks() if p["id"] == "purchase_to_pay")
    choices = playbook_choices(playbook)
    assert "ordered most often" in choices["item"]
    assert "cheapest supplier" in choices["supplier"]
    assert "erp_next_number" in choices["invoice_number"] and "erp_next_number" in choices["payment_reference"]
    assert not any(level in str(playbook["choices"]) for level in ("L1", "L2", "L3"))
    assert playbook_choices(None) == {}


def test_suggestions_list_the_item_ordered_most_often_first():
    step_results = {
        "s1": {"status": "completed", "result": {"data": [
            {"name": "RM-002", "item_code": "RM-002", "item_name": "Rye Flour Type 1150"},
            {"name": "RM-001", "item_code": "RM-001", "item_name": "Wheat Flour Type 550"}]}},
        "s2": {"status": "completed", "result": {"data": [
            {"name": "RM-001", "item_code": "RM-001", "item_name": "Wheat Flour Type 550", "times_ordered": 8},
            {"name": "RM-002", "item_code": "RM-002", "item_name": "Rye Flour Type 1150", "times_ordered": 1},
            {"name": "RM-003", "item_code": "RM-003", "item_name": "Spelt Flour Type 630", "times_ordered": 0}]}},
    }
    missing = ["item_code: several items match 'flour'"]
    suggestions = collect_suggestions(step_results, missing)
    assert [v["id"] for v in suggestions[0]["values"]] == ["RM-001", "RM-002", "RM-003"]
    assert suggestions[0]["values"][0]["label"] == "Wheat Flour Type 550"

    text = format_escalation({"type": "needs_human", "missing_info": missing, "suggestions": suggestions,
                              "proposal": mr()["args"] and {"tool": "erp_create", "args": mr()["args"]}})
    lines = text.splitlines()
    assert "1. RM-001 (Wheat Flour Type 550), ordered 8 times" in lines
    assert "2. RM-002 (Rye Flour Type 1150), ordered 1 time" in lines
    assert "3. RM-003 (Spelt Flour Type 630), not ordered yet" in lines


# ------------------------------------------------------------ action preparer with a mock LLM

class _Structured:
    def __init__(self, responses, prompts):
        self.responses, self.prompts = responses, prompts

    def batch(self, prompts, return_exceptions=False):
        self.prompts.extend(prompts)
        return self.responses[:len(prompts)]


class _LLM:
    def __init__(self, responses, prompts):
        self.responses, self.prompts = responses, prompts

    def with_structured_output(self, *args, **kwargs):
        return _Structured(self.responses, self.prompts)


def _still_missing():
    from Agent.models import PreparedAction
    return {"parsed": PreparedAction(
        tool="erp_create",
        args={"doctype": "Material Request",
              "data": {"material_request_type": "Purchase", "company": "Masterprojekt",
                       "items": [{"qty": 10, "warehouse": "Raw Materials Store - MP"}]}},
        missing_info=["item_code: several items match 'flour'"],
        reason="Several flours.", confidence=0.5), "raw": None, "parsing_error": None}


def test_action_preparer_applies_the_choice_also_to_extra_samples(monkeypatch):
    from copy import deepcopy
    from Agent.nodes import action_preparer_node

    prompts = []
    monkeypatch.setattr(action_preparer_node, "get_deepseek",
                        lambda temperature=0: _LLM([_still_missing() for _ in range(5)], prompts))

    base = {
        "instruction": "We need 10 kg flour", "goal": "Material Request for 10 kg flour",
        "plan_valid": True, "current_step": 0, "autonomy_level": "L1",
        "plan": [{"id": "s4", "tool": "erp_create", "description": "Create a draft Material Request",
                  "depends_on": [], "execution_condition": None, "reason": "", "status": "pending"}],
        "available_tools": [{"name": "erp_create", "risk": "draft",
                             "parameters": {"doctype": "str", "data": "dict"}}],
        "facts": {"item_code": "RM-001"}, "step_results": {}, "candidates": [],
        "n_requested": 0, "history": [],
        "governance": {"step_id": "s4", "human_action": "provide_info",
                       "provided_info": {"item_code": "RM-001"}},
    }

    first = action_preparer_node.action_preparer(deepcopy(base))
    assert len(first["candidates"]) == 5
    assert all(c["valid"] and not c["missing_info"] for c in first["candidates"])
    assert all(c["args"]["data"]["items"][0]["item_code"] == "RM-001" for c in first["candidates"])
    assert '"item_code": "RM-001"' in prompts[0]
    assert "AUTONOMY" not in prompts[0] and "L1" not in prompts[0]   # same prompt on every level

    # The gate asked for 5 more samples and replaced the governance record
    more = {**deepcopy(base), "candidates": first["candidates"], "n_requested": 5,
            "governance": {"step_id": "s4", "decision": "more_samples"}}
    second = action_preparer_node.action_preparer(more)
    assert len(second["candidates"]) == 10
    assert all(c["valid"] and c["args"]["data"]["items"][0]["item_code"] == "RM-001"
               for c in second["candidates"])
