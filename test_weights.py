"""venv/bin/python -m unittest test_weights — touches no real data."""

import unittest
from unittest.mock import patch

import ui
from weights import build_history, suggest_weight


def row(name, qty, kg, total, discount=0, date="2026-12-22", store="Lidl", **extra):
    return {"name": name, "qty": qty, "weight_kg": kg, "total_price": total,
            "discount": discount, "date": date, "store": store, **extra}


HISTORY = build_history([
    row("FUET EXTRA", "1.0", "", "2.19", date="2026-12-08"),
    row("FUET EXTRA", "1.0", "0.175", "2.19"),
    row("MASSA FOLHADA", "2.0", "0.55", "1.98"),
    row("COLA", "1.0", "0.33", "0.9"),
    row("COLA", "1.0", "1", "1.49"),
    row("TOMATE KG", "1.0", "0.826", "1.652", store="Continente", date="2026-12-01"),
    row("TOMATE KG", "1.0", "0.5", "2.5", store="Lidl"),
])


def guess(*args, **kw):
    s = suggest_weight(row(*args, **kw), HISTORY)
    return s and (s["weight_kg"], s["kind"])


class Weights(unittest.TestCase):
    def test_same_price_same_pack_times_qty(self):
        self.assertEqual(guess("Fuet  extra", 1, "", 2.19), ("0.175", "pack"))
        self.assertEqual(guess("FUET EXTRA", 5, "", 10.95), ("0.875", "pack"))
        self.assertEqual(guess("MASSA FOLHADA", 1, "", 0.99), ("0.275", "pack"))

    def test_price_picks_the_pack_size(self):
        self.assertEqual(guess("COLA", 2, "", 1.8), ("0.66", "pack"))
        self.assertEqual(guess("COLA", 1, "", 1.59), ("1", "pack"))

    def test_discount_does_not_change_the_pack(self):
        self.assertEqual(guess("COLA", 1, "", 0.99, 0.5), ("1", "pack"))

    def test_far_off_price_or_unknown_product_stays_blank(self):
        self.assertIsNone(guess("COLA", 1, "", 4.29))
        self.assertIsNone(guess("NOVO", 1, "", 1.0))

    def test_loose_uses_the_same_stores_price_per_kg(self):
        self.assertEqual(guess("TOMATE KG", 1, "", 3.0, store="Continente"), ("1.5", "loose"))


class Review(unittest.TestCase):
    def test_page_prefills_blank_and_keeps_printed_weight(self):
        base = {"unit_price": 2.19, "category": "X"}
        pending = {"r": {"meta": {"store": "Lidl", "date": "2026-12-23", "filename": "f",
                                  "item_count": 2, "total": 4.38},
                         "rows": [row("FUET EXTRA", 1.0, "", 2.19, **base),
                                  row("FUET EXTRA", 1.0, 0.2, 2.19, **base)]}}
        items = [row("FUET EXTRA", "1.0", "0.175", "2.19", category="X")]
        with patch.object(ui, "load_pending", return_value=pending), \
             patch.object(ui, "load_items", return_value=items):
            client = ui.app.test_client()
            html = client.get("/").get_data(as_text=True)
            api = client.get("/api/weight?name=fuet extra&qty=2&total_price=4.38").get_json()
        self.assertIn('value="0.175"', html)
        self.assertIn('value="0.2"', html)
        self.assertEqual(html.count('data-auto="1"'), 1)
        self.assertEqual(api, {"weight_kg": "0.35", "kind": "pack"})


if __name__ == "__main__":
    unittest.main()
