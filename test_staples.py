"""venv/bin/python -m unittest test_staples — writes nothing."""

import json
import re
import shutil
import subprocess
import unittest
from datetime import date
from pathlib import Path

import ui
from analysis import compute_product_stats, load_category_overrides, load_items, load_overrides, pack_sizes
from staples import compute_staples, load_config, load_unverified, product_signals

BASE = Path(__file__).resolve().parent
CFG = {"signals_from": "2026-09-01", "min_dates": 4, "min_span_days": 60, "recent_dates": 3, "rising_pct": 5,
       "promo_min_dates": 2, "comparable_size_pct": 10, "rank_days": 90, "top": 10, "promo_show": 10}
TODAY = date(2026, 12, 30)


def row(day, shelf, discount=0, qty=1, size=1.0, store="Lidl", name="ARROZ"):
    """`shelf` and `discount` are for one pack, `size` in kg or L for one pack."""
    return {"date": f"2026-{day}", "store": store, "category": "Mercearia Salgada", "name": name, "qty": str(float(qty)),
            "weight_kg": f"{round(size * qty, 4):g}" if size else "", "unit_price": "", "iva_band": "A",
            "total_price": str(round((shelf - discount) * qty, 2)), "discount": str(round(discount * qty, 2))}


def signals(rows, category="", unverified=(), key="arroz"):
    return product_signals(rows, key, category, CFG, {id(r) for r in unverified})


def kinds(out):
    return [(s["pack"], s["dates"], s["promo"] and s["promo"]["kind"]) for s in out["series"]]


DAYS = ["09-05", "10-01", "10-20", "11-10", "12-01"]


class LikeWithLike(unittest.TestCase):
    def test_mixed_pack_sizes_are_separate_and_never_rising(self):
        big = [row(d, 1.0, size=1) for d in DAYS]
        small = [row(d, 0.9, size=0.33) for d in ("10-05", "10-25", "11-20", "12-10", "12-20")]
        out = signals(big + small, "Soft Drinks")
        self.assertEqual(kinds(out), [("1 L", 5, "none"), ("330 ml", 5, "none")])
        self.assertEqual([s["rising"] for s in out["series"]], [None, None])

    def test_a_multi_buy_is_the_same_pack(self):
        rows = [row(d, 0.9, qty=q, size=0.33) for d, q in zip(DAYS, (1, 2, 6, 1, 3))]
        out = signals(rows, "Soft Drinks")
        self.assertEqual(kinds(out), [("330 ml", 5, "none")])

    def test_size_from_the_name_or_from_the_same_price(self):
        self.assertEqual(pack_sizes([row("09-01", 2, size=0, name="PRINGLES 165G")], False)[0]["label"], "165 g")
        rows = [row("09-01", 2, size=0), row("09-02", 2, size=0.5), row("09-03", 3, size=0), row("09-04", 2, size=0, store="Continente")]
        self.assertEqual([p and p["label"] for p in pack_sizes(rows, False)], ["500 g", "500 g", None, None])
        rows.append(row("09-05", 2, size=0.4))  # now the price fits two sizes
        self.assertIsNone(pack_sizes(rows, False)[0])

    def test_an_unknown_size_gives_prices_per_item_and_never_rising(self):
        rows = [row(d, 2, off, qty=2, size=0) for d, off in zip(DAYS, (0, 0.5, 0, 0.7, 0))]
        rows += [row(d, 3, size=0) for d in ("12-10", "12-15", "12-20")] + [row("12-22", 2, size=0, store="Continente")]
        out = signals(rows)
        self.assertTrue(out["per_item"])
        self.assertEqual([(s["store"], s["pack"], s["last"]["shelf"], s["dates"], s["rising"]) for s in out["series"]],
                         [("Lidl", "per item", 2, 5, None), ("Lidl", "per item", 3, 3, None), ("Continente", "per item", 2, 1, None)])
        self.assertEqual((out["series"][0]["promo"]["kind"], round(out["series"][0]["promo"]["price"], 2)), ("usual", 1.4))

    def test_one_odd_weight_is_sold_by_weight_if_the_other_shop_shows_it(self):
        rows = [row("09-01", 7, size=1.05), row("09-02", 4, size=0.613), row("09-03", 7.5, size=1.072, store="Continente")]
        self.assertEqual({p["label"] for p in pack_sizes(rows, False)}, {"by weight"})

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
        self.assertAlmostEqual(s["promo"]["price"], 1.4)

    def test_below_the_threshold_and_one_odd_price(self):
        for prices in ((2, 2, 2.08, 2.08, 2.08), (2, 2, 2, 2, 3)):
            self.assertIsNone(signals([row(d, p) for d, p in zip(DAYS, prices)])["series"][0]["rising"])


    def test_no_earlier_dates_to_compare_with(self):
        rows = [row(d, p) for d, p in zip(("09-05", "10-20", "12-01"), (2, 3, 3))]
        out = product_signals(rows, "arroz", "", {**CFG, "min_dates": 3}, set())["series"][0]
        self.assertEqual((out["enough"], out["rising"]), (True, None))


