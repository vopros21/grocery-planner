"""venv/bin/python -m unittest test_cheapest — touches no real data."""

import unittest
from unittest.mock import patch

import ui
from cheapest import compare, size_from_name, size_text


def row(name, total, qty="1.0", kg="", day="2026-12-01", store="Lidl", discount=0, category=""):
    return {"name": name, "qty": qty, "weight_kg": kg, "total_price": str(total), "discount": discount,
            "date": day, "store": store, "category": category}


class Sizes(unittest.TestCase):
    def test_printed_sizes(self):
        for name, want in {"PRINGLES NATAS&CEBOLA 165G": (0.165, "kg"), "Ref c/gas Dr. Pepper reg.33cl": (0.33, "L"),
                           "LEITE GORDO CONTINENTE 6*1L (R)": (6, "L"), "gel cocos cnt 2x180ml": (0.36, "L"),
                           "CEBOLA CNT EMB. 1,5 KG": (1.5, "kg"), "SALADA CNT 250GR": (0.25, "kg")}.items():
            self.assertEqual(size_from_name(name), want, name)

    def test_no_guess_from_other_numbers(self):
        for name in ("TOMATE KG", "BOURBON COLA 5%", "PIZZA BARBECUE 2,89 X 2", "INFUSAO 20PYR", "MONSTER WHITE 50",
                     "OVOS 18 M L GALINHAS", "GEL 2EM1", "PACK 100G + 200G", "pasta aqua wh rever 7 5ml", "FANTA LARANJA +500ML GRATIS"):
            self.assertIsNone(size_from_name(name), name)

    def test_text(self):
        self.assertEqual([size_text(0.175, "kg"), size_text(0.33, "L"), size_text(1.5, "kg")], ["175 g", "330 ml", "1.5 kg"])


class Compare(unittest.TestCase):
    def test_price_is_paid_price_over_the_whole_line(self):
        p = compare([row("FUET", 3.5, qty="2.0", kg="0.35", discount=1)])[0]
        self.assertAlmostEqual(p["best"]["price"], 10)
        self.assertAlmostEqual(p["best"]["size"], 0.175)

    def test_latest_price_per_store_cheapest_first_and_lowest_ever(self):
        p = compare([row("ARROZ", 1, kg="1", day="2026-10-01"), row("ARROZ", 2, kg="1", day="2026-12-01"),
                     row("ARROZ", 1.5, kg="1", day="2026-11-01", store="Continente")])[0]
        self.assertEqual([(s["store"], s["price"]) for s in p["stores"]], [("Continente", 1.5), ("Lidl", 2)])
        self.assertEqual((p["best"]["price"], p["best"]["date"].isoformat()), (1, "2026-10-01"))

    def test_unknown_sizes_are_counted_not_guessed(self):
        p = compare([row("OVOS", 3), row("OVOS", 4, day="2026-12-02")])[0]
        self.assertIsNone(p["best"])
        self.assertEqual(p["unknown"], 2)

    def test_a_mistyped_weight_is_not_the_cheapest(self):
        p = compare([row("BANANA", 1, kg="1", day=f"2026-12-0{d}") for d in range(1, 5)] + [row("BANANA", 1, kg="10", day="2026-12-09")])[0]
        self.assertEqual((p["best"]["price"], p["odd"]), (1, 1))

    def test_drinks_are_per_litre(self):
        self.assertEqual(compare([row("COLA", 1, kg="0.5", category="Soft Drinks")])[0]["unit"], "L")
        self.assertEqual(compare([row("LEITE UHT 1L", 1)])[0]["unit"], "L")
        self.assertEqual(compare([row("FUET", 1, kg="0.5")])[0]["unit"], "kg")

    def test_most_shopping_days_first_without_bags(self):
        rows = [row("SACO DE PAPEL", 0.1, day=f"2026-12-0{d}") for d in range(1, 9)]
        rows += [row("A", 1)] * 5 + [row("B", 1), row("B", 1, day="2026-12-02")]
        self.assertEqual([p["name"] for p in compare(rows)], ["B", "A"])
        self.assertEqual(len(compare([row(f"P{i}", 1) for i in range(30)])), 20)

    def test_bad_rows_do_not_break_the_page(self):
        rows = [row("A", 1, kg="1"), row("A", 0, kg="1"), row("A", "", kg="1"), row("A", 2, kg="1", day="?"), {"name": None}]
        self.assertEqual(compare(rows)[0]["unknown"], 3)


class Page(unittest.TestCase):
    def test_page(self):
        with patch("cheapest.load_items", return_value=[row("FUET <b>", 2, kg="0.175"), row("OVOS", 3)]), \
             patch("cheapest.load_category_overrides", return_value={}):
            html = ui.app.test_client().get("/cheapest").get_data(as_text=True)
        self.assertIn("11.43 €/kg", html)
        self.assertIn("Size unknown", html)
        self.assertNotIn("<b>", html)

    def test_equal_prices_have_no_winner(self):
        for other, marked in ((2, False), (3, True)):
            rows = [row("FUET", 2, kg="1"), row("FUET", other, kg="1", store="Continente")]
            with patch("cheapest.load_items", return_value=rows), patch("cheapest.load_category_overrides", return_value={}):
                html = ui.app.test_client().get("/cheapest").get_data(as_text=True)
            self.assertEqual("cheaper last time" in html, marked)


if __name__ == "__main__":
    unittest.main()
