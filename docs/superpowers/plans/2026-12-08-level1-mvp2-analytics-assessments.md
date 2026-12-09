# Level 1 Hub MVP 2: Analytics, Feb 2025 Blueprint and Assessments Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Turn the blocks and missed QIDs logged in MVP 1 into honest study decisions before the February 26, 2027 TrueLearn Midterm: a Strengths & Blueprint page, an Assessments & Clearance page, and related-card suggestions for misses AnKing cannot match exactly.

**Architecture:** MVP 2 extends the `oms_hub.boards` package from MVP 1 without growing `service.py` (970 lines). Pure aggregation lives in `boards/analytics.py` and works on plain row facts, so its honesty rules are unit-tested without a database. The blueprint reference is a versioned JSON file read once by `boards/blueprint.py`. Assessments get their own `boards/assessments.py` service. Charts are inline SVG drawn by Jinja macros from geometry computed in `boards/charts.py`. The app's content security policy allows only its own scripts and styles, so there is no chart library. Schema v45 adds the assessment and related-suggestion tables and three blueprint columns. A v44 database upgrades in place, because MVP 1 may already be logging blocks on the mini by then. Related-card suggestions reuse the local `anki-pull` command and its allowed AnkiConnect actions.

**Tech Stack:** Python 3.13 on the mini (3.12 in Linux CI), FastAPI, SQLAlchemy 2 on SQLite, Jinja2, vanilla JS (`node --test`), pytest, ruff, mypy strict.

**Spec:** `docs/specs/level1/mvp_2_technical_spec_analytics_feb_2025_blueprint_assessments.md` (due 2027-02-25). Builds on `docs/superpowers/plans/2026-12-06-study-hub-shell-and-level1-mvp1.md` (MVP 1, schema v44). Part B implements the "Related-card suggestions for missed TrueLearn questions" idea in `docs/future-implementation-ideas.md` (agreed by Connor on Dec 7).

## Global Constraints

- **Time:** timestamps are stored as ISO-8601 UTC (`YYYY-MM-DDTHH:MM:SSZ`). "Today", "last 30 days" and week grouping are computed in `America/New_York`.
- **No predictions:** never show a predicted COMSAE score, a pass probability, or any number that is not a count, a ratio of logged rows, or a score the owner entered.
- **No pooling across modes:** analytics never mixes `targeted` with `mixed`, `timed` with `untimed`, or `first_pass` with `repeat` blocks unless the owner turns on that filter.
- **Sample-size tiers:** a cell's N is its count of logged misses. N < 10 is "Low N": muted, and never ranked as a weak topic. N 10–19 is "Provisional". N ≥ 20 shows normally.
- **No caching:** analytics is recomputed from rows on every request. Undone blocks (`deleted_at` set) and their misses never count.
- **Stored text:** only QIDs, metadata, scores, ratings and the owner's own notes (≤ 220 characters for takeaways, ≤ 1,000 for assessment notes). Never store question stems, answer choices or explanations.
- **Clearance is manual:** a saved score never changes `clearance_status`. Setting `cleared` requires `confirm_school_authorization: true` in the same request.
- **Banks:** `truelearn`, `uworld` and `amboss` (AMBOSS added Dec 8). AMBOSS misses get no AnKing suggestions; the owner reviews them in AMBOSS's own system (Dec 8).
- **AnkiConnect:** the allowed actions stay exactly `version`, `findNotes`, `notesInfo`, `findCards`, `areSuspended` and `unsuspend`. Suggestions only read, and approved ones go through the existing capped queue.
- **Gates:** `.venv/bin/mypy src`, `.venv/bin/ruff check src tests scripts`, `.venv/bin/pytest -q`, `node --test tests/js`. The macOS CI job runs Python 3.13.

## Deliberate deviations from the MVP 2 spec

