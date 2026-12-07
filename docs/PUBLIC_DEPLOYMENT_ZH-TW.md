# AgentTrust 公開雙站 HTTPS 部署

目前狀態：部署工具與自動檢查已備妥；**公開部署尚未執行**。本機及 GitHub CI
的兩站 TLS 測試使用測試網域與容器內 CA，不能取代公開網域驗收。

## 需要先決定的資源

| 項目 | 需要的內容 | 說明 |
|---|---|---|
| 主機 | 一台可執行 Linux Docker Compose 的主機，具有固定公網 IP 與持久磁碟 | 可以沿用現有主機，或選擇雲端供應商；建立付費資源前先決定每月預算 |
| 帳號與存取 | 雲端專案的部署權限，或現有主機的 SSH 使用者與金鑰存取 | 用供應商登入或 SSH 金鑰授權；不要在聊天或 GitHub 貼密碼、私鑰 |
| DNS | 一個可管理 DNS 的網域，以及兩個子網域 | 例如 agenttrust.你的網域、directory.你的網域；不必購買兩個網域 |
| 網路 | TCP 80、443 對公網開放；SSH 限制於管理來源 | 資料庫 5432 和 API 8710 不對外發布 |
| TLS | Caddy 自動申請與更新憑證 | 不需要另外購買 TLS 憑證；保留 caddydata 磁碟卷 |
| LLM | 正式情境驗收時選定的 BYOK router/model | 架站和不使用模型的 Workbench 操作不需要 LLM API key |

如果選擇 Google Cloud，需要專案已連結可用帳務、Compute Engine 可用、建立 VM
與固定 IP 的權限。這份準備工作沒有建立 VM、啟用付費服務、變更 DNS 或連結帳務。
若希望改用平台提供的免費子網域，先選擇平台，再調整它的服務、資料庫與網路配置；
目前的部署入口是單一 Linux 主機上的 Docker Compose。

## 主機到位後的步驟

在主機安裝 Git、Python 3.12+、Docker Engine 與 Compose v2 外掛後：

```bash
git clone https://github.com/shibaraven/agenttrust-recovery.git
cd agenttrust-recovery

# 將兩個名稱換成實際持有的子網域；範例網域會被工具拒絕。
python3 scripts/public_deploy.py init \
  --site agenttrust.YOUR-DOMAIN \
  --peer directory.YOUR-DOMAIN
```

工具在 `deploy/agenttrust/.env` 產生三組各 32 bytes 的獨立隨機值，Linux
權限為 600。Git 和 Docker 建置內容均排除此檔案；已存在時會拒絕覆寫。
部署不需要在主機安裝 Node，Docker 會依正式網址建置網站、agent bundle 與 peer。

在 DNS 管理介面建立兩個 A 記錄，指向主機的固定 IPv4。只有主機確實提供 IPv6
時才加 AAAA 記錄，避免錯誤 IPv6 導致憑證或連線失敗。等待 DNS 生效後：

```bash
python3 scripts/public_deploy.py check --dns --expected-ip YOUR_PUBLIC_IPV4
python3 scripts/public_deploy.py up --expected-ip YOUR_PUBLIC_IPV4
```

若同時設定 IPv6，重複提供 `--expected-ip YOUR_PUBLIC_IPV6`。
兩個名稱的所有 A/AAAA 結果都必須屬於指定的主機 IP。設定檢查不會輸出密碼，
也不會讓 shell 中同名變數覆蓋已檢查的設定檔。`up` 依序等待資料庫、
遷移與 API；Caddy 啟動後仍需等它取得公開憑證。

## 實際公開驗收

從可連到公網的電腦執行：

```bash
python3 scripts/public_deploy.py verify \
  --site agenttrust.YOUR-DOMAIN \
  --peer directory.YOUR-DOMAIN
```

驗收使用系統信任根及真實 DNS，沒有跳過 TLS 驗證的選項。檢查 HTTP 轉址、
兩站 TLS、HTML、HSTS、CSP、primary readiness、公開 manifest/peer bridge、
公開 JSON CORS 與需登入的 business API。結果寫入
`test-results/public-https/readiness.json`；缺項或失敗會回傳非零並標示 INCOMPLETE。

這是唯讀連通性驗收，沒有建立使用者工作階段或訂單，也沒有呼叫 LLM。部署後
還須在瀏覽器完成 Secure/HttpOnly/Strict cookie、確認下單、遺失回應後的原訂單
復原、跨站同意與 peer bridge，並用真實模型完成 [DEMO_SCRIPT.md](DEMO_SCRIPT.md)。
最後將實際網址、驗收證據與影片填入 [ACCEPTANCE.md](ACCEPTANCE.md) 和
[SUBMISSION.md](SUBMISSION.md)。不可將準備檢查或腳本單元測試記成公開 PASS。

## 更新與保留資料

- 保留第一次產生的 .env；不要直接換資料庫密碼或 cursor secret。既有 PostgreSQL
  磁碟卷不會因更改環境變數而同步變更 superuser 密碼。
- 升級前備份資料庫、.env 和 Caddy 資料；更新程式後再次執行 check、up、verify。
- 正式服務使用 dbdata 與 caddydata 命名磁碟卷。不要對正式專案執行
  `docker compose down --volumes`；測試清除指令只適用於文件中的獨立測試專案。
- 瀏覽器 trace 可能含 session/recovery 資料；公開證據只放去識別後的結果，
  不上傳正式 .env、私鑰、模型金鑰或未清理的 trace。

官方參考：[Caddy Automatic HTTPS](https://caddyserver.com/docs/automatic-https)、
[Google Cloud 帳務專案設定](https://cloud.google.com/billing/docs/how-to/modify-project)、
[Compose 環境變數優先順序](https://docs.docker.com/compose/how-tos/environment-variables/variable-interpolation/)。
