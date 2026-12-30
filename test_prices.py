"""venv/bin/python -m unittest test_prices — touches no real data, needs no macOS."""

import json
import re
import shutil
import subprocess
import tempfile
import unittest
from decimal import Decimal as D
from pathlib import Path
from unittest.mock import patch

import backfill_prices as backfill
import store
import ui
import watcher
from analysis import compute_product_stats, get_product_history
from cheapest import compare
from parse_receipt import read_lines

BASE = Path(__file__).resolve().parent

# Item lines as printed; who bought, card and receipt numbers are left out.
LIDL_30 = """LIDL & Cia
Original     Data de Venda: 2026-12-30
No : FS 000000001/000001
EUR
PAO DE CHIA E QUINOA 1,99 x 2 3,98 B
   Promoção Lidl Plus -0,80
PIZZA 4 QUEIJOS 2,89 A
   Promoção Lidl Plus -0,43
------------
SACOS LIXO 30 L C/ATILHO 1,75 A
CENOURA 2 KG 1,89 B
ROJOES PORCO EMBALAGEM FAM. 5,61 B
1,125 kg x 4,99 EUR/kg
PREPARADO CARNE PIC MISTO 8,99 B
Queijo Fatiado Burguer 1,29 B
QUEIJO MOZZARELLA RALADO 3,79 B
BANANA 1,81 B
1,628 kg x 1,11 EUR/kg
------------
Total 30,77
============
MULTIBANCO 30,77
¦ Total Poupança ¦
¦ 1,23EUR ¦"""

LIDL_29 = """LIDL & Cia
Original     Data de Venda: 2026-12-29
EUR
SALSICHAS SNACKIS 1,99 x 2 3,98 A
   DESCONTO 20% -0,80
SteamBrew Cerveja Artesanal x 2 1,98 A
Deposito 0.10 0,10 x 2 0,20 F
Coca Cola Regular 4,29 A
Promoção -0,50
Deposito 0.20 0,20 F
------------
Total 9,35"""

CONTINENTE_30 = """MODELO CONTINENTE HIPERMERCADOS S.A.
Nro:FS AAA000/000001 30/12/2026 14:33
IVA DESCRICAO VALOR
Mercearia Salgada:
(A) ATUM AZEITE BOM PETISCO 251G  6,99
(C) MAIONESE CONTINENTE FRASCO 419G  1,89
(C) MILHO DOCE CONTINENTE 3*140G  1,99
(C) KETCHUP PICANTE CONTINENTE 560G  1,49
(C) PATE BOC CARANGUE LA PIARA 170G  3,39
Soft Drinks:
(A) NECT.CONTINENTE FRUT.VERME.1L  1,19
(A) NECTAR TUTTI FRUTTI CNT 1L  1,09
Limpeza do Lar:
(C) DET LIQ MAQ A+ OXI CLEAN 80D  11,99
POUPANCA                  18,00
Congelados:
(C) GEL NATA CONTINENTE 1LT 
3 X 2,69 8,07
(A) CAP MAR PESCANOVA S/GLUTEN 1KG  5,99
POUPANCA                  2,81
Charcutaria&Queijos:
(A) QJ VACA QUE RI 24 PORCOES 375G  4,49
Pequeno Almoco:
(C) CAFE TORRADO GRAO DELTA PORTUGA  12,99
POUPANCA                  6,00
ACUMULA EM CARTAO 2,60
Frutas e Legumes:
(A) CLEMENTINA  1,74
(A) PIMENTO VERMELHO CNT KG  5,37
(A) COUVE CHINESA CNT EMB. KG  1,80
(A) UVA BRANCA S/GRAINHA 500 G 
2 X 2,99 5,98
(A) ALHO SECO BIO 150 G-PT-BIO-03  1,49
Padaria:
(A) PAO HAMBURGUER CNT 4UN 200G  0,99
Vinho e Espirituosas:
(B) VT ENC.ESTREMOZ ALIC.B SIG REG  4,99
POUPANCA                  12,00
(B) VT CAMPUS PET.VERDOT PREM REG  3,99
POUPANCA                  6,00
(C) APERITIVO APEROL 3X20 CL  8,99
DESCONTO DIRETO           1,00
SUBTOTAL 96,90
Desconto Cartao Utilizado 6,06
TOTAL A PAGAR 90,84
Total de descontos e poupancas 45,81
%IVA Total Liq. IVA Total"""


def lidl(*lines, total, day="2026-12-01"):
    return read_lines(["LIDL & Cia", f"Data de Venda: {day}", "EUR", *lines, f"Total {total}"])


