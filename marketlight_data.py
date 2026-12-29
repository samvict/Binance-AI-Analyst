#!/usr/bin/env python3
"""Read-only aggregated derivatives context from Marketlight public API.

Only aggregate/CC-BY fields are retained. Exchange-reported per-venue fields
are deliberately ignored. This is contextual data only and never changes signals.
"""
import json
import time
import urllib.parse
import urllib.request
from pathlib import Path

BASE = "https://marketlight.ai"
REPORT_PATH = Path("reports/latest.json")
STATE_PATH = Path("reports/marketlight_state.json")
CACHE_SECONDS = 240
TIMEOUT = 12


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
    if not isinstance(payload, dict):
        raise ValueError("Unexpected API response")
    return payload


def _age_seconds(timestamp_ms, now_ms):
    if timestamp_ms is None:
        return None
    try:
        return max(0, int((now_ms - int(timestamp_ms)) / 1000))
    except (TypeError, ValueError):
        return None


def _number(value):
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _parse_snapshot(heatmap, funding, liquidations, fear_greed, now_ms=None):
    now_ms = int(now_ms if now_ms is not None else time.time() * 1000)
    heatmap_age = _age_seconds(heatmap.get("builtAt"), now_ms)
    funding_age = _age_seconds(funding.get("updatedMs"), now_ms)
    fear_age = _age_seconds(fear_greed.get("updatedAt"), now_ms)

    rows = []
    for row in heatmap.get("rows", []):
        if not isinstance(row, dict):
            continue
        symbol = str(row.get("s") or "").upper()
        if not symbol:
            continue
        rows.append({
            "symbol": symbol,
            "change_1h_pct": _number(row.get("h1")),
            "change_24h_pct": _number(row.get("d1")),
            "oi_usd": _number(row.get("oi")),
            "oi_change_24h_pct": _number(row.get("oc")),
            "funding_8h_pct": (
                _number(row.get("f")) * 100 if row.get("f") is not None else None
            ),
            "liquidations_1h_usd": _number(row.get("l1")),
            "liquidations_24h_usd": _number(row.get("l24")),
            "rsi_4h": _number(row.get("r")),
        })

    # Aggregate fields only. Do not retain exchange-reported byExchange/rates/pair data.
    liquidation_total = liquidations.get("total", {})
    by_symbol = []
    for row in liquidations.get("bySymbol", []):
        if not isinstance(row, dict) or not row.get("symbol"):
            continue
        by_symbol.append({
            "symbol": str(row["symbol"]).upper(),
            "long_usd": _number(row.get("long")),
            "short_usd": _number(row.get("short")),
            "total_usd": _number(row.get("total")),
        })
    by_symbol.sort(key=lambda item: item.get("total_usd") or 0, reverse=True)

    stats = funding.get("stats", {})
    result = {
        "provider": "Marketlight",
        "license": "CC BY 4.0",
        "attribution": "Source: Marketlight (marketlight.ai), CC BY 4.0",
        "status": "available",
        "fetched_at_ms": now_ms,
        "heatmap_age_seconds": heatmap_age,
        "funding_age_seconds": funding_age,
        "fear_greed_age_seconds": fear_age,
        "heatmap_fresh": heatmap_age is not None and heatmap_age <= 180,
        "funding_fresh": funding_age is not None and funding_age <= 600,
        "fear_greed_fresh": fear_age is not None and fear_age <= 900,
        "market": {
            "assets_count": len(rows),
            "rows": rows,
        },
        "funding": {
            "updated_ms": funding.get("updatedMs"),
            "oi_weighted_8h_pct": (
                _number(stats.get("oiWeighted8h")) * 100
                if stats.get("oiWeighted8h") is not None else None
            ),
            "alts_oi_weighted_8h_pct": (
                _number(stats.get("altsOiWeighted8h")) * 100
                if stats.get("altsOiWeighted8h") is not None else None
            ),
            "oi_usd": _number(stats.get("oiUsd")),
            "positive_coins": stats.get("positive"),
            "negative_coins": stats.get("negative"),
            "extreme_coins": stats.get("extreme"),
            "total_coins": stats.get("coins"),
        },
        "liquidations": {
            "from_ms": liquidations.get("fromMs"),
            "to_ms": liquidations.get("toMs"),
            "long_usd": _number(liquidation_total.get("long")),
            "short_usd": _number(liquidation_total.get("short")),
            "by_symbol": by_symbol[:10],
        },
        "fear_greed": {
            "value": _number(fear_greed.get("value")),
            "label": fear_greed.get("label"),
            "updated_at": fear_greed.get("updatedAt"),
        },
        "errors": [],
    }
    result["market"]["top_oi_increases"] = sorted(
        [x for x in rows if x.get("oi_change_24h_pct") is not None],
        key=lambda x: x["oi_change_24h_pct"], reverse=True
    )[:8]
    result["market"]["top_oi_decreases"] = sorted(
        [x for x in rows if x.get("oi_change_24h_pct") is not None],
        key=lambda x: x["oi_change_24h_pct"]
    )[:5]
    return result


def run(report_path=REPORT_PATH, state_path=STATE_PATH, now=None, force=False):
    now = int(now if now is not None else time.time())
    now_ms = now * 1000
    report_path = Path(report_path)
    state_path = Path(state_path)
    state_path.parent.mkdir(parents=True, exist_ok=True)

    if state_path.exists() and not force:
        try:
            cached = json.loads(state_path.read_text(encoding="utf-8"))
            if now - int(cached.get("fetched_at_ms", 0) / 1000) < CACHE_SECONDS:
                snapshot = cached
                snapshot["status"] = "cached"
                if report_path.exists():
                    report = json.loads(report_path.read_text(encoding="utf-8"))
                    report["marketlight"] = snapshot
                    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
                return snapshot
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            pass

    endpoints = {
        "heatmap": ("/api/public/heatmap", {"segment": "crypto", "limit": 5000}),
        "funding": ("/bt/api/public/funding/market", {"limit": 200}),
        "liquidations": ("/bt/api/public/liquidations/summary", {"hours": 24}),
        "fear_greed": ("/api/public/fear-greed", {"history": 0}),
    }
    payloads = {}
    errors = []
    for name, (path, params) in endpoints.items():
        try:
            payloads[name] = _get(path, params)
        except Exception as exc:
            errors.append(f"{name}: {type(exc).__name__}")
    if not payloads:
        snapshot = {
            "provider": "Marketlight", "status": "unavailable",
            "fetched_at_ms": now_ms, "errors": errors,
            "message": "Дані Marketlight тимчасово недоступні; торгові сигнали не змінюються.",
        }
    else:
        empty = {}
        snapshot = _parse_snapshot(
            payloads.get("heatmap", empty),
            payloads.get("funding", empty),
            payloads.get("liquidations", empty),
            payloads.get("fear_greed", empty),
            now_ms=now_ms,
        )
        snapshot["status"] = "partial" if errors else "available"
        snapshot["errors"] = errors

    state_path.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8")
    if report_path.exists():
        report = json.loads(report_path.read_text(encoding="utf-8"))
        report["marketlight"] = snapshot
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({
        "status": snapshot["status"],
        "assets": snapshot.get("market", {}).get("assets_count", 0),
        "heatmap_fresh": snapshot.get("heatmap_fresh", False),
        "funding_fresh": snapshot.get("funding_fresh", False),
        "liquidation_symbols": len(snapshot.get("liquidations", {}).get("by_symbol", [])),
        "errors": errors,
    }, ensure_ascii=False))
    return snapshot


if __name__ == "__main__":
    run(force=True)
