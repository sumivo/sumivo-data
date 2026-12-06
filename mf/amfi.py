"""AMFI NAV files: download, parse and normalise (standard library only).

Sources (public, published by the Association of Mutual Funds in India):
  latest NAVs:  https://www.amfiindia.com/spages/NAVAll.txt
  NAV history:  https://portal.amfiindia.com/DownloadNAVHistoryReport_Po.aspx?tp=1&frmdt=..&todt=..
"""
from __future__ import annotations

import datetime as dt
import re
import time
import urllib.request
from dataclasses import dataclass, field

LATEST_URL = "https://www.amfiindia.com/spages/NAVAll.txt"
HISTORY_URL = "https://portal.amfiindia.com/DownloadNAVHistoryReport_Po.aspx?tp=1&frmdt={a}&todt={b}"
UA = "Mozilla/5.0 (compatible; sumivo-data/1.0; +https://sumivo.dpdns.org)"


def fetch(url: str, tries: int = 4, timeout: int = 120) -> str:
    last = None
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read().decode("utf-8", "replace")
        except Exception as e:  # network hiccups: back off and retry
            last = e
            time.sleep(5 * (i + 1))
    raise RuntimeError(f"download failed: {url}: {last}")


def amfi_date(s: str) -> dt.date:
    return dt.datetime.strptime(s.strip(), "%d-%b-%Y").date()


def fmt(d: dt.date) -> str:
    return d.strftime("%d-%b-%Y")


@dataclass
class Row:
    code: str
    name: str
    plan: str          # "Direct" | "Regular" | ""
    option: str        # raw option text
    isin: str
    nav: float
    date: dt.date
    amc: str
    raw_cat: str
    group: str = ""
    category: str = ""
    extra: dict = field(default_factory=dict)

    @property
    def is_growth(self) -> bool:
        return self.option.lower().startswith("growth")


def parse_latest(text: str) -> list[Row]:
    rows: list[Row] = []
    cat = amc = ""
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        if ";" not in line:
            if "Schemes" in line and line.endswith(")"):
                cat = line
            else:
                amc = line
            continue
        p = line.split(";")
        if p[0] == "Scheme Code" or len(p) < 8:
            continue
        try:
            nav = float(p[6])
            date = amfi_date(p[7])
        except ValueError:
            continue
        plan = p[4].replace(" Plan", "").strip()
        rows.append(Row(code=p[0].strip(), name=p[3].strip(), plan=plan, option=p[5].strip(),
                        isin=p[1].strip() if p[1].strip() not in ("-", "") else "", nav=nav, date=date,
                        amc=amc, raw_cat=cat))
    for r in rows:
        r.group, r.category = normalise_category(r.raw_cat)
    return rows


def parse_history(text: str) -> dict[str, list[tuple[dt.date, float]]]:
    """scheme code -> [(date, nav), ...] from an AMFI history report."""
    out: dict[str, list[tuple[dt.date, float]]] = {}
    for line in text.splitlines():
        p = line.strip().split(";")
        if len(p) < 8 or not p[0].isdigit():
            continue
        try:
            out.setdefault(p[0], []).append((amfi_date(p[7]), float(p[6])))
        except ValueError:
            continue
    return out


def history_window(end: dt.date, days: int = 4) -> dict[str, list[tuple[dt.date, float]]]:
    return parse_history(fetch(HISTORY_URL.format(a=fmt(end - dt.timedelta(days=days - 1)), b=fmt(end))))


# ---- Categories -------------------------------------------------------------------------------
# AMFI publishes two category vocabularies side by side (old and new SEBI labels). Both map to one
# canonical (group, category) pair. Order matters: the first matching keyword wins.
_RULES: list[tuple[str, str, str]] = [
    # (keyword in lower-case sub-category, group, category)
    ("elss", "Equity", "ELSS (tax saver)"),
    ("large & mid", "Equity", "Large & mid cap"),
    ("large cap", "Equity", "Large cap"),
    ("mid cap", "Equity", "Mid cap"),
    ("small cap", "Equity", "Small cap"),
    ("multi cap", "Equity", "Multi cap"),
    ("flexi cap", "Equity", "Flexi cap"),
    ("focused", "Equity", "Focused"),
    ("value", "Equity", "Value"),
    ("contra", "Equity", "Contra"),
    ("dividend yield", "Equity", "Dividend yield"),
    ("aggressive hybrid", "Hybrid", "Aggressive hybrid"),
    ("conservative hybrid", "Hybrid", "Conservative hybrid"),
    ("balanced hybrid", "Hybrid", "Balanced hybrid"),
    ("balanced advantage", "Hybrid", "Balanced advantage"),
    ("dynamic asset", "Hybrid", "Balanced advantage"),
    ("multi asset", "Hybrid", "Multi asset allocation"),
    ("arbitrage", "Hybrid", "Arbitrage"),
    ("equity savings", "Hybrid", "Equity savings"),
    ("overnight", "Debt", "Overnight"),
    ("liquid", "Debt", "Liquid"),
    ("money market", "Debt", "Money market"),
    ("ultra short to short", "Debt", "Ultra short to short duration"),
    ("ultra short", "Debt", "Ultra short duration"),
    ("low duration", "Debt", "Low duration"),
    ("medium to long", "Debt", "Medium to long duration"),
    ("short", "Debt", "Short duration"),
    ("medium", "Debt", "Medium duration"),
    ("long", "Debt", "Long duration"),
    ("dynamic", "Debt", "Dynamic bond"),
    ("corporate bond", "Debt", "Corporate bond"),
    ("credit risk", "Debt", "Credit risk"),
    ("banking and psu", "Debt", "Banking & PSU"),
    ("constant maturity", "Debt", "Gilt (10-year constant maturity)"),
    ("gilt", "Debt", "Gilt"),
    ("floating", "Debt", "Floater"),
    ("floater", "Debt", "Floater"),
    ("retirement", "Solution oriented", "Retirement"),
    ("children", "Solution oriented", "Children's"),
    ("life cycle", "Solution oriented", "Life cycle"),
]


