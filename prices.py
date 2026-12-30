"""
prices.py — the one price model. Every price in Grocer is the price PAID.

A receipt line, in items.csv and in pending.json:

  total_price   paid_total: the money actually paid for the whole line
  discount      total saving on the whole line, positive, 0 if there was none.
                It is ALREADY taken off total_price: never subtract it again.
  unit_price    paid price of one unit of qty = total_price / qty

Worked out when needed, not stored:

  original_total      = total_price + discount
  paid price per kg/L = total_price / weight_kg   (weight_kg is for the whole line)

Only the parsers in parse_receipt.py know how a shop prints its discounts (Lidl
prints the price before, Continente after). Nothing after them does shop-specific maths.
The saving can be larger than what was paid; that is normal.
"""

from decimal import Decimal, InvalidOperation

ZERO = Decimal(0)


def dec(value) -> Decimal:
    """Any stored or typed number as an exact Decimal; blank or unreadable is 0."""
    try:
        d = Decimal(str(value).strip())
    except InvalidOperation:
        return ZERO
    return d if d.is_finite() else ZERO


def original_total(row: dict) -> Decimal:
    """What the line would have cost without its discount."""
    return dec(row.get("total_price")) + dec(row.get("discount"))


def paid_per_unit(total, qty) -> Decimal:
    """Paid price of one unit of qty. A missing qty counts as 1."""
    return dec(total) / (dec(qty) or 1)


def csv_number(value, places: int = 4) -> str:
    """A number as items.csv writes it: "3.18", "1.0". Only a price per unit that does
    not divide evenly (5.00 / 3) is cut, to `places` decimals; totals are exact."""
    return str(float(round(dec(value), places)))