def continente(*lines, total):
    return read_lines(["CONTINENTE", "Nro:FS AAA1/1 01/12/2026", "Talho:", *lines, f"SUBTOTAL {total}"])


def money(item):
    return str(item["total_price"]), str(item["discount"]), str(item["total_price"] + item["discount"])


def named(receipt, start):
    return next(i for i in receipt["items"] if i["name"].startswith(start))


def as_row(item, **changes):
    row = {k: str(item.get(k, "")) for k in store.FIELDNAMES}
    row.update({k: str(float(item[k])) for k in ("qty", "unit_price", "total_price", "discount")})
    return {**row, **changes}


class Lidl(unittest.TestCase):
    def test_receipt_of_30_december(self):
        r = read_lines(LIDL_30.splitlines())
        bread = named(r, "PAO DE CHIA")
        self.assertEqual((bread["qty"], *money(bread)), (2, "3.18", "0.80", "3.98"))
        self.assertEqual(bread["unit_price"], D("1.59"))
        self.assertEqual(bread["total_price"] / D("0.6"), D("5.3"))
        self.assertEqual(money(named(r, "PIZZA 4")), ("2.46", "0.43", "2.89"))
        rojoes = named(r, "ROJOES")
        self.assertEqual((*money(rojoes), rojoes["weight_kg"]), ("5.61", "0.00", "5.61", D("1.125")))
        self.assertEqual((r["check"]["paid"], r["check"]["discount"], r["check"]["problems"]), (D("30.77"), D("1.23"), []))

    def test_coca_cola_discount_is_taken_off_once(self):
        r = read_lines(LIDL_29.splitlines())
        cola = named(r, "Coca Cola")
        self.assertEqual(money(cola), ("3.79", "0.50", "4.29"))
        history = get_product_history([as_row(cola, weight_kg="3.5")], "coca cola regular")["rows"][0]
        self.assertAlmostEqual(history["price"], 3.79 / 3.5)
        self.assertAlmostEqual(history["original_price"], 4.29 / 3.5)
        self.assertEqual(r["check"]["deposits"], D("0.40"))
        self.assertEqual(r["check"]["problems"], [])

    def test_every_label_in_the_archive(self):
        for label in ("Promoção", "Promoção Lidl Plus", "DESCONTO 20%", "Promocao Pague1,65E", "PromocaoPague 1,39E",
                      "Promocao 4e1Gratis", "Promocao L12P2,39E"):
            r = lidl("LEITE 2,00 A", f"   {label} -0,35", total="1,65")
            self.assertEqual((len(r["items"]), *money(r["items"][0])), (1, "1.65", "0.35", "2.00"), label)
            self.assertEqual(r["check"]["problems"], [])

    def test_several_discounts_on_a_weighed_item(self):
        r = lidl("COXA FRANGO 4,85 B", "1,104 kg x 4,39 EUR/kg", "   DESCONTO 20% -0,97", "   Promoção Lidl Plus -0,89",
                 "BANANA 1,00 B", total="3,99")
        self.assertEqual((*money(r["items"][0]), r["items"][0]["weight_kg"]), ("2.99", "1.86", "4.85", D("1.104")))
        self.assertEqual(money(r["items"][1]), ("1.00", "0.00", "1.00"))

    def test_multi_unit_layouts(self):
        for lines in (["PAO 0,23 x 12 2,76 A"], ["PAO 0,23 x12 2,76 A"], ["PAO x 12 2,76 A"], ["PAO 2,76 A", "12 x 0,23"]):
            i = lidl(*lines, "Promoção -0,36", total="2,40")["items"][0]
            self.assertEqual((i["name"], i["qty"], i["unit_price"]), ("PAO", 12, D("0.2")), lines)

    def test_deposit_and_its_count_do_not_touch_the_item(self):
        r = lidl("COLA 1,74 A", "Deposito 0.10 0,20 F", "2 x 0,10", "Promoção -0,35", total="1,59")
        self.assertEqual((r["items"][0]["qty"], *money(r["items"][0])), (1, "1.39", "0.35", "1.74"))
        self.assertEqual(r["check"]["problems"], [])

    def test_a_free_item(self):
        self.assertEqual(money(lidl("AZEITE 3,65 B", "Promoção Lidl Plus -3,65", total="0,00")["items"][0]), ("0.00", "3.65", "3.65"))


