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
| unit_price   | Paid price of one unit: total_price / qty  |
| total_price  | Paid for the whole line, after discounts   |
| discount     | Saved on the whole line, 0 if none. Already taken off total_price: never subtract it again |
| iva_band     | A (6%) / B (13%) / C (23%)                |
| weight_source | Where the weight came from (see Staples) |

## Prices and discounts

Every price is the price **paid**. The model is in `prices.py`; the original price is `total_price + discount`.
Only `parse_receipt.py` knows how each shop prints a discount: Lidl prints the price before it, so the discount lines
are subtracted; Continente prints the price paid, so `POUPANCA` and `DESCONTO DIRETO` are only recorded.
`ACUMULA EM CARTAO` is credit for later and is ignored. Discounts on the whole receipt (`Desconto Cartao Utilizado`)
are not spread over the items.

An item that was free with a coupon (`total_price` 0) is a purchase but not a price: it counts in the history, spend
and quantities, and is left out of lowest prices, best shop, target prices and average prices per unit
(`has_price()` in `prices.py`, `has_price` in `index.html`).

On import the items (plus bottle deposits) must add up to the receipt total, and the discounts to the printed savings.
If not, the review page shows a warning.

`backfill_prices.py` reads the receipts in `processed/` again and corrects the price fields of old rows. It only shows
what it would do; `--apply` writes. Rows in `data/backfill_keep.json` are never changed. Photos need macOS, or their saved text in
`processed/.ocr/<file name>.txt`; without either they are listed and their rows stay as they are.

Tests: `venv/bin/python -m pytest`.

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

## Staples

The planner starts with two lists of long-life items (the existing stockable flag), with the existing quantity to buy:

- **Worth buying on promo:** bought in the last 90 days, with a usual promo price; biggest saving against the last shelf price first.
- **Staples:** the 10 others bought on most days in the last 90 days.

Every price names its shop and pack size, and these are never mixed. With 2 or more discounted dates, the usual promo price
is the median of what was paid on them; with one it says "one promo seen". Rises are measured on the price before discount.
A minimum history is needed for everything except "one promo seen".

- **Thresholds:** `data/staples_config.json`, for both pages.
- **Calculation:** `staples.py`, ported in `staples.js` for the public page: change both. `staples.js` also draws the section and
  the history chart on both pages.
- **Pack size unknown:** prices are per item, one line for each shelf price, and no rising signal. Enter the weight or litres
  of a pack once in the review; earlier purchases at the same price then get that size too.
- **`weight_source` in `items.csv`:** where the weight came from: `receipt`, `typed`, `alias`, `history` (size of an earlier
  pack) or `suggested` (price ÷ last price per kg, accepted without a change). Suggested weights are left out of the signals:
  they hide a price change. To confirm one, type it again. Empty on purchases before 2026-12-30: unknown.
- **`data/unverified_prices.json`:** purchases that no readable receipt confirms; left out of the signals.
  `backfill_prices.py --apply` shortens the list when it can read more receipts.
- Tests: `venv/bin/python -m unittest test_staples`.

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
