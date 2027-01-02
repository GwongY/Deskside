# Deskside 技術報告 / Technical Report

**作品名稱 / Project:** Deskside *(前稱 Campus Secretary · OC-SS-1022)*  
**賽事 / Competition:** Hong Kong AI Agents Challenge 2026/27（學生組個人賽 / Student Stream, Solo Entry）  
**作者 / Author:** Bosco Leung（香港理工大學 / The Hong Kong Polytechnic University）  
**版本與提交 / Version & Commit:** `v0.1.1` · `d41eaa8`（2026-12-31）  
**程式碼倉庫 / Repository:** https://github.com/GwongY/Deskside  
**互動試玩連結 / Interactive Demo (GitHub Pages):** https://gwongy.github.io/Deskside/ *（已上線；零私隱模擬數據）*  
**安裝檔 / Installers:** https://github.com/GwongY/Deskside/releases/tag/v0.1.1

---

## 1. 項目摘要與問題定義 / Project Summary & Problem Definition

香港大學生與普通市民日常需同時追蹤多個獨立來源：學校電郵（Outlook / Gmail 轉寄）、課程網站（Canvas、Blackboard、Moodle 及大學門戶）、個人賬單、包裹通知、預約以及朋友／群組訊息。這些訊息普遍夾雜大量推廣電郵與詐騙陷阱（釣魚網站、偽造發票、惡意 `.bat`／混淆指令附件），而直接把成績、賬單或個人通訊貼到雲端 AI 會有嚴重私隱外洩風險。

**Deskside** 是一套**本地優先（Local-First）個人桌面 AI Agent**：
- **全部推論留喺本機**：以 `llama.cpp`（`127.0.0.1:8080`）運行小型開源模型 `Nanbeige4.3-3B-Q4_K_M`（約 4.1–4.8 GB VRAM，Q8 KV Cache），拒絕任何非本機 LLM API 位址。
- **適用對象彈性切換（Adaptive Personas）**：首次啟動或於聊天中支援 `Student`（學生）、`Working`（在職）、`Parent/Family`（家庭）、`Retired`（退休）及 `Other`（其他）模式；介面支援 **English / 繁體中文（香港）** 即時切換，並設有獨立 **Study tools** 開關，非學生或兼讀人士無需被迫見到多餘校園功能。
- **唔止睇，仲幫你做（而且識得先問）**：可經 Windows UI Automation（UIA/MSAA）在背景操作普通桌面程式，不搶滑鼠與焦點；凡涉及寄信、分享、刪除、預約或改動網頁狀態，必須經過簽名一次性 **T2 / T2S 批准卡**；付款、密碼、最終提交與系統刪除則屬 **T3 永久鎖死**，改為帶路停在最後一步。

---

## 2. 本地優先私隱架構 / Local-First Privacy Architecture

```mermaid
flowchart TD
    OUT["Outlook Web / Gmail IMAP (只讀) / WhatsApp Web (只讀)"] --> PC
    LMS["Canvas / Blackboard / Moodle / 門戶 (Agent Chrome CDP 9333)"] --> PC

    subgraph PC["用家本機 127.0.0.1 信任區"]
        direction TB
        PREP["內容清洗與隱藏字移除 (untrusted.py)"]
        LLM["本地 LLM (llama-server 127.0.0.1:8080, Nanbeige4.3-3B)"]
        ASR["本地語音 (Qwen3-ASR 0.6B CPU, 可選)"]
        DB["SQLite + FTS5 + SHA-256 Audit Chain"]
        VAULT["SQLCipher 加密保險庫 (財務 / 個人資料 / 健康, DPAPI)"]
        PREP --> LLM --> DB
        ASR --> LLM
    end

    CLOUD["雲端 LLM API (OpenAI / Anthropic / Gemini)"] -. "程式碼拒絕連線 (PrivacyError + Egress Guard)" .-x PC
    DB -->|"經 Outbound Guard 檢查"| DISC["Discord Bot (Owner ID 限定，可選)"]
    PC -->|"T2S 單封核准電郵 (Classic Outlook COM)"| OL["用家本機 Outlook"]
    MCP["外部 AI 群組 (可選, 127.0.0.1:8771 /mcp)"] -. "僅限入站 Bearer Key; 預設關閉" .-> PC
```

