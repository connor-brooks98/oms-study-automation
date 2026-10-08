# Study Hub — independent product and backend review

**Date:** 2026-10-07 (America/New_York) · **Reviewer:** Claude (Cowork), with three code-trace subagents and one unprimed first-use subagent · **Type:** Audit and recommendations only. Nothing was implemented, deployed, restarted, published, or written to production.

Evidence for this report is saved beside it, in `docs/implementation/2026-10-07-study-hub-review-evidence/` in the review checkout. Evidence tags used throughout:

- **[PROD]** I observed it on the deployed Hub, read-only.
- **[PROD-FU]** The unprimed first-use reviewer observed it on the deployed Hub, read-only.
- **[FIX]** Reproduced in the disposable fixture (main code, inert providers, synthetic data).
- **[SRC]** Source-only, not exercised.

---

## Verdict

**How it feels today.** The shell is calm and readable. Search, the exam countdown and the quiz player are good. Below that layer, the Hub still describes itself through its pipeline. The lecture library says **"Processing 92%"** on 53 of 238 live lectures whose slides and cleaned transcripts are finished. Processes shows 42 permanent "Needs review" cards for an optional NotebookLM upload that nobody needs to act on. "Quiz Builder" opens on three NotebookLM attach forms. Each of these is a small lie about what is ready, and together they teach a tired student to stop trusting the status words.

**Biggest obstacle to useful studying.** The quiz → progress loop is broken on the paths a student actually uses.
- All 15 sampled ready lectures send **Take Lecture Quiz** to the anonymous public player, and so do both nav libraries. **[PROD]**
- That player only grades. It records nothing to Study progress or Missed or guessed. **[SRC]** `public_quiz_routes.py:536-569`
- The public player's "Study with progress & sources" link renders only on `127.0.0.1`/`localhost`. **[SRC]**
- On the deployed host, the only path that records progress is Quiz Builder → Manage released libraries → ⋯ → Study with progress, two menus deep.
- Progress and Missed or guessed are empty in production. **[PROD-FU]**
- A GPT lecture-quiz draft that is waiting for review is not shown on its lecture page, Home, or Review. **[FIX]**

**Most consequential simplification.** Make one honest status per lecture that separates material readiness from quiz state. Drive it from what the student can actually do:

- Materials ready
- No quiz yet
- Draft ready for your review
- Quiz ready
- Couldn't finish

This is mostly a derivation and template change, with no schema change. It removes the 92% problem, gives drafts a home, and lets the NotebookLM tracker remnants be retired rather than displayed.

**Baseline and confidence.** The deployed build is **`0a2d6f526bd4e896bbd10044b38460f1aad9ad34`**:
- build tree `4fa01e48…`, which matches `git rev-parse 0a2d6f5^{tree}`
- schema 42
- all three workers alive

`main` (`ccbd4064`) differs from the deployed build only in documentation, so the deployed behavior and the main application source are the same code. Inspection is complete enough for this verdict.

What is limited:
- Production responsive layouts were not measured. The Chrome window could not be resized, so the 1024 and 390 px results come from the fixture.
- No real provider generation was exercised.
- Anki apply and the ExtendLM OAuth send flows were source-only.

---

## Review baseline (established first)

| Item | Finding |
|---|---|
| GitHub `main` | `ccbd4064f479f34c2e0b83770581d1bb9c2c88a7` (2026-09-15, "docs: record clinical quiz style rollout…"). Verified via fresh clone. |
| Local review checkout | `/Users/connor/Developer/oms-study-automation` on `codex/review-prep-2026-10-07` @ `983f7162`. One commit over main. Docs/instructions only: `AGENTS.md`, `docs/future-implementation-ideas.md`, two prompt/cleanup notes, one research note. 5 files, +428 lines. Working tree clean. |
| Unmerged candidate | `codex/quiz-generation-diagnosis-20260917` @ `24bbacf3`. App change `488efefa` touches `gpt_lecture.py`, `quiz_plan.py`, `quiz_selection.py` and the writing prompt. It fixes the preview-packing `context_limit` and adds image-citation completion. Main is an ancestor. **Not deployed; assessed separately (OPS-1).** The worktree's `.git` pointer does not resolve inside the review VM, so it was inspected through the main repo's object store. |
| Deployed `/health/ready` (via authorized Chrome session) | `build_revision 0a2d6f526bd4…`, `build_tree 4fa01e48187c…`, `deployment_root C:\Services\oms-study-automation-v2`, `schema_version 42`, `database_reachable true`, generation/ingestion/studio workers `alive` with no errors. `studio_worker.last_work_age_seconds ≈ 1.41 M` (≈16 days idle). |
| Deployed vs main | `git log 0a2d6f5..main` = 1 docs commit (`ccbd4064`), +30 lines of markdown, 1 zip. **No application difference.** |
| Unauthenticated probe | `/`, `/health/live` and `/health/ready` all return a 302 to Cloudflare Access. The public edge does not leak identity. |

---

## 1. Designer findings (Pass 1)

Screens inspected:
- Wide (1440×900): Home, Lectures, lecture (ready, draft-pending, published, no-materials, stuck-transcript), Exam passes, Processes (global and scoped), Review, Unmatched uploads, Upload, Quiz Builder, private review, quiz progress, public libraries, quiz player, personal session, Study progress, Missed or guessed, Study blocks, Study chat, Question bank, Anki, Settings, ExtendLM settings.
- Compact (1024×768) and narrow (390×844, DPR 1): all of the above.

Production viewport: 1800×971 @ DPR 1.6 (could not be changed).

**Geometry is not the problem.** No page has horizontal overflow at 1024 or 390 (`scrollWidth == clientWidth` on all 24 routes, `evidence/viewport-metrics.json`). Focus rings are visible (3 px solid on all tested controls). axe-core 4.10 WCAG A/AA found one issue across 15 routes, an `aria-prohibited-attr` on the toast region. Hierarchy, labeling and state honesty are the problems.

### D1 — The lecture page has no answer to "is this ready, and what do I do?"
`/lectures/{id}`, all viewports. [FIX] screenshots `lectures_5@1440/390`, `lectures_1@1440`; [PROD-FU].

**What exists now:**
- The first control on the page, above the title, is **Send to NotebookLM**. At 390 px it is followed by Previous lecture and Next lecture, three full-width buttons before the title.
- Below that are two material cards. **Remove materials** and **Remove transcript** sit beside the Open and Download buttons at the same secondary weight.
- Then a Lecture Quiz card. When a quiz exists it shows **Take Lecture Quiz**, followed immediately by an always-expanded instructions textarea, help text, "Saved teacher instructions" and a second primary button, **Generate lecture quiz**.
- Then the pass tracker, then a collapsed "FIRST RELEASE · Processing checklist · 11/12 COMPLETE". That checklist is the only status on the page.

**Consequence:**
- Readiness is buried.
- The two primaries compete, and "Generate" sitting under a ready quiz implies it might replace that quiz.
- Maintenance actions sit inside the study area. Removal is recoverable (`material_routes.py`, Restore form at `lecture.html:131`), but it still interrupts studying.

**Change:**
- Under the title, add one status line plus the primary actions, using these visibility rules:

  | Lecture state | Status line | Primary action | Secondary actions |
  |---|---|---|---|
  | Ready, quiz ready | **Materials ready · Quiz ready** | **Take quiz** | Open slides · Open transcript |
  | Ready, no quiz | **Materials ready · No quiz yet** | **Open slides** | Create quiz |
  | Draft pending (state from D2/SH-02) | **Draft ready for your review** | **Review draft (12 questions)** | — |
  | Materials incomplete | e.g. **Transcript couldn't be processed** | the fix action (see D5) | — |

