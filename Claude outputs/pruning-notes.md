# Pruning pass — fresh reviewer edits and how each was handled

The reviewer was a fresh subagent that had not been involved in drafting.
- **What it read:** the draft and the evidence.
- **What it checked:** about 30 claims, against source at `ccbd4064` and the fixture.
- **What it re-ran:** every cited test suite. Results matched: 34 passed / 1 failed, 85, 30, 18, and node 305/305.

The lead reviewer re-verified each correction in source before applying it.

| # | Reviewer edit | How it was handled |
|---|---|---|
| 1 | Overstated localhost gate: `_owner_library_navigation` returns True in management mode, so `/studio/library/*` shows "Study with progress" on any host | **Applied** in the verdict, D3 and SH-03 |
| 2 | SH-03's fix assumed owner identity on `/public/*`. `study_owner_id` is set only off public paths (`app.py:829-832`) | **Applied.** Split into SH-03a (template/route, small) and SH-03b (optional, needs security review). Also added the unverified legacy-token point |
| 3 | First Five order contradicted the verdict's "biggest obstacle" | **Applied.** SH-03a + SH-04 moved to #1 |
| 4 | B-1 listed `_complete_quiz` as retained, but its only callers are inside `_run` | **Applied.** Moved to the delete list |
| 5 | Section 3A named the wrong method (`GenerationService.queue`) | **Applied.** Now `GenerationService._queue` (`service.py:47`), with `GptLectureService.queue` named as the live path. Also noted the guard writing `needs_review` |
| 6 | Section 3A's change list missed `_V2_RELEASE_VALUES`, and the 12-step rule was deliberate | **Applied** |
| 7 | ↻ also renders on GPT runs and fails with a 422 | **Applied** to B-4 and SH-15 (verified in `notebook_studio.js:304`, `studio_repository.py:2311-2312`) |
| 8 | Evidence tags and extrapolation ("weeks… 0 graded", "every quiz in production") | **Applied.** Reworded to the sampled 15/15, and progress now tagged [PROD-FU] + [SRC] |
| 9 | Broken evidence paths | **Applied.** The evidence folder sits beside the report, and this file now exists |
| 10 | Duplicates: confirm-on-hide, C-3 split across SH-05 and SH-13, library polish | **Applied.** SH-05 owns Hide/confirm, SH-13 is Anki-only, and polish is in SH-17 |
| 11 | Orphan D9 items and a hedged pill recommendation | **Applied.** Folded into SH-17 with one recommendation |
| 12 | Ranked entries missing anchors, repro or acceptance criteria (SH-06/07/08/09/10/12/17/19) and SH-01 effort | **Applied** |
| 13 | Type labels; Remove is recoverable, not destructive | **Applied.** SH-06 and SH-07 are now Risk. D1 uses an undo toast, not a confirm |
| 14 | "+ Add pass" already exists; "pass table layout" in §6 contradicted D7 | **Applied** |
| 15 | "resolve always blocks" was too strong; choice shuffle was out of scope | **Applied.** It blocks only unanswered drafts; the shuffle is now a "consider" note |
| 16 | "42 + 46" read as additive; the D8 count example was invented | **Applied.** The 46 source cards are 42 held + 4 ready. The example is marked illustrative |
| 17 | Merged test row, subagent-fixture line, B-13 renamed SH-20, path prefixes in B table | **Applied** (prefixes added for B-1/B-2; other B rows keep the stated relative convention) |

Settings reorganization (formerly SH-15) was downgraded to P3 Pref as SH-16, because it rests on taste more than observed failure.
