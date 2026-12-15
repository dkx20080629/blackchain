# Security Policy / 資安政策

## 設計原則（Watch-Only Security Model）

1. **公私鑰嚴格分離**：`monitor.py`、`btc_address_tracker.py` 與 `web_ui.py` 的監控模組僅讀取公開地址，不會載入或解密任何私鑰，也不具備簽署或廣播交易的能力。
2. **本機加密產生 Keystore**：`wallet_setup.py`（及 UI 中的錢包建立分頁）僅在本機使用密碼學安全亂數產生帳戶，並立即以至少 12 字元的密碼加密儲存至 `keystores/`（預設由 `.gitignore` 忽略），絕不將私鑰回傳至瀏覽器或網路。
3. **本機 Web UI 隔離**：`web_ui.py` 僅監聽 `127.0.0.1` 並檢查 `Host` 標頭；已儲存於 `.env` 的 `ETHERSCAN_API_KEY` 與 `TELEGRAM_BOT_TOKEN` 不會以明文回傳到前端頁面。

## 使用者安全須知

- **切勿提交敏感檔案**：不要將 `.env`、keystore 檔案、密碼或 API 金鑰提交到任何 Git 儲存庫。
- **先在測試網演練**：正式監控主網地址前，請先使用 Sepolia（ETH）或 Bitcoin Testnet 驗證設定。
- **離線備份 Keystore**：若使用 `wallet_setup.py` 建立錢包，請離線備份加密 keystore 檔案與密碼；遺失密碼將無法復原。

## 回報資安問題

若發現潛在資安漏洞，請勿直接於公開 Issue 揭露可被利用的細節，請透過 GitHub Private Vulnerability Reporting（Security Advisories）私下聯繫維護者。
