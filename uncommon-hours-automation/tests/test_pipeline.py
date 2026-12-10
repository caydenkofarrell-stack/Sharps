"""Test suite for the Uncommon Hours clip engine.

Pure-Python logic only (no ffmpeg / network), so it runs anywhere:
    python -m unittest discover -s tests -v
    python tests/test_pipeline.py
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import captions
import clip_selector
import db
import transcript
from config_loader import get_settings


def make_transcript():
    scripts = [
        "the truth is most people never achieve success because they lack discipline.",
        "um so anyway lets talk about the weather it is quite nice outside today.",
        "here is the biggest mistake you can make with your money and your mindset.",
        "stop making excuses. never quit. the secret to greatness is consistent habits.",
        "and uh yeah that is pretty much it for the basic stuff you know.",
        "why do most people fail? because they fear the hard choices that build power.",
    ]
    segs, t = [], 0.0
    for i in range(60):
        segs.append({"start": round(t, 2), "end": round(t + 4.5, 2), "text": scripts[i % len(scripts)]})
        t += 4.5
    return segs, t


class TestTranscript(unittest.TestCase):
    def test_vtt_dedup(self):
        vtt = (
            "WEBVTT\n\n"
            "00:00:00.000 --> 00:00:02.000\nthe truth is most people\n\n"
            "00:00:02.000 --> 00:00:04.500\nthe truth is most people never start\n\n"
            "00:00:04.500 --> 00:00:07.000\nbecause they are afraid\n"
        )
        segs = transcript.parse_vtt(vtt)
        self.assertEqual(len(segs), 3)
        self.assertEqual(segs[1]["text"], "never start")  # rolling dupe trimmed
        self.assertAlmostEqual(segs[2]["start"], 4.5)

    def test_vtt_inline_tags_stripped(self):
        vtt = ("WEBVTT\n\n00:00:01.000 --> 00:00:03.000\n"
               "<00:00:01.000><c> hello</c> <00:00:02.000><c> world</c>\n")
        segs = transcript.parse_vtt(vtt)
        self.assertEqual(segs[0]["text"], "hello world")


class TestSelector(unittest.TestCase):
    def setUp(self):
        self.settings = get_settings()

    def test_transcript_selection_nonoverlapping(self):
        segs, dur = make_transcript()
        clips, method = clip_selector.select_clips(segs, dur, self.settings)
        self.assertEqual(method, "transcript")
        self.assertGreaterEqual(len(clips), 1)
        for a, b in zip(clips, clips[1:]):
            self.assertLessEqual(a["end"], b["start"], "clips must not overlap")
        for c in clips:
            self.assertGreaterEqual(c["length"], self.settings["processing"]["clip_length_seconds"]["min"])

    def test_hook_scores_higher_than_filler(self):
        s = self.settings
        hook = clip_selector.score_window(
            "the truth is most people never achieve success because of fear.", 45, s)
        filler = clip_selector.score_window(
            "um so anyway the weather is nice today outside i think probably.", 45, s)
        self.assertGreater(hook, filler)

    def test_fallback_to_time(self):
        clips, method = clip_selector.select_clips(None, 300, self.settings)
        self.assertEqual(method, "time")
        self.assertGreater(len(clips), 0)

    def test_suggest_title_prefers_hook(self):
        title = clip_selector.suggest_title(
            "you know. the truth is most people never start because of fear.")
        self.assertTrue(title.lower().startswith("the truth is"))

    def test_suggest_title_trims(self):
        long = "here is a very long sentence that just keeps going and going well past sixty chars for sure."
        self.assertLessEqual(len(clip_selector.suggest_title(long)), 61)


class TestCaptions(unittest.TestCase):
    def setUp(self):
        self.settings = get_settings()

    def test_ass_color_bgr(self):
        # white -> BGR order, yellow #F5C518 -> &H0018C5F5
        self.assertEqual(captions._ass_color("#FFFFFF"), "&H00FFFFFF")
        self.assertEqual(captions._ass_color("#F5C518"), "&H0018C5F5")

    def test_build_ass(self):
        segs, _ = make_transcript()
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "c.ass"
            p = captions.build_ass(segs, 0.0, 45.0, self.settings, out)
            self.assertIsNotNone(p)
            text = p.read_text()
            self.assertIn("[Events]", text)
            dialogue = [l for l in text.splitlines() if l.startswith("Dialogue")]
            self.assertGreater(len(dialogue), 0)
            # times are relative to clip start (first cue near 0)
            self.assertIn("0:00:00", dialogue[0])

    def test_build_ass_empty_when_no_overlap(self):
        segs = [{"start": 100.0, "end": 104.0, "text": "later words"}]
        with tempfile.TemporaryDirectory() as d:
            p = captions.build_ass(segs, 0.0, 45.0, self.settings, Path(d) / "c.ass")
            self.assertIsNone(p)


class TestDB(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._orig = db.db_path
        db.db_path = lambda: Path(self.tmp.name) / "clips.db"

    def tearDown(self):
        db.db_path = self._orig
        self.tmp.cleanup()

    def test_init_creates_tables(self):
        db.init_db()
        conn = db.connect()
        try:
            tables = {r["name"] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
        finally:
            conn.close()
        for t in ("videos", "clips", "decisions", "posts", "performance", "sources"):
            self.assertIn(t, tables)

    def test_migration_adds_columns_and_keeps_data(self):
        import sqlite3
        path = db.db_path()
        conn = sqlite3.connect(path)
        conn.execute("CREATE TABLE videos (id TEXT PRIMARY KEY, source_id TEXT, title TEXT, status TEXT)")
        conn.execute("CREATE TABLE clips (id INTEGER PRIMARY KEY, video_id TEXT, status TEXT)")
        conn.execute("INSERT INTO videos VALUES ('v1','s1','Old','downloaded')")
        conn.commit()
        conn.close()

        db.init_db()  # runs migration
        conn = db.connect()
        try:
            cols = {r["name"] for r in conn.execute("PRAGMA table_info(videos)")}
            row = dict(conn.execute("SELECT * FROM videos WHERE id='v1'").fetchone())
        finally:
            conn.close()
        self.assertIn("transcript_path", cols)
        self.assertIn("source_type", cols)
        self.assertEqual(row["title"], "Old")  # data preserved


class TestLearning(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._orig = db.db_path
        db.db_path = lambda: Path(self.tmp.name) / "clips.db"
        db.init_db()
        import importlib
        import learning_agent
        self.la = importlib.reload(learning_agent)

    def tearDown(self):
        db.db_path = self._orig
        self.tmp.cleanup()

    def test_empty_profile_untrusted(self):
        prof = self.la.build_profile()
        self.assertEqual(prof["total_decisions"], 0)
        self.assertFalse(prof["trusted"])

    def test_score_uses_select_score(self):
        prof = self.la.build_profile()
        high = self.la.score_clip({"select_score": 1.3, "length_seconds": 45}, prof)
        low = self.la.score_clip({"select_score": 0.1, "length_seconds": 45}, prof)
        self.assertGreater(high, low)


class TestRecut(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._orig = db.db_path
        db.db_path = lambda: Path(self.tmp.name) / "clips.db"
        db.init_db()

    def tearDown(self):
        db.db_path = self._orig
        self.tmp.cleanup()

    def test_recut_missing_clip(self):
        import processor
        res = processor.recut_clip(999)
        self.assertFalse(res["ok"])
        self.assertEqual(res["error"], "clip not found")

    def test_recut_source_missing(self):
        import processor
        conn = db.connect()
        try:
            conn.execute("INSERT INTO videos (id, file_path, status) VALUES ('v1','/no/such.mp4','processed')")
            conn.execute("INSERT INTO clips (video_id, seq, start_seconds, end_seconds, master_path) "
                         "VALUES ('v1',1,0,45,'/tmp/m.mp4')")
            conn.commit()
        finally:
            conn.close()
        res = processor.recut_clip(1)
        self.assertFalse(res["ok"])
        self.assertEqual(res["error"], "source video missing")


class TestFilterGraph(unittest.TestCase):
    """Structural checks on the ffmpeg filter_complex graph (can't run ffmpeg
    here, so we verify the labels chain correctly for every toggle combo)."""

    def _labels(self, chain):
        import re
        # leading [x][y] inputs, trailing [z] outputs of one filter chain
        ins = re.findall(r"^(?:\[[^\]]+\])+", chain)
        outs = re.findall(r"(?:\[[^\]]+\])+$", chain)
        grab = lambda s: re.findall(r"\[([^\]]+)\]", s[0]) if s else []
        return grab(ins), grab(outs)

    def _validate(self, settings, ass):
        import processor
        graph, out_label = processor._vertical_filter(settings, "Hook", ass_path=ass)
        produced, consumed = set(), set()
        for chain in graph.split(";"):
            ins, outs = self._labels(chain)
            consumed.update(ins)
            produced.update(outs)
        final = out_label.strip("[]")
        # the returned output label must be produced by the graph
        self.assertIn(final, produced, f"output {final} not produced: {graph}")
        # every consumed label is either the source or produced upstream
        for c in consumed:
            self.assertTrue(c == "0:v" or c in produced, f"dangling input [{c}]: {graph}")
        # the final label is not consumed again (it's the terminal output)
        self.assertNotIn(final, consumed, f"terminal {final} re-consumed: {graph}")

    def test_all_toggle_combos(self):
        base = get_settings()
        for style in ("blurred_background", "pad"):
            for watermark in (True, False):
                for ass in (Path("x.ass"), None):
                    s = json.loads(json.dumps(base))  # deep copy
                    s["processing"]["vertical_style"] = style
                    s["processing"]["add_watermark"] = watermark
                    s["processing"]["add_text_overlay"] = False
                    with self.subTest(style=style, watermark=watermark, ass=bool(ass)):
                        self._validate(s, ass)


if __name__ == "__main__":
    unittest.main(verbosity=2)
