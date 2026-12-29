"""
Creates a test invoice PDF for a Purchase Order (format: RECHNUNGSFORMAT.md).

    python -m Mail.make_test_invoice PUR-ORD-2026-00117
    python -m Mail.make_test_invoice PUR-ORD-2026-00117 --price-factor 1.2   # 20 % too expensive
    python -m Mail.make_test_invoice PUR-ORD-2026-00117 --qty 8                # wrong quantity

Reads the order from ERPNext (supplier, items, prices) and writes
Mail/test_invoices/Rechnung_<number>.pdf. Send it as attachment from an
allowed sender (INVOICE_ALLOWED_SENDERS) to the Gmail mailbox.
"""

import argparse
import random
from datetime import date
from pathlib import Path

from config import clock


OUT_DIR = Path(__file__).resolve().parent / "test_invoices"


def de(value: float) -> str:
    return f"{value:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def build_pdf(path: Path, supplier: str, bill_no: str, bill_date: date, order: str,
              items: list[dict]) -> None:
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas

    pdf = canvas.Canvas(str(path), pagesize=A4)
    width, height = A4
    y = height - 70

    def line(text: str, size: int = 11, gap: int = 18, bold: bool = False):
        nonlocal y
        pdf.setFont("Helvetica-Bold" if bold else "Helvetica", size)
        pdf.drawString(60, y, text)
        y -= gap

    line(supplier, 13, 30, bold=True)
    line("RECHNUNG", 18, 34, bold=True)
    line(f"Lieferant: {supplier}")
    line(f"Rechnungsnummer: {bill_no}")
    line(f"Rechnungsdatum: {bill_date.strftime('%d.%m.%Y')}")
    line(f"Bestellnummer: {order}", gap=30)
    line("Positionen:", bold=True)
    line("Artikelnummer | Bezeichnung | Menge | Einheit | Einzelpreis | Gesamt", 9, 16)

    total = 0.0
    for item in items:
        amount = round(item["qty"] * item["rate"], 2)
        total += amount
        line(f"{item['item_code']} | {item['item_name']} | {item['qty']:g} | {item['uom']} | "
             f"{de(item['rate'])} | {de(amount)}", 10)

    y -= 12
    line(f"Gesamtbetrag (netto): {de(total)} EUR", 12, bold=True)
    pdf.showPage()
    pdf.save()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("purchase_order")
    parser.add_argument("--price-factor", type=float, default=1.0, help="e.g. 1.2 = 20 %% too expensive")
    parser.add_argument("--qty", type=float, default=None, help="other quantity for every item")
    parser.add_argument("--bill-no", default=None)
    args = parser.parse_args()

    from Agent.tools import erpnext_client

    order = erpnext_client.get_doc("Purchase Order", args.purchase_order)
    if not order:
        raise SystemExit(f"Purchase Order {args.purchase_order} not found in ERPNext.")

    items = [{
        "item_code": i["item_code"],
        "item_name": (i.get("item_name") or i["item_code"]).replace("|", "/"),
        "qty": args.qty if args.qty is not None else float(i["qty"]),
        "uom": i.get("uom") or "Stk",
        "rate": round(float(i["rate"]) * args.price_factor, 2),
    } for i in order.get("items") or []]

    bill_no = args.bill_no or f"RE-{clock.today():%Y}-{random.randint(1000, 9999)}"
    OUT_DIR.mkdir(exist_ok=True)
    path = OUT_DIR / f"Rechnung_{bill_no}.pdf"
    build_pdf(path, order["supplier"], bill_no, clock.today(), args.purchase_order, items)
    print(f"Test invoice: {path}")


if __name__ == "__main__":
    main()
