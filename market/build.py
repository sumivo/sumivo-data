"""Daily Indian stock market digest from NSE's public end-of-day files. Data only: no views, tips or calls.

    python -m market.build                    # today's (IST) close, if NSE has published it
    python -m market.build --date 2026-12-04  # a given trading day
    python -m market.build --backfill 30      # the last 30 calendar days that are missing
    python -m market.build --publish          # history/market/days -> public/market (no fetching)

A day is saved to history/market/days/YYYY-MM-DD.json once NSE's index file and price file for it exist (a missing
index file means a holiday or not published yet). The 52-week high/low file and the USD/INR rate are optional: a
day saved without them is filled in by a later run. The `market` workflow commits the day files; publishing them
is left to the `data` workflow, which it starts.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import functools
import io
import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DAYS = ROOT / "history" / "market" / "days"
OUT = ROOT / "public" / "market"
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
# NSE drops connections from user agents that carry a URL; a plain product name is accepted.
UA = "sumivo-data/1.0"
NSE = "https://nsearchives.nseindia.com"
SOURCE = "NSE end-of-day files (nseindia.com)"

HEADLINE = ["Nifty 50", "Nifty Bank", "Nifty Next 50", "Nifty Midcap 150", "Nifty Smallcap 250", "India VIX"]
SECTORS = {   # NSE index name -> short name
    "Nifty Auto": "Auto", "Nifty Bank": "Bank", "Nifty Financial Services": "Financials", "Nifty FMCG": "FMCG",
    "Nifty IT": "IT", "Nifty Media": "Media", "Nifty Metal": "Metal", "Nifty Pharma": "Pharma",
    "Nifty PSU Bank": "PSU Bank", "Nifty Private Bank": "Private Bank", "Nifty Realty": "Realty",
    "Nifty Energy": "Energy", "Nifty Oil & Gas": "Oil & Gas", "Nifty Healthcare Index": "Healthcare",
    "Nifty Consumer Durables": "Consumer Durables", "Nifty Infrastructure": "Infrastructure",
}
CHART = ["Nifty 50", "Nifty Bank", "Nifty Midcap 150", "Nifty Smallcap 250", "India VIX"]
MOVERS = 5
LIST_MAX = 15            # 52-week high/low names kept per day (by turnover)
HISTORY_DAYS = 400       # trading days in the published chart series
SITE_DAYS = 60           # recent days in site.json (one archive page each on the site)


class NotFound(Exception):
    pass


class Forbidden(RuntimeError):
    """Every try got HTTP 403. NSE answers 403 (not 404) for some files that are not out yet."""


def fetch(url: str, tries: int = 3, timeout: int = 40) -> bytes:
    """GET with retries. A 404 raises NotFound at once (file not published, or not a trading day)."""
    last = None
    codes = []
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code == 404:
                raise NotFound(url) from e
            codes.append(e.code)
            last = e
        except Exception as e:  # noqa: BLE001 - network hiccup, NSE resets connections now and then
            last = e
        time.sleep(3 * (i + 1))
    if len(codes) == tries and set(codes) == {403}:
        raise Forbidden(f"{url}: {last}")
    raise RuntimeError(f"{url}: {last}")


def num(v: str) -> float | None:
    v = (v or "").strip().replace(",", "")
    if v in ("", "-", "NA"):
        return None
    try:
        return float(v)
    except ValueError:
        return None


# ---- parsers (pure, tested) ----

def parse_indices(text: str) -> list[dict]:
    out = []
    for r in csv.DictReader(io.StringIO(text)):
        r = {k.strip(): (v or "").strip() for k, v in r.items() if k}
        close = num(r.get("Closing Index Value"))
        if not r.get("Index Name") or close is None:
            continue
        out.append({"name": r["Index Name"], "close": close, "chg": num(r.get("Points Change")),
                    "pct": num(r.get("Change(%)")), "open": num(r.get("Open Index Value")),
                    "high": num(r.get("High Index Value")), "low": num(r.get("Low Index Value")),
                    "pe": num(r.get("P/E")), "pb": num(r.get("P/B")), "dy": num(r.get("Div Yield")),
                    "turnover_cr": num(r.get("Turnover (Rs. Cr.)"))})
    return out


def parse_bhav(text: str) -> dict[str, dict]:
    """sec_bhavdata_full: equity (EQ series) rows by symbol."""
    out = {}
    for r in csv.DictReader(io.StringIO(text), skipinitialspace=True):
        r = {k.strip(): (v or "").strip() for k, v in r.items() if k}
        if r.get("SERIES") != "EQ":
            continue
        prev, close = num(r.get("PREV_CLOSE")), num(r.get("CLOSE_PRICE"))
        if not prev or close is None:
            continue
        out[r["SYMBOL"]] = {"prev": prev, "close": close, "pct": round((close / prev - 1) * 100, 2),
                            "high": num(r.get("HIGH_PRICE")), "low": num(r.get("LOW_PRICE")),
                            "turnover_cr": round((num(r.get("TURNOVER_LACS")) or 0) / 100, 2)}
    return out


def parse_52wk(text: str) -> dict[str, tuple[float, float]]:
    """NSE's 52-week file "effective for" a day holds each stock's 52-week high and low up to the trading day
    BEFORE it (corporate-action adjusted). EQ series only: symbol -> (high, low). Starts with two notice lines."""
    lines = text.splitlines()
    start = next((i for i, l in enumerate(lines) if l.lstrip('"').startswith("SYMBOL")), None)
    if start is None:
        raise ValueError("52-week file: no header")
    out = {}
    for r in csv.DictReader(io.StringIO("\n".join(lines[start:]))):
        r = {k.strip(): (v or "").strip() for k, v in r.items() if k}
        hi, lo = num(r.get("Adjusted_52_Week_High")), num(r.get("Adjusted_52_Week_Low"))
        if r.get("SERIES") == "EQ" and hi and lo:
            out[r["SYMBOL"]] = (hi, lo)
    return out


def new_extremes(wk: dict[str, tuple[float, float]], bhav: dict[str, dict]) -> tuple[list[str], list[str]]:
    """Stocks whose high (low) of the day reached their previous 52-week high (low): the way NSE dates them.
    New listings have no 52-week range yet and are left out."""
    highs = [s for s, (hi, _) in wk.items() if s in bhav and bhav[s]["high"] is not None and bhav[s]["high"] >= hi]
    lows = [s for s, (_, lo) in wk.items() if s in bhav and bhav[s]["low"] is not None and bhav[s]["low"] <= lo]
    return highs, lows


def parse_members(text: str) -> dict[str, str]:
    """Index constituents file: symbol -> company name."""
    out = {}
    for r in csv.DictReader(io.StringIO(text)):
        r = {k.strip(): (v or "").strip() for k, v in r.items() if k}
        if r.get("Symbol"):
            out[r["Symbol"]] = r.get("Company Name") or r["Symbol"]
    return out


def short_name(name: str) -> str:
    for tail in (" Limited", " Ltd.", " Ltd", " Corporation", " Company"):
        if name.endswith(tail):
            name = name[: -len(tail)]
    return name.strip(" .")


# ---- assembling a day ----

def breadth(bhav: dict[str, dict]) -> dict:
    up = sum(1 for r in bhav.values() if r["close"] > r["prev"])
    down = sum(1 for r in bhav.values() if r["close"] < r["prev"])
    return {"advances": up, "declines": down, "unchanged": len(bhav) - up - down,
            "turnover_cr": round(sum(r["turnover_cr"] for r in bhav.values()), 2)}


def movers(bhav: dict[str, dict], members: dict[str, str], n: int = MOVERS) -> dict:
    rows = [{"symbol": s, "name": short_name(members[s]), "close": bhav[s]["close"], "pct": bhav[s]["pct"]}
            for s in members if s in bhav]
    rows.sort(key=lambda r: (r["pct"], r["symbol"]))
    gain = [r for r in reversed(rows) if r["pct"] > 0][:n]
    lose = [r for r in rows if r["pct"] < 0][:n]
    return {"gainers": gain, "losers": lose, "members": len(rows)}


def extremes(highs: list[str], lows: list[str], bhav: dict[str, dict]) -> dict:
    def top(syms: list[str]) -> list[dict]:
        rows = [{"symbol": s, "close": bhav[s]["close"], "pct": bhav[s]["pct"], "turnover_cr": bhav[s]["turnover_cr"]}
                for s in syms if s in bhav]
        return sorted(rows, key=lambda r: -r["turnover_cr"])[:LIST_MAX]
    return {"highs": len(highs), "lows": len(lows), "high_list": top(highs), "low_list": top(lows)}


def assemble(day: dt.date, indices: list[dict], bhav: dict[str, dict], members: dict[str, str],
             wk: dict[str, tuple[float, float]] | None, fx: dict | None) -> dict:
    by = {i["name"]: i for i in indices}
    sectors = [{"name": short, "index": name, "close": by[name]["close"], "pct": by[name]["pct"]}
               for name, short in SECTORS.items() if name in by and by[name]["pct"] is not None]
    sectors.sort(key=lambda s: -s["pct"])
    return {
        "date": day.isoformat(),
        "built": dt.datetime.now(dt.timezone.utc).isoformat(timespec="minutes"),
        "source": SOURCE,
        "headline": [by[n] for n in HEADLINE if n in by],
        "sectors": sectors,
        "breadth": breadth(bhav),
        "nifty50": movers(bhav, members),
        "extremes": extremes(*new_extremes(wk, bhav), bhav) if wk else None,
        "usdinr": fx,
        "indices": indices,
        "posted": False,
    }


# ---- fetching ----

def fetch_usdinr(day: dt.date) -> dict | None:
    """ECB reference rate for the day (or the latest before it), via frankfurter.app."""
    try:
        d = json.loads(fetch(f"https://api.frankfurter.app/{day.isoformat()}?from=USD&to=INR"))
        return {"rate": round(float(d["rates"]["INR"]), 4), "date": d["date"],
                "source": "European Central Bank reference rate (frankfurter.app)"}
    except Exception as e:  # noqa: BLE001 - optional
        print(f"::warning::USD/INR: {e}")
        return None


def fetch_52wk(day: dt.date) -> dict[str, tuple[float, float]] | None:
    try:
        return parse_52wk(fetch(f"{NSE}/content/CM_52_wk_High_low_{day:%d%m%Y}.csv").decode("utf-8", "replace"))
    except NotFound:
        return None
    except Exception as e:  # noqa: BLE001 - optional
        print(f"::warning::52-week file: {e}")
        return None


@functools.lru_cache(maxsize=1)
def nifty50() -> dict[str, str]:
    """Today's Nifty 50 members (also used for backfilled days: membership changes twice a year)."""
    return parse_members(fetch(f"{NSE}/content/indices/ind_nifty50list.csv").decode("utf-8", "replace"))


