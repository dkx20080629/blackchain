"""Poll Etherscan V2 for ETH, ERC-20, and internal activity and send Telegram alerts.

Watch-only monitor: uses public addresses only, never loads private keys, and
cannot sign or broadcast transactions.
"""

import argparse
import json
import logging
import os
import re
import sys
import time
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

import requests
from dotenv import load_dotenv

ETHERSCAN_URL = "https://api.etherscan.io/v2/api"
TELEGRAM_URL = "https://api.telegram.org/bot{token}/sendMessage"
WEI_PER_ETH = Decimal("1000000000000000000")
STATE_PATH = Path(os.getenv("STATE_FILE", "monitor_state.json"))
MAX_SEEN = 2000
MAX_BACKOFF_SECONDS = 300
ETH_ADDRESS_RE = re.compile(r"^0x[0-9a-fA-F]{40}$")
LOG = logging.getLogger("address-monitor")

CHAIN_CONFIG: dict[str, tuple[str, str]] = {
    "1": ("Ethereum Mainnet", "https://etherscan.io"),
    "11155111": ("Sepolia Testnet", "https://sepolia.etherscan.io"),
    "17000": ("Holesky Testnet", "https://holesky.etherscan.io"),
    "560048": ("Hoodi Testnet", "https://hoodi.etherscan.io"),
    "137": ("Polygon PoS", "https://polygonscan.com"),
    "42161": ("Arbitrum One", "https://arbiscan.io"),
    "10": ("Optimism", "https://optimistic.etherscan.io"),
    "8453": ("Base", "https://basescan.org"),
}


