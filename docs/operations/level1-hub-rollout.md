# Rolling out the Level 1 Hub (MVP 1) on the Mac mini

MVP 1 adds the DOSYS 790 block log, weekly compliance, missed-QID lookup
against the AnKing deck, and a capped Anki remediation queue
(spec: `docs/specs/level1/mvp_1_technical_spec_core_compliance_logging_anki_queue.md`).
It lives under **Level 1 Hub** in the sidebar: Today (`/boards`), Block Logger
& Review (`/boards/log`), Anki Queue (`/boards/queue`) and Schedule &
Settings (`/boards/plan`).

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

The Hub accepts an empty database or a version 43 database. On first start,
version 43 becomes version 44: the seven `boards_*` tables are added and the
provisional weeks and default settings are seeded. Existing lecture data is
not touched. Any other version stops the Hub with a message and changes
nothing. The query should print `44`.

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

The previous code refuses a version 44 database, so restore the backup before
starting it. Cards that were unsuspended stay unsuspended; suspend them again
in Anki's Browse window if needed.
