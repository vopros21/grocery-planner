"""
parse_receipt.py — extract line items from Continente and Lidl receipts.

read_receipt(path) returns {"store", "date", "number", "items", "check"}:

  items   list of dicts, one per product line. Money is Decimal and follows the
          price model in prices.py:
            name, category, qty, weight_kg, iva_band, store, date
            total_price   paid for the whole line, after discounts
            discount      saving on the whole line (already taken off), 0 if none
            unit_price    total_price / qty
            printed_total the amount printed on the item's own line
            needs_weight  True if weight must be filled in manually
  check   does it add up to the total on the receipt? See _check().

parse_receipt(path) returns only the items.

This is the only file that knows how each shop prints its discounts:
  Lidl        prints the price BEFORE the discount, so the discount lines are subtracted.
  Continente  prints the price PAID, so the savings are only recorded.
"""

import re
import sys
import pdfplumber
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from prices import ZERO, paid_per_unit

# -------------------------------------------------------------------
# Helpers
# -------------------------------------------------------------------

STORE_PATTERNS = {
    "Continente": re.compile(r"CONTINENTE", re.I),
    "Lidl": re.compile(r"LIDL", re.I),
}

# Items sold by weight have these suffixes in Continente receipts
WEIGHT_SUFFIXES = re.compile(r"\bLS\b|\bFRAC\b|\bKG\b", re.I)

# Section header lines (end with ":")
CATEGORY_RE = re.compile(r"^([A-ZÀ-Ú][^\n:]{2,40}):$")

# Standard single-price line: starts with (A/B/C) + name + price
ITEM_LINE_RE = re.compile(
    r"^\(([ABC])\)\s+(.+?)\s+([\d]+[,.][\d]{2})$"
)

# Item line with no price yet (next line will be "N X price  total")
ITEM_NO_PRICE_RE = re.compile(r"^\(([ABC])\)\s+(.+)$")

# Multi-unit continuation line:  "2 X 1,15  2,30", or weighed: "4,242 X 0,99 4,20"
MULTI_UNIT_RE = re.compile(
    r"^(\d+(?:[,.]\d+)?)\s+[Xx]\s+([\d]+[,.][\d]{2})\s+([\d]+[,.][\d]{2})$"
)

# Savings on the item above, already taken off its printed price. "ACUMULA EM CARTAO"
# is NOT one of them: that is card credit for a later purchase.
SAVING_RE = re.compile(r"^(?:POUPANCA|DESCONTO\s+DIRETO)\s+([\d]+[,.][\d]{2})$", re.I)
# Bottle/can deposit: "NS VALOR DE DEPOSITO 2UN  0,20", or with the price on the next line.
CONTINENTE_DEPOSIT_RE = re.compile(r"^NS\s+VALOR\s+DE\s+DEPOSITO\b.*?(?:\s([\d]+[,.][\d]{2}))?$", re.I)
SUBTOTAL_RE = re.compile(r"^SUBTOTAL\b", re.I)
# Some receipts (e.g. Wells pharmacy, still under the Continente umbrella) have
# no SUBTOTAL line at all — they go straight to TOTAL A PAGAR instead. Also
# guard on the %IVA breakdown table header as a second, format-agnostic
# fallback in case a future receipt variant has neither marker.
TOTAL_RE = re.compile(r"^TOTAL\s+A\s+PAGAR\b", re.I)
IVA_TABLE_HEADER_RE = re.compile(r"^%IVA\b", re.I)

# Date formats seen across receipts:
#   Continente: "13/06/2026" (DD/MM/YYYY)
#   Lidl:       "Data de Venda:   2026-07-02" (already ISO YYYY-MM-DD)
DATE_DDMMYYYY_RE = re.compile(r"\b(\d{2}/\d{2}/\d{4})\b")
DATE_ISO_RE = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")


AMOUNT = r"(\d{1,3}(?:\.\d{3})+,\d{2}|\d+[,.]\d{2})"  # 96,90 or 1.790,08


def _parse_price(s: str) -> Decimal:
    if "," in s:
        s = s.replace(".", "").replace(",", ".")
    return Decimal(s)


def _item(name, qty, printed_total, iva, store, date, category="", needs_weight=False) -> dict:
    return {"name": name, "qty": qty, "unit_price": ZERO, "total_price": printed_total,
            "printed_total": printed_total, "discount": Decimal("0.00"), "category": category,
            "needs_weight": needs_weight, "weight_kg": "", "store": store, "date": date, "iva_band": iva}


