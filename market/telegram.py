"""Post the day's market digest to the Sumivo Markets Telegram channel. Data only: no views, tips or calls.

    python -m market.telegram            # env TELEGRAM_BOT_TOKEN and TELEGRAM_MARKET_CHAT_ID
    python -m market.telegram --dry-run  # print the message
    python -m market.telegram --check    # confirm the bot can post in the channel; posts nothing
    python -m market.telegram --welcome  # post and pin the channel's welcome message (by hand, once)
    python -m market.telegram --profile  # set the channel's name, description and photo (by hand)

Posts the newest saved day if it is not posted yet and is at most FRESH_DAYS old, then marks it posted. Without a
token or channel it does nothing and exits 0.
"""
from __future__ import annotations

import argparse
import datetime as dt
import html
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

from jobs.telegram import api, check, send
from market.build import DAYS, IST, complete, save_day

FRESH_DAYS = 2
WAIT_UNTIL = (21, 30)   # IST: after this, post even without the 52-week line or USD/INR
SITE = "https://sumivo.dpdns.org/markets/"
TAG = "?utm_source=telegram&utm_medium=channel"
NOTE = "Data from NSE's end-of-day files. Information only, not investment advice."


def fmt(x: float, d: int = 2) -> str:
    """Indian digit grouping: 1,23,456.78."""
    s = f"{abs(x):.{d}f}"
    whole, _, frac = s.partition(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        whole = ",".join(groups + [tail])
    return ("-" if x < 0 else "") + whole + ("." + frac if frac else "")


def pct(p: float | None) -> str:
    if p is None:
        return "n/a"
    return f"{'▲' if p > 0 else '▼' if p < 0 else '•'} {abs(p):.2f}%"


def signed(p: float) -> str:
    return f"{'+' if p > 0 else '−' if p < 0 else ''}{abs(p):.2f}%"


def render(d: dict) -> str:
    day = dt.date.fromisoformat(d["date"])
    e = html.escape
    out = [f"📊 <b>Market close · {day:%a} {day.day} {day:%b %Y}</b>", ""]
    for i in d["headline"]:
        out.append(f"{e(i['name'])}: <b>{fmt(i['close'])}</b> {pct(i['pct'])}")
    sec = d.get("sectors") or []
    if sec:
        up = [s for s in sec if s["pct"] > 0][:3]
        down = [s for s in reversed(sec) if s["pct"] < 0][:3]
        out += ["", "<b>Sectors</b>"]
        if up:
            out.append("🟢 " + " · ".join(f"{e(s['name'])} {signed(s['pct'])}" for s in up))
        if down:
            out.append("🔴 " + " · ".join(f"{e(s['name'])} {signed(s['pct'])}" for s in down))
    b = d["breadth"]
    out += ["", f"<b>Breadth</b> (NSE stocks): {fmt(b['advances'], 0)} up · {fmt(b['declines'], 0)} down"
                f" · {fmt(b['unchanged'], 0)} unchanged"]
    x = d.get("extremes")
    if x:
        out.append(f"52-week highs: {fmt(x['highs'], 0)} · lows: {fmt(x['lows'], 0)}")
    m = d["nifty50"]
    if m["gainers"] or m["losers"]:
        out += ["", "<b>Nifty 50 biggest moves</b>"]
        if m["gainers"]:
            out.append("▲ " + " · ".join(f"{e(r['symbol'])} {signed(r['pct'])}" for r in m["gainers"][:3]))
        if m["losers"]:
            out.append("▼ " + " · ".join(f"{e(r['symbol'])} {signed(r['pct'])}" for r in m["losers"][:3]))
    fx = d.get("usdinr")
    if fx:
        out += ["", f"USD/INR: {fx['rate']:.2f} (ECB reference, {dt.date.fromisoformat(fx['date']):%d %b})"]
    out += ["", f"👉 <a href=\"{e(SITE + TAG, quote=True)}\">All indices, sectors and movers</a>", f"<i>{NOTE}</i>"]
    return "\n".join(out)


WELCOME = (
    "👋 <b>Welcome to Sumivo Markets</b>\n\n"
    "Daily numbers on stocks, gold and farm prices in India:\n\n"
    "📊 <b>NSE close</b> (trading days, about 7 pm IST): Nifty 50, Bank, Next 50, Midcap, Smallcap, India VIX, "
    "sectors, breadth, 52-week highs and lows, biggest Nifty 50 moves\n"
    "🪙 <b>Gold and silver</b> (business days, about 5:40 pm IST): IBJA closing rates for 24K, 22K and 18K gold "
    "and silver, with the day's change\n"
    "🌾 <b>Mandi prices</b> (daily, about 9 pm IST): typical wholesale prices of 20 staples and the week's "
    "biggest moves\n\n"
    "Facts and numbers only: no tips, no buy or sell calls. Not investment advice.\n\n"
    f"Charts and full tables: <a href=\"{SITE}\">sumivo.dpdns.org/markets</a>"
)
TITLE = "Sumivo Markets: Stocks, Gold & Mandi"
DESCRIPTION = ("Daily data, no tips: NSE close (7 pm IST), IBJA gold & silver rates (5:40 pm), mandi prices (9 pm). "
               "Charts: sumivo.dpdns.org/markets · Information only, not investment advice.")
PHOTO = Path(__file__).resolve().parent.parent / "brand" / "sumivo-markets-telegram-640.png"


def set_photo(token: str, chat: str, path: Path) -> None:
    """setChatPhoto needs a multipart upload."""
    boundary = "sumivo" + os.urandom(8).hex()
    body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"chat_id\"\r\n\r\n{chat}\r\n"
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"photo\"; filename=\"{path.name}\"\r\n"
            f"Content-Type: image/png\r\n\r\n").encode() + path.read_bytes() + f"\r\n--{boundary}--\r\n".encode()
    req = urllib.request.Request(f"https://api.telegram.org/bot{token}/setChatPhoto", data=body,
                                 headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            res = json.load(r)
    except urllib.error.HTTPError as e:
        res = json.load(e)
    if not res.get("ok"):
        raise RuntimeError(f"Telegram setChatPhoto: {res.get('description')}")


def profile(token: str, chat: str) -> int:
    """Set the channel's name, description and photo (one-off, by hand). Needs the bot's 'Change channel info'."""
    try:
        ch = api(token, "getChat", chat_id=chat)
        if ch.get("title") != TITLE:
            api(token, "setChatTitle", chat_id=chat, title=TITLE)
        if ch.get("description") != DESCRIPTION:
            api(token, "setChatDescription", chat_id=chat, description=DESCRIPTION)
        set_photo(token, chat, PHOTO)
    except Exception as e:  # noqa: BLE001
        print(f"::error::{e} (the bot needs the admin right 'Change channel info')")
        return 1
    print(f"title, description and photo set: {TITLE}")
    return 0


def latest() -> dict | None:
    files = sorted(DAYS.glob("*.json"))
    return json.loads(files[-1].read_text(encoding="utf-8")) if files else None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--welcome", action="store_true")
    ap.add_argument("--profile", action="store_true", help="set the channel's name, description and photo")
    a = ap.parse_args(argv)
    token, chat = os.environ.get("TELEGRAM_BOT_TOKEN", ""), os.environ.get("TELEGRAM_MARKET_CHAT_ID", "")
    if a.check or a.welcome or a.profile:
        if not token or not chat:
            print("::error::TELEGRAM_BOT_TOKEN / TELEGRAM_MARKET_CHAT_ID not set")
            return 1
        if a.check:
            return check(token, chat)
        if a.profile:
            return profile(token, chat)
        try:
            msg = api(token, "sendMessage", chat_id=chat, text=WELCOME, parse_mode="HTML",
                      disable_web_page_preview="true")
            print(f"posted welcome, message {msg['message_id']}")
            api(token, "pinChatMessage", chat_id=chat, message_id=msg["message_id"], disable_notification="true")
            print("pinned")
        except Exception as e:  # noqa: BLE001
            print(f"::error::{e}")
            return 1
        return 0
    d = latest()
    if d is None:
        print("no saved days")
        return 0
    if a.dry_run:
        print(render(d))
        return 0
    if d.get("posted"):
        print(f"{d['date']}: already posted")
        return 0
    if (dt.datetime.now(IST).date() - dt.date.fromisoformat(d["date"])).days > FRESH_DAYS:
        print(f"{d['date']}: too old to post")
        return 0
    now = dt.datetime.now(IST)
    if not complete(d) and now.date().isoformat() == d["date"] and (now.hour, now.minute) < WAIT_UNTIL:
        print(f"{d['date']}: 52-week file or USD/INR not out yet, posting on a later run")
        return 0
    if not token or not chat:
        print(f"{d['date']}: TELEGRAM_BOT_TOKEN / TELEGRAM_MARKET_CHAT_ID not set, skipping")
        return 0
    try:
        send(token, chat, render(d))
    except Exception as e:  # noqa: BLE001
        print(f"::warning::Telegram post failed: {e}")
        return 0
    d["posted"] = True
    save_day(d)
    print(f"{d['date']}: posted")
    return 0


if __name__ == "__main__":
    sys.exit(main())
