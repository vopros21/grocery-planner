"""
staples.py — the two price sections of the planner: "Worth buying on promo" and "Staples".
Long-life items only (the stockable flag). Own receipts only, no AI.

Thresholds: data/staples_config.json, read by this file and by the public page.
staples.js draws the sections on both pages and has a port of the calculation for the
public one: change both (test_staples.py compares them).

  Like with like   Everything is worked out per shop AND pack size (pack_sizes in analysis.py);
                   last paid, promo price and lowest always belong to the same shop and pack.
  Size unknown     Then per item instead, and one line per shop and shelf price: another price may
                   be another size. Never a rising signal for such a product.
  Rising           from the price BEFORE discount, so the end of a promotion is not a rise.
  Usual promo      median price PAID on discounted purchases, from promo_min_dates dates on.
  Data             purchases from "signals_from" on, without free items (prices.py), rows in
                   data/unverified_prices.json (no stored receipt confirms the price) and rows
                   whose weight was only suggested (weight_source, see README).

Receipts say what was paid, never what something costs today.
"""

import json
import re
from collections import Counter, defaultdict
from datetime import date, timedelta
from pathlib import Path
from statistics import median

from analysis import (_to_float, is_liquid, is_wine, normalize_name, pack_sizes, resolve_category)
from prices import has_price, original_total

# Sold by weight, by the marks in Continente's names. Without a weight its price says nothing.
WEIGHED_NAME_RE = re.compile(r"\b(ls|frac|kg)\b")
DATA = Path(__file__).resolve().parent / "data"


def load_config() -> dict:
    return json.loads((DATA / "staples_config.json").read_text(encoding="utf-8"))


def load_unverified() -> list[dict]:
    path = DATA / "unverified_prices.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else []


def row_key(row: dict) -> tuple:
    return (row["date"], row["store"], normalize_name(row["name"]), _to_float(row["qty"]), _to_float(row["total_price"]))


def _day(row: dict) -> date | None:
    try:
        return date.fromisoformat((row.get("date") or "").strip())
    except ValueError:
        return None


def _line(row: dict, pack: dict | None) -> dict:
    """Prices per kg or L of one purchase; per item if `pack` is None."""
    qty = _to_float(row.get("qty")) or 1.0
    size = (_to_float(row.get("weight_kg")) if pack["size"] is None else pack["size"] * qty) if pack else qty
    return {"date": row["date"], "store": row.get("store", ""), "pack": pack["label"] if pack else "per item",
            "unit": pack["unit"] if pack else "un", "size": pack["size"] if pack else None,
            "paid": _to_float(row["total_price"]) / size, "shelf": float(original_total(row)) / size,
            "item": _to_float(row["total_price"]) / qty, "promo": _to_float(row.get("discount")) > 0}


def _group(x: dict) -> tuple:
    """Lines that may be compared."""
    return x["store"], x["pack"], x["unit"], f"{x['shelf']:.2f}" if x["unit"] == "un" else ""


