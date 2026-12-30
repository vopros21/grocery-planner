"""
staples.py — the "Staples" section of the planner: long-life items bought most often, which of
them get more expensive, and what price is low enough to buy extra. Own receipts only, no AI.

Thresholds: data/staples_config.json, read by this file and by the public page.
staples.js draws the section on both pages and has a port of the calculation for the
public one: change both (test_staples.py compares them).

  Like with like   Everything is worked out per shop AND pack size (pack_sizes in analysis.py).
                   One line whose size is unknown switches the signals off for the whole product.
  Rising           from the price BEFORE discount, so the end of a promotion is not a rise.
  Good price       from the price PAID. Free items are not a price (prices.py).
  Data             purchases from "signals_from" on, without the rows in
                   data/unverified_prices.json: no stored receipt confirms their price.

Receipts say what was paid, never what something costs today.
"""

import json
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path
from statistics import median

from analysis import (_to_float, is_liquid, is_wine, normalize_name, pack_sizes, resolve_category)
from prices import has_price, original_total

DATA = Path(__file__).resolve().parent / "data"


def load_config() -> dict:
    return json.loads((DATA / "staples_config.json").read_text(encoding="utf-8"))


def load_unverified() -> list[dict]:
    path = DATA / "unverified_prices.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else []


def row_key(row: dict) -> tuple:
    return (row["date"], row["store"], normalize_name(row["name"]), _to_float(row["qty"]), _to_float(row["total_price"]))


def percentile(values: list[float], p: float) -> float:
    v = sorted(values)
    at = (len(v) - 1) * p / 100
    low = int(at)
    return v[low] + (v[min(low + 1, len(v) - 1)] - v[low]) * (at - low)


def _day(row: dict) -> date | None:
    try:
        return date.fromisoformat((row.get("date") or "").strip())
    except ValueError:
        return None


def _line(row: dict, pack: dict | None) -> dict:
    """Prices per kg or L of one purchase; per item if the pack size is unknown."""
    qty = _to_float(row.get("qty")) or 1.0
    size = (_to_float(row.get("weight_kg")) if pack["size"] is None else pack["size"] * qty) if pack else qty
    return {"date": row["date"], "store": row.get("store", ""), "pack": pack["label"] if pack else None,
            "unit": pack["unit"] if pack else "un", "size": pack["size"] if pack else None,
            "paid": _to_float(row["total_price"]) / size, "shelf": float(original_total(row)) / size,
            "item": _to_float(row["total_price"]) / qty}


def _series(lines: list[dict], cfg: dict) -> dict:
    """The signals for one shop + pack size. `lines` is oldest first."""
    days = defaultdict(list)
    for x in lines:
        days[x["date"]].append(x["shelf"])
    dates = sorted(days)
    span = (date.fromisoformat(dates[-1]) - date.fromisoformat(dates[0])).days
    out = {k: lines[-1][k] for k in ("store", "pack", "unit", "size")}
    out.update(dates=len(dates), first=dates[0], last=dates[-1], rising=None, target=None, target_kind=None, lowest=None, usual=None,
               enough=len(dates) >= cfg["min_dates"] and span >= cfg["min_span_days"])
    if not out["enough"]:
        return out

    shelf = [median(days[d]) for d in dates]
    if len(shelf) > cfg["recent_dates"]:  # else there is nothing earlier to compare with
        before, now = median(shelf[:-cfg["recent_dates"]]), median(shelf[-cfg["recent_dates"]:])
        pct = (now / before - 1) * 100
        if pct >= cfg["rising_pct"] - 1e-9:
            out["rising"] = {"pct": pct, "before": before, "now": now, "from": dates[0], "to": dates[-1]}

    paid = [x["paid"] for x in lines]
    out["usual"] = median(paid)
    low = min(lines, key=lambda x: (round(x["paid"], 2), -date.fromisoformat(x["date"]).toordinal()))
    out["lowest"] = {k: low[k] for k in ("paid", "date", "store")}
    out["target"] = percentile(paid, cfg["good_price_percentile"])
    if len({round(p, 2) for p in paid}) == 1:
        out["target_kind"] = "constant"  # "no discounts seen"
    elif round(out["target"], 2) >= round(median(shelf), 2):
        out["target_kind"] = "usual"  # so rarely reduced that this "good price" is the normal one
    else:
        out["target_kind"] = "price"
    return out


