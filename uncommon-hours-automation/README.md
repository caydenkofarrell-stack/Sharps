# Uncommon Hours Clip Engine

Automated short-form clip pipeline. Two ways in:

1. **Drag a long-form video into the dashboard** → it's transcribed, the best
   moments are found, cut to vertical 9:16, branded with burned-in UH captions,
   and (optionally) auto-posted to TikTok + YouTube Shorts. *Your own video is
   the ideal, zero-copyright-risk input.*
2. **Source channels** → yt-dlp pulls new uploads from approved channels on a
   schedule and runs the same pipeline into a review queue.

It clips on the **transcript, not the clock** — the difference between a good
clipper and a dumb one — and logs every review decision so the learning layer
can take over your taste.

Built by CO / Uncommon Hours. Runs locally on Windows or Mac.

---

## What makes the clips good (and monetizable)

- **Transcript-driven selection** (`clip_selector.py`): scores windows for hook
  strength, payoff density, and self-containment; picks the top non-overlapping
  moments. Free transcripts via YouTube auto-captions (yt-dlp) or Whisper for
  your own uploads.
- **Loudness picking** (`loudness.py`): finds the most intense moments by audio
  energy (shouting, crowd pops, sudden spikes). Used automatically when a video
  has no transcript, or first when you set `"segment_strategy": "loudness"` in
  `config/settings.json`.
- **Natural cut points** (`processor.py`): snaps clip start/end to silence so
  clips don't begin or end mid-word.
- **Burned-in UH captions** (`captions.py`): styled, punchy, lower-third. This
  is the **transformation layer** — it's what makes a clip transformative and
  therefore monetizable, and it sets `transformed = 1`.
- **Posting guard rail**: only clips that are `approved` **AND** `transformed=1`
  can post. A raw re-upload can never post by accident.

---

## Install (one time)

**Easiest:** right-click `setup.ps1` → *Run with PowerShell*. It checks Python,
installs FFmpeg via winget, creates a `.venv`, installs packages, initializes
the database, and runs the health check. Then double-click `run_dashboard.bat`.

