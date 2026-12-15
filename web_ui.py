"""Local Web UI for Ethereum & Bitcoin watch-only monitors and wallet setup.

Uses only Python's standard library. Binds strictly to 127.0.0.1 (localhost)
and never exposes private keys or raw API secrets in browser responses.
"""

from __future__ import annotations

import argparse
import atexit
from collections import deque
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
from typing import Any
from urllib.parse import urlparse
import webbrowser

import btc_address_tracker as btc_tracker

BASE_DIR = Path(__file__).resolve().parent
UI_HTML_PATH = BASE_DIR / "ui" / "index.html"
ENV_PATH = BASE_DIR / ".env"

SECRET_KEYS = {"ETHERSCAN_API_KEY", "TELEGRAM_BOT_TOKEN"}
PLACEHOLDER_VALUES = {
    "your_etherscan_api_key",
    "123456:your_bot_token",
    "your_numeric_chat_id",
    "0xyourethereumaddress",
}
MANAGED_ENV_KEYS = [
    "ETHERSCAN_API_KEY",
    "TELEGRAM_BOT_TOKEN",
    "TELEGRAM_CHAT_ID",
    "WATCH_ADDRESS",
    "WATCH_ADDRESSES",
    "CHAIN_ID",
    "EXPLORER_BASE_URL",
    "POLL_INTERVAL_SECONDS",
    "ALERT_EXISTING_ON_FIRST_RUN",
    "MONITOR_ERC20",
    "MONITOR_INTERNAL",
    "ALERT_ZERO_VALUE_TX",
    "LARGE_OUTGOING_ETH_THRESHOLD",
    "BTC_WATCH_ADDRESSES",
    "BTC_NETWORK",
    "BTC_POLL_INTERVAL_SECONDS",
    "BTC_ALERT_EXISTING_ON_FIRST_RUN",
    "BTC_ENABLE_TELEGRAM",
    "BTC_LARGE_OUTGOING_THRESHOLD",
]


def parse_env_file(env_path: Path = ENV_PATH) -> dict[str, str]:
    """Read KEY=VALUE entries from a .env file."""
    data: dict[str, str] = {}
    if not env_path.exists():
        return data
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        if key:
            data[key] = value
    return data


def is_placeholder_value(value: str) -> bool:
    cleaned = value.strip().lower()
    if not cleaned:
        return True
    return cleaned in PLACEHOLDER_VALUES or cleaned.startswith("your_") or "your_bot_token" in cleaned


def save_env_updates(updates: dict[str, str], env_path: Path = ENV_PATH) -> dict[str, str]:
    """Merge updates into .env atomically; blank secret fields keep existing values."""
    current = parse_env_file(env_path)
    if "WATCH_ADDRESSES" in updates:
        # Avoid leaving a stale legacy WATCH_ADDRESS (e.g. .env.example placeholder) behind.
        current.pop("WATCH_ADDRESS", None)

    for key, raw_value in updates.items():
        if key not in MANAGED_ENV_KEYS:
            continue
        value = str(raw_value).strip()
        if key in SECRET_KEYS and not value:
            # Leave existing secret untouched if the user submitted an empty field.
            continue
        if value:
            current[key] = value
        else:
            current.pop(key, None)

    lines = ["# Managed by Blockchain Monitor Web UI"]
    written: set[str] = set()
    for key in MANAGED_ENV_KEYS:
        if key in current:
            lines.append(f"{key}={current[key]}")
            written.add(key)
    for key, value in current.items():
        if key not in written:
            lines.append(f"{key}={value}")

    tmp_path = env_path.with_suffix(".env.tmp")
    tmp_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    tmp_path.replace(env_path)
    return current


def mask_env_for_client(env_data: dict[str, str]) -> dict[str, Any]:
    """Return non-secret settings plus boolean flags for stored secrets."""
    values: dict[str, str] = {}
    secrets_configured: dict[str, bool] = {}
    for key in MANAGED_ENV_KEYS:
        raw = env_data.get(key, "")
        if key in SECRET_KEYS:
            secrets_configured[key] = not is_placeholder_value(raw)
            values[key] = ""
        else:
            values[key] = "" if is_placeholder_value(raw) else raw
    return {"values": values, "secrets_configured": secrets_configured}


