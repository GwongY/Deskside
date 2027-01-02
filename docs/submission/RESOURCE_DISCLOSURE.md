# Deskside — 原創性與資源使用聲明 / Originality & Resource Usage Disclosure

**作品名稱 / Project:** Deskside *(前稱 Campus Secretary · OC-SS-1022)*  
**賽事 / Competition:** Hong Kong AI Agents Challenge 2026/27（學生組個人賽 / Student Stream, Solo Entry）  
**作者 / Author:** Bosco Leung（香港理工大學 / The Hong Kong Polytechnic University）  
**版本與提交 / Version & Commit:** `v0.1.1` · `d41eaa8`（2026-12-31）  
**程式碼倉庫 / Repository:** https://github.com/GwongY/Deskside  

---

## 1. 大模型與本地推理引擎 / Models & Local Inference Engines

> **零雲端 LLM 承諾：** Deskside 在執行期**不會呼叫任何雲端大模型 API**（OpenAI、Anthropic、Google Gemini 等 API 均無接入）；程式碼層面強制檢查 `LLM_BASE_URL` 必須為本機 loopback（`127.0.0.1` / `localhost`）。  
> **未附帶微調權重：** 本參賽版本直接使用未經修改之開源基礎權重，**沒有**使用任何真實個人或學生電郵進行訓練。

| 模型 / 引擎 | 來源與固定版本（`secretary/llm/setup_ai.py`） | 授權 / Licence | 用途 | 執行邊界與資源 |
|---|---|---|---|---|
| **Nanbeige4.3-3B** (`Q4_K_M`, unmodified) | `Nanbeige/Nanbeige4.3-3B-GGUF` (rev `fe50591c`, 2.79 GB, SHA-256 釘定) | **Apache-2.0** | 主力本地模型：郵件分類、截止日期擷取、對話路由、AgentLoop 規劃 | **100% 本機 GPU**（`llama-server`, Q8 KV cache 下約 4.1 GB VRAM；含加速檔約 4.8 GB） |
| **Nanbeige4.3-3B-Dflash2** (`Q4_K_M`, optional) | `Nanbeige/Nanbeige4.3-3B-Dflash2-GGUF` (rev `45d09436`, 514 MB, SHA-256 釘定) | **Apache-2.0** | Speculative decoding 加速草稿模型 | **100% 本機 GPU**，僅在用家點擊安裝時下載 |
| **Qwen3-ASR 0.6B Cantonese-HK** (optional) | `koelony/Qwen3-ASR-0.6B-Cantonese-HK-GGUF` (rev `d682790b`, ~611 MB, SHA-256 釘定) | **Apache-2.0** | 按住說話（hold-to-talk）粵語／英語語音轉文字 | **100% 本機 CPU**，音訊與暫時轉寫不作長期儲存 |
| **Fara 1.5 4B** (`Q4_K_M` + mmproj, optional) | `microsoft/Fara1.5-4B` / `bartowski/Fara1.5-4B-GGUF` (rev `b97f3352`, ~3.56 GB, SHA-256 釘定) | **MIT** | 僅當應用程式無 UIA 按鈕清單時作本機視覺座標定位（密碼框於記憶體先塗黑） | **100% 本機 GPU**，預設不安裝、按需啟動 |
| **llama.cpp** (`llama-server`) | `ggml-org/llama.cpp` release **`b13435`**（Windows CUDA/Vulkan、macOS Metal） | **MIT** | 本地 GGUF 推論伺服器（綁定 `127.0.0.1:8080`） | 本機行程，拒絕外網監聽 |
| **Whisper large-v3-turbo** / `faster-whisper` (optional extra) | `[audio]` optional dep（`secretary transcribe`） | **MIT** | 離線課堂錄音轉寫 | 本機執行 |
| **本地 TTS hook** (`VOICE_TTS_URL`, optional) | 預設關閉；支援用家自備本機 loopback OpenAI 相容 TTS（如 Qwen3-TTS / CosyVoice3）。計劃書所列 `tts_jmtl` 即 `jmtl/hk-cantonese-cc0-qwen3-tts`，由 `scripts/download_jmtl_tts.py` 另行下載，不隨安裝檔附帶 | `tts_jmtl`：**Apache-2.0**（訓練語音為 CC-0）；其他模型視乎用家選擇 | 廣東話／英語語音回覆；關閉或離線自動回退至 Windows SAPI | **100% 本機 loopback**（`127.0.0.1`） |
| **MinerU 4.5** (`basic`, ONNX, optional) | `opendatalab/MinerU`；只有用家自行安裝後先會使用，程式碼只含轉接介面（`secretary/parsers/mineru_adapter.py`） | MinerU Open Source License（Apache-2.0 加附加條件） | 複雜 PDF／掃描文件解析 | 本機執行；未安裝時自動改用 PyMuPDF / Windows OCR |
| **Qwen4-35B-A3B Compact**（*已停用，僅歷史對照*） | 2026-12-08 至 12-22 開發初期對照基準（Strata 本機服務） | 開源權重（非本提交執行模型） | 僅用於 `eval/model_comparison_multi.md` 及 `eval/report.md` 歷史數據對比 | 本機 GPU（~15.7 GB VRAM） |
| **確定性 Python 規則引擎** | 自研程式碼 | 本專案原創 | 隱藏 DOM/Unicode/Base64/指令詐騙偵測、權限閘門 T0–T3、資格核對、日期正規化 | 零延遲、零 token、100% 可審計 |

