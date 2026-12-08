# Level 1 Hub MVP 3: Dedicated-Phase Pacing and Read-Only Calendar Sync Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Before dedicated study begins on April 13, 2027, give the Hub a day-by-day plan from April 13 to exam day. The plan budgets minutes per day, schedules stamina days and shows conflicts openly. It also reads the OMS-2 calendar's ICS feed every 6 hours, so school events shape capacity without manual entry.

**Architecture:** The pacing engine is a pure module (`boards/pacing.py`) that turns plain inputs into a plan, so its rules are unit-tested without a database. The plan is **computed on every request**, like MVP 2's analytics. Only the owner's manual day overrides are stored. Calendar parsing is a second pure module (`boards/ics.py`). The sync rules live in `BoardsService.sync_calendar`. A new `oms-hub boards calendar-sync` CLI command reads the feed URL from the keychain, fetches the feed and writes the database directly, like `anki-pull`. Nothing new listens on the network. Schema v46 adds the override table and two event columns. A v45 database upgrades in place.

**Tech Stack:** Python 3.13 on the mini (3.12 in Linux CI), FastAPI, SQLAlchemy 2 on SQLite, Jinja2, vanilla JS (`node --test`), pytest, ruff, mypy strict. New dependencies: `icalendar>=6.1,<8` and `recurring-ical-events>=3.4,<4` (approved by Connor on Dec 9: "ICS feed URL").

**Spec:** `docs/specs/level1/mvp_3_technical_spec_dedicated_pacing_apple_calendar_sync.md` (due 2027-04-05). Builds on `docs/superpowers/plans/2026-12-08-level1-mvp2-analytics-assessments.md` (schema v45, branch `claude/level1-mvp2`).

## Global Constraints

- **Time:** timestamps are stored as ISO-8601 UTC (`YYYY-MM-DDTHH:MM:SSZ`). Plan days, "today" and calendar dates are `America/New_York` dates.
- **Dedicated only:** the plan covers dates from `max(today, dedicated_start_date)` to `target_exam_date`. It never changes DOSYS 790 weeks, compliance, or any logged block.
- **No silent compression:** the engine never shrinks review minutes to fit. An over-budget day is flagged, and the total deficit is shown with the exact message in A2.
- **Manual overrides win:** a stored day override is used as-is. Calendar sync never changes an event with `manual_override = 1`.
- **Read-only calendar:** the Hub only reads the feed. It never writes to any calendar. Event descriptions, locations and attendees are never read or stored, only the title (≤ 120 characters), the date and the derived flag. Titles are untrusted text: Jinja-escaped, never `|safe`, never sent to an LLM.
- **Feed URL is a secret:** it is stored in the keychain (`KeyringSecretStore`, key `oms2-calendar-ics-url`). It is never printed, logged, put in an error message or stored in the database. Tests use a fake secret store, never the real keychain. The `openai-api-key` keychain entry is never read, changed or deleted.
- **Staleness:** the calendar is stale when `last_calendar_sync_at` is more than 48 hours old. If it is stale or has never synced, planning still works fully.
- **No predictions:** the plan shows counts and minutes only, never scores or pass chances.
- **Gates:** `.venv/bin/mypy src`, `.venv/bin/ruff check src tests scripts`, `.venv/bin/pytest -q -p no:randomly`, `node --test tests/js`. Never run `ruff format`; the working tree has unrelated uncommitted formatting changes. Stage files by explicit path.

## Deliberate deviations from the MVP 3 spec

| Spec | This plan | Why |
| --- | --- | --- |
| `dedicated_day_plan` stores every day, with `est_*` and `has_conflict` | `boards_dedicated_day_plan` stores **only manual overrides**. Every other day, and all estimates and conflicts, are computed on each request. | No stale stored plan. "Recalculate" can never miss a trigger, and past days are never rewritten because they are never stored. |
| `remaining_q_target` (1600) | `dedicated_q_target` (default 1600) is the total for the dedicated phase. Remaining = that total minus questions logged on dedicated days before today. | A fixed "remaining" number would re-spread the same 1600 questions every day. |
| `sync_apple_calendar.py` POSTs to `/api/boards/calendar/sync` with an API token | `oms-hub boards calendar-sync` fetches the ICS feed and writes the database directly. A launchd job runs it every 6 hours. No sync endpoint, no token. | Same pattern as `anki-pull`. The middleware has no path exemption, so a token route would need a new hole in the auth layer. Connor chose the ICS feed (Dec 9). |
| icalBuddy / EventKit | `icalendar` + `recurring-ical-events` parse the feed. Recurring events are expanded. | Connor's choice. No macOS Calendar permission is needed. |
| `duration_min` extracted | Not stored | Nothing uses it. |
| "Marks events not seen ... as removed/canceled" | New nullable `removed_at` column. Removed events are hidden everywhere and come back if the feed lists them again. | `boards_school_event_snapshot` has no status column. |
| "toggle to review/dismiss suggested capacity flags" | Synced events arrive as **Suggested** (`manual_override = 0`). Each has Keep or Dismiss. Keep sets `manual_override = 1`. Dismiss sets a new `dismissed_at` and hides the event, and the sync never brings it back. Editing a synced event also sets `manual_override = 1`. | One small control per event, instead of a global toggle that hides information. |
| Target date "slider" with live impact | Number and date inputs with a **Recalculate** button that re-renders the grid | A slider needs inline script or a JS-built grid. Server rendering keeps the strict CSP. |
| Fixed anchors "Apr 26" and "May 24" | Every `comsae` assessment with an `exam_date` is a fixed exam day | The seeded Baseline (Apr 26) and Benchmark #1 (May 24) rows give those dates, and later edits follow automatically. |
| Calendar events and pacing | During the plan, a day with an active `exam` event becomes an exam day (0 questions). A day with a `heavy` event becomes a `light` plan day with 240 minutes. | The spec doesn't say how events shape days. This is the smallest rule that matters. |
| Stamina review time | A stamina day's review minutes are split over the next two study days and shown there as "stamina review". | A 160-question day at 3 min/question needs 12 hours, so same-day review would make every stamina day a conflict. The split is explicit and limited to two days. |
| `dedicated_start_date` 2027-04-13 vs DOSYS week 15 (Apr 12–18) | Both stay. The Today page shows the dedicated card from Apr 13. Week 15's compliance is unchanged. | "Never alters DOSYS 790 rules." |