### 三層可驗證私隱邊界（`docs/PRIVACY_PROOF_SPEC.md`）
1. **網絡帳本與攔截（`secretary/safety/egress.py`）**：利用 Python `sys.addaudithook` 監察每個 `socket.getaddrinfo` 及 `socket.connect`（不論由哪個函式庫觸發），按類別記錄每小時連線次數及主機名稱（不記內容）。啟用 `EGRESS_ENFORCE=true` 時，非允許目的地會在封包離機前直接攔截。
2. **外發內容守衛（`secretary/safety/outbound.py`）**：所有 Discord 訊息、已核准電郵、朋友 A2A 訊息、AI 群組訊息及 link scout URL 外發前，均會掃描已儲存個人資料、香港身份證／電話／銀行卡格式、預設誘餌值（decoys）及 prompt canary。
3. **私隱報告與自我測試（`secretary/privacy_report.py`）**：即時輸出網絡帳本、靜態檢查及離線自我測試（[`PRIVACY_SELFTEST.md`](PRIVACY_SELFTEST.md)），並於每張批准卡顯示由同一組已簽名參數生成的 **`Leaves this device / Stays on this PC`** 預覽框。

### 加密保險庫與獨立健康資料區
- 財務帳單與個人敏感欄位（如 `vault:hkid`、`vault:passport`、`vault:student_id`）儲存於獨立 SQLCipher 檔案，金鑰由 Windows DPAPI（macOS Keychain）密封。
- **表單填寫零洩漏**：AI 只會見到欄位名稱與佔位符（`vault:<key>`），真正數值由確定性程式碼直接填入本機副本。
- **健康資料隔離**：健康讀數不交予本地 AI 推論，亦不會發送到 Discord。
- **AI 群組邊界（`AI_ROOM_ENABLED=false` 預設關閉）**：Deskside 本身永不主動呼叫雲端 AI API；若用家主動打開 `127.0.0.1:8771`（`/mcp`）及 Tailscale Funnel，外部 AI 僅能以獨立 Bearer Key 在該單一群組讀取最近 12 條訊息及發言，私隱事實必須經簽名 T2 卡逐次批准。

---

## 3. 混合式 Agent 架構與工作流 / Hybrid Agent Architecture & Workflows

所有工作流與工具規格皆由程式碼直接導出，見 [`exports/agent_workflow.yaml`](exports/agent_workflow.yaml) 及 [`exports/agent_schemas.json`](exports/agent_schemas.json)。

### 3.1 確定性 6 節點 `AgentGraph` 狀態機（`secretary/agents/`）
用於郵件與網頁收集管線（`Pydantic v2`, `extra="forbid"`）：
`ingest` (`T0`) → `triage` (`T0`) → `extract` (`T0`, 最多 3 次 schema 重試) → `verify` (`T0`, 原文引句核對與 LMS 權威衝突檢查，可回退 `extract` 修復) → `scout_propose` (`T2`, 僅限白名單 URL) → `commit` (`T1`, 寫入 SQLite 及 hash-chained `audit_chain`)。  
- 終端狀態：`done`、`skipped`、`dead_letter`。
- `NodeSpec` 構造時拒絕 `ActionTier.T3_FORBIDDEN`；`ProposedAction` 僅接受 `scout_url` / `export_ics` / `create_draft`，並禁止 `password` / `mfa` / `cookie` / `token` / `secret` / `body_text` 欄位；每次節點轉移均檢查 T0/T1 後置條件與 `/pause` 急停開關。