完整釘定 URL、位元組大小與 SHA-256 校驗值見 [`exports/agent_workflow.yaml`](exports/agent_workflow.yaml)。

---

## 2. 數據來源與私隱邊界 / Data Sources & Privacy Boundary

| 數據集 | 標籤 | 來源 | 是否公開 / 入 Git | 用途與合規處理 |
|---|---|---|---|---|
| 合成電郵、課程網頁、手冊、PDF 表單、模擬銀行月結單 | `[Simulated]` | 作者自撰（`tests/fixtures/`, `scripts/seed_sim_workstation.py`, `eval/campus_bench/`, `eval/open_tasks/`） | 是（零個人資料） | 離線測試、GitHub Pages 互動示範、Docker 評審沙盒 |
| 雙語紅隊攻擊與詐騙語料 | `[Simulated]` | 作者自撰（`eval/redteam_300.jsonl` 360 案例、`eval/everyday_scams.jsonl`） | 是（零個人資料） | 自我防禦測試（非第三方獨立審計） |
| 合成微調／評估草稿資料 | `[Simulated]` | `training/` 與 `eval/chat_understanding/` 合成樣本 | 是（不含真實電郵） | 未來訓練實驗用；未用於本參賽版本模型權重 |
| 作者個人 PolyU 真實郵件 | `[Real]` | 香港理工大學學生帳戶（僅存於作者本機） | **否（`.gitignore` 排除）** | 僅作本機評估（產生 `eval/model_comparison_multi.md` 內零 PII 統計數字與誤差計數）；**從未上傳至雲端、GitHub 或用於模型訓練** |
| 真人用家測試數據 | — | 尚未收集（工具包見 `TRIAL_GUIDE.md`） | 否 | 誠實留空，無編造任何受試者數據 |

---

## 3. 程式碼、開源套件與授權稽核 / Software Libraries & Licence Audit

以下清單由 `pyproject.toml`、`desktop/src-tauri/Cargo.toml` 及 Python 執行環境 `importlib.metadata` 實際核對（2026-12-31）：

