import unittest

from analyst import classify_entry_setup_status


class EntrySetupStatusTests(unittest.TestCase):
    def test_confirmed_setup_is_available(self):
        self.assertEqual(
            classify_entry_setup_status(1, 0, 4, 4, 4),
            ("AVAILABLE", "available"),
        )

    def test_no_aligned_candidates_is_not_a_data_error(self):
        code, message = classify_entry_setup_status(0, 0, 0, 0, 0)
        self.assertEqual(code, "NO_TECHNICAL_CANDIDATES")
        self.assertIn("initial technical filters", message)

    def test_missing_15m_snapshots_is_data_unavailable(self):
        code, message = classify_entry_setup_status(0, 0, 2, 0, 0)
        self.assertEqual(code, "DATA_UNAVAILABLE")
        self.assertIn("15m market data unavailable", message)

    def test_only_unclosed_candles_means_waiting(self):
        code, message = classify_entry_setup_status(0, 0, 2, 2, 0)
        self.assertEqual(code, "WAITING_FOR_CLOSED_15M")
        self.assertIn("closed 15m candle", message)

    def test_watch_candidates_are_not_reported_as_confirmed(self):
        code, message = classify_entry_setup_status(0, 1, 2, 2, 0)
        self.assertEqual(code, "WAITING_FOR_CLOSED_15M")
        self.assertIn("WATCH candidates", message)

    def test_closed_candles_but_no_qualifying_setup_is_no_signal(self):
        code, message = classify_entry_setup_status(0, 0, 2, 2, 2)
        self.assertEqual(code, "NO_SETUP_CONFIRMED")
        self.assertIn("No high-quality setup", message)


if __name__ == "__main__":
    unittest.main()