| Spec | This plan | Why |
| --- | --- | --- |
| `assessment`, `missed_question` | `boards_assessment` and new columns on `boards_missed_question` | Same `boards_` prefix as MVP 1. |
| `002_boards_mvp2.sql` | Schema v45 in `migrations.py`. A v44 database gets the new tables and columns in place; a new database starts at v45. | MVP 1 may be live before MVP 2 ships. |
| Bank filter All / TrueLearn / UWorld | All / TrueLearn / UWorld / AMBOSS | AMBOSS added as a bank on Dec 8. |
| `preferred_exam_date`, `booked_exam_date` | Preferred = existing `target_exam_date` setting; new `booked_exam_date` setting, empty until set | Avoid two settings for one date. |
| "logged questions in a cell" | N = logged misses in the cell, labelled "misses logged" | The Hub records attempted counts per block, not per topic. |
| "Top 3 weak topics" | A topic is a system tag, or system · discipline when the discipline is known. `Unknown` systems are never ranked. | The spec doesn't define a topic; the tags are what MVP 1 records. |
| Pinned OMM row links to the AnKing OMM tag | No AnKing link. A read-only check on Dec 8 found no OMM section in AnKing Step 1. | Nothing to link to. |
| OMM misses = `is_omm = 1` | `is_omm = 1` **or** discipline `OMM` | Both mean OMM in the MVP 1 form. |
| Seeded rows default to `clearance_status = 'pending'` | The Midterm and Baseline rows seed as `not_applicable`; only the Benchmark seeds as `pending` | Neither of those two clears anything, so a `pending` banner would mislead. |
| Overall clearance status | The banner shows the latest-dated assessment whose status is `cleared` or `remediation`; otherwise `Pending` | The spec stores clearance per assessment but shows one banner. |

## Feb 2025 blueprint reference (`src/oms_hub/boards/blueprint_2025_02.json`)

- **Dimension 1** (minimum %): `opp_omt` 12, `patient_care` 6, `knowledge_app` 60, `pbl` 4, `communication` 3, `professionalism` 3, `systems_practice` 2.
- **Dimension 2** (minimum %): `msk` 13, `community_health` 12, `neuro_psych` 10, `gi_nutrition` 10, `cardio_heme` 10, `respiratory` 10, `human_dev_repro` 5, `endocrine` 5, `gu_renal_breast` 5, `integumentary` 5.
- **System → Dimension 2 rollup:**

  | System tags | Dimension 2 |
  | --- | --- |
  | Cardio, Heme/Onc | `cardio_heme` |
  | Resp | `respiratory` |
  | Renal | `gu_renal_breast` |
  | GI | `gi_nutrition` |
  | Endo | `endocrine` |
  | Repro | `human_dev_repro` |
  | MSK | `msk` |
  | Neuro, Psych | `neuro_psych` |
  | Derm | `integumentary` |
  | Immuno, Multisystem, Unknown | `unknown` |

- **Dimension 1 rollup:** an OMM miss → `opp_omt`; anything else → `unknown`.
- **Manual overrides:** a value in the new `dim1_competency` or `dim2_presentation` column overrides the rollup.
- **Rules:** the two dimensions are never summed or shown as one chart. Dimension 1's minimums sum to 90 % and Dimension 2's to 85 %; the page says they are minimums, not shares.

## Review Focus

1. **Default view excludes other modes.** The default analytics view drops targeted, untimed and repeat blocks: a targeted block's misses must not appear in the grid, the coverage figure or the trends until the owner picks "Targeted". → A3 tests.
2. **OMM counted twice by design.** A miss tagged GI with `is_omm = 1` counts in the pinned OMM row **and** in the GI cell, and rolls up to `opp_omt` in Dimension 1. A miss with discipline `OMM` but no `is_omm` counts in the OMM row too. → A3 tests.
3. **Clearance never flips on its own.** Saving a COMSAE score of 455 leaves `clearance_status` at `pending`. A PATCH with `clearance_status: cleared` and no `confirm_school_authorization: true` is refused (422). → A5 tests.
4. **Empty and tiny data.**
   - With no blocks, or only Low N cells, the analytics page shows "No data yet" or "Low N" states.
   - It never divides by zero and has no empty Top-3 slots.
   - Charts with one week or one score still draw.
   - Coverage with no blocks that have misses shows "—", not 0 % or 100 %.

   → A3, A6 and A7 tests.
5. **Upgrade keeps data.** A v44 database holding blocks, misses and queue items upgrades to v45 with every row kept, the three assessments seeded once, and an assessment the owner edited never overwritten by seeding. → A1 tests.

---

## Part A — Analytics and assessments

### Task A1: Schema v45, models and seed

**Files:**
- Modify: `src/oms_hub/boards/models.py`, `src/oms_hub/boards/seed.py`, `src/oms_hub/migrations.py`
- Test: `tests/boards/test_schema.py`, `tests/v2/test_schema_baseline.py`

