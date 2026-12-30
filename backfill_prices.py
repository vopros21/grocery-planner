"""
backfill_prices.py — correct the price fields in data/items.csv from the stored receipts.

    venv/bin/python backfill_prices.py                 # dry run: only say what would change
    venv/bin/python backfill_prices.py --apply         # back up data/, then write items.csv
    venv/bin/python backfill_prices.py --details FILE  # also write everything as JSON

Safe to run again: a corrected row is left alone. Stop grocer-ui and grocer-watcher
while applying, so that nothing else writes to data/ at the same time.

Reads every receipt in processed/ again and finds its rows by shop, date, order on the
receipt, IVA band and the printed amounts; names count only as a hint, because they are
often edited. Changes only total_price, discount and unit_price. A row is left as it is,
and listed, when no stored receipt has it, its price was edited by hand, or it is listed in data/backfill_keep.json:

    [{"date": "2026-06-27", "store": "Continente", "name": "PEPINO", "reason": "..."}]

How an untouched row is recognised: whatever discounts the parser knew when the row was
saved, for Lidl total_price + discount is the printed price, and for Continente
total_price is the printed price.
"""

import argparse
import csv
import io
import json
import os
import shutil
import sys
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime
from pathlib import Path

from aliases import apply_alias, load_aliases
from analysis import normalize_name
from parse_receipt import IMAGE_EXTENSIONS, read_receipt
from prices import csv_number, dec, paid_per_unit

BASE = Path(__file__).resolve().parent
ITEMS_CSV = BASE / "data" / "items.csv"
KEEP_JSON = BASE / "data" / "backfill_keep.json"  # rows whose price must never be changed here
UNVERIFIED_JSON = BASE / "data" / "unverified_prices.json"  # rows no receipt confirms: staples.py ignores their prices
PROCESSED = BASE / "processed"
BACKUPS = Path.home() / "Backups" / "grocer"
PRICE_FIELDS = ("total_price", "discount", "unit_price")


# ── Matching ─────────────────────────────────────────────────────────

def untouched(row: dict, item: dict) -> bool:
    """Does the row still hold the printed amount, with all, some or none of the discount?"""
    paid, saved = dec(row["total_price"]), dec(row["discount"])
    printed = paid + saved if item["store"] == "Lidl" else paid
    return printed == item["printed_total"] and 0 <= saved <= item["discount"]


def fit(row: dict, item: dict, aliases: dict) -> int:
    """How well a row fits a receipt line; 0 = not the same line."""
    key = normalize_name(row["name"])
    same_name = key in (normalize_name(item["name"]), normalize_name(apply_alias(item, aliases)["name"]))
    if row["iva_band"] and row["iva_band"] != item["iva_band"]:
        return 0
    if not untouched(row, item) and not same_name:
        return 0
    words = {w for w in key.split() if len(w) > 3} & set(normalize_name(item["name"]).split())
    return (4 * untouched(row, item) + (3 if same_name else 1 if words else 0)
            + (dec(row["qty"]) == item["qty"]) + (item["weight_kg"] != "" and dec(row["weight_kg"]) == item["weight_kg"]))


def align(rows: list[tuple[int, dict]], items: list[dict], aliases: dict) -> tuple[int, dict[int, int]]:
    """(score, {item number: row number}): the best match that keeps the receipt's order.
    A row skipped in the middle, or a line without a row, costs 1."""
    n, m = len(items), len(rows)
    best = [[0] * (m + 1) for _ in range(n + 1)]
    step = [[None] * (m + 1) for _ in range(n + 1)]
    for i in range(1, n + 1):
        best[i][0] = -i
        for j in range(1, m + 1):
            inside = i < n  # rows before the first and after the last line are other receipts
            options = [(best[i][j - 1] - inside, "row"), (best[i - 1][j] - 1, "item")]
            if f := fit(rows[j - 1][1], items[i - 1], aliases):
                options.append((best[i - 1][j - 1] + f, "both"))
            best[i][j], step[i][j] = max(options, key=lambda o: (o[0], o[1] == "both"))
    pairs, i, j = {}, n, m
    while i and j:
        move = step[i][j]
        if move == "both":
            pairs[i - 1] = rows[j - 1][0]
        i, j = i - (move != "row"), j - (move != "item")
    return best[n][m], pairs


def row_id(row: dict) -> tuple:
    return row["date"], row["store"], normalize_name(row["name"])


