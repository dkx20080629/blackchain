"""Create an Ethereum address and save its private key as an encrypted keystore."""

from getpass import getpass
import json
from pathlib import Path

from eth_account import Account


def main() -> None:
    output = Path(input("Keystore output path [wallet_keystore.json]: ").strip() or "wallet_keystore.json")
    if output.exists():
        raise SystemExit(f"Refusing to overwrite existing file: {output}")

    password = getpass("Set a strong keystore password: ")
    confirm = getpass("Confirm password: ")
    if len(password) < 12 or password != confirm:
        raise SystemExit("Passwords must match and contain at least 12 characters.")

    # Account.create uses a cryptographically secure random source. The private key
    # remains in this process and is written only inside the password-encrypted JSON.
    account = Account.create()
    encrypted = Account.encrypt(account.key, password)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(encrypted, indent=2) + "\n", encoding="utf-8")
    try:
        output.chmod(0o600)
    except OSError:
        # Windows permissions are controlled by the directory ACL instead.
        pass

    print(f"Public address: {account.address}")
    print(f"Encrypted keystore: {output.resolve()}")
    print("Only the public address is needed by monitor.py. Never upload the keystore or password.")
    print("Back up the encrypted keystore offline; losing its password makes it unrecoverable.")


if __name__ == "__main__":
    main()
