# Rechnungsformat (PDF)

Der Agent liest Rechnungen als Text-PDF (kein Scan) mit diesen Zeilen.
Die Reihenfolge der Kopfzeilen ist egal, Groß-/Kleinschreibung auch.

```
RECHNUNG
Lieferant: Rhineland Mill GmbH
Rechnungsnummer: KF-INV-4300
Rechnungsdatum: 12.12.2026
Bestellnummer: PUR-ORD-2026-00117

Positionen:
RM-001 | Wheat Flour Type 550 | 10 | kg | 0,60 | 6,00

Gesamtbetrag (netto): 6,00 EUR
```

| Feld | Pflicht | Format |
|---|---|---|
| Lieferant | ja | Name wie in ERPNext |
| Rechnungsnummer | ja | beliebig, wird `bill_no` |
| Rechnungsdatum | ja | `TT.MM.JJJJ` oder `JJJJ-MM-TT` |
| Bestellnummer | ja | ERPNext-Bestellung, darüber findet der Agent den Prozess |
| Positionen | ja | je Zeile `Artikelnummer \| Bezeichnung \| Menge \| Einheit \| Einzelpreis \| Gesamt` |
| Gesamtbetrag (netto) | ja | Summe der Positionen |

Zahlen: `1.234,56` oder `1234.56`. Der Parser prüft, ob Menge × Einzelpreis
= Gesamt je Position und ob die Summe dem Gesamtbetrag entspricht (±0,01 €).
Sonst gilt die Rechnung als ungültig und der Agent wartet weiter.

Testrechnung erzeugen: `python -m Mail.make_test_invoice PUR-ORD-2026-00117`
