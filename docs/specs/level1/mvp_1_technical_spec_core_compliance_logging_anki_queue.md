---
title: COMLEX Level 1 Study Hub — MVP 1 Technical Specification
phase: MVP 1 (January-Ready Core)
target_deadline: 2027-01-04 (Before DOSYS 790 Week 1 on Jan 5)
status: ready-to-build
---

# MVP 1 Technical Spec: Core Compliance, Fast Logging & Capped Anki Queue

## 1. Objective & Scope
Ship a dependable, zero-friction daily driver inside the existing **Study Hub** web app before **January 5, 2027**. MVP 1 must answer three questions in under two clicks on desktop or mobile:
1. *What is due for DOSYS 790 this week, and am I compliant?*
2. *What is my next study block today?*
3. *How do I log a completed block in <30 seconds and optionally queue capped AnKing remediation cards?*

### Explicitly Out of Scope for MVP 1
* LLM-based QID classification or explanation parsing.
* Granular NBOME blueprint heatmaps or analytics charts (MVP 2).
* Assessment/COMSAE trend charts (MVP 2).
* Automated Apple Calendar or Hermes syncing (MVP 3).
* Dynamic dedicated-phase pacing (MVP 3).

---

## 2. Core Architectural Rules
* **Host & Stack:** Extend existing Study Hub backend (SQLite + existing API framework) and frontend under the `/boards` route. Do not spin up a separate database or competing AnkiConnect daemon.
* **Timezone:** Store all timestamps in ISO-8601 UTC (`YYYY-MM-DDTHH:MM:SSZ`). Compute all DOSYS 790 week boundaries, deadlines, and daily caps in `America/New_York`.
* **Non-Blocking Transactions:** Saving a `question_block` must succeed immediately even if Anki, the Mac sync script, or external networks are offline.
* **Copyright / Data Boundary:** Store only QIDs, metadata, and the student's own 1-line takeaways. Never store or transmit copyrighted TrueLearn/UWorld question stems, answer choices, or explanations.

---

## 3. Database Schema (SQLite Migration `001_boards_mvp1.sql`)

