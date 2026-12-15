# 區塊鏈公開地址監控與告警（Ethereum & Bitcoin）

這是資安自主學習用的最小可運作範例，示範如何在**不接觸、不暴露私鑰（Watch-only）**的前提下，於本機安全產生錢包並監控 **Ethereum（含 EVM 測試網、ERC-20 與內部轉帳）** 及 **Bitcoin（Mainnet / Testnet）** 的鏈上活動。

## 專案架構

```text
wallet_setup.py          本機產生 Ethereum 帳戶，輸出密碼加密 keystore（預設於 keystores/）與公開地址
monitor.py               輪詢 Etherscan V2（原生 ETH / ERC-20 / 內部交易），發送 Telegram 告警
btc_address_tracker.py   零依賴追蹤 Bitcoin 地址餘額、Mempool→已確認狀態，支援選配 Telegram 告警
web_ui.py                本機 Web 控制台伺服器（127.0.0.1，零外部依賴）
ui/index.html            Web 控制台前端頁面
UI_GUIDE.md              Web 使用者介面操作說明
tests/                   單元測試（unittest / pytest 相容）
.github/workflows/ci.yml GitHub Actions 自動測試流程
.env                     API、Bot 與監控地址設定（由 .env.example 複製，不提交版控）
requirements.txt         執行期套件（ETH 模組用；BTC 模組僅需 Python 標準函式庫）
requirements-dev.txt     開發與測試套件（pytest）
```

## 安裝與設定

建議使用 Python 3.10 以上，於專案目錄執行：

```powershell
py -m venv .venv
.venv\Scripts\Activate.ps1
py -m pip install -r requirements.txt
Copy-Item .env.example .env
```

> 若只執行 `btc_address_tracker.py`，不需要安裝任何第三方套件，直接使用 Python 3.10+ 即可。

### 憑證與 `.env` 設定
1. **Etherscan V2 API Key**：填入 `.env` 的 `ETHERSCAN_API_KEY`。
2. **Telegram Bot**：透過 BotFather 建立 Bot，填入 `TELEGRAM_BOT_TOKEN`；先傳一則訊息給 Bot，再取得並填入 `TELEGRAM_CHAT_ID`。
3. 切勿把 `.env`、API Key、Bot Token 或 keystore 提交至版本控制。

---

## 一、Ethereum：本機錢包建立與監控

### 1. 產生實驗錢包（第一階段）

```powershell
py wallet_setup.py
```

- 以密碼學安全亂數在本機產生帳戶，要求設定至少 12 字元密碼並加密存為 JSON keystore。
- 預設儲存路徑為 `keystores/wallet_keystore.json`（已被 `.gitignore` 忽略）。若自訂路徑位於 Git 倉庫內且不符合忽略規則，程式會主動發出安全警告。
- 將輸出的**公開地址**填入 `.env` 的 `WATCH_ADDRESS` 或 `WATCH_ADDRESSES`。

### 2. 啟動 ETH 監控（第二階段）

```powershell
py monitor.py
# 單次輪詢測試（適合排程或驗證設定）：
py monitor.py --once
```

#### 主要功能與 `.env` 參數
- **多地址與標籤**：支援 `WATCH_ADDRESSES=Main:0x...,Cold:0x...`（向下相容單一 `WATCH_ADDRESS`），啟動前會驗證 `0x` + 40 hex 格式。
- **測試網／多鏈切換**：透過 `CHAIN_ID` 切換網路（`1` = Mainnet、`11155111` = Sepolia、`17000` = Holesky），自動對應區塊瀏覽器網址（也可用 `EXPLORER_BASE_URL` 自訂）。
- **交易類型**：同時支援原生 ETH（`txlist`）、ERC-20 代幣轉帳（`MONITOR_ERC20=true`）與內部交易（`MONITOR_INTERNAL=true`）。
- **雜訊過濾與分類**：自動區分「轉入」、「轉出」、「自轉」與「合約互動」；預設略過 `0 ETH` 原生合約呼叫（可用 `ALERT_ZERO_VALUE_TX=true` 開啟）。
- **大額轉出警報**：設定 `LARGE_OUTGOING_ETH_THRESHOLD=0.5` 時，單筆原生／內部轉出達門檻即附帶 `🚨 [LARGE WITHDRAWAL / 大額轉出警報]` 標示。
- **穩定性**：預設每 60 秒查詢一次（最低 15 秒）；連續失敗會自動指數退避（最高 300 秒），並將去重狀態原子寫入 `monitor_state.json`。

---

## 二、Bitcoin：公開地址追蹤器

`btc_address_tracker.py` 僅使用 Python 標準函式庫，透過 Blockstream 公開 Esplora API 查詢，不需 API key。

```powershell
# 互動模式（啟動後輸入地址）
py btc_address_tracker.py

# 命令列多地址 + 標籤 + 大額轉出警報 + Telegram 通知
py btc_address_tracker.py -a "Cold:bc1q..." -a "Hot:1A1z..." --large-out-btc 0.01 --telegram

# 測試網單次查詢
py btc_address_tracker.py --testnet -a "Test:tb1q..." --once
```

也可以在 `.env` 設定 `BTC_WATCH_ADDRESSES`、`BTC_NETWORK`、`BTC_ENABLE_TELEGRAM=true`、`BTC_LARGE_OUTGOING_THRESHOLD` 後直接執行 `py btc_address_tracker.py`。

#### 主要功能
- **網路與格式驗證**：支援 Mainnet（`1...`、`3...`、`bc1...`）與 Testnet（`m/n/2...`、`tb1...`），拒絕混用網路或格式錯誤的地址。
- **Mempool → 已確認追蹤**：未確認交易進入 Mempool 時先提醒，待上鏈確認後自動再發送一則 `✅ [BTC] 交易已確認（區塊高度）` 更新。
- **無洗版輸出**：僅於首次連線、餘額變動或有新事件時印出時間戳與餘額（加 `--verbose` 可每輪顯示）。
- **有序去重狀態**：以有序清單保留最新 5000 筆 TxID 並原子寫入 `btc_monitor_state.json`，避免截斷時誤刪新交易。

---

## 三、本機 Web 使用者介面（UI）

若希望透過瀏覽器操作監控、查詢餘額、編輯 `.env` 與建立實驗錢包，可直接執行：

```powershell
py web_ui.py
```

詳細分頁操作與資安設計說明請參閱 [UI_GUIDE.md](UI_GUIDE.md)。

---

## 四、執行單元測試

不需安裝額外套件即可用標準函式庫執行：

```powershell
py -m unittest discover -s tests -v
```

或安裝開發套件後以 `pytest` 執行：

```powershell
py -m pip install -r requirements-dev.txt
pytest -v
```

---

## 資安概念提醒

- **公私鑰分離**：公開地址可安心用於查帳與監控；私鑰與 keystore 絕不可上傳至瀏覽器、雲端 API、聊天機器人或 Git 儲存庫。
- **唯讀設計**：`monitor.py` 與 `btc_address_tracker.py` 不載入私鑰，也不具備簽署或廣播交易的能力。
- **最小權限與先測後上**：正式主網操作前先在 Sepolia（ETH）或 Bitcoin Testnet 演練；留意鏈上地址公開後的交易關聯性隱私風險。
