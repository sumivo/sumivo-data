import datetime as dt
import unittest

from mf import amfi, build

SAMPLE = """Scheme Code;ISIN Div Payout/ ISIN Growth;ISIN Div Reinvestment;Scheme Name;Plan;Option;Net Asset Value;Date

Open Ended Schemes(Equity Scheme - Large Cap Fund)

Axis Mutual Fund

120465;INF846K01DP8;-;Axis Large Cap Fund;Direct Plan;Growth Option;62.1200;04-Dec-2026
120466;INF846K01DQ6;-;Axis Large Cap Fund;Direct Plan;IDCW Option;22.1000;04-Dec-2026

Open Ended Schemes(Income/Debt Oriented Schemes - Ultra Short Term Fund)

SBI Mutual Fund

119707;INF200K01SH3;-;SBI GILT FUND;Regular Plan;GROWTH;73.5542;04-Dec-2026
100001;-;-;Broken row;;;N.A.;04-Dec-2026
"""


class AmfiTests(unittest.TestCase):
    def test_parse_latest(self):
        rows = amfi.parse_latest(SAMPLE)
        self.assertEqual([r.code for r in rows], ["120465", "120466", "119707"])
        r = rows[0]
        self.assertEqual((r.plan, r.amc, r.group, r.category), ("Direct", "Axis Mutual Fund", "Equity", "Large cap"))
        self.assertTrue(r.is_growth)
        self.assertFalse(rows[1].is_growth)
        self.assertTrue(rows[2].is_growth)
        self.assertEqual(rows[2].category, "Ultra short duration")

    def test_categories(self):
        cases = {
            "Open Ended Schemes(Equity Schemes - ELSS- Tax Saver Fund)": ("Equity", "ELSS (tax saver)"),
            "Open Ended Schemes(Equity Scheme - Large & Mid Cap Fund)": ("Equity", "Large & mid cap"),
            "Open Ended Schemes(Hybrid Schemes - Balanced Advantage Fund/ Dynamic Asset Allocation)": ("Hybrid", "Balanced advantage"),
            "Open Ended Schemes(Income/Debt Oriented Schemes - Medium to Long Term Fund)": ("Debt", "Medium to long duration"),
            "Open Ended Schemes(Other Scheme - Index Funds)": ("Index funds & ETFs", "Index funds"),
            "Open Ended Schemes(Exchange Traded Funds (ETFs) - Gold ETF)": ("Index funds & ETFs", "Gold ETF"),
            "Open Ended Schemes(Other Scheme - FoF Overseas)": ("Fund of funds", "Overseas fund of funds"),
            "Open Ended Schemes(Equity Schemes - Thematic Fund)": ("Equity", "Sectoral / thematic"),
        }
        for raw, want in cases.items():
            self.assertEqual(amfi.normalise_category(raw), want, raw)

    def test_names_and_slugs(self):
        self.assertEqual(amfi.tidy_name("SBI GILT FUND"), "SBI Gilt Fund")
        self.assertEqual(amfi.tidy_name("Axis Children's Fund"), "Axis Children's Fund")
        self.assertEqual(amfi.slugify("HDFC Banking & PSU Debt Fund"), "hdfc-banking-and-psu-debt-fund")

    def test_returns(self):
        d = dt.date(2026, 12, 4)
        self.assertEqual(build.ret(110, (dt.date(2025, 12, 4), 100), d, "1y"), 10.0)
        self.assertAlmostEqual(build.ret(133.1, (dt.date(2023, 12, 4), 100), d, "3y"), 10.0, places=1)
        self.assertIsNone(build.ret(133.1, (dt.date(2025, 12, 4), 100), d, "3y"))  # too young for 3Y
        self.assertIsNone(build.ret(100, None, d, "1y"))


if __name__ == "__main__":
    unittest.main()
