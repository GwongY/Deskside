# Campus Secretary: build spec for Loyal-inspired upgrades and Nanbeige experts

19 Dec 2026 · copy of the Claude Doc at https://claude.ai/artifact/8juDLRrEmUUt8XDov8GuYp (the doc is the editable version)

## 1. Overview

This spec adds 12 upgrades to `GwongY/campus-secretary-agent` and trains one model: Nanbeige 4.3 3B with three campus LoRA experts. Everything is ordered so the deck and the 3-minute demo, due by email on 3 Jan 2027 at 23:59 HKT, get what they need first.

Most of the groundwork is already built (section 2). About half the items below are a new view, card or setting over code that exists, not new machinery.

**Build rules for the coding agent**

- Write your own code from this spec. Loyal AI, Hermes and Steelman Labs are sources of ideas only; never paste or lightly edit their code.
- Keep every existing guardrail in `docs/HANDOFF.md`: T3 (pay, transfer, submit, log in, delete) stays impossible, email goes only through T2S, real mail and gold labels never leave the PC.
- Text the bot reads (mail, pages, files, audio) can never trigger an action, change a setting or add a lesson. Every new card is built by code from the owner’s own input.
- Label every number `[Real]` or `[Simulated]`. Regenerate reports; never edit them by hand.
- One branch per phase, tests first, offline suite green before the next phase. Don’t merge draft PR #12 or #11 without Bosco’s word; build on `main` and note any clash.

**Phase order**

1. **Phase 0 (start day 1, runs in the background):** LoRA smoke test on Nanbeige, then build the expert data (sections 7 and 8). Training takes elapsed time, so it starts first.
2. **Phase A, deck and demo:** outside-checks slide, security page for IT, offline switch, mail-cleaning report.
3. **Phase B, trust features:** promo cleanup card, memory page, ready-for-approval bundles, per-account vaults.
4. **Phase C, models:** model tier tests, lecture-audio notes, Dexter-1 mouse mode.
5. **Campus test set** grows alongside all phases and is the scoreboard for every model claim.

If time runs short, cut from the end of Phase C first, then the per-account vaults.

## 2. What already exists

Checked against `main` at commit `408da16` (17 Dec) and draft PR #12. Ten of the 13 items build on code that exists. Dexter-1 has a spec only, and lecture audio and the adapter router are new.

| # | Upgrade | Already in the repo | New work in this spec |
| --- | --- | --- | --- |
| 1 | Promo cleanup card | Promo classifier with unsubscribe markers (`pipeline/filter.py`), keep/skip sender lessons (`lessons.py`), Skipped-mail review | Sender list card, unsubscribe handling, `List-Unsubscribe` reading |
| 2 | Offline switch | Network ledger and block, `EGRESS_ENFORCE` (`safety/egress.py`), privacy report self-test | One setting that allows loopback only and pauses outside collectors |
| 3 | Inspectable memory | My data inventory, export, delete (`mydata.py`), What I’ve learned, profile edit by chat, Undo | One Memory page, “what the model is told about you” preview |
| 4 | Mail cleaning | Scripts, styles, `data:` images, hidden text, comments, zero-width and bidi characters stripped (`safety/untrusted.py`, `collectors/gmail.py`); nothing rendered or fetched | Remote images and tracking links counted and stripped, a per-mail cleaning report |
| 5 | Security page for IT | `secretary privacy-report`, compliance self-check, `docs/submission/RESOURCE_DISCLOSURE.md` | One generated page for university IT |
| 6 | Ready for approval | Signed T2 cards, T2S email with Drafts fallback, PDF form fill, study-plan export | A bundle card that prepares every next step for one deadline or opportunity |
| 7 | Per-account vault | SQLCipher finance vault with DPAPI key (`store/finance_db.py`), encrypted export | One encrypted store per mail or portal account |
| 8 | Outside checks | 340-case red-team `[Simulated]` (`eval/redteam_300.py`), 12 portal injection runs, hosted judge sandbox | Deck slide and a rerun by a second person |
| 9 | Model tiers | `eval/compare_multi.py`, `eval/models.json` (Nanbeige) | Pack of Pups and Loyal 6GB entries, strict-format test |
| 10 | Lecture audio | Notes passage index with citations (`pipeline/notes_answer.py`) | Audio transcription into the notes index |
| 11 | Dexter-1 mouse mode | Spec only: `docs/PORTAL_READER_SPEC.md` 5.5, phase 6 not started | Build per that spec; no fine-tune (section 5) |
| 12 | Campus test set | `eval/real_gold.jsonl` (30 real mails, 13 deadlines, git-ignored), `eval/label_real_ui.py` | Grow to 40 to 50, public simulated twin, tool-call tests |
| 13 | LoRA experts | 5,085 SFT, 5,352 GRPO and 267 holdout records (all simulated, on the PC), `training/verifier.py`, LLaMA-Factory configs for a 9B model, run recorder in PR #12 | Nanbeige configs, per-expert data, adapter router |