def plan(rows: list[dict], receipts: list[dict], aliases: dict, keep: list[dict] = ()) -> dict:
    """What to change. Nothing is written here."""
    kept = {row_id(k) for k in keep}
    out = {"kept": [n + 2 for n, r in enumerate(rows) if row_id(r) in kept],
           "keep_without_row": sorted(kept - {row_id(r) for r in rows}), "changes": [], "edited": [], "ambiguous": [], "lines_without_row": [], "owner": {}}
    by_day = {}
    for n, r in enumerate(rows):
        by_day.setdefault((r["store"], r["date"]), []).append((n, r))

    waiting = list(receipts)
    days = {}
    for r in waiting:
        days.setdefault((r["store"], r["date"]), []).append(r)
    matched = []  # (receipt, item, row number)
    for day, group in days.items():
        free = by_day.get(day, [])
        while group:  # the receipt that fits best takes its rows first
            scored = [(align(free, r["items"], aliases), r) for r in group]
            (score, pairs), receipt = max(scored, key=lambda s: (s[0][0] / (8 * len(s[1]["items"]) or 1), s[0][0]))
            group.remove(receipt)
            for k, item in enumerate(receipt["items"]):
                if k in pairs:
                    matched.append((receipt, item, pairs[k]))
                    out["owner"][pairs[k]] = receipt["file"]
                else:
                    out["lines_without_row"].append({"file": receipt["file"], "date": receipt["date"], "store": receipt["store"],
                                                     "name": item["name"], "paid": item["total_price"], "discount": item["discount"]})
            free = [f for f in free if f[0] not in pairs.values()]

    for receipt, item, n in matched:
        row = rows[n]
        if row_id(row) in kept:
            continue
        note = {"line": n + 2, "file": receipt["file"], "receipt_name": item["name"], "printed": item["printed_total"],
                "receipt_paid": item["total_price"], "receipt_discount": item["discount"], "row": row}
        new = {"total_price": item["total_price"], "discount": item["discount"],
               "unit_price": paid_per_unit(item["total_price"], row["qty"])}
        new = {k: csv_number(v) for k, v in new.items()}
        diff = {k: new[k] for k in PRICE_FIELDS if dec(row[k]) != dec(new[k])}
        if not diff:
            continue
        twin = next((m + 2 for m, r in by_day[(row["store"], row["date"])] if m not in out["owner"]
                     and fit(r, item, aliases) >= fit(row, item, aliases)), None)
        if not untouched(row, item) or (not item["discount"] and set(diff) == {"unit_price"}):
            out["edited"].append(note)
        elif twin:
            out["ambiguous"].append({**note, "also_fits_line": twin})
        else:
            out["changes"].append({**note, "new": diff})
    out["changes"].sort(key=lambda c: c["line"])
    out["no_receipt"] = [n + 2 for n in range(len(rows)) if n not in out["owner"]]
    return out


def apply_plan(rows: list[dict], result: dict) -> list[dict]:
    new = [dict(r) for r in rows]
    for c in result["changes"]:
        new[c["line"] - 2].update(c["new"])
    return new


def verify(old: list[dict], new: list[dict]) -> list[str]:
    """What must hold for any backfill, whatever the matching did."""
    bad = [] if len(old) == len(new) else [f"row count {len(old)} -> {len(new)}"]
    for n, (a, b) in enumerate(zip(old, new), 2):
        if any(a[k] != b[k] for k in a if k not in PRICE_FIELDS):
            bad.append(f"line {n}: a field that is not a price changed")
        down = dec(a["total_price"]) - dec(b["total_price"])
        added = dec(b["discount"]) - dec(a["discount"])
        if a["store"] == "Lidl" and down != added:
            bad.append(f"line {n}: Lidl price down by {down}, discount up by {added}")
        if a["store"] != "Lidl" and down != 0:
            bad.append(f"line {n}: {a['store']} paid price changed")
        if added < 0:
            bad.append(f"line {n}: discount went down")
    return bad


def unverified(rows: list[dict], result: dict, listed: list[dict] | None) -> list[dict]:
    """Rows whose price no readable receipt confirms. An existing list only ever gets
    shorter, so a computer that has just some of the receipts cannot fill it up."""
    lines = sorted({*result["no_receipt"], *(c["line"] for k in ("edited", "ambiguous") for c in result[k])})
    now = [{k: rows[n - 2][k] for k in ("date", "store", "name", "qty", "total_price")} for n in lines]
    return now if listed is None else [u for u in listed if u in now]


# ── Files ────────────────────────────────────────────────────────────

