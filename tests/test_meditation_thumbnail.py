"""Thumbnails built for click-through: hero choice, cinematic grade, title design."""
from __future__ import annotations

from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageStat

from meditation import thumbnail


def _frame(path: Path, background: tuple[int, int, int], moon: bool = True) -> Path:
    img = Image.new("RGB", (1920, 1080), background)
    if moon:
        ImageDraw.Draw(img).ellipse((700, 160, 1100, 560), fill=(232, 228, 212))
    img.save(path)
    return path


def test_title_keeps_three_words_and_drops_filler_words():
    assert thumbnail.title_lines("Deep Sleep Music") == [["DEEP", "SLEEP"]]
    assert thumbnail.title_lines("rain & piano") == [["RAIN", "&", "PIANO"]]
    assert thumbnail.title_lines("Northern Lights") == [["NORTHERN"], ["LIGHTS"]]
    assert thumbnail.title_lines("Heavy Rain Night Soundscape") == [["HEAVY"], ["RAIN", "NIGHT"]]
    assert thumbnail.title_lines("Ocean Waves 4K HDR Relaxation Film") == [["OCEAN"], ["WAVES", "RELAXATION"]]
    assert thumbnail.title_lines("Moonlit Beach: Deep Sleep") == [["MOONLIT"], ["BEACH", "SLEEP"]]
    assert thumbnail.title_lines("") == [["RELAX", "SLEEP"]]
    for label in ("A", "One Two Three Four Five Six", "432 Hz", "Cozy Cabin"):
        lines = thumbnail.title_lines(label)
        words = [w for line in lines for w in line]
        assert 1 <= len(lines) <= 2 and 1 <= len(words) <= 3 and all(w == w.upper() for w in words), (label, lines)


def test_the_approved_frame_next_to_a_still_is_a_hero_candidate_with_the_clip_score(tmp_path):
    still = _frame(tmp_path / "00_loop_1920x1080.jpg", (14, 20, 44))
    _frame(tmp_path / "00_loop_1920x1080.hero.jpg", (14, 20, 44))
    other = _frame(tmp_path / "01_loop_1920x1080.jpg", (60, 70, 90), moon=False)
    assert thumbnail.hero_candidates([still, other]) == [still, still.with_name("00_loop_1920x1080.hero.jpg"), other]
    scores = {"00_loop_1920x1080.jpg": 9.0}
    assert thumbnail.pick_cover([still, other], mood="night", scores=scores) == \
        still.with_name("00_loop_1920x1080.hero.jpg")        # the approved frame of the best clip
    hero = still.with_name("00_loop_1920x1080.hero.jpg")
    assert thumbnail.pick_cover([still, other], mood="night") == hero         # no scores: the richer frame wins,
    # and between two identical frames the approved one is used


def test_cinematic_grade_lifts_a_dark_frame_for_the_feed(tmp_path):
    raw = Image.open(_frame(tmp_path / "dark.jpg", (30, 36, 60))).convert("RGB")
    out = thumbnail.cinematic(raw, mood="night")
    before = ImageStat.Stat(raw.convert("L")).mean[0]
    after = ImageStat.Stat(out.convert("L")).mean[0]
    assert before < 55 and after > before + 25 and 70 < after < 130
    assert out.size == raw.size and np.asarray(out).min() >= 0


def test_text_goes_to_the_calmer_side_of_the_picture(tmp_path):
    img = Image.new("RGB", (1920, 1080), (30, 36, 60))
    draw = ImageDraw.Draw(img)
    for x in range(0, 960, 20):                               # a busy, mid-grey left half
        for y in range(0, 1080, 20):
            draw.rectangle([x, y, x + 10, y + 10], fill=(84, 84, 84))
    src = tmp_path / "busy.jpg"
    img.save(src)
    assert thumbnail._calmer_side(Image.open(src)) == "right"
    out = thumbnail.make_thumbnail([src], "Deep Sleep", "Fall asleep fast", tmp_path / "t.jpg",
                                   style="scenic_4k", mood="night", badge="8 HOURS • 4K")
    arr = np.asarray(Image.open(out).convert("RGB")).astype(int)
    bright = arr.mean(axis=2) > 205                          # the white title letters
    assert bright[150:, 950:].sum() > 4 * bright[150:, :330].sum()
    assert Image.open(out).size == (1280, 720) and out.stat().st_size < 2 * 1024 * 1024


def test_every_style_renders_the_badge_title_and_benefit_line(tmp_path):
    src = _frame(tmp_path / "hero.jpg", (40, 52, 96))
    for style in ("cozy_ambience", "scenic_4k", "deep_sleep", "quran"):
        out = thumbnail.make_thumbnail([src], "Winter Focus", "3 Hours Snowy Pine Forest", tmp_path / f"{style}.jpg",
                                       style=style, mood="night", badge="4K HDR • 3 HOURS")
        im = Image.open(out).convert("RGB")
        assert im.size == (1280, 720) and out.stat().st_size < 2 * 1024 * 1024
        top = np.asarray(im.crop((0, 0, 1280, 120))).astype(int).mean(axis=2)
        bottom = np.asarray(im.crop((0, 440, 1280, 720))).astype(int).mean(axis=2)
        assert top.max() > 235 and bottom.max() > 235, (style, "badge and title must be bright white somewhere")
        # the badge sits on a dark pill: there are dark pixels next to the bright ones in the top strip
        assert top.min() < 30
    classic = Image.open(thumbnail.make_thumbnail([src], "Rain & Piano", "music for deep sleep",
                                                  tmp_path / "classic.jpg")).convert("RGB")
    assert max(classic.crop((300, 250, 980, 400)).convert("L").getdata()) > 230


def test_without_a_still_the_thumbnail_still_renders(tmp_path):
    out = thumbnail.make_thumbnail([], "Deep Sleep", "Fall asleep fast", tmp_path / "t.jpg", style="deep_sleep")
    assert Image.open(out).size == (1280, 720)
