# Evidence log — Study Hub review, 2026-10-07

All times are America/New_York. Production steps were read-only GETs through the owner's authenticated Chrome session. Fixture steps ran against `main` at `ccbd4064`, served on 127.0.0.1:8799 from a disposable SQLite database built by `test_seed_fixture.py`. Fixture providers were inert: no Codex executable, a null keyring and no API keys.

## Baseline identity

| Check | Result |
|---|---|
| `git ls-remote`/clone `main` | `ccbd4064f479f34c2e0b83770581d1bb9c2c88a7` |
| Local `codex/review-prep-2026-10-07` | `983f7162`, 1 commit over main. Docs only (5 files, +428). `git status` clean |
| Candidate `codex/quiz-generation-diagnosis-20260917` | `24bbacf3` → `488efefa` (app change, 7 files, +247/−30). Main is an ancestor. Not merged |
| Unauthenticated `curl` to `/`, `/health/live`, `/health/ready` | 302 to `hidden-dew-30be.cloudflareaccess.com` |
| Authorized `/health/ready` | revision `0a2d6f526bd4e896bbd10044b38460f1aad9ad34`, tree `4fa01e48187cc8e94a14a8559e175c83985da0f0`, schema 42, DB reachable, 3 workers alive with no errors |
| `git rev-parse 0a2d6f5^{tree}` | `4fa01e48187cc8e94a14a8559e175c83985da0f0` (matches) |
| `git log 0a2d6f5..main` | `ccbd4064` only (docs + evidence zip) |

## Production census (read-only, deployed 0a2d6f5)

| Probe | Result |
|---|---|
| `/lectures` status pills (238 rows) | Materials ready 107 · Processing 62 (52 + 10 in different casing) · Not Started 69 |
| `/lectures` percents | 100% ×107, 92% ×53, 50% ×5, 42% ×1, 17% ×3, 0% ×69 |
| GET each of the 53 lecture pages at 92% | 0 contain "Take Lecture Quiz" |
| GET 15 of the 107 lecture pages at 100% | 15/15 "Take Lecture Quiz" → `https://studyhub.perch-bird.com/public/quizzes/<token>` (anonymous player) |
| `GET /api/processes` from page JS | 1 294 ms round trip, 109 946 bytes, 143 items: ingestion complete (`legacy_api`) 96 · source needs_review (NotebookLM held) 42 · source ready 4 · anki envelope_pending 1. `lecture_id=null` on 46. No studio or generation rows |
| Viewport | 1800×971 @ DPR 1.6. `resize_window` had no effect |

## Fixture interactions (main code, synthetic data)

| # | Action | Observed |
|---|---|---|
| F1 | Seed 11 lectures (4 courses). Lecture 1: GPT quiz published. Stroke (id 5): GPT run → `awaiting_review`. A few passes recorded | `FIXTURE_INFO.txt` |
| F2 | 24 routes × 1440/1024/390 screenshots + `scrollWidth` vs `clientWidth` | No overflow anywhere (`viewport-metrics.json`) |
| F3 | `/lectures/1` after the GPT publish | "Study Hub quiz is ready." + Take Lecture Quiz. Checklist "11/12 COMPLETE". The library still says Processing 92% (`repro_quiz_step.py`) |
| F4 | `/lectures/5` with a draft awaiting review | No mention of the draft. Shows the empty generator. `/review` says "No lecture steps need review" |
| F5 | `/processes` → Remove on the draft card | No confirmation. "Removed from Processes. Files and history are retained." Run still `awaiting_review`. `process_controls` row with `hidden_at`. Draft is then visible only in `/studio` Run history after selecting Cardio + Exam 2 |
| F6 | Public player: choose B → Submit → reload | Feedback + expert rationale. Reload restores the answer (localStorage). The library pill is unaffected by the personal session |
| F7 | `/public/quizzes/{token}/content` (pre-answer) | Includes `learning_objective`. No correct id or rationale |
| F8 | Lecture → Take Lecture Quiz → Start session → answer | `/study/progress` "0 correct / 1 graded". `/study/review` lists the question. Back on the lecture: only "Take Lecture Quiz" (new attempt). `/study/blocks` "Resume a saved session · 4 questions · 2026-10-07 23:42 UTC" (no title) |
| F9 | Pass 2 checkbox click | `PATCH /api/lectures/5/passes/2` → saved with today's date. Live region "Pass 2 saved." A second click clears it |
| F10 | Upload `Cardio Lecture 25 - Valvular Disease - Transcript.txt` + `notes-final-v2.txt` | First auto-matched to L25, then `needs review` with "…set OMS_HUB_TRANSCRIPT_PROMPT_PATH" (fixture config). Second → Unmatched uploads ("26 bytes", "topic=0.37 · competing candidates · low confidence"). Upload status "Batch quarantined." L25 transcript card still says "Add lecture notes or a transcript…". Library: Needs Review 17% |
| F11 | Generate lecture quiz (L4, L7) with no Codex configured | "Configure the managed Codex executable and verified pin first." |
| F12 | Quiz Builder default | Tab "NotebookLM uploads" selected; three Attach cards + Google Images drop zone. Run history empty until a course and exam are chosen |
| F13 | Private review page for the GPT draft | Title "Review imported questions". Question heading "Question q-fc9e1d5f…" (64 hex characters). "Back to Quiz Builder" |
| F14 | axe-core 4.10.2 WCAG A/AA, 15 routes | 1 rule: `aria-prohibited-attr` on `.t-toast-region` (14 routes). The quiz player is clean |
| F15 | Keyboard Tab through the quiz player | Focus order: skip link → Back → Download PDF → Highlight → Flag → A → ✕ → B → ✕. Visible 3 px outline on every stop |

## Fixture-only artifacts (not product findings)
- The stem suffix "Batch gpt-run:batch-0001" is added by the test `_QuizClient`.
- Slides are `.txt` (from the test helper).
- The GPT run owner was patched to `local-owner` so the run page would render.
- Keyring 500s before `PYTHON_KEYRING_BACKEND=keyring.backends.null.Keyring`.

## Subagent measurement (fixture, SQLite, warm, median of 3)
`ProcessService.list()`: 1 000 rows → 428 ms / 2 506 SQL statements; 5 000 rows → 2 357 ms / 12 506 statements (`processes_anki_and_bench.py`).
