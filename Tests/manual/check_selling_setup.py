"""
Prüft (nur lesen), ob ERPNext für Verkaufen und Produzieren eingerichtet ist.

Ausführen im Repo-Root (venv aktiv, .env mit ERPNext-Zugang):
    python Tests/manual/check_selling_setup.py

Zeigt:
1. Lager aus den Playbooks: gibt es sie?
2. Rezepte (BOM): hat jede Fertigware eine gebuchte Standard-BOM?
3. Verkaufspreise: welche Preislisten gibt es, welche Artikel haben einen Preis?
4. Kundengruppen und Gebiete: welche können für neue Kunden genommen werden?
5. Kunden
Am Ende: was fehlt (FEHLT) bzw. was zu beachten ist (HINWEIS).
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from Agent.tools import erpnext_client as erp

WAREHOUSES = ["Raw Materials Store - MP", "Finished Goods Bakehouse - MP", "Bakehouse WIP - MP"]
PROBLEME = []


def zeile(text=""):
    print(text)


def titel(text):
    zeile()
    zeile("=" * 70)
    zeile(text)
    zeile("=" * 70)


def liste(doctype, filters, fields, limit=200):
    try:
        return erp.get_list(doctype, filters, fields, limit)
    except Exception as exc:
        PROBLEME.append(f"FEHLT  {doctype} konnte nicht gelesen werden: {exc}")
        return []


# 1 ------------------------------------------------------------------ Lager
titel("1. Lager")
vorhanden = {w["name"] for w in liste("Warehouse", [["is_group", "=", 0]], ["name"])}
for w in WAREHOUSES:
    ok = w in vorhanden
    zeile(f"  {'OK   ' if ok else 'FEHLT'} {w}")
    if not ok:
        PROBLEME.append(f"FEHLT  Lager {w}")

# 2 ------------------------------------------------------------------ Rezepte
titel("2. Rezepte (BOM) der Fertigwaren")
boms = liste("BOM", [["docstatus", "=", 1], ["is_active", "=", 1]], ["name", "item", "is_default", "quantity"])
mit_bom = {}
for b in boms:
    if b.get("is_default") or b["item"] not in mit_bom:
        mit_bom[b["item"]] = b
verkaufsartikel = liste("Item", [["is_sales_item", "=", 1], ["disabled", "=", 0], ["is_stock_item", "=", 1]],
                        ["name", "item_name", "item_group", "default_bom", "standard_rate", "valuation_rate"])
eigene = [i for i in verkaufsartikel if "raw" not in str(i.get("item_group") or "").lower()]
for item in eigene:
    bom = item.get("default_bom") or (mit_bom.get(item["name"]) or {}).get("name")
    zeile(f"  {'OK   ' if bom else 'FEHLT'} {item['name']:<20} {item.get('item_name') or '':<28} BOM: {bom or '-'}")
    if not bom:
        PROBLEME.append(f"HINWEIS {item['name']} ({item.get('item_name')}) hat kein gebuchtes Rezept (BOM) "
                        f"-> kann nicht produziert, nur aus dem Lager verkauft werden")
if not eigene:
    PROBLEME.append("FEHLT  keine Verkaufsartikel (Item mit 'Is Sales Item') gefunden")

# 3 ------------------------------------------------------------------ Preise
titel("3. Verkaufspreise")
preislisten = liste("Price List", [["selling", "=", 1], ["enabled", "=", 1]], ["name"])
zeile("  Verkaufs-Preislisten: " + (", ".join(p["name"] for p in preislisten) or "keine"))
if not any(p["name"] == "B2B Prices" for p in preislisten):
    PROBLEME.append("HINWEIS Preisliste 'B2B Prices' gibt es nicht -> Namen im Playbook order_to_cash.yaml "
                    "(selling_price_list) anpassen: " + (", ".join(p["name"] for p in preislisten) or "keine"))
preise = liste("Item Price", [["selling", "=", 1]], ["item_code", "price_list", "price_list_rate"], 500)
bom_kosten = {b["name"]: b for b in liste("BOM", [["docstatus", "=", 1]], ["name", "total_cost", "quantity"])}
for item in eigene:
    je_liste = {p["price_list"]: p["price_list_rate"] for p in preise if p["item_code"] == item["name"]}
    text = ", ".join(f"{v} {k}" for k, v in sorted(je_liste.items())) or f"nur Standardpreis {item.get('standard_rate') or 0}"
    kosten = item.get("valuation_rate") or 0
    herkunft = "Lagerwert"
    bom = bom_kosten.get(item.get("default_bom") or "")
    if not kosten and bom and (bom.get("quantity") or 0) > 0:
        kosten, herkunft = round((bom.get("total_cost") or 0) / bom["quantity"], 4), "Rezept"
    zeile(f"  {item['name']:<8} {text:<45} Kosten: {kosten} ({herkunft})")
    if "B2B Prices" not in je_liste and not item.get("standard_rate"):
        PROBLEME.append(f"HINWEIS {item['name']} hat keinen B2B-Preis -> der Agent muss beim Geschäftskunden nach dem Preis fragen")
    if not kosten:
        PROBLEME.append(f"HINWEIS {item['name']}: keine Herstellkosten (weder Lagerwert noch Rezeptkosten) "
                        f"-> Regel 'Verkauf unter Kosten' greift nicht")

# 4 ------------------------------------------------------------------ Kunden-Stammdaten
titel("4. Kundengruppen und Gebiete (für neue Kunden)")
for doctype in ("Customer Group", "Territory"):
    eintraege = liste(doctype, [["is_group", "=", 0]], ["name"])
    zeile(f"  {doctype}: " + (", ".join(e["name"] for e in eintraege) or "keine"))
    if not eintraege:
        PROBLEME.append(f"FEHLT  keine {doctype} ohne 'Is Group' -> neue Kunden können nicht angelegt werden")

# 5 ------------------------------------------------------------------ Kunden
titel("5. Kunden")
kunden = liste("Customer", [["disabled", "=", 0]], ["name", "customer_group", "territory"])
for k in kunden[:20]:
    zeile(f"  {k['name']:<35} {k.get('customer_group') or '':<20} {k.get('territory') or ''}")
zeile(f"  ({len(kunden)} Kunden)")

# ------------------------------------------------------------------ Ergebnis
titel("Ergebnis")
if PROBLEME:
    for p in PROBLEME:
        zeile("  " + p)
else:
    zeile("  Alles da.")
