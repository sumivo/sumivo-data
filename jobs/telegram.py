"""Post new job and exam notices to the Sumivo Telegram channel.

    python -m jobs.telegram            # needs env TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID (e.g. @sumivo_jobs)
    python -m jobs.telegram --dry-run  # print the messages instead of sending them

Reads history/jobs/state.json, sends items with announce=true and posted=false (oldest first, at most MAX_ITEMS a
run; the rest wait for the next run), and marks them posted. Without a token it does nothing and exits 0.
"""
from __future__ import annotations

import argparse
import datetime as dt
import html
import json
import os
import sys
import urllib.parse
import urllib.request

from jobs.build import KINDS, load_state, save_state

MAX_ITEMS = 15
FRESH_DAYS = 3
PER_MESSAGE = 5
SITE = "https://sumivo.dpdns.org/jobs/"
ICON = {"job": "🆕", "admit-card": "🎫", "result": "📋", "answer-key": "🔑", "notice": "📢"}
SHORT = {"ssc": "SSC", "ibps": "IBPS", "isro": "ISRO"}


def pending(state: dict, now: dt.datetime | None = None) -> list[dict]:
    """Unposted new items from the last FRESH_DAYS (older ones are stale news and are never posted)."""
    now = now or dt.datetime.now(dt.timezone.utc)
    cutoff = (now - dt.timedelta(days=FRESH_DAYS)).isoformat(timespec="minutes")
    items = [it for it in state["items"]
             if it.get("announce") and not it.get("posted") and it["first_seen"] >= cutoff]
    return sorted(items, key=lambda it: it["first_seen"])[:MAX_ITEMS]


def render(items: list[dict]) -> list[str]:
    msgs = []
    for i in range(0, len(items), PER_MESSAGE):
        lines = []
        for it in items[i:i + PER_MESSAGE]:
            head = f"{ICON.get(it['kind'], '📢')} <b>{SHORT.get(it['source'], it['source'].upper())}</b> · {KINDS[it['kind']]}"
            lines.append(f"{head}\n{html.escape(it['title'])}\n<a href=\"{html.escape(it['url'], quote=True)}\">Official notice</a>")
        lines.append(f"More: <a href=\"{SITE}\">sumivo.dpdns.org/jobs</a>")
        msgs.append("\n\n".join(lines))
    return msgs


def send(token: str, chat: str, text: str) -> None:
    body = urllib.parse.urlencode({"chat_id": chat, "text": text, "parse_mode": "HTML",
                                   "disable_web_page_preview": "true"}).encode()
    req = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendMessage", data=body)
    with urllib.request.urlopen(req, timeout=30) as r:
        res = json.load(r)
    if not res.get("ok"):
        raise RuntimeError(f"Telegram: {res.get('description')}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    state = load_state()
    items = pending(state)
    if not items:
        print("nothing to post")
        return 0
    token, chat = os.environ.get("TELEGRAM_BOT_TOKEN", ""), os.environ.get("TELEGRAM_CHAT_ID", "")
    if a.dry_run:
        for m in render(items):
            print(m, "\n-----")
        return 0
    if not token or not chat:
        print(f"{len(items)} items waiting; TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID not set, skipping")
        return 0
    posted = 0
    for i, msg in enumerate(render(items)):
        try:
            send(token, chat, msg)
        except Exception as e:  # noqa: BLE001 - leave the rest for the next run
            print(f"::warning::Telegram post failed: {e}")
            break
        for it in items[i * PER_MESSAGE:(i + 1) * PER_MESSAGE]:
            it["posted"] = True
            posted += 1
    save_state(state)
    print(f"posted {posted} of {len(items)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