def build_day(day: dt.date) -> dict | None:
    """The day's digest, or None when NSE has no index file for it (holiday, weekend, not published yet)."""
    try:
        idx = fetch(f"{NSE}/content/indices/ind_close_all_{day:%d%m%Y}.csv")
    except NotFound:
        return None
    except Forbidden:
        now = dt.datetime.now(IST)
        if day == now.date() and now.hour < 21:
            # Before the evening NSE may answer 403 for today's file: wait for a later run. After 9 pm a 403
            # is a real block and fails the run.
            print(f"{day}: index file not out yet (HTTP 403)")
            return None
        raise
    try:
        bhav = fetch(f"{NSE}/products/content/sec_bhavdata_full_{day:%d%m%Y}.csv")
    except NotFound:
        print(f"{day}: index file out, price file not yet")
        return None
    members = nifty50()
    return assemble(day, parse_indices(idx.decode("utf-8", "replace")), parse_bhav(bhav.decode("utf-8", "replace")),
                    members, fetch_52wk(day), fetch_usdinr(day))


def day_path(day: dt.date) -> Path:
    return DAYS / f"{day.isoformat()}.json"


def load_day(day: dt.date) -> dict | None:
    p = day_path(day)
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def save_day(d: dict) -> None:
    DAYS.mkdir(parents=True, exist_ok=True)
    day_path(dt.date.fromisoformat(d["date"])).write_text(
        json.dumps(d, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8", newline="\n")


def complete(d: dict) -> bool:
    return d.get("extremes") is not None and d.get("usdinr") is not None


def update(day: dt.date, mark_posted: bool = False) -> str:
    """Fetch and save one day. Returns 'new', 'filled', 'done', or 'none' (no data for the day)."""
    old = load_day(day)
    if old and complete(old):
        return "done"
    if old:   # saved earlier without the optional parts: fill those in, keep the rest
        changed = False
        if old.get("extremes") is None:
            wk = fetch_52wk(day)
            if wk:
                bhav = parse_bhav(fetch(f"{NSE}/products/content/sec_bhavdata_full_{day:%d%m%Y}.csv")
                                  .decode("utf-8", "replace"))
                old["extremes"], changed = extremes(*new_extremes(wk, bhav), bhav), True
        if old.get("usdinr") is None:
            fx = fetch_usdinr(day)
            if fx:
                old["usdinr"], changed = fx, True
        if changed:
            save_day(old)
        return "filled" if changed else "done"
    d = build_day(day)
    if d is None:
        return "none"
    d["posted"] = mark_posted
    save_day(d)
    return "new"


# ---- publishing ----

def publish(out: Path = OUT, days_dir: Path = DAYS) -> dict:
    files = sorted(days_dir.glob("*.json"))
    days = [json.loads(p.read_text(encoding="utf-8")) for p in files]
    out.mkdir(parents=True, exist_ok=True)
    (out / "days").mkdir(exist_ok=True)
    if not days:
        meta = {"days": 0}
        (out / "meta.json").write_text(json.dumps(meta), encoding="utf-8", newline="\n")
        return meta
    for d in days:
        d = {k: v for k, v in d.items() if k != "posted"}
        (out / "days" / f"{d['date']}.json").write_text(json.dumps(d, ensure_ascii=False, separators=(",", ":")),
                                                         encoding="utf-8", newline="\n")
    latest = {k: v for k, v in days[-1].items() if k != "posted"}
    (out / "latest.json").write_text(json.dumps(latest, ensure_ascii=False, separators=(",", ":")),
                                     encoding="utf-8", newline="\n")
    recent = days[-HISTORY_DAYS:]
    series = {n: [] for n in CHART}
    for d in recent:
        by = {i["name"]: i["close"] for i in d["indices"]}
        for n in CHART:
            series[n].append(by.get(n))
    history = {"dates": [d["date"] for d in recent], "series": series,
               "breadth": [[d["breadth"]["advances"], d["breadth"]["declines"]] for d in recent]}
    (out / "history.json").write_text(json.dumps(history, separators=(",", ":")), encoding="utf-8", newline="\n")
    # One file for the Sumivo site build: the latest day in full, recent days without the all-indices table.
    recent_days = [{k: v for k, v in d.items() if k not in ("posted", "indices", "built")}
                   for d in reversed(days[-SITE_DAYS:])]
    (out / "site.json").write_text(json.dumps({"latest": latest, "recent": recent_days, "history": history},
                                              ensure_ascii=False, separators=(",", ":")),
                                   encoding="utf-8", newline="\n")
    meta = {"days": len(days), "first": days[0]["date"], "latest": latest["date"], "built": latest["built"],
            "dates": [d["date"] for d in days], "source": SOURCE}
    (out / "meta.json").write_text(json.dumps(meta, indent=1), encoding="utf-8", newline="\n")
    return meta


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", help="YYYY-MM-DD (default: today in India)")
    ap.add_argument("--backfill", type=int, default=0, help="also fetch the last N calendar days (marked posted)")
    ap.add_argument("--publish", action="store_true")
    a = ap.parse_args(argv)
    if a.publish:
        print(json.dumps({k: v for k, v in publish().items() if k != "dates"}))
        return 0
    today = dt.date.fromisoformat(a.date) if a.date else dt.datetime.now(IST).date()
    for back in range(a.backfill, 0, -1):
        day = today - dt.timedelta(days=back)
        if day.weekday() < 5:
            print(f"{day}: {update(day, mark_posted=True)}")
            time.sleep(1)
    if today.weekday() >= 5 and not a.date:
        print(f"{today}: weekend")
        return 0
    print(f"{today}: {update(today)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
