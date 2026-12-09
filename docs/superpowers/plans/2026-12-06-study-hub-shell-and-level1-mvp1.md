# Study Hub on the Mac mini: Port, Redesign Shell + Level 1 Hub MVP 1 Implementation Plan

> **Revision 2 (Dec 6, 2026):** the owner moved hosting from the Windows NUC to the Mac mini. Part 0 (port) is new and runs first. B6 (agent endpoints) is dropped. B7 becomes local `oms-hub boards …` commands. No DeckCraft/WordCraft testing: the converter is a CLI-backed implementation of the existing `OfficeConverter` protocol.

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Put the whole Study Hub behind the new sidebar design and ship the MVP 1 Level 1 backend and pages (DOSYS 790 compliance, <30 s block logging, QID enrichment, capped AnKing queue, Mac companion scripts) before Jan 4, 2027.

**Architecture:** One FastAPI app, moved from the Windows NUC to the Mac mini (Apple Silicon, macOS 27) and extended in place. PowerPoint/Word conversion goes through command-line converters (LibreOffice headless by default, the pure-Rust `office2pdf` CLI as an option) behind the existing `OfficeConverter` protocol. Dropped features lose their pages, routers and workers; their tables stay until a later cleanup migration. A new `oms_hub.boards` package owns the Level 1 tables (schema v43), pure compliance math, JSON API under `/api/boards`, and server-rendered pages under `/boards`. Anki sync runs as local `oms-hub boards anki-export` / `anki-pull` commands against loopback AnkiConnect on the same machine. The new shell (sidebar, tokens) replaces `base.html`; old page CSS keeps working underneath until Part C restyles each page.

**Tech Stack:** Python 3.12/3.13, FastAPI, SQLAlchemy 2 on SQLite (WAL), Jinja2, vanilla JS (`node --test`), pytest, ruff, mypy strict.

**Spec:** `docs/specs/level1/mvp_1_technical_spec_core_compliance_logging_anki_queue.md`. Design: `docs/design/study-hub-redesign-preview.html`. Owner decisions (Dec 6, 2026): the whole app runs on the Mac mini (revision 2; supersedes "hub on NUC"); background deliveries to NotebookLM/Gemini Notebook and Clinical Notebook are not carried over; nav drops Anki curation, Study chat, Study progress, Question-bank imports; Quiz Builder becomes "Add Practice Questions" on Practice Questions; Unmatched uploads + Processes merge into one page reached from Lectures; order is Shell → MVP 1 → page restyle; DOSYS weeks seeded as a provisional ramp. Implements the board-prep tracker idea in `docs/future-implementation-ideas.md`.

## Global Constraints

- Timestamps stored as ISO-8601 UTC `YYYY-MM-DDTHH:MM:SSZ`; all week boundaries, deadlines, "today", and daily caps computed in `America/New_York`.
- Saving a `question_block` must succeed with Anki, the Mac, and the network offline (no outbound call in the save path).
- Store only QIDs, metadata, and the owner's own ≤220-char takeaways. Never store question stems, answer choices, or explanations.
- No fake credit: planned/unfinished work never counts; past deficits keep their real numbers.
- Mac scripts never reset intervals or touch FSRS: allowed AnkiConnect actions are exactly `version`, `findNotes`, `notesInfo`, `findCards`, `areSuspended`, `unsuspend`.
- Seeded config: `target_exam_date=2027-06-05`, `comsa1_date=2027-05-24`, `daily_card_cap=10`, `overdue_pause_threshold=50`, `last_mac_pull_at=''`, `last_mac_overdue_count=0`.
- Existing gates stay green: `.venv/bin/mypy`, `.venv/bin/ruff check src tests scripts`, `.venv/bin/pytest -q`, `node --test tests/js`.
- Dropped features (Anki curation + `oms_anki_agent`, NotebookLM/ExtendLM, Clinical Notebook, Study chat, Study progress pages, Question-bank imports) lose routes, pages, workers and tests. No NUC data comes over (owner, Dec 7), so the mini starts from an empty v43 database that holds only kept tables.
- Kept features: lecture intake + matching + quarantine, slide/doc → PDF, transcript cleaning via configured LLM provider, lecture passes, settings, processes, lecture exam tracker (courses). Quiz Builder, practice questions and all study generation were dropped Dec 6 (see P2).
- Accepted intake formats: `.pptx`, `.ppt`, `.pps`, `.ppsx`, `.docx`, `.doc`, `.odt`, `.rtf`, `.pdf`. Output is always PDF; a PDF input is filed as-is.
- Converters are external processes with a hard timeout, an isolated per-run profile directory, no network, and the existing single-slot admission; a converter failure quarantines the upload with the converter's stderr tail (≤2 KB), never a crash.

## Deliberate deviations from the MVP 1 spec

| Spec | This plan | Why |
| --- | --- | --- |
| Tables `requirement_week`, `question_block`, … | Same columns, `boards_` prefix (`boards_requirement_week`, …) | Shared SQLite DB already has many tables; avoid collisions. |
| Mac scripts call `/api/boards/queue/pull`, `/ack`, `/anking-index/upload` over HTTPS | `oms-hub boards anki-export` and `oms-hub boards anki-pull` call `BoardsService` in-process; no pull/ack/upload HTTP endpoints | Hub and Anki share one machine, so no network auth surface is needed. |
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
4. AnkiConnect drops mid-run → `anki-pull` exits non-zero having marked only the items it finished; the rest stay `approved` and retry next run. → B7 tests.
6. A converter hangs, crashes, or writes a 0-byte/non-PDF file (password-protected deck, corrupt `.ppt`) → upload is quarantined with a readable reason; the worker slot is released; no orphaned `soffice` process remains. → P1 tests.
5. Editing a past week's `min_questions` or undoing a block → compliance recomputes from rows on every request (no cached totals). → B3 test.

---

## Part 0 — Port to the Mac mini

### Task P1: Command-line document converter

**Files:**
- Create: `src/oms_hub/files/cli_converter.py`
- Modify: `src/oms_hub/files/office.py` (POSIX process-group kill in `_terminate_office_process_tree`; neutral error text "Document conversion …" instead of "Microsoft Office …"; accepted suffixes `.ppt .pptx .pps .ppsx .doc .docx .odt .rtf`), `src/oms_hub/config.py` (fields below), `src/oms_hub/app.py` (the three `SerialOfficeConverter(...)` sites pass `worker=office_worker_for(resolved)`), `src/oms_hub/document_processing/lecture_intake.py` (`SUPPORTED_LECTURE_SUFFIXES` adds `.ppt .pps .ppsx .doc .odt`; Office branch covers every Office suffix), `src/oms_hub/document_processing/presentation_render.py` (presentation suffixes `.ppt .pptx .pps .ppsx`)
- Test: `tests/test_cli_converter.py`, update `tests/test_office_converter.py`