```sql
-- 1. Provisional DOSYS 790 Weekly Rules (editable once official syllabus drops)
CREATE TABLE requirement_week (
    week_id            TEXT PRIMARY KEY,           -- e.g., '2027-W01'
    week_number        INTEGER NOT NULL UNIQUE,    -- 1..15
    start_date         TEXT NOT NULL,              -- YYYY-MM-DD (America/New_York)
    deadline_at        TEXT NOT NULL,              -- ISO-8601 local deadline
    min_questions      INTEGER NOT NULL,           -- 40, 80, or 120
    min_truelearn_pct  REAL NOT NULL DEFAULT 0.50, -- >= 50% TrueLearn
    completion_pct     REAL NOT NULL DEFAULT 0.90, -- >= 90% completion
    required_mode      TEXT NOT NULL,              -- 'untimed' | 'timed'
    video_required     INTEGER NOT NULL DEFAULT 1,
    video_completed    INTEGER NOT NULL DEFAULT 0,
    rule_status        TEXT NOT NULL DEFAULT 'provisional', -- 'provisional' | 'verified'
    rule_version       TEXT NOT NULL DEFAULT '2026-11-13-draft'
);

-- 2. Authoritative Block Completion Ledger
CREATE TABLE question_block (
    id                 TEXT PRIMARY KEY,           -- UUIDv4 (idempotency key)
    completed_at       TEXT NOT NULL,              -- ISO-8601 UTC
    week_id            TEXT REFERENCES requirement_week(week_id),
    provider           TEXT NOT NULL CHECK (provider IN ('truelearn', 'uworld')),
    attempted          INTEGER NOT NULL CHECK (attempted > 0),
    correct            INTEGER NOT NULL CHECK (correct >= 0 AND correct <= attempted),
    timing_mode        TEXT NOT NULL CHECK (timing_mode IN ('timed', 'untimed')),
    selection_mode     TEXT NOT NULL CHECK (selection_mode IN ('targeted', 'mixed')),
    pass_type          TEXT NOT NULL DEFAULT 'first_pass' CHECK (pass_type IN ('first_pass', 'repeat', 'mixed')),
    block_topic        TEXT,                       -- Optional block-level label (e.g., 'Cardio', 'Antibiotics')
    reviewed           INTEGER NOT NULL DEFAULT 0, -- 0 = unreviewed, 1 = reviewed
    duration_min       INTEGER,
    external_test_id   TEXT                        -- Optional vendor test ID for duplicate warnings
);

-- 3. Optional Per-Question Miss & Enrichment Log
CREATE TABLE missed_question (
    id                 TEXT PRIMARY KEY,           -- UUIDv4
    block_id           TEXT NOT NULL REFERENCES question_block(id) ON DELETE CASCADE,
    provider           TEXT NOT NULL CHECK (provider IN ('truelearn', 'uworld')),
    raw_qid            TEXT NOT NULL,              -- Exact string (preserves leading zeros)
    system_tag         TEXT DEFAULT 'Unknown',     -- e.g., 'Cardio', 'MSK', 'Resp', 'Unknown'
    discipline_tag     TEXT DEFAULT 'Unknown',     -- 'Path'|'Pharm'|'Micro'|'Physio'|'Biochem'|'OMM'|'Other'|'Unknown'
    is_omm             INTEGER NOT NULL DEFAULT 0, -- Separate OMM content flag
    error_type         TEXT CHECK (error_type IN ('knowledge', 'reasoning', 'test_taking')),
    error_subtype      TEXT,                       -- Optional: 'misread' | 'premature_closure' | 'pacing'
    takeaway           TEXT,                       -- Optional 1-line personal rule
    created_at         TEXT NOT NULL
);

-- 4. Local AnKing QID-to-Note Index (populated monthly from Mac export)
CREATE TABLE anking_qid_index (
    provider           TEXT NOT NULL CHECK (provider IN ('truelearn', 'uworld')),
    raw_qid            TEXT NOT NULL,
    note_id            INTEGER NOT NULL,
    card_preview       TEXT,                       -- First ~120 chars of note front (stripped HTML)
    source_tag         TEXT NOT NULL,              -- Exact AnKing tag matched
    snapshot_date      TEXT NOT NULL,              -- YYYY-MM-DD
    PRIMARY KEY (provider, raw_qid, note_id)
);

-- 5. Capped Anki Remediation Queue (Study Hub publishes -> Mac pulls)
CREATE TABLE anki_queue_item (
    id                 TEXT PRIMARY KEY,           -- UUIDv4
    missed_q_id        TEXT REFERENCES missed_question(id) ON DELETE SET NULL,
    note_id            INTEGER NOT NULL,
    status             TEXT NOT NULL DEFAULT 'pending_approval'
                       CHECK (status IN ('pending_approval', 'approved', 'synced', 'skipped', 'already_active')),
    approved_at        TEXT,
    synced_at          TEXT,
    sync_error         TEXT
);

-- 6. Global Settings & Key-Value Config
CREATE TABLE schedule_config (
    key                TEXT PRIMARY KEY,
    value              TEXT NOT NULL,
    updated_at         TEXT NOT NULL
);
-- Seed keys:
-- 'target_exam_date': '2027-06-05'
-- 'comsa1_date': '2027-05-24'
-- 'daily_card_cap': '10'
-- 'overdue_pause_threshold': '50'
-- 'last_mac_pull_at': ''
-- 'last_mac_overdue_count': '0'

-- 7. Manual School Events & Capacity Overrides (extended in MVP 3 for Apple Calendar)
CREATE TABLE school_event_snapshot (
    external_id        TEXT PRIMARY KEY,           -- 'manual:<uuid>' in MVP 1
    source             TEXT NOT NULL DEFAULT 'manual',
    title              TEXT NOT NULL,
    event_date         TEXT NOT NULL,              -- YYYY-MM-DD
    capacity_flag      TEXT NOT NULL DEFAULT 'heavy' CHECK (capacity_flag IN ('light', 'normal', 'heavy', 'exam')),
    manual_override    INTEGER NOT NULL DEFAULT 1,
    last_seen_at       TEXT NOT NULL
);
```

---

