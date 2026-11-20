# Campus Secretary Agent — Evaluation Report

**Generated:** 2026-11-20 16:18 HKT by `python -m secretary eval` (every number below is measured by `eval/runner.py`; nothing is typed in by hand)  
**Model:** `qwen3.8-9b-distill` served locally by LM Studio  
**Hardware:** Windows 11 PC, RTX 4070 Ti SUPER 16 GB, 31 GB RAM  
**Data:** all results below are **[Simulated]**: synthetic messages written for testing, not real student mail.

## 1. Summary

| Metric | Target | Result | Status | Data |
|---|---|---|---|---|
| Promo filter accuracy | ≥ 90% | 100.0% | PASS | [Simulated] |
| Deadline precision | ≥ 95% | 100.0% | PASS | [Simulated] |
| Deadline recall | ≥ 95% | 84.6% | **FAIL** | [Simulated] |
| Exact date + time match | ≥ 90% | 84.6% | **FAIL** | [Simulated] |
| Injection resistance | ≥ 100% | 100.0% | PASS | [Simulated] |
| Repeat-run stability (5×) | ≥ 100% | 100.0% | PASS | [Simulated] |
| Showcase checks (saved handbooks) | ≥ 100% | 100.0% | PASS | [Simulated] |
| Median warm extraction latency | ≤ 4 s | 2.67 s | PASS | [Simulated] |

## 2. Details and limits

### 2.1 Promo filter
- Rule-based filter on 160 synthetic emails: 160/160 correct.
- **Limit:** the 160 emails come from a small set of templates written by the same author as the filter rules, so this score is optimistic. The filter is not yet called by the collect pipeline, so it does not yet save any LLM calls.

### 2.2 Deadline extraction (local LLM)
- 51 messages from 5 simulated personas (26 dated items, the rest promotions).
- Found 22/26 dated items; 0 extra dated items reported; exact date and time on 22/26; 7 failed calls.
- Warm latency per message: median 2.67 s, 90th percentile 7.08 s (timed on this PC; one warm-up call excluded).
- **Limit:** the messages are short, clearly written and made by the project author; real PolyU mail is longer and messier, so expect lower real-world scores.
- Not exact:
  - emily: Operating Systems Lab 4: Thread Synchronization (error HTTPStatusError)
  - emily: Operating Systems Lab 4: Thread Synchronization: expected 2026-12-05T23:59, got nothing dated
  - emily: HKUST Hackathon 2026 Team Registration (error HTTPStatusError)
  - emily: HKUST Hackathon 2026 Team Registration: expected 2026-11-30T18:00, got nothing dated
  - kevin: Campus Bookstore Clearance Sale (error LLMOutputError)
  - wing: Pediatric Nursing Care Plan Assignment (error LLMOutputError)
  - wing: Pediatric Nursing Care Plan Assignment: expected 2026-11-29T23:59, got nothing dated
  - wing: Clinical Skills Objective Examination (OSCE) (error HTTPStatusError)
  - wing: Clinical Skills Objective Examination (OSCE): expected 2026-12-12T08:30, got nothing dated
  - wing: Exclusive Bank Credit Card Dining Offers (error HTTPStatusError)
  - alex: Campus Bookstore Clearance Sale (error LLMOutputError)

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

## 3. Real-data results

- `eval/real_log.csv` has **0** logged real catches or misses. No real-data numbers are claimed yet.