**Interfaces:**
- Produces `AssessmentModel` (`boards_assessment`), with the spec §2 columns:
  - `exam_type` ∈ `ASSESSMENT_TYPES = ("truelearn_midterm", "comsae", "uworld_sa", "other")`;
  - `score_unit` ∈ `("percent", "comsae_3digit")`;
  - `clearance_status` ∈ `("pending", "cleared", "remediation", "not_applicable")`;
  - `notes` is `String(1000)`;
  - plus an `updated_at` column.
- Produces `RelatedSuggestionModel` (`boards_related_suggestion`) for Part B:
  - columns: `id` (UUID), `missed_q_id` (FK, cascade), `note_id`, `card_preview`, `search_text` (≤ 200), `status` ∈ `("suggested", "queued", "dismissed")`, `created_at`;
  - `UNIQUE(missed_q_id, note_id)`.
- Produces `MissedQuestionModel` columns:
  - `blueprint_version` (`String(10)`, default `'2025-02'`);
  - `dim1_competency` and `dim2_presentation` (nullable, CHECK against the blueprint codes).
- Produces `LATEST_SCHEMA_VERSION = 45` and `_upgrade_v44_to_v45(database)`. It creates the two tables, runs `ALTER TABLE … ADD COLUMN` for the three columns, seeds, and records 45. `migrate_database` chains 43 → 44 → 45.
- Produces seed changes:
  - `DEFAULT_ASSESSMENTS`: the three spec rows. The Midterm and Baseline have `clearance_status = not_applicable`; the Benchmark is `pending`.
  - `DEFAULT_CONFIG["booked_exam_date"] = ""`.
  - Seeding inserts only missing rows, matched by `name`.

- [ ] **Step 1: Failing tests**
  - `test_fresh_database_is_v45_with_assessments_seeded`: 3 rows, the dates and thresholds from the spec.
  - `test_v44_database_upgrades_in_place_keeping_blocks_misses_and_queue`: build v44 with the v44 metadata, add rows, migrate, and assert every row survives with the new columns defaulted.
  - `test_seed_does_not_overwrite_an_edited_assessment`.
  - `test_assessment_constraints_reject_bad_type_unit_and_status`.
  - `test_missed_blueprint_columns_reject_unknown_codes`.
- [ ] **Step 2:** Run `.venv/bin/pytest tests/boards/test_schema.py tests/v2/test_schema_baseline.py -q`. Expected: the new tests FAIL.
- [ ] **Step 3:** Implement the models, the upgrade and the seed.
- [ ] **Step 4:** Run the same command. Expected: PASS.
- [ ] **Step 5: Commit** `feat(boards): add schema v45 with assessments, blueprint columns and related suggestions`.

### Task A2: Blueprint reference and rollup

**Files:**
- Create: `src/oms_hub/boards/blueprint_2025_02.json`, `src/oms_hub/boards/blueprint.py`
- No `pyproject.toml` change: the Hatch wheel target (`packages = ["src/oms_hub"]`) already ships every file in the package.
- Test: `tests/boards/test_blueprint.py`

**Interfaces:**
- Produces `Blueprint` (frozen dataclass): `version: str`, `dim1: tuple[Category, ...]`, `dim2: tuple[Category, ...]`, `system_to_dim2: Mapping[str, str]`. A `Category` has `code`, `label` and `min_pct`.
- Produces `load_blueprint(version: str = "2025-02") -> Blueprint`, cached and read with `importlib.resources`.
- Produces `dim1_for(is_omm: bool, discipline: str, override: str | None) -> str` and `dim2_for(system: str, override: str | None) -> str`. Both return a code or `"unknown"`.

- [ ] **Step 1: Failing tests**
  - `test_blueprint_minimums_match_the_spec`: the exact codes and percentages above; Dimension 1 sums to 90 and Dimension 2 to 85.
  - `test_every_system_tag_has_a_dim2_rollup`: iterate over `typing.get_args(SystemTag)`.
  - `test_omm_rolls_up_to_opp_omt_and_override_wins`.
  - `test_unknown_version_is_refused`.
- [ ] **Step 2:** Run the tests. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run the tests. Expected: PASS.
- [ ] **Step 5: Commit** `feat(boards): add the Feb 2025 NBOME blueprint reference`.

### Task A3: Analytics aggregation (pure)

**Files:**
- Create: `src/oms_hub/boards/analytics.py`
- Test: `tests/boards/test_analytics.py`