## Pacing rules (A2 implements exactly these)

Constants: `BLOCK_QS = 40`, `TEST_MIN_PER_Q = 1.5`, `DEFAULT_MINUTES = 480`, `HEAVY_EVENT_MINUTES = 240`, `WEEKLY_STAMINA_QS = 160`, `ENDURANCE_QS = 240`, `STAMINA_WEEKDAY = 5` (Saturday).

1. **Horizon H:** every date from `max(today, dedicated_start)` to `target_exam_date`, inclusive. If `today > target_exam_date`, the plan is empty and there is no conflict.
2. **Base day, in priority order:**
   1. An override for the date: use its values, with `manual_override = True`.
   2. `target` → `exam`, available 0.
   3. `target − 1` → `rest`, available 0.
   4. The date is in `fixed_exam_dates`, or its event flag is `exam` → `exam`, available 0.
   5. Its event flag is `heavy` → `light`, available 240.
   6. Otherwise → `normal`, available 480.
3. **Endurance day:** look at non-override `normal` days in `[target − 14, target − 10] ∩ H`. Take the latest Saturday; if there is none, take the latest such day. It gets 240 questions and `is_stamina_day`. If there are no candidates, there is no endurance day.
4. **Weekly stamina:** every non-override `normal` Saturday in H gets 160 questions and `is_stamina_day`, except the endurance day itself, Saturdays after the endurance day, and Saturdays less than 7 days before it.
5. **Stamina review carry:** a stamina day's review (`Qs × review_min_per_q`) moves to the next two days in H whose flag is `normal` or `light` (override days count). The first day gets the rounded-up half and the second the rounded-down half. With one such day, it gets all of it. With none, the stamina day keeps its own review. The stamina day's own `est_review_minutes` is 0 when its review moved.
6. **Regular allocation:**
   - `R = max(0, q_target_remaining − Σ override planned_questions in H − Σ stamina questions)`.
   - Eligible days are non-override, non-stamina days flagged `normal` or `light`.
   - `free = max(0, available − carried_review)` per eligible day.
   - `B = ceil(R / 40)` blocks. Each eligible day gets `floor(B × free / Σfree)` blocks. Leftover blocks go one at a time by largest fractional remainder; ties go to the earlier date.
   - `planned_questions = blocks × 40`.
   - If `Σfree = 0` and `B > 0`, nothing is placed. The unplaced `B × 40 × (1.5 + review_min_per_q)` minutes go into the deficit.
7. **Per day:**
   - `est_q_minutes = round(Qs × 1.5)`.
   - `est_review_minutes = round(Qs × review_min_per_q)` (0 for a stamina day whose review moved) `+ carried_review_minutes`.
   - `has_conflict = est_q_minutes + est_review_minutes > available_minutes`.
8. **Deficit:** `Σ max(0, est_q + est_review − available)` over H, plus the unplaced minutes. If the deficit is above 0, the conflict message is exactly `Short by {H} hours before {Month} {day}: reduce target Qs, adjust review speed, or push target date`, where `H = ceil(deficit / 60)` (and "1 hour" for one). Example: `Short by 51 hours before June 5: reduce target Qs, adjust review speed, or push target date`.

## Review Focus

1. **Changing the target date touches nothing else.** Moving `target_exam_date` from June 5 to June 18 changes plan days only. Logged blocks, DOSYS weeks, weekly compliance and stored overrides are byte-for-byte unchanged. → A3 test.
2. **Conflict, not compression.** An override of 120 available minutes with 80 questions shows that day as a conflict, with "Short by 4 hours …". Its review minutes are never reduced. → A2, A3 tests.
3. **Sync is idempotent and respects the owner.**
   - Running the sync twice with the same feed adds nothing the second time.
   - A kept (`manual_override = 1`) event is never changed, even if the feed changes its title or date.
   - A dismissed event never comes back.

   → B2 test.
4. **Hostile or broken feed.**
   - A feed that is not ICS, is bigger than 5 MB, times out, or has an event title of 5,000 characters or containing `<script>` must not crash the CLI or the page.
   - Titles are cut to 120 characters and escaped.
   - The URL never appears in output.

   → B1, B3 tests.
5. **Stale or never-synced calendar.** With `last_calendar_sync_at` empty or older than 48 hours, the plan page shows the right banner ("Not set up yet" or "Stale calendar"), and recalculating and overriding still work. → B2 test.

---

## Part A — Dedicated pacing

### Task A1: Schema v46

**Files:** Modify `src/oms_hub/boards/models.py`, `src/oms_hub/boards/seed.py`, `src/oms_hub/migrations.py`. Test `tests/boards/test_schema.py`.

