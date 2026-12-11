"""Gold and silver benchmark rates from IBJA (India Bullion and Jewellers Association, ibjarates.com).

    python -m bullion.build            # fetch the page, save new days into history/bullion/days/
    python -m bullion.build --publish  # write public/bullion/ from the saved days (run by data.yml)
    python -m bullion.build --file X   # parse a saved copy of the page instead of fetching
    python -m bullion.build --backfill # also save the days in IBJA's "Previous 30 Days" PDF (needs pypdf)

IBJA publishes opening (AM, about 12:05 IST) and closing (PM, about 17:05 IST) rates on business days: gold per
10 g for purities 999, 995, 916, 750 and 585, and silver 999 per kg, without 3% GST and making charges. The page shows
today's rates and the previous few days, so each run saves whatever it shows; history grows a day at a time.
Fetched through the sumivo-cron Worker (DATAGOV_RELAY + /ibja) when DATAGOV_RELAY is set. Shown on Sumivo with
credit and a link to IBJA; IBJA's own paid API is the official feed for valuation and transactions.
"""
from __future__ import annotations

import argparse
import datetime as dt
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DAYS = ROOT / "history" / "bullion" / "days"
OUT = ROOT / "public" / "bullion"
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
SOURCE = "https://www.ibjarates.com/"
KEYS = ["999", "995", "916", "750", "585", "silver"]      # gold per 10 g by purity; silver 999 per kg
LABEL = {"Gold 999": "999", "Gold 995": "995", "Gold 916": "916", "Gold 750": "750", "Gold 585": "585",
         "Silver 999": "silver"}
KARAT = {"999": "24K", "995": "23K", "916": "22K", "750": "18K", "585": "14K"}
# Sanity bounds (Rs): a parse that lands outside them is a layout change, not a price.
BOUNDS = {"999": (20_000, 1_000_000), "995": (20_000, 1_000_000), "916": (15_000, 1_000_000),
          "750": (10_000, 1_000_000), "585": (8_000, 1_000_000), "silver": (20_000, 2_000_000)}
HISTORY_DAYS = 400


def fetch() -> str:
    relay = os.environ.get("DATAGOV_RELAY", "").strip().rstrip("/")
    url = f"{relay}/ibja" if relay else SOURCE
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (compatible; sumivo-data/1.0)"})
    err = ""
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.read().decode("utf-8", "replace")
        except (urllib.error.URLError, TimeoutError) as e:
            err = str(e)[:200]
        print(f"bullion: attempt {attempt + 1} failed: {err}", file=sys.stderr)
        time.sleep(10 * (attempt + 1))
    raise RuntimeError(f"bullion: could not fetch IBJA ({err})")


def num(s: str) -> int | None:
    s = re.sub(r"[^\d.]", "", html.unescape(s))
    try:
        return round(float(s)) if s else None
    except ValueError:
        return None


def checked(rates: dict) -> dict:
    """Only keys with a plausible value."""
    return {k: v for k, v in rates.items() if k in BOUNDS and v and BOUNDS[k][0] <= v <= BOUNDS[k][1]}


def parse_history(page: str) -> dict[str, dict]:
    """The 'Previous Dates Rate' tables: {date: {"am": {...}, "pm": {...}}}."""
    out: dict[str, dict] = {}
    for session in ("am", "pm"):
        m = re.search(rf'id="tab-{session}"(.*?)(?:id="tab-(?:am|pm)"|</table>\s*</div>|\Z)', page, re.S)
        if not m:
            continue
        for row in re.findall(r"<tr>(.*?)</tr>", m.group(1), re.S):
            d = re.search(r"<strong>\s*(\d{2})/(\d{2})/(\d{4})\s*</strong>", row)
            if not d:
                continue
            day = f"{d.group(3)}-{d.group(2)}-{d.group(1)}"
            rates = {LABEL[lab]: num(v) for lab, v in re.findall(r'data-label="([^"]+)"[^>]*>([^<]*)<', row)
                     if lab in LABEL}
            rates = checked(rates)
            if rates:
                out.setdefault(day, {})[session] = rates
    return out


