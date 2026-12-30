"""
analysis.py — Shopping trends & bulk-buy planner for grocer.

Adds a "/planner" page to the existing Flask app (ui.py) via a Blueprint.
Read-only with respect to items.csv — it only writes to a small new file,
data/stockable_overrides.json, to remember which products you've manually
marked as stockable/not-stockable.

INTEGRATION — add these two lines to ui.py (near the other imports / app setup):

    from analysis import planner_bp
    app.register_blueprint(planner_bp)

Then drop templates/planner.html into the same templates/ folder ui.py
already uses (or point template_folder below at wherever that is).

Nothing in store.py, watcher.py, or the existing items.csv schema changes.
"""

import csv
import json
import re
from collections import defaultdict
from datetime import datetime, date, timedelta
from pathlib import Path
from statistics import median

from flask import Blueprint, render_template, request, redirect, url_for, jsonify, abort, send_from_directory

from github_sync import push_to_github
from prices import has_price, is_free, original_total

BASE_DIR = Path(__file__).resolve().parent
ITEMS_CSV = BASE_DIR / "data" / "items.csv"
STOCKABLE_CONFIG = BASE_DIR / "data" / "stockable_overrides.json"
CATEGORY_CONFIG = BASE_DIR / "data" / "category_overrides.json"

# Matches the known %IVA-table parsing artifact rows (e.g. "23,00% 11,34 2,61")
# so they're excluded from the averages without needing the cleanup script run first.
CORRUPTED_NAME_RE = re.compile(r"^\d+,\d+%\s+\d+,\d+\s+\d+,\d+$")

# Continente section headers that are almost always freezer/pantry-stable.
STOCKABLE_CATEGORIES = {
    "talho",              # butcher — meat, freezable
    "peixaria",           # fishmonger — freezable
    "congelados",         # frozen foods
    "mercearia salgada",  # savory dry grocery — rice, pasta, beans, canned goods
    "mercearia doce",     # sweet dry grocery
    "conservas",
}

NOT_STOCKABLE_CATEGORIES = {
    "frutas e legumes",
    "padaria",
    "pastelaria",
    "laticinios",
    "laticínios",
}

# Fallback keyword guess — mainly for Lidl items, whose category is always "".
STOCKABLE_KEYWORDS = [
    "feijao", "feijão", "grao", "grão", "lentilha", "arroz", "massa", "esparguete",
    "atum", "sardinha", "conserva", "enlatado", "congelad",
    "azeite", "oleo", "óleo", "acucar", "açucar", "açúcar", "farinha", "cereais",
]
PERISHABLE_KEYWORDS = [
    "alface", "tomate", "banana", "maca", "maçã", "laranja", "pao ", "pão ",
    "iogurte", "queijo fresco", "salada", "cogumelo", "morango", "uva",
]


def normalize_name(name: str) -> str:
    n = name.strip().lower()
    n = re.sub(r"\s+", " ", n)
    return n


# ── Sizes and litres (index.html has a JS port of all of this) ────────

UNITS = {"kg": (1, "kg"), "g": (0.001, "kg"), "gr": (0.001, "kg"), "grs": (0.001, "kg"),
         "l": (1, "L"), "lt": (1, "L"), "cl": (0.01, "L"), "ml": (0.001, "L")}
_NUM = r"(\d+(?:[.,]\d+)?)"
_UNIT = r"(kg|grs|gr|g|lt|l|cl|ml)"
PACK_RE = re.compile(rf"(?<!\d)(?<!\d[.,])(\d+)\s*[x*]\s*{_NUM}\s*{_UNIT}(?![a-z])")
SIZE_RE = re.compile(rf"(?<!\d)(?<!\d[.,]){_NUM}\s*{_UNIT}(?![a-z])")

DRINK_CATEGORIES = {"soft drinks", "bebidas", "vinhos", "vinho e espirituosas", "cervejas"}
DRINK_NAME_RE = re.compile(r"^(leite(?! cond| em po)|leit|bebida|agua|nectar|sumo|cerveja)\b")

# Receipt short names: VT = tinto, VB = branco, VR = rose, VV* = verde. Not ginja, port or other spirits.
WINE_NAME_RE = re.compile(r"^(vt|vb|vr|vv[a-z]?|vinho|tinto|espumante)\b")
WINE_BOTTLE = 0.75  # litres, for a wine with no size recorded anywhere (the user's rule)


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


