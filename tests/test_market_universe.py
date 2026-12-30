import unittest

from market_universe import active_usdt_symbols, build_market_snapshot, _is_usdt_contract_symbol, is_authoritative_exchange_metadata, FUTURES_EXCHANGE_INFO, FUTURES_TICKER_24H


class MarketUniverseTests(unittest.TestCase):
    def test_www_host_is_available_as_full_futures_rest_fallback(self):
        self.assertIn("https://www.binance.com/fapi/v1/exchangeInfo", FUTURES_EXCHANGE_INFO)
        self.assertIn("https://www.binance.com/fapi/v1/ticker/24hr", FUTURES_TICKER_24H)

    def test_stream_discovery_is_not_authoritative_exchange_metadata(self):
        self.assertFalse(is_authoritative_exchange_metadata("Binance USD-M public !markPrice@arr@1s stream; exchangeInfo unavailable"))
        self.assertFalse(is_authoritative_exchange_metadata("public stream discovery fallback"))
        self.assertTrue(is_authoritative_exchange_metadata("https://fapi.binance.com/fapi/v1/exchangeInfo"))

    def test_usdt_symbol_parser_accepts_perpetual_and_dated_symbols_only(self):
        self.assertTrue(_is_usdt_contract_symbol("BTCUSDT"))
        self.assertTrue(_is_usdt_contract_symbol("ETHUSDT_260626"))
        self.assertFalse(_is_usdt_contract_symbol("BTCUSD_PERP"))
        self.assertFalse(_is_usdt_contract_symbol("ETHUSDT_OLD"))

    def test_spot_uses_trading_status_quote_asset_and_spot_permission(self):
        info = {"symbols": [
            {"symbol": "BTCUSDT", "status": "TRADING", "quoteAsset": "USDT", "isSpotTradingAllowed": True},
            {"symbol": "OLDUSDT", "status": "BREAK", "quoteAsset": "USDT", "isSpotTradingAllowed": True},
            {"symbol": "ETHBTC", "status": "TRADING", "quoteAsset": "BTC", "isSpotTradingAllowed": True},
            {"symbol": "NOUSDT", "status": "TRADING", "quoteAsset": "USDT", "isSpotTradingAllowed": False},
        ]}
        self.assertEqual(active_usdt_symbols(info, "Spot"), {"BTCUSDT"})

    def test_futures_only_active_usdt_contracts(self):
        info = {"symbols": [
            {"symbol": "BTCUSDT", "status": "TRADING", "quoteAsset": "USDT", "contractType": "PERPETUAL"},
            {"symbol": "ETHUSDT_OLD", "status": "TRADING", "quoteAsset": "USDT", "contractType": "UNKNOWN"},
            {"symbol": "ADAUSDT", "status": "SETTLING", "quoteAsset": "USDT", "contractType": "PERPETUAL"},
            {"symbol": "BTCUSD_PERP", "status": "TRADING", "quoteAsset": "USD", "contractType": "PERPETUAL"},
            {"symbol": "BTCUSDT_240628", "status": "TRADING", "quoteAsset": "USDT", "contractType": "CURRENT_QUARTER"},
        ]}
        self.assertEqual(active_usdt_symbols(info, "USD-M Futures"), {"BTCUSDT", "BTCUSDT_240628"})

    def test_futures_accept_stream_discovered_active_usdt_perpetual_and_dated_contracts(self):
        info = {"symbols": [
            {"symbol": "BTCUSDT", "status": "TRADING", "quoteAsset": "USDT", "contractType": "STREAM_ACTIVE"},
            {"symbol": "ETHUSDT_260626", "status": "TRADING", "quoteAsset": "USDT", "contractType": "STREAM_ACTIVE"},
            {"symbol": "BTCUSD_PERP", "status": "TRADING", "quoteAsset": "USD", "contractType": "STREAM_ACTIVE"},
            {"symbol": "OLDUSDT", "status": "BREAK", "quoteAsset": "USDT", "contractType": "STREAM_ACTIVE"},
        ]}
        self.assertEqual(
            active_usdt_symbols(info, "USD-M Futures"),
            {"BTCUSDT", "ETHUSDT_260626"},
        )

    def test_missing_tickers_are_reported_not_silently_dropped(self):
        info = {"symbols": [
            {"symbol": "BTCUSDT", "status": "TRADING", "quoteAsset": "USDT", "isSpotTradingAllowed": True},
            {"symbol": "ETHUSDT", "status": "TRADING", "quoteAsset": "USDT", "isSpotTradingAllowed": True},
        ]}
        result = build_market_snapshot("Spot", info, [
            {"symbol": "BTCUSDT", "priceChangePercent": "1.5", "quoteVolume": "100", "lastPrice": "50000"}
        ])
        self.assertEqual(result["universe_count"], 2)
        self.assertEqual(result["ticker_count"], 1)
        self.assertEqual(result["missing_ticker_symbols"], ["ETHUSDT"])
        self.assertEqual(result["coverage_pct"], 50.0)
        self.assertEqual(result["pairs"][1]["ticker_status"], "missing_ticker")


if __name__ == "__main__":
    unittest.main()
