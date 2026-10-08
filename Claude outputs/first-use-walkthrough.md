# First-use walkthrough — unprimed reviewer, deployed Hub (read-only)

**Method.** A fresh subagent received only three things: the entry URL `https://studyhub.perch-bird.com/`, the read-only safety rules, and a persona.
- **Persona:** an OMS-II with an in-house exam soon, about 20 minutes, comfortable with ordinary web apps, no knowledge of the Hub's internals.
- **Not given:** code, documentation, earlier findings or a route map.
- **What it did:** used the owner's authenticated Chrome. It clicked nothing that writes. It did not answer quizzes.
- **Status of this report:** this is simulated first use by an AI agent, not independent user research. The text below is the agent's report, lightly reformatted. Lecture content and question text were deliberately left out.

## Caveats the reviewer recorded
- **Responsive goal not tested.** `resize_window` reported success, but the viewport stayed around 1800–1890 px. An attempt to load a 390 px iframe was blocked, and the reviewer stopped there.
- **Quiz opened, not answered.** The only state changes were opening accordions, changing the Processes "Show" filter, and typing into search boxes.
- **Side effect:** the Home "Next action" card follows the most recently *opened* lecture, so browsing moved it from Stroke to "Infections of CNS II".

## (a) Overall first impression
The front door is calm and legible: one big "Resume lecture" button, and a Lectures page with good search. Below that it reads like a pipeline console written for its builder, not a study tool.

- **Status reads wrong.** Almost every lecture in the course being studied shows "PROCESSING · 92%", even when the slides and cleaned transcript are done. The only missing step is the quiz.
- **Quizzes leave the app.** The Quizzes and Practice Questions tabs open a separate "Study Hub Quizzes" shell with no way back.
- **Progress depends on a separate flow.** Progress and "Missed or guessed" depend on a "personal study session / study block" flow, so a quiz taken from the normal path doesn't appear to count.
- **Jargon is everywhere,** for example "legacy_api", "revision 354", "Envelope pending", "GPT generation is unaffected", "accepted published native questions", and "Openrouter exhausted the output token limit".
- **Status pages contradict each other.**

A tired student could find and read a lecture, but would not trust the statuses and would likely give up on progress tracking.

## (b) Per-goal results

1. **What is this, and where do I start?** Mostly completed.
   - Home (`/`) shows "Continue Lecture 23: Stroke" with a "Resume lecture" button, and a "Learning access" box (Lecture library, Lecture quizzes, Practice questions).
   - Confusing:
     - the footnote "Released study sets open in the classmate-safe public view."
     - the nav has 8 items plus More
     - the most prominent dark button is "Upload Materials"
     - nothing says which course or exam is current
   - The first click on "Lectures" didn't seem to register; the second did.

2. **Find a lecture.** Completed, with hesitation.
   - `/lectures` opens with the first course (Resp) expanded and the others collapsed. Nothing marks the current exam, and the course order isn't chronological.
   - Search worked: "stroke" returned 1 of 238, and "23" returned 6 matches.
   - Trap: clicking an exam name ("Exam 2" under Cardio) navigates to `/lectures/exams/2/passes?subject=Cardio`. Only the tiny caret ("Toggle Exam 2 lectures") expands the list. The reviewer had to backtrack.
   - The exam passes page has a countdown (4 days 12 hours to Oct 12, 8:00 AM) and a pass table. But it says "STUDY TARGET · 7 PASSES" while counts read "/ 5", with the sentence "Finish the configured passes to add another toward the seven-pass target."
   - The list also shows "Study passes 5/6" and "6/7".
   - The "Go to… ⌘K" palette doesn't find lectures: "stroke" returned "No destinations match that search."

3. **Open slides and transcript; which version is current?** Opened both; could not tell the version.
   - `/lectures/132` shows "Lecture Materials: Lecture 23 - Stroke.pdf" with "Open Lecture PDF", and a Transcript card with "Open Transcript".
   - Clicking "Open Lecture PDF" did nothing visible: no new tab appeared in the agent's tab group. Going directly to `/artifacts/354/pdf` opened Chrome's PDF viewer (58 pages) with no app navigation.
   - The transcript (`/artifacts/350/cleaned`) has the raw filename "Lecture 23 - Stroke - Transcript.txt" as its heading and "Study Hub" as its tab title. Its only back link is "← Back to dashboard", which goes to Home, not the lecture.
   - Nothing says "cleaned", "current" or gives a date; only the URL contains "cleaned".
   - The list shows "PPTX TXT", but the lecture page shows a .pdf. Processes says "slides · revision 354" and "transcripts · revision 350", while the lecture page never mentions revisions.

