"""Download India Post's post office directory from data.gov.in into history/pincode/records.json.gz.

    DATAGOV_API_KEY=... python -m pincode.fetch

Run weekly by the `pincode` workflow through the Cloudflare relay (datagov.py; api.data.gov.in refuses GitHub's
servers), or on a PC in India without DATAGOV_RELAY (scripts/pincode-weekly.ps1). The file is
written byte-for-byte the same when the data has not changed, so git only sees real updates.
"""
from __future__ import annotations

import gzip
import io
import json
import os
import sys

from pincode.build import MIN_OFFICES, RECORDS, download


def main() -> int:
    key = os.environ.get("DATAGOV_API_KEY", "").strip()
    if not key:
        print("pincode: DATAGOV_API_KEY is not set", file=sys.stderr)
        return 1
    records, info = download(key)
    if len(records) < MIN_OFFICES:
        print(f"pincode: only {len(records)} records; keeping the previous file", file=sys.stderr)
        return 1
    records.sort(key=lambda r: json.dumps(r, sort_keys=True, ensure_ascii=False))
    body = json.dumps({"info": {"title": info.get("title", ""), "updated_date": info.get("updated_date", ""),
                                "total": info.get("total", len(records))}, "records": records},
                      sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    buf = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=buf, mtime=0, compresslevel=9) as gz:   # mtime=0: same bytes
        gz.write(body)
    data = buf.getvalue()
    if RECORDS.exists() and RECORDS.read_bytes() == data:
        print(f"pincode: {len(records)} records, unchanged")
        return 0
    RECORDS.parent.mkdir(parents=True, exist_ok=True)
    RECORDS.write_bytes(data)
    print(f"pincode: {len(records)} records written to {RECORDS} ({len(data) / 1e6:.1f} MB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
