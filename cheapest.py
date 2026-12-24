"""
cheapest.py — pack size and price per kg (or litre) of the products bought most often.

Adds "/cheapest" to the web app. Reads data/items.csv only, writes nothing, no AI.

The size of a line comes from, in this order:
  1. weight_kg, as confirmed in the review (it is for the whole line);
  2. the size printed in the name: "165G", "33CL", "6*1L", "2x180ml".
A line with neither has no price per kg. It is counted, never guessed.

The price is what was paid, after the discount.
"""

import re
from collections import defaultdict
from datetime import date
from statistics import median

from flask import Blueprint, render_template

from analysis import _to_float, latest_name, load_category_overrides, load_items, normalize_name, resolve_category

cheapest_bp = Blueprint("cheapest", __name__, template_folder="templates")

TOP = 20
UNITS = {"kg": (1, "kg"), "g": (0.001, "kg"), "gr": (0.001, "kg"), "grs": (0.001, "kg"),
         "l": (1, "L"), "lt": (1, "L"), "cl": (0.01, "L"), "ml": (0.001, "L")}
_NUM = r"(\d+(?:[.,]\d+)?)"
_UNIT = r"(kg|grs|gr|g|lt|l|cl|ml)"
PACK_RE = re.compile(rf"(?<!\d)(?<!\d[.,])(\d+)\s*[x*]\s*{_NUM}\s*{_UNIT}(?![a-z])")
SIZE_RE = re.compile(rf"(?<!\d)(?<!\d[.,]){_NUM}\s*{_UNIT}(?![a-z])")

BAGS_RE = re.compile(r"^saco (de papel|plas)")  # carrier bags are the most "bought" product otherwise
DRINK_CATEGORIES = {"soft drinks", "bebidas", "vinhos", "cervejas"}
DRINK_NAME_RE = re.compile(r"^(leite|leit|agua|nectar|sumo|cerveja)\b")
ODD = 3  # a price this many times off the product's median is more likely a mistyped weight


def size_from_name(name: str) -> tuple[float, str] | None:
    """(size of one unit of qty, "kg" | "L") printed in the name, or None."""
    n = normalize_name(name)
    packs, sizes = PACK_RE.findall(n), SIZE_RE.findall(n)
    if len(packs) == 1:
        count, amount, unit = packs[0]
    elif not packs and len(sizes) == 1:
        count, (amount, unit) = 1, sizes[0]
    else:
        return None  # nothing printed, or two sizes and no way to tell which
    if not packs and re.search(r"(\d |\+ ?)$", n[:SIZE_RE.search(n).start()]):
        return None  # "7 5ml" is a torn 75ml, and "+500ml gratis" is only the free part
    factor, kind = UNITS[unit]
    size = int(count) * float(amount.replace(",", ".")) * factor
    return (round(size, 4), kind) if size > 0 else None


def priced_line(row: dict, liquid: bool) -> dict | None:
    """One receipt line with its size and price per kg or L; None if it cannot be used."""
    try:
        day = date.fromisoformat((row.get("date") or "").strip())
    except ValueError:
        return None
    qty, paid = _to_float(row.get("qty")) or 1.0, _to_float(row.get("total_price"))
    if paid <= 0 or qty <= 0:
        return None
    printed, weighed = size_from_name(row.get("name") or ""), _to_float(row.get("weight_kg"))
    if weighed > 0:
        size, unit = weighed / qty, printed[1] if printed else ("L" if liquid else "kg")
    elif printed:
        size, unit = printed
    else:
        return None
    return {"date": day, "store": (row.get("store") or "").strip() or "?", "size": size, "unit": unit,
            "price": paid / (size * qty)}


def compare(rows: list[dict], category_overrides: dict | None = None, top: int = TOP) -> list[dict]:
    """The `top` products by number of shopping days, most often first."""
    groups = defaultdict(list)
    for r in rows:
        key = normalize_name(r.get("name") or "")
        if key and not BAGS_RE.match(key):
            groups[key].append(r)

    def shopping_days(items):
        return len({r.get("date") for r in items if r.get("date")})

    out = []
    for key, items in sorted(groups.items(), key=lambda kv: (-shopping_days(kv[1]), -len(kv[1]), kv[0]))[:top]:
        category = resolve_category(key, items, category_overrides or {})
        liquid = category.strip().lower() in DRINK_CATEGORIES or bool(DRINK_NAME_RE.match(key))
        lines = [line for r in items if (line := priced_line(r, liquid))]
        units = {line["unit"] for line in lines}
        product = {"name": latest_name([(r.get("date") or "", r) for r in items]), "days": shopping_days(items), "lines": len(items),
                   "unknown": len(items) - len(lines), "odd": 0, "stores": [], "best": None}
        if len(units) == 1:  # kg and L are never compared with each other
            mid = median(line["price"] for line in lines)
            usable = [line for line in lines if mid / ODD <= line["price"] <= mid * ODD]
            product["odd"] = len(lines) - len(usable)
            latest = {}
            for line in sorted(usable, key=lambda x: x["date"]):
                latest[line["store"]] = line
            product["unit"] = units.pop()
            product["stores"] = sorted(latest.values(), key=lambda x: x["price"])
            # The lowest price ever paid; of equal ones, the latest.
            product["best"] = min(usable, key=lambda x: (round(x["price"], 2), -x["date"].toordinal()))
            product["sizes"] = sorted({round(line["size"], 3) for line in usable})
        out.append(product)
    return out


def size_text(size: float, unit: str) -> str:
    """0.175 kg -> "175 g", 0.33 L -> "330 ml", 1.5 kg -> "1.5 kg"."""
    small = {"kg": "g", "L": "ml"}[unit]
    return f"{round(size * 1000)} {small}" if size < 1 else f"{size:g} {unit}"


@cheapest_bp.route("/cheapest")
def cheapest():
    return render_template("cheapest.html", products=compare(load_items(), load_category_overrides()), size_text=size_text, top=TOP)