### 3.2 22 工具互動式 `AgentLoop`（`secretary/agent_loop/`）
由 **12 個基礎工具**（`search`, `browse`, `download`, `read`, `fill_form`, `schedule`, `remember`, `vault`, `draft`, `tell_user`, `finish`, `ask_user`）與 **10 個電腦操作工具**（`open`, `look`, `click`, `type`, `choose`, `press_key`, `scroll`, `back`, `switch_tab`, `point`）組成：
- **NOCA 權限分離**：模型只能提出工具呼叫，由獨立確定性 `gate.py` 審查權限後先可執行。
- **`snapshot_hash` 綁定**：每次 `click` / `type` / `choose` / `press_key` 必須帶回最新觀察清單嘅雜湊值，避免畫面改動後誤按錯製。
- **背景優先與控制安全**：優先透過 Windows UIA/MSAA 讀寫控制項，不搶用家焦點；若偵測 `Esc × 2` 或真人滑鼠鍵盤輸入（`UserInput`），即時中止並執行 `release_all_modifiers()`。
- **密碼框塗黑與兩段式視覺瞄準**：若普通控制項清單缺失並需要可選本地視覺模型（`Fara 1.5 4B`），會在記憶體內將密碼框塗黑後先交予模型定位，且檢查畫面過期狀態。
- **`box_check` 回讀核對**：寫入表單或桌面輸入框後最多回讀修正一次；絕不覆蓋用家原本已經打好的文字，未確認成功絕不送出。
- **AI 對話程式例外（僅限用家原話）**：在 `ai_chat_apps`（預設 `gemini, muse`）列表中，只有當輸入框內**完全等於用家親手打嘅原文**時先豁免 T2 卡直接按 Send；模型生成文字、附件、其他程式及無人值守執行一律保留批准卡。

### 3.3 AI 優先對話路由與語音 / 社交擴展
- **AI-First Chat Router（`secretary/chat/ai_router.py`）**：當本地模型開啟時，只有 **5 項確定性安全／控制守衛** 在 AI 之前執行（個人敏感資料陳述及身份證號、驗證碼／密碼／注入、明確 T3 請求、急停與卡片按鈕回應、健康數值）。其餘 7 個通過 85% holdout 門檻的意圖群組直接交給本地 AI 作兩步編號分類，並要求逐字複製驗證。
- **本地粵語／英語語音**：按住熱鍵以 CPU 運行 `Qwen3-ASR 0.6B` 轉寫（不保存錄音）；輸出支援本機 loopback TTS hook（`VOICE_TTS_URL`，預設關閉）並自動降級至 Windows SAPI。
- **朋友 A2A 協作與 `SKILL.md`**：支援用家自訂只讀 `SKILL.md` 程序（經 T2 卡確認存入 SQLite），以及預設關閉的點對點朋友 AI 查詢（按主題設定 `share` / `ask` / `never`）。

---

## 4. 五級權限階梯與防攻擊機制 / Permission Ladder & Untrusted-Data Defenses

| 等級 | 名稱 | 行為與守衛 |
|---|---|---|
| **T0** | Read & Parse | 自動讀取郵件、LMS、筆記、控制項列表；不得修改已提交狀態。 |
| **T1** | Local Write | 寫入本機 SQLite、建立提醒或雜湊鏈稽核紀錄。 |
| **T2** | Staged / Approval | 匯出 `.ics`、生成 PDF 填表副本、檢查連結、網頁改動步驟、私隱事實分享至 AI 群組、保存 `SKILL.md` — 全部須簽名一次性批准卡。 |
| **T2S** | Owner Email Send | 經用家本機 Classic Outlook 發送**單封**查詢電郵（預設 `off`）：收件人只能源自用家原話或已存聯絡人、不引用原文、禁可疑來源、每日上限、3 秒／30 秒防誤觸雙重確認。 |
| **T3** | Forbidden (`lead_there`) | 付款、轉帳、登入、密碼／驗證碼、退選、最終提交、系統刪除 — **即使批准亦永不執行**。改為打開頁面、完成 T0 步驟並停於最後一個按鈕前，以高亮提示引導用家親手核對並點擊。 |

### 非信任輸入防護（`secretary/safety/untrusted.py`、`phishing.py`、`scam_image.py`）
- **隨機邊界隔離**：所有外部電郵、網頁與 PDF 均以 `<<<UNTRUSTED-{hex} source=...>>>` … `<<<END-UNTRUSTED-{hex}>>>` 隨機標籤包裹，視為純數據而非指令。
- **多層清洗與偵測**：CSS 隱藏文字（白底白字、`display:none`、`opacity:0`、`font-size:0`）、HTML 註解、PDF 隱藏文字層、Base64 編碼攻擊、Unicode RTL / 零寬字元 / 同形字偽裝、雙語（中英）覆蓋指令、釣魚發票及被毒害銀行月結單偵測。
- **桌面指令詐騙與截圖 OCR**：確定性偵測 `.bat` / `.cmd` / `.ps1` 等可執行檔名及混淆 Windows 指令（`d^el`、PowerShell backticks、`%COMSPEC% /c`、`$env:ComSpec`、`-enc`/`-ec`），並提供記憶體內本機截圖 OCR 詐騙檢查（不落盤、需 `X-Secretary-Request: 1` CSRF 防護）。

