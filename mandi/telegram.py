"""Post the daily mandi price digest to the Sumivo Markets Telegram channel (shared with the NSE close).

    python -m mandi.telegram            # env TELEGRAM_BOT_TOKEN and TELEGRAM_MARKET_CHAT_ID
    python -m mandi.telegram --dry-run  # print the message for the day that would be posted (or the latest)

Run by the `mandi` workflow in the evening (about 9 pm IST) and as a morning fallback. It posts today's prices once
at least POST_MIN_ROWS reports are in and it is past POST_FROM IST; a day that was missed is posted the next day
(never older). Posted days are kept in history/mandi/posted.json. Without a token or channel it does nothing.
Data only: typical wholesale prices and their change, no advice.
"""
from __future__ import annotations

import argparse
import datetime as dt
import html
import json
import os
import sys

from jobs.telegram import send
from mandi.build import IST, ROOT, build, load_all

POSTED = ROOT / "history" / "mandi" / "posted.json"
POST_MIN_ROWS = 8000     # reports in a day before it is posted (a full weekday has about 22,000)
POST_FROM = (20, 30)     # IST: today's prices are posted from this time
KEEP = 90                # posted dates remembered
MOVERS_MIN_MARKETS = 30  # commodities with fewer markets are left out of "biggest moves"
SITE = "https://sumivo.dpdns.org/mandi/"
TAG = "?utm_source=telegram&utm_medium=channel"
STAPLES = ["onion", "tomato", "potato", "wheat", "paddy-common", "rice", "maize", "bengal-gram-gram-whole",
           "mustard", "soyabean", "cotton", "garlic", "ginger-green", "green-chilli", "brinjal", "cauliflower",
           "cabbage", "lemon", "banana", "apple"]
SHORT = {"paddy-common": "Paddy (common)", "bengal-gram-gram-whole": "Chana (gram)", "ginger-green": "Ginger (green)"}


def load_posted() -> list[str]:
    if not POSTED.exists():
        return []
    return json.loads(POSTED.read_text(encoding="utf-8"))["posted"]


def save_posted(dates: list[str]) -> None:
    POSTED.parent.mkdir(parents=True, exist_ok=True)
    POSTED.write_text(json.dumps({"posted": sorted(set(dates))[-KEEP:]}, indent=1) + "\n", encoding="utf-8")


def per_kg(rs: int) -> str:
    v = rs / 100
    return f"{v:,.0f}" if v >= 100 else f"{v:.1f}".removesuffix(".0")


def arrow(p: float | None) -> str:
    if p is None:
        return ""
    return f" {'▲' if p > 0 else '▼' if p < 0 else '•'} {abs(p):.1f}%"


def render(meta: dict, rows: int) -> str:
    e = html.escape
    day = dt.date.fromisoformat(meta["latest"])
    by = {c["slug"]: c for c in meta["commodities"]}
    out = [f"🌾 <b>Mandi prices · {day:%a} {day.day} {day:%b %Y}</b>",
           "<i>Typical wholesale price per kg, and the change in 7 days</i>", ""]
    for s in STAPLES:
        c = by.get(s)
        if c and c["date"] >= (day - dt.timedelta(days=2)).isoformat():
            out.append(f"{e(SHORT.get(s, c['name']))}: <b>₹{per_kg(c['typical'])}</b>{arrow(c['change_7d'])}")
    big = [c for c in meta["commodities"] if c["markets"] >= MOVERS_MIN_MARKETS and c["change_7d"] is not None]
    up = sorted((c for c in big if c["change_7d"] > 0), key=lambda c: -c["change_7d"])[:3]
    down = sorted((c for c in big if c["change_7d"] < 0), key=lambda c: c["change_7d"])[:3]
    if up or down:
        out += ["", f"<b>Biggest moves this week</b> ({MOVERS_MIN_MARKETS}+ markets)"]
        if up:
            out.append("▲ " + " · ".join(f"{e(c['name'])} +{c['change_7d']:.1f}%" for c in up))
        if down:
            out.append("▼ " + " · ".join(f"{e(c['name'])} −{-c['change_7d']:.1f}%" for c in down))
    out += ["", f"👉 <a href=\"{e(SITE + TAG, quote=True)}\">All {len(meta['commodities'])} commodities, by state and "
                f"market</a>",
            f"<i>APMC wholesale prices from AGMARKNET (data.gov.in), {rows:,} reports from {meta['markets']:,} "
            f"markets. Retail prices are higher.</i>"]
    return "\n".join(out)


def pick_day(days: dict[str, list], posted: list[str], now: dt.datetime) -> str | None:
    """Today once it is past POST_FROM with enough reports; otherwise yesterday if it was missed."""
    today = now.date()
    t, y = today.isoformat(), (today - dt.timedelta(days=1)).isoformat()
    if t not in posted and len(days.get(t, [])) >= POST_MIN_ROWS and (now.hour, now.minute) >= POST_FROM:
        return t
    if y not in posted and len(days.get(y, [])) >= POST_MIN_ROWS:
        return y
    return None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    days = load_all()
    if not days:
        print("mandi: no day files")
        return 0
    now = dt.datetime.now(IST)
    posted = load_posted()
    if not POSTED.exists():
        # First run: everything before today counts as posted, so old days are not announced.
        posted = [d for d in days if d < now.date().isoformat()]
        if not a.dry_run:
            save_posted(posted)
        print(f"mandi: first run, {len(posted)} earlier days marked posted")
    day = pick_day(days, posted, now)
    if a.dry_run:
        day = day or max(days)
    if not day:
        print("mandi: nothing to post (today not ready or already posted)")
        return 0
    meta = build({d: r for d, r in days.items() if d <= day})["meta"]
    if meta["latest"] != day:
        print(f"mandi: {day} has too few reports")
        return 0
    text = render(meta, len(days[day]))
    if a.dry_run:
        print(text)
        return 0
    token, chat = os.environ.get("TELEGRAM_BOT_TOKEN", ""), os.environ.get("TELEGRAM_MARKET_CHAT_ID", "")
    if not token or not chat:
        print(f"mandi: {day}: TELEGRAM_BOT_TOKEN / TELEGRAM_MARKET_CHAT_ID not set, skipping")
        return 0
    try:
        send(token, chat, text)
    except Exception as e:  # noqa: BLE001
        print(f"::warning::Telegram post failed: {e}")
        return 0
    save_posted(posted + [day])
    print(f"mandi: {day}: posted")
    return 0


if __name__ == "__main__":
    sys.exit(main())