**Interfaces — Produces:**
- `PLAN_FLAGS = ("light", "normal", "heavy", "exam", "rest")` in `models.py`.
- `DedicatedDayOverrideModel`, table `boards_dedicated_day_plan`. Columns:
  - `plan_date` String(10) PK
  - `capacity_flag` String(8), CHECK `ck_boards_plan_capacity` over `PLAN_FLAGS`
  - `available_minutes` int, CHECK 0–1440
  - `planned_questions` int, CHECK 0–400
  - `is_stamina_day` bool, default false
  - `updated_at` String(20)

  It is appended to `BOARDS_MODELS`.
- `SchoolEventModel` gains nullable `removed_at` and `dismissed_at` (String(20)).
- `DEFAULT_CONFIG` gains `dedicated_start_date` "2027-04-13", `review_min_per_q` "3.0", `dedicated_q_target` "1600" and `last_calendar_sync_at` "".
- `LATEST_SCHEMA_VERSION = 46` and `_upgrade_v45_to_v46(database)`. It follows the shape of `_upgrade_v44_to_v45`: create the missing tables, add the missing columns with `_column_ddl`, seed, then record the version. Accepted versions are 43, 44, 45 and 46. A 43 or 44 database chains through every step.

- [ ] **Step 1: Failing tests** in `tests/boards/test_schema.py`. Update every `45` expectation to `46`, and add `boards_dedicated_day_plan` to the table sets.
  - `test_fresh_database_is_v46_with_plan_table`: version `(46,)`; the table and both event columns exist; the config has the four new keys with the values above.
  - `test_v45_database_upgrades_in_place_to_v46`:
    - Build a v45 database the way the v44 test builds a v44 one: three blocks, misses, one queue item, one manual event, and `daily_card_cap` set to 7.
    - Migrate it. All rows are kept, `daily_card_cap` is still 7, the event has `removed_at` and `dismissed_at` set to NULL, and the four keys are seeded.
    - Migrating again changes nothing.
  - `test_plan_override_constraints_reject_bad_values`: flag `busy`, `available_minutes` 1441 and `planned_questions` -1 each raise `IntegrityError`.
- [ ] **Step 2:** Run `.venv/bin/pytest -q -p no:randomly tests/boards/test_schema.py`. Expected: FAIL.
- [ ] **Step 3:** Implement the model, columns, config keys and upgrade step.
- [ ] **Step 4:** Run the schema tests, then the full suite (some exact-dict settings tests may need the new keys only if they read config directly). Expected: PASS.
- [ ] **Step 5: Commit** `feat(boards): schema v46 for dedicated plan overrides and synced events`.

### Task A2: Pacing engine

**Files:** Create `src/oms_hub/boards/pacing.py`, `tests/boards/test_pacing.py`.

**Interfaces:**
- Consumes: `PLAN_FLAGS`, `CAPACITY_FLAGS` from `models.py`.
- Produces:
  - Frozen dataclasses `DayOverride(capacity_flag: str, available_minutes: int, planned_questions: int, is_stamina_day: bool)` and `PacingInputs(today: date, dedicated_start: date, target_exam_date: date, q_target_remaining: int, review_min_per_q: float, fixed_exam_dates: frozenset[date], event_flags: Mapping[date, str], overrides: Mapping[date, DayOverride])`.
  - Frozen pydantic models:
    - `PlanDay(plan_date: date, capacity_flag: str, available_minutes: int, planned_questions: int, est_q_minutes: int, est_review_minutes: int, carried_review_minutes: int, is_stamina_day: bool, has_conflict: bool, manual_override: bool)`
    - `ConflictSummary(deficit_minutes: int, message: str)`
    - `DedicatedPlan(days: list[PlanDay], conflict: ConflictSummary | None, q_target_remaining: int, planned_total: int)`
  - `plan(inputs: PacingInputs) -> DedicatedPlan`, implementing "Pacing rules" above exactly.

- [ ] **Step 1: Failing tests.** Unless a test says otherwise, it uses `today = 2027-06-01`, `dedicated_start = 2027-04-13`, `target = 2027-06-05`, `review_min_per_q = 3.0`, no fixed dates, no events and no overrides.
  - `test_short_horizon_spreads_blocks_evenly`: `q = 240`.
    - Days are, in order: Jun 1 normal 80, Jun 2 normal 80, Jun 3 normal 80, Jun 4 rest 0, Jun 5 exam 0.
    - Jun 1 has `est_q_minutes` 120 and `est_review_minutes` 240.
    - `conflict is None` and `planned_total == 240`.
  - `test_largest_remainder_goes_to_earlier_days`: `q = 200` gives Jun 1–3 = 80, 80, 40.
  - `test_over_budget_flags_days_and_reports_deficit`: `q = 1000` gives Jun 1–3 = 360, 320, 320, all with `has_conflict`.
    - `deficit_minutes == 3060`.
    - The message is exactly `Short by 51 hours before June 5: reduce target Qs, adjust review speed, or push target date`.
  - `test_override_with_small_budget_is_a_conflict_not_compressed`: `q = 240` and override `Jun 2 = DayOverride("normal", 120, 80, False)`.
    - Jun 1 and Jun 3 have 80 each.
    - Jun 2 has 80, `est_review_minutes` 240, `has_conflict` and `manual_override`.
    - The message starts `Short by 4 hours`.
  - `test_override_beats_rest_day`: an override on Jun 4 (`normal`, 480, 40, False) shows Jun 4 as normal, 40, manual.
  - `test_events_make_exam_and_light_days`: `event_flags = {Jun 2: "exam", Jun 3: "heavy"}` and `q = 240`.
    - Jun 2 is exam with 0.
    - Jun 3 is light with available 240 and 80 questions.
    - Jun 1 has 160.
    - `deficit_minutes == 360` (240 on Jun 1 plus 120 on Jun 3).
  - `test_fixed_comsae_days_and_stamina_schedule`: `today = 2027-04-24`, `fixed_exam_dates = {2027-04-26, 2027-05-24}` and `q = 1600`.
    - Apr 26 and May 24 are exam with 0.
    - Stamina days are exactly Apr 24, May 1, May 8 and May 15 (160 each) and May 22 (240, endurance).
    - Apr 25 and Apr 27 have `carried_review_minutes` 240.
    - May 23 and May 25 have 360.
    - Apr 24's `est_review_minutes` is 0.
  - `test_review_speed_changes_review_minutes`: `review_min_per_q = 2.0` and `q = 240` give Jun 1 `est_review_minutes` 160.
  - `test_after_target_plan_is_empty`: `today = 2027-06-06` gives `days == []` and `conflict is None`.
  - `test_no_room_reports_unplaced_minutes`: `today = 2027-06-04` and `q = 40`. The only days are rest and exam, so no question is placed. `deficit_minutes == 180` and the message starts `Short by 3 hours`.
