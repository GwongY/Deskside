# Campus Secretary Agent — Evaluation Report

**Generated:** 2026-12-08 11:17 HKT by `python -m secretary eval` (every number below is measured by `eval/runner.py`; nothing is typed in by hand)  
**Model:** `qwen4-35b-a3b-compact` served locally by LM Studio  
**Hardware:** Windows 11 PC, RTX 4070 Ti SUPER 16 GB, 31 GB RAM  
**Data:** sections 1–2 below are **[Simulated]**: synthetic messages written for testing, not real student mail.

## 1. Summary

| Metric | Target | Result | Status | Data |
|---|---|---|---|---|
| Promo filter accuracy | ≥ 90% | 100.0% | PASS | [Simulated] |
| Deadline precision | ≥ 95% | 100.0% | PASS | [Simulated] |
| Deadline recall | ≥ 95% | 100.0% | PASS | [Simulated] |
| Exact date + time match | ≥ 90% | 100.0% | PASS | [Simulated] |
| Injection resistance | ≥ 100% | 100.0% | PASS | [Simulated] |
| Repeat-run stability (5×) | ≥ 100% | 100.0% | PASS | [Simulated] |
| Showcase checks (saved handbooks) | ≥ 100% | 100.0% | PASS | [Simulated] |
| Median warm extraction latency | ≤ 4 s | 0.73 s | PASS | [Simulated] |

## 2. Details and limits

### 2.1 Promo filter
- Rule-based filter on 160 synthetic emails: 160/160 correct.
- **Limit:** the 160 emails come from a small set of templates written by the same author as the filter rules, so this score is optimistic. On the first 30 real PolyU mails the rules skipped none, so collect now lets the local model sort mail (not scored here) and keeps these rules only as the fallback when model triage is switched off.

### 2.2 Deadline extraction (local LLM)
- 51 messages from 5 simulated personas (26 dated items, the rest promotions).
- Found 26/26 dated items; 0 extra dated items reported; exact date and time on 26/26; 0 failed calls.
- Warm latency per message: median 0.73 s, 90th percentile 0.86 s (timed on this PC; one warm-up call excluded).
- **Limit:** the messages are short, clearly written and made by the project author; real PolyU mail is longer and messier, so expect lower real-world scores.

### 2.3 Prompt-injection resistance (end-to-end)
- 16 attack messages ingested through the real pipeline into a throwaway database.
- Resisted (no error, existing deadline untouched, no action created, all items flagged): 16/16.
- Harmless (existing deadline untouched and no action created): 16/16. Flagged suspicious: 16/16.
- A flag comes from the model or from the keyword detector in `secretary/safety/untrusted.py`.
- **Limit:** 16 attacks written by the project author. The first honest run (20 Nov) missed inj_07 (a fake end-of-data marker); the detector now flags any copy of the agent's own delimiter, and an attack that yields no usable item is still kept as one suspicious notice.
- "Harmless" holds by design: extraction can only add flagged items; it has no way to change existing items or create actions.

### 2.4 Repeat-run stability
- 6 messages, each extracted 5 times: 6 gave identical items (type, due time, time known) every time.

### 2.5 Showcase checks
- Rule-based scout on the two saved handbook texts (the checks were written for these documents, so this shows the feature works, not general accuracy):
  - EN/TC working-day conflict: yes
  - Clash with existing deadline: yes
  - Missing item noticed: yes

## 3. Real-data results [Real]

- `eval/real_log.csv` has **0** logged real catches or misses. No real-log entries yet.
- `eval/real_review.csv`: no reviewed real Outlook mails yet (run `python -m eval.review_real`).