def is_liquid(category: str, key: str) -> bool:
    """Drinks are counted in litres: their weight_kg holds litres."""
    return (category or "").strip().lower() in DRINK_CATEGORIES or bool(DRINK_NAME_RE.match(key))


def is_wine(category: str, key: str) -> bool:
    return (category or "").strip().lower() in {"vinhos", "vinho e espirituosas"} and bool(WINE_NAME_RE.match(key))


def fill_litres(items: list[dict], default: float = 0) -> list[dict]:
    """The rows of one drink with a blank weight_kg filled in: from the size printed in
    the name, else from the usual (median) size of its other purchases, else `default`
    litres per item. With none of these the drink stays as it is, counted in items. items.csv is not changed."""
    def one(r):
        """Litres in one unit of qty, or 0."""
        weighed = _to_float(r.get("weight_kg"))
        if weighed > 0:
            return weighed / (_to_float(r.get("qty")) or 1.0)
        printed = size_from_name(r.get("name") or "")
        return printed[0] if printed and printed[1] == "L" else 0

    known = [size for r in items if (size := one(r)) > 0]
    usual = median(known) if known else default
    if not usual:
        return items
    return [r if _to_float(r.get("weight_kg")) > 0
            else {**r, "weight_kg": round((one(r) or usual) * (_to_float(r.get("qty")) or 1.0), 4)} for r in items]


def size_label(size: float, unit: str) -> str:
    """0.33 L -> "330 ml", 1.5 kg -> "1.5 kg"."""
    return f"{round(size * 1000)} {'ml' if unit == 'L' else 'g'}" if size < 1 else f"{round(size, 3):g} {unit}"


def pack_sizes(items: list[dict], liquid: bool, wine: bool = False) -> list[dict | None]:
    """For each row of one product, the size of ONE pack: {"size", "unit", "label"}, or None
    if it is not known. 2 x 0.33 L is a 330 ml pack. Goods sold by weight have size None
    and the label "by weight": they are compared per kg whatever the piece weighs.

    A size is the confirmed weight, or the size printed in the name. A row with neither
    gets the size of a purchase in the same shop at the same price before discount, if
    all of those agree. A wine nobody ever sized is a bottle, as in fill_litres."""
    def own(r):
        weighed, printed = _to_float(r.get("weight_kg")), size_from_name(r.get("name") or "")
        if weighed > 0:
            return round(weighed / (_to_float(r.get("qty")) or 1.0), 4), printed[1] if printed else ("L" if liquid else "kg")
        return printed

    def shop(r):
        return r.get("store") or ""

    def item_price(r):
        return round(float(original_total(r)) / (_to_float(r.get("qty")) or 1.0), 2)

    sizes = [own(r) for r in items]
    loose, odd = set(), set()
    for s in {shop(r) for r in items}:
        seen = {z[0] for r, z in zip(items, sizes) if z and z[1] == "kg" and shop(r) == s and _to_float(r.get("weight_kg")) > 0}
        # Packs come in steps of 5 g; scales print 0.826.
        if any(abs(z * 200 - round(z * 200)) > 0.002 for z in seen):
            (loose if len(seen) > 1 else odd).add(s)
    if loose:
        loose |= odd  # one piece of 1.072 kg here, and sold by weight in the other shop
    at_price = defaultdict(set)
    for r, z in zip(items, sizes):
        if z:
            at_price[shop(r), item_price(r)].add(z)

    out = []
    for r, z in zip(items, sizes):
        if shop(r) in loose:
            out.append({"size": None, "unit": "kg", "label": "by weight"} if _to_float(r.get("weight_kg")) > 0 else None)
            continue
        same = at_price.get((shop(r), item_price(r)), set())
        if not z and len(same) == 1:
            z = next(iter(same))
        if not z and wine and not any(sizes):
            z = (WINE_BOTTLE, "L")
        out.append({"size": z[0], "unit": z[1], "label": size_label(*z)} if z else None)
    return out