- [ ] **Step 2:** Run `.venv/bin/pytest -q -p no:randomly tests/boards/test_pacing.py`. Expected: FAIL (module missing).
- [ ] **Step 3:** Implement `plan`.
- [ ] **Step 4:** Run it. Expected: PASS. Ruff and mypy clean.
- [ ] **Step 5: Commit** `feat(boards): deterministic dedicated-phase pacing engine`.

### Task A3: Plan service and API

**Files:** Modify `src/oms_hub/boards/service.py`, `schemas.py`, `routes.py`. Create `tests/boards/test_plan_api.py`.

**Interfaces:**
- Consumes: A1 models and config keys; A2 `plan`, `PacingInputs`, `DayOverride`, `DedicatedPlan`.
- Produces:
  - `BoardsService.dedicated_plan() -> DedicatedPlan`. It builds `PacingInputs` from:
    - the config;
    - `q_target_remaining = dedicated_q_target − Σ attempted` of live blocks (`deleted_at` NULL) whose Eastern `completed_at` date is in `[dedicated_start, today)`, never below 0;
    - `fixed_exam_dates` = `AssessmentModel.exam_date` where `exam_type == "comsae"` and the date is set;
    - `event_flags`: for each date, the highest `CAPACITY_FLAGS` flag among active events (`removed_at` and `dismissed_at` both NULL);
    - every override row.

    Put the active-event filter in one helper, `_active_events(session)`. B2 reuses it.
  - `BoardsService.update_pacing(patch: PacingPatch) -> DedicatedPlan`. It writes any of `target_exam_date`, `dedicated_q_target` and `review_min_per_q` to config, then returns `dedicated_plan()`.
  - `BoardsService.set_day_override(day: date, body: DayOverrideIn) -> DedicatedPlan` and `clear_day_override(day: date) -> DedicatedPlan`. The day must be in `[dedicated_start, target_exam_date]`, otherwise `BoardsInvalid("Pick a day between the dedicated start and the exam date.")`. Clearing a day that has no override returns `BoardsNotFound`.
  - Schemas, all `_Strict`:
    - `PacingPatch(target_exam_date: date | None, dedicated_q_target: int | None (0–10000), review_min_per_q: float | None (0.5–10))`. Its validator rejects an all-None body.
    - `DayOverrideIn(capacity_flag: Literal[PLAN_FLAGS], available_minutes: int 0–1440, planned_questions: int 0–400, is_stamina_day: bool = False)`.
  - Routes:
    - `GET /api/boards/plan` returns `DedicatedPlan`.
    - `POST /api/boards/plan/recalculate` takes `PacingPatch` and returns `DedicatedPlan`.
    - `PATCH /api/boards/plan/day/{day}` takes `DayOverrideIn`.
    - `DELETE /api/boards/plan/day/{day}`.

    Mutations go through `_mutation`, and errors through `_errors`.

- [ ] **Step 1: Failing tests** (use the `boards` fixture and `clock.set`):
  - `test_plan_before_dedicated_starts_covers_apr13_to_target`: today is 2027-01-07. The first day is 2027-04-13 and the last is 2027-06-05 (exam). Apr 26 and May 24 are exam days.
  - `test_moving_target_date_changes_only_plan_days`:
    - Log two blocks.
    - Snapshot every `boards_question_block`, `boards_requirement_week` and `boards_dedicated_day_plan` row.
    - POST recalculate with `target_exam_date = 2027-06-18`. The last plan day is 2027-06-18.
    - The snapshots are unchanged.
  - `test_day_override_conflict_surfaces`:
    - PATCH 2027-05-04 with `{"capacity_flag": "normal", "available_minutes": 120, "planned_questions": 80}`.
    - The response day has `has_conflict` and `manual_override`.
    - `conflict.message` contains "Short by".
    - DELETE removes the override (204, then the day is no longer `manual_override`).
  - `test_remaining_counts_only_dedicated_days_before_today`:
    - Clock is 2027-04-16 12:00 Eastern.
    - Live blocks: Apr 14 (40), Apr 15 (40) and today (40). Also an undone block on Apr 15 (40) and a block on Apr 12 (40).
    - `q_target_remaining == 1520`.
  - `test_plan_validation`:
    - An empty recalculate body returns 422.
    - `review_min_per_q` 0 returns 422.
    - An override day of 2027-04-12 returns 422.
    - DELETE on a day with no override returns 404.
    - Without the CSRF header, a mutation returns 403.
