# Ethereum 公鑰地址監控與 Telegram 告警

這是資安自主學習用的最小可運作範例，分為本機錢包實驗與鏈上監控兩階段。此版本監控 Ethereum mainnet 的原生 ETH 交易（不是 ERC-20 代幣或 NFT），透過 Etherscan API 查詢，並以 Telegram Bot 發送通知。

## 專案架構

```text
wallet_setup.py       本機產生 Ethereum 帳戶，輸出加密 keystore 和公鑰地址
monitor.py            輪詢 Etherscan、比對 TxID、發送 Telegram 告警
.env                  API、Bot、監控地址設定（由 .env.example 複製，不提交版控）
monitor_state.json    本機去重狀態（自動建立，不提交版控）
requirements.txt      Python 套件
```

## 安裝與設定

建議使用 Python 3.10 以上，於專案目錄執行：

```powershell
py -m venv .venv
.venv\Scripts\Activate.ps1
py -m pip install -r requirements.txt
Copy-Item .env.example .env
```

取得 Etherscan API key，並在 `.env` 填入 `ETHERSCAN_API_KEY`。在 Telegram 透過 BotFather 建立 bot，將 token 填入 `TELEGRAM_BOT_TOKEN`；先對 bot 傳訊息，再取得並填入自己的 `TELEGRAM_CHAT_ID`。不要把 token 貼到公開儲存庫。

## 第一階段：產生實驗地址

```powershell
py wallet_setup.py
```

程式會在本機以安全亂數建立 Ethereum 帳戶，要求設定至少 12 字元密碼，並將私鑰存入密碼加密的 JSON keystore。將輸出的地址填入 `.env` 的 `WATCH_ADDRESS`。切勿把 keystore 或密碼上傳至瀏覽器、雲端 API、聊天機器人或版控；離線備份 keystore 與密碼。監控模組只讀取公鑰地址，沒有載入或解密私鑰的程式碼。新地址尚未有 ETH 時，可只用來接收測試網或小額資產並觀察告警。

## 第二階段：啟動監控

```powershell
py monitor.py
```

預設每 60 秒查詢一次；`POLL_INTERVAL_SECONDS` 最低限制為 15 秒，請遵守 API 服務的使用限制。第一次啟動會建立既有交易基準，不會通知歷史交易，以免一次收到大量舊訊息；若要在首次啟動通知查詢結果中的交易，將 `ALERT_EXISTING_ON_FIRST_RUN=true`。後續 TxID 會寫入 `monitor_state.json` 去重。用 `Ctrl+C` 停止；要常駐 24/7，需在自己的主機或伺服器上以服務管理器維持程序運作並監控程序狀態。

## 告警內容與限制

每筆通知包含方向、ETH 數量、UTC 時間、TxID 與 Etherscan 交易連結。錯誤交易不發通知。查詢 API 有速率限制，程式遇到錯誤會記錄並於下一輪重試。輪詢每次最多取得最新 100 筆；若停機期間超過此範圍，較早交易可能無法由此簡化範例補齊。這是教育用輪詢器，非即時推送服務。需要涵蓋 ERC-20、NFT、內部交易或更低延遲時，應分別加入相應 API 查詢或使用 WebSocket/節點事件訂閱，並設計區塊確認、重組與重試策略。

## 資安概念

- 地址是公鑰衍生的識別資訊，可公開用來查帳；私鑰是控制資產的秘密，絕不可交給監控服務。
- HTTPS API 只接收待監控地址及查詢參數；此專案不簽署、不廣播交易，也不將私鑰傳出本機。
- Telegram Bot token 和 Etherscan API key 仍屬敏感憑證，放在本機 `.env` 並限制主機帳號權限。
- 使用正式主網前先用小額或測試地址演練；鏈上地址公開後，交易關聯性也可能被外界分析。
