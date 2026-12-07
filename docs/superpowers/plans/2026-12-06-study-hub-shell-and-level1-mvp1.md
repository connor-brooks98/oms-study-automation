# Study Hub Redesign Shell + Level 1 Hub MVP 1 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Put the whole Study Hub behind the new sidebar design and ship the MVP 1 Level 1 backend and pages (DOSYS 790 compliance, <30 s block logging, QID enrichment, capped AnKing queue, Mac companion scripts) before Jan 4, 2027.

**Architecture:** One FastAPI app on the Windows NUC, extended in place. A new `oms_hub.boards` package owns the Level 1 tables (schema v43), pure compliance math, JSON API under `/api/boards`, server-rendered pages under `/boards`, and agent endpoints under `/agent/v1/boards` (existing agent hostname + bearer token). Two stdlib-only Python scripts on the Mac mini talk to loopback AnkiConnect and to those agent endpoints. The new shell (sidebar, tokens) replaces `base.html`; old page CSS keeps working underneath until Part C restyles each page.

**Tech Stack:** Python 3.12/3.13, FastAPI, SQLAlchemy 2 on SQLite (WAL), Jinja2, vanilla JS (`node --test`), pytest, ruff, mypy strict.

**Spec:** `docs/specs/level1/mvp_1_technical_spec_core_compliance_logging_anki_queue.md`. Design: `docs/design/study-hub-redesign-preview.html`. Owner decisions (Dec 6, 2026): hub stays on NUC, Mac runs scripts only; nav drops Anki curation, Study chat, Study progress, Question-bank imports; Quiz Builder becomes "Add Practice Questions" on Practice Questions; Unmatched uploads + Processes merge into one page reached from Lectures; order is Shell → MVP 1 → page restyle; DOSYS weeks seeded as a provisional ramp. Implements the board-prep tracker idea in `docs/future-implementation-ideas.md`.

## Global Constraints

- Timestamps stored as ISO-8601 UTC `YYYY-MM-DDTHH:MM:SSZ`; all week boundaries, deadlines, "today", and daily caps computed in `America/New_York`.
- Saving a `question_block` must succeed with Anki, the Mac, and the network offline (no outbound call in the save path).
- Store only QIDs, metadata, and the owner's own ≤220-char takeaways. Never store question stems, answer choices, or explanations.
- No fake credit: planned/unfinished work never counts; past deficits keep their real numbers.
- Mac scripts never reset intervals or touch FSRS: allowed AnkiConnect actions are exactly `version`, `findNotes`, `notesInfo`, `findCards`, `areSuspended`, `unsuspend`.
- Seeded config: `target_exam_date=2027-06-05`, `comsa1_date=2027-05-24`, `daily_card_cap=10`, `overdue_pause_threshold=50`, `last_mac_pull_at=''`, `last_mac_overdue_count=0`.
- Existing gates stay green: `.venv/bin/mypy`, `.venv/bin/ruff check src tests scripts`, `.venv/bin/pytest -q`, `node --test tests/js`.
- Hidden features keep their routes; deleting their code is a separate, owner-approved cleanup.

## Deliberate deviations from the MVP 1 spec