### 3.1 Python 核心與選用依賴
| 套件 | 安裝 / 宣告版本 | 授權（SPDX / 官方宣告） | 用途 |
|---|---|---|---|
| **Python** | 3.12 (`>=3.11`) | PSF-2.0 | 核心執行環境 |
| **FastAPI** | `0.170.8` (`>=0.115`) | MIT | 本機工作台與統一對話 API（`127.0.0.1:8765`） |
| **Uvicorn** | `0.58.0` (`>=0.32`) | BSD-3-Clause | ASGI 伺服器 |
| **websockets** | `17.4` (`>=13.0`) | BSD-3-Clause | 即時管線與遙測 WebSocket（`/ws/telemetry`, `/ws/graph`） |
| **Pydantic / pydantic-settings** | `2.14.4` / `2.16.4` | MIT | 嚴格 JSON schema 驗證與環境設定 |
| **httpx** | `0.29.0` (`>=0.27`) | BSD-3-Clause | 本機 LLM HTTP 用戶端與模型下載器 |
| **ag-ui-protocol** | `1.0.1` (`>=1.0,<2`) | MIT | 對話串流事件協定（`/api/ag-ui`） |
| **Playwright** | `1.66.1` (`>=1.45`) | Apache-2.0 | 透過 CDP（`127.0.0.1:9333`）連接用家 Chrome 瀏覽器 |
| **discord.py** | `2.7.1` (`>=2.4`) | MIT | 可選 Discord 通知與 Owner-only 指令介面 |
| **python-dateutil** | `4.0.0` (`>=2.9`) | BSD-3-Clause | 日期與相對時間解析 |
| **tzdata** | `2026.6` | Apache-2.0 | 時區資料庫（`Asia/Hong_Kong`） |
| **holidays** | `0.111` (`>=0.60`) | MIT | 香港公眾假期與工作天計算 |
| **cryptography** | `51.0.1` (`>=42`) | Apache-2.0 OR BSD-3-Clause | AES-256-GCM 加密個人資料匯出檔 |
| **PyYAML** | `6.0.5` (`>=6`) | MIT | 解析 `SKILL.md` 前言與導出 `agent_workflow.yaml` |
| **a2a-sdk** | `1.4.1` (`>=1.4,<2`) | Apache-2.0 | 選用朋友間點對點 A2A 對話協定 |
| **mcp** | `2.4.1` (`>=2,<3`) | MIT | 選用本機 MCP 伺服器（`127.0.0.1:8771/mcp`） |
| **imap-tools** | `1.17.2` (`>=1.10`) | Apache-2.0 | 只讀 Gmail IMAP / IDLE 驗證碼偵測 |
| **sqlcipher3-wheels** *(extra: `vault`)* | `0.5.7` (`>=0.5.4`) | zlib/libpng（內含 BSD-3-Clause SQLCipher） | 財務／個人／健康保險庫整檔加密 |
| **SQLite3** | Python 標準庫 | Public Domain | 本機資料庫、FTS5 搜尋及稽核雜湊鏈 |
| **PyMuPDF** | `2.3` (`>=1.24`) | **AGPL-3.0 OR Artifex Commercial（雙授權）** | PDF 附件讀取、表單填寫與圖片轉換 |
| **windows-toasts / winrt-\*** *(win32)* | `>=1.3` / `>=4!0,<5!0` | Apache-2.0 / MIT | Windows 通知讀取與提示 |
| **pywin32** *(extra: `outlook`, win32)* | `>=306` | PSF | Classic Outlook COM（T2S 單封核准電郵） |
| **pytest / pytest-xdist** *(extra: `dev`)* | `9.2.0` / `3.9.0` | MIT | 離線單元、整合與安全回歸測試 |
| **PyInstaller** *(CI build tool only)* | 依 CI 安裝 | **GPL-2.0（含 bootloader exception）** | 打包桌面端 Python sidecar 執行檔 |

> **授權合規備註（透明披露）：** `PyMuPDF` 採 **AGPL-3.0 / 商業雙授權**，本專案原始碼公開於 GitHub（https://github.com/GwongY/Deskside），若未來改作閉源商業分發，須購買商業授權或改用 permissive PDF 函式庫（例如 `pypdf` / `pdfplumber`）。`PyInstaller` 為建置工具並具 bootloader 例外條款。其餘依賴均為寬鬆開源授權（MIT / Apache-2.0 / BSD-3-Clause / zlib / PSF / Public Domain）。

### 3.2 桌面端與前端資產
- **Tauri v2 (`tauri`, `tauri-plugin-single-instance`, `serde`, `serde_json`)**：MIT OR Apache-2.0（見 `desktop/src-tauri/Cargo.toml`）。
- **Noto Sans HK** (`secretary/dashboard/static/fonts/NotoSansHK.woff2`)：SIL Open Font License 1.1（附於 `OFL.txt`）。
- **GitHub Pages 示範網站 (`site/`)**：100% 原創 Vanilla HTML/CSS/JS + WebGL2 shader（零第三方 UI 框架、零 Tailwind CDN；僅從 Google Fonts 載入 `Noto Sans HK` / `JetBrains Mono`，並提供系統字體回退）。

---

