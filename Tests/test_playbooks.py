"""
Tests for the process playbooks (no LLM, ERPNext or database needed).

Start: python -m pytest Tests/test_playbooks.py
"""

import pytest

from Agent import playbooks
from Agent.playbooks import (
    get_playbook, load_playbooks, playbook_defaults, playbook_for_state, playbook_prompt_text,
    playbook_stages, previous_playbook, select_for_run, select_playbook, stage_for_step,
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


# ------------------------------------------------------------ which process is meant?

SENTENCES = {
    "production": [
        "Wir müssen morgen 100 Brötchen backen.",
        "Backe 50 Brezeln.",
        "Stelle 50 Berliner her.",
        "Mach 30 Apfelkuchen fertig für morgen.",
        "Lege einen Arbeitsauftrag für 60 Brezeln an.",
        "Die Produktion von MFG-WO-2026-00052 ist fertig.",
        "Haben wir genug Mehl, um morgen 50 Brote zu backen?",
        "Bake 50 soft pretzels.",
    ],
    "order_to_cash": [
        "Das Grugapark Bistro bestellt 100 Brötchen für morgen.",
        "Neue Bestellung: Café Kaffeeklatsch, 30 Brötchen, Lieferung 23.12.",
        "Schönebeck Farm Shop braucht 40 Brote am Montag.",
        "Liefere SAL-ORD-2026-00030 aus.",
        "Schreib die Rechnung für MAT-DN-2026-00021.",
        "Der Kunde Zechenblick Restaurant hat die Rechnung bezahlt.",
        "Durchlaufe den Order to Cash Prozess für Sunshine Daycare für 200 Brötchen",
        # a sale stays a sale, also if it asks whether we can bake it
        "Das Grugapark Bistro bestellt 30 Brezeln für morgen. Prüf bitte, ob wir die backen können, "
        "und leg den Auftrag an.",
        # portal order pasted without the first line
        "- 100 × FG-001 Wheat Roll (Nos, 0.35 €)\nLiefertermin: 2026-12-30\nSumme laut Portal: 105.00 €\nWickle "
        "die Bestellung nach dem Order-to-Cash-Ablauf ab: Kundenauftrag anlegen und bestätigen, falls nötig "
        "produzieren, dann Lieferung, Rechnung und Zahlungseingang.",
    ],
    "purchase_to_pay": [
        "Wir brauchen 50 kg Mehl.",
        "Ich möchte 50 kg Mehl kaufen",
        "kaufe mir 30kg an eiern",
        "Bestelle 30 kg Butter bei Emscher Dairy.",
        "Die Ware für PUR-ORD-2026-00141 ist angekommen.",
        "The bakery needs flour",                      # "bakery" is not "bake"
        "Welche Uhrzeit haben wir gerade?",            # nothing named: default
    ],
    "branch_supply": [
        "Die Filiale Werden braucht 50 Brötchen.",
        "Wir brauchen 100 Brötchen für die Filiale, bitte produzieren.",
        "Rüttenscheid braucht 30 Brezeln.",
        "Bring 20 Brote nach Werden.",
        "Send 30 rolls to the Steele branch.",
    ],
}


@pytest.mark.parametrize("expected, text", [(p, t) for p, texts in SENTENCES.items() for t in texts])
def test_sentence_selects_the_process(expected, text):
    assert select_playbook(text)[0]["id"] == expected


def test_a_short_answer_keeps_the_process_of_the_chat():
    state = {"instruction": "Bestell 50 Stück", "process_context": {"name": "Test"}}
    assert select_for_run(state)[0] == "purchase_to_pay"
    assert select_for_run(state, "order_to_cash") == ("order_to_cash", "as before")
    # a message that clearly names another process changes it
    assert select_for_run({"instruction": "Backe 50 Brezeln."}, "order_to_cash")[0] == "production"


def test_previous_playbook_is_the_last_run_of_the_chat():
    def run(playbook, how):
        return {"event": "run_started", "playbook_id": playbook, "playbook_selection": how}
    assert previous_playbook([]) is None
    assert previous_playbook([run("production", "triggers (4 points)"), {"event": "plan_created"}]) == "production"
    assert previous_playbook([run("purchase_to_pay", "default")]) is None       # nothing was named yet


def test_documents_of_the_process_decide(monkeypatch):
    def select(documents, text="weiter", previous=None):
        monkeypatch.setattr(playbooks, "_document_types", lambda process_id: set(documents))
        return select_for_run({"process_id": "p", "instruction": text}, previous)[0]

    # the production inside a sale: still the sale
    assert select(["Sales Order", "Work Order", "Stock Entry"], "Die Produktion ist fertig") == "order_to_cash"
    # documents of several processes: the words or the last run decide
    assert select(["Work Order", "Stock Entry"], "Die Produktion ist fertig") == "production"
    assert select(["Material Request"]) == "purchase_to_pay"
    assert select(["Material Request"], previous="branch_supply") == "branch_supply"


def test_event_decides_whatever_the_message_says():
    state = {"instruction": "Für die Produktion (MFG-WO-2026-00001) fehlen Rohstoffe.",
             "trigger_context": {"event_type": "materials_missing"}}
    assert select_for_run(state) == ("purchase_to_pay", "event materials_missing")


# ------------------------------------------------------------ stages of another playbook

def test_production_stages_are_written_only_once():
    """"- use: production" in the stages of the sale and of the branch supply."""
    production = get_playbook("production")
    stages = [s["id"] for s in playbook_stages(production)]
    assert stages == ["check", "work_order", "material_transfer", "manufacture"]

    for playbook_id in ("order_to_cash", "branch_supply"):
        playbook = get_playbook(playbook_id)
        by_id = {s["id"]: s for s in playbook_stages(playbook)}
        text = playbook_prompt_text(playbook)
        for stage in playbook_stages(production)[1:]:
            assert by_id[stage["id"]] == stage                     # waiting points
            assert f"  - id: {stage['id']}\n    document:" in text  # prompt
        assert "use: production" not in text and "check" not in by_id


def test_stock_entry_steps_without_a_stage():
    playbook = get_playbook("order_to_cash")
    step = {"description": "Prepare the material transfer Stock Entry from the Work Order"}
    assert stage_for_step(playbook, step)["id"] == "material_transfer"
    step = {"description": "Submit the Stock Entry of the manufacture"}
    assert stage_for_step(playbook, step)["id"] == "manufacture"


def test_every_playbook_is_complete():
    for playbook in load_playbooks():
        text = playbook_prompt_text(playbook)
        assert not any(line.startswith(playbooks.HIDDEN_BLOCKS) for line in text.splitlines()), playbook["id"]
        assert playbook["name"] and playbook["description"] and playbook["rules"]
        for stage in playbook_stages(playbook):
            wait = stage.get("waits_for")
            assert stage["goal"] and stage["how"], stage["id"]
            assert not wait or (wait["event"] and wait["say"]["de"] and wait["button"]["de"] and wait["reply"]["de"])
