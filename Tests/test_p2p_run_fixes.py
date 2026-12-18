"""
Fixes after the Purchase-to-Pay test run of 18.12.2026 (50 kg flour, ensemble):

- 3 of 10 samples ordered from Rhineland Mill (cheapest, 0.60 EUR/Kg) although
  50 Kg = 30 EUR do not reach its minimum order value of 50 EUR. The supplier
  choice rule only said "cheapest supplier". Now erp_buying_options gives per
  offer the quantity that reaches the minimum (minimum_order_qty) and the
  choice rule takes the cheapest supplier whose minimum the order reaches.
- The technical log said "10 Varianten vorbereitet, 5 gültig" after re-sampling,
  although the 5 were only the new variants.
"""

import pytest

from Agent.playbooks import load_playbooks, playbook_choices
from Agent.tools import buying_tools
from Agent.tools.buying_tools import buying_options, minimum_order_qty
from services.log_service import format_event
from Tests.test_buying_tools import FakeClient


@pytest.mark.parametrize("minimum, rate, qty", [
    (50.0, 0.6, 83.334),        # 83.33 Kg would stay below 50 EUR: rounded up
    (30.0, 0.6, 50.0),          # exactly: no rounding error (Decimal)
    (25.0, 0.65, 38.462),
    (50.0, 0, None),            # no rate: nothing to compare
    (50.0, None, None),
    (0, 0.6, None),             # no minimum
])
def test_minimum_order_qty(minimum, rate, qty):
    assert minimum_order_qty(minimum, rate) == qty


def test_offers_show_the_quantity_that_reaches_the_minimum(monkeypatch):
    monkeypatch.setattr(buying_tools, "client", FakeClient())
    monkeypatch.setattr(buying_tools, "_minimum_order_values", lambda suppliers: {
        "Rhineland Mill GmbH": 50.0, "Ruhr Baking Supplies GmbH": 25.0})

    offers = {o["supplier"]: o for o in buying_options("flour")[0]["offers"]}

    assert offers["Rhineland Mill GmbH"]["minimum_order_qty"] == 86.207     # 50 / 0.58
    assert offers["Ruhr Baking Supplies GmbH"]["minimum_order_qty"] == 38.462
    assert "minimum_order_qty" not in offers["Kettwig Farm"]                # no minimum


def test_supplier_choice_respects_the_minimum_order():
    playbook = next(p for p in load_playbooks() if p["id"] == "purchase_to_pay")
    rule = playbook_choices(playbook)["supplier"]

    assert "cheapest supplier" in rule and "minimum_order_qty" in rule


def test_log_line_after_re_sampling_counts_the_new_variants():
    steps = {"s1": {"speech": "Ich lege die Bestellung an."}}
    first = {"event": "candidates_prepared", "step_id": "s1", "n": 5, "total_candidates": 5,
             "valid_candidates": 5, "models": ["deepseek"]}
    more = {**first, "total_candidates": 10, "valid_candidates": 4}

    assert format_event(first, steps, {})[1].endswith("5 Varianten vorbereitet, 5 gültig")
    assert format_event(more, steps, {})[1].endswith(
        "5 weitere Varianten vorbereitet (insgesamt 10), 4 davon gültig")