def normalise_category(raw: str) -> tuple[str, str]:
    inner = raw[raw.find("(") + 1: -1] if "(" in raw else raw
    head, _, sub = inner.partition(" - ")
    h, s = head.lower(), (sub or head).lower()
    if "etf" in h or "etf" in s:
        for k, c in (("gold", "Gold ETF"), ("silver", "Silver ETF"), ("debt", "Debt ETF"), ("overseas", "Overseas ETF"),
                     ("equity", "Equity ETF")):
            if k in s:
                return "Index funds & ETFs", c
        return "Index funds & ETFs", "Other ETF"
    if "index" in h or "index" in s:
        if "debt" in s:
            return "Index funds & ETFs", "Debt index funds"
        if "hybrid" in s:
            return "Index funds & ETFs", "Hybrid index funds"
        return "Index funds & ETFs", "Index funds"
    if "fund of funds" in h or "fof" in s or "fund of funds" in s:
        return "Fund of funds", "Overseas fund of funds" if "overseas" in (h + s) else "Domestic fund of funds"
    if "children" in h:
        return "Solution oriented", "Children's"
    if "sector" in s or "thematic" in s:
        return ("Debt", "Debt sectoral") if "debt" in h else ("Equity", "Sectoral / thematic")
    for k, g, c in _RULES:
        if k in s:
            return g, c
    return "Other", (sub or head).strip().title() or "Other"


# ---- Names --------------------------------------------------------------------------------------
_ACRONYMS = {"SBI", "HDFC", "ICICI", "UTI", "LIC", "DSP", "PGIM", "ITI", "BOI", "JM", "HSBC", "IDFC", "IIFL",
             "ELSS", "PSU", "ETF", "ETFS", "FOF", "NIFTY", "BSE", "S&P", "CPSE", "PSE", "NASDAQ", "MNC", "ESG",
             "IT", "FMCG", "US", "USA", "NYSE", "TRI", "EW", "PSB", "SDL", "CRISIL", "IBX", "AAA", "G-SEC",
             "GSEC", "MSCI", "EM", "SIP", "AMC", "NFO", "BHARAT", "II", "III", "IV", "SME", "TER", "LIQ", "MF",
             "NRI", "ULIP", "REIT", "INVIT", "CRISIL-IBX", "PSU&", "&", "BNP", "PPFAS", "IDBI", "HDFC", "NJ", "CASE", "ETF", "FOF", "SBI", "BOB", "TATA"}


_SMALL = {"of", "and", "the", "to", "for", "in", "on", "with"}


def tidy_name(name: str) -> str:
    """AMFI names are sometimes all caps ("SBI GILT FUND") or have shouting words ("BANDHAN Small Cap").
    Title-case those words, keeping known acronyms and short all-caps words (likely acronyms)."""
    name = re.sub(r"\s+", " ", name).strip(" -")
    letters = [c for c in name if c.isalpha()]
    shouting = bool(letters) and sum(c.isupper() for c in letters) / len(letters) > 0.8
    words = []
    for i, w in enumerate(name.split(" ")):
        core = re.sub(r"[^A-Za-z&]", "", w)
        if core.upper() in _ACRONYMS or any(ch.isdigit() for ch in w) or not core:
            words.append(w)
        elif shouting and core.lower() in _SMALL and i:
            words.append(w.lower())
        elif core.isupper() and (shouting or len(core) > 4):
            words.append(w.capitalize())
        elif not shouting and core.lower() in _SMALL and i and w[0].isupper() and w[1:].islower():
            words.append(w.lower())   # "Bank Of India" -> "Bank of India"
        else:
            words.append(w)
    return " ".join(words)


def tidy_amc(amc: str) -> str:
    return tidy_name(amc)


def slugify(s: str) -> str:
    s = s.lower().replace("&", " and ").replace("'", "").replace("’", "")
    return re.sub(r"[^a-z0-9]+", "-", s).strip("-")[:90].rstrip("-")
