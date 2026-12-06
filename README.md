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

No dependencies beyond the Python standard library.

## Data and licence

- Source data: [Association of Mutual Funds in India](https://www.amfiindia.com/); RBI IFSC data via
  [razorpay/ifsc](https://github.com/razorpay/ifsc) (MIT). Not affiliated with AMFI, RBI or Razorpay.
- Code: MIT. Derived datasets: free to reuse with attribution to Sumivo and AMFI.
- Not investment advice. Past performance does not guarantee future returns.
