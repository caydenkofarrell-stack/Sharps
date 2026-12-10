# CLAUDE.md - Uncommon Hours Clip Engine

Guidance for AI assistants working in this project.

## What this is
A local-first, automated short-form clip pipeline for the Uncommon Hours brand.
It sources long-form video (YouTube channels via yt-dlp, or dragged-in local
files), cuts the best moments into vertical 9:16 clips with burned-in captions,
lets the owner review them, learns their taste, and posts to TikTok + YouTube
Shorts. Owner: Cayden O'Farrell (CO). Runs on Windows or Mac
(`setup.ps1` / `.bat` on Windows, `setup.command` / `.command` on Mac).

The project lives entirely under `uncommon-hours-automation/`.

## Core principle
**Clip on the transcript, not the clock.** `clip_selector.py` scores transcript
windows and picks the best moments; `processor.py` snaps cuts to silence and
burns captions. Burned captions are the "transformation layer" that makes clips
monetizable — so posting is hard-gated on `status='approved' AND transformed=1`.
Never weaken that gate: it's what keeps raw re-uploads from posting.

## Module map
- `config_loader.py` / `db.py` — config, logging, paths; SQLite + auto-migration
- `transcript.py` — yt-dlp auto-captions; optional faster-whisper for uploads
- `clip_selector.py` — best-moment scoring + `suggest_title()` hook headlines
- `loudness.py` — audio-energy moment picking (numpy + ffmpeg, guarded); used when
  `segment_strategy` is `loudness` or there is no transcript
- `captions.py` — styled `.ass` captions burned by ffmpeg
- `downloader.py` — source-channel pulls
- `processor.py` — the render pipeline; `process_video()` and `recut_clip()`
- `ingest.py` — drag-a-file-in → clips (→ optional post)
- `dashboard.py` — Flask review UI (upload, confidence badges, edit/recut)
- `learning_agent.py` — approval + performance analysis, pre-scoring
- `analytics.py` — pull platform stats into the performance table
- `poster.py` — TikTok + YouTube Shorts (guarded, off by default)
- `post_schedule.py` — posting calendar: plans `posts.scheduled_for`, manual
  `today` / `done` routine; `poster.run_posting()` only posts due slots
- `orchestrator.py` — runner, scheduler, `--check` doctor

## Conventions
- All paths resolve from the project root via `config_loader` — don't hardcode.
- Config is `config/settings.json` + `config/sources.json`. Secrets go in
  `config/secrets.json` (gitignored) — never commit keys.
- Optional deps (faster-whisper, numpy, google-api, playwright) are import-guarded;
  code must degrade gracefully when they're missing.
- `downloads/`, `processed/`, `*.db`, `*.log` are gitignored artifacts.

## Testing
`python -m unittest discover -s tests -v` — pure-Python, no ffmpeg/network,
no extra deps. Add tests for new logic here. ffmpeg render + API upload paths
can only be verified on the owner's Windows machine.

## Safety / sourcing
Motivational/self-improvement sources only. GaryVee is enabled (explicit
clipping permission); other sources stay `enabled:false` until permission is
confirmed. UFC/sports, TED (CC BY-NC-ND), and compilation/aggregator channels
are excluded — don't add them.