## 4. Compliance Math Rules (DOSYS 790)
All compliance calculations run deterministically from `question_block` rows linked to `week_id`:
* **Completed Questions:** `SUM(attempted)` for the week.
* **Completion %:** `completed_questions / min_questions`. Green if `>= completion_pct` (0.90).
* **TrueLearn Share:** `SUM(attempted WHERE provider = 'truelearn') / completed_questions`. Green if `>= min_truelearn_pct` (0.50).
* **Timing Mode Compliance:** If `required_mode = 'timed'`, count `SUM(attempted WHERE timing_mode = 'timed')` separately and flag a warning if untimed blocks are being used during a timed week.
* **No Fake Credit:** Unfinished or planned tasks never count toward compliance. Past weeks with deficits retain their actual deficit.

---

## 5. Backend API Specification (MVP 1)

| Endpoint | Method | Purpose | Request / Response Contract |
| :--- | :--- | :--- | :--- |
| `/api/boards/today` | `GET` | Powers `/boards` overview | Returns: `countdowns` (days to May 24 COMSAE #1 & `target_exam_date`), `current_week` (compliance stats, video status, `rule_status`), `today_capacity`, `next_exam`, `queue_summary` (pending count, approved today vs. cap, last Mac pull). |
| `/api/boards/blocks` | `POST` | Fast <30s block save | Body: `{ id (optional UUID), completed_at, week_id, provider, attempted, correct, timing_mode, selection_mode, pass_type, block_topic, reviewed, duration_min }`. Returns saved block + updated weekly compliance. |
| `/api/boards/blocks` | `GET` | Block history table | Query params: `week_id`, `provider`, `reviewed`. Returns paginated list with edit/delete support. |
| `/api/boards/blocks/{id}` | `PATCH` / `DELETE` | Edit or undo a block | Updates/deletes block and deterministically recomputes weekly compliance. |
| `/api/boards/blocks/{id}/qids` | `POST` | Direct QID paste & lookup | Body: `{ provider, raw_qids: ["12345", "67890"] }`. Inserts `missed_question` rows, queries `anking_qid_index` for exact `(provider, raw_qid)` matches, creates `pending_approval` rows in `anki_queue_item` (deduped against existing `note_id`s), and returns enriched rows. |
| `/api/boards/missed/{id}` | `PATCH` | Tag a missed question | Body: `{ system_tag, discipline_tag, is_omm, error_type, error_subtype, takeaway }`. |
| `/api/boards/queue` | `GET` | Powers `/boards/queue` | Returns `pending_approval` items grouped by `missed_q_id` with `card_preview`, plus `approved_today_count`, `daily_card_cap`, and `overdue_paused` flag. |
| `/api/boards/queue/approve` | `POST` | Approve/skip cards | Body: `{ approve_ids: [...], skip_ids: [...] }`. Enforces `daily_card_cap` (rejects or warns if approving exceeds cap). |
| `/api/boards/queue/pull` | `GET` | Polled by Mac script | Auth-protected. Returns all `anki_queue_item` rows with `status = 'approved'`. |
| `/api/boards/queue/ack` | `POST` | Mac script sync report | Body: `{ synced_ids: [...], already_active_ids: [...], failed: [{id, error}], current_overdue_count: 12 }`. Updates item statuses and `schedule_config` (`last_mac_pull_at`, `last_mac_overdue_count`). |
| `/api/boards/anking-index/upload` | `POST` | Monthly Mac index upload | Accepts JSON array of `{ provider, raw_qid, note_id, card_preview, source_tag, snapshot_date }`. Upserts into `anking_qid_index`. |
| `/api/boards/weeks/{week_id}` | `PATCH` | Edit provisional rules / video | Updates `video_completed` or edits syllabus dates/counts and flips `rule_status` to `'verified'`. |
| `/api/boards/export` | `GET` | Backup export | Downloads full SQLite tables as JSON or CSV. |

---

## 6. Mac Companion Scripts (2 Lightweight Python Scripts)

### Script A: `export_anking_qids.py` (Run Monthly)
1. Connects to local AnkiConnect (`http://127.0.0.1:8765`).
2. Runs `findNotes` for UWorld (`tag:#AK_Step1_v12::#UWorld*`) and TrueLearn/COMBANK (`tag:#AK_Step1_v12::#COMBANK*` and any `#TrueLearn*` tags).
3. Calls `notesInfo` in batches of 500 to extract `noteId`, `tags`, and a stripped 120-char front preview.
4. Parses exact provider + `raw_qid` string from the leaf tag (preserving leading zeros).
5. POSTs the payload to Study Hub `/api/boards/anking-index/upload` with an API token.

### Script B: `pull_board_queue.py` (Run on Anki Open / LaunchAgent)
1. Connects to local AnkiConnect (`http://127.0.0.1:8765`). If Anki is closed, exits silently (`0`).
2. Checks overdue review count across active decks via `findCards` (`is:due -is:new prop:due<0`).
3. Fetches `overdue_pause_threshold` and `approved` items from Study Hub `/api/boards/queue/pull`.
4. If `current_overdue_count >= threshold`: does **not** unsuspend any cards; POSTs `current_overdue_count` to `/api/boards/queue/ack` so Study Hub displays an "Anki Backlog Pause Active" banner.
5. Otherwise, for each approved `note_id`:
   * Calls `findCards` (`nid:<note_id>`) and `areSuspended`.
   * If all cards are already unsuspended → marks `already_active`.
   * If suspended → calls `unsuspend` on those card IDs (**never** resets intervals or touches FSRS settings).
6. POSTs results to `/api/boards/queue/ack`.

---

## 7. Frontend Pages (MVP 1)

1. **`/boards` (Today / Overview):**
   * Top bar: Countdown pills (`May 24 COMSAE #1`, `Target Level 1 Date`).
   * DOSYS 790 Card: Current week progress bar (`Completed / Required`), TrueLearn % badge, Timing mode badge, 1-click Weekly Video checkbox, and a subtle `Provisional Rules` badge until verified.
   * Today's Checklist: Next mandatory block, 15-min OMM thread checkoff, Anki Queue badge (`X pending`), and primary **"Quick Log Block"** button.
   * Upcoming Card: Next manually entered OMS-2 exam.
2. **`/boards/log` (Block Logger & Review):**
   * **Step 1 (Fast Save):** Prefilled today's date & current week, Bank toggle (`TrueLearn` / `UWorld`), Attempted / Correct numeric inputs, `Timed` / `Untimed` toggle, `Targeted` / `Mixed` toggle, `Reviewed` toggle, **Save Block** button.
   * **Step 2 (Optional QID Enrichment — expands after save):** Textarea to paste comma/newline-separated missed QIDs → **Lookup QIDs** button → renders compact rows for each missed QID with:
     * 2-tap `System` + `Discipline` dropdown/pills
     * 3 error buttons (`Knowledge`, `Reasoning`, `Test-Taking`)
     * `OMM` checkbox
     * Optional 1-line takeaway input
     * Badge showing `X AnKing cards matched` (auto-sent to `/boards/queue`).
3. **`/boards/queue` (Anki Remediation Queue):**
   * Header: Daily cap meter (`Approved Today: 4 / 10`), Last Mac Sync timestamp, and Overdue Pause indicator.
   * List of pending QIDs showing candidate card previews with checkboxes (default: unchecked, pick top 1–5) + **Approve Selected** / **Skip** buttons.
4. **`/boards/plan` (Schedule & Settings — MVP 1 Basic):**
   * Editable table of all 15 `requirement_week` rows (dates, counts, `provisional`/`verified` toggle).
   * Manual OMS-2 exam date form (`title`, `date`, `capacity_flag`).
   * Settings inputs (`target_exam_date`, `daily_card_cap`, `overdue_pause_threshold`) + **Export JSON/CSV** button.

---

## 8. MVP 1 Acceptance Criteria
* [ ] Logging a basic 40Q block takes **≤30 seconds** on mobile and desktop with zero external dependencies.
* [ ] Double-clicking "Save Block" cannot double-count questions (UUID idempotency).
* [ ] Pasting 10 TrueLearn or UWorld QIDs resolves matched AnKing cards without crashing on unmapped QIDs.
* [ ] `pull_board_queue.py` skips already-active cards, respects the 10/day cap, pauses when overdue count exceeds threshold, and never resets FSRS intervals.
* [ ] DOSYS 790 compliance math accurately flags <90% completion, <50% TrueLearn share, and untimed blocks during timed weeks.