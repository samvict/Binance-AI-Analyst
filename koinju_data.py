"""Koinju ClickHouse adapter for Binance USD-M Futures OHLCV."""
import os
import re
from datetime import datetime, timezone
from urllib.parse import urlparse


EXCHANGE = "binance-usdm-future"
CANDLE_MINUTES = 60
LOOKBACK_DAYS = 10
MAX_CANDLES = 220


def _db_host(value):
    value = (value or "").strip()
    if not value:
        raise RuntimeError("KOINJU_DB_HOST is not configured")
    if "://" in value:
        parsed = urlparse(value)
        if not parsed.hostname:
            raise RuntimeError("KOINJU_DB_HOST is not a valid URL")
        return parsed.hostname, parsed.port or 8443
    if "/" in value:
        value = value.split("/", 1)[0]
    if ":" in value:
        host, port = value.rsplit(":", 1)
        return host, int(port)
    return value, 8443


def _market_aliases(symbol):
    symbol = str(symbol).upper()
    if not re.fullmatch(r"[A-Z0-9]{5,30}", symbol):
        raise ValueError("Invalid market symbol")
    if not symbol.endswith("USDT"):
        raise ValueError(f"Not a USDT futures symbol: {symbol}")
    base = symbol[:-4]
    return (f"{base}-USDT", symbol, f"{base}-USDT-PERP")


def fetch_koinju_futures_klines(symbols):
    """Fetch recent closed hourly candles for a bounded symbol batch via SQL."""
    host_value = os.getenv("KOINJU_DB_HOST")
    username = os.getenv("KOINJU_DB_USER")
    password = os.getenv("KOINJU_DB_PASSWORD")
    if not all((host_value, username, password)):
        raise RuntimeError("Koinju SQL credentials are incomplete")
    host, port = _db_host(host_value)

    aliases = {}
    markets = set()
    for symbol in dict.fromkeys(symbols):
        candidates = _market_aliases(symbol)
        for market in candidates:
            aliases[market] = symbol
            markets.add(market)
    if not markets:
        return {}

    # Symbols are strictly validated above; SQL literals are therefore safe.
    market_sql = ", ".join("'" + item + "'" for item in sorted(markets))
    query = f"""
        SELECT
            start,
            end,
            market,
            toFloat64(open) AS open,
            toFloat64(high) AS high,
            toFloat64(low) AS low,
            toFloat64(close) AS close,
            toFloat64(volume) AS volume
        FROM api.ohlcv(candle_duration_in_minutes = {CANDLE_MINUTES})
        WHERE exchange = '{EXCHANGE}'
          AND market IN ({market_sql})
          AND start >= now() - INTERVAL {LOOKBACK_DAYS} DAY
          AND start < now()
        ORDER BY market, start
    """

    import clickhouse_connect
    client = clickhouse_connect.get_client(
        host=host,
        port=port,
        secure=True,
        username=username,
        password=password,
        database="public_data",
        connect_timeout=8,
        send_receive_timeout=25,
    )
    try:
        result = client.query(query)
    finally:
        client.close()

    output = {str(symbol): [] for symbol in symbols}
    now = datetime.now(timezone.utc)
    for start, end, market, open_, high, low, close, volume in result.result_rows:
        symbol = aliases.get(str(market))
        if not symbol:
            # Tolerate provider-side suffix variations without mixing venues.
            normalized = re.sub(r"[^A-Z0-9]", "", str(market).upper())
            normalized = normalized.removesuffix("PERP")
            symbol = next(
                (candidate for candidate in output
                 if re.sub(r"[^A-Z0-9]", "", candidate) == normalized),
                None,
            )
        if not symbol or end is None:
            continue
        start_dt = start if start.tzinfo else start.replace(tzinfo=timezone.utc)
        end_dt = end if end.tzinfo else end.replace(tzinfo=timezone.utc)
        # Never pass an in-progress candle to indicator calculations.
        if end_dt >= now:
            continue
        open_ms = int(start_dt.timestamp() * 1000)
        close_ms = int(end_dt.timestamp() * 1000)
        output[symbol].append([
            str(open_ms), str(open_), str(high), str(low), str(close),
            str(volume), str(close_ms),
        ])

    for symbol in output:
        output[symbol].sort(key=lambda row: int(row[0]))
        output[symbol] = output[symbol][-MAX_CANDLES:]
    return output



def fetch_koinju_intraday_klines(symbols, candle_minutes=1, lookback_hours=2, max_candles=180):
    """Fetch recent closed intraday OHLCV candles for early-momentum screening.

    This feed is deliberately separate from the hourly indicator cache. Only
    candles whose provider end time is in the past are returned; callers must
    still enforce a strict maximum age before generating a WATCH alert.
    """
    if candle_minutes not in (1, 3, 5, 15):
        raise ValueError("Unsupported intraday candle duration")
    if not 1 <= int(lookback_hours) <= 24:
        raise ValueError("Intraday lookback must be between 1 and 24 hours")
    if not 20 <= int(max_candles) <= 500:
        raise ValueError("Intraday candle limit must be between 20 and 500")
    symbols = list(dict.fromkeys(str(x).upper() for x in symbols))
    host_value = os.getenv("KOINJU_DB_HOST")
    username = os.getenv("KOINJU_DB_USER")
    password = os.getenv("KOINJU_DB_PASSWORD")
    if not all((host_value, username, password)):
        raise RuntimeError("Koinju SQL credentials are incomplete")
    host, port = _db_host(host_value)
    aliases = {}
    markets = set()
    for symbol in symbols:
        for market in _market_aliases(symbol):
            aliases[market] = symbol
            markets.add(market)
    if not markets:
        return {}
    market_sql = ", ".join("'" + item + "'" for item in sorted(markets))
    query = f"""
        SELECT
            start, end, market,
            toFloat64(open) AS open,
            toFloat64(high) AS high,
            toFloat64(low) AS low,
            toFloat64(close) AS close,
            toFloat64(volume) AS volume
        FROM api.ohlcv(candle_duration_in_minutes = {int(candle_minutes)})
        WHERE exchange = '{EXCHANGE}'
          AND market IN ({market_sql})
          AND start >= now() - INTERVAL {int(lookback_hours)} HOUR
          AND start < now()
        ORDER BY market, start
    """
    import clickhouse_connect
    client = clickhouse_connect.get_client(
        host=host, port=port, secure=True, username=username, password=password,
        database="public_data", connect_timeout=8, send_receive_timeout=30,
    )
    try:
        result = client.query(query)
    finally:
        client.close()
    output = {symbol: [] for symbol in symbols}
    now = datetime.now(timezone.utc)
    for start, end, market, open_, high, low, close, volume in result.result_rows:
        symbol = aliases.get(str(market))
        if not symbol:
            normalized = re.sub(r"[^A-Z0-9]", "", str(market).upper()).removesuffix("PERP")
            symbol = next((candidate for candidate in output
                           if re.sub(r"[^A-Z0-9]", "", candidate) == normalized), None)
        if not symbol or start is None or end is None:
            continue
        start_dt = start if start.tzinfo else start.replace(tzinfo=timezone.utc)
        end_dt = end if end.tzinfo else end.replace(tzinfo=timezone.utc)
        if end_dt >= now:
            continue
        output[symbol].append({
            "open_time": int(start_dt.timestamp() * 1000),
            "close_time": int(end_dt.timestamp() * 1000),
            "open": float(open_), "high": float(high), "low": float(low),
            "close": float(close), "volume": float(volume),
        })
    for symbol in output:
        output[symbol].sort(key=lambda x: x["open_time"])
        output[symbol] = output[symbol][-int(max_candles):]
    return output
