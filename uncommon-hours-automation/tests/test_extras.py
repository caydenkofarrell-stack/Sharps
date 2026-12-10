"""Tests for loudness-based clip picking and the posting calendar.

Pure logic, no ffmpeg / network. Loudness tests skip when numpy is missing.
    python -m unittest discover -s tests -v
"""
import copy
import json
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import clip_selector
import db
import loudness
import post_schedule
from config_loader import get_settings

try:
    import numpy as np
except ImportError:
    np = None


@unittest.skipIf(np is None, "numpy not installed")
class TestLoudness(unittest.TestCase):
    def test_picks_the_loud_parts_without_overlap(self):
        level = np.full(480, -50.0)   # 120s of quiet at 0.25s hops
        level[160:192] = -5.0         # loud at 40-48s
        level[360:380] = -10.0        # loud at 90-95s
        got = loudness.pick_moments(level, count=2, length=15)
        self.assertEqual(len(got), 2)
        a, b = sorted(got, key=lambda m: m["start"])
        self.assertTrue(a["start"] <= 40 and a["end"] >= 48)
        self.assertTrue(b["start"] <= 90 and b["end"] >= 95)
        self.assertLessEqual(a["end"], b["start"])

    def test_short_video_returns_whole_thing(self):
        got = loudness.pick_moments(np.full(20, -20.0), count=3, length=30)
        self.assertEqual(got, [{"start": 0.0, "end": 5.0, "score": 1.0}])


class TestSelectionOrder(unittest.TestCase):
    """select_clips picks its method from settings and what is available."""

    def setUp(self):
        self.settings = copy.deepcopy(get_settings())
        self.loud = [{"start": 10.0, "end": 55.0, "length": 45.0, "score": 0.9}]
        self.transcript = [
            {"start": 0.0, "end": 12.0, "text": "the truth is most people never win."},
            {"start": 12.0, "end": 30.0, "text": "discipline is the secret to success."},
            {"start": 30.0, "end": 60.0, "text": "stop making excuses and focus."},
        ]

    def _select(self, transcript, strategy, loud):
        self.settings["processing"]["segment_strategy"] = strategy
        with mock.patch.object(loudness, "select", return_value=copy.deepcopy(loud)):
            return clip_selector.select_clips(transcript, 600.0, self.settings, video_path="v.mp4")

    def test_transcript_wins_by_default(self):
        _, method = self._select(self.transcript, "transcript", self.loud)
        self.assertEqual(method, "transcript")

    def test_no_transcript_falls_back_to_loudness(self):
        clips, method = self._select(None, "transcript", self.loud)
        self.assertEqual(method, "loudness")
        self.assertEqual(clips[0]["start"], 10.0)
        self.assertIsNone(clips[0]["hook"])

    def test_loudness_strategy_goes_first_and_keeps_transcript_text(self):
        clips, method = self._select(self.transcript, "loudness", self.loud)
        self.assertEqual(method, "loudness")
        self.assertIn("discipline", clips[0]["text"])
        self.assertTrue(clips[0]["hook"])

    def test_nothing_loud_falls_back_to_time(self):
        _, method = self._select(None, "transcript", [])
        self.assertEqual(method, "time")

    def test_no_video_path_still_works(self):
        _, method = clip_selector.select_clips(None, 600.0, self.settings)
        self.assertEqual(method, "time")


class TestPlanSlots(unittest.TestCase):
    def test_skips_past_and_taken_slots(self):
        start = datetime(2026, 1, 5, 12, 0)
        got = post_schedule.plan_slots(4, ["09:00", "13:00", "18:00"], 3, start,
                                       taken={"2026-01-05 18:00"})
        self.assertEqual(got, ["2026-01-05 13:00", "2026-01-06 09:00",
                               "2026-01-06 13:00", "2026-01-06 18:00"])

    def test_per_day_and_days_limits(self):
        start = datetime(2026, 1, 5, 0, 0)
        got = post_schedule.plan_slots(10, ["09:00", "13:00", "18:00"], 1, start, days=2)
        self.assertEqual(got, ["2026-01-05 09:00", "2026-01-06 09:00"])


class TestCalendar(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._orig = db.db_path
        db.db_path = lambda: Path(self.tmp.name) / "clips.db"
        db.init_db()
        conn = db.connect()
        conn.execute("INSERT INTO videos (id, title) VALUES ('v1', 'Test')")
        variants = json.dumps({"shorts": "a.mp4", "tiktok": "b.mp4"})
        for seq, (status, transformed) in enumerate(
                [("approved", 1), ("approved", 1), ("approved", 0), ("pending_review", 1)], 1):
            conn.execute(
                """INSERT INTO clips (video_id, seq, variant_paths, hook_text, status, transformed)
                   VALUES ('v1', ?, ?, ?, ?, ?)""",
                (seq, variants, f"hook {seq}", status, transformed))
        conn.commit()
        conn.close()

    def tearDown(self):
        db.db_path = self._orig
        self.tmp.cleanup()

    def test_plan_only_schedules_approved_transformed_clips(self):
        now = datetime(2026, 1, 5, 8, 0)
        self.assertEqual(post_schedule.plan(now=now), 2)
        rows = post_schedule.upcoming()
        self.assertEqual({r["clip_id"] for r in rows}, {1, 2})
        # both platforms of a clip share one slot; clips get different slots
        by_clip = {}
        for r in rows:
            by_clip.setdefault(r["clip_id"], set()).add(r["scheduled_for"])
        self.assertEqual(by_clip, {1: {"2026-01-05 09:00"}, 2: {"2026-01-05 13:00"}})
        # planning again changes nothing
        self.assertEqual(post_schedule.plan(now=now), 0)

    def test_done_marks_clip_posted_when_all_platforms_done(self):
        post_schedule.plan(now=datetime(2026, 1, 5, 8, 0))
        ids = [r["id"] for r in post_schedule.upcoming() if r["clip_id"] == 1]
        self.assertTrue(post_schedule.mark_done(ids[0]))
        conn = db.connect()
        status = lambda: conn.execute("SELECT status FROM clips WHERE id = 1").fetchone()["status"]
        self.assertEqual(status(), "approved")
        post_schedule.mark_done(ids[1])
        self.assertEqual(status(), "posted")
        conn.close()
        self.assertFalse(post_schedule.mark_done(9999))

    def test_calendar_markdown(self):
        post_schedule.plan(now=datetime(2026, 1, 5, 8, 0))
        text = post_schedule.calendar_markdown(post_schedule.upcoming())
        self.assertIn("## 2026-01-05", text)
        self.assertIn("09:00 shorts", text)
        self.assertIn("hook 1", text)


if __name__ == "__main__":
    unittest.main()