**On a Mac:** double-click `setup.command` (first time: right-click → *Open*).
It finds or installs Python 3.11+ and FFmpeg with [Homebrew](https://brew.sh),
creates a `.venv`, installs packages, initializes the database, and runs the
health check. Then double-click `run_dashboard.command`; it opens
http://localhost:5050 (port 5000 is used by AirPlay on a Mac). Wherever this
README says `python`, use `.venv/bin/python` on a Mac.

**Manual:**
1. **Python 3.11+** — https://python.org → check **"Add Python to PATH"**.
2. **FFmpeg** — PowerShell: `winget install ffmpeg`
3. **Packages** — from this folder: `pip install -r requirements.txt`
   - `faster-whisper` (transcribes your uploads) and the Google API libs are in
     there. They're a bit heavier — if you only want YouTube sourcing at first,
     you can skip `faster-whisper`.
4. **Verify**: `python orchestrator.py --check`

---

## Everyday use

### Drag a video in (autopilot-capable)
```powershell
python dashboard.py          # open http://localhost:5000
```
Drag any video onto the drop zone. Tick **"Auto-post after cutting"** to send the
clips straight to the posting queue. Or from the command line:
```powershell
python ingest.py "C:\path\to\video.mp4"                 # cut clips into the review queue
python ingest.py "C:\path\to\video.mp4" --auto-post     # cut + queue for posting
```

### Source channels
```powershell
python downloader.py --list      # see enabled sources
python orchestrator.py --once    # pull new uploads -> cut clips
python orchestrator.py --status  # where everything stands
```

### Review + learning
```powershell
python dashboard.py                       # approve / reject / tag
python learning_agent.py --profile        # your learned preferences + performance
python learning_agent.py --score          # pre-score the pending queue
```
The dashboard sorts the queue by the agent's confidence and badges each clip
**ready / needs your eyes / likely reject**, so you review the strong ones first.
Each clip has an **Edit** button — adjust the trim (start/end) and hook headline
and it re-renders that clip in place (logged as an edit for the learning layer).

### Posting calendar
```powershell
python post_schedule.py plan     # give every approved clip a time slot
python post_schedule.py today    # what to post today
python post_schedule.py done 12  # mark post #12 as posted by hand
python post_schedule.py calendar -o calendar.md
```
Slots come from `posting.post_times` and `posts_per_day` in settings. With
auto-posting on, a planned clip only posts once its time arrives. With it off,
`today` + `done` is a one-minute daily routine.

### Performance feedback loop
```powershell
python analytics.py --pull       # pull view/like stats for posted clips
python analytics.py --report     # top performers, by source + selection method
```
Stats flow into the learning profile so the system learns what actually gets
views, not just what you approve.

### Health check
```powershell
python orchestrator.py --check   # verifies ffmpeg, packages, sources, creds
```

### Tests
```powershell
python -m unittest discover -s tests -v
```

---

## Posting setup (Phase 4)

Posting is **off by default**. To turn it on, edit `config/settings.json` →
`"posting"`: set `"enabled": true` and `"dry_run": false`. Set
`"autopilot": true` to let dropped videos post automatically.

Credentials go in **`config/secrets.json`** (gitignored). See the template in
`poster.py`'s docstring.

- **YouTube Shorts** — YouTube Data API v3. In Google Cloud Console: enable the
  API, create an OAuth **Desktop** client, download the secret to
  `config/yt_client_secret.json`, then run once:
  ```powershell
  python poster.py --auth-youtube
  ```
- **TikTok** — Content Posting API needs an **approved TikTok developer app**
  (approval can take days; posts start private until your app is verified). Put
  the access token in `config/secrets.json`. Until you're approved, set
  `"tiktok_method": "browser"` to stage uploads via Playwright
  (`playwright install chromium`, then a one-time login capture).

---

## Project layout

```
uncommon-hours-automation/
├── config/
│   ├── sources.json        verified channels + permission status
│   ├── settings.json       clip lengths, captions, branding, schedule, posting
│   └── secrets.json        API keys (gitignored, you create this)
├── downloads/              raw + uploaded video, transcripts (gitignored)
├── processed/              finished clips by date/source (gitignored)
├── database/{schema.sql, clips.db}
├── config_loader.py        config + logging + paths
├── db.py                   SQLite helpers + auto-migration
├── transcript.py           auto-captions (yt-dlp) / Whisper (uploads)
├── clip_selector.py        best-moment selection + hook titles (the brain)
├── loudness.py             loudest-moment selection (no-transcript fallback)
├── captions.py             styled burned-in captions (transformation layer)
├── downloader.py           source-channel pulls
├── processor.py            transcript-driven cut + 9:16 + captions + variants
├── ingest.py               drag-a-video-in -> clips (-> optional post)
├── dashboard.py            Flask review UI + drag-and-drop + confidence badges
├── learning_agent.py       approval + performance analysis, pre-scoring
├── analytics.py            pull platform stats -> performance table
├── poster.py               TikTok + YouTube Shorts posting
├── post_schedule.py        posting calendar (plan / today / done)
├── orchestrator.py         runner + scheduler + doctor (--check)
└── tests/                  unittest suite (no extra deps)
```

---

## ⚠️ The money rule (unchanged, now enforced in code)

Straight re-uploads don't monetize and get struck. So: burned captions =
transformation, and posting is gated on `approved AND transformed=1`. Sources
are motivational-first with permission status tracked; **GaryVee is enabled by
default** (Team GaryVee explicitly encourages clipping). UFC/sports, TED
(CC BY-NC-ND), and compilation channels are excluded. Confirm clipping
permission in writing before enabling any `"likely"`/`"unknown"` source.

---

## What we need to do (your side)

1. **Install** Python + FFmpeg + `pip install -r requirements.txt`.
2. **Test the fun path first**: `python dashboard.py`, drag in one of your own
   long-form videos, watch it cut into captioned clips. No accounts needed.
3. **Confirm sources**: GaryVee is on; for the others, get written clipping
   permission, then flip `"enabled": true` in `config/sources.json`.
4. **For auto-posting**: create the Google Cloud OAuth client (YouTube — fast),
   apply for the TikTok Content Posting API (slower — days), drop creds into
   `config/secrets.json`, then flip `posting.enabled`/`dry_run`/`autopilot`.
5. **Come back and we tune**: caption style, clip length, and the selector's
   hook/payoff word lists to match what actually pops for UH.
