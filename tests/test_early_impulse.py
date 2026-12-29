import time
import unittest
from unittest.mock import patch

import early_impulse


class EarlyImpulseTests(unittest.TestCase):
    def _candles(self):
        now_ms = int(time.time() * 1000)
        rows = []
        for index in range(25):
            open_time = now_ms - (25 - index) * 60_000
            rows.append({
                "open_time": open_time,
                "close_time": open_time + 59_999,
                "open": 100.0,
                "high": 101.0,
                "low": 99.0,
                "close": 100.0,
                "volume": 100.0,
            })
        rows[-1].update({
            "open": 100.5,
            "high": 102.0,
            "low": 100.3,
            "close": 101.5,
            "volume": 300.0,
        })
        return rows

    def test_scores_only_fresh_closed_impulse_candles(self):
        item = early_impulse._score_symbol(
            "BTCUSDT", self._candles(), "USD-M Futures", 1_000_000
        )
        self.assertIsNotNone(item)
        self.assertEqual(item["direction"], "LONG")
        self.assertTrue(item["breakout_15m"])
        self.assertGreaterEqual(item["score"], 75)
        self.assertEqual(item["status"], "IMPULSE_CONFIRMED")

    def test_rejects_stale_last_candle(self):
        rows = self._candles()
        rows[-1]["close_time"] = int(time.time() * 1000) - 180_000
        self.assertIsNone(
            early_impulse._score_symbol("BTCUSDT", rows, "USD-M Futures")
        )

    def test_okx_parser_uses_only_confirmed_closed_candles(self):
        now_ms = int(time.time() * 1000)
        closed_open = now_ms - 180_000
        forming_open = now_ms - 30_000
        payload = {
            "code": "0",
            "data": [
                [str(forming_open), "100", "102", "99", "101", "10", "10", "1000", "0"],
                [str(closed_open), "100", "102", "99", "101", "10", "10", "900", "1"],
            ],
        }
        with patch.object(early_impulse.OKX_LIMITER, "wait"), patch.object(
            early_impulse, "_request_json", return_value=payload
        ):
            rows = early_impulse._okx_klines("BTCUSDT")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["volume"], 900.0)

    def test_bitget_parser_ignores_unclosed_minute(self):
        now_ms = int(time.time() * 1000)
        closed_open = now_ms - 180_000
        forming_open = now_ms - 30_000
        payload = {
            "code": "00000",
            "data": [
                [str(forming_open), "100", "102", "99", "101", "10", "1000"],
                [str(closed_open), "100", "102", "99", "101", "10", "900"],
            ],
        }
        with patch.object(early_impulse.BITGET_LIMITER, "wait"), patch.object(
            early_impulse, "_request_json", return_value=payload
        ):
            rows = early_impulse._bitget_klines("BTCUSDT")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["volume"], 900.0)

    def test_full_universe_rotation_repeats_priority_and_covers_rest(self):
        pairs = [
            {"symbol": f"COIN{i:03d}USDT", "quote_volume_usdt": 1000 - i}
            for i in range(500)
        ]
        market = {
            "market": "USD-M Futures",
            "pairs_count": 500,
            "all_pairs": pairs,
        }
        state = {}
        first = early_impulse._candidate_symbols(market, 300, state)
        second = early_impulse._candidate_symbols(market, 300, state)
        self.assertEqual(len(first), 300)
        self.assertEqual(len(second), 300)
        self.assertEqual(
            [x["symbol"] for x in first[:40]],
            [x["symbol"] for x in second[:40]],
        )
        self.assertEqual(len({x["symbol"] for x in first + second}), 500)

    def test_oi_and_funding_context_is_added_without_changing_watch_score(self):
        item = {
            "symbol": "BTCUSDT",
            "direction": "LONG",
            "score": 70,
            "source_count": 2,
            "tags": [],
        }
        okx = {
            "oi_change_5m_pct": 0.5,
            "oi_age_seconds": 30,
            "funding_rate_pct": -0.02,
            "funding_rate_8h_pct": -0.02,
            "funding_age_seconds": 5,
        }
        bitget = {
            "oi_change_5m_pct": 0.7,
            "oi_age_seconds": 40,
            "funding_rate_pct": -0.03,
            "funding_rate_8h_pct": -0.03,
            "funding_age_seconds": 5,
        }
        with patch.object(early_impulse, "_okx_positioning", return_value=okx), patch.object(
            early_impulse, "_bitget_positioning", return_value=bitget
        ):
            early_impulse._enrich_futures_positioning([item])
        self.assertEqual(item["score"], 70)
        self.assertIn("OI зростає на обох біржах", item["tags"])
        self.assertIn("негативний Funding підтримує LONG-сценарій", item["tags"])
        self.assertAlmostEqual(item["funding_rate_8h_avg_pct"], -0.025)


if __name__ == "__main__":
    unittest.main()
