import datetime as dt
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from bullion import build as bb
from bullion import telegram as bt


def cells(day: str, session: str, vals: list[int]) -> str:
    labels = ["Gold 999", "Gold 995", "Gold 916", "Gold 750", "Gold 585", "Silver 999", "Platinum 999"]
    tds = "".join(f'<td class="txt-green" data-label="{lab}">{v} </td>' for lab, v in zip(labels, vals + [48000]))
    return f'<tr>\n<td data-label="{session.upper()}"><strong>{day}</strong></td>\n{tds}\n</tr>'


PAGE = f"""
<table id="TodayRatesTableDataNo" class="tableContainer ctrate"><tr><td><span>Rates will be uploaded soon</span></td></tr></table>
<div id="tab-am" class="tab-pane fade active show"><table class="table-striped"><thead><tr><th>999</th></tr></thead><tbody>
{cells("07/12/2026", "am", [128585, 128070, 117784, 96439, 75222, 158056])}
{cells("04/12/2026", "am", [125242, 124741, 114722, 93932, 73267, 150659])}
</tbody></table></div>
<div id="tab-pm" class="tab-pane fade"><table class="table-striped"><tbody>
{cells("07/12/2026", "pm", [128945, 128429, 118114, 96709, 75433, 157533])}
{cells("04/12/2026", "pm", [125747, 125244, 115184, 94310, 73562, 151276])}
</tbody></table></div>
"""

PDF_TEXT = """10 Gms 10 Gms 1 Kg 1 Kg
07-Dec-26 128585 128945 128070 128429 117784 118114 96439 96709 75222 75433 158056 157533
06-Dec-26 SUN
24-Nov-26 Market Holiday
10-Nov-26 142420 - 141850 - 130457 - 106815 - 83316 - 186000 -
(All rates in INR)
"""


class Parse(unittest.TestCase):
    def test_history_tables(self):
        d = bb.parse(PAGE, dt.date(2026, 12, 8))
        self.assertEqual(sorted(d), ["2026-12-04", "2026-12-07"])
        self.assertEqual(d["2026-12-07"]["am"]["999"], 128585)
        self.assertEqual(d["2026-12-07"]["pm"]["silver"], 157533)
        self.assertNotIn("platinum", d["2026-12-07"]["pm"])

    def test_today_table_when_uploaded(self):
        page = PAGE.replace(
            '<tr><td><span>Rates will be uploaded soon</span></td></tr>',
            "<tr><th>Purity</th><th>AM</th><th>PM</th></tr><tr><td>999</td><td>129000</td><td>129500</td></tr>"
            "<tr><td>916</td><td>118163</td><td>-</td></tr><tr><td>Silver 999</td><td>158000</td><td></td></tr>")
        d = bb.parse(page, dt.date(2026, 12, 8))
        self.assertEqual(d["2026-12-08"]["am"], {"999": 129000, "916": 118163, "silver": 158000})
        self.assertEqual(d["2026-12-08"]["pm"], {"999": 129500})

    def test_today_table_platinum_row_ignored(self):
        # IBJA's table as of 11 Dec 2026: a "Platinum 999" row after silver must not replace gold 999.
        page = PAGE.replace(
            '<tr><td><span>Rates will be uploaded soon</span></td></tr>',
            "<tr><th>Purity</th><th>AM</th><th>PM</th></tr>"
            "<tr><td>Gold 999</td><td>125145</td><td>127241</td></tr>"
            "<tr><td>Gold 995</td><td>124644</td><td>126732</td></tr>"
            "<tr><td>Silver 999</td><td>148788</td><td>152967</td></tr>"
            "<tr><td>Platinum 999</td><td>45775</td><td>47305</td></tr>")
        d = bb.parse(page, dt.date(2026, 12, 11))
        self.assertEqual(d["2026-12-11"]["am"], {"999": 125145, "995": 124644, "silver": 148788})
        self.assertEqual(d["2026-12-11"]["pm"], {"999": 127241, "995": 126732, "silver": 152967})

    def test_out_of_range_value_dropped(self):
        self.assertEqual(bb.checked({"999": 12895, "silver": 157533}), {"silver": 157533})

    def test_pdf_text(self):
        d = bb.parse_pdf_text(PDF_TEXT)
        self.assertEqual(sorted(d), ["2026-11-10", "2026-12-07"])
        self.assertEqual(d["2026-12-07"]["pm"]["999"], 128945)
        self.assertNotIn("pm", d["2026-11-10"])
        self.assertEqual(d["2026-11-10"]["am"]["silver"], 186000)


