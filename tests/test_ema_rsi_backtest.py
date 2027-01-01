import unittest
from ema_rsi_backtest import metrics, _btc_follow_at, _daily_atr_from_hourly, _post_stop_followthrough, _post_stop_summary
class EmaRsiBacktestTests(unittest.TestCase):
    def test_net_r_metrics(self):
        r=metrics([{"net_r":2.0},{"net_r":-1.0},{"net_r":.5},{"net_r":-.25}])
        self.assertEqual(r["trades"],4);self.assertEqual(r["wins"],2);self.assertEqual(r["losses"],2)
        self.assertEqual(r["total_r"],1.25);self.assertEqual(r["win_rate_pct"],50.0)
        self.assertGreater(r["max_drawdown_r"],0)
    def test_empty_metrics(self):
        r=metrics([]);self.assertEqual(r["trades"],0);self.assertIsNone(r["win_rate_pct"]);self.assertEqual(r["total_r"],0.0)
    def test_daily_atr_uses_only_completed_utc_days(self):
        rows=[]
        for day in range(17):
            for hour in range(24):
                ts=(day*24+hour)*3600000
                price=100.0+day
                rows.append([str(ts),str(price),str(price+2),str(price-2),str(price+0.1),"1000",str(ts+3599999)])
        # Index is in UTC day 16: that unfinished day must not enter daily ATR.
        value=_daily_atr_from_hourly(rows,16*24+12,14)
        self.assertIsNotNone(value)
        self.assertAlmostEqual(value,4.0,places=6)

    def test_post_stop_followthrough_detects_trend_resumption(self):
        rows=[]
        prices=[100,99,98]+[99+i*0.5 for i in range(27)]
        for i,p in enumerate(prices):
            rows.append([str(i*3600000),str(p),str(p+0.5),str(p-0.5),str(p),"1000",str(i*3600000+3599999)])
        result=_post_stop_followthrough("LONG",100,2,rows,2)
        self.assertTrue(result["reached_1_5r_24h"])
        self.assertTrue(result["reached_2_5r_24h"])
        self.assertGreaterEqual(result["mfe_24h_r"],2.5)

    def test_post_stop_followthrough_short_uses_downside_move(self):
        rows=[]
        prices=[100,101,102,101,99,97,95,94]+[94-i*0.1 for i in range(24)]
        for i,p in enumerate(prices):
            rows.append([str(i*3600000),str(p),str(p+0.5),str(p-0.5),str(p),"1000",str(i*3600000+3599999)])
        result=_post_stop_followthrough("SHORT",100,2,rows,2)
        self.assertTrue(result["reached_1_5r_24h"])
        self.assertTrue(result["reached_2_5r_24h"])
        self.assertLess(result["mfe_24h_r"],10.0)

    def test_post_stop_incomplete_horizon_is_not_a_failure(self):
        rows=[]
        for i,p in enumerate([100,99,98,99,100,101,102,103]):
            rows.append([str(i*3600000),str(p),str(p+0.5),str(p-0.5),str(p),"1000",str(i*3600000+3599999)])
        result=_post_stop_followthrough("LONG",100,2,rows,2)
        self.assertEqual(result["observed_bars_24h"],5)
        self.assertIsNone(result["reached_1_5r_24h"])
        self.assertIsNone(result["reached_2_5r_24h"])

    def test_post_stop_summary_reports_coverage(self):
        trades=[
            {"direction":"LONG","exit_reason":"SL","post_stop_followthrough":{"reached_1_5r_24h":True,"reached_2_5r_24h":False}},
            {"direction":"SHORT","exit_reason":"SL","post_stop_followthrough":{"reached_1_5r_24h":None,"reached_2_5r_24h":None}},
        ]
        summary=_post_stop_summary(trades)
        self.assertEqual(summary["ALL"]["stop_exits"],2)
        self.assertEqual(summary["ALL"]["windows"]["24h"]["complete_observations"],1)
        self.assertEqual(summary["ALL"]["windows"]["24h"]["incomplete_observations"],1)
        self.assertEqual(summary["ALL"]["windows"]["24h"]["reached_1_5r_pct"],100.0)

    def test_btc_lagged_follower_is_detected(self):
        btc_returns={}; btc_prices=[100.0]
        coin_prices=[80.0]
        for i in range(1,240):
            ret=((i*37)%101-50)/10000.0
            btc_returns[i*3600000]=ret
            btc_prices.append(btc_prices[-1]*(1+ret))
            coin_ret=btc_returns.get((i-1)*3600000,ret)
            coin_prices.append(coin_prices[-1]*(1+coin_ret))
        def rows(prices):
            result=[]
            for i,p in enumerate(prices):
                result.append([str(i*3600000),str(p),str(p*1.002),str(p*.998),str(p),"1000",str(i*3600000+3599999)])
            return result
        result=_btc_follow_at(rows(coin_prices),btc_returns,239)
        self.assertEqual(result["status"],"available")
        self.assertEqual(result["best_follow_lag_hours"],1)
        self.assertTrue(result["lagged_follower"])

if __name__=="__main__":unittest.main()
