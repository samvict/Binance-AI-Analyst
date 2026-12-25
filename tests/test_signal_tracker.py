import unittest

from signal_tracker import evaluate


class SignalTrackerEvaluationTests(unittest.TestCase):
    def setUp(self):
        self.signal = {
            "signal_time": 0,
            "direction": "LONG",
            "entry_reference": 100.0,
            "stop_loss": 95.0,
            "take_profit_1": 105.0,
            "take_profit_2": 110.0,
        }

    def candle(self, time_ms, high, low, close=100.0):
        return {"time": time_ms, "high": high, "low": low, "close": close}

    def test_stop_before_tp1_is_full_stop(self):
        result = evaluate(self.signal, [self.candle(0, 102, 94)], 1)
        self.assertEqual(result["result"], "SL")
        self.assertEqual(result["realized_gross_r"], -1.0)

    def test_tp1_then_later_stop_is_partial_stop_not_full_win(self):
        result = evaluate(
            self.signal,
            [self.candle(0, 106, 99), self.candle(900_000, 103, 94)],
            1,
        )
        self.assertEqual(result["result"], "TP1_SL")
        self.assertEqual(result["realized_gross_r"], 0.0)

    def test_tp2_is_full_staged_target(self):
        result = evaluate(self.signal, [self.candle(0, 111, 99)], 1)
        self.assertEqual(result["result"], "TP2")
        self.assertEqual(result["realized_gross_r"], 1.5)

    def test_tp1_without_stop_is_partial_target(self):
        result = evaluate(
            self.signal,
            [self.candle(0, 106, 99), self.candle(900_000, 107, 101)],
            1,
        )
        self.assertEqual(result["result"], "TP1")
        self.assertEqual(result["realized_gross_r"], 0.5)


if __name__ == "__main__":
    unittest.main()
