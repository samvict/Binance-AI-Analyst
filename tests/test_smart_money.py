import time
import unittest

from smart_money import analyze_smart_money


def rows_from_candles(candles):
    start = int(time.time() * 1000) - (len(candles) + 3) * 3600000
    rows = []
    for i, c in enumerate(candles):
        ts = start + i * 3600000
        rows.append([str(ts), str(c[0]), str(c[1]), str(c[2]), str(c[3]),
                     str(c[4]), str(ts + 3599999), "0", "0", "0", "0", "0"])
    return rows


class SmartMoneyTests(unittest.TestCase):
    def test_insufficient_history_is_neutral(self):
        self.assertEqual(analyze_smart_money(rows_from_candles([(1, 2, .5, 1.5, 10)] * 10))["status"],
                         "insufficient_history")

    def test_reports_structure_fields_without_claiming_institutional_flow(self):
        candles = []
        price = 100.0
        for i in range(80):
            op = price
            price += (0.4 if i % 8 < 5 else -0.3)
            candles.append((op, max(op, price) + 0.8, min(op, price) - 0.8, price, 1000))
        result = analyze_smart_money(rows_from_candles(candles))
        self.assertIn(result["status"], ("available", "insufficient_swings"))
        if result["status"] == "available":
            self.assertIn("structure", result)
            self.assertIn("events", result)
            self.assertIn("institutional orders", result["method_note"])


if __name__ == '__main__':
    unittest.main()
