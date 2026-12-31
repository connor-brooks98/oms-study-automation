# Rolling out the Level 1 Hub (MVP 1) on the Mac mini

MVP 1 adds the DOSYS 790 block log, weekly compliance, missed-QID lookup
against the AnKing deck, and a capped Anki remediation queue
(spec: `docs/specs/level1/mvp_1_technical_spec_core_compliance_logging_anki_queue.md`).
It lives under **Level 1 Hub** in the sidebar: Today (`/boards`), Block Logger
& Review (`/boards/log`), Anki Queue (`/boards/queue`) and Schedule &
Settings (`/boards/plan`).

MVP 2 (analytics, assessments and related-card suggestions) is described in
[MVP 2](#mvp-2-analytics-assessments-and-related-cards) near the end of this guide.
MVP 3 (dedicated-phase pacing and read-only calendar sync) is described in
[MVP 3](#mvp-3-dedicated-pacing-and-calendar-sync) at the very end.

Nothing here runs without the owner. Step 1 replaces the running Hub, step 4
installs software, and step 6 starts two jobs, one of which unsuspends cards in
the real Anki collection. MVP 3 adds a third job that reads the school calendar
([Install the calendar job](#install-the-calendar-job)).

This guide assumes the Hub already runs on the mini
([mac-mini-hub-migration.md](mac-mini-hub-migration.md)).

## How it differs from the spec

- **No upload API, no token.** The spec's two companion scripts POST to the
  Hub with an API token. Anki and the Hub run on the same mini, so the two
  commands, `oms-hub boards anki-export` and `oms-hub boards anki-pull`,
  write to the Hub's database directly. Nothing new listens on the network.
- **AnkiConnect is restricted to seven actions** (approved lecture decks have
  [a few more](#adding-a-deck-to-anki), none that change or delete a note): `version`, `findNotes`,
  `notesInfo`, `findCards`, `areSuspended`, `unsuspend` and `sync`. Any other
  action is refused before a request is sent, so the Hub cannot reset
  intervals, change FSRS settings or add notes. `sync` starts Anki's normal
  AnkiWeb sync after cards were unsuspended (added December 23, 2026).
- **The DOSYS week table is provisional.** It holds 15 placeholder weeks
  (40 untimed, then 80 timed, then 120 timed questions) until the syllabus
  is published; correct the table on Schedule & Settings.

## 1. Back up the database

Stop the Hub, then copy the database (`hub.db` in the Hub's store,
`~/Library/Application Support/OMSStudyHub`):

```bash
launchctl bootout gui/$(id -u)/com.omsstudy.hub
cp -p ~/Library/Application\ Support/OMSStudyHub/hub.db \
  ~/Library/Application\ Support/OMSStudyHub/hub.db.pre-level1
```

Copy any `hub.db-wal` and `hub.db-shm` files beside it the same way.

## 2. Deploy the code

```bash
cd ~/Developer/oms-study-automation
git fetch
git switch <the reviewed Level 1 branch, or main after merge>
uv pip install -e .
```

## 3. First start migrates the database

```bash
deploy/macos/install-launch-agent.sh
curl -s http://127.0.0.1:8787/health/ready
sqlite3 ~/Library/Application\ Support/OMSStudyHub/hub.db \
  "SELECT version FROM schema_version"
```

The Hub accepts an empty database, a version 43, 44 or 45 database. On first
start, version 43 becomes version 44 (the seven `boards_*` tables are added and
the provisional weeks and default settings are seeded), then version 45 (see
[MVP 2](#mvp-2-analytics-assessments-and-related-cards)), then version 46 (see
[MVP 3](#mvp-3-dedicated-pacing-and-calendar-sync)).
Existing lecture data is not touched. Any other version stops the Hub with a
message and changes nothing. With the MVP 3 code the query should print `46`.
With MVP 2 code it prints `45`, and with MVP 1 code only, `44`.

## 4. Install Anki and AnkiConnect

1. Install Anki from apps.ankiweb.net and sign in to the AnkiWeb account so
   the AnKing deck syncs down.
2. Tools → Add-ons → Get Add-ons, code `2055492159` (AnkiConnect). Restart Anki.
3. Check that AnkiConnect answers on this machine:

   ```bash
   curl -s 127.0.0.1:8765 -d '{"action":"version","version":6}'
   ```

## 5. Build the QID index

The Hub reads a provider and QID from AnKing tags. These were checked against
the owner's collection on December 7, 2026
(`tests/fixtures/anking_qid_tags.json`):

- **UWorld:** `#AK_Step1_v12::#UWorld::Step::<QID>` and
  `#AK_Step1_v12::#UWorld::COMLEX::<QID>`. Step 2 and Step 3 UWorld tags are
  ignored because some Step 2 QIDs reuse Step 1 numbers. `#UWSA1`–`#UWSA3`
  are self-assessment tags, not QIDs.
- **TrueLearn:** AnKing has no Level 1 COMBANK or TrueLearn QID tags. The only
  ones are Step 2 (`#AK_Step2_v12::#COMBANK::<QID>` and
  `#AK_Step2_v12::#TrueLearn::COMAT::<subject>::<QID>`), so a missed Level 1
  TrueLearn question will usually show "No AnKing match".
- **AMBOSS** (added December 8, 2026, at the owner's request): blocks are logged,
  counted and filtered like the other banks. AnKing's Step 1 AMBOSS tags are
  6-character AMBOSS article IDs (`#AK_Step1_v12::#AMBOSS::-0aDiQ`, 2,728 on
  December 8), not question IDs, so missed AMBOSS QIDs are logged for review
  without AnKing matches; the Missed Questions panel says so.

After a large AnKing update, recheck the shapes with this read-only command:

```bash
curl -s 127.0.0.1:8765 -d '{"action":"getTags","version":6}' \
  | tr ',' '\n' | grep -E 'UWorld|COMBANK|TrueLearn' | head -20
```

Then build the index (read-only toward Anki):

```bash
.venv/bin/oms-hub boards anki-export      # prints indexed=<count>, about 24,700 on Dec 7 2026
```

If Anki is closed, the command opens it and waits up to 5 minutes. If it still doesn't
answer, the command prints "Anki is not open; the QID index is unchanged" and exits 1.

## 6. Start the two Anki jobs

```bash
deploy/macos/install-launch-agent.sh ~/Developer/oms-study-automation com.omsstudy.boards-pull
deploy/macos/install-launch-agent.sh ~/Developer/oms-study-automation com.omsstudy.boards-export
```

- `com.omsstudy.boards-pull` runs every 15 minutes. With no approved card waiting
  it leaves Anki alone and prints `waiting=0`, so Anki can close when idle.
  Otherwise it opens Anki if needed; if Anki doesn't open, it prints `anki=closed`
  and exits 0. Cards that the last run could not do, or that the pause below held
  back, get another try after 6 hours or with the next approval. If at least 50 reviews are overdue (the setting
  on Schedule & Settings), it pauses and unsuspends nothing. Otherwise it
  unsuspends the cards of approved notes; nothing else changes.
- `com.omsstudy.boards-export` rebuilds the QID index at 04:00 on the 1st of
  each month, opening Anki if needed. Run
  `oms-hub boards anki-export` by hand after a large AnKing update.

Each run writes one summary line to
`~/Library/Logs/OMSStudyHub/boards-pull.out.log` (for example
`overdue=12 paused=no synced=2 already_active=1 failed=0`); the export writes
to `boards-export.out.log`.

### Send to Anki (schema version 47)

**Send to Anki** on the Block Logger (a block's matched cards) and on the Anki
Queue (the ticked cards) unsuspends the cards straight away, wherever the page
is open. The Hub does it on the mini:

- If Anki is closed, or just closing, the Hub starts it and waits up to a minute
  (background jobs: 5 minutes). This needs
  the Hub to run in the logged-in desktop session, as its LaunchAgent does.
- Only suspended cards change. An explicit send is not held to the daily cap or
  the overdue pause; those still limit **Approve selected** and the background job.
- Anki then syncs to AnkiWeb. Anki on another computer shows the cards after it
  syncs too. If Anki needs a full one-way sync, it asks on the mini's screen.
- Cards that could not be handled stay approved, and `boards-pull` retries them.
- A queue item with a `card_id` unsuspends only that card. Without one, every
  card on the note is unsuspended.

`POST /api/boards/queue/send` takes `{"item_ids": [...]}` or `{"block_id": "..."}`.
The upgrade from version 46 adds the `card_id` column in place. Back up `hub.db`
first, as in step 1: older code refuses a version 47 database.

### TrueLearn reports (schema version 48)

**TrueLearn Reports** takes the PDF report of a finished test, reads the topic
of each missed question and lists matching suspended AnKing cards as green,
orange or red. Green cards are unsuspended as soon as matching ends, opening Anki
if needed. Like **Send to Anki**, that ignores the daily cap and the overdue
pause. **Your call** then offers at most 10 notes to add or skip, one for each
question without a green card. Question stems and the PDF are not stored.

Matching runs on the mini with two local models, through llama.cpp's
`llama-server`. Set these in `.env`:

```bash
OMS_HUB_LLAMA_SERVER_PATH=/path/to/llama-server
OMS_HUB_EMBEDDING_MODEL_PATH=/path/to/embeddinggemma-300M-Q8_0.gguf
OMS_HUB_JUDGE_MODEL_PATH=/path/to/gemma-4-E4B_q4_0-it.gguf
```

The Hub starts each model only while it is needed, on 127.0.0.1 ports 18931 and
18932 (`OMS_HUB_EMBEDDING_URL`, `OMS_HUB_JUDGE_URL`). Other addresses are
refused. Gemma picks from the closest notes five times quickly and once after
thinking, and a card is green only when both agree. That takes about 7 minutes
for 50 missed questions. The rule and its 0.50 cutoff belong to these two files:
test them again before using other models. A new embedding model also needs a full
`cards-refresh`.

Claude Sonnet can pick instead of Gemma, through the same `claude` command as the lecture
decks (`OMS_HUB_CLAUDE_PATH`). It is off until this is set and the Hub restarted:

```bash
OMS_HUB_REPORT_PICKER=sonnet
```

The search is unchanged. Each missed topic's name and the text of its 8 closest cards then go
to Claude, 30 topics to a call and up to 4 calls at once, with no scores, dates, note IDs or question numbers. A card
that Sonnet is sure of is green under the same 0.50 cutoff and card limits. One it is unsure of
can only be offered under **Your call**. If Claude cannot be asked, or leaves a topic without a
usable answer, Gemma picks for those topics, so keep its settings. The report page says which
model picked. Remove the line to go back. Schema version 53 adds that record to each miss.

Cards are searched in `anking-search.db`, a copy in the Hub's data folder that
is safe to delete and rebuild. With Anki open:

```bash
oms-hub boards cards-refresh
deploy/macos/install-launch-agent.sh ~/Developer/oms-study-automation com.omsstudy.boards-cards
```

The launch agent refreshes the copy at 03:30 each night, opening Anki if needed, and
then looks up related cards for recent misses. If that fails, the last copies stay in use
and **TrueLearn Reports** says that the copy is out of date. `boards-cards.out.log` gets one line per copy, for
example `reports: notes=25951 embedded=12 removed=0`.

### Lecture Anki decks (schema versions 49 and 51)

The **Anki deck** card at the top of a lecture's page opens the deck's page, which builds a proposed deck from
the slides and transcripts of every hour. Nothing goes to Anki until the owner approves
the deck ([Adding a deck to Anki](#adding-a-deck-to-anki)). Claude
Sonnet lists the facts, the embedding model above finds the closest notes, and
Claude Opus checks the list and chooses. Code then applies the owner's rules
(December 23, 2026, in `lecture_cards/deck.py`): facts stressed out loud first,
then marked ones, then those that answer an objective; 60 cards with custom ones
included, or up to 75 for spoken facts; 10 custom cards, or up to 15 for spoken
facts. A double lecture gets that room for each hour. The page also lists what did
not fit and what has no card.

Some professors write their exams from the learning objectives. For the names in
`OBJECTIVE_LECTURERS` (`lecture_cards/service.py`, now Zeller), facts under an objective
come before everything else, may fill the deck up to 75 cards, and get as many custom
cards as they need. The name must be in the lecture's lecturer field.

EPC and OPP decks are written from scratch, since AnKing covers neither course: no
search, no custom card limit, and up to 80 cards. Every stressed fact, and every fact under an
objective, may use that room. A card can name a movement it
wants as a clip. Save the prelab video in the lecture's own OMS-II folder, under any
name, and the Hub cuts those clips from it as GIFs, with `ffmpeg`. An EPC or OPP deck
cannot be built until a video is there, or until the owner presses **No prelab video for
this lecture** for that one build. **Make GIFs again** on the deck page cuts them
anew without rebuilding the deck. GIFs are kept in `lecture-clips` in the data folder.

Lectures search their own copy, `anking-lecture-search.db`, which adds the Step 2
notes. `cards-refresh` updates both copies.

Claude is asked through the `claude` command, with the sign-in it already has:

```bash
OMS_HUB_CLAUDE_PATH=/opt/homebrew/bin/claude
```

Each call sends the slides, their pictures and the transcript to Claude. Keep
`--setting-sources ""` in `claude_cli.py`: without it the owner's Claude Code hooks
would also save the lecture text to another server.

### Note ID lists

Every AnKing note the search finds is added to one Markdown file per exam, laid out like the
fall Smart Search lists (`Lecture 40:`, then `nid:1,2,3`). Point the Hub at the vault folder
that holds one folder per course. While it is unset, the IDs show on the deck page only.

```bash
OMS_HUB_NOTE_ID_FOLDER="/path/to/vault/OMS II"
```

An existing file with "Smart Search" in its name is used whatever else it is called. IDs are
only added, and nothing else in the file changes.

### Adding a deck to Anki

Lecture pages have readable addresses: `/lectures/endocrine/1`, and `/lectures/endocrine/1/anki`
for the deck. Addresses with a lecture's ID lead there. Where two exams of a course share a
lecture number, `?exam=2` tells them apart (`web/lecture_urls.py`).

The deck page lists every card, all selected. The owner unselects cards, with a reason if they
like, edits the front and back as Anki stores them, drops pictures on the back, adds cards, and
previews each one in the note type's own style. The page opens Anki to read the clozes of the
AnKing notes; while Anki doesn't answer, those can be kept or unselected but not edited. Choices
are saved as they are made (`lecture_card_draft`) and last until the deck is built again.

An edited AnKing note goes in as a custom card with the owner's version. The AnKing note itself
is left as it is and gets no tag. Pictures that the owner adds are kept in `lecture-clips` until
the next build.

On approval the Hub saves what the owner changed: `lecture_card_review` counts what was shown and
kept, and `lecture_card_feedback` has one row for each card that was rejected, edited or added,
with its text before and after. Both keep earlier decks (schema version 51).

The next build shows Claude those cards when it chooses and writes the new ones
(`lecture_cards/feedback.py`): up to 30 rejected, 20 changed and 10 added, this lecture's
first, then its course's, then the newest. EPC and OPP learn only from each other. The Gemma
search model is not retrained.

"Approve and add to Anki" on the deck page is the one approval for that deck. It adds the
custom cards to `LMU_OMS_II::<Course>::Exam_<N>::Lecture_<NN>_<Title>` with their pictures and
GIFs, tags the chosen AnKing notes `Picks` below the
lecture's own tag (`AnkiHub_Optional::LMU_OMS_II::<Course>::Exam_<N>::Lec_...::Picks`),
reads everything back, and starts an AnkiWeb sync.

- Last year's larger picks carry the lecture's tag itself, and they keep it. Choose the tag
  that ends in `::Picks` in the lecture scheduler add-on, on the computer that
  has it, after that computer has synced. The add-on moves and unsuspends the AnKing cards.
- The Hub cannot change, move or delete a note, and sends nothing to AnkiHub. If Anki already
  holds a different deck for the lecture, it adds nothing and says so.
- If something fails half way, the page lists it, and trying again adds only what is missing.
- Close Anki's Browse window first: AnkiConnect tags slowly or not at all while it is open.

## 7. Acceptance (spec §8)

Use a test block, then delete it from Block History afterwards.

| Spec §8 criterion | Check on the mini |
| --- | --- |
| Logging a basic 40 Q block takes ≤30 s on mobile and desktop | Time a 40 Q TrueLearn block on `/boards/log` from the phone (through the tunnel) and from the desktop. |
| Double-clicking "Save Block" cannot double-count | Double-click Save: Block History gains one row and the week total rises by 40, not 80. |
| Pasting 10 QIDs resolves matched AnKing cards without crashing on unmapped QIDs | On a block with at least 10 misses, paste 10 real QIDs, some in AnKing and some not. Matched ones list their cards; the others say "No AnKing match". |
| `anki-pull` skips active cards, respects the 10/day cap, pauses on an overdue backlog, never resets FSRS | Approve 2 cards whose notes are suspended and 1 whose note is already active. The next pull logs `synced=2 already_active=1`, and the cards' intervals are unchanged in Anki's Browse window. Approving past the day's cap is refused. Set the overdue threshold to 0 for one run: the Anki Queue page shows "Anki backlog pause active" and the log shows `paused=yes`. Set it back to 50. |
| Compliance flags <90 % completion, <50 % TrueLearn share, and untimed blocks in timed weeks | The week table on Schedule & Settings matches what you logged. A UWorld-only week shows a TrueLearn deficit; an untimed block in a timed week shows the timing warning. |

## Rollback

```bash
launchctl bootout gui/$(id -u)/com.omsstudy.boards-pull
launchctl bootout gui/$(id -u)/com.omsstudy.boards-export
launchctl bootout gui/$(id -u)/com.omsstudy.boards-cards
launchctl bootout gui/$(id -u)/com.omsstudy.hub
cp -p ~/Library/Application\ Support/OMSStudyHub/hub.db.pre-level1 \
  ~/Library/Application\ Support/OMSStudyHub/hub.db
git switch <the previous revision>
deploy/macos/install-launch-agent.sh
```

The previous code refuses a version 44, 45 or 46 database, so restore the backup
before starting it. Cards that were unsuspended stay unsuspended; suspend them again
in Anki's Browse window if needed.

## MVP 2: analytics, assessments and related cards

MVP 2 adds two pages under **Level 1 Hub** and a related-card step in the
15-minute pull. Plan:
`docs/superpowers/plans/2026-12-08-level1-mvp2-analytics-assessments.md`.
Nothing here deploys itself. Putting MVP 2 on the mini or the NUC needs the
owner's approval first.

### What happens on upgrade (v44 to v45)

MVP 2 expects schema version 45. (MVP 3 raises this to 46; see
[MVP 3](#mvp-3-dedicated-pacing-and-calendar-sync).) It accepts an empty
database, a version 43 database or a version 44 database.

- A version 44 database upgrades in place on first start. Every block, miss and
  queue item is kept.
- The upgrade adds two tables (assessments and related suggestions) and three
  columns on missed questions: the blueprint override columns and
  `related_searched_at`, which is empty until a miss has been searched.
- It seeds three assessments once: Midterm and Baseline as `not_applicable`,
  and the Benchmark as `pending`. Seeding happens only while the assessment
  list is empty, so an assessment you edit, rename or delete is never
  overwritten or brought back. If you delete all three, the next start seeds
  them again.
- A new database starts at 45. Any other version stops the Hub with a message
  and changes nothing.

After an approved deploy, check:

```bash
curl -s http://127.0.0.1:8787/health/ready
sqlite3 ~/Library/Application\ Support/OMSStudyHub/hub.db \
  "SELECT version FROM schema_version"
```

The query should print `45`. Back up `hub.db` first, as in step 1. The
rollback is the same: restore the backup, because older code refuses a
version 45 database.

### What the two pages show

**Strengths & Blueprint** (`/boards/analytics`):

- Overall accuracy, with filters for bank (All, TrueLearn, UWorld, AMBOSS) and
  date range. Blocks marked "not counted toward DOSYS" still count here,
  because this page is about performance, not compliance.
- A Mode filter (Timed mixed, Untimed mixed, Targeted, All modes). Modes are
  never pooled unless you pick All modes. The default shows timed mixed
  first-pass blocks. When the filter hides every logged block, the page says
  how many it hides.
- A pinned OMM row, with no link. AnKing Step 1 has no OMM section to link to.
- The top three weak topics. A topic is a system tag, or system and discipline
  when the discipline is known. `Unknown` systems are never ranked.
- Weekly question counts and accuracy.
- Coverage against the February 2025 blueprint, for Dimension 1 and Dimension 2.
  A cell shows "misses logged", not questions attempted, because the Hub
  records attempts per block, not per topic.
- Each chart is drawn on the server as SVG and has a table beside it.
- The data is also at `GET /api/boards/analytics/summary` and
  `GET /api/boards/analytics/blueprint`.

**Assessments & Clearance** (`/boards/assessments`):

- The seeded assessments, plus any you add, with scores and your own notes
  (up to 1,000 characters).
- The clearance banner, from `GET /api/boards/assessments/banner`. It shows
  the latest-dated assessment whose status is `cleared` or `remediation`,
  and `Pending` if there is none.
- Clearance is set by hand. A saved score never changes it. Setting `cleared`
  needs the school-authorization confirmation in the same request.
- The booked exam date is a board setting. It is empty until you set it.
  Saving the field empty clears a cancelled booking.
- The COMSAE countdown on Today and the plan's fixed exam days both read the
  assessment dates. Change a COMSAE date on Assessments; Schedule & Settings
  no longer has its own COMSAE #1 date. The countdown shows the earliest
  COMSAE still `Pending` and disappears once none is.

### Related-card suggestions arrive with the 15-minute pull

Nothing new to install or start. The existing `com.omsstudy.boards-pull` job
now runs one more step.

- After it unsuspends approved cards, it searches AnKing for notes related to
  recent misses that have no exact QID match. Its summary line gains
  ` suggested=N`, for example
  `overdue=12 paused=no synced=2 already_active=1 failed=0 suggested=6`.
- The step runs only when a waiting card had Anki open anyway, and the nightly
  `cards-refresh` does the rest. It is skipped when the backlog pause is active or the
  run was interrupted. It then prints no `suggested=` value.
- It reads only. It uses AnkiConnect `findNotes` and `notesInfo`, both already
  on the allowed list. The allowed actions are unchanged.
- It searches only AnKing Step 1 notes (`tag:#AK_Step1_v12::*`). The search
  words come from the miss's takeaway and block topic, up to four words of four
  letters or more. If nothing matches, it drops the last word and tries again.
- Limits: TrueLearn and UWorld misses from the last 14 days, up to 25 misses
  per run, up to 10 cards per miss. Each miss is searched once, and again only
  after its takeaway changes.
- AMBOSS misses get no suggestions. AMBOSS has its own system for review.
- The Log page lists them under "Related, not a QID match", with **Add to
  queue** and **Dismiss**. Add to queue creates a `pending_approval` item in
  the normal Anki queue. The 10-a-day cap and the backlog pause still apply,
  and a card is unsuspended only after you approve it there.
- Queue and Dismiss answer 409 ("This block was undone. Restore it before
  editing.") for a block that has been undone, like every other edit on it.
- Saving a new takeaway on a miss clears its open suggestions, and the next
  pull searches again with the takeaway's words. Queued and dismissed cards
  stay as they are.
- Adding a card to the queue or dismissing it does the same to that card under
  the block's other misses, so it is not offered twice.
- If the suggestion step fails unexpectedly, the pull still prints its summary
  line, ending in `suggested=error`.

### What to check after an approved deploy

1. `/boards/analytics` and `/boards/assessments` open from the sidebar. Check
   that the page loads and the tables render.
2. The assessments page lists the three seeded rows and a `Pending` banner.
3. With Anki open and a logged miss that shows "No AnKing match", wait for the
   next pull, or run `.venv/bin/oms-hub boards anki-pull` by hand. The line in
   `boards-pull.out.log` ends in `suggested=N`, and the Log page shows the
   suggestions under that miss.
4. Add one suggestion to the queue. It appears on the Anki Queue page as
   pending approval, with its preview and the label "Related, not a QID
   match", and is not unsuspended until you approve it.
5. Run a pull with Anki closed. It exits 0 and prints no `suggested=` value.

## MVP 3: dedicated pacing and calendar sync

MVP 3 adds a dedicated-phase plan to Schedule & Settings and a read-only feed
of school events from your OMS-2 calendar. It is built on branch
`claude/level1-mvp3`, on top of MVP 2. It is not pushed, and nothing has been
deployed to the mini or the NUC. Deploying needs the owner's approval, and
every step below happens after that approval.

### What happens on upgrade (v45 to v46)

The Hub now expects schema version 46. It accepts an empty database or a
version 43, 44 or 45 database.

- A version 45 database upgrades in place on first start. Every block, miss,
  queue item, assessment and calendar event is kept.
- The upgrade adds one table, `boards_dedicated_day_plan`. It holds only the
  day overrides you save by hand. The plan itself is never stored.
- It adds two nullable columns on school events: `removed_at` and
  `dismissed_at`.
- It seeds four settings once: `dedicated_start_date` (2027-04-13),
  `review_min_per_q` (3.0), `dedicated_q_target` (1600) and
  `last_calendar_sync_at` (empty). A value you have set is never overwritten.
- The JSON and CSV exports include the new table. In the CSV export, a text
  cell that starts with `=`, `+`, `-` or `@` gets a leading `'` so a
  spreadsheet does not run it as a formula.
- A new database starts at 46. Any other version stops the Hub with a message
  and changes nothing.

The new code needs two Python packages, `icalendar` and
`recurring-ical-events`. Step 2's `uv pip install -e .` installs them. If they
are missing, the Hub and every `oms-hub` command stop at startup with an import
error, so run that step before restarting the Hub.

After an approved deploy, check:

```bash
curl -s http://127.0.0.1:8787/health/ready
sqlite3 ~/Library/Application\ Support/OMSStudyHub/hub.db \
  "SELECT version FROM schema_version"
```

The query should print `46`. Back up `hub.db` first, as in step 1. The
rollback is the same: restore the backup, because older code refuses a
version 46 database.

### The dedicated plan

On **Schedule & Settings** (`/boards/plan`) the **Dedicated plan** section has:

- A pacing form: target date, question target (default 1,600) and review
  minutes per question (default 3.0), with **Recalculate**. A target date
  before the dedicated start (Apr 13, 2027) is refused.
- A conflict banner when the plan cannot fit. The Hub never shrinks review time
  to make a day fit. It flags the day and shows the total shortfall.
- A Monday to Sunday week grid. Each day shows its questions, review minutes
  and flags.
- A per-day override with **Save** and **Reset**. A saved override is used
  as-is.

**Today** (`/boards`) shows a **Dedicated · today** card from Apr 13 through
the target date. Before Apr 13 the page is unchanged. While a DOSYS 790 week
still covers the day (week 15 runs to Apr 18), its strip and weekly video
toggle show below the Dedicated card.

How the numbers work:

- The plan is computed on every request from your settings, the questions
  logged so far and the school events. Only overrides are stored.
- The plan covers Apr 13 to the target date. It never changes DOSYS 790 weeks,
  compliance or a logged block.
- Rounding is round half up.
- Stamina days (Saturdays) and the endurance day (240 questions) are fixed
  first, over the whole span from Apr 13 to the target date. A stamina day that
  has passed is not planned again, and its carried review still shows on the
  two study days after it. An override day marked as a stamina day counts once
  and keeps its own review (the checkbox only adds the badge).
- A day next to a stamina day gets that day's review carried over, so it often
  has 0 regular questions. This follows the pacing rules in the plan.
- Regular questions are spread by free time in 40-question blocks. Leftover
  blocks are spaced evenly across the remaining days rather than piled onto
  the earliest dates.
- The plan shows counts and minutes only. It never shows a score or a pass
  chance.

### Store the calendar feed URL

Do this once, after the deploy is approved and the Hub is running the new
code. The feed URL is a secret. It lives in the macOS keychain (key
`oms2-calendar-ics-url`). The Hub never prints it, logs it, puts it in an error
message or writes it to the database.

```bash
cd ~/Developer/oms-study-automation
.venv/bin/oms-hub boards calendar-url
```

Paste the URL at the hidden prompt. Both `https://` and `webcal://` work, and
`webcal://` is stored as `https://`. Any other value is refused, and this is
the only calendar command that exits non-zero. To forget the URL:

```bash
.venv/bin/oms-hub boards calendar-url --clear
```

### Run a sync by hand

```bash
.venv/bin/oms-hub boards calendar-sync
```

It prints one line:

| Line | Meaning |
| --- | --- |
| `calendar=ok events=N added=A updated=U removed=R kept=K` | The feed was read. `kept` counts events you have kept or dismissed, which sync does not touch. |
| `calendar=not-configured` | No URL is stored yet. |
| `calendar=error reason=fetch` | The feed could not be fetched. |
| `calendar=error reason=too-large` | The feed is over 5 MB. |
| `calendar=error reason=invalid` | The feed could not be read as a calendar, or had more than 2,000 events in the window. |
| `calendar=error reason=keychain` | The URL could not be read from the system keychain (for example, the keychain is locked). |
| `calendar=error reason=database` | The feed was read but the events could not be saved to the Hub database. |

Every one of these exits 0. A failed sync leaves your events and the last
sync time as they were.

How the sync reads the feed:

- Read-only. The Hub never writes to any calendar.
- The window is today (Eastern time) plus 21 days.
- Recurring events are expanded. Recurrences that repeat every second or minute
  are skipped.
- Only the title (up to 120 characters), the date and a flag derived from the
  title are stored. Descriptions, locations and attendees are never read.
  Titles are shown as plain text.
- The feed is read in a stream and stopped at 5 MB, with a 20-second timeout.
- Redirects are followed only to `https://` addresses. A redirect to `http://`
  is refused before it is sent and reported as `reason=fetch`.
- Request logging from the HTTP library is turned down to warnings, so the URL
  never lands in the logs.
- An event with no UID gets an id that includes its title, so a renamed
  UID-less event shows as one removed and one added.
- Cancelled events (`STATUS:CANCELLED`) are skipped.

### Install the calendar job

Do this after the URL is stored. The job runs the sync every 6 hours.

```bash
cd ~/Developer/oms-study-automation
deploy/macos/install-launch-agent.sh "$PWD" com.omsstudy.boards-calendar
launchctl list | grep com.omsstudy.boards-calendar
tail -n 3 ~/Library/Logs/OMSStudyHub/boards-calendar.out.log
```

- The label is `com.omsstudy.boards-calendar` and the interval is 21,600
  seconds. The job has no run-at-load setting, so the first run comes up to
  6 hours after install; run the sync by hand to see a result sooner.
- Logs: `~/Library/Logs/OMSStudyHub/boards-calendar.out.log` and
  `boards-calendar.err.log`.
- With no URL stored, the job prints `calendar=not-configured` and exits 0.

To stop it:

```bash
launchctl bootout gui/$(id -u)/com.omsstudy.boards-calendar
```

### Suggested, Keep and Dismiss

Synced events arrive as **Suggested**. A Suggested event already counts toward
Today's capacity and the plan. You do not have to review it.

| Action | What it does |
| --- | --- |
| Keep | The event becomes yours. Sync never changes it again, even if the feed changes or drops it. |
| Dismiss | The event is hidden for good and no longer counts. Sync never brings it back. |
| Edit | Editing a synced event keeps it. |
| Dismiss (on a kept event) | A kept synced event shows Dismiss where events you add show Delete. It hides the event for good, so the next sync cannot add it again. |

When the school moves an event to another day, the Hub knows it is the same
event. A Suggested event moves with it, a dismissed one stays hidden, and a kept
one stays on the day you kept, because sync never changes a kept event.

Keep and Dismiss work on synced events only; the Hub refuses them for events
you add. There is no un-dismiss button. Events you add by hand are not Suggested and
sync never touches them.

On Schedule & Settings, the events list hides calendar events dated before
today, and lists calendar events flagged Normal (lectures and the like) in a
collapsed **Other calendar events (N)** section below the main list, still with
Keep and Dismiss. Exam and heavy calendar events and the events you add stay in
the main list. This only changes the list: the events are stored and counted as
before.

An event that disappears from the feed is marked removed and stops counting. If
the feed lists it again, it returns.

### The staleness banner

The Calendar card on Schedule & Settings shows when the last sync worked:

- `Not set up yet` if it has never synced.
- `Last synced: less than an hour ago` in the first hour, then
  `Last synced: N hours ago`.
- A yellow banner, "Stale calendar — the Mac mini hasn't synced in over 48
  hours. Planning still works.", 48 hours after the last good sync. Before the
  first sync there is no banner, only `Not set up yet`.

A stale or missing calendar never blocks planning. If the banner shows, read
`boards-calendar.err.log` and run the sync by hand.

### What to check after an approved deploy

1. The version query above prints `46`, and `/health/ready` answers.
2. `/boards/plan` opens, and the Dedicated plan section shows the form, the
   week grid and no error.
3. Change the review minutes, press Recalculate and see the plan change. Save
   a day override, then Reset it.
4. The Calendar card says `Not set up yet`.
5. Store the URL, then run `calendar-sync` by hand. The line starts with
   `calendar=ok`, and Suggested events show with Keep and Dismiss.
6. Keep one event and Dismiss another. Run the sync again. Neither changes.
7. Install the job and check that `launchctl list` shows it. Its first line in
   `boards-calendar.out.log` can take up to 6 hours.
