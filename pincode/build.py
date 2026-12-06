"""Pincode data build (India Post's all-India post office directory, from data.gov.in).

    python -m pincode.build                  # build from history/pincode/records.json.gz (what the daily workflow does)
    python -m pincode.fetch                  # download with $DATAGOV_API_KEY into that file (weekly, on a PC in India:
                                             # data.gov.in refuses GitHub's servers; see scripts/pincode-weekly.ps1)
    python -m pincode.build --json FILE      # build from a saved list of API records (tests)

Writes
  public/pincode/site.json          states -> districts -> post office rows: everything the Sumivo site renders
  public/pincode/pin/<NNN>.json     lookup chunks {pincode: [office rows]}; NNN is the pincode's first 3 digits
  public/pincode/index.json         {"fields": [...], "updated": ...}
  public/pincode/meta.json          run summary
  public/datasets/india-pincodes.csv   the cleaned post office list (open dataset)
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import gzip
import json
import re
import shutil
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from pathlib import Path

from ifsc.build import STATES, nice, slug

ROOT = Path(__file__).resolve().parent.parent
PUB = ROOT / "public"
OUT = PUB / "pincode"
RECORDS = ROOT / "history" / "pincode" / "records.json.gz"
RESOURCE = "5c2f62fe-5afa-4119-a499-fec9d604d5bd"
API = f"https://api.data.gov.in/resource/{RESOURCE}"
PAGE = 5000          # records per API call
MIN_OFFICES = 100_000
TYPES = {"HO": "Head Office", "SO": "Sub Office", "BO": "Branch Office", "PO": "Post Office"}
LOOKUP_FIELDS = ["office", "type", "delivery", "division", "region", "circle", "district", "state", "lat", "lng"]

BY_NAME = {v.upper(): k for k, v in STATES.items()}
BY_NAME.update({"ANDAMAN & NICOBAR ISLANDS": "IN-AN", "ANDAMAN AND NICOBAR": "IN-AN", "DELHI": "IN-DL",
                "NCT OF DELHI": "IN-DL", "ORISSA": "IN-OR", "PONDICHERRY": "IN-PY", "UTTARANCHAL": "IN-UT",
                "CHATTISGARH": "IN-CT", "DADRA AND NAGAR HAVELI": "IN-DH", "DAMAN AND DIU": "IN-DH",
                "DADRA & NAGAR HAVELI": "IN-DH", "DAMAN & DIU": "IN-DH", "JAMMU & KASHMIR": "IN-JK"})
# Field names vary between releases of the resource: map normalised names (lower case, letters only) to ours.
FIELDS = {"office": ("officename", "office"), "pincode": ("pincode", "pin"), "type": ("officetype", "type"),
          "delivery": ("delivery", "deliverystatus"), "division": ("divisionname", "division"),
          "region": ("regionname", "region"), "circle": ("circlename", "circle"),
          "district": ("district", "districtname", "taluk"), "state": ("statename", "state"),
          "lat": ("latitude", "lat"), "lng": ("longitude", "long", "lng")}


def norm_key(k: str) -> str:
    return re.sub(r"[^a-z]", "", k.lower())


def pick(rec: dict) -> dict:
    flat = {norm_key(k): v for k, v in rec.items()}
    return {ours: next((str(flat[n]).strip() for n in names if flat.get(n) not in (None, "")), "")
            for ours, names in FIELDS.items()}


def state_code(name: str) -> str | None:
    s = re.sub(r"\s+", " ", name.upper().replace("&", " AND ")).strip()
    s = re.sub(r"^THE ", "", s)
    return BY_NAME.get(s) or BY_NAME.get(name.upper().strip())


def office_name(s: str) -> tuple[str, str]:
    """'Achalpur B.O' -> ('Achalpur', 'BO'). The suffix repeats the office type; it is dropped from the name."""
    s = re.sub(r"\s+", " ", s.strip())
    m = re.search(r"\s*\b([BSHG])\.?\s?O\.?$", s, re.I)
    suffix = ""
    if m:
        suffix = m.group(1).upper() + "O"
        s = s[:m.start()].strip(" .-")
    return nice(s), suffix


def coord(v: str, lo: float, hi: float) -> float | None:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return round(x, 5) if lo <= x <= hi else None


def missing(v: str) -> bool:
    """India Post writes "NA" where it has no state or district."""
    return v.strip().upper() in ("", "NA", "N/A", "N.A.", "-")


def fill_places(offices: list[dict], share: float = 0.8) -> dict:
    """Give offices with no state or district the ones their pincode has elsewhere in the list; failing that, the
    state of their postal division, and its district when one district holds `share` of the division's offices.
    An office still without a state or district stays off the pages (pincode lookup only)."""
    by_pin, by_div = defaultdict(Counter), defaultdict(Counter)
    for o in offices:
        if o["st"] and o["district"]:
            by_pin[o["pincode"]][(o["st"], o["district"])] += 1
            by_div[(o["circle"], o["division"])][(o["st"], o["district"])] += 1
    n = Counter()
    for o in offices:
        if (o["st"] and o["district"]) or (o["state"] and not o["st"]):   # complete, or a state we do not know
            continue
        pin = Counter({k: v for k, v in by_pin[o["pincode"]].items() if not o["st"] or k[0] == o["st"]})
        div = Counter({k: v for k, v in by_div[(o["circle"], o["division"])].items()
                       if not o["st"] or k[0] == o["st"]})
        if pin:
            (st, district), _ = pin.most_common(1)[0]
            how = "pincode"
        elif div:
            states = Counter()
            for (s, _d), c in div.items():
                states[s] += c
            st = states.most_common(1)[0][0]
            (_s, district), c = Counter({k: v for k, v in div.items() if k[0] == st}).most_common(1)[0]
            if c < share * states[st]:
                district = ""
            how = "division"
        else:
            n["unresolved"] += 1
            continue
        if not o["st"]:
            o["st"], o["state"] = st, STATES.get(st, st)
        o["district"] = o["district"] or district
        n[how if o["district"] else how + ", state only"] += 1
    return dict(n)


def download(key: str) -> tuple[list[dict], dict]:
    """All records of the resource, paged. Returns (records, info about the resource)."""
    def get(offset: int) -> dict:
        q = urllib.parse.urlencode({"api-key": key, "format": "json", "offset": offset, "limit": PAGE})
        req = urllib.request.Request(f"{API}?{q}", headers={"User-Agent": "sumivo-data"})
        for attempt in range(6):
            try:
                with urllib.request.urlopen(req, timeout=120) as r:
                    d = json.load(r)
                if "records" in d:
                    return d
                err = d.get("error") or d.get("message") or "no records in response"
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as e:
                err = str(e).replace(key, "***")
            print(f"pincode: offset {offset} attempt {attempt + 1} failed: {err}", file=sys.stderr)
            time.sleep(min(60, 5 * 2 ** attempt))
        raise RuntimeError(f"pincode: giving up at offset {offset}")

    first = get(0)
    total = int(first.get("total") or 0)
    records = list(first["records"])
    info = {"title": first.get("title", ""), "updated_date": first.get("updated_date", ""), "total": total,
            "fields": [f.get("id") for f in first.get("field", [])]}
    print(f"pincode: {total} records; fields {info['fields']}")
    while len(records) < total:
        page = get(len(records))["records"]
        if not page:
            break
        records.extend(page)
        time.sleep(0.5)
    return records, info


def build(records: list[dict], info: dict) -> dict:
    offices, skipped, unknown_states = [], Counter(), Counter()
    seen = set()
    for rec in records:
        r = pick(rec)
        pin = re.sub(r"\D", "", r["pincode"])
        if not re.fullmatch(r"[1-9]\d{5}", pin):
            skipped["bad pincode"] += 1
            continue
        name, suffix = office_name(r["office"])
        if not name:
            skipped["no office name"] += 1
            continue
        typ = re.sub(r"[^A-Z]", "", r["type"].upper())[:2] or suffix
        st = None if missing(r["state"]) else state_code(r["state"])
        if not st and not missing(r["state"]):
            unknown_states[r["state"]] += 1
        key = (pin, name.lower(), typ)
        if key in seen:
            skipped["duplicate"] += 1
            continue
        seen.add(key)
        offices.append({
            "pincode": pin, "office": name, "type": typ if typ in TYPES else "",
            "delivery": "Non-delivery" if "non" in r["delivery"].lower() else ("Delivery" if r["delivery"] else ""),
            "division": nice(re.sub(r"\s+Division$", "", r["division"], flags=re.I)),
            # "DivReportingCircle": the division reports straight to the circle, so the office has no region.
            "region": "" if missing(r["region"]) or re.sub(r"\W", "", r["region"]).lower() == "divreportingcircle"
                      else nice(re.sub(r"\s+Region$", "", r["region"], flags=re.I)),
            "circle": nice(re.sub(r"\s+Circle$", "", r["circle"], flags=re.I)),
            "district": "" if missing(r["district"]) else nice(r["district"]),
            "state": "" if missing(r["state"]) else STATES.get(st, nice(r["state"])), "st": st,
            "lat": coord(r["lat"], 6.0, 37.5), "lng": coord(r["lng"], 68.0, 97.5),
        })

    filled = fill_places(offices)

    states: dict[str, dict] = {}
    for o in offices:
        if not o["st"] or not o["district"]:
            continue
        s = states.setdefault(o["st"], {"slug": slug(o["state"]), "name": o["state"], "st": o["st"], "districts": {}})
        d = s["districts"].setdefault(o["district"].lower(), {"slug": slug(o["district"]), "name": o["district"], "rows": []})
        d["rows"].append([o["pincode"], o["office"], o["type"], o["delivery"], o["division"]])
    site_states = []
    for s in sorted(states.values(), key=lambda s: s["name"]):
        dists = sorted(s["districts"].values(), key=lambda d: d["name"])
        used = Counter()
        for d in dists:                       # two district names can share a slug ("X" and "X."): keep URLs unique
            used[d["slug"]] += 1
            if used[d["slug"]] > 1:
                d["slug"] = f"{d['slug']}-{used[d['slug']]}"
            d["rows"].sort(key=lambda x: (x[0], {"HO": 0, "SO": 1, "PO": 1, "BO": 2}.get(x[2], 3), x[1]))
            d["offices"] = len(d["rows"])
            d["pincodes"] = len({x[0] for x in d["rows"]})
        site_states.append({"slug": s["slug"], "name": s["name"], "st": s["st"],
                            "offices": sum(d["offices"] for d in dists),
                            "pincodes": len({x[0] for d in dists for x in d["rows"]}), "districts": dists})
    now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M+00:00")
    site = {"updated": now,
            "source": {"name": "India Post via data.gov.in", "title": info.get("title", ""),
                       "date": str(info.get("updated_date", ""))[:10]},
            "offices": len(offices), "pincodes": len({o["pincode"] for o in offices}), "states": site_states}
    return {"site": site, "offices": offices, "skipped": dict(skipped), "unknown_states": dict(unknown_states),
            "filled": filled}


def write(result: dict) -> dict:
    site, offices = result["site"], result["offices"]
    if OUT.exists():
        shutil.rmtree(OUT)
    (OUT / "pin").mkdir(parents=True)
    (OUT / "site.json").write_text(json.dumps(site, separators=(",", ":"), ensure_ascii=False), encoding="utf-8")
    chunks: dict[str, dict] = defaultdict(lambda: defaultdict(list))
    for o in sorted(offices, key=lambda o: (o["pincode"], o["type"] != "HO", o["type"] == "BO", o["office"])):
        chunks[o["pincode"][:3]][o["pincode"]].append([o[f] for f in LOOKUP_FIELDS])
    for key, d in chunks.items():
        (OUT / "pin" / f"{key}.json").write_text(json.dumps(d, separators=(",", ":"), ensure_ascii=False),
                                                 encoding="utf-8")
    (OUT / "index.json").write_text(json.dumps({"updated": site["updated"], "fields": LOOKUP_FIELDS}))
    ds = PUB / "datasets"
    ds.mkdir(parents=True, exist_ok=True)
    cols = ["pincode", "office", "type", "delivery", "division", "region", "circle", "district", "state", "lat", "lng"]
    with open(ds / "india-pincodes.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(cols)
        for o in sorted(offices, key=lambda o: (o["pincode"], o["office"])):
            w.writerow(["" if o[c] is None else o[c] for c in cols])
    meta = {"updated": site["updated"], "source_date": site["source"]["date"], "offices": site["offices"],
            "pincodes": site["pincodes"], "states": len(site["states"]),
            "district_pages": sum(len(s["districts"]) for s in site["states"]), "lookup_files": len(chunks),
            "with_coordinates": sum(1 for o in offices if o["lat"] and o["lng"]),
            "skipped": result["skipped"], "unknown_states": result["unknown_states"],
            "filled_places": result.get("filled", {})}
    (OUT / "meta.json").write_text(json.dumps(meta, indent=1))
    return meta


def read_records(path: Path) -> tuple[list[dict], dict]:
    """{"info": {...}, "records": [...]} as written by pincode.fetch."""
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        d = json.load(fh)
    return d["records"], d.get("info", {})


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", help="local JSON list of API records (tests)")
    ap.add_argument("--records", default=str(RECORDS), help="records file written by pincode.fetch")
    a = ap.parse_args(argv)
    if a.json:
        records, info = json.loads(Path(a.json).read_text(encoding="utf-8")), {"title": "local"}
    else:
        if not Path(a.records).exists():
            print(f"pincode: {a.records} does not exist yet (run pincode.fetch on a PC in India)", file=sys.stderr)
            return 1
        records, info = read_records(Path(a.records))
    result = build(records, info)
    if result["site"]["offices"] < MIN_OFFICES and not a.json:
        print(f"pincode: only {result['site']['offices']} offices; refusing to publish a truncated dataset",
              file=sys.stderr)
        return 1
    meta = write(result)
    print(json.dumps(meta, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