def _best_store(series: list[dict], cfg: dict) -> dict | None:
    """The cheaper shop, only for comparable packs with enough data in both."""
    pairs = []
    for i, a in enumerate(series):
        for b in series[i + 1:]:
            if not (a["enough"] and b["enough"]) or a["store"] == b["store"] or a["unit"] != b["unit"]:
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
    priced = [(r, p) for r, p in zip(rows, packs) if has_price(r)]
    used = [(r, p) for r, p in priced if r["date"] >= cfg["signals_from"] and id(r) not in unverified]

    out = {"status": "ok", "series": [], "best_store": None, "last": None, "trend": [], "trend_pack": None, "trend_unit": None}
    lines = [_line(r, p) for r, p in priced]
    if lines:
        out["last"] = {k: lines[-1][k] for k in ("date", "store", "pack", "unit", "paid", "item")}
    if any(p is None for _, p in used):
        out["status"] = "size_unknown"
    elif used:
        groups = defaultdict(list)
        for r, p in used:
            groups[r.get("store", ""), p["label"], p["unit"]].append(_line(r, p))
        out["series"] = sorted((_series(g, cfg) for g in groups.values()),
                               key=lambda s: (not s["enough"], -s["dates"], s["store"], s["pack"]))
        out["best_store"] = _best_store(out["series"], cfg)
    if not any(s["enough"] for s in out["series"]) and out["status"] == "ok":
        out["status"] = "too_little"

    # The small trend: one shop + pack size (per item if sizes are unknown), older purchases too.
    if lines:
        main = out["series"][0] if out["series"] else lines[-1]
        per_item = out["status"] == "size_unknown"
        out["trend_pack"], out["trend_unit"], out["trend_store"] = (None if per_item else main["pack"]), ("un" if per_item else main["unit"]), main["store"]
        out["trend"] = [{"date": x["date"], "paid": x["item"] if per_item else x["paid"]} for x in lines if x["store"] == main["store"]
                        and (per_item or (x["pack"], x["unit"]) == (main["pack"], main["unit"]))]
    return out


def compute_staples(rows: list[dict], products: list[dict], category_overrides: dict, unverified: list[dict], cfg: dict) -> dict:
    """`products` comes from compute_product_stats: stockable flag, shopping dates and quantity to buy are taken from there."""
    left, doubtful = Counter(row_key(u) for u in unverified), set()
    groups = defaultdict(list)
    for r in rows:
        groups[normalize_name(r.get("name") or "")].append(r)
        if left[row_key(r)] > 0:
            left[row_key(r)] -= 1
            doubtful.add(id(r))

    staples = sorted((p for p in products if p["stockable"]), key=lambda p: (-p["purchase_dates_count"], p["key"]))
    items = []
    for p in staples:
        own = groups[p["key"]]
        items.append({**{k: p[k] for k in ("key", "name", "purchase_dates_count", "suggested_buy", "unit_type", "running_low")},
                      **product_signals(own, p["key"], resolve_category(p["key"], own, category_overrides), cfg, doubtful)})
    window = [r for p in staples for r in groups[p["key"]] if (r.get("date") or "") >= cfg["signals_from"]]
    return {"from": cfg["signals_from"], "to": max((r["date"] for r in window), default=None),
            "unverified_rows": sum(1 for r in window if id(r) in doubtful),
            "top": items[:cfg["top"]],
            "rising": [i for i in items[cfg["top"]:] if any(s["rising"] for s in i["series"])],
            "skipped": {s: sum(1 for i in items if i["status"] == s) for s in ("size_unknown", "too_little")}}


def staples(rows, products, category_overrides) -> dict:
    return compute_staples(rows, products, category_overrides, load_unverified(), load_config())
