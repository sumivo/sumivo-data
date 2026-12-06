import unittest

from ifsc import build

CSV = """BANK,IFSC,BRANCH,CENTRE,DISTRICT,STATE,ADDRESS,CONTACT,IMPS,RTGS,CITY,ISO3166,NEFT,MICR,UPI,SWIFT
State Bank of India,SBIN0000300,MUMBAI MAIN BRANCH,MUMBAI,MUMBAI,MAHARASHTRA,"MUMBAI MAIN BRANCH,FORT, MUMBAI 400001",+912222740000,true,true,MUMBAI,IN-MH,true,400002001,true,SBININBB104
State Bank of India,SBIN0005943,ANDHERI (EAST),MUMBAI,MUMBAI SUBURBAN,MAHARASHTRA,"ANDHERI EAST, MUMBAI",,true,true,MUMBAI,IN-MH,true,400002082,true,
State Bank of India,SBIN0001234,PUNE CAMP,PUNE,PUNE,MADHY PRADESH,"CAMP, PUNE",,true,true,PUNE,,true,NA,true,
,HDFC0CAACOB,ABC CO-OP BANK HO,SURAT,SURAT,GUJARAT,"KATARGAM, SURAT",,true,true,SURAT,IN-GJ,true,,false,
,TNGB0000001,HEAD OFFICE,SALEM,SALEM,TAMIL NADU,"SALEM",,true,true,SALEM,IN-TN,true,,false,
Broken Bank,BAD123,X,X,X,X,X,,true,true,X,IN-MH,true,,false,
"""
NAMES = {"SBIN": "State Bank of India", "HDFC": "HDFC Bank", "AACX": "ABC Co-operative Bank"}
TYPES = {"SBIN": {"type": "PSB"}, "HDFC": {"type": "Private"}, "AACX": {"type": "O-UCB"}}


class IfscTests(unittest.TestCase):
    def setUp(self):
        self.r = build.build(CSV, "v-test", "2026-12-01", {"names": NAMES, "types": TYPES})

    def test_rows_and_skips(self):
        self.assertEqual(self.r["site"]["branches"], 5)          # the malformed code is dropped
        self.assertEqual(self.r["skipped"]["no bank name or state (lookup only)"], 1)   # TNGB has no name anywhere

    def test_state_from_iso_and_typo_map(self):
        sbi = next(b for b in self.r["site"]["banks"] if b["code"] == "SBIN")
        self.assertEqual(sbi["type_name"], "Public sector bank")
        self.assertEqual({s["name"] for s in sbi["states"]}, {"Maharashtra", "Madhya Pradesh"})

    def test_sponsor_code_bank_uses_name_from_names_file(self):
        # A blank BANK falls back to banknames.json for the IFSC prefix: HDFC here.
        b = next(b for b in self.r["site"]["banks"] if b["code"] == "HDFC")
        self.assertEqual(b["name"], "HDFC Bank")

    def test_nice_text(self):
        self.assertEqual(build.nice("ANDHERI (EAST)"), "Andheri (East)")
        self.assertEqual(build.nice("SBI MIDC BRANCH OF PUNE"), "SBI MIDC Branch of Pune")
        self.assertEqual(build.nice_address("FORT,MUMBAI 400001"), "Fort, Mumbai 400001")

    def test_names_and_area(self):
        self.assertEqual(build.bank_name("Amravati Merchants Co-operative BANK"), "Amravati Merchants Co-operative Bank")
        self.assertEqual(build.bank_name("Mahila Nagarik Bank,bharuch."), "Mahila Nagarik Bank, Bharuch")
        self.assertEqual(build.nice("KASTURBA GANDHI MARG,NEW DELHI"), "Kasturba Gandhi Marg, New Delhi")
        # Fewer than 3 banks use any district here, so every row groups under "Other".
        rows = [r for b in self.r["site"]["banks"] for s in b["states"] for r in s["rows"]]
        self.assertTrue(rows and all(r[3] == "Other" for r in rows))

    def test_micr_validated(self):
        rows = {b["ifsc"]: b for b in self.r["branches"]}
        self.assertEqual(rows["SBIN0000300"]["micr"], "400002001")
        self.assertEqual(rows["SBIN0001234"]["micr"], "")

    def test_bucket_matches_js(self):
        # Same values as static/js/ifsc.js on the site: h = (Math.imul(h, 31) + c) >>> 0; h % n
        self.assertEqual(build.bucket("SBIN0000300", 1), 0)
        h = 0
        for ch in "SBIN0005943":
            h = (h * 31 + ord(ch)) % 2**32
        self.assertEqual(build.bucket("SBIN0005943", 97), h % 97)


if __name__ == "__main__":
    unittest.main()
