"""Unit tests for monitor.py (ETH / ERC-20 / internal tx monitor)."""

import sys
import tempfile
import types
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock, patch

# Allow running tests with stdlib unittest even if third-party deps are not installed yet.
if "requests" not in sys.modules:
    fake_requests = types.ModuleType("requests")

    class _RequestException(Exception):
        pass

    fake_requests.RequestException = _RequestException
    fake_requests.get = MagicMock()
    fake_requests.post = MagicMock()
    sys.modules["requests"] = fake_requests

if "dotenv" not in sys.modules:
    fake_dotenv = types.ModuleType("dotenv")
    fake_dotenv.load_dotenv = lambda *args, **kwargs: None
    sys.modules["dotenv"] = fake_dotenv

import monitor  # noqa: E402

ADDR_A = "0xaa11111111111111111111111111111111111111"
ADDR_B = "0xbb22222222222222222222222222222222222222"


class TestMonitorHelpers(unittest.TestCase):
    def test_validate_eth_address_valid_and_invalid(self) -> None:
        self.assertEqual(monitor.validate_eth_address(f"  {ADDR_A}  "), ADDR_A)
        for bad in ["", "0x123", "1111111111111111111111111111111111111111", "0x" + "g" * 40]:
            with self.assertRaises(ValueError):
                monitor.validate_eth_address(bad)

    def test_parse_watch_addresses_with_labels_and_dedup(self) -> None:
        mixed_case_dup = "0x" + ADDR_A[2:].upper()
        raw = f"Main:{ADDR_A}, {ADDR_B}, Duplicate:{mixed_case_dup}"
        parsed = monitor.parse_watch_addresses(raw)
        self.assertEqual(parsed, [("Main", ADDR_A), (None, ADDR_B)])

    def test_resolve_network_sepolia_and_override(self) -> None:
        name, url = monitor.resolve_network("11155111")
        self.assertEqual(name, "Sepolia Testnet")
        self.assertEqual(url, "https://sepolia.etherscan.io")

        name2, url2 = monitor.resolve_network("99999", "https://custom.scan/")
        self.assertEqual(name2, "Chain 99999")
        self.assertEqual(url2, "https://custom.scan")

    def test_format_decimal_no_scientific_notation(self) -> None:
        self.assertEqual(monitor.format_decimal(Decimal("0.0000001")), "0.0000001")
        self.assertEqual(monitor.format_decimal(Decimal("1.5000")), "1.5")
        self.assertEqual(monitor.format_decimal(Decimal("0")), "0")

    def test_tx_message_self_transfer_and_zero_value_contract(self) -> None:
        self_tx = {
            "from": ADDR_A,
            "to": ADDR_A,
            "value": str(10**18),
            "timeStamp": "1700000000",
            "hash": "0xself",
            "input": "0x",
        }
        msg = monitor.tx_message(self_tx, ADDR_A, label="Vault")
        self.assertIn("Self-transfer / 自轉", msg)
        self.assertIn("Vault", msg)
        self.assertNotIn("LARGE WITHDRAWAL", msg)

        contract_tx = {
            "from": ADDR_A,
            "to": ADDR_B,
            "value": "0",
            "timeStamp": "1700000000",
            "hash": "0xcall",
            "input": "0x095ea7b3000000",
        }
        msg2 = monitor.tx_message(contract_tx, ADDR_A)
        self.assertIn("Contract Interaction / 合約互動", msg2)

    def test_tx_message_large_withdrawal_banner(self) -> None:
        out_tx = {
            "from": ADDR_A,
            "to": ADDR_B,
            "value": str(2 * 10**18),
            "timeStamp": "1700000000",
            "hash": "0xbig",
            "input": "0x",
        }
        msg = monitor.tx_message(
            out_tx,
            ADDR_A,
            explorer_base="https://sepolia.etherscan.io",
            network_name="Sepolia Testnet",
            large_outgoing_threshold=Decimal("1.0"),
        )
        self.assertIn("LARGE WITHDRAWAL", msg)
        self.assertIn("https://sepolia.etherscan.io/tx/0xbig", msg)

    def test_erc20_and_internal_messages(self) -> None:
        erc20 = {
            "from": ADDR_B,
            "to": ADDR_A,
            "value": "250500000",
            "tokenDecimal": "6",
            "tokenSymbol": "USDT",
            "contractAddress": "0xdac17f958d2ee523a2206206994597c13d831ec7",
            "timeStamp": "1700000000",
            "hash": "0xerc20",
        }
        msg = monitor.erc20_tx_message(erc20, ADDR_A)
        self.assertIn("[ERC-20] Deposit / 轉入", msg)
        self.assertIn("250.5 USDT", msg)

        internal = {
            "from": ADDR_A,
            "to": ADDR_B,
            "value": str(5 * 10**17),
            "timeStamp": "1700000000",
            "hash": "0xint",
        }
        msg_int = monitor.internal_tx_message(
            internal, ADDR_A, large_outgoing_threshold=Decimal("0.5")
        )
        self.assertIn("LARGE WITHDRAWAL", msg_int)
        self.assertIn("[Internal ETH / 內部轉帳]", msg_int)
        self.assertIn("0.5 ETH", msg_int)