def required_env(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise RuntimeError(f"Missing required environment variable: {name}")
    return value


def parse_bool_env(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def parse_optional_decimal_env(name: str) -> Decimal | None:
    raw = os.getenv(name, "").strip()
    if not raw:
        return None
    try:
        value = Decimal(raw)
    except InvalidOperation as exc:
        raise RuntimeError(f"Invalid decimal value for {name}: {raw}") from exc
    if value < 0:
        raise RuntimeError(f"{name} must be non-negative: {raw}")
    return value


def validate_eth_address(address: str) -> str:
    cleaned = address.strip()
    if not ETH_ADDRESS_RE.match(cleaned):
        raise ValueError(
            f"Invalid Ethereum address '{address}': expected '0x' followed by 40 hex characters."
        )
    return cleaned


def parse_watch_addresses(raw: str) -> list[tuple[str | None, str]]:
    """Parse comma-separated addresses, supporting optional 'Label:0x...' syntax."""
    results: list[tuple[str | None, str]] = []
    seen_lower: set[str] = set()
    for chunk in raw.split(","):
        item = chunk.strip()
        if not item:
            continue
        label: str | None = None
        address = item
        if ":" in item:
            possible_label, possible_addr = item.rsplit(":", 1)
            if possible_addr.strip().lower().startswith("0x"):
                label = possible_label.strip() or None
                address = possible_addr.strip()
        validated = validate_eth_address(address)
        key = validated.lower()
        if key not in seen_lower:
            seen_lower.add(key)
            results.append((label, validated))
    if not results:
        raise ValueError("No valid Ethereum watch addresses provided.")
    return results


def resolve_network(chain_id: str, explorer_override: str | None = None) -> tuple[str, str]:
    network_name, default_explorer = CHAIN_CONFIG.get(
        chain_id, (f"Chain {chain_id}", "https://etherscan.io")
    )
    explorer = (explorer_override or "").strip().rstrip("/") or default_explorer
    return network_name, explorer


def format_decimal(value: Decimal) -> str:
    """Format a Decimal without scientific notation or trailing fractional zeros."""
    if value == 0:
        return "0"
    text = format(value.normalize(), "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text


def format_timestamp(raw_timestamp: str | int) -> str:
    return datetime.fromtimestamp(int(raw_timestamp), tz=timezone.utc).strftime(
        "%Y-%m-%d %H:%M:%S UTC"
    )


def load_state(state_path: Path | None = None) -> dict[str, Any]:
    path = state_path or STATE_PATH
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Cannot read state file {path}: {exc}") from exc


def save_state(state: dict[str, Any], state_path: Path | None = None) -> None:
    path = state_path or STATE_PATH
    temp_path = path.with_suffix(path.suffix + ".tmp")
    temp_path.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    temp_path.replace(path)


def fetch_etherscan_list(
    address: str,
    api_key: str,
    chain_id: str = "1",
    action: str = "txlist",
) -> list[dict[str, Any]]:
    params = {
        "chainid": chain_id,
        "module": "account",
        "action": action,
        "address": address,
        "startblock": 0,
        "endblock": 99999999,
        "page": 1,
        "offset": 100,
        "sort": "desc",
        "apikey": api_key,
    }
    response = requests.get(ETHERSCAN_URL, params=params, timeout=20)
    response.raise_for_status()
    payload = response.json()
    if payload.get("status") == "1" and isinstance(payload.get("result"), list):
        return payload["result"]
    if payload.get("message") == "No transactions found" or payload.get("result") == []:
        return []
    raise RuntimeError(f"Etherscan API error ({action}): {payload.get('result', payload)}")


def fetch_transactions(
    address: str,
    api_key: str,
    chain_id: str = "1",
) -> list[dict[str, Any]]:
    """Backward-compatible wrapper for native ETH transactions."""
    return fetch_etherscan_list(address, api_key, chain_id=chain_id, action="txlist")


def send_telegram(token: str, chat_id: str, message: str) -> None:
    response = requests.post(
        TELEGRAM_URL.format(token=token),
        json={"chat_id": chat_id, "text": message, "disable_web_page_preview": True},
        timeout=20,
    )
    response.raise_for_status()
    payload = response.json()
    if not payload.get("ok"):
        raise RuntimeError(f"Telegram API error: {payload}")


def event_dedup_key(event_type: str, tx: dict[str, Any]) -> str | None:
    tx_hash = (tx.get("hash") or "").strip().lower()
    if not tx_hash:
        return None
    if event_type == "native":
        return f"native:{tx_hash}"
    if event_type == "erc20":
        unique_part = (
            str(tx["logIndex"])
            if tx.get("logIndex") not in {None, ""}
            else (
                f"{tx.get('contractAddress', '').lower()}:"
                f"{tx.get('from', '').lower()}:{tx.get('to', '').lower()}:{tx.get('value', '0')}"
            )
        )
        return f"erc20:{tx_hash}:{unique_part}"
    if event_type == "internal":
        unique_part = (
            str(tx["traceId"])
            if tx.get("traceId") not in {None, ""}
            else (
                f"{tx.get('from', '').lower()}:{tx.get('to', '').lower()}:{tx.get('value', '0')}"
            )
        )
        return f"internal:{tx_hash}:{unique_part}"
    return f"{event_type}:{tx_hash}"


def is_event_seen(event_type: str, tx: dict[str, Any], seen: set[str]) -> bool:
    key = event_dedup_key(event_type, tx)
    if not key:
        return True
    if key in seen:
        return True
    # Backward compatibility with older monitor_state.json storing raw tx hashes.
    if event_type == "native":
        raw_hash = (tx.get("hash") or "").strip()
        if raw_hash in seen or raw_hash.lower() in seen:
            return True
    return False


def classify_direction(tx: dict[str, Any], address: str) -> tuple[str, bool]:
    """Return (direction_label, is_outgoing_transfer)."""
    target = address.lower()
    from_addr = (tx.get("from") or "").lower()
    to_addr = (tx.get("to") or "").lower()
    if from_addr == target and to_addr == target:
        return "Self-transfer / 自轉", False
    if from_addr == target:
        return "Withdrawal / 轉出", True
    return "Deposit / 轉入", False


def _wallet_header(address: str, label: str | None, network_name: str) -> str:
    if label:
        return f"Wallet: {label} ({address})\nNetwork: {network_name}"
    return f"Wallet: {address}\nNetwork: {network_name}"


def tx_message(
    tx: dict[str, Any],
    address: str,
    *,
    label: str | None = None,
    explorer_base: str = "https://etherscan.io",
    network_name: str = "Ethereum Mainnet",
    large_outgoing_threshold: Decimal | None = None,
) -> str:
    amount = Decimal(tx.get("value", "0")) / WEI_PER_ETH
    direction, is_outgoing = classify_direction(tx, address)
    if amount == 0:
        tx_input = (tx.get("input") or "").strip().lower()
        if tx_input and tx_input != "0x":
            direction = "Contract Interaction / 合約互動"
        else:
            direction = f"{direction} (0 ETH)"
        is_outgoing = False

    banner = ""
    if is_outgoing and large_outgoing_threshold is not None and amount >= large_outgoing_threshold:
        banner = "🚨 [LARGE WITHDRAWAL / 大額轉出警報]\n"

    timestamp = format_timestamp(tx["timeStamp"])
    tx_hash = tx["hash"]
    return (
        f"{banner}[ETH] {direction}\n"
        f"{_wallet_header(address, label, network_name)}\n"
        f"Amount: {format_decimal(amount)} ETH\n"
        f"Time: {timestamp}\n"
        f"TxID: {tx_hash}\n"
        f"{explorer_base.rstrip('/')}/tx/{tx_hash}"
    )


def erc20_tx_message(
    tx: dict[str, Any],
    address: str,
    *,
    label: str | None = None,
    explorer_base: str = "https://etherscan.io",
    network_name: str = "Ethereum Mainnet",
) -> str:
    direction, _ = classify_direction(tx, address)
    try:
        decimals = int(tx.get("tokenDecimal", "18"))
    except (TypeError, ValueError):
        decimals = 18
    divisor = Decimal(10) ** max(0, decimals)
    amount = Decimal(tx.get("value", "0")) / divisor
    symbol = (tx.get("tokenSymbol") or "ERC20").strip()
    timestamp = format_timestamp(tx["timeStamp"])
    tx_hash = tx["hash"]
    return (
        f"[ERC-20] {direction}\n"
        f"{_wallet_header(address, label, network_name)}\n"
        f"Amount: {format_decimal(amount)} {symbol}\n"
        f"Contract: {tx.get('contractAddress', 'unknown')}\n"
        f"Time: {timestamp}\n"
        f"TxID: {tx_hash}\n"
        f"{explorer_base.rstrip('/')}/tx/{tx_hash}"
    )


def internal_tx_message(
    tx: dict[str, Any],
    address: str,
    *,
    label: str | None = None,
    explorer_base: str = "https://etherscan.io",
    network_name: str = "Ethereum Mainnet",
    large_outgoing_threshold: Decimal | None = None,
) -> str:
    direction, is_outgoing = classify_direction(tx, address)
    amount = Decimal(tx.get("value", "0")) / WEI_PER_ETH
    banner = ""
    if is_outgoing and large_outgoing_threshold is not None and amount >= large_outgoing_threshold:
        banner = "🚨 [LARGE WITHDRAWAL / 大額轉出警報]\n"

    timestamp = format_timestamp(tx["timeStamp"])
    tx_hash = tx["hash"]
    return (
        f"{banner}[Internal ETH / 內部轉帳] {direction}\n"
        f"{_wallet_header(address, label, network_name)}\n"
        f"Amount: {format_decimal(amount)} ETH\n"
        f"Time: {timestamp}\n"
        f"TxID: {tx_hash}\n"
        f"{explorer_base.rstrip('/')}/tx/{tx_hash}"
    )


def should_skip_tx(event_type: str, tx: dict[str, Any], alert_zero_value: bool) -> bool:
    if tx.get("isError") == "1" or tx.get("txreceipt_status") == "0":
        return True
    if event_type in {"native", "internal"}:
        try:
            value = Decimal(tx.get("value", "0"))
        except InvalidOperation:
            value = Decimal(0)
        if value == 0 and not alert_zero_value:
            return True
    return False


def process_address_events(
    *,
    address: str,
    label: str | None,
    wallet_state: dict[str, Any],
    state: dict[str, Any],
    events: list[tuple[str, dict[str, Any]]],
    bot_token: str,
    chat_id: str,
    explorer_base: str,
    network_name: str,
    alert_existing: bool,
    alert_zero_value: bool,
    large_outgoing_threshold: Decimal | None,
    state_path: Path | None = None,
) -> int:
    """Process fetched events for one wallet; return number of Telegram alerts sent."""
    seen_order = list(dict.fromkeys(wallet_state.get("seen", [])))[-MAX_SEEN:]
    seen = set(seen_order)

    def mark_seen(key: str) -> None:
        if key not in seen:
            seen.add(key)
            seen_order.append(key)

    initialized = bool(wallet_state.get("initialized"))
    pending: list[tuple[str, dict[str, Any], str]] = []

    for event_type, tx in events:
        key = event_dedup_key(event_type, tx)
        if not key or is_event_seen(event_type, tx, seen):
            continue
        if not initialized and not alert_existing:
            mark_seen(key)
            continue
        pending.append((event_type, tx, key))

    wallet_state["initialized"] = True

    # Sort oldest first by timestamp so Telegram messages arrive chronologically.
    pending.sort(key=lambda item: int(item[1].get("timeStamp", 0)))

    sent_count = 0
    for event_type, tx, key in pending:
        if should_skip_tx(event_type, tx, alert_zero_value):
            mark_seen(key)
            continue

        if event_type == "native":
            msg = tx_message(
                tx,
                address,
                label=label,
                explorer_base=explorer_base,
                network_name=network_name,
                large_outgoing_threshold=large_outgoing_threshold,
            )
        elif event_type == "erc20":
            msg = erc20_tx_message(
                tx,
                address,
                label=label,
                explorer_base=explorer_base,
                network_name=network_name,
            )
        else:
            msg = internal_tx_message(
                tx,
                address,
                label=label,
                explorer_base=explorer_base,
                network_name=network_name,
                large_outgoing_threshold=large_outgoing_threshold,
            )

        send_telegram(bot_token, chat_id, msg)
        mark_seen(key)
        wallet_state["seen"] = seen_order[-MAX_SEEN:]
        save_state(state, state_path=state_path)
        sent_count += 1
        LOG.info("Alert sent (%s) for %s: %s", event_type, address, tx.get("hash"))

    wallet_state["seen"] = seen_order[-MAX_SEEN:]
    save_state(state, state_path=state_path)
    return sent_count


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Monitor Ethereum/EVM public addresses via Etherscan V2 and send Telegram alerts."
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="Run a single polling cycle and exit (useful for testing or scheduled tasks).",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    global STATE_PATH
    args = parse_args(argv)
    load_dotenv()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    STATE_PATH = Path(os.getenv("STATE_FILE", "monitor_state.json"))
    raw_addresses = os.getenv("WATCH_ADDRESSES", "").strip() or os.getenv("WATCH_ADDRESS", "").strip()
    if not raw_addresses:
        raise RuntimeError("Missing required environment variable: WATCH_ADDRESSES or WATCH_ADDRESS")
    try:
        watch_targets = parse_watch_addresses(raw_addresses)
    except ValueError as exc:
        raise RuntimeError(str(exc)) from exc

    api_key = required_env("ETHERSCAN_API_KEY")
    bot_token = required_env("TELEGRAM_BOT_TOKEN")
    chat_id = required_env("TELEGRAM_CHAT_ID")
    chain_id = os.getenv("CHAIN_ID", "1").strip() or "1"
    network_name, explorer_base = resolve_network(chain_id, os.getenv("EXPLORER_BASE_URL"))
    interval = max(15, int(os.getenv("POLL_INTERVAL_SECONDS", "60")))
    alert_existing = parse_bool_env("ALERT_EXISTING_ON_FIRST_RUN", default=False)
    monitor_erc20 = parse_bool_env("MONITOR_ERC20", default=True)
    monitor_internal = parse_bool_env("MONITOR_INTERNAL", default=True)
    alert_zero_value = parse_bool_env("ALERT_ZERO_VALUE_TX", default=False)
    large_outgoing_threshold = parse_optional_decimal_env("LARGE_OUTGOING_ETH_THRESHOLD")

    state = load_state(STATE_PATH)

    actions: list[tuple[str, str]] = [("native", "txlist")]
    if monitor_erc20:
        actions.append(("erc20", "tokentx"))
    if monitor_internal:
        actions.append(("internal", "txlistinternal"))

    LOG.info(
        "Monitoring %d address(es) on %s (chainid=%s; trackers=%s)",
        len(watch_targets),
        network_name,
        chain_id,
        ", ".join(name for name, _ in actions),
    )

    consecutive_errors = 0
    while True:
        cycle_had_error = False
        for label, address in watch_targets:
            state_key = f"{chain_id}:{address.lower()}"
            # Migrate legacy key (address without chain_id) on mainnet to avoid duplicate alerts.
            if state_key not in state and chain_id == "1" and address.lower() in state:
                state[state_key] = state.pop(address.lower())
            wallet_state = state.setdefault(state_key, {"seen": []})

            try:
                events: list[tuple[str, dict[str, Any]]] = []
                for idx, (event_type, action) in enumerate(actions):
                    if idx > 0:
                        time.sleep(0.25)  # Respect Etherscan free-tier per-second rate limit.
                    rows = fetch_etherscan_list(address, api_key, chain_id=chain_id, action=action)
                    events.extend((event_type, row) for row in rows)

                process_address_events(
                    address=address,
                    label=label,
                    wallet_state=wallet_state,
                    state=state,
                    events=events,
                    bot_token=bot_token,
                    chat_id=chat_id,
                    explorer_base=explorer_base,
                    network_name=network_name,
                    alert_existing=alert_existing,
                    alert_zero_value=alert_zero_value,
                    large_outgoing_threshold=large_outgoing_threshold,
                    state_path=STATE_PATH,
                )
            except (requests.RequestException, ValueError, KeyError, RuntimeError) as exc:
                cycle_had_error = True
                LOG.error("Polling failed for %s: %s", address, exc)
            except Exception:
                cycle_had_error = True
                LOG.exception("Unexpected error while polling %s", address)

        if args.once:
            break

        if cycle_had_error:
            consecutive_errors += 1
            sleep_seconds = min(interval * (2 ** min(consecutive_errors, 4)), MAX_BACKOFF_SECONDS)
            LOG.warning("Backing off for %d seconds after error.", sleep_seconds)
        else:
            consecutive_errors = 0
            sleep_seconds = interval

        time.sleep(sleep_seconds)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("Monitor stopped.")
        sys.exit(0)
    except RuntimeError as exc:
        raise SystemExit(str(exc)) from exc