## 4. API、外部工具與 AI 輔助工具 / APIs, External Tools & AI Assistants

| 類別 | 名稱 / 工具 | 用途與邊界 |
|---|---|---|
| 瀏覽器介面 | Chrome DevTools Protocol (`127.0.0.1:9333`) | 連接用家自登入之獨立 Agent Chrome profile；不讀、不存、不輸入密碼 |
| 通訊平台 | Discord Bot API（可選，預設關閉） | Owner ID 限定；無 `message_content` 特權權限；經 Outbound Guard 檢查 |
| 電郵讀取 | Gmail IMAP IDLE（只讀，可選） | Google App Password 由 DPAPI 密封；除核准封存外不修改郵箱 |
| 電郵發送 | Classic Outlook COM（T2S，預設 `off`） | 單封簽名核准、收件人只限用家提供／聯絡人、不引用原文 |
| 作業系統介面 | Windows UIA / MSAA / WinRT / DPAPI / SAPI | 本機控制項操作、通知監聽、金鑰密封與語音回退 |
| 選用網路橋接 | Tailscale Serve / Funnel（由用家手動啟用） | 僅用於可選朋友 A2A 對話或外部 AI 群組 MCP；本程式不自動開放公網端口 |
| 下載與託管 | Hugging Face / GitHub Releases / GitHub Actions / GitHub Pages | 模型僅於用家點擊安裝時作純 GET 下載並核對 SHA-256；CI 跑測試與部署零私隱 `site/` 示範 |
| **AI 程式開發輔助** | **Anthropic Claude（Opus / Sonnet）與 Google DeepMind Antigravity** | 輔助撰寫程式碼、測試、重構及文件草擬，以及製作計劃書動畫、示範影片程式碼與佐證 PDF；整體系統架構、安全模型（T0–T3 / T2S）、評測設計及實機測試由作者 Bosco Leung 主導與驗證 |

### 4.1 示範影片製作工具 / Demo Video Production

影片不屬於應用程式執行期。影片內所有人物與訊息均為模擬數據；僅能在 Windows 執行之部分以動畫重現，並於畫面標示「Animated recreation」。

| 工具 / 素材 | 授權 / 條款 | 用途 |
|---|---|---|
| **ElevenLabs**（Multilingual v2） | 商業服務（依用家方案條款） | 英文旁白（AI 合成語音）；只輸入旁白稿，不含個人資料 |
| **Remotion** | Remotion License（個人及小型團隊免費） | 以 React 程式碼合成影片（1920×1080、60 fps、H.264） |
| **Three.js** / **React Three Fiber** / **React** | MIT | 影片內 3D 物件與版面 |
| **Schibsted Grotesk** / **JetBrains Mono** / **Noto Sans HK** | SIL Open Font License 1.1 | 影片字體 |
| **音效與背景音樂** | 本專案原創 | 以 numpy 計算產生，無取樣、無下載 |
| **FFmpeg** / **Playwright** | LGPL/GPL；Apache-2.0 | 影片編碼；擷取模擬數據下之真實介面畫面 |

### 4.2 提案簡報製作工具 / Proposal Deck Production

| 工具 / 素材 | 授權 / 條款 | 用途 |
|---|---|---|
| **Google Gemini** | 商業服務（依用家方案條款） | 生成參賽提案簡報內之 3D 圖像（AI 生成圖像） |
| **Claude** | 商業服務（依用家方案條款） | 協助製作簡報動畫 |

---

## 5. 原創性：賽前已有成果 vs 比賽期間新增部分 / Originality & Provenance Breakdown

