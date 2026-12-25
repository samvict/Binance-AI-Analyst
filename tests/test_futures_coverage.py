import unittest

from analyst import indicator_universe
from market_universe import build_market_snapshot


class FuturesCoverageTests(unittest.TestCase):
    def setUp(self):
        self.exchange_info = {
            "symbols": [
                {"symbol": "BTCUSDT", "status": "TRADING", "quoteAsset": "USDT", "contractType": "PERPETUAL"},
                {"symbol": "ETHUSDT", "status": "TRADING", "quoteAsset": "USDT", "contractType": "PERPETUAL"},
                {"symbol": "XRPUSDT", "status": "TRADING", "quoteAsset": "USDT", "contractType": "PERPETUAL"},
            ]
        }

    def test_mark_price_fallback_keeps_pairs_scannable_without_faking_24h_data(self):
        snapshot = build_market_snapshot(
            "USD-M Futures",
            self.exchange_info,
            [
                {"symbol": "BTCUSDT", "priceChangePercent": "1.25", "quoteVolume": "1000000", "lastPrice": "90000"},
                {"symbol": "ETHUSDT", "mark_price": 3000, "_price_only": True},
            ],
        )

        self.assertEqual(snapshot["universe_count"], 3)
        self.assertEqual(snapshot["ticker_count"], 1)
        self.assertEqual(snapshot["price_only_count"], 1)
        self.assertEqual(snapshot["price_count"], 2)
        self.assertEqual(snapshot["missing_price_symbols"], ["XRPUSDT"])
        self.assertAlmostEqual(snapshot["coverage_pct"], 33.33, places=2)
        self.assertAlmostEqual(snapshot["price_coverage_pct"], 66.67, places=2)

        by_symbol = {row["symbol"]: row for row in snapshot["pairs"]}
        self.assertEqual(by_symbol["BTCUSDT"]["ticker_status"], "available")
        self.assertEqual(by_symbol["ETHUSDT"]["ticker_status"], "price_only")
        self.assertEqual(by_symbol["ETHUSDT"]["quote_volume_usdt"], 0)
        self.assertEqual(by_symbol["ETHUSDT"]["change_pct"], 0)

    def test_complete_ticker_wins_over_price_only_duplicate(self):
        snapshot = build_market_snapshot(
            "USD-M Futures",
            self.exchange_info,
            [
                {"symbol": "BTCUSDT", "mark_price": 89900, "_price_only": True},
                {"symbol": "BTCUSDT", "priceChangePercent": "2", "quoteVolume": "500", "lastPrice": "90100"},
            ],
        )
        btc = next(row for row in snapshot["pairs"] if row["symbol"] == "BTCUSDT")
        self.assertEqual(btc["ticker_status"], "available")
        self.assertEqual(btc["last_price"], 90100)

    def test_indicator_rotation_includes_price_only_pairs_and_skips_unpriced(self):
        market = {
            "all_pairs": [
                {"symbol": "BTCUSDT", "ticker_status": "available", "last_price": 90000, "change_pct": 1, "quote_volume_usdt": 1000},
                {"symbol": "ETHUSDT", "ticker_status": "price_only", "last_price": 3000, "change_pct": 0, "quote_volume_usdt": 0},
                {"symbol": "XRPUSDT", "ticker_status": "missing_ticker", "last_price": 0, "change_pct": 0, "quote_volume_usdt": 0},
            ]
        }
        state = {}
        selected = indicator_universe(market, "USD-M Futures", state)
        self.assertEqual({row["symbol"] for row in selected}, {"BTCUSDT", "ETHUSDT"})
        self.assertEqual(market["deep_scan"]["total_pairs"], 2)


if __name__ == "__main__":
    unittest.main()