- Move **Send to NotebookLM** into a "⋯ More" menu with **Edit lecture details** and **Remove materials…**.
- The Remove buttons move into that menu. Removal is already recoverable, so show an undo toast ("Slides removed · Undo") rather than a confirm step.
- Collapse the generator into a disclosure: **New quiz from this lecture** when none exists, **Make another version** when one does.
- Delete the "FIRST RELEASE" eyebrow. Rename the checklist to **Processing details** and show it only when something is not complete.

**Why:** Studying becomes the first thing on the page, and maintenance is still one click away.

### D2 — Quiz state is invisible after you leave the page
[FIX] `lectures_5@1440`: Stroke has a GPT run in `awaiting_review`, but the lecture page shows only the empty generator.
- `/review` says "No lecture steps need review". Home shows nothing.
- The draft is reachable only from Processes, or from Quiz Builder → Run history after you choose Cardio and Exam 2.
- In the fixture, **Remove** on that Processes card (no confirmation) hid the only obvious pointer. The run stayed `awaiting_review`.

**Change:**
- Server-render the newest lecture-generation run on the lecture page, using the states in SH-02.
- Count drafts awaiting review in a **Quiz drafts** section on `/review` and in the Home badge.
- The Processes Remove fix is covered in SH-05.

### D3 — Two destinations for one quiz, and the one in the nav records nothing
[PROD] [PROD-FU] [SRC].
- Nav **Quizzes** and **Practice Questions** go to `/public/*`. That anonymous shell has its own header ("Study Hub Quizzes") with no route back into the Hub, and the quiz page has no header at all.
- The lecture page sends GPT quizzes to `/study/sessions/new` but legacy quizzes to `https://…/public/quizzes/<token>` (`lecture.html:81-83`; 15 of 15 sampled ready lectures link this way).
- The public library and public player show "Study with progress" only when the host is `127.0.0.1`/`localhost` (`src/oms_hub/web/public_quiz_routes.py:199-205` `_owner_library_navigation`; the player passes `False` at `:433`).
- The management libraries (`/studio/library/quizzes`, `/studio/library/practice-questions`) do show it on any host, but only inside the ⋯ menu.

**Change:**
- **(a) Private Hub pages.** The lecture-page legacy branch, Home and the nav link to `/study/sessions/new?quiz_token=…`, or resume the open session (SH-04). The nav "Quizzes" opens the management library inside the Hub chrome. There, **Study** is the row's primary action, with **Share link** to copy the public URL. This is a template/route change.
- **(b) Owner on `/public/*` (optional).** Recognizing the owner on public pages would need optional Access JWT verification on public paths. Today `study_owner_id` is set only for non-public paths (`app.py:829-832`). This touches the public boundary and needs a security review first.
- The public shell stays for classmates.

**Why:** A student's quiz work should always count, and should never strand them outside the app.

### D4 — The nav is organized around the system, not the student
`base.html:29-46`.
- There are seven top-level items plus eight under More: Home, Lectures, Anki, Quiz Builder, Quizzes, Practice Questions, **Upload Materials** (a filled primary button inside the nav), then More: Study chat, Study progress, Missed or guessed, Question bank imports, Processes, Unmatched uploads, Review, Settings.
- Study progress and Missed or guessed, which answer "what should I study next", are hidden.
- Home has three links to the same library ("Browse lectures", "Open lecture library", "Lecture library"). [FIX] `home@1440`

**Proposed top-level nav:** Home · Lectures · Quizzes · Progress · Anki, plus a quiet **Upload** icon-button.

Under More:
- **Needs attention**, which merges Review, Unmatched uploads and the attention view of Processes
- Activity (Processes history)
- Question imports
- Study chat
- Settings

Other changes:
- "Missed or guessed" becomes a tab inside **Progress**.
- On Home, keep one library link. Replace "Learning access" with the next-exam card from Exam passes (countdown plus the lectures with fewest passes).

### D5 — Material cards don't reflect material state
[FIX] Valvular Disease after a transcript upload stuck in `needs_review`:
- The library says "Needs Review 17%".
- The lecture's Transcript card still says "Add lecture notes or a transcript…" with **Upload transcript**.
- The cause shows only on Processes, as an environment-variable message.

**Change:** The card shows the latest revision state in plain words:
- "Transcript uploaded — cleaning couldn't start. **See what happened**", linking to the scoped activity.
- Or "Cleaning transcript…".

The "current" revision gets a line: "Current version · uploaded Sep 28". **[PROD-FU]** also found:
- The cleaned-transcript page's heading is the raw filename.
- Its only back link is "← Back to dashboard", which goes to Home.

Change those to the heading **"Lecture 23: Stroke — cleaned transcript"** and **← Back to Lecture 23**.

### D6 — Quiz Builder is a NotebookLM uploader with a quiz name
[FIX] `studio@1440`, [PROD-FU].
- Subtitle: "Generate a GPT quiz from a lecture page, or import supplied practice questions…"
- The default tab is **NotebookLM uploads**: three cards ("NotebookLM file source / pasted text / website or YouTube"), each with a full-width primary **Attach** button, then a "Drop an image from Google Images" zone.
- Generation itself lives on the lecture page.
- Run history sits at the bottom and is empty until you choose a course and exam.
- `/studio/runs/{id}/review` is titled **"Review imported questions"** even for GPT drafts. Each question's heading is its 64-character id ("Question q-fc9e1d5f…"; `studio_quiz_review.js:412`).

**Change:**
- Rename the page **Question imports & drafts**.
- Default view: **Drafts awaiting review** across all courses, followed by **Import practice questions**.
- Move the NotebookLM cards to Settings → Advanced → NotebookLM (see B-5).
- Title the review page by run kind: **Review lecture quiz draft — Cardio L23 Stroke**, or **Review imported questions — <set name>**.
- Head each question **Question 3 of 12**.
- **Back to Quiz Builder** becomes **← Back to Lecture 23** for lecture runs.

### D7 — Pass tracker numbers disagree
[PROD-FU] [FIX] `lectures_exams_2_passes…@1440`.
- "STUDY TARGET · 7 PASSES" sits next to rows that read "3 / 5". The explanatory sentence is "Counts show completed / configured passes. Finish the configured passes to add another toward the seven-pass target."
- Five slots are seeded (`repositories.py:32-38`), while the target is hard-coded (`exam_passes.html:17,48`).
- On lecture pages the label reads "1/5 completed / configured".

**Change:**
- Show one number against the target: **"Passes 3 of 7"**. Keep the five seeded rows, and enable the existing **+ Add pass** up to 7 instead of "Finish the current passes to unlock another."
- Delete "configured" from all copy.
- One checkbox click already saves a pass with today's date and announces "Pass 2 saved." [FIX]. Keep that, and add an undo toast: "Pass 2 recorded for today · Undo".

**Also [PROD-FU]:**
- Clicking the exam name in the library navigates away, while only the tiny caret expands the row. Make the whole row toggle, and add an explicit **Exam 2 passes →** link at the right edge.
- The library opens the first course by earliest exam date, which in the fixture is a past exam. [FIX] Instead, open the course with the nearest **upcoming** exam.
- Library polish (pluralization, format chips) is in SH-17.
- Rows show "PPTX TXT" (the source types). Show the study copies instead ("Slides · Transcript"), or drop them.

### D8 — Developer vocabulary on student surfaces (exact replacements)