**Interfaces:**
- Config: `converter_backend: Literal["soffice", "office2pdf"] = "soffice"`, `soffice_path: Path | None = None` (auto: `/Applications/LibreOffice.app/Contents/MacOS/soffice`, then `shutil.which("soffice")`), `office2pdf_path: Path | None = None` (auto: `shutil.which("office2pdf")`).
- Produces: `office_worker_for(settings: Settings) -> OfficeWorker` — Windows keeps `convert_office_file` (COM); every other platform returns `functools.partial(convert_with_cli, backend=…, soffice=…, office2pdf=…)` (module-level function so the spawn child can pickle it).
- Produces: `convert_with_cli(source: Path, destination: Path, report_pid: OfficeProcessReporter, *, backend: str, soffice: Path | None, office2pdf: Path | None) -> None`.
  - `soffice`: `[soffice, "--headless", "--norestore", "--nologo", "--nodefault", "--nolockcheck", f"-env:UserInstallation={tmp.as_uri()}/profile", "--convert-to", "pdf", "--outdir", str(tmp/"out"), str(source)]`, `start_new_session=True`, `report_pid(proc.pid)`, then move `tmp/out/<stem>.pdf` to `destination` atomically.
  - `office2pdf`: used for `.pptx`/`.docx`; other suffixes fall back to `soffice` if configured, else `OfficeUnavailableError`. Confirm the CLI's input/output flags from its README (`cargo install office2pdf-cli`) and pin them in a test.
  - Output must exist, be >0 bytes, and start with `%PDF-`; otherwise `OfficeConversionError` with the last 2 KB of stderr. Missing binary → `OfficeUnavailableError("No document converter is installed: install LibreOffice or office2pdf")`.

- [ ] **Step 1: Failing tests** using fake converter executables written into `tmp_path` (shell scripts):
  - `test_soffice_command_line_and_isolated_profile` (fake records argv; asserts flags above and a per-run `UserInstallation` under the temp dir).
  - `test_output_is_moved_to_destination_and_validated` (fake writes `%PDF-1.7…` → destination has it).
  - `test_non_pdf_or_empty_output_is_conversion_error_with_stderr_tail` (fake writes `hello`, prints 5 KB to stderr → error text ends with its last 2 KB).
  - `test_missing_binary_is_unavailable`.
  - `test_office2pdf_handles_pptx_and_falls_back_to_soffice_for_ppt`.
  - `test_timeout_kills_the_converter_process_group` (fake `sleep 60` spawning a child; `SerialOfficeConverter(timeout_seconds=1, worker=…)` raises `OfficeTimeoutError`; afterwards neither pid exists).
  - `test_lecture_intake_accepts_legacy_office_formats` (`.ppt`, `.doc`, `.pps`, `.odt` are accepted; `.key` → `ValueError`).
  - `@pytest.mark.mac_converter` `test_real_soffice_converts_a_generated_pptx` (skips unless a real `soffice` exists; generate a 2-slide deck with `python-pptx`, convert, assert PDF page count 2 with `pypdf`). Register the marker in `pyproject.toml`.
- [ ] **Step 2:** `.venv/bin/pytest tests/test_cli_converter.py tests/test_office_converter.py -q` → FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Converter tests (including the real-soffice test on this MacBook, which has LibreOffice) + `tests/v2/test_lecture_intake_formats.py` + `tests/v2/test_lecture_materials.py` green; `mypy`, `ruff` clean.
- [ ] **Step 5: Commit** `feat(files): convert Office documents with command-line converters on macOS`.

### Task P2: Remove dropped features

**Files (delete):** `src/oms_hub/web/anki_routes.py`, `src/oms_hub/web/anki_agent_routes.py`, `src/oms_hub/web/extendlm_routes.py`, `src/oms_hub/web/clinical_notebook_routes.py`, `src/oms_hub/extendlm.py`, `src/oms_hub/extendlm_service.py`, `src/oms_hub/clinical_notebook.py`, `src/oms_hub/clinical_notebook_service.py`, `src/oms_anki_agent/`, `scripts/macos/` (anki-agent installer), templates `anki.html`, `anki_review.html`, `extendlm.html`, `clinical_notebook.html`, `study_chat.html`, `study_progress.html`, `study_topics.html`, `study_review_queue.html`, `question_bank_import.html`, static `anki.js`, `extendlm.js`, `clinical_notebook.js`, `study_chat.js`, `study_chat.css`, and the `anki` package modules not imported by kept code (workers, pipeline, runtime, rehearsal, semantic, apply, index, prompts). Their tests under `tests/anki`, `tests/agent`, `tests/study_chat`, `tests/question_bank` and the matching `tests/v2` and `tests/js` files go too.

**Keep (tables + shared code):** `oms_hub/anki/models.py`, `anki/contracts.py`, `anki/provider_attempts.py`, `anki/sources.py` (`NotebookSummaryParser`) and anything else still imported by `processes.py`, `migrations.py`, `existing_artifact_import.py`, `llm/structured.py`, `document_processing/run_styles.py`. Keep `study_progress/sessions.py` and `study_progress/blocks.py` (practice-question attempts) but drop its page routes. Move `study_chat.routes._owner` and `study_chat.contracts.UuidId` to `src/oms_hub/web/owner.py` and update `published_quiz_exports.py`, `quiz_source_routes.py`, `gpt_export_routes.py`. Remove `AnkiPromptCatalogService` use from `generation_routes.py`. Remove the `pyproject` script `oms-anki-agent` and package entry.

**Quiz and practice-question system (owner decisions, Dec 6):** nothing is generated from lecture slides (no lecture quizzes, outlines or quiz summaries), and the quiz / practice-question tools go entirely: Quiz Builder (Studio), "Add Practice Questions", practice-question extraction and answer generation, quiz import, quiz presets, GPT quiz export, and the NotebookLM and ChatGPT-subscription engines behind them. In practice that is all of `src/oms_hub/study_generation/` except what kept code still reads, plus `web/generation_routes.py`, `studio_routes.py`, `quiz_preset_routes.py`, `quiz_source_routes.py`, `gpt_export_routes.py`, `llm/codex_session.py` and their templates, static files and tests. Shared helpers that kept code imports (`quiz_images.sanitize_quiz_image` from `document_processing/assets.py` and `snapshots.py`; `domain.OutlineRecord` from `existing_artifact_import.py` and `anki/sources.py`; `StudioRepository` from `processes.py`) are moved or kept as small modules, never left dangling. Every table stays, so stored quizzes and outlines are kept in the database. Published-quiz pages go too (owner, Dec 6): `/public/quizzes`, `/public/practice-questions`, `published_quiz_routes.py`, `public_quiz_routes.py`, `published_quiz_exports.py` and all of `study_progress/` (attempt tracking) are removed; their tables stay.