def _finish(items: list[dict]) -> list[dict]:
    for i in items:
        i["unit_price"] = paid_per_unit(i["total_price"], i["qty"])
    return items


def _detect_store(lines: list[str]) -> str:
    for line in lines[:15]:
        for store, pat in STORE_PATTERNS.items():
            if pat.search(line):
                return store
    return "Unknown"


def _detect_date(lines: list[str]) -> str:
    for line in lines[:20]:
        m = DATE_DDMMYYYY_RE.search(line)
        if m:
            try:
                return datetime.strptime(m.group(1), "%d/%m/%Y").strftime("%Y-%m-%d")
            except ValueError:
                pass
        m = DATE_ISO_RE.search(line)
        if m:
            return m.group(1)
    return datetime.today().strftime("%Y-%m-%d")


def extract_text_dedup(page, x_tolerance: float = 1, y_tolerance: float = 1) -> str:
    """
    Rebuild a pdfplumber page's text char-by-char, de-colliding glyphs whose
    bounding boxes overlap on the same line, instead of using page.extract_text()
    directly.

    Bug this fixes: on some Lidl receipts a long product name overruns its
    column and the printer stacks a price/qty fragment directly on top of the
    tail of the name (same line, same x-range) instead of in its own column —
    e.g. "SteamBrew Cerveja Artesanal" + "0,99" both occupy x=142-166 on the
    same line. page.extract_text() sorts purely by x-position, so it interleaves
    the two overlapping runs character-by-character: "Arte0s,a9n9al". Confirmed
    via page.chars inspection against a real receipt (250002288620260730718462.pdf)
    — this is a genuine defect in the source PDF's character placement, not a
    pdfplumber sorting quirk or an OCR issue.

    Fix: group chars into lines by top (y), sort by x0, and when two chars'
    boxes overlap, keep the letter and drop the digit/punctuation intruder —
    the real price/qty is always also present later on the line as its own
    separated token, so nothing is lost by dropping the intruder itself (see
    LIDL_MULTI_UNIT_NO_UNITPRICE_RE below for how the dropped unit price is
    recovered from total_price / qty instead).

    Verified to be byte-identical to page.extract_text() on every line of a
    real receipt where no collision occurs — safe drop-in replacement.
    """
    from collections import defaultdict

    lines_by_top = defaultdict(list)
    for c in page.chars:
        lines_by_top[round(c["top"] / y_tolerance) * y_tolerance].append(c)

    out_lines = []
    for top in sorted(lines_by_top.keys()):
        cs = sorted(lines_by_top[top], key=lambda c: c["x0"])
        kept = []
        for c in cs:
            if kept and c["x0"] < kept[-1]["x1"] - 0.5:
                prev = kept[-1]
                if prev["text"].isalpha() and not c["text"].isalpha():
                    continue  # drop digit/punct intruder, keep the letter
                if c["text"].isalpha() and not prev["text"].isalpha():
                    kept[-1] = c  # letter wins over digit/punct
                continue  # both same type colliding: keep first, drop second
            kept.append(c)

        line_text, prev_x1 = "", None
        for c in kept:
            if prev_x1 is not None and c["x0"] - prev_x1 > x_tolerance * 2:
                line_text += " "
            line_text += c["text"]
            prev_x1 = c["x1"]
        out_lines.append(line_text)

    return "\n".join(out_lines)


# -------------------------------------------------------------------
# Lidl-specific patterns
# -------------------------------------------------------------------
# Lidl format differs from Continente in several ways:
#   - No per-item category headers — items aren't grouped by section
#   - IVA band comes AFTER the price, not in parens before the name:
#       "GELADO CHUPA CHUPA COLA            3,69 A"
#   - Weight items print actual weight on the line right below the item —
#     no manual weight entry needed, unlike Continente's LS/FRAC/KG items:
#       "LIMAO                              0,83 B"
#       "  0,296 kg x 2,79   EUR/kg"
#   - The listed item price is the PRE-discount (shelf) price. A DESCONTO
#     line below it gives the euro amount to subtract:
#       "SALSICHAS FRESCAS DE PORCO         3,50 A"
#       "  0,588 kg x 5,95   EUR/kg"
#       "    DESCONTO 20%                  -0,71"
#     This is the opposite convention from Continente's POUPANCA, where
#     VALOR is already the paid price. To keep total_price meaning "amount
#     actually paid" consistently across stores, the discount is subtracted
#     here (Continente's is not, see SAVING_RE).
#   - No SUBTOTAL line; item list ends at "Total    10,19"