class Continente(unittest.TestCase):
    def test_receipt_of_30_december(self):
        r = read_lines(CONTINENTE_30.splitlines())
        for name, want in (("VT ENC.ESTREMOZ", ("4.99", "12.00", "16.99")), ("CAP MAR", ("5.99", "2.81", "8.80")),
                           ("CAFE TORRADO", ("12.99", "6.00", "18.99")), ("APERITIVO APEROL", ("8.99", "1.00", "9.99")),
                           ("GEL NATA", ("8.07", "0.00", "8.07"))):
            self.assertEqual(money(named(r, name)), want, name)
        self.assertEqual((named(r, "GEL NATA")["qty"], named(r, "GEL NATA")["unit_price"]), (3, D("2.69")))
        c = r["check"]
        self.assertEqual((c["paid"], c["total"], c["discount"], c["problems"]), (D("96.90"), D("96.90"), D("45.81"), []))
        self.assertEqual(c["adjustments"], [("Desconto Cartao Utilizado 6,06", D("6.06"))])

    def test_deposits_and_a_weighed_line(self):
        r = continente("(A) MELAO BRANCO", "4,242 X 0,99 4,20", "(C) COLA  1,00", "NS VALOR DE DEPOSITO UN", "2 X 0,10 0,20",
                       "NS VALOR DE DEPOSITO 2UN  0,20", total="5,60")
        self.assertEqual([(i["name"], i["qty"], i["weight_kg"], i["total_price"]) for i in r["items"]],
                         [("MELAO BRANCO", 1, D("4.242"), D("4.20")), ("COLA", 1, "", D("1.00"))])
        self.assertEqual(r["check"]["problems"], [])


class ImportCheck(unittest.TestCase):
    def test_a_wrong_sum_or_unknown_discount_is_a_problem(self):
        self.assertIn("difference €+0.50", lidl("LEITE 2,00 A", "Vale novo -0,50", total="1,50")["check"]["problems"][0])
        self.assertEqual(len(read_lines(LIDL_30.replace("1,23EUR", "1,53EUR").splitlines())["check"]["problems"]), 1)
        self.assertIn("No total", read_lines(["LIDL", "LEITE 2,00 A"])["check"]["problems"][0])

    def test_a_suggested_weight_is_saved_as_suggested_unless_typed(self):
        history = [{"date": f"2026-1{m}-01", "store": "Continente", "category": "Talho", "name": "PEITO FRANGO", "qty": "1.0", "weight_kg": kg,
                    "unit_price": "", "total_price": eur, "discount": "0.0", "iva_band": "B"} for m, kg, eur in ((0, "1.05", "6.81"), (1, "0.503", "3.31"))]
        item = {"name": "PEITO FRANGO", "qty": 1.0, "weight_kg": "", "unit_price": 9.4, "total_price": 9.4, "discount": 0, "category": "Talho",
                "iva_band": "B", "needs_weight": True}
        printed = {**item, "name": "MACA", "weight_kg": 0.5, "weight_source": "receipt", "needs_weight": False}
        with tempfile.TemporaryDirectory() as tmp, patch.object(store, "PENDING_JSON", Path(tmp) / "p.json"), \
             patch.object(store, "ITEMS_CSV", Path(tmp) / "i.csv"), patch.object(store, "push_to_github"), \
             patch.object(ui, "load_items", return_value=history), patch.object(ui, "save_category_overrides"):
            client, saved = ui.app.test_client(), []
            for typed in ({}, {"weight_0": "1.4", "source_of_weight_0": "typed"}):
                store.add_pending_receipt("r", {"store": "Continente", "date": "2026-12-30", "total": 18.8}, [dict(item), dict(printed)])
                html = client.get("/").get_data(as_text=True)
                form = dict(re.findall(r'name="((?:source_of_)?weight_\d)"\s+value="([^"]*)"', html))
                client.post("/confirm/r", data={**form, **typed})
            saved = [(r["name"], bool(r["weight_kg"]), r["weight_source"]) for r in store.load_items()]
        self.assertEqual(saved, [("PEITO FRANGO", True, "suggested"), ("MACA", True, "receipt"),
                                 ("PEITO FRANGO", True, "typed"), ("MACA", True, "receipt")])

    def test_warning_reaches_the_review_page_and_the_paid_price_the_csv(self):
        bad = read_lines(LIDL_30.replace("Total 30,77", "Total 31,77").splitlines())
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            (tmp / "r.pdf").write_bytes(b"x")
            with patch.object(watcher, "PROCESSED", tmp / "done"), patch.object(watcher, "read_receipt", return_value=bad), \
                 patch.object(watcher, "load_aliases", return_value={}), patch("builtins.print"), \
                 patch.object(store, "PENDING_JSON", tmp / "pending.json"), patch.object(store, "ITEMS_CSV", tmp / "items.csv"), \
                 patch.object(store, "push_to_github"), patch.object(ui, "load_items", return_value=[]), \
                 patch.object(ui, "load_category_overrides", return_value={}), patch.object(ui, "save_category_overrides"):
                (tmp / "done").mkdir()
                watcher.process_receipt(tmp / "r.pdf")
                client = ui.app.test_client()
                html = client.get("/").get_data(as_text=True)
                self.assertIn("does not add up", html)
                self.assertIn("difference €-1.00", html)
                rid = next(iter(store.load_pending()))
                client.post(f"/confirm/{rid}", data={"weight_0": "0.6", "unit_price_0": "1.59", "total_price_0": "3.18"})
                rows = store.load_items()
        self.assertEqual({k: rows[0][k] for k in ("unit_price", "total_price", "discount")},
                         {"unit_price": "1.59", "total_price": "3.18", "discount": "0.8"})
        self.assertEqual(sum(D(r["total_price"]) for r in rows), D("30.77"))


