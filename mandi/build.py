"""Mandi prices: day files in history/mandi/days/ -> published JSON in public/mandi/.

    python -m mandi.build --publish

Day files are written on a PC in India by mandi/fetch.py (data.gov.in refuses GitHub's servers). Prices are rupees per
quintal (100 kg), as AGMARKNET reports them: min, max and modal (the most common price of the day's trades).

Published:
  meta.json                     latest date, every commodity (typical price, markets, 7- and 30-day change) and state
                                ("typical" = median modal price; "low"/"high" = 10th/90th percentile of modal prices)
  commodity/<slug>.json         latest price in every market (last 7 days), state summaries, daily national trend
  state/<slug>.json             latest typical price of each commodity in the state, with its markets
  latest.csv                    every market's latest row
  site.json                     all of the above in one file, for the Sumivo site build
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import gzip
import json
import re
import shutil
import statistics
from collections import defaultdict
from pathlib import Path

from ifsc.build import STATES, slug

ROOT = Path(__file__).resolve().parent.parent
DAYS = ROOT / "history" / "mandi" / "days"
OUT = ROOT / "public" / "mandi"
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
SOURCE = "AGMARKNET, via data.gov.in (Open Government Data Platform India)"
UNIT = "Rs per quintal (100 kg)"
WINDOW = 7              # days: a market's latest price counts as current for this long
TREND_DAYS = 400        # days of the national trend kept per commodity
STATE_TREND_DAYS = 90   # days of per-state trend kept per commodity
CHANGE_SLACK = 3       # days: a market's earlier price may be this much older than exactly 7 or 30 days
CHANGE_MIN = 3         # markets needed on both dates to show a change
THIN_DAY = 0.4         # trend days with fewer markets than this share of the usual count are left out
MIN_DAY_ROWS = 500      # a day with fewer rows is not taken as the latest (the current resource fills slowly)

# AGMARKNET state names that differ from ISO names.
STATE_ALIAS = {"chattisgarh": "Chhattisgarh", "pondicherry": "Puducherry", "nct of delhi": "Delhi",
               "jammu & kashmir": "Jammu and Kashmir", "andaman & nicobar": "Andaman and Nicobar Islands",
               "dadra & nagar haveli": "Dadra and Nagar Haveli and Daman and Diu", "uttrakhand": "Uttarakhand",
               "orissa": "Odisha", "telengana": "Telangana", "keralam": "Kerala",
               "andaman and nicobar": "Andaman and Nicobar Islands"}
STATE_NAMES = {v.lower(): v for v in STATES.values()} | STATE_ALIAS

FIELDS = {"date": ("arrival_date",), "state": ("state",), "district": ("district",), "market": ("market",),
          "commodity": ("commodity",), "variety": ("variety",), "grade": ("grade",),
          "min": ("min_price", "min_x0020_price"), "max": ("max_price", "max_x0020_price"),
          "modal": ("modal_price", "modal_x0020_price")}


def clean(s) -> str:
    s = re.sub(r"\s+", " ", str(s or "")).strip()
    s = re.sub(r"\s*\(\s*", "(", s)
    s = re.sub(r"\s*\)", ")", s)
    return re.sub(r"\)(?=\w)", ") ", s)


def state_name(s: str) -> str:
    s = clean(s)
    return STATE_NAMES.get(s.lower(), s)


def num(v) -> int | None:
    try:
        n = round(float(str(v).replace(",", "")))
    except (TypeError, ValueError):
        return None
    return n if n > 0 else None


def pick(rec: dict) -> list | None:
    """An API record (either resource, any field case) -> [date, state, district, market, commodity, variety, grade,
    min, max, modal], or None when it has no date, place, commodity or modal price."""
    low = {k.lower(): v for k, v in rec.items()}
    r = {f: next((low[k] for k in keys if k in low), None) for f, keys in FIELDS.items()}
    try:
        date = dt.datetime.strptime(str(r["date"]).strip(), "%d/%m/%Y").date().isoformat()
    except ValueError:
        return None
    modal = num(r["modal"])
    lo, hi = num(r["min"]), num(r["max"])
    if lo and hi and lo > hi:
        lo, hi = hi, lo
    lo, hi = sane(lo, hi, modal)
    row = [date, state_name(r["state"]), clean(r["district"]), clean(r["market"]), clean(r["commodity"]),
           clean(r["variety"]), clean(r["grade"]), lo or modal, hi or modal, modal]
    if not modal or not all(row[1:5]):
        return None
    return row


def sane(lo: int | None, hi: int | None, modal: int | None) -> tuple[int | None, int | None]:
    """Typing slips such as a minimum of Rs 1 next to a modal of Rs 2,000: show the modal instead."""
    if modal and lo and lo < modal / 5:
        lo = modal
    if modal and hi and hi > modal * 5:
        hi = modal
    return lo, hi


def day_path(day: str) -> Path:
    return DAYS / f"{day}.json.gz"


def load_day(day: str) -> list[list]:
    p = day_path(day)
    if not p.exists():
        return []
    rows = json.loads(gzip.decompress(p.read_bytes()))["rows"]
    for r in rows:                           # rules may have changed since the file was saved
        r[0] = state_name(r[0])
        r[6], r[7] = sane(r[6], r[7], r[8])
    return rows


def save_day(day: str, rows: list[list]) -> bool:
    """Rows [state, district, market, commodity, variety, grade, min, max, modal]; one per place, commodity, variety
    and grade (the last one wins). Returns True when the file changed."""
    uniq = {tuple(r[:6]): r for r in rows}
    body = json.dumps({"date": day, "rows": sorted(uniq.values())}, ensure_ascii=False,
                      separators=(",", ":")).encode("utf-8")
    data = gzip.compress(body, compresslevel=9, mtime=0)
    p = day_path(day)
    if p.exists() and p.read_bytes() == data:
        return False
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    return True


def median(xs: list[int]) -> int:
    return round(statistics.median(xs))


def spread(xs: list[int]) -> tuple[int, int]:
    """Range of most markets: 10th to 90th percentile of modal prices (all of them under 5), so a single
    mistyped report cannot stretch it."""
    xs = sorted(xs)
    if len(xs) < 5:
        return xs[0], xs[-1]
    q = statistics.quantiles(xs, n=10, method="inclusive")
    return round(q[0]), round(q[-1])


def build(days: dict[str, list[list]]) -> dict:
    """days: date -> rows. Returns {"meta": ..., "commodity": {slug: ...}, "state": {slug: ...}, "csv": rows}."""
    dates = sorted(days)
    full = [d for d in dates if len(days[d]) >= MIN_DAY_ROWS]
    latest = (full or dates)[-1]
    start = (dt.date.fromisoformat(latest) - dt.timedelta(days=WINDOW - 1)).isoformat()

    # Latest row of every market x commodity x variety x grade within the window.
    current: dict[tuple, tuple[str, list]] = {}
    for d in dates:
        if start <= d <= latest:
            for r in days[d]:
                current[tuple(r[:6])] = (d, r)

    # Daily typical (median modal) price per commodity, nationally and per state.
    daily: dict[str, dict[str, list[int]]] = defaultdict(lambda: defaultdict(list))
    daily_state: dict[tuple, dict[str, list[int]]] = defaultdict(lambda: defaultdict(list))
    names: dict[str, str] = {}
    trend_from = (dt.date.fromisoformat(latest) - dt.timedelta(days=TREND_DAYS)).isoformat()
    state_from = (dt.date.fromisoformat(latest) - dt.timedelta(days=STATE_TREND_DAYS)).isoformat()
    for d in dates:
        if not trend_from < d <= latest:
            continue
        for r in days[d]:
            c = slug(r[3])
            names.setdefault(c, r[3])
            daily[c][d].append(r[8])
            if d > state_from:
                daily_state[(c, slug(r[0]))][d].append(r[8])

    # Each market's modal price by day over the last ~5 weeks, for changes measured on the same markets.
    back_from = (dt.date.fromisoformat(latest) - dt.timedelta(days=30 + CHANGE_SLACK)).isoformat()
    by_key: dict[tuple, dict[str, int]] = defaultdict(dict)
    for d in dates:
        if back_from <= d <= latest:
            for r in days[d]:
                by_key[tuple(r[:6])][d] = r[8]

    def change(items: list[tuple[str, list]], days_back: int) -> float | None:
        """Average change (trimmed mean) of the markets that reported both now and about `days_back` days before (their last
        report from days_back to days_back + CHANGE_SLACK days before the current one). Comparing the same markets
        keeps a day with a different mix of markets from showing as a price move."""
        ratios = []
        for d, r in items:
            hist = by_key.get(tuple(r[:6]), {})
            for extra in range(CHANGE_SLACK + 1):
                k = (dt.date.fromisoformat(d) - dt.timedelta(days=days_back + extra)).isoformat()
                if hist.get(k):
                    ratios.append(r[8] / hist[k])
                    break
        if len(ratios) < CHANGE_MIN:
            return None
        ratios.sort()
        cut = len(ratios) // 10                  # trimmed mean: drop the top and bottom tenth (typing slips)
        kept = ratios[cut:len(ratios) - cut]
        return round((statistics.fmean(kept) - 1) * 100, 1)

    by_com: dict[str, list[tuple[str, list]]] = defaultdict(list)
    for d, r in current.values():
        by_com[slug(r[3])].append((d, r))

    commodities, com_files = [], {}
    state_rows: dict[str, list] = defaultdict(list)
    for c, items in sorted(by_com.items()):
        items.sort(key=lambda x: (x[1][0], x[1][1], x[1][2], x[1][4], x[1][5]))
        modals = [r[8] for _, r in items]
        st: dict[str, list] = defaultdict(list)
        for d, r in items:
            st[r[0]].append((d, r))
        states = []
        for s, its in sorted(st.items()):
            ms = [r[8] for _, r in its]
            lo, hi = spread(ms)
            states.append({"name": s, "slug": slug(s), "typical": median(ms), "low": lo, "high": hi,
                           "markets": len({r[2] for _, r in its}), "date": max(d for d, _ in its)})
            state_rows[s].append({"slug": c, "name": names.get(c, items[0][1][3]), "typical": median(ms),
                                  "low": lo, "high": hi, "markets": len({r[2] for _, r in its}),
                                  "date": max(d for d, _ in its)})
        series = daily.get(c, {})
        trend = [[d, median(v), len(v)] for d, v in sorted(series.items())]
        # Sundays and thin days (holidays) are a few markets, mostly in dearer southern states: the median jumps,
        # so the trend leaves them out (their prices still count as each market's latest).
        trend = [t for t in trend if dt.date.fromisoformat(t[0]).weekday() != 6]
        if len(trend) >= 5:
            usual = statistics.median(t[2] for t in trend)
            trend = [t for t in trend if t[2] >= usual * THIN_DAY]
        name = names.get(c, items[0][1][3])
        lo, hi = spread(modals)
        summary = {"slug": c, "name": name, "typical": median(modals), "low": lo, "high": hi, "markets": len({(r[0], r[2]) for _, r in items}),
                   "states": len(st), "date": max(d for d, _ in items), "change_7d": change(items, 7),
                   "change_30d": change(items, 30)}
        commodities.append(summary)
        com_files[c] = {**summary, "unit": UNIT, "latest": latest, "source": SOURCE, "states_list": states,
                        "rows": [{"date": d, "state": r[0], "district": r[1], "market": r[2], "variety": r[4],
                                  "grade": r[5], "min": r[6], "max": r[7], "modal": r[8]} for d, r in items],
                        "trend": trend,
                        "state_trend": {s["slug"]: [[d, median(v)] for d, v in sorted(
                            daily_state.get((c, s["slug"]), {}).items())] for s in states}}

    state_files, states_meta = {}, []
    for s, rows in sorted(state_rows.items()):
        rows.sort(key=lambda x: (-x["markets"], x["name"]))
        markets = sorted({(r[1], r[2]) for _, r in current.values() if r[0] == s})
        districts: dict[str, list[str]] = defaultdict(list)
        for dist, m in markets:
            districts[dist].append(m)
        state_files[slug(s)] = {"name": s, "slug": slug(s), "latest": latest, "unit": UNIT, "source": SOURCE,
                                "commodities": rows, "districts": [{"name": k, "markets": v}
                                                                   for k, v in sorted(districts.items())]}
        states_meta.append({"name": s, "slug": slug(s), "commodities": len(rows), "markets": len(markets)})

    commodities.sort(key=lambda x: (-x["markets"], x["name"]))
    meta = {"updated": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%MZ"), "latest": latest,
            "first": dates[0], "days": len(dates), "rows_latest": len(days[latest]), "markets": len(
                {(r[0], r[2]) for _, r in current.values()}), "unit": UNIT, "source": SOURCE,
            "commodities": commodities, "states": states_meta}
    csv_rows = [[d, *r] for d, r in sorted(current.values(), key=lambda x: (x[1][3], x[1][0], x[1][2]))]
    return {"meta": meta, "commodity": com_files, "state": state_files, "csv": csv_rows}


def load_all() -> dict[str, list[list]]:
    return {p.name[:10]: load_day(p.name[:10]) for p in sorted(DAYS.glob("*.json.gz"))}


def publish(out: Path = OUT) -> dict:
    days = load_all()
    if not days:
        raise SystemExit("mandi: no day files")
    b = build(days)
    if out.exists():
        shutil.rmtree(out)
    for sub in ("commodity", "state"):
        (out / sub).mkdir(parents=True)
        for k, v in b[sub].items():
            (out / sub / f"{k}.json").write_text(json.dumps(v, ensure_ascii=False, separators=(",", ":")),
                                                 encoding="utf-8")
    (out / "meta.json").write_text(json.dumps(b["meta"], ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    # One file for the Sumivo site build: meta plus every commodity and state file.
    (out / "site.json").write_text(json.dumps({"meta": b["meta"], "commodity": b["commodity"], "state": b["state"]},
                                              ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    with open(out / "latest.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["date", "state", "district", "market", "commodity", "variety", "grade", "min_price", "max_price",
                    "modal_price"])
        w.writerows(b["csv"])
    m = b["meta"]
    print(f"mandi: latest {m['latest']}, {len(m['commodities'])} commodities, {len(m['states'])} states, "
          f"{m['markets']} markets, {m['days']} days")
    return b


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--publish", action="store_true", help="write public/mandi/")
    a = ap.parse_args()
    if a.publish:
        publish()
    else:
        b = build(load_all())
        print(json.dumps({k: v for k, v in b["meta"].items() if k not in ("commodities", "states")}, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