- [ ] **Step 2:** Run `.venv/bin/pytest -q -p no:randomly tests/boards/test_plan_api.py`. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run the file, then the full suite, ruff and mypy. Expected: PASS.
- [ ] **Step 5: Commit** `feat(boards): dedicated plan API with day overrides`.

### Task A4: Plan page and Today dedicated card

**Files:** Modify `templates/boards_plan.html`, `templates/boards_today.html`, `src/oms_hub/boards/routes.py` (`plan_page` and `today_page` context), `static/boards.js`, `static/boards.css`, `templates/base.html` (bump `shell_asset_version`). Tests in `tests/boards/test_pages.py` and `tests/js/boards.test.js`.

**Interfaces:**
- Consumes: A3 `dedicated_plan()` and the routes.
- Produces:
  - `boards.js` exports `pacingPayload(form) -> object`. It omits empty fields and converts numbers.
  - `boards.js` exports `overridePayload(form) -> object`. It sends the four fields, with `is_stamina_day` boolean.

The page is server-rendered with no inline script or style. The plan page gains a **Dedicated plan** section above the DOSYS weeks:
1. A pacing form with target exam date, dedicated question target, review minutes per question, and **Recalculate**. Under the form is the note "Sitting depends on clearing Benchmark COMSAE #1."
2. A conflict banner with the exact message when there is one.
3. A week-by-week grid from the first plan day, with weeks running Monday to Sunday. Each day cell shows:
   - the date;
   - the flag;
   - the questions;
   - the hours, as `(est_q + est_review) / 60` with one decimal;
   - a **Stamina** badge;
   - a red **Conflict** marker;
   - **Manual** when it is an override.

   Each cell is a `<details>` whose summary is the cell and whose body is the override form (flag, available minutes, questions, stamina). Save PATCHes the day and Reset DELETEs it, then the page reloads.

The Today page replaces the DOSYS card with a **Dedicated · today** card when today is between `dedicated_start_date` and the target date. The card shows planned questions, estimated test and review hours, the stamina badge and the conflict note. Before Apr 13 the DOSYS card is unchanged.

- [ ] **Step 1: Failing tests:**
  - `test_plan_page_shows_dedicated_grid_and_form` (today 2027-01-07):
    - The section heading is "Dedicated plan".
    - The form has the three inputs.
    - The grid has a cell for 2027-04-13 and one for 2027-06-05, labelled exam.
    - The page has no inline `<script>`.
  - `test_plan_page_shows_conflict_banner`: after the A3 override conflict, the page contains "Short by".
  - `test_today_switches_to_dedicated_card_on_apr13`:
    - On 2027-04-12 the page shows "DOSYS 790 · Week 15".
    - On 2027-04-13 it shows "Dedicated · today" with the planned questions for that day.
  - JS tests: `pacingPayload` drops an empty target date and converts `"1600"` to 1600 and `"2.5"` to 2.5. `overridePayload` returns the four typed fields.
- [ ] **Step 2:** Run the tests. Expected: FAIL.
- [ ] **Step 3:** Implement. Bump `shell_asset_version`.
- [ ] **Step 4:** Run the page tests, `node --test tests/js`, then the full gates. Expected: PASS.
- [ ] **Step 5: Commit** `feat(boards): dedicated plan grid, overrides and Today card`. (The controller checks the page at 1280×900 and 375×812 after review.)

## Part B — Read-only calendar sync

### Task B1: ICS parsing

**Files:** Modify `pyproject.toml` (add `icalendar>=6.1,<8` and `recurring-ical-events>=3.4,<4` to `dependencies`). Create `src/oms_hub/boards/ics.py` and `tests/boards/test_ics.py`. Install into the dev venv with `uv pip install -e .` (the local venv only; nothing on the mini).

**Interfaces — Produces:**
- Frozen dataclass `CalendarEvent(external_id: str, title: str, event_date: date, capacity_flag: str)`.
- `classify(title: str) -> str`: whole-word, case-insensitive. `exam`, `quiz`, `osce` give `exam`; otherwise `lab` or `mandatory` give `heavy`; otherwise `normal`.
- `parse_feed(data: bytes, start: date, days: int = 21) -> list[CalendarEvent]`:
  - Expands recurrences with `recurring_ical_events.of(cal).between(start, start + days)`.
  - Uses the Eastern date of a timed event's start.
  - An all-day event covering several dates gives one event per date in the window.
  - The title is the `SUMMARY` with whitespace collapsed and cut to 120 characters. A missing summary becomes "(untitled)".
  - `external_id = "ics:" + sha256(f"{UID}|{RECURRENCE-ID or ''}|{event_date}")` hex, first 40 characters.
  - Results are sorted by date, then title.
  - Raises `FeedInvalid(ValueError)` when the bytes are not a VCALENDAR.
- `MAX_FEED_BYTES = 5_000_000`.

- [ ] **Step 1: Failing tests** use inline ICS fixtures:
  - `test_timed_event_uses_eastern_date`: `DTSTART:20270413T030000Z` gives 2027-04-12.
  - `test_weekly_recurrence_expands_inside_window_only`: a weekly RRULE from 2027-04-01 with `start = 2027-04-13` gives exactly 3 events (Apr 15, 22, 29) with distinct external ids.
  - `test_multiday_all_day_event_gives_one_per_date`: 2027-04-20 to 2027-04-23 (DTEND exclusive) gives Apr 20, 21 and 22.
  - `test_classify_keywords`:
    - "Cardio Exam 2" gives exam.
    - "OSCE practice" gives exam.
    - "Anatomy lab" gives heavy.
    - "Mandatory town hall" gives heavy.
    - "Examination review" gives normal (whole words only).
    - "Lunch" gives normal.
  - `test_hostile_title_is_cut_not_trusted`: a 5,000-character `SUMMARY` with `<script>` stays 120 characters, with the text unchanged.
  - `test_description_is_never_read`: an event whose DESCRIPTION is "SECRET" produces no field containing "SECRET".
  - `test_garbage_raises_feed_invalid`: `b"<html>"` raises `FeedInvalid`.