- [ ] **Step 1:** Write `tests/v2/test_dropped_features.py`: each of `/anki`, `/study/chat`, `/study/progress`, `/study/review`, `/question-bank`, `/extendlm`, `/clinical-notebook`, `/studio` and the generation, quiz-preset and quiz-import endpoints return 404; `/lectures`, `/processes`, `/settings`, `/uploads` still 200; app startup starts no Anki worker (no `AnkiCurationWorker` on `app.state`).
- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** Delete and rewire in small commits (one feature per commit); after each, run `.venv/bin/python -c "import oms_hub.app"` and the full suite.
- [ ] **Step 4:** `vulture`-style check without new deps: `grep -rn "from oms_hub.anki" src` lists only kept modules. Full gate green.
- [ ] **Step 5: Commits** `refactor: remove Anki curation`, `… NotebookLM/ExtendLM delivery`, `… Clinical Notebook delivery`, `… study chat`, `… study progress and question-bank pages`, `… quiz and practice-question generation`.

### Task P2b: Schema v43 baseline — retire old data and the old upgrade chain

Owner (Dec 6): "you can also remove the old quizzes and outlines." Today `migrate_database` validates every retired table on each start and imports ~26k lines of Anki, LLM and study-generation code to do it, so P2 deletes everything outside that closure first and P2b removes the rest together with the schema change.

