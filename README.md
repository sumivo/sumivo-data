# sumivo-data

Public, automated data pipelines behind the data sections of [Sumivo](https://sumivo.dpdns.org).
Everything runs on GitHub Actions (free for public repositories) and is published with GitHub Pages
at https://sumivo.github.io/sumivo-data/.

## Mutual funds (`mf/`)

Daily at 08:00 IST, `data.yml` (one workflow builds every dataset, because they share one Pages site):

1. downloads the latest NAVs of every scheme from AMFI (`NAVAll.txt`);
2. keeps a month-end NAV snapshot per month in `history/mf/` (five years, committed: an open dataset);
3. computes 1M, 3M, 6M and 1Y returns (absolute) and 3Y and 5Y returns (CAGR) per growth share class;
4. ranks every fund in its category;
5. publishes `mf/site.json` (read by the Sumivo site build), `mf/live/<fund>.json` (read by fund pages
   to show the newest NAV) and CSV datasets under `datasets/`.

```
python -m unittest discover -s tests
python -m mf.build --months 3      # quick local run (writes public/ and history/mf/)
```

## Bank IFSC codes (`ifsc/`)

In the same daily run, `data.yml` checks the newest [razorpay/ifsc](https://github.com/razorpay/ifsc) release
(RBI branch data). When the tag changes it rebuilds; otherwise it reuses the cached build of that tag. If a rebuild
fails, the previous build is published again.

- `ifsc/site.json`: banks -> states -> branch rows (read by the Sumivo site build)
- `ifsc/code/<KEY>.json` + `ifsc/index.json`: small lookup files for the IFSC search box. Big banks are spread
  over several files by a string hash (`ifsc.build.bucket`, mirrored in the site's `ifsc.js`)
- `datasets/india-ifsc-codes.csv`: the cleaned branch list (state names fixed from ISO codes, title case)

```
python -m ifsc.build                    # latest release
python -m ifsc.build --csv IFSC.csv     # local file
```

## Pincodes and post offices (`pincode/`)

India Post's all-India post office directory comes from [data.gov.in](https://www.data.gov.in/) (resource
`5c2f62fe-5afa-4119-a499-fec9d604d5bd`). api.data.gov.in refuses GitHub's servers, so a weekly Windows scheduled
task on a PC in India (at logon and every 3 hours; works once 7 days have passed) runs `scripts/pincode-weekly.ps1`: it downloads the records with the free API key (user
environment variable `DATAGOV_API_KEY`) into `history/pincode/records.json.gz` and pushes it only when the data
changed. The daily `data.yml` builds the files below from it.

- `pincode/site.json`: states -> districts -> post office rows (read by the Sumivo site build)
- `pincode/pin/<NNN>.json` + `pincode/index.json`: lookup files for the pincode search box, by the first 3 digits
- `datasets/india-pincodes.csv`: the cleaned list (office type, delivery status, division, region, circle, coordinates)

```
DATAGOV_API_KEY=... python -m pincode.fetch   # download into history/pincode/records.json.gz
python -m pincode.build                       # build public/pincode/ from it
```

## Government job and exam alerts (`jobs/`)

Every 3 hours, `jobs.yml` checks official recruiter sites and records notices it has not seen before:

| Source | How |
|---|---|
| SSC | the JSON API behind ssc.gov.in's notice board, results, admit card and answer key pages |
| IBPS | open online registrations on the www.ibps.in home page |
| ISRO | the Recruitment Notice table on www.isro.gov.in/Careers.html |

- `history/jobs/state.json` (committed when it changes) remembers every notice seen. Notices found on a source's
  first successful run are stored without announcing them, so adding a source doesn't flood the channel.
- A failing source is reported in `jobs/meta.json` (`health`) and keeps its old notices; the others carry on.
- New notices go to Telegram when the repo secrets `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` are set (at most
  15 a run, only notices from the last 3 days).
- The daily `data.yml` run publishes `jobs/items.json` (last 180 days) and `jobs/meta.json`.

```
python -m jobs.build                 # check sources, update state, write public/jobs/
python -m jobs.telegram --dry-run    # show what would be posted
```

No dependencies beyond the Python standard library.

## Stock market close (`market/`)

On weekday evenings (18:30, 20:00 and 21:45 IST), `market.yml` reads NSE's public end-of-day files and saves the
day to `history/market/days/YYYY-MM-DD.json` (committed): every NSE index (close, change, P/E, P/B, dividend
yield), 16 sector indices, breadth of EQ-series stocks, new 52-week highs and lows (the day's high or low reached
the previous 52-week high or low in NSE's 52-week file), the five biggest rises and falls in the Nifty 50, and the
ECB's USD/INR reference rate (frankfurter.app). A day with no NSE index file is a holiday and is skipped.

- The digest goes to Telegram when the repo secrets `TELEGRAM_BOT_TOKEN` and `TELEGRAM_MARKET_CHAT_ID` are set. It
  waits for the 52-week file and USD/INR until 21:30 IST, then posts without them. Facts only: no views or calls.
- After saving, `market.yml` starts `data.yml`, which publishes `market/latest.json`, `market/history.json` (main
  index closes and breadth for charts), `market/meta.json` and `market/days/<date>.json`.
- NSE drops connections from user agents that contain a URL; requests send `sumivo-data/1.0`.

```
python -m market.build --date 2026-12-04   # one day
python -m market.build --backfill 30       # the last 30 calendar days
python -m market.telegram --dry-run        # show the digest
```

## Data and licence

- Source data: [Association of Mutual Funds in India](https://www.amfiindia.com/); RBI IFSC data via
  [razorpay/ifsc](https://github.com/razorpay/ifsc) (MIT); post offices: India Post via data.gov.in (Government Open Data License - India); job notices: the official sites of SSC, IBPS and ISRO
  (titles and links only; always check the official notice); market data: NSE's public end-of-day files. Not affiliated with AMFI, RBI, India Post, NSE, Razorpay or any recruiter.
- Code: MIT. Derived datasets: free to reuse with attribution to Sumivo and AMFI.
- Not investment advice. Past performance does not guarantee future returns.