class PromoPrice(unittest.TestCase):
    def test_two_promos_give_the_usual_promo_price(self):
        s = signals([row(d, 2, off) for d, off in zip(DAYS, (0, 0.5, 0, 0.3, 0))])["series"][0]
        self.assertEqual((s["promo"]["kind"], round(s["promo"]["price"], 2), s["promo"]["dates"]), ("usual", 1.6, 2))
        self.assertAlmostEqual(s["promo"]["saving_pct"], 20)
        self.assertEqual((s["lowest"]["paid"], s["lowest"]["date"]), (1.5, "2026-10-01"))

    def test_the_saving_is_against_the_last_shelf_price(self):
        s = signals([row(d, p, off) for d, p, off in zip(DAYS, (2, 2, 2, 2, 2.5), (0.5, 0.5, 0, 0, 0))])["series"][0]
        self.assertAlmostEqual(s["promo"]["saving_pct"], 40)

    def test_two_promos_on_one_day_are_one_promo(self):
        s = signals([row(d, 2) for d in DAYS] + [row("12-05", 2, 0.5), row("12-05", 2, 0.4)])["series"][0]
        self.assertEqual((s["promo"]["kind"], s["promo"]["price"], s["promo"]["date"]), ("one", 1.5, "2026-12-05"))

    def test_one_promo_needs_no_history_but_the_others_do(self):
        def promo(*offs): return signals([row(d, 2, off) for d, off in zip(DAYS, offs)])["series"][0]["promo"]
        self.assertEqual(promo(0.5)["kind"], "one")
        self.assertIsNone(promo(0.5, 0.5))
        self.assertIsNone(promo(0, 0))
        self.assertEqual(promo(0, 0, 0, 0, 0)["kind"], "none")

    def test_a_free_item_is_not_a_promo_price(self):
        s = signals([row(d, 2) for d in DAYS] + [row("12-20", 2, 2)])["series"][0]
        self.assertEqual((s["promo"]["kind"], s["dates"], s["lowest"]["paid"]), ("none", 5, 2))


class WhichData(unittest.TestCase):
    def test_too_little_history(self):
        for days in (DAYS[:3], ["09-05", "09-06", "09-07", "09-08", "10-01"], ["09-05"] * 3 + ["12-01"]):
            out = signals([row(d, 2) for d in days])
            s = out["series"][0]
            self.assertEqual((s["enough"], s["promo"], s["lowest"], s["rising"]), (False, None, None, None))

    def test_before_september_is_only_in_the_trend(self):
        out = signals([row(d, 1) for d in ("06-01", "07-01", "08-31")] + [row(d, 2) for d in DAYS])
        s = out["series"][0]
        self.assertEqual((s["dates"], s["first"], s["rising"], s["promo"]["kind"]), (5, "2026-09-05", None, "none"))
        self.assertEqual(len(s["trend"]), 8)

    def test_unverified_rows_are_left_out(self):
        rows = [row(d, 2) for d in DAYS]
        rows += [row("12-15", 1)]
        self.assertEqual(signals(rows, unverified=rows[-1:])["series"][0]["lowest"]["paid"], 2)

    def test_suggested_weights_are_left_out(self):
        weights = (0.912, 1.304, 0.777, 1.013, 0.853)
        rows = [{**row(d, 10 * kg, size=kg), "weight_source": "typed"} for d, kg in zip(DAYS, weights)]
        rows.append({**row("12-20", 5, size=0.713), "weight_source": "suggested"})
        s = signals(rows)["series"][0]
        self.assertEqual((s["dates"], round(s["lowest"]["paid"], 2), len(s["trend"])), (5, 10, 6))
        self.assertEqual(signals(rows[-1:])["series"], [])

    def test_goods_by_weight_without_a_weight_are_not_priced_per_item(self):
        self.assertEqual(signals([row(d, 2, size=0) for d in DAYS], key="peito frango ls")["series"], [])

    def test_best_store_needs_both_stores_and_a_comparable_pack(self):
        lidl = [row(d, 2) for d in DAYS]
        def other(n, size): return [row(d, 1.9 * size, store="Continente", size=size) for d in DAYS[:n]]
        self.assertEqual(signals(lidl + other(5, 1.05))["best_store"]["store"], "Continente")
        self.assertIsNone(signals(lidl + other(5, 2))["best_store"])
        self.assertIsNone(signals(lidl + other(3, 1))["best_store"])
        self.assertIsNone(signals(lidl + [row(d, 2, store="Continente") for d in DAYS])["best_store"]["store"])


def sections(rows, **cfg):
    names = {r["name"].lower(): True for r in rows}
    return compute_staples(rows, compute_product_stats(rows, names), {}, [], {**CFG, **cfg}, TODAY)


