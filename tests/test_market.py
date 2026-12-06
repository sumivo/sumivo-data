import datetime as dt
import json
import tempfile
import unittest
from pathlib import Path

from market import build, telegram

IDX = """Index Name,Index Date,Open Index Value,High Index Value,Low Index Value,Closing Index Value,Points Change,Change(%),Volume,Turnover (Rs. Cr.),P/E,P/B,Div Yield
Nifty 50,04-12-2026,25677.65,25802.65,25457.15,25698.9,50.4,.2,296632748,28669.54,20.93,3.15,1.33
Nifty Bank,04-12-2026,63285.7,64379.7,62616,64118.75,843.05,1.33,405589140,13124.71,14.17,1.93,.98
Nifty IT,04-12-2026,1,1,1,38000,700,1.94,1,1,30,8,2
Nifty Auto,04-12-2026,1,1,1,24000,-150,-0.62,1,1,25,5,1
India VIX,04-12-2026,15.3125,16.0325,14.34,15.06,-0.25,-1.65,-,-,-,-,-
Broken Index,04-12-2026,-,-,-,-,-,-,-,-,-,-,-
"""

BHAV = """SYMBOL, SERIES, DATE1, PREV_CLOSE, OPEN_PRICE, HIGH_PRICE, LOW_PRICE, LAST_PRICE, CLOSE_PRICE, AVG_PRICE, TTL_TRD_QNTY, TURNOVER_LACS, NO_OF_TRADES, DELIV_QTY, DELIV_PER
HCLTECH, EQ, 04-Dec-2026, 1600.00, 1600, 1680.00, 1595.00, 1670, 1670.00, 1650, 1, 50000.00, 1, 1, 1
TRENT, EQ, 04-Dec-2026, 5000.00, 5000, 5010.00, 4860.00, 4870, 4868.50, 4900, 1, 30000.00, 1, 1, 1
SBIN, EQ, 04-Dec-2026, 900.00, 900, 905.00, 895.00, 900, 900.00, 900, 1, 20000.00, 1, 1, 1
SMALLCO, EQ, 04-Dec-2026, 100.00, 100, 110.00, 99.00, 108, 108.00, 105, 1, 100.00, 1, 1, 1
ODDBE, BE, 04-Dec-2026, 10.00, 10, 12.00, 9.00, 11, 11.00, 10, 1, 1.00, 1, -, -
"""

WK = '''"Disclaimer - adjusted for corporate actions."
"Effective for 04-Dec-2026"
"SYMBOL","SERIES","Adjusted_52_Week_High","52_Week_High_Date","Adjusted_52_Week_Low","52_Week_Low_DT"
"HCLTECH","EQ","    1680.00","01-JAN-2026","    1200.00","01-MAR-2026"
"TRENT","EQ","    7000.00","01-JAN-2026","    4900.00","01-MAR-2026"
"SBIN","EQ","    950.00","01-JAN-2026","    700.00","01-MAR-2026"
"SMALLCO","EQ","    105.00","01-JAN-2026","    80.00","01-MAR-2026"
"NEWLIST","EQ","-","-","-","-"
"ODDBE","BE","    11.00","01-JAN-2026","    5.00","01-MAR-2026"
'''

MEMBERS = """Company Name,Industry,Symbol,Series,ISIN Code
HCL Technologies Ltd.,Information Technology,HCLTECH,EQ,x
Trent Ltd.,Consumer Services,TRENT,EQ,x
State Bank of India,Financial Services,SBIN,EQ,x
Missing Co Ltd.,X,GONE,EQ,x
"""


def day_doc(fx=True, wk=True):
    return build.assemble(dt.date(2026, 12, 4), build.parse_indices(IDX), build.parse_bhav(BHAV),
                          build.parse_members(MEMBERS), build.parse_52wk(WK) if wk else None,
                          {"rate": 92.98, "date": "2026-12-04", "source": "ECB"} if fx else None)


