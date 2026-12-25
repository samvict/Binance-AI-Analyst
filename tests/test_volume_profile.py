import time
import unittest

from volume_profile import analyze_volume_profile


def rows_from_candles(candles):
    start = int(time.time() * 1000) - (len(candles) + 3) * 3600000
    rows = []
    for i, (low, high, close, volume) in enumerate(candles):
        ts = start + i * 3600000
        rows.append([str(ts), str(close), str(high), str(low), str(close),
                     str(volume), str(ts + 3599999)])
    return rows


class VolumeProfileTests(unittest.TestCase):
    def test_returns_ordered_value_area_and_vwap(self):
        candles = []
        for i in range(40):
            low = 100 + (i % 5)
            high = low + 2
            close = low + 1
            volume = 1000 if i % 5 == 2 else 100
            candles.append((low, high, close, volume))
        result = analyze_volume_profile(rows_from_candles(candles))
        self.assertEqual(result["status"], "available")
        self.assertLessEqual(result["val"], result["poc"])
        self.assertLessEqual(result["poc"], result["vah"])
        self.assertGreater(result["vwap"], 0)
        self.assertIn("approximate", result["note"])

    def test_insufficient_history_is_reported(self):
        result = analyze_volume_profile(rows_from_candles([(100, 101, 100.5, 10)] * 5))
        self.assertEqual(result["status"], "insufficient_history")

    def test_invalid_bin_count_is_rejected(self):
        with self.assertRaises(ValueError):
            analyze_volume_profile([], bins=2)


if __name__ == "__main__":
    unittest.main()
