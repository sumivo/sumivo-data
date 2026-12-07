import datetime as dt
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from mandi import build as mb
from mandi import telegram as mt


def row(state="Odisha", market="Baripada APMC", com="Onion", modal=2000, lo=None, hi=None, district="Mayurbhanja",
        variety="Red", grade="FAQ"):
    return [state, district, market, com, variety, grade, lo or modal - 100, hi or modal + 100, modal]


class Pick(unittest.TestCase):
    def test_current_resource_record(self):
        r = mb.pick({"state": "Odisha", "district": "Mayurbhanja", "market": "Baripada APMC", "commodity": "Cabbage",
                     "variety": "Cabbage", "grade": "Medium", "arrival_date": "07/12/2026", "min_price": 1000,
                     "max_price": 1500, "modal_price": 1200})
        self.assertEqual(r, ["2026-12-07", "Odisha", "Mayurbhanja", "Baripada APMC", "Cabbage", "Cabbage", "Medium",
                             1000, 1500, 1200])

    def test_history_resource_record_and_cleanup(self):
        r = mb.pick({"Arrival_Date": "01/12/2026", "Commodity": "Bhindi (Ladies Finger )", "District": "Raipur",
                     "Grade": "FAQ", "Market": "Raipur", "Max_Price": "1,800", "Min_Price": "2000",
                     "Modal_Price": "1900", "State": "Chattisgarh", "Variety": "Other"})
        self.assertEqual(r[0], "2026-12-01")
        self.assertEqual(r[1], "Chhattisgarh")
        self.assertEqual(r[4], "Bhindi(Ladies Finger)")
        self.assertEqual(r[7:], [1800, 2000, 1900])       # min and max swapped back

    def test_slips_in_min_and_max_fall_back_to_modal(self):
        r = mb.pick({"arrival_date": "07/12/2026", "state": "Keralam", "district": "X", "market": "M", "commodity": "C",
                     "min_price": 1, "max_price": 81000, "modal_price": 2000})
        self.assertEqual(r[1], "Kerala")
        self.assertEqual(r[7:], [2000, 2000, 2000])

    def test_spread_ignores_one_bad_market(self):
        self.assertEqual(mb.spread([3, 9]), (3, 9))
        self.assertEqual(mb.spread([1] + [2000] * 20 + [90000]), (2000, 2000))

    def test_rejects_bad_rows(self):
        base = {"arrival_date": "07/12/2026", "state": "Odisha", "district": "X", "market": "M", "commodity": "C",
                "modal_price": 100}
        self.assertIsNotNone(mb.pick(base))
        self.assertIsNone(mb.pick({**base, "modal_price": 0}))
        self.assertIsNone(mb.pick({**base, "arrival_date": "2026-12-07"}))
        self.assertIsNone(mb.pick({**base, "market": " "}))