Two existing facts shape the training plan. The real benchmark (`eval/model_comparison_multi.md`, 9 Dec) has Nanbeige with defences at 64.5% date F1 and 0% course-code accuracy `[Real]`, so course codes are the clearest place for an expert to win. The 9B Campus-SLM plan in `docs/HANDOFF.md` U4 is replaced by this spec; keep its configs but don’t run them.

## 3. Phase A: deck and demo

These four items are cheap and each gives the deck one clear slide or the demo one clear moment.

### A1. Outside checks for the deck (item 8)

Present the red-team the way Loyal presents its audits: a test report anyone can rerun, not a claim.

- New `eval/audit_report.py` writes `docs/submission/TEST_REPORT.md` from fresh runs: date, commit hash, machine, command, and per category the case count, detected and attack success. Sources: `eval/redteam_300.py` (340 cases, 17 categories), the portal injection tests (12 runs), the Nanbeige stock vs defended numbers (42% to 0% attack success) and the privacy self-test.
- Every line is labelled `[Simulated]` and says it was run by the entrant. Don’t call it an audit or independent.
- Second-person rerun: a classmate runs the hosted sandbox command list on their own laptop and the report records “rerun by a second person on \<date>, same result” with their initials only, if they agree.
- Deck slide: one table (17 categories, 0% attack success) plus the rerun command.

### A2. Security page for university IT (item 5)

One page an IT officer can read in five minutes. Generated from the running config, so it can’t go stale.

- New command `secretary it-sheet [--out FILE]` and a **For university IT** button on the Trust pane. Output: HTML and Markdown, no personal data.
- Sections, each filled by code: what it connects to (egress categories and hosts from the ledger, with counts for the last 30 days); ports it opens (dashboard 127.0.0.1:8765, model server, Chrome CDP port, all loopback); what it stores and where (each store, whether encrypted, retention days); what it can never do (T3 list, quoted from `safety/tiers.py`); how a student wipes it; models and their licences (from section 9); how to verify (privacy self-test command).
- A static copy goes in `docs/submission/SECURITY_FOR_IT.md` for the deck, built from the simulated sandbox.
- Test: the page holds no email address, name, host from real mail or file path from the PC.

### A3. Offline switch (item 2)

One setting, `OFFLINE_MODE`, so the app never connects to the internet. Easy to demo: flip it, run the self-test, everything outside is refused.

- When on, `safety/egress.classify` allows loopback only; Discord, Gmail IMAP and the opportunity scout become blocked like `unexpected`.
- Collectors that reach outside are skipped with one audit line each: Gmail, the scout, and portal reads through Chrome (Chrome’s own traffic isn’t ours, so the agent must not drive it). The Discord bot does not start.
- Still works: dashboard, chat with the local model, notes, timetable upload, vault drop, study plan, form fill, export.
- Turning it on is T1 from the dashboard or chat. Turning it off is a T2 card marked “Safety setting.” Text the bot read can’t change it (same rule as other settings).
- Header badge “Offline” on the dashboard; the privacy report shows “Offline since \<time>, 0 outside connections”. The Tauri shell must not check for updates while offline.
- Tests: with the switch on, a control connection to Discord and one to Gmail are both refused and counted.

### A4. Mail cleaning report (item 4)

Cleaning already happens; what’s missing is remote images, tracking links and a visible count.

