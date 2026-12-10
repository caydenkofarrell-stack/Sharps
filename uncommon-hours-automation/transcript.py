"""transcript.py - the brain's input

Pulls a timestamped transcript for a video WITHOUT needing Whisper: yt-dlp can
download YouTube's auto-generated captions for free. We parse the VTT into clean,
timestamped segments that clip_selector.py scores and processor.py burns as
captions (the UH transformation layer).

If a video has no captions, callers fall back to time-based selection and skip
burned captions for that video.

Usage:
    python transcript.py <youtube_url_or_id>     # fetch + print segment count
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

from config_loader import get_logger, resolve

log = get_logger("transcript")

try:
    import yt_dlp  # type: ignore
except ImportError:
    yt_dlp = None

_TS = re.compile(r"(\d{2}):(\d{2}):(\d{2})[.,](\d{3})")
# Inline VTT tags like <00:00:01.000><c> ... </c> used by auto-captions.
_INLINE_TAG = re.compile(r"<[^>]+>")


def _ts_to_seconds(h: str, m: str, s: str, ms: str) -> float:
    return int(h) * 3600 + int(m) * 60 + int(s) + int(ms) / 1000.0


def parse_vtt(text: str) -> list[dict]:
    """Parse a WebVTT string into [{start, end, text}] with de-duplication.

    YouTube auto-captions repeat lines across cues (a rolling window). We keep a
    cue's text only when it adds words the previous kept cue didn't already end
    with, which collapses the rolling duplication into clean sentences.
    """
    segments: list[dict] = []
    blocks = re.split(r"\n\n+", text)
    last_text = ""
    for block in blocks:
        lines = [ln for ln in block.splitlines() if ln.strip()]
        if not lines:
            continue
        # Find the timing line.
        timing_idx = next((i for i, ln in enumerate(lines) if "-->" in ln), None)
        if timing_idx is None:
            continue
        m = list(_TS.finditer(lines[timing_idx]))
        if len(m) < 2:
            continue
        start = _ts_to_seconds(*m[0].groups())
        end = _ts_to_seconds(*m[1].groups())

        content = " ".join(lines[timing_idx + 1:])
        content = _INLINE_TAG.sub("", content)
        content = re.sub(r"\s+", " ", content).strip()
        if not content:
            continue

        # Skip cues that are just the tail of the previous line (rolling dupes).
        if content == last_text:
            continue
        if last_text and content.startswith(last_text):
            content = content[len(last_text):].strip()
            if not content:
                continue

        segments.append({"start": round(start, 2), "end": round(end, 2), "text": content})
        last_text = " ".join(lines[timing_idx + 1:])
        last_text = _INLINE_TAG.sub("", last_text)
        last_text = re.sub(r"\s+", " ", last_text).strip()
    return segments


def fetch_transcript(url_or_id: str, out_dir: Path | None = None, lang: str = "en") -> list[dict]:
    """Download auto/manual captions via yt-dlp and return parsed segments.

    Returns [] if yt-dlp is missing or the video has no usable captions.
    """
    if yt_dlp is None:
        log.warning("yt-dlp not installed; cannot fetch transcript.")
        return []

    out_dir = out_dir or (resolve("downloads") / "_transcripts")
    out_dir.mkdir(parents=True, exist_ok=True)
    url = url_or_id if url_or_id.startswith("http") else f"https://www.youtube.com/watch?v={url_or_id}"

    opts = {
        "quiet": True,
        "skip_download": True,
        "writesubtitles": True,
        "writeautomaticsub": True,
        "subtitleslangs": [lang, f"{lang}.*"],
        "subtitlesformat": "vtt",
        "outtmpl": str(out_dir / "%(id)s.%(ext)s"),
        "ignoreerrors": True,
    }
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=True)
    if not info:
        return []

    vid = info.get("id")
    # yt-dlp names files like <id>.<lang>.vtt
    candidates = sorted(out_dir.glob(f"{vid}*.vtt"))
    if not candidates:
        log.info("No captions available for %s", vid)
        return []

    text = candidates[0].read_text(encoding="utf-8", errors="ignore")
    segments = parse_vtt(text)
    log.info("Transcript for %s: %d segment(s)", vid, len(segments))
    return segments


def transcript_path_for(video_id: str) -> Path:
    return resolve("downloads") / "_transcripts" / f"{video_id}.json"


def transcribe_local(video_path: str, model_size: str = "base") -> list[dict]:
    """Transcribe a LOCAL video/audio file with faster-whisper (optional dep).

    Used for dragged-in uploads, which have no YouTube captions. Returns [] if
    faster-whisper isn't installed so callers fall back to time-based clips.
    Install with: pip install faster-whisper
    """
    try:
        from faster_whisper import WhisperModel  # type: ignore
    except ImportError:
        log.warning(
            "faster-whisper not installed; uploaded files will use time-based "
            "clips with no captions. Install: pip install faster-whisper"
        )
        return []

    log.info("Transcribing %s with Whisper (%s)...", Path(video_path).name, model_size)
    try:
        model = WhisperModel(model_size, device="auto", compute_type="int8")
        segments, _info = model.transcribe(video_path, vad_filter=True)
        result = [
            {"start": round(s.start, 2), "end": round(s.end, 2), "text": s.text.strip()}
            for s in segments if s.text.strip()
        ]
    except Exception as exc:  # model download blocked/offline, bad audio, etc.
        log.warning("Whisper transcription failed (%s); continuing without a "
                    "transcript (loudness/time-based clips, no captions).", exc)
        return []
    log.info("Whisper produced %d segment(s)", len(result))
    return result


def main() -> None:
    if len(sys.argv) < 2:
        print("usage: python transcript.py <youtube_url_or_id>")
        return
    segs = fetch_transcript(sys.argv[1])
    print(f"{len(segs)} segment(s)")
    for s in segs[:5]:
        print(f"  {s['start']:.1f}-{s['end']:.1f}  {s['text'][:70]}")


if __name__ == "__main__":
    main()
