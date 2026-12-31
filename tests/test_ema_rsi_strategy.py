import unittest
from ema_rsi_strategy import analyze_ema_rsi, btc_follow_metrics

def rows_for(closes):
    rows=[]
    for i,c in enumerate(closes):
        o=c*0.999
        rows.append([str(i*3600000),str(o),str(max(o,c)*1.002),str(min(o,c)*0.998),
            str(c),"1000",str(i*3600000+3599999)])
    return rows

class EmaRsiStrategyTests(unittest.TestCase):
    def test_long_alignment_and_rising_rsi(self):
        c=[100+i*.03+((i%5)-2)*.12 for i in range(240)];c[-1]=c[-2]+.8
        r=analyze_ema_rsi(rows_for(c))
        self.assertEqual(r["status"],"WATCH");self.assertEqual(r["direction"],"LONG")
        self.assertGreater(r["entry"],r["ema20"]);self.assertGreater(r["entry"],r["ema50"]);self.assertGreater(r["entry"],r["ema200"])
    def test_short_alignment_and_falling_rsi(self):
        c=[200-i*.03-((i%5)-2)*.12 for i in range(240)];c[-1]=c[-2]-.8
        r=analyze_ema_rsi(rows_for(c))
        self.assertEqual(r["status"],"WATCH");self.assertEqual(r["direction"],"SHORT")
        self.assertLess(r["entry"],r["ema20"]);self.assertLess(r["entry"],r["ema50"]);self.assertLess(r["entry"],r["ema200"])
    def test_ema_order_is_diagnostic_not_filter(self):
        c=[100+i*.03+((i%5)-2)*.12 for i in range(240)];c[-1]=c[-2]+.8
        r=analyze_ema_rsi(rows_for(c));self.assertEqual(r["status"],"WATCH")
        self.assertIn("ema_stack_aligned",r["diagnostics"])
    def test_open_candle_is_excluded(self):
        rows=rows_for([100+i*.02 for i in range(220)])
        r=analyze_ema_rsi(rows,now_ms=int(rows[-1][6]));self.assertEqual(r["candles"],219)
    def test_btc_follow_metrics_detects_aligned_series(self):
        c=[100+i*.1+((i%7)-3)*.03 for i in range(240)]
        btc=[200+i*.08+((i%7)-3)*.02 for i in range(240)]
        result=btc_follow_metrics(rows_for(c),rows_for(btc))
        self.assertEqual(result["status"],"available")
        self.assertGreater(result["correlation_0h"],0.8)
        self.assertIn("best_follow_lag_hours",result)
    def test_analyze_passes_normalized_candles_to_btc_metrics(self):
        c=[100+i*.1+((i%7)-3)*.03 for i in range(240)]
        btc=[200+i*.08+((i%7)-3)*.02 for i in range(240)]
        result=analyze_ema_rsi(rows_for(c),btc_rows=rows_for(btc))
        self.assertIn(result["btc_follow"]["status"],("available","insufficient_history"))
        self.assertNotEqual(result["btc_follow"].get("reason"),"BTC or asset candles missing")

    def test_missing_btc_is_not_fabricated(self):
        r=analyze_ema_rsi(rows_for([100+i*.03+((i%5)-2)*.12 for i in range(240)]))
        self.assertEqual(r["btc_follow"]["status"],"unavailable")
    def test_insufficient_history(self):
        r=analyze_ema_rsi(rows_for([100+i for i in range(199)]))
        self.assertEqual(r["status"],"insufficient_history")

if __name__=="__main__":unittest.main()