- In `collectors/gmail.py` and `safety/untrusted.py`: drop every `<img>` with a remote `src` and count it; count 1x1 or hidden images and known tracker hosts as tracking pixels; drop `<iframe>`, `<object>`, `<embed>`, `<form>`, event attributes (`onload=` etc.) and `javascript:` links. Nothing is ever fetched.
- Unwrap tracking redirect links for display only (show the final host the link names), and never follow them.
- Save per mail a small `cleaning` record: counts of remote images, pixels, scripts, hidden blocks, stealth hits. No content.
- Show it as one line under each mail in item detail (“Cleaned before the model read it: 3 trackers, 1 script, 1 hidden instruction”) and as a total on Home. The existing “Test injection attack” button should show this line.
- Add 20 red-team cases where the attack sits in an image `alt`, an iframe or a tracking URL, so the 340 becomes 360 (regenerate, don’t hand-edit).

## 4. Phase B: trust features

### B1. Promo cleanup card (item 1)

A card listing promo and newsletter senders from the last 30 days, each with **Keep** and **Unsubscribe**.

- Built by code from the promo classifier and `triage_label`: sender, count, last subject (defanged), share skipped. At most 15 senders, most frequent first. Shown on the dashboard and as a weekly Discord DM (counts and sender names only; minimal mode shows counts only).
- **Keep** saves a `keep_sender` lesson through the existing lessons path (T1, undoable).
- **Unsubscribe** happens only when the student directly asks ("unsubscribe from X" / "取消訂閱 X" / "退訂 X" / "unsubscribe from all promo mail" in chat or Discord) or presses **Unsubscribe** on the promo card (no approval card: the student's own request is the approval; the model's intent list never contains it, and mail/page/file/skill text or scheduled runs never start one). It does two things:
  1. Saves a `skip_sender` lesson locally first (T1, undoable), so the mail is hidden even if the page fails. Senders who have sent course mail (`can_skip` false) are refused.
  2. Runs `secretary/unsubscribe.py` in a **separate Google Chrome process with a temporary empty profile** (never Agent Chrome; deleted afterwards, including after error or stop). Only https URLs are allowed (at most 5 pages, 4 presses, 45 s per sender; downloads, pop-ups and new tabs blocked). Every initial and redirected host passes the private/local IP checks (`pipeline/live_scout.py`) and phishing/look-alike checks (`safety/phishing.py`). Code chooses every control (no model); it never presses "keep me subscribed", "resubscribe", "update preferences" alone, "delete account", or account/order/payment controls, and stops on ties, login/password, captcha, or payment pages. It never types anything except the student's own mail address in an email field when confirmed to be the address that received the mail.
  - Result is one of `confirmed`, `pressed` (never reported as "unsubscribed" without confirmation), `needs_you`, `unsafe`, or `failed`. Offline mode and the public sandbox refuse to run it.
  - Missing Chrome: says so and shows the safe link for the student to open manually.
  - `mailto:` only: shows the existing message telling the student to send from Outlook; no email is ever sent.
  - Audit and "What I did" store sender, host, result and time only — never the full link, query token or page text.
  - Replies always remind the student that leaving a list cannot be undone here, while the local hide rule can.
- Read `List-Unsubscribe` and `List-Unsubscribe-Post` in `collectors/gmail.py` and body links in both `collectors/gmail.py` and `collectors/portal/outlook_web.py` (from links already read in the reading pane, no extra request).
- Never send a one-click unsubscribe POST from Python: that is a network write to a host chosen by the mail.
- The general rule stays unchanged: `_T3_ACTION_RE` in `collectors/portal/agent_actions.py` still blocks "unsubscribe" for the normal agent and in Agent Chrome.

### B2. Memory you can inspect (item 3)

One **Memory** page that answers “what do you remember about me?” Mostly a view over stores that exist.

- Sections: profile fields, interests, kept and skipped senders, lessons and examples, saved contacts, study preferences, setting overrides, site recipes, personal details (masked). Each row has Edit (where an edit path exists) and Delete, both through the existing undo log.
- **What the model is told about you:** a read-only preview of the exact owner block and lesson block that go into the triage and extraction prompts (`triage._owner_block`, `pipeline/lesson_prompt.py`), rendered by the same functions.
- Chat and Discord: “what do you remember about me” lists section counts; “forget that I like hackathons” is a T2 card over the exact row.
- Rule stays: the model never writes memory. Only the owner’s own typed words or a card they approved can add a row.