def to_csv(fields: list[str], rows: list[dict]) -> str:
    f = io.StringIO()
    writer = csv.DictWriter(f, fieldnames=fields, lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return f.getvalue()


def _read(path: Path) -> dict:
    try:
        return {**read_receipt(str(path)), "file": path.name}
    except Exception as e:  # one bad file must not stop the others
        return {"file": path.name, "error": f"{type(e).__name__}: {e}", "image": path.suffix.lower() in IMAGE_EXTENSIONS}


def read_all(folder: Path) -> dict:
    files = sorted(p for p in folder.iterdir() if p.suffix.lower() in IMAGE_EXTENSIONS | {".pdf"})
    out = {"receipts": [], "unreadable": [], "copies": [], "unreconciled": []}
    seen = {}
    with ProcessPoolExecutor(max_workers=min(4, os.cpu_count() or 1)) as pool:
        for r in pool.map(_read, files, chunksize=8):
            if "error" in r:
                out["unreadable"].append(r)
            elif r["number"] and r["number"] in seen:
                out["copies"].append({"file": r["file"], "same_as": seen[r["number"]]})
            elif r["check"]["problems"]:  # never correct a row from a receipt that does not add up
                out["unreconciled"].append({"file": r["file"], "problems": r["check"]["problems"]})
            else:
                seen[r["number"]] = r["file"]
                out["receipts"].append(r)
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="Correct prices in items.csv from the stored receipts.")
    ap.add_argument("--apply", action="store_true", help="write the changes (default: dry run)")
    ap.add_argument("--dry-run", action="store_true", help="only show the changes (the default)")
    ap.add_argument("--details", type=Path, help="write everything found to this JSON file")
    args = ap.parse_args()
    if args.apply and args.dry_run:
        ap.error("--apply and --dry-run exclude each other")

    text = ITEMS_CSV.read_text(encoding="utf-8")
    reader = csv.DictReader(io.StringIO(text))
    fields, rows = reader.fieldnames, list(reader)
    if to_csv(fields, rows) != text:
        print("items.csv would not survive a rewrite unchanged; nothing done")
        return 1

    found = read_all(PROCESSED)
    keep = json.loads(KEEP_JSON.read_text(encoding="utf-8")) if KEEP_JSON.exists() else []
    result = plan(rows, found["receipts"], load_aliases(), keep)
    new = apply_plan(rows, result)
    bad = verify(rows, new)

    for c in result["changes"]:
        r = c["row"]
        diff = ", ".join(f"{k} {r[k]} -> {v}" for k, v in c["new"].items())
        print(f"line {c['line']}  {r['date']} {r['store']} {r['name']}: {diff}")
    print(f"\nReceipts: {len(found['receipts'])} read and adding up, {len(found['copies'])} copies of the same receipt, "
          f"{len(found['unreconciled'])} not adding up, {len(found['unreadable'])} not readable here")
    for r in found["unreconciled"]:
        print(f"  does not add up: {r['file']}: {' '.join(r['problems'])}")
    for r in found["unreadable"]:
        print(f"  not readable: {r['file']}: {r['error']}")
    for title, key in (("Left alone, price edited by hand", "edited"), ("Left alone, more than one row fits", "ambiguous")):
        print(f"{title}: {len(result[key])}")
        for c in result[key]:
            r = c["row"]
            print(f"  line {c['line']}  {r['date']} {r['store']} {r['name']}: qty {r['qty']}, unit {r['unit_price']}, total {r['total_price']}, "
                  f"discount {r['discount']}; receipt {c['file']}: paid {c['receipt_paid']}, discount {c['receipt_discount']}")
    print(f"Kept as they are (backfill_keep.json), lines: {result['kept']}")
    for k in result["keep_without_row"]:
        print(f"  WARNING, no such row any more: {' '.join(k)}")
    print(f"Receipt lines without a row: {len(result['lines_without_row'])}")
    for x in result["lines_without_row"]:
        print(f"  {x['date']} {x['store']} {x['name']} paid {x['paid']} discount {x['discount']} ({x['file']})")
    print(f"Rows without a stored receipt, left alone: {len(result['no_receipt'])}")
    print(f"Rows to change: {len(result['changes'])} of {len(rows)}")
    if args.details:
        args.details.write_text(json.dumps({**result, "found": {k: v for k, v in found.items() if k != "receipts"}},
                                           indent=1, ensure_ascii=False, default=str), encoding="utf-8")
    listed = json.loads(UNVERIFIED_JSON.read_text(encoding="utf-8")) if UNVERIFIED_JSON.exists() else None
    still = unverified(rows, result, listed)
    print(f"Unverified prices: {len(still)}" + ("" if listed is None else f" (listed: {len(listed)})"))
    if bad:
        print("CHECKS FAILED, nothing written:\n  " + "\n  ".join(bad))
        return 1
    print("Checks passed: same rows, Lidl prices down by exactly the added discount, Continente paid prices unchanged.")
    if not args.apply:
        print("Dry run. Nothing written; --apply to write.")
    elif result["changes"] or still != listed:
        backup = BACKUPS / f"{datetime.now():%Y%m%d-%H%M%S}"
        shutil.copytree(ITEMS_CSV.parent, backup)
        tmp = ITEMS_CSV.with_suffix(".tmp")
        tmp.write_text(to_csv(fields, new), encoding="utf-8")
        os.replace(tmp, ITEMS_CSV)
        UNVERIFIED_JSON.write_text(json.dumps(still, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"Written. The data folder as it was: {backup}")
    else:
        print("Nothing to change.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