class DayFiles(unittest.TestCase):
    def test_save_is_stable_and_dedupes(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(mb, "DAYS", Path(tmp)):
            self.assertTrue(mb.save_day("2026-12-07", [row(modal=2000), row(modal=2100)]))
            self.assertEqual(mb.load_day("2026-12-07"), [row(modal=2100)])
            self.assertFalse(mb.save_day("2026-12-07", [row(modal=2100)]))


class Build(unittest.TestCase):
    def days(self):
        d = {}
        base = dt.date(2026, 11, 1)
        for i in range(37):
            day = (base + dt.timedelta(days=i)).isoformat()
            d[day] = [row(modal=1000 + 10 * i), row(state="Maharashtra", market="Lasalgaon", district="Nashik",
                                                    modal=1200 + 10 * i)]
        d["2026-12-01"].append(row(com="Tomato", modal=800))       # 6 days before the latest: still current
        d["2026-11-20"].append(row(com="Garlic", modal=9000))      # too old for the latest prices
        return d

    def test_latest_window_trend_and_change(self):
        with mock.patch.object(mb, "MIN_DAY_ROWS", 1), mock.patch.object(mb, "CHANGE_MIN", 1):
            b = mb.build(self.days())
        m = b["meta"]
        self.assertEqual(m["latest"], "2026-12-07")
        slugs = [c["slug"] for c in m["commodities"]]
        self.assertEqual(slugs, ["onion", "tomato"])
        onion = b["commodity"]["onion"]
        self.assertEqual(onion["typical"], 1460)                  # median of 1360 and 1560
        self.assertEqual(onion["markets"], 2)
        self.assertEqual(len(onion["trend"]), 31)                  # 6 Sundays left out
        # Same markets 7 days apart: median of 1360/1290 and 1560/1490.
        self.assertEqual(onion["change_7d"], round(((1360 / 1290 + 1560 / 1490) / 2 - 1) * 100, 1))
        self.assertIsNone(b["commodity"]["tomato"]["change_7d"])  # one report: nothing to compare
        self.assertEqual([s["slug"] for s in onion["states_list"]], ["maharashtra", "odisha"])
        self.assertEqual(b["commodity"]["tomato"]["rows"][0]["date"], "2026-12-01")
        self.assertEqual(b["state"]["odisha"]["districts"], [{"name": "Mayurbhanja", "markets": ["Baripada APMC"]}])
        self.assertEqual(len(b["csv"]), 3)

    def test_thin_days_left_out_of_trend(self):
        d = self.days()
        for day in ("2026-11-09", "2026-11-17"):
            d[day] = d[day][:1]                                     # one market reported instead of two
        with mock.patch.object(mb, "MIN_DAY_ROWS", 1), mock.patch.object(mb, "THIN_DAY", 0.6):
            trend = mb.build(d)["commodity"]["onion"]["trend"]
        self.assertEqual(len(trend), 29)
        self.assertNotIn("2026-11-09", [t[0] for t in trend])

    def test_change_ignores_a_new_mix_of_markets(self):
        d = self.days()
        d["2026-12-07"].append(row(state="Kerala", market="Ernakulam", district="Ernakulam", modal=9000))
        with mock.patch.object(mb, "MIN_DAY_ROWS", 1), mock.patch.object(mb, "CHANGE_MIN", 1):
            onion = mb.build(d)["commodity"]["onion"]
        self.assertEqual(onion["change_7d"], round(((1360 / 1290 + 1560 / 1490) / 2 - 1) * 100, 1))

    def test_thin_last_day_is_not_latest(self):
        d = self.days()
        d["2026-12-08"] = [row(modal=5000)]
        with mock.patch.object(mb, "MIN_DAY_ROWS", 2):
            self.assertEqual(mb.build(d)["meta"]["latest"], "2026-12-07")


class Digest(unittest.TestCase):
    def test_pick_day(self):
        full = [row()] * mt.POST_MIN_ROWS
        days = {"2026-12-06": full, "2026-12-07": full}
        evening = dt.datetime(2026, 12, 7, 21, 0, tzinfo=mb.IST)
        afternoon = dt.datetime(2026, 12, 7, 15, 0, tzinfo=mb.IST)
        self.assertEqual(mt.pick_day(days, ["2026-12-06"], evening), "2026-12-07")
        self.assertIsNone(mt.pick_day(days, ["2026-12-06"], afternoon))            # too early for today
        self.assertEqual(mt.pick_day(days, [], afternoon), "2026-12-06")            # missed yesterday
        self.assertIsNone(mt.pick_day(days, ["2026-12-06", "2026-12-07"], evening))
        self.assertIsNone(mt.pick_day({"2026-12-07": [row()]}, [], evening))         # too few reports
        self.assertIsNone(mt.pick_day({"2026-12-05": full}, [], evening))            # never older than yesterday

    def test_render(self):
        d = Build().days()
        with mock.patch.object(mb, "MIN_DAY_ROWS", 1), mock.patch.object(mb, "CHANGE_MIN", 1):
            meta = mb.build(d)["meta"]
        text = mt.render(meta, 2)
        self.assertIn("Mandi prices · Mon 7 Dec 2026", text)
        self.assertIn("Onion: <b>₹14.6</b>", text)                                  # median 1460 per quintal
        self.assertIn("utm_source=telegram", text)
        self.assertNotIn("Tomato", text)                                             # last report 6 days old

    def test_per_kg(self):
        self.assertEqual(mt.per_kg(2682), "26.8")
        self.assertEqual(mt.per_kg(1200), "12")
        self.assertEqual(mt.per_kg(12500), "125")


if __name__ == "__main__":
    unittest.main()