class Downstream(unittest.TestCase):
    bread = as_row(named(read_lines(LIDL_30.splitlines()), "PAO DE CHIA"), weight_kg="0.6")
    wine = as_row(named(read_lines(CONTINENTE_30.splitlines()), "VT ENC"), weight_kg="0.75")

    def test_paid_values_everywhere(self):
        h = get_product_history([self.bread], "pao de chia e quinoa")
        self.assertAlmostEqual(h["rows"][0]["price"], 5.3)
        self.assertAlmostEqual(h["rows"][0]["original_price"], 3.98 / 0.6)
        self.assertAlmostEqual(h["summary"]["avg"], 5.3)
        self.assertEqual(compute_product_stats([self.bread], {})[0]["total_spend"], 3.18)
        self.assertAlmostEqual(compare([self.bread])[0]["best"]["price"], 5.3)
        h = get_product_history([self.wine], self.wine["name"].lower())
        self.assertAlmostEqual(h["rows"][0]["price"], 4.99 / 0.75)
        self.assertAlmostEqual(h["rows"][0]["original_price"], 16.99 / 0.75)

    free = {**bread, "date": "2026-12-31", "total_price": "0.0", "unit_price": "0.0", "discount": "3.98"}

    def test_a_free_item_is_a_purchase_but_not_a_price(self):
        rows = [self.bread, {**self.bread, "date": "2026-12-01", "store": "Continente", "total_price": "3.6", "discount": "0.0"}, self.free]
        h = get_product_history(rows, "pao de chia e quinoa")
        self.assertEqual((len(h["rows"]), h["rows"][0]["price"], h["rows"][0]["free"]), (3, 0, True))
        s = h["summary"]
        self.assertEqual((s["count"], s["priced_count"], s["free_count"]), (3, 2, 1))
        self.assertAlmostEqual(s["min"], 5.3)
        self.assertAlmostEqual(s["avg"], (5.3 + 6) / 2)
        p = compute_product_stats(rows, {})[0]
        self.assertEqual((p["total_spend"], p["total_units"], p["purchase_dates_count"], p["last_date"]), (6.78, 1.8, 3, "2026-12-31"))
        self.assertTrue(p["enough_history"])
        c = compare(rows)[0]
        self.assertAlmostEqual(c["best"]["price"], 5.3)
        self.assertEqual([(x["store"], x["date"].isoformat()) for x in c["stores"]], [("Lidl", "2026-12-30"), ("Continente", "2026-12-01")])
        self.assertEqual((c["days"], c["free"], c["unknown"]), (3, 1, 0))

    def test_only_free_purchases_have_no_price(self):
        s = get_product_history([self.free], "pao de chia e quinoa")["summary"]
        self.assertEqual((s["min"], s["avg"], s["count"]), (None, None, 1))
        c = compare([self.free])[0]
        self.assertEqual((c["best"], c["stores"], c["free"]), (None, [], 1))

    def test_a_free_item_does_not_choose_the_unit(self):
        rows = [{**self.bread, "weight_kg": ""}, self.free]
        s = get_product_history(rows, "pao de chia e quinoa")["summary"]
        self.assertEqual((s["price_unit"], s["min"]), ("un", 1.59))

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_public_page_calculates_the_same(self):
        html = (BASE / "index.html").read_text(encoding="utf-8")
        script = max(re.findall(r"<script>(.*?)</script>", html, re.S), key=len).split("// Rendering\n")[0]
        script = (BASE / "staples.js").read_text(encoding="utf-8") + script
        rows = [self.bread, {**self.bread, "weight_kg": "", "discount": "0.0"}, self.free, self.wine]
        for key in ("pao de chia e quinoa", self.wine["name"].lower()):
            js = f"{script}\nconsole.log(JSON.stringify(getProductHistory({json.dumps(rows)}, {json.dumps(key)}, {{}})));"
            out = subprocess.run(["node", "-"], input=js, capture_output=True, text=True, check=True).stdout
            self.assertEqual(json.loads(out), get_product_history(rows, key))


