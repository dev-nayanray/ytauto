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
19. 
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

A second, separate pipeline makes long faceless meditation videos (30–60 min by default, music only, no voice) for its own YouTube channel. The AI-tools channel keeps running untouched.

**How a video is made**
1. **Theme** — rotates through deep sleep, rain sleep, anxiety relief, Tibetan bowls, ocean waves, forest focus and chakra healing (or pick one).
2. **Images** — AI-generated (OpenAI `gpt-image-1` or Stability, when a key is set) → Pexels photos → locally generated abstract art as the gap filler. Pexels credits go into the description automatically.
3. **Music** — your own tracks from `music/` (mp3/wav/m4a/flac/ogg, crossfaded) layered over a generated seamless ambient bed: drone chord, optional binaural beat, rain/ocean/wind/stream texture, singing bowls. With an empty `music/` folder it is generated ambient only.
4. **Render** — slow zoom/drift per image with crossfades, 1080p, loudness-normalised to −20 LUFS. Rendering is resumable segment by segment.
5. **Checks** — length within min/max, resolution, audio present and not silent, no black frames, title/description content policy (no medical claims). Anything that fails is held for review instead of uploaded.
6. **Upload** — scheduled on the meditation channel's own slots (default 1/day), with its own token file `token_meditation.json`.

**Setup**
1. Connect the channel: dashboard → 🧘 Meditation → *Connect meditation channel* (or `python -m meditation auth`). Pick the meditation channel's Google account / brand account in the login.
2. Optional: drop royalty-free tracks you own the rights to into `music/`, and set `OPENAI_API_KEY` or `STABILITY_API_KEY` in `.env`.
3. Make one: dashboard → *Start*, or `python -m meditation run --minutes 60 --theme rain_sleep` (add `--dry-run` to render and check without uploading).
4. Optional: tick *Run every day at…* in the dashboard, or send `/meditate 60 rain_sleep` to the Telegram bot.

Settings live in `meditation_settings.json` (editable from the dashboard); output goes to `output_meditation/<slug>/`. Stop a run with the Stop button (or create a file named `STOP_MEDITATION`) — running again resumes from the finished segments.

A 60-minute 1080p video with slow zoom takes roughly 20–40 minutes to render on a typical desktop CPU; `motion: static` is several times faster.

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
