"""Track Bitcoin address transactions with Blockstream's public Esplora API.

Uses only Python's standard library. It never requests a private key and cannot
sign or broadcast transactions.
"""

import argparse
import json
import os
import re
import sys
import time
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

NETWORK_ENDPOINTS: dict[str, tuple[str, str]] = {
    "mainnet": ("https://blockstream.info/api", "https://blockstream.info"),
    "testnet": ("https://blockstream.info/testnet/api", "https://blockstream.info/testnet"),
}
API_BASE = NETWORK_ENDPOINTS["mainnet"][0]
TELEGRAM_URL = "https://api.telegram.org/bot{token}/sendMessage"
STATE_FILE = Path(__file__).with_name("btc_monitor_state.json")
SATOSHIS_PER_BTC = Decimal(100_000_000)
POLL_SECONDS = 60
MIN_POLL_SECONDS = 15
MAX_BACKOFF_SECONDS = 300
MAX_REMEMBERED_TXIDS = 5000

MAINNET_BASE58_RE = re.compile(r"^[13][1-9A-HJ-NP-Za-km-z]{25,34}$")
TESTNET_BASE58_RE = re.compile(r"^[mn2][1-9A-HJ-NP-Za-km-z]{25,34}$")
BECH32_CHARSET_RE = re.compile(r"^[02-9ac-hj-np-z]+$")


def load_env_file(env_path: Path | None = None) -> None:
    """Load simple KEY=VALUE pairs from a .env file without external dependencies."""
    path = env_path or Path(__file__).with_name(".env")
    if not path.exists():
        return
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return
    for raw_line in lines:
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        if key and key not in os.environ:
            os.environ[key] = value


def parse_bool_env(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def parse_optional_decimal(raw: str | None, field_name: str) -> Decimal | None:
    if raw is None or not raw.strip():
        return None
    try:
        value = Decimal(raw.strip())
    except InvalidOperation as exc:
        raise ValueError(f"{field_name} 數值格式錯誤：{raw}") from exc
    if value < 0:
        raise ValueError(f"{field_name} 不可為負數：{raw}")
    return value


def validate_btc_address(address: str, network: str = "mainnet") -> str:
    """Validate Bitcoin Base58 or Bech32/Bech32m address format for the chosen network."""
    cleaned = address.strip()
    if not cleaned:
        raise ValueError("Bitcoin 地址不可空白。")

    lower = cleaned.lower()
    expected_hrp = "bc1" if network == "mainnet" else "tb1"
    other_hrp = "tb1" if network == "mainnet" else "bc1"

    if lower.startswith(expected_hrp):
        # BIP-173/350 forbids mixed case in Bech32 addresses.
        if cleaned != lower and cleaned != cleaned.upper():
            raise ValueError(f"Bech32 地址不可混用大小寫：{address}")
        data_part = lower[len(expected_hrp):]
        if not (11 <= len(data_part) <= 87) or not BECH32_CHARSET_RE.match(data_part):
            raise ValueError(f"無效的 {network} Bech32 地址：{address}")
        return cleaned

    if lower.startswith(other_hrp):
        raise ValueError(f"地址網路不符（目前設定為 {network}）：{address}")

    base58_re = MAINNET_BASE58_RE if network == "mainnet" else TESTNET_BASE58_RE
    if base58_re.match(cleaned):
        return cleaned

    raise ValueError(f"無效的 {network} Bitcoin 地址格式：{address}")


def parse_btc_targets(raw_items: list[str], network: str = "mainnet") -> list[tuple[str | None, str]]:
    """Parse comma-separated or repeated targets with optional 'Label:Address' syntax."""
    targets: list[tuple[str | None, str]] = []
    seen_addresses: set[str] = set()
    for entry in raw_items:
        for chunk in entry.split(","):
            item = chunk.strip()
            if not item:
                continue
            label: str | None = None
            address = item
            if ":" in item:
                possible_label, possible_addr = item.rsplit(":", 1)
                label = possible_label.strip() or None
                address = possible_addr.strip()
            validated = validate_btc_address(address, network=network)
            dedup_key = validated.lower() if validated.lower().startswith(("bc1", "tb1")) else validated
            if dedup_key not in seen_addresses:
                seen_addresses.add(dedup_key)
                targets.append((label, validated))
    if not targets:
        raise ValueError("未提供有效的 Bitcoin 地址。")
    return targets


def api_get(path: str, api_base: str = API_BASE) -> Any:
    """Fetch JSON from Esplora using only the standard library."""
    request = Request(
        f"{api_base.rstrip('/')}{path}",
        headers={"User-Agent": "BTC-Address-Tracker/2.0"},
    )
    try:
        with urlopen(request, timeout=20) as response:
            return json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"區塊瀏覽器回應 HTTP {exc.code}: {detail[:200]}") from exc
    except URLError as exc:
        raise ConnectionError(f"無法連線至區塊瀏覽器：{exc.reason}") from exc


