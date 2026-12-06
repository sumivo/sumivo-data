import datetime as dt
import json
import tempfile
import unittest
from pathlib import Path

from jobs import build, telegram

IBPS = """<div class="owl-carousel" id="appl_list">
  <div class="item"><a href="https://ibpsreg.ibps.in/psbltoct26/" target="_blank"><div class="itm">
    <div><img src="x.png"><h4 class="heading">PSB</h4></div>
    <div><p class="sub-heading mb-0">Lateral Recruitment of Specialist Officers</p></div>
    <div><p class="sub-heading mb-0">Registration From</p><p class="sub-heading"><strong>01-Dec-2026</strong></p></div>
  </div></a></div>
  <div class="item"><a href="https://ibpsreg.ibps.in/sbirajmoct26/" target="_blank"><div class="itm">
    <div><h4 class="heading">SBI</h4></div>
    <div><p class="sub-heading mb-0">Recruitment of SCO (Rajbhasha Adhikari)</p></div>
    <div><p class="sub-heading mb-0">Registration From</p><p><strong>30-Nov-2026</strong></p></div>
  </div></a></div>
</div>
<a href="https://www.ibps.in/index.php/clerical-cadre/">CRP CSA(Customer Service Associates) information page</a>"""

ISRO = """<span>Recruitment Notice</span><table class="content-table"><tbody>
<tr><td class="news"><a href="DOSRecruitment11.html"
  title=" Extension of time for receipt of applications to the post of Accounts Officer - Advt No. A.26 Dated 26.10.2026"
  target="_blank"><strong>Extension ...</strong></a></td></tr>
<tr><td class="news"><a href="ICRB_Recruitment12.html"
  title="Advt No.ISRO:ICRB:02:2026 dated 28.07.2026 - Results of the interviews for CEPO posts" target="_blank">x</a></td></tr>
</tbody></table><a href="Other.html" title="Not in the table">x</a>"""

SSC = {"statusCode": "200", "data": [
    {"headline": "Corrigendum to the Notice of Stenographers Examination, 2026", "createdAt": "2026-12-04T11:54:24.357Z",
     "attachments": [{"path": "uploads\\masterData\\NoticeBoards\\Corrigendum 04122026.pdf"}]},
    {"headline": "Combined Graduate Level Examination 2027: Notice of recruitment", "createdAt": "2026-12-01T10:00:00Z",
     "attachments": []},
]}


class Parsers(unittest.TestCase):
    def test_ibps(self):
        items = build.parse_ibps(IBPS)
        self.assertEqual([i["title"] for i in items],
                         ["PSB: Lateral Recruitment of Specialist Officers", "SBI: Recruitment of SCO (Rajbhasha Adhikari)"])
        self.assertEqual(items[0]["date"], "2026-12-01")
        self.assertEqual(items[0]["url"], "https://ibpsreg.ibps.in/psbltoct26/")
        self.assertTrue(all(i["kind"] == "job" for i in items))

    def test_isro(self):
        items = build.parse_isro(ISRO)
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0]["url"], "https://www.isro.gov.in/DOSRecruitment11.html")
        self.assertEqual(items[0]["date"], "2026-10-26")
        self.assertEqual(items[0]["kind"], "notice")       # extension of time
        self.assertEqual(items[1]["kind"], "result")
        self.assertEqual(items[1]["date"], "2026-07-28")

    def test_ssc(self):
        items = build.parse_ssc(SSC, "notice")
        self.assertEqual(items[0]["url"],
                         "https://ssc.gov.in/api/attachment/uploads/masterData/NoticeBoards/Corrigendum%2004122026.pdf")
        self.assertEqual(items[0]["date"], "2026-12-04")
        self.assertEqual(items[0]["kind"], "notice")
        self.assertEqual(items[1]["kind"], "job")
        self.assertEqual(items[1]["url"], "https://ssc.gov.in/")
        self.assertEqual(build.parse_ssc(SSC, "result")[0]["kind"], "result")

    def test_ssc_duplicates(self):
        a = build.make("ssc", "CHSL 2025: Tentative Answer Keys", "https://ssc.gov.in/a.pdf", "notice", "2026-12-04")
        b = build.make("ssc", "CHSL 2025: Tentative Answer Keys", "https://ssc.gov.in/b.pdf", "answer-key", "2026-12-04")
        c = build.make("ssc", "CHSL 2025: Tentative Answer Keys", "https://ssc.gov.in/c.pdf", "notice", "2026-12-05")
        self.assertEqual([i["url"] for i in build.dedupe_ssc([a, b, c])], ["https://ssc.gov.in/b.pdf", "https://ssc.gov.in/c.pdf"])

    def test_kind(self):
        k = build.kind_of
        self.assertEqual(k("Tentative Answer Keys of CHSL"), "answer-key")
        self.assertEqual(k("Download Admit Card for Tier-II"), "admit-card")
        self.assertEqual(k("Final result of JE exam"), "result")
        self.assertEqual(k("Schedule of interview for Scientist posts"), "notice")
        self.assertEqual(k("Recruitment of Assistants 2027"), "job")