LIDL_ITEM_RE = re.compile(
    r"^(.+?)\s+([\d]+[,.][\d]{2})\s+([A-Z])$"
)

# Multi-unit line: "CROQUETE DE CARNE 0,85 x 4    3,40 A"
#   name, then UNIT_PRICE, "x", QTY, then TOTAL_PRICE, then band.
# Checked BEFORE LIDL_ITEM_RE — otherwise LIDL_ITEM_RE's non-greedy name
# group happily swallows "0,85 x 4" into the name (since it only anchors
# on the final PRICE + BAND at end of line), leaving qty stuck at 1.0 and
# unit_price wrongly equal to total_price.
LIDL_MULTI_UNIT_RE = re.compile(
    r"^(.+?)\s+([\d]+[,.][\d]{2})\s+[Xx]\s*(\d+)\s+([\d]+[,.][\d]{2})\s+([A-Z])$"
)

# Fallback for the name/price-collision bug that extract_text_dedup() fixes
# (see its docstring): when the colliding unit-price token fully overlapped a
# letter, dedup keeps the letter and the intruding digits are dropped
# entirely — so the unit price is missing from the line, e.g.
#   "SteamBrew Cerveja Artesanal x 2 1,98 A"   (no standalone unit price)
# instead of
#   "SteamBrew Cerveja Artesanal 0,99 x 2 1,98 A"
# Checked after LIDL_MULTI_UNIT_RE fails to match. unit_price is recovered
# as total_price / qty.
LIDL_MULTI_UNIT_NO_UNITPRICE_RE = re.compile(
    r"^(.+?)\s+[Xx]\s*(\d+)\s+([\d]+[,.][\d]{2})\s+([A-Z])$"
)

LIDL_WEIGHT_RE = re.compile(
    r"^([\d]+[,.]\d+)\s+kg\s+[Xx]\s+([\d]+[,.][\d]{2})\s+EUR/kg$", re.I
)

# Older layout: the item line has only the total, qty and unit price come below it:
#   "SteamBrew Cerveja Artesanal 1,98 A"
#   "2 x 0,99"
LIDL_QTY_BELOW_RE = re.compile(r"^(\d+)\s*[Xx]\s*([\d]+[,.][\d]{2})$")

# Discount on the item above. Every label found in the receipts so far:
#   "Promoção -0,20", "Promoção Lidl Plus -0,80", "DESCONTO 20% -0,71",
#   "Promocao Pague1,65E -0,44", "PromocaoPague 1,39E -0,35",
#   "Promocao 4e1Gratis -0,45", "Promocao L12P2,39E -0,37"
# So: anything may stand between the first word and the amount at the end. The minus
# may be missing only after the plain labels, where OCR can lose it.
LIDL_DISCOUNT_RE = re.compile(
    r"^(?:(?:Promo[cç][aã]o|DESCONTO).*?\s-\s?|(?:Promo[cç][aã]o(?:\s+Lidl\s+Plus)?|DESCONTO\s+\d+\s?%)\s+)"
    r"([\d]+[,.][\d]{2})$", re.I
)

# Bottle/can deposit ("Depósito 0.10") — the 0,10€ is refundable via the
# in-store return machine, not money actually spent on groceries. Excluded
# from the item list entirely rather than categorised, per Mike.
# Counted in the check against the total.
LIDL_DEPOSIT_RE = re.compile(r"^Dep[oó]sito\b.*?([\d]+[,.][\d]{2})(?:\s+[A-Z])?$", re.I)

# End-of-items marker: "Total    10,19" — must NOT match "Total Poupança"
# (the savings-summary line further down), so it requires a number right
# after "Total".
LIDL_TOTAL_RE = re.compile(rf"^Total\s+{AMOUNT}$", re.I)


