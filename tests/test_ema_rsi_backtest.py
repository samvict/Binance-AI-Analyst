import unittest
from ema_rsi_backtest import metrics
class EmaRsiBacktestTests(unittest.TestCase):
    def test_net_r_metrics(self):
        r=metrics([{"net_r":2.0},{"net_r":-1.0},{"net_r":.5},{"net_r":-.25}])
        self.assertEqual(r["trades"],4);self.assertEqual(r["wins"],2);self.assertEqual(r["losses"],2)
        self.assertEqual(r["total_r"],1.25);self.assertEqual(r["win_rate_pct"],50.0)
        self.assertGreater(r["max_drawdown_r"],0)
    def test_empty_metrics(self):
        r=metrics([]);self.assertEqual(r["trades"],0);self.assertIsNone(r["win_rate_pct"]);self.assertEqual(r["total_r"],0.0)
if __name__=="__main__":unittest.main()