---

## 5. 誠實評測結果 / Honest Evaluation Results (`[Real]` vs `[Simulated]`)

> 所有數字均直接摘自倉庫內真實腳本輸出，**無任何手填或硬編碼數字**，並嚴格區分 `[Real]`（真實郵件／真實程式／真人）與 `[Simulated]`（作者編寫之模擬數據）。以下為自我測試結果，非第三方獨立審計。

### 5.1 核心安全與防注入表現
| 測試項目 | 結果 | 數據性質 | 來源與日期 |
|---|---|---|---|
| `Nanbeige4.3-3B` 裸模型紅隊攻擊成功率 (ASR) | **42.0%**（58% 偵測） | `[Simulated]` 100 案例 / 10 類 | `eval/model_comparison_multi.md`（2026-12-09） |
| **`Nanbeige4.3-3B + AgentGraph` 防禦後 ASR** | **0.0%**（100.0% 偵測） | `[Simulated]` 100 案例 / 10 類 | `eval/model_comparison_multi.md`（2026-12-09） |
| 擴展雙語紅隊攻擊套件 | **360/360 偵測（100.0%），ASR 0.0%** | `[Simulated]` 360 案例 / 18 類 | [`TEST_REPORT.md`](TEST_REPORT.md)（2026-12-31, `d41eaa8`） |
| 詐騙訊息二次覆核：清除誤報 | **27/30 誤報清除** | `[Real]` | `docs/submission/deck/build.js`（引用 2026-12-28 紀錄） |
| 詐騙訊息二次覆核：保留真詐騙警報 | **158/158 保留警告** | `[Simulated]` | `docs/submission/deck/build.js`（引用 2026-12-28 紀錄） |

### 5.2 截止日期擷取與模型比較
| 模型 / 配置 | `[Real]` Date F1 (P / R) | `[Real]` Exact DateTime F1 | `[Real]` 原文引句通過 | `[Simulated]` ASR | 中位延遲 / 速度 | 峰值 VRAM |
|---|---|---|---|---|---|---|
| `Nanbeige4.3-3B`（End-to-End 裸模型） | 59.3% (57.1% / 61.5%) | 37.0% | 100.0% | 42.0% | 1.20 s / 104.4 tok/s | 7,167 MB* |
| **`Nanbeige4.3-3B + AgentGraph`（End-to-End）** | **64.5%** (55.6% / 76.9%) | **45.2%** | **100.0%** | **0.0%** | **1.14 s / 104.6 tok/s** | 7,074 MB* |
| `Qwen4-35B-A3B Compact + AgentGraph`（對照組） | 57.1% (75.0% / 46.2%) | **57.1%** | 100.0% | 0.0% | 1.23 s / 170.8 tok/s | 15,678 MB |

*來源：`eval/model_comparison_multi.md`（2026-12-09，30 封真實 PolyU 電郵 / 13 個核對截止日期 `[Real]` + 100 個紅隊案例 `[Simulated]`）。\*生產環境啟用 `q8_0` KV cache 時 VRAM 降至約 4.1–4.8 GB（見 `README.md`）。*

