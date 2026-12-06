"""IFSC data build (bank branch codes from RBI, via the open Razorpay IFSC dataset).

    python -m ifsc.build                  # download the latest release and write public/ifsc/
    python -m ifsc.build --csv IFSC.csv   # build from a local copy (tests, offline)

Writes
  public/ifsc/site.json          banks -> states -> branch rows: everything the Sumivo site renders
  public/ifsc/code/<KEY>.json    lookup chunks {IFSC: details}; KEY is the bank code (e.g. ABHY), or for big
                                 banks the code plus bucket(ifsc, n) (e.g. SBIN-43)
  public/ifsc/index.json         {"split": {bank code: n buckets}, "fields": [...], "updated": ...}
  public/ifsc/meta.json          run summary
  public/datasets/india-ifsc-codes.csv   the cleaned branch list (open dataset)
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import io
import json
import re
import shutil
import sys
import urllib.request
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PUB = ROOT / "public"
OUT = PUB / "ifsc"
REPO = "razorpay/ifsc"
BUCKET = 250        # target rows per lookup file; big banks are spread over several files by bucket()

# ISO 3166-2:IN code -> state / union territory name. The dataset's STATE column has typos; this column doesn't.
STATES = {
    "IN-AN": "Andaman and Nicobar Islands", "IN-AP": "Andhra Pradesh", "IN-AR": "Arunachal Pradesh", "IN-AS": "Assam",
    "IN-BR": "Bihar", "IN-CH": "Chandigarh", "IN-CT": "Chhattisgarh", "IN-DH": "Dadra and Nagar Haveli and Daman and Diu",
    "IN-DL": "Delhi", "IN-GA": "Goa", "IN-GJ": "Gujarat", "IN-HP": "Himachal Pradesh", "IN-HR": "Haryana",
    "IN-JH": "Jharkhand", "IN-JK": "Jammu and Kashmir", "IN-KA": "Karnataka", "IN-KL": "Kerala", "IN-LA": "Ladakh",
    "IN-LD": "Lakshadweep", "IN-MH": "Maharashtra", "IN-ML": "Meghalaya", "IN-MN": "Manipur", "IN-MP": "Madhya Pradesh",
    "IN-MZ": "Mizoram", "IN-NL": "Nagaland", "IN-OR": "Odisha", "IN-PB": "Punjab", "IN-PY": "Puducherry",
    "IN-RJ": "Rajasthan", "IN-SK": "Sikkim", "IN-TG": "Telangana", "IN-TN": "Tamil Nadu", "IN-TR": "Tripura",
    "IN-UP": "Uttar Pradesh", "IN-UT": "Uttarakhand", "IN-WB": "West Bengal",
}
BY_NAME = {v.upper(): k for k, v in STATES.items()}
BY_NAME.update({"MADHY PRADESH": "IN-MP", "UTTARKHAND": "IN-UT", "ODHISA": "IN-OR", "ORISSA": "IN-OR",
                "DADAR AND NAGAR HAVELI": "IN-DH", "DADRA AND NAGAR HAVELI": "IN-DH", "DAMAN AND DIU": "IN-DH",
                "LUDHIANA": "IN-PB", "DAKSHIN KANNAD": "IN-KA", "PONDICHERRY": "IN-PY", "CHATTISGARH": "IN-CT"})
BANK_TYPES = {"PSB": "Public sector bank", "Private": "Private sector bank", "Foreign": "Foreign bank",
              "SFB": "Small finance bank", "PB": "Payments bank", "RRB": "Regional rural bank",
              "S-UCB": "Scheduled urban co-operative bank", "O-UCB": "Urban co-operative bank",
              "SCB": "State co-operative bank", "DCCB": "District central co-operative bank", "LAB": "Local area bank"}
SMALL = {"and", "of", "the", "for", "in", "on", "at", "by", "to"}
KEEP_UPPER = {"SBI", "ATM", "RTGS", "NEFT", "IMPS", "MICR", "HO", "RO", "ZO", "SME", "SSI", "NRI", "CPC", "PBB", "MG",
              "IDBI", "ICICI", "HDFC", "UCO", "IDFC", "AU", "DCB", "RBL", "YES", "CSB", "IOB", "PNB", "TJSB", "NKGSB",
              "SVC", "GP", "BO", "SO", "PO", "LIC", "IIT", "NIT", "AIIMS", "MIDC", "GIDC", "RIICO", "SIDCO", "II", "III", "IV"}


def bucket(ifsc: str, n: int) -> int:
    """Stable 32-bit string hash mod n. static/js/ifsc.js on the site computes the same value."""
    h = 0
    for ch in ifsc:
        h = (h * 31 + ord(ch)) & 0xFFFFFFFF
    return h % n


def slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower().replace("&", " and ")).strip("-")


def nice(s: str) -> str:
    """'ANDHERI (EAST) BRANCH' -> 'Andheri (East) Branch'. Keeps known acronyms and codes upper case."""
    s = re.sub(r"\s*,\s*(?=\S)", ", ", (s or "").strip().strip(","))
    s = re.sub(r"\s+", " ", s)
    if not s:
        return ""
    out = []
    for i, w in enumerate(s.split(" ")):
        core = re.sub(r"[^A-Za-z]", "", w).upper()
        if core in KEEP_UPPER or (any(c.isdigit() for c in w) and len(w) <= 8):
            out.append(w.upper())
        elif i and core.lower() in SMALL:
            out.append(w.lower())
        else:
            out.append(re.sub(r"[A-Za-z]+", lambda m: m.group(0).capitalize(), w.lower()))
    return " ".join(out)


def bank_name(s: str) -> str:
    """Tidy the dataset's bank names: 'Amravati Merchants Co-operative BANK' -> '... Bank', 'X Bank,amravati' -> 'X Bank, Amravati'."""
    s = re.sub(r"\bBANK\b", "Bank", s.strip())
    s = re.sub(r"\s*,\s*(\w)", lambda m: ", " + m.group(1).upper(), s)
    return re.sub(r"\s+", " ", s).rstrip(". ")


