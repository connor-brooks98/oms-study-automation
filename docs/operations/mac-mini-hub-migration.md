# Moving the Study Hub to the Mac mini

The Hub moves from the Windows NUC to the Mac mini (owner, Dec 6 2026). No NUC
data comes over (owner, Dec 7: "those dont need to be moved over from the nuc.
Those classes are over."), so the mini starts with an empty database. The NUC
stays untouched until the acceptance below passes; it is the rollback.

Nothing here runs without the owner: each step installs software, starts a
service, or changes the Cloudflare tunnel.

## 1. Install the tools

```bash
brew install uv cloudflared
brew install --cask libreoffice
```

Optional second converter (`OMS_HUB_CONVERTER_BACKEND=office2pdf`):
`cargo install office2pdf-cli`.

## 2. Check out and configure

```bash
git clone <repository> ~/Developer/oms-study-automation
cd ~/Developer/oms-study-automation
uv venv --python 3.13 .venv
uv pip install -e .
cp .env.example .env
```

Edit `.env`:

- `OMS_HUB_STUDY_ROOT` — the iCloud Drive `OMS-II` folder.
- `OMS_HUB_COURSE_FOLDERS` — course folders named differently from the tracker, as JSON:
  `{"EPC":"EPC IV","OPP":"OPP IV"}`.

  After changing either, stop the Hub and run `oms-hub file-lectures`: it makes a folder for
  every lecture and moves the files already filed. It never replaces a file it did not make.
- `OMS_HUB_PUBLIC_HOSTNAME` and the three `OMS_HUB_CLOUDFLARE_ACCESS_*` values —
  copy them from the NUC's `.env`; the hostname and Access application stay the same.

The Hub's own store, database and log live in
`~/Library/Application Support/OMSStudyHub`; launchd's output goes to
`~/Library/Logs/OMSStudyHub`.

## 3. Key, prompt and tracker

```bash
.venv/bin/oms-hub openai-set-key            # stored in the login Keychain, service OMSStudyHub
.venv/bin/oms-hub prompt-import "<Obsidian vault>/Anki AI Prompts/Transcript Cleaning.md"
```

If the Keychain already holds `OMSStudyHub` / `openai-api-key`, skip
`openai-set-key`; Settings → OpenAI shows whether a key is saved and can test it.
Import the spring exam tracker on Settings (or
`.venv/bin/oms-hub import-tracker <tracker.xlsx>`).

Then check the configuration:

```bash
.venv/bin/oms-hub validate-config
```

## 4. Start the Hub at login

```bash
deploy/macos/install-launch-agent.sh
curl -s http://127.0.0.1:8787/health/ready
```

The LaunchAgent (`com.omsstudy.hub`) runs `oms-hub serve` from the checkout,
starts at login and restarts the Hub whenever it exits. Stop it with
`launchctl bootout gui/$(id -u)/com.omsstudy.hub`. The mini must stay logged
in (a LaunchAgent runs in the user session, which also gives it the Keychain
and the OMS-II folder).

## 5. Acceptance on the mini (before touching the tunnel)

At `http://127.0.0.1:8787`:

1. Upload a `.ppt`, a `.pptx`, a `.docx` and a `.pdf` as slides for test lectures.
   Each becomes a PDF; `Lecture NN - Topic.pdf` and the original PowerPoint appear in
   `OMS-II/<Subject>/Exam N/Lecture NN - Topic/`.
2. Upload a transcript and let it clean.
   `<Subject> - Lecture NN - Topic - Transcript.txt` is added to that folder.
3. View and download both from the lecture page (served from the Hub's store).
4. Update the lecture's exam tracker.
5. Combine two consecutive test lectures and check the shared
   `Lecture NN & MM - …` folder, then separate them again.
6. `launchctl kickstart -k gui/$(id -u)/com.omsstudy.hub` — the Hub comes back.

Delete the test lectures' OMS-II folders afterwards.

## 6. Move the tunnel

The NUC runs a dashboard-managed Cloudflare tunnel whose public hostname routes
to `http://127.0.0.1:8787`, the same port the mini uses, so the route needs no
change. Run that tunnel on the mini instead of the NUC:

1. On the NUC: stop the `cloudflared` Windows service (do not uninstall it).
   Two running connectors would split traffic between the machines.
2. On the mini: `sudo cloudflared service install <tunnel token>` (Zero Trust →
   Networks → Tunnels → the Hub tunnel → install connector).
3. From the phone, open the public hostname: Cloudflare Access asks for the
   allowed email, then the Hub loads.

A locally managed tunnel is the alternative:
`deploy/macos/cloudflared-config.example.yml`.

## Rollback

Stop the mini's connector (`sudo cloudflared service uninstall`) and start the
NUC's `cloudflared` service again. The NUC's Hub, database and files were never
changed. Stop the mini's Hub with
`launchctl bootout gui/$(id -u)/com.omsstudy.hub`.
