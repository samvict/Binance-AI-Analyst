import unittest
from long_short_ratio import calculate_long_short_ratios


class LongShortRatioTests(unittest.TestCase):
    def test_keeps_account_position_and_taker_ratios_distinct(self):
        rows = [
            {
                "create_time": "2026-12-25 07:00:00",
                "count_long_short_ratio": "1.2",
                "count_toptrader_long_short_ratio": "1.4",
                "sum_toptrader_long_short_ratio": "1.6",
                "sum_taker_long_short_vol_ratio": "0.9",
            },
            {
                "create_time": "2026-12-25 08:00:00",
                "count_long_short_ratio": "1.5",
                "count_toptrader_long_short_ratio": "1.7",
                "sum_toptrader_long_short_ratio": "1.9",
                "sum_taker_long_short_vol_ratio": "1.1",
            },
        ]
        result = calculate_long_short_ratios(rows)
        self.assertEqual(result["global_account_long_short_ratio"], 1.5)
        self.assertEqual(result["top_trader_account_long_short_ratio"], 1.7)
        self.assertEqual(result["top_trader_position_long_short_ratio"], 1.9)
        self.assertEqual(result["taker_buy_sell_volume_ratio"], 1.1)
        self.assertAlmostEqual(result["global_account_long_short_ratio_change_1h_pct"], 25.0)
        self.assertEqual(result["comparison_window_hours"], 1.0)

    def test_ignores_invalid_rows_and_missing_fields(self):
        rows = [
            {"create_time": "bad", "count_long_short_ratio": "2"},
            {"create_time": "2026-12-25 08:00:00", "count_long_short_ratio": "0"},
        ]
        with self.assertRaises(ValueError):
            calculate_long_short_ratios(rows)

    def test_single_valid_row_has_no_fabricated_change(self):
        result = calculate_long_short_ratios([
            {"create_time": "2026-12-25 08:00:00", "count_long_short_ratio": "1.25"}
        ])
        self.assertEqual(result["global_account_long_short_ratio"], 1.25)
        self.assertNotIn("global_account_long_short_ratio_change_1h_pct", result)


if __name__ == "__main__":
    unittest.main()
