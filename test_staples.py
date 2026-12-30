"""venv/bin/python -m unittest test_staples — writes nothing."""

import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

import ui
from analysis import compute_product_stats, load_category_overrides, load_items, load_overrides, pack_sizes
from staples import compute_staples, load_config, load_unverified, product_signals

BASE = Path(__file__).resolve().parent
CFG = {"signals_from": "2026-09-01", "min_dates": 4, "min_span_days": 60, "recent_dates": 3, "rising_pct": 5,
       "good_price_percentile": 25, "comparable_size_pct": 10, "top": 10}


def row(day, shelf, discount=0, qty=1, size=1.0, store="Lidl", name="ARROZ"):
    """`shelf` and `discount` are for one pack, `size` in kg or L for one pack."""
    return {"date": f"2026-{day}", "store": store, "category": "Mercearia Salgada", "name": name, "qty": str(float(qty)),
            "weight_kg": f"{round(size * qty, 4):g}" if size else "", "unit_price": "", "iva_band": "A",
            "total_price": str(round((shelf - discount) * qty, 2)), "discount": str(round(discount * qty, 2))}


def signals(rows, category="", unverified=(), key="arroz"):
    return product_signals(rows, key, category, CFG, {id(r) for r in unverified})


DAYS = ["09-05", "10-01", "10-20", "11-10", "12-01"]


class LikeWithLike(unittest.TestCase):
    def test_mixed_pack_sizes_are_separate_and_never_rising(self):
        big = [row(d, 1.0, size=1) for d in DAYS]
        small = [row(d, 0.9, size=0.33) for d in ("10-05", "10-25", "11-20", "12-10", "12-20")]
        out = signals(big + small, "Soft Drinks")
        self.assertEqual([(s["pack"], s["dates"], s["target_kind"], s["rising"]) for s in out["series"]],
                         [("1 L", 5, "constant", None), ("330 ml", 5, "constant", None)])

    def test_a_multi_buy_is_the_same_pack(self):
        rows = [row(d, 0.9, qty=q, size=0.33) for d, q in zip(DAYS, (1, 2, 6, 1, 3))]
        out = signals(rows, "Soft Drinks")
        self.assertEqual([(s["pack"], s["dates"], s["target_kind"]) for s in out["series"]], [("330 ml", 5, "constant")])

    def test_size_from_the_name_or_from_the_same_price(self):
        self.assertEqual(pack_sizes([row("09-01", 2, size=0, name="PRINGLES 165G")], False)[0]["label"], "165 g")
        rows = [row("09-01", 2, size=0), row("09-02", 2, size=0.5), row("09-03", 3, size=0), row("09-04", 2, size=0, store="Continente")]
        self.assertEqual([p and p["label"] for p in pack_sizes(rows, False)], ["500 g", "500 g", None, None])
        rows.append(row("09-05", 2, size=0.4))  # now the price fits two sizes
        self.assertIsNone(pack_sizes(rows, False)[0])

    def test_an_unknown_size_switches_the_signals_off(self):
        out = signals([row(d, 1.0) for d in DAYS] + [row("12-15", 1.7, size=0)])
        self.assertEqual((out["status"], out["series"]), ("size_unknown", []))

    def test_goods_sold_by_weight_are_one_series(self):
        out = signals([row(d, 10 * kg, size=kg) for d, kg in zip(DAYS, (0.912, 1.304, 0.777, 1.0, 0.853))])
        self.assertEqual([(s["pack"], s["dates"], s["rising"]) for s in out["series"]], [("by weight", 5, None)])


class Rising(unittest.TestCase):
    def test_a_real_rise(self):
        s = signals([row(d, p) for d, p in zip(DAYS, (2, 2, 2.2, 2.2, 2.2))])["series"][0]
        self.assertAlmostEqual(s["rising"]["pct"], 10)
        self.assertEqual((s["rising"]["from"], s["rising"]["to"]), ("2026-09-05", "2026-12-01"))

    def test_the_end_of_a_promotion_is_not_a_rise(self):
        s = signals([row(d, 2, off) for d, off in zip(DAYS, (0.6, 0.6, 0, 0, 0))])["series"][0]
        self.assertIsNone(s["rising"])
        self.assertAlmostEqual(s["target"], 1.4)

    def test_below_the_threshold_and_one_odd_price(self):
        for prices in ((2, 2, 2.08, 2.08, 2.08), (2, 2, 2, 2, 3)):
            self.assertIsNone(signals([row(d, p) for d, p in zip(DAYS, prices)])["series"][0]["rising"])


    def test_no_earlier_dates_to_compare_with(self):
        rows = [row(d, p) for d, p in zip(("09-05", "10-20", "12-01"), (2, 3, 3))]
        out = product_signals(rows, "arroz", "", {**CFG, "min_dates": 3}, set())["series"][0]
        self.assertEqual((out["enough"], out["rising"]), (True, None))


