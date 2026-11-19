"""Unit tests for wallet_setup.py path safety helpers."""

import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import MagicMock

if "eth_account" not in sys.modules:
    fake_eth_account = types.ModuleType("eth_account")
    fake_eth_account.Account = MagicMock()
    sys.modules["eth_account"] = fake_eth_account

import wallet_setup  # noqa: E402


class TestWalletSetupSafety(unittest.TestCase):
    def test_keystore_path_inside_git_repo(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            repo_dir = Path(tmpdir)
            (repo_dir / ".git").mkdir()

            safe_default = repo_dir / "keystores" / "my_wallet.json"
            is_safe, warning = wallet_setup.check_keystore_path_safety(safe_default)
            self.assertTrue(is_safe)
            self.assertIsNone(warning)

            safe_pattern = repo_dir / "custom_keystore.json"
            is_safe2, warning2 = wallet_setup.check_keystore_path_safety(safe_pattern)
            self.assertTrue(is_safe2)
            self.assertIsNone(warning2)

            unsafe_path = repo_dir / "secret_wallet.json"
            is_safe3, warning3 = wallet_setup.check_keystore_path_safety(unsafe_path)
            self.assertFalse(is_safe3)
            self.assertIsNotNone(warning3)

    def test_keystore_path_outside_git_repo(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            outside_path = Path(tmpdir) / "my_wallet.json"
            is_safe, warning = wallet_setup.check_keystore_path_safety(outside_path)
            self.assertTrue(is_safe)
            self.assertIsNone(warning)


if __name__ == "__main__":
    unittest.main()