**Interfaces:**
- Produces `AnalyticsFilters` (frozen):
  - `provider: Provider | None = None`;
  - `selection_mode: Literal["mixed", "targeted", "all"] = "mixed"`;
  - `timing_mode: Literal["timed", "untimed", "all"] = "timed"`;
  - `pass_type: Literal["first_pass", "repeat", "all"] = "first_pass"`;
  - `days: Literal[14, 30] | None = None`.
- Produces two input fact types:
  - `BlockFact`: `id`, `eastern_date: date`, `provider`, `attempted`, `correct`, `timing_mode`, `selection_mode`, `pass_type`;
  - `MissFact`: `block_id`, `system`, `discipline`, `is_omm`, `error_type`, `dim1_override`, `dim2_override`. These come from the model's `system_tag`, `discipline_tag`, `is_omm`, `error_type`, `dim1_competency` and `dim2_presentation`.
- Produces `summarize(blocks, misses, filters, today: date, blueprint) -> AnalyticsSummary`, with these fields:

  | Field | Meaning |
  | --- | --- |
  | `logging_coverage_pct: float \| None` | Blocks with misses (`correct < attempted`) that have ≥1 logged QID, divided by blocks with misses. 100 %-correct blocks are left out, as the spec says. `None` when there are no such blocks. |
  | `omm_row` | `this_week`, `total`, `blocks`, `error_split: dict[str, int]` |
  | `grid: list[GridCell]` | `system`, `discipline`, `misses`, `blocks`, `tier: Literal["low_n", "provisional", "full"]` |
  | `top_weak_topics: list[WeakTopic]` | At most 3. Excludes `low_n` and topics seen in fewer than 2 blocks. Ranked by misses, then blocks. Each has `label` and an `amboss_url`. |
  | `error_type_trend: list[WeekCounts]` | Grouped by Eastern Monday-start week, with `knowledge`, `reasoning`, `test_taking` and `untyped` counts. |
  | `accuracy_trend: list[WeekAccuracy]` | Per week: `correct`, `attempted`, `pct`. |
  | `dim1_table`, `dim2_table: list[BlueprintRow]` | Each row: `code`, `label`, `min_pct`, `misses`, `blocks`, `tier`. `unknown` comes last. |

- Produces `amboss_search_url(label: str) -> str`, which returns `https://next.amboss.com/us/search?q=` followed by the URL-encoded label.

- [ ] **Step 1: Failing tests.** Name the tests after the Review Focus items 1, 2 and 4, plus:
  - `test_default_filters_drop_targeted_untimed_and_repeat_blocks`;
  - `test_tiers_at_9_10_19_and_20_misses`;
  - `test_low_n_and_single_block_topics_are_never_ranked`;
  - `test_omm_counts_in_its_row_and_its_system_cell`;
  - `test_discipline_omm_without_flag_counts_as_omm`;
  - `test_coverage_ignores_perfect_blocks_and_is_none_without_misses`;
  - `test_last_30_days_uses_eastern_dates`;
  - `test_trends_group_by_eastern_monday_week`;
  - `test_amboss_url_encodes_the_label` (`"Heme/Onc · Pharm"`);
  - `test_dimensions_are_reported_separately_with_unknown_last`.
- [ ] **Step 2:** Run the tests. Expected: FAIL.
- [ ] **Step 3:** Implement as plain functions over the facts, with no database access.
- [ ] **Step 4:** Run the tests. Expected: PASS.
- [ ] **Step 5: Commit** `feat(boards): add honest analytics aggregation`.

### Task A4: Analytics API

**Files:**
- Modify: `src/oms_hub/boards/routes.py`, `src/oms_hub/boards/schemas.py`
- Create: `src/oms_hub/boards/analytics_store.py` (loads the facts from the database)
- Test: `tests/boards/test_analytics_api.py`

**Interfaces:**
- Consumes `summarize` from A3.
- Produces `load_facts(database, filters, today) -> tuple[list[BlockFact], list[MissFact]]`. It excludes undone blocks and their misses, and includes blocks marked "not counted toward DOSYS" (open question 1).
- Routes:
  - `GET /api/boards/analytics/summary?provider=&selection_mode=&timing_mode=&pass_type=&days=` → `AnalyticsSummary` JSON. Unknown values → 422.
  - `GET /api/boards/analytics/blueprint` (same query) → `blueprint_version`, `dim1_table`, `dim2_table`.

