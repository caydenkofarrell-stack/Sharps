"""analytics.py - Phase 4 feedback loop

Pulls performance data (views, likes, comments) for posted clips back from the
platforms into the performance table, so the learning layer can get smarter
about what to make next - not just what YOU approve, but what actually gets
views.

    posted clip -> platform stats -> performance table -> learning_agent

YouTube stats come from the YouTube Data API v3 (videos.list statistics), reusing
poster.youtube_authenticate(). TikTok stats need the Display API scope on your
approved app; left as a stub until your app is verified.

Usage:
    python analytics.py --pull          # refresh stats for all posted clips
    python analytics.py --report        # print top/bottom performers
"""
from __future__ import annotations

import argparse

from config_loader import get_logger
import db

log = get_logger("analytics")


def _posted():
    conn = db.connect()
    try:
        rows = conn.execute(
            """
            SELECT p.*, c.hook_text, c.source_id, c.select_method
            FROM posts p JOIN clips c ON p.clip_id = c.id
            WHERE p.status = 'posted' AND p.platform_post_id IS NOT NULL
            """
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def _record_performance(post_id: int, stats: dict) -> None:
    conn = db.connect()
    try:
        conn.execute(
            """
            INSERT INTO performance (post_id, views, likes, comments, shares, completion_rate)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (post_id, stats.get("views"), stats.get("likes"), stats.get("comments"),
             stats.get("shares"), stats.get("completion_rate")),
        )
        conn.commit()
    finally:
        conn.close()


def _pull_youtube(post_ids: list[str]) -> dict[str, dict]:
    """Return {video_id: {views, likes, comments}} for YouTube post ids."""
    if not post_ids:
        return {}
    try:
        import poster
        youtube = poster.youtube_authenticate()
    except Exception as exc:  # noqa: BLE001
        log.error("YouTube auth failed: %s", exc)
        return {}

    out: dict[str, dict] = {}
    # videos.list accepts up to 50 ids per call.
    for i in range(0, len(post_ids), 50):
        batch = post_ids[i:i + 50]
        resp = youtube.videos().list(part="statistics", id=",".join(batch)).execute()
        for item in resp.get("items", []):
            s = item.get("statistics", {})
            out[item["id"]] = {
                "views": int(s.get("viewCount", 0)),
                "likes": int(s.get("likeCount", 0)),
                "comments": int(s.get("commentCount", 0)),
            }
    return out


def pull() -> int:
    posts = _posted()
    if not posts:
        log.info("No posted clips with a platform id yet.")
        return 0

    yt_posts = [p for p in posts if p["platform"] == "shorts"]
    yt_stats = _pull_youtube([p["platform_post_id"] for p in yt_posts])

    updated = 0
    for p in yt_posts:
        stats = yt_stats.get(p["platform_post_id"])
        if stats:
            _record_performance(p["id"], stats)
            updated += 1

    tiktok_posts = [p for p in posts if p["platform"] == "tiktok"]
    if tiktok_posts:
        log.info("TikTok stats need Display API scope on an approved app - skipped %d.",
                 len(tiktok_posts))

    log.info("Pulled performance for %d post(s).", updated)
    return updated


def report() -> None:
    conn = db.connect()
    try:
        rows = conn.execute(
            """
            SELECT c.hook_text, c.source_id, c.select_method, p.platform,
                   MAX(perf.views) AS views, MAX(perf.likes) AS likes
            FROM performance perf
            JOIN posts p ON perf.post_id = p.id
            JOIN clips c ON p.clip_id = c.id
            GROUP BY perf.post_id
            ORDER BY views DESC
            """
        ).fetchall()
    finally:
        conn.close()

    if not rows:
        print("No performance data yet. Post some clips and run --pull.")
        return
    print(f"{'views':>8}  {'likes':>6}  {'plat':<7} {'method':<10} hook")
    for r in rows[:20]:
        print(f"{r['views'] or 0:>8}  {r['likes'] or 0:>6}  {r['platform']:<7} "
              f"{(r['select_method'] or ''):<10} {(r['hook_text'] or '')[:50]}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Pull + report clip performance.")
    parser.add_argument("--pull", action="store_true", help="Refresh stats from platforms")
    parser.add_argument("--report", action="store_true", help="Print performance report")
    args = parser.parse_args()
    db.init_db()
    if args.pull:
        pull()
    if args.report:
        report()
    if not (args.pull or args.report):
        parser.print_help()


if __name__ == "__main__":
    main()
