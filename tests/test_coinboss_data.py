import unittest

import coinboss_data


class CoinBossDataTests(unittest.TestCase):
    def test_parser_aggregates_oi_funding_and_liquidations(self):
        now = 1_800_000_000_000
        payloads = {
            "oi": {"now": now - 10_000, "success": True, "data": [
                {"coin": "BTC", "oi_usd": 1000, "ex_count": 8},
                {"coin": "ETH", "oi_usd": 500, "ex_count": 6},
            ]},
            "funding": {"now": now - 20_000, "success": True, "data": [
                {"coin": "BTC", "rate_avg": 0.0001, "ex_count": 8},
            ]},
            "liquidations": {"now": now - 30_000, "success": True, "data": {
                "1h": {"long_usd": 100, "short_usd": 200, "total_usd": 300, "cnt": 4},
            }},
            "liquidations_1h": {"success": True, "data": [
                {"coin": "BTC", "long_usd": 10, "short_usd": 20, "total_usd": 30, "cnt": 2},
            ]},
            "liquidations_24h": {"success": True, "data": []},
            "_errors": [],
        }
        result = coinboss_data._parse_payloads(payloads, now)
        self.assertEqual(result["status"], "available")
        self.assertEqual(result["oi"]["coins_count"], 2)
        self.assertEqual(result["oi"]["top"][0]["coin"], "BTC")
        self.assertEqual(result["oi"]["total_usd_top500"], 1500)
        self.assertEqual(result["funding"]["rows"][0]["rate_avg_raw"], 0.0001)
        self.assertIn("not an 8h-normalized rate", result["funding"]["unit_note"])
        self.assertEqual(result["liquidations"]["windows"]["1h"]["total_usd"], 300)
        self.assertEqual(result["liquidations"]["coins_1h"][0]["coin"], "BTC")
        self.assertEqual(result["signal_impact"], "none; context only")

    def test_partial_endpoint_failure_is_not_marked_available(self):
        now = 1_800_000_000_000
        payloads = {
            "oi": {"now": now, "data": []},
            "funding": {"now": now, "data": []},
            "_errors": ["liquidations: TimeoutError"],
        }
        result = coinboss_data._parse_payloads(payloads, now)
        self.assertEqual(result["status"], "partial")
        self.assertFalse(result["fresh"]["liquidations"])
        self.assertEqual(result["oi"]["coins_count"], 0)

    def test_invalid_numbers_remain_null(self):
        now = 1_800_000_000_000
        payloads = {
            "oi": {"now": now, "data": [{"coin": "BAD", "oi_usd": "n/a", "ex_count": 0}]},
            "funding": {"now": now, "data": [{"coin": "BAD", "rate_avg": "bad"}]},
            "liquidations": {"now": now, "data": {"1h": {"long_usd": None}}},
            "liquidations_1h": {"data": []},
            "liquidations_24h": {"data": []},
            "_errors": [],
        }
        result = coinboss_data._parse_payloads(payloads, now)
        self.assertEqual(result["oi"]["coins_count"], 0)
        self.assertIsNone(result["funding"]["rows"][0]["rate_avg_raw"])
        self.assertIsNone(result["liquidations"]["windows"]["1h"]["long_usd"])


if __name__ == "__main__":
    unittest.main()
