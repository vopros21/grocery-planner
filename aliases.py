"""
aliases.py — one name per product, whatever the receipt calls it.

data/name_aliases.json maps a receipt name (normalized: lowercase, single
spaces; exact match) to the name to use and, optionally, the kg/litres in ONE
unit of qty, which fills a blank weight_kg with qty * unit_kg:

    "manteiga s/ sal cnt 250g": {"name": "MANTEIGA SEM SAL", "unit_kg": 0.25}

New receipts are renamed when they are queued, so the result shows up in the
review UI and can still be edited there. After adding an alias, apply it to the
purchases already in items.csv with:

    venv/bin/python aliases.py            # show what would change
    venv/bin/python aliases.py --write    # change it
"""

import csv
import json
import os
import sys
from pathlib import Path

from analysis import normalize_name

BASE = Path(__file__).resolve().parent / "data"
ALIASES_JSON = BASE / "name_aliases.json"
ITEMS_CSV = BASE / "items.csv"


def load_aliases() -> dict:
    if not ALIASES_JSON.exists():
        return {}
    return json.loads(ALIASES_JSON.read_text(encoding="utf-8"))


def apply_alias(item: dict, aliases: dict) -> dict:
    """Return the item renamed, with a blank weight filled in. An existing
    weight is never overwritten."""
    alias = aliases.get(normalize_name(item.get("name") or ""))
    if not alias:
        return item
    item = {**item, "name": alias["name"]}
    if alias.get("unit_kg") and item.get("weight_kg") in ("", None):
        item["weight_kg"] = f"{float(item.get('qty') or 1) * alias['unit_kg']:g}"
    return item


def main() -> int:
    aliases = load_aliases()
    with ITEMS_CSV.open(newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        fields, rows = reader.fieldnames, list(reader)
    new = [apply_alias(r, aliases) for r in rows]
    changed = [(a, b) for a, b in zip(rows, new) if a != b]
    for a, b in changed:
        print(f"{a['date']}  {a['name']} [{a['weight_kg']}]  ->  {b['name']} [{b['weight_kg']}]")
    if "--write" in sys.argv[1:] and changed:
        tmp = ITEMS_CSV.with_suffix(".tmp")
        with tmp.open("w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=fields, lineterminator="\n")
            writer.writeheader()
            writer.writerows(new)
        os.replace(tmp, ITEMS_CSV)
        print(f"{len(changed)} rows changed")
    else:
        print(f"{len(changed)} rows would change (--write to apply)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