def is_local_host(host_header: str | None) -> bool:
    if not host_header:
        return False
    hostname = host_header.split(":", 1)[0].strip().lower()
    return hostname in {"127.0.0.1", "localhost"}


def resolve_python_executable(base_dir: Path = BASE_DIR) -> str:
    """Prefer the project's local .venv Python when present; otherwise use sys.executable."""
    candidates = [
        base_dir / ".venv" / "Scripts" / "python.exe",
        base_dir / ".venv" / "bin" / "python",
    ]
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    return sys.executable


class ManagedProcess:
    """Thread-safe wrapper around a single background monitor subprocess."""

    def __init__(self, name: str) -> None:
        self.name = name
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None
        self._logs: deque[str] = deque(maxlen=400)
        self._started_at: str | None = None
        self._last_exit_code: int | None = None

    def _append_log(self, line: str) -> None:
        timestamp = datetime.now(timezone.utc).strftime("%H:%M:%S")
        with self._lock:
            self._logs.append(f"[{timestamp}] {line}")

    def _reader_loop(self, proc: subprocess.Popen[str]) -> None:
        assert proc.stdout is not None
        try:
            for line in proc.stdout:
                cleaned = line.rstrip("\r\n")
                if cleaned:
                    self._append_log(cleaned)
        finally:
            code = proc.wait()
            with self._lock:
                self._last_exit_code = code
                if self._proc is proc:
                    self._proc = None
            self._append_log(f"--- 程序已結束 (exit code: {code}) ---")

    def start(self, cmd: list[str], cwd: Path = BASE_DIR) -> tuple[bool, str]:
        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                return False, f"{self.name} 已在執行中。"
            self._logs.clear()
            self._last_exit_code = None
            env = os.environ.copy()
            env["PYTHONUNBUFFERED"] = "1"
            env["PYTHONIOENCODING"] = "utf-8"
            proc = subprocess.Popen(
                cmd,
                cwd=str(cwd),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=env,
            )
            self._proc = proc
            self._started_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")

        self._append_log(f"啟動命令：{' '.join(cmd)}")
        thread = threading.Thread(target=self._reader_loop, args=(proc,), daemon=True)
        thread.start()
        return True, f"{self.name} 已啟動。"

    def stop(self) -> tuple[bool, str]:
        with self._lock:
            proc = self._proc
        if proc is None or proc.poll() is not None:
            return False, f"{self.name} 目前未執行。"
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
        return True, f"{self.name} 已停止。"

    def status(self) -> dict[str, Any]:
        with self._lock:
            running = self._proc is not None and self._proc.poll() is None
            pid = self._proc.pid if running and self._proc is not None else None
            return {
                "name": self.name,
                "running": running,
                "pid": pid,
                "started_at": self._started_at,
                "last_exit_code": self._last_exit_code,
                "logs": list(self._logs),
            }


class AppState:
    def __init__(self, base_dir: Path = BASE_DIR, env_path: Path = ENV_PATH) -> None:
        self.base_dir = base_dir
        self.env_path = env_path
        self.processes: dict[str, ManagedProcess] = {
            "eth": ManagedProcess("ETH Monitor"),
            "btc": ManagedProcess("BTC Tracker"),
        }

    def stop_all(self) -> None:
        for proc in self.processes.values():
            proc.stop()


def create_eth_keystore(
    output_raw: str,
    password: str,
    confirm: str,
    allow_unsafe_path: bool = False,
    base_dir: Path = BASE_DIR,
) -> dict[str, Any]:
    """Create an encrypted ETH keystore locally without returning the private key."""
    if len(password) < 12 or password != confirm:
        raise ValueError("密碼必須一致且長度至少 12 字元。")

    try:
        from eth_account import Account
        import wallet_setup
    except ImportError as exc:
        raise RuntimeError(
            "尚未安裝 eth-account 套件，請先執行：py -m pip install -r requirements.txt"
        ) from exc

    rel = output_raw.strip() or str(wallet_setup.DEFAULT_KEYSTORE_PATH)
    output = Path(rel)
    if not output.is_absolute():
        output = base_dir / output

    if output.exists():
        raise ValueError(f"檔案已存在，拒絕覆寫：{output}")

    is_safe, warning = wallet_setup.check_keystore_path_safety(output)
    if not is_safe and not allow_unsafe_path:
        raise ValueError(warning or "Keystore 儲存路徑不安全，請改存至 keystores/ 目錄。")

    account = Account.create()
    encrypted = Account.encrypt(account.key, password)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(encrypted, indent=2) + "\n", encoding="utf-8")
    try:
        output.chmod(0o600)
    except OSError:
        pass

    return {
        "address": account.address,
        "keystore_path": str(output.resolve()),
    }


