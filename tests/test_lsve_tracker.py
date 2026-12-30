import unittest
from lsve_tracker import evaluate_candles


def row(ts, high, low, close):
    return [str(ts),"100",str(high),str(low),str(close),"1000",str(ts+3_599_999)]


def signal():
    return {"direction":"LONG","signal_time":3_600_000,"entry":100,
            "stop_loss":98,"take_profit_1":103,"take_profit_2":105}


class LsveTrackerTests(unittest.TestCase):
    def test_stop_first_on_ambiguous_candle(self):
        out=evaluate_candles(signal(),[row(3_600_000,106,97,101)],now_ms=7_300_000)
        self.assertEqual(out["result"],"SL")
        self.assertEqual(out["realized_r"],-1.0)

    def test_tp2_uses_half_exit_model(self):
        out=evaluate_candles(signal(),[row(3_600_000,106,99,105)],now_ms=7_300_000)
        self.assertEqual(out["result"],"TP2")
        self.assertEqual(out["realized_r"],2.0)

    def test_ignores_signal_candle(self):
        out=evaluate_candles(signal(),[row(0,106,97,101)],now_ms=7_300_000)
        self.assertIsNone(out)


if __name__=="__main__":unittest.main()