- `LATEST_SCHEMA_VERSION = 43`. Accepted starting points: an empty database (create kept models, seed LLM task assignments and the four default exam-tracker resources, stamp 43), a v42 database (the NUC copy: verified backup `<db>.pre-v43-<UTC>.sqlite` beside it, then `_retire_v43`, then stamp 43), or v43 (validate kept tables only). Any other version, or tables with no schema version, raises `MigrationRefused` ("upgrade this database to schema 42 with the previous Study Hub release first").
- `_retire_v43` runs in one `BEGIN IMMEDIATE` transaction with foreign keys off. It refuses before changing anything if a kept table is missing or an unknown table exists. It drops the 35 `RETIRED_TABLES` (quiz, outline, question-bank, studio, NotebookLM and existing-artifact-import data) first, because their triggers reference `study_revisions`. It then rebuilds `study_revisions` without the `existing_artifact_imports` reference (both stored forms: the `create_all` table constraint and the inline one from the NUC's v21 rebuild) and recreates its indexes. It deletes retired `lecture_steps` and non-ingestion `process_controls` rows, checks dangling references and `PRAGMA foreign_key_check`, and stamps 43. The 28 `UNMAPPED_TABLES` (Anki curation history, chat, runtime and provider settings) stay in the file, unmapped and untouched.
- `study_revisions.import_id` stays as plain historical data. Imported slide PDFs still repair only from `existing-imports/<import_id>/derived-slide.pdf`, with the path pinned and every checksum verified (`imported_derived_archive_matches`), never through Office.
- Every `_upgrade_*` step and validator below v42 is deleted with its tests.
- Tests (`tests/v2/test_schema_v43.py`, schema fixture `tests/fixtures/schema_v42.sql`): a fresh database stamps 43 with only kept tables and the default resources. Kept, retired and unmapped tables partition v42. A v42 fixture with a quiz, an outline, an import audit and an Anki job loses the retired tables and keeps lectures, uploads, revisions, usage, ingestion jobs, the Anki job, indexes, FK check and integrity. A backup is written. Migrating twice is a no-op. v41 is refused unchanged. An unknown table aborts atomically. Both reference forms are stripped. Archive repair and tampered-archive refusal are covered in `test_slide_pipeline_document_shadow.py`.
- Level 1 Hub schema (B1) becomes v44.
- Commit `refactor(db): v43 baseline drops quiz and outline data and the pre-v42 upgrade chain`.

**Superseded (Dec 7):** owner: "those dont need to be moved over from the nuc. Those classes are over." The v42 retirement, its backup, `RETIRED_TABLES`/`UNMAPPED_TABLES`, the `schema_v42.sql` fixture, the imported-slide archive repair and `study_revisions.import_id` are removed. `migrate_database` now accepts only an empty database (created and stamped 43 with the default exam-tracker resources) or one already at v43 (validated: exactly the mapped tables and columns). Any other version, or tables without a schema version, raises `MigrationRefused` ("this Study Hub starts from an empty database"). Commit `refactor(db): the mini Hub starts empty; drop the v42 retirement and NUC import repair`.

### Task P3a: File each lecture in its own OMS-II folder (done Dec 7)

Owner (Dec 7): files live in `/Users/connor/OMS-II` under each class and lecture; after spring syllabi post the folder moves to iCloud, and "we will create new folders for each subject/lecture and that will be where each new cleaned lecture slide and transcript will go."

- `routing.lecture_folder(settings, lecture)` is `<study_root>/<Subject>/Exam N/Lecture NN - Topic`. The slide source (`Lecture NN - Topic.pptx`, or `… - Source.pdf` for a PDF upload), the clean PDF (`Lecture NN - Topic.pdf`) and the transcript (`<Subject> - Lecture NN - Topic - Transcript.txt`) all go there, matching the existing OMS-II folders. The old `Lectures/` and `Transcripts/` subfolders and the dead outline destination are gone.
- `study_root` defaults to `~/OMS-II`. When the folder moves to iCloud, set `OMS_HUB_STUDY_ROOT` to its iCloud Drive path (`~/Library/Mobile Documents/com~apple~CloudDocs/…`).
- The Goodnotes Inbox copy (`<icloud_staging_root>/OMS II Goodnotes Inbox/<Subject>/Exam N/<pdf>`) is unchanged and still required for slides; open owner question whether to keep it once OMS-II itself is in iCloud.
- Tests: `tests/v2/test_lecture_folders.py`.
- **Revised (Dec 7, later):** owner: "only put the cleaned PDF's and cleaned transcripts in the OMS-II folder. We can keep other files elsewhere." The original upload, the raw transcript and the Hub's own copies of the cleaned files stay in the Hub store on the mini (`<data_dir>/artifacts/v2/<kind>/<revision>/`), and every view and download in the Hub is served from there (checksum verified). OMS-II receives only `Lecture NN - Topic.pdf` and `<Subject> - Lecture NN - Topic - Transcript.txt`. The Goodnotes Inbox copy, `icloud_staging_root`, the `icloud_pdf_staged` step, `canonical_source_path` and `icloud_path` are removed (10 progress steps). Commit `3e7c5ed4`.

### Task P3c: Multi-hour lectures (done Dec 7)

Owner (Dec 7): "There were a few lectures last year that were delivered over the course of two hours, so they had two transcripts but only one set of powerpoint slides. I typically would combine these into one folder, but we need to combine these into one lecture in the hub as well."

- `lectures.combined_into_id` (v43 amended) points a later hour at the first hour. The first hour owns the slides and the exam tracker; each hour keeps its tracker row and its own transcript, so re-importing the tracker leaves the link alone. Slides uploaded to a later hour are assigned to the first hour.
- `LectureGroups.combine_next(id)` / `separate_last(id)` (`src/oms_hub/lecture_groups.py`) link the next lecture number in the same subject and exam, or unlink the last hour. They refuse while a lecture is processing or has a replacement awaiting review, when the next lecture already has slides, or when it belongs to another group. Filed OMS-II copies move (verified copy, then the old copy is deleted only if unchanged; an emptied lecture folder is removed).
- One OMS-II folder, named like last year's: `Lecture 22 & 23 - Chronic Kidney Disease I & II`, holding `Lecture 22 & 23 - Chronic Kidney Disease I & II.pdf` and each hour's transcript under its own lecture number.
- Web: a later hour's page redirects (303) to the first hour's page, which shows one slides panel, one transcript panel per hour and a "Multi-hour lecture" card with "Combine with Lecture N" / "Separate Lecture N" (CSRF-protected POSTs). The dashboard, lecture list, previous/next navigation and exam tracker show the combined lecture once.
- Tests: `tests/v2/test_combined_lectures.py`. Commit `a5ea5665`.

### Task P3: macOS runtime (done Dec 7)

**Files:**
- Modify: `src/oms_hub/config.py` (`data_dir = ~/Library/Application Support/OMSStudyHub`, `database_url` beneath it; `study_root` already defaults to `~/OMS-II`, P3a), `.env.example` (rewrite for the mini: it still lists removed Windows, Codex, Anki and Voyage settings)
- Create: `deploy/macos/com.omsstudy.hub.plist` (LaunchAgent: `oms-hub serve`, `KeepAlive`, logs under the data dir), `deploy/macos/cloudflared-config.example.yml`, `docs/operations/mac-mini-hub-migration.md`
- Delete: the Windows install, start and deploy scripts under `scripts/` and `oms_hub.task_scheduler_evidence`
- Test: `tests/test_macos_runtime.py`

No NUC data import (owner, Dec 7): the mini starts with an empty database.

- [ ] **Step 1: Failing tests:** `test_macos_defaults_live_under_application_support` (`HOME` monkeypatched); `test_keyring_secret_store_round_trips_with_fake_backend`; `test_launch_agent_plist_is_valid` (`plistlib.loads`, `ProgramArguments[-1] == "serve"`).
- [ ] **Step 2–3:** Implement → green.
- [ ] **Step 4:** Migration doc: install `uv`, LibreOffice (`brew install --cask libreoffice`), optional `cargo install office2pdf-cli`, `cloudflared`; create venv; start on an empty database; `oms-hub prompt-import <Obsidian prompt>`; import the spring exam tracker; confirm the OpenAI key in the Keychain; move the Cloudflare tunnel hostname from the NUC to the mini; acceptance (upload a `.ppt`, `.pptx`, `.docx`, `.pdf`; clean a transcript; both land in `OMS-II/<Subject>/Exam N/Lecture NN - Topic/`; open a lecture and update its exam tracker); rollback (the NUC stays untouched until acceptance passes).
- [x] **Step 5: Commit** `feat(runtime): add macOS defaults and LaunchAgent` (`0d7426a5`).

**As built:** `data_dir` defaults to `~/Library/Application Support/OMSStudyHub` (from `HOME`, `~` expanded); an empty `database_url` means `<data_dir>/hub.db`. `deploy/macos/com.omsstudy.hub.plist` is a template (`@HUB_ROOT@`, `@HOME@`) that `deploy/macos/install-launch-agent.sh` renders into `~/Library/LaunchAgents` and bootstraps; launchd output goes to `~/Library/Logs/OMSStudyHub/`. The Windows F28 controlled restart (`controlled_restart.py`) went with the Windows scripts, since launchd `KeepAlive` restarts the Hub; `serve` is a plain `uvicorn.run`. Also removed: the NUC deploy and Windows release builders, the Codex Windows runtime patches and probe. `tests/conftest.py` gives every test its own `HOME`, so no test can write into the real `~/OMS-II` or Application Support. The migration doc moves the existing dashboard-managed tunnel by stopping the NUC connector and installing the same tunnel token on the mini (route `http://127.0.0.1:8787` unchanged). Not run on the mini: installing tools, the LaunchAgent and the tunnel move wait for the owner.

### Task P1b: Normalize legacy formats to PDF at upload

Inject the `SerialOfficeConverter` into upload staging (`src/oms_hub/ingestion/staging.py`). On admission, `.ppt`, `.pps`, `.ppsx`, `.doc` and `.odt` are converted to PDF; the PDF becomes the staged source, named `<original stem>.pdf`, and the original file name is recorded for display. `.pptx`, `.docx` and `.pdf` keep their current paths. `SUPPORTED_LECTURE_SUFFIXES` adds the five legacy suffixes, with an OLE2 (`D0 CF 11 E0`) header check for `.ppt`, `.pps` and `.doc` and a zip `mimetype` check for `.odt`. Tests: each legacy suffix lands as a staged PDF; a converter failure is `UploadRejected` with the converter's reason; `.key` is rejected. Commit `feat(ingestion): accept legacy Office formats by converting at upload`.

### Task P4: Simplified Settings (owner request, Dec 6)

Settings keeps exactly these: **OpenAI API key** (one slot, stored in the Keychain, plus a model field with a default), **Transcript cleaning prompt** (one textarea stored in the database; replaces the Obsidian file path and fingerprint gate; edits are versioned so a cleaned transcript records which prompt version produced it), **Lecture exam tracker** (import, unchanged).

Removed from Settings and from the code behind them: the ChatGPT subscription connection (Codex), the Gemini, Anthropic and OpenRouter providers, Voyage embeddings, Clinical Notebook and ExtendLM upload slots, Task Assignments (every LLM task routes to OpenAI with the configured model), Prompt Files and Anki AI prompts, and Runtime & Remote Access (the Cloudflare Access JWT check stays, configured through `.env` only).

**Owner decisions (Dec 6):** nothing is generated from lecture slides, and the quiz / practice-question tools are removed (P2). The OpenAI key therefore serves transcript cleaning only.

**As built (Dec 7):**
- Prompt: `TranscriptPromptStore` (`transcripts/prompt.py`) over the new `transcript_prompt_versions` table (id, text, sha256, created_at). Saving normalizes line endings, rejects blank or >64 KB text, and skips unchanged text. The newest version cleans new transcripts; revisions keep recording `prompt_sha256`. With no saved prompt, transcripts stop at needs-review ("Save a transcript cleaning prompt in Settings…") without a paid call. `oms-hub prompt-import FILE` loads the NUC's Obsidian prompt as a version; `prompt-init` and `prompt-fingerprint` and the `OMS_HUB_TRANSCRIPT_PROMPT_PATH`/`_SHA256` settings are gone.
- OpenAI: `LLMService(settings, secrets, provider)` with `clean`, `test_connection`, `list_models`, `save_credential` and `credential_configured`; the key (`openai-api-key`) and model are read per call. Routes: `POST /settings/openai/{credential,model,test}`, `GET /api/settings/openai/models`, `POST /settings/transcript-prompt`. Structured generation (`generate_text`, `GenerationOptions`, schema normalization) went with its last caller.
- Removed: Gemini, Anthropic, OpenRouter and Codex modules, the Codex probes and the Anki agent's macOS installer, `LLMTask` and task assignments, and the Anki, Voyage and Codex settings. Every transcript job cleans through OpenAI.
- Schema v43 (still unreleased) adds `transcript_prompt_versions` and drops the task-assignment and prompt-path models. (The v42 retirement steps added here went with the whole retirement on Dec 7; see P2b.)

---

## Part A — New shell

### Task A1: Sidebar shell, tokens, and navigation contract (done Dec 7)

**Files:**
- Create: `src/oms_hub/web/static/shell.css` (preview `:root` tokens, sidebar, topbar, card/card-white/card-ai, btn-primary/btn-outline, status-tag, pill, responsive rules — from `docs/design/study-hub-redesign-preview.html` lines 8–1045, excluding `l1-*` rules, which go to `boards.css` in B8)
- Modify: `src/oms_hub/web/templates/base.html` (whole file), `src/oms_hub/web/static/study_hub_shell.js` (sidebar toggle + Level 1 subnav expand state)
- Create: `tests/v2/test_shell_redesign.py`
- Modify: `tests/v2/test_ui_design_standard.py` (replace shell-level tests at lines 21–99 and 418–505 with the new contract; keep page-level tests that still hold), plus any assertion of removed nav text in `test_quiz_builder_routes.py`, `test_lecture_generation_ui.py`, `test_anydoc_release.py`

**Interfaces:**
- Produces: Jinja blocks `page_title`, `page_subtitle`, `topbar_actions`, `content`, `scripts`; nav item `data-nav="level1"` with subnav `#l1Subnav`.

- [ ] **Step 1: Write failing tests** in `tests/v2/test_shell_redesign.py`, rendering through `create_app` on the local host (fixture pattern from `tests/v2/test_agent_access.py`):
  - `test_sidebar_lists_exactly_the_approved_destinations`: hrefs in `<nav aria-label="Primary navigation">` == `["/", "/lectures", "/boards", "/settings"]` (Practice Questions removed with the quiz tools, Dec 6).
  - `test_level1_subnav_lists_mvp1_pages_and_marks_mvp2_pages_unavailable`: subnav hrefs `["/boards", "/boards/log", "/boards/queue", "/boards/plan"]`; "Strengths & Blueprint" and "Assessments & Clearance" are `<span aria-disabled="true">` containing "MVP 2".
  - `test_removed_destinations_are_not_linked_from_shell`: none of `href="/anki"`, `"/studio"`, `"/study/chat"`, `"/study/progress"`, `"/question-bank"`, `"/quarantine"`, `"/processes"`, `"/review"` in the shell markup.
  - `test_active_destination_has_aria_current`: `/lectures/<id>` → Lectures active; `/boards/log` → Level 1 head and "Block Logger & Review" active.
  - `test_shell_loads_shell_css_before_legacy_css_with_one_version`.
- [ ] **Step 2:** `.venv/bin/pytest tests/v2/test_shell_redesign.py -q` → FAIL.
- [ ] **Step 3:** Rewrite `base.html` to the preview's `.app` grid (232 px sidebar + main): brand, sidebar search (opens the existing command palette), nav as above, footer, topbar with `page_title`/`page_subtitle`. Command palette lists the five destinations + "Unmatched uploads & processes" (`/processes`) + "Upload materials" (`/uploads`). Below 900 px the sidebar becomes the existing `mobile-navigation` dialog. Keep the confirmation dialog and toast region unchanged. Link `shell.css` after `tokens.css`, before `study-hub.css`.
- [ ] **Step 4:** New tests green; run full suite and update the listed legacy tests to the new contract. All green, plus `node --test tests/js`.
- [ ] **Step 5:** Browser check (temp data dir, `oms-hub serve`): `/`, `/lectures`, `/settings` at 1280 px and 375 px; sidebar renders; no horizontal overflow.
- [ ] **Step 6: Commit** `feat(shell): adopt redesign sidebar and navigation`.

### Task A2: Dashboard and Lectures entry point (done Dec 7)

**Files:**
- Modify: `src/oms_hub/web/templates/home.html`, `src/oms_hub/web/templates/dashboard.html` (library header actions)
- Test: `tests/v2/test_shell_redesign.py`

- [ ] **Step 1: Failing tests:**
  - `test_dashboard_has_redesign_cards`: `/` contains "Upload lecture materials", "Recent lectures", "Level 1 Hub" and no "Practice questions"; Level 1 card links `/boards`.
  - `test_lecture_library_links_unmatched_and_processes`: `/lectures` has "Unmatched uploads & processes" → `/processes`.
- [ ] **Step 2:** Run → FAIL. **Step 3:** Implement with existing `_dashboard_context`; Level 1 card is static until B8. **Step 4:** Full suite green.
- [x] **Step 5: Commit** — A1 and A2 landed together in `efa07ba4` (`feat(shell): adopt redesign sidebar, dashboard and lectures entry point`).

**As built (A1 + A2):**
- `shell.css` holds the preview tokens, sidebar, topbar, buttons and the sidebar's Level 1 subnav (`l1-nav-head`, `l1-chevron`, `l1-subnav`; the only `l1-*` rules taken now, because the shell needs them). The preview's page components (`card`, `card-white`, `card-ai`, `file-row`, `status-tag`, `dropzone`, …) are scoped under `.hub`, because `.card`, `.empty-state`, `.lecture-title` and others already style the unrestyled pages; Part C pages opt in with `<div class="hub">`.
- `base.html`: sections are Dashboard (`/`), Lectures (`/lectures`, `/uploads`, `/processes`, `/quarantine`, `/review`, `/artifacts`), Level 1 Hub (`/boards*`) and Settings. The Level 1 head link carries `aria-current="true"`; the current subpage carries `aria-current="page"`. The subnav is open on `/boards*`; elsewhere `study_hub_shell.js` (`initializeLevel1Nav`) restores the owner's last choice from `localStorage` (`study-hub:level1-nav`). The topbar shows `page_title` as the page's `<h1>`; a page that does not set it keeps its own `<h1>`, and the topbar shows the section name as plain text. The default `topbar_actions` is "Upload materials". The sidebar search is a button that opens the command palette.
- `/boards`, `/boards/log`, `/boards/queue` and `/boards/plan` render `boards_placeholder.html` (what each page will hold) so the new nav never 404s; B8 replaces the route. Other `/boards/*` paths are 404.
- Processes links to `/quarantine` ("Unmatched uploads") until Part C merges the two pages.
- Dashboard: Upload lecture materials (links `/uploads`), Recent lectures (up to five lectures with the latest materials activity, from `lecture_steps.updated_at`; the "resume last-opened lecture" link stays in its footer), and the Level 1 Hub card (`/boards`).
- Browser check (temp data dir) at 1280 px and 375 px on `/`, `/lectures`, `/boards/log` and `/settings`: no horizontal overflow; the mobile menu opens the navigation dialog.

---

## Part B — Level 1 Hub MVP 1

### Task B1: Schema v44, models, and seed (done Dec 7)

**Files:**
- Create: `src/oms_hub/boards/__init__.py`, `src/oms_hub/boards/models.py`, `src/oms_hub/boards/seed.py`
- Modify: `src/oms_hub/migrations.py` (`LATEST_SCHEMA_VERSION = 44`; import `oms_hub.boards.models`; the fresh-database path creates and seeds the boards tables; a v43 database, which the mini may already hold by then, gets one v43→v44 step that creates them and calls `seed_boards(database)`; `_validate_current` already checks every mapped table on each start)
- Test: `tests/boards/__init__.py`, `tests/boards/test_schema.py`

**Interfaces:**
- Produces (on `oms_hub.models.Base`): `RequirementWeekModel`, `QuestionBlockModel`, `MissedQuestionModel`, `AnkingQidIndexModel`, `AnkiQueueItemModel`, `BoardsConfigModel` (`boards_schedule_config`), `SchoolEventModel` (`boards_school_event_snapshot`). Columns per spec §3 plus the deviations table; `RequirementWeekModel` adds `end_date TEXT NOT NULL`; `QuestionBlockModel` adds `review_status`, `counts_toward_dosys`, `deleted_at TEXT NULL`, `updated_at TEXT NOT NULL`; index on `(week_id, deleted_at)`.
- Produces: `seed_boards(database: Database) -> None` (idempotent `INSERT … ON CONFLICT DO NOTHING`; never overwrites edited rows); `PROVISIONAL_WEEKS: tuple[WeekSeed, ...]`; `DEFAULT_CONFIG: Mapping[str, str]`.

- [ ] **Step 1: Failing tests:**
  - `test_fresh_database_seeds_fifteen_provisional_weeks`: week 1 = (`2027-W01`, 1, `2027-01-05`, end `2027-01-10`, deadline `2027-01-10T23:59:00-05:00`, 40, `untimed`); week 6 = 80 `timed`; week 11 = 120; week 15 start `2027-04-12`; all `provisional`.
  - `test_fresh_database_seeds_default_config` (Global Constraints values).
  - `test_v43_database_upgrades_to_v44_and_seeds` (migrate, set version 43, drop `boards_*` tables, migrate again).
  - `test_migrate_is_idempotent_and_preserves_edits` (week 3 min → 60, migrate → still 60).
  - `test_constraints_reject_bad_rows`: provider `amboss`, `correct > attempted`, duplicate `(block_id, raw_qid)` → `IntegrityError`.
- [ ] **Step 2:** `.venv/bin/pytest tests/boards/test_schema.py -q` → FAIL.
- [ ] **Step 3:** Implement models, seed, migration wiring.
- [ ] **Step 4:** Boards tests + `tests/v2/test_baseline_smoke.py` + `tests/test_sqlite_backup.py` green; `mypy`, `ruff` clean.
- [ ] **Step 5: Commit** `feat(boards): add Level 1 schema v44 with provisional DOSYS seed`.

### Task B2: Eastern-time helpers and compliance math (done Dec 7)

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

### Task B3: Block ledger service and API (done Dec 7)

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

### Task B4: Missed-QID paste, tagging, and AnKing lookup (done Dec 7)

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

### Task B5: Queue approval cap, Today summary, settings, events, export (done Dec 7)

**Files:**
- Modify: `src/oms_hub/boards/service.py`, `schemas.py`, `routes.py`
- Test: `tests/boards/test_queue_today_api.py`

**Interfaces:**
- Routes: `GET /api/boards/queue` (pending grouped by `missed_q_id`, excluding soft-deleted blocks; plus `approved_today_count`, `daily_card_cap`, `overdue_paused`, `last_mac_pull_at`, `last_mac_overdue_count`); `POST /api/boards/queue/approve` (`{approve_ids, skip_ids}`; if `approved_today + len(approve_ids) > cap` → 409 `{detail, remaining_today}` and nothing changes); `GET /api/boards/today`; `GET|PATCH /api/boards/settings` (`target_exam_date`, `comsa1_date`, `daily_card_cap` 0..100, `overdue_pause_threshold` 0..10000); `GET|POST /api/boards/events`, `PATCH|DELETE /api/boards/events/{external_id}` (`manual:<uuid4>`); `GET /api/boards/export?format=json|csv` (JSON keyed by table, or zip of one CSV per table; `study-hub-boards-YYYYMMDD.{json,zip}`).
- `today`: `{countdowns: {comsa1: {date, days}, target_exam: {date, days}}, current_week: WeekComplianceOut | null, today_capacity: "light"|"normal"|"heavy"|"exam", next_exam: {title, event_date, days} | null, queue_summary: {pending, approved_today, cap, overdue_paused, last_mac_pull_at}, next_block_hint: {remaining_questions, required_mode} | null}`; days are ET calendar days.

- [ ] **Step 1: Failing tests:** `test_cap_rejects_whole_request_when_it_would_exceed` (8 + 3 → 409, remaining 2, nothing approved); `test_cap_resets_at_eastern_midnight` (23:30 ET → 00:30 ET next day); `test_overdue_paused_when_last_count_meets_threshold` (50/50 true, 49 false); `test_today_countdowns_and_current_week` (expected days computed with `date` arithmetic in the test); `test_today_capacity_uses_manual_event`; `test_settings_patch_validates_ranges`; `test_export_json_contains_every_boards_table`; `test_export_csv_zip_has_one_file_per_table`.
- [ ] **Step 2–4:** FAIL → implement → green.
- [ ] **Step 5: Commit** `feat(boards): add capped queue approval, today summary, settings, export`.

### Task B6: (removed in revision 2 — hub and Anki share the Mac mini, so no agent endpoints)

### Task B7: Local Anki sync commands (done Dec 7)

**Files:**
- Create: `src/oms_hub/boards/anki_sync.py`, `deploy/macos/com.omsstudy.boards-pull.plist` (every 15 min), `deploy/macos/com.omsstudy.boards-export.plist` (monthly), `tests/fixtures/anking_qid_tags.json`
- Modify: `src/oms_hub/cli.py` (subcommands `boards anki-export`, `boards anki-pull`), `src/oms_hub/boards/service.py` (`record_pull_result(...)`, `upsert_anking_index(rows)`)
- Test: `tests/boards/test_anki_sync.py` (fake AnkiConnect via `respx`)

**Interfaces:**
- `SafeAnkiConnect(url="http://127.0.0.1:8765")` — `invoke(action, **params)` raises `ValueError` before any HTTP for actions outside `version`, `findNotes`, `notesInfo`, `findCards`, `areSuspended`, `unsuspend`.
- `parse_anking_qid_tag(tag: str) -> tuple[Literal["truelearn","uworld"], str] | None`.
- `export_anking_index(service: BoardsService, anki: SafeAnkiConnect, today: date) -> int` (rows upserted; `notesInfo` in batches of 500).
- `pull_approved_queue(service: BoardsService, anki: SafeAnkiConnect) -> PullResult` (`synced`, `already_active`, `failed`, `paused: bool`, `overdue_count`); CLI exit 0 when done or Anki closed, 1 on error after partial work.
- `BoardsService.record_pull_result(synced_ids, already_active_ids, failed: list[tuple[str, str]], overdue_count: int) -> None` sets statuses, `synced_at`, `sync_error`, `last_mac_pull_at`, `last_mac_overdue_count`.

- [ ] **Step 1: Confirm real tag shapes (read-only).** Use the Anki MCP `getTags`; record three real UWorld and three COMBANK/TrueLearn leaf-tag examples in `tests/fixtures/anking_qid_tags.json`. No Anki writes.
- [ ] **Step 2: Failing tests:** `test_parse_anking_qid_tag_fixture`; `test_export_batches_notesinfo_by_500`; `test_pull_exits_zero_when_anki_closed`; `test_pull_pauses_when_overdue_meets_threshold` (no `unsuspend`; overdue count recorded); `test_pull_marks_already_active_and_unsuspends_suspended`; `test_pull_records_only_processed_items_when_anki_drops_midway`; `test_safe_anki_refuses_disallowed_actions` (`forgetCards`, `setEaseFactors`, `setDueDate`).
- [ ] **Step 3–4:** Implement → green.
- [ ] **Step 5: Commit** `feat(boards): add local AnkiConnect export and capped unsuspend commands`.

### Task B8: Level 1 pages (done Dec 7)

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

### Task B9: Rollout guide (written Dec 7; not executed without owner approval)

**Files:**
- Create: `docs/operations/level1-hub-rollout.md`
- Modify: `README.md` (Mac mini is the host; one paragraph + link), `docs/future-implementation-ideas.md` (link the board-prep entry to this plan)

Guide contents: back up the mini's SQLite DB; deploy the branch; first start runs migration v43; install Anki + AnkiConnect on the mini; `launchctl bootstrap gui/$UID` both boards plists; acceptance checklist mapped 1:1 to spec §8; rollback (previous revision + DB restore).

- [ ] **Step 1:** Write the guide. **Step 2:** Full gate (`mypy`, `ruff`, `pytest -q`, `node --test tests/js`). **Step 3: Commit** `docs(boards): add Level 1 Hub rollout guide`.

**As built (Part B, Dec 7):** commits `54b14ff1` (B1), `90c60522` (B2), `a9fdff51` (B3), `e6d33b7f` (B4), `7757d54e` (B5), `34116c26` (B7), `c53edc6f` (B8), `f66f1394` (B9).
- Beyond the deviations table: changing a week's end date without a deadline sets the deadline to that day at 23:59 ET, and blocks are reassigned to the weeks their ET dates now fall in; a week may not overlap another. `BoardsService.find_block` backs the Log page's `?block=` review view. `system_tag` is a fixed list of 14 (the preview's options; the spec gives examples only), and `discipline_tag`, `error_type` and `error_subtype` are fixed lists too.
- AnKing tags were checked against the owner's collection on Dec 7 (read-only `getTags` and a dry-run export that wrote nothing; 57,017 tags). Level 1 UWorld QIDs are `#AK_Step1_v12::#UWorld::Step::N` (4,053) and `::COMLEX::N` (3,567), with no numbers shared between the two. Two fixes followed: `#UWSA1`–`#UWSA3` self-assessment tags were being read as QIDs, and Step 2 and Step 3 UWorld tags on the same notes were indexed too, though 41 Step 2 QIDs reuse Step 1 numbers. UWorld now counts only under `#AK_Step1_v12`, and a `#`-prefixed leaf is never a QID. **There are no Level 1 COMBANK/TrueLearn QID tags in AnKing** (Step 1 `#COMBANK` holds only `Assessment_2`); the only TrueLearn QIDs are Step 2 COMBANK (247) and COMAT (258), which look like one numbering and are kept. So missed TrueLearn QIDs will usually show "No AnKing match". The dry-run export read 9,634 notes in 3.8 s and gave 24,690 rows (8,028 distinct QIDs). The fixture is now real tags, `"confirmed_against_collection": true`.
- `oms-hub boards anki-export` with Anki closed prints one line and exits 1, index unchanged. The monthly 04:00 run will often find Anki closed, so the guide says to run it by hand after AnKing updates.
- Pages: server-rendered (`boards_today.html`, `boards_log.html`, `boards_queue.html`, `boards_plan.html`, shared `boards_macros.html`), styled by `boards.css` (the preview's `l1-*` rules minus MVP 2, plus `.l1-page` overrides for `app.css`'s global `button` rule). `boards.js` saves through the JSON API, then reloads; a reload to the same URL with only a new `#hash` goes through `navigate()`, because the browser treats that as an in-page jump. Plan week rows are `<form id>` with inputs joined by `form=`, read through `form.elements`.
- Browser check on a throwaway server at 375 px and 1280 px: a 40 Q TrueLearn block in four interactions; double-click Save → one row; 10 QIDs on a 9-miss block → 422 with the reason shown; 9 QIDs with three seeded matches → three queue cards; approve two → "2 / 10"; the week turns Met once the video is marked. Fixed along the way: the Plan row Save, button styles, the hash-only reload, the weekly-video switch (squashed by `.l1-check input`) and the TrueLearn column width.
- Gate at `f66f1394`: 618 pytest passed, 2 skipped; 112 JS tests; ruff, mypy and the dead-code scan clean. Nothing is deployed to the mini.

---

## Part C — Page restyle (started Dec 7)

Owner (Dec 7): "continue with implementation" after Part B. Goal: every remaining page uses the redesign (`docs/design/study-hub-redesign-preview.html`): the topbar carries the page title, content sits in `.hub` cards, and Unmatched uploads, Processes and Review become one page.

**Rules for every task**
- Keep every `data-*` hook and every class a script or test reads (`dashboard.js`, `lecture.js`, `lecture_materials.js`, `processes.js`, `quarantine.js`, `settings.js`, `uploads.js`, `lecture_picker.js`). Grep the page's scripts and `tests/` before removing a class.
- Page titles move into `{% block page_title %}` / `{% block page_subtitle %}`; the in-page `sh-header` block goes.
- No behaviour changes except the page merge in C4. Nothing for the dropped features (quizzes, Clinical Notebook delivery, practice questions) comes back from the preview.
- Each task: affected `tests/v2` and `tests/js` green, then a browser look at 375 px and 1280 px on a throwaway server, then commit. Bump `shell_asset_version` when CSS changes.

### Task C1: Old components take the new look

The pages still use `sh-btn`, `sh-card`, `sh-input`, `sh-select`, `sh-pill` and `sh-dot` from `study-hub.css`. Add a bridge in `shell.css` (scoped to `.main`) so they render like the preview: `sh-btn--primary` = `btn-primary`, `sh-btn--secondary` = `btn-outline`, `sh-card` = `card-white` (24 px radius, `--line` border), inputs and selects as the preview's `.field` controls, `sh-pill--ok/info/warn/err` as `status-tag` tones. Add the preview's page components to `.hub`: `page-intro`, `section-label`, `mini-stats`/`metric`, `course-panel`, `exam-heading`, `artifact-flags`, `lecture-breadcrumb`, `setting-line`, `field`, `form-grid`, `action-row`, `filters`/`filter-pill`, `pass-summary`/`pass-count`/`progress-bar`. Test: `test_shell_css_bridges_old_components` (the bridge selectors exist in `shell.css`).

### Task C2: Lecture library (`/lectures`, `dashboard.html`)

`.hub`; `mini-stats` (lectures, materials ready, needing attention); one `card-white` "Courses" with the search field in its header; each course a disclosure panel styled as `course-panel`, exams as `exam-heading` rows (link to the exam overview), lectures as `file-row`s with `artifact-flags` (Slides / Transcript) and a `status-tag`. Keep `course-group`, `course-toggle`, `exam-group`, `exam-toggle`, `data-disclosure`, `data-lecture-row`, `data-search-text`, `data-lecture-search`. The topbar button becomes "Uploads & processing" with a count of items needing a decision. Tests: existing library tests plus `test_library_shows_material_counts`.

### Task C3: Lecture page (`/lectures/{id}`)

`.hub` with `lecture-breadcrumb` (Lectures / course / Exam N, previous / next lecture); `workspace-grid`: left stack = the material panels, replacement notices and the multi-hour card; right stack = pass tracker card (`pass-summary` count, `progress-bar`, the existing ledger rows), processing checklist, "Edit lecture details" (`form-grid`). Material panels keep their markup and hooks; only their container and look change.

### Task C4: One "Uploads & processing" page (`/processes`)

`/processes` renders, in order: **Needs a decision** (replacements to approve, unmatched uploads with the lecture picker and Delete, tracker import issues, lecture steps that failed or need review) and **Processes** (the current live list, filters and controls). Each section has an id (`#replacements`, `#unmatched`, `#import-issues`, `#lecture-steps`, `#processes`). `GET /quarantine` and `GET /review` redirect 303 to `/processes#unmatched` and `/processes#replacements` (query strings kept); the POST routes stay where they are and redirect back to the matching anchor. Links to `/review` and `/quarantine` in templates (dashboard notice, lecture page replacement notice, command palette) point at the new anchors. Tests: `test_quarantine_and_review_redirect_to_processes`, `test_processes_page_lists_decisions_before_processes`, existing quarantine, review and process tests updated to the new URL.

### Task C5: Settings, uploads, exam overview, tracker preview, transcript view

Topbar titles; `.hub` cards. Settings: three `card-white` sections (OpenAI, Transcript cleaning prompt, Lecture exam tracker) with `setting-line` rows; the existing controls and `settings.js` hooks stay. Uploads, exam overview (`exam_passes.html`), tracker preview and `artifact_text.html`: same treatment, no behaviour change.

### Task C6: Remove what the restyle leaves unused

Delete `study-hub.css` and `app.css` rules no template or script uses any more (grep each selector across `templates/`, `static/*.js` and `tests/`), and the in-page header styles. Record the remaining code for dropped features (kept tables and modules from P2) as an owner question rather than deleting it.

### Part C as built (Dec 7)

Commits on `level1`: C1 `29d92749`, C2 `226da16f`, C3 `db3cc3f1`, C4 `815d5ea5`, C5 `b0ff8aba`, C6 `51b97d61` and `eaba5494`.

- **C1:** the bridge lives at the end of `shell.css` (`/* ---- Part C:`): study-hub tokens are re-pointed inside `.main`, and `.main .sh-*` rules give old components the preview's look.
- **C2:** the library topbar button is "Uploads & processing" with a count of items needing a decision (`attention_count` = lecture steps needing review + unmatched uploads + proposed replacements).
- **C3:** the lecture title is the topbar title. The pass tracker gained a progress bar (`data-pass-progress`) that `lecture.js` updates when a pass is ticked.
- **C4:** `quarantine.html` and `review.html` are deleted. `/processes` builds its context from `review_context()` (`routes.py`) and `unmatched_context()` (`quarantine_routes.py`). The "Needs a decision" card shows each group (`#replacements`, `#unmatched`, `#import-issues`, `#lecture-steps`) only when it has items; otherwise it shows "Nothing needs a decision." `GET /quarantine` and `GET /review` return 303 to the anchors. Upload sizes use `filesizeformat`.
- **C5:** settings keeps its three disclosures (now `card-white`) rather than `setting-line` rows; the controls and `settings.js` hooks are unchanged. Tracker preview uses `mini-stats`; its ambiguous-row copy now points at Import issues on Uploads & processing.
- **C6:** `app.css` went from 2,708 to 1,068 lines and `study-hub.css` from 693 to 433. A selector was removed only if one of its classes appears in no template, script, Python module or test (dynamically built prefixes such as `status-` count as used); `.lecture-quiz-panel`, `.pipeline-card` and `.sh-title`, which only absence assertions mention, went too, with the `--quiz-*`, `--correct`, `--incorrect` and `--highlight` tokens. Computed styles of every element matched old vs new on all pages at 1280 px and on six pages at 375 px. `shell.css` was not pruned.
- Gates after C6: 633 passed, 2 skipped; 113 JS tests; ruff and mypy clean.

## Later plans (not in this document)

- **MVP 2** (`docs/specs/level1/mvp_2_…`, due Feb 25, 2027) and **MVP 3** (`docs/specs/level1/mvp_3_…`, due Apr 5, 2027) get their own plans after MVP 1 ships.

## Open questions for the owner (defaults in use until answered)

1. Should UWorld and AMBOSS blocks count toward DOSYS 790? (AMBOSS was added as a third bank on Dec 8.) Default: yes (spec counts them toward totals and the ≥50 % TrueLearn share); the checkbox can exclude any block.
2. The real DOSYS 790 week table once the syllabus is published (week 15 placement especially).
3. Multi-hour lectures are combined by hand from the lecture page (no automatic detection from the tracker). Default: manual.
4. Leftovers from the dropped features (C6). No dropped-feature tables remain (the mini starts from an empty database), and no module is unreachable from `app`, `cli` and `db`. What is left: the `IngestionWorker.on_filed` hook and its "Optional NotebookLM queue stopped" warning (`src/oms_hub/ingestion/worker.py`; nothing in `src` sets it, one test in `tests/v2/test_processes.py` uses it); the operations docs `quiz-builder.md`, `notebook-delivery.md` and its two Oct 8 records, `gpt-study-platform.md`, `codex-session-contract.md` and `a0-rehearsal-offline-runtime.md`; and the default pass resources "Lecture outline" and "Practice questions" (labels for how a pass was studied, not features). **Answered Dec 8:** the owner removed all three. The hook and its warning are gone (the test now checks only that a pause during processing holds the job); the seven operations-doc files (six docs plus the two Oct 8 records, counting notebook delivery once) are deleted; a new database offers only "Lecture" and "Anki", and "Other → Add & use" still adds custom resources.
