import json
import math
import unittest

from _load import load, example

ue = load("founder-cfo", "unit_economics")


def spec():
    with open(example("founder-cfo", "example.br.json"), encoding="utf-8") as fh:
        return json.load(fh)


class Brasil(unittest.TestCase):
    def test_simples_tables_match_lc123(self):
        # first bracket is the nominal rate
        self.assertAlmostEqual(ue.simples_rate("I", 100000), 0.04)
        self.assertAlmostEqual(ue.simples_rate("V", 180000), 0.155)
        # (RBT12 x nominal - deduction) / RBT12
        self.assertAlmostEqual(ue.simples_rate("I", 500000), (500000 * .095 - 13860) / 500000)
        self.assertAlmostEqual(ue.simples_rate("III", 1000000), (1000000 * .16 - 35640) / 1000000)
        self.assertAlmostEqual(ue.simples_rate("II", 4000000), (4000000 * .30 - 720000) / 4000000)
        with self.assertRaises(ue.NumbersError):
            ue.simples_rate("VI", 100000)

    def test_example_numbers(self):
        a = ue.analyse(spec())
        rate = (517968 * .095 - 13860) / 517968
        self.assertAlmostEqual(a["tax"]["rate"], rate, places=6)
        self.assertAlmostEqual(a["percent_total"], .16 + rate, places=6)
        self.assertAlmostEqual(a["contribution"], 119.90 - 61.50 - 119.90 * (.16 + rate), places=6)
        self.assertEqual(math.ceil(a["breakeven_per_day"]), 9)

    def test_percent_costs_move_with_price(self):
        base = ue.analyse(spec())
        cheaper = ue.analyse(spec(), price=base["price"] * 0.9)
        # card and commission fall with the price; fixed unit costs do not
        self.assertAlmostEqual(cheaper["variable_per_unit"] - cheaper["variable_fixed"],
                               cheaper["price"] * cheaper["percent_total"], places=6)
        self.assertLess(cheaper["variable_per_unit"], base["variable_per_unit"])

    def test_gross_up_hits_the_target(self):
        s = spec()
        p = ue.price_for_margin(s, 0.15)
        a = ue.analyse(s, price=p)
        self.assertAlmostEqual(a["margin_at_plan"], 0.15, places=3)
        self.assertIsNone(ue.price_for_margin(s, 0.80))

    def test_manual_regime_and_ceiling_flag(self):
        s = spec()
        s["brasil"] = {"regime": "manual", "aliquota_pct": 11.33, "label": "Lucro Presumido"}
        a = ue.analyse(s)
        self.assertAlmostEqual(a["tax"]["rate"], .1133)
        s = spec()
        s["plan_per_day"] = 200
        a = ue.analyse(s)
        self.assertTrue(any("ceiling" in f for f in a["flags"]))

    def test_report_is_in_reais(self):
        s = spec()
        text = ue.report(s, ue.analyse(s))
        self.assertIn("R$ 119,90", text)
        self.assertIn("Simples Nacional", text)
        self.assertNotIn("-$", text)

    def test_usd_example_untouched(self):
        with open(example("founder-cfo", "example.json"), encoding="utf-8") as fh:
            s = json.load(fh)
        a = ue.analyse(s)
        self.assertEqual(a["percent_items"], [])
        self.assertAlmostEqual(a["contribution"], 4.76, places=2)


if __name__ == "__main__":
    unittest.main()


vw = load("founder-pricing", "van_westendorp")
panel = load("founder-consumer", "panel")


class BrasilPrecos(unittest.TestCase):
    def test_parses_brazilian_prices(self):
        for raw, want in (("R$ 12,50", 12.5), ("R$ 1.234,50", 1234.5), ("1,234.50", 1234.5),
                          ("$6.50", 6.5), (7, 7.0), ("12,5", 12.5), ("1,234", 1234.0), ("0", None), ("lots", None)):
            self.assertEqual(vw._f(raw), want, raw)

    def test_panel_income_in_reais(self):
        cu = {"currency": "BRL", "income_period": "month"}
        self.assertEqual(panel.income_line({"income": 4500}, cu), "Voce ganha cerca de R$ 4.500 por mes.")
        self.assertEqual(panel.income_line({"income": 85000}, {}), "You earn about $85,000 a year.")
