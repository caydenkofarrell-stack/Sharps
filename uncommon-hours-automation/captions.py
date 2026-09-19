"""captions.py - the transformation layer

Turns a transcript window into a styled .ass subtitle file that FFmpeg burns
into the clip. Burned captions are the Uncommon Hours "edit" that makes a clip
transformative (and therefore monetizable) - so when captions are burned the
clip is marked transformed=1 and becomes eligible to post.

Style: bold, centered lower-third, big outline, short punchy lines (karaoke-ish
by chunking into a few words at a time).
"""
from __future__ import annotations

import re
from pathlib import Path


def _fmt_ts(seconds: float) -> str:
    """ASS timestamp: H:MM:SS.cs (centiseconds)."""
    seconds = max(0.0, seconds)
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = int(seconds % 60)
    cs = int(round((seconds - int(seconds)) * 100))
    if cs == 100:
        cs = 0
        s += 1
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def _chunk_segment(seg: dict, max_words: int = 5) -> list[dict]:
    """Split one transcript segment into short caption lines, timed evenly."""
    words = seg["text"].split()
    if not words:
        return []
    span = max(0.4, seg["end"] - seg["start"])
    per_word = span / len(words)
    lines: list[dict] = []
    for i in range(0, len(words), max_words):
        group = words[i:i + max_words]
        start = seg["start"] + i * per_word
        end = seg["start"] + min(len(words), i + max_words) * per_word
        lines.append({"start": start, "end": end, "text": " ".join(group)})
    return lines


def _ass_color(hex_color: str) -> str:
    """#RRGGBB -> ASS &HBBGGRR& (ASS is BGR)."""
    h = hex_color.lstrip("#")
    if len(h) != 6:
        return "&H00FFFFFF"
    r, g, b = h[0:2], h[2:4], h[4:6]
    return f"&H00{b}{g}{r}".upper()


def build_ass(transcript_window: list[dict], clip_start: float, clip_end: float,
              settings: dict, out_path: Path) -> Path | None:
    """Write an .ass file with captions for [clip_start, clip_end], timed
    RELATIVE to the clip start. Returns the path, or None if no captions.
    """
    brand = settings["brand"]
    p = settings["processing"]
    res_w = p["output_resolution"]["width"]
    res_h = p["output_resolution"]["height"]
    primary = _ass_color(brand.get("text_color", "#FFFFFF"))
    fontsize = p.get("captions", {}).get("font_size", 84)
    fontname = p.get("captions", {}).get("font_name", "Arial")

    # Collect segments overlapping the clip, re-based to clip start.
    lines: list[dict] = []
    for seg in transcript_window:
        if seg["end"] <= clip_start or seg["start"] >= clip_end:
            continue
        for ln in _chunk_segment(seg):
            s = max(ln["start"], clip_start) - clip_start
            e = min(ln["end"], clip_end) - clip_start
            if e - s < 0.1:
                continue
            text = re.sub(r"\s+", " ", ln["text"]).strip().upper()
            text = text.replace("\n", " ")
            lines.append({"start": s, "end": e, "text": text})

    if not lines:
        return None

    # MarginV positions captions in the lower third.
    margin_v = int(res_h * 0.22)
    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {res_w}
PlayResY: {res_h}
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, OutlineColour, BackColour, Bold, Outline, Shadow, Alignment, MarginL, MarginR, MarginV
Style: UH,{fontname},{fontsize},{primary},&H00000000,&H80000000,1,5,2,2,80,80,{margin_v}

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    events = []
    for ln in lines:
        events.append(
            f"Dialogue: 0,{_fmt_ts(ln['start'])},{_fmt_ts(ln['end'])},UH,,0,0,0,,{ln['text']}"
        )

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(header + "\n".join(events) + "\n", encoding="utf-8")
    return out_path


def ass_filter_path(path: Path) -> str:
    """Escape a path for use inside FFmpeg's subtitles=... filter."""
    s = str(path)
    # On Windows the drive-letter colon and backslashes must be escaped.
    s = s.replace("\\", "/").replace(":", "\\:")
    return s
