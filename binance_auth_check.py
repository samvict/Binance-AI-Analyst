#!/usr/bin/env python3
"""Verify a read-only Binance API key without exposing account data."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request

BASE_URLS = (
    "https://api.binance.com",
    "https://api1.binance.com",
    "https://api2.binance.com",
    "https://api3.binance.com",
)


def main() -> int:
    api_key = os.environ.get("BINANCE_API_KEY", "").strip()
    api_secret = os.environ.get("BINANCE_API_SECRET", "").strip()
    if not api_key or not api_secret:
        print("BINANCE_AUTH_CHECK: skipped (BINANCE_API_KEY / BINANCE_API_SECRET not configured)")
        return 0

    params = urllib.parse.urlencode({
        "recvWindow": 10000,
        "timestamp": int(time.time() * 1000),
    })
    signature = hmac.new(
        api_secret.encode("utf-8"), params.encode("utf-8"), hashlib.sha256
    ).hexdigest()
    request_path = "/api/v3/account?" + params + "&signature=" + signature
    last_error = None

    for base_url in BASE_URLS:
        request = urllib.request.Request(
            base_url + request_path,
            headers={
                "X-MBX-APIKEY": api_key,
                "Accept": "application/json",
                "User-Agent": "Binance-AI-Analyst/1.0",
            },
            method="GET",
        )
        try:
            with urllib.request.urlopen(request, timeout=12) as response:
                payload = json.loads(response.read().decode("utf-8"))
            # Deliberately discard balances and all other account information.
            print("BINANCE_AUTH_CHECK: success")
            print("BINANCE_AUTH_PERMISSIONS: " + json.dumps({
                "can_trade": payload.get("canTrade"),
                "can_withdraw": payload.get("canWithdraw"),
                "can_deposit": payload.get("canDeposit"),
                "account_type": payload.get("accountType"),
            }, separators=(",", ":")))
            return 0
        except urllib.error.HTTPError as exc:
            try:
                error_payload = json.loads(exc.read(4096).decode("utf-8", "replace"))
                last_error = {
                    "http_status": exc.code,
                    "binance_code": error_payload.get("code"),
                    "message": error_payload.get("msg", "Binance API request failed"),
                }
            except Exception:
                last_error = {"http_status": exc.code, "message": "Unparseable Binance error"}
            if exc.code in (401, 403, 451):
                break
        except Exception as exc:
            last_error = {"error_type": type(exc).__name__}

    print("BINANCE_AUTH_CHECK: failed")
    print("BINANCE_AUTH_ERROR: " + json.dumps(
        last_error or {"message": "No Binance API endpoint responded"},
        ensure_ascii=False, separators=(",", ":"),
    ))
    # Do not block the independent public-market scan.
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