def nice_address(s: str) -> str:
    s = re.sub(r"\s*,\s*", ", ", (s or "").strip().strip(","))
    s = re.sub(r"\s+", " ", s)
    return nice(s) if s.isupper() else s


def state_code(row: dict) -> str | None:
    code = (row.get("ISO3166") or "").strip()
    if code in STATES:
        return code
    return BY_NAME.get((row.get("STATE") or "").strip().upper())


def flag(v: str) -> bool:
    return str(v).strip().lower() == "true"


def download(tag: str | None = None) -> tuple[str, str, str, dict]:
    """(csv text, release tag, release date, {bank code: name}) of the newest razorpay/ifsc release."""
    def get(url: str) -> bytes:
        # Unauthenticated on purpose: the razorpay org has an IP allow list that rejects tokens from other places.
        req = urllib.request.Request(url, headers={"User-Agent": "sumivo-data"})
        with urllib.request.urlopen(req, timeout=120) as r:
            return r.read()
    rel = json.loads(get(f"https://api.github.com/repos/{REPO}/releases/" + (f"tags/{tag}" if tag else "latest")))
    assets = {a["name"]: a["browser_download_url"] for a in rel["assets"]}
    text = get(assets["IFSC.csv"]).decode("utf-8")
    names = json.loads(get(f"https://raw.githubusercontent.com/{REPO}/{rel['tag_name']}/src/banknames.json"))
    types = json.loads(get(assets["banks.json"])) if "banks.json" in assets else {}
    return text, rel["tag_name"], rel["published_at"][:10], {"names": names, "types": types}


