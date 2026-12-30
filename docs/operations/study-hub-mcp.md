# Study Hub's MCP server for School Scout

`oms-hub mcp` lets Hermes (School Scout) on the Mac mini hand files to Study Hub
directly instead of driving the website. Hermes still downloads from Canvas and
Panopto itself. The server runs only while Hermes uses it, talks to the running
Hub on `127.0.0.1`, and opens no port.

| Tool | What it does |
| --- | --- |
| `list_lectures` | Lectures, and whether each has its slides and transcript |
| `upload_file` | Uploads one file to one lecture, only if that file is missing |
| `upload_status` | Whether an upload is done, still processing, or needs the owner |
| `waiting_syllabi` | Class syllabi the owner uploaded that nobody has read |
| `read_syllabus` | One part of a syllabus as text |
| `save_syllabus` | Fills in a class's exam points, quizzes and passing rules, once per syllabus |

It cannot replace, confirm, remove or delete anything. Slides or transcripts the
owner removed in Study Hub are not uploaded again. `save_syllabus` fills in blanks only: scores,
points the owner entered and rules already set stay as they are, and each difference is listed
on the class page.

## Panopto transcripts

`integrations/school-scout/panopto-transcripts/SKILL.md` tells School Scout how to
download a transcript with Panopto's own button and upload it here. To install it, copy
that folder into the School Scout profile's `skills` folder. Each uploaded transcript is
cleaned with the model chosen in Settings, as one uploaded by hand is.

LMU has video downloads turned off in Panopto, so nothing here fetches videos. The owner
saves a prelab video in the lecture's OMS-II folder instead.

### Schedule

`oms-hub panopto-due --calendar <file.ics>` reads the class times from the school calendar and
prints the lectures whose transcript is missing and which ended at least 40 minutes ago. Run it
as the `--script` of a Hermes cron job at `10,30,50 9-20 * * *`: a lecture that ends at 8:50 is
looked for at 9:30, 9:50 and so on until 8:50 PM. When nothing is due its last line is
`{"wakeAgent": false}`, and Hermes does not start the assistant. After that day, a missing
transcript is looked for once each morning at 9:10 for a week. The owner is told the first
morning and the last. `integrations/school-scout/panopto_due.sh` is the script.

## Syllabi

The owner uploads a syllabus (Word or PDF) at the bottom of a class's page under Grades.
`integrations/school-scout/syllabus-reading/SKILL.md` tells School Scout how to read it and what
to send back. Install it like the Panopto skill.

`oms-hub syllabi-due` prints the syllabi waiting to be read, or `{"wakeAgent": false}` when there
are none, so a check that finds nothing does not start the assistant. Run it with
`integrations/school-scout/syllabi_due.sh` as the `--script` of a Hermes cron job at
`*/15 7-22 * * *`. A syllabus that is still unread a day after its upload is no longer listed, and
its class page asks the owner to upload it again.

## Connect Hermes

Needs local access in the Hub (`allow_local_access`, on by default). On the mini the
server runs behind the MacRemote app, which is reachable only over Tailscale and asks for
a sign-in. In MacRemote's `mcp-servers.json` (or its add-server screen):

```json
"Study Hub": {
  "command": "/Users/connorbrooks/Developer/oms-study-automation/.venv/bin/oms-hub",
  "args": ["mcp"]
}
```

Import and share its six tools in the app, and leave `upload_file` on Asks First. Then
give School Scout's `config.yaml` an entry for MacRemote's address with `auth: oauth`,
`timeout: 180` and only the six Study Hub tools included, and approve its sign-in in
MacRemote. An unattended upload waits until the owner approves it, and so does
`save_syllabus` unless it is set to Always Allow.

MacRemote cuts long answers off, so `list_lectures` refuses more than 100 lectures at once
and names the subjects to ask for instead.

To check it, ask School Scout which lectures are missing files, and compare its
answer with the Lectures page.