def parse_lidl(lines: list[str], store: str, date: str) -> tuple[list[dict], dict]:
    """(items, facts for _check)"""
    items, deposits, total = [], ZERO, None
    after_deposit = False  # "2 x 0,10" below a deposit belongs to the deposit

    end = len(lines)
    for n, raw in enumerate(lines):
        line = raw.strip()

        # Stop at the Total line or MULTIBANCO — everything below is
        # payment/tax-summary info, not items. Lidl receipts have no
        # SUBTOTAL marker at all.
        m = LIDL_TOTAL_RE.match(line)
        if m or line.upper().startswith("MULTIBANCO"):
            total, end = _parse_price(m.group(1)) if m else None, n
            break

        m = LIDL_WEIGHT_RE.match(line)
        if m:
            if items:
                items[-1].update(weight_kg=_parse_price(m.group(1)), weight_source="receipt")
            continue

        # The printed price is before discount, so this is where it is taken off.
        m = LIDL_DISCOUNT_RE.match(line)
        if m:
            if items:
                items[-1]["discount"] += _parse_price(m.group(1))
                items[-1]["total_price"] -= _parse_price(m.group(1))
            continue

        m = LIDL_QTY_BELOW_RE.match(line)
        if m:
            qty = Decimal(m.group(1))
            if items and not after_deposit and qty * _parse_price(m.group(2)) == items[-1]["printed_total"]:
                items[-1]["qty"] = qty
            continue

        # ── Bottle/can deposit — not a purchase, but part of the total ──
        m = LIDL_DEPOSIT_RE.match(line)
        if m:
            deposits += _parse_price(m.group(1))
            after_deposit = True
            continue

        # Multi-unit patterns come before the plain one (see LIDL_MULTI_UNIT_RE),
        # or the "x N" gets absorbed into the name.
        m = LIDL_MULTI_UNIT_RE.match(line)
        if m:
            name, _unit, qty, printed, iva = m.groups()
        elif m := LIDL_MULTI_UNIT_NO_UNITPRICE_RE.match(line):
            name, qty, printed, iva = m.groups()
        elif m := LIDL_ITEM_RE.match(line):
            name, printed, iva = m.groups()
            qty = 1
        else:
            continue  # headers, dashes
        # Lidl prints no sections, so there is no category here. The review UI
        # suggests one from category_overrides.json.
        items.append(_item(name.strip(), Decimal(qty), _parse_price(printed), iva, store, date))
        after_deposit = False

    # "¦ Total Poupança ¦" with "¦ 1,23EUR ¦" on the next line. A check, not a discount.
    savings = None
    for n in range(end, len(lines) - 1):
        if re.search(r"Total\s+Poupan[cç]a", lines[n], re.I):
            m = re.search(rf"{AMOUNT}\s*EUR", lines[n] + " " + lines[n + 1])
            savings = _parse_price(m.group(1)) if m else None
            break
    # Returned bottles, used as payment: "DEPOSITO 0,70" below the total.
    adjustments = [(m.group(0), _parse_price(m.group(1))) for line in lines[end:]
                   if (m := LIDL_DEPOSIT_RE.match(line.strip()))]
    return _finish(items), {"total": total, "deposits": deposits, "savings": savings, "adjustments": adjustments}


# -------------------------------------------------------------------
# Main parser
# -------------------------------------------------------------------