- [ ] **Step 1: Failing tests**
  - `test_summary_defaults_to_first_pass_timed_mixed`;
  - `test_undone_block_misses_never_count`;
  - `test_bad_filter_value_is_422`;
  - `test_blueprint_endpoint_reports_version_and_two_tables`.
- [ ] **Step 2:** Run the tests. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run the tests. Expected: PASS.
- [ ] **Step 5: Commit** `feat(boards): add analytics API`.

### Task A5: Assessments service and API

**Files:**
- Create: `src/oms_hub/boards/assessments.py`
- Modify: `src/oms_hub/boards/schemas.py`, `src/oms_hub/boards/routes.py`
- Test: `tests/boards/test_assessments_api.py`

**Interfaces:**
- Produces `AssessmentIn` (create) and `AssessmentPatch` (partial):
  - `breakdown`: `{"dim1": {code: "low" | "borderline" | "high"}, "dim2": {…}}`. Codes are checked against the blueprint and stored as `breakdown_json`.
  - `confirm_school_authorization: bool = False`.
  - A percent score must be 0–100 and a COMSAE score 200–800; anything else → 422.
- Produces `AssessmentsService(database, clock)` with `list() -> list[AssessmentOut]` (ordered by `exam_date`), `create`, `update` (enforces the clearance rule), `delete`, and `clearance_banner() -> ClearanceBanner`. The banner has `status`, `source_name`, `preferred_exam_date` and `booked_exam_date`.
- Routes:
  - `GET` and `POST /api/boards/assessments`;
  - `PATCH` and `DELETE /api/boards/assessments/{id}`;
  - `booked_exam_date` joins `SettingsPatch`.

- [ ] **Step 1: Failing tests**
  - `test_seeded_assessments_list_in_date_order`;
  - `test_score_455_leaves_clearance_pending`;
  - `test_cleared_requires_confirmation`: 422 without the flag, 200 with it;
  - `test_breakdown_rejects_unknown_codes_and_ratings`;
  - `test_score_range_depends_on_unit`;
  - `test_banner_uses_latest_cleared_or_remediation_row`;
  - `test_booked_exam_date_round_trips_through_settings`.
- [ ] **Step 2:** Run the tests. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run the tests. Expected: PASS.
- [ ] **Step 5: Commit** `feat(boards): add assessments and manual clearance`.

### Task A6: SVG chart geometry

**Files:**
- Create: `src/oms_hub/boards/charts.py`, `src/oms_hub/web/templates/boards_charts.html` (macros)
- Test: `tests/boards/test_charts.py`

**Interfaces:**
- Produces `stacked_bars(weeks: list[WeekCounts], width=640, height=180) -> BarChart`. Each bar has `x`, `w`, a list of segments (`series`, `y`, `h`, `count`) and an axis label.
- Produces `score_line(points: list[tuple[date, float]], thresholds=(400, 450), width=640, height=200) -> LineChart`. It has the point coordinates, threshold lines with labels, and y-axis ticks.
- Every chart carries an `aria_label` sentence and a `table` list, so the page can offer an "as a table" disclosure.
- The macros only draw the SVG they are given; all arithmetic lives in Python.

- [ ] **Step 1: Failing tests**
  - `test_stacked_bar_heights_add_up_to_the_week_total`;
  - `test_single_week_and_all_zero_weeks_draw_without_dividing_by_zero`;
  - `test_score_line_places_400_and_450_threshold_lines`;
  - `test_single_score_draws_one_point`.
- [ ] **Step 2:** Run the tests. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run the tests. Expected: PASS.
- [ ] **Step 5: Commit** `feat(boards): add server-drawn SVG charts`.

### Task A7: Strengths & Blueprint and Assessments & Clearance pages

**Files:**
- Create: `src/oms_hub/web/templates/boards_analytics.html`, `src/oms_hub/web/templates/boards_assessments.html`
- Modify:
  - `src/oms_hub/web/templates/base.html`: `level1_pages` links `/boards/analytics` and `/boards/assessments`; drop the "MVP 2" badge.
  - `boards_log.html`: an optional "Blueprint" disclosure on each missed row with Dimension 1 and Dimension 2 selects.
  - `boards.js`: the assessment form and its clearance confirmation, and saving the blueprint selects through the existing `PATCH /api/boards/missed/{id}`.
  - `boards.css` and `routes.py`.
