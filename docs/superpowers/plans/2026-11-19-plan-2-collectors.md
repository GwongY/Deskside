# Plan 2: Browser Collectors, Email & Promo Filter (Spec Phases P3–P4)

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans. TDD for every task: failing test → see it fail → implement → see it pass → commit.

**Goal:** Collect real and simulated data from Blackboard Ultra, Canvas LMS, and Forwarded Outlook (via Gmail), classify promos with $\ge 90\%$ accuracy, and feed everything through the evidence-checked pipeline into SQLite and Discord.

---

### Task 1: CDP Helper & Session Expiry Detection
- **Files:** `secretary/collectors/cdp.py`, `secretary/config.py`, `tests/test_cdp.py`.
- Add `chrome_cdp_url: str = "http://127.0.0.1:9333"` to `Settings`.
- Implement `CDPClient` context manager: connects over CDP with Playwright.
- Implement `is_session_expired(page) -> bool` checking login redirects (`login.polyu.edu.hk`, `adfs.polyu.edu.hk`, etc.).
- Unit tests with mock Playwright pages.

### Task 2: Canvas Web Collector
- **Files:** `secretary/collectors/canvas.py`, `tests/test_canvas_collector.py`, `tests/fixtures/canvas/`.
- Parse courses, announcements, and assignment items from Canvas HTML / DOM.
- Return `list[FetchedPage]`.
- Offline tests with synthetic fixtures matching recon structure.

### Task 3: Blackboard Ultra Collector
- **Files:** `secretary/collectors/blackboard.py`, `tests/test_blackboard_collector.py`, `tests/fixtures/blackboard/`.
- Parse stream updates, course announcements, and grades from Blackboard Ultra DOM.
- Return `list[FetchedPage]`.
- Offline tests with synthetic fixtures matching recon structure.

### Task 4: Email Collector (Forwarded Outlook via Gmail)
- **Files:** `secretary/collectors/gmail.py`, `tests/test_gmail_collector.py`.
- Run `gmail readonly search` / `read` to fetch recent messages.
- Convert to `FetchedPage(kind="outlook", ...)`.
- Offline tests with mocked CLI outputs.

### Task 5: Promo & Noise Filter (P3 Gate)
- **Files:** `secretary/pipeline/filter.py`, `tests/test_filter.py`, `tests/fixtures/emails/`.
- Rule-based fast heuristic (unsubscribes, marketing headers, promo keywords) + fallback.
- Achieve $\ge 90\%$ accuracy on 150+ synthetic test emails.

### Task 6: Ingest Pipeline Integration & Session-Expired Alert
- **Files:** `secretary/pipeline/collect.py`, `tests/test_collect_live_wiring.py`.
- Wire collectors into `collect_all`.
- If session is expired, emit audit event and trigger Discord alert "Session expired: please log in again".