def send_telegram(token: str, chat_id: str, message: str) -> None:
    """Send a Telegram message using only Python's standard library."""
    body = json.dumps(
        {"chat_id": chat_id, "text": message, "disable_web_page_preview": True}
    ).encode("utf-8")
    request = Request(
        TELEGRAM_URL.format(token=token),
        data=body,
        headers={"Content-Type": "application/json", "User-Agent": "BTC-Address-Tracker/2.0"},
        method="POST",
    )
    try:
        with urlopen(request, timeout=20) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Telegram API 回應 HTTP {exc.code}: {detail[:200]}") from exc
    except URLError as exc:
        raise ConnectionError(f"無法連線至 Telegram API：{exc.reason}") from exc

    if not payload.get("ok"):
        raise RuntimeError(f"Telegram API 錯誤：{payload}")


def fetch_transactions(address: str, api_base: str = API_BASE) -> list[dict[str, Any]]:
    encoded_address = quote(address, safe="")
    result = api_get(f"/address/{encoded_address}/txs", api_base=api_base)
    if not isinstance(result, list):
        raise RuntimeError("API 回傳格式不符合預期。")
    return result


def fetch_balance(address: str, api_base: str = API_BASE) -> tuple[int, int]:
    """Return confirmed and mempool-adjusted balance, in satoshis."""
    encoded_address = quote(address, safe="")
    info = api_get(f"/address/{encoded_address}", api_base=api_base)
    try:
        chain = info["chain_stats"]
        mempool = info["mempool_stats"]
        confirmed = chain["funded_txo_sum"] - chain["spent_txo_sum"]
        pending_change = mempool["funded_txo_sum"] - mempool["spent_txo_sum"]
        return confirmed, confirmed + pending_change
    except (KeyError, TypeError) as exc:
        raise RuntimeError("API 回傳的地址餘額資料格式不符合預期。") from exc


def read_state(state_file: Path = STATE_FILE) -> dict[str, Any]:
    if not state_file.exists():
        return {}
    try:
        state = json.loads(state_file.read_text(encoding="utf-8"))
        return state if isinstance(state, dict) else {}
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"讀取狀態檔失敗 ({state_file})：{exc}") from exc


def write_state(state: dict[str, Any], state_file: Path = STATE_FILE) -> None:
    temp_file = state_file.with_suffix(state_file.suffix + ".tmp")
    temp_file.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    temp_file.replace(state_file)


def btc(satoshis: int) -> str:
    value = Decimal(satoshis) / SATOSHIS_PER_BTC
    return f"{value:.8f} BTC"


def summarize_transaction(tx: dict[str, Any], address: str) -> tuple[str, int]:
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