- Test: `tests/boards/test_pages.py`, `tests/js/boards.test.js`

**Page content:**
- **Analytics:**
  - Filter bar: GET links styled as chips, plus a "Misses logged: X % of blocks" pill.
  - The pinned OMM row.
  - Top-3 cards, each with a "Search AMBOSS" link that opens a new tab with `rel="noopener"`.
  - The system × discipline grid with Low N / Provisional badges.
  - The error-type chart and the accuracy-by-week chart.
  - The two blueprint tables side by side, captioned "minimum %".
- **Assessments:**
  - Clearance banner.
  - COMSAE score chart: COMSAE scores only. The TrueLearn percent is shown as a number, never on the COMSAE axis.
  - An expandable card per assessment, with score, ratings per category, notes, and a "Mark cleared" checkbox. Its label is "My school has authorized me to sit for Level 1".

- [ ] **Step 1: Failing tests**
  - `test_level1_nav_links_both_mvp2_pages`;
  - `test_analytics_page_shows_default_filters_and_empty_states`;
  - `test_analytics_low_n_cells_are_badged`;
  - `test_assessments_page_lists_seeded_cards_and_pending_banner`;
  - `test_blueprint_selects_on_missed_row`;
  - JS: `assessmentPayload` builds the breakdown and only sends `confirm_school_authorization` when the box is ticked.
- [ ] **Step 2:** Run the tests. Expected: FAIL.
- [ ] **Step 3:** Implement. Check both pages at 1280 px and 375 px in the browser: no horizontal overflow, and the charts readable.
- [ ] **Step 4:** Run all gates. Expected: PASS.
- [ ] **Step 5: Commit** `feat(boards): add Strengths & Blueprint and Assessments & Clearance pages`.

## Part B — Related-card suggestions (after Part A; before Feb 26 if time allows)

### Task B1: Suggest related AnKing cards for unmatched misses

**Files:**
- Modify: `src/oms_hub/boards/anki_sync.py`, `src/oms_hub/boards/service.py` (thin), `src/oms_hub/cli.py`
- Test: `tests/boards/test_anki_sync.py`

**Interfaces:**
- Produces `search_terms(takeaway: str | None, block_topic: str | None) -> list[str]`:
  - lowercase words of 4 or more letters;
  - stopwords removed;
  - deduplicated in order;
  - at most 4 terms.
- Produces `suggest_related(service, anki, per_miss=10) -> int`. It runs only for TrueLearn and UWorld misses that have no exact match (no `boards_anking_qid_index` row for their provider and `raw_qid`), have search terms, and have no suggestions yet:
  - Query: `"tag:#AK_Step1_v12::*"` AND every term. If nothing matches, drop the last term and retry, down to one term.
  - Notes already in the queue are skipped.
  - Results are stored as `suggested`, with a `notesInfo` preview.
- `anki-pull` calls it after unsuspending. It is skipped when Anki is closed or the queue is paused.

- [ ] **Step 1: Failing tests** (fake AnkiConnect)
  - `test_terms_drop_stopwords_and_short_words`;
  - `test_query_backs_off_one_term_at_a_time`;
  - `test_amboss_and_exactly_matched_misses_get_no_suggestions`;
  - `test_suggestions_are_capped_and_not_repeated_on_the_next_run`;
  - `test_only_allowed_actions_are_called`.
- [ ] **Step 2:** Run the tests. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run the tests. Expected: PASS.
- [ ] **Step 5: Commit** `feat(boards): suggest related AnKing cards for unmatched misses`.

### Task B2: Review suggestions on the Log page

**Files:**
- Modify: `routes.py`, `service.py`, `boards_log.html`, `boards.js`
- Test: `tests/boards/test_qids_api.py`, `tests/boards/test_pages.py`, `tests/js/boards.test.js`

**Interfaces:**
- Routes:
  - `POST /api/boards/related/{id}/queue` creates a `pending_approval` queue item, so the daily cap and the backlog pause still apply. A note already queued is a no-op that returns `queued`.
  - `POST /api/boards/related/{id}/dismiss`.
- Each missed row lists its suggestions under "Related, not a QID match".

- [ ] **Step 1: Failing tests**
  - `test_queueing_a_suggestion_creates_one_pending_item`;
  - `test_dismissed_suggestion_is_hidden`;
  - `test_log_page_labels_related_cards`.
