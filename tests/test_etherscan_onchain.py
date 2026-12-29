import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import etherscan_onchain


class EtherscanOnchainTests(unittest.TestCase):
    def test_parse_watch_addresses_validates_and_deduplicates(self):
        addr = "0x" + "a" * 40
        rows = etherscan_onchain.parse_watch_addresses(f"Binance hot={addr};duplicate={addr.upper()};bad=0x123")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["label"], "Binance hot")

    def test_missing_key_is_explicit(self):
        with patch.dict("os.environ", {}, clear=True):
            result = etherscan_onchain.run(api_key="", watch_addresses="")
        self.assertEqual(result["status"], "needs_api_key")

    def test_large_transfer_classification_and_failed_tx_filter(self):
        address = "0x" + "a" * 40
        rows = [
            {"isError": "0", "txreceipt_status": "1", "value": str(1500 * 10**18),
             "timeStamp": "999950", "from": "0x" + "b" * 40,
             "to": address, "hash": "0xhash", "blockNumber": "1"},
            {"isError": "1", "txreceipt_status": "0", "value": str(5000 * 10**18),
             "timeStamp": "999950", "from": "0x" + "b" * 40,
             "to": address, "hash": "0xbad", "blockNumber": "1"},
        ]
        with patch.object(etherscan_onchain, "_request", return_value=rows):
            result = etherscan_onchain._address_transactions("key", address, "Tracked", now=1_000_000)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["direction"], "IN")
        self.assertEqual(result[0]["value_eth"], 1500)

    def test_successful_run_caches_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state.json"
            with patch.object(etherscan_onchain, "_gas_context", return_value={"safe_gwei": 1}):
                result = etherscan_onchain.run(api_key="key", watch_addresses="", state_path=state, now=1_000_000, force=True)
            self.assertEqual(result["status"], "available")
            cached = etherscan_onchain.run(api_key="key", watch_addresses="", state_path=state, now=1_000_100)
            self.assertEqual(cached["status"], "cached")
            self.assertEqual(cached["gas"]["safe_gwei"], 1)


if __name__ == "__main__":
    unittest.main()
