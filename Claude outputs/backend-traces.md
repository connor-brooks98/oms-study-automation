# Backend traces — subagent reports (condensed), main @ ccbd4064

Three read-only code-trace subagents worked on a clean clone. None of them modified any repository file. The lead reviewer checked the load-bearing claims and marks each one:

- **verified** — re-checked by the lead in source, the fixture or production
- **fixture** — reproduced in the disposable fixture
- **source** — read from source only

Paths are relative to `src/oms_hub/`.

## T1 — Processes, jobs and recovery

**Families collected.** `processes.py:31-38` `_MODELS`: ingestion, generation, studio, source, anki, bank. Not included: ExtendLM uploads (JSON files, `extendlm_service.py:418,429`) and Anki agent commands.

**Attention rule.**
- `_FINISHED` (`processes.py:39-55`) marks failed, needs_review, awaiting_* and ready_for_review as terminal states.
- `list()` keeps every state outside complete, ready, attached, discarded, deleted, canceled and removed as "ongoing", with no limit (`:156-173`).
- The JS treats `!complete.has(state)` as active (`web/static/processes.js:3,7`).

**Held NotebookLM sources** *(verified)*
- `LectureNotebookSync.__call__` (`study_generation/notebook_sync.py:13-21`) calls `enqueue_lecture_upload(connected=False)`, which creates `state=needs_review`, `diagnostic_source=notebook_upload_unavailable` and the "held" text (`study_generation/studio_repository.py:219-228`).
- Nothing releases the row:
  - PENDING is written only at creation (`:221`) and on retry (`:965`).
  - The uuid5 id (`:203-218`) makes re-enqueueing with `connected=True` return the same held row (fixture repro).
  - `claim_next` claims only PENDING (`:338-355`).
- Remove writes only `process_controls` (requested_action=remove, hidden_at). It can't be undone from the UI, and filed materials are untouched *(fixture)*.
- Reconciling and deleting operations still run (`:409-410`; `test_source_hold_fences_queued_operations_but_never_reconciliation`).

**Lecture scope** *(verified on production: 46 null)*
- `StudioSourceModel` has no `lecture_id` (`models.py:446-476`), so `_card` sets `lecture_id` to None (`processes.py:229`), and `processes.js:6` compares `String(null)`.
- The text "#132" is the raw query parameter (`processes.js:57`). "143 processes" counts the list before filtering (`:86`).
- "legacy_api" is `stage=row.action` plus the default backend (`processes.py:241`).

**Open details** (`processes.py:233-286`)

| Family | Destination |
|---|---|
| ingestion | `/lectures/{id}`, or `/quarantine` |
| generation | `/lectures/{id}` |
| studio (GPT) | `/lectures/gpt-runs/{id}` |
| studio (legacy) | `/studio/runs/{id}/review` |
| anki | `/anki/jobs/{id}` |
| bank | `/question-bank/imports/{id}` |
| source | `/studio`, hard-coded (`:266`) |

**Controls**
- **Pause** writes a hold, acknowledged when the worker is idle (`:473-476`). For a GPT studio run, Pause and Remove also cancel it, leaving the run `interrupted` (`:478-483`).
- **Restart** depends on the family:
  - ingestion: requeue, with guards (`:488-512`)
  - GPT studio: `control_gpt_run(resume)`, refused while a dispatched attempt is unfinished (`studio_repository.py:1530-1535`)
  - Restart is disabled for failed rows (`:354-365`)
- **Legacy NotebookLM generation:** parked as paused with `NOTEBOOKLM_UPLOAD_ONLY` (`study_generation/worker.py:71-75`). All three controls are off and Remove is false (`processes.py:341-342,382`).

**Anki** *(fixture via subagent; production not confirmed)* After Remove in Processes, the job is gone from Processes but still listed on `/anki` (`anki/repository.py:1327-1340` `list_jobs` ignores `process_controls`). Anki's own remove sets `state=removed` (`:1764-1776`).

**/review** (`web/routes.py:289-306`) reads proposed revisions, V2 steps in needs_review and tracker import issues. It never reads `studio_sources` or studio runs.

**Polling** (`processes.js:66-72`)
- Polls every 5 s. Skipped while the tab is hidden or focus is inside a card.
- Each poll runs `select(model)` with no WHERE or LIMIT on six tables, plus per-row queries (`processes.py:146-147`).
- Measured: 1 000 rows → 428 ms / 2 506 statements; 5 000 rows → 2 357 ms / 12 506 statements.

