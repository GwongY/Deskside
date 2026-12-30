# Training task: agent, chat, app choice and mail (30 December 2026)

This file replaces GEMINI_TASK.md and every older training prompt. If this file and the code differ on how the app works, the code wins.
Goal: prepare four small LoRA experts for the local model Nanbeige 4.3 3B, then stop for the owner's check. Commit after each step.

| Expert | App steps it covers | Most examples |
|---|---|---|
| agent | agent_plan_* (computer-control clicking, typing, web & app steps) | 5,000 |
| chat | chat_group, chat_action | 1,500 |
| apps | app_choice, app_missing | 1,200 (900 + 300) |
| mail | extract, triage, eligibility | 3,000 |

## Rules
1. Work only in C:\AI Agent Challenge-train, on a new branch from training-baseline-3. Never touch C:\AI Agent Challenge. You may push this branch, never main. Never delete uncommitted work.
2. No training, uploads, API keys, spending or calls to a hosted model until the owner says so. Tests use a fake model. Only the rescoring in step 5 uses the graphics card.
3. Made-up data only. Never read, copy or quote data/, recon/, .env, real mail or eval/real_*.
4. Do not change what secretary/ sends to a model (prompts, forms, step names). Do not weaken safety code or tests.
5. Never train on scoring tasks: the 850 tasks, eval/expert_holdout/, eval/windows_oq_holdout.py, eval/scam_dev_train.jsonl, eval/chat_understanding/ or any other test set in eval/. Share no wording, layout or names with them.
6. Label every score [Simulated] or [Real]. Never type a score by hand.
7. Unknown names and missing fields must stop with an error. No "except Exception: pass".
8. Money limits, over all runs: 400 Adaption credits and US$100 on SCNet.
9. Cover students, workers, families, retired people and others, in English, Traditional Chinese, Cantonese and mixed.

## Step 1: check what exists
Look at training/, eval/expert_compare.py and the last commits. Older notes say the chat, apps and mail example makers had wrong labels and that --send never called the teacher. Check whether that is still true and say what you find. Keep what is right.

## Step 2: fix the four example makers
- **Agent:** record examples by running the real `runner.run_agent_loop` and `runner.resume_agent_loop` with a stand-in model called by `_default_planner` across all 46 builders and all families (o-r, a-c, d+k, l-n, g+h, i+j, e+f), enforcing strict short-form PlannerCall / FinishCall rules.
- **Chat:** get the messages by running the real router with a stand-in model. Name each group and action by its key and look its number up in ai_router.GROUPS and GROUP_ACTIONS (the keys are calendar_tasks and websites, not calendar_and_tasks or website). Test request, group key and action key against a table. Cover every group and action, with short, vague, angry, follow-up and two-wishes messages.
- **Apps:** build the messages with the functions in app_choice.py, matching live `begin` ("Apps: **", "Missing: **") and closing "**". About a third have the answer "none". Never reuse the example apps, people or requests inside app_choice.py. For app_missing, "done" must really show what was done, and the answer is a part of the request not done yet. It is not a check for missing details such as an amount.
- **Mail:** code invents the case and the full answer first, and the teacher only writes the mail around it. Use build_extract_parts, build_triage_messages and build_eligibility_messages, with answers in today's schema. Most should be easy to misread: posted, class and event dates that are not deadlines, moved dates, ranges, relative dates, two dates, nothing to do. The model now gives too many wrong or extra dates, so include many mails where the right answer is no deadline. Keep a mail only if every fact of the answer is in it and no extra date appears.
- **Variety:** replace names, numbers, dates and codes by a mark. No pattern of request plus reply may be more than 2% of an expert's examples. Refuse to save a set that fails. Fewer good examples are better than copies.
- Split train and dev by scenario builder and seed, with no scenario in both.

## Step 3: training/make_examples.py
- Build the real --send path: teacher call, checks, at most 2 tries, credit stop, --resume, and kept or refused with the reason. Test it with a fake teacher. The key comes only from ADAPTION_API_KEY and is never printed or stored.
- --dry-run is the default and estimates calls, tokens and credits. Add --pilot 300 and --max-credits 400 as one total over all runs.
- Store examples with their seeds in training/data_experts/<expert>/, plus a fingerprint of the prompts and forms they were made from.

## Step 4: training kit
- agent: rank 16, alpha 32, lr 2e-4, 2 epochs, max length 12288. apps: rank 8, alpha 16, lr 1e-4, 3 epochs, max length 4096. mail: rank 16, alpha 32, lr 1e-4, 2 epochs, 4096. chat: like mail, with the length its prompt needs. Loss on the reply only. Drop and count longer examples, never cut them.
- The text given to training must equal what llama-server's chat template gives in the app. Test this.
- Add a 20-step speed test that prints hours and US$ for the full run, --max-usd-total 100 over all runs, checkpoints and --resume.
- Run the full offline tests, commit and push the branch.

## Step 5: wait for the final main commit, then snapshot
- The owner gives you a commit after the merge and the rename to Deskside. Do steps 1 to 4 before it comes. Do not guess the commit.
- Merge it, rebuild the examples' messages from the new code, run the full tests and tag a new snapshot. After this tag, do not merge main again.
- When the graphics card is free, rescore the untrained model on the same 850 tasks.

## Step 6: report and stop
Give each step as done or not done, with its commit and test; 5 complete examples of each app step; counts per expert and the largest pattern share; the dry run's credits, estimated hours and US$; the new untrained scores; and the exact commands for the pilot of 300 and the 20-step speed test. Say plainly what is not done. Then stop.
