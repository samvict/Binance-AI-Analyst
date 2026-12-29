#!/usr/bin/env python3
"""Read-only cross-exchange derivatives context from CoinBoss public API.

This is an independent context feed only. It never creates or modifies trade
signals. Missing values remain null; endpoint failures are reported separately.
"""
import json
import time
import urllib.parse
import urllib.request
from pathlib import Path

BASE = "https://www.coinboss.com/api"
REPORT_PATH = Path("reports/latest.json")
STATE_PATH = Path("reports/coinboss_state.json")
TIMEOUT = 12
CACHE_SECONDS = 180


def _get(path, params=None):
    query = urllib.parse.urlencode(params or {})
    url = f"{BASE}{path}" + (f"?{query}" if query else "")
    request = urllib.request.Request(
        url, headers={"Accept": "application/json", "User-Agent": "Binance-AI-Analyst/1.0"}
    )
    with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
        if response.status != 200:
            raise RuntimeError(f"HTTP {response.status}")
        payload = json.loads(response.read().decode("utf-8"))
    if not isinstance(payload, dict) or payload.get("success") is not True:
        raise ValueError("API returned an unsuccessful or invalid payload")
    return payload


def _num(value):
    try:
        result = float(value)
        return result if result == result and abs(result) != float("inf") else None
    except (TypeError, ValueError):
        return None


def _rows(payload):
    rows = payload.get("data", [])
    return rows if isinstance(rows, list) else []


def _parse_payloads(payloads, now_ms):
    oi_payload = payloads.get("oi", {})
    funding_payload = payloads.get("funding", {})
    liq_payload = payloads.get("liquidations", {})
    liq_coins_1h = payloads.get("liquidations_1h", {})
    liq_coins_24h = payloads.get("liquidations_24h", {})

    oi = []
    for row in _rows(oi_payload):
        if not isinstance(row, dict) or not row.get("coin"):
            continue
        value = _num(row.get("oi_usd"))
        if value is None:
            continue
        oi.append({
            "coin": str(row["coin"]).upper(),
            "oi_usd": value,
            "exchange_count": int(row.get("ex_count") or 0),
        })
    oi.sort(key=lambda x: x["oi_usd"], reverse=True)

    funding = []
    for row in _rows(funding_payload):
        if not isinstance(row, dict) or not row.get("coin"):
            continue
        rate = _num(row.get("rate_avg"))
        funding.append({
            "coin": str(row["coin"]).upper(),
            "rate_avg_raw": rate,
            "exchange_count": int(row.get("ex_count") or 0),
            "unit_note": "raw rate per exchange funding interval; not normalized to 8h",
        })

    liq_data = liq_payload.get("data", {})
    if not isinstance(liq_data, dict):
        liq_data = {}

    def parse_liq(payload):
        result = []
        for row in _rows(payload):
            if not isinstance(row, dict) or not row.get("coin"):
                continue
            result.append({
                "coin": str(row["coin"]).upper(),
                "long_usd": _num(row.get("long_usd")),
                "short_usd": _num(row.get("short_usd")),
                "total_usd": _num(row.get("total_usd")),
                "count": int(row.get("cnt") or 0),
            })
        return sorted(result, key=lambda x: x.get("total_usd") or 0, reverse=True)

    oi_now = _num(oi_payload.get("now"))
    funding_now = _num(funding_payload.get("now"))
    liq_now = _num(liq_payload.get("now"))
    timestamp_ages = {
        "oi": max(0, int((now_ms - oi_now) / 1000)) if oi_now else None,
        "funding": max(0, int((now_ms - funding_now) / 1000)) if funding_now else None,
        "liquidations": max(0, int((now_ms - liq_now) / 1000)) if liq_now else None,
    }
    successful = sum(1 for key in ("oi", "funding", "liquidations", "liquidations_1h", "liquidations_24h") if key in payloads)
    expected = 5
    errors = payloads.get("_errors", [])
    status = "available" if successful == expected else ("partial" if successful else "unavailable")
    return {
        "provider": "CoinBoss",
        "attribution": "Source: CoinBoss public API; cross-exchange aggregates.",
        "status": status,
        "fetched_at_ms": now_ms,
        "server_time_ages_seconds": timestamp_ages,
        "fresh": {k: v is not None and v <= 180 for k, v in timestamp_ages.items()},
        "oi": {
            "coins_count": len(oi),
            "total_usd_top500": sum(x["oi_usd"] for x in oi),
            "top": oi[:20],
            "rows": oi,
        },
        "funding": {
            "coins_count": len(funding),
            "rows": funding,
            "unit_note": "rate_avg is a simple mean of raw rates per venue interval; not an 8h-normalized rate.",
        },
        "liquidations": {
            "windows": {
                key: {
                    "long_usd": _num(value.get("long_usd")),
                    "short_usd": _num(value.get("short_usd")),
                    "total_usd": _num(value.get("total_usd")),
                    "count": int(value.get("cnt") or 0),
                }
                for key, value in liq_data.items() if isinstance(value, dict)
            },
            "coins_1h": parse_liq(liq_coins_1h),
            "coins_24h": parse_liq(liq_coins_24h),
        },
        "errors": errors,
        "signal_impact": "none; context only",
    }


def run(report_path=REPORT_PATH, state_path=STATE_PATH, now=None, force=False):
    now = int(now if now is not None else time.time())
    now_ms = now * 1000
    report_path, state_path = Path(report_path), Path(state_path)
    state_path.parent.mkdir(parents=True, exist_ok=True)

    if state_path.exists() and not force:
        try:
            cached = json.loads(state_path.read_text(encoding="utf-8"))
            if now_ms - int(cached.get("fetched_at_ms", 0)) < CACHE_SECONDS * 1000:
                cached["status"] = "cached" if cached.get("status") == "available" else cached.get("status", "partial")
                if report_path.exists():
                    report = json.loads(report_path.read_text(encoding="utf-8"))
                    report["coinboss"] = cached
                    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                return cached
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            pass

    endpoints = {
        "oi": ("/market/open-interest", {"limit": 500}),
        "funding": ("/market/funding", {"limit": 500}),
        "liquidations": ("/liquidations/overview", {}),
        "liquidations_1h": ("/liquidations/coins", {"range": "1h", "limit": 50}),
        "liquidations_24h": ("/liquidations/coins", {"range": "24h", "limit": 50}),
    }
    payloads, errors = {}, []
    for name, (path, params) in endpoints.items():
        try:
            payloads[name] = _get(path, params)
        except Exception as exc:
            errors.append(f"{name}: {type(exc).__name__}")
    payloads["_errors"] = errors
    snapshot = _parse_payloads(payloads, now_ms)
    state_path.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if report_path.exists():
        report = json.loads(report_path.read_text(encoding="utf-8"))
        report["coinboss"] = snapshot
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    liq_1h = snapshot["liquidations"]["windows"].get("1h", {})
    print(json.dumps({
        "status": snapshot["status"],
        "oi_coins": snapshot["oi"]["coins_count"],
        "funding_coins": snapshot["funding"]["coins_count"],
        "oi_age_s": snapshot["server_time_ages_seconds"]["oi"],
        "funding_age_s": snapshot["server_time_ages_seconds"]["funding"],
        "liquidations_1h_usd": liq_1h.get("total_usd"),
        "errors": errors,
        "signal_impact": "none",
    }, ensure_ascii=False))
    return snapshot


if __name__ == "__main__":
    run(force=True)
