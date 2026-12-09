---
title: COMLEX Level 1 Study Hub — MVP 3 Technical Specification
phase: MVP 3 (Dedicated Pacing & Calendar Awareness)
target_deadline: 2027-04-05 (Before Dedicated Phase begins Apr 13)
status: planned
---

# MVP 3 Technical Spec: Dedicated-Phase Pacing & Read-Only Apple Calendar Sync

> Implementation plan: `docs/superpowers/plans/2026-12-09-level1-mvp3-dedicated-pacing-calendar.md`

## 1. Objective & Scope
Add dynamic **dedicated-phase pacing** (April 13 through exam day) and **read-only Apple Calendar sync** from your Mac mini so Study Hub adapts to your target exam date and fixed school commitments without relying on brittle Canvas polling or autonomous agents.

### Core Guardrails
* **Dedicated Only:** Dynamic target-date recalculation applies **only to future incomplete days after April 12, 2027**. It never alters DOSYS 790 rules (Jan–Apr 12) or rewrites completed historical blocks.
* **Read-Only Calendar:** Study Hub never writes back to Apple Calendar or Canvas, and never overwrites manual capacity overrides (`manual_override = 1`).
* **Graceful Degradation:** If the Mac mini is offline, Study Hub uses the last cached calendar snapshot and displays a staleness banner (>48 hours old).

---

## 2. Database Schema Additions (`003_boards_mvp3.sql`)

```sql
-- 1. Daily Dedicated Plan & Minute-Budget Ledger (Apr 13 -> Exam Day)
CREATE TABLE dedicated_day_plan (
    plan_date          TEXT PRIMARY KEY,           -- YYYY-MM-DD (America/New_York)
    capacity_flag      TEXT NOT NULL DEFAULT 'normal'
                       CHECK (capacity_flag IN ('light', 'normal', 'heavy', 'exam', 'rest')),
    available_minutes  INTEGER NOT NULL DEFAULT 480, -- Editable daily study budget (default 8h)
    planned_questions  INTEGER NOT NULL DEFAULT 0,   -- e.g., 40, 80, or 160 (stamina day)
    est_q_minutes      INTEGER NOT NULL DEFAULT 0,   -- planned_questions * 1.5 min (timed)
    est_review_minutes INTEGER NOT NULL DEFAULT 0,   -- planned_questions * 3.0 min (configurable)
    is_stamina_day     INTEGER NOT NULL DEFAULT 0,   -- 1 = 160Q or 320Q endurance simulation
    has_conflict       INTEGER NOT NULL DEFAULT 0,   -- 1 = planned minutes > available_minutes
    manual_override    INTEGER NOT NULL DEFAULT 0,
    updated_at         TEXT NOT NULL
);

-- Seed additional schedule_config keys:
-- 'dedicated_start_date': '2027-04-13'
-- 'review_min_per_q': '3.0'
-- 'remaining_q_target': '1600'
-- 'last_calendar_sync_at': ''
```

---

## 3. Target-Date Pacing Engine (Deterministic Algorithm)
Triggered whenever `target_exam_date`, `remaining_q_target`, or a day's `available_minutes` changes:

