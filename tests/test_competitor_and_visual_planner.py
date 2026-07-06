"""Unit tests for competitor.py's pure-logic helpers and visual_planner.py's segmentation."""
import competitor
import visual_planner as vp


def test_classify_title_formula_numbers():
    assert competitor.classify_title_formula("7 AI Tools That Save You Time") == "list_number"


def test_classify_title_formula_how_to():
    assert competitor.classify_title_formula("How to Use ChatGPT for Beginners") == "how_to"


def test_classify_title_formula_comparison():
    assert competitor.classify_title_formula("ChatGPT vs Claude — Which Wins?") == "comparison"


def test_classify_title_formula_case_study():
    assert competitor.classify_title_formula("I Tried Every AI Tool for 30 Days") == "case_study"


def test_classify_title_formula_warning():
    assert competitor.classify_title_formula("Stop Using ChatGPT Like This") == "warning"


def test_classify_title_formula_default_statement():
    assert competitor.classify_title_formula("A calm description of a tool") == "statement"


def test_compute_upload_frequency():
    uploads = [
        {"published_at": "2026-07-01T10:00:00Z"},
        {"published_at": "2026-07-03T10:00:00Z"},
        {"published_at": "2026-07-05T10:00:00Z"},
    ]
    freq = competitor.compute_upload_frequency(uploads)
    assert freq == 5.25


def test_compute_upload_frequency_needs_two_dates():
    assert competitor.compute_upload_frequency([{"published_at": "2026-07-01T10:00:00Z"}]) is None


def test_parse_iso_duration():
    assert competitor._parse_iso_duration("PT10M32S") == 632
    assert competitor._parse_iso_duration("PT1H2M3S") == 3723
    assert competitor._parse_iso_duration("") == 0


def test_split_into_segments_uses_visual_cues():
    script = (
        "[VISUAL: dramatic opening graphic]\n"
        "Ninety percent of people using ChatGPT are doing it wrong. Here is the fix.\n\n"
        "[VISUAL: hands typing on laptop]\n"
        "First, open ChatGPT and start a new conversation. Type your question clearly.\n"
    )
    segments = vp.split_into_segments(script)
    assert len(segments) == 2
    assert segments[0]["cue"] == "dramatic opening graphic"
    assert segments[0]["word_start"] == 0
    assert segments[1]["word_start"] == segments[0]["word_end"]


def test_split_into_segments_falls_back_to_paragraphs_without_cues():
    script = "First paragraph here with some words.\n\nSecond paragraph with more words."
    segments = vp.split_into_segments(script)
    assert len(segments) == 2
    assert segments[0]["cue"] == ""


def test_words_to_seconds_matches_wpm_config():
    from config import WORDS_PER_MINUTE
    assert vp._words_to_seconds(WORDS_PER_MINUTE) == 60.0
