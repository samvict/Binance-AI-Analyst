import unittest

from order_flow import calculate_order_flow


class OrderFlowTests(unittest.TestCase):
    def test_depth_and_aggressive_flow_are_calculated(self):
        depth = {"bids": [["100", "10"], ["99", "5"]], "asks": [["101", "2"], ["102", "2"]]}
        trades = [
            {"p": "100", "q": "2", "m": False},
            {"p": "100", "q": "1", "m": True},
            {"p": "101", "q": "0.1", "m": False},
        ]
        result = calculate_order_flow(depth, trades, previous_close=100)
        self.assertGreater(result["depth_imbalance"], 0)
        self.assertGreater(result["aggressive_buy_usdt_sample"], result["aggressive_sell_usdt_sample"])
        self.assertEqual(result["sampled_trade_count"], 3)
        self.assertIn("aggressive-buy dominance", result["tags"])

    def test_missing_one_side_of_book_is_rejected(self):
        with self.assertRaises(ValueError):
            calculate_order_flow({"bids": [["100", "1"]], "asks": []}, [])

    def test_absorption_is_only_a_hint(self):
        depth = {"bids": [["100", "1"]], "asks": [["101", "1"]]}
        trades = [{"p": "100", "q": "10", "m": False}]
        result = calculate_order_flow(depth, trades, previous_close=101)
        self.assertEqual(result["absorption_hint"], "possible_sell_absorption")
        self.assertIn("heuristic only", result["method_note"])


if __name__ == "__main__":
    unittest.main()
