# ytauto — AI YouTube Growth Platform

An autonomous pipeline that researches topics, writes and voices scripts,
edits and assembles video, generates SEO/thumbnails, gates quality, publishes
to YouTube on a schedule, and **learns from real performance data to improve
every subsequent video** — for a Tech / AI / how-to faceless channel.

This is not just a video generator. Every stage that used to be a single
"generate it and ship it" call is now a small competition: generate several
options, score them against real signals, ship the winner, and remember what
happened so the next video starts smarter.

```
┌─ INTELLIGENCE LAYER (runs continuously, informs every video) ─────────────┐
│  Competitor Intelligence · Viral Score Engine · Learning Agent            │
│  AI Memory (semantic search) · Self-Optimization · Growth Intelligence    │
└─────────────────────────────────────────────────────────────────────────┬─┘
                                                                            │
  keyword queue / research  ──▶  Viral Score Engine (11-factor gate)       │
        │                                                                  │
        ▼                                                                  │
  Script Intelligence (outline → hook → draft → retention pass →           │
                        voice pass → fact-check)                           │
        │                                                                  │
        ▼                                                                  │
  voiceover (edge-tts)  ──▶  Dynamic Visual Engine (per-segment stock      │
                              footage, no looping) ──▶ FFmpeg assembly     │
        │                                                                  │
        ▼                                                                  │
  Title AI (100 titles, scored)  +  Thumbnail AI (10 concepts, scored)     │
        │                                                                  │
        ▼                                                                  │
  Quality Gate (blocking)  ──▶  pass: scheduled YouTube upload             │
        │                       fail: held for human review (dashboard/TG)│
        ▼                                                                  │
  YouTube Analytics ingestion (CTR, retention curve, traffic sources) ─────┘
```

---

## Table of contents

