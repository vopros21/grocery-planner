"""
weights.py — guess a line's weight_kg from earlier purchases and the price paid.

weight_kg in items.csv is for the whole line (2 packs of 275 g = 0.55), so
everything here is compared per ONE unit of qty, at the price before discount.

  pack   Same product at the same price: same size (FUET EXTRA 2.19 -> 0.175).
         At a new price, the size bought at the nearest price, if that is
         within PRICE_DRIFT; further off is probably another pack size.
  loose  Sold by weight: price / last EUR per kg, same store if possible.
         Only an estimate, the price per kg changes.
"""

from analysis import _to_float, normalize_name

PRICE_DRIFT = 0.25


def _list_price(row: dict) -> float:
    """Price of one unit before discount."""
    qty = _to_float(row.get("qty")) or 1.0
    return (_to_float(row.get("total_price")) + _to_float(row.get("discount"))) / qty


def _is_pack_size(kg: float) -> bool:
    """Packs come in multiples of 5 g; scales print 0.826."""
    grams = kg * 1000
    return abs(grams - 5 * round(grams / 5)) < 0.01


def build_history(rows: list[dict]) -> dict:
    """{normalized name: [(date, store, unit price, unit kg)]}, oldest first."""
    history = {}
    for r in rows:
        kg, price = _to_float(r.get("weight_kg")), _list_price(r)
        if kg <= 0 or price <= 0:
            continue
        qty = _to_float(r.get("qty")) or 1.0
        history.setdefault(normalize_name(r.get("name") or ""), []).append(
            (r.get("date") or "", r.get("store") or "", price, kg / qty))
    for seen in history.values():
        seen.sort(key=lambda s: s[0])
    return history


def suggest_weight(item: dict, history: dict) -> dict | None:
    """{"weight_kg": "0.55", "kind": "pack" | "loose"}, or None if unknown."""
    seen = history.get(normalize_name(item.get("name") or ""))
    price = _list_price(item)
    if not seen or price <= 0:
        return None

    if item.get("needs_weight") or not all(_is_pack_size(s[3]) for s in seen):
        kind = "loose"
        same_store = [s for s in seen if s[1] == item.get("store")]
        _, _, last_price, last_kg = (same_store or seen)[-1]
        unit_kg = price * last_kg / last_price
    else:
        kind = "pack"
        # Nearest price; the latest purchase wins a tie.
        _, _, near_price, unit_kg = min(
            reversed(seen), key=lambda s: round(abs(s[2] - price), 2))
        if abs(near_price - price) > PRICE_DRIFT * near_price:
            return None

    kg = round(unit_kg * (_to_float(item.get("qty")) or 1.0), 3)
    return {"weight_kg": f"{kg:g}", "kind": kind} if kg > 0 else None
