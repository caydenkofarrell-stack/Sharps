"""processor.py - Phase 1 (transcript-driven)

Takes downloaded/uploaded long-form videos and produces short vertical 9:16
clips with Uncommon Hours branding using FFmpeg. Instead of cutting on the
clock, it uses the video's transcript to pick the BEST moments (clip_selector),
snaps cut points to natural pauses (silence detection), and burns styled UH
captions (captions) - the transformation layer that makes a clip monetizable.

Pipeline per video:
    transcript -> select best windows -> snap to silence -> render 9:16
    -> burn captions -> platform variants -> record as pending_review

Falls back to time-based even-split clips (no captions) when a video has no
transcript.

Usage:
    python processor.py                 # process every downloaded, unprocessed video
    python processor.py --video ID      # process one video
    python processor.py --dry-run       # print the ffmpeg plan, render nothing
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
from datetime import datetime
from pathlib import Path

import captions as captions_mod
import clip_selector
import transcript as transcript_mod
from config_loader import ensure_dirs, get_logger, get_settings, resolve
import db

log = get_logger("processor")

FFMPEG = shutil.which("ffmpeg")
FFPROBE = shutil.which("ffprobe")


def ffmpeg_available() -> bool:
    return FFMPEG is not None and FFPROBE is not None


def _escape_drawtext(text: str) -> str:
    """Escape a string for FFmpeg drawtext."""
    text = text.replace("\\", "\\\\").replace(":", "\\:").replace("'", "’")
    return text


def probe_duration(path: str) -> float:
    out = subprocess.run(
        [FFPROBE, "-v", "error", "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1", path],
        capture_output=True, text=True, check=True,
    )
    return float(out.stdout.strip())


def detect_silences(path: str, noise_db: int = -30, min_dur: float = 0.35) -> list[float]:
    """Return sorted timestamps (seconds) where a silence ENDS - good cut points.

    Uses ffmpeg's silencedetect. Returns [] if ffmpeg isn't available or errors.
    """
    if FFMPEG is None:
        return []
    cmd = [FFMPEG, "-i", path, "-af",
           f"silencedetect=noise={noise_db}dB:d={min_dur}", "-f", "null", "-"]
    result = subprocess.run(cmd, capture_output=True, text=True)
    points: list[float] = []
    for line in result.stderr.splitlines():
        if "silence_end:" in line:
            try:
                points.append(float(line.split("silence_end:")[1].split()[0]))
            except (IndexError, ValueError):
                continue
    return sorted(points)


def snap_to_silence(t: float, silences: list[float], window: float = 1.5) -> float:
    """Nudge a cut time to the nearest silence boundary within +/- window."""
    if not silences:
        return t
    nearest = min(silences, key=lambda s: abs(s - t))
    return nearest if abs(nearest - t) <= window else t


def plan_segments(duration: float, settings: dict) -> list[tuple[float, float]]:
    """Return a list of (start, end) segments across the middle of the video.

    We avoid the first/last 8% (intros/outros) and space clips evenly.
    """
    p = settings["processing"]
    target = p["clip_length_seconds"]["target"]
    n_max = p["clips_per_video_max"]
    n_min = p["clips_per_video_min"]

    usable_start = duration * 0.08
    usable_end = duration * 0.92
    usable = max(0.0, usable_end - usable_start)

    if usable < p["clip_length_seconds"]["min"]:
        return []

    # How many target-length clips fit without overlapping, capped at n_max.
    # A short video legitimately yields fewer than n_min clips; we don't force
    # extras because that would make them overlap.
    fit = int(usable // target)
    n = max(1, min(n_max, fit))
    if fit >= n_min:
        n = max(n_min, n)

    segments: list[tuple[float, float]] = []
    if n == 1:
        mid = usable_start + usable / 2
        start = max(usable_start, mid - target / 2)
        segments.append((start, min(usable_end, start + target)))
        return segments

    stride = usable / n
    for i in range(n):
        center = usable_start + stride * (i + 0.5)
        start = max(usable_start, center - target / 2)
        end = min(usable_end, start + target)
        length = end - start
        if length >= p["clip_length_seconds"]["min"]:
            segments.append((round(start, 2), round(end, 2)))
    return segments


def _vertical_filter(settings: dict, hook_text: str | None, ass_path: Path | None = None) -> tuple[str, str]:
    """Build the FFmpeg filter_complex graph + output label: 9:16 canvas +
    branding + optional burned captions (subtitles filter)."""
    p = settings["processing"]
    w = p["output_resolution"]["width"]
    h = p["output_resolution"]["height"]
    brand = settings["brand"]

    if p["vertical_style"] == "blurred_background":
        # Blurred, filled 9:16 background with the source centered on top.
        base = (
            f"[0:v]scale={w}:{h}:force_original_aspect_ratio=increase,"
            f"crop={w}:{h},boxblur=20:5[bg];"
            f"[0:v]scale={w}:-2:force_original_aspect_ratio=decrease[fg];"
            f"[bg][fg]overlay=(W-w)/2:(H-h)/2[v]"
        )
    else:  # simple pad on black
        base = (
            f"[0:v]scale={w}:{h}:force_original_aspect_ratio=decrease,"
            f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:black[v]"
        )

    filters = [base]
    label = "[v]"

    if p.get("add_text_overlay") and hook_text:
        txt = _escape_drawtext(hook_text)
        color = brand.get("text_color", "#FFFFFF")
        font = brand.get("font_file") or ""
        fontfile = f"fontfile='{font}':" if font else ""
        drawtext = (
            f"{label}drawtext={fontfile}text='{txt}':fontcolor={color}:fontsize=54:"
            f"box=1:boxcolor=black@0.5:boxborderw=18:"
            f"x=(w-text_w)/2:y=h*0.10:line_spacing=8[vt]"
        )
        filters.append(drawtext)
        label = "[vt]"

    if p.get("add_watermark") and brand.get("watermark_text"):
        wm = _escape_drawtext(brand["watermark_text"])
        color = brand.get("primary_color", "#F5C518")
        watermark = (
            f"{label}drawtext=text='{wm}':fontcolor={color}:fontsize=34:"
            f"x=(w-text_w)/2:y=h*0.90[wm]"
        )
        filters.append(watermark)
        label = "[wm]"

    if ass_path is not None:
        esc = captions_mod.ass_filter_path(ass_path)
        filters.append(f"{label}subtitles='{esc}'[out]")
        label = "[out]"

    return ";".join(filters), label


def render_clip(video_path: str, start: float, end: float, out_path: Path,
                settings: dict, hook_text: str | None, max_duration: float | None = None,
                ass_path: Path | None = None, dry_run: bool = False) -> bool:
    length = end - start
    if max_duration:
        length = min(length, max_duration)

    filtergraph, out_label = _vertical_filter(settings, hook_text, ass_path=ass_path)
    cmd = [
        FFMPEG, "-y",
        "-ss", f"{start:.2f}", "-t", f"{length:.2f}",
        "-i", video_path,
        "-filter_complex", filtergraph,
        "-map", out_label, "-map", "0:a?",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
        "-c:a", "aac", "-b:a", "128k",
        "-movflags", "+faststart",
        "-r", "30",
        str(out_path),
    ]
    if dry_run:
        log.info("DRY-RUN ffmpeg: %s", " ".join(cmd))
        return True

    out_path.parent.mkdir(parents=True, exist_ok=True)
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        log.error("ffmpeg failed for %s:\n%s", out_path.name, result.stderr[-1500:])
        return False
    return True


def render_thumbnail(clip_path: Path, thumb_path: Path) -> bool:
    cmd = [FFMPEG, "-y", "-i", str(clip_path), "-ss", "1", "-vframes", "1",
           "-q:v", "3", str(thumb_path)]
    result = subprocess.run(cmd, capture_output=True, text=True)
    return result.returncode == 0


def _pending_videos(video_id: str | None):
    conn = db.connect()
    try:
        if video_id:
            rows = conn.execute("SELECT * FROM videos WHERE id = ?", (video_id,)).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM videos WHERE status = 'downloaded' ORDER BY downloaded_at"
            ).fetchall()
        return rows
    finally:
        conn.close()


def _record_clip(video, seq, start, end, master_path, variant_paths, thumb_path,
                 hook_text, score, method, captioned, auto_post):
    transformed = 1 if captioned else 0
    conn = db.connect()
    try:
        cur = conn.execute(
            """
            INSERT INTO clips
                (video_id, source_id, seq, start_seconds, end_seconds, length_seconds,
                 master_path, variant_paths, thumbnail_path, hook_text,
                 select_score, select_method, captioned, transformed, auto_post, status)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending_review')
            """,
            (
                video["id"], video["source_id"], seq, start, end, round(end - start, 2),
                master_path, json.dumps(variant_paths), thumb_path, hook_text,
                score, method, 1 if captioned else 0, transformed, 1 if auto_post else 0,
            ),
        )
        conn.commit()
        return cur.lastrowid
    finally:
        conn.close()


def _mark_video(video_id: str, status: str) -> None:
    conn = db.connect()
    try:
        conn.execute("UPDATE videos SET status = ? WHERE id = ?", (status, video_id))
        conn.commit()
    finally:
        conn.close()


def _load_transcript(video) -> list[dict]:
    """Load a cached transcript, or fetch/transcribe one based on source type."""
    # Cached on disk?
    tpath = transcript_mod.transcript_path_for(video["id"])
    if video["transcript_path"] and Path(video["transcript_path"]).exists():
        tpath = Path(video["transcript_path"])
    if tpath.exists():
        try:
            return json.loads(tpath.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            pass

    source_type = (video["source_type"] if "source_type" in video.keys() else "youtube") or "youtube"
    if source_type == "upload":
        segments = transcript_mod.transcribe_local(video["file_path"])
    else:
        segments = transcript_mod.fetch_transcript(video["url"] or video["id"])

    if segments:
        tpath.parent.mkdir(parents=True, exist_ok=True)
        tpath.write_text(json.dumps(segments, ensure_ascii=False), encoding="utf-8")
        conn = db.connect()
        try:
            conn.execute("UPDATE videos SET transcript_path = ? WHERE id = ?",
                         (str(tpath), video["id"]))
            conn.commit()
        finally:
            conn.close()
    return segments


def recut_clip(clip_id: int, new_start: float | None = None, new_end: float | None = None,
               new_hook: str | None = None, dry_run: bool = False) -> dict:
    """Re-render a single existing clip with a new trim and/or hook headline.

    Powers the dashboard "Edit" action. Reuses the video's transcript for
    captions, re-renders master + variants, and updates the clip row in place.
    Returns {"ok": bool, "clip_id": int, "error": str|None}.
    """
    ensure_dirs()
    db.init_db()
    settings = get_settings()

    conn = db.connect()
    try:
        clip = conn.execute("SELECT * FROM clips WHERE id = ?", (clip_id,)).fetchone()
        if not clip:
            return {"ok": False, "clip_id": clip_id, "error": "clip not found"}
        video = conn.execute("SELECT * FROM videos WHERE id = ?", (clip["video_id"],)).fetchone()
    finally:
        conn.close()
    if not video or not video["file_path"] or not Path(video["file_path"]).exists():
        return {"ok": False, "clip_id": clip_id, "error": "source video missing"}

    clip, video = dict(clip), dict(video)
    start = float(new_start if new_start is not None else clip["start_seconds"])
    end = float(new_end if new_end is not None else clip["end_seconds"])
    if end - start < settings["processing"]["clip_length_seconds"]["min"]:
        return {"ok": False, "clip_id": clip_id, "error": "clip too short after trim"}
    hook = (new_hook if new_hook is not None else clip["hook_text"]) or None

    path = video["file_path"]
    out_root = Path(clip["master_path"]).parent
    tscript = _load_transcript(video)
    caps_on = settings["processing"].get("captions", {}).get("enabled", True)

    ass_path = None
    captioned = False
    if caps_on and tscript and not dry_run:
        ass_path = captions_mod.build_ass(tscript, start, end, settings,
                                          out_root / f"{video['id']}_clip{clip['seq']}.ass")
        captioned = ass_path is not None

    master = Path(clip["master_path"])
    if not render_clip(path, start, end, master, settings, hook, ass_path=ass_path, dry_run=dry_run):
        return {"ok": False, "clip_id": clip_id, "error": "render failed"}

    variant_paths = {}
    specs = settings["platform_specs"]
    for platform in settings["processing"]["platform_variants"]:
        max_dur = specs.get(platform, {}).get("max_duration_seconds")
        vpath = out_root / f"{video['id']}_clip{clip['seq']}_{platform}.mp4"
        if render_clip(path, start, end, vpath, settings, hook, max_duration=max_dur,
                       ass_path=ass_path, dry_run=dry_run):
            variant_paths[platform] = str(vpath)

    if not dry_run:
        render_thumbnail(master, Path(clip["thumbnail_path"]))
        conn = db.connect()
        try:
            conn.execute(
                """
                UPDATE clips SET start_seconds=?, end_seconds=?, length_seconds=?,
                    hook_text=?, variant_paths=?, captioned=?, transformed=? WHERE id=?
                """,
                (start, end, round(end - start, 2), hook, json.dumps(variant_paths),
                 1 if captioned else 0, 1 if captioned else clip["transformed"], clip_id),
            )
            # Log the edit as a decision for the learning layer.
            conn.execute(
                "INSERT INTO decisions (clip_id, decision, length_seconds, hook_type, notes) "
                "VALUES (?, 'edited', ?, ?, 'recut via dashboard')",
                (clip_id, round(end - start, 2), hook),
            )
            conn.commit()
        finally:
            conn.close()
    log.info("Recut clip %d: %.1f-%.1f captioned=%s", clip_id, start, end, captioned)
    return {"ok": True, "clip_id": clip_id, "error": None}


def process_video(video, settings, dry_run: bool = False) -> int:
    path = video["file_path"]
    if not path or not Path(path).exists():
        log.error("Video file missing for %s (%s)", video["id"], path)
        _mark_video(video["id"], "error")
        return 0

    try:
        duration = probe_duration(path)
    except Exception as exc:
        log.error("ffprobe failed for %s: %s", video["id"], exc)
        _mark_video(video["id"], "error")
        return 0

    _mark_video(video["id"], "processing")

    # 1. Transcript -> best-moment selection (falls back to loudness, then time).
    tscript = _load_transcript(video)
    clips, method = clip_selector.select_clips(
        tscript, duration, settings, video_path=None if dry_run else path)
    if not clips:
        log.warning("No usable clips in %s (%.0fs)", video["id"], duration)
        _mark_video(video["id"], "processed")
        return 0
    log.info("%s: %d candidate clip(s) via %s selection", video["id"], len(clips), method)

    # 2. Silence boundaries for snapping cut points (skip in dry-run).
    silences = [] if dry_run else detect_silences(path)

    date_dir = datetime.now().strftime("%Y-%m-%d")
    out_root = resolve("processed") / date_dir / (video["source_id"] or video["id"])
    variants = settings["processing"]["platform_variants"]
    specs = settings["platform_specs"]
    caps_on = settings["processing"].get("captions", {}).get("enabled", True)
    auto_post = bool(video["auto_post"]) if "auto_post" in video.keys() else False
    made = 0

    for i, cand in enumerate(clips, start=1):
        start = snap_to_silence(cand["start"], silences)
        end = snap_to_silence(cand["end"], silences)
        if end - start < settings["processing"]["clip_length_seconds"]["min"]:
            start, end = cand["start"], cand["end"]  # snap made it too short; revert
        hook = (cand.get("hook") or video["title"] or "").strip()[:80] or None

        # 3. Captions (transformation layer) from the transcript window.
        ass_path = None
        captioned = False
        if caps_on and tscript:
            ass_path = out_root / f"{video['id']}_clip{i}.ass"
            if not dry_run:
                built = captions_mod.build_ass(tscript, start, end, settings, ass_path)
                ass_path = built
                captioned = built is not None
            else:
                captioned = True

        master = out_root / f"{video['id']}_clip{i}_master.mp4"
        if not render_clip(path, start, end, master, settings, hook, ass_path=ass_path, dry_run=dry_run):
            continue

        variant_paths = {}
        for platform in variants:
            max_dur = specs.get(platform, {}).get("max_duration_seconds")
            vpath = out_root / f"{video['id']}_clip{i}_{platform}.mp4"
            if render_clip(path, start, end, vpath, settings, hook, max_duration=max_dur,
                           ass_path=ass_path, dry_run=dry_run):
                variant_paths[platform] = str(vpath)

        thumb = out_root / f"{video['id']}_clip{i}.jpg"
        if not dry_run:
            render_thumbnail(master, thumb)
            _record_clip(video, i, start, end, str(master), variant_paths, str(thumb),
                         hook, cand.get("score"), method, captioned, auto_post)
        made += 1
        log.info("  clip %d: %.1fs-%.1fs score=%.2f captions=%s -> %d variant(s)",
                 i, start, end, cand.get("score") or 0.0, captioned, len(variant_paths))

    if not dry_run:
        _mark_video(video["id"], "processed")
    log.info("Processed %s: %d clip(s)", video["id"], made)
    return made


def run(video_id: str | None = None, dry_run: bool = False) -> int:
    ensure_dirs()
    db.init_db()
    if not ffmpeg_available() and not dry_run:
        log.error("FFmpeg/ffprobe not found on PATH. Install with: winget install ffmpeg")
        return 0

    settings = get_settings()
    videos = _pending_videos(video_id)
    if not videos:
        log.info("No videos waiting to be processed.")
        return 0

    total = 0
    for video in videos:
        try:
            total += process_video(video, settings, dry_run=dry_run)
        except Exception as exc:
            log.exception("Error processing %s: %s", video["id"], exc)
            _mark_video(video["id"], "error")
    log.info("Processing run complete: %d clip(s) from %d video(s)", total, len(videos))
    return total


def main() -> None:
    parser = argparse.ArgumentParser(description="Segment and format downloaded videos into clips.")
    parser.add_argument("--video", help="Process a single video id")
    parser.add_argument("--dry-run", action="store_true", help="Print ffmpeg plan without rendering")
    args = parser.parse_args()
    run(video_id=args.video, dry_run=args.dry_run)


if __name__ == "__main__":
    main()
