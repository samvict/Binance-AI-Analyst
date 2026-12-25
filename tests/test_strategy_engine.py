import math
import time
import unittest

from strategy_engine import analyze_methods


def make_rows(count=240, trend=0.001):
    rows = []
    start = int(time.time() * 1000) - (count + 2) * 3600000
    price = 100.0
    for i in range(count):
        prior = price
        price *= (1 + trend + 0.0005 * math.sin(i / 5))
        high = max(prior, price) * 1.004
        low = min(prior, price) * 0.996
        volume = 1000 + (i % 7) * 50
        ts = start + i * 3600000
        rows.append([str(ts), str(prior), str(high), str(low), str(price),
                     str(volume), str(ts + 3599999), "0", "0", "0", "0", "0"])
    return rows


class StrategyEngineTests(unittest.TestCase):
    def test_returns_all_independent_method_families(self):
        result = analyze_methods(make_rows())
        self.assertEqual(result["status"], "available")
        self.assertEqual(
            set(result["families"]),
            {"trend", "momentum", "breakout", "mean_reversion",
             "ichimoku", "volume_flow", "price_action"},
        )
        self.assertIn(result["direction"], ("LONG", "SHORT", "NEUTRAL"))
        self.assertGreaterEqual(result["score"], 0)
        self.assertLessEqual(result["score"], 100)

    def test_insufficient_history_does_not_create_signal(self):
        result = analyze_methods(make_rows(100))
        self.assertEqual(result["status"], "insufficient_history")
        self.assertFalse(result.get("qualifies", False))

    def test_open_hour_is_excluded(self):
        rows = make_rows(240)
        # Mark the final candle as still open.
        rows[-1][6] = str(int(time.time() * 1000) + 3600000)
        result = analyze_methods(rows)
        self.assertEqual(result["candles"], 239)

    def test_confluence_is_not_probability(self):
        result = analyze_methods(make_rows())
        self.assertIn("not win probability", result["note"])
        self.assertIn("independent_votes", result)


if __name__ == "__main__":
    unittest.main()
