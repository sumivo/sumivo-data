"""Daily mutual fund data build.

    python -m mf.build                 # full run: download, compute, write public/ and history/
    python -m mf.build --months 6      # backfill only the last 6 month-ends (quick local test)

Writes
  history/mf/YYYY-MM.csv        month-end NAV of every open-ended scheme (committed; the open dataset)
  public/mf/site.json           everything the Sumivo site needs to render its pages
  public/mf/live/<slug>.json    small per-fund file the pages fetch to show the newest NAV
  public/mf/meta.json           run summary
  public/datasets/*.csv         open datasets: latest NAVs, returns, monthly NAV history
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import io
import json
import shutil
import sys
from pathlib import Path

from . import amfi

ROOT = Path(__file__).resolve().parent.parent
HIST = ROOT / "history" / "mf"
PUB = ROOT / "public"
STALE_DAYS = 10            # a NAV older than this (vs the newest date in the file) is a dead scheme
PERIODS = {"1m": 30, "3m": 91, "6m": 182, "1y": 365, "3y": 365 * 3, "5y": 365 * 5}
ANNUALISED = {"3y", "5y"}  # SEBI convention: >1 year shown as CAGR; 1 year and less as absolute return


def month_ends(today: dt.date, n: int) -> list[dt.date]:
    out, d = [], today.replace(day=1) - dt.timedelta(days=1)
    for _ in range(n):
        out.append(d)
        d = d.replace(day=1) - dt.timedelta(days=1)
    return out[::-1]


def latest_on_or_before(points: list[tuple[dt.date, float]], target: dt.date) -> tuple[dt.date, float] | None:
    best = None
    for d, v in points:
        if d <= target and (best is None or d > best[0]):
            best = (d, v)
    return best


def update_history(today: dt.date, months: int) -> dict[str, dict[str, float]]:
    """Month-end snapshots, downloaded once each and kept in git. Returns {YYYY-MM: {code: nav}}."""
    HIST.mkdir(parents=True, exist_ok=True)
    snaps: dict[str, dict[str, float]] = {}
    for me in month_ends(today, months):
        key = me.strftime("%Y-%m")
        f = HIST / f"{key}.csv"
        if not f.exists():
            data = amfi.history_window(me, days=6)
            buf = io.StringIO()
            w = csv.writer(buf, lineterminator="\n")
            w.writerow(["scheme_code", "date", "nav"])
            for code in sorted(data, key=int):
                p = latest_on_or_before(data[code], me)
                if p:
                    w.writerow([code, p[0].isoformat(), f"{p[1]:.4f}"])
            f.write_text(buf.getvalue(), encoding="utf-8")
            print(f"history {key}: {len(data)} schemes")
        snaps[key] = {r["scheme_code"]: float(r["nav"]) for r in csv.DictReader(f.open(encoding="utf-8"))}
    return snaps


def point_navs(nav_date: dt.date) -> dict[str, dict[str, tuple[dt.date, float]]]:
    """NAV of every scheme on (or just before) each return-period start date."""
    out = {}
    for key, days in PERIODS.items():
        target = nav_date - dt.timedelta(days=days)
        data = amfi.history_window(target, days=7)
        out[key] = {c: p for c, pts in data.items() if (p := latest_on_or_before(pts, target))}
    return out


def ret(now: float, then: tuple[dt.date, float] | None, nav_date: dt.date, key: str) -> float | None:
    if not then or then[1] <= 0:
        return None
    years = (nav_date - then[0]).days / 365.25
    if key in ANNUALISED:
        if years < 0.9 * PERIODS[key] / 365:
            return None
        return round(((now / then[1]) ** (1 / years) - 1) * 100, 2)
    return round((now / then[1] - 1) * 100, 2)


def build(months: int = 61) -> dict:
    today = dt.date.today()
    rows = amfi.parse_latest(amfi.fetch(amfi.LATEST_URL))
    if len(rows) < 5000:
        raise SystemExit(f"AMFI file looks truncated ({len(rows)} rows); refusing to publish")
    # Most schemes publish on business days; a few (overnight/liquid) also on weekends. Use the most
    # common date among recent rows as "the" NAV date, and the newest date to decide what is stale.
    newest = max(r.date for r in rows)
    recent = [r.date for r in rows if (newest - r.date).days <= STALE_DAYS]
    nav_date = max(set(recent), key=recent.count)
    live = [r for r in rows if (newest - r.date).days <= STALE_DAYS and r.raw_cat.startswith("Open Ended")]
    growth = [r for r in live if r.is_growth and r.plan in ("Direct", "Regular")]
    print(f"{len(rows)} rows, {len(live)} live open-ended, {len(growth)} growth share classes, NAV date {nav_date}")

    snaps = update_history(today, months)
    points = point_navs(nav_date)

    # Group share classes into funds: same AMC + same scheme name.
    funds: dict[tuple[str, str], dict] = {}
    for r in sorted(growth, key=lambda r: int(r.code)):
        name = amfi.tidy_name(r.name)
        key = (r.amc, name.lower())
        f = funds.setdefault(key, {"name": name, "amc": amfi.tidy_amc(r.amc), "group": r.group,
                                   "category": r.category, "classes": []})
        f["classes"].append({
            "code": r.code, "plan": r.plan, "isin": r.isin, "nav": r.nav, "date": r.date.isoformat(),
            "ret": {k: ret(r.nav, points[k].get(r.code), r.date, k) for k in PERIODS},
        })

    months_sorted = sorted(snaps)
    used_slugs: set[str] = set()
    out_funds = []
    for f in sorted(funds.values(), key=lambda f: (f["amc"], f["name"])):
        slug = amfi.slugify(f["name"])
        if slug in used_slugs:
            slug = f"{slug}-{f['classes'][0]['code']}"
        used_slugs.add(slug)
        f["slug"] = slug
        f["amc_slug"] = amfi.slugify(f["amc"].replace(" Mutual Fund", ""))
        f["cat_slug"] = amfi.slugify(f["category"])
        # Headline share class: Direct if there is one (lower cost), else Regular; lowest scheme code first.
        f["classes"].sort(key=lambda c: (c["plan"] != "Direct", int(c["code"])))
        main = f["classes"][0]
        f["series"] = [[m, snaps[m][main["code"]]] for m in months_sorted if main["code"] in snaps[m]]
        out_funds.append(f)

    # Category ranks on the headline class (Direct growth where available).
    by_cat: dict[str, list[dict]] = {}
    for f in out_funds:
        by_cat.setdefault(f["cat_slug"], []).append(f)
    for fs in by_cat.values():
        for k in ("1y", "3y", "5y"):
            ranked = sorted((f for f in fs if f["classes"][0]["ret"][k] is not None),
                            key=lambda f: -f["classes"][0]["ret"][k])
            for i, f in enumerate(ranked, 1):
                f.setdefault("rank", {})[k] = [i, len(ranked)]

    site = {"updated": dt.datetime.now(dt.timezone.utc).isoformat(timespec="minutes"), "nav_date": nav_date.isoformat(),
            "source": "AMFI (amfiindia.com)", "periods": list(PERIODS), "funds": out_funds}
    write_outputs(site, live, snaps)
    meta = {"updated": site["updated"], "nav_date": site["nav_date"], "funds": len(out_funds),
            "share_classes": len(growth), "schemes": len(live), "categories": len(by_cat),
            "amcs": len({f["amc"] for f in out_funds}), "months_of_history": len(months_sorted)}
    (PUB / "mf" / "meta.json").write_text(json.dumps(meta, indent=1))
    print(json.dumps(meta))
    return meta


def write_outputs(site: dict, live: list, snaps: dict) -> None:
    if (PUB / "mf").exists():
        shutil.rmtree(PUB / "mf")
    (PUB / "mf" / "live").mkdir(parents=True)
    (PUB / "datasets").mkdir(parents=True, exist_ok=True)
    (PUB / "mf" / "site.json").write_text(json.dumps(site, separators=(",", ":")))
    for f in site["funds"]:
        small = {"nav_date": site["nav_date"], "classes": [{k: c[k] for k in ("code", "nav", "date", "ret")} for c in f["classes"]]}
        (PUB / "mf" / "live" / f"{f['slug']}.json").write_text(json.dumps(small, separators=(",", ":")))

    def csv_file(name: str, header: list[str], body) -> None:
        with (PUB / "datasets" / name).open("w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(header)
            w.writerows(body)

    csv_file("india-mutual-fund-nav-latest.csv",
             ["scheme_code", "scheme_name", "amc", "plan", "option", "isin", "group", "category", "nav", "nav_date"],
             ([r.code, r.name, r.amc, r.plan, r.option, r.isin, r.group, r.category, r.nav, r.date.isoformat()]
              for r in sorted(live, key=lambda r: int(r.code))))
    csv_file("india-mutual-fund-returns.csv",
             ["scheme_code", "fund", "amc", "plan", "category", "nav", "nav_date"] + [f"return_{k}_pct" for k in site["periods"]],
             ([c["code"], f["name"], f["amc"], c["plan"], f["category"], c["nav"], c["date"]] + [c["ret"][k] for k in site["periods"]]
              for f in site["funds"] for c in f["classes"]))
    csv_file("india-mutual-fund-monthly-nav.csv", ["month", "scheme_code", "nav"],
             ([m, code, nav] for m in sorted(snaps) for code, nav in sorted(snaps[m].items(), key=lambda kv: int(kv[0]))))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--months", type=int, default=61, help="month-end snapshots to keep (61 = five years + 1)")
    args = ap.parse_args(argv)
    build(args.months)
    return 0


if __name__ == "__main__":
    sys.exit(main())
