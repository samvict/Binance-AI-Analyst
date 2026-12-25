import unittest

from analyst import classify_entry_setups_status


class EntrySetupStatusTests(unittest.TestCase):
    def test_reports_data_unavailable_when_all_aligned_candidates_lack_15m(self):
        diagnostics = {
            "aligned_candidates": 3,
            "15m_feed": {"snapshots_received": 0},
        }
        status = classify_entry_setups_status(diagnostics, 0)
        self.assertTrue(status.startswith("DATA_UNAVAILABLE:"))
        self.assertIn("3 aligned candidates", status)

    def test_reports_partial_data_when_some_candidates_lack_15m(self):
        diagnostics = {
            "aligned_candidates": 3,
            "15m_feed": {"snapshots_received": 2},
        }
        status = classify_entry_setups_status(diagnostics, 0)
        self.assertTrue(status.startswith("PARTIAL_DATA:"))
        self.assertIn("1 of 3", status)

    def test_partial_feed_is_visible_even_when_some_setups_exist(self):
        diagnostics = {
            "aligned_candidates": 3,
            "snapshots_received": 2,
            "15m_feed": {"snapshots_received": 2},
        }
        status = classify_entry_setups_status(diagnostics, 1)
        self.assertTrue(status.startswith("PARTIAL_DATA_WITH_SETUPS:"))
        self.assertIn("1 of 3", status)

    def test_reports_available_when_setup_exists_and_all_candidates_have_15m(self):
        diagnostics = {
            "aligned_candidates": 3,
            "15m_feed": {"snapshots_received": 3},
        }
        self.assertEqual(
            classify_entry_setups_status(diagnostics, 1),
            "available",
        )

    def test_reports_no_aligned_candidates_separately(self):
        self.assertIn(
            "No aligned technical candidates",
            classify_entry_setups_status({"aligned_candidates": 0}, 0),
        )

    def test_reports_rule_rejection_only_when_data_was_available(self):
        diagnostics = {
            "aligned_candidates": 2,
            "15m_feed": {"snapshots_received": 2},
        }
        self.assertEqual(
            classify_entry_setups_status(diagnostics, 0),
            "No high-quality setup confirmed by current rules",
        )


if __name__ == "__main__":
    unittest.main()