1. [What's actually in here](#whats-actually-in-here)
2. [Prerequisites](#prerequisites)
3. [Install](#install)
4. [API keys & credentials](#api-keys--credentials)
5. [Configure](#configure)
6. [First run](#first-run)
7. [Running it](#running-it)
8. [The dashboard](#the-dashboard)
9. [Telegram bot](#telegram-bot)
10. [The intelligence layer, engine by engine](#the-intelligence-layer-engine-by-engine)
11. [Meditation channel](#meditation-channel)
12. [Data & storage](#data--storage)
13. [Cost management](#cost-management)
14. [Testing](#testing)
15. [Folder structure](#folder-structure)
16. [Automation (Task Scheduler)](#automation-task-scheduler)
17. [Troubleshooting](#troubleshooting)
18. [Environment variable reference](#environment-variable-reference)
19. [AI Operations Manager](#ai-operations-manager)
---

## What's actually in here

The pipeline stages you'd expect from any automation tool — research,
script, voice, footage, assembly, SEO, thumbnail, upload — all exist and
still work exactly as a simple pipeline would. What makes this a *growth
platform* rather than a video generator is the layer wrapped around them:

- Nothing ships as a single draft. Titles, hooks, and thumbnails are each
  generated in bulk (100 / 25 / 10 respectively), scored on independent
  axes, and only the winner is used — with every rejected candidate kept
  for later analysis.
- A **Quality Gate** can actually stop a video from publishing (topic
  score, title score, thumbnail score, script uniqueness, visual-sync
  coverage, predicted CTR/retention, and an overall quality floor). A
  failing video isn't discarded — it's held, and shows up in the
  dashboard's Review Queue and in `/review` on Telegram for a one-tap
  approve/reject.
- The **Learning Agent** pulls real YouTube Analytics per video — CTR,
  impressions, average-view-duration, the full retention curve, traffic
  source split — not just view/like/comment counts. It clusters where
  viewers actually drop off, and only surfaces a conclusion once there's
  enough sample size to trust it.
- A **Self-Optimization Engine** mines that data by category (which title
  formula, which hook type, which thumbnail style over/underperforms the
  channel's own average) and injects the finding directly into the next
  video's generation prompt — no human has to notice the pattern and edit
  a prompt by hand.
- A **Competitor Intelligence Engine** tracks a channel list you curate,
  finds videos that are overperforming *their own channel's normal
  distribution* (the actual "going viral" signal), and runs a real
  vision-model read of the thumbnail to say why.
- Everything shares one SQLite layer (`data/ytauto.db`) plus a local
  semantic-search index, so any engine can ask "what happened last time we
  tried something like this" without re-implementing its own storage.

See [The intelligence layer, engine by engine](#the-intelligence-layer-engine-by-engine)
for what each module actually does and how to point it at a file.

---

## Prerequisites

| Requirement | Version | Notes |
|---|---|---|
| Python | 3.11+ | `python --version` |
| FFmpeg | any recent | Must be on `PATH`; test with `ffmpeg -version` |
| Git (optional) | any | For version control |
| Disk space | ~3 GB free | PyTorch + Whisper + sentence-transformers models |

---

## One-click start (Windows and Mac)

After `git clone`, double-click **`START-WINDOWS.bat`** (Windows) or
**`START-MAC.command`** (Mac). The file checks the computer step by step and
fixes what it can, then the dashboard opens in the browser:

1. **Python 3.10+** — when missing, the download page opens with instructions.
2. **FFmpeg** — offered through `winget` (Windows) or Homebrew (Mac).
3. **Python packages** — installed with pip. You choose once between the small
   download (no NVIDIA graphics card) and the large one (NVIDIA card).
4. **.env** — created from `.env.example` and opened so you can paste your
   Anthropic key and the free Pexels key; press Enter in the start window when
   the file is saved.

To only see what is ready (nothing is installed, nothing is started):

```powershell
START-WINDOWS.bat --check        # Windows
./START-MAC.command --check      # Mac
python launch.py --check         # any system
```

Mac notes: if macOS refuses to open the file the first time, right-click it →
**Open**. If it says "permission denied", run `chmod +x "START-MAC.command"`
once. On a Mac the packages go into a private `.venv` folder inside the
project, created automatically.

### Desktop app

The start files open **ytauto Studio** in its own app window instead of the
browser (add `--browser` for the old behaviour). The first start offers a
shortcut: Desktop + Start menu on Windows, `~/Applications/ytauto.app` on Mac.

- **Windows:** closing the window keeps ytauto running in the tray, so the daily
  schedule keeps working. The tray menu shows the next scheduled video, a
  *Start with Windows* switch and *Quit*.
- **Mac:** closing asks whether to quit or keep it running in the Dock.

```bash
python desktop.py                    # open the app
python desktop.py --install          # create the shortcut (Windows / Mac)
python desktop.py --autostart on     # start with the computer, hidden in the tray
python desktop.py --uninstall        # remove shortcuts and autostart
```

### Downloadable app (no Python needed)

Step-by-step install guide: [INSTALL.md](INSTALL.md).

A ready-made **ytauto Studio** app for Windows and Mac: Python, every library and ffmpeg are inside.

| Computer | File | How to install |
|---|---|---|
| Windows 10/11 (64-bit) | `ytauto-Studio-<version>-windows-setup.exe` | Run it. No admin rights needed. If SmartScreen says "Windows protected your PC": **More info → Run anyway** (the app is not code-signed). |
| Windows, no install | `ytauto-Studio-<version>-windows-portable.zip` | Unzip, open `ytauto Studio.exe`. |
| Mac with Apple chip (M1-M4) | `ytauto-Studio-<version>-mac-apple-silicon.dmg` | Open, drag **ytauto Studio** to **Applications**. First start: right-click the app → **Open** → **Open**. |
| Mac with Intel chip | `ytauto-Studio-<version>-mac-intel.dmg` | Same as above. |

If a Mac says the app "is damaged", run once in Terminal: `xattr -dr com.apple.quarantine "/Applications/ytauto Studio.app"`
(the app is not notarized by Apple, so macOS blocks downloaded copies until this flag is removed).

**Where the files come from:** GitHub → this repo → **Releases** (push a tag such as `desktop-v1.0.1`), or
**Actions → desktop-app → Run workflow** and download the files from the run. To build on your own
computer: `pip install -r requirements-app.txt pyinstaller` then `python desktop_build/build.py`
(output in `desktop_build/dist/`; Windows also needs Inno Setup 6 for the installer).

**Your data:** settings, API keys (`.env`), YouTube logins, the database and made videos live in
`%LOCALAPPDATA%\ytauto Studio` (Windows) or `~/Library/Application Support/ytauto Studio` (Mac).
Updating or uninstalling the app never deletes them. To start with your existing data, copy `.env`,
`client_secrets.json`, `token*.json`, `tokens/`, `data/` and the `*_settings.json` files there.

**Left out of the app** (to keep it ~250 MB instead of 2 GB+): Whisper burned-in captions in the main
pipeline (videos are made without them; YouTube adds automatic captions) and the local semantic memory.
3D parallax works (it uses a small ONNX depth model). The full Python install above has everything.

### 3D parallax on meditation footage

Real clips filmed from a still camera get a slow 3D camera move: a depth model (Depth Anything V2 Small,
free, runs on your PC; downloaded once, about 100 MB) works out what is near and far, and the picture is
re-drawn so near things shift more than far things. The move repeats exactly over each loop, so loops stay
seamless. Drone and panning shots are left as they are. Meditation Studio → Settings: **3D parallax**
(Auto / Every clip / Off), **3D strength** and **3D clips per video** (each takes about 1-4 minutes to render).

### Daily meditation schedule

**Schedule** page: up to 6 runs a day, each with its own time, weekdays, length,
theme (*Claude picks the trend*, *next in rotation*, or a fixed theme) and an
optional custom theme. *Upload automatically* off = the videos are made and kept
for review. Runs happen while the app is open; a run that comes due while
another video is being made waits up to 12 hours, and missed runs are listed
(and reported by the AI Ops watchdog).

---

## Install

```powershell
git clone <repo-url> ytauto
cd ytauto
```

**CPU-only machines (recommended — avoids a multi-GB CUDA download):**

```powershell
pip install torch torchvision torchaudio --index-url https://download.pytorch.org/whl/cpu
pip install -r requirements.txt
```

**With an NVIDIA GPU:**

```powershell
pip install -r requirements.txt
```

Whisper (captions) will use the GPU automatically via the installed PyTorch
build. The local embedding model used for semantic search
(`sentence-transformers`) reuses this same PyTorch install — no separate
download beyond its own ~80 MB model weights, fetched once on first use and
cached locally after.

Run the test suite once to confirm everything imports cleanly:

```powershell
pytest tests/ -q
```

---

## API keys & credentials

### A. Anthropic API key (required)
<https://console.anthropic.com/settings/keys> — every generative engine
(script, hooks, titles, thumbnails' vision scoring, competitor analysis,
growth intelligence) runs on this one key.

### B. Pexels API key (required)
<https://www.pexels.com/api/> — free tier: 200 requests/hour. Used per
script segment by the Dynamic Visual Engine.

### C. YouTube Data API v3 key (recommended)
Used by the Viral Score Engine's competition scoring, the Competitor
Intelligence Engine, and rank tracking. Without it, these fall back to
neutral defaults rather than failing — but you'll get much weaker topic
selection. Enable "YouTube Data API v3" in your Google Cloud project and
create an API key.

### D. YouTube OAuth 2.0 credentials (required for upload)
1. [Google Cloud Console](https://console.cloud.google.com/) → create/select a project.
2. **APIs & Services → Library** → enable **YouTube Data API v3**.
3. **APIs & Services → Credentials → Create Credentials → OAuth client ID**.
4. Application type: **Desktop app**.
5. Download the JSON, rename it to `client_secrets.json`, place it in the repo root.
6. **APIs & Services → OAuth consent screen** → status **Testing** → add your Google account as a test user.

> **Custom thumbnails require a phone-verified channel.** If yours isn't
> verified, thumbnail upload logs a warning but the video still uploads —
> verify at <https://www.youtube.com/verify>.

### E. Telegram bot (optional, recommended)
1. Message **@BotFather** → `/newbot` → copy the token.
2. Message **@userinfobot** → copy your numeric chat ID.

Without this, the pipeline runs the same — you just lose push notifications
and the `/review`, `/approve`, `/reject`, `/ask`, `/run`, `/stats` etc.
remote-control commands.

### F. Google Sheets (optional)
Leave `GOOGLE_SHEET_ID` blank — a tracking spreadsheet is created
automatically on first sync and the ID is written back to `.env`.

---

## Configure

```powershell
copy .env.example .env
notepad .env
```

Fill in at minimum `ANTHROPIC_API_KEY` and `PEXELS_API_KEY`. See the
[full reference table](#environment-variable-reference) at the bottom for
every variable, including the v3 additions (`TARGET_VIDEO_MINUTES`,
`MAX_UPLOADS_PER_DAY`, `YOUTUBE_PRIVACY=scheduled`).

Channel identity, tone, and content pillars live in
`.claude/CHANNEL-IDENTITY.md` / `config/channel-identity.json` — edit these
to point the whole pipeline at a different niche without touching code.
Runtime-tunable settings (seed topics, competitor channel list, monthly
budget, auto-reply behavior) live in `channel_settings.json`, editable from
the dashboard's Settings tab or the `/api/settings` endpoint.

---

## First run

```powershell
python master.py --dry-run --count 1
```

A browser window opens for the YouTube OAuth consent screen — sign in with
the account that owns your channel, click **Allow**. `token.json` is saved
and reused silently after this. `--dry-run` runs every stage except the
actual upload, so this first run is a safe way to confirm the whole
pipeline works before anything goes near your channel.

---

## Running it

```powershell
# CLI — one video, scheduled for upload
python master.py --count 1

# CLI — dry run, no upload
python master.py --count 1 --dry-run

# Web dashboard (recommended) — full control, live pipeline view,
# Review Queue, Competitor Intelligence, Growth Intelligence, all in one place
python dashboard.py
# → http://127.0.0.1:8000
```

Per-keyword output lands in `output/<slug>/`:

```
output/<slug>/
  script.txt              generated script (with [VISUAL:] cues)
  fact_check.json         claims the Fact-Check pass flagged (if any)
  voice.mp3               edge-tts narration (cues stripped)
  clips/segments/         per-segment stock clips (Dynamic Visual Engine)
  work/                   scaled clips, concat list, Whisper captions
  video.mp4               final assembled video
  seo.json                title (+ 2 runner-up alternatives), description, tags
  thumb_concepts/         all 10 rendered thumbnail concepts
  thumbnail.jpg           the winning concept
  held_for_review.json    present only if the Quality Gate held this video
  uploaded.txt            YouTube video ID, once published
```

Every stage is idempotent — if its output file already exists, the stage is
skipped, so re-running a partially-failed keyword resumes instead of
restarting.

---

## The dashboard

`python dashboard.py` → `http://127.0.0.1:8000`. Sidebar sections:

| Section | What it's for |
|---|---|
| Overview / Pipeline / Videos | Live run status, per-video stage progress, uploaded videos |
| Optimizer | Post-upload SEO score + rank tracking |
| Analytics / Shorts / Calendar | YouTube stats, Shorts management, publish calendar |
| Schedule / Account | Daily-run scheduler, YouTube OAuth connection status |
| **Costs** | Real Anthropic spend, by stage/model/video, with budget tracking |
| Goals | Auto-generated milestones (subs, watch hours, YPP progress) |
| Agent | Learning Agent status — auto-learn interval, channel insights |
| Channel SEO | Channel-level description/keywords optimizer |
| **Review Queue** *(v3)* | Videos the Quality Gate held — approve to upload anyway, or reject |
| **Competitors** *(v3)* | Add channels to track, trigger a scan, see flagged breakout videos |
| **Intelligence** *(v3)* | The seven growth-intelligence answers in one view, plus free-text `/ask` |
| Settings | Niche, seed topics, voice style, auto-reply, budget |

The Competitors section starts empty on purpose — competitor tracking is a
human-curated list (add a channel by `@handle`, URL, or channel ID), not an
auto-discovered one, so nothing scans until you decide who to track.

### Dashboard security

Every route (API, `/output` files, the `/ws` websocket) goes through
`security.DashboardAuthMiddleware`:

- **`DASHBOARD_TOKEN` unset** (default) — only `127.0.0.1` / `::1` can
  connect. Fine for running on your own PC.
- **`DASHBOARD_TOKEN` set** — required on every request. Open
  `http://<host>:8000/?token=<value>` once; an HTTP-only cookie keeps you
  signed in for 30 days. Scripts can send `Authorization: Bearer <value>`.
  **Always set this for Docker / VPS deployments** — the container binds
  `0.0.0.0` and refuses all non-loopback traffic without it.

Logs pass through `security.RedactingFilter`, which masks API keys and
tokens (Google `key=`, `sk-ant-…`, Telegram bot tokens, OAuth tokens), and
`log.txt` rotates at 5 MB. Runtime state (`data/`, `*.json` state files,
logs) is git-ignored — starter copies of the settings files live in
`examples/`.

### Health, state and safety checks

- `GET /api/health` — config problems, database, Anthropic credit state,
  YouTube quota estimate, disk, budget, pipeline status (`ok` / `degraded` /
  `error`). `GET /healthz` is an unauthenticated liveness probe (Docker
  `HEALTHCHECK` uses it).
- `GET /api/videos/states` — where every video is: `planned → scripted →
  voiced → assembled → seo_done → thumbnailed → gate_passed | held →
  approved | rejected → scheduled → published`, or `failed` with the stage
  and error.
- `master.py` refuses to start when the config has errors
  (`config.validate_config()`) or the Anthropic API is unusable — nothing
  gets produced on fallback content.
- `content_policy.py` keeps investment advice, guaranteed-income claims,
  medical claims, gambling, piracy, deception, adult and election topics
  out of research and holds such videos in the review queue. Add your own
  phrases with `content_policy_extra_blocklist` in channel settings.
- Caption look: Settings → *Caption style* (`classic`, `bold_yellow`,
  `boxed`, `minimal`).
- `LOG_FORMAT=json` writes one JSON object per line to `log.txt`.

### Reproducible installs

`requirements.txt` uses minimum versions. Once a setup works, pin it so
Docker/VPS builds get the exact same versions:

```bash
python tools/freeze_requirements.py      # writes requirements.lock (only what ytauto needs)
git add requirements.lock && git commit -m "Pin dependency versions"
pip install -r requirements.txt -c requirements.lock   # later local installs
```

The Dockerfile uses `requirements.lock` automatically when it exists.

---

## Telegram bot

If `TELEGRAM_BOT_TOKEN` / `TELEGRAM_CHAT_ID` are set, both a notification
feed and a remote-control command bot start automatically with the
dashboard.

| Command | Does |
|---|---|
| `/status` | Pipeline running? Current keyword? Videos produced? |
| `/run [N] [dry]` | Start the pipeline, e.g. `/run 2` or `/run 1 dry` |
| `/stop` | Finish the current video, then halt |
| `/stats` | Channel analytics (views, watch hours, YPP progress) |
| `/videos` | Last 5 uploaded videos with links |
| `/shorts` / `/short <kw>` | List / generate a Short |
| `/schedule` | Current daily-run schedule |
| `/review` | Videos currently held by the Quality Gate |
| `/approve <slug>` | Approve a held video and upload it anyway |
| `/reject <slug>` | Reject a held video (stays unpublished) |
| `/ask <question>` | Ask the Growth Intelligence layer anything, e.g. *"what should I publish tomorrow"* |

---

## The intelligence layer, engine by engine

Every module below lives at the repo root; each file's docstring explains
*why* it exists in more depth than this table.

| Engine | File | What it does |
|---|---|---|
| **Recommendation / Viral Score** | `recommend.py` | Scores every candidate topic on 11 factors (competition weighted by incumbent channel size, CTR/watch-time/audience-fit judged by Claude, historical performance) before it's allowed into the queue. Rejected ideas stay logged, not discarded. |
| **Competitor Intelligence** | `competitor.py` | Tracks channels you configure; computes views/hour and views/subscriber to find genuine breakouts; runs a vision-model read of the actual thumbnail only on the top overperformers (cost stays proportional to signal). |
| **Script Intelligence** | `script.py` | Five real stages: outline (information hierarchy + curiosity loops) → hook selection → draft → retention-structure pass → spoken-delivery pass → fact-check (flags, never silently rewrites). Each stage degrades to the previous one's output on failure. |
| **Hook Optimizer** | `hooks.py` | Generates ~25 candidate opening hooks across 11 proven types, predicts drop-off/CTR-influence/curiosity/engagement for each, ships the best. |
| **Dynamic Visual Engine** | `visual_planner.py`, `visuals.py`, `assemble.py` | Builds a per-segment shot plan straight from the script's own `[VISUAL:]` cues and gives every segment its own distinct stock clip, trimmed to its own duration — no flat pool looped for the whole video. |
| **Title AI** | `titles.py` | 100 candidate titles across 10 formulas, scored on 5 axes, top 3 kept (best used, 2 runners-up saved to `seo.json`). |
| **Thumbnail AI** | `thumb.py` | 10 concepts (4 templates × multiple source frames), scored on real pixel contrast/edge-density plus a vision-model read of the actual rendered image. |
| **Quality Gate** | `quality_gate.py` | Blocking pass/fail before upload: topic score, title score, thumbnail score, hook score, script uniqueness (local n-gram overlap vs. recent scripts), visual-sync coverage, predicted CTR/retention, overall quality floor. A failing or errored gate holds the video for human review rather than either publishing unchecked or crashing the pipeline. |
| **Learning Agent** | `agent_memory.py`, `youtube_analytics.py` | Pulls per-video CTR, impressions, average-view-duration/percentage, full retention curve, and traffic-source split from the YouTube Analytics API; clusters where retention drops cluster across videos; gates every derived insight behind a minimum sample size. |
| **AI Memory** | `memory.py`, `embeddings.py` | Local semantic search (sentence-transformers, no API key) over every idea/title/hook/thumbnail-concept/script/competitor-video ever produced — "find topics similar to X and how they performed." |
| **Prompt Versioning** | `prompt_registry.py` | Hashes and logs every prompt template actually used in production, so performance can eventually be attributed to a specific prompt version. |
| **Automatic A/B Testing** | `ab_testing.py` | Epsilon-greedy exploration (15%) in titles/hooks/thumbnails — most videos ship the top scorer, some deliberately ship #2, so the scoring rubric itself gets checked against real outcomes. |
| **Self-Optimization** | `self_optimize.py` | Mines published-video performance by category (title formula, hook type, thumbnail style) against the channel's own average, and injects confident findings directly into the next generation prompt. |
| **Growth Intelligence** | `growth_intelligence.py` | Answers the standing questions directly — what to publish tomorrow, best title/hook pattern, trending thumbnail style, exploding competitors, low-competition opportunities — plus free-text `ask()` grounded in that same data. |
| **Shared data layer** | `db.py` | SQLite (`data/ytauto.db`): ideas, variants (titles/hooks/thumbnails with every candidate + score), videos (with analytics), learnings, competitor tracking, embeddings, prompt versions, quality-gate history. `db.get_full_context(slug, keyword)` gives any engine the full picture in one call. |

---

## Meditation channel

A second, separate pipeline makes long faceless meditation videos (default 90 min, 30–180 min range, music only, no voice) for its own YouTube channel. Claude plans every video, so each one is different. The AI-tools channel keeps running untouched.

**How a video is made** (dashboard → 🧘 Meditation shows each stage live)
1. **Research (Claude):** picks the theme and a specific angle (e.g. "rainy cabin night for falling asleep"). It looks at the channel's recent videos so it doesn't repeat itself, and at what is trending right now. Trends come from Claude's web search, plus the most-viewed recent meditation videos when `YOUTUBE_API_KEY` is set.
2. **Script (Claude):** the production plan for one specific place: a shot list with one distinct real shot per clip (subject, place, light, camera move, and the stock search for it), the music recipe (root note, chord, binaural beat, rain/ocean/wind/stream textures, singing bowls), thumbnail words and chapters named after what is on screen. The script avoids every angle, place, title, thumbnail word, chapter name and shot of the last 30 videos. A second Claude pass grades it against a 100-point checklist; below 85 it is rewritten once with the editor's notes, and the better-graded version is kept (the score shows on the video card).
3. **Motion scenes:** each scene is painted in code as a seamless 60-second loop. There are 8 scenes: moonlit lake, aurora, sunset ocean, misty forest, cosmic nebula, rain on a window, candle glow and lotus pond, each in 3 colour variants. Every video gets new terrain, stars and layout from its own seed. Scenes render in parallel, sized to free RAM.
4. **Music:** a generated seamless ambient soundtrack from the script's recipe, layered under your own tracks from `music/` when present. Loudness-normalised to −20 LUFS.
5. **Visual loop:** the scenes are cross-faded into one cycle that loops without a visible seam.
6. **Assemble:** the cycle is repeated under the soundtrack for the full length by stream copy, so a 90-minute video doesn't need a 90-minute re-encode.
7. **Quality check:** length, resolution, audio present and not silent, no black frames, and the content policy (no medical claims). Anything that fails is held for review.
8. **SEO (Claude) scored to 100:** title, description and tags describe what is really on screen (the chosen clips' own titles), never the backup animated scene names. Every video gets an SEO score out of 100 (`meditation/seo_score.py`): title length and keyword position, the length in the title, a title new for the channel, a 1500+ character description with the keyword up front, chapters, 3–5 hashtags, a full 300–500 character tag budget, the keyword as a tag, a playlist, and no false claims (no "HDR"). Everything fixable from known facts is repaired automatically; when rules still fail Claude rewrites the title/intro/tags (twice at most) and the best-scoring version is kept. A video below *min_seo_score* (default 90) is held for review. *🎯 SEO to 100* on a video card re-scores and repairs an existing video.
9. **Thumbnail:** three designs from real 4K frames (the best hero in the house style, a second different-looking hero, and a second layout). Claude Vision compares them with the current top thumbnails of the niche (when `YOUTUBE_API_KEY` is set) and picks the strongest; the others stay as `thumbnail_v1..3.jpg` for YouTube's Test & Compare, and you can switch with one click on the video card.
10. **Upload:** scheduled on the meditation channel's own slots (default 1/day), with its own token file `token_meditation.json`.

Without `ANTHROPIC_API_KEY` a local planner fills the same plan (theme rotation, matching scenes, template titles), so the pipeline still runs. The dashboard marks which stages Claude did. Claude calls use `claude-opus-5-5` (change it in the dashboard settings) with structured JSON output and server-side refusal fallback. They cost a few cents per video and are logged in Costs.

`visual_mode: photos` switches to the older still-image mode: AI images (OpenAI / Stability), then Pexels, then generated art, with a slow zoom.

**Setup** (the Meditation page walks you through it)
1. Add `ANTHROPIC_API_KEY=sk-ant-…` to `.env` and restart the dashboard.
2. Google Cloud Console → enable **YouTube Data API v3** → Credentials → *Create OAuth client ID* → **Desktop app** → download the JSON. Upload it on the Meditation page, or save it as `client_secrets.json`. While the OAuth app is in "Testing", add your Google account under *OAuth consent screen → Test users*.
3. *Connect channel* (or `python -m meditation auth`). In the Google login, pick the **meditation** channel / brand account.
4. Make one: *Generate video*, or `python -m meditation run --minutes 90` (add `--theme rain_sleep` to fix the theme, `--dry-run` to make and check without uploading).
   Your own idea: type a **custom theme** on the Run form (e.g. "Kyoto temple garden in rain at night"), optionally with its mood and purpose, and set **footage clips in this video** (4–40). From the command line: `python -m meditation run --custom-theme "Kyoto temple garden in rain" --mood night --purpose sleep --clips 24`. The closest built-in theme lends its sound and style; the clip count applies to that run only.
5. Optional: tick *Make & upload one video every day at…*, or send `/meditate 60 rain_sleep` to the Telegram bot.

**Footage quality:** every real clip passes a beauty check (Claude Vision) and a picture check after download; clips at the video's full resolution are chosen before upscaled ones; a 64-bit picture fingerprint stops a clip that *looks like* one used in any earlier video (or earlier in the same video) even when it is a different stock clip; titles/tags that mention people, cars, traffic or signs are refused. Each clip's brightness is matched to its mood before the colour grade, so the shots of one video sit together. 4K videos are capped at 20 Mbps (1080p at 6 Mbps). `quality_report.json` in each video folder lists every clip's source resolution, beauty score and subject, the final picture, and the script / SEO / thumbnail results.

Settings live in `meditation_settings.json` (editable from the dashboard); output goes to `output_meditation/<slug>/` (`plan.json` holds Claude's research and script, `progress.json` the stage log). Stop a run with the Stop button (or create a file named `STOP_MEDITATION`). Pressing *Generate* again resumes the unfinished video with the same plan.

Painting the scenes takes about 8–15 minutes on a desktop CPU (about 0.2–0.5 s per 1080p frame, 1,440 frames per scene). After that, the length of the video barely matters.

## AI Operations Manager

The AI Manager (default name "Rafi") supervises the whole system: every channel,
all three pipelines (main, Meditation Studio, Tutorial Studio) and every AI engine.
You can talk to it, ask it for reports, and let it do routine operations work.
Anything that changes what gets made or published waits for your approval.

**Where to find it**
- Dashboard → **🧭 AI Manager**. The home screen shows live KPIs (channels,
  active AI engines, running pipelines, approvals, health score), quick actions,
  conversation history, the assistant, system health with a trend line, your
  channels, pending approvals and recent activity. Other tabs: approvals inbox,
  reports, health board, 7-day publishing plan with channel/video scorecards,
  activity log, settings. If the page says the server is "running an older
  version", restart the dashboard (`start_dashboard.bat`).
- Telegram: send any normal message to talk to it, or use `/m <text>`, `/brief`,
  `/report [channel]`, `/health`, `/approvals`, `/newchat`. Approval requests
  arrive with ✅ Approve / ✖ Deny buttons.
- Terminal: `python -m ops` (interactive) or `python -m ops "how are my channels doing?"`.

**What it can do** (`ops/tools.py`, 36 tools)

| Tier | Runs | Examples |
|---|---|---|
| read | always | system overview, channels, videos, review queue, costs, engine health, goals, growth/learning insights, competitor signals, logs, video/channel scorecards, trend opportunities, earnings & YPP status, publishing plan, health check |
| safe | by itself (from autonomy *approve* up) | refresh analytics, scan competitors, queue keywords, write a report, save a note about your preferences, apply safe repairs |
| approval | only after you approve | start/stop a pipeline, approve/reject/upload a video, regenerate a thumbnail, change a daily schedule |

It cannot delete videos, disconnect channels or change API keys. Those tools
don't exist. Every action and approval is written to the activity log
(`ops_audit` table).

**Autonomy levels** (AI Manager → Settings): *observe* (look and report only),
*suggest* (every action waits for you), *approve* (default: safe actions run, the
rest wait), *autopilot* (also runs the approval-tier actions you tick, e.g.
`stop_pipeline`). Unanswered approval requests expire after 72 hours.

**Scheduled work** (runs while the dashboard is running)
- Daily brief at 08:00 and a weekly report on Mondays at 09:00 (dashboard + Telegram).
- Watchdog every 30 minutes. It checks run locks, stuck/failed videos, Anthropic
  credit, AI budget, YouTube quota, config, disk space, channel logins, missed
  schedules, the review backlog and log errors. It only fixes two things by
  itself: dead run-lock files and leftover stop flags. Everything else is
  reported, and new warnings go to Telegram at most every 12 hours.

**Video and channel scorecards** (`ops/auditor.py`). Each video gets a 0–100 score
across SEO (YouTube's title/description/tag/hashtag limits), thumbnail (size,
16:9, 2 MB, brightness/contrast, plus an optional Claude vision review),
Quality Gate, content policy, **originality** and performance. Originality
flags near-duplicate titles and descriptions, because YouTube demonetizes
repetitive, mass-produced uploads. Channel scorecards cover upload cadence,
backlog, held videos and YouTube Partner Program progress (1,000 subscribers +
4,000 watch hours in 12 months).

**Earnings.** `earnings_status` reads 12-month watch hours and subscribers. It
shows estimated revenue only when the channel's login has the
`yt-analytics-monetary.readonly` permission (useful once a channel is in YPP).
The manager never promises income. It reports what the data shows and
recommends what is most likely to help.

**Talking to the assistant**
- Answers stream in as they are prepared. A step list shows each tool as it runs
  (expand it on any answer). **■ Stop** (or Esc) cancels a running answer.
- Answers come with cards and charts built only from the tool results:
  channel cards, analytics, earnings and YPP progress, video and channel
  scorecards, trend opportunities, publishing calendar, health, costs and
  pipeline status. Approval requests appear as cards with a confirm step.
- 📎 attaches up to 4 images (or paste or drop them), for example a thumbnail to
  review. Images are checked and shrunk to 1568 px on the server.
- The channel selector focuses the assistant on one channel.

**Voice** (`ops/voice.py`, AI Manager → Settings → Voice). Press 🎙 and talk.
Recording stops when you pause, the server transcribes it, and the answer is read
aloud. **Voice chat** keeps listening after each answer (hands-free). Press 🎙 or
Esc to interrupt it while it speaks. 🔊/🔇 mutes spoken answers. Live captions
show what it heard while you talk.

| | Provider | Needs |
|---|---|---|
| Speech-to-text | Whisper on this PC (default; `base` model, downloads ~140 MB once) | `openai-whisper` + ffmpeg |
| | OpenAI transcription | `OPENAI_API_KEY` |
| Text-to-speech | Microsoft Edge neural voices (default, free; Bangla voice for Bangla text) | `edge-tts` |
| | OpenAI speech / ElevenLabs | `OPENAI_API_KEY` / `ELEVENLABS_API_KEY` |

All speech providers run on the server, and keys never reach the browser. The
settings screen shows which providers are ready, and why the others aren't.
Voice follows the same rules as typing, plus two more:
- A spoken request never runs an approval-tier action by itself, even on
  autopilot. It always waits for your approval.
- When a transcript is unclear (Whisper confidence below the threshold, 0.55 by
  default, re-checked on the server), nothing that changes the system can run.
  The page shows what it heard and asks you to confirm or say it again.

**Cost.** The manager runs on `claude-opus-5-5` with prompt caching. Expect a few
cents per chat message and roughly $0.03–0.15 per brief or report. It has its own
monthly budget (default $15, AI Manager → Settings). It stops chatting when the
budget is reached or the Anthropic account is out of credit. Spend is logged
under the `ops_*` stages on the Costs page. Reports fall back to a plain template
when Claude is unavailable.

## Data & storage

| File / path | Contents |
|---|---|
| `data/ytauto.db` | SQLite — ideas, variants, videos, learnings, competitor tracking, embeddings, prompt versions, gate log. Created automatically on first import of `db.py`. |
| `agent_memory.json` | Legacy JSON learning-agent store (still authoritative for `agent_memory.py`'s own reads; mirrored into `data/ytauto.db` on every write). |
| `cost_log.json` | Every Anthropic API call ever made: stage, model, tokens, cost, slug. Powers the dashboard's Costs tab and the budget circuit breaker. |
| `goals.json`, `milestones.json` | Auto-generated growth goals and view-count milestones. |
| `channel_settings.json` | Runtime-editable settings — niche, seed topics, competitor channel list, monthly budget, auto-reply behavior. |
| `used_keywords.json`, `keywords_queue.json` | 30-day keyword dedup log and the manual/researched keyword queue. |
| `output/<slug>/` | Full per-video working directory (see [Running it](#running-it)). |

---

## Cost management

Real measured cost for one video through the full v3 pipeline: **~$0.37**
(script pipeline ~$0.09, title generation+scoring ~$0.10, hook
generation+scoring ~$0.04, thumbnail vision scoring ~$0.06, visual
planning ~$0.02, SEO ~$0.02) — roughly 4-7x v1's simple single-shot
pipeline (~$0.05-0.10/video), which is why `MAX_UPLOADS_PER_DAY` now
defaults to **1** instead of 6: at 1/video/day that's ~$11/month; at the
old default of 6/day it would be ~$67/month against a typical $50 budget.

`channel_settings.json`'s `monthly_budget_usd` (default `$50`) is **enforced**,
not just displayed: `master.py` checks `cost_tracker.check_budget()` before
every video and skips (with a Telegram alert) once you're over budget for
the month, rather than silently spending past it.

---

## Testing

```powershell
pytest tests/ -q
```

47 tests cover the pure-logic paths of every v3 engine (scoring math,
segmentation, A/B selection, semantic search, self-optimization detection,
the quality gate's pass/fail logic) with all network/LLM calls mocked.
`tests/conftest.py`'s `clean_db` fixture wipes anything the suite writes to
`data/ytauto.db` after every test — the suite never leaves rows behind in
your real data.

---


### End-to-end test

`tests/test_e2e_pipeline.py` runs the real `master.py` for one keyword —
queue, config checks, run lock, every script stage, the visual plan, the
FFmpeg render with captions, SEO + chapters, thumbnails, the Quality Gate,
the publish guard and the state machine — with only the external services
faked (Anthropic, edge-tts, Whisper, Pexels, YouTube). It needs `ffmpeg` on
PATH (skipped otherwise) and takes about a minute. Run it alone with
`python -m pytest tests/test_e2e_pipeline.py -q`.

`tests/test_e2e_flows.py` covers the other paths the same way: a weak video
held by the Quality Gate and uploaded only after approval, a failed stage
that re-queues the keyword and resumes from cache on the next run, the daily
cap moving the next video to the next free day, and a vertical Short
scheduled after its video.

All end-to-end tests carry the `e2e` marker — for a quick run (a few
seconds) skip them: `python -m pytest -m "not e2e" -q`.

## Folder structure

```
ytauto/
├── master.py              orchestrator — research → … → upload, per keyword
├── dashboard.py            FastAPI web UI + Telegram bot host
├── web/                    dashboard API routes, one module per area
├── ops/                    AI Operations Manager: tools, policy, chat loop, auditor, reports, watchdog
│   ├── core.py             shared state, websocket broadcast, task tracker
│   ├── youtube.py          OAuth, channel info, analytics
│   ├── videos.py           per-video actions, settings
│   ├── pipeline.py         run/stop, scheduler, logs, health, keyword queue
│   ├── review.py           Quality Gate review queue
│   ├── growth.py           milestones, costs, goals, agent, competitors
│   └── channel_seo.py      channel SEO tools
├── tools/check_names.py    static "undefined global name" check (used by tests)
├── db.py                  shared SQLite layer
├── config.py              typed config from .env
├── channel_settings.py    runtime-editable settings (JSON-backed)
│
├── research.py            multi-source keyword discovery
├── recommend.py           Viral Score Engine
├── competitor.py          Competitor Intelligence Engine
├── script.py              Script Intelligence (5-stage pipeline)
├── hooks.py               Hook Optimizer
├── titles.py              Title AI
├── thumb.py               Thumbnail AI
├── visual_planner.py      Dynamic Visual Engine — planning
├── visuals.py             Dynamic Visual Engine — clip download
├── assemble.py            FFmpeg assembly (flat + scene-synced paths)
├── voice.py               edge-tts narration
├── quality_gate.py        blocking pre-publish checks
├── upload.py              YouTube OAuth + resumable upload + scheduling
│
├── agent_memory.py        Learning Agent
├── youtube_analytics.py   per-video Analytics API ingestion
├── self_optimize.py       category-performance mining → prompt evolution
├── memory.py              AI Memory (semantic search)
├── embeddings.py          local sentence-transformers wrapper
├── prompt_registry.py     prompt versioning
├── ab_testing.py          epsilon-greedy A/B selection
├── growth_intelligence.py Phase-3 query layer
│
├── cost_tracker.py        API spend log + budget circuit breaker
├── goals.py, gdrive.py, sheets.py, channel_optimizer.py, ...
├── telegram_bot.py, telegram_commands.py
│
├── templates/index.html   dashboard frontend (Alpine.js + Tailwind CDN)
├── tests/                 pytest suite
├── data/ytauto.db          SQLite (auto-created)
├── output/<slug>/          per-video working directories
└── config/channel-identity.json, .claude/CHANNEL-IDENTITY.md
    — single source of truth for niche/tone/pillars
```

---

## Automation (Task Scheduler)

1. **Win + S** → "Task Scheduler" → **Create Basic Task…**
2. Name: `ytauto daily`. Trigger: **Daily**, your preferred time.
3. Action → Start a program → Program/script: `run.bat`, Start in: the repo folder.
4. Task **Properties → Settings**: enable *stop if runs longer than 3 hours*
   and *run as soon as possible after a missed start*.

`run.bat` runs `master.py --count 1` and appends output to `log.txt`. For
the dashboard + Telegram bot + background learning/competitor-scan loops to
run continuously, keep `python dashboard.py` running instead (e.g. as a
scheduled task with no end time, or a Windows service wrapper).

---

## Troubleshooting

**`ModuleNotFoundError: No module named 'whisper'`**
`pip install openai-whisper`

**`ModuleNotFoundError: No module named 'sentence_transformers'`**
`pip install sentence-transformers` — needed for AI Memory / semantic search.

**First AI-Memory call is slow / shows HuggingFace Hub requests**
Normal — the local embedding model downloads once (~80 MB) and caches;
every call after the first is fully offline.

**`FileNotFoundError: ffmpeg not found`**
Install FFmpeg, add its `bin/` folder to `PATH`.

**FFmpeg subtitle filter fails on paths with spaces**
Move the project to a path without spaces (e.g. `C:\ytauto\`).

**`HttpError 403` on thumbnail upload**
Channel needs phone verification: <https://www.youtube.com/verify>

**`quota exceeded` from YouTube Data API**
10,000 units/day free tier; a search costs 100 units. The Viral Score
Engine and Competitor Intelligence Engine both consume quota — if you hit
the limit, competition/vision scoring falls back to neutral defaults
rather than blocking the run.

**Google Drive backup / Sheets sync warnings in the log**
These are account-level issues (Drive storage quota, Sheets OAuth scope/
permission), not pipeline bugs — both are non-fatal by design and never
block the actual video from being produced or uploaded.

**A video is stuck in the Review Queue**
It failed the Quality Gate — check `output/<slug>/held_for_review.json` for
the specific scores/reasons, or view it in the dashboard's Review Queue /
`/review` on Telegram. Approve to upload anyway, or reject to leave it
unpublished (assets stay on disk either way).

---

## Environment variable reference

| Variable | Required | Default | Notes |
|---|---|---|---|
| `ANTHROPIC_API_KEY` | Yes | — | Every generative engine |
| `PEXELS_API_KEY` | Yes | — | Stock footage |
| `YOUTUBE_API_KEY` | Recommended | — | Data API v3 — research/competition/competitor scoring |
| `YOUTUBE_CLIENT_SECRETS_FILE` | Yes | `client_secrets.json` | OAuth desktop-app credentials |
| `YOUTUBE_PRIVACY` | No | `scheduled` | `scheduled` \| `public` \| `private` \| `unlisted` |
| `TARGET_VIDEO_MINUTES` | No | `6` | Script length ceiling |
| `MAX_UPLOADS_PER_DAY` | No | `1` | Per-run upload cap |
| `TTS_VOICE` | No | `en-US-GuyNeural` | `edge-tts --list-voices` to browse |
| `TELEGRAM_BOT_TOKEN` / `TELEGRAM_CHAT_ID` | No | — | Notifications + remote-control commands |
| `GOOGLE_SHEET_ID` | No | auto-created | Tracking spreadsheet |

`channel_settings.json` (dashboard-editable) additionally controls:
`monthly_budget_usd`, `competitor_channel_ids`, `competitor_scan_interval_hours`,
`seed_topics`, `voice_style`, `auto_reply_*`, `auto_short_on_upload`.
