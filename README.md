# Medical School Study Hub

A private lecture library that runs on the Mac mini. It imports the Excel exam
tracker, groups lectures by course and exam, matches uploaded slides and
Panopto transcripts to lectures, quarantines uncertain matches, converts
PowerPoint and Word files to PDF with LibreOffice headless, and cleans
transcripts with OpenAI using the versioned prompt saved in Settings.

Files live in two places:

- **The Hub's store** (`~/Library/Application Support/OMSStudyHub`): every
  original upload, raw transcript and cleaned copy. The Hub's pages view and
  download from here.
- **OMS-II** (`OMS_HUB_STUDY_ROOT`, `~/OMS-II` by default): the uploaded
  PowerPoint, its PDF and the cleaned transcript, in one folder per lecture,
  `<Subject>/Exam N/Lecture NN - Topic/`. A lecture delivered over several
  hours is combined into one lecture with one folder, for example
  `Lecture 22 & 23 - Chronic Kidney Disease I & II`.

EPC and OPP lab PowerPoints have their own page (sidebar → Lab slides). They get
a PDF too, and are filed in `<Subject>/Labs/Lab NN - Title/`, never as a lecture's
slides.

The Hub listens on `127.0.0.1:8787`; Cloudflare Tunnel and Cloudflare Access
provide remote access, and the app checks the Access JWT and allowed email
itself.

## Development

```bash
uv venv --python 3.13 .venv
uv pip install -e ".[dev]"
cp .env.example .env
.venv/bin/oms-hub serve
```

Before sending a change, run:

```bash
.venv/bin/mypy src
.venv/bin/ruff check src tests scripts
.venv/bin/python -m pytest -q
node --test tests/js
```

## Running on the mini

Installation, the LaunchAgent, acceptance, moving the tunnel from the NUC, and
rollback are in
[docs/operations/mac-mini-hub-migration.md](docs/operations/mac-mini-hub-migration.md).

## Level 1 Hub

The Level 1 Hub (sidebar → Level 1 Hub) logs DOSYS 790 question blocks,
checks each week against its minimums, looks up missed TrueLearn and UWorld
QIDs in the AnKing deck, and queues a few approved cards (10 a day at most).
Approving sends the cards to Anki on the mini straight away, through AnkiConnect. Two
LaunchAgents use it too, at night: they read notes, send approved cards that are left and
start an AnkiWeb sync. Installing it, the acceptance checks and
rollback are in
[docs/operations/level1-hub-rollout.md](docs/operations/level1-hub-rollout.md).

## Transcript cost safeguard

Uploading the exact same transcript again finishes without an API request. A
different transcript for a lecture that already has a cleaned one pauses until
you choose **Process anyway** or **Discard upload**.