def parse_continente(lines: list[str], store: str, date: str) -> tuple[list[dict], dict]:
    """(items, facts for _check)"""
    items, deposits = [], ZERO
    current_category = "Uncategorised"
    pending = None          # (iva, name) of an item, or "deposit", whose price is on the next line

    end = len(lines)
    for n, raw in enumerate(lines):
        line = raw.strip()
        if not line:
            continue

        # Stop at SUBTOTAL, TOTAL A PAGAR, or the %IVA breakdown table header —
        # everything below any of these is payment/tax-summary info, not items.
        # Not every receipt has SUBTOTAL (e.g. Wells goes straight to TOTAL A
        # PAGAR), so all three markers are checked.
        if SUBTOTAL_RE.match(line) or TOTAL_RE.match(line) or IVA_TABLE_HEADER_RE.match(line):
            end = n
            break

        m = CATEGORY_RE.match(line)
        if m:
            current_category = m.group(1).strip()
            pending = None
            continue

        # The printed price is the price paid: the saving is recorded, never subtracted.
        m = SAVING_RE.match(line)
        if m:
            if items:
                items[-1]["discount"] += _parse_price(m.group(1))
            pending = None
            continue

        # Deposit — not a purchase, but part of the total.
        m = CONTINENTE_DEPOSIT_RE.match(line)
        if m:
            if m.group(1):
                deposits += _parse_price(m.group(1))
            pending = None if m.group(1) else "deposit"
            continue

        # ── Multi-unit continuation  "2 X 1,15  2,30" ───────────────
        m = MULTI_UNIT_RE.match(line) if pending else None
        if m:
            amount, printed = _parse_price(m.group(1)), _parse_price(m.group(3))
            if pending == "deposit":
                deposits += printed
            else:
                iva, name = pending
                # "4,242 X 0,99" is one piece of 4.242 kg, not 4.242 pieces.
                weighed = amount != amount.to_integral_value()
                items.append(_item(name, Decimal(1) if weighed else amount, printed, iva, store, date, current_category,
                                   not weighed and bool(WEIGHT_SUFFIXES.search(name))))
                if weighed:
                    items[-1].update(weight_kg=amount, weight_source="receipt")
            pending = None
            continue

        m = ITEM_LINE_RE.match(line)
        if m:
            iva, name, printed = m.group(1), m.group(2).strip(), m.group(3)
            items.append(_item(name, Decimal(1), _parse_price(printed), iva, store, date, current_category,
                               bool(WEIGHT_SUFFIXES.search(name))))
            pending = None
            continue

        # Item line without price: a multi-unit line follows. Anything else
        # ("ACUMULA EM CARTAO", notes) is not about the price paid.
        m = ITEM_NO_PRICE_RE.match(line)
        pending = (m.group(1), m.group(2).strip()) if m else None

    facts = {"total": None, "deposits": deposits, "savings": None, "adjustments": []}
    for raw in lines[end:]:
        line = raw.strip()
        if m := re.match(rf"^(?:SUBTOTAL|TOTAL\s+A\s+PAGAR)\s+{AMOUNT}$", line, re.I):
            if facts["total"] is None:  # SUBTOTAL if there is one: it is before receipt-level discounts
                facts["total"] = _parse_price(m.group(1))
        elif m := re.match(rf"^Total\s+de\s+descontos\s+e\s+poupancas\s+{AMOUNT}$", line, re.I):
            facts["savings"] = _parse_price(m.group(1))
        elif m := re.match(rf"^Desconto\b.*?\s-?{AMOUNT}$", line, re.I):
            facts["adjustments"].append((line, _parse_price(m.group(1))))
    return _finish(items), facts


def _check(items: list[dict], facts: dict) -> dict:
    """Compare the items with the totals printed on the receipt. "problems" is empty
    when everything adds up; otherwise it is shown as a warning in the review UI.

    "adjustments" are discounts or card balance used on the whole receipt, and returned
    bottles. They are not spread over the items: the total compared here is before them."""
    paid = sum((i["total_price"] for i in items), ZERO)
    saved = sum((i["discount"] for i in items), ZERO)
    problems = []
    if facts["total"] is None:
        problems.append("No total found on the receipt, so the prices could not be checked.")
    elif paid + facts["deposits"] != facts["total"]:
        deposits = f" + deposits €{facts['deposits']:.2f}" if facts["deposits"] else ""
        problems.append(f"Items €{paid:.2f}{deposits} do not add up to the receipt total €{facts['total']:.2f} "
                        f"(difference €{paid + facts['deposits'] - facts['total']:+.2f}).")
    if facts["savings"] is not None and saved != facts["savings"]:
        problems.append(f"Discounts on the items €{saved:.2f} differ from the savings printed on the receipt "
                        f"€{facts['savings']:.2f}.")
    return {"paid": paid, "discount": saved, **facts, "problems": problems}


# -------------------------------------------------------------------
# Image OCR (macOS Vision — the same engine behind Live Text / Preview)
# -------------------------------------------------------------------
# Deliberately NOT tesseract: no `brew install` needed (Vision.framework
# ships with every Mac), and it's noticeably better on real-world photos/
# app-screenshots — exactly the LidlPlus-app-receipt case that motivated
# this. Requires `pip install pyobjc-framework-Vision pyobjc-framework-Quartz`
# (pure pip, no system package). macOS-only — will raise ImportError on
# Linux/Windows.

