"""
Invoice PDF -> invoice fields (format: Mail/RECHNUNGSFORMAT.md).

Deterministic (regular expressions), no LLM: the format is fixed, and
every number is checked (quantity x price = line total, sum = total).

    parse_invoice_pdf(pdf_bytes) -> {"supplier", "bill_no", "bill_date",
        "purchase_order", "items": [{"item_code", "description", "qty",
        "uom", "rate", "amount"}], "total"}
    raises InvoiceFormatError with a German reason
"""

import io
import re
from datetime import date, datetime
from typing import Any


class InvoiceFormatError(ValueError):
    pass


HEADER = {
    "supplier": r"lieferant",
    "bill_no": r"rechnungsnummer|rechnungs-nr\.?|rechnung nr\.?",
    "bill_date": r"rechnungsdatum",
    "purchase_order": r"bestellnummer|ihre bestellung",
    "total": r"gesamtbetrag(?:\s*\(netto\))?|summe(?:\s*netto)?",
}


def parse_number(text: str) -> float:
    """'1.234,56' / '1234.56' / '6,00 EUR' -> float."""

    value = re.sub(r"[^\d,.\-]", "", text or "")
    if not value:
        raise InvoiceFormatError(f"Keine Zahl: {text!r}")
    if "," in value:                                   # German: 1.234,56
        value = value.replace(".", "").replace(",", ".")
    elif value.count(".") > 1:                         # 1.234.567
        value = value.replace(".", "")
    try:
        return float(value)
    except ValueError:
        raise InvoiceFormatError(f"Keine Zahl: {text!r}")


def parse_date(text: str) -> str:
    """'12.12.2026' / '2026-12-12' -> '2026-12-12'."""

    text = (text or "").strip()
    for fmt in ("%d.%m.%Y", "%Y-%m-%d", "%d.%m.%y"):
        try:
            return datetime.strptime(text, fmt).date().isoformat()
        except ValueError:
            pass
    raise InvoiceFormatError(f"Datum nicht lesbar: {text!r}")


def pdf_text(pdf_bytes: bytes) -> str:
    from pypdf import PdfReader

    try:
        reader = PdfReader(io.BytesIO(pdf_bytes))
        return "\n".join(page.extract_text() or "" for page in reader.pages)
    except Exception as exc:
        raise InvoiceFormatError(f"PDF nicht lesbar ({type(exc).__name__}).")


def parse_invoice_text(text: str) -> dict[str, Any]:
    lines = [" ".join(line.split()) for line in (text or "").splitlines()]
    lines = [line for line in lines if line]

    fields: dict[str, str] = {}
    for line in lines:
        for key, label in HEADER.items():
            match = re.match(rf"^(?:{label})\s*:\s*(.+)$", line, re.IGNORECASE)
            if match and key not in fields:
                fields[key] = match.group(1).strip()

    missing = [k for k in HEADER if k not in fields]
    if missing:
        raise InvoiceFormatError("Fehlende Angaben: " + ", ".join(missing))

    items = []
    for line in lines:
        parts = [p.strip() for p in line.split("|")]
        if len(parts) != 6 or not parts[0] or not re.search(r"\d", parts[2]):
            continue                                   # no position (e.g. the column header)
        code, description, qty, uom, rate, amount = parts
        item = {
            "item_code": code,
            "description": description,
            "qty": parse_number(qty),
            "uom": uom,
            "rate": parse_number(rate),
            "amount": parse_number(amount),
        }
        if abs(item["qty"] * item["rate"] - item["amount"]) > 0.011:
            raise InvoiceFormatError(f"Position {code}: Menge × Preis ergibt nicht den Gesamtbetrag.")
        items.append(item)

    if not items:
        raise InvoiceFormatError("Keine Positionen gefunden.")

    total = parse_number(fields["total"])
    if abs(sum(i["amount"] for i in items) - total) > 0.011:
        raise InvoiceFormatError("Die Summe der Positionen ergibt nicht den Gesamtbetrag.")

    return {
        "supplier": fields["supplier"],
        "bill_no": fields["bill_no"],
        "bill_date": parse_date(fields["bill_date"]),
        "purchase_order": fields["purchase_order"].strip(),
        "items": items,
        "total": round(total, 2),
    }


def parse_invoice_pdf(pdf_bytes: bytes) -> dict[str, Any]:
    return parse_invoice_text(pdf_text(pdf_bytes))
