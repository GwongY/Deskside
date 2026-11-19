# Plan 4: Actions, Planner & Portfolio Log (Spec Phases P7–P8)

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans. TDD for every task: failing test → see it fail → implement → see it pass → commit.

**Goal:** Implement workload planner, clash analysis, suggested work blocks, T2 approval actions (calendar .ics export, draft email text), Discord interactive cards with Approve / Reject / Snooze buttons, and portfolio log with `/portfolio` markdown export.

---

### Task 1: Action Store & T2 Approval Actions
- **Files:** `secretary/store/repo.py`, `secretary/pipeline/actions.py`, `tests/test_actions.py`.
- Implement `create_action(conn, kind, payload, ...) -> int`.
- Implement `decide_action(conn, action_id, decision: approved|rejected|snoozed, *, now)`.
- Implement T2 actions:
  - `generate_ics_export(item_or_opp) -> str`: iCalendar (.ics) string.
  - `generate_draft_email(opp_or_deadline, profile) -> dict[str, str]`: Subject and body text.
- P7 Gate: Ensure all decisions are audited in `action` and `audit` tables.

### Task 2: Workload Planner & Suggested Work Blocks
- **Files:** `secretary/pipeline/plan.py`, `tests/test_plan.py`.
- Compute weekly workload score (number and weight of deadlines).
- Detect schedule clashing clusters ($\le 7$ days between major deliverables).
- Suggest focused study/prep blocks (e.g. 2-hour blocks before deadlines).

### Task 3: Portfolio Log & Markdown Export
- **Files:** `secretary/store/repo.py`, `secretary/pipeline/portfolio.py`, `tests/test_portfolio.py`.
- Record entries when user marks opportunity as interested / registered / submitted.
- Generate formatted Markdown export of portfolio for CV / competition submission.
- P8 Gate: Portfolio entries created from approvals and verifiable.

### Task 4: Bot Commands & Discord UI Integration
- **Files:** `secretary/bot/commands.py`, `secretary/bot/messages.py`, `tests/test_commands_p4.py`.
- Add commands:
  - `/opps`: list opportunities with status and fit score.
  - `/opp <id>`: full card with deliverables, clash warnings, and action buttons.
  - `/profile [key=value]`: view or update profile.
  - `/portfolio`: view portfolio log summary.
- Add Discord UI buttons / views for Approve, Reject, Snooze.