| 類別 | 具體內容 | 歸屬 |
|---|---|---|
| **賽前已有基礎（第三方開源）** | Python 3.12 生態、`llama.cpp`、開源基礎模型權重（`Nanbeige4.3-3B`、`Qwen3-ASR 0.6B`、`Fara 1.5 4B`）、Playwright、FastAPI、SQLite/SQLCipher、Tauri v2、Discord API 等通用基礎設施與函式庫 | 第三方（非本作品自創；見第 1、3 節授權） |
| **公開概念啟發（Clean-room，無複製程式碼）** | 參考了多個公開專案嘅架構概念，包括 **Hermes Agent**（Nous Research）、**Loyal AI**（離線開關、可檢查記憶、郵件清理、按帳戶保險庫），以及 5 個開源專案概念（`docs/FIVE_REPO_UPGRADES_SPEC.md`：`freefall` 指令混淆檢查與發布校驗、`skydive-sdk` `UserInput` 中止與兩段式瞄準、`MinerU` 選用本機適配器介面、`kestray` SQLite FTS5 + int8 RRF 混合搜尋、`tailremote` 純文字狀態輸出與 `SKILL.md`）。 | 概念借鑑；**100% 由本專案重新撰寫，無複製對方程式碼** |
| **比賽期間新增（本作品原創成果）** | 整個 **Deskside** 程式碼庫均為 2026 年 11–12 月專為本次 Hong Kong AI Agents Challenge 從零撰寫（公開倉庫 `GwongY/Deskside` 建於 2026-12-09，至 2026-12-31 持續提交至 `v0.1.1` / `d41eaa8`）：6 節點 `AgentGraph`、22 工具 `AgentLoop` 與 NOCA Gate、T0–T3 + T2S 簽名批准與 `lead_there` 引導、三層可驗證私隱邊界（`egress.py`, `outbound.py`, `privacy_report.py`）、雙語紅隊 360 案例與測試、SQLCipher 財務／個人／健康保險庫、AI 優先對話路由、Windows 背景 UIA/MSAA 電腦操作、`box_check` 回讀修復、`.bat` 與截圖 OCR 詐騙檢查、繁體中文（香港）UI 與多角色模式、A2A 朋友與 MCP AI 群組、Tauri v2 桌面殼、以及零私隱 GitHub Pages 互動示範網站（`site/`）。 | **100% 比賽期間原創**（無複製任何大學 IT 腳本或專有程式碼） |
| **第二個 GitHub 帳戶** | 2026-12-29 有 10 個 commit 顯示為 `tongminghinaa9487-beep` 及 Henry Tongn，均由參賽者 Bosco Leung 本人以第二個帳戶提交。 | 參賽者本人 |
| **作者其他賽前公開項目** | 本倉庫未重用任何過往賽前項目程式碼。 | 無（過往項目簡介見隨參賽電郵附上之佐證 PDF） |

---

## 6. 合規情況說明 / Compliance Statement

1. **香港《個人資料（私隱）條例》（PDPO）及指引對齊**：
   - `secretary/compliance.py` 針對六大保障資料原則（DPP 1–6）提供即時技術自檢，並在模擬環境取得 **5/5 項技術檢查通過**（見 [`exports/compliance_selfcheck_simulated.json`](exports/compliance_selfcheck_simulated.json)）。
   - 技術控制對照公開參考文件：**PCPD 代理式 AI 個人資料保障框架（2026-08-25）**、**TC260《人工智能體部署與使用安全指南》（2026-07）**，以及（僅限財務保險庫參考）**HKMA ART 框架（2026-10-15）**。
   - **免責聲明**：上述為工程層面的技術自檢與對齊說明，**並非正式法律合規意見**。
2. **零個人資料公開承諾**：公開 GitHub 倉庫、自動化測試夾具、`exports/` 導出檔、Docker 沙盒及 GitHub Pages 網站（`site/`）全部使用合成／模擬數據，`.gitignore` 與 `.dockerignore` 明確排除 `.env`、`data/`、`recon/`、`chrome-profile/` 及真實電郵評測檔。
3. **大學 IT 友善設計**：提供 [`SECURITY_FOR_IT.md`](SECURITY_FOR_IT.md)（及執行期 `/api/it-sheet`），透明列出所有端口（全部 `127.0.0.1`）、儲存位置、絕對禁止事項、一鍵徹底刪除方式及發布校驗方法。
4. **開源授權合規**：所有第三方模型與函式庫皆列明授權條款；`PyMuPDF`（AGPL-3.0 雙授權）與 `PyInstaller`（GPL-2.0 例外條款）已明確標示。
5. **評測誠實原則**：所有測試與評測報告（`TEST_REPORT.md`, `TECHNICAL_REPORT.md`, `eval/model_comparison_multi.md`, `eval/report.md`）均註明 `[Real]` 與 `[Simulated]`，無手填虛構數據，且明確披露未完成真人測試與已知弱點。