class Store(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.p = [mock.patch.object(bb, "DAYS", root / "days"), mock.patch.object(bb, "OUT", root / "out"),
                  mock.patch.object(bt, "POSTED", root / "posted.json")]
        for p in self.p:
            p.start()

    def tearDown(self):
        for p in self.p:
            p.stop()
        self.tmp.cleanup()

    def save_page(self):
        for day, rec in bb.parse(PAGE, dt.date(2026, 12, 8)).items():
            bb.save_day(day, rec)

    def test_save_merges_and_reports_change(self):
        self.assertTrue(bb.save_day("2026-12-08", {"am": {"999": 129000}}))
        self.assertTrue(bb.save_day("2026-12-08", {"pm": {"999": 129500}}))
        self.assertFalse(bb.save_day("2026-12-08", {"am": {"999": 129000}}))
        self.assertEqual(bb.load_day("2026-12-08"), {"date": "2026-12-08", "am": {"999": 129000},
                                                     "pm": {"999": 129500}})

    def test_summary_and_publish(self):
        self.save_page()
        s = bb.summary(bb.load_all())
        self.assertEqual((s["date"], s["session"], s["previous"]), ("2026-12-07", "pm", "2026-12-04"))
        g = next(r for r in s["rates"] if r["key"] == "999")
        self.assertEqual(g["per_gram"], 12894.5)
        self.assertAlmostEqual(g["change_1d"], 2.54, places=2)
        bb.publish()
        site = json.loads((bb.OUT / "site.json").read_text(encoding="utf-8"))
        self.assertEqual(len(site["history"]), 2)
        self.assertFalse((bb.OUT / "history.csv").exists())

    def test_render(self):
        self.save_page()
        msg = bt.render(bb.summary(bb.load_all()))
        self.assertIn("24K (999): <b>₹12,894/g</b> · ₹1,28,945/10 g  ▲ 2.5%", msg)
        self.assertIn("Silver (999): <b>₹1,57,533/kg</b>", msg)
        self.assertIn("Source: IBJA", msg)

    def test_first_run_marks_saved_days_posted(self):
        self.save_page()
        with mock.patch.dict("os.environ", {"TELEGRAM_BOT_TOKEN": "t", "TELEGRAM_MARKET_CHAT_ID": "c"}), \
                mock.patch.object(bt, "send") as send:
            bt.main([])
        send.assert_not_called()
        self.assertEqual(bt.load_posted(), ["2026-12-04", "2026-12-07"])

    def test_posts_new_closing_once(self):
        self.save_page()
        bt.save_posted(["2026-12-04", "2026-12-07"])
        bb.save_day("2026-12-08", {"am": {"999": 129000}})
        now = dt.datetime(2026, 12, 8, 17, 30, tzinfo=bb.IST)
        env = {"TELEGRAM_BOT_TOKEN": "t", "TELEGRAM_MARKET_CHAT_ID": "c"}
        with mock.patch.dict("os.environ", env), mock.patch.object(bt, "send") as send, \
                mock.patch.object(bt.dt, "datetime", wraps=dt.datetime) as fake:
            fake.now.return_value = now
            bt.main([])                                    # opening rates only: wait
            send.assert_not_called()
            bb.save_day("2026-12-08", {"pm": {"999": 129500, "916": 118600, "750": 97100, "silver": 158000}})
            bt.main([])
            bt.main([])
        self.assertEqual(send.call_count, 1)
        self.assertIn("2026-12-08", bt.load_posted())


if __name__ == "__main__":
    unittest.main()
