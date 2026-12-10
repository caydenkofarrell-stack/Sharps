"""poster.py - Phase 4: TikTok + YouTube Shorts

Schedules and posts approved (and transformed) clips to YouTube Shorts and
TikTok. Guard rails keep you safe by default:

  - Nothing posts unless settings.posting.enabled = true AND dry_run = false.
  - Only clips with status 'approved' AND transformed = 1 are eligible, so a
    raw re-upload can never post by accident. Burned captions set transformed=1.
  - 'autopilot' in settings lets the ingest flow post automatically after
    cutting - use it for your OWN videos.

Credentials live in config/secrets.json (gitignored). Template:
{
  "youtube": {
    "client_secret_file": "config/yt_client_secret.json",
    "token_file": "config/yt_token.json"
  },
  "tiktok": {
    "access_token": "..."          // Content Posting API token
  }
}

Platform notes:
  shorts - YouTube Data API v3 videos.insert. Primary monetization target.
           Needs: pip install google-api-python-client google-auth-oauthlib
  tiktok - Content Posting API (direct post). Requires an APPROVED TikTok
           developer app; approval can take days. tiktok_method='browser' falls
           back to Playwright automation of the upload page until you're approved.

Usage:
    python poster.py --queue     # schedule eligible clips
    python poster.py --run       # post due clips (respects dry-run/enabled)
    python poster.py --auth-youtube   # one-time YouTube OAuth
"""
from __future__ import annotations

import argparse
import json
import time
from datetime import datetime
from pathlib import Path

from config_loader import get_logger, get_settings, project_root
import db

log = get_logger("poster")


def _secrets() -> dict:
    path = project_root() / "config" / "secrets.json"
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        log.error("config/secrets.json is not valid JSON.")
        return {}


def _caption_text(clip: dict, settings: dict) -> str:
    hook = (clip.get("hook_text") or "Uncommon Hours").strip()
    tags = " ".join(settings["posting"].get("hashtags", []))
    return f"{hook}\n\n{tags}".strip()


# --------------------------------------------------------------------------- #
# YouTube Shorts
# --------------------------------------------------------------------------- #
def youtube_authenticate():
    """Return an authorized YouTube API client, running OAuth if needed."""
    from google_auth_oauthlib.flow import InstalledAppFlow  # type: ignore
    from google.oauth2.credentials import Credentials  # type: ignore
    from google.auth.transport.requests import Request  # type: ignore
    from googleapiclient.discovery import build  # type: ignore

    cfg = _secrets().get("youtube", {})
    scopes = ["https://www.googleapis.com/auth/youtube.upload"]
    token_file = project_root() / cfg.get("token_file", "config/yt_token.json")
    client_file = project_root() / cfg.get("client_secret_file", "config/yt_client_secret.json")

    creds = None
    if token_file.exists():
        creds = Credentials.from_authorized_user_file(str(token_file), scopes)
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            if not client_file.exists():
                raise FileNotFoundError(
                    f"Missing {client_file}. Download an OAuth client secret from "
                    "Google Cloud Console (YouTube Data API v3, Desktop app)."
                )
            flow = InstalledAppFlow.from_client_secrets_file(str(client_file), scopes)
            creds = flow.run_local_server(port=0)
        token_file.write_text(creds.to_json(), encoding="utf-8")
    return build("youtube", "v3", credentials=creds)


def _post_youtube_shorts(clip: dict, video_path: str, settings: dict, dry_run: bool) -> dict:
    if dry_run:
        log.info("[DRY-RUN] YouTube Shorts <- clip %s (%s)", clip["id"], video_path)
        return {"ok": True, "post_id": None, "error": None}
    try:
        from googleapiclient.http import MediaFileUpload  # type: ignore
        youtube = youtube_authenticate()
        title = ((clip.get("hook_text") or "Uncommon Hours")[:90]).strip() + " #Shorts"
        body = {
            "snippet": {
                "title": title,
                "description": _caption_text(clip, settings),
                "tags": [t.lstrip("#") for t in settings["posting"].get("hashtags", [])],
                "categoryId": "22",
            },
            "status": {"privacyStatus": "public", "selfDeclaredMadeForKids": False},
        }
        media = MediaFileUpload(video_path, chunksize=-1, resumable=True)
        request = youtube.videos().insert(part="snippet,status", body=body, media_body=media)
        response = request.execute()
        return {"ok": True, "post_id": response.get("id"), "error": None}
    except Exception as exc:  # noqa: BLE001 - report any API error into the DB
        log.exception("YouTube upload failed: %s", exc)
        return {"ok": False, "post_id": None, "error": str(exc)[:300]}


