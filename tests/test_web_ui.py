"""Unit and HTTP integration tests for web_ui.py."""

from http.client import HTTPConnection
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

import web_ui

MAINNET_BECH32 = "bc1qw508d6qejxtdg4y5r3zarvary0c5xw7kv8f3t4"


class TestWebUiHelpers(unittest.TestCase):
    def test_env_save_preserves_existing_secrets_when_blank(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            env_path = Path(tmpdir) / ".env"
            web_ui.save_env_updates(
                {
                    "ETHERSCAN_API_KEY": "real_secret_key",
                    "TELEGRAM_BOT_TOKEN": "123:real_token",
                    "CHAIN_ID": "11155111",
                },
                env_path=env_path,
            )

            # Subsequent save with empty secret fields must keep existing secrets.
            saved = web_ui.save_env_updates(
                {
                    "ETHERSCAN_API_KEY": "",
                    "TELEGRAM_BOT_TOKEN": "",
                    "CHAIN_ID": "1",
                    "TELEGRAM_CHAT_ID": "99999",
                },
                env_path=env_path,
            )
            self.assertEqual(saved["ETHERSCAN_API_KEY"], "real_secret_key")
            self.assertEqual(saved["TELEGRAM_BOT_TOKEN"], "123:real_token")
            self.assertEqual(saved["CHAIN_ID"], "1")
            self.assertEqual(saved["TELEGRAM_CHAT_ID"], "99999")

            masked = web_ui.mask_env_for_client(saved)
            self.assertEqual(masked["values"]["ETHERSCAN_API_KEY"], "")
            self.assertEqual(masked["values"]["TELEGRAM_BOT_TOKEN"], "")
            self.assertTrue(masked["secrets_configured"]["ETHERSCAN_API_KEY"])
            self.assertTrue(masked["secrets_configured"]["TELEGRAM_BOT_TOKEN"])

    def test_is_local_host_guard(self) -> None:
        self.assertTrue(web_ui.is_local_host("127.0.0.1:8765"))
        self.assertTrue(web_ui.is_local_host("localhost:8765"))
        self.assertFalse(web_ui.is_local_host("evil.example.com:8765"))
        self.assertFalse(web_ui.is_local_host(None))

    def test_create_eth_keystore_rejects_short_password(self) -> None:
        with self.assertRaises(ValueError):
            web_ui.create_eth_keystore("keystores/test.json", "short", "short")

    def test_resolve_python_executable_prefers_local_venv(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            self.assertEqual(web_ui.resolve_python_executable(root), web_ui.sys.executable)

            fake_venv_py = root / ".venv" / "Scripts" / "python.exe"
            fake_venv_py.parent.mkdir(parents=True, exist_ok=True)
            fake_venv_py.write_text("", encoding="utf-8")
            self.assertEqual(web_ui.resolve_python_executable(root), str(fake_venv_py))

    def test_placeholder_values_and_legacy_watch_address_cleanup(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            env_path = Path(tmpdir) / ".env"
            env_path.write_text(
                "ETHERSCAN_API_KEY=your_etherscan_api_key\n"
                "TELEGRAM_BOT_TOKEN=123456:your_bot_token\n"
                "TELEGRAM_CHAT_ID=your_numeric_chat_id\n"
                "WATCH_ADDRESS=0xYourEthereumAddress\n",
                encoding="utf-8",
            )
            masked = web_ui.mask_env_for_client(web_ui.parse_env_file(env_path))
            self.assertFalse(masked["secrets_configured"]["ETHERSCAN_API_KEY"])
            self.assertFalse(masked["secrets_configured"]["TELEGRAM_BOT_TOKEN"])
            self.assertEqual(masked["values"]["TELEGRAM_CHAT_ID"], "")
            self.assertEqual(masked["values"]["WATCH_ADDRESS"], "")

            saved = web_ui.save_env_updates(
                {"WATCH_ADDRESSES": "0x1111111111111111111111111111111111111111"},
                env_path=env_path,
            )
            self.assertNotIn("WATCH_ADDRESS", saved)
            self.assertEqual(
                saved["WATCH_ADDRESSES"], "0x1111111111111111111111111111111111111111"
            )


class TestWebUiHttpEndpoints(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.env_path = Path(self.tmpdir.name) / ".env"
        self.state = web_ui.AppState(base_dir=web_ui.BASE_DIR, env_path=self.env_path)
        self.server, _ = web_ui.create_server(host="127.0.0.1", port=0, app_state=self.state)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.state.stop_all()
        self.server.shutdown()
        self.server.server_close()
        self.tmpdir.cleanup()

    def _request(
        self,
        method: str,
        path: str,
        body: dict | None = None,
        host_header: str | None = None,
    ) -> tuple[int, str]:
        conn = HTTPConnection("127.0.0.1", self.port, timeout=5)
        headers = {"Content-Type": "application/json"}
        if host_header is not None:
            headers["Host"] = host_header
        payload = json.dumps(body) if body is not None else None
        conn.request(method, path, body=payload, headers=headers)
        resp = conn.getresponse()
        text = resp.read().decode("utf-8")
        status = resp.status
        conn.close()
        return status, text

    def test_index_and_status_endpoints(self) -> None:
        status, html = self._request("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn("區塊鏈公開地址監控控制台", html)

        status, text = self._request("GET", "/api/status")
        self.assertEqual(status, 200)
        data = json.loads(text)
        self.assertFalse(data["eth"]["running"])
        self.assertFalse(data["btc"]["running"])

    def test_host_header_protection(self) -> None:
        status, _ = self._request("GET", "/api/status", host_header="attacker.example:8765")
        self.assertEqual(status, 403)

    def test_env_endpoint_roundtrip(self) -> None:
        status, text = self._request(
            "POST",
            "/api/env",
            body={"values": {"CHAIN_ID": "11155111", "ETHERSCAN_API_KEY": "mykey123"}},
        )
        self.assertEqual(status, 200)
        res = json.loads(text)
        self.assertTrue(res["secrets_configured"]["ETHERSCAN_API_KEY"])
        self.assertEqual(res["values"]["ETHERSCAN_API_KEY"], "")
        self.assertEqual(res["values"]["CHAIN_ID"], "11155111")

    def test_btc_query_endpoint_with_mocked_api(self) -> None:
        fake_tx = {
            "txid": "a" * 64,
            "vin": [],
            "vout": [{"scriptpubkey_address": MAINNET_BECH32, "value": 150_000}],
            "status": {"confirmed": True, "block_height": 888888, "block_time": 1700000000},
        }
        with (
            patch.object(web_ui.btc_tracker, "fetch_balance", return_value=(150_000, 150_000)),
            patch.object(web_ui.btc_tracker, "fetch_transactions", return_value=[fake_tx]),
        ):
            status, text = self._request(
                "POST",
                "/api/btc/query",
                body={"address": MAINNET_BECH32, "network": "mainnet"},
            )
            self.assertEqual(status, 200)
            data = json.loads(text)
            self.assertEqual(data["confirmed_btc"], "0.00150000 BTC")
            self.assertEqual(len(data["recent_transactions"]), 1)
            self.assertEqual(data["recent_transactions"][0]["direction"], "轉入")


if __name__ == "__main__":
    unittest.main()