- [ ] **Step 2:** Run `.venv/bin/pytest -q -p no:randomly tests/boards/test_ics.py`. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run the tests, ruff and mypy. If an untyped import trips mypy, add `ignore_missing_imports` for those two packages in `pyproject.toml`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(boards): parse the OMS-2 ICS feed into dated events`.

### Task B2: Sync rules, suggestions and staleness

**Files:** Modify `src/oms_hub/boards/service.py`, `schemas.py`, `routes.py`, `templates/boards_plan.html`, `static/boards.js`, `static/boards.css`, `templates/base.html` (bump). Create `tests/boards/test_calendar_sync.py`.

**Interfaces:**
- Consumes: B1 `CalendarEvent`; A3 `_active_events`.
- Produces:
  - `SyncResult(added: int, updated: int, removed: int, kept: int)`, a frozen dataclass.
  - `BoardsService.sync_calendar(events: Sequence[CalendarEvent], window_start: date, days: int = 21) -> SyncResult`. In one transaction, for each event:
    - New `external_id`: insert with `source="ics"` and `manual_override=False`.
    - Existing row with `manual_override` or `dismissed_at` set: touch only `last_seen_at`. This counts as `kept`.
    - Otherwise: update the title, date and flag, clear `removed_at`, and set `last_seen_at`. Count it as `updated` only if a field changed.

    Then `source="ics"` rows that are not `manual_override`, not dismissed, not already removed, dated within the window, and not in this batch get `removed_at = now` (counted as `removed`). Finally it sets `last_calendar_sync_at = now`.
  - `BoardsService.calendar_status() -> CalendarStatus`, with fields `last_calendar_sync_at: datetime | None`, `is_stale: bool` (more than 48 h, or never) and `never_synced: bool`.
  - `BoardsService.keep_event(external_id)` sets `manual_override = True`. `dismiss_event(external_id)` sets `dismissed_at`. Both return `EventOut`.
  - `update_event` on an `ics` row also sets `manual_override = True`.
  - `events()`, `today()` (capacity and `next_exam`) and `_active_events` exclude removed and dismissed rows.
  - `EventOut` gains `suggested: bool`, true when `source == "ics"` and `manual_override` is false.
  - Routes:
    - `GET /api/boards/calendar/status`.
    - `POST /api/boards/events/{external_id}/keep` and `/dismiss` (through `_mutation`).

The plan page gains a **Calendar** card:
- "Last synced: N hours ago", or "Not set up yet" when it has never synced.
- A yellow "Stale calendar — the Mac mini hasn't synced in over 48 hours. Planning still works." banner when it is stale but was set up before.
- The events list marks suggested events "Suggested" with **Keep** and **Dismiss** buttons.

- [ ] **Step 1: Failing tests:**
  - `test_sync_twice_adds_nothing_the_second_time`: the first run gives `added = 3`; the second gives `added = 0`, `updated = 0`, `removed = 0`.
  - `test_kept_event_is_never_changed`: keep an event, then sync a changed title and date for the same id. The row is unchanged and `kept = 1`.
  - `test_dismissed_event_never_returns_and_does_not_count`: dismiss an `exam` event on today's date. The sync still lists it, but `today_capacity` and `events()` ignore it.
  - `test_event_missing_from_feed_is_removed_then_restored`: sync [A, B], then [A]. B gets `removed_at` and drops out of the list. Sync [A, B] again and B's `removed_at` is cleared.
  - `test_manual_events_untouched_by_sync`: a manually added event survives any sync.
  - `test_exam_event_becomes_plan_exam_day`: a synced `exam` event on 2027-05-05 makes that plan day `exam` with 0 questions.
  - `test_calendar_status_and_banner`:
    - Never synced: `never_synced` is true and the page shows "Not set up yet".
    - After a sync with the clock 49 hours later: `is_stale` is true and the page shows "Stale calendar". Recalculating still returns 200.
  - `test_suggested_title_is_escaped_on_plan_page`: a synced title `<b>x</b>` renders escaped.
- [ ] **Step 2:** Run `.venv/bin/pytest -q -p no:randomly tests/boards/test_calendar_sync.py`. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run it plus `tests/boards/test_queue_today_api.py`, then the full gates. Expected: PASS.
- [ ] **Step 5: Commit** `feat(boards): calendar sync rules with keep, dismiss and staleness`.

### Task B3: CLI commands and launchd job

**Files:** Modify `src/oms_hub/cli.py`. Create `deploy/macos/com.omsstudy.boards-calendar.plist` and `tests/boards/test_calendar_cli.py`.

**Interfaces:**
- Consumes: B1 `parse_feed`, `FeedInvalid`, `MAX_FEED_BYTES`; B2 `sync_calendar`; `KeyringSecretStore`.
- Produces:
  - `oms-hub boards calendar-url` prompts with `getpass` ("OMS-2 calendar feed URL: "). It accepts only `https://` or `webcal://` (stored as `https://`) and stores it under `oms2-calendar-ics-url`. It prints "Calendar feed URL stored in the system keychain". `--clear` deletes it.
  - `oms-hub boards calendar-sync`:
    - Reads the URL. If missing, it prints `calendar=not-configured` and exits 0.
    - Fetches with `httpx` (timeout 20 s, follow redirects, at most 5 MB streamed). A larger body raises a size error.
    - Parses with `start = Eastern today` and calls `sync_calendar`.
    - On success it prints `calendar=ok events=N added=A updated=U removed=R kept=K`.
    - On any fetch, size or parse error it prints `calendar=error reason=<fetch|too-large|invalid>` and exits 0. Nothing is written and `last_calendar_sync_at` is unchanged.
    - The URL never appears in output.
  - The secret store and HTTP client are injectable for tests, through module-level factories the tests monkeypatch.
  - Plist: `StartInterval` 21600 and `ProgramArguments` `@HUB_ROOT@/.venv/bin/oms-hub boards calendar-sync`. Logs go to `@HOME@/Library/Logs/OMSStudyHub/boards-calendar.{out,err}.log`. It uses the same keys as `com.omsstudy.boards-pull.plist`.

