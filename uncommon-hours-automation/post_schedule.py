"""post_schedule.py - your posting calendar

Spreads approved clips across the coming days at the times in
settings.posting.post_times, so you always know what goes out and when.

Works two ways:
  - Auto-posting ON : poster.py only posts a clip once its planned time arrives.
  - Auto-posting OFF: a 60-second daily habit. `today` lists what to publish,
    you post it by hand, then `done <id>` marks it posted.

Only clips that are approved AND transformed=1 can be planned (same gate as
poster.py - it queues through poster.queue_posts()).

Usage:
    python post_schedule.py plan              # schedule everything waiting
    python post_schedule.py plan --days 7     # only fill the next 7 days
    python post_schedule.py today             # what to post today
    python post_schedule.py next              # the single next post
    python post_schedule.py list              # the whole calendar
    python post_schedule.py done 12           # mark post #12 as posted by hand
    python post_schedule.py calendar -o calendar.md
"""
from __future__ import annotations

import argparse
from datetime import date, datetime, timedelta
from pathlib import Path

from config_loader import get_logger, get_settings
import db

log = get_logger("post_schedule")
FMT = "%Y-%m-%d %H:%M"


def plan_slots(count: int, post_times: list[str], per_day: int, start: datetime,
               taken: set[str] | None = None, days: int | None = None) -> list[str]:
    """Return up to `count` free 'YYYY-MM-DD HH:MM' slots after `start`.

    Uses the first `per_day` entries of `post_times` each day, skips slots that
    are in the past or already `taken`, and stops after `days` days if given.
    """
    times = sorted(post_times)[:max(1, per_day)]
    taken = taken or set()
    slots: list[str] = []
    day = 0
    while len(slots) < count and (days is None or day < days) and day < 3650:
        d = start.date() + timedelta(days=day)
        for t in times:
            hh, mm = (int(x) for x in t.split(":"))
            when = datetime(d.year, d.month, d.day, hh, mm)
            stamp = when.strftime(FMT)
            if when <= start or stamp in taken:
                continue
            slots.append(stamp)
            if len(slots) >= count:
                break
        day += 1
    return slots


def plan(days: int | None = None, now: datetime | None = None) -> int:
    """Queue eligible clips and give every unscheduled post a time slot.

    All platforms of one clip share a slot. Returns the number of clips planned.
    """
    import poster
    poster.queue_posts()

    posting = get_settings()["posting"]
    now = now or datetime.now()
    conn = db.connect()
    try:
        clip_ids = [r["clip_id"] for r in conn.execute(
            """SELECT clip_id, MIN(id) AS first FROM posts
               WHERE status = 'scheduled' AND scheduled_for IS NULL
               GROUP BY clip_id ORDER BY first""")]
        taken = {r["scheduled_for"] for r in conn.execute(
            "SELECT DISTINCT scheduled_for FROM posts WHERE scheduled_for IS NOT NULL")}
        slots = plan_slots(len(clip_ids), posting.get("post_times", ["18:00"]),
                           posting.get("posts_per_day", 3), now, taken, days)
        for clip_id, slot in zip(clip_ids, slots):
            conn.execute(
                """UPDATE posts SET scheduled_for = ?
                   WHERE clip_id = ? AND status = 'scheduled' AND scheduled_for IS NULL""",
                (slot, clip_id))
        conn.commit()
    finally:
        conn.close()
    left = len(clip_ids) - len(slots)
    log.info("Planned %d clip(s)%s.", len(slots),
             f"; {left} still waiting for a slot" if left else "")
    return len(slots)


def upcoming(day: date | None = None) -> list[dict]:
    """Scheduled, not-yet-posted posts in time order (optionally one day only)."""
    conn = db.connect()
    try:
        rows = [dict(r) for r in conn.execute(
            """SELECT p.id, p.clip_id, p.platform, p.scheduled_for, p.status,
                      c.hook_text, c.master_path, c.variant_paths
               FROM posts p JOIN clips c ON c.id = p.clip_id
               WHERE p.scheduled_for IS NOT NULL
               ORDER BY p.scheduled_for, p.id""")]
    finally:
        conn.close()
    if day is not None:
        rows = [r for r in rows if r["scheduled_for"].startswith(day.isoformat())]
    return rows


