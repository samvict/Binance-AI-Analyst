import math
import time
import unittest

from macd_ema_strategy import analyze_macd_ema


def make_rows():
    prices = []
    price = 100.0
    for i in range(260):
        drift = -0.0015 if i < 235 else 0.008
        price *= 1 + drift + 0.0002 * math.sin(i)
        prices.append(price)
    start = int(time.time() * 1000) - 100 * 3_600_000
    rows = []
    for i, close in enumerate(prices):
        prior = prices[i-1] if i else close
        ts = start + i * 3_600_000
        volume = 1000 if i < 89 else 1800
        rows.append([str(ts), str(prior), str(max(prior, close)*1.003),
                     str(min(prior, close)*0.997), str(close), str(volume),
                     str(ts + 3_599_999), "0", "0", "0", "0", "0"])
    return rows


class MacdEmaStrategyTests(unittest.TestCase):
    def test_output_is_watch_only_and_has_risk_levels_when_cross_qualifies(self):
        result = analyze_macd_ema(make_rows(), min_volume_ratio=1.0)
        self.assertIn(result["status"], ("WATCH", "no_fresh_cross", "rejected_volume_or_atr", "rejected_trend_filter"))
        if result["status"] == "WATCH":
            self.assertIn(result["direction"], ("LONG", "SHORT"))
            self.assertGreater(result["entry"], 0)
            self.assertGreater(result["stop_loss"], 0)
            self.assertGreater(result["take_profit_1"], 0)
            self.assertGreater(result["take_profit_2"], 0)
            self.assertEqual(result["risk_reward_tp1"], "1:1.5")

    def test_insufficient_history_fails_closed(self):
        result = analyze_macd_ema(make_rows()[:40])
        self.assertEqual(result["status"], "insufficient_history")


if __name__ == "__main__":
    unittest.main()