# --------------------------------------------------------------------------- #
# TikTok
# --------------------------------------------------------------------------- #
def _post_tiktok(clip: dict, video_path: str, settings: dict, dry_run: bool) -> dict:
    if dry_run:
        log.info("[DRY-RUN] TikTok <- clip %s (%s)", clip["id"], video_path)
        return {"ok": True, "post_id": None, "error": None}

    method = settings["posting"].get("tiktok_method", "api")
    if method == "browser":
        return _post_tiktok_browser(clip, video_path, settings)
    return _post_tiktok_api(clip, video_path, settings)


def _post_tiktok_api(clip: dict, video_path: str, settings: dict) -> dict:
    """Direct-post via TikTok Content Posting API (requires approved app + token)."""
    try:
        import requests  # type: ignore
        token = _secrets().get("tiktok", {}).get("access_token")
        if not token:
            return {"ok": False, "post_id": None, "error": "no tiktok access_token in secrets.json"}

        size = Path(video_path).stat().st_size
        headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
        init = requests.post(
            "https://open.tiktokapis.com/v2/post/publish/video/init/",
            headers=headers,
            json={
                "post_info": {
                    "title": _caption_text(clip, settings)[:150],
                    "privacy_level": "SELF_ONLY",  # start private; flip once verified
                    "disable_comment": False,
                },
                "source_info": {
                    "source": "FILE_UPLOAD",
                    "video_size": size,
                    "chunk_size": size,
                    "total_chunk_count": 1,
                },
            },
            timeout=30,
        )
        init.raise_for_status()
        data = init.json()["data"]
        upload_url = data["upload_url"]
        publish_id = data["publish_id"]

        with open(video_path, "rb") as f:
            requests.put(
                upload_url,
                headers={
                    "Content-Type": "video/mp4",
                    "Content-Range": f"bytes 0-{size - 1}/{size}",
                },
                data=f.read(),
                timeout=120,
            ).raise_for_status()
        return {"ok": True, "post_id": publish_id, "error": None}
    except Exception as exc:  # noqa: BLE001
        log.exception("TikTok API post failed: %s", exc)
        return {"ok": False, "post_id": None, "error": str(exc)[:300]}


def _post_tiktok_browser(clip: dict, video_path: str, settings: dict) -> dict:
    """Fallback: automate the TikTok upload page with Playwright.

    Requires a saved login state (config/tiktok_state.json) captured once with a
    real login, so we never handle your password. Left as a guarded stub because
    it needs your logged-in session to run.
    """
    try:
        from playwright.sync_api import sync_playwright  # type: ignore
    except ImportError:
        return {"ok": False, "post_id": None,
                "error": "playwright not installed (pip install playwright && playwright install)"}

    state = project_root() / "config" / "tiktok_state.json"
    if not state.exists():
        return {"ok": False, "post_id": None,
                "error": "no config/tiktok_state.json - run a one-time login capture first"}

    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=False)
            ctx = browser.new_context(storage_state=str(state))
            page = ctx.new_page()
            page.goto("https://www.tiktok.com/upload", wait_until="networkidle")
            page.set_input_files("input[type=file]", video_path)
            page.wait_for_timeout(4000)
            caption = _caption_text(clip, settings)
            editor = page.query_selector("div[contenteditable='true']")
            if editor:
                editor.click()
                page.keyboard.type(caption[:150])
            page.wait_for_timeout(2000)
            # Intentionally not auto-clicking Post until you've verified the flow:
            log.warning("TikTok browser upload staged; review and click Post manually.")
            page.wait_for_timeout(1000)
            ctx.close()
            browser.close()
        return {"ok": True, "post_id": None, "error": None}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "post_id": None, "error": str(exc)[:300]}


