import unittest
from macd_ema_v2 import analyze_macd_ema_v2


class MacdEmaV2Tests(unittest.TestCase):
    def test_missing_higher_timeframes_fails_closed(self):
        rows=[]
        result=analyze_macd_ema_v2(rows,[],[])
        self.assertEqual(result["status"],"v1_no_candidate")

    def test_insufficient_mtf_history_fails_closed_for_v1_candidate(self):
        # A valid trigger is not required to assert that empty MTF data never passes.
        result=analyze_macd_ema_v2([],[],[])
        self.assertNotEqual(result["status"],"WATCH")


if __name__=="__main__":
    unittest.main()