def _series(lines: list[dict], cfg: dict) -> dict:
    """The signals for one shop + pack size. `lines` is oldest first."""
    days = defaultdict(list)
    for x in lines:
        days[x["date"]].append(x["shelf"])
    dates, last = sorted(days), lines[-1]
    span = (date.fromisoformat(dates[-1]) - date.fromisoformat(dates[0])).days
    enough = len(dates) >= cfg["min_dates"] and span >= cfg["min_span_days"]
    out = {**{k: last[k] for k in ("store", "pack", "unit", "size")}, "dates": len(dates), "span": span, "first": dates[0], "enough": enough,
           "last": {k: last[k] for k in ("date", "paid", "shelf", "item")}, "usual": median(x["paid"] for x in lines),
           "rising": None, "lowest": None, "promo": None}

    promos = [x for x in lines if x["promo"]]
    promo_dates = sorted({x["date"] for x in promos})
    if len(promo_dates) == 1:
        out["promo"] = {"kind": "one", "price": min(x["paid"] for x in promos), "date": promo_dates[0], "dates": 1}
    elif enough and len(promo_dates) >= cfg["promo_min_dates"]:
        price = median(x["paid"] for x in promos)
        out["promo"] = {"kind": "usual", "price": price, "date": promo_dates[-1], "dates": len(promo_dates),
                        "saving_pct": (1 - price / last["shelf"]) * 100}
    elif enough and not promos:
        out["promo"] = {"kind": "none", "price": None, "date": None, "dates": 0}
    if not enough:
        return out

    low = min(lines, key=lambda x: (round(x["paid"], 2), -date.fromisoformat(x["date"]).toordinal()))
    out["lowest"] = {"paid": low["paid"], "date": low["date"]}
    if len(dates) > cfg["recent_dates"] and last["unit"] != "un":
        shelf = [median(days[d]) for d in dates]
        before, now = median(shelf[:-cfg["recent_dates"]]), median(shelf[-cfg["recent_dates"]:])
        pct = (now / before - 1) * 100
        if pct >= cfg["rising_pct"] - 1e-9:
            out["rising"] = {"pct": pct, "before": before, "now": now, "from": dates[0], "to": dates[-1]}
    return out


def _best_store(series: list[dict], cfg: dict) -> dict | None:
    """The cheaper shop, only for comparable packs with enough data in both."""
    pairs = []
    for i, a in enumerate(series):
        for b in series[i + 1:]:
            if not (a["enough"] and b["enough"]) or "un" in (a["unit"], b["unit"]) or a["store"] == b["store"] or a["unit"] != b["unit"]:
                continue
            if a["size"] is None or b["size"] is None:
                same = a["size"] == b["size"]
            else:
                same = abs(a["size"] - b["size"]) <= max(a["size"], b["size"]) * cfg["comparable_size_pct"] / 100
            if same:
                pairs.append((a, b))
    if not pairs:
        return None
    a, b = max(pairs, key=lambda p: p[0]["dates"] + p[1]["dates"])
    if b["usual"] < a["usual"]:
        a, b = b, a
    return {"store": None if round(a["usual"], 2) == round(b["usual"], 2) else a["store"], "price": a["usual"],
            "other": b["store"], "other_price": b["usual"], "unit": a["unit"]}


def product_signals(rows: list[dict], key: str, category: str, cfg: dict, unverified: set[int]) -> dict:
    """`rows`: every purchase of one product. `unverified`: id() of the rows not to trust."""
    rows = sorted((r for r in rows if _day(r)), key=lambda r: r["date"])
    packs = pack_sizes(rows, is_liquid(category, key), is_wine(category, key))
    weighed = any(p and p["label"] == "by weight" for p in packs) or bool(WEIGHED_NAME_RE.search(key))
    priced = [(r, p) for r, p in zip(rows, packs) if has_price(r) and (p or not weighed)]
    used = [(r, p) for r, p in priced if r["date"] >= cfg["signals_from"] and id(r) not in unverified
            and r.get("weight_source") != "suggested"]
    per_item = any(p is None for _, p in used)

    lines = [_line(r, None if per_item else p) for r, p in priced if per_item or p]
    trends, groups = defaultdict(list), defaultdict(list)
    for x in lines:
        trends[_group(x)].append({"date": x["date"], "paid": x["paid"]})
    for r, p in used:
        x = _line(r, None if per_item else p)
        groups[_group(x)].append(x)
    series = [{**_series(g, cfg), "trend": trends[k]} for k, g in groups.items()]  # the trend has older purchases too
    series.sort(key=lambda s: (not s["enough"], -s["dates"], s["store"], s["pack"], s["last"]["shelf"]))
    return {"per_item": per_item, "series": series, "best_store": _best_store(series, cfg)}


