"""loudness.py - find the hype moments by audio energy

The transcript brain (clip_selector) picks moments by what is SAID. This picks
them by how the video SOUNDS: shouting, crowd pops, hits, sudden spikes. It is
used when:

  - settings.processing.segment_strategy = "loudness", or
  - there is no usable transcript (instead of a blind even split).

Needs ffmpeg and numpy. Both are import/tool-guarded: when either is missing
the caller falls back to the next selection method.
"""
from __future__ import annotations

import shutil
import subprocess

try:
    import numpy as np
except ImportError:  # numpy ships with faster-whisper; stay usable without it
    np = None

SR = 16000   # analysis sample rate
HOP = 0.25   # seconds per loudness frame


def available() -> bool:
    return np is not None and shutil.which("ffmpeg") is not None


def measure(video_path: str):
    """Loudness in dB for every HOP seconds of the video's audio (None if no audio)."""
    raw = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(video_path), "-vn", "-ac", "1",
         "-ar", str(SR), "-f", "s16le", "-"],
        check=True, capture_output=True,
    ).stdout
    audio = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    n = int(SR * HOP)
    frames = audio[: len(audio) // n * n].reshape(-1, n)
    if len(frames) == 0:
        return None
    rms = np.sqrt((frames ** 2).mean(axis=1))
    return 20 * np.log10(rms + 1e-6)


def _snap_to_quiet(level, start: int, hop: float) -> int:
    """Nudge the start up to 1.5s earlier/later onto a quiet beat so the clip
    doesn't open mid-word."""
    reach = int(1.5 / hop)
    lo, hi = max(0, start - reach), min(len(level) - 1, start + reach)
    return lo + int(np.argmin(level[lo: hi + 1]))


def pick_moments(db, count: int, length: float, hop: float = HOP) -> list[dict]:
    """Choose the `count` most intense non-overlapping windows of `length` seconds.

    Intensity = how loud the window is compared with the rest of the video,
    plus a bonus for sudden spikes. Returns [{start, end, score}], best first.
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
    window_score = (cs[win:] - cs[:-win]) / win  # one value per start frame

    picked: list[dict] = []
    scores = window_score.copy()
    for _ in range(count):
        i = int(np.argmax(scores))
        if not np.isfinite(scores[i]):
            break
        if picked and scores[i] < 0.25 * picked[0]["score"]:
            break  # nothing hype left
        # Put the window's energy midpoint ~45% in, so the clip has a build-up
        # and doesn't cut off the payoff.
        seg = np.clip(frame_score[i: i + win], 0, None)
        centroid = i + float((seg * np.arange(win)).sum() / max(seg.sum(), 1e-6))
        start = int(np.clip(round(centroid - 0.45 * win), 0, len(db) - win))
        start = min(_snap_to_quiet(level, start, hop), len(db) - win)
        picked.append({"start": round(start * hop, 2),
                       "end": round((start + win) * hop, 2),
                       "score": round(float(scores[i]), 3)})
        scores[max(0, start - win): start + win] = -np.inf  # no overlaps
    return picked


def select(video_path: str, settings: dict) -> list[dict]:
    """Loudest moments of a video as [{start, end, length, score}], in time order.

    Returns [] when loudness picking isn't possible (no numpy/ffmpeg/audio), so
    the caller can fall back.
    """
    if not available():
        return []
    try:
        db = measure(video_path)
    except (subprocess.CalledProcessError, OSError):
        return []
    if db is None:
        return []
    p = settings["processing"]
    moments = pick_moments(db, p["clips_per_video_max"], p["clip_length_seconds"]["target"])
    for m in moments:
        m["length"] = round(m["end"] - m["start"], 2)
    return sorted(moments, key=lambda m: m["start"])