def format_time(tx: dict[str, Any]) -> str:
    status = tx.get("status", {})
    if not status.get("confirmed"):
        return "尚未確認（Mempool）"
    block_time = status.get("block_time")
    block_height = status.get("block_height")
    height_suffix = f" (區塊 #{block_height})" if block_height else ""
    if not block_time:
        return f"已確認（時間未知）{height_suffix}"
    formatted = datetime.fromtimestamp(block_time, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    return f"{formatted}{height_suffix}"


def format_activity_message(
    tx: dict[str, Any],
    address: str,
    *,
    label: str | None = None,
    network: str = "mainnet",
    explorer_base: str = "https://blockstream.info",
    is_confirmation_update: bool = False,
    large_outgoing_threshold: Decimal | None = None,
) -> str:
    direction, net_change = summarize_transaction(tx, address)
    txid = tx.get("txid", "未知")
    net_btc = abs(Decimal(net_change)) / SATOSHIS_PER_BTC
    is_large_outgoing = (
        not is_confirmation_update
        and net_change < 0
        and large_outgoing_threshold is not None
        and net_btc >= large_outgoing_threshold
    )

    lines: list[str] = []
    if is_large_outgoing:
        lines.append("🚨 [大額轉出警報]")
    if is_confirmation_update:
        lines.append("✅ [BTC] 交易已確認")
    else:
        lines.append("[BTC] 偵測到新的交易")

    wallet_line = f"{label} ({address})" if label else address
    lines.extend(
        [
            f"網路：{network}",
            f"地址：{wallet_line}",
            f"方向：{direction}",
            f"地址淨變化：{btc(net_change)}",
            f"狀態／時間：{format_time(tx)}",
            f"TxID：{txid}",
            f"瀏覽器：{explorer_base.rstrip('/')}/tx/{txid}",
        ]
    )
    return "\n".join(lines)


def format_balance_summary(
    address: str,
    confirmed: int,
    including_mempool: int,
    *,
    label: str | None = None,
) -> str:
    now_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    wallet_line = f"{label} ({address})" if label else address
    lines = [
        f"[{now_utc}] 地址：{wallet_line}",
        f"已確認可花費餘額：{btc(confirmed)}",
    ]
    if confirmed != including_mempool:
        lines.append(f"計入未確認交易後的可花費餘額：約 {btc(including_mempool)}")
    return "\n".join(lines)


def process_address_poll(
    *,
    address: str,
    label: str | None,
    address_state: dict[str, Any],
    transactions: list[dict[str, Any]],
    network: str = "mainnet",
    explorer_base: str = "https://blockstream.info",
    alert_existing: bool = False,
    large_outgoing_threshold: Decimal | None = None,
) -> list[str]:
    """Process one address's fetched transactions, mutating address_state in order.

    Returns a chronological list of alert messages for new transactions and
    mempool-to-confirmed transitions.
    """
    seen_order = list(dict.fromkeys(address_state.get("seen_txids", [])))[-MAX_REMEMBERED_TXIDS:]
    seen_set = set(seen_order)
    tx_confirmed_raw = address_state.get("tx_confirmed")
    tx_confirmed: dict[str, bool] = dict(tx_confirmed_raw) if isinstance(tx_confirmed_raw, dict) else {}

    initialized = bool(address_state.get("initialized"))

    def record_tx(txid: str, confirmed: bool) -> None:
        if txid not in seen_set:
            seen_set.add(txid)
            seen_order.append(txid)
        tx_confirmed[txid] = confirmed

    alerts: list[str] = []

    if not initialized and not alert_existing:
        # Preserve chronological order (oldest -> newest) when establishing baseline.
        for tx in reversed(transactions):
            txid = tx.get("txid")
            if txid:
                record_tx(txid, bool(tx.get("status", {}).get("confirmed")))
        address_state["initialized"] = True
    else:
        # Esplora returns newest first; process oldest first for readable alert order.
        for tx in reversed(transactions):
            txid = tx.get("txid")
            if not txid:
                continue
            is_confirmed = bool(tx.get("status", {}).get("confirmed"))

            if txid not in seen_set:
                alerts.append(
                    format_activity_message(
                        tx,
                        address,
                        label=label,
                        network=network,
                        explorer_base=explorer_base,
                        is_confirmation_update=False,
                        large_outgoing_threshold=large_outgoing_threshold,
                    )
                )
                record_tx(txid, is_confirmed)
            elif tx_confirmed.get(txid) is False and is_confirmed:
                alerts.append(
                    format_activity_message(
                        tx,
                        address,
                        label=label,
                        network=network,
                        explorer_base=explorer_base,
                        is_confirmation_update=True,
                        large_outgoing_threshold=large_outgoing_threshold,
                    )
                )
                tx_confirmed[txid] = True
            elif txid not in tx_confirmed:
                # Backfill confirmation status for legacy state files without triggering alerts.
                tx_confirmed[txid] = is_confirmed

        address_state["initialized"] = True

    trimmed_order = seen_order[-MAX_REMEMBERED_TXIDS:]
    retained = set(trimmed_order)
    address_state["seen_txids"] = trimmed_order
    address_state["tx_confirmed"] = {k: v for k, v in tx_confirmed.items() if k in retained}
    return alerts


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Track Bitcoin public addresses via Blockstream Esplora API (watch-only)."
    )
    parser.add_argument(
        "-a",
        "--address",
        action="append",
        dest="addresses",
        help="Bitcoin address to monitor (repeatable or comma-separated; supports Label:Address).",
    )
    parser.add_argument(
        "--testnet",
        action="store_true",
        help="Monitor Bitcoin testnet instead of mainnet.",
    )
    parser.add_argument(
        "--interval",
        type=int,
        help=f"Polling interval in seconds (minimum {MIN_POLL_SECONDS}, default {POLL_SECONDS}).",
    )
    parser.add_argument(
        "--state-file",
        type=Path,
        help="Path to JSON deduplication state file.",
    )
    parser.add_argument(
        "--alert-existing",
        action="store_true",
        help="Emit alerts for recent transactions on the very first run.",
    )
    parser.add_argument(
        "--large-out-btc",
        help="Threshold in BTC to highlight large outgoing transfers.",
    )
    tg_group = parser.add_mutually_exclusive_group()
    tg_group.add_argument(
        "--telegram",
        action="store_true",
        help="Enable Telegram notifications (requires TELEGRAM_BOT_TOKEN & TELEGRAM_CHAT_ID).",
    )
    tg_group.add_argument(
        "--no-telegram",
        action="store_true",
        help="Disable Telegram notifications even if enabled in .env.",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="Run one polling pass and exit.",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Print balance on every polling cycle even when unchanged.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    load_env_file()
    args = parse_args(argv)

    network = "testnet" if args.testnet else os.getenv("BTC_NETWORK", "mainnet").strip().lower()
    if network not in NETWORK_ENDPOINTS:
        raise SystemExit(f"不支援的網路設定：{network}（請使用 mainnet 或 testnet）")
    api_base, explorer_base = NETWORK_ENDPOINTS[network]

    raw_addresses: list[str] = list(args.addresses or [])
    if not raw_addresses:
        env_addrs = (
            os.getenv("BTC_WATCH_ADDRESSES", "").strip()
            or os.getenv("BTC_WATCH_ADDRESS", "").strip()
        )
        if env_addrs:
            raw_addresses.append(env_addrs)
    if not raw_addresses:
        entered = input(f"輸入要追蹤的 Bitcoin ({network}) 公開地址（可多筆以逗號分隔）：").strip()
        if entered:
            raw_addresses.append(entered)

    try:
        targets = parse_btc_targets(raw_addresses, network=network)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc

    interval_raw = args.interval or int(os.getenv("BTC_POLL_INTERVAL_SECONDS", str(POLL_SECONDS)))
    interval = max(MIN_POLL_SECONDS, interval_raw)
    state_file = args.state_file or Path(os.getenv("BTC_STATE_FILE", str(STATE_FILE)))
    alert_existing = args.alert_existing or parse_bool_env("BTC_ALERT_EXISTING_ON_FIRST_RUN", False)

    threshold_raw = args.large_out_btc or os.getenv("BTC_LARGE_OUTGOING_THRESHOLD")
    try:
        large_outgoing_threshold = parse_optional_decimal(
            threshold_raw, "BTC_LARGE_OUTGOING_THRESHOLD"
        )
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc

    if args.telegram:
        enable_telegram = True
    elif args.no_telegram:
        enable_telegram = False
    else:
        enable_telegram = parse_bool_env("BTC_ENABLE_TELEGRAM", False)

    tg_token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    tg_chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if enable_telegram and (not tg_token or not tg_chat_id):
        raise SystemExit(
            "已啟用 Telegram 通知，但缺少 TELEGRAM_BOT_TOKEN 或 TELEGRAM_CHAT_ID。"
        )

    try:
        state = read_state(state_file)
    except RuntimeError as exc:
        raise SystemExit(f"無法開始監控：{exc}") from exc

    last_balances: dict[str, tuple[int, int]] = {}
    print(
        f"開始追蹤 {len(targets)} 個 Bitcoin ({network}) 地址，"
        f"每 {interval} 秒查詢一次（Telegram 通知：{'開啟' if enable_telegram else '關閉'}）。按 Ctrl+C 停止。"
    )

    consecutive_errors = 0
    while True:
        cycle_had_error = False
        for label, address in targets:
            state_key = address if network == "mainnet" else f"{network}:{address}"
            is_first_seen = state_key not in state
            address_state = state.setdefault(
                state_key, {"initialized": False, "seen_txids": [], "tx_confirmed": {}}
            )
            try:
                transactions = fetch_transactions(address, api_base=api_base)
                balance = fetch_balance(address, api_base=api_base)

                alerts = process_address_poll(
                    address=address,
                    label=label,
                    address_state=address_state,
                    transactions=transactions,
                    network=network,
                    explorer_base=explorer_base,
                    alert_existing=alert_existing,
                    large_outgoing_threshold=large_outgoing_threshold,
                )

                prev_balance = last_balances.get(state_key)
                if prev_balance is None or prev_balance != balance or alerts or args.verbose:
                    print("\n" + format_balance_summary(address, balance[0], balance[1], label=label))
                    if is_first_seen and not alert_existing:
                        print(
                            f"已連線並建立基準：目前查到 {len(address_state['seen_txids'])} 筆近期交易；"
                            "之後的新交易與確認狀態會顯示在這裡。"
                        )
                last_balances[state_key] = balance

                for alert_text in alerts:
                    print("\n" + alert_text)
                    if enable_telegram:
                        send_telegram(tg_token, tg_chat_id, alert_text)

                write_state(state, state_file=state_file)
            except (ConnectionError, RuntimeError, ValueError, KeyError) as exc:
                cycle_had_error = True
                print(f"查詢 {address} 失敗：{exc}")
            except KeyboardInterrupt:
                print("\n已停止追蹤。")
                return

        if args.once:
            break

        if cycle_had_error:
            consecutive_errors += 1
            sleep_seconds = min(interval * (2 ** min(consecutive_errors, 4)), MAX_BACKOFF_SECONDS)
            print(f"{sleep_seconds} 秒後重試...")
        else:
            consecutive_errors = 0
            sleep_seconds = interval

        time.sleep(sleep_seconds)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\n已停止追蹤。")
        sys.exit(0)
