# sumivo-data

Public, automated data pipelines behind the data sections of [Sumivo](https://sumivo.dpdns.org).
Everything runs on GitHub Actions (free for public repositories) and is published with GitHub Pages
at https://sumivo.github.io/sumivo-data/.

## Mutual funds (`mf/`)

Daily at 08:00 IST, `mutual-funds.yml`:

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

No dependencies beyond the Python standard library.

## Data and licence

- Source data: [Association of Mutual Funds in India](https://www.amfiindia.com/). Not affiliated with AMFI.
- Code: MIT. Derived datasets: free to reuse with attribution to Sumivo and AMFI.
- Not investment advice. Past performance does not guarantee future returns.
