import json
import time
import unittest
import tempfile
from pathlib import Path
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


    def test_main_persists_universe_total_from_scan_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            report_path = Path(tmp) / "latest.json"
            state_path = Path(tmp) / "early_state.json"
            report_path.write_text(json.dumps({
                "markets": [{"market": "Spot", "all_pairs": [], "pairs_count": 0}]
            }), encoding="utf-8")
            with patch.object(early_impulse, "REPORT", report_path), patch.object(
                early_impulse, "STATE", state_path
            ), patch.object(early_impulse, "_candidate_symbols", return_value=[]):
                early_impulse.main()
            saved = json.loads(report_path.read_text(encoding="utf-8"))
            spot = saved["early_impulse_radar"]["markets"]["Spot"]
            self.assertEqual(spot["universe_total"], 0)
            self.assertTrue(state_path.exists())

    def test_scores_only_fresh_closed_impulse_candles(self):
        item = early_impulse._score_symbol(
            "BTCUSDT", self._candles(), "USD-M Futures", 1_000_000
        )
        self.assertIsNotNone(item)
        self.assertEqual(item["direction"], "LONG")
        self.assertTrue(item["breakout_15m"])
        self.assertGreaterEqual(item["score"], 75)
        self.assertEqual(item["status"], "IMPULSE_CONFIRMED")

    def test_forecast_levels_place_stop_and_targets_in_correct_direction(self):
        rows = self._candles()
        long_levels = early_impulse._forecast_levels(rows, "LONG", 101.5)
        short_levels = early_impulse._forecast_levels(rows, "SHORT", 101.5)
        self.assertIsNotNone(long_levels)
        self.assertIsNotNone(short_levels)
        self.assertLess(long_levels["stop_loss"], long_levels["entry"])
        self.assertGreater(long_levels["take_profit_1"], long_levels["entry"])
        self.assertGreater(long_levels["take_profit_2"], long_levels["take_profit_1"])
        self.assertGreater(short_levels["stop_loss"], short_levels["entry"])
        self.assertLess(short_levels["take_profit_1"], short_levels["entry"])
        self.assertLess(short_levels["take_profit_2"], short_levels["take_profit_1"])

    def test_atr_fallback_keeps_levels_when_structure_stop_is_too_wide(self):
        rows = self._candles()
        for row in rows[:-1]:
            row.update({"high": 110.0, "low": 90.0})
        levels = early_impulse._forecast_levels(rows, "LONG", 101.5)
        self.assertIsNotNone(levels)
        self.assertGreater(levels["risk_pct"], 0)
        self.assertLess(levels["stop_loss"], levels["entry"])
        self.assertGreater(levels["take_profit_1"], levels["entry"])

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

    def test_gate_parser_ignores_unclosed_minute_and_uses_quote_turnover(self):
        now_ms = int(time.time() * 1000)
        closed_open = (now_ms // 60_000 - 3) * 60
        forming_open = (now_ms // 60_000) * 60
        payload = [
            {"t": str(forming_open), "o": "100", "h": "102", "l": "99", "c": "101", "sum": "1000"},
            {"t": str(closed_open), "o": "100", "h": "102", "l": "99", "c": "101", "sum": "900"},
        ]
        with patch.object(early_impulse.GATE_LIMITER, "wait"), patch.object(
            early_impulse, "_request_json", return_value=payload
        ):
            rows = early_impulse._gate_klines("BTCUSDT")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["volume"], 900.0)
        self.assertEqual(rows[0]["open"], 100.0)

    def test_cross_exchange_consensus_uses_two_of_three_majority(self):
        scored = [
            {"provider": "OKX", "direction": "LONG", "price": 100.0, "score": 70, "tags": ["OKX tag"]},
            {"provider": "Bitget", "direction": "LONG", "price": 100.1, "score": 72, "tags": ["Bitget tag"]},
            {"provider": "Gate", "direction": "SHORT", "price": 100.0, "score": 80, "tags": ["Gate tag"]},
        ]
        item = early_impulse._merge_cross_exchange_scores(scored)
        self.assertEqual(item["direction"], "LONG")
        self.assertEqual(item["source_count"], 2)
        self.assertEqual(item["status"], "IMPULSE_CONFIRMED")
        self.assertEqual(set(item["data_sources"]), {"OKX USDT-SWAP", "Bitget USDT-FUTURES"})
        self.assertNotIn("Gate tag", item["tags"])

    def test_cross_exchange_disagreement_without_majority_is_suppressed(self):
        scored = [
            {"provider": "OKX", "direction": "LONG", "price": 100.0, "score": 70, "tags": []},
            {"provider": "Bitget", "direction": "SHORT", "price": 100.1, "score": 72, "tags": []},
        ]
        self.assertIsNone(early_impulse._merge_cross_exchange_scores(scored))

    def test_single_provider_remains_watch_only(self):
        scored = [{"provider": "Gate", "direction": "LONG", "price": 100.0, "score": 90, "tags": []}]
        item = early_impulse._merge_cross_exchange_scores(scored)
        self.assertEqual(item["score"], 65)
        self.assertEqual(item["status"], "EARLY_WATCH")
        self.assertEqual(item["source_count"], 1)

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
        self.assertEqual(state["universe_sizes"]["USD-M Futures"], 500)

    def test_okx_positioning_parses_oi_and_normalizes_funding(self):
        now_ms = int(time.time() * 1000)
        oi_payload = {
            "code": "0",
            "data": [
                [str(now_ms), "101", "1", "1010"],
                [str(now_ms - 300_000), "100", "1", "1000"],
            ],
        }
        funding_payload = {
            "code": "0",
            "data": [{
                "fundingRate": "0.0001",
                "fundingTime": str(now_ms - 3 * 60 * 60_000),
                "nextFundingTime": str(now_ms + 60 * 60_000),
                "ts": str(now_ms),
            }],
        }
        with patch.object(early_impulse.OKX_LIMITER, "wait"), patch.object(
            early_impulse, "_request_json", side_effect=[oi_payload, funding_payload]
        ):
            result = early_impulse._okx_positioning("BTCUSDT")
        self.assertAlmostEqual(result["oi_change_5m_pct"], 1.0)
        self.assertAlmostEqual(result["funding_rate_pct"], 0.01)
        self.assertAlmostEqual(result["funding_rate_8h_pct"], 0.02)

    def test_bitget_positioning_parses_oi_and_normalizes_funding(self):
        now_ms = int(time.time() * 1000)
        oi_payload = {
            "code": "00000",
            "data": {
                "ts": str(now_ms),
                "list": [
                    {"timestamp": str(now_ms), "openInterestValue": "1010"},
                    {"timestamp": str(now_ms - 300_000), "openInterestValue": "1000"},
                ],
            },
        }
        funding_payload = {
            "code": "00000",
            "requestTime": now_ms,
            "data": [{"fundingRate": "-0.0002", "fundingRateInterval": "4"}],
        }
        with patch.object(early_impulse.BITGET_LIMITER, "wait"), patch.object(
            early_impulse, "_request_json", side_effect=[oi_payload, funding_payload]
        ):
            result = early_impulse._bitget_positioning("BTCUSDT")
        self.assertAlmostEqual(result["oi_change_5m_pct"], 1.0)
        self.assertAlmostEqual(result["funding_rate_pct"], -0.02)
        self.assertAlmostEqual(result["funding_rate_8h_pct"], -0.04)

    def test_stale_funding_is_excluded_from_risk_context(self):
        item = {
            "symbol": "BTCUSDT",
            "direction": "LONG",
            "score": 70,
            "source_count": 2,
            "tags": [],
        }
        stale = {
            "oi_change_5m_pct": None,
            "oi_age_seconds": 700,
            "funding_rate_pct": 0.2,
            "funding_rate_8h_pct": 0.2,
            "funding_age_seconds": 700,
        }
        with patch.object(early_impulse, "_okx_positioning", return_value=stale), patch.object(
            early_impulse, "_bitget_positioning", return_value=stale
        ):
            early_impulse._enrich_futures_positioning([item])
        self.assertNotIn("funding_rate_8h_avg_pct", item)
        self.assertFalse(any("Funding" in tag for tag in item["tags"]))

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