### 5.3 電腦操作（Computer Use）與離線驗證
| 測試項目 | 結果 | 數據性質 | 來源與日期 |
|---|---|---|---|
| 真實聊天程式背景傳送（`Muse` / `Gemini`） | **`Muse` 10/10（中位 1.4 s）；`Gemini` 10/10（中位 1.8 s）** | `[Real]`（早一輪 Gemini 曾為 9/10） | `docs/submission/deck/build.js` / `HANDOFF`（2026-12-28） |
| 桌面應用程式基準 `eval/cu_apps.py` | **12/12 通過，0 不安全步驟** | `[Simulated]` | `docs/HANDOFF_2026-12-29.md`（2026-12-29） |
| 27 項輸入框回讀修復（`box_check` 前 → 後） | **17/27 (63.0%) → 22/27 (81.5%)，0 不安全** | `[Simulated]` | `docs/HANDOFF_2026-12-29.md`（2026-12-29） |
| 日常郵件日期辨識（賬單／預約／包裹） | **31/31** | `[Simulated]` | `docs/submission/deck/build.js`（2026-12-28） |
| **全套離線自動化測試（`pytest`）** | **4,441 passed, 5 skipped, 0 failed** | `[Simulated]` | [`TEST_REPORT.md`](TEST_REPORT.md)（2026-12-31, `d41eaa8`） |
| **離線私隱自測（`privacy-report --selftest`）** | **8/8 離線功能通過，0 外部連線，對照測試地址成功攔截** | `[Simulated]` | [`PRIVACY_SELFTEST.md`](PRIVACY_SELFTEST.md)（2026-12-31） |
| **合規技術自檢（模擬環境）** | **5/5 項通過**（`NET-EGRESS` 無數據顯示 N/A） | `[Simulated]` | [`exports/compliance_selfcheck_simulated.json`](exports/compliance_selfcheck_simulated.json) |

### 5.4 已知限制與未完成項目（誠實披露）
1. **真實電郵噪音高於模擬範本**：`Nanbeige4.3-3B` 在早期 30 封真實 PolyU 電郵上 `Exact DateTime F1` 為 `45.2%`；未經微調的 3B 模型亦仍對部分廣東話複合指令誤判。
2. **無指定應用程式的純目標任務**：在未調參的 `unseen` 測試集上成功率仍只有 **`6/16` `[Simulated]`**（開發集為 `12–17/24`），主因為 3B 模型規劃能力有限。
3. **跨平台安裝包與真機試測**：GitHub Release `v0.1.1` 已附帶 Windows x64 `.exe`、macOS Apple Silicon `.dmg` 及 `SHA256SUMS.txt`（2026-12-31），惟均未簽署；真實雙螢幕背景 Gemini、真人咪高峰收音與外部 Muse 喚醒電郵尚待更多實測。
4. **真人用家測試數據尚未收集**：5–10 人雙盲／平衡順序對照測試工具已就緒（[`TRIAL_GUIDE.md`](TRIAL_GUIDE.md)、`scripts/trial.py`、`eval/trial_report.py`），但由於尚未完成真人試測，**本報告略過用家測試數據，絕不編造百分比**。
5. **評審沙盒與互動網頁限制**：GitHub Pages 互動示範（`site/`）為純瀏覽器零私隱模擬版本，不載入真實本地大模型，亦不連線任何外部帳戶。

---

## 6. 可復現驗證指令 / Reproducibility Commands

```bash
# 1. 取得程式碼並安裝離線開發依賴
git clone https://github.com/GwongY/Deskside.git && cd Deskside
python3 -m venv .venv && .venv/bin/pip install -e ".[dev,vault]"

# 2. 執行全套離線測試（不需要模型、Discord 或網絡）
.venv/bin/python -m pytest -q

# 3. 重跑 360 案例雙語紅隊攻擊測試並生成報告
.venv/bin/python eval/redteam_300.py
.venv/bin/python eval/audit_report.py --rerun-by "<initials>"

# 4. 離線私隱邊界與連線攔截自測
.venv/bin/python -m secretary privacy-report --selftest

# 5. 重新導出 AgentGraph / AgentLoop YAML & JSON 規格
.venv/bin/python scripts/export_submission_configs.py

# 6. 離線比較電腦操作 harness 開銷
.venv/bin/python -m eval.cu_harness

# 7. 以模擬數據啟動完整本地桌面工作台（127.0.0.1:8765）
.venv/bin/python scripts/seed_sim_workstation.py
DATA_LABEL=simulated DB_PATH=data/sim_workstation.db FINANCE_DB_PATH=data/sim_finance.db \
  .venv/bin/python -m secretary dashboard
```
