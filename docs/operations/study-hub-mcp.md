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

It cannot replace, confirm, remove or delete anything. Slides or transcripts the
owner removed in Study Hub are not uploaded again.

## Panopto transcripts

`integrations/school-scout/panopto-transcripts/SKILL.md` tells School Scout how to
download a transcript with Panopto's own button and upload it here. To install it, copy
that folder into the School Scout profile's `skills` folder. Each uploaded transcript is
cleaned with the model chosen in Settings, as one uploaded by hand is.

LMU has video downloads turned off in Panopto, so nothing here fetches videos. The owner
saves a prelab video in the lecture's OMS-II folder instead.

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

Import and share its three tools in the app, and leave `upload_file` on Asks First. Then
give School Scout's `config.yaml` an entry for MacRemote's address with `auth: oauth`,
`timeout: 180` and only the three Study Hub tools included, and approve its sign-in in
MacRemote. An unattended upload waits until the owner approves it.

MacRemote cuts long answers off, so `list_lectures` refuses more than 100 lectures at once
and names the subjects to ask for instead.

To check it, ask School Scout which lectures are missing files, and compare its
answer with the Lectures page.