| Where | Current | Replace with |
|---|---|---|
| Processes card meta (`processes.js:23`) | `process · legacy_api` | omit backend; show "Transcript cleanup" / "Slides conversion" |
| Processes scope (`processes.js:57`) | `Showing processes for lecture #132.` | `Showing activity for Cardio L23 · Stroke` |
| Processes count (`processes.js:86`) | `143 processes.` (pre-filter) | post-filter, e.g. `1 needs attention · 100 finished` (illustrative) |
| Held NotebookLM card (see SH-05) | `Lecture filed successfully. Optional NotebookLM upload is held…` labeled NEEDS REVIEW | Not shown in attention. In history: `NotebookLM copy skipped — not connected` |
| Generate error (fixture) | `Configure the managed Codex executable and verified pin first.` | `Quiz generation isn't set up on this Hub yet. Settings → Study generation` |
| Upload error (fixture) | `…set OMS_HUB_TRANSCRIPT_PROMPT_PATH` | `Transcript cleaning isn't configured. Ask the Hub owner to set the cleaning prompt in Settings.` |
| Unmatched uploads | `26 bytes`, `topic=0.37 · competing candidates · low confidence` | `Couldn't tell which lecture this is. Closest: Cardio L25 Valvular Disease, Cardio L22…` (top 3 candidates first) |
| Home footnote | `Released study sets open in the classmate-safe public view.` | delete (after D3) |
| Lecture quiz help | `Saved teacher instructions` | `Saved instruction presets` |
| Anki failure [PROD-FU] | `Openrouter exhausted the output token limit` + unlabeled ↻ × | `The card writer ran out of room on this lecture. Retry uses the same settings (may cost API credits).` Buttons **Retry** / **Remove run** with text labels |
| Library quiz row | ↻ `Restart` on a NOT STARTED quiz | hide until started; label **Start over** |
| Upload status | `Batch quarantined.` (1 of 2 files matched) | `1 file is processing · 1 needs a lecture — Choose lecture` |
| Exam passes header button | `Open question builder` | remove (unrelated to passes) |

### D9 — Smaller visual and IA notes (polish)
- **Quiz progress page** (`/lectures/gpt-runs/{id}`): it has no lecture title or back link. "Paused or interrupted work resumes only when you choose Resume." is shown even when the run is ready. Add `Cardio L23 · Stroke` and **← Back to lecture**, and show the Resume copy only when the run is paused or interrupted. [FIX]
- **Practice questions vs lecture quizzes**: the two libraries are visually identical, and a course with no published quiz silently disappears (Cardio is absent in prod). In the owner view, list every course with "No quizzes yet · 1 draft awaiting review". [PROD-FU] [SRC]
- **Header pill**: "STUDY HUB ONLINE" stays green while NotebookLM reports CONNECTION FAILED and ChatGPT reads "not checked". Make it read "1 connection needs attention → Settings" whenever any connection is failed or unchecked (SH-17). [PROD-FU]
- **⌘K palette**: it lists destinations only, and "stroke" returns nothing. Add lecture titles to it, reusing the library search index. [PROD-FU]

---

## 2. First-time user walkthrough (Pass 2)

**Who and how.**
- **Reviewer:** a fresh subagent with no code, docs, prior findings, or route map. It got only the entry URL, the safety rules and the study persona: OMS-II, exam in a few days, 20 minutes.
- **Environment:** the deployed Hub in the owner's authenticated Chrome, read-only. It did not submit answers or press any write control.
- **Disclosure:** this is simulated first use by an AI agent, not user research.

Fixture follow-ups that needed writes were run by me, after the walkthrough. Full transcript: `evidence/first-use-walkthrough.md`.

