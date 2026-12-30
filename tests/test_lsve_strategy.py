import unittest
from lsve_strategy import analyze_lsve, _adx, _stoch_rsi


def candle(ts, o, h, l, c, v=100):
    return [ts, str(o), str(h), str(l), str(c), str(v), str(ts+3_599_999), str(v*10)]


class LsveStrategyTests(unittest.TestCase):
    def base(self):
        rows=[]
        for i in range(230):
            p=100 + (i % 7)*0.03
            rows.append(candle(i*3_600_000, p, p+0.4, p-0.4, p+0.02, 100))
        return rows

    def test_requires_closed_candles_only(self):
        rows=self.base()
        rows[-1][6]=str(9_999_999_999_999)
        result=analyze_lsve(rows, now_ms=9_999_999_999_998)
        self.assertNotEqual(result["status"], "WATCH")

    def test_no_sweep_is_not_a_signal(self):
        result=analyze_lsve(self.base(), now_ms=9_999_999_999_999)
        self.assertEqual(result["status"], "no_liquidity_sweep")

    def test_long_sweep_reclaim_with_confirmations(self):
        rows=self.base()
        prior_low=min(float(x[3]) for x in rows[-21:-1])
        ts=rows[-1][0]+3_600_000
        rows.append(candle(ts, prior_low+0.1, prior_low+0.6, prior_low-1.2, prior_low+0.5, 300))
        ctx={"taker_delta_usdt_sample":10000,"open_interest_change_24h_pct":2,"funding_rate_pct":-0.01,\n             "smart_money":{"order_block":{"direction":"BULLISH","low":99.5,"high":100.5}}}
        result=analyze_lsve(rows, context=ctx, now_ms=ts+3_600_000+1)
        self.assertEqual(result["status"], "WATCH")
        self.assertEqual(result["direction"], "LONG")
        self.assertLess(result["stop_loss"], result["entry"])
        self.assertGreater(result["take_profit_2"], result["take_profit_1"])

    def test_correlated_trend_indicators_count_as_one_group(self):
        rows=self.base()
        prior_low=min(float(x[3]) for x in rows[-21:-1])
        ts=rows[-1][0]+3_600_000
        rows.append(candle(ts,prior_low+0.1,prior_low+0.6,prior_low-1.2,prior_low+0.5,300))
        result=analyze_lsve(rows,context={"volume_profile":{"status":"available","val":99,"vah":101}},
                            now_ms=ts+3_600_001)
        self.assertIn(result["status"],("WATCH","rejected_confirmation"))
        self.assertFalse(result["confirmation_groups"]["trend"])
        self.assertEqual(set(result["confirmation_groups"]), {
            "liquidity_structure","trend","volume_profile","momentum_volatility","derivatives_positioning"
        })

    def test_missing_derivatives_and_smart_money_are_neutral(self):
        rows=self.base()
        prior_low=min(float(x[3]) for x in rows[-21:-1])
        ts=rows[-1][0]+3_600_000
        rows.append(candle(ts,prior_low+0.1,prior_low+0.6,prior_low-1.2,prior_low+0.5,300))
        result=analyze_lsve(rows,context={},now_ms=ts+3_600_001)
        self.assertFalse(result["confirmation_groups"]["derivatives_positioning"])
        self.assertFalse(result["confirmation_groups"]["liquidity_structure"])

    def test_adx_and_stoch_rsi_are_calculated(self):
        candles=[{"high":100+i*1.2,"low":99+i*1.2,"close":99.8+i*1.2} for i in range(80)]
        self.assertGreater(_adx(candles),18)
        self.assertIsNotNone(_stoch_rsi([100+i+(i%3)*0.2 for i in range(80)]))


if __name__ == "__main__":
    unittest.main()