def query_btc_snapshot(address_raw: str, network: str = "mainnet") -> dict[str, Any]:
    """Fetch current BTC balance and latest 5 transactions for one address."""
    if network not in btc_tracker.NETWORK_ENDPOINTS:
        raise ValueError("網路必須為 mainnet 或 testnet。")
    address = btc_tracker.validate_btc_address(address_raw, network=network)
    api_base, explorer_base = btc_tracker.NETWORK_ENDPOINTS[network]
    confirmed, including_mempool = btc_tracker.fetch_balance(address, api_base=api_base)
    txs = btc_tracker.fetch_transactions(address, api_base=api_base)

    recent: list[dict[str, Any]] = []
    for tx in txs[:8]:
        direction, net_change = btc_tracker.summarize_transaction(tx, address)
        txid = tx.get("txid", "")
        recent.append(
            {
                "txid": txid,
                "direction": direction,
                "net_btc": btc_tracker.btc(net_change),
                "net_satoshis": net_change,
                "time": btc_tracker.format_time(tx),
                "confirmed": bool(tx.get("status", {}).get("confirmed")),
                "explorer_url": f"{explorer_base}/tx/{txid}",
            }
        )

    return {
        "address": address,
        "network": network,
        "confirmed_btc": btc_tracker.btc(confirmed),
        "including_mempool_btc": btc_tracker.btc(including_mempool),
        "has_unconfirmed": confirmed != including_mempool,
        "recent_transactions": recent,
    }