**Tests:** `tests/v2/test_processes.py` 18 passed; `tests/js/processes.test.js` 2 passed.

## T2 — NotebookLM paths, pipelines and settings

**Unreachable legacy generation** *(verified)*
- `GenerationWorker.run_once` fails and pauses every non-`codex_subscription` job (`study_generation/worker.py:70-75`). So the `else: self._run(job)` branch (`:86-87`), the NotebookLM error branch (`:100-140`), `_run` (`:194-371`) and its helpers are unreachable.
- `study_generation/notebook.py`:
  - `ask`, `generate`, `ask_studio` and `answer_studio_question` call `reject_notebook_generation()` first.
  - `ensure_notebook` and `ensure_sources` are called only from the dead `_run`.
  - `attach_studio_source` (`:419`) has no callers.
  - Still active: the upload methods and `notebook_mappings`.
- **Dead QUIZ branch.** `GenerationService.queue_quiz` is reachable only through `_queue_generation`'s QUIZ branch. That branch is dead, because `POST /lectures/{id}/quiz` maps to `queue_gpt_quiz` (`web/generation_routes.py:276-278`). `queue_outline` can be reached through the API, but no UI calls it: no template has `data-generation-card` (`web/static/lecture.js:357`).
- **legacy_api backend trap.** `study_backend=legacy_api` (`config.py:73`) is mapped to "notebooklm" (`app.py:1153`), so any job it queues is parked immediately.
- **Studio dispatch.** `study_generation/studio_worker.py:91-119` sends lecture-generation runs to the GPT worker and direct imports to the import worker; it fails and pauses `notebook_generation` runs.
  - `POST /studio/runs` can be reached through the API.
  - `rerun` can be reached from the UI: the ↻ button appears for complete or failed runs (`web/static/notebook_studio.js:304-316`), and `StudioRepository.rerun` is at `:2309-2347`.
- **Imported outlines.** GPT refuses to replace `imported_notebooklm` outlines (`study_generation/repository.py:766-774`). The CLI `approve-imported-outline-replacement` (`cli.py:119`) requeues only NotebookLM jobs, which are then parked.
- **Missing answers.** `PracticeAnswerResolver.resolve` always blocks (`study_generation/practice_answers.py:59-68`), but `quiz_import_worker.py:487-541` still uploads the supporting reference to NotebookLM, and `_answer_model()` (`:782-788`) puts the inert `QUIZ_ANSWER_GENERATION` assignment into the cache signature.
- **Legacy-only storage.**
  - `generation_jobs` columns: `notebook_id`, `pdf_source_id`, `transcript_source_id`, `notebook_answer`, `gemini_quiz_id`, `quiz_url`.
  - Tables: `notebook_source_mappings`, `generation_attempts`.
  - Still read: `quiz_outputs`, legacy `studio_runs`.
  - No callers: `course_quiz_documents` and `exam_quiz_tabs` methods (`repository.py:2189-2239`).
- **Provenance label.** GPT outlines are stored with `provenance_kind="notebooklm_generated"` (`study_generation/domain.py:177`, `models.py:805`). Anki pins (`anki/stages.py:366-369`) and `ingestion/repository.py:159` depend on that value.

**Source-transfer lanes**
- **Auto lane** (`app.py:1178`): always wired. It produces only held rows while the connection status is not `connected` *(verified)*.
- **ExtendLM** (`app.py:958,1512`; `web/extendlm_routes.py:176`): explicit OAuth + MCP send. Its state is encrypted JSON under `data_dir/extendlm` with its own executor.
- **Entry points:**
  - ExtendLM: the lecture page "Send to NotebookLM" (`lecture.html:11`), the Uploads link (`uploads.html:18`), and the Settings card (`settings.html:106-110`).
  - Gemini Notebook: the Settings card (`:111-125`), the Quiz Builder tab (`notebook_studio.html:38-73`), the import checkbox, and the auto lane.

**Settings consumers** are summarized in the main report, section 3E. "legacy_api" reaches users through `processes.js:23`, and `anki.html:78` says "NotebookLM outline".

**Tests:** 34 passed and 1 failed across `test_notebook_upload_only.py` (9 passed, 1 failed), `test_gpt_platform_migration.py`, `tests/v2/test_extendlm.py` and `test_notebook_settings_routes.py`. The failure is `test_optional_queue_failure_does_not_fail_completed_gpt_ingestion`: its fake has no `.database`, which `ingestion/worker.py:71` has required since `c41a1e3a` *(verified)*. `tests/js/extendlm.test.js`: 4/4 passed.

