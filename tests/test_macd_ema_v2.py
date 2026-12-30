import math
import time
import unittest
from unittest.mock import patch

from macd_ema_v2 import analyze_macd_ema_v2


def make_trend_rows(count, step=0.001):
    rows = []
    start = int(time.time() * 1000) - (count + 10) * 3_600_000
    closes = [100.0 * ((1 + step) ** i) for i in range(count)]
    # Keep a valid wick-touch near EMA21 without changing the close-based trend.
    alpha = 2 / 22
    ema = sum(closes[:21]) / 21
    ema_values = [None] * 20 + [ema]
    for close in closes[21:]:
        ema = close * alpha + ema * (1 - alpha)
        ema_values.append(ema)
    rows = []
    for i, close in enumerate(closes):
        prior = closes[i - 1] if i else close
        high = max(prior, close) * 1.002
        low = min(prior, close) * 0.998
        if i == count - 3:
            low = min(low, ema_values[i] * 0.999)
            high = max(high, ema_values[i] * 1.001)
        ts = start + i * 3_600_000
        rows.append([str(ts), str(prior), str(high), str(low), str(close),
                     "1000", str(ts + 3_599_999)])
    return rows


class MacdEmaV2Tests(unittest.TestCase):
    def setUp(self):
        self.base = {
            "status": "WATCH", "direction": "LONG", "entry": 150.0,
            "stop_loss": 148.0, "take_profit_1": 153.0,
            "take_profit_2": 155.0, "risk_pct": 1.333,
            "volume_ratio": 1.5, "macd_histogram": 1.0,
        }

    def test_no_v1_candidate_does_not_create_v2_candidate(self):
        with patch("macd_ema_v2.analyze_macd_ema", return_value={"status": "no_fresh_cross"}):
            result = analyze_macd_ema_v2([], [], [])
        self.assertEqual(result["status"], "v1_no_candidate")

    def test_v1_candidate_without_mtf_history_fails_closed(self):
        with patch("macd_ema_v2.analyze_macd_ema", return_value=self.base):
            result = analyze_macd_ema_v2(make_trend_rows(220), [], [])
        self.assertEqual(result["status"], "insufficient_mtf_history")
        self.assertEqual(result["available"]["4h"], 0)
        self.assertEqual(result["available"]["1d"], 0)

    def test_flat_hourly_context_is_rejected(self):
        flat = make_trend_rows(240, step=0.0)
        htf = make_trend_rows(70, step=0.01)
        with patch("macd_ema_v2.analyze_macd_ema", return_value=self.base):
            result = analyze_macd_ema_v2(flat, htf, htf)
        self.assertEqual(result["status"], "REJECTED_V2_FILTERS")
        self.assertTrue(result["diagnostics"]["rejection_reasons"])

    def test_long_is_blocked_near_confirmed_resistance(self):
        h1 = make_trend_rows(260, step=0.001)
        htf = make_trend_rows(80, step=0.01)
        level = [{"type": "resistance", "price": 150.5, "distance_pct": 0.3}]
        with patch("macd_ema_v2.analyze_macd_ema", return_value=self.base):
            result = analyze_macd_ema_v2(h1, htf, htf, nearby_levels=level)
        self.assertEqual(result["status"], "REJECTED_V2_FILTERS")
        self.assertTrue(result["diagnostics"]["adverse_level_block"])

    def test_long_is_not_blocked_by_nearby_support(self):
        h1 = make_trend_rows(260, step=0.001)
        htf = make_trend_rows(80, step=0.01)
        level = [{"type": "support", "price": 149.5, "distance_pct": 0.3}]
        with patch("macd_ema_v2.analyze_macd_ema", return_value=self.base):
            result = analyze_macd_ema_v2(h1, htf, htf, nearby_levels=level)
        self.assertEqual(result["status"], "WATCH")
        self.assertFalse(result["diagnostics"]["adverse_level_block"])

    def test_aligned_trend_can_pass_and_tp1_is_at_least_two_r(self):
        h1 = make_trend_rows(260, step=0.001)
        htf = make_trend_rows(80, step=0.01)
        with patch("macd_ema_v2.analyze_macd_ema", return_value=self.base):
            result = analyze_macd_ema_v2(h1, htf, htf)
        self.assertEqual(result["status"], "WATCH")
        self.assertEqual(result["risk_reward_tp1"], "1:2.0")
        risk = abs(result["entry"] - result["stop_loss"])
        reward = abs(result["take_profit_1"] - result["entry"])
        self.assertGreaterEqual(reward / risk, 2.0)


if __name__ == "__main__":
    unittest.main()
