"""ingest.py - drag-a-video-in -> clips (-> optional auto-post)

Handles a single LOCAL video file dropped into the dashboard (or passed on the
CLI): registers it, runs the transcript-driven processor to cut branded,
captioned clips, and optionally hands the clips to the poster for autonomous
posting.

Dropping your OWN long-form video here is the ideal, zero-copyright-risk input.

Usage:
    python ingest.py path/to/video.mp4                 # cut clips, land in review queue
    python ingest.py path/to/video.mp4 --auto-post     # cut + queue for posting
    python ingest.py path/to/video.mp4 --title "..."   # set a title/hook
"""
from __future__ import annotations

import argparse
import shutil
import uuid
from pathlib import Path

from config_loader import ensure_dirs, get_logger, get_settings, resolve
import db
import processor

log = get_logger("ingest")

VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"}


def register_upload(file_path: str, title: str | None = None, auto_post: bool = False) -> str:
    """Copy an uploaded file into downloads/uploads/ and create a video row.

    Returns the new video id.
    """
    ensure_dirs()
    db.init_db()
    src = Path(file_path)
    if not src.exists():
        raise FileNotFoundError(file_path)
    if src.suffix.lower() not in VIDEO_EXTS:
        raise ValueError(f"Unsupported file type: {src.suffix}")

    video_id = f"upload_{uuid.uuid4().hex[:10]}"
    dest_dir = resolve("downloads") / "uploads"
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / f"{video_id}{src.suffix.lower()}"
    if src.resolve() != dest.resolve():
        shutil.copy2(src, dest)

    conn = db.connect()
    try:
        conn.execute(
            """
            INSERT INTO videos
                (id, source_id, source_type, title, file_path, status, auto_post)
            VALUES (?, NULL, 'upload', ?, ?, 'downloaded', ?)
            """,
            (video_id, title or src.stem, str(dest), 1 if auto_post else 0),
        )
        conn.commit()
    finally:
        conn.close()
    log.info("Registered upload %s (%s)", video_id, dest.name)
    return video_id


def ingest_file(file_path: str, title: str | None = None, auto_post: bool = False,
                dry_run: bool = False) -> dict:
    """Full path: register -> process into clips -> optional post queue."""
    video_id = register_upload(file_path, title=title, auto_post=auto_post)
    n_clips = processor.run(video_id=video_id, dry_run=dry_run)

    result = {"video_id": video_id, "clips": n_clips, "queued": 0}

    if auto_post and not dry_run and n_clips:
        import poster  # local import so the processor path doesn't need it
        result["queued"] = poster.queue_posts()
        settings = get_settings()
        if settings["posting"].get("autopilot") and settings["posting"].get("enabled"):
            poster.run_posting()
            log.info("Autopilot: posting run triggered for %s", video_id)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description="Ingest a local video into the clip pipeline.")
    parser.add_argument("file", help="Path to the video file")
    parser.add_argument("--title", help="Title / hook for the clips")
    parser.add_argument("--auto-post", action="store_true", help="Queue clips for posting")
    parser.add_argument("--dry-run", action="store_true", help="Plan only, render nothing")
    args = parser.parse_args()

    result = ingest_file(args.file, title=args.title, auto_post=args.auto_post, dry_run=args.dry_run)
    print(f"video={result['video_id']} clips={result['clips']} queued={result['queued']}")


if __name__ == "__main__":
    main()
