import unittest

import marketlight_data


class MarketlightDataTests(unittest.TestCase):
    def test_parser_keeps_only_aggregated_market_fields(self):
        now_ms = 1_800_000_000_000
        heatmap = {
            "builtAt": now_ms - 30_000,
            "rows": [{
                "s": "BTC", "h1": 1.2, "d1": 3.4, "oi": 1000000,
                "oc": 2.5, "f": 0.0001, "l1": 100, "l24": 500, "r": 61,
                "x": 127, "mc": 999999, "sec": "large-cap",
            }],
        }
        funding = {
            "updatedMs": now_ms - 60_000,
            "stats": {
                "oiWeighted8h": 0.0002, "altsOiWeighted8h": -0.0001,
                "oiUsd": 10000000, "positive": 10, "negative": 5,
                "extreme": 2, "coins": 20,
            },
            "coins": [{"base": "BTC", "rate8h": 0.0001, "rates": [{"exchange": "x"}]}],
        }
        liquidations = {
            "fromMs": now_ms - 86400000, "toMs": now_ms,
            "total": {"long": 1000, "short": 2000},
            "bySymbol": [{
                "symbol": "BTCUSDT", "long": 500, "short": 700, "total": 1200,
                "byExchange": {"binance": {"long": 1}},
            }],
            "byExchange": {"binance-futures": {"long": 1}},
        }
        fear = {"value": 55, "label": "neutral", "updatedAt": now_ms - 120000}
        result = marketlight_data._parse_snapshot(
            heatmap, funding, liquidations, fear, now_ms=now_ms
        )
        self.assertEqual(result["status"], "available")
        self.assertTrue(result["heatmap_fresh"])
        self.assertEqual(result["market"]["rows"][0]["symbol"], "BTC")
        self.assertAlmostEqual(result["market"]["rows"][0]["funding_8h_pct"], 0.01)
        self.assertAlmostEqual(result["funding"]["oi_weighted_8h_pct"], 0.02)
        self.assertEqual(result["liquidations"]["by_symbol"][0]["total_usd"], 1200)
        serialized = str(result)
        self.assertNotIn("byExchange", serialized)
        self.assertNotIn('"rates"', serialized)
        self.assertNotIn('"mc"', serialized)

    def test_stale_marketlight_snapshots_are_flagged(self):
        now_ms = 1_800_000_000_000
        result = marketlight_data._parse_snapshot(
            {"builtAt": now_ms - 600_000, "rows": []},
            {"updatedMs": now_ms - 900_000, "stats": {}},
            {"total": {}, "bySymbol": []},
            {"updatedAt": now_ms - 2_000_000},
            now_ms=now_ms,
        )
        self.assertFalse(result["heatmap_fresh"])
        self.assertFalse(result["funding_fresh"])
        self.assertFalse(result["fear_greed_fresh"])

    def test_invalid_numeric_values_are_not_fabricated_as_zero(self):
        now_ms = 1_800_000_000_000
        result = marketlight_data._parse_snapshot(
            {"builtAt": now_ms, "rows": [{"s": "XYZ", "oi": "bad", "f": None}]},
            {"updatedMs": now_ms, "stats": {"oiWeighted8h": None}},
            {"total": {"long": None}, "bySymbol": []},
            {"updatedAt": now_ms},
            now_ms=now_ms,
        )
        row = result["market"]["rows"][0]
        self.assertIsNone(row["oi_usd"])
        self.assertIsNone(row["funding_8h_pct"])
        self.assertIsNone(result["funding"]["oi_weighted_8h_pct"])


if __name__ == "__main__":
    unittest.main()