4. **Ready to study? Quiz? Anything pending?** Only by digging.
   - The list shows "PROCESSING 92%" for Stroke and every Resp Exam 1 lecture.
   - The lecture page has no top-level status. The truth is in a collapsed "FIRST RELEASE · Processing checklist · 11/12 COMPLETE" at the bottom: every slides and transcript step is COMPLETE, and only "Lecture Quiz Generation" is WAITING. The checklist's jargon includes "iCloud PDF Staged", "Slides Filed" and "Slides Matched".
   - Without a quiz, the Quiz card shows only instructions and "Generate lecture quiz". It never says "No quiz yet".
   - With a quiz (`/lectures/81`, 12/12) it reads "Study Hub quiz is ready." and "Take Lecture Quiz", but "Generate lecture quiz" sits just below with no hint whether it replaces the quiz.
   - "View this lecture's processes" (`/processes?lecture_id=132`) said "Showing processes for lecture #132" and then "143 processes… No processes match this view." The global Processes page lists "Cardio Lecture 23 · Stroke · slides · revision 354 — NEEDS REVIEW". Switching to "All processes" showed only two COMPLETE INGESTION cards with "process · legacy_api".

5. **How do I get a quiz generated?** Found the button; consequences unclear.
   - The card says "Lecture Quiz — Built from this lecture's materials and cleaned transcript only." It has an optional instructions box (default 12 questions: 10 vignettes, 2 recall), a "Saved teacher instructions" disclosure, and "Generate lecture quiz". The fine print reads "Questions are saved to this course and exam for review."
   - It gives no time estimate and doesn't say where review happens or whether the quiz publishes immediately.
   - In presets, "Apply instructions" is disabled with a permanent spinner.
   - Settings shows "Account: not checked. Generation readiness: not checked." The lecture page does not warn about this.

6. **Practice questions vs. lecture quizzes.** Barely distinguishable.
   - The two libraries look the same. Practice sets are exam-level; quizzes are per lecture.
   - Both list only EPC, Heme/Lymph, MSK, Neuro and OPP (Practice Questions has no OPP).
   - There is no Cardio and no empty-state message saying so.

7. **Open a quiz; giveaways; leave and come back.** Partly completed.
   - `/public/quizzes` → Neuro → Exam 3 → a lecture row shows "NOT STARTED" and two unlabeled icon buttons:
     - ↻ "Restart …", shown on a quiz that was never started
     - ⋯, which offers only "Lecture Outline"; it is missing on one row
   - The quiz page has no site header. It has "← Back to quizzes", "Download quiz PDF", Back/Next (Next is disabled until you answer), "Question 1 of 15", Highlight selection, Clear highlights, a "Flag this question" dropdown, a cross-out ✕ per choice, and "Submit Answer".
   - No answer leaked in visible text. "Download quiz PDF" might contain the answers; the reviewer didn't download it.
   - There is no save-and-exit or resume text. "Back to quizzes" kept the list expanded.
   - There is no "I guessed" control.
   - The default quiz is 12 questions, but this one had 15.

8. **Missed, guessed, progress → what to study next.** Found; nothing to act on.
   - More → "Study progress" (`/study/progress`) and "Missed or guessed" (`/study/review`) were both empty.
   - Copy included "0 questions have ambiguous attempt ordering and are excluded from first-attempt accuracy…" and "Start a personal session from an accepted quiz or import your results."
   - `/study/blocks` mentions "accepted published native questions" and "Results-only vendor entries", and its course picker lacks Cardio.
   - The quiz linked from the lecture page goes to the public library, which seems separate from a "personal session".
   - The most useful study-planning tool was the exam passes page.

9. **Study passes vs. processing.** Clearly separate; the counts are confusing.
   - The lecture's "Pass tracker 2/5 completed / configured" has rows Pass 1–5 (checkbox, date, a "Resource used" dropdown with about 16 options) and a disabled "+ Add pass" with the hint "Finish the current passes to unlock another."
   - It was unclear whether a single click records a pass, because there is no Save button. The reviewer didn't touch it.