- [ ] **Step 1: Failing tests** use a fake secret store and `httpx.MockTransport`:
  - `test_sync_not_configured`.
  - `test_sync_ok_prints_counts_and_records_time`.
  - `test_fetch_error_writes_nothing_and_hides_url`: the transport raises `ConnectError` with the URL in the message. The output is `calendar=error reason=fetch` and does not contain the URL.
  - `test_too_large_feed_is_refused`.
  - `test_invalid_feed`.
  - `test_calendar_url_rejects_http_and_stores_webcal_as_https`.
  - `test_plist_lints`: run `plutil -lint` when `plutil` exists, otherwise parse it with `plistlib`. Check the interval and program arguments.
- [ ] **Step 2:** Run `.venv/bin/pytest -q -p no:randomly tests/boards/test_calendar_cli.py`. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run it, then the full gates. Expected: PASS.
- [ ] **Step 5: Commit** `feat(boards): calendar-sync command and 6-hour launchd job`.

### Task B4: Docs

- [ ] Add an MVP 3 section to `docs/operations/level1-hub-rollout.md` covering:
  - the v46 upgrade;
  - the plan page and the Today card from Apr 13;
  - how to store the feed URL (`oms-hub boards calendar-url`);
  - the calendar job (`install-launch-agent.sh … com.omsstudy.boards-calendar`), as steps for **after** the owner approves the deploy;
  - what Suggested / Keep / Dismiss mean;
  - the staleness banner.

  Update the expected schema version to 46 wherever the doc describes what the mini runs.
- [ ] Add "as built" notes to this plan.
- [ ] Record in `docs/future-implementation-ideas.md` that the calendar sync uses the ICS feed. Note that the token-based push endpoint was not built.
- [ ] **Commit** `docs: record Level 1 MVP 3 as built`.

## Open questions for the owner (defaults in use until answered)

1. Stamina days are planned on Saturdays. **Default:** Saturday. Tell me if another weekday suits your schedule better.
2. The endurance day is 240 questions. The spec allows 240–320. **Default:** 240, because 320 questions take 8 hours of test time alone.
3. On a day with a heavy school event during dedicated, 240 study minutes are planned. **Default:** 240.
4. Unreviewed Suggested events already count toward Today's capacity and the plan. **Default:** yes. Dismiss one to stop it counting.
5. The ICS feed URL: you will paste it into `oms-hub boards calendar-url` on the mini after the deploy is approved. Nothing here needs it before then.

## As built (Dec 9, 2026)

Parts A and B are built on branch `claude/level1-mvp3`, on top of `claude/level1-mvp2`. The sections above are the plan; this section records where the build differs. The branch is not pushed. Nothing has been deployed to the mini, and the NUC is untouched.

**What shipped**

- Schema v46, with in-place upgrades from v43, v44 and v45. New table `boards_dedicated_day_plan` (manual day overrides only). New nullable columns `removed_at` and `dismissed_at` on `boards_school_event_snapshot`. New config keys `dedicated_start_date` (2027-04-13), `review_min_per_q` (3.0), `dedicated_q_target` (1600) and `last_calendar_sync_at`. The new table is also in the JSON and CSV exports.
- The pacing engine is computed on every request, never stored. Rounding is round half up.
- The Plan page has a "Dedicated plan" section: pacing form with Recalculate, conflict banner, Monday to Sunday week grid, and a per-day override with Save and Reset. Today shows "Dedicated · today" from Apr 13 through the target date.
- Calendar: `oms-hub boards calendar-url` (hidden prompt; `https://` or `webcal://`, stored as `https://`; `--clear`) and `oms-hub boards calendar-sync`. The sync prints `calendar=ok events=N added=A updated=U removed=R kept=K`, `calendar=not-configured`, or `calendar=error reason=<fetch|too-large|invalid|keychain|database>`. It exits 0 in every case except a rejected `calendar-url` value.
- The feed is capped at 5 MB (streamed) with a 20-second timeout. The window is today (Eastern) plus 21 days. Recurring events are expanded.
- Suggested, Keep and Dismiss on synced events. Staleness: "Not set up yet", "Last synced: N hours ago", and a yellow banner after 48 hours.
- launchd job `deploy/macos/com.omsstudy.boards-calendar.plist`, every 6 hours, logs in `~/Library/Logs/OMSStudyHub/boards-calendar.{out,err}.log`.
- New dependencies: `icalendar` 7.3.3 and `recurring-ical-events` 3.10.0. The mini needs `uv pip install -e .` during deploy.
- Rollout steps are in `docs/operations/level1-hub-rollout.md`, under MVP 3.