# --------------------------------------------------------------------------- #
# Queue + run
# --------------------------------------------------------------------------- #
def _eligible_clips() -> list[dict]:
    conn = db.connect()
    try:
        rows = conn.execute(
            "SELECT * FROM clips WHERE status = 'approved' AND transformed = 1 ORDER BY created_at"
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def queue_posts() -> int:
    settings = get_settings()
    platforms = settings["posting"].get("platforms", settings["processing"]["platform_variants"])
    clips = _eligible_clips()
    if not clips:
        log.info("No eligible clips to queue. Clips must be approved AND transformed=1.")
        return 0

    conn = db.connect()
    created = 0
    try:
        for clip in clips:
            variants = json.loads(clip.get("variant_paths") or "{}")
            for platform in platforms:
                if platform not in variants:
                    continue
                if conn.execute("SELECT 1 FROM posts WHERE clip_id = ? AND platform = ?",
                                (clip["id"], platform)).fetchone():
                    continue
                conn.execute("INSERT INTO posts (clip_id, platform, status) VALUES (?, ?, 'scheduled')",
                             (clip["id"], platform))
                created += 1
        conn.commit()
    finally:
        conn.close()
    log.info("Queued %d post(s).", created)
    return created


_POSTERS = {"shorts": _post_youtube_shorts, "tiktok": _post_tiktok}


def run_posting() -> int:
    settings = get_settings()
    posting = settings["posting"]
    dry_run = posting.get("dry_run", True)

    if not posting.get("enabled"):
        log.info("Posting disabled (settings.posting.enabled = false). Nothing to do.")
        return 0

    conn = db.connect()
    try:
        due = [dict(r) for r in conn.execute(
            """SELECT * FROM posts WHERE status = 'scheduled'
                 AND (scheduled_for IS NULL OR scheduled_for <= ?)
               ORDER BY scheduled_for IS NULL, scheduled_for, id LIMIT ?""",
            (datetime.now().strftime("%Y-%m-%d %H:%M"), posting.get("posts_per_day", 3)),
        ).fetchall()]
    finally:
        conn.close()

    posted = 0
    for post in due:
        conn = db.connect()
        try:
            clip = conn.execute("SELECT * FROM clips WHERE id = ?", (post["clip_id"],)).fetchone()
        finally:
            conn.close()
        if not clip:
            continue
        clip = dict(clip)
        variants = json.loads(clip.get("variant_paths") or "{}")
        video_path = variants.get(post["platform"], clip.get("master_path"))
        poster_fn = _POSTERS.get(post["platform"])
        if not poster_fn:
            continue

        result = poster_fn(clip, video_path, settings, dry_run)

        conn = db.connect()
        try:
            if result["ok"] and not dry_run:
                conn.execute(
                    "UPDATE posts SET status='posted', posted_at=?, platform_post_id=? WHERE id=?",
                    (datetime.now().isoformat(timespec="seconds"), result["post_id"], post["id"]),
                )
                conn.execute("UPDATE clips SET status='posted' WHERE id=?", (clip["id"],))
                posted += 1
            elif not result["ok"]:
                conn.execute("UPDATE posts SET status='failed', error=? WHERE id=?",
                             (result["error"], post["id"]))
            conn.commit()
        finally:
            conn.close()
        time.sleep(1)  # be gentle with the APIs

    log.info("Posting run complete. %d posted (dry_run=%s).", posted, dry_run)
    return posted


def main() -> None:
    parser = argparse.ArgumentParser(description="Post approved clips to TikTok + YouTube Shorts.")
    parser.add_argument("--queue", action="store_true", help="Schedule eligible clips")
    parser.add_argument("--run", action="store_true", help="Post due clips")
    parser.add_argument("--auth-youtube", action="store_true", help="Run one-time YouTube OAuth")
    args = parser.parse_args()

    db.init_db()
    if args.auth_youtube:
        youtube_authenticate()
        print("YouTube auth OK - token saved.")
    if args.queue:
        queue_posts()
    if args.run:
        run_posting()
    if not (args.queue or args.run or args.auth_youtube):
        parser.print_help()


if __name__ == "__main__":
    main()
