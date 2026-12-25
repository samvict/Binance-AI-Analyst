import unittest
from datetime import datetime, timezone

from runner import should_dispatch


def stamp(seconds):
    return datetime.fromtimestamp(seconds, tz=timezone.utc).isoformat().replace("+00:00", "Z")


class ExternalWatchdogDecisionTests(unittest.TestCase):
    def test_active_main_scan_prevents_duplicate_dispatch(self):
        runs = [{"head_branch": "main", "status": "in_progress", "created_at": stamp(100)}]
        self.assertEqual(should_dispatch(runs, now_epoch=1000), (False, "A main-branch market scan is already queued or running."))

    def test_recent_main_scan_prevents_dispatch(self):
        runs = [{"head_branch": "main", "status": "completed", "created_at": stamp(700)}]
        should, reason = should_dispatch(runs, now_epoch=1000, max_age_seconds=480)
        self.assertFalse(should)
        self.assertIn("recent", reason)

    def test_stale_main_scan_triggers_recovery(self):
        runs = [{"head_branch": "main", "status": "completed", "created_at": stamp(100)}]
        should, reason = should_dispatch(runs, now_epoch=1000, max_age_seconds=480)
        self.assertTrue(should)
        self.assertIn("stale", reason)

    def test_no_main_scan_triggers_recovery_even_if_other_branch_has_runs(self):
        runs = [{"head_branch": "feature/test", "status": "completed", "created_at": stamp(990)}]
        should, reason = should_dispatch(runs, now_epoch=1000)
        self.assertTrue(should)
        self.assertIn("No main-branch", reason)

    def test_queued_main_scan_prevents_duplicate_dispatch(self):
        runs = [{"head_branch": "main", "status": "queued", "created_at": stamp(100)}]
        self.assertFalse(should_dispatch(runs, now_epoch=1000)[0])


if __name__ == "__main__":
    unittest.main()
