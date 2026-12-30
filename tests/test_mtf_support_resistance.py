import time
import unittest

from analyst import calculate_mtf_support_resistance


def candle(ts, low=101.0, high=102.0, close=101.5, duration=86_400_000):
    return [str(ts), str(close), str(high), str(low), str(close), "1000", str(ts + duration - 1)]


class MultiTimeframeSupportResistanceTests(unittest.TestCase):
    def setUp(self):
        self.hourly = [candle(i * 3_600_000, 99, 102, 101, 3_600_000) for i in range(220)]

    def test_rejects_short_hourly_aggregate_as_daily_history(self):
        result = calculate_mtf_support_resistance(self.hourly, 100.1)
        self.assertEqual(result["status"], "insufficient_history")
        self.assertEqual(result["daily_candles"], 10)
        self.assertEqual(result["levels"], [])

    def test_futures_without_native_frames_never_falls_back_to_hourly_aggregates(self):
        long_hourly = [candle(i * 3_600_000, 99, 102, 101, 3_600_000) for i in range(1000)]
        result = calculate_mtf_support_resistance(
            long_hourly, 100.1, daily_rows=[], four_hour_rows=[]
        )
        self.assertEqual(result["status"], "insufficient_history")
        self.assertEqual(result["daily_candles"], 0)
        self.assertEqual(result["four_hour_candles"], 0)
        self.assertEqual(result["levels"], [])

    def test_requires_thirty_native_daily_and_four_hour_candles(self):
        now = int(time.time() * 1000)
        daily = [candle(now - (40-i) * 86_400_000, 101, 103, 102) for i in range(40)]
        four_hour = [candle(now - (40-i) * 14_400_000, 101, 103, 102, 14_400_000) for i in range(40)]
        result = calculate_mtf_support_resistance(self.hourly, 100.1, daily, four_hour)
        self.assertEqual(result["status"], "available")
        self.assertEqual(result["daily_source"], "native 1D candles")
        self.assertEqual(result["four_hour_source"], "native 4H candles")
        self.assertEqual(result["daily_candles"], 40)

    def test_rejects_insufficient_native_daily_history(self):
        now = int(time.time() * 1000)
        daily = [candle(now - (29-i) * 86_400_000, 101, 103, 102) for i in range(29)]
        four_hour = [candle(now - (40-i) * 14_400_000, 101, 103, 102, 14_400_000) for i in range(40)]
        result = calculate_mtf_support_resistance(self.hourly, 100.1, daily, four_hour)
        self.assertEqual(result["status"], "insufficient_history")
        self.assertEqual(result["daily_candles"], 29)


if __name__ == "__main__":
    unittest.main()
