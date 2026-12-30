import unittest
from macd_ema_tracker import evaluate_candles, _summary

def row(ts,high,low,close):
    return [str(ts),"100",str(high),str(low),str(close),"1000",str(ts+3_599_999),"0","0","0","0","0"]

def signal():
    return {"direction":"LONG","signal_time":3_600_000,"entry":100,"stop_loss":98,"take_profit_1":103,"take_profit_2":105}

class MacdEmaTrackerTests(unittest.TestCase):
    def test_stop_before_tp1_is_minus_one_r(self):
        out=evaluate_candles(signal(),[row(3_600_000,101,97,99)],now_ms=7_300_000)
        self.assertEqual(out["result"],"SL"); self.assertEqual(out["realized_r"],-1.0)
    def test_tp1_then_later_stop_is_plus_quarter_r(self):
        out=evaluate_candles(signal(),[row(3_600_000,104,99,103),row(7_200_000,102,97,99)],now_ms=10_900_000)
        self.assertEqual(out["result"],"TP1_THEN_SL"); self.assertEqual(out["realized_r"],0.25)
    def test_tp2_is_two_r_with_half_exit_model(self):
        out=evaluate_candles(signal(),[row(3_600_000,106,99,105)],now_ms=7_300_000)
        self.assertEqual(out["result"],"TP2"); self.assertEqual(out["realized_r"],2.0)
    def test_same_candle_stop_and_target_is_stop_first(self):
        out=evaluate_candles(signal(),[row(3_600_000,106,97,101)],now_ms=7_300_000)
        self.assertEqual(out["result"],"SL"); self.assertEqual(out["realized_r"],-1.0)

    def test_summary_separates_same_venue_from_external_proxy(self):
        signals = [
            {
                "signal_data_source": "OKX USDT-SWAP 1h",
                "evaluation_source": "OKX USDT-SWAP 1h",
                "outcome": {"status": "RESOLVED", "realized_r": 2.0},
            },
            {
                "signal_data_source": "Binance USD-M Futures REST",
                "evaluation_source": "OKX USDT-SWAP 1h",
                "outcome": {"status": "RESOLVED", "realized_r": -1.0},
            },
        ]
        summary = _summary(signals)
        self.assertEqual(summary["resolved"], 1)
        self.assertEqual(summary["total_r"], 2.0)
        self.assertEqual(summary["proxy_resolved"], 1)
        self.assertEqual(summary["proxy_total_r"], -1.0)

    def test_ignores_signal_candle(self):
        out=evaluate_candles(signal(),[row(0,106,97,101)],now_ms=7_300_000)
        self.assertIsNone(out)

if __name__=="__main__": unittest.main()


class TelegramApiResilienceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import os
        os.environ.setdefault("TELEGRAM_BOT_TOKEN", "test-token")
        os.environ.setdefault("TELEGRAM_CHAT_ID", "12345")
        import telegram_commands
        cls.telegram_commands = telegram_commands

    def test_get_updates_retries_transient_connection_resets(self):
        from unittest.mock import patch, MagicMock
        from urllib.error import URLError
        import time
        def response():
            ctx = MagicMock()
            ctx.__enter__.return_value.read.return_value = b'{"ok": true, "result": []}'
            return ctx
        with patch("telegram_commands.time.sleep"), patch("telegram_commands.urllib.request.urlopen", side_effect=[URLError("reset"), URLError("reset"), response()]) as urlopen:
            result = self.telegram_commands.api("getUpdates", {"offset": 0})
        self.assertEqual(result, [])
        self.assertEqual(urlopen.call_count, 3)

    def test_send_message_is_not_retried_to_avoid_duplicate_replies(self):
        from unittest.mock import patch
        from urllib.error import URLError
        with patch("telegram_commands.urllib.request.urlopen", side_effect=URLError("reset")) as urlopen:
            with self.assertRaises(URLError):
                self.telegram_commands.api("sendMessage", {"chat_id": "123", "text": "test"})
        self.assertEqual(urlopen.call_count, 1)
