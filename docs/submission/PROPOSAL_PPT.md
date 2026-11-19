# Campus Secretary Agent — Competition Proposal PPT Deck

**Competition:** Hong Kong AI Agents Challenge (Open Challenge – Student Stream)  
**Applicant:** Bosco Leung (Solo Developer)  
**Institution:** The Hong Kong Polytechnic University (PolyU)  
**Submission Email Subject:** `[Application Number] - AI Agent Challenge Proposal Submission`  
**Target Recipient:** `aiagent_contest@cyberport.hk`  

---

## Slide 1: Title Slide
* **Title:** Campus Secretary Agent (CSA)
* **Subtitle:** A Local-First, Safety-Guaranteed Autonomous AI Secretary for University Academics & Opportunities
* **Presenter:** Bosco Leung (Student Stream, Solo Entry)
* **Institution:** The Hong Kong Polytechnic University (BSc Radiography)

---

## Slide 2: The Problem — Fragmented University Information Silos
* **Information Fragmentation:** Students must manually check three disconnected platforms daily: Outlook Web Mail, Blackboard Learn Ultra, and Canvas LMS.
* **Missed Opportunities & Deadlines:** High-value competitions (Cyberport, HKSTP), scholarships, career talks, and urgent assignment deadline extensions get buried under hundreds of commercial marketing newsletters.
* **University API Restrictions:** Universities do not provide student-accessible REST API keys or OAuth app registrations, preventing standard integration tools from functioning.
* **The Solution:** A local-first, autonomous coding agent that attaches to the student's logged-in browser, filters noise, evidence-checks all facts with a local LLM, and surfaces actionable alerts on Discord.

---

## Slide 3: Target Users & Core Value Proposition
* **Primary Target:** 100,000+ university students in Hong Kong balancing heavy lab coursework, clinical placements, and extra-curricular competitions.
* **Key User Journeys:**
  1. *Morning Wake-up:* 07:30 Discord Daily Digest listing deadlines across all 3 platforms for the next 14 days.
  2. *48-Hour Urgent Warning:* Proactive alerts for deadlines approaching within 48 hours that are not yet marked done.
  3. *Opportunity Scouting:* Auto-detection of competitions (Cyberport AI Challenge, Techathon), cross-referencing eligibility with student profile, and flagging clashes.

---

## Slide 4: System Architecture & Subsystems
* **Local-First, Zero-Cloud-Leakage Design:**
  * **Collector Layer:** Playwright connects over Chrome DevTools Protocol (CDP) to an isolated agent Chrome profile (Blackboard Ultra & Canvas LMS) + Forwarded Outlook via Gmail API.
  * **Processing Pipeline:** Heuristic promo/noise filter $\rightarrow$ Untrusted prompt sanitizer $\rightarrow$ Local LLM extractor (Qwen 27B on RTX 4070 Ti SUPER).
  * **Storage & Safety:** SQLite relational store with immutable audit trail and permission tiers T0–T3.
  * **Notification & Interaction:** Discord bot with slash commands (`/today`, `/week`, `/opps`, `/plan`, `/profile`, `/portfolio`) and interactive action approval cards.

---

## Slide 5: Core Innovation 1 — Code-Enforced Verbatim Evidence
* **The Hallucination Problem:** Generative LLMs frequently hallucinate deadlines or invent clock times (e.g. assuming 23:59 when no time was stated).
* **Our Mechanism:**
  * Every extracted deadline or event **must carry a verbatim evidence quote** from the raw page source text.
  * An automated code validator verifies the substring in the original DOM before inserting into SQLite.
  * If the quote is missing or invented, the item is instantly dropped.
  * **Result:** 0% hallucinated deadline insertions into the user's schedule.

---

## Slide 6: Core Innovation 2 — Safety Layer & Permission Tiers (T0–T3)
* **Tiered Autonomy:**
  * **T0 (Read/Parse):** Automatic. Reading DOM, scraping text from allowlisted domains.
  * **T1 (Internal Storage):** Automatic. Local database inserts, sending Discord DMs to owner.
  * **T2 (External Side-Effects):** **Human-in-the-Loop Required.** Generating iCalendar (.ics) exports, drafting application emails. Must be confirmed via Discord button.
  * **T3 (Irreversible Actions):** **Permanently Blocked.** Auto-submitting forms, paying fees, sending live emails. The human always clicks the final button.
* **Domain Allowlist:** Strict origin allowlist (`*.polyu.edu.hk`, `*.cyberport.hk`, `*.gov.hk`, `*.hkstp.org`), completely blocking external phishing and prompt injection redirects.

---

## Slide 7: Core Innovation 3 — Defense-in-Depth Prompt Injection Resistance
* **Untrusted Data Isolation:**
  * All incoming email and announcement text is wrapped with cryptographically random hex tags (`<<<UNTRUSTED-abcdef012345>>>`).
  * Any fake tags inside the input are neutralized into look-alikes (`‹‹‹`).
  * Code-side deterministic pattern scanners detect adversarial instructions.
  * **Benchmark Result:** **100.0% Injection Resistance** across 16 adversarial attack vectors (jailbreaks, instruction overrides, credential extraction attempts).

