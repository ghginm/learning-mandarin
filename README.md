# Learning Mandarin — a local comprehensible-input workspace

A local system for learning **spoken** Mandarin from native-speaker video:
**video (comprehensible input) → listening → shadowing → Anki → conversation with ChatGPT Voice**.

Material is prepared automatically. A pipeline does the heavy work (speech recognition, clip cutting, Anki cards);
an AI agent (Claude Code) chooses the phrases and keeps a few modules ready ahead of you. You only study.

- **Audio-first:** every card and exercise uses the original speech from the video — no synthetic voices.
- **Quality over quantity:** 8–12 short, complete, reusable phrases (2–8 s) per video, not a card per word.
- **Never loses your history:** re-runs are idempotent; Anki notes are updated in place, review history is kept.
- **Dashboard in English or Russian** (switch in the header).

## Daily use

1. Open the dashboard (desktop shortcut, or `cn open` → `http://127.0.0.1:8770`).
2. The home screen answers "What should I do today?" — press **Start / Continue**.
3. A module is 5 steps with instructions and suggested time: watch the video → listen to the clips → shadowing →
   Anki cards → conversation practice (repeat passes add a short word-order practice). Mark steps as done; you can stop at any point.
4. At the end of a pass rate your comprehension; the dashboard suggests what's next (repeat or move on).
   It is advice, not a restriction.
5. Away from the computer: Anki on your phone (audio cards work offline).

Repeating a module creates no new cards and resets nothing: every attempt, "understood by ear" mark and
rating is kept.

### Conversation practice (ChatGPT Voice)

The dashboard suggests it (by default 2 × 10 minutes a week) once the material is consolidated.
**Copy context → Open ChatGPT → paste → switch on voice mode.** You can continue the same chat in the ChatGPT phone
app. Afterwards paste ChatGPT's feedback into the form — "what to review" goes into the next prompt.

## Setup (Windows, once)

Requirements: Windows 10/11, Python 3.12, [FFmpeg](https://ffmpeg.org/) on `PATH`, an NVIDIA GPU recommended
(Whisper runs on CPU too, just slowly), [Claude Code](https://claude.com/claude-code) for phrase selection
(optional: without it a heuristic selection is used and modules are marked *draft*), Anki desktop.

### 1. Install

```powershell
git clone https://github.com/ghginm/learning-mandarin.git
cd learning-mandarin
py -3.12 -m venv "$env:LOCALAPPDATA\cnlearn\venv"
& "$env:LOCALAPPDATA\cnlearn\venv\Scripts\pip.exe" install -e .
.\cn.cmd init          # create the database, add the starter channel (Zhangkai Chinese, Level 1)
.\cn.cmd open          # start the dashboard
```

The venv, downloaded videos and Whisper models (~5 GB) live in `%LOCALAPPDATA%\cnlearn`, outside the project.

Desktop shortcut (optional):

```powershell
$s = (New-Object -ComObject WScript.Shell).CreateShortcut("$([Environment]::GetFolderPath('Desktop'))\Chinese Learning.lnk")
$s.TargetPath = "$env:LOCALAPPDATA\cnlearn\venv\Scripts\pythonw.exe"
$s.Arguments = "-m cnlearn.launch"
$s.WorkingDirectory = (Get-Location).Path
$s.IconLocation = "$((Get-Location).Path)\assets\icon.ico,0"
$s.Save()
```

### 2. Settings

`config.toml` holds the shared defaults (English UI, English card translations, 10 expressions per video,
weekly target…). Put personal overrides in **`config.local.toml`** (git-ignored), for example a Russian setup:

```toml
[ui]
language = "ru"                  # dashboard default language (the RU/EN switch still works)

[learner]
native_language = "Russian"      # used in the ChatGPT prompt
notes_file = "my_words.docx"     # optional: words you already know (.docx/.txt), imported by `cn init`

[content]
translation_primary = "ru"       # translation on Anki cards
translation_secondary = "en"     # second, smaller translation ("" to hide)
```

### 3. Anki + AnkiConnect + AnkiWeb

1. Install [Anki](https://apps.ankiweb.net/), start it.
2. **Tools → Add-ons → Get Add-ons…** → code `2055492159` (AnkiConnect) → restart Anki.
3. Press **Sync** and sign in to AnkiWeb (create an account if needed).
4. On the phone: **AnkiDroid** (Android, free) or **AnkiMobile** (iOS) → same account → Sync.

Cards go to the **Chinese CI** deck:
- *Listening*: front — the original audio only; back — characters, pinyin, translation, a video frame, a link to
  that moment in the video.
- *Situation* (3–5 key phrases per module): a situation → you say the phrase → check against the audio.

Cards of modules prepared in advance stay suspended until you start the module.

### 4. YouTube cookies (only if YouTube asks to confirm you're not a bot)

Downloads are sometimes blocked (especially via VPN). Then:

1. Install the Chrome extension **"Get cookies.txt LOCALLY"**.
2. Open youtube.com while signed in (a separate Google account is fine), click the extension → *Export*
   (Netscape format).
3. Save the file as `%LOCALAPPDATA%\cnlearn\youtube_cookies.txt`.

The file contains your session: it is kept outside the project and must never be committed. Alternative: download
the video yourself and add it as a local file in the Library.

## Adding material

Usually the agent does it (see `AGENTS.md`): it keeps 2–4 modules ready and looks for new sources. By hand:
dashboard → **Library**: a YouTube channel, a single video, a local file, a transcript; **Prepare** button
(1–8 videos at a time, ≈ 3–5 minutes per video on a GPU).

## Commands

```
cn open                      # start the dashboard
cn prepare --next 4          # prepare the next 4 modules
cn anki sync                 # sync cards with Anki and AnkiWeb
cn check                     # data quality checks
cn status --write            # update STATUS.md
```

Full list: `cn --help` and `AGENTS.md`.

## Where data lives

- `data/` (git-ignored — your personal data): the database `learn.db` with your progress, audio clips, frames,
  transcripts, database backups. Keep the project folder in a synced folder (e.g. Google Drive) for a backup.
- `%LOCALAPPDATA%\cnlearn\`: Python environment, downloaded videos, speech-recognition models, logs.

### Hosted copy: backup and recovery

The site's database is the main copy of the progress. `cn remote backup` saves it to `data/backups/server/` (skipped
when nothing changed; all copies of the last 7 days, then one per day for 60 days, then one per month), together with
the server's settings. Run it hourly with Windows Task Scheduler: program `%LOCALAPPDATA%\cnlearn\venv\Scripts\pythonw.exe`,
arguments `-m cnlearn.cli remote backup`, start in the project folder. Clips, tracks and module files are always on the PC.

- **Bad data, server alive:** `cn remote restore` (newest copy) or `cn remote restore <file.db>`.
- **Server lost:** new Ubuntu server with the same ssh alias → `cn remote setup` → `cn remote restore` → install Caddy with
  the saved `data/backups/server/Caddyfile` → point the DNS records to the new address.
- **PC lost:** get the project folder from Google Drive, install as in the setup section, `cn remote sync`.
- **Study on the PC alone:** `cn remote restore --pc-only`, then `cn open --local`.

Clips and frames are cut from third-party videos for personal study only; don't publish them.
