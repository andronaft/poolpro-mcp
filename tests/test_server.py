"""Control values from the PoolPro app's own tests (test/dose_reference_2026_11_21_test.dart, checked there against
TFP Pool Math on 2026-11-21, and test/chem_test.dart), through the MCP client the way ChatGPT or Claude would call
the tools.  Run: python -m unittest discover tests"""
import asyncio
import math
import unittest

from poolpro_mcp import core as c

GAL10K = 10000 * c.LITRES_PER_GALLON


def call(tool, args):
    from mcp import Client

    from poolpro_mcp import server

    async def run():
        async with Client(server.server) as client:
            return await client.call_tool(tool, args)

    r = asyncio.run(run())
    return (not r.is_error, r.structured_content if not r.is_error else r.content[0].text)


def dose(r, role):
    return next(d for d in r["doses"] if d["role"] == role)


class Core(unittest.TestCase):
    def test_csi_lsi_by_hand(self):
        # chem_test.dart "CSI matches the Chem Geek formula worked by hand": pH 7.6, TA 80, CH 300, 25 °C → 0.078;
        # "LSI (Carrier) for the same water: −0.01".
        self.assertAlmostEqual(c.csi(7.6, 80, 300, temp_c=25), 0.078, delta=0.002)
        self.assertAlmostEqual(c.lsi(7.6, 80, 300, temp_c=25), -0.01, delta=0.01)
        self.assertLess(c.csi(7.6, 80, 300, cya=50, temp_c=25), c.csi(7.6, 80, 300, temp_c=25))
        self.assertIsNone(c.csi(7.5, 80, 0, temp_c=25))

    def test_fc_cya_chart(self):
        # chem_test.dart "TFP FC/CYA chart": CYA 40 → 3/5/7/16; 45 rounds up → 4/6/8/20; SWG 70 → 3/5/10/28;
        # 150 is off the chart, SLAM ≈ 58.5.
        f = c.fc_levels(40, "liquid")
        self.assertEqual([f.min, f.target_low, f.target_high, f.slam], [3, 5, 7, 16])
        f = c.fc_levels(45, "liquid")
        self.assertEqual([f.min, f.target_low, f.target_high, f.slam], [4, 6, 8, 20])
        f = c.fc_levels(70, "swg")
        self.assertEqual([f.min, f.target_low, f.target_high, f.slam, f.usual], [3, 5, 10, 28, 5])
        self.assertEqual(c.fc_levels(0, "liquid").slam, 10)
        hi = c.fc_levels(150, "liquid")
        self.assertTrue(hi.off_chart)
        self.assertAlmostEqual(hi.slam, 58.5, delta=1)

    def test_replace_share(self):
        self.assertEqual(c.replace_share(100, 50), 0.5)
        self.assertEqual(c.replace_share(800, 550, fill=300), 0.5)


