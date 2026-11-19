"""Unit tests for btc_address_tracker.py."""

import os
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import btc_address_tracker as tracker

MAINNET_BECH32 = "bc1qw508d6qejxtdg4y5r3zarvary0c5xw7kv8f3t4"
MAINNET_LEGACY = "1A1zP1eP5QGefi2DMPTfTL5SLmv7DivfNa"
TESTNET_BECH32 = "tb1qw508d6qejxtdg4y5r3zarvary0c5xw7kxpjzsx"


class TestBtcValidationAndParsing(unittest.TestCase):
    def test_validate_btc_address_mainnet_and_testnet(self) -> None:
        self.assertEqual(tracker.validate_btc_address(MAINNET_BECH32, "mainnet"), MAINNET_BECH32)
        self.assertEqual(tracker.validate_btc_address(MAINNET_LEGACY, "mainnet"), MAINNET_LEGACY)
        self.assertEqual(tracker.validate_btc_address(TESTNET_BECH32, "testnet"), TESTNET_BECH32)

        # Network mismatch must be rejected.
        with self.assertRaises(ValueError):
            tracker.validate_btc_address(MAINNET_BECH32, "testnet")
        with self.assertRaises(ValueError):
            tracker.validate_btc_address(TESTNET_BECH32, "mainnet")

        # Mixed-case Bech32 is invalid per BIP-173.
        with self.assertRaises(ValueError):
            tracker.validate_btc_address("bc1QW508d6qejxtdg4y5r3zarvary0c5xw7kv8f3t4", "mainnet")

    def test_parse_btc_targets_with_labels(self) -> None:
        parsed = tracker.parse_btc_targets(
            [f"Cold:{MAINNET_BECH32}, {MAINNET_LEGACY}"], network="mainnet"
        )
        self.assertEqual(parsed, [("Cold", MAINNET_BECH32), (None, MAINNET_LEGACY)])

    def test_load_env_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            env_path = Path(tmpdir) / ".env"
            env_path.write_text(
                '# comment\nBTC_TEST_KEY="hello_world"\nEMPTY=\n',
                encoding="utf-8",
            )
            os.environ.pop("BTC_TEST_KEY", None)
            try:
                tracker.load_env_file(env_path)
                self.assertEqual(os.environ.get("BTC_TEST_KEY"), "hello_world")
            finally:
                os.environ.pop("BTC_TEST_KEY", None)


class TestBtcTransactionLogic(unittest.TestCase):
    def test_summarize_transaction_receive_send_and_zero(self) -> None:
        tx_in = {
            "vin": [{"prevout": {"scriptpubkey_address": MAINNET_LEGACY, "value": 500_000}}],
            "vout": [{"scriptpubkey_address": MAINNET_BECH32, "value": 250_000}],
        }
        self.assertEqual(tracker.summarize_transaction(tx_in, MAINNET_BECH32), ("轉入", 250_000))

        tx_out = {
            "vin": [{"prevout": {"scriptpubkey_address": MAINNET_BECH32, "value": 500_000}}],
            "vout": [{"scriptpubkey_address": MAINNET_BECH32, "value": 100_000}],
        }
        self.assertEqual(tracker.summarize_transaction(tx_out, MAINNET_BECH32), ("轉出", -400_000))

    def test_mempool_to_confirmed_transition_and_large_outgoing(self) -> None:
        address_state = {"initialized": True, "seen_txids": ["old_tx"], "tx_confirmed": {"old_tx": True}}
        unconfirmed_tx = {
            "txid": "tx_pending_1",
            "vin": [{"prevout": {"scriptpubkey_address": MAINNET_BECH32, "value": 2_000_000}}],
            "vout": [{"scriptpubkey_address": MAINNET_LEGACY, "value": 1_900_000}],
            "status": {"confirmed": False},
        }

        alerts1 = tracker.process_address_poll(
            address=MAINNET_BECH32,
            label="Cold",
            address_state=address_state,
            transactions=[unconfirmed_tx],
            large_outgoing_threshold=Decimal("0.01"),
        )
        self.assertEqual(len(alerts1), 1)
        self.assertIn("大額轉出警報", alerts1[0])
        self.assertIn("尚未確認（Mempool）", alerts1[0])
        self.assertFalse(address_state["tx_confirmed"]["tx_pending_1"])

        # Same tx now confirmed -> should emit confirmation update alert!
        confirmed_tx = dict(
            unconfirmed_tx,
            status={"confirmed": True, "block_height": 900000, "block_time": 1700000100},
        )
        alerts2 = tracker.process_address_poll(
            address=MAINNET_BECH32,
            label="Cold",
            address_state=address_state,
            transactions=[confirmed_tx],
            large_outgoing_threshold=Decimal("0.01"),
        )
        self.assertEqual(len(alerts2), 1)
        self.assertIn("交易已確認", alerts2[0])
        self.assertIn("區塊 #900000", alerts2[0])
        self.assertTrue(address_state["tx_confirmed"]["tx_pending_1"])

        # Third poll with same confirmed tx -> no duplicate alert.
        alerts3 = tracker.process_address_poll(
            address=MAINNET_BECH32,
            label="Cold",
            address_state=address_state,
            transactions=[confirmed_tx],
        )
        self.assertEqual(alerts3, [])

    def test_ordered_dedup_evicts_oldest_not_newest(self) -> None:
        with patch.object(tracker, "MAX_REMEMBERED_TXIDS", 3):
            address_state = {
                "initialized": True,
                "seen_txids": ["tx1", "tx2", "tx3"],
                "tx_confirmed": {"tx1": True, "tx2": True, "tx3": True},
            }
            new_tx = {
                "txid": "tx4",
                "vin": [],
                "vout": [{"scriptpubkey_address": MAINNET_BECH32, "value": 1000}],
                "status": {"confirmed": True, "block_time": 1700000200},
            }
            alerts = tracker.process_address_poll(
                address=MAINNET_BECH32,
                label=None,
                address_state=address_state,
                transactions=[new_tx],
            )
            self.assertEqual(len(alerts), 1)
            # Oldest 'tx1' evicted; 'tx2', 'tx3', 'tx4' strictly preserved in order.
            self.assertEqual(address_state["seen_txids"], ["tx2", "tx3", "tx4"])
            self.assertNotIn("tx1", address_state["tx_confirmed"])
            self.assertIn("tx4", address_state["tx_confirmed"])


if __name__ == "__main__":
    unittest.main()
