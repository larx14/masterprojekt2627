"""
Tests for the process playbooks (no LLM, ERPNext or database needed).

Start: python -m pytest Tests/test_playbooks.py
"""

from Agent.playbooks import (
    load_playbooks, playbook_defaults, playbook_for_state, playbook_prompt_text, select_playbook,
)


def test_purchase_to_pay_playbook_is_loaded():
    ids = [p["id"] for p in load_playbooks()]
    assert "purchase_to_pay" in ids


def test_selection_by_message_and_history():
    assert select_playbook("We need 30 kg of apples from Kettwig Farm.")["id"] == "purchase_to_pay"
    assert select_playbook("Die Backstube braucht Mehl")["id"] == "purchase_to_pay"
    assert select_playbook("Hello, how are you?") is None

    # a later step without trigger words still gets the playbook via the history
    state = {"instruction": "Yes, go ahead.",
             "chat_history": [{"role": "user", "content": "We need 30 kg of apples."}]}
    assert playbook_for_state(state)["id"] == "purchase_to_pay"


def test_prompt_text_and_defaults():
    playbook = select_playbook("purchase")
    text = playbook_prompt_text(playbook)
    assert "stages:" in text and "rules:" in text and "\n  - bestell" not in text
    assert "choices:" not in text and "most_likely" not in text   # only for the Action Preparer
    assert playbook_defaults(playbook)["warehouse"] == "Raw Materials Store - MP"


def test_stages_per_run_depends_on_autonomy_level():
    # L1 stops after the requested stage, L2 and L3 work through to the payment.
    # The Planner sees this block (it is not hidden like the choices).
    playbook = select_playbook("purchase")
    per_run = playbook["stages_per_run"]
    assert set(per_run) == {"L1", "L2", "L3"}
    assert "demand only" in per_run["L1"]
    assert "up to and including the payment" in per_run["L2"]
    assert "L2" in per_run["L3"]
    assert "stages_per_run:" in playbook_prompt_text(playbook)