def parse_today(page: str, today: dt.date) -> dict[str, dict]:
    """Today's table, when IBJA has uploaded rates: rows of purity, AM, PM."""
    m = re.search(r'<table id="TodayRatesTable[^"]*"(.*?)</table>', page, re.S)
    if not m or "uploaded soon" in m.group(1):
        return {}
    am: dict[str, int] = {}
    pm: dict[str, int] = {}
    for row in re.findall(r"<tr[^>]*>(.*?)</tr>", m.group(1), re.S):
        cells = [re.sub(r"<[^>]+>", " ", c) for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", row, re.S)]
        cells = [re.sub(r"\s+", " ", html.unescape(c)).strip() for c in cells]
        if len(cells) < 2:
            continue
        head = cells[0].lower()
        if "platinum" in head or "palladium" in head:
            continue        # IBJA added a "Platinum 999" row on 11 Dec 2026: it must not overwrite gold 999
        key = "silver" if "silver" in head else next((k for k in KEYS[:5] if k in head), None)
        if not key or key in am or key in pm:
            continue
        a = num(cells[1]) if len(cells) > 1 else None
        p = num(cells[2]) if len(cells) > 2 else None
        if a:
            am[key] = a
        if p:
            pm[key] = p
    rec = {}
    if checked(am):
        rec["am"] = checked(am)
    if checked(pm):
        rec["pm"] = checked(pm)
    return {today.isoformat(): rec} if rec else {}


def parse(page: str, today: dt.date) -> dict[str, dict]:
    days = parse_history(page)
    for day, rec in parse_today(page, today).items():
        days.setdefault(day, {}).update(rec)
    return days


MONTHS = {m: i for i, m in enumerate(["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov",
                                      "Dec"], 1)}


def parse_pdf_text(text: str) -> dict[str, dict]:
    """IBJA's 'Previous 30 Days' PDF as text: 'DD-Mon-YY' then AM, PM pairs for 999 995 916 750 585 silver;
    '-' for a session not published; weekend and holiday rows have no numbers."""
    out: dict[str, dict] = {}
    for m in re.finditer(r"(?m)^(\d{2})-([A-Z][a-z]{2})-(\d{2})((?:\s+(?:\d+|-)){12})\s*$", text):
        if m.group(2) not in MONTHS:
            continue
        day = dt.date(2000 + int(m.group(3)), MONTHS[m.group(2)], int(m.group(1))).isoformat()
        vals = m.group(4).split()
        rec = {}
        for i, session in enumerate(("am", "pm")):
            rates = checked({k: num(vals[2 * j + i]) if vals[2 * j + i] != "-" else None for j, k in enumerate(KEYS)})
            if rates:
                rec[session] = rates
        if rec:
            out[day] = rec
    return out


def backfill(page: str) -> dict[str, dict]:
    """Days from the 'Previous 30 Days' PDF linked on the page (needs pypdf)."""
    from io import BytesIO

    import pypdf

    link = re.search(r'href="(?:\.\./)?(UploadedFiles/30DaysPdf/[^"]+\.pdf)"', page)
    if not link:
        print("bullion: no 30-day PDF link on the page", file=sys.stderr)
        return {}
    path = urllib.parse.quote(link.group(1))
    relay = os.environ.get("DATAGOV_RELAY", "").strip().rstrip("/")
    url = f"{relay}/ibja/{path}" if relay else SOURCE + path
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (compatible; sumivo-data/1.0)"})
    with urllib.request.urlopen(req, timeout=120) as r:
        data = r.read()
    text = "\n".join(p.extract_text() or "" for p in pypdf.PdfReader(BytesIO(data)).pages)
    return parse_pdf_text(text)


def day_path(day: str) -> Path:
    return DAYS / f"{day}.json"


def load_day(day: str) -> dict:
    p = day_path(day)
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


def save_day(day: str, rec: dict) -> bool:
    """Merge new sessions into the saved day; write only when something changed."""
    old = load_day(day)
    new = {**old}
    for session in ("am", "pm"):
        if rec.get(session):
            new[session] = {**old.get(session, {}), **rec[session]}
    new["date"] = day
    if new == old:
        return False
    DAYS.mkdir(parents=True, exist_ok=True)
    day_path(day).write_text(json.dumps(new, sort_keys=True, indent=1) + "\n", encoding="utf-8")
    return True


def load_all() -> list[dict]:
    if not DAYS.exists():
        return []
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(DAYS.glob("*.json"))]


