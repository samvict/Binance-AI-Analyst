"""Authoritative Binance active-USDT market universes and ticker coverage checks."""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request

USER_AGENT = "Binance-AI-Analyst/1.0"

SPOT_EXCHANGE_INFO = [
    "https://data-api.binance.vision/api/v3/exchangeInfo",
    "https://api.binance.com/api/v3/exchangeInfo",
    "https://api1.binance.com/api/v3/exchangeInfo",
    "https://api2.binance.com/api/v3/exchangeInfo",
]
FUTURES_EXCHANGE_INFO = [
    "https://fapi.binance.com/fapi/v1/exchangeInfo",
    "https://fapi1.binance.com/fapi/v1/exchangeInfo",
    "https://fapi2.binance.com/fapi/v1/exchangeInfo",
    "https://fapi3.binance.com/fapi/v1/exchangeInfo",
    "https://fapi4.binance.com/fapi/v1/exchangeInfo",
]
FUTURES_TICKER_24H = [
    "https://fapi.binance.com/fapi/v1/ticker/24hr",
    "https://fapi1.binance.com/fapi/v1/ticker/24hr",
    "https://fapi2.binance.com/fapi/v1/ticker/24hr",
    "https://fapi3.binance.com/fapi/v1/ticker/24hr",
    "https://fapi4.binance.com/fapi/v1/ticker/24hr",
]


def get_json_from_any(urls, timeout=15):
    errors = []
    for url in urls:
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return json.loads(response.read().decode("utf-8")), url
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, ValueError) as exc:
            errors.append(f"{url}: {type(exc).__name__}: {exc}")
    raise RuntimeError("All Binance metadata/ticker endpoints failed: " + " | ".join(errors[-3:]))


def active_usdt_symbols(exchange_info, market_type):
    """Filter using exchange metadata, never symbol suffix alone."""
    result = set()
    for item in exchange_info.get("symbols", []):
        symbol = str(item.get("symbol", "")).upper()
        if item.get("status") != "TRADING" or item.get("quoteAsset") != "USDT":
            continue
        if not symbol.endswith("USDT"):
            continue
        if market_type == "Spot":
            if item.get("isSpotTradingAllowed") is False:
                continue
            permissions = item.get("permissions")
            if isinstance(permissions, list) and permissions and not (
                "SPOT" in permissions or "TRD_GRP_ SPOT" in permissions
            ):
                continue
        elif market_type == "USD-M Futures":
            if item.get("contractType") not in (
                "PERPETUAL", "CURRENT_QUARTER", "NEXT_QUARTER"
            ):
                continue
        else:
            raise ValueError(f"Unknown market type: {market_type}")
        result.add(symbol)
    return result


def build_market_snapshot(market_type, exchange_info, tickers):
    """Return a complete metadata universe, preserving missing ticker rows explicitly."""
    universe = active_usdt_symbols(exchange_info, market_type)
    ticker_map = {}
    for row in tickers:
        symbol = str(row.get("symbol") or row.get("s") or "").upper()
        if symbol not in universe:
            continue
        try:
            change = float(row.get("priceChangePercent", row.get("P", 0)) or 0)
            quote_volume = float(row.get("quoteVolume", row.get("q", 0)) or 0)
            price = float(row.get("lastPrice", row.get("c", 0)) or 0)
        except (TypeError, ValueError):
            continue
        ticker_map[symbol] = {
            "symbol": symbol,
            "change_pct": round(change, 3),
            "quote_volume_usdt": round(quote_volume, 2),
            "last_price": price,
            "ticker_status": "available",
        }

    missing = sorted(universe - set(ticker_map))
    for symbol in missing:
        ticker_map[symbol] = {
            "symbol": symbol,
            "change_pct": 0.0,
            "quote_volume_usdt": 0.0,
            "last_price": 0.0,
            "ticker_status": "missing_ticker",
        }

    return {
        "pairs": sorted(ticker_map.values(), key=lambda x: x["quote_volume_usdt"], reverse=True),
        "universe_count": len(universe),
        "ticker_count": len(universe) - len(missing),
        "missing_ticker_symbols": missing,
        "coverage_pct": round((len(universe) - len(missing)) / len(universe) * 100, 2) if universe else 0.0,
    }


def load_market_metadata(market_type):
    endpoints = SPOT_EXCHANGE_INFO if market_type == "Spot" else FUTURES_EXCHANGE_INFO
    payload, source = get_json_from_any(endpoints)
    return payload, source


def load_futures_tickers():
    payload, source = get_json_from_any(FUTURES_TICKER_24H)
    if not isinstance(payload, list):
        raise RuntimeError("Binance Futures 24h ticker response was not a list")
    return payload, source