def build(text: str, version: str, released: str, extra: dict) -> dict:
    names: dict = extra.get("names", {})
    types: dict = extra.get("types", {})
    rows = list(csv.DictReader(io.StringIO(text)))
    # Name per bank code: the dataset's own most common name, else banknames.json.
    by_code: dict[str, Counter] = defaultdict(Counter)
    for r in rows:
        if r["BANK"].strip():
            by_code[r["IFSC"][:4]][r["BANK"].strip()] += 1

    branches, skipped = [], Counter()
    for r in rows:
        ifsc = r["IFSC"].strip().upper()
        if not re.fullmatch(r"[A-Z]{4}0[A-Z0-9]{6}", ifsc):
            skipped["bad code"] += 1
            continue
        bank = bank_name(r["BANK"].strip() or names.get(ifsc[:4]) or (by_code[ifsc[:4]].most_common(1) or [("", 0)])[0][0])
        st = state_code(r)
        micr = r["MICR"].strip()
        branches.append({
            "ifsc": ifsc, "bank": bank, "code": ifsc[:4], "branch": nice(r["BRANCH"]), "address": nice_address(r["ADDRESS"]),
            "city": nice(r["CITY"] or r["CENTRE"]), "district": nice(r["DISTRICT"]), "state": STATES.get(st, nice(r["STATE"])),
            "st": st, "micr": micr if re.fullmatch(r"\d{9}", micr) else "", "contact": r["CONTACT"].strip(),
            "neft": flag(r["NEFT"]), "rtgs": flag(r["RTGS"]), "imps": flag(r["IMPS"]), "upi": flag(r["UPI"]),
            "swift": r["SWIFT"].strip(),
        })

    # The DISTRICT column is unreliable (branch names, or city and district swapped, for some banks). A name counts as
    # a real district of a state when at least 3 banks use it there; pages group by that, else by city, else "Other".
    users: dict[tuple, set] = defaultdict(set)
    for b in branches:
        if b["bank"] and b["st"]:
            users[(b["st"], b["district"].lower())].add(b["bank"])
    known = {k for k, v in users.items() if len(v) >= 3}

    def area(b: dict) -> str:
        for v in (b["district"], b["city"]):
            if v and (b["st"], v.lower()) in known:
                return v
        return "Other"

    # Banks -> states -> rows (only rows with a bank name and a known state go on pages).
    banks: dict[str, dict] = {}
    for b in branches:
        if not b["bank"] or not b["st"]:
            skipped["no bank name or state (lookup only)"] += 1
            continue
        k = slug(b["bank"])
        bk = banks.setdefault(k, {"slug": k, "name": b["bank"], "codes": Counter(), "states": {}})
        bk["codes"][b["code"]] += 1
        s = bk["states"].setdefault(b["st"], {"slug": slug(b["state"]), "name": b["state"], "rows": []})
        s["rows"].append([b["ifsc"], b["branch"], b["city"], area(b), b["micr"], b["address"], b["contact"]])
    own_code = {n.strip().lower(): c for c, n in names.items()}
    site_banks = []
    for bk in banks.values():
        main_code = bk["codes"].most_common(1)[0][0]
        # Sub-member banks issue IFSCs under a sponsor's code (e.g. HDFC0C...): take the type from the bank's own code.
        own = own_code.get(bk["name"].lower()) or (main_code if names.get(main_code, "").lower() == bk["name"].lower() else None)
        t = (types.get(own) or {}).get("type", "") if own else ""
        states = sorted(bk["states"].values(), key=lambda s: s["name"])
        for s in states:
            s["rows"].sort(key=lambda x: (x[3] == "Other", x[3], x[2], x[1], x[0]))
            s["count"] = len(s["rows"])
        site_banks.append({
            "slug": bk["slug"], "name": bk["name"], "code": main_code, "codes": sorted(bk["codes"]),
            "type": t, "type_name": BANK_TYPES.get(t, ""), "branches": sum(s["count"] for s in states),
            "states": states,
        })
    site_banks.sort(key=lambda b: (-b["branches"], b["name"]))
    now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M+00:00")
    site = {"updated": now, "source": {"name": "RBI via razorpay/ifsc", "version": version, "date": released},
            "branches": len(branches), "banks": site_banks}
    return {"site": site, "branches": branches, "skipped": dict(skipped)}


def write(result: dict) -> dict:
    site, branches = result["site"], result["branches"]
    if OUT.exists():
        shutil.rmtree(OUT)
    (OUT / "code").mkdir(parents=True)
    (OUT / "site.json").write_text(json.dumps(site, separators=(",", ":"), ensure_ascii=False), encoding="utf-8")

    per_bank: dict[str, list] = defaultdict(list)
    for b in branches:
        per_bank[b["code"]].append(b)
    split = {c: -(-len(xs) // BUCKET) for c, xs in sorted(per_bank.items()) if len(xs) > BUCKET * 1.5}
    chunks: dict[str, dict] = defaultdict(dict)
    for b in branches:
        key = b["code"] + (f"-{bucket(b['ifsc'], split[b['code']])}" if b["code"] in split else "")
        chunks[key][b["ifsc"]] = [b["bank"], b["branch"], b["address"], b["city"], b["district"], b["state"], b["micr"],
                                  b["contact"], int(b["neft"]), int(b["rtgs"]), int(b["imps"]), int(b["upi"]), b["swift"]]
    for key, d in chunks.items():
        (OUT / "code" / f"{key}.json").write_text(json.dumps(d, separators=(",", ":"), ensure_ascii=False), encoding="utf-8")
    (OUT / "index.json").write_text(json.dumps({"updated": site["updated"], "split": split,
                                                "fields": ["bank", "branch", "address", "city", "district", "state", "micr",
                                                           "contact", "neft", "rtgs", "imps", "upi", "swift"]}))
    ds = PUB / "datasets"
    ds.mkdir(parents=True, exist_ok=True)
    with open(ds / "india-ifsc-codes.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["ifsc", "bank", "branch", "address", "city", "district", "state", "micr", "contact",
                    "neft", "rtgs", "imps", "upi", "swift"])
        for b in sorted(branches, key=lambda x: x["ifsc"]):
            w.writerow([b["ifsc"], b["bank"], b["branch"], b["address"], b["city"], b["district"], b["state"], b["micr"],
                        b["contact"], b["neft"], b["rtgs"], b["imps"], b["upi"], b["swift"]])
    meta = {"updated": site["updated"], "source_version": site["source"]["version"], "source_date": site["source"]["date"],
            "branches": len(branches), "banks": len(site["banks"]),
            "bank_state_pages": sum(len(b["states"]) for b in site["banks"]), "lookup_files": len(chunks),
            "skipped": result["skipped"]}
    (OUT / "meta.json").write_text(json.dumps(meta, indent=1))
    return meta


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv", help="local IFSC.csv instead of downloading")
    ap.add_argument("--names", help="local banknames.json (with --csv)")
    ap.add_argument("--banks", help="local banks.json (with --csv)")
    ap.add_argument("--tag", help="release tag (default: latest)")
    a = ap.parse_args(argv)
    if a.csv:
        extra = {"names": json.loads(Path(a.names).read_text(encoding="utf-8")) if a.names else {},
                 "types": json.loads(Path(a.banks).read_text(encoding="utf-8")) if a.banks else {}}
        text, version, released = Path(a.csv).read_text(encoding="utf-8"), "local", dt.date.today().isoformat()
    else:
        text, version, released, extra = download(a.tag)
    result = build(text, version, released, extra)
    if result["site"]["branches"] < 100_000 and not a.csv:
        print(f"ifsc: only {result['site']['branches']} branches; refusing to publish a truncated dataset", file=sys.stderr)
        return 1
    meta = write(result)
    print(json.dumps(meta, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
