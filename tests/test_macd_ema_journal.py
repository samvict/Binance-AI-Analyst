import unittest
from datetime import datetime, timezone
from macd_ema_journal import update_journal


def setup():
    return {
        "symbol": "BTCUSDT", "direction": "LONG", "status": "WATCH",
        "candle_open_time": 1_700_000_000_000,
        "entry": 100, "stop_loss": 98, "take_profit_1": 103,
        "take_profit_2": 105, "data_source": "test",
    }


def candle(open_time, high, low, close):
    return {
        "symbol": "BTCUSDT", "candle_open_time": open_time,
        "candle_close_time": open_time + 3_599_999,
        "kline_data_source": "test",
        "last_candle": {"high": high, "low": low, "close": close},
    }


class MacdEmaJournalTests(unittest.TestCase):
    def test_adds_setup_without_resolving_entry_candle(self):
        journal = {"setups": []}
        result = update_journal(journal, [setup()], [candle(1_700_000_000_000, 110, 90, 100)])
        self.assertEqual(result["open"], 1)
        self.assertEqual(result["resolved"], 0)

    def test_tp1_then_stop_is_partial_win(self):
        journal = {"setups": []}
        update_journal(journal, [setup()], [])
        later = candle(1_700_000_000_000 + 3_600_000, 104, 99, 102)
        update_journal(journal, [], [later])
        self.assertTrue(journal["setups"][0]["tp1_hit"])
        later2 = candle(1_700_000_000_000 + 7_200_000, 102, 97, 99)
        result = update_journal(journal, [], [later2])
        self.assertEqual(journal["setups"][0]["status"], "SL_AFTER_TP1")
        self.assertEqual(journal["setups"][0]["result_r"], 0.25)
        self.assertEqual(result["resolved"], 1)

    def test_same_candle_stop_and_target_is_stop_first(self):
        journal = {"setups": []}
        update_journal(journal, [setup()], [])
        later = candle(1_700_000_000_000 + 3_600_000, 104, 97, 101)
        update_journal(journal, [], [later])
        self.assertEqual(journal["setups"][0]["status"], "SL")
        self.assertEqual(journal["setups"][0]["result_r"], -1.0)

    def test_tp2_resolves_two_half_position_targets(self):
        journal = {"setups": []}
        update_journal(journal, [setup()], [])
        later = candle(1_700_000_000_000 + 3_600_000, 106, 99, 105)
        update_journal(journal, [], [later])
        self.assertEqual(journal["setups"][0]["status"], "TP2")
        self.assertEqual(journal["setups"][0]["result_r"], 2.0)


if __name__ == "__main__":
    unittest.main()