class Parsers(unittest.TestCase):
    def test_indices(self):
        idx = build.parse_indices(IDX)
        self.assertEqual([i["name"] for i in idx], ["Nifty 50", "Nifty Bank", "Nifty IT", "Nifty Auto", "India VIX"])
        self.assertEqual(idx[0]["pct"], 0.2)
        self.assertIsNone(idx[-1]["pe"])

    def test_bhav_equity_only(self):
        b = build.parse_bhav(BHAV)
        self.assertNotIn("ODDBE", b)
        self.assertEqual(b["HCLTECH"]["pct"], 4.37)
        self.assertEqual(b["HCLTECH"]["turnover_cr"], 500.0)

    def test_52wk_skips_notice_lines_and_new_listings(self):
        wk = build.parse_52wk(WK)
        self.assertEqual(wk["SBIN"], (950.0, 700.0))
        self.assertNotIn("NEWLIST", wk)
        self.assertNotIn("ODDBE", wk)

    def test_new_extremes_count_ties(self):
        highs, lows = build.new_extremes(build.parse_52wk(WK), build.parse_bhav(BHAV))
        self.assertEqual(sorted(highs), ["HCLTECH", "SMALLCO"])     # HCLTECH equals its old high
        self.assertEqual(lows, ["TRENT"])


class Assemble(unittest.TestCase):
    def test_day(self):
        d = day_doc()
        self.assertEqual([i["name"] for i in d["headline"]], ["Nifty 50", "Nifty Bank", "India VIX"])
        self.assertEqual([s["name"] for s in d["sectors"]], ["IT", "Bank", "Auto"])
        self.assertEqual(d["breadth"], {"advances": 2, "declines": 1, "unchanged": 1, "turnover_cr": 1001.0})
        self.assertEqual([r["symbol"] for r in d["nifty50"]["gainers"]], ["HCLTECH"])
        self.assertEqual([r["symbol"] for r in d["nifty50"]["losers"]], ["TRENT"])
        self.assertEqual(d["nifty50"]["gainers"][0]["name"], "HCL Technologies")
        self.assertEqual(d["nifty50"]["members"], 3)
        self.assertEqual(d["extremes"]["highs"], 2)
        self.assertEqual(d["extremes"]["high_list"][0]["symbol"], "HCLTECH")   # by turnover
        self.assertTrue(build.complete(d))
        self.assertFalse(build.complete(day_doc(wk=False)))

    def test_publish(self):
        with tempfile.TemporaryDirectory() as t:
            days, out = Path(t) / "days", Path(t) / "out"
            days.mkdir()
            for date in ("2026-12-03", "2026-12-04"):
                d = dict(day_doc(), date=date, posted=True)
                (days / f"{date}.json").write_text(json.dumps(d), encoding="utf-8")
            meta = build.publish(out, days)
            self.assertEqual((meta["days"], meta["latest"]), (2, "2026-12-04"))
            latest = json.loads((out / "latest.json").read_text(encoding="utf-8"))
            self.assertNotIn("posted", latest)
            hist = json.loads((out / "history.json").read_text(encoding="utf-8"))
            self.assertEqual(hist["series"]["Nifty 50"], [25698.9, 25698.9])
            self.assertEqual(hist["series"]["Nifty Midcap 150"], [None, None])
            self.assertTrue((out / "days" / "2026-12-03.json").exists())
            site = json.loads((out / "site.json").read_text(encoding="utf-8"))
            self.assertEqual([d["date"] for d in site["recent"]], ["2026-12-04", "2026-12-03"])
            self.assertNotIn("indices", site["recent"][0])
            self.assertIn("indices", site["latest"])


class Telegram(unittest.TestCase):
    def test_indian_grouping(self):
        self.assertEqual(telegram.fmt(12345678.5), "1,23,45,678.50")
        self.assertEqual(telegram.fmt(25698.9), "25,698.90")
        self.assertEqual(telegram.fmt(1190, 0), "1,190")
        self.assertEqual(telegram.fmt(-150), "-150.00")

    def test_render(self):
        m = telegram.render(day_doc())
        self.assertIn("Fri 4 Dec 2026", m)
        self.assertIn("Nifty 50: <b>25,698.90</b> ▲ 0.20%", m)
        self.assertIn("🟢 IT +1.94% · Bank +1.33%", m)
        self.assertIn("🔴 Auto −0.62%", m)
        self.assertIn("52-week highs: 2 · lows: 1", m)
        self.assertIn("USD/INR: 92.98", m)
        self.assertIn("not investment advice", m)
        for word in ("buy", "sell", "target", "tip:"):
            self.assertNotIn(word, m.lower().replace("no buy or sell", ""))

    def test_render_without_optional_parts(self):
        m = telegram.render(day_doc(fx=False, wk=False))
        self.assertNotIn("52-week", m)
        self.assertNotIn("USD/INR", m)


if __name__ == "__main__":
    unittest.main()