def extract_text_from_image(path: str) -> list[str]:
    """Run macOS Vision text recognition on an image and return lines,
    ordered top-to-bottom, left-to-right the way the receipt reads.

    Vision returns each detected text region as a separate observation —
    on a receipt with columns (item name on the left, price+band on the
    right), that means the name and its price come back as TWO separate
    observations even though they're one printed line. A naive sort by
    y-coordinate alone doesn't merge them back together (and small y
    jitter between columns can even reorder same-row items). So instead:
    cluster observations into rows by y-proximity, then within each row
    sort left-to-right by x and join with a space. That reconstructs each
    line the way a human reads it — no regex changes needed downstream.
    """
    if sys.platform != "darwin":
        # On strix (Linux) there is no Vision. The Mac's forwarder reads the photo and
        # puts the lines in inbox/.ocr/<photo name>.txt before it sends the photo.
        sidecar = Path(path).parent / ".ocr" / (Path(path).name + ".txt")
        if not sidecar.exists():
            raise RuntimeError("photos can only be read on the Mac: put this one in the inbox folder there")
        return sidecar.read_text(encoding="utf-8").splitlines()

    import Quartz
    import Vision
    from Foundation import NSURL

    url = NSURL.fileURLWithPath_(path)
    image_source = Quartz.CGImageSourceCreateWithURL(url, None)
    cg_image = Quartz.CGImageSourceCreateImageAtIndex(image_source, 0, None)

    results = []  # (bounding_box, text)

    def handler(request, error):
        if error is not None:
            return
        for observation in request.results():
            candidate = observation.topCandidates_(1)[0]
            results.append((observation.boundingBox(), candidate.string()))

    request = Vision.VNRecognizeTextRequest.alloc().initWithCompletionHandler_(handler)
    request.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelAccurate)
    request.setRecognitionLanguages_(["pt-PT", "en-US"])
    request.setUsesLanguageCorrection_(True)

    req_handler = Vision.VNImageRequestHandler.alloc().initWithCGImage_options_(cg_image, None)
    success, error = req_handler.performRequests_error_([request], None)
    if not success:
        raise RuntimeError(f"Vision OCR failed: {error}")

    # Vision's boundingBox origin is bottom-left, normalized 0..1.
    # Sort top-to-bottom first so rows get built in reading order.
    results.sort(key=lambda r: -(r[0].origin.y + r[0].size.height / 2))

    rows = []  # each: {"y": float, "height": float, "items": [(x, text), ...]}
    for bbox, text in results:
        y_center = bbox.origin.y + bbox.size.height / 2
        height = bbox.size.height
        placed = False
        for row in rows:
            # Same row if the vertical centers are within ~60% of a
            # text-line height of each other — tight enough to keep
            # genuinely separate lines apart, loose enough to absorb
            # the column-to-column jitter that caused issues above.
            if abs(row["y"] - y_center) < max(height, row["height"]) * 0.6:
                row["items"].append((bbox.origin.x, text))
                placed = True
                break
        if not placed:
            rows.append({"y": y_center, "height": height, "items": [(bbox.origin.x, text)]})

    lines = []
    for row in rows:
        ordered = sorted(row["items"], key=lambda t: t[0])
        lines.append(" ".join(t[1] for t in ordered))
    return lines


# -------------------------------------------------------------------
# Entry point
# -------------------------------------------------------------------

PARSERS = {"Continente": parse_continente, "Lidl": parse_lidl}
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg"}
RECEIPT_NUMBER_RE = re.compile(r"^N(?:o|ro)\s*:\s*(F[A-Z]\s?\w+/\d+)")


def extract_text_from_pdf(path: str) -> list[str]:
    with pdfplumber.open(path) as pdf:
        return [line for page in pdf.pages for line in (extract_text_dedup(page) or "").splitlines()]


def read_lines(lines: list[str]) -> dict:
    """Parse the text of a receipt, wherever it came from."""
    store, date = _detect_store(lines), _detect_date(lines)
    if store not in PARSERS:
        raise NotImplementedError(f"Parser not yet implemented for store: {store}")
    items, facts = PARSERS[store](lines, store, date)
    number = next((m.group(1) for line in lines if (m := RECEIPT_NUMBER_RE.match(line.strip()))), "")
    return {"store": store, "date": date, "number": number, "items": items, "check": _check(items, facts)}


def read_receipt(path: str) -> dict:
    """Unified entry point for a PDF or a photo, with the check against the total."""
    image = Path(path).suffix.lower() in IMAGE_EXTENSIONS
    return read_lines(extract_text_from_image(path) if image else extract_text_from_pdf(path))


def parse_receipt(path: str) -> list[dict]:
    return read_receipt(path)["items"]


if __name__ == "__main__":
    import json
    print(json.dumps(read_receipt(sys.argv[1]), indent=2, ensure_ascii=False, default=float))
