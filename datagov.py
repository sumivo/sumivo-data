"""Requests to api.data.gov.in, directly or through the Cloudflare relay (cloudflare/worker.js).

api.data.gov.in refuses GitHub's servers, so the `mandi` and `pincode` workflows set DATAGOV_RELAY (the Worker's
URL) and optionally DATAGOV_RELAY_TOKEN; the Worker forwards the request from a Cloudflare location the API answers. Without
DATAGOV_RELAY the request goes straight to the API (works from a PC in India).
"""
from __future__ import annotations

import os
import urllib.parse
import urllib.request

DIRECT = "https://api.data.gov.in"


def request(resource: str, params: dict) -> urllib.request.Request:
    relay = os.environ.get("DATAGOV_RELAY", "").strip().rstrip("/")
    base = f"{relay}/datagov" if relay else DIRECT
    headers = {"User-Agent": "sumivo-data"}
    token = os.environ.get("DATAGOV_RELAY_TOKEN", "").strip()
    if relay and token:
        headers["X-Relay-Token"] = token
    return urllib.request.Request(f"{base}/resource/{resource}?{urllib.parse.urlencode(params)}", headers=headers)
