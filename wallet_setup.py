"""Create an Ethereum address and save its private key as an encrypted keystore."""

from getpass import getpass
import json
from pathlib import Path

from eth_account import Account

DEFAULT_KEYSTORE_PATH = Path("keystores") / "wallet_keystore.json"


def find_git_root(path: Path) -> Path | None:
    """Return the nearest parent directory containing .git, or None."""
    resolved = path.resolve()
    candidates = [resolved] if resolved.is_dir() else list(resolved.parents)
    for parent in candidates:
        if (parent / ".git").exists():
            return parent
    return None


def check_keystore_path_safety(output: Path) -> tuple[bool, str | None]:
    """Warn if a keystore path inside a Git repository could bypass .gitignore."""
    resolved = output.resolve()
    git_root = find_git_root(resolved)
    if git_root is None:
        return True, None

    try:
        rel_parts = resolved.relative_to(git_root).parts
    except ValueError:
        return True, None

    in_keystores_dir = len(rel_parts) >= 2 and rel_parts[0].lower() == "keystores"
    name_lower = resolved.name.lower()
    matches_ignore_pattern = (
        name_lower.endswith(".keystore")
        or ("keystore" in name_lower and name_lower.endswith(".json"))
    )

    if in_keystores_dir or matches_ignore_pattern:
        return True, None

    return (
        False,
        f"Warning: {resolved} is inside Git repository {git_root} and does not match "
        "standard .gitignore keystore rules (keystores/, *.keystore, *keystore*.json). "
        "Saving here risks accidentally committing your keystore.",
    )


def main() -> None:
    prompt = f"Keystore output path [{DEFAULT_KEYSTORE_PATH}]: "
    raw_path = input(prompt).strip()
    output = Path(raw_path) if raw_path else DEFAULT_KEYSTORE_PATH
    if output.exists():
        raise SystemExit(f"Refusing to overwrite existing file: {output}")

    is_safe, warning = check_keystore_path_safety(output)
    if not is_safe and warning:
        print(warning)
        proceed = input("Continue saving to this path anyway? [y/N]: ").strip().lower()
        if proceed not in {"y", "yes"}:
            raise SystemExit("Aborted. Save under keystores/ or outside the Git repository.")

    password = getpass("Set a strong keystore password (min 12 chars): ")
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
