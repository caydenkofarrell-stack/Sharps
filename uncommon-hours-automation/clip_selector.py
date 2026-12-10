"""clip_selector.py - the brain

Picks the BEST moments to clip from a transcript, instead of cutting on the
clock. This is what separates a good clipper from a dumb one.

How it scores a candidate window:
  - hook strength   : does it OPEN with a pattern that stops the scroll?
                      (questions, "most people", "the truth is", "stop doing")
  - payoff density  : keywords that signal a quotable / high-retention moment
                      (secret, mistake, discipline, success, never, always...)
  - self-contained  : starts at a sentence start, ends at a sentence end
  - length fit      : close to the target clip length
  - not too sparse  : enough words to carry a clip (skips dead air / music)

Windows are built from sentence boundaries in the transcript, kept
non-overlapping, and the top N by score are returned. With no transcript it
falls back to the loudest moments (loudness.py), then to the time-based planner.
"""
from __future__ import annotations

import re

# Openers that tend to stop the scroll - a clip that STARTS on one hooks better.
HOOK_OPENERS = [
    "the truth is", "most people", "here's the thing", "nobody tells you",
    "stop", "never", "the secret", "let me tell you", "the biggest mistake",
    "if you want", "the reason", "what if", "why", "how", "the problem is",
    "listen", "look", "i'm going to tell you", "the one thing", "you need to",
]

# Words that signal a quotable / high-retention payoff.
PAYOFF_WORDS = [
    "secret", "mistake", "truth", "discipline", "success", "fail", "failure",
    "never", "always", "everything", "nothing", "power", "mindset", "habit",
    "rich", "poor", "money", "fear", "regret", "hard", "sacrifice", "focus",
    "win", "lose", "greatness", "average", "choice", "decision", "consistent",
]

_SENT_END = re.compile(r"[.!?]")
_NUMBER = re.compile(r"\b\d+\b")
# Contrast/turn words that mark a payoff or reveal.
CONTRAST_WORDS = ["but", "because", "so that", "the reason", "which means",
                  "that's why", "here's why", "turns out"]
# Emotionally charged words that tend to correlate with retention.
EMOTION_WORDS = ["love", "hate", "afraid", "fear", "angry", "pain", "regret",
                 "proud", "broke", "broken", "cry", "hurt", "hope", "dream"]


def _sentences(transcript: list[dict]) -> list[dict]:
    """Merge caption segments into sentence-like units with timing.

    Each returned unit: {start, end, text}. We accumulate segments until we hit
    sentence-ending punctuation so windows can begin/end on real boundaries.
    """
    sentences: list[dict] = []
    buf_text: list[str] = []
    buf_start = None
    for seg in transcript:
        if buf_start is None:
            buf_start = seg["start"]
        buf_text.append(seg["text"])
        combined = " ".join(buf_text).strip()
        if _SENT_END.search(seg["text"]) or len(combined) > 220:
            sentences.append({"start": buf_start, "end": seg["end"], "text": combined})
            buf_text = []
            buf_start = None
    if buf_text and buf_start is not None:
        sentences.append({"start": buf_start, "end": transcript[-1]["end"], "text": " ".join(buf_text).strip()})
    return sentences


def _word_count(text: str) -> int:
    return len(re.findall(r"\w+", text))


def score_window(text: str, length: float, settings: dict) -> float:
    """Return a 0..~1.5 desirability score for a candidate clip's transcript."""
    lower = text.lower()
    score = 0.0

    # Hook: big bonus if it OPENS on a scroll-stopper.
    opening = lower[:60]
    if any(opening.startswith(h) or opening.lstrip('"\' ').startswith(h) for h in HOOK_OPENERS):
        score += 0.5
    elif any(h in lower[:120] for h in HOOK_OPENERS):
        score += 0.2

    # Payoff density (capped so a keyword-stuffed window can't dominate).
    hits = sum(lower.count(w) for w in PAYOFF_WORDS)
    score += min(0.4, hits * 0.06)

    # Ends on a complete thought.
    if _SENT_END.search(text.strip()[-2:] or ""):
        score += 0.15

    # Length fit vs target.
    target = settings["processing"]["clip_length_seconds"]["target"]
    lo = settings["processing"]["clip_length_seconds"]["min"]
    hi = settings["processing"]["clip_length_seconds"]["max"]
    if lo <= length <= hi:
        score += 0.2 - min(0.2, abs(length - target) / 120.0)
    else:
        score -= 0.3  # outside the allowed clip length

    # Speech density - skip near-silent / music-only stretches.
    wps = _word_count(text) / max(length, 1.0)
    if wps < 0.8:
        score -= 0.4
    elif wps > 1.6:
        score += 0.1

    # Questions pull the viewer in.
    if "?" in text:
        score += 0.1
    # Concrete numbers ("3 things", "10 years") read as substance.
    if _NUMBER.search(text):
        score += 0.05
    # A contrast/reveal ("...but the reason is...") signals a payoff.
    if any(w in lower for w in CONTRAST_WORDS):
        score += 0.1
    # Emotional charge.
    if any(w in lower for w in EMOTION_WORDS):
        score += 0.08

    return round(score, 3)