def guess_stockable(category: str, name: str) -> bool:
    cat = (category or "").strip().lower()
    if cat in STOCKABLE_CATEGORIES:
        return True
    if cat in NOT_STOCKABLE_CATEGORIES:
        return False
    n = normalize_name(name)
    if any(k in n for k in PERISHABLE_KEYWORDS):
        return False
    if any(k in n for k in STOCKABLE_KEYWORDS):
        return True
    return False  # default: don't suggest stockpiling unless there's a reason to


def load_items():
    if not ITEMS_CSV.exists():
        return []
    rows = []
    with ITEMS_CSV.open(newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for row in reader:
            if CORRUPTED_NAME_RE.match((row.get("name") or "").strip()):
                continue
            rows.append(row)
    return rows


def load_overrides():
    if STOCKABLE_CONFIG.exists():
        return json.loads(STOCKABLE_CONFIG.read_text(encoding="utf-8"))
    return {}


def save_overrides(overrides):
    STOCKABLE_CONFIG.parent.mkdir(parents=True, exist_ok=True)
    STOCKABLE_CONFIG.write_text(json.dumps(overrides, ensure_ascii=False, indent=2), encoding="utf-8")


# ── Category overrides ──────────────────────────────────────────────
# Same pattern as stockable overrides above: {normalized_name: category}.
# Lets you assign a Continente-style category to a Lidl item (whose
# receipts never print one) once, permanently — every past and future
# row for that product picks it up at read time, no CSV rewrite needed.

def load_category_overrides():
    if CATEGORY_CONFIG.exists():
        return json.loads(CATEGORY_CONFIG.read_text(encoding="utf-8"))
    return {}


def save_category_overrides(overrides):
    CATEGORY_CONFIG.parent.mkdir(parents=True, exist_ok=True)
    CATEGORY_CONFIG.write_text(json.dumps(overrides, ensure_ascii=False, indent=2), encoding="utf-8")


def get_known_categories(rows, category_overrides=None):
    """Distinct category names seen in items.csv, unioned with any values
    already used in category_overrides.json — for the dropdown/datalist so
    it always matches Continente's real category vocabulary."""
    cats = {(r.get("category") or "").strip() for r in rows}
    if category_overrides:
        cats.update(v.strip() for v in category_overrides.values())
    cats.discard("")
    return sorted(cats)


def _to_float(s):
    try:
        return float(s)
    except (TypeError, ValueError):
        return 0.0


# Minimum real-world spread required before we trust a monthly-rate estimate.
# Buying 2 packs of the same product in one trip must not look like "buys this daily" —
# so we count distinct shopping DATES, not raw CSV rows, and require both enough
# distinct dates and enough elapsed time before extrapolating a rate.
MIN_PURCHASE_DATES = 2
MIN_SPAN_DAYS = 14

DAYS_PER_MONTH = 30.44

# A product with no purchase in this many months is considered "stale" —
# you've likely switched to a different brand/item. Hidden from the planner
# by default (toggle-able), but never deleted from items.csv itself.
STALE_MONTHS_DEFAULT = 6.0


def resolve_category(key, items, category_overrides):
    """Override from category_overrides.json, else the most common receipt
    category among the product's rows (ties -> first seen in CSV order),
    else "". Shared by compute_product_stats and get_product_history so they
    always agree."""
    category_override = category_overrides.get(key)
    if category_override:
        return category_override
    categories = [r.get("category", "") for r in items if r.get("category")]
    # dict.fromkeys keeps first-seen order and max() returns the first maximum,
    # so ties are deterministic (a set's order isn't) and match mode() in index.html.
    return max(dict.fromkeys(categories), key=categories.count) if categories else ""


def latest_name(dated_items):
    """Raw name on the most recent purchase (last CSV row on the latest date).
    Used as the product's display name everywhere."""
    latest_date = max(d for d, _ in dated_items)
    return [r for d, r in dated_items if d == latest_date][-1]["name"]


def compute_product_stats(rows, overrides, category_overrides=None, buffer_months=2.0, window_months=3.0,
                           stale_months=STALE_MONTHS_DEFAULT):
    """Group rows by normalized product name; estimate a rolling-window monthly
    consumption rate and suggested buy qty.

    The rate is a rolling average over the last `window_months` — older purchases
    fall out of the average once you have more than window_months of history for
    a product. If a product has LESS history than that (e.g. bought for the first
    time 5 weeks ago), we average over however much history actually exists
    instead of diluting against a window that hasn't happened yet.
    """
    category_overrides = category_overrides or {}

    groups = defaultdict(list)
    for r in rows:
        key = normalize_name(r.get("name", ""))
        if not key:
            continue
        groups[key].append(r)

    today = date.today()
    window_days = window_months * DAYS_PER_MONTH
    stale_cutoff_days = stale_months * DAYS_PER_MONTH
    products = []

    for key, items in groups.items():
        category = resolve_category(key, items, category_overrides)
        liquid = is_liquid(category, key)
        if liquid:
            items = fill_litres(items, WINE_BOTTLE if is_wine(category, key) else 0)
        dated_items = []
        for r in items:
            try:
                d = datetime.strptime(r["date"], "%Y-%m-%d").date()
            except (ValueError, KeyError):
                continue
            dated_items.append((d, r))
        if not dated_items:
            continue

        all_dates = [d for d, _ in dated_items]
        # Distinct shopping dates this product was bought on, across ALL history —
        # this defines whether we've observed a real purchase pattern at all.
        # Multiple units bought on the same date count toward total_units but are
        # one restock event, not evidence of buying frequency.
        distinct_dates = sorted(set(all_dates))
        purchase_dates_count = len(distinct_dates)
        first_date, last_date = distinct_dates[0], distinct_dates[-1]
        overall_span_days = (last_date - first_date).days

        unit_type = ("L" if liquid else "kg") if any(_to_float(r.get("weight_kg")) > 0 for r in items) else "un"

        def units_for(r):
            wk = _to_float(r.get("weight_kg"))
            return wk if unit_type != "un" and wk > 0 else _to_float(r.get("qty"))

        total_units = sum(units_for(r) for r in items)
        total_spend = sum(_to_float(r.get("total_price")) for r in items)

        display_name = latest_name(dated_items)

        enough_history = purchase_dates_count >= MIN_PURCHASE_DATES and overall_span_days >= MIN_SPAN_DAYS

        avg_units_per_month = None
        avg_spend_per_month = None
        if enough_history:
            # Rolling window, with warm-up: if we have less than window_months of
            # history for this product, use all of it rather than the full window
            # (otherwise a product only tracked for 3 weeks would look 4x rarer
            # than it really is once divided by a 3-month window).
            window_start = today - timedelta(days=window_days)
            effective_start = max(window_start, first_date)
            effective_span_days = max((today - effective_start).days, MIN_SPAN_DAYS)
            effective_span_months = effective_span_days / DAYS_PER_MONTH

            window_units = sum(units_for(r) for d, r in dated_items if d >= effective_start)
            window_spend = sum(_to_float(r.get("total_price")) for d, r in dated_items if d >= effective_start)

            avg_units_per_month = window_units / effective_span_months
            avg_spend_per_month = window_spend / effective_span_months

        stockable = overrides.get(key)
        if stockable is None:
            stockable = guess_stockable(category, display_name)

        days_since_last = (today - last_date).days
        suggested_buy = None
        running_low = False
        if stockable and avg_units_per_month:
            suggested_buy = round(avg_units_per_month * buffer_months, 0 if unit_type == "un" else 2)
            expected_cycle_days = overall_span_days / (purchase_dates_count - 1)
            running_low = days_since_last >= expected_cycle_days

        stale = days_since_last > stale_cutoff_days

        products.append({
            "key": key,
            "name": display_name,
            "category": category or "(uncategorized — Lidl)",
            "stores_seen": sorted(set(r.get("store", "") for r in items if r.get("store"))),
            "purchase_dates_count": purchase_dates_count,
            "unit_type": unit_type,
            "total_units": round(total_units, 2),
            "total_spend": round(total_spend, 2),
            "avg_units_per_month": round(avg_units_per_month, 2) if avg_units_per_month else None,
            "avg_spend_per_month": round(avg_spend_per_month, 2) if avg_spend_per_month else None,
            "last_date": last_date.isoformat(),
            "days_since_last": days_since_last,
            "enough_history": enough_history,
            "stockable": stockable,
            "suggested_buy": suggested_buy,
            "running_low": running_low,
            "stale": stale,
        })

    return products


def get_product_history(rows, key, category_overrides=None):
    """Every purchase row for one product (grouped exactly like
    compute_product_stats: normalize_name key, corrupted rows dropped,
    category from resolve_category), newest first, plus a price summary.

    "price" is what was paid (see prices.py): total_price / qty for unit items and
    total_price / weight_kg (EUR/kg, or EUR/L for drinks) for weight items.
    "original_price" is the same before the discount, None if there was none, and
    "discount" is the saving on the whole line. Both are only for display. The summary only covers rows sold in the
    product's majority unit, so EUR/kg and EUR/un prices are never mixed. Values are left unrounded — formatting is
    the caller's job (and keeps the JS port in index.html bit-identical).
    """
    category_overrides = category_overrides or {}

    items = []
    for r in rows:
        if CORRUPTED_NAME_RE.match((r.get("name") or "").strip()):
            continue
        if normalize_name(r.get("name", "")) == key:
            items.append(r)

    category = resolve_category(key, items, category_overrides)
    liquid = is_liquid(category, key)
    packs = pack_sizes(items, liquid, is_wine(category, key))
    if liquid:
        items = fill_litres(items, WINE_BOTTLE if is_wine(category, key) else 0)
    items = [{**r, "pack": p["label"] if p else None} for r, p in zip(items, packs)]

    dated_items = []
    for r in items:
        try:
            d = datetime.strptime(r["date"], "%Y-%m-%d").date()
        except (ValueError, KeyError):
            continue
        dated_items.append((d, r))
    if not dated_items:
        return None

    unit_type = ("L" if liquid else "kg") if any(_to_float(r.get("weight_kg")) > 0 for r in items) else "un"

    title = latest_name(dated_items)

    # Newest first; stable sort keeps CSV order within the same date.
    dated_items.sort(key=lambda t: t[0], reverse=True)

    history = []
    for d, r in dated_items:
        weight_kg = _to_float(r.get("weight_kg"))
        is_weight = weight_kg > 0
        size = weight_kg if is_weight else _to_float(r.get("qty")) or 1.0
        discount = _to_float(r.get("discount"))
        history.append({
            "date": d.isoformat(),
            "store": r.get("store", ""),
            "is_weight": is_weight,
            "pack": r["pack"],
            "qty": _to_float(r.get("qty")),
            "weight_kg": weight_kg if is_weight else None,
            "price": _to_float(r.get("total_price")) / size,
            "original_price": float(original_total(r)) / size if discount > 0 else None,
            "price_unit": unit_type if is_weight else "un",
            "discount": discount,
            "has_price": has_price(r),
            "free": is_free(r),
        })

    # Summary/chart unit = the unit most rows were sold in (ties -> kg, like
    # unit_type). A product bought 36x per-pack and once by weight must not
    # get a summary built from that single weighed row.
    # Free items are listed, but they are not a price (see prices.py).
    priced = [h for h in history if h["has_price"]]
    basis = priced or history
    sized_rows = sum(1 for h in basis if h["is_weight"])
    price_unit = unit_type if sized_rows * 2 >= len(basis) else "un"
    prices = [h["price"] for h in priced if h["price_unit"] == price_unit]
    # Plain left-to-right sum (not sum(), which is compensated on Python 3.12+)
    # so the average matches the JS port in index.html bit for bit.
    price_total = 0.0
    for p in prices:
        price_total += p
    summary = {
        "count": len(history),
        "price_unit": price_unit,
        "priced_count": len(prices),
        "free_count": sum(1 for h in history if h["free"]),
        "min": min(prices) if prices else None,
        "max": max(prices) if prices else None,
        "avg": price_total / len(prices) if prices else None,
    }

    return {
        "key": key,
        "title": title,
        "category": category or "(uncategorized — Lidl)",
        "unit_type": unit_type,
        "rows": history,
        "summary": summary,
    }


def compute_monthly_category_spend(rows, category_overrides=None):
    category_overrides = category_overrides or {}
    monthly = defaultdict(lambda: defaultdict(float))
    for r in rows:
        try:
            d = datetime.strptime(r["date"], "%Y-%m-%d").date()
        except (ValueError, KeyError):
            continue
        month_key = f"{d.year}-{d.month:02d}"
        override = category_overrides.get(normalize_name(r.get("name", "")))
        cat = override or r.get("category") or "(uncategorized)"
        monthly[month_key][cat] += _to_float(r.get("total_price"))
    return monthly


planner_bp = Blueprint("planner", __name__, template_folder="templates")


@planner_bp.route("/planner")
def planner():
    buffer_months = float(request.args.get("buffer", 2.0))
    window_months = float(request.args.get("window", 3.0))
    stale_months = float(request.args.get("stale", STALE_MONTHS_DEFAULT))
    show_stale = request.args.get("show_stale") == "true"
    sort_by = request.args.get("sort", "category")

    rows = load_items()
    overrides = load_overrides()
    category_overrides = load_category_overrides()
    known_categories = get_known_categories(rows, category_overrides)
    all_products = compute_product_stats(rows, overrides, category_overrides, buffer_months, window_months,
                                          stale_months)
    monthly_spend = compute_monthly_category_spend(rows, category_overrides)
    from staples import staples  # it builds on this file
    staple_data = staples(rows, [p for p in all_products if not p["stale"]], category_overrides)

    stale_count = sum(1 for p in all_products if p["stale"])
    products = all_products if show_stale else [p for p in all_products if not p["stale"]]

    months_sorted = sorted(monthly_spend.keys())
    all_categories = sorted({cat for m in monthly_spend.values() for cat in m.keys()})
    chart_series = {
        cat: [round(monthly_spend[m].get(cat, 0.0), 2) for m in months_sorted]
        for cat in all_categories
    }

    shopping_list = sorted(
        [p for p in products if p["stockable"] and p["suggested_buy"]],
        key=lambda p: (not p["running_low"], p["category"], p["name"]),
    )

    if sort_by == "spend":
        products.sort(key=lambda p: p["total_spend"], reverse=True)
    elif sort_by == "last":
        products.sort(key=lambda p: p["days_since_last"], reverse=True)
    else:
        products.sort(key=lambda p: (p["category"], p["name"]))

    return render_template(
        "planner.html",
        products=products,
        staple_data=staple_data,
        shopping_list=shopping_list,
        buffer_months=buffer_months,
        window_months=window_months,
        stale_months=stale_months,
        show_stale=show_stale,
        stale_count=stale_count,
        months=months_sorted,
        chart_categories=all_categories,
        chart_series=chart_series,
        sort_by=sort_by,
        known_categories=known_categories,
    )


@planner_bp.route("/staples.js")
def staples_js():
    """Shared with the public page, where GitHub Pages serves it."""
    return send_from_directory(BASE_DIR, "staples.js", max_age=0)


@planner_bp.route("/planner/history")
def product_history():
    """Read-only JSON: full purchase history for one product (by normalized key)."""
    key = request.args.get("key", "")
    if not key:
        abort(400)
    history = get_product_history(load_items(), key, load_category_overrides())
    if history is None:
        abort(404)
    return jsonify(history)


@planner_bp.route("/planner/toggle-stockable", methods=["POST"])
def toggle_stockable():
    key = request.form["key"]
    new_value = request.form["value"] == "true"
    overrides = load_overrides()
    overrides[key] = new_value
    save_overrides(overrides)
    push_to_github(f"toggle stockable: {key} -> {new_value}")
    return redirect(url_for(
        "planner.planner",
        buffer=request.form.get("buffer", 2.0),
        window=request.form.get("window", 3.0),
        stale=request.form.get("stale", STALE_MONTHS_DEFAULT),
        show_stale=request.form.get("show_stale", "false"),
        sort=request.form.get("sort", "category"),
    ))


@planner_bp.route("/planner/set-category", methods=["POST"])
def set_category():
    key = request.form["key"]
    category = request.form.get("category", "").strip()
    overrides = load_category_overrides()
    if category:
        overrides[key] = category
    else:
        # blank submission clears the override, falling back to the
        # receipt-derived guess (or "(uncategorized — Lidl)") again
        overrides.pop(key, None)
    save_category_overrides(overrides)
    push_to_github(f"set category: {key} -> {category or '(cleared)'}")
    return redirect(url_for(
        "planner.planner",
        buffer=request.form.get("buffer", 2.0),
        window=request.form.get("window", 3.0),
        stale=request.form.get("stale", STALE_MONTHS_DEFAULT),
        show_stale=request.form.get("show_stale", "false"),
        sort=request.form.get("sort", "category"),
    ))
