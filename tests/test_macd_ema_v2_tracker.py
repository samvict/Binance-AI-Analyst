import unittest
from macd_ema_v2_tracker import evaluate_candles, _summary


def row(ts, high, low, close):
    return [str(ts), "100", str(high), str(low), str(close), "1000",
            str(ts + 3_599_999), "0", "0", "0", "0", "0"]


def signal():
    return {
        "direction": "LONG", "signal_time": 3_600_000,
        "entry": 100, "stop_loss": 98,
        "take_profit_1": 104, "take_profit_2": 105,
    }


class MacdEmaV2TrackerTests(unittest.TestCase):
    def test_stop_before_tp1_is_minus_one_r(self):
        out = evaluate_candles(signal(), [row(3_600_000, 101, 97, 99)], now_ms=7_300_000)
        self.assertEqual(out["result"], "SL")
        self.assertEqual(out["realized_r"], -1.0)

    def test_tp1_then_later_stop_is_plus_half_r(self):
        out = evaluate_candles(
            signal(),
            [row(3_600_000, 104, 99, 104), row(7_200_000, 102, 97, 99)],
            now_ms=10_900_000,
        )
        self.assertEqual(out["result"], "TP1_THEN_SL")
        self.assertEqual(out["realized_r"], 0.5)

    def test_tp2_is_2_25_r_with_half_exit_model(self):
        out = evaluate_candles(signal(), [row(3_600_000, 106, 99, 105)], now_ms=7_300_000)
        self.assertEqual(out["result"], "TP2")
        self.assertEqual(out["realized_r"], 2.25)

    def test_same_candle_stop_and_targets_is_stop_first(self):
        out = evaluate_candles(signal(), [row(3_600_000, 106, 97, 101)], now_ms=7_300_000)
        self.assertEqual(out["result"], "SL")
        self.assertEqual(out["realized_r"], -1.0)

    def test_summary_separates_same_venue_from_proxy(self):
        signals = [
            {
                "signal_data_source": "OKX USDT-SWAP 1h",
                "evaluation_source": "OKX USDT-SWAP 1h",
                "outcome": {"status": "RESOLVED", "realized_r": 2.25},
            },
            {
                "signal_data_source": "Binance USD-M Futures REST",
                "evaluation_source": "OKX USDT-SWAP 1h",
                "outcome": {"status": "RESOLVED", "realized_r": -1.0},
            },
        ]
        summary = _summary(signals)
        self.assertEqual(summary["resolved"], 1)
        self.assertEqual(summary["total_r"], 2.25)
        self.assertEqual(summary["proxy_resolved"], 1)
        self.assertEqual(summary["proxy_total_r"], -1.0)

    def test_ignores_signal_candle(self):
        out = evaluate_candles(signal(), [row(0, 106, 97, 101)], now_ms=7_300_000)
        self.assertIsNone(out)


if __name__ == "__main__":
    unittest.main()
