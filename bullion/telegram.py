"""Post the day's gold and silver closing rates (IBJA) to the Sumivo Markets Telegram channel.

    python -m bullion.telegram            # env TELEGRAM_BOT_TOKEN and TELEGRAM_MARKET_CHAT_ID
    python -m bullion.telegram --dry-run  # print the message for the newest day

Posts the newest saved day once IBJA's closing (PM) rates are in, if it is at most FRESH_DAYS old and not posted yet;
posted days are kept in history/bullion/posted.json. Without a token or channel it does nothing. Data only.
"""
from __future__ import annotations

import argparse
import datetime as dt
import html
import json
import os
import sys

from bullion.build import DAYS, IST, KARAT, load_all, summary
from jobs.telegram import send

POSTED = DAYS.parent / "posted.json"
FRESH_DAYS = 2
KEEP = 90
SITE = "https://sumivo.dpdns.org/markets/"   # /gold-rate/ once the site page is live
TAG = "?utm_source=telegram&utm_medium=channel"
SHOW = ["999", "916", "750"]      # 24K, 22K, 18K


def inr(x: float) -> str:
    """Indian digit grouping: 1,28,945."""
    s = f"{round(x):d}"
    if len(s) <= 3:
        return s
    head, tail = s[:-3], s[-3:]
    groups = []
    while len(head) > 2:
        groups.insert(0, head[-2:])
        head = head[:-2]
    return ",".join(([head] if head else []) + groups + [tail])


def arrow(p: float | None) -> str:
    if p is None:
        return ""
    return f"  {'▲' if p > 0 else '▼' if p < 0 else '•'} {abs(p):.1f}%"


def render(s: dict) -> str:
    day = dt.date.fromisoformat(s["date"])
    by = {r["key"]: r for r in s["rates"]}
    out = [f"🪙 <b>Gold &amp; silver rates · {day:%a} {day.day} {day:%b %Y}</b>",
           f"<i>IBJA {'closing' if s['session'] == 'pm' else 'opening'} rates, change from the previous day</i>", ""]
    for k in SHOW:
        r = by.get(k)
        if r:
            out.append(f"{KARAT[k]} ({k}): <b>₹{inr(r['per_gram'])}/g</b> · ₹{inr(r['price'])}/10 g"
                       f"{arrow(r['change_1d'])}")
    r = by.get("silver")
    if r:
        out.append(f"Silver (999): <b>₹{inr(r['price'])}/kg</b> · ₹{inr(r['per_gram'])}/g{arrow(r['change_1d'])}")
    g = by.get("999")
    if g and g.get("change_30d") is not None:
        out += ["", f"24K gold in 30 days: {'+' if g['change_30d'] >= 0 else '−'}{abs(g['change_30d']):.1f}%"]
    out += ["", f"👉 <a href=\"{html.escape(SITE + TAG, quote=True)}\">Charts, history and price calculator</a>",
            "<i>Without 3% GST and making charges. Source: IBJA (ibjarates.com). Information only, not investment "
            "advice.</i>"]
    return "\n".join(out)


def load_posted() -> list[str]:
    return json.loads(POSTED.read_text(encoding="utf-8"))["posted"] if POSTED.exists() else []


def save_posted(dates: list[str]) -> None:
    POSTED.parent.mkdir(parents=True, exist_ok=True)
    POSTED.write_text(json.dumps({"posted": sorted(set(dates))[-KEEP:]}, indent=1) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    days = load_all()
    s = summary(days)
    if not s:
        print("bullion: no saved days")
        return 0
    if a.dry_run:
        print(render(s))
        return 0
    posted = load_posted()
    if not posted:                          # first run: everything already saved counts as posted
        save_posted([d["date"] for d in days if d.get("pm")])
        posted = load_posted()
    today = dt.datetime.now(IST).date()
    age = (today - dt.date.fromisoformat(s["date"])).days
    if s["date"] in posted or s["session"] != "pm" or age > FRESH_DAYS:
        print(f"bullion: nothing to post (latest {s['date']} {s['session']}, {age} days old)")
        return 0
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat = os.environ.get("TELEGRAM_MARKET_CHAT_ID", "").strip()
    if not token or not chat:
        print(f"{s['date']}: TELEGRAM_BOT_TOKEN / TELEGRAM_MARKET_CHAT_ID not set, skipping")
        return 0
    send(token, chat, render(s))
    save_posted(posted + [s["date"]])
    print(f"{s['date']}: posted")
    return 0


if __name__ == "__main__":
    sys.exit(main())