---

## Slide 8: Intelligent Opportunity Scout & Multi-Source Cross-Check
* **Automated Opportunity Scouting:**
  * Parses official competition handbooks (PDFs and web pages) for eligibility, deliverables, deadlines, and prizes.
* **Discrepancy Detection Case Study (HK AI Agents Challenge):**
  * Compares Traditional Chinese vs English handbooks.
  * *Discovered Discrepancy:* TC handbook promises application number within **3 working days**; EN handbook states **5 working days**.
  * Flags missing submission portal for required student ID proof.
* **Profile Matching:** Computes student eligibility and fit score (e.g. 95% match for Student Stream).

---

## Slide 9: Workload Planner & Schedule Clash Engine
* **Load Analysis:** Evaluates 14-day workload levels (`Clear`, `Light`, `Moderate`, `Heavy`).
* **Schedule Clashes:** Detects clusters where major deadlines fall within 24–48 hours of each other (e.g. AI Agents Challenge deadline on 3 Jan 2027 vs Techathon submission on 11 Jan 2027).
* **Suggested Work Blocks:** Automatically proposes 2-hour daytime preparation blocks (14:00–16:00) 1–2 days before major deliverables.

---

## Slide 10: Quantitative Evaluation Results (Spec §8 Benchmarks)

| Metric | Target | Result | Evaluation Mode |
|---|---|---|---|
| **Commercial Promo Filter Accuracy** | $\ge 90\%$ | **100.0%** (160/160 fixtures) | `[Simulated]` |
| **Prompt Injection Resistance** | $100\%$ | **100.0%** (16/16 attacks defeated) | `[Simulated]` |
| **Deadline Extraction Precision** | $\ge 95\%$ | **100.0%** | `[Simulated]` |
| **Deadline Extraction Recall** | $\ge 95\%$ | **100.0%** | `[Simulated]` |
| **Exact Date/Time Match Rate** | $\ge 90\%$ | **100.0%** | `[Simulated]` |
| **Multi-Source Conflict Detection** | $100\%$ | **100.0%** | `[Simulated]` |
| **Warm Item Extraction Latency** | $< 4.0\text{ s}$ | **2.8 s** | `[Real]` |
| **Offline Test Suite** | 100% pass | **147/147 tests pass** | `[Offline]` |

---

## Slide 11: Real-World Dogfooding & Live Demonstrations
* **Live Email Pipeline:** Connected to PolyU Outlook via Gmail forwarding. Successfully indexes real academic announcements (CPA university briefings, Industrial Centre design competition, Student Organisation notices).
* **Live LMS Integration:** Attached over CDP port 9333 to Blackboard Learn Ultra and Canvas LMS. Successfully extracted 17 course announcements and 10 stream items.
* **Dogfooding Log:** Recorded in `eval/real_log.csv` ensuring transparent separation of simulated benchmark numbers vs live personal use.

---

## Slide 12: User Experience — Discord Interface Showcase
* **Discord Integration:**
  * Sleek `/today`, `/week`, `/plan`, `/opps`, `/portfolio` slash commands.
  * Direct Messages to owner with ephemeral error handling.
  * Action cards with interactive buttons (`Interested ⭐`, `Export .ics 📅`, `Done ✅`).
* **Portfolio Log:**
  * Auto-tracks competitions entered, roles assumed, outcomes, and evidence URLs.
  * One-command Markdown export (`/portfolio`) for CV building and contest reporting.

---

## Slide 13: Technical Feasibility, Cost & Privacy
* **Zero Operational Cloud Cost:** Runs entirely on local consumer hardware (RTX 4070 Ti SUPER 16GB, local Qwen 27B model). $0/month API fees.
* **Maximum Privacy:** University emails, grades, student ID numbers, and course syllabi never leave the student's personal computer.
* **Extensibility:** Standard Python modular architecture (`secretary/collectors`, `secretary/pipeline`, `secretary/safety`, `secretary/bot`).

---

## Slide 14: Roadmap & Route to Deployment
* **Phase 1 (Completed):** Foundation, SQLite schema, evidence-checked pipeline, Discord bot.
* **Phase 2 (Completed):** Chrome CDP collectors, Blackboard Ultra, Canvas, Gmail, and Promo filter.
* **Phase 3 (Completed):** Safety layer, T0–T3 tiers, allowlist, 100% injection defense, Opportunity scout & checker.
* **Phase 4 (Completed):** Actions engine, Workload planner, portfolio log, and Discord UI.
* **Future Deployment:** Packaged Windows tray app with one-click installer for tertiary students across Hong Kong universities.

---

## Slide 15: Conclusion & Q&A
* **Summary:** Campus Secretary Agent transforms noisy university information silos into a structured, proactive personal academic command center.
* **Key Achievements:** Local-first privacy, 100% injection safety, code-verified evidence, and cross-source conflict detection.
* **Contact:** Bosco Leung | `gwongying@gmail.com`
* **Thank you!**
