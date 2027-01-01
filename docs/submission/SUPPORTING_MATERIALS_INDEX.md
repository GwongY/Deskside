# Deskside — 官方佐證資料索引 / Supporting Materials Index

**項目 / Project:** Deskside *(OC-SS-1022 · Hong Kong AI Agents Challenge 2026/27 · Student Stream Solo)*  
**作者 / Author:** Bosco Leung (The Hong Kong Polytechnic University)  
**更新日期 / Updated:** 2026-12-31 (`v0.1.1` · `d41eaa8`)

---

| 官方項目 | 準備狀態 | 連結 / 檔案位置 | 備註 |
|---|---|---|---|
| **1. 可運行作品連結**<br>Live Runnable Demo | ✅ 已構建（待合併 PR 及開啟 GitHub Pages） | **GitHub Pages 互動示範：** https://gwongy.github.io/Deskside/<br>原始碼：[`site/`](../../site/) + [`scripts/build_github_pages.py`](../../scripts/build_github_pages.py) + [`.github/workflows/pages.yml`](../../.github/workflows/pages.yml) | 直接由 Deskside 真實桌面工作台前端（`secretary/dashboard/static/`：`index.html`、`app.css`、`NotoSansHK.woff2` 及全部 32 個 JS 模組）1:1 編譯而成，配以純瀏覽器 `fetch`/`WebSocket` 模擬層（零私隱合成數據、支援 AG-UI 串流、T2/T2S 批准卡與 3 秒防誤觸、T3 `lead_there`、紅隊注入動畫、AI 群組、繁體中文切換及 `Exports` 導出檢視）。<br>**啟用步驟：** 合併本 PR 至 `main` → GitHub Repo `Settings` → `Pages` → `Build and deployment` → `Source: GitHub Actions`。 |
| **2. 技術佐證與補充材料**<br>Technical Evidence & Supplementary Materials | ✅ 已齊備（真人用家測試誠實留空） | • **GitHub 程式碼倉庫：** https://github.com/GwongY/Deskside<br>• **Agent 工作流配置 (YAML)：** [`exports/agent_workflow.yaml`](exports/agent_workflow.yaml)<br>• **工具與狀態 Schema (JSON)：** [`exports/agent_schemas.json`](exports/agent_schemas.json)<br>• **合規技術自檢 (JSON, `[Simulated]`)：** [`exports/compliance_selfcheck_simulated.json`](exports/compliance_selfcheck_simulated.json)<br>• **雙語技術報告：** [`TECHNICAL_REPORT.md`](TECHNICAL_REPORT.md)<br>• **紅隊 360 案例與離線測試報告：** [`TEST_REPORT.md`](TEST_REPORT.md)<br>• **離線私隱邊界自測報告：** [`PRIVACY_SELFTEST.md`](PRIVACY_SELFTEST.md)<br>• **大學 IT 安全說明：** [`SECURITY_FOR_IT.md`](SECURITY_FOR_IT.md)<br>• **模型比較與評測：** [`eval/model_comparison_multi.md`](../../eval/model_comparison_multi.md)、[`eval/cu_small_model_report.md`](../../eval/cu_small_model_report.md)、[`eval/report.md`](../../eval/report.md)<br>• **自動導出腳本：** [`scripts/export_submission_configs.py`](../../scripts/export_submission_configs.py)<br>• **簡報與影片分鏡：** [`Deskside_Proposal.pptx`](Deskside_Proposal.pptx)、[`VIDEO_STORYBOARD.md`](VIDEO_STORYBOARD.md) | 離線測試實測：**4,441 passed, 5 skipped, 0 failed**。<br>真人用家測試工具包已備妥（[`TRIAL_GUIDE.md`](TRIAL_GUIDE.md)、`scripts/trial.py`、`eval/trial_report.py`），惟尚未實際招募受試者完成測試，故**不填寫虛構數據**。 |
| **3. 原創性與資源使用聲明**<br>Originality & Resource Usage Disclosure | ✅ 已完成 | [`RESOURCE_DISCLOSURE.md`](RESOURCE_DISCLOSURE.md) | 詳列本地模型與 SHA-256、合成與真實數據邊界、完整依賴與授權（含 `PyMuPDF` AGPL-3.0 雙授權披露）、API/工具與 AI 輔助編程分工、賽前基礎 vs 比賽期間原創部分、以及 PDPO/PCPD/TC260/HKMA-ART 對齊說明。 |
| **4. 過往項目經驗**<br>Past Project Experience | ⏭️ 已略過（由作者自行填寫） | *未包含* | 依作者指示略過此項。 |

---

## 提交前檢查清單（Bosco 親自處理）
1. 合併本 PR 至 `main`，並於 GitHub Repo → **Settings → Pages → Source: GitHub Actions** 啟用，然後用無痕視窗打開 `https://gwongy.github.io/Deskside/` 實測一次。
2. 自行撰寫及補充「**4. 過往項目經驗**」（如其他獲獎紀錄、已上線作品、研究或實戰履歷）。
3. 核對簡報第 12 頁 `54.7% [Real]`（詳見 `docs/HANDOFF_2026-12-29.md` §4）。
4. 完成示範影片（放入最終旁白並輸出，見 `video/README.md`）、準備學生證副本並於截止時間前寄出。
