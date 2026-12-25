import unittest
from backtest import metrics, resolve_staged_exit


class BacktestTests(unittest.TestCase):
    def test_empty_metrics_are_not_zero_win_rate(self):
        result = metrics([])
        self.assertEqual(result["trades"], 0)
        self.assertIsNone(result["win_rate_pct"])
        self.assertIsNone(result["expectancy_r"])

    def test_stop_wins_if_stop_and_target_hit_same_candle(self):
        # Long entry 100, stop 90, TP1 110, TP2 120; candle spans both.
        result = resolve_staged_exit("LONG", 100, 90, 10, [["0", "100", "125", "85", "105"]])
        self.assertEqual(result["exit_reason"], "SL")
        self.assertAlmostEqual(result["gross_r"], -1.0)

    def test_tp1_then_stop_closes_remaining_half_at_stop(self):
        bars = [
            ["0", "100", "112", "99", "111"],
            ["1", "111", "112", "89", "95"],
        ]
        result = resolve_staged_exit("LONG", 100, 90, 10, bars)
        self.assertEqual(result["exit_reason"], "TP1+SL")
        self.assertAlmostEqual(result["gross_r"], 0.0)

    def test_both_targets_hit_books_half_at_each_target(self):
        bars = [["0", "100", "125", "99", "123"]]
        result = resolve_staged_exit("LONG", 100, 90, 10, bars)
        self.assertEqual(result["exit_reason"], "TP1+TP2")
        self.assertAlmostEqual(result["gross_r"], 1.5)

    def test_double_cost_stress_reduces_expectancy(self):
        trades = [{"gross_r": 1.0, "cost_r": 0.1}, {"gross_r": -1.0, "cost_r": 0.1}]
        self.assertLess(metrics(trades, 2)["expectancy_r"], metrics(trades, 1)["expectancy_r"])


if __name__ == "__main__":
    unittest.main()