def close(d: dict) -> dict:
    """The day's best rates: closing (PM) where published, else opening (AM)."""
    return {**d.get("am", {}), **d.get("pm", {})}


def change(now: int | None, before: int | None) -> float | None:
    if not now or not before:
        return None
    return round((now - before) / before * 100, 2)


def summary(days: list[dict]) -> dict | None:
    days = [d for d in days if close(d)]
    if not days:
        return None
    last = days[-1]
    c = close(last)
    prev = close(days[-2]) if len(days) > 1 else {}

    def back(n_days: int) -> dict:
        cut = (dt.date.fromisoformat(last["date"]) - dt.timedelta(days=n_days)).isoformat()
        older = [d for d in days if d["date"] <= cut]
        return close(older[-1]) if older else {}

    w, m, y = back(7), back(30), back(365)
    rates = []
    for k in KEYS:
        if k not in c:
            continue
        unit = "kg" if k == "silver" else "10g"
        rates.append({
            "key": k, "name": "Silver 999" if k == "silver" else f"Gold {k} ({KARAT[k]})",
            "karat": KARAT.get(k), "unit": unit, "price": c[k],
            "per_gram": round(c[k] / (1000 if k == "silver" else 10), 2),
            "am": last.get("am", {}).get(k), "pm": last.get("pm", {}).get(k),
            "change_1d": change(c[k], prev.get(k)), "change_7d": change(c[k], w.get(k)),
            "change_30d": change(c[k], m.get(k)), "change_1y": change(c[k], y.get(k)),
        })
    return {"date": last["date"], "session": "pm" if last.get("pm") else "am",
            "previous": days[-2]["date"] if len(days) > 1 else None, "rates": rates}


def publish() -> int:
    days = load_all()
    s = summary(days)
    if not s:
        print("bullion: no saved days; nothing to publish")
        return 0
    OUT.mkdir(parents=True, exist_ok=True)
    hist = [{"date": d["date"], **close(d)} for d in days if close(d)][-HISTORY_DAYS:]
    sessions = [{"date": d["date"], "am": d.get("am", {}), "pm": d.get("pm", {})} for d in days][-60:]
    meta = {"source": "IBJA (India Bullion and Jewellers Association)", "source_url": SOURCE,
            "note": "Gold per 10 g, silver 999 per kg; without 3% GST and making charges.",
            "updated": dt.datetime.now(IST).isoformat(timespec="minutes"), "days": len(hist)}
    files = {
        "latest.json": {**meta, **s},
        "history.json": {**meta, "history": hist},
        "site.json": {**meta, "latest": s, "history": hist, "sessions": sessions},
    }
    for name, data in files.items():
        (OUT / name).write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    # No CSV download: the rates are IBJA's; Sumivo shows them with credit but does not redistribute them.
    print(f"bullion: published {len(hist)} days, latest {s['date']} ({s['session']})")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--publish", action="store_true")
    ap.add_argument("--file", help="parse this saved page instead of fetching")
    ap.add_argument("--backfill", action="store_true", help="also save the days in the 30-day PDF")
    a = ap.parse_args(argv)
    if a.publish:
        return publish()
    page = Path(a.file).read_text(encoding="utf-8") if a.file else fetch()
    days = parse(page, dt.datetime.now(IST).date())
    if a.backfill:
        for day, rec in backfill(page).items():
            days.setdefault(day, rec)          # the page's own figures win over the PDF
    if not days:
        print("bullion: no rates found on the page (layout changed?)", file=sys.stderr)
        return 1
    changed = [d for d, rec in sorted(days.items()) if save_day(d, rec)]
    print(f"bullion: page has {', '.join(sorted(days))}; saved {', '.join(changed) or 'nothing new'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
