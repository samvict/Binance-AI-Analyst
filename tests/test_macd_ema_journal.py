import unittest

from macd_ema_tracker import evaluate_candles


def setup():
    return {
        "symbol": "BTCUSDT",
        "direction": "LONG",
        "signal_time": 1_700_000_000_000,
        "entry": 100,
        "stop_loss": 98,
        "take_profit_1": 103,
        "take_profit_2": 105,
    }


def candle(open_time, high, low, close):
    return [
        open_time, 100, high, low, close, 0,
        open_time + 3_599_999, 0, 0, 0, 0, 0,
    ]


class MacdEmaJournalTests(unittest.TestCase):
    def test_no_closed_candles_keeps_setup_unresolved(self):
        result = evaluate_candles(setup(), [], now_ms=1_800_000_000_000)
        self.assertIsNone(result)

    def test_tp1_then_stop_is_partial_win(self):
        signal = setup()
        rows = [
            candle(signal["signal_time"] + 3_600_000, 104, 99, 102),
            candle(signal["signal_time"] + 7_200_000, 102, 97, 99),
        ]
        result = evaluate_candles(signal, rows, now_ms=1_800_000_000_000)
        self.assertEqual(result["result"], "TP1_THEN_SL")
        self.assertEqual(result["realized_r"], 0.25)

    def test_same_candle_stop_and_target_is_stop_first(self):
        signal = setup()
        rows = [candle(signal["signal_time"] + 3_600_000, 104, 97, 101)]
        result = evaluate_candles(signal, rows, now_ms=1_800_000_000_000)
        self.assertEqual(result["result"], "SL")
        self.assertEqual(result["realized_r"], -1.0)

    def test_tp2_resolves_two_half_position_targets(self):
        signal = setup()
        rows = [candle(signal["signal_time"] + 3_600_000, 106, 99, 105)]
        result = evaluate_candles(signal, rows, now_ms=1_800_000_000_000)
        self.assertEqual(result["result"], "TP2")
        self.assertEqual(result["realized_r"], 2.0)


if __name__ == "__main__":
    unittest.main()
