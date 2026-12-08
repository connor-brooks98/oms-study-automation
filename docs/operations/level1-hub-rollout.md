# Rolling out the Level 1 Hub (MVP 1) on the Mac mini

MVP 1 adds the DOSYS 790 block log, weekly compliance, missed-QID lookup
against the AnKing deck, and a capped Anki remediation queue
(spec: `docs/specs/level1/mvp_1_technical_spec_core_compliance_logging_anki_queue.md`).
It lives under **Level 1 Hub** in the sidebar: Today (`/boards`), Block Logger
& Review (`/boards/log`), Anki Queue (`/boards/queue`) and Schedule &
Settings (`/boards/plan`).

MVP 2 (analytics, assessments and related-card suggestions) is described in
[MVP 2](#mvp-2-analytics-assessments-and-related-cards) at the end of this guide.

Nothing here runs without the owner. Step 1 replaces the running Hub, step 4
installs software, and step 6 starts two jobs, one of which unsuspends cards in
the real Anki collection.

This guide assumes the Hub already runs on the mini
([mac-mini-hub-migration.md](mac-mini-hub-migration.md)).

## How it differs from the spec

- **No upload API, no token.** The spec's two companion scripts POST to the
  Hub with an API token. Anki and the Hub run on the same mini, so the two
  commands, `oms-hub boards anki-export` and `oms-hub boards anki-pull`,
  write to the Hub's database directly. Nothing new listens on the network.
- **AnkiConnect is restricted to six read-or-unsuspend actions:** `version`,
  `findNotes`, `notesInfo`, `findCards`, `areSuspended` and `unsuspend`. Any
  other action is refused before a request is sent, so the Hub cannot reset
  intervals, change FSRS settings, add notes or sync.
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

The Hub accepts an empty database, a version 43 database or a version 44
database. On first start, version 43 becomes version 44 (the seven `boards_*`
tables are added and the provisional weeks and default settings are seeded),
and then version 45 (see [MVP 2](#mvp-2-analytics-assessments-and-related-cards)).
Existing lecture data is not touched. Any other version stops the Hub with a
message and changes nothing. With the MVP 2 code the query should print `45`.
With MVP 1 code only, it prints `44`.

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

If Anki is closed, the command prints "Anki is not open; the QID index is
unchanged" and exits 1.

## 6. Start the two Anki jobs

```bash
deploy/macos/install-launch-agent.sh ~/Developer/oms-study-automation com.omsstudy.boards-pull
deploy/macos/install-launch-agent.sh ~/Developer/oms-study-automation com.omsstudy.boards-export
```

- `com.omsstudy.boards-pull` runs every 15 minutes. When Anki is closed it
  exits 0 and does nothing. If at least 50 reviews are overdue (the setting
  on Schedule & Settings), it pauses and unsuspends nothing. Otherwise it
  unsuspends the cards of approved notes; nothing else changes.
- `com.omsstudy.boards-export` rebuilds the QID index at 04:00 on the 1st of
  each month. If Anki is closed then, that run does nothing. Run
  `oms-hub boards anki-export` by hand after a large AnKing update.

Each run writes one summary line to
`~/Library/Logs/OMSStudyHub/boards-pull.out.log` (for example
`overdue=12 paused=no synced=2 already_active=1 failed=0`); the export writes
to `boards-export.out.log`.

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
launchctl bootout gui/$(id -u)/com.omsstudy.hub
cp -p ~/Library/Application\ Support/OMSStudyHub/hub.db.pre-level1 \
  ~/Library/Application\ Support/OMSStudyHub/hub.db
git switch <the previous revision>
deploy/macos/install-launch-agent.sh
```

The previous code refuses a version 44 or 45 database, so restore the backup
before starting it. Cards that were unsuspended stay unsuspended; suspend them again
in Anki's Browse window if needed.

## MVP 2: analytics, assessments and related cards

MVP 2 adds two pages under **Level 1 Hub** and a related-card step in the
15-minute pull. Plan:
`docs/superpowers/plans/2026-12-08-level1-mvp2-analytics-assessments.md`.
Nothing here deploys itself. Putting MVP 2 on the mini or the NUC needs the
owner's approval first.

### What happens on upgrade (v44 to v45)

The Hub now expects schema version 45. It accepts an empty database, a version
43 database or a version 44 database.

- A version 44 database upgrades in place on first start. Every block, miss and
  queue item is kept.
- The upgrade adds two tables (assessments and related suggestions) and three
  columns on missed questions: the blueprint override columns and
  `related_searched_at`, which is empty until a miss has been searched.
- It seeds three assessments once: Midterm and Baseline as `not_applicable`,
  and the Benchmark as `pending`. An assessment you have edited is never
  overwritten.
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

### Related-card suggestions arrive with the 15-minute pull

Nothing new to install or start. The existing `com.omsstudy.boards-pull` job
now runs one more step.

- After it unsuspends approved cards, it searches AnKing for notes related to
  recent misses that have no exact QID match. Its summary line gains
  ` suggested=N`, for example
  `overdue=12 paused=no synced=2 already_active=1 failed=0 suggested=6`.
- The step is skipped when Anki is closed, the backlog pause is active, or the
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