def suggest_title(text: str, max_len: int = 60) -> str:
    """Generate a punchy hook headline from a clip's transcript.

    Prefers the first sentence that opens on a hook pattern; otherwise the first
    reasonably substantial sentence. Trims to max_len on a word boundary.
    """
    if not text:
        return ""
    raw_sentences = re.split(r"(?<=[.!?])\s+", text.strip())
    sentences = [s.strip() for s in raw_sentences if len(s.split()) >= 3]
    if not sentences:
        sentences = [text.strip()]

    chosen = None
    for s in sentences:
        low = s.lower()
        if any(low.startswith(h) or low.lstrip('"\' ').startswith(h) for h in HOOK_OPENERS):
            chosen = s
            break
    chosen = chosen or sentences[0]

    chosen = re.sub(r"\s+", " ", chosen).strip().rstrip(".,;:")
    if len(chosen) <= max_len:
        return chosen
    # Trim to the last whole word under max_len.
    cut = chosen[:max_len].rsplit(" ", 1)[0]
    return cut + "…"


def select_from_transcript(transcript: list[dict], settings: dict) -> list[dict]:
    """Return ranked candidate clips: [{start, end, length, score, hook, text}]."""
    p = settings["processing"]
    target = p["clip_length_seconds"]["target"]
    hi = p["clip_length_seconds"]["max"]
    n_max = p["clips_per_video_max"]
    n_min = p["clips_per_video_min"]

    sents = _sentences(transcript)
    if not sents:
        return []

    candidates: list[dict] = []
    for i in range(len(sents)):
        start = sents[i]["start"]
        text_parts: list[str] = []
        end = start
        for j in range(i, len(sents)):
            text_parts.append(sents[j]["text"])
            end = sents[j]["end"]
            length = end - start
            if length < p["clip_length_seconds"]["min"]:
                continue
            if length > hi:
                break
            text = " ".join(text_parts)
            candidates.append({
                "start": round(start, 2),
                "end": round(end, 2),
                "length": round(length, 2),
                "score": score_window(text, length, settings),
                "hook": suggest_title(text),
                "text": text,
            })
            # Once we're past target, one more sentence rarely helps; stop early.
            if length > target:
                break

    # Greedily take the highest-scoring, non-overlapping windows.
    candidates.sort(key=lambda c: -c["score"])
    chosen: list[dict] = []
    for cand in candidates:
        if len(chosen) >= n_max:
            break
        if cand["score"] <= 0:
            continue
        if any(not (cand["end"] <= c["start"] or cand["start"] >= c["end"]) for c in chosen):
            continue  # overlaps something already chosen
        chosen.append(cand)

    chosen.sort(key=lambda c: c["start"])
    if len(chosen) < n_min:
        return chosen  # caller decides whether to top up with time-based clips
    return chosen


def _window_text(transcript: list[dict] | None, start: float, end: float) -> str:
    """Transcript text spoken inside [start, end]."""
    if not transcript:
        return ""
    return " ".join(seg["text"] for seg in transcript
                    if seg["end"] > start and seg["start"] < end).strip()


def select_by_loudness(video_path: str | None, transcript: list[dict] | None,
                       settings: dict) -> list[dict]:
    """Pick the most intense moments by audio energy (see loudness.py).

    Hook and text are filled in from the transcript when there is one, so
    captions and hook headlines still work on loudness-picked clips.
    """
    if not video_path:
        return []
    import loudness
    clips = loudness.select(video_path, settings)
    for c in clips:
        text = _window_text(transcript, c["start"], c["end"])
        c["text"] = text or None
        c["hook"] = suggest_title(text) if text else None
    return clips


def select_clips(transcript: list[dict] | None, duration: float, settings: dict,
                 video_path: str | None = None) -> tuple[list[dict], str]:
    """Top-level entry. Returns (clips, method).

    method is 'transcript' when we used the brain, 'loudness' when we picked the
    most intense audio moments, 'time' when we fell back to an even split.

    settings.processing.segment_strategy picks the order:
      "transcript" (default): transcript -> loudness -> time
      "loudness"            : loudness -> transcript -> time
    """
    strategy = settings["processing"].get("segment_strategy", "transcript")

    if strategy == "loudness":
        chosen = select_by_loudness(video_path, transcript, settings)
        if chosen:
            return chosen, "loudness"

    if transcript:
        chosen = select_from_transcript(transcript, settings)
        if chosen:
            return chosen, "transcript"

    if strategy != "loudness":
        chosen = select_by_loudness(video_path, transcript, settings)
        if chosen:
            return chosen, "loudness"

    # Last resort: even-split planner from processor.
    from processor import plan_segments
    segs = plan_segments(duration, settings)
    clips = [{
        "start": s, "end": e, "length": round(e - s, 2),
        "score": 0.0, "hook": None, "text": None,
    } for s, e in segs]
    return clips, "time"