| Spec | This plan | Why |
| --- | --- | --- |
| Tables `requirement_week`, `question_block`, … | Same columns, `boards_` prefix (`boards_requirement_week`, …) | Shared SQLite DB already has many tables; avoid collisions. |
| Mac calls `/api/boards/queue/pull`, `/ack`, `/anking-index/upload` | `/agent/v1/boards/queue/pull`, `/agent/v1/boards/queue/ack`, `/agent/v1/boards/anking-index/upload` | Reuses the existing agent hostname, bearer token, size limit, and CSRF exemption instead of a second auth path. |
| `reviewed INTEGER 0/1` | `review_status TEXT` ∈ `not_reviewed`, `in_review`, `reviewed` | Preview has three states. |
| Hard delete of blocks | Soft delete (`deleted_at`) + `POST /api/boards/blocks/{id}/restore` | Preview's Undo → Restore must not lose QIDs and tags. |
| — | `counts_toward_dosys INTEGER NOT NULL DEFAULT 1` | Preview's "Counts toward DOSYS 790" checkbox. Enabled for both banks (spec counts UWorld toward totals); open question below. |
| `week_id` sent by client | Server derives `week_id` from `completed_at` (ET date within a week's `start_date..end_date`); a client value that disagrees → 422 | One source of truth for week membership. |
| — | `UNIQUE(block_id, raw_qid)` on missed questions | Re-pasting the same QIDs must not duplicate. |

## Provisional DOSYS 790 seed (rule_status `provisional`, rule_version `2026-11-13-draft`)

Week 1 = Tue 2027-01-05 → Sun 2027-01-10. Weeks 2–15 run Mon→Sun from 2027-01-11 (week *n* starts 2027-01-11 + 7·(*n*−2)). Deadline = that Sunday 23:59 ET, stored as offset ISO (e.g. `2027-01-10T23:59:00-05:00`; DST via `zoneinfo`). Weeks 1–5: 40 Q `untimed`; 6–10: 80 Q `timed`; 11–15: 120 Q `timed`. `min_truelearn_pct 0.50`, `completion_pct 0.90`, `video_required 1`. Week 15 (2027-04-12 → 04-18) overlaps the Apr 13 dedicated start — a placeholder until the syllabus is published; the plan page shows a "Provisional" badge on every row.

## Review Focus

1. A block saved 23:45 ET Sunday (04:45Z Monday) belongs to that Sunday's week and that day's cap; 00:15 ET Monday belongs to the next. → B2 and B5 tests.
2. A flaky phone retries Save with the same UUID, including after an edit → no double count; a retry whose payload differs from the stored row → 409, not a silent overwrite. → B3 tests.
3. Messy QID paste (`" 0123, 0123\n456 ,,QID 789"`, 500 IDs) → `["0123","456","789"]`, leading zeros kept, deduped, clear 422 when the total exceeds `attempted − correct`. → B4 + JS test in B8.
4. AnkiConnect drops mid-run, or the Hub is unreachable → script exits non-zero without acking unprocessed items; approved items stay `approved` and retry next run. → B7 tests.
5. Editing a past week's `min_questions` or undoing a block → compliance recomputes from rows on every request (no cached totals). → B3 test.

---

## Part A — New shell

### Task A1: Sidebar shell, tokens, and navigation contract

**Files:**
- Create: `src/oms_hub/web/static/shell.css` (preview `:root` tokens, sidebar, topbar, card/card-white/card-ai, btn-primary/btn-outline, status-tag, pill, responsive rules — from `docs/design/study-hub-redesign-preview.html` lines 8–1045, excluding `l1-*` rules, which go to `boards.css` in B8)
- Modify: `src/oms_hub/web/templates/base.html` (whole file), `src/oms_hub/web/static/study_hub_shell.js` (sidebar toggle + Level 1 subnav expand state)
- Create: `tests/v2/test_shell_redesign.py`
- Modify: `tests/v2/test_ui_design_standard.py` (replace shell-level tests at lines 21–99 and 418–505 with the new contract; keep page-level tests that still hold), plus any assertion of removed nav text in `test_quiz_builder_routes.py`, `test_lecture_generation_ui.py`, `test_anydoc_release.py`

**Interfaces:**
- Produces: Jinja blocks `page_title`, `page_subtitle`, `topbar_actions`, `content`, `scripts`; nav item `data-nav="level1"` with subnav `#l1Subnav`.

- [ ] **Step 1: Write failing tests** in `tests/v2/test_shell_redesign.py`, rendering through `create_app` on the local host (fixture pattern from `tests/v2/test_agent_access.py`):
  - `test_sidebar_lists_exactly_the_approved_destinations`: hrefs in `<nav aria-label="Primary navigation">` == `["/", "/lectures", "/practice", "/boards", "/settings"]`.
  - `test_level1_subnav_lists_mvp1_pages_and_marks_mvp2_pages_unavailable`: subnav hrefs `["/boards", "/boards/log", "/boards/queue", "/boards/plan"]`; "Strengths & Blueprint" and "Assessments & Clearance" are `<span aria-disabled="true">` containing "MVP 2".
  - `test_removed_destinations_are_not_linked_from_shell`: none of `href="/anki"`, `"/studio"`, `"/study/chat"`, `"/study/progress"`, `"/question-bank"`, `"/quarantine"`, `"/processes"`, `"/review"` in the shell markup.
  - `test_active_destination_has_aria_current`: `/lectures/<id>` → Lectures active; `/boards/log` → Level 1 head and "Block Logger & Review" active.
  - `test_shell_loads_shell_css_before_legacy_css_with_one_version`.
- [ ] **Step 2:** `.venv/bin/pytest tests/v2/test_shell_redesign.py -q` → FAIL.
- [ ] **Step 3:** Rewrite `base.html` to the preview's `.app` grid (232 px sidebar + main): brand, sidebar search (opens the existing command palette), nav as above, footer, topbar with `page_title`/`page_subtitle`. Command palette lists the five destinations + "Unmatched uploads & processes" (`/processes`) + "Upload materials" (`/uploads`). Below 900 px the sidebar becomes the existing `mobile-navigation` dialog. Keep the confirmation dialog and toast region unchanged. Link `shell.css` after `tokens.css`, before `study-hub.css`.
- [ ] **Step 4:** New tests green; run full suite and update the listed legacy tests to the new contract. All green, plus `node --test tests/js`.
- [ ] **Step 5:** Browser check (temp data dir, `oms-hub serve`): `/`, `/lectures`, `/settings` at 1280 px and 375 px; sidebar renders; no horizontal overflow.
- [ ] **Step 6: Commit** `feat(shell): adopt redesign sidebar and navigation`.

### Task A2: Dashboard, Practice Questions page, Lectures entry point

**Files:**
- Modify: `src/oms_hub/web/templates/home.html`, `src/oms_hub/web/routes.py` (add `GET /practice`), `src/oms_hub/web/templates/dashboard.html` (library header actions)
- Create: `src/oms_hub/web/templates/practice.html`
- Test: `tests/v2/test_shell_redesign.py`

- [ ] **Step 1: Failing tests:**
  - `test_dashboard_has_redesign_cards`: `/` contains "Upload lecture materials", "Recent lectures", "Level 1 Hub", "Practice questions"; Level 1 card links `/boards`.
  - `test_practice_page_links_sets_and_add_button`: `/practice` 200; contains `href="/public/practice-questions"`, `href="/public/quizzes"`, primary button "Add Practice Questions" → `/studio`.
  - `test_lecture_library_links_unmatched_and_processes`: `/lectures` has "Unmatched uploads & processes" → `/processes`.
- [ ] **Step 2:** Run → FAIL. **Step 3:** Implement with existing `_dashboard_context`; Level 1 card is static until B8. **Step 4:** Full suite green.
- [ ] **Step 5: Commit** `feat(shell): redesign dashboard and add practice hub page`.

---

## Part B — Level 1 Hub MVP 1

### Task B1: Schema v43, models, and seed

**Files:**
- Create: `src/oms_hub/boards/__init__.py`, `src/oms_hub/boards/models.py`, `src/oms_hub/boards/seed.py`
- Modify: `src/oms_hub/migrations.py` (`LATEST_SCHEMA_VERSION = 43`; import `oms_hub.boards.models`; call `seed_boards(database)` after `create_schema()` in both the upgrade branch and the fresh-database path; add `_validate_boards_v43` beside `_validate_process_controls_v42` and call it on every start)
- Test: `tests/boards/__init__.py`, `tests/boards/test_schema.py`

**Interfaces:**
- Produces (on `oms_hub.models.Base`): `RequirementWeekModel`, `QuestionBlockModel`, `MissedQuestionModel`, `AnkingQidIndexModel`, `AnkiQueueItemModel`, `BoardsConfigModel` (`boards_schedule_config`), `SchoolEventModel` (`boards_school_event_snapshot`). Columns per spec §3 plus the deviations table; `RequirementWeekModel` adds `end_date TEXT NOT NULL`; `QuestionBlockModel` adds `review_status`, `counts_toward_dosys`, `deleted_at TEXT NULL`, `updated_at TEXT NOT NULL`; index on `(week_id, deleted_at)`.
- Produces: `seed_boards(database: Database) -> None` (idempotent `INSERT … ON CONFLICT DO NOTHING`; never overwrites edited rows); `PROVISIONAL_WEEKS: tuple[WeekSeed, ...]`; `DEFAULT_CONFIG: Mapping[str, str]`.

- [ ] **Step 1: Failing tests:**
  - `test_fresh_database_seeds_fifteen_provisional_weeks`: week 1 = (`2027-W01`, 1, `2027-01-05`, end `2027-01-10`, deadline `2027-01-10T23:59:00-05:00`, 40, `untimed`); week 6 = 80 `timed`; week 11 = 120; week 15 start `2027-04-12`; all `provisional`.
  - `test_fresh_database_seeds_default_config` (Global Constraints values).
  - `test_v42_database_upgrades_to_v43_and_seeds` (migrate, set version 42, drop `boards_*` tables, migrate again).
  - `test_migrate_is_idempotent_and_preserves_edits` (week 3 min → 60, migrate → still 60).
  - `test_constraints_reject_bad_rows`: provider `amboss`, `correct > attempted`, duplicate `(block_id, raw_qid)` → `IntegrityError`.
- [ ] **Step 2:** `.venv/bin/pytest tests/boards/test_schema.py -q` → FAIL.
- [ ] **Step 3:** Implement models, seed, migration wiring.
- [ ] **Step 4:** Boards tests + `tests/v2/test_baseline_smoke.py` + `tests/test_sqlite_backup.py` green; `mypy`, `ruff` clean.
- [ ] **Step 5: Commit** `feat(boards): add Level 1 schema v43 with provisional DOSYS seed`.

### Task B2: Eastern-time helpers and compliance math

**Files:**
- Create: `src/oms_hub/boards/clock.py`, `src/oms_hub/boards/compliance.py`
- Test: `tests/boards/test_compliance.py`

**Interfaces:**
- Produces: `EASTERN: ZoneInfo`; `utc_now() -> datetime`; `to_utc_iso(dt: datetime) -> str`; `eastern_date(utc_iso: str) -> date`.
- Produces frozen dataclasses: `WeekRule(week_id, week_number, start_date: date, end_date: date, deadline_at: datetime, min_questions: int, min_truelearn_pct: float, completion_pct: float, required_mode: Literal["timed","untimed"], video_required: bool, video_completed: bool, rule_status: str)`; `BlockFacts(provider, attempted, correct, timing_mode, counts_toward_dosys: bool, deleted: bool)`; `WeekCompliance(completed_questions, required_questions, completion_ratio: float, completion_ok, truelearn_questions, truelearn_share: float | None, truelearn_ok, timed_questions, untimed_questions, timing_warning: bool, video_ok, accuracy: float | None, status: Literal["upcoming","in_progress","met","deficit"])`.
- Produces: `compute_week_compliance(rule: WeekRule, blocks: Sequence[BlockFacts], now: datetime) -> WeekCompliance`; `week_for_date(rules: Sequence[WeekRule], d: date) -> WeekRule | None`.

Status rule: `upcoming` if ET now < start; `met` if completion_ok ∧ truelearn_ok ∧ (video_ok or not required) ∧ not timing_warning; else `deficit` if now > deadline; else `in_progress`.

- [ ] **Step 1: Failing tests** (40 Q week):
  - 36 TL → ratio 0.90, `completion_ok`; 35 → not ok.
  - 20 TL + 20 UW → share 0.50 ok; 19 TL + 21 UW → not ok; no blocks → share `None`, not ok.
  - timed week + untimed 10 Q block → `timing_warning`, `untimed_questions == 10`.
  - deleted block and `counts_toward_dosys=False` block contribute 0.
  - past deadline at 30/40 → `deficit`, `completed_questions == 30`.
  - `eastern_date("2027-01-11T04:45:00Z") == date(2027,1,10)`; `"2027-01-11T05:15:00Z"` → `date(2027,1,11)`; DST `"2027-03-15T03:30:00Z"` → `date(2027,3,14)`.
  - `week_for_date(rules, date(2027,1,10)).week_number == 1`; `date(2027,1,11)` → 2; `date(2027,1,4)` → `None`.
- [ ] **Step 2:** FAIL. **Step 3:** Implement (pure; no DB). **Step 4:** Green + mypy.
- [ ] **Step 5: Commit** `feat(boards): add Eastern-time week resolution and DOSYS compliance math`.

### Task B3: Block ledger service and API

**Files:**
- Create: `src/oms_hub/boards/service.py` (`BoardsService`), `src/oms_hub/boards/schemas.py` (pydantic, `extra="forbid"`), `src/oms_hub/boards/routes.py` (`router = APIRouter()`)
- Modify: `src/oms_hub/app.py` (`app.state.boards_service = BoardsService(database, clock=utc_now)`; `include_router`)
- Test: `tests/boards/conftest.py` (bare FastAPI app + `CsrfProtector(b"x"*32)` + owner middleware + CSRF cookie/header, as in `tests/study_progress/test_routes.py:10-35`; injectable fake clock), `tests/boards/test_blocks_api.py`

**Interfaces:**
- Produces: `BoardsService(database: Database, clock: Callable[[], datetime])` with `save_block(BlockIn) -> SavedBlock` (`block: BlockOut, created: bool, week: WeekComplianceOut | None`), `list_blocks(week_id, provider, review_status, include_deleted: bool, limit: int, offset: int) -> Page[BlockOut]`, `update_block(id, BlockPatch) -> SavedBlock`, `delete_block(id) -> WeekComplianceOut | None`, `restore_block(id) -> SavedBlock`, `week_compliance(week_id) -> WeekComplianceOut`.
- `BlockIn`: `id: UUID | None, completed_at: AwareDatetime, week_id: str | None, provider: Literal["truelearn","uworld"], attempted: 1..500, correct: ≥0, timing_mode, selection_mode, pass_type="first_pass", block_topic: ≤80 chars | None, review_status="not_reviewed", counts_toward_dosys=True, duration_min: 1..600 | None, external_test_id: ≤64 | None`.
- Routes: `POST /api/boards/blocks` (201 created / 200 identical replay / 409 conflicting replay / 422), `GET /api/boards/blocks`, `PATCH /api/boards/blocks/{id}`, `DELETE /api/boards/blocks/{id}` (soft), `POST /api/boards/blocks/{id}/restore`, `GET /api/boards/weeks`, `PATCH /api/boards/weeks/{week_id}` (`video_completed`, `start_date`, `end_date`, `deadline_at`, `min_questions`, `required_mode`, `rule_status`).

- [ ] **Step 1: Failing tests:** `test_save_block_returns_block_and_updated_week` (40 Q TL timed on 2027-01-06 → `2027-W01`, completed 40); `test_replaying_same_uuid_and_payload_does_not_double_count`; `test_replaying_uuid_with_different_payload_is_409`; `test_block_outside_dosys_window_has_null_week` (2027-04-20); `test_client_week_id_mismatch_is_422`; `test_correct_above_attempted_is_422`; `test_delete_then_restore_recomputes_compliance` (40 → 0 → 40); `test_editing_week_minimum_recomputes_past_status`; `test_mutations_require_csrf`; `test_list_filters_by_week_provider_and_review_status`; `test_duplicate_external_test_id_saves_with_warning` (second block with the same `external_test_id` → 201 and `warnings == ["duplicate_external_test_id"]`).
- [ ] **Step 2:** FAIL. **Step 3:** Implement; no network I/O in the save path. **Step 4:** Green.
- [ ] **Step 5: Commit** `feat(boards): add idempotent block ledger API with live compliance`.

### Task B4: Missed-QID paste, tagging, and AnKing lookup

**Files:**
- Create: `src/oms_hub/boards/qids.py`, `tests/fixtures/boards_qid_cases.json`
- Modify: `src/oms_hub/boards/service.py`, `schemas.py`, `routes.py`
- Test: `tests/boards/test_qids_api.py`

**Interfaces:**
- Produces: `parse_qids(raw: str) -> list[str]` — split on commas/whitespace/semicolons, strip a leading case-insensitive `QID` or `#`, keep `[A-Za-z0-9-]{1,32}` tokens verbatim, dedupe preserving order, reject longer tokens. JS twin in B8 uses the same fixture file.
- Produces: `BoardsService.add_missed_qids(block_id, provider, raw_qids: list[str]) -> list[MissedOut]` (`MissedOut.matches: list[{note_id, card_preview, source_tag, queued: bool}]`); `tag_missed(id, MissedPatch) -> MissedOut`.
- Routes: `POST /api/boards/blocks/{id}/qids` (`{provider, raw_qids}` or `{provider, raw_text}`), `PATCH /api/boards/missed/{id}`.

- [ ] **Step 1: Failing tests:** fixture-driven `test_parse_qids_cases` (`" 0123, 0123\n456 ,,QID 789"` → `["0123","456","789"]`; `"#00042;43"` → `["00042","43"]`; 40-char token → rejected); `test_ten_qids_three_matched_creates_three_pending_queue_items`; `test_leading_zero_qid_matches_only_exact_string`; `test_repaste_does_not_duplicate_rows_or_queue_items`; `test_note_already_queued_from_another_block_is_not_requeued`; `test_qids_above_miss_count_is_422` (40/38 + 3 QIDs → `"This block has 2 missed questions; 3 QIDs were pasted."`); `test_provider_mismatch_with_block_is_422`; `test_tag_missed_validates_enums_and_takeaway_length` (≤220).
- [ ] **Step 2–4:** FAIL → implement → green.
- [ ] **Step 5: Commit** `feat(boards): add missed-QID enrichment with exact AnKing matching`.

### Task B5: Queue approval cap, Today summary, settings, events, export

**Files:**
- Modify: `src/oms_hub/boards/service.py`, `schemas.py`, `routes.py`
- Test: `tests/boards/test_queue_today_api.py`

**Interfaces:**
- Routes: `GET /api/boards/queue` (pending grouped by `missed_q_id`, excluding soft-deleted blocks; plus `approved_today_count`, `daily_card_cap`, `overdue_paused`, `last_mac_pull_at`, `last_mac_overdue_count`); `POST /api/boards/queue/approve` (`{approve_ids, skip_ids}`; if `approved_today + len(approve_ids) > cap` → 409 `{detail, remaining_today}` and nothing changes); `GET /api/boards/today`; `GET|PATCH /api/boards/settings` (`target_exam_date`, `comsa1_date`, `daily_card_cap` 0..100, `overdue_pause_threshold` 0..10000); `GET|POST /api/boards/events`, `PATCH|DELETE /api/boards/events/{external_id}` (`manual:<uuid4>`); `GET /api/boards/export?format=json|csv` (JSON keyed by table, or zip of one CSV per table; `study-hub-boards-YYYYMMDD.{json,zip}`).
- `today`: `{countdowns: {comsa1: {date, days}, target_exam: {date, days}}, current_week: WeekComplianceOut | null, today_capacity: "light"|"normal"|"heavy"|"exam", next_exam: {title, event_date, days} | null, queue_summary: {pending, approved_today, cap, overdue_paused, last_mac_pull_at}, next_block_hint: {remaining_questions, required_mode} | null}`; days are ET calendar days.

- [ ] **Step 1: Failing tests:** `test_cap_rejects_whole_request_when_it_would_exceed` (8 + 3 → 409, remaining 2, nothing approved); `test_cap_resets_at_eastern_midnight` (23:30 ET → 00:30 ET next day); `test_overdue_paused_when_last_count_meets_threshold` (50/50 true, 49 false); `test_today_countdowns_and_current_week` (expected days computed with `date` arithmetic in the test); `test_today_capacity_uses_manual_event`; `test_settings_patch_validates_ranges`; `test_export_json_contains_every_boards_table`; `test_export_csv_zip_has_one_file_per_table`.
- [ ] **Step 2–4:** FAIL → implement → green.
- [ ] **Step 5: Commit** `feat(boards): add capped queue approval, today summary, settings, export`.

### Task B6: Agent endpoints for the Mac

**Files:**
- Create: `src/oms_hub/boards/agent_routes.py` (`APIRouter(prefix="/agent/v1/boards")`)
- Modify: `src/oms_hub/app.py`
- Test: `tests/boards/test_agent_api.py` (agent-host fixture from `tests/v2/test_agent_access.py`)

**Interfaces:**
- `GET /agent/v1/boards/queue/pull` → `{items: [{id, note_id}], overdue_pause_threshold, daily_card_cap}` (status `approved` only).
- `POST /agent/v1/boards/queue/ack` `{synced_ids, already_active_ids, failed: [{id, error ≤500}], current_overdue_count ≥0}` → `synced`/`already_active` + `synced_at`; failed stays `approved` with `sync_error`; sets `last_mac_pull_at`, `last_mac_overdue_count`; unknown or non-approved ids returned in `ignored_ids`.
- `POST /agent/v1/boards/anking-index/upload` `{rows: [...≤5000]}` → upsert by `(provider, raw_qid, note_id)`; `{upserted}`.

- [ ] **Step 1: Failing tests:** bad/missing bearer → 401; browser host → 404; pull lists only approved; ack transitions + config; repeated ack ignored; 5001 rows → 422; upsert updates `card_preview`/`snapshot_date`.
- [ ] **Step 2–4:** FAIL → implement → green.
- [ ] **Step 5: Commit** `feat(boards): expose queue pull/ack and AnKing index upload to the Mac agent`.

### Task B7: Mac companion scripts

**Files:**
- Create: `scripts/mac/boards_mac.py` (config `~/Library/Application Support/StudyHubBoards/config.json` `{hub_url, agent_id}`; token via `security find-generic-password -s study-hub-agent -w`; `HubClient`; `AnkiClient` that refuses any action outside the allowed six), `scripts/mac/export_anking_qids.py`, `scripts/mac/pull_board_queue.py`, `scripts/mac/launchd/com.studyhub.boards.pull.plist`, `scripts/mac/launchd/com.studyhub.boards.export.plist`, `scripts/mac/README.md`, `tests/fixtures/anking_qid_tags.json`
- Test: `tests/boards/test_mac_scripts.py` (fake AnkiConnect + fake hub; import scripts by path)

**Interfaces:**
- `parse_anking_qid_tag(tag: str) -> tuple[Literal["truelearn","uworld"], str] | None`.
- `export_anking_qids.main(argv) -> int`; `pull_board_queue.main(argv) -> int` (0 = done or Anki closed; 1 = error after partial work, having acked only completed items).

- [ ] **Step 1: Confirm real tag shapes (read-only).** Use the Anki MCP `getTags`; record three real UWorld and three COMBANK/TrueLearn leaf-tag examples in `tests/fixtures/anking_qid_tags.json`. No Anki writes.
- [ ] **Step 2: Failing tests:** `test_parse_anking_qid_tag_fixture`; `test_export_batches_notesinfo_by_500_and_uploads_in_chunks_of_5000`; `test_pull_exits_zero_when_anki_closed`; `test_pull_pauses_when_overdue_meets_threshold` (no `unsuspend`, ack with count); `test_pull_marks_already_active_and_unsuspends_suspended`; `test_pull_only_acks_processed_items_when_anki_drops_midway`; `test_anki_client_refuses_disallowed_actions` (`forgetCards`, `setEaseFactors`, `setDueDate` → `ValueError` before HTTP).
- [ ] **Step 3–4:** Implement (stdlib only) → green; `ruff check scripts` clean.
- [ ] **Step 5: Commit** `feat(boards): add Mac AnkiConnect export and capped unsuspend scripts`.

### Task B8: Level 1 pages

**Files:**
- Create: `src/oms_hub/web/templates/boards_today.html`, `boards_log.html`, `boards_queue.html`, `boards_plan.html`, `src/oms_hub/web/static/boards.css` (preview `l1-*` rules), `src/oms_hub/web/static/boards.js`, `tests/js/boards.test.js`
- Modify: `src/oms_hub/boards/routes.py` (pages `GET /boards`, `/boards/log`, `/boards/queue`, `/boards/plan`), `src/oms_hub/web/templates/home.html` (Level 1 card reads `/api/boards/today`)
- Test: `tests/boards/test_pages.py`

**Interfaces:**
- `boards.js` exports (CommonJS guard for node tests): `parseQids(raw: string): string[]`, `formatPct(x: number|null): string`, `complianceTone(c): "green"|"amber"|"red"|"blue"`, `newBlockId(): string` (generated once per form so retries reuse it).
- Layouts follow the preview: Today (DOSYS strip, Today's Checklist, Key Countdown, Next Upcoming Assessment, At a Glance, Quick Log Block); Log (① fast entry, ② missed-QID review, Block History with Edit/Undo/Restore); Queue (cap meter, last Mac sync, overdue-pause banner, pending list with unchecked boxes, Approve Selected / Skip); Plan (editable 15-week table with Provisional/Verified toggle, manual OMS-2 exam form, settings, Export JSON/CSV). Preview demo copy and sample data are removed; empty states say what to do next. Today's Checklist ticks (including the 15-min OMM thread) are convenience state in `localStorage` keyed by ET date; they never feed compliance.

- [ ] **Step 1: Failing tests:** each page route 200 with its heading; `node --test tests/js/boards.test.js` covers `parseQids` parity with the fixture, `formatPct(null) === "—"`, `newBlockId` stable across a failed-save retry.
- [ ] **Step 2–4:** FAIL → implement → green.
- [ ] **Step 5: Browser acceptance** (local server, temp data dir): log a 40 Q TrueLearn timed block on `/boards/log` at 375 px and 1280 px and time it (≤30 s, spec §8); double-click Save → one row; paste 10 QIDs with 3 seeded matches → 3 queue items; approve 2 on `/boards/queue`; `/boards` shows 40/40 and correct badges. Screenshot each page.
- [ ] **Step 6: Commit** `feat(boards): add Level 1 Today, Log, Queue, and Plan pages`.

### Task B9: Rollout guide (not executed without owner approval)

**Files:**
- Create: `docs/operations/level1-hub-nuc-rollout.md`
- Modify: `README.md` (one paragraph + link), `docs/future-implementation-ideas.md` (link the board-prep entry to this plan)

Guide contents: back up the NUC SQLite DB; deploy the branch; first start runs migration v43; set `OMS_HUB_ANKI_AGENT_HOSTNAME` and store the agent token in Credential Manager; Cloudflare tunnel route for the agent hostname; Mac config file, Keychain item, `launchctl bootstrap` of both plists; acceptance checklist mapped 1:1 to spec §8; rollback (previous revision + DB restore).

- [ ] **Step 1:** Write the guide. **Step 2:** Full gate (`mypy`, `ruff`, `pytest -q`, `node --test tests/js`). **Step 3: Commit** `docs(boards): add Level 1 Hub NUC and Mac rollout guide`.

---

## Later plans (not in this document)

- **Part C — page restyle:** remaining pages into the new design; merge Unmatched uploads + Processes (+ Review) into one page linked from Lectures; decide whether to delete code for dropped features.
- **MVP 2** (`docs/specs/level1/mvp_2_…`, due Feb 25, 2027) and **MVP 3** (`docs/specs/level1/mvp_3_…`, due Apr 5, 2027) get their own plans after MVP 1 ships.

## Open questions for the owner (defaults in use until answered)

1. Should UWorld blocks count toward DOSYS 790? Default: yes (spec counts them toward totals and the ≥50 % TrueLearn share); the checkbox can exclude any block.
2. The real DOSYS 790 week table once the syllabus is published (week 15 placement especially).