class Section(unittest.TestCase):
    def test_ranked_by_dates_in_the_last_90_days(self):
        summer = [f"0{m}-{d}" for m in (6, 7, 8, 9) for d in ("02", "09", "16", "23")]
        rows = [row(d, 2, name="OLD") for d in summer]
        rows += [row(d, 2, name="A") for d in ("10-05", "11-05", "12-05")] + [row(d, 2, name="B") for d in (*summer, "12-01")]
        out = sections(rows)
        self.assertEqual([(p["name"], p["recent_dates"]) for p in out["top"]], [("A", 3), ("B", 1)])

    def test_promo_items_first_and_never_twice(self):
        rows = []
        for name, off in (("SMALL", 0.2), ("NONE", 0), ("BIG", 0.8), ("ONCE", None)):
            rows += [row(d, 2, (0.5 if off is None else off) if d in ("10-01",) + (("11-10",) if off else ()) else 0, name=name) for d in DAYS]
        rows += [row(d, 2, 1, name="GONE") for d in ("09-01", "09-08", "09-15", "09-22")]
        out = sections(rows)
        self.assertEqual([(p["name"], round(p["offer"]["saving_pct"])) for p in out["promo"]], [("BIG", 40), ("SMALL", 10)])
        self.assertEqual([p["name"] for p in out["top"]], ["NONE", "ONCE"])

    def test_no_offer_if_the_shelf_price_is_now_as_low(self):
        rows = [row(d, 1.74, 0.35 if d in DAYS[1:3] else 0, size=0) for d in DAYS]
        self.assertEqual(len(sections(rows)["promo"]), 1)
        self.assertEqual(sections(rows + [row("12-24", 1.39, size=0)])["promo"], [])
        self.assertEqual(len(sections(rows + [row("12-24", 2.5, size=0)])["promo"]), 1)  # perhaps a bigger pack

    def test_a_pack_that_was_cheaper_is_named(self):
        rows = [row(d, 1.23 * 3.5, 0.5 if d > "11" else 0, size=3.5) for d in DAYS] + [row("11-01", 7.15, size=7), row("11-10", 7.15, size=7)]
        offer = sections(rows)["promo"][0]["offer"]
        self.assertEqual((offer["pack"], offer["cheaper"]["pack"], round(offer["cheaper"]["paid"], 2)), ("3.5 kg", "7 kg", 1.02))

    def test_rising_items_outside_the_lists_and_how_many_were_judged(self):
        rows = [row(d, 2, name="A") for d in (*DAYS, "12-05")] + [row(d, 2 if d < "10-15" else 3, name="B", qty=9) for d in DAYS]
        rows += [row(d, 2, name="C", size=0) for d in DAYS] + [row("12-01", 2, name="D")]
        out = sections(rows, top=1)
        self.assertEqual(([p["name"] for p in out["top"]], [p["name"] for p in out["rising"]]), (["A"], ["B"]))
        self.assertEqual((out["judged"], out["rising_count"]), (2, 1))
        buys = {p["key"]: p["suggested_buy"] for p in compute_product_stats(rows, dict.fromkeys("abcd", True))}
        self.assertEqual(out["rising"][0]["suggested_buy"], buys["b"])  # not raised because the price is
        off = compute_product_stats(rows, dict.fromkeys("abcd", False))
        self.assertEqual(compute_staples(rows, off, {}, [], CFG, TODAY)["top"], [])

    def test_no_price_below_the_lowest_of_its_own_line_in_the_real_data(self):
        rows, cats = load_items(), load_category_overrides()
        products = compute_product_stats(rows, load_overrides(), cats)
        out = compute_staples(rows, products, cats, load_unverified(), {**load_config(), "top": 10 ** 6})
        items = out["promo"] + out["top"]
        self.assertGreater(len(items), 50)
        for item in items:
            lines = [(s["store"], s["pack"], round(s["last"]["shelf"], 2) if s["unit"] == "un" else None) for s in item["series"]]
            self.assertEqual(len(lines), len(set(lines)), item["name"])
            for s in item["series"]:
                self.assertTrue(s["store"] and s["pack"], item["name"])
                if s["enough"]:
                    self.assertLessEqual(s["lowest"]["paid"], s["last"]["paid"] + 0.005, item["name"])
                    if s["promo"] and s["promo"]["kind"] != "none":
                        self.assertLessEqual(s["lowest"]["paid"], s["promo"]["price"] + 0.005, item["name"])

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
        rows.append({**row("12-29", 9, size=0.7, name="PEITO FRANGO"), "store": "Continente", "weight_source": "suggested"})
        script += f"""
          const I = {json.dumps([rows, stock, cats, load_unverified(), cfg])};
          const P = computeProductStats(I[0], I[1], I[2], 2, 3, 6);
          console.log(JSON.stringify(computeStaples(I[0], P, I[2], I[3], I[4], parseISODate("2026-12-30"))));"""
        js = json.loads(subprocess.run(["node", "-"], input=script, capture_output=True, text=True, check=True).stdout)
        py = compute_staples(rows, compute_product_stats(rows, stock, cats), cats, load_unverified(), cfg, TODAY)
        self.assertGreater(len(py["top"]), 100)
        self.same(json.loads(json.dumps(py)), js, "")
        self.assertEqual((js["suggested_rows"], bool(js["promo"])), (1, True))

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
