import unittest

from order_flow import calculate_footprint


class FootprintTests(unittest.TestCase):
    def test_aggregates_aggressive_buy_and_sell_by_price(self):
        trades = [
            {"p": "100", "q": "20", "m": False},
            {"p": "100.01", "q": "10", "m": True},
            {"p": "100.02", "q": "5", "m": False},
        ]
        result = calculate_footprint(trades, 100)
        self.assertEqual(result["status"], "available")
        self.assertTrue(result["levels"])
        self.assertGreater(result["poc_volume_usdt"], 0)

    def test_invalid_mid_price_returns_unavailable(self):
        result = calculate_footprint([], 0)
        self.assertEqual(result["status"], "unavailable")

    def test_empty_trades_returns_unavailable(self):
        result = calculate_footprint([], 100)
        self.assertEqual(result["status"], "unavailable")


if __name__ == "__main__":
    unittest.main()
