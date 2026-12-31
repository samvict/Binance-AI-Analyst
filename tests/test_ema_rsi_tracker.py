import unittest
from ema_rsi_tracker import _summary,evaluate_candles

def row(open_ms,high,low,close):
    return [str(open_ms),str(close),str(high),str(low),str(close),"1000",str(open_ms+3599999)]

class EmaRsiTrackerTests(unittest.TestCase):
    def setUp(self):
        self.signal={"direction":"LONG","signal_time":0,"entry":100.0,"stop_loss":99.0,"take_profit_1":101.5,"take_profit_2":102.5}
    def test_stop_first_same_candle(self):
        r=evaluate_candles(self.signal,[row(1,102,98,100)])
        self.assertEqual(r["result"],"SL");self.assertEqual(r["realized_r"],-1.0)
    def test_tp2_weighted_two_r(self):
        r=evaluate_candles(self.signal,[row(1,103,100,102.8)])
        self.assertEqual(r["result"],"TP2");self.assertEqual(r["realized_r"],2.0)
    def test_tp1_then_stop_quarter_r(self):
        r=evaluate_candles(self.signal,[row(1,102,100,101.7),row(3600001,101,98.5,99)])
        self.assertEqual(r["result"],"TP1_THEN_SL");self.assertEqual(r["realized_r"],.25)
    def test_native_proxy_and_directions_separate(self):
        signals=[
            {"direction":"LONG","signal_data_source":"OKX USDT-SWAP 1h","evaluation_source":"OKX USDT-SWAP 1h","outcome":{"status":"RESOLVED","realized_r":1}},
            {"direction":"SHORT","signal_data_source":"Binance USD-M","evaluation_source":"Bitget USDT-FUTURES 1h","outcome":{"status":"RESOLVED","realized_r":-1}}]
        s=_summary(signals)
        self.assertEqual(s["by_direction"]["LONG"]["resolved"],1)
        self.assertEqual(s["by_direction"]["SHORT"]["resolved"],0)
        self.assertEqual(s["proxy_by_direction"]["SHORT"]["resolved"],1)

if __name__=="__main__":unittest.main()