def it(title, src="ssc", date=None):
    return build.make(src, title, "https://example.gov.in/" + title.replace(" ", "-"), None, date)


class StateRules(unittest.TestCase):
    def test_first_run_is_silent_then_new_items_announce(self):
        state = {"items": [], "sources": {}}
        new = build.merge(state, {"ssc": [it("A"), it("B"), it("A")]}, "2026-12-06T10:00+00:00")
        self.assertEqual(len(new), 2)
        self.assertFalse(any(n["announce"] for n in new))
        new = build.merge(state, {"ssc": [it("A"), it("C")], "isro": [it("X", "isro")]}, "2026-12-06T13:00+00:00")
        self.assertEqual({(n["title"], n["announce"]) for n in new}, {("C", True), ("X", False)})
        self.assertEqual(len(state["items"]), 4)

    def test_pruned_ids_never_come_back(self):
        state = {"items": [], "sources": {}}
        build.merge(state, {"ssc": [it("Old")]}, "2025-01-01T00:00+00:00")
        build.merge(state, {"ssc": []}, "2026-06-01T00:00+00:00")
        self.assertEqual(state["items"], [])
        self.assertEqual(len(state["old_ids"]), 1)
        self.assertEqual(build.merge(state, {"ssc": [it("Old")]}, "2026-06-02T00:00+00:00"), [])

    def test_publish_window_and_order(self):
        state = {"items": [], "sources": {}}
        build.merge(state, {"ssc": [it("Ancient", date="2024-01-01"), it("Recent", date="2026-11-20")]},
                    "2026-12-01T00:00+00:00")
        build.merge(state, {"ssc": [it("Fresh", date="2026-10-01")]}, "2026-12-05T00:00+00:00")
        with tempfile.TemporaryDirectory() as d:
            meta = build.publish(state, {"ssc": {"ok": True}}, "2026-12-06T00:00+00:00", Path(d))
            rows = json.loads((Path(d) / "items.json").read_text(encoding="utf-8"))["items"]
        self.assertEqual([r["title"] for r in rows], ["Fresh", "Recent"])   # new item sorts by the day we saw it
        self.assertEqual(rows[0]["day"], "2026-12-05")
        self.assertEqual(meta["items"], 2)
        self.assertNotIn("announce", rows[0])


class Telegram(unittest.TestCase):
    def test_pending_only_fresh_unposted(self):
        state = {"items": [], "sources": {"ssc": "x"}}
        build.merge(state, {"ssc": [it("Stale")]}, "2026-12-01T00:00+00:00")
        build.merge(state, {"ssc": [it("Fresh")]}, "2026-12-05T00:00+00:00")
        build.merge(state, {"ssc": [it("Done")]}, "2026-12-05T00:00+00:00")
        state["items"][0]["posted"] = True
        now = dt.datetime(2026, 12, 6, tzinfo=dt.timezone.utc)
        self.assertEqual([i["title"] for i in telegram.pending(state, now)], ["Fresh"])

    def test_render_escapes_and_splits(self):
        items = [it(f"Post {n} Grade A & B") for n in range(7)]
        msgs = telegram.render(items)
        self.assertEqual(len(msgs), 2)
        self.assertIn("Post 0 Grade A &amp; B", msgs[0])
        self.assertIn("sumivo.dpdns.org/jobs", msgs[1])
        self.assertIn('href="https://sumivo.dpdns.org/jobs/ssc/?utm_source=telegram&amp;utm_medium=channel"', msgs[0])
        self.assertLess(msgs[0].index("Details on Sumivo"), msgs[0].index("Official notice"))


if __name__ == "__main__":
    unittest.main()
