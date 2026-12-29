import time
import unittest
from unittest.mock import patch
import alternative_futures_klines as alt
def make_candles(count=220,now_ms=None):
    now_ms=int(now_ms if now_ms is not None else time.time()*1000); last=(now_ms//alt.HOUR_MS)*alt.HOUR_MS-alt.HOUR_MS
    return [{"open_time":last-(count-1-i)*alt.HOUR_MS,"open":"100","high":"102","low":"99","close":"101","volume":"1000"} for i in range(count)]
class AlternativeFuturesKlinesTests(unittest.TestCase):
    def test_normalizes_closed_recent_candles(self):
        now=int(time.time()*1000); rows=alt._to_binance_rows(make_candles(now_ms=now),now_ms=now)
        self.assertEqual(len(rows),220); self.assertEqual(len(rows[-1]),12); self.assertLess(int(rows[-1][6]),now)
    def test_rejects_stale_history(self):
        now=int(time.time()*1000); self.assertEqual(alt._to_binance_rows(make_candles(now_ms=now-10*alt.HOUR_MS),now_ms=now),[])
    def test_rejects_invalid_ohlc(self):
        now=int(time.time()*1000); c=make_candles(1,now)[0]; c["high"]="90"
        self.assertEqual(alt._to_binance_rows([c],now_ms=now),[])
    def test_fallback_selects_first_valid_provider(self):
        rows=[["0","100","102","99","101","1000","3599999","0","0","0","0","0"]]*200
        with patch.object(alt,"_PROVIDERS",(("OKX",lambda s:[]),("Bitget",lambda s:rows),("Gate",lambda s:rows))):
            with patch.object(alt,"_to_binance_rows",return_value=rows):
                symbol,candles,source,errors=alt._fetch_one("BTCUSDT")
        self.assertEqual(symbol,"BTCUSDT"); self.assertEqual(source,"Bitget"); self.assertEqual(len(candles),200)
    def test_empty_input(self):
        c,s,d=alt.fetch_alternative_futures_klines([])
        self.assertEqual(c,{}); self.assertEqual(s,{}); self.assertEqual(d["requested"],0)
if __name__=="__main__": unittest.main()
