import unittest
from backtest import metrics, max_drawdown_r, simulate_symbol


class BacktestTests(unittest.TestCase):
    def test_empty_metrics_are_not_zero_win_rate(self):
        result = metrics([])
        self.assertEqual(result["trades"], 0)
        self.assertIsNone(result["win_rate_pct"])
        self.assertIsNone(result["expectancy_r"])

    def test_drawdown_uses_sequential_equity(self):
        trades = [{"net_r": 1.0}, {"net_r": -0.5}, {"net_r": -1.0}, {"net_r": 2.0}]
        self.assertEqual(max_drawdown_r(trades), 1.5)

    def test_insufficient_candles_produce_no_trades(self):
        rows = [[str(i * 3600000), "100", "101", "99", "100", "10"] for i in range(100)]
        self.assertEqual(simulate_symbol("TESTUSDT", rows), [])

    def test_metric_profit_factor_and_expectancy(self):
        trades = [{"net_r": 2.0}, {"net_r": -1.0}, {"net_r": 1.0}]
        result = metrics(trades)
        self.assertEqual(result["trades"], 3)
        self.assertAlmostEqual(result["expectancy_r"], 2/3, places=3)
        self.assertEqual(result["profit_factor"], 3.0)


if __name__ == "__main__":
    unittest.main()