class Tools(unittest.TestCase):
    def chlorine(self, kind, strength=None):
        products = [{"kind": kind, **({"strength_percent": strength} if strength else {})}]
        ok, r = call("plan_pool_chemical_doses", {"pool_volume": 10000, "free_chlorine": 2, "cyanuric_acid": 40,
                                                  "target_fc": 7, "products": products})
        self.assertTrue(ok, r)
        return dose(r, "chlorine")

    def test_chlorine_products(self):
        # dose_reference: FC 2 → 7 in 10,000 gal, Pool Math 51 fl oz of 12.5 %, 64 of 10 %, 104 of bleach 6 %,
        # 74 of 8.25 %; trichlor 7.3 oz, dichlor 12 oz, cal-hypo 65 % 10 oz, 73 % 9.2 oz.
        for kind, strength, want, tol in [("liquid_chlorine", 12.5, 51, 0.6), ("liquid_chlorine", 10, 64, 0.6),
                                          ("bleach", 6, 104, 0.6), ("bleach", 8.25, 74, 0.6),
                                          ("trichlor", None, 7.3, 0.2), ("dichlor", None, 12, 0.3),
                                          ("cal_hypo", 65, 10, 0.4), ("cal_hypo", 73, 9.2, 0.2)]:
            d = self.chlorine(kind, strength)
            self.assertAlmostEqual(d["amount_us"], want, delta=tol, msg=(kind, strength))
        self.assertTrue(any(e.startswith("CYA +") for e in self.chlorine("dichlor")["effects"]))

    def test_high_ph_read_at_high_chlorine(self):
        # The app's dosing.dart phTestFcLimit: above 10 ppm FC the pH test reads falsely high, said before any acid.
        args = {"pool_volume": 15000, "ph": 8.2, "total_alkalinity": 90, "cyanuric_acid": 40}
        ok, r = call("plan_pool_chemical_doses", {**args, "free_chlorine": 18})
        self.assertTrue(ok, r)
        self.assertTrue(dose(r, "acid")["effects"][0].startswith("Retest pH first"), dose(r, "acid"))
        self.assertIn(("bad", "pH may read too high at FC 18"), [(a["severity"], a["title"]) for a in r["advice"]])
        ok, r = call("plan_pool_chemical_doses", {**args, "free_chlorine": 10})
        self.assertFalse(any("too high" in a["title"] for a in r["advice"]))

    def test_ph_doses(self):
        # dose_reference "pH in 10,000 gal, TA 60": muriatic 31.45 % pH 8.0 → 7.5: 8.9 fl oz (±25 %);
        # soda ash 7.0 → 7.5: 23 oz; borax: 46 oz.
        ok, r = call("plan_pool_chemical_doses", {"pool_volume": 10000, "ph": 8.0, "total_alkalinity": 60,
                                                  "cyanuric_acid": 30, "target_ta": 60})
        self.assertTrue(ok, r)
        self.assertAlmostEqual(dose(r, "acid")["amount_us"], 8.9, delta=8.9 * 0.25)
        for kind, want in [("soda_ash", 23), ("borax", 46)]:
            ok, r = call("plan_pool_chemical_doses", {"pool_volume": 10000, "ph": 7.0, "total_alkalinity": 60,
                                                      "cyanuric_acid": 30, "target_ta": 60,
                                                      "products": [{"kind": kind}]})
            self.assertTrue(ok, r)
            self.assertAlmostEqual(dose(r, "ph_up")["amount_us"], want, delta=want * 0.25, msg=kind)

    def test_ta_ch_cya_salt(self):
        # dose_reference "TA, CH, CYA and salt in 10,000 gal": baking soda TA 40 → 60: 44.8 oz; CaCl2 94 %
        # CH 200 → 300: 157.5 oz; stabilizer CYA 20 → 40: 27 oz; salt 2,000 → 3,200 ppm: 100 lb.
        ok, r = call("plan_pool_chemical_doses", {"pool_volume": 10000, "ph": 7.5, "total_alkalinity": 40,
                                                  "target_ta": 60})
        self.assertAlmostEqual(dose(r, "alkalinity")["amount_us"], 44.8, delta=0.3)
        ok, r = call("plan_pool_chemical_doses", {"pool_volume": 10000, "ph": 7.5, "total_alkalinity": 70,
                                                  "calcium_hardness": 200, "target_ch": 300,
                                                  "products": [{"kind": "calcium_chloride", "strength_percent": 94}]})
        self.assertAlmostEqual(dose(r, "calcium")["amount_us"], 157.5, delta=1)
        ok, r = call("plan_pool_chemical_doses", {"pool_volume": 10000, "cyanuric_acid": 20, "target_cya": 40})
        self.assertAlmostEqual(dose(r, "stabilizer")["amount_us"], 27, delta=0.4)
        ok, r = call("plan_pool_chemical_doses", {"pool_volume": 10000, "salt": 2000, "sanitizer": "swg"})
        self.assertTrue(ok, r)
        self.assertAlmostEqual(dose(r, "salt")["amount_us"] / 16, 100, delta=1.5)

    def test_metric_pool(self):
        # dose_reference "metric pool, 50,000 L": 12.5 % FC 1 → 6: 1,997 mL shown "2 L"; bleach 6 %: "4.06 L";
        # baking soda TA 30 → 50: "1.68 kg".
        ok, r = call("plan_pool_chemical_doses", {"pool_volume": 50000, "units": "metric", "free_chlorine": 1,
                                                  "cyanuric_acid": 40, "target_fc": 6,
                                                  "products": [{"kind": "liquid_chlorine", "strength_percent": 12.5}]})
        self.assertTrue(ok, r)
        d = dose(r, "chlorine")
        self.assertAlmostEqual(d["amount_metric"], 1997, delta=5)
        self.assertEqual(d["how_much"], "2 L")
        ok, r = call("plan_pool_chemical_doses", {"pool_volume": 50000, "units": "metric", "ph": 7.5,
                                                  "total_alkalinity": 30, "target_ta": 50})
        self.assertEqual(dose(r, "alkalinity")["how_much"], "1.68 kg")
        self.assertIn("utm_source=mcp", r["more"]["google_play"])

    def test_typical_plan_order(self):
        # chem_test.dart "typical liquid pool: acid then chlorine": 15,000 gal, FC 2 → 7 at CYA 40, 96 fl oz of 10 %.
        ok, r = call("plan_pool_chemical_doses", {"pool_volume": 15000, "free_chlorine": 2, "cyanuric_acid": 40,
                                                  "ph": 8.0, "total_alkalinity": 80, "calcium_hardness": 350})
        self.assertTrue(ok, r)
        self.assertEqual([d["role"] for d in r["doses"]], ["acid", "chlorine"])
        self.assertEqual(dose(r, "chlorine")["to_value"], 7)
        self.assertAlmostEqual(dose(r, "chlorine")["amount_us"], 96, delta=1)
        self.assertEqual(r["levels"]["fc"], "very_low")
        self.assertIn("chlorine", r["safety"])

    def test_slam_and_advice(self):
        # chem_test.dart: high CC suggests SLAM; SLAM mode doses to 16 at CYA 40. No pH dose without TA.
        ok, r = call("plan_pool_chemical_doses", {"pool_volume": 10000, "free_chlorine": 5, "combined_chlorine": 1.2,
                                                  "cyanuric_acid": 40, "slam": True})
        self.assertEqual(dose(r, "chlorine")["to_value"], 16)
        ok, r = call("plan_pool_chemical_doses", {"pool_volume": 10000, "ph": 8.2})
        self.assertEqual(r["doses"], [])
        self.assertIn("Enter TA to dose pH", [a["title"] for a in r["advice"]])

    def test_balance_tool(self):
        ok, r = call("calculate_pool_water_balance", {"ph": 7.6, "total_alkalinity": 80, "calcium_hardness": 300,
                                                      "water_temperature": 77})
        self.assertTrue(ok, r)
        self.assertAlmostEqual(r["csi"]["value"], 0.08, delta=0.01)
        self.assertEqual(r["csi"]["state"], "balanced")
        # chem_test.dart fixture: pH 7.5, TA 60, CH 280, CYA 80, 10 °C is aggressive.
        ok, r = call("calculate_pool_water_balance", {"ph": 7.5, "total_alkalinity": 60, "calcium_hardness": 280,
                                                      "cyanuric_acid": 80, "water_temperature": 10, "units": "metric"})
        self.assertEqual(r["csi"]["state"], "corrosive")

    def test_chlorine_targets_tool(self):
        ok, r = call("get_pool_chlorine_targets", {"cyanuric_acid": 45})
        self.assertTrue(ok, r)
        self.assertEqual(r["chart_row_cya"], 50)
        self.assertEqual(r["free_chlorine"]["slam_ppm"], 20)
        ok, r = call("get_pool_chlorine_targets", {"cyanuric_acid": 70, "sanitizer": "swg"})
        self.assertEqual(r["daily_fc_target_ppm"], 5)

    def test_volume(self):
        # 32 × 16 ft, 3.5–6 ft deep: 32 × 16 × 4.75 ft³ × 7.4805 = 18,190 gal. Round 24 ft, 4 ft: π/4·24²·4 ft³.
        ok, r = call("calculate_pool_volume", {"shape": "rectangle", "length": 32, "width": 16, "shallow_depth": 3.5,
                                               "deep_depth": 6})
        self.assertTrue(ok, r)
        self.assertAlmostEqual(r["us_gallons"], 32 * 16 * 4.75 * 7.48052, delta=1)
        self.assertEqual(r["rounded"], "18,200 gal")
        ok, r = call("calculate_pool_volume", {"shape": "round", "length": 24, "shallow_depth": 4})
        self.assertAlmostEqual(r["us_gallons"], math.pi / 4 * 24 ** 2 * 4 * 7.48052, delta=1)
        ok, r = call("calculate_pool_volume", {"shape": "oval", "length": 10, "width": 5, "shallow_depth": 1.5,
                                               "dimension_unit": "m"})
        self.assertAlmostEqual(r["litres"], (50 - (1 - math.pi / 4) * 25) * 1.5 * 1000, delta=1)

    def test_limits(self):
        for args in ({"pool_volume": float("inf"), "free_chlorine": 2},
                     {"pool_volume": float("nan"), "free_chlorine": 2},
                     {"pool_volume": 1e12, "free_chlorine": 2},
                     {"pool_volume": 10000, "ph": 20},
                     {"pool_volume": 10000, "free_chlorine": 2, "products": [{"kind": "bleach"}] * 8}):
            ok, _ = call("plan_pool_chemical_doses", args)
            self.assertFalse(ok, args)
        ok, msg = call("plan_pool_chemical_doses", {"pool_volume": 10000})
        self.assertFalse(ok)
        self.assertIn("reading", msg)  # the reason reaches the model, not just "Error executing tool"
        ok, msg = call("plan_pool_chemical_doses", {"pool_volume": 10000, "free_chlorine": 2,
                                                    "products": [{"kind": "liquid_chlorine", "strength_percent": 1.25}]})
        self.assertFalse(ok)
        self.assertIn("label", msg)
        ok, msg = call("calculate_pool_volume", {"shape": "rectangle", "length": 10, "shallow_depth": 1})
        self.assertFalse(ok)
        self.assertIn("width", msg)
        ok, _ = call("calculate_pool_water_balance", {"ph": 7.5, "total_alkalinity": 80, "calcium_hardness": 0})
        self.assertFalse(ok)


if __name__ == "__main__":
    unittest.main()