10. **Failed or stopped work.** Found it in Anki; couldn't tell what's safe.
    - `/processes` says "143 processes. Updates automatically. Showing the most recent 100 completed events."
    - "Ongoing and needs attention" holds about 40 cards labeled "NEEDS REVIEW": "Lecture filed successfully. Optional NotebookLM upload is held because the connection is unavailable; GPT generation is unaffected." Each has grey Pause and Restart buttons ("This action is unavailable in the current state") and an active Remove.
    - One Anki card shows "ENVELOPE PENDING".
    - "Open details" on the Stroke slides card goes to `/studio`.
    - Searching "fail" under "All processes" returned "No processes match this view".
    - `/review` ("HUMAN CHECKPOINT… resolve anything that stopped the pipeline") says "No lecture steps need review". It doesn't mention the 1 waiting unmatched upload.
    - `/quarantine` shows "1 WAITING" for a .pptx listed as "3306848 bytes", with "topic=0.30", "competing candidates" and "low confidence", plus a picker and "Assign and process".
    - The real failure is on `/anki`: "Neuro Lecture 21 — FAILED", with an unlabeled ↻ ("Retry failed run") and a red × ("Remove failed run").
    - That run's detail page says "Failed 6%" and "Openrouter exhausted the output token limit", with a "Retry curation" button, while the stepper shows step 3 "Review" active. Nothing says whether retrying is safe or costs money.
    - Processes calls the same pending item "Anki curation · Anemia IV", while Anki calls it "Heme/Lymph Lecture 07".

11. **Quiz settings and NotebookLM.** Found.
    - Settings reads as developer-facing: providers and models, a long OpenRouter model list, Voyage, Task Assignments, Prompt Files (Obsidian), tracker, and "Runtime & Remote Access".
    - Gemini Notebook shows "CONNECTION FAILED — NotebookLM login expired; reconnect Google in Settings." That message is already on the Settings page.
    - "Send to NotebookLM" sits on every lecture page with no warning that the connection is down.
    - Quiz Builder (`/studio`) states "NotebookLM keeps a reference copy of your files. Quiz generation uses the lecture materials saved in Study Hub." Its subtitle says "Generate a GPT quiz from a lecture page…", but its default tab is "NotebookLM uploads".
    - Upload Materials links to "Send PDFs and transcripts to NotebookLM with ExtendLM".

12. **Other navigation.**
    - Anki: a 4-step curation flow, with "Start curation" disabled and showing a spinner.
    - Question bank: "Start with a normalized JSON file — Study Hub JSON v1… UWorld and TrueLearn export adapters are awaiting supported sample files."
    - Study chat: 326 selectable sources; "ChatGPT connection and capability are checked when you ask."
    - Upload Materials is reasonable and has a clear "What happens next".
    - The More menu holds both "Review" and "Missed or guessed". "Unmatched uploads" maps to `/quarantine`.
    - Navigation disappears on `/public/*` pages and PDFs.
    - The header shows "STUDY HUB ONLINE" despite failed connections.

13. **Responsive check.** Not tested (see caveats).

## (c) Top 10 confusion moments (the reviewer's ranking)
1. "PROCESSING · 92%" on lectures that are ready to study.
2. Quizzes and Practice Questions leave the app with no way back.
3. Quizzes don't feed progress, and the public player has no guess control.
4. Status pages contradict each other (`/review` vs `/processes`; the scoped Processes view; the Anki failure is in neither).
5. No quiz and no explanation for the current course; generation consequences are unclear.
6. Pass counts don't add up (7 vs /5; 5/6; 6/7).
7. Technical failure copy and unlabeled retry/remove icons.
8. Clicking an exam name navigates instead of expanding.
9. No version, no "cleaned" label and no way back on transcript and PDF pages; "Open Lecture PDF" seemed to do nothing.
10. Pipeline jargon on student pages; "Open details" jumps to Quiz Builder.

## (d) Routes visited
`/` · `/lectures` · `/lectures/exams/2/passes?subject=Cardio` · `/lectures/132` · `/lectures/81` · `/processes?lecture_id=132` · `/processes` · `/artifacts/354/pdf` · `/artifacts/350/cleaned` · `/public/quizzes` · `/public/quizzes/<token>` · `/public/practice-questions` · `/study/progress` · `/study/review` · `/study/blocks` · `/studio` · `/quarantine` · `/review` · `/settings` · `/anki` · `/anki/jobs/<id>` · `/question-bank` · `/study/chat` · `/uploads`
