"""Track new Bitcoin address transactions with Blockstream's public Esplora API.

Uses only Python's standard library. It never requests a private key and cannot
sign or broadcast transactions.
"""

import json
import time
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen


API_BASE = "https://blockstream.info/api"
STATE_FILE = Path(__file__).with_name("btc_monitor_state.json")
SATOSHIS_PER_BTC = Decimal(100_000_000)
POLL_SECONDS = 60
MAX_REMEMBERED_TXIDS = 5000


def api_get(path: str):
    """Fetch JSON from Esplora using only the standard library."""
    request = Request(
        f"{API_BASE}{path}",
        headers={"User-Agent": "BTC-Address-Tracker/1.0"},
    )
    try:
        with urlopen(request, timeout=20) as response:
            return json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"區塊瀏覽器回應 HTTP {exc.code}: {detail[:200]}") from exc
    except URLError as exc:
        raise ConnectionError(f"無法連線至區塊瀏覽器：{exc.reason}") from exc


def fetch_transactions(address: str) -> list[dict]:
    encoded_address = quote(address, safe="")
    result = api_get(f"/address/{encoded_address}/txs")
    if not isinstance(result, list):
        raise RuntimeError("API 回傳格式不符合預期。")
    return result


def fetch_balance(address: str) -> tuple[int, int]:
    """Return confirmed and mempool-adjusted balance, in satoshis."""
    encoded_address = quote(address, safe="")
    info = api_get(f"/address/{encoded_address}")
    try:
        chain = info["chain_stats"]
        mempool = info["mempool_stats"]
        confirmed = chain["funded_txo_sum"] - chain["spent_txo_sum"]
        pending_change = mempool["funded_txo_sum"] - mempool["spent_txo_sum"]
        return confirmed, confirmed + pending_change
    except (KeyError, TypeError) as exc:
        raise RuntimeError("API 回傳的地址餘額資料格式不符合預期。") from exc


def read_state() -> dict:
    if not STATE_FILE.exists():
        return {}
    try:
        state = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        return state if isinstance(state, dict) else {}
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"讀取狀態檔失敗 ({STATE_FILE})：{exc}") from exc


def write_state(state: dict) -> None:
    temp_file = STATE_FILE.with_suffix(".tmp")
    temp_file.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    temp_file.replace(STATE_FILE)


def btc(satoshis: int) -> str:
    value = Decimal(satoshis) / SATOSHIS_PER_BTC
    return f"{value:.8f} BTC"


def summarize_transaction(tx: dict, address: str) -> tuple[str, int]:
    """Return direction and the address's net BTC change, in satoshis."""
    sat_received = sum(
        output.get("value", 0)
        for output in tx.get("vout", [])
        if output.get("scriptpubkey_address") == address
    )
    sat_spent = sum(
        (item.get("prevout") or {}).get("value", 0)
        for item in tx.get("vin", [])
        if (item.get("prevout") or {}).get("scriptpubkey_address") == address
    )
    net_change = sat_received - sat_spent

    if net_change > 0:
        direction = "轉入"
    elif net_change < 0:
        direction = "轉出"
    else:
        direction = "地址有參與，淨額為 0"
    return direction, net_change


def format_time(tx: dict) -> str:
    status = tx.get("status", {})
    if not status.get("confirmed"):
        return "尚未確認（Mempool）"
    block_time = status.get("block_time")
    if not block_time:
        return "已確認（時間未知）"
    return datetime.fromtimestamp(block_time, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def print_activity(tx: dict, address: str) -> None:
    direction, net_change = summarize_transaction(tx, address)
    txid = tx.get("txid", "未知")
    print("\n偵測到新的 BTC 交易")
    print(f"方向：{direction}")
    print(f"地址淨變化：{btc(net_change)}")
    print(f"狀態／時間：{format_time(tx)}")
    print(f"TxID：{txid}")
    print(f"瀏覽器：https://blockstream.info/tx/{txid}")


def print_balance(address: str) -> None:
    confirmed, including_mempool = fetch_balance(address)
    print(f"\n地址：{address}")
    print(f"已確認可花費餘額：{btc(confirmed)}")
    if confirmed != including_mempool:
        print(f"計入未確認交易後的可花費餘額：約 {btc(including_mempool)}")


def main() -> None:
    address = input("輸入要追蹤的 Bitcoin 公開地址：").strip()
    if not address:
        raise SystemExit("地址不可空白。")

    try:
        state = read_state()
        transactions = fetch_transactions(address)
        print_balance(address)
    except (ConnectionError, RuntimeError) as exc:
        raise SystemExit(f"無法開始監控：{exc}") from exc

    address_state = state.get(address)
    if address_state is None:
        # Baseline current activity so the first run won't replay the address history.
        known_txids = [tx["txid"] for tx in transactions if tx.get("txid")]
        state[address] = {"initialized": True, "seen_txids": known_txids[-MAX_REMEMBERED_TXIDS:]}
        write_state(state)
        print(f"已連線並建立基準：{address}")
        print(f"目前查到 {len(known_txids)} 筆近期交易；之後的新交易會顯示在這裡。")
    else:
        print(f"已開始追蹤：{address}")

    known_txids = set(state[address].get("seen_txids", []))
    print(f"每 {POLL_SECONDS} 秒查詢一次。按 Ctrl+C 停止。")

    while True:
        try:
            transactions = fetch_transactions(address)
            print_balance(address)
            new_transactions = [
                tx for tx in transactions
                if tx.get("txid") and tx["txid"] not in known_txids
            ]

            # Esplora returns newest first; display a batch in chronological order.
            for tx in reversed(new_transactions):
                print_activity(tx, address)
                known_txids.add(tx["txid"])

            # Save each scan so restarting the script won't repeat notifications.
            if new_transactions:
                state[address]["seen_txids"] = list(known_txids)[-MAX_REMEMBERED_TXIDS:]
                write_state(state)
        except (ConnectionError, RuntimeError, ValueError, KeyError) as exc:
            print(f"查詢失敗，{POLL_SECONDS} 秒後重試：{exc}")
        except KeyboardInterrupt:
            print("\n已停止追蹤。")
            return

        time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\n已停止追蹤。")
