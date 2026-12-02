# Sharps

Turns a long video into vertical, captioned hype clips for TikTok / Reels / Shorts.

It scans the audio for the most intense moments (shouting, crowd pops, hits,
bass drops), cuts each one to 9:16, adds big pop-in captions and an optional
hook line, and levels the volume.

## One-time setup

1. Install [Python](https://www.python.org/downloads/) and [ffmpeg](https://ffmpeg.org/download.html)
   (Mac: `brew install ffmpeg`, Windows: `winget install ffmpeg`).
2. In this folder:

```bash
pip install -r requirements.txt
```

## Use it

```bash
python clipper.py "my_video.mp4"
```

Clips land in `out/<video name>/`, best one first (`clip_01.mp4`). A link works
in place of a file.

| Want | Add |
|------|-----|
| More or fewer clips | `--clips 8` |
| Longer or shorter clips | `--length 20` |
| Hook text on top | `--title "HE SAID THIS BEFORE THE FIGHT"` |
| Fill the screen (crop the middle) | `--layout fill` |
| No captions (music, crowd noise) | `--no-captions` |
| More accurate captions (slower) | `--model small.en` |

Example:

```bash
python clipper.py "interview.mp4" --clips 6 --length 25 --title "NOBODY IS COMING TO SAVE YOU"
```

`clips.json` in the output folder lists each clip's timestamps, hype score and
transcript, which is handy for writing the post caption.

## Before you post

Fight broadcasts and commercial songs are the most heavily enforced content on
TikTok: expect muted audio, takedowns or strikes on raw reposts. Safer sources
are interviews, podcasts, press conferences and speeches, creators who run
official clipping programs (many pay per view), and TikTok's own sound library
for music.
