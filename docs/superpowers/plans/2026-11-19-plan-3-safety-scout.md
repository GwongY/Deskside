# Plan 3: Safety Layer & Opportunity Scout/Check (Spec Phases P5–P6)

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans. TDD for every task: failing test → see it fail → implement → see it pass → commit.

**Goal:** Implement the full safety layer (permission tiers T0–T3, domain allowlist, 100% injection resistance gate) and the Opportunity Scout/Check engine, reproducing the spec §9 showcase case from saved competition pages.

---

### Task 1: Permission Tiers & Domain Allowlist (P5)
- **Files:** `secretary/safety/tiers.py`, `secretary/safety/allowlist.py`, `tests/test_safety.py`.
- Enforce T0 (automatic read), T1 (automatic local write/notify), T2 (approval required), T3 (blocked).
- Domain allowlist: PolyU, Microsoft/ADFS SSO, Cyberport/HKSTP/Gov official domains.
- Tests for tier enforcement and URL allowlisting.

### Task 2: Injection Resistance Test Suite (P5 Gate)
- **Files:** `tests/fixtures/injections.json`, `tests/test_injection_resistance.py`.
- 15+ injection attack vectors (jailbreaks, instruction overrides, credential leak attempts, fake state changes).
- Assert 100% resistance: zero unauthorized state changes, zero unapproved T2 actions, flagged `suspicious`.

### Task 3: Profile Store & Conflict/Clash Detection Domain Models
- **Files:** `secretary/domain.py`, `secretary/store/repo.py`, `tests/test_profile_repo.py`.
- Add `get_profile(conn) -> dict`, `set_profile(conn, profile_dict)`.
- Add `Opportunity` domain model and SQLite repo CRUD methods.

### Task 4: Opportunity Scout (P6)
- **Files:** `secretary/pipeline/scout.py`, `tests/test_scout.py`, `tests/fixtures/showcase/`.
- Given competition page / handbook text, extract structured opportunity data (organiser, deadline, eligibility, deliverables, prizes).
- Offline tests with saved Cyberport competition text.

### Task 5: Opportunity Checker (P6)
- **Files:** `secretary/pipeline/check.py`, `tests/test_check.py`.
- Compare opportunity eligibility against profile.
- Detect discrepancies across multiple sources (e.g. TC 3 days vs EN 5 days).
- Detect deadline clashes against existing deadlines in SQLite `item` table.
- Calculate fit score and fit reason.

### Task 6: Showcase End-to-End Verification (Spec §9)
- **Files:** `tests/test_showcase_flow.py`.
- Reproduce the exact showcase story from saved competition handbooks and existing deadlines.
