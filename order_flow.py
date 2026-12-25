"""Conservative Binance USD-M order-flow snapshots.

REST first, then public WebSocket market streams when REST is unavailable.
Sampled observations are not full historical CVD or a complete order book.
Never used as a standalone trade signal.
"""
import json
import statistics
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

BASE_URL = "https://fapi.binance.com"
WS_BASE = "wss://fstream.binance.com"


def _get_json(path, params=None, timeout=12):
    query = urllib.parse.urlencode(params or {})
    url = f"{BASE_URL}{path}" + (f"?{query}" if query else "")
    req = urllib.request.Request(url, headers={
        "User-Agent": "Binance-AI-Analyst/1.0", "Accept": "application/json"
    })
    with urllib.request.urlopen(req, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def calculate_footprint(trades, mid_price, bin_pct=0.0005, max_levels=20):
    """Aggregate sampled aggTrades into approximate price buckets.

    This is a sampled trade footprint, not a complete historical exchange footprint.
    """
    if not mid_price or mid_price <= 0 or bin_pct <= 0:
        return {"status": "unavailable", "levels": [], "note": "Invalid price/bin size."}
    step = mid_price * bin_pct
    buckets = {}
    for trade in trades or []:
        try:
            price, qty = float(trade["p"]), float(trade["q"])
            if price <= 0 or qty <= 0:
                continue
            key = round(price / step) * step
            notional = price * qty
            bucket = buckets.setdefault(key, {"buy_usdt": 0.0, "sell_usdt": 0.0, "trades": 0})
            side = "sell_usdt" if bool(trade.get("m")) else "buy_usdt"
            bucket[side] += notional
            bucket["trades"] += 1
        except (KeyError, TypeError, ValueError):
            continue
    if not buckets:
        return {"status": "unavailable", "levels": [], "note": "No valid sampled trades."}
    levels = []
    total_footprint_volume = sum(x["buy_usdt"] + x["sell_usdt"] for x in buckets.values())
    for price, values in sorted(buckets.items()):
        buy, sell = values["buy_usdt"], values["sell_usdt"]
        total = buy + sell
        delta = buy - sell
        ratio = max(buy, sell) / min(buy, sell) if min(buy, sell) > 0 else None
        levels.append({
            "price": round(price, 10),
            "buy_usdt": round(buy, 2),
            "sell_usdt": round(sell, 2),
            "delta_usdt": round(delta, 2),
            "imbalance_ratio": round(ratio, 2) if ratio is not None else None,
            "dominant_side": "buy" if delta > 0 else ("sell" if delta < 0 else "balanced"),
            "trades": values["trades"],
            "volume_share_pct": round(total / total_footprint_volume * 100, 2),
        })
    poc = max(levels, key=lambda item: item["buy_usdt"] + item["sell_usdt"])
    imbalances = [
        level for level in levels
        if level["imbalance_ratio"] is not None
        and level["imbalance_ratio"] >= 3.0
        and max(level["buy_usdt"], level["sell_usdt"]) >= 1000
    ]
    return {
        "status": "available",
        "method": "sampled Binance aggTrades bucketed at 0.05% of mid-price",
        "bin_size": round(step, 10),
        "levels": sorted(sorted(levels, key=lambda item: item["buy_usdt"] + item["sell_usdt"], reverse=True)[:max_levels], key=lambda item: item["price"]),
        "poc_price": poc["price"],
        "poc_volume_usdt": round(poc["buy_usdt"] + poc["sell_usdt"], 2),
        "stacked_imbalance_candidates": imbalances[-10:],
        "note": "Short sampled trade window only; not a full-session footprint. Imbalance threshold is heuristic.",
    }


def calculate_order_flow(depth, trades, previous_close=None):
    bids, asks = depth.get("bids") or [], depth.get("asks") or []
    if not bids or not asks:
        raise ValueError("Order book requires both bids and asks")
    bid_rows = [(float(p), float(q)) for p, q in bids[:20] if float(p) > 0 and float(q) > 0]
    ask_rows = [(float(p), float(q)) for p, q in asks[:20] if float(p) > 0 and float(q) > 0]
    if not bid_rows or not ask_rows:
        raise ValueError("Order book has no valid levels")
    best_bid, best_ask = bid_rows[0][0], ask_rows[0][0]
    mid = (best_bid + best_ask) / 2
    spread_bps = (best_ask - best_bid) / mid * 10000 if mid else None
    bid_depth = sum(p * q for p, q in bid_rows)
    ask_depth = sum(p * q for p, q in ask_rows)
    depth_total = bid_depth + ask_depth
    imbalance = (bid_depth - ask_depth) / depth_total if depth_total else 0.0

    buy, sell, notionals, prices = 0.0, 0.0, [], []
    valid_trades = []
    for trade in trades or []:
        try:
            price, qty = float(trade["p"]), float(trade["q"])
            if price <= 0 or qty <= 0:
                continue
            notional = price * qty
            is_sell_aggressor = bool(trade.get("m"))
            if is_sell_aggressor:
                sell += notional
            else:
                buy += notional
            notionals.append(notional)
            prices.append(price)
            valid_trades.append((notional, is_sell_aggressor))
        except (KeyError, TypeError, ValueError):
            continue
    total = buy + sell
    buy_share = buy / total if total else 0.5
    median_trade = statistics.median(notionals) if notionals else 0
    large_threshold = median_trade * 5
    large_buy = sum(n for n, is_sell in valid_trades if n >= large_threshold and large_threshold > 0 and not is_sell)
    large_sell = sum(n for n, is_sell in valid_trades if n >= large_threshold and large_threshold > 0 and is_sell)
    price_change = ((prices[-1] / prices[0] - 1) * 100
                    if len(prices) >= 2 and prices[0] > 0 else None)

    tags = []
    if imbalance >= 0.20:
        tags.append("bid-depth dominance")
    elif imbalance <= -0.20:
        tags.append("ask-depth dominance")
    if buy_share >= 0.62:
        tags.append("aggressive-buy dominance")
    elif buy_share <= 0.38:
        tags.append("aggressive-sell dominance")
    if spread_bps is not None and spread_bps >= 10:
        tags.append("wide spread")
    if large_buy > large_sell * 1.5 and large_buy > 0:
        tags.append("large aggressive buys")
    elif large_sell > large_buy * 1.5 and large_sell > 0:
        tags.append("large aggressive sells")

    absorption = None
    if price_change is not None and total > 0:
        if buy_share >= 0.62 and price_change <= 0:
            absorption = "possible_sell_absorption"
            tags.append("possible buy-flow absorption")
        elif buy_share <= 0.38 and price_change >= 0:
            absorption = "possible_buy_absorption"
            tags.append("possible sell-flow absorption")

    return {
        "status": "available", "sampled_at": datetime.now(timezone.utc).isoformat(),
        "best_bid": best_bid, "best_ask": best_ask, "mid_price": round(mid, 10),
        "spread_bps": round(spread_bps, 3) if spread_bps is not None else None,
        "bid_depth_20_usdt": round(bid_depth, 2), "ask_depth_20_usdt": round(ask_depth, 2),
        "depth_imbalance": round(imbalance, 4),
        "aggressive_buy_usdt_sample": round(buy, 2),
        "aggressive_sell_usdt_sample": round(sell, 2),
        "taker_delta_usdt_sample": round(buy - sell, 2),
        "aggressive_buy_share": round(buy_share, 4),
        "large_aggressive_buy_usdt_sample": round(large_buy, 2),
        "large_aggressive_sell_usdt_sample": round(large_sell, 2),
        "large_trade_threshold_usdt": round(large_threshold, 2),
        "sampled_trade_count": len(notionals),
        "sampled_price_change_pct": round(price_change, 4) if price_change is not None else None,
        "absorption_hint": absorption, "tags": tags,
        "footprint": calculate_footprint(trades, mid),
        "method_note": (
            "Top 20 visible depth levels and sampled aggregate trades only. "
            "Taker flow is a sampled proxy, not exchange-wide cumulative CVD. "
            "Sample price change compares first and last trades in the same sample. "
            "Large-trade threshold is 5x sample median, not an institutional-size label. "
            "Absorption is heuristic only."
        ),
    }


def fetch_symbol_order_flow_websocket(symbol, sample_seconds=8.0):
    """Sample Binance's routed public depth and market aggTrade streams."""
    import websocket

    lower = symbol.lower()
    depth_ws = trade_ws = None
    depth = None
    trades = []
    try:
        depth_ws = websocket.create_connection(
            f"{WS_BASE}/public/ws/{lower}@depth20@100ms",
            timeout=1, origin="https://www.binance.com",
        )
        trade_ws = websocket.create_connection(
            f"{WS_BASE}/market/ws/{lower}@aggTrade",
            timeout=1, origin="https://www.binance.com",
        )
        depth_ws.settimeout(0.20)
        trade_ws.settimeout(0.20)
        deadline = time.monotonic() + sample_seconds
        while time.monotonic() < deadline:
            try:
                payload = json.loads(depth_ws.recv())
                if payload.get("e") == "depthUpdate" and payload.get("b") and payload.get("a"):
                    depth = {"bids": payload["b"], "asks": payload["a"]}
            except websocket.WebSocketTimeoutException:
                pass
            try:
                payload = json.loads(trade_ws.recv())
                if payload.get("e") == "aggTrade" and payload.get("p") and payload.get("q"):
                    trades.append({
                        "p": payload["p"], "q": payload["q"],
                        "m": payload.get("m", False), "T": payload.get("T", 0),
                    })
            except websocket.WebSocketTimeoutException:
                pass
        if not depth:
            raise RuntimeError("WebSocket returned no valid partial depth snapshot")
        trades.sort(key=lambda item: item.get("T", 0))
        if len(trades) < 10:
            raise RuntimeError(
                f"WebSocket sample too thin: {len(trades)} aggregate trades in "
                f"{sample_seconds:.1f}s (minimum 10)"
            )
        result = calculate_order_flow(depth, trades)
        result["data_source"] = "Binance USD-M public WebSocket (depth20@100ms + aggTrade)"
        result["sample_window_seconds"] = sample_seconds
        return result
    finally:
        for ws in (depth_ws, trade_ws):
            if ws is not None:
                try:
                    ws.close()
                except Exception:
                    pass


def fetch_symbol_order_flow(symbol, previous_close=None):
    try:
        depth = _get_json("/fapi/v1/depth", {"symbol": symbol, "limit": 100})
        trades = _get_json("/fapi/v1/aggTrades", {"symbol": symbol, "limit": 500})
        result = calculate_order_flow(depth, trades)
        result["data_source"] = "Binance USD-M REST"
        return result
    except Exception as rest_error:
        try:
            result = fetch_symbol_order_flow_websocket(symbol)
            result["rest_fallback_reason"] = f"{type(rest_error).__name__}: {rest_error}"
            return result
        except Exception as ws_error:
            raise RuntimeError(
                f"REST failed ({type(rest_error).__name__}: {rest_error}); "
                f"WebSocket failed ({type(ws_error).__name__}: {ws_error})"
            ) from ws_error


def add_order_flow(futures_market, max_symbols=8):
    targets = futures_market.get("highest_volume", [])[:max_symbols]
    results, errors = [], []
    for item in targets:
        symbol = item.get("symbol")
        if not symbol:
            continue
        try:
            result = fetch_symbol_order_flow(symbol)
            result["symbol"] = symbol
            results.append(result)
        except Exception as exc:
            errors.append(f"{symbol}: {type(exc).__name__}: {exc}")
        time.sleep(0.12)
    futures_market["order_flow"] = results
    futures_market["order_flow_status"] = "available" if results else "unavailable"
    futures_market["order_flow_coverage"] = {
        "requested_symbols": len(targets), "sampled_symbols": len(results),
        "max_symbols_per_scan": max_symbols,
        "scope": "top 24h quote-volume USD-M Futures pairs only",
    }
    if errors:
        futures_market["order_flow_errors"] = errors[:8]
    futures_market["order_flow_note"] = (
        "REST first; public WebSocket fallback uses top-20 partial depth and a short aggTrade sample. "
        "Diagnostics are not standalone entry signals."
    )
