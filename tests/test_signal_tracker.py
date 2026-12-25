import unittest

from signal_tracker import evaluate


def signal(direction="LONG"):
    if direction == "LONG":
        return {
            "signal_time": 900_000,
            "direction": direction,
            "entry_reference": 100.0,
            "stop_loss": 90.0,
            "take_profit_1": 110.0,
            "take_profit_2": 120.0,
        }
    return {
        "signal_time": 900_000,
        "direction": direction,
        "entry_reference": 100.0,
        "stop_loss": 110.0,
        "take_profit_1": 90.0,
        "take_profit_2": 80.0,
    }


class SignalTrackerEvaluationTests(unittest.TestCase):
    def test_tp1_then_original_stop_is_reported_as_partial_stopout(self):
        candles = [
            {"time": 900_000, "high": 111.0, "low": 99.0, "close": 108.0},
            {"time": 1_800_000, "high": 111.0, "low": 89.0, "close": 95.0},
        ]
        result = evaluate(signal(), candles, 1)
        self.assertEqual(result["result"], "TP1+SL")

    def test_stop_has_priority_if_tp1_and_stop_share_same_candle(self):
        candles = [
            {"time": 900_000, "high": 111.0, "low": 89.0, "close": 100.0},
        ]
        result = evaluate(signal(), candles, 1)
        self.assertEqual(result["result"], "SL")

    def test_tp2_after_tp1_remains_a_full_target_result(self):
        candles = [
            {"time": 900_000, "high": 111.0, "low": 99.0, "close": 108.0},
            {"time": 1_800_000, "high": 121.0, "low": 109.0, "close": 119.0},
        ]
        result = evaluate(signal(), candles, 1)
        self.assertEqual(result["result"], "TP2")

    def test_short_tp1_then_stop_is_reported_as_partial_stopout(self):
        candles = [
            {"time": 900_000, "high": 101.0, "low": 89.0, "close": 92.0},
            {"time": 1_800_000, "high": 111.0, "low": 89.0, "close": 105.0},
        ]
        result = evaluate(signal("SHORT"), candles, 1)
        self.assertEqual(result["result"], "TP1+SL")


if __name__ == "__main__":
    unittest.main()