def _promo_offer(item: dict) -> dict | None:
    """The shop + pack where waiting for the promotion saves most, against its last shelf price."""
    def outdated(s):  # size unknown, and a later shelf price in that shop is already as low as the promotion
        return s["unit"] == "un" and any(x["store"] == s["store"] and x["last"]["date"] > s["last"]["date"]
                                         and x["last"]["shelf"] < s["promo"]["price"] + 0.005 for x in item["series"])

    offers = [s for s in item["series"] if s["promo"] and s["promo"]["kind"] == "usual" and s["promo"]["saving_pct"] > 0 and not outdated(s)]
    if not offers:
        return None
    s = max(offers, key=lambda s: s["promo"]["saving_pct"])
    # Another pack whose last price was even lower per kg or L, promotion or not.
    cheaper = [c for c in item["series"] if c is not s and c["unit"] == s["unit"] != "un" and c["last"]["paid"] < s["promo"]["price"] - 0.005]
    c = min(cheaper, key=lambda c: c["last"]["paid"], default=None)
    return {**{k: s[k] for k in ("store", "pack", "unit", "size")}, "price": s["promo"]["price"], "dates": s["promo"]["dates"],
            "normal": s["last"]["shelf"], "normal_date": s["last"]["date"], "saving_pct": s["promo"]["saving_pct"],
            "cheaper": c and {"store": c["store"], "pack": c["pack"], "unit": c["unit"], "paid": c["last"]["paid"], "date": c["last"]["date"]}}


def compute_staples(rows: list[dict], products: list[dict], category_overrides: dict, unverified: list[dict], cfg: dict,
                    today: date | None = None) -> dict:
    """`products` comes from compute_product_stats: stockable flag, shopping dates and quantity to buy are taken from there."""
    left, doubtful = Counter(row_key(u) for u in unverified), set()
    groups = defaultdict(list)
    for r in rows:
        groups[normalize_name(r.get("name") or "")].append(r)
        if left[row_key(r)] > 0:
            left[row_key(r)] -= 1
            doubtful.add(id(r))

    since = ((today or date.today()) - timedelta(days=cfg["rank_days"])).isoformat()

    def recent(p):
        return len({r["date"] for r in groups[p["key"]] if _day(r) and r["date"] >= since})

    staples = sorted((p for p in products if p["stockable"]), key=lambda p: (-recent(p), -p["purchase_dates_count"], p["key"]))
    items = []
    for p in staples:
        own = groups[p["key"]]
        items.append({**{k: p[k] for k in ("key", "name", "suggested_buy", "unit_type", "running_low")}, "recent_dates": recent(p),
                      **product_signals(own, p["key"], resolve_category(p["key"], own, category_overrides), cfg, doubtful)})
        items[-1]["offer"] = _promo_offer(items[-1])
    promo = sorted((i for i in items if i["offer"] and i["recent_dates"]), key=lambda i: (-round(i["offer"]["saving_pct"], 6), i["key"]))
    chosen = {i["key"] for i in promo}
    rest = [i for i in items if i["key"] not in chosen]
    top = [i for i in rest if i["recent_dates"]][:cfg["top"]]
    chosen |= {i["key"] for i in top}

    def rising(i):
        return any(s["rising"] for s in i["series"])

    window = [r for p in staples for r in groups[p["key"]] if (r.get("date") or "") >= cfg["signals_from"]]
    return {"from": cfg["signals_from"], "to": max((r["date"] for r in window), default=None), "rank_days": cfg["rank_days"],
            "promo_show": cfg["promo_show"], "promo": promo, "top": top,
            "rising": [i for i in items if rising(i) and i["key"] not in chosen],
            "rising_count": sum(1 for i in items if rising(i)),
            "judged": sum(1 for i in items if any(s["enough"] and s["unit"] != "un" for s in i["series"])),
            "unverified_rows": sum(1 for r in window if id(r) in doubtful),
            "suggested_rows": sum(1 for r in window if r.get("weight_source") == "suggested")}


def staples(rows, products, category_overrides) -> dict:
    return compute_staples(rows, products, category_overrides, load_unverified(), load_config())