## T3 — GPT quiz lifecycle, libraries and progress

**Tracker** *(fixture, verified)*
- The only writers of `QUIZ_PUBLISHED` are `study_generation/worker.py` (the legacy path) and `GenerationService.queue` (`study_generation/service.py:121-146`).
- `publish_reviewed_studio_quiz` (`study_generation/repository.py:1716-1756`) and `unpublish_studio_quiz` (`:2058`) don't touch lecture steps.
- Repro `repro_quiz_step.py`: after publishing, the step is `waiting` and the run is `complete`. `/lectures` reads "Materials processing 92 percent" with the pill "Processing". The checklist reads "11/12" with "Lecture Quiz Generation | Waiting", while the panel says "Study Hub quiz is ready."

**Request → review → publish**
1. `_gpt_lecture.html` + `study_generation.js:261-288` → `POST /lectures/{id}/gpt-quiz` (`generation_routes.py:406-428`) → 202 `{review_url:/lectures/gpt-runs/{id}}`. The link appears only on that page instance.
2. The run page polls every 3 s.
3. Review gates: `PracticeReviewService.blockers` (`practice_review.py:626-632`) and `verify_generated_answer`. "Preview and publish" appears only when there are zero blockers (`studio_routes.py:457`).
4. Publication requires `awaiting_review` (`repository.py:1736-1738`).

Run states and labels (`studio_domain.py:31-40`; `study_generation.js:41-46`):

| State | Label shown |
|---|---|
| queued | Queued |
| running | Generating questions |
| paused | Paused |
| interrupted (also used for user cancel) | Interrupted |
| failed | Failed |
| awaiting_review | Ready for question review |
| complete | Complete (no quiz link offered) |

**Content kinds** (`practice_domain.py:13-16`): `lecture_quiz`, `exam_review`, `practice_questions`. Bank imports become `practice_questions`.
- `/public/quizzes` lists {lecture_quiz, exam_review}; `/public/practice-questions` lists {practice_questions} (`public_quiz_routes.py:351-388`).
- Only active published rows are listed. A course appears only once it has a publication.
- An empty state renders only when no course exists at all (`public_quiz_library.html:93,199-202`).

**Player and progress** *(fixture)*
- **Public player:** progress lives in localStorage `oms-study-hub-quiz:{token}:v{version}`. `/answer` only grades (`public_quiz_routes.py:536-569`). The library ↻ clears localStorage.
- **Personal sessions:** a new `StudySession` per start (`study_progress/sessions.py:178-224`). The guess checkbox exists only in personal sessions (`public_quiz.js:1127-1140`). Resume is available only on `/study/blocks`, and those entries have no titles.

**Leakage** *(fixture)*
- Pre-answer `/content` contains no correct id or rationale, but it does include `learning_objective`, `area` and `topic` (`study_generation/native_quiz.py:444-447`). Personal sessions strip these fields (`sessions.py:173-175`).
- The PDF ends with "Answers and explanations" after a page break (`quiz_export.py:237`).
- Choices are never shuffled.
- Anonymous `/answer` returns the correct id for any submitted choice, limited only by the rate limit.

**Boundary:** every public handler requires an active publication (`repository.py:1160-1163`). No draft leak was found. Publishing a quiz also publicly exposes that lecture's outline PDF through `/public/quizzes/{token}/outline`.

**Tests:** 85 passed across `test_gpt_lifecycle.py`, `test_gpt_publication.py`, `test_gpt_outline_dispatch.py`, `test_studio_source_saga.py`, `tests/v2/test_daily_study_ux.py`, `test_lecture_generation_ui.py` and `test_public_quiz_routes.py`.

## Lead-reviewer additions
- **Owner navigation gate** *(verified)*. `public_quiz_routes.py:199-205` `_owner_library_navigation` returns True only for `127.0.0.1` or `localhost`. So "Study with progress & sources" (`public_quiz.html:20`) and the library's "Study with progress" (`public_quiz_library.html:148`) never render on `studyhub.perch-bird.com`.
- **Production quiz targets** *(verified)*. 15 of 15 sampled ready lectures link Take Lecture Quiz to the public player, through the `quiz_output.url` path in `lecture.html:83`.