def make_handler(app_state: AppState) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _send_json(self, status: int, payload: dict[str, Any]) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _send_html(self, html_bytes: bytes) -> None:
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(html_bytes)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(html_bytes)

        def _read_json_body(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0") or "0")
            if length <= 0:
                return {}
            if length > 1_048_576:
                raise ValueError("Request payload too large.")
            raw = self.rfile.read(length).decode("utf-8")
            data = json.loads(raw)
            if not isinstance(data, dict):
                raise ValueError("JSON body must be an object.")
            return data

        def do_GET(self) -> None:  # noqa: N802
            if not is_local_host(self.headers.get("Host")):
                self._send_json(HTTPStatus.FORBIDDEN, {"error": "Forbidden host header."})
                return

            path = urlparse(self.path).path
            if path in {"/", "/index.html"}:
                if not UI_HTML_PATH.exists():
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "ui/index.html not found."})
                    return
                self._send_html(UI_HTML_PATH.read_bytes())
                return

            if path == "/api/status":
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "eth": app_state.processes["eth"].status(),
                        "btc": app_state.processes["btc"].status(),
                        "python": sys.executable,
                    },
                )
                return

            if path == "/api/env":
                env_data = parse_env_file(app_state.env_path)
                self._send_json(HTTPStatus.OK, mask_env_for_client(env_data))
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found."})

        def do_POST(self) -> None:  # noqa: N802
            if not is_local_host(self.headers.get("Host")):
                self._send_json(HTTPStatus.FORBIDDEN, {"error": "Forbidden host header."})
                return

            path = urlparse(self.path).path
            try:
                body = self._read_json_body()
            except (ValueError, json.JSONDecodeError) as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": f"無效的 JSON 請求：{exc}"})
                return

            try:
                if path == "/api/env":
                    updates = body.get("values", {})
                    if not isinstance(updates, dict):
                        raise ValueError("values 必須為物件格式。")
                    saved = save_env_updates(updates, app_state.env_path)
                    self._send_json(
                        HTTPStatus.OK,
                        {"message": "已儲存設定至 .env", **mask_env_for_client(saved)},
                    )
                    return

                if path == "/api/btc/query":
                    address = str(body.get("address", "")).strip()
                    network = str(body.get("network", "mainnet")).strip().lower()
                    result = query_btc_snapshot(address, network=network)
                    self._send_json(HTTPStatus.OK, result)
                    return

                if path == "/api/btc/start":
                    py_exe = resolve_python_executable(app_state.base_dir)
                    cmd = [py_exe, str(app_state.base_dir / "btc_address_tracker.py")]
                    address = str(body.get("address", "")).strip()
                    network = str(body.get("network", "mainnet")).strip().lower()
                    interval = str(body.get("interval", "")).strip()
                    large_out = str(body.get("large_out_btc", "")).strip()
                    use_telegram = body.get("telegram")
                    once = bool(body.get("once", False))

                    if address:
                        # Validate upfront so invalid input fails fast with a clear message.
                        btc_tracker.parse_btc_targets([address], network=network)
                        cmd.extend(["--address", address])
                    if network == "testnet":
                        cmd.append("--testnet")
                    if interval:
                        cmd.extend(["--interval", str(max(15, int(interval)))])
                    if large_out:
                        btc_tracker.parse_optional_decimal(large_out, "large_out_btc")
                        cmd.extend(["--large-out-btc", large_out])
                    if use_telegram is True:
                        cmd.append("--telegram")
                    elif use_telegram is False:
                        cmd.append("--no-telegram")
                    if once:
                        cmd.append("--once")

                    ok, message = app_state.processes["btc"].start(cmd, cwd=app_state.base_dir)
                    status = HTTPStatus.OK if ok else HTTPStatus.CONFLICT
                    self._send_json(status, {"ok": ok, "message": message})
                    return

                if path == "/api/btc/stop":
                    ok, message = app_state.processes["btc"].stop()
                    self._send_json(HTTPStatus.OK, {"ok": ok, "message": message})
                    return

                if path == "/api/eth/start":
                    py_exe = resolve_python_executable(app_state.base_dir)
                    cmd = [py_exe, str(app_state.base_dir / "monitor.py")]
                    if bool(body.get("once", False)):
                        cmd.append("--once")
                    ok, message = app_state.processes["eth"].start(cmd, cwd=app_state.base_dir)
                    status = HTTPStatus.OK if ok else HTTPStatus.CONFLICT
                    self._send_json(status, {"ok": ok, "message": message})
                    return

                if path == "/api/eth/stop":
                    ok, message = app_state.processes["eth"].stop()
                    self._send_json(HTTPStatus.OK, {"ok": ok, "message": message})
                    return

                if path == "/api/wallet/create":
                    result = create_eth_keystore(
                        output_raw=str(body.get("output_path", "")),
                        password=str(body.get("password", "")),
                        confirm=str(body.get("confirm", "")),
                        allow_unsafe_path=bool(body.get("allow_unsafe_path", False)),
                        base_dir=app_state.base_dir,
                    )
                    self._send_json(HTTPStatus.OK, result)
                    return

                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found."})
            except (ValueError, ConnectionError, RuntimeError) as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            except Exception as exc:  # pragma: no cover - defensive fallback
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": f"內部錯誤：{exc}"})

    return Handler


def create_server(
    host: str = "127.0.0.1",
    port: int = 8765,
    app_state: AppState | None = None,
) -> tuple[ThreadingHTTPServer, AppState]:
    state = app_state or AppState()
    server = ThreadingHTTPServer((host, port), make_handler(state))
    return server, state


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Launch the local Web UI for Ethereum & Bitcoin address monitoring."
    )
    parser.add_argument("--port", type=int, default=8765, help="Local port (default: 8765).")
    parser.add_argument(
        "--no-browser",
        action="store_true",
        help="Do not automatically open the web browser on startup.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    args = parse_args(argv)
    server, state = create_server(host="127.0.0.1", port=args.port)
    atexit.register(state.stop_all)
    url = f"http://127.0.0.1:{server.server_address[1]}"
    print(f"Blockchain Monitor Web UI 已啟動：{url}")
    print("僅限本機連線 (127.0.0.1)。按 Ctrl+C 停止伺服器與所有背景監控。")
    if not args.no_browser:
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n正在停止伺服器與背景監控...")
    finally:
        state.stop_all()
        server.server_close()


if __name__ == "__main__":
    main()