class TestMonitorEventProcessing(unittest.TestCase):
    def test_baseline_then_new_events_and_zero_value_filter(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            state_path = Path(tmpdir) / "state.json"
            state: dict = {}
            wallet_state = state.setdefault(f"1:{ADDR_A.lower()}", {"seen": []})

            old_tx = {
                "from": ADDR_B,
                "to": ADDR_A,
                "value": str(10**18),
                "timeStamp": "1700000000",
                "hash": "0xold",
                "isError": "0",
                "txreceipt_status": "1",
            }

            with patch.object(monitor, "send_telegram") as mock_tg:
                sent = monitor.process_address_events(
                    address=ADDR_A,
                    label="Test",
                    wallet_state=wallet_state,
                    state=state,
                    events=[("native", old_tx)],
                    bot_token="tok",
                    chat_id="123",
                    explorer_base="https://etherscan.io",
                    network_name="Ethereum Mainnet",
                    alert_existing=False,
                    alert_zero_value=False,
                    large_outgoing_threshold=None,
                    state_path=state_path,
                )
                self.assertEqual(sent, 0)
                mock_tg.assert_not_called()
                self.assertTrue(wallet_state["initialized"])

                zero_tx = {
                    "from": ADDR_A,
                    "to": ADDR_B,
                    "value": "0",
                    "timeStamp": "1700000010",
                    "hash": "0xzero",
                    "input": "0xabcdef",
                    "isError": "0",
                    "txreceipt_status": "1",
                }
                new_erc20 = {
                    "from": ADDR_B,
                    "to": ADDR_A,
                    "value": "1000000",
                    "tokenDecimal": "6",
                    "tokenSymbol": "USDC",
                    "contractAddress": "0xusdc",
                    "timeStamp": "1700000020",
                    "hash": "0xerc20new",
                    "logIndex": "4",
                }
                sent2 = monitor.process_address_events(
                    address=ADDR_A,
                    label="Test",
                    wallet_state=wallet_state,
                    state=state,
                    events=[("native", old_tx), ("native", zero_tx), ("erc20", new_erc20)],
                    bot_token="tok",
                    chat_id="123",
                    explorer_base="https://etherscan.io",
                    network_name="Ethereum Mainnet",
                    alert_existing=False,
                    alert_zero_value=False,
                    large_outgoing_threshold=None,
                    state_path=state_path,
                )
                self.assertEqual(sent2, 1)
                self.assertEqual(mock_tg.call_count, 1)
                self.assertIn("1 USDC", mock_tg.call_args[0][2])

                reloaded = monitor.load_state(state_path)
                self.assertIn("native:0xold", reloaded[f"1:{ADDR_A.lower()}"]["seen"])
                self.assertIn("erc20:0xerc20new:4", reloaded[f"1:{ADDR_A.lower()}"]["seen"])

    def test_fetch_etherscan_list_handles_no_transactions(self) -> None:
        fake_resp = MagicMock()
        fake_resp.json.return_value = {"status": "0", "message": "No transactions found", "result": []}
        with patch.object(monitor.requests, "get", return_value=fake_resp):
            rows = monitor.fetch_etherscan_list(ADDR_A, "key", chain_id="11155111", action="tokentx")
            self.assertEqual(rows, [])


if __name__ == "__main__":
    unittest.main()
