"""
Tests for the process playbooks (no LLM, ERPNext or database needed).

Start: python -m pytest Tests/test_playbooks.py
"""

from Agent.playbooks import (
    load_playbooks, playbook_defaults, playbook_for_state, playbook_prompt_text,
    select_for_run, select_playbook, stage_for_step,
)


def _p2p():
    return next(p for p in load_playbooks() if p["id"] == "purchase_to_pay")


def test_purchase_to_pay_playbook_is_loaded():
    assert "purchase_to_pay" in [p["id"] for p in load_playbooks()]


def test_selection_by_triggers():
    assert select_playbook("We need 30 kg of apples from Kettwig Farm.")[0]["id"] == "purchase_to_pay"
    assert select_playbook("Die Backstube braucht Mehl")[0]["id"] == "purchase_to_pay"
    # Bug of the architecture review: "Beschaffe" had no trigger -> no defaults -> warehouse asked
    playbook, how = select_playbook("Beschaffe 20kg Mehl")
    assert playbook["id"] == "purchase_to_pay" and how.startswith("triggers")


def test_default_playbook_without_trigger():
    playbook, how = select_playbook("Hello, how are you?")
    assert playbook["id"] == "purchase_to_pay" and how == "default"


def test_selection_for_a_run_uses_history_and_is_stored():
    state = {"instruction": "Yes, go ahead.",
             "chat_history": [{"role": "user", "content": "We need 30 kg of apples."}]}
    playbook_id, how = select_for_run(state)
    assert playbook_id == "purchase_to_pay" and how.startswith("triggers")
    # nodes read the stored id
    assert playbook_for_state({"playbook_id": "purchase_to_pay"})["id"] == "purchase_to_pay"


def test_prompt_text_and_defaults():
    playbook = _p2p()
    text = playbook_prompt_text(playbook)
    assert "stages:" in text and "rules:" in text and "lookups:" in text
    assert "\n  - bestell" not in text                      # triggers hidden
    assert "choices:" not in text and "most_likely" not in text  # only for the Action Preparer
    assert "default: true" not in text
    assert playbook_defaults(playbook)["warehouse"] == "Raw Materials Store - MP"


def test_plan_does_not_depend_on_the_autonomy_level():
    text = playbook_prompt_text(_p2p())
    assert "stages_per_run" not in text
    assert not any(level in text for level in ("L1", "L2", "L3"))
    assert "up to and including the payment" in text


def test_goods_receipt_and_invoice_wait_for_an_event():
    waiting = {s["id"]: s["waits_for"]["event"] for s in _p2p()["stages"] if s.get("waits_for")}
    assert waiting == {"goods_receipt": "goods_received", "invoice": "invoice_received"}


def test_stage_for_step():
    playbook = _p2p()
    assert stage_for_step(playbook, {"stage": "order", "description": "x"})["id"] == "order"
    # without a stage: the latest stage whose document is named
    step = {"description": "Create the Purchase Invoice from Purchase Receipt MAT-PRE-0001"}
    assert stage_for_step(playbook, step)["id"] == "invoice"
    step = {"description": "Create a Purchase Receipt from the Purchase Order"}
    assert stage_for_step(playbook, step)["id"] == "goods_receipt"
    assert stage_for_step(playbook, {"description": "List all suppliers"}) is None
    assert stage_for_step(None, step) is None
