"""
Fixed chat texts in the chat language (config CHAT_LANGUAGE, default "de").

Texts the LLM writes (Responder, step "speech") get the language through
their prompts (LANGUAGE_NAME). The texts here are deterministic: status
line, waiting message, buttons.
"""

from config.load_variables import CHAT_LANGUAGE


LANG = CHAT_LANGUAGE if CHAT_LANGUAGE in ("de", "en") else "de"
LANGUAGE_NAME = {"de": "German", "en": "English"}[LANG]


# ERPNext DocTypes as the employee calls them
DOCTYPE_NAMES = {
    "de": {
        "Material Request": "Materialanforderung",
        "Purchase Order": "Bestellung",
        "Purchase Receipt": "Wareneingang",
        "Purchase Invoice": "Eingangsrechnung",
        "Payment Entry": "Zahlung",
        "Quotation": "Angebot",
        "Sales Order": "Kundenauftrag",
        "Delivery Note": "Lieferschein",
        "Sales Invoice": "Ausgangsrechnung",
        "Work Order": "Arbeitsauftrag",
        "Stock Entry": "Lagerbuchung",
        "Customer": "Kunde",
        "Supplier": "Lieferant",
        "Item": "Artikel",
    },
    "en": {},
}

TEXTS = {
    "de": {
        "created_one": "Ich habe {docs} angelegt.",
        "and": "und",
        "keep_waiting": "Okay, ich warte.",
        "warehouse_only": "Das kann nur das Lager bestätigen – bitte den Wareneingang bzw. Warenausgang auf der Lager-Seite freigeben.",
        "invoice_disputed": ("Ich habe die Rechnung {bill_no} nicht gebucht, weil sie nicht zu "
                             "Bestellung und Wareneingang passt. Bitte kläre das mit dem Lieferanten."),
        "not_understood": "Das habe ich nicht verstanden.",
        "cancel_button": "Abbrechen",
        "cancel_reply": "Abbrechen",
        # status line (activity)
        "investigator": "Ich verschaffe mir einen Überblick …",
        "planner": "Ich plane die Aufgabe …",
        "plan_validator": "Ich prüfe den Plan …",
        "replanner": "Ich passe den Plan an …",
        "governance_gate": "Ich prüfe die Freigaberegeln …",
        "human_review": "Ich warte auf deine Antwort …",
        "event_wait": "Ich prüfe, ob ich warten muss …",
        "finalizer": "Ich schließe ab …",
        "responder": "Ich schreibe die Antwort …",
        "step": "{speech} ({index}/{total})",
    },
    "en": {
        "created_one": "I created {docs}.",
        "and": "and",
        "keep_waiting": "Okay, I keep waiting.",
        "warehouse_only": "Only the warehouse can confirm this - please release the goods movement on the warehouse page.",
        "invoice_disputed": ("I did not book the invoice {bill_no} because it does not match order "
                             "and goods receipt. Please clarify it with the supplier."),
        "not_understood": "I did not understand that.",
        "cancel_button": "Cancel",
        "cancel_reply": "cancel",
        "investigator": "Looking into the situation …",
        "planner": "Planning the task …",
        "plan_validator": "Checking the plan …",
        "replanner": "Adjusting the plan …",
        "governance_gate": "Checking the approval rules …",
        "human_review": "Waiting for your answer …",
        "event_wait": "Checking whether to wait …",
        "finalizer": "Finishing …",
        "responder": "Writing the answer …",
        "step": "{speech} ({index}/{total})",
    },
}


def t(key: str, **values) -> str:
    text = TEXTS[LANG].get(key) or TEXTS["en"].get(key, key)
    return text.format(**values) if values else text


def doctype_name(doctype: str) -> str:
    return DOCTYPE_NAMES[LANG].get(doctype, doctype)


def localized(value, default: str = "") -> str:
    """A playbook text: either a string or {"de": ..., "en": ...}."""
    if isinstance(value, dict):
        return str(value.get(LANG) or value.get("en") or next(iter(value.values()), default))
    return " ".join(str(value).split()) if value else default


def join_words(items: list[str]) -> str:
    if len(items) <= 1:
        return "".join(items)
    return ", ".join(items[:-1]) + f" {t('and')} " + items[-1]