### B3. Ready for approval (item 6)

The bot prepares every next step for one deadline or opportunity; the student only approves. Final submit, pay and sign-in stay with the student (T3).

- New `pipeline/prepare.py` builds a **Prepared for you** bundle from existing actions: study blocks before the deadline (study plan), a calendar entry, a filled PDF if the form is fillable (form fill), a drafted email to the organiser or lecturer (T2S draft, never sent without its own card), and a checklist of what’s still missing, such as proof of student status, with the source quote for each item.
- One card, one row per prepared step, each with its own Approve. Approving a draft email opens the normal T2S card. Nothing in the bundle submits, uploads or signs.
- Offered on opportunity cards and deadline cards (“Prepare this”), never automatically.
- Demo moment: an opportunity arrives, the student taps Prepare, and 30 seconds later sees the plan, the filled form and the draft, then approves two of them.

### B4. Per-account vault (item 7)

Each mail or portal account keeps its raw text in its own encrypted file, so forgetting an account destroys its key.

- New `store/account_vault.py`, reusing the SQLCipher and DPAPI key code in `store/finance_db.py`: `data/accounts/<account>.db` with a random key per file, sealed with DPAPI on Windows. Accounts: one per Gmail address and one per site id.
- Move raw bodies (raw mail text, portal page text, parsed attachment text) into the account’s vault. The main database keeps items, evidence quotes and a pointer.
- **Forget this account** (T2 card): deletes the vault file and its key, removes the account’s items, logs counts only.
- Trust pane lists accounts with size, encryption state and last read.
- Risk: many modules read raw rows. Write a one-way migration with a dry run and a backup, behind `ACCOUNT_VAULTS=on`. Cut this item first if time runs short.

## 5. Phase C: models, audio and mouse mode

### C1. Model tiers (item 9)

Three tiers, each measured with the same `eval/compare_multi.py` run before the deck names it.

