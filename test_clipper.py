import numpy as np
from clipper import pick_moments, build_ass


def test_picks_the_loud_parts_without_overlap():
    db = np.full(480, -50.0)          # 120s of quiet at 0.25s hops
    db[160:192] = -5.0                # loud at 40-48s
    db[360:380] = -10.0               # loud at 90-95s
    got = pick_moments(db, count=2, length=15)
    assert len(got) == 2
    a, b = sorted(got, key=lambda m: m["start"])
    assert a["start"] <= 40 and a["end"] >= 48
    assert b["start"] <= 90 and b["end"] >= 95
    assert a["end"] <= b["start"]


def test_short_video_returns_whole_thing():
    got = pick_moments(np.full(20, -20.0), count=3, length=30)
    assert got == [{"start": 0.0, "end": 5.0, "score": 1.0}]


def test_captions_group_words_and_include_title():
    words = [{"word": w, "start": i * 0.4, "end": i * 0.4 + 0.3}
             for i, w in enumerate("get up and go to work".split())]
    ass = build_ass(words, "watch this", 5)
    assert "WATCH THIS" in ass
    assert "GET UP AND" in ass
    assert ass.count("Dialogue:") == 3