| # | Task | Completed unaided? | What happened / where a student would give up |
|---|---|---|---|
| 1 | Understand the Hub | Mostly | Home's single "Resume lecture" card is clear. The darkest control on screen is **Upload Materials**. Nothing says which exam is next. |
| 2 | Find course/exam/lecture | Yes, with backtracking | Search worked ("stroke" → 1 of 238). Clicking "Exam 2" navigated to the passes page instead of expanding; only the caret expands. ⌘K doesn't find lectures. |
| 3 | Open slides/transcript; which is current? | Opened; version unknown | "Open Lecture PDF" appeared to do nothing in the agent's tab group; the direct URL worked. The transcript page has a raw filename for its heading, and its back link goes Home. Processes says "revision 354"; the lecture page never shows revisions. |
| 4 | Is it ready? Quiz? Review? | Only by digging | The library says **PROCESSING 92%** for every Resp Exam 1 lecture. The truth (all material steps complete; "Lecture Quiz Generation: WAITING") is in a collapsed checklist. "View this lecture's processes" showed "No processes match this view". **Likely abandonment: decides the material isn't ready.** |
| 5 | How to get a quiz generated | Found; outcome unclear | No time estimate. No statement of where the review happens or whether it auto-publishes. |
| 6 | Practice questions vs quizzes | Barely | The libraries look identical. Cardio is absent from both, with no empty state. |
| 7 | Open a quiz; leakage; leave/return | Partly | No visible answer leak. "Download quiz PDF" doesn't say it contains the answer key. No "save and exit". The public player has no "I guessed" control. |
| 8 | Missed/progress → next action | Found; nothing to act on | Progress and Missed were empty. "Study blocks" copy ("accepted published native questions", "Results-only vendor entries") lost the student. **Likely abandonment: concludes progress tracking doesn't work.** |
| 9 | Study passes | Understood as separate from processing | The 5 vs 7 numbers confused. It was unclear whether one checkbox click saves (it does [FIX]). |
| 10 | Failed/stopped work | Found (Anki), unsafe to act | ~40 NEEDS REVIEW cards with grey Pause/Restart and an active Remove. "Open details" went to Quiz Builder. `/review` said nothing needs review. The real failure was on Anki, with provider jargon and unlabeled ↻/×. **Likely abandonment.** |
| 11 | Settings / NotebookLM | Found | Settings reads as developer-facing. "NotebookLM login expired; reconnect Google in Settings" is shown *in* Settings. Quiz Builder correctly states NotebookLM doesn't generate quizzes, but defaults to its upload tab. |
| 12 | Remaining nav | Explored | `/quarantine` is labeled "Unmatched uploads". Both "Review" and "Missed or guessed" are under More. The header says ONLINE despite failed connections. |
| 13 | 1024 / 390 px | **Not tested on prod** (window wouldn't resize) | Covered in the fixture: no overflow on any page. At 390 the lecture page stacks three full-width buttons before the title. |

**Fixture interactions completed:**
- Answering in the public player → feedback with expert rationale → reload restores the answer (localStorage).
- Starting a personal session from the lecture page → answering → Progress shows "0 correct / 1 graded" and Missed shows the question.
- Returning to the lecture page offers only **Take Lecture Quiz**, which starts a new attempt. The only resume path is Study blocks → "4 questions · 2026-10-07 23:42 UTC", with no title.
- Pass tracker: a single click saves, and a second click clears.
- Upload: the matched transcript auto-routed to the right lecture, and the unmatched file went to Unmatched uploads.
- Processes → Remove on a draft.

---

## 3. Backend retirement and simplification map (Pass 3)

The traces are summarized below. Full subagent reports are in `evidence/backend-traces.md`. Anchors are at `ccbd4064`, paths relative to `/Users/connor/Developer/oms-study-automation/`.

### What "complete" should mean, per workflow

| Workflow | "Ready / complete" should mean | Source of truth |
|---|---|---|
| Lecture materials | Current filed slides revision + current cleaned transcript revision, both readable | `V2StepName.first_release()[:11]` (the 11 material steps) |
| Lecture quiz | A published lecture quiz exists for this lecture; separately, the newest generation run's state | `published_quizzes(content_kind=lecture_quiz, lecture_id)` + newest `studio_runs` with `gpt:manifest.lecture_id` |
| Study | Pass dates (what the student did) and attempt history (how they did). Never inferred from processing. | `lecture_passes`, `bank_attempts` |
| NotebookLM copy | Optional; never part of readiness or attention | `studio_sources` (purpose=notebook) |

### A. Tracker and completion rules — **simplify (top priority)**
- `src/oms_hub/domain.py:34` `first_release()` = 11 material steps + `QUIZ_PUBLISHED`. `src/oms_hub/progress.py:56` `overall_status()` returns PROCESSING when some steps are satisfied and others are WAITING (`:76-77`).
- **The only writers of `QUIZ_PUBLISHED`** are legacy paths:
  - `src/oms_hub/study_generation/worker.py` `_complete_quiz` (`:373-385`, called only from the unreachable `_run`). The reachable guard at `:70-75` writes `needs_review` for parked legacy jobs.
  - `src/oms_hub/study_generation/service.py` `GenerationService._queue` (`:47`; writes at `:121-129`, `:144-149` via `_progress_step`). The live GPT path is `GptLectureService.queue` (`:189`), which writes no step.
- Native GPT publication (`study_generation/repository.py:1716` `publish_reviewed_studio_quiz`, `:2058` `unpublish_studio_quiz`) never touches lecture steps.
- **[FIX] repro** (`evidence/repro_quiz_step.py`, built on the existing `gpt_review_run` fixture): after publishing a GPT quiz, the step stays `waiting`, the library still says "Processing" ("Materials processing 92 percent"), the checklist says "Lecture Quiz Generation | Waiting", and the panel says "Study Hub quiz is ready."
- **[PROD]** 53 lectures at 92%, none with a quiz. 15 of 15 sampled 100% lectures have legacy quizzes.
- The 12-step rule was deliberate when NotebookLM published quizzes (`tests/test_progress.py::test_release_progress_requires_quiz_but_not_optional_summary`). It is now a stale product rule.
- **Smallest change:**
  - Return the 11 material steps from `first_release()`, or add `material_steps()` and use it in all four consumers: `progress.overall_status`, `routes._V2_RELEASE_VALUES` (`routes.py:49-51`), `routes._dashboard_context` and `routes.lecture_detail`.
  - Remove the quiz row from the checklist.
  - Derive quiz state separately (D1/D2).
  - Leave `quiz_published` rows in the DB as inert history.
  - Update `tests/test_progress.py:5-13` and `tests/v2/test_lecture_generation_ui.py:46-47`, which currently lock in the 12-step behavior.
  - Add tests: (1) GPT publish → library "Materials ready 100%" plus panel "Quiz ready"; (2) materials-only lecture → "Materials ready · No quiz yet"; (3) a lecture with a legacy `quiz_published=complete` row renders the same.
- **Effort:** small, with medium uncertainty in the tests.

### B. Retired NotebookLM execution paths

| Item | Class | Caller evidence | Smallest safe change | Retain | Verify |
|---|---|---|---|---|---|
| B-1 `GenerationWorker._run` (`src/oms_hub/study_generation/worker.py:194-371`) + NotebookLM error branch (`:86-87,100-140`), helpers `_complete_quiz`, `_stored_sources`, `_notebook_title`, `_safe_error`, `_is_auth_error`, `_is_transient` | **Retire after one release** | Guard at `:70` pauses every non-`codex_subscription` job; `:84` is then always true, so `_run` is unreachable, and `_complete_quiz` is called only from `_run` (`:206,371`) | Delete the unreachable code; keep the guard as a backstop | `NOTEBOOKLM_UPLOAD_ONLY` message on parked rows; `_revision_source` (used by `_run_gpt_outline` at `:162`) and `_progress_step` | `tests/study_generation/test_worker.py`, `test_gpt_outline_dispatch.py` |
| B-2 `StoredNotebookLMGateway` inference (`src/oms_hub/study_generation/notebook.py` `_ask`, `_generate`, `_ask_studio`, `_answer_studio_question`, `ensure_sources`, `attach_studio_source`) | **Retire after one release** | Public methods call `reject_notebook_generation()` first (~386/401/503/517); `attach_studio_source` has no callers | Delete the bodies; keep the upload methods (`prepare_studio_source_add`, `add_studio_source_to_notebook`, `list_…`, `delete_…`) | `notebook_mappings` table | `test_notebook_upload_only.py`, gateway tests |
| B-3 `GenerationService.queue_quiz` + the QUIZ branch of `_queue_generation` + the Settings **quiz prompt file** card | **Retire** (hide the card now) | `POST /lectures/{id}/quiz` routes to `queue_gpt_quiz` (`generation_routes.py:276-278`); the GPT path uses the built-in `prompt_assets/gpt-lecture-quiz.md` | Remove the QUIZ branch; hide the quiz-prompt card | Outline prompt (active) | `test_service.py`, `test_notebook_settings_routes.py` |
| B-4 Run ↻ "Re-run" button and legacy run create (`POST /studio/runs`, `StudioRepository.rerun` `:2309`, ↻ in `notebook_studio.js:304-316`) | **Simplify** | ↻ renders for any run in awaiting_review, complete or failed, without checking the backend. On a historical `notebook_generation` run it queues a run that `studio_worker.py:117` parks at once. On a GPT run (fixture: `gpt-draft`) `rerun` raises "Use explicit resume or create a new lecture quiz.", which surfaces as a 422 | Show ↻ only for `workflow_kind == direct_import`; reject `notebook_generation` in `queue_run`/`rerun` with a 409 and plain copy | Review, preview, library, publications for historical runs | JS test for ↻ visibility + `test_gpt_platform_migration.py` |
| B-5 `study_backend=legacy_api` (`config.py:73` → `app.py:1153` maps it to "notebooklm") | **Simplify** | Any job queued under it is parked at once | Reject the value at startup, or narrow the setting to `codex_subscription` | The stored `ingestion_jobs.backend="legacy_api"` value (it means the LLMService transcript task, not NotebookLM; display-map it) | config tests |
| B-6 Imported-outline replacement CLI (`cli.py:119`) + `notebook_source_mappings` | **Investigate** | GPT refuses to replace `imported_notebooklm` outlines (`repository.py:766-774`); the CLI requeues only NotebookLM jobs, which are then parked | Make the CLI refuse with a clear message; decide whether GPT outline replacement is wanted | Imported outlines stay readable (Anki pins depend on `provenance_kind="notebooklm_generated"`; **do not rename without a migration**) | outline replacement tests |
| B-7 `course_quiz_documents` / `exam_quiz_tabs` repository methods (`repository.py:2189-2239`) | **Retire** | No callers in src or tests | Delete the methods; keep the tables | migration history | full suite |
| B-8 Stored legacy data: `quiz_outputs`, legacy `studio_runs`, `published_quizzes`, `generation_jobs` NotebookLM columns | **Keep** | Read by `routes.py:229`, `lecture.html:82-83`, `generation_routes.py:225`, review/library/sessions | none now; archive the paused legacy rows only after the UI no longer lists them | everything | — |

### C. Processes, jobs, recovery
- **C-1. Held NotebookLM source rows — simplify now, then retire the auto lane.**
  - `app.py:1178` wires `ingestion_worker.on_filed = LectureNotebookSync`, unconditionally.
  - When the saved connection isn't `connected`, `studio_repository.py:179-231` `enqueue_lecture_upload` inserts a `studio_sources` row in `needs_review` with the "held" text.
  - Nothing ever releases it: `claim_next` takes only PENDING, the uuid5 id makes re-enqueue return the same held row, and process restart is disabled for non-pending sources.
  - The `processes.js:3` filter counts it as "needs attention".
  - **[PROD]** 42 such rows; **[PROD]** 46 of 143 cards have `lecture_id=null`.
  - Cause of the broken lecture scope: `StudioSourceModel` has no `lecture_id`, `processes.py:229` → None, and `processes.js:6` compares the strings.
  - **Smallest change:**
    1. In `LectureNotebookSync.__call__`, return without inserting when not connected.
    2. Classify existing `notebook_upload_unavailable` rows as history (display-only, at `processes.py` `list()`), not attention. No data write is needed.
    3. In `_card`, resolve `lecture_id` from the `StudyRevisionModel` matching `payload_path`/`snapshot_sha256`, and set `detail_url=/lectures/{id}` instead of the hard-coded `/studio` (`processes.py:266`).
  - **Keep:** uuid5 identity; holds that never fence reconciliation (`test_source_hold_fences_queued_operations_but_never_reconciliation`); attached sources and remote IDs.
  - **Verify:** `enqueue_lecture_upload(connected=False)` creates nothing; existing held rows are not "ongoing"; a JS scoped-filter test for source cards.
- **C-2. Legacy NotebookLM generation jobs parked `paused` — hide behind history.** All three controls are disabled and Remove is false (`processes.py:341-342,382`), so they would sit in "Ongoing" forever. None are present in prod today [PROD], so this is a latent case only.
- **C-3. Remove semantics — simplify the copy and fix the Anki mismatch.**
  - Remove writes only `process_controls.hidden_at` and cannot be undone from the UI [FIX].
  - Label it **Hide**, with a confirm for `awaiting_review`/`failed` runs. Add "Show hidden" to the history filter.
  - For Anki, Processes hides the job while `/anki` (`anki/repository.py:1327-1340` `list_jobs`) still lists it [SRC + subagent fixture]. Route a failed-Anki Remove to `remove_failed_job`, or disable it there with "Remove from its Anki page".
  - **[PROD]** shows no studio runs at all, although the 2026-09-17 handoff says two failed GPT runs "remain intact". The likeliest explanation is that they were hidden this way (not verified; a read-only `select * from process_controls where family='studio'` would confirm).
- **C-4. GPT run controls — keep.** Pause = cancel → `interrupted` ("Cancelled; …"). Relabel it **Stop**. Keep the dispatched-attempt guard (`studio_repository.py:1530-1535`, `test_gpt_owner_and_retained_attempt_guard`).
- **C-5. Polling cost — investigate, then bound.**
  - `ProcessService.list` (`processes.py:141-147`) does `select(model)` with no WHERE/LIMIT over 6 tables, plus per-row queries. The 100-item completed cap is applied in Python. The poll runs every 5 s (`processes.js:66-71`).
  - **Measured:**
    - [FIX] 1 000 rows → 428 ms / 2 506 SQL statements; 5 000 rows → 2 357 ms / 12 506 statements (SQLite, warm, median of 3).
    - [PROD] browser-timed `/api/processes` = 1.29 s round trip and 110 KB per poll at 143 items (this includes Cloudflare/network time; server time is not isolated).
  - **Change:**
    - Per family, run an `ORDER BY updated_at DESC LIMIT 100` for finished rows plus a filtered query for unfinished ones.
    - Bulk-load controls, uploads and lectures.
    - Back off to 30 s when nothing is active.
  - **Test:** the query count stays flat as N grows.
- **C-6. Status filter — add Failed.**

### D. Overlapping upload and generation lanes

| Lane | Trigger | In use? | Recommendation |
|---|---|---|---|
| Auto Gemini Notebook sync (`notebook_sync.py`, `StudioWorker` source ops) | Every filed revision | Wired always; in prod it only produces held rows (connection failed) | **Retire the auto trigger** (C-1). Keep the source-operation worker for existing attached sources and reconciliation. |
| Quiz Builder "NotebookLM uploads" tab (`/studio/sources/*`) | Manual | Available; duplicates ExtendLM | **Hide behind Settings → Advanced → NotebookLM (legacy)** |
| Import "Keep a reference copy in NotebookLM" (`quiz_import_worker.py:487-541`) | Import option | Uploads remotely as input for answer resolution. Resolution through NotebookLM is disabled: `PracticeAnswerResolver.resolve` returns drafts that already have an answer and blocks those without one (`practice_answers.py:59-68`), so the upload is never used | **Simplify:** skip the upload while answer resolution is disabled; drop `_answer_model()` from the answer-stage signature (`:782-788`), so the inert `quiz_answer_generation` assignment stops invalidating import caches |
| ExtendLM send-to-exam-notebook (`extendlm_service.py`, `extendlm_routes.py:176`) | Explicit (lecture page, Uploads, Settings) | Active; the clearer model | **Keep as the single advertised NotebookLM path.** Copy: "Send to NotebookLM (copy only — quizzes are made in Study Hub)". |

Pipeline summary:
- **IngestionWorker** → `study_revisions`.
- **GenerationWorker** → in practice GPT outlines only (API-reachable; no UI binds `data-generation-card`, `lecture.js:357`).
- **StudioWorker** → NotebookLM source ops, GPT lecture runs (`GptLectureWorker`) and direct imports.

There is no new abstraction to add. The cleanup is subtraction.

### E. Settings and provider selection

| Section | Consumer | Class | Change |
|---|---|---|---|
| Study generation (ChatGPT connect, model) | GPT lecture quiz, outlines, study chat; transcript cleaner only for jobs already queued under codex | **Active** | Keep first. Add "Generation readiness: Check now"; surface "not checked" as a warning on the lecture quiz panel. |
| AI providers (OpenAI/Gemini/Claude/OpenRouter), Voyage | LLMService task assignments; Anki embeddings | **Active / advanced** | Collapse under **Providers**. Show Voyage only when Anki is enabled. |
| Task assignments: transcripts, anki_curation, accuracy_review, quiz_extraction | `llm/service.py:49`, `anki_routes.py:508`, `openrouter.py:414`, `practice_extraction.py:285` | **Active** | Keep. Label each task with where it is used. |
| Task assignment: quiz_answer_generation | Only the import cache signature | **Deferred** | Move under "Not available yet". Remove it from the signature (D-lane). |
| Prompt files: transcript, outline | Active | **Active** | Keep |
| Prompt files: quiz | Dead path (B-3) | **Historical** | Hide |
| Gemini Notebook connection | Auto lane (to be retired), legacy upload tab | **Historical / advanced** | Move to Advanced. Fix the circular copy: "Reconnect Google" button in place. |
| ExtendLM uploads | ExtendLM lane | **Active** | Keep, under "NotebookLM copy" |

No dormant provider work is reactivated by any of these changes.

### F. Data and compatibility rules for every removal above
- **UI removal / reclassification:** quiz checklist row, held sources as history, legacy tabs/cards. No data change; reversible.
- **Stop new writes:** `LectureNotebookSync` when disconnected; the import supporting-reference upload while answers are disabled.
- **Dead-code deletion:** B-1, B-2, B-3, B-7, one release after the UI change, with tests proving the guards still park any legacy row.
- **Schema/data migration:** none proposed now. Dropping `generation_jobs` NotebookLM columns or legacy tables is deferred until a migration archives paused legacy rows. Never rename `provenance_kind` values without migrating the Anki pin checks.
- **Always preserve:**
  - published quiz tokens, links and media
  - imported outlines
  - draft reviews and `review:*` artifacts
  - source revisions and hashes
  - immutable attempts (`bank_attempts`) and sessions
  - pass history
  - retained provider attempts and the dispatched-attempt resume guard

### Explicit recommendation — NotebookLM generation and tracker cleanup
1. **Now (presentation, no data):**
   - Drop `QUIZ_PUBLISHED` from readiness.
   - Classify held NotebookLM rows as history.
   - Hide legacy studio rerun/create, the quiz-prompt card, the Gemini Notebook card and the NotebookLM tab behind Advanced.
   - Display-map `legacy_api`/`notebooklm` labels.
2. **Next (stop writes):** stop creating held rows; stop the discarded import upload.
3. **One release later (code):** delete B-1, B-2, B-3, B-7; narrow `study_backend`.
4. **Keep indefinitely:**
   - legacy read paths
   - parked rows' messages
   - the `NOTEBOOKLM_UPLOAD_ONLY` guards
   - ExtendLM
   - source reconciliation

---

## 4. Consolidated ranked change list

Each entry gives the priority (P0 blocker/exposure · P1 major confusion/repeated friction · P2 meaningful · P3 polish) and the type: **Defect** = observed wrong behavior · **Risk** = likely problem · **Pref** = aesthetic preference.

**SH-01 · P1 · Defect · Lecture readiness coupled to quiz publication**
- **Where:** `/lectures`, `/lectures/{id}`, all viewports; [PROD] 53/238 lectures; [FIX] repro.
- **Problem:** Lectures whose materials are finished say "Processing 92%". A GPT-published quiz never completes the step.
- **Impact:** The student believes the material isn't ready; this is the top abandonment point.
- **Reproduce:**
  1. Open `/lectures` and find a lecture whose checklist shows 11/12.
  2. Run `evidence/repro_quiz_step.py`.
- **Code:** `domain.py:34-38`, `progress.py:56-78`, `web/routes.py:49-51,82-108,219-247`, `templates/lecture.html:190-211` at `ccbd4064`.
- **Change:** Section 3A; copy **Materials ready** and **No quiz yet / Quiz ready**.
- **Effort:** small, tests medium. **Depends on:** none.
- **Accept when:** After a GPT publish, the library row reads "Materials ready" (100%) and the lecture header reads "Materials ready · Quiz ready". A lecture with materials and no quiz never shows "Processing".

**SH-02 · P1 · Defect · Draft awaiting review has no home**
- **Where:** lecture page, Home, `/review`; [FIX].
- **Problem:** An `awaiting_review` run is invisible except on Processes, and in Quiz Builder history after selecting a course and exam.
- **Impact:** Generated work is forgotten; the human-review gate never runs.
- **Reproduce:** Seed the fixture (`evidence/test_seed_fixture.py`), then open `/lectures/5` and `/review`.
- **Code:** `web/routes.py:188-280` (context has published quizzes only, `:267`), `routes.py:290-306`.
- **Change:** Server-render the newest lecture-generation run on the lecture page with these states:
  - "Generating questions…"
  - "**Draft ready for your review** — Review draft (N questions)" → `/studio/runs/{id}/review`
  - "Stopped — Resume" / "Couldn't finish: <plain reason> — Try again"
  - "Quiz ready"

  Add a "Quiz drafts" section to `/review` and include drafts in the Home count.
- **Effort:** small–medium. **Depends on:** SH-01 (shared derivation).
- **Accept when:** A queued→awaiting_review run shows "Draft ready for your review", with the review link, on its lecture page, and appears in `/review` and the Home count.

**SH-03 · P1 · Defect · Normal quiz entry points don't record study**
- **Where:** nav Quizzes/Practice Questions, the lecture "Take Lecture Quiz" for legacy quizzes, public library rows; [PROD] [SRC].
- **Problem:** These open the anonymous player, which keeps progress in localStorage and only grades (`public_quiz_routes.py:536-569`). "Study with progress" is gated to localhost there (`:199-205`, `:433`). On the deployed host it is reachable only from the management library's ⋯ menu.
- **Impact:** Progress and Missed or guessed stay empty, and the student lands outside the app with no way back.
- **Reproduce:**
  1. On the deployed Hub, open a ready lecture → Take Lecture Quiz. The URL is `/public/quizzes/<token>` (`lecture.html:83`).
  2. In the fixture, answer in the public player; `/study/progress` is unchanged (evidence-log F6 vs F8).
- **SH-03a (template/route, small):**
  - In `lecture.html:82-83`, link legacy quizzes to `/study/sessions/new?quiz_token={{token}}` the same way GPT quizzes are linked.
  - Point the nav and Home "Quizzes" at the management library, rendered in the Hub chrome, with **Study** as each row's primary action and **Share link** secondary.
  - For visitors, rename the public ↻ to "Clear this browser's progress".
- **SH-03b (optional, medium, needs security review):** recognize the owner on `/public/*`. Owner identity is resolved only off public paths today (`app.py:829-832`).
- **Unverified:** that a NotebookLM-era publication token starts a personal session. The fixture had only a GPT publication. Verify that before SH-03a ships.
- **Keep:** the public boundary (`public_boundary.py`), tokens, rate limit.
- **Accept when (a):**
  - Take Lecture Quiz on a legacy-quiz lecture opens `/study/sessions/new`, and an answer appears in `/study/progress`.
  - Nav Quizzes stays inside the Hub chrome.
  - Anonymous `/public/*` behavior is unchanged.

**SH-04 · P1 · Defect · No resume from where the student starts**
- **Where:** lecture page, library; [FIX].
- **Problem:** Each Take Lecture Quiz creates a new session. Resume exists only in Study blocks, untitled.
- **Impact:** Lost position; repeated first-attempt noise in the stats.
- **Reproduce:** Start a session, answer 1 question, go back to the lecture, and look for Resume (evidence-log F8).
- **Code:** `study_progress/routes.py:67-93`, `study_progress/sessions.py:178-224`, `templates/study_blocks.html:54-56`.
- **Change:**
  - If an open session exists for that token, show the primary **Resume quiz (1 of 4 answered)** and the secondary **Start over**.
  - Study blocks list titles: "Cardio L23 Stroke · 3 of 12 · Oct 7".
- **Effort:** small. **Depends on:** SH-03a for legacy quizzes.
- **Keep:** immutable attempts; never delete sessions.
- **Accept when:** After one answer, the lecture page shows "Resume quiz (1 of 4 answered)" linking to the existing session.

**SH-05 · P1 · Defect · Processes attention view is noise, and Remove is unconfirmed and irreversible**
- **Where:** `/processes`. [PROD] 42 held NotebookLM cards; all 46 source cards (42 held + 4 ready) have no lecture. Contradicts `/review`. [FIX] Remove on a draft.
- **Problem:**
  - Optional NotebookLM holds read as NEEDS REVIEW.
  - The lecture scope drops source cards, and their "Open details" goes to `/studio`.
  - The count is taken before filtering, and there is no Failed filter.
  - Remove hides any card, including an `awaiting_review` draft, with no confirmation and no unhide.
- **Impact:** Real failures are invisible, and the student can't tell what is safe.
- **Reproduce:**
  1. Open `/processes`, then `/processes?lecture_id=132` (prod).
  2. In the fixture, Processes → Remove on "Stroke draft" (evidence-log F5).
- **Code:** `processes.py:156-173,229,266,458-483`, `processes.js:3-7,57,86`, `studio_repository.py:219-228`, `app.py:1178`.
- **Change:**
  - C-1 and C-6.
  - Relabel Remove as **Hide**. Confirm before hiding a failed or awaiting-review item: "Hide this draft from Processes? It stays in Quiz drafts." Add "Show hidden" to the history filter.
  - The attention view lists only failed work, work awaiting your review, and work you paused.
- **Effort:** small (display) + small (stop writes).
- **Accept when:**
  - With a disconnected NotebookLM, filing a revision adds nothing to attention.
  - Every card links to its lecture, and the scoped view shows that lecture's work.
  - The count matches the visible list.
  - Hiding a draft requires confirmation and can be undone.

**SH-06 · P1 · Risk · Lecture page hierarchy**
- **Where:** `/lectures/{id}`; [FIX] `lectures_1@1440`, `lectures_5@390`; [PROD-FU] confusion at task 4.
- **Code:**
  - `lecture.html:11` (Send to NotebookLM first)
  - `:45`, `:65` (Remove forms inside the material cards)
  - `:78-83` + `_gpt_lecture.html:21` (two primaries)
  - `:195` ("First release" eyebrow)
- **Change:** D1 and D5.
- **Effort:** small (template only).
- **Accept when:**
  - At 1440×900, the status line and primary study action sit above the fold.
  - No Remove control appears in the material cards.
  - The generator is collapsed when a quiz exists.
  - At 390 px, the title is the first element after the breadcrumb.

**SH-07 · P1 · Risk · Quiz Builder is NotebookLM-first**
- **Where:** `/studio`, `/studio/runs/{id}/review`; [FIX] evidence-log F12 and F13; [PROD-FU] task 11.
- **Code:** `notebook_studio.html:38-73`, `studio_quiz_review.html:2,15`, `studio_quiz_review.js:412`.
- **Change:** D6.
- **Effort:** medium. **Depends on:** SH-02.
- **Accept when:**
  - `/studio` with no selection lists drafts awaiting review across all courses.
  - No NotebookLM control appears on the page.
  - GPT reviews are titled "Review lecture quiz draft — …", and question headings read "Question N of M".

**OPS-1 · P1 · Risk · Deployed generator has two known failure modes fixed only in an unmerged candidate**
- **Where:** GPT lecture quiz on image-heavy lectures; [SRC] `488efefa` + handoff `O-quiz-failures-20260917.md`.
- **Problem:**
  - Two production runs failed after provider completion: preview packing raised `context_limit`, and a missing image citation produced `invalid_output`. The public labels hide the cause.
  - The candidate passed a Windows artifact replay and fresh Mac provider runs.
  - **[PROD]** No sampled production lecture has a published GPT quiz, and Processes currently shows no studio runs.
- **Impact:** The primary quiz workflow can fail on real lectures.
- **Change:**
  - Review `488efefa` for deployment through the documented backed-up Windows procedure. This is a **separate request**, not part of this audit.
  - Map the error codes to plain copy:
    - `context_limit`: "This lecture has too many images for one quiz pass — try 'only slides 2–30'"
    - `invalid_output`: "The draft failed a source check; nothing was saved. Try again."
- **Effort:** small (copy) / deployment (separate).
- **Accept when:** After deployment, `/health/ready` reports the candidate revision, and a fresh run on Cardio L7 reaches `awaiting_review`.

**SH-08 · P2 · Risk · Navigation and Home**
- **Where:** every page; `base.html:29-51`; [FIX] `home@1440` (three links to the library); [PROD-FU] tasks 1, 8, 12.
- **Change:** D4.
- **Effort:** small–medium.
- **Accept when:**
  - The top nav has ≤5 study destinations, and Upload is not a filled primary.
  - Progress and Missed are reachable in one click.
  - Home has one library link and an upcoming-exam card.

**SH-09 · P2 · Defect · Pass numbers disagree; exam row click target; default expansion**
- **Where:** `/lectures/exams/{n}/passes`, lecture pass tracker, `/lectures`.
- **Reproduce:** In the fixture, open `/lectures/exams/2/passes?subject=Cardio` ("Study target · 7 passes" next to "3 / 5"). [PROD-FU] reproduced the 5/6 and 6/7 rows and the exam-name click navigating away.
- **Code:** `repositories.py:32-38`, `exam_passes.html:17,48`, `lecture.html:147`.
- **Change:** D7.
- **Effort:** small.
- **Accept when:**
  - The exam page and lecture page express passes as "N of 7", and "configured" appears nowhere.
  - **+ Add pass** is enabled until 7.
  - Clicking an exam row expands it.
  - The library opens the nearest upcoming exam.

**SH-10 · P2 · Defect · Developer vocabulary**
- **Where:** see the D8 table.
- **Code:**
  - `processes.js:23,57,86`
  - `generation_routes.py:350`
  - `home.html:41`
  - `_gpt_lecture.html:6`
  - the quarantine template diagnostics
- **Reproduce:**
  - Fixture F10/F11 (env-var and Codex messages).
  - [PROD-FU] task 10 (`legacy_api`, `#132`, `topic=0.30`).
- **Effort:** small.
- **Accept when:** A grep of rendered student pages finds none of: `legacy_api`, `codex_subscription`, `lecture #<id>`, `OMS_HUB_`, `topic=`, `bytes`, `revision <n>`.

**SH-11 · P2 · Risk · Answer-bearing metadata in the pre-answer payload**
- **Where:** `/public/quizzes/{token}/content`; [FIX] (`learning_objective` present before answering), [SRC] `native_quiz.py:444-447`.
- **Problem:** The UI renders the objective only after submit, but the JSON (and DevTools) has it. Objectives can name the answer (the Sept 8 audit's Bcl-2 case).
- **Change:**
  - Move `area`/`learning_objective`/`topic` into the `/answer` feedback, as personal sessions already do (`sessions.py:173-175`).
  - Label the PDF button **Download PDF (answer key at end)**.
  - To consider separately: answer-position balance is unmeasured; choices are never shuffled.
- **Effort:** small.
- **Accept when:** The pre-answer `/content` contains no objective, topic or area fields, and `/answer` returns them.

**SH-12 · P2 · Defect · Material viewers lose context**
- **Where:** `/artifacts/{id}/cleaned`, `/artifacts/{id}/pdf`; [PROD-FU] task 3.
- **Code:** `artifact_text.html:4` (`href="/"`, "← Back to dashboard").
- **Change:** D5.
- **Effort:** small.
- **Accept when:** The transcript page has the title "Lecture 23: Stroke — cleaned transcript", a back link to the lecture, and "Current version · uploaded <date>".

**SH-13 · P2 · Defect · Anki failure recovery**
- **Where:** `/anki`, `/anki/jobs/{id}`, Processes Anki cards; [PROD-FU] task 10; [SRC + subagent fixture] Remove mismatch.
- **Code:** `anki/repository.py:1327-1340` vs `:1764-1776`; `processes.py:458-477`.
- **Change:**
  - A failed-Anki Remove in Processes goes to `remove_failed_job`, or is disabled with "Remove from its Anki page".
  - Use text-labeled **Retry** and **Remove run** buttons, with the D8 copy.
- **Effort:** small.
- **Accept when:**
  - Processes and `/anki` agree after a remove.
  - Retry and Remove have text labels and a cost note.

**SH-14 · P2 · Risk · Processes polling scales linearly**
- **Where:** `/processes`. See C-5 (measured).
- **Effort:** medium.
- **Accept when:** At 5 000 synthetic rows, `list()` stays under 100 ms with a constant query count, and polling backs off when idle.

**SH-15 · P2 · Defect · Retired NotebookLM code still reachable or misleading**
- **Where:** Quiz Builder run history ↻, `/studio/runs`, imports, config. See B-3, B-4, B-5 and the import upload in 3D.
- **Reproduce:** In the fixture, GET `/studio/runs` for Cardio/Exam 2: the GPT draft gets ↻, and `rerun` refuses it with a 422.
- **Effort:** small.
- **Accept when:**
  - ↻ renders only for `direct_import` runs.
  - `rerun` on a `notebook_generation` run returns 409 "NotebookLM no longer generates quizzes — use Generate lecture quiz on the lecture page".
  - Imports never upload to NotebookLM while answer resolution is disabled.

**SH-16 · P3 · Pref · Settings reorganization and NotebookLM entry points**
- **Where:** `/settings`. See 3E and 3D.
- **Effort:** small–medium.
- **Accept when:** Settings' first screen shows only Study generation and its readiness. NotebookLM appears only as "NotebookLM copy (ExtendLM)" plus an Advanced legacy section.

**SH-17 · P3 · Pref · Library, header and palette polish**
- **Changes:**
  - "1 LECTURES" → "1 lecture"
  - PPTX/TXT chips → "Slides · Transcript"
  - per-course empty states in the owner library
  - the header pill reads "1 connection needs attention → Settings" when any connection is failed or unchecked
  - ⌘K includes lecture titles
- **Effort:** small.
- **Accept when:**
  - Pluralization is correct.
  - The owner library lists every catalog course.
  - The pill is not green while a connection is failed.
  - ⌘K "stroke" returns the lecture.

**SH-18 · P3 · Defect · Accessibility small items**
- **Where:** all shell pages (axe), library rows.
- **Problems:**
  - `aria-prohibited-attr` on `.t-toast-region` (14 of the 15 audited routes).
  - Icon-only ↻/×/⋯ have aria-labels but no visible text.
- **Effort:** small.
- **Accept when:** axe A/AA reports 0 violations on the 15 audited routes.

**SH-19 · P3 · Defect · Quiz progress page lacks context**
- **Where:** `/lectures/gpt-runs/{id}`; [FIX] `lectures_gpt-runs_gpt-draft@1440`. See D9.
- **Effort:** small.
- **Accept when:** The run page shows the lecture title and a back link, and the Resume copy appears only when the run is paused or interrupted.

**SH-20 · P3 · Defect (test debt) · Stale fake breaks one contract test**
- **Where:** `tests/study_generation/test_notebook_upload_only.py::test_optional_queue_failure_does_not_fail_completed_gpt_ingestion`, which fails on main.
- **Cause:** The test's fake repo has no `.database`, which `ingestion/worker.py:71` `process_operation` has required since `c41a1e3a`. The optional-sync-must-not-fail-ingestion behavior is therefore untested.
- **Effort:** small.
- **Accept when:** The test passes, with the fake given `database` or the test rewritten on a real DB.

**Deduplicated or already resolved (not re-raised):**
- Sept 8 M1 (search) — implemented and working.
- M11 (Home resume) — implemented, though it follows the most recently *opened* lecture [PROD-FU].
- M6 — partly done ("Materials ready" exists; superseded by SH-01).
- H2 — on-screen rendering fixed; payload residual in SH-11.
- M5 — the copy patch was applied but the confusion remains (SH-09).
- M4 — persists (SH-03/SH-08).
- C1 (analytics CSP) — not reproduced; no console CSP errors were observed in the fixture. Production console was not read.

---

## 5. The first five changes

| Order | Change | Why first | Type |
|---|---|---|---|
| 1 | **SH-03a + SH-04: every quiz entry records study and resumes** | This is the biggest obstacle named in the verdict. All 107 existing quizzes become countable in Progress and Missed or guessed. Template/route only. Verify a legacy token starts a session first. | Presentation/routing (no auth or schema change) |
| 2 | **SH-01 + SH-02: one honest lecture status and a visible quiz state** | Fixes the most common wrong signal (53 lectures), gives GPT drafts a home, and unblocks the tracker cleanup. Shared derivation, no schema. | Presentation/derivation |
| 3 | **SH-06: lecture page hierarchy** (status line, primary study action, maintenance actions into ⋯, collapsed generator) | It is the page every session passes through, and it consumes the state from changes 1 and 2. Template-only. | Presentation |
| 4 | **SH-05: Processes attention = things you must act on** (display reclassification + lecture links + scoped filter + Failed filter), then stop creating held rows | Restores trust in failure signals. The display part has no data writes; the write-stop is a one-line guard in `LectureNotebookSync`. | Presentation, then lifecycle (stop writes) |
| 5 | **SH-07 + SH-08: Quiz Builder → "Question imports & drafts", nav regroup** | Removes the largest NotebookLM remnant and the duplicate destinations once 1–4 exist. | Presentation (IA) |

**Order of implementation:**
1. Do 1 first; it is small and independent.
2. Then 2 → 3, behind tests that encode the new status vocabulary.
3. Then 4: display half first, then the write-stop.
4. Then 5.
5. SH-03b (owner recognition on public pages) is not in the first five. It needs a security review.

**Parallel track:** OPS-1 deployment review of `488efefa`. It is independent of UX work, and it is needed before the GPT quiz states in (1) will be exercised on real lectures.

Dead-code retirement (B-1/2/3/7) waits one release after 3 and 5.

---

## 6. What to preserve

- **Search, exam countdown, quiz player:**
  - lecture search
  - the exam countdown
  - the quiz player's highlight, cross-out and change-until-submit behavior, its feedback with expert rationale, and its reload restore
  - the 3 px focus rings
  - zero horizontal overflow at 390 px
- **Pass tracker autosave** with a live "Pass N saved." announcement.
- **Human review gates:**
  - every AI-generated answer needs verification before publication (`PracticeReviewService.blockers`)
  - "Preview and publish" only with zero blockers
  - no auto-publish anywhere
- **Private/public boundary:** `public_boundary.py`, active-only publication lookup, token-keyed media. No draft leak was found.
- **Provenance and integrity:**
  - immutable source revisions and hashes
  - source snapshot binding checks in `queue_gpt_lecture`
  - retained provider attempts and the dispatched-attempt resume guard
  - `provenance_kind` values Anki depends on
- **History:**
  - immutable attempts and sessions
  - pass history
  - historical NotebookLM quizzes, outlines and studio runs (read paths)
  - recoverable material removal (`material_routes.py`)
- **Intake:** duplicate-transcript cost safeguard; confident auto-match; ambiguous → Unmatched uploads.
- **ExtendLM** as an explicit, user-initiated NotebookLM copy.

---

## 7. Coverage and limitations

**Production (read-only, authorized Chrome, 1800×971 @1.6):**
- `/health/ready`
- `/lectures` (status and percent census via DOM read)
- `/api/processes` (GET; family/state census, timing, size)
- GET of 53 at-92% lecture pages and 15 at-100% lecture pages for the presence and target of Take Lecture Quiz

The first-use subagent visited 24 routes (list in `evidence/first-use-walkthrough.md`). No writes, no answer submissions. Side effect: Home's "Continue" card follows the most recently opened lecture, so browsing changed it.

**Fixture (main @ `ccbd4064`, loopback :8799, synthetic data, inert providers, null keyring):**
- 24 routes × 3 viewports: screenshots and overflow metrics.
- axe on 15 routes.
- **Interactions completed:**
  - public quiz answer + reload resume
  - personal session answer + progress/missed update
  - lecture-page return (no resume)
  - pass tracker toggle
  - Processes Remove on a draft
  - Quiz Builder run history discovery
  - upload of a matched and an unmatched file
  - Generate with an unconfigured provider (error copy)
- **Fixture artifacts to ignore:** "Batch …" text appended to stems by the test client; `.txt` slides; owner id patched to `local-owner`.

**Tests run (main):**

| Suite | Result |
|---|---|
| `tests/v2/test_processes.py` | 18 passed |
| `test_notebook_upload_only.py`, `test_gpt_platform_migration.py`, `tests/v2/test_extendlm.py`, `test_notebook_settings_routes.py` (four files) | 34 passed, **1 failed (SH-20)**; the pruning reviewer re-ran it and got the same result |
| `test_gpt_lifecycle.py`, `test_gpt_publication.py`, `test_gpt_outline_dispatch.py`, `test_studio_source_saga.py`, `tests/v2/test_daily_study_ux.py`, `test_lecture_generation_ui.py`, `test_public_quiz_routes.py` | 85 passed |
| `tests/v2/test_lecture_materials.py`, `tests/test_progress.py`, `tests/v2/test_pass_tracker.py` | 30 passed |
| `node --test tests/js/*.test.js` | **305/305 passed** (`node --test tests/js` with the directory form fails to resolve on Node 22, which is environment noise) |

ruff and mypy were not run.

**Fixture-verified by a subagent (not by the lead in production):**
- Anki Remove mismatch
- PDF export layout (questions, then answer key after a page break)
- `ProcessService.list` timings

**Source-only:**
- ExtendLM OAuth/send
- Anki apply
- question-bank imports
- study chat
- outline generation
- legacy `notebook_generation` rerun (the GPT-run ↻ refusal *was* fixture-checked by the pruning reviewer)

**Not established:**
- production responsive behavior
- production server-side timing (only browser round-trip)
- real provider generation or acceptance (mocks only)
- medical correctness of any question
- why production Processes shows no studio runs
- whether the Anki failed run was hidden through Processes

**Independent pruning:** A fresh reviewer agent read a draft of this report against the evidence, and generic, duplicated or unsupported items were removed or downgraded. Its edits and the lead's dispositions are in `evidence/pruning-notes.md`.

*Recommendations only. Implementation requires a separate request.*