class Backfill(unittest.TestCase):
    def setUp(self):
        self.receipt = {**lidl("LEITE 1,00 A", "Promoção Lidl Plus -0,10", "LEITE 1,00 A", "COLA 4,29 A", "Promoção -0,50",
                               "PAO 2,00 x 2 4,00 B", "DESCONTO 20% -0,80", "OVOS 3,00 B", "Promoção Lidl Plus -0,30", total="11,59"),
                        "file": "a.pdf"}
        old = [as_row(i) for i in self.receipt["items"]]
        for n in (0, 4):  # "Lidl Plus" was not recognised
            old[n].update(total_price=str(float(self.receipt["items"][n]["printed_total"])), discount="0.0")
            old[n]["unit_price"] = old[n]["total_price"]
        old[3]["unit_price"] = old[3]["total_price"]  # and this was the price of two
        old[4].update(name="OVOS M 12", category="Mine", qty="1.0", weight_kg="0.7")
        other = as_row(self.receipt["items"][0], date="2026-11-01", total_price="1.0", discount="0.0")
        self.rows = [other, *old]

    def run_plan(self, rows=None, receipts=None):
        rows = rows or self.rows
        result = backfill.plan(rows, receipts or [self.receipt], {})
        new = backfill.apply_plan(rows, result)
        self.assertEqual(backfill.verify(rows, new), [])
        return result, new

    def test_only_prices_change_and_only_once(self):
        result, new = self.run_plan()
        self.assertEqual([c["line"] for c in result["changes"]], [3, 6, 7])  # not the second LEITE, not COLA
        self.assertEqual((new[1]["total_price"], new[1]["discount"]), ("0.9", "0.1"))
        self.assertEqual((new[4]["total_price"], new[4]["unit_price"]), ("3.2", "1.6"))
        self.assertEqual((new[5]["name"], new[5]["category"], new[5]["weight_kg"], new[5]["total_price"]), ("OVOS M 12", "Mine", "0.7", "2.7"))
        self.assertEqual((result["no_receipt"], new[0]), ([2], self.rows[0]))
        again, same = self.run_plan(new)
        self.assertEqual((again["changes"], same), ([], new))

    def test_the_list_of_unverified_prices_only_gets_shorter(self):
        def listed(old, result):
            return backfill.unverified(self.rows, result, old)
        some = listed(None, {"no_receipt": [2, 4], "edited": [], "ambiguous": []})
        self.assertEqual([(u["date"], u["name"]) for u in some], [("2026-11-01", "LEITE"), ("2026-12-01", "LEITE")])
        self.assertEqual(listed(some, {"no_receipt": [2, 5, 6], "edited": [], "ambiguous": []}), some[:1])

    def test_a_price_edited_by_hand_stays(self):
        self.rows[5]["total_price"] = "2.5"
        self.rows[5]["name"] = "OVOS"
        result, new = self.run_plan()
        self.assertEqual(([c["line"] for c in result["edited"]], new[5]["total_price"]), ([7], "2.5"))

    def test_a_kept_row_never_changes(self):
        keep = [{"date": "2026-12-01", "store": "Lidl", "name": "ovos  m 12"}, {"date": "2026-12-01", "store": "Lidl", "name": "GONE"}]
        result = backfill.plan(self.rows, [self.receipt], {}, keep)  # without the list, line 7 is changed
        self.assertEqual([c["line"] for c in result["changes"]], [3, 6])
        self.assertEqual((result["kept"], result["edited"]), ([7], []))
        self.assertEqual(result["keep_without_row"], [("2026-12-01", "Lidl", "gone")])

    def test_two_rows_that_fit_equally_stay(self):
        one = {**lidl("OVOS 3,00 B", "Promoção Lidl Plus -0,30", total="2,70"), "file": "b.pdf"}
        row = as_row(one["items"][0], total_price="3.0", discount="0.0", unit_price="3.0")
        result, new = self.run_plan([row, dict(row)], [one])
        self.assertEqual((len(result["ambiguous"]), new), (1, [row, row]))

    def test_checks_catch_a_wrong_change(self):
        for change in ({"total_price": "0.5"}, {"name": "X"}, {"qty": "9"}):
            self.assertTrue(backfill.verify([self.rows[1]], [{**self.rows[1], **change}]))


if __name__ == "__main__":
    unittest.main()
