"""Government job and exam alerts: new notices from official recruiter sites.

    python -m jobs.build             # fetch every source, update history/jobs/state.json, write public/jobs/
    python -m jobs.build --publish   # no fetching: write public/jobs/ from the saved state (daily Pages build)

Sources (official only; each is optional, a failing source is reported and its old items are kept):
  ssc   Staff Selection Commission: the JSON API behind ssc.gov.in's own notice pages
  ibps  IBPS: open online registrations on the www.ibps.in home page
  isro  ISRO: the "Recruitment Notice" table on www.isro.gov.in/Careers.html

State (committed to the repo, so every run knows what it has already seen):
  history/jobs/state.json   {"items": [...], "sources": {name: first successful run}, "old_ids": [pruned ids]}
  An item seen on a source's first successful run is stored with announce=false, so the channel is not flooded.

Writes
  public/jobs/items.json    newest first, last 180 days (at most 600): what the Sumivo /jobs/ pages render
  public/jobs/meta.json     run summary and per-source health
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import html
import json
import re
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STATE = ROOT / "history" / "jobs" / "state.json"
OUT = ROOT / "public" / "jobs"
UA = "Mozilla/5.0 (compatible; sumivo-data/1.0; +https://github.com/sumivo/sumivo-data)"
KEEP_DAYS = 365        # state
PUBLISH_DAYS = 180     # public list
PUBLISH_MAX = 600

ORGS = {
    "ssc": "Staff Selection Commission (SSC)",
    "ibps": "Institute of Banking Personnel Selection (IBPS)",
    "isro": "Indian Space Research Organisation (ISRO)",
}
SSC_API = "https://ssc.gov.in/api/general-website/portal/records"
SSC_TYPES = {"notice-boards": "notice", "results": "result", "admit-card": "admit-card", "answer-key": "answer-key"}
KINDS = {"job": "Recruitment", "admit-card": "Admit card", "result": "Result", "answer-key": "Answer key", "notice": "Notice"}


def fetch(url: str, tries: int = 3, timeout: int = 40) -> str:
    err = None
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "en-IN,en;q=0.8"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read().decode("utf-8", "replace")
        except Exception as e:  # noqa: BLE001 - network errors of every kind are retried, then reported
            err = e
            time.sleep(3 * (i + 1))
    raise RuntimeError(f"{url}: {err}")


def clean(s: str) -> str:
    s = html.unescape(re.sub(r"<[^>]+>", " ", s or ""))
    return re.sub(r"\s+", " ", s).strip(" -–:|")


def kind_of(title: str) -> str:
    t = title.lower()
    if re.search(r"answer key|answer-key|answer keys", t):
        return "answer-key"
    if re.search(r"admit card|call letter|admission certificate|e-admit|hall ticket", t):
        return "admit-card"
    if re.search(r"\bresults?\b|selection panel|selected candidates|shortlisted|merit list|marks", t):
        return "result"
    if re.search(r"schedule|interview|corrigendum|addendum|extension of|postpone|reschedul|skill test|document verification", t):
        return "notice"
    if re.search(r"recruitment|advt|advertisement|vacanc|notification|registration|apply|engagement of|walk-in", t):
        return "job"
    return "notice"


def item_id(source: str, title: str, url: str) -> str:
    return hashlib.sha1(f"{source}|{title.lower()}|{url}".encode()).hexdigest()[:12]


def make(source: str, title: str, url: str, kind: str | None = None, date: str | None = None) -> dict:
    title = clean(title)
    return {"id": item_id(source, title, url), "source": source, "org": ORGS[source], "title": title, "url": url,
            "kind": kind or kind_of(title), "date": date}


# ---------------------------------------------------------------- sources

def parse_ssc(data: dict, kind: str) -> list[dict]:
    out = []
    for r in data.get("data") or []:
        title = r.get("headline") or ""
        atts = r.get("attachments") or []
        url = ("https://ssc.gov.in/api/attachment/" + urllib.parse.quote(atts[0]["path"].replace("\\", "/"))
               if atts and atts[0].get("path") else "https://ssc.gov.in/")
        k = kind if kind != "notice" else kind_of(title)
        out.append(make("ssc", title, url, k, (r.get("createdAt") or "")[:10] or None))
    return out


def ssc() -> list[dict]:
    out = []
    for ct, kind in SSC_TYPES.items():
        q = urllib.parse.urlencode({"page": 1, "limit": 25, "contentType": ct, "key": "createdAt", "order": "DESC",
                                    "isPaginationRequired": "false", "isAttachment": "true", "language": "english",
                                    "attributes": "id,headline,contentType,createdAt"})
        data = json.loads(fetch(f"{SSC_API}?{q}"))
        if str(data.get("statusCode")) != "200":
            raise RuntimeError(f"SSC {ct}: {data.get('statusMessage')}")
        out += parse_ssc(data, kind)
    return dedupe_ssc(out)


def dedupe_ssc(items: list[dict]) -> list[dict]:
    """SSC files many notices twice (notice board + answer keys, results, ...): keep the more specific copy."""
    best: dict[tuple, dict] = {}
    for it in items:
        key = (it["title"].lower(), it["date"])
        if key not in best or (best[key]["kind"] == "notice" and it["kind"] != "notice"):
            best[key] = it
    keep = {id(v) for v in best.values()}
    return [it for it in items if id(it) in keep]


def parse_ibps(page: str) -> list[dict]:
    out = []
    i = page.find('id="appl_list"')
    if i < 0:
        return out
    block = page[i:]
    for m in re.finditer(r'<a href="([^"]+)"[^>]*>(.*?)</a>', block, re.S):
        url, inner = m.group(1), m.group(2)
        org = clean("".join(re.findall(r'<h4[^>]*>(.*?)</h4>', inner, re.S)))
        ps = [clean(p) for p in re.findall(r'<p[^>]*>(.*?)</p>', inner, re.S)]
        if not ps or "registration" not in " ".join(ps).lower():
            if out:
                break      # past the carousel
            continue
        post = ps[0]
        date = None
        for p in ps:
            d = re.search(r"(\d{1,2})-([A-Za-z]{3})-(\d{4})", p)
            if d:
                date = dt.datetime.strptime(d.group(0), "%d-%b-%Y").date().isoformat()
        title = f"{org}: {post}" if org and org.lower() not in post.lower() else post
        out.append(make("ibps", title, url, "job", date))
    return out


def ibps() -> list[dict]:
    items = parse_ibps(fetch("https://www.ibps.in/"))
    if not items:
        raise RuntimeError("IBPS: no open registrations found (page layout changed?)")
    return items


DATED = re.compile(r"dated?\s*[:\-]?\s*(\d{1,2})[./-](\d{1,2})[./-](\d{4})", re.I)


def parse_isro(page: str) -> list[dict]:
    out = []
    i = page.find("Recruitment Notice")
    if i < 0:
        return out
    j = page.find("</table>", i)
    for m in re.finditer(r'<a href="([^"]+)"\s+title="([^"]*)"', page[i:j], re.S):
        url, title = m.group(1), m.group(2)
        url = urllib.parse.urljoin("https://www.isro.gov.in/", url)
        d = DATED.search(title)
        date = None
        if d:
            try:
                date = dt.date(int(d.group(3)), int(d.group(2)), int(d.group(1))).isoformat()
            except ValueError:
                pass
        out.append(make("isro", title, url, None, date))
    return out


def isro() -> list[dict]:
    items = parse_isro(fetch("https://www.isro.gov.in/Careers.html"))
    if not items:
        raise RuntimeError("ISRO: no recruitment notices found (page layout changed?)")
    return items


SOURCES = {"ssc": ssc, "ibps": ibps, "isro": isro}


# ---------------------------------------------------------------- state

def load_state(path: Path = STATE) -> dict:
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return {"items": [], "sources": {}}


def save_state(state: dict, path: Path = STATE) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, indent=1, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")


def merge(state: dict, found: dict[str, list[dict]], now: str) -> list[dict]:
    """Add newly seen items to state. Returns the new items (in source order)."""
    known = {it["id"] for it in state["items"]} | set(state.get("old_ids", []))
    new = []
    for src, items in found.items():
        first_run = src not in state["sources"]
        seen = set()
        for it in items:
            if it["id"] in known or it["id"] in seen:
                continue
            seen.add(it["id"])
            new.append({**it, "first_seen": now, "announce": not first_run, "posted": False})
        state["sources"].setdefault(src, now)
    state["items"] = new + state["items"]
    cutoff = (dt.datetime.fromisoformat(now) - dt.timedelta(days=KEEP_DAYS)).isoformat(timespec="minutes")
    keep = [it for it in state["items"] if it["first_seen"] >= cutoff]
    gone = [it["id"] for it in state["items"] if it["first_seen"] < cutoff]
    # Pruned ids are remembered, or a source that keeps an archive would bring them back as "new".
    state["old_ids"] = (state.get("old_ids", []) + gone)[-20000:]
    state["items"] = keep
    return new


def publish(state: dict, health: dict | None, now: str, out: Path = OUT) -> dict:
    # Items that appeared after we started watching: the day we saw them. Items already there on a source's first
    # run (SSC returns its whole archive): the notice's own date when the source gives one.
    cutoff = (dt.datetime.fromisoformat(now) - dt.timedelta(days=PUBLISH_DAYS)).date().isoformat()

    def day(it: dict) -> str:
        seen = it["first_seen"][:10]
        return seen if it.get("announce") else min(it.get("date") or seen, seen)
    rows = sorted((it for it in state["items"] if day(it) >= cutoff),
                  key=lambda it: (day(it), it["first_seen"]), reverse=True)[:PUBLISH_MAX]
    keys = ("id", "source", "org", "title", "url", "kind", "date", "first_seen")
    rows = [{**{k: it.get(k) for k in keys}, "day": day(it)} for it in rows]
    meta = {
        "updated": state.get("updated", now),
        "items": len(rows),
        "kinds": {k: sum(1 for r in rows if r["kind"] == k) for k in KINDS},
        "kind_names": KINDS,
        "orgs": ORGS,
        "health": health if health is not None else state.get("health", {}),
    }
    out.mkdir(parents=True, exist_ok=True)
    (out / "items.json").write_text(json.dumps({"updated": meta["updated"], "items": rows}, ensure_ascii=False,
                                               separators=(",", ":")), encoding="utf-8", newline="\n")
    (out / "meta.json").write_text(json.dumps(meta, indent=1, ensure_ascii=False), encoding="utf-8", newline="\n")
    return meta


def run() -> int:
    now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="minutes")
    state = load_state()
    found, health = {}, {}
    for name, fn in SOURCES.items():
        try:
            items = fn()
            found[name] = items
            health[name] = {"ok": True, "items": len(items), "checked": now}
            print(f"{name}: {len(items)} notices")
        except Exception as e:  # noqa: BLE001 - one broken source must not stop the others
            prev = state.get("health", {}).get(name, {})
            health[name] = {"ok": False, "error": str(e)[:300], "checked": now,
                            "last_ok": prev.get("checked") if prev.get("ok") else prev.get("last_ok")}
            print(f"::warning::{name} failed: {e}")
    old_ok = {k: v.get("ok") for k, v in state.get("health", {}).items()}
    new = merge(state, found, now)
    state["health"] = health
    # Saved (and so committed) only when something changed: new items, or a source started or stopped working.
    if new or not STATE.exists() or old_ok != {k: v["ok"] for k, v in health.items()}:
        if new:
            state["updated"] = now
        save_state(state)
    meta = publish(state, health, now)
    print(f"new: {len(new)} ({sum(1 for n in new if n['announce'])} to announce); published {meta['items']}")
    return 0 if found else 1


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--publish", action="store_true", help="write public/jobs/ from the saved state only")
    a = ap.parse_args(argv)
    if a.publish:
        now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="minutes")
        meta = publish(load_state(), None, now)
        print(f"published {meta['items']} items")
        return 0
    return run()


if __name__ == "__main__":
    sys.exit(main())