def mark_done(post_id: int, now: datetime | None = None) -> bool:
    """Mark a post as published by hand. The clip flips to 'posted' once every
    one of its posts is done."""
    stamp = (now or datetime.now()).isoformat(timespec="seconds")
    conn = db.connect()
    try:
        row = conn.execute("SELECT clip_id FROM posts WHERE id = ?", (post_id,)).fetchone()
        if not row:
            return False
        conn.execute("UPDATE posts SET status = 'posted', posted_at = ? WHERE id = ?",
                     (stamp, post_id))
        open_left = conn.execute(
            "SELECT COUNT(*) AS n FROM posts WHERE clip_id = ? AND status != 'posted'",
            (row["clip_id"],)).fetchone()["n"]
        if open_left == 0:
            conn.execute("UPDATE clips SET status = 'posted' WHERE id = ?", (row["clip_id"],))
        conn.commit()
        return True
    finally:
        conn.close()


def calendar_markdown(rows: list[dict]) -> str:
    lines = ["# Posting Calendar", ""]
    if not rows:
        lines.append("_Nothing scheduled yet. Run `python post_schedule.py plan` first._")
        return "\n".join(lines) + "\n"
    current = None
    for r in rows:
        day, clock = r["scheduled_for"].split(" ")
        if day != current:
            if current is not None:
                lines.append("")
            lines.append(f"## {day}")
            lines.append("")
            current = day
        mark = "x" if r["status"] == "posted" else " "
        hook = f" - {r['hook_text']}" if r["hook_text"] else ""
        lines.append(f"- [{mark}] {clock} {r['platform']} (post #{r['id']}, clip {r['clip_id']}){hook}")
    return "\n".join(lines) + "\n"


def _print_rows(rows: list[dict]) -> None:
    for r in rows:
        hook = (r["hook_text"] or "")[:50]
        print(f"  #{r['id']:<4} [{r['status']:^9}] {r['scheduled_for']}  "
              f"{r['platform']:<7} clip {r['clip_id']:<4} {hook}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Plan approved clips into a posting calendar.")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("plan", help="give every waiting clip a time slot")
    p.add_argument("--days", type=int, help="only fill this many days ahead")
    sub.add_parser("today", help="what to post today")
    sub.add_parser("next", help="the single next post")
    sub.add_parser("list", help="the whole calendar")
    d = sub.add_parser("done", help="mark a post as posted by hand")
    d.add_argument("id", type=int)
    c = sub.add_parser("calendar", help="export a markdown calendar")
    c.add_argument("-o", "--out", help="write to a file instead of the screen")
    args = parser.parse_args()

    db.init_db()
    if args.cmd == "plan":
        print(f"Planned {plan(args.days)} clip(s). See them with: python post_schedule.py list")
    elif args.cmd == "today":
        rows = [r for r in upcoming(date.today()) if r["status"] == "scheduled"]
        if rows:
            print(f"POST THESE TODAY ({date.today().isoformat()}):")
            _print_rows(rows)
            print("After posting each one by hand: python post_schedule.py done <id>")
        else:
            print("Nothing scheduled for today.")
    elif args.cmd == "next":
        rows = [r for r in upcoming() if r["status"] == "scheduled"]
        if rows:
            print("NEXT UP:")
            _print_rows(rows[:1])
        else:
            print("No scheduled posts. Run: python post_schedule.py plan")
    elif args.cmd == "list":
        rows = upcoming()
        _print_rows(rows) if rows else print("Calendar is empty. Run: python post_schedule.py plan")
    elif args.cmd == "done":
        print(f"Marked post #{args.id} as posted." if mark_done(args.id)
              else f"No post with id {args.id}.")
    elif args.cmd == "calendar":
        text = calendar_markdown(upcoming())
        if args.out:
            Path(args.out).write_text(text, encoding="utf-8")
            print(f"Calendar written to {args.out}")
        else:
            print(text)


if __name__ == "__main__":
    main()