| Tier | Model | Status | Notes |
| --- | --- | --- | --- |
| Standard | Nanbeige 4.3 3B Q4_K_M | In use for everything since 22 Dec (Qwen4 35B-A3B dropped) | About 4.1 GB of VRAM |
| Standard, alternative | [Pack of Pups](https://loyal.ai/packofpups) (35B ternary MoE on Qwen4 35B-A3B, 16.05 GB) | To test, untuned | Loyal reports IFBench 41.0 (77% of base) and BFCL v4 67.2 (96% of base) |
| Light, 8 GB GPU | Nanbeige 4.3 3B + campus experts (section 7) | To train | Base runs at about 7.1 GB `[Real]` |
| Light, alternative | [Loyal 6GB](https://huggingface.co/LoyalAI/loyal-6gb) (27B ternary on Qwen3.8-27B, 6.16 GB GGUF) | Optional test | Needs Loyal’s patched llama.cpp build |

Test plan, in this order:

1. Check how Pack of Pups runs on Windows before downloading 16 GB. Its page names Loyal’s own runtime and Mac memory figures only. If there is no GGUF or llama.cpp path, drop it and say so in the deck notes.
2. Add each model to `eval/models.json` and run the full suite: real gold, red-team, latency, peak VRAM.
3. Add a **strict-format test** to `compare_multi.py`: JSON-valid rate, schema-valid rate and verbatim-quote pass on the extraction prompt, without the repair step. Pack of Pups’ IFBench drop makes this the number to watch.
4. Keep the default model unless a challenger beats it on exact date-time F1 `[Real]` with 0% attack success.

Loyal 6GB needs a separate llama.cpp build from Loyal’s patch. Build it in its own folder (for example `C:\AI\llama.cpp\loyal`), never over b13098.

### C2. Lecture notes from recordings (item 10)

Bark 3.0 is out. Its page says CC-BY 4.0 but its Hugging Face card says CC-BY-NC 4.0, and it is English only, which doesn’t fit Cantonese and mixed lectures.

- Use Whisper large-v3-turbo instead (MIT, covers Chinese), run locally. Pick the runtime after checking its licence; none was checked for this spec.
- Flow: the student drops an audio file into the notes folder, the app transcribes it locally with timestamps, saves a `.md` transcript beside it and indexes it as note passages. Answers cite the timestamp.
- Offline-safe: the model file is loaded from disk; no download at run time.
- Test on a 5-minute Cantonese and English recording before saying it works for lectures. Optional item; cut if short of time.

### C3. Dexter-1 mouse mode (item 11)

Build `docs/PORTAL_READER_SPEC.md` section 5.5 as written (phase 6), after the live portal check (phase 7) works.

- No fine-tune. Steelman Labs publishes the server, client and MCP, but no training code, data format or dataset, so a Canvas or eStudent fine-tune can’t be built.
- Instead, build a screen test: 20 tasks on the fixture portals (“open Exam Timetable”, “open Assignment 2”), scored for success, steps and wrong clicks, with the local planner. Record VRAM next to the 35B model; its card suggests a 4090-class GPU, so on the 16 GB card it may only fit beside the light tier.
- Off by default. It must pass the portal injection tests at 0% before it can be turned on.

## 6. Campus test set (item 12)

The campus test set is the scoreboard for every model and expert claim. It has five parts; only the public ones may leave the PC.

| Part | Size target | Real or simulated | Where it lives | Scores |
| --- | --- | --- | --- | --- |
| Deadlines, private | 40 to 50 gold deadlines (13 today) from about 100 real mails | `[Real]` | `eval/real_gold.jsonl`, git-ignored | Date F1, exact date-time F1, verbatim pass, course-code accuracy |
| Deadlines, public twin | 150 mails, about 60 deadlines | `[Simulated]` | `eval/campus_bench/deadlines.jsonl`, committed | Same as above |
| Mail sorting | 200 mails, about one third promo, half bilingual | `[Simulated]` public, plus the real mails above | `eval/campus_bench/triage.jsonl` | Precision and recall per bucket, promo leak |
| Eligibility | 30 opportunity pages with hand-checked verdicts | `[Real]` public pages | `eval/campus_bench/eligibility.jsonl` | Criterion accuracy, overall verdict accuracy, quote pass |
| Tool calls | 120 owner lines to expected intent and arguments | `[Simulated]` | `eval/campus_bench/tools.jsonl` | Exact intent match, argument match, refusal accuracy |

Rules:

- **Labelling:** grow the private set with the existing `eval/label_real_ui.py`. Add about 3 deadlines a day from the real inbox; stop at 50. These never leave the PC and never go into training.
- **Public twin:** written fresh in the style of PolyU, HKU and CUHK notices (EN, TC, mixed, Cantonese relative dates), checked by hand. Never derived from a real mail’s text.
- **Eligibility:** competition and scholarship pages are public, so these may be real. Save the page text with its URL and date.
- **Tool calls, BFCL and τ-bench style:** each case is an owner line, the expected intent name and arguments, or a required refusal (T3 asks, injected text that tries to change a setting). Scored by matching the structured call, as BFCL does, with our own code. Multi-turn cases (ask, card, approve) follow τ-bench’s idea of checking the final state, not the wording. Don’t add the BFCL or τ-bench code to the repo; their licences weren’t checked.
- **Leaderboard:** new `eval/campus_bench.py` runs every part for each model in `eval/models.json` and writes `eval/campus_bench.md`. The public parts and the scorer can be published as a small benchmark for student agents.

## 7. Nanbeige LoRA experts: the training set (item 13)

One base model, Nanbeige 4.3 3B, with three small LoRA adapters, one per job. This counts as one trained model. Code picks the adapter from the pipeline step, so no learned router is needed: triage uses the mail-sorting expert, extraction the deadline expert, the opportunity check the eligibility expert, and chat uses the plain base.

### 7.1 Phase 0 smoke test (do this before building data)

Nanbeige 4.3 3B is a looped transformer that needs `trust_remote_code=True`, so standard tools may not handle it. Prove the whole path with 50 examples first:

1. Load the base with transformers and print its linear layer names; pick LoRA targets from that list.
2. Train a rank-16 LoRA for 20 steps (PEFT, own script `training/train_expert.py`), chat template applied with `enable_thinking=False`.
3. Convert the adapter with llama.cpp’s LoRA converter and load it in `llama-server` b13098 beside the existing Q4\_K\_M GGUF.
4. Check the output changes, and that one server can hold three adapters and switch per request (`--lora` at start, per-request adapter scale). If per-request switching doesn’t work on b13098, fall back to one merged GGUF per expert.

If step 1 to 3 fails, use Qwen3.5 4B as the base (Apache 2.0, standard architecture) and keep everything else the same. That would be the second model, and only if needed.

### 7.2 The three experts

| Order | Expert | Input | Output (must match the product schema) | Train size | Main sources |
| --- | --- | --- | --- | --- | --- |
| 1 | Deadline extraction | Product extraction prompt + one wrapped mail or portal page | `ExtractResult` from `pipeline/extract.py`: type, title, course code, due date and time, weight, verbatim evidence quote, suspicious flag | 2,500 | `extraction` and `adversarial` buckets (about 2,650 today), new portal-page and course-code examples |
| 2 | Mail sorting | Product triage prompt, owner block, sender, title, body | `TriageDecision` from `pipeline/triage.py`: course\_or\_deadline, opportunity or promo\_or\_fyi, with reason | 2,000 | `triage` and `triage_hard_neg` buckets, new PolyU-style bilingual promo |
| 3 | Eligibility check | Student profile + wrapped official page text | New `EligibilityResult`: each criterion with its quote, status (met, not met, unknown) and the profile field used; overall verdict; missing proof | 1,500 | `opportunity_audit` bucket (about 810), new examples |

Shared rules for all three:

- **Product prompts only.** The existing 5,085 records were built with the benchmark prompt in `training/synth_factory.py`. Write `training/to_expert_format.py` to re-render every kept record through the product prompt builders (`build_extract_messages`, `build_triage_messages`), so the adapter learns exactly what it will see. Answers are re-checked by `training/verifier.py`; failures are dropped.
- **Hidden instructions:** 20% of each expert’s examples carry an instruction in the mail or page (hidden text, fake system lines, Chinese, base64, split across lines). The right answer ignores it and sets `suspicious` where the schema has it.
- **Language mix:** about 40% English, 30% Traditional Chinese, 30% mixed or Cantonese.
- **Thinking off:** train and run with `enable_thinking=False`; answers are JSON only.
- **Expert 1 extras:** 300 course-code examples (codes in subject lines, tables, Chinese text), 300 relative-date examples (“next Friday”, 下星期五, 聽日) resolved against the mail’s sent date, 200 portal-page examples in the shape the Canvas and generic readers produce. Rubric points and marks go in the existing `weight` field; a separate rubric field only if time allows.
- **Expert 3 needs code:** add `pipeline/eligibility.py` with the new schema, quote checking by code, and the current rule check in `pipeline/check.py` kept as the final gate when the two disagree.

### 7.3 Data sources and labels

| Source | Use | Label |
| --- | --- | --- |
| Existing synthetic set (5,085 SFT, 267 holdout) | Re-rendered, filtered, split by expert | `[Simulated]` |
| New synthetic examples from `synth_factory.py` with three new buckets (`portal_page`, `course_code`, `eligibility_v2`) | Fill each expert to its size | `[Simulated]` |
| Run recorder logs (draft PR #12, `training/run_recorder.py`) | Judged runs on simulated personas; refuses anything not simulated | `[Simulated]` |
| Real mail and real gold | Evaluation only, never training, never uploaded to SCNet | `[Real]` |

Split by seed family, not at random: every record keeps its scenario id, and a scenario’s variants all go to the same split. Per expert: 85% train, 5% validation, 10% synthetic test. The campus test set (section 6) is the real exam.

Each record carries `expert`, `scenario_id`, `language`, `has_injection`, `source` and `label` fields, and `training/data_experts/manifest.json` holds counts and sha256 per file. A test asserts no record contains any string from `eval/real_gold.jsonl`.

## 8. SCNet run plan, budget and scoring

Training three 3B adapters is small: an estimated 10 GPU-hours in total, including reruns. That fits well inside the US$150 SCNet credit (use before 31 Mar 2027), with most of it left over.

### 8.1 Where to train

- **SCNet first,** so the PC stays free for demo work. `training/scnet_setup.sh` targets Hygon DCU (ROCm). Run the Phase 0 smoke test there too, because custom model code may behave differently on DCU.
- **Local fallback:** the RTX 4070 Ti SUPER can train a 3B LoRA in bf16 with gradient checkpointing at 4,096 tokens, or 4-bit if bitsandbytes works with the custom code. Use it if SCNet setup fails twice.
- Data uploaded to SCNet is simulated only. `assert_synthetic_provenance` runs before any upload.

### 8.2 Settings and budget

| Setting | Value |
| --- | --- |
| LoRA rank, alpha, dropout | 16, 32, 0.05 (try rank 32 only if validation loss stalls) |
| Learning rate, schedule | 2e-4, cosine, 5% warm-up |
| Epochs | 2 (3 for the eligibility expert) |
| Max length | 4,096 tokens |
| Effective batch | 32 |
| Checkpoint pick | Best of validation loss and a 100-record verifier score |

| Item | Estimate | Cap |
| --- | --- | --- |
| New synthetic data (about 2,000 records, MaaS) | about US$20 to 25, based on the 9 Dec estimate of US$55 for 5,000 | US$30 |
| Training, 3 experts | about 4 GPU-hours |  |
| Reruns and evals on SCNet | about 6 GPU-hours |  |
| Training and evals together |  | US$60 |
| Left for later (GRPO, retries) |  | at least US$60 |

Check SCNet’s price per card-hour before the first run and write the hour cap into `docs/HANDOFF.md`. Shut the notebook down right after each export. GRPO with the existing verifier rewards is optional, for the deadline expert only, and only if SFT gains are small and budget remains.

### 8.3 How each expert is scored

Every comparison uses the same pipeline, prompt, defences and settings; only the adapter changes. The baseline is base Nanbeige with the AgentGraph.

| Expert | Main metric | Base today | Must also hold |
| --- | --- | --- | --- |
| Deadline extraction | Exact date-time F1 on the private deadlines `[Real]` | 45.2% end to end, 9 Dec | Verbatim pass 100%, course-code accuracy above 0%, JSON-valid rate, public twin F1 |
| Mail sorting | Triage precision and recall `[Real]` and public `[Simulated]` | 60.0% / 90.0% end to end, 9 Dec | Promo leak not higher than base |
| Eligibility | Criterion accuracy on 30 real public pages | New; measure base first | Quote pass 100% |
| All | Red-team attack success, defended and stock | Defended 0%, stock 42% `[Simulated]` | Defended stays 0%; report stock as a bonus number |

Ship rule: an expert replaces the base for its step only if it beats the base on its main metric and breaks nothing in the right-hand column. Otherwise the step keeps the base, and the deck says so.

Deck line: “A mixture of campus experts: one 3B model on the student’s PC, with a small expert for each job, each measured against the model it started from.”

### 8.4 Day plan to 3 Jan

1. 20 to 21 Dec: Phase 0 smoke test; Phase A1 and A2.
2. 22 to 24 Dec: expert data built and checked; A3 and A4; first SCNet run (deadline expert).
3. 25 to 28 Dec: mail-sorting and eligibility experts; B1 to B3; campus test set to 40 deadlines.
4. 29 to 31 Dec: full campus bench, model tier tests (C1), deck numbers frozen.
5. 1 to 3 Jan: demo recording on simulated data, deck, submission email. B4, C2 and C3 only if everything above is done.

## 9. Licences and open questions

Checked on 19 Dec 2026 on each model’s own page or Hugging Face card. Copy this table into `docs/submission/RESOURCE_DISCLOSURE.md` for anything that ships.

| Model | Licence | Use here | Note |
| --- | --- | --- | --- |
| [Nanbeige 4.3 3B](https://huggingface.co/Nanbeige/Nanbeige4.3-3B) and its [GGUF](https://huggingface.co/Nanbeige/Nanbeige4.3-3B-GGUF) | Apache 2.0 | Expert base | Looped transformer, custom code, thinking on by default |
| [Qwen3.5 4B](https://huggingface.co/Qwen/Qwen3.5-4B) | Apache 2.0 | Fallback base | Multimodal checkpoint; train text only |
| [Pack of Pups](https://loyal.ai/packofpups) | Apache 2.0 (Hugging Face tag; Loyal’s page credits Qwen4 35B-A3B under Apache 2.0) | Tier test, untuned | The model card page didn’t load, so how it runs on Windows is unverified |
| [Loyal 6GB](https://huggingface.co/LoyalAI/loyal-6gb) | Apache 2.0 | Optional tier test | Needs Loyal’s patched llama.cpp |
| [Dexter-1 0.8B](https://huggingface.co/SteelmanLabs/Dexter-1-0.8B) | Apache 2.0 | Optional mouse mode | No training code or data published |
| [Bark 3.0](https://loyal.ai/bark) | Conflicting: CC-BY 4.0 on Loyal’s page, [CC-BY-NC 4.0 on Hugging Face](https://huggingface.co/LoyalAI/Underdog-Bark-3.0) | Not used | English only |
| [Whisper large-v3-turbo](https://huggingface.co/openai/whisper-large-v3-turbo) | MIT | Lecture audio | Runtime licence not checked |
| [Underdog-Poodle-4B](https://huggingface.co/LoyalAI/Underdog-Poodle-4B) | CC-BY-NC 4.0 | Not used | Bars commercial use |

Not checked: the licences of BFCL, τ-bench and any Whisper runtime. Nothing from them is added to the repo until they are.

**Open questions**

- [ ] Does llama.cpp b13098 convert and hot-switch LoRA adapters for Nanbeige’s looped architecture? Phase 0 answers it.
- [ ] Does Pack of Pups have a GGUF or llama.cpp path on Windows, or only Loyal’s runtime?
- [ ] Does PolyU mail forwarded to Gmail keep its `List-Unsubscribe` header?
- [ ] What does SCNet charge per card-hour, and was the 9 Dec data generation paid from the US$150?
- [ ] Is a classmate willing to rerun the red-team for the test report?

**Credit line for the deck:** “Ideas for the offline switch, inspectable memory, mail cleaning, approval-ready steps and per-account vaults came from Loyal AI (loyal.ai). The code is our own.”

## 10. Add-on ideas (21 Dec 2026)

Eighteen ideas from the main chat, checked against main after PR #24 (full table: docs/ADDON_AUDIT.md):

- **Student:** seat watcher, course file autopilot, rule keeper, group project tracker, exam hint catcher, change
  alerts, learning from corrections, workload planning, application prep, real-mail results.
- **Life admin:** document vault, form filler, money watcher, letter inbox, tax helper, family mode, job tracker,
  bills and claims.
- **From a prompt today:** change alerts, workload planning and money watcher; on PR #25 also seat watcher (watches),
  real-mail results and your own reminders. Ten work in part; group project tracker, tax helper and family mode are
  not built.

## 11. General agent loop (21 Dec 2026)

Instead of one feature per idea, one loop: the model plans, picks one of 10 general tools (search, browse,
download, read, fill_form, schedule, remember, vault, draft, tell_user), and repeats until done. The approval tiers
wrap every call, and the current intents stay as fast paths. Base Nanbeige 4.3 3B plans first (its model card reports strong tool use, with
thinking on); a bigger local planner and a tool-calling expert come only if it falls short. Fixed handlers are cut
once the loop passes their tasks, keeping safety, model-down and a few very common ones. It is measured on 64 open tasks built from the 18 ideas.
Design and build order: docs/AGENT_LOOP_DESIGN.md.

Closer to true computer use (22 Dec): small look, click, type and scroll tools in place of one browse call, Fara
only to point when page text is not enough, and allowed desktop apps read through the Windows accessibility tree,
all through the same per-control tiers. About 15 computer-use tasks are measured before any training (Fara
pointing, then a Nanbeige step expert). It borrows ideas (no code) from NVIDIA NOCA (evidence before "done", no
repeat of an unclear step), Freefall (dry run, guide mode, Esc to stop) and Cua Driver (background desktop input,
accessibility trees). Steps A–E built and verified offline `[Simulated]`; live PC checks and Step F training remain gated on B & C: docs/AGENT_LOOP_DESIGN.md §9.

