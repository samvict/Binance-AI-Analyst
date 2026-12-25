import unittest
from unittest.mock import Mock, patch

from analyst import (\n    latest_closed_kline, futures_15m_snapshot, futures_archive_klines_batch,\n)


class FuturesClosedKlineTests(unittest.TestCase):
    def row(self, open_time, close_time, close="101"):
        return [str(open_time), "100", "102", "99", close, "12", str(close_time)]

    def test_selects_newest_fully_closed_candle(self):
        rows = [
            self.row(0, 899999),
            self.row(900000, 1799999),
            self.row(1800000, 2699999),
        ]
        result = latest_closed_kline(rows, now_ms=2700000)
        self.assertEqual(int(result[0]), 1800000)

    def test_excludes_current_unclosed_candle(self):
        rows = [self.row(0, 899999), self.row(900000, 1799999)]
        result = latest_closed_kline(rows, now_ms=1799999)
        self.assertEqual(int(result[0]), 0)

    def test_returns_none_when_no_candle_is_closed(self):
        self.assertIsNone(latest_closed_kline([self.row(900000, 1799999)], now_ms=1000000))

    def test_ignores_malformed_rows(self):
        self.assertEqual(latest_closed_kline([["bad"], self.row(0, 899999)], now_ms=900000)[0], "0")

    def test_empty_snapshot_request_returns_diagnostics_without_network(self):
        snapshots, diagnostics = futures_15m_snapshot([], include_diagnostics=True)
        self.assertEqual(snapshots, {})
        self.assertEqual(diagnostics["requested"], 0)
        self.assertEqual(diagnostics["rest_received"], 0)
        self.assertEqual(diagnostics["websocket_requested"], 0)

    def test_rest_and_websocket_failures_are_returned_in_diagnostics(self):
        fake_websocket = Mock()
        fake_websocket.create_connection.side_effect = RuntimeError("WebSocket blocked")
        with patch(
            "analyst.futures_15m_rest_snapshot",
            return_value=({}, {"BTCUSDT": "HTTPError: 451"}),
        ), patch.dict("sys.modules", {"websocket": fake_websocket}):
            snapshots, diagnostics = futures_15m_snapshot(
                ["BTCUSDT"], include_diagnostics=True
            )
        self.assertEqual(snapshots, {})
        self.assertEqual(diagnostics["rest_error_count"], 1)
        self.assertIn("HTTPError: 451", diagnostics["rest_error_samples"]["BTCUSDT"])
        self.assertIn("WebSocket blocked", diagnostics["websocket_error"])

    def test_successful_rest_snapshot_skips_websocket(self):
        candle = {
            "open": 100.0, "high": 102.0, "low": 99.0, "close": 101.0,
            "volume": 12.0, "is_closed": True, "candle_open_time": 0,
            "candle_close_time": 899999, "data_source": "test REST",
        }
        with patch(
            "analyst.futures_15m_rest_snapshot",
            return_value=({"BTCUSDT": candle}, {}),
        ), patch.dict("sys.modules", {"websocket": None}):
            snapshots, diagnostics = futures_15m_snapshot(
                ["BTCUSDT"], include_diagnostics=True
            )
        self.assertEqual(snapshots["BTCUSDT"]["data_source"], "test REST")
        self.assertEqual(diagnostics["rest_received"], 1)
        self.assertEqual(diagnostics["websocket_requested"], 0)

    def test_batch_archive_fetch_collects_all_days_and_deduplicates(self):
        def fake_download(symbol, day):
            timestamp = day.toordinal()
            row = [str(timestamp), "100", "102", "99", "101", "12"]
            return [row, row, ["malformed"]]

        with patch("analyst.download_futures_day", side_effect=fake_download) as download:
            result = futures_archive_klines_batch(["BTCUSDT", "ETHUSDT"], max_workers=4)

        self.assertEqual(set(result), {"BTCUSDT", "ETHUSDT"})
        self.assertEqual(len(result["BTCUSDT"]), 14)
        self.assertEqual(len(result["ETHUSDT"]), 14)
        self.assertEqual(download.call_count, 28)
        timestamps = [int(row[0]) for row in result["BTCUSDT"]]
        self.assertEqual(timestamps, sorted(set(timestamps)))

    def test_batch_archive_fetch_empty_symbols_makes_no_requests(self):
        with patch("analyst.download_futures_day") as download:
            self.assertEqual(futures_archive_klines_batch([]), {})
        download.assert_not_called()


if __name__ == "__main__":
    unittest.main()