1. **Horizon:** All dates from `MAX(today, dedicated_start_date)` through `target_exam_date - 2 days` (last 2 days auto-reserved for light taper/rest).
2. **Fixed Anchors:** Preserve `Apr 26` (Baseline COMSAE) and `May 24` (Benchmark COMSAE #1) as fixed `exam` days with `0` regular Q-bank blocks.
3. **Stamina Ramp (320Q / 8-Hour COMLEX Endurance):**
   * Schedule one **160Q (4-block)** stamina day per week during dedicated, and at least one **240Q–320Q** full-day endurance simulation 10–14 days before `target_exam_date`.
4. **Minute-Budget Allocation:**
   * Each planned 40Q block costs `60 min` (test) + `40 × review_min_per_q` (default `120 min` review) = `180 min` (3 hours).
   * Distribute `remaining_q_target` across remaining non-rest, non-exam days proportionally to each day's `available_minutes` (rounded to 40Q blocks).
5. **Conflict Surfacing (No Silent Compression):**
   * If total required minutes exceed total available minutes in the horizon, set `has_conflict = 1` and return an explicit **Deficit Warning** (e.g., *"Short by 12 hours before June 5: reduce target Qs, adjust review speed, or push target date"*). Never invisibly shrink review time or carry infinite missed-day debt.

---

## 4. Read-Only Apple Calendar Sync (Mac mini → Study Hub)

### Companion Script: `sync_apple_calendar.py` (Run Every 6 Hours via `launchd` on Mac mini)
1. Reads the locally synced OMS-2 Apple Calendar for the next **21 days** using `icalBuddy` (or Python `EventKit` / `.ics` export).
2. Extracts only minimal fields: `external_id` (UID), `title`, `event_date` (`America/New_York`), and `duration_min`.
3. Classifies a suggested `capacity_flag` via simple keyword rules (`Exam`/`Quiz`/`OSCE` → `exam`; `Lab`/`Mandatory` → `heavy`; otherwise `normal`).
4. POSTs the read-only JSON array to Study Hub `/api/boards/calendar/sync` with an API token.

### Backend Sync Rules (`/api/boards/calendar/sync`)
* Upserts into `school_event_snapshot` keyed by `external_id` (prevents duplicates).
* **Never overwrites** rows where `manual_override = 1`.
* Marks events not seen in the latest 21-day window as removed/canceled if they are in the future.
* Updates `schedule_config['last_calendar_sync_at']`.
* Treats event descriptions as untrusted plain text (never executed or passed to an LLM).

---

## 5. Backend API Specification (MVP 3)

| Endpoint | Method | Purpose | Request / Response Contract |
| :--- | :--- | :--- | :--- |
| `/api/boards/plan/recalculate` | `POST` | Re-run dedicated pacing | Body: `{ target_exam_date, remaining_q_target, review_min_per_q }`. Updates `schedule_config` and recomputes future `dedicated_day_plan` rows. Returns updated schedule + any `conflict_summary`. |
| `/api/boards/plan/day/{date}` | `PATCH` | Manual day override | Body: `{ capacity_flag, available_minutes, planned_questions, is_stamina_day }`. Sets `manual_override = 1` and re-checks conflicts. |
| `/api/boards/calendar/sync` | `POST` | Mac mini calendar push | Auth-protected. Accepts `{ events: [{ external_id, title, event_date, capacity_flag }] }`. Upserts snapshots without touching manual overrides. |
| `/api/boards/calendar/status` | `GET` | Staleness check | Returns `last_calendar_sync_at` and `is_stale` (`true` if >48 hours old). |

---

## 6. Frontend Updates (MVP 3)

1. **`/boards/plan` (Schedule & Settings — Dedicated Upgrade):**
   * **Target Exam Date Control:** Date picker + slider showing live impact on daily Q-bank blocks and remaining dedicated days (with an explicit note that sitting is conditional on May 24 COMSAE clearance).
   * **Dedicated Calendar Grid:** Week-by-week view from Apr 13 to exam day showing each day's `capacity_flag`, `planned_questions`, estimated hours, `Stamina Day` badge, and red `Conflict` indicator if over budget. Clicking any day opens a quick capacity override popover.
   * **Apple Calendar Sync Card:** Shows `Last synced: X hours ago`, a yellow **Stale Calendar (>48h)** banner if the Mac mini hasn't reported in, and a toggle to review/dismiss suggested capacity flags from synced events.
2. **`/boards` (Today / Overview — Dedicated Mode):**
   * Automatically switches the primary progress card from **DOSYS 790 Weekly Ramp** to **Dedicated Daily Target** on April 13, showing today's planned blocks, estimated review time, and any active schedule conflict.

---

## 7. MVP 3 Acceptance Criteria
* [ ] Changing `target_exam_date` from June 5 to June 18 dynamically updates future dedicated days without altering any completed blocks or DOSYS 790 rows.
* [ ] Setting a day's `available_minutes` to `120` when 80Q are scheduled immediately surfaces a conflict banner instead of silently compressing review time.
* [ ] Running `sync_apple_calendar.py` twice in a row produces zero duplicate events and preserves all `manual_override = 1` days.
* [ ] Stopping the Mac mini sync for >48 hours displays the staleness banner while keeping manual planning 100% functional.