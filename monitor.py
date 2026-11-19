"""Poll Etherscan for native ETH activity and send Telegram alerts."""

import json
import logging
import os
import sys
import time
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

import requests
from dotenv import load_dotenv

ETHERSCAN_URL = "https://api.etherscan.io/v2/api"
TELEGRAM_URL = "https://api.telegram.org/bot{token}/sendMessage"
WEI_PER_ETH = Decimal("1000000000000000000")
STATE_PATH = Path(os.getenv("STATE_FILE", "monitor_state.json"))
MAX_SEEN = 1000
LOG = logging.getLogger("address-monitor")


def required_env(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise RuntimeError(f"Missing required environment variable: {name}")
    return value


def load_state() -> dict[str, Any]:
    if not STATE_PATH.exists():
        return {}
    try:
        data = json.loads(STATE_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Cannot read state file {STATE_PATH}: {exc}") from exc


def save_state(state: dict[str, Any]) -> None:
    temp_path = STATE_PATH.with_suffix(STATE_PATH.suffix + ".tmp")
    temp_path.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    temp_path.replace(STATE_PATH)


def fetch_transactions(address: str, api_key: str) -> list[dict[str, Any]]:
    params = {
        "chainid": "1",  # Ethereum mainnet; use a different chain ID for another EVM network.
        "module": "account",
        "action": "txlist",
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
    if payload.get("message") == "No transactions found":
        return []
    raise RuntimeError(f"Etherscan API error: {payload.get('result', payload)}")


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


def tx_message(tx: dict[str, Any], address: str) -> str:
    outgoing = tx.get("from", "").lower() == address.lower()
    direction = "Withdrawal / 轉出" if outgoing else "Deposit / 轉入"
    amount = Decimal(tx.get("value", "0")) / WEI_PER_ETH
    timestamp = datetime.fromtimestamp(int(tx["timeStamp"]), tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    return (
        f"{direction}\nAmount: {amount.normalize()} ETH\nTime: {timestamp}\n"
        f"TxID: {tx['hash']}\nhttps://etherscan.io/tx/{tx['hash']}"
    )


def main() -> None:
    global STATE_PATH
    load_dotenv()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    STATE_PATH = Path(os.getenv("STATE_FILE", "monitor_state.json"))
    address = required_env("WATCH_ADDRESS")
    api_key = required_env("ETHERSCAN_API_KEY")
    bot_token = required_env("TELEGRAM_BOT_TOKEN")
    chat_id = required_env("TELEGRAM_CHAT_ID")
    interval = max(15, int(os.getenv("POLL_INTERVAL_SECONDS", "60")))
    alert_existing = os.getenv("ALERT_EXISTING_ON_FIRST_RUN", "false").lower() in {"1", "true", "yes"}
    state = load_state()
    address_key = address.lower()
    wallet_state = state.setdefault(address_key, {"seen": []})
    seen_order = list(dict.fromkeys(wallet_state.get("seen", [])))[-MAX_SEEN:]
    seen = set(seen_order)

    LOG.info("Monitoring public address %s on Ethereum mainnet", address)
    while True:
        try:
            transactions = fetch_transactions(address, api_key)
            if not wallet_state.get("initialized"):
                if alert_existing:
                    pending = [tx for tx in transactions if tx.get("hash") not in seen]
                else:
                    # Establish a baseline on first run to avoid notifying on old history.
                    pending = []
                    for tx in transactions:
                        tx_hash = tx.get("hash")
                        if tx_hash and tx_hash not in seen:
                            seen.add(tx_hash)
                            seen_order.append(tx_hash)
                wallet_state["initialized"] = True
            else:
                pending = [tx for tx in transactions if tx.get("hash") and tx["hash"] not in seen]

            # Etherscan sorts newest first; send oldest first for a readable alert sequence.
            for tx in reversed(pending):
                if tx.get("isError") == "1" or tx.get("txreceipt_status") == "0":
                    seen.add(tx["hash"])
                    seen_order.append(tx["hash"])
                    continue
                send_telegram(bot_token, chat_id, tx_message(tx, address))
                seen.add(tx["hash"])
                seen_order.append(tx["hash"])
                wallet_state["seen"] = seen_order[-MAX_SEEN:]
                save_state(state)  # Persist each delivered alert to avoid replay after a later failure.
                LOG.info("Alert sent for transaction %s", tx["hash"])

            wallet_state["seen"] = seen_order[-MAX_SEEN:]
            save_state(state)
        except (requests.RequestException, ValueError, KeyError, RuntimeError) as exc:
            LOG.error("Polling cycle failed: %s", exc)
        except Exception:
            LOG.exception("Unexpected error in polling cycle")
        time.sleep(interval)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("Monitor stopped.")
        sys.exit(0)
    except RuntimeError as exc:
        raise SystemExit(str(exc)) from exc
