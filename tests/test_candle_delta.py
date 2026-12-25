import time
import unittest

from candle_delta import analyze_candle_delta


def make_rows(count=12, taker_fraction=0.65, price_start=100):
    now = int(time.time() * 1000)
    rows = []
    for i in range(count):
        open_time = now - (count - i + 2) * 3600000
        base_volume = 10.0
        quote_volume = 1000.0
        taker_base = base_volume * taker_fraction
        taker_quote = quote_volume * taker_fraction
        close = price_start + i
        rows.append([
            str(open_time), str(close - .5), str(close + 1), str(close - 1),
            str(close), str(base_volume), str(open_time + 3599999),
            str(quote_volume), "100", str(taker_base), str(taker_quote), "0"
        ])
    return rows


class CandleDeltaTests(unittest.TestCase):
    def test_positive_delta_and_buy_dominance(self):
        result = analyze_candle_delta(make_rows(taker_fraction=.7))
        self.assertEqual(result["status"], "available")
        self.assertGreater(result["delta_usdt"], 0)
        self.assertGreater(result["buy_volume_usdt_estimate"], result["sell_volume_usdt_estimate"])

    def test_negative_delta_with_rising_price_flags_bearish_divergence(self):
        result = analyze_candle_delta(make_rows(taker_fraction=.3))
        self.assertEqual(result["divergence_hint"], "bearish_delta_divergence")
        self.assertLess(result["delta_usdt"], 0)

    def test_insufficient_history(self):
        result = analyze_candle_delta(make_rows(count=3))
        self.assertEqual(result["status"], "insufficient_history")

    def test_open_candle_is_excluded(self):
        rows = make_rows(count=6)
        rows[-1][6] = str(int(time.time() * 1000) + 3600000)
        result = analyze_candle_delta(rows)
        self.assertEqual(result["candles"], 5)


if __name__ == "__main__":
    unittest.main()
