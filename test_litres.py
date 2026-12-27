"""venv/bin/python -m unittest test_litres — touches no real data."""

import unittest

from analysis import compute_product_stats, get_product_history, is_liquid


def row(name, qty="1.0", kg="", day="2026-12-01", category="Soft Drinks", price="2"):
    return {"name": name, "qty": qty, "weight_kg": kg, "unit_price": price, "total_price": str(float(price) * float(qty)),
            "discount": "0", "date": day, "store": "Lidl", "category": category}


def stats(*rows):
    p = compute_product_stats(list(rows), {})[0]
    return p["unit_type"], p["total_units"]


class Litres(unittest.TestCase):
    def test_what_is_a_drink(self):
        for category, key in (("Soft Drinks", "cola"), ("Vinho e Espirituosas", "vt douro"), ("Laticinios/Beb. Veg.", "leite inteiro")):
            self.assertTrue(is_liquid(category, key), key)
        for category, key in (("Laticinios/Beb. Veg.", "leite condensado"), ("Mercearia Doce", "chocolate de leite"), ("Talho", "frango")):
            self.assertFalse(is_liquid(category, key), key)

    def test_size_from_the_review(self):
        self.assertEqual(stats(row("COLA", "2.0", "3")), ("L", 3))

    def test_size_from_the_name(self):
        self.assertEqual(stats(row("VT DOURO 75CL", "2.0", category="Vinho e Espirituosas")), ("L", 1.5))

    def test_blank_gets_the_usual_size(self):
        self.assertEqual(stats(row("MONSTER", "2.0"), row("MONSTER", kg="0.5")), ("L", 1.5))

    def test_unknown_size_stays_in_items(self):
        self.assertEqual(stats(row("SUMOL", "2.0")), ("un", 2))

    def test_wine_with_no_size_is_a_bottle(self):
        wine = "Vinho e Espirituosas"
        self.assertEqual(stats(row("VB COTTO PREMIU", "2.0", category=wine)), ("L", 1.5))
        self.assertEqual(stats(row("VT DOURO 37.5CL", category=wine)), ("L", 0.38))
        self.assertEqual(stats(row("VT DOURO", kg="1.5", category=wine), row("VT DOURO", category=wine)), ("L", 3))
        self.assertEqual(stats(row("GINJA OBIDOS", category=wine)), ("un", 1))

    def test_food_is_still_in_kg(self):
        self.assertEqual(stats(row("FRANGO", kg="0.8", category="Talho")), ("kg", 0.8))
        self.assertEqual(stats(row("MOLHO DE SOJA 200ML", category="Mercearia Salgada")), ("un", 1))

    def test_history_is_per_litre(self):
        h = get_product_history([row("COLA 50CL")], "cola 50cl")
        self.assertEqual((h["rows"][0]["price_unit"], h["rows"][0]["price"], h["summary"]["price_unit"]), ("L", 4, "L"))


if __name__ == "__main__":
    unittest.main()