class GoodPrice(unittest.TestCase):
    def test_target_and_lowest(self):
        s = signals([row(d, 2, off) for d, off in zip(DAYS, (0, 0.5, 0, 0.4, 0))])["series"][0]
        self.assertEqual((s["target_kind"], round(s["target"], 2)), ("price", 1.6))
        self.assertEqual((round(s["lowest"]["paid"], 2), s["lowest"]["date"], s["lowest"]["store"]), (1.5, "2026-10-01", "Lidl"))

    def test_constant_price_and_a_single_discount(self):
        self.assertEqual(signals([row(d, 2) for d in DAYS])["series"][0]["target_kind"], "constant")
        rare = signals([row(d, 2, off) for d, off in zip([*DAYS, "12-10"], (0, 0.5, 0, 0, 0, 0))])["series"][0]
        self.assertEqual(rare["target_kind"], "usual")

    def test_a_free_item_is_not_a_price(self):
        s = signals([row(d, 2) for d in DAYS] + [row("12-20", 2, 2)])["series"][0]
        self.assertEqual((s["target_kind"], s["dates"], s["lowest"]["paid"]), ("constant", 5, 2))


class WhichData(unittest.TestCase):
    def test_too_little_history(self):
        for days in (DAYS[:3], ["09-05", "09-06", "09-07", "09-08", "10-01"], ["09-05"] * 3 + ["12-01"]):
            out = signals([row(d, 2) for d in days])
            self.assertEqual((out["status"], out["series"][0]["enough"], out["series"][0]["target"]), ("too_little", False, None))

    def test_before_september_is_only_in_the_trend(self):
        out = signals([row(d, 1) for d in ("06-01", "07-01", "08-31")] + [row(d, 2) for d in DAYS])
        s = out["series"][0]
        self.assertEqual((s["dates"], s["first"], s["rising"], s["target_kind"]), (5, "2026-09-05", None, "constant"))
        self.assertEqual(len(out["trend"]), 8)

    def test_unverified_rows_are_left_out(self):
        rows = [row(d, 2) for d in DAYS]
        rows += [row("12-15", 1)]
        self.assertEqual(signals(rows, unverified=rows[-1:])["series"][0]["target_kind"], "constant")

    def test_best_store_needs_both_stores_and_a_comparable_pack(self):
        lidl = [row(d, 2) for d in DAYS]
        def other(n, size): return [row(d, 1.9 * size, store="Continente", size=size) for d in DAYS[:n]]
        self.assertEqual(signals(lidl + other(5, 1.05))["best_store"]["store"], "Continente")
        self.assertIsNone(signals(lidl + other(5, 2))["best_store"])
        self.assertIsNone(signals(lidl + other(3, 1))["best_store"])
        self.assertIsNone(signals(lidl + [row(d, 2, store="Continente") for d in DAYS])["best_store"]["store"])


class Section(unittest.TestCase):
    def test_ranked_by_shopping_dates_and_others_only_if_rising(self):
        rows = []
        for n, name in enumerate(("A", "B", "C")):  # C has most units, A most dates
            days = [*DAYS, "12-05", "12-10"][:7 - n]
            rows += [row(d, 2 if n < 2 or d < "10-15" else 3, name=name, qty=1 + 9 * n) for d in days]
        products = compute_product_stats(rows, {"a": True, "b": True, "c": True})
        out = compute_staples(rows, products, {}, [], {**CFG, "top": 1})
        self.assertEqual(([p["name"] for p in out["top"]], [p["name"] for p in out["rising"]]), (["A"], ["C"]))
        buys = {p["key"]: p["suggested_buy"] for p in products}
        self.assertEqual(out["rising"][0]["suggested_buy"], buys["c"])  # not raised because the price is
        off = compute_product_stats(rows, {"a": False, "b": False, "c": False})
        self.assertEqual(compute_staples(rows, off, {}, [], CFG)["top"], [])

    def test_planner_page(self):
        client = ui.app.test_client()
        html = client.get("/planner").get_data(as_text=True)
        self.assertIn('id="staplesBody"', html)
        with client.get("/staples.js") as js:
            self.assertIn("function renderStaples", js.get_data(as_text=True))

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_public_page_calculates_the_same_on_the_real_data(self):
        html = (BASE / "index.html").read_text(encoding="utf-8")
        script = (BASE / "staples.js").read_text(encoding="utf-8")
        script += max(re.findall(r"<script>(.*?)</script>", html, re.S), key=len).split("// Rendering\n")[0]
        rows, stock, cats, cfg = load_items(), load_overrides(), load_category_overrides(), {**load_config(), "top": 10 ** 6}
        script += f"""
          const I = {json.dumps([rows, stock, cats, load_unverified(), cfg])};
          const P = computeProductStats(I[0], I[1], I[2], 2, 3, 6);
          console.log(JSON.stringify(computeStaples(I[0], P, I[2], I[3], I[4])));"""
        js = json.loads(subprocess.run(["node", "-"], input=script, capture_output=True, text=True, check=True).stdout)
        py = compute_staples(rows, compute_product_stats(rows, stock, cats), cats, load_unverified(), cfg)
        self.assertGreater(len(py["top"]), 100)
        self.same(json.loads(json.dumps(py)), js, "")
        self.assertIsNotNone(js["top"][0]["last"])

    def same(self, a, b, where):
        if isinstance(a, dict):
            self.assertEqual(set(a), set(b), where)
            for k in a:
                if k != "suggested_buy":  # Python and JS round a half differently
                    self.same(a[k], b[k], f"{where}.{k}")
        elif isinstance(a, list):
            self.assertEqual(len(a), len(b), where)
            for n, (x, y) in enumerate(zip(a, b)):
                self.same(x, y, f"{where}[{n}]")
        elif isinstance(a, float) or isinstance(b, float):
            self.assertAlmostEqual(a, b, places=9, msg=where)
        else:
            self.assertEqual(a, b, where)


if __name__ == "__main__":
    unittest.main()