**Deviations from the plan above**

| Plan | As built | Why |
| --- | --- | --- |
| Rule 6: subtract all stamina questions | Only engine-assigned stamina days count in that sum. Override days count once, in the override sum. (R1) | Avoids counting an override's questions twice. |
| Stamina review carry applies to every stamina day | Applies to engine-assigned stamina days only. An override marked as a stamina day keeps its own review. (R2) | Overrides are used as-is. |
| Calendar window not pinned | Half-open: `[start, start + 21 days)` in both the parser and the removal sweep. (R3) | Matches `recurring_ical_events.between`. A boundary event no longer flips to removed. |
| Target date unchecked | A target date earlier than the dedicated start is refused with 422. (R5) | The engine's output for that input is meaningless. |
| External id from UID, date and title rules as planned | An event with no UID gets an id that includes its title. Events with a UID keep the planned formula. (R6) | Two UID-less events on one date collided. |
| Parse the whole feed | `between()` on a widened window. Recurrences of SECONDLY or MINUTELY frequency are skipped before expansion. More than 2,000 events produced in the window raises an invalid-feed error. (R7, R7a) | An hourly-or-faster recurrence could hang the sync (a SECONDLY rule took 30 s and 1.78 million objects). The widened window keeps evening events on the last day. |
| Delete removes a synced event | Delete on a synced event sets `dismissed_at`. A hand-added event is still deleted. | A hard delete let the next sync re-add the event as Suggested and lose the owner's edits. |
| Pacing settings read inline | New `pacing_settings()` helper and `PacingSettings` type, outside the planned file list. | Both pages need the same settings. |
| Rule 1: base days, stamina days and carry computed over `[max(today, start), target]` | Base days, the endurance day, weekly stamina days and stamina review carry are computed over the full span `[dedicated_start, target]`. Regular blocks go only to eligible days from today on, with `R = q_target_remaining − Σ override Qs in [today, target] − Σ engine stamina Qs in [today, target]`, and only days from today on are shown. A passed stamina day's carry still lands on its next two study days. (R8, final review C1) | Viewed the day after a stamina day, the plan forgot it: 8 h of carried review vanished and was refilled with questions, and a second endurance or stamina day appeared after the real one passed. |
| Rule 6: leftover blocks by largest remainder, ties to the earlier date | Largest remainder first. Within a group of days tied on remainder that cannot all get one, `k` leftovers among `n` tied days (in date order) go to indices `floor((i + 0.5) × n / k)` for `i` in `0..k−1`, in exact integer arithmetic. (R9, final review I5) | With the defaults every leftover landed in April and May 7 onward got 0 regular questions. A side effect: with `q = 1000` and `today = Jun 1`, Jun 1–3 are now 320, 360, 320 instead of 360, 320, 320; the deficit (3,060 minutes) and message are unchanged. |
| Plan page lists every event | On the plan page events list only: calendar events dated before Eastern today are hidden, and calendar events flagged `normal` sit in a collapsed "Other calendar events (N)" section below the main list, still with Keep and Dismiss and the Suggested badge. Manual events and exam or heavy calendar events stay in the main list. Storage, the events API and the sync rules are unchanged. (R10, final review I6) | Every synced lecture was a Suggested row and past ones never left. |
| Today shows the Dedicated card instead of the DOSYS strip | When a dedicated day and a DOSYS week both cover today, Today shows both, so week 15 (Apr 12–18) and its video toggle stay reachable from Apr 13. With no DOSYS week, only the Dedicated card shows. (R11, final review I1) | The only video toggle for week 15 was hidden. |
| R5 checked in `update_pacing` | One helper, used by both `update_pacing` and `update_settings`, so the settings route also refuses a target date before the dedicated start with the same 422 message. (final review I4) | The settings form bypassed R5. |
| Feed fetch follows any redirect; httpx default logging | Every request, including each redirect hop, must be `https`, or the sync stops with `reason=fetch` before the request is sent. The sync turns the `httpx` and `httpcore` loggers down to WARNING before fetching. (final review I2) | An https-to-http redirect sent the secret path in clear text, and httpx logs request URLs at INFO. |
| Small fixes | Cancelled VEVENT occurrences (`STATUS:CANCELLED`, any case) are skipped. The override Stamina checkbox says "Badge only. This day's review stays on this day." CSV export prefixes text cells starting with `=`, `+`, `-` or `@` with `'` (JSON unchanged). A keychain read error prints `calendar=error reason=keychain` and a database error during sync prints `calendar=error reason=database`, both exit 0 with no exception text. (R12: M1, M2, M4, M5) | Final review minor findings. |

**Notes**

- A day next to a stamina day gets that day's review carried over. With 40-question block granularity and less free time, it often gets 0 regular questions. This follows the pacing rules; it is not a fault.
- Unreviewed Suggested events already count toward capacity and the plan. Dismiss one to stop it.
- There is no un-dismiss in the UI. Events that vanish from the feed get `removed_at` and return if the feed lists them again.
- Calendar sync never changes an event that has been kept, dismissed or edited.
- Event descriptions, locations and attendees are never read. Titles (up to 120 characters) are escaped on every page and never sent to an LLM.
- The feed URL is held in the keychain under `oms2-calendar-ics-url`. It is never printed, logged or stored in the database. The `openai-api-key` entry is not touched.
- The token-based push endpoint from the spec was not built. The Hub pulls the feed itself.
- Known small gaps, deferred: the 20-second timeout is per read, not total; the installer's usage line does not list `boards-calendar`; on narrow screens the week grid hides padding cells; one hourly recurrence yields about 504 rows per window.

