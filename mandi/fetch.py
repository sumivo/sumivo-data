"""Download mandi prices from data.gov.in into history/mandi/days/YYYY-MM-DD.json.gz.

    DATAGOV_API_KEY=... python -m mandi.fetch [--days 3]

Run on a PC in India (scripts/mandi-daily.ps1): api.data.gov.in refuses GitHub's servers. For each of the last
`--days` days it asks the historical resource ("Variety-wise Daily Market Prices", filtered by date), and it adds
today's rows from the "Current Daily Price" resource, which fills during the day. A day file is rewritten only when
its rows changed, byte-for-byte the same otherwise, so git sees real updates only.
"""
from __future__ import annotations

import argparse
import datetime as dt
import http.client
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

from mandi.build import DAYS, IST, load_day, pick, save_day

API = "https://api.data.gov.in/resource/"
CURRENT = "9ef84268-d588-465a-a308-a864a43d0070"     # Current Daily Price of Various Commodities from Various Markets
HISTORY = "35985678-0d79-46b4-9ed6-6f13308a1d24"     # Variety-wise Daily Market Prices Data of Commodity
PAGE = 2000          # larger pages often break off mid-download


def download(key: str, resource: str, filters: dict | None = None) -> list[dict]:
    def get(offset: int) -> dict:
        q = urllib.parse.urlencode({"api-key": key, "format": "json", "offset": offset, "limit": PAGE, **(filters or {})})
        req = urllib.request.Request(f"{API}{resource}?{q}", headers={"User-Agent": "sumivo-data"})
        for attempt in range(6):
            try:
                with urllib.request.urlopen(req, timeout=120) as r:
                    d = json.load(r)
                if "records" in d:
                    return d
                err = d.get("error") or d.get("message") or "no records in response"
            except (urllib.error.URLError, http.client.HTTPException, TimeoutError, json.JSONDecodeError) as e:
                err = str(e).replace(key, "***")[:200]
            print(f"mandi: {resource[:8]} offset {offset} attempt {attempt + 1} failed: {err}", file=sys.stderr)
            time.sleep(min(60, 5 * 2 ** attempt))
        raise RuntimeError(f"mandi: giving up at offset {offset}")

    first = get(0)
    total = int(first.get("total") or 0)
    records = list(first["records"])
    while len(records) < total:
        page = get(len(records))["records"]
        if not page:
            break
        records.extend(page)
        time.sleep(0.3)
    return records


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=3, help="days back from today to (re)fetch from the history resource")
    a = ap.parse_args()
    key = os.environ.get("DATAGOV_API_KEY", "").strip()
    if not key:
        print("mandi: DATAGOV_API_KEY is not set", file=sys.stderr)
        return 1
    today = dt.datetime.now(IST).date()
    by_day: dict[str, list[list]] = {}
    for back in range(a.days, -1, -1):
        d = today - dt.timedelta(days=back)
        recs = download(key, HISTORY, {"filters[Arrival_Date]": d.strftime("%d/%m/%Y")})
        rows = [r for r in map(pick, recs) if r]
        by_day.setdefault(d.isoformat(), []).extend(rows)
        print(f"mandi: {d} history {len(recs)} records, {len(rows)} kept")
    recs = download(key, CURRENT)
    cur = [r for r in map(pick, recs) if r]
    for r in cur:
        by_day.setdefault(r[0], []).append(r)
    print(f"mandi: current {len(recs)} records, {len(cur)} kept")
    changed = 0
    for day, rows in sorted(by_day.items()):
        if not rows:
            continue
        rows = load_day(day) + [r[1:] for r in rows]       # history rows first; a later duplicate wins
        if save_day(day, rows):
            changed += 1
            print(f"mandi: {day} written")
    print(f"mandi: {changed} day file(s) changed in {DAYS}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
