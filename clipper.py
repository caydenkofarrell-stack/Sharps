#!/usr/bin/env python3
"""Sharps clipper: turn a long video into vertical, captioned hype clips.

    python clipper.py VIDEO_OR_URL [--clips 5] [--length 30] [--title "HOOK TEXT"]

Finds the loudest, most intense moments by audio energy, cuts them to 9:16,
burns in big word-by-word captions, and writes them to out/<video name>/.
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import numpy as np

SR = 16000          # analysis sample rate
HOP = 0.25          # seconds per loudness frame
W, H = 1080, 1920   # output size
FONT = "Inter Black"


def run(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, check=True, capture_output=True, **kw)


def need(tool: str) -> None:
    if not shutil.which(tool):
        sys.exit(f"Missing '{tool}'. Install ffmpeg first: https://ffmpeg.org/download.html")


# ---------------------------------------------------------------- source

def fetch(source: str, work: Path) -> Path:
    """Return a local video path; download with yt-dlp if given a link."""
    if not re.match(r"https?://", source):
        p = Path(source).expanduser()
        if not p.exists():
            sys.exit(f"File not found: {p}")
        return p
    try:
        import yt_dlp
    except ImportError:
        sys.exit("Links need yt-dlp:  pip install yt-dlp")
    work.mkdir(parents=True, exist_ok=True)
    opts = {
        "outtmpl": str(work / "%(title).60s-%(id)s.%(ext)s"),
        "format": "bv*[height<=1080]+ba/b[height<=1080]/b",
        "merge_output_format": "mp4",
        "noplaylist": True,
        "quiet": True,
    }
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(source, download=True)
        path = Path(ydl.prepare_filename(info)).with_suffix(".mp4")
    if not path.exists():
        sys.exit("Download finished but the file is missing.")
    return path


def duration(video: Path) -> float:
    out = run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
               "-of", "csv=p=0", str(video)]).stdout
    return float(out.decode().strip())


# ---------------------------------------------------------------- finding moments

def loudness(video: Path) -> np.ndarray:
    """Loudness in dB for every HOP seconds of the video's audio."""
    raw = run(["ffmpeg", "-v", "error", "-i", str(video), "-vn", "-ac", "1",
               "-ar", str(SR), "-f", "s16le", "-"]).stdout
    audio = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    n = int(SR * HOP)
    frames = audio[: len(audio) // n * n].reshape(-1, n)
    if len(frames) == 0:
        sys.exit("No audio found in this video, so there is nothing to score.")
    rms = np.sqrt((frames ** 2).mean(axis=1))
    return 20 * np.log10(rms + 1e-6)


def pick_moments(db: np.ndarray, count: int, length: float,
                 hop: float = HOP) -> list[dict]:
    """Choose the `count` most intense non-overlapping windows of `length` seconds.

    Intensity = how loud the window is compared with the rest of the video,
    plus a bonus for sudden spikes (crowd pops, punches, bass drops, shouting).
    """
    win = max(1, int(round(length / hop)))
    if len(db) <= win:
        return [{"start": 0.0, "end": round(len(db) * hop, 2), "score": 1.0}]

    floor, ceil = np.percentile(db, [10, 99])
    level = np.clip((db - floor) / max(ceil - floor, 1e-6), 0, 1)

    # spike = jump above the average of the previous 3 seconds
    back = max(1, int(3 / hop))
    csum = np.concatenate([[0.0], np.cumsum(level)])
    idx = np.arange(len(level))
    lo = np.maximum(idx - back, 0)
    prev = (csum[idx] - csum[lo]) / np.maximum(idx - lo, 1)
    spike = np.clip(level - prev, 0, None)

    frame_score = level + 1.5 * spike
    cs = np.concatenate([[0.0], np.cumsum(frame_score)])
    window_score = (cs[win:] - cs[:-win]) / win          # one value per start frame

    picked: list[dict] = []
    scores = window_score.copy()
    for _ in range(count):
        i = int(np.argmax(scores))
        if not np.isfinite(scores[i]):
            break
        if picked and scores[i] < 0.25 * picked[0]["score"]:
            break                                        # nothing hype left
        # centre the action: put the window's energy midpoint ~45% in, so the
        # clip has a build-up and doesn't cut off the payoff
        seg = np.clip(frame_score[i: i + win], 0, None)
        centroid = i + float((seg * np.arange(win)).sum() / max(seg.sum(), 1e-6))
        start = int(np.clip(round(centroid - 0.45 * win), 0, len(db) - win))
        start = min(_snap_to_quiet(level, start, hop), len(db) - win)
        picked.append({"start": round(start * hop, 2),
                       "end": round((start + win) * hop, 2),
                       "score": round(float(scores[i]), 3)})
        scores[max(0, start - win): start + win] = -np.inf   # no overlaps
    return picked


def _snap_to_quiet(level: np.ndarray, start: int, hop: float) -> int:
    """Nudge the start up to 1.5s earlier/later onto a quiet beat so the clip
    doesn't open mid-word."""
    reach = int(1.5 / hop)
    lo, hi = max(0, start - reach), min(len(level) - 1, start + reach)
    return lo + int(np.argmin(level[lo: hi + 1]))


# ---------------------------------------------------------------- captions

def transcribe(video: Path, start: float, end: float, model_name: str) -> list[dict]:
    """Word timings (relative to clip start) via faster-whisper. [] if unavailable."""
    try:
        from faster_whisper import WhisperModel
    except ImportError:
        print("  (captions skipped: pip install faster-whisper to enable them)")
        return []
    global _MODEL
    try:
        if _MODEL is None:
            _MODEL = WhisperModel(model_name, device="cpu", compute_type="int8")
        raw = run(["ffmpeg", "-v", "error", "-ss", str(start), "-t", str(end - start),
                   "-i", str(video), "-vn", "-ac", "1", "-ar", str(SR),
                   "-f", "s16le", "-"]).stdout
        audio = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
        segments, _ = _MODEL.transcribe(audio, word_timestamps=True, vad_filter=True)
        return [{"word": w.word.strip(), "start": w.start, "end": w.end}
                for s in segments for w in (s.words or []) if w.word.strip()]
    except Exception as e:  # model download blocked, etc. Clips still render.
        print(f"  (captions skipped: {str(e).splitlines()[0][:90]})")
        return []


_MODEL = None


def _ts(t: float) -> str:
    t = max(t, 0)
    return f"{int(t // 3600)}:{int(t % 3600 // 60):02d}:{t % 60:05.2f}"


def _esc(text: str) -> str:
    return text.replace("\\", "").replace("{", "(").replace("}", ")")


def build_ass(words: list[dict], title: str | None, clip_len: float) -> str:
    """ASS subtitle file: 1-3 word caption pops, plus an optional hook title."""
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 0

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Cap,{FONT},104,&H00FFFFFF,&H00FFFFFF,&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,9,3,2,70,70,520,1
Style: Hook,{FONT},74,&H00FFFFFF,&H00FFFFFF,&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,7,3,8,80,80,210,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    lines = []
    if title:
        lines.append(f"Dialogue: 1,{_ts(0)},{_ts(clip_len)},Hook,,0,0,0,,{_esc(title.upper())}")

    group: list[dict] = []
    groups: list[list[dict]] = []
    for w in words:
        too_long = sum(len(g["word"]) for g in group) + len(w["word"]) > 14
        gap = group and w["start"] - group[-1]["end"] > 0.6
        if group and (len(group) >= 3 or too_long or gap):
            groups.append(group)
            group = []
        group.append(w)
    if group:
        groups.append(group)

    for i, g in enumerate(groups):
        start = g[0]["start"]
        end = min(g[-1]["end"] + 0.15, clip_len)
        if i + 1 < len(groups):
            end = min(end, groups[i + 1][0]["start"])
        if end - start < 0.05:
            continue
        text = _esc(" ".join(x["word"] for x in g).upper())
        # quick scale-in pop, yellow on the first frame fading to white
        pop = r"{\fscx80\fscy80\t(0,90,\fscx100\fscy100)\c&H00F2FF&\t(90,260,\c&HFFFFFF&)}"
        lines.append(f"Dialogue: 0,{_ts(start)},{_ts(end)},Cap,,0,0,0,,{pop}{text}")
    return head + "\n".join(lines) + "\n"


# ---------------------------------------------------------------- rendering

def render(video: Path, start: float, end: float, out: Path,
           ass: Path | None, layout: str) -> None:
    length = end - start
    if layout == "fill":      # crop the middle to fill the whole screen
        vf = f"[0:v]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H}[v0]"
    else:                     # "fit": whole frame visible over a blurred copy
        vf = (f"[0:v]split[a][b];"
              f"[a]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},"
              f"boxblur=24:2,eq=brightness=-0.12[bg];"
              f"[b]scale={W}:-2[fg];[bg][fg]overlay=(W-w)/2:(H-h)/2[v0]")
    if ass:
        escaped = str(ass).replace("\\", "/").replace(":", "\\:").replace("'", "\\'")
        vf += f";[v0]ass='{escaped}'[v1]"
        last = "v1"
    else:
        last = "v0"
    fade = min(0.25, length / 4)
    vf += (f";[{last}]fade=t=in:st=0:d={fade},fade=t=out:st={length - fade}:d={fade},"
           f"fps=30,format=yuv420p[v]")
    af = (f"[0:a]loudnorm=I=-14:TP=-1.5:LRA=11,"
          f"afade=t=in:st=0:d={fade},afade=t=out:st={length - fade}:d={fade}[a]")
    try:
        run(["ffmpeg", "-y", "-v", "error", "-ss", str(start), "-t", str(length),
             "-i", str(video), "-filter_complex", f"{vf};{af}",
             "-map", "[v]", "-map", "[a]",
             "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
             "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(out)])
    except subprocess.CalledProcessError as e:
        sys.exit("ffmpeg failed:\n" + e.stderr.decode()[-800:])


# ---------------------------------------------------------------- main

def main() -> None:
    ap = argparse.ArgumentParser(description="Cut vertical hype clips from a long video.")
    ap.add_argument("source", help="video file or link")
    ap.add_argument("--clips", type=int, default=5, help="how many clips (default 5)")
    ap.add_argument("--length", type=float, default=30, help="seconds per clip (default 30)")
    ap.add_argument("--title", help="hook text shown at the top of every clip")
    ap.add_argument("--layout", choices=["fit", "fill"], default="fit",
                    help="fit = whole frame on blurred background (default); "
                         "fill = crop the centre to fill the screen")
    ap.add_argument("--no-captions", action="store_true",
                    help="skip speech captions (use for music or crowd-noise clips)")
    ap.add_argument("--model", default="base.en",
                    help="caption model: tiny.en, base.en (default), small.en, medium")
    ap.add_argument("--out", default="out", help="output folder (default out/)")
    args = ap.parse_args()

    need("ffmpeg"); need("ffprobe")
    out_root = Path(args.out)
    video = fetch(args.source, out_root / "_downloads")
    total = duration(video)
    name = re.sub(r"[^\w\-]+", "_", video.stem).strip("_")[:50] or "video"
    out_dir = out_root / name
    out_dir.mkdir(parents=True, exist_ok=True)

    print(f"Scanning {video.name} ({total / 60:.1f} min) for the loudest moments...")
    moments = pick_moments(loudness(video), args.clips, min(args.length, total))
    moments.sort(key=lambda m: m["score"], reverse=True)

    manifest = []
    for n, m in enumerate(moments, 1):
        start, end = m["start"], min(m["end"], total)
        clip = out_dir / f"clip_{n:02d}.mp4"
        print(f"[{n}/{len(moments)}] {_ts(start)} -> {_ts(end)}  (hype score {m['score']})")
        words = [] if args.no_captions else transcribe(video, start, end, args.model)
        ass = None
        if words or args.title:
            ass = out_dir / f"clip_{n:02d}.ass"
            ass.write_text(build_ass(words, args.title, end - start), encoding="utf-8")
        render(video, start, end, clip, ass, args.layout)
        if ass:
            ass.unlink()
        manifest.append({"file": clip.name, "start": start, "end": end,
                         "score": m["score"],
                         "transcript": " ".join(w["word"] for w in words)})

    (out_dir / "clips.json").write_text(json.dumps(manifest, indent=2))
    print(f"\nDone. {len(manifest)} clips in {out_dir}/  (best first)")


if __name__ == "__main__":
    main()
