import unittest

from pincode import build


def rec(office, pin, typ, state, district="KHORDHA", delivery="Delivery", lat="20.27", lng="85.84"):
    return {"circlename": "Odisha Circle", "regionname": "Bhubaneswar HQ Region", "divisionname": "Bhubaneswar Division",
            "officename": office, "pincode": pin, "officetype": typ, "delivery": delivery, "district": district,
            "statename": state, "latitude": lat, "longitude": lng}


RECORDS = [
    rec("Bhubaneswar G.P.O.", "751001", "HO", "ODISHA"),
    rec("OLD TOWN S.O", "751009", "SO", "ODISHA", lat="NA", lng="NA"),
    rec("Kalarahanga B.O", "751024", "BO", "ODISHA", delivery="Non Delivery"),
    rec("Kalarahanga B.O", "751024", "BO", "ODISHA"),                       # duplicate
    rec("Silvassa S.O", 396230, "SO", "THE DADRA AND NAGAR HAVELI AND DAMAN AND DIU", district="DADRA AND NAGAR HAVELI"),
    rec("Nowhere B.O", "012345", "BO", "ODISHA"),                            # bad pincode
    rec("Mystery B.O", "999999", "BO", "ATLANTIS"),                          # unknown state: lookup only
]


class PincodeTests(unittest.TestCase):
    def setUp(self):
        self.r = build.build(RECORDS, {"title": "t", "updated_date": "2026-11-30"})

    def test_counts_and_skips(self):
        self.assertEqual(self.r["site"]["offices"], 5)
        self.assertEqual(self.r["skipped"], {"duplicate": 1, "bad pincode": 1})
        self.assertEqual(self.r["unknown_states"], {"ATLANTIS": 1})

    def test_office_names_and_types(self):
        by_pin = {o["pincode"]: o for o in self.r["offices"]}
        self.assertEqual(by_pin["751001"]["office"], "Bhubaneswar G.P.O.")
        self.assertEqual(by_pin["751009"]["office"], "Old Town")
        self.assertEqual(by_pin["751024"]["office"], "Kalarahanga")
        self.assertEqual(by_pin["751024"]["delivery"], "Non-delivery")
        self.assertEqual(by_pin["751001"]["division"], "Bhubaneswar")
        self.assertIsNone(by_pin["751009"]["lat"])
        self.assertEqual(by_pin["751001"]["region"].lower(), "bhubaneswar hq")

    def test_no_region_placeholder(self):
        r = dict(rec("Ramgarh S.O", "829122", "SO", "ODISHA"), regionname="DivReportingCircle")
        offices = build.build([r], {"title": "t", "updated_date": "2026-11-30"})["offices"]
        self.assertEqual(offices[0]["region"], "")

    def test_states_and_districts(self):
        names = [s["name"] for s in self.r["site"]["states"]]
        self.assertEqual(names, ["Dadra and Nagar Haveli and Daman and Diu", "Odisha"])
        od = self.r["site"]["states"][1]
        self.assertEqual(od["slug"], "odisha")
        self.assertEqual(od["districts"][0]["slug"], "khordha")
        self.assertEqual([x[0] for x in od["districts"][0]["rows"]], ["751001", "751009", "751024"])
        self.assertEqual(od["pincodes"], 3)

    def test_missing_state_and_district_filled(self):
        recs = RECORDS + [rec("Na Pin B.O", "751009", "BO", "NA", district="NA"),
                          rec("Na Div B.O", "751030", "BO", "NA", district="NA"),
                          dict(rec("Lost B.O", "751031", "BO", "NA", district="NA"), divisionname="Nowhere Division")]
        r = build.build(recs, {})
        by_name = {o["office"]: o for o in r["offices"]}
        self.assertEqual((by_name["Na Pin"]["st"], by_name["Na Pin"]["district"]), ("IN-OR", "Khordha"))
        self.assertEqual((by_name["Na Div"]["st"], by_name["Na Div"]["district"]), ("IN-OR", "Khordha"))
        self.assertEqual((by_name["Lost"]["st"], by_name["Lost"]["district"]), (None, ""))
        self.assertEqual(r["filled"], {"pincode": 1, "division": 1, "unresolved": 1})
        self.assertEqual(r["unknown_states"], {"ATLANTIS": 1})
        od = r["site"]["states"][1]
        self.assertEqual(od["offices"], 5)

    def test_field_name_variants(self):
        r = build.pick({"Office Name": "X B.O", "Pincode": "110001", "StateName": "DELHI"})
        self.assertEqual((r["office"], r["pincode"], r["state"]), ("X B.O", "110001", "DELHI"))


if __name__ == "__main__":
    unittest.main()
