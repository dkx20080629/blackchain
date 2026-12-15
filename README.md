# 區塊鏈公開地址監控工具（Ethereum & Bitcoin Watch-Only Monitor）

一個可**本機獨立運行、開箱即用**的區塊鏈公開地址監控專案，支援 **Ethereum（含 EVM 測試網、ERC-20 與內部轉帳）**、**Bitcoin（Mainnet / Testnet）**、**Telegram 告警**，並內建**零外部依賴的本機 Web 控制台（UI）**。

> **核心資安原則（Watch-Only）**：所有監控功能僅使用「公開地址」查詢鏈上資料，**絕不接觸、不索取、不傳送私鑰**，也不具備簽署或轉帳能力。詳見 [SECURITY.md](SECURITY.md)。

---

## 快速開始（下載後 1 分鐘啟動）

需要 **Python 3.10 以上**。從 GitHub 下載 ZIP 解壓縮，或透過 Git 複製：

```bash
git clone https://github.com/dkx20080629/blackchain.git
cd blackchain
```

### 方式 A：一鍵啟動本機 Web 控制台（推薦）
- **Windows**：直接雙擊執行 **`start_ui.bat`**（或在終端機輸入 `.\start_ui.bat`）
- **macOS / Linux**：
  ```bash
  chmod +x start_ui.sh
  ./start_ui.sh
  ```

腳本會自動建立 `.env`、初始化 `.venv`、安裝套件，並自動開啟瀏覽器前往 `http://127.0.0.1:8765`。詳細介面說明請參閱 [UI_GUIDE.md](UI_GUIDE.md)。

> 若只使用 **Web UI + Bitcoin 追蹤器**，完全不需要安裝任何第三方套件，直接執行 `py web_ui.py`（或 `python3 web_ui.py`）即可啟動。

### 方式 B：手動設定 Python 環境（CLI 用法）

```powershell
py -m venv .venv
.venv\Scripts\Activate.ps1
py -m pip install -r requirements.txt
Copy-Item .env.example .env
```

---

## 功能特色一覽

| 模組 | 檔案 | 主要功能 |
| :--- | :--- | :--- |
| **本機 Web 控制台** | `web_ui.py`、`ui/index.html` | 僅限 `127.0.0.1` 的深色控制台：BTC 即時查帳、ETH/BTC 背景監控與即時日誌、`.env` 表單管理（密鑰不回傳明文）、本機建立加密錢包。 |
| **Ethereum 監控** | `monitor.py` | 支援多地址與標籤（`Label:0x...`）、主網／Sepolia／Holesky／多 EVM 鏈切換、原生 ETH + ERC-20 + 內部交易、自轉／0 ETH 合約過濾、大額轉出警報、指數退避重試與 Telegram 告警。 |
| **Bitcoin 追蹤器** | `btc_address_tracker.py` | **零第三方依賴**（僅 Python 標準函式庫）；支援 Mainnet / Testnet、多地址與標籤、Mempool → 已確認狀態追蹤、大額轉出警報、可選 Telegram 推播與有序去重狀態。 |
| **本機實驗錢包** | `wallet_setup.py` | 本機密碼學安全亂數產生 ETH 帳戶，以 12+ 字元密碼加密存於 `keystores/`（預設被 `.gitignore` 忽略），含 Git 目錄路徑安全警告。 |

---

## 專案結構

```text
start_ui.bat / start_ui.sh  Windows / macOS / Linux 一鍵啟動腳本
web_ui.py                   本機 Web 控制台伺服器（127.0.0.1，零外部依賴）
ui/index.html               Web 控制台前端頁面（離線自包含，無外部 CDN）
monitor.py                  Ethereum / EVM 鏈上監控與 Telegram 告警
btc_address_tracker.py      Bitcoin 公開地址追蹤器（零外部依賴）
wallet_setup.py             本機建立加密 ETH Keystore
.env.example                設定檔範本（複製為 .env 使用，不提交版控）
requirements.txt            執行期套件（ETH 模組用）
requirements-dev.txt        測試套件（pytest）
tests/                      單元測試與 Web UI HTTP 端點測試
UI_GUIDE.md                 Web UI 操作手冊
SECURITY.md                 資安設計與使用須知
```

---

## 命令列（CLI）使用方式

### 1. Ethereum 錢包建立與監控

```powershell
# 產生本機加密實驗錢包（輸出至 keystores/wallet_keystore.json）
py wallet_setup.py

# 編輯 .env 填入 ETHERSCAN_API_KEY、TELEGRAM_BOT_TOKEN、TELEGRAM_CHAT_ID、WATCH_ADDRESSES 後啟動：
py monitor.py

# 單次輪詢測試（適合驗證設定或搭配系統排程）
py monitor.py --once
```

### 2. Bitcoin 公開地址追蹤

```powershell
# 互動模式（啟動後輸入地址）
py btc_address_tracker.py

# 多地址 + 標籤 + 大額轉出警報 + Telegram 推播
py btc_address_tracker.py -a "Cold:bc1q..." -a "Hot:1A1z..." --large-out-btc 0.01 --telegram

# Bitcoin Testnet 單次查詢
py btc_address_tracker.py --testnet -a "Test:tb1q..." --once
```

---

## 執行自動化測試

不需安裝額外套件即可用標準函式庫執行全數測試：

```powershell
py -m unittest discover -s tests -v
```

或安裝開發套件後使用 `pytest`：

```powershell
py -m pip install -r requirements-dev.txt
pytest -v
```

---

## 免責聲明與授權

- 本專案為教育與自主學習用途之輪詢監控工具，非即時區塊鏈節點服務，請勿將其作為唯一的高頻風控依據；正式主網使用前請先於 Sepolia 或 Bitcoin Testnet 充分測試。
- 採用 [MIT License](LICENSE) 開源釋出。