- [ ] **Step 2:** Run the tests. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run the tests. Expected: PASS.
- [ ] **Step 5: Commit** `feat(boards): review related-card suggestions from the Log page`.

### Task B3: Docs

- [x] Add an MVP 2 section to `docs/operations/level1-hub-rollout.md`: the v45 upgrade, what the two pages show, and that suggestions arrive with the 15-minute pull.
- [x] Add "as built" notes to this plan.
- [x] Mark the related-card idea in `docs/future-implementation-ideas.md` as implemented.
- [ ] **Commit** `docs: record Level 1 MVP 2 as built`.

## As built (Dec 8, 2026)

Part A and Part B are built on branch `claude/level1-mvp2`. The sections above are the plan; this section records where the build differs.

**What shipped**

- Schema v45, with an in-place upgrade from v44 (`_upgrade_v44_to_v45`). New tables: `boards_assessment` and `boards_related_suggestion`. New columns on `boards_missed_question`: the blueprint overrides and a nullable `related_searched_at`. `DIM1` and `DIM2` codes live in `models.py`.
- The Feb 2025 blueprint is `src/oms_hub/boards/blueprint_2025_02.json`, read by `blueprint.py`.
- `boards/analytics.py` holds `summarize`, the filters, the OMM row, weak topics, weekly counts and accuracy, and blueprint coverage. Routes: `GET /api/boards/analytics/summary` and `GET /api/boards/analytics/blueprint`.
- `boards/assessments.py` holds the CRUD behind `/api/boards/assessments`, plus `GET /api/boards/assessments/banner` for the clearance banner. `booked_exam_date` is a board setting.
- `boards/charts.py` draws the charts on the server as SVG. There are no inline styles or scripts, so the CSP is unchanged. Each chart has a table fallback.
- The Strengths & Blueprint and Assessments & Clearance pages are enabled in the nav.
- `boards/related.py` does the related-card search. The 15-minute pull runs it and its output line gains ` suggested=N`.

**Deviations from the plan above**

| Plan | As built | Why |
| --- | --- | --- |
| Suggestion code in `anki_sync.py`; tests in `tests/boards/test_anki_sync.py` | New module `boards/related.py`; `suggest_related` is called from `boards_anki_pull` in `cli.py`. | Keeps `anki_sync.py` and `service.py` small. |
| Query "AND every term", at most 4 terms | Same. The terms come from the takeaway and block topic only. | Matches the owner's default for open question 4. |
| Search runs on every unmatched TrueLearn or UWorld miss | Only misses from the last 14 days, at most 25 per run. A miss is searched once: `related_searched_at` is set even when nothing is found. A miss whose search raised an Anki error is left unsearched and retried on the next run. | Bounds a run. The mark stops repeat searching of misses that found nothing. |
| Suggestions stop at "Anki is closed or the queue is paused" | The step is also skipped when the pull was interrupted. | A half-finished pull should not start a search. |
| Block topic and takeaway only | The idea doc also named the system tag as a search source. The built search does not use it. | Follows the owner's default for open question 4. |
| Queue and Dismiss for any suggestion | Both answer 409 ("This block was undone. Restore it before editing.") when the miss's block has been undone, like every other edit on an undone block. | A suggestion on an undone block must not reach the queue. |

**Notes**

- Add to queue creates a `pending_approval` item in the existing queue, so the 10-a-day cap and the backlog pause still apply. A note already queued is skipped when suggestions are stored and is a no-op if queued twice.
- AMBOSS misses get no suggestions.
- The allowed AnkiConnect actions are unchanged. The suggestion step uses only `findNotes` and `notesInfo`.
- Rollout notes are in `docs/operations/level1-hub-rollout.md`. Nothing has been deployed to the mini or the NUC. Deploying needs the owner's approval.

## Open questions for the owner (defaults in use until answered)

1. Should blocks marked "not counted toward DOSYS" still appear in analytics? **Default:** yes. Analytics is about performance, and the checkbox is about compliance.
2. Is a weak topic a system tag (system · discipline when known), or the free-text block topic? **Default:** tags.
3. OMM row links: AnKing Step 1 has no OMM section to link to. Do you want a link to an OMM resource you use (for example a Dirty Medicine playlist URL)? **Default:** no link.
4. Related suggestions: should the search use the takeaway and block topic only? **Default:** yes. Pasting explanation text is out, because the Hub never stores explanations.
