# grocer.py — receipt → CSV pipeline

Automatically extracts grocery items from Continente/Lidl PDF/PNG receipts into a flat CSV for analysis.

## Setup (once)

```bash
pip install pdfplumber flask
```

## File layout

```
grocer/
├── start.sh          ← run this
├── watcher.py        ← watches inbox/, parses PDFs
├── ui.py             ← local web review UI (port 5000)
├── parse_receipt.py  ← PDF → items parser
├── store.py          ← CSV / JSON persistence
│
├── inbox/            ← DROP PDFs HERE
├── processed/        ← PDFs move here after parsing
└── data/
    ├── items.csv     ← all confirmed grocery items
    └── pending.json  ← receipts awaiting review
```

## Daily use

```bash
cd grocer
./start.sh
```

1. Drop a PDF receipt into `inbox/`
2. Watcher detects it, parses it, moves it to `processed/`
3. Open **http://localhost:5000** in your browser
4. Review the items — fill in **weight (kg)** for meat/fish/produce sold by weight
   - The weight is for the whole line (2 packs of 275 g = 0.55). Once you have saved it for a product, it is
     prefilled next time from the history and the price (`weights.py`). *≈ from €/kg, check* marks an estimate
     for goods sold by weight.
5. Click **Confirm & Save** → items appended to `data/items.csv`

## CSV columns

| Column       | Notes                                      |
|--------------|--------------------------------------------|
| date         | ISO date from receipt (YYYY-MM-DD)         |
| store        | Continente / Lidl                          |
| category     | Section from receipt (Talho, Peixaria, …)  |
| name         | Product name as printed on receipt         |
| qty          | Unit count (1, 2, 6, …)                   |
| weight_kg    | Filled in review for LS/FRAC items         |
| unit_price   | Price per unit before discount             |
| total_price  | Actual amount paid (after discount)        |
| discount     | Amount saved on this item                  |
| iva_band     | A (6%) / B (13%) / C (23%)                |

## Extending for Lidl

Add a `parse_lidl()` function in `parse_receipt.py` and call it when `store == "Lidl"`. The store detection already looks for "LIDL" in the receipt header.

## Analysing the data

Open `data/items.csv` in Numbers/Excel or query with Python:

```python
import pandas as pd
df = pd.read_csv("data/items.csv", parse_dates=["date"])

# Most expensive categories
df.groupby("category")["total_price"].sum().sort_values(ascending=False)

# Price history of a product
df[df["name"].str.contains("FRANGO")][["date","name","total_price"]]
```

## Cheapest per kg

`/cheapest` lists the 20 products you buy most often with pack size, the latest price per kg (or litre) in each shop and
the lowest ever paid. Sizes come from the confirmed weight or the size printed in the name; a product with neither
says so. It reads `data/items.csv` and writes nothing (`cheapest.py`, tests: `venv/bin/python -m unittest test_cheapest`).

## Litres

Drinks (soft drinks, wine and spirits, milk) are counted in litres: `weight_kg` holds litres for them. A blank one is worked
out from the size in the name (`75CL`), else from the usual size of that product's other purchases. A wine with no size
known counts as a 0.75 L bottle; any other drink stays in `un`. The rule is in `analysis.py` (`is_liquid`, `is_wine`, `fill_litres`) and, for the public page, in `index.html`:
change both. Tests: `venv/bin/python -m unittest test_litres`.

## Sync to the family bot

`family_sync.py` sends purchases (date, item name, category, quantity and weight, nothing else) to the family bot on the Raspberry Pi, where
`/tonight` uses them to suggest meals. launchd runs it every hour at :07, at login, and after waking if a run was missed.
Outbound only, no AI. If the Pi can't be reached it logs one line and tries again next time.

- **Settings:** `~/.config/grocer/family-bot.env` (mode 600, never in this repo): `FAMILY_BOT_URL`, `FAMILY_BOT_SECRET`
- **Log:** `~/Library/Logs/grocer-family-sync.log`
- **Run now:** `launchctl kickstart gui/$(id -u)/eu.singledev.grocer-family-sync`
- **What would be sent:** `venv/bin/python family_sync.py --dry-run`
- **Send everything again:** delete `data/family_sync_state.json`
- **Install:** `cp launchd/eu.singledev.grocer-family-sync.plist ~/Library/LaunchAgents/ && launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/eu.singledev.grocer-family-sync.plist`
- **Tests:** `venv/bin/python -m unittest test_family_sync`
