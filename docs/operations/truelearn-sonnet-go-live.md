# Let Sonnet pick TrueLearn cards: go live and roll back

Nothing here has been run on the live Hub. Going live needs the owner's yes.

Choose a time when no report is matching and no lecture deck is being built, and keep clear of
the 03:30 card refresh. The Hub is down for about a minute. Run the steps in order, in one
Terminal window, and stop at the first one that does not show what it should.

## Go live

**1. Check the start.** The status must be empty, the version 52, and the branch listed.

```bash
cd ~/Developer/oms-study-automation
git status --short && git branch --show-current && git rev-parse main
grep '^LATEST_SCHEMA_VERSION' src/oms_hub/migrations.py
git branch --list claude/truelearn-sonnet-pick
```

If main's version is no longer 52, stop: this branch's upgrade must be renumbered first.

**2. Stop the Hub and the 15-minute Anki job.** In the list, the other jobs must show `-`
in the first column, which means that they are not running.

```bash
launchctl bootout gui/$(id -u)/com.omsstudy.boards-pull
launchctl bootout gui/$(id -u)/com.omsstudy.hub
launchctl list | grep omsstudy
```

**3. Back up the database.** This must print `52` and `ok`.

```bash
HUB=~/Library/Application\ Support/OMSStudyHub
sqlite3 "$HUB/hub.db" ".backup '$HUB/backups/pre-sonnet-picks.db'"
sqlite3 "$HUB/backups/pre-sonnet-picks.db" "SELECT version FROM schema_version; PRAGMA integrity_check"
```

**4. Merge, and turn Sonnet on.** There are no new packages to install.

```bash
git merge --no-ff claude/truelearn-sonnet-pick -m "Merge Sonnet card picking into main"
echo 'OMS_HUB_REPORT_PICKER=sonnet' >> .env
```

**5. Start again.** The first start upgrades the database. If `bootstrap` says
`Input/output error`, wait 5 seconds and repeat that line.

```bash
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.omsstudy.hub.plist
sleep 10; curl -s http://127.0.0.1:8787/health/ready; echo
sqlite3 "$HUB/hub.db" "SELECT version FROM schema_version"
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.omsstudy.boards-pull.plist
```

It must report ready and print `53`.

**6. Watch the first real report.** Its page should say "Cards picked by Sonnet for ...". If it
names Gemma, the reason is in `~/Library/Logs/OMSStudyHub/hub.err.log`, in a line that starts
with "Sonnet".

## Go back to Gemma, and keep the new code

This is enough for any trouble with Sonnet's picks. The database stays as it is.

```bash
cd ~/Developer/oms-study-automation
sed -i '' '/^OMS_HUB_REPORT_PICKER=/d' .env
launchctl kickstart -k gui/$(id -u)/com.omsstudy.hub
```

## Go back to the old code

The old code refuses a version 53 database, so the database goes back too. This way keeps
everything saved since the upgrade, and loses only the record of which model picked.

**1. Stop both jobs** as in step 2 above, then keep a copy of the database as it is now.

```bash
cd ~/Developer/oms-study-automation
HUB=~/Library/Application\ Support/OMSStudyHub
sqlite3 "$HUB/hub.db" ".backup '$HUB/backups/before-sonnet-rollback.db'"
```

**2. Take the new column out.** This must print `52` and `ok`.

```bash
sqlite3 -bail "$HUB/hub.db" "BEGIN; ALTER TABLE boards_report_miss DROP COLUMN picked_by; UPDATE schema_version SET version=52 WHERE id=1; COMMIT;"
sqlite3 "$HUB/hub.db" "SELECT version FROM schema_version; PRAGMA integrity_check"
```

**3. Undo the merge and the setting.** To merge the branch again later, revert this revert first.

```bash
git revert -m 1 --no-edit "$(git log --merges --grep='^Merge Sonnet card picking into main$' --format=%H -1)"
sed -i '' '/^OMS_HUB_REPORT_PICKER=/d' .env
```

**4. Start again** as in step 5 above. The version must now be `52`.

If step 2 fails, restore the backup instead. That loses whatever was saved in the Hub since it
was made:

```bash
rm -f "$HUB/hub.db-wal" "$HUB/hub.db-shm"
cp -p "$HUB/backups/pre-sonnet-picks.db" "$HUB/hub.db"
```

Cards that were unsuspended in Anki stay unsuspended either way.

## What was tested

On December 31, 2026, on made-up data: a version 52 database made by main was backed up,
upgraded by this branch, refused by main, and opened by main again both after the restore and
after taking the column out. The merge and the revert were run in a throwaway clone. The `launchctl` commands were not run.
