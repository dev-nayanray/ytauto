"""The studio ambient engine: seamless loops, in-key melodies, nature layers, constant-gain loudness."""
from __future__ import annotations

import wave
from pathlib import Path

import numpy as np
import pytest

from meditation import director, music, settings as ms
from meditation.themes import THEMES


def _read(path: Path) -> tuple[int, np.ndarray]:
    with wave.open(str(path)) as w:
        sr, n = w.getframerate(), w.getnframes()
        a = np.frombuffer(w.readframes(n), dtype=np.int16).reshape(-1, 2).astype(np.float64)
    return sr, a


def _step(a: np.ndarray, at: int) -> float:
    """Size of the jump between samples *at* - 1 and *at*, in multiples of the typical sample step."""
    return abs(a[at, 0] - a[at - 1, 0]) / (np.abs(np.diff(a[:, 0])).mean() + 1e-9)


def _write_wav(path: Path, seconds: float = 16.0, freq: float = 220.0) -> Path:
    sr = 44100
    t = np.arange(int(seconds * sr)) / sr
    sig = (np.sin(2 * np.pi * freq * t) * 0.3 * 32767).astype(np.int16)
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(np.stack([sig, sig], axis=1).tobytes())
    return path


def test_long_video_gets_three_different_loops_joined_without_a_seam(tmp_path):
    joined, single = tmp_path / "joined.wav", tmp_path / "single.wav"
    music.generate_ambient_loop(THEMES["deep_sleep"], joined, loop_s=12, seed=3, variations=3)
    music.generate_ambient_loop(THEMES["deep_sleep"], single, loop_s=12, seed=3)
    sr, a = _read(joined)
    _, b = _read(single)
    blend = int(1.5 * sr)                                     # loops are joined with 1.5 s cross-fades
    assert abs(len(a) / sr - 3 * (12 - 1.5)) < 0.01
    assert np.allclose(a[2 * sr:3 * sr, 0], b[2 * sr:3 * sr, 0], atol=2)   # first loop kept, same place…
    assert not np.allclose(a[2 * sr:3 * sr, 0], a[int(10.5 * sr) + 2 * sr:int(10.5 * sr) + 3 * sr, 0], atol=200)
    for at in (1, blend, len(a) - 1):                         # start, a junction, end -> start
        assert _step(a, at) < 15, at


def test_nature_layers_follow_the_theme_and_its_stems():
    assert music.nature_layers(THEMES["rain_sleep"]) == {"rain": 0.7}
    assert music.nature_layers(THEMES["deep_sleep"]) == {"rain": 0.25, "wind": 0.22}
    assert music.nature_layers(THEMES["cozy_fireplace"]) == {"rain": 0.45, "wind": 0.08, "fire": 0.85}
    assert music.nature_layers(THEMES["heavy_rain_thunder"]) == {"rain": 0.8, "wind": 0.25, "thunder": 0.6}
    assert music.nature_layers(THEMES["forest_focus"]) == {"stream": 0.35, "wind": 0.1}   # birds are never faked


def test_soundtrack_has_body_and_air_instead_of_sub_bass(tmp_path):
    out = tmp_path / "loop.wav"
    music.generate_ambient_loop(THEMES["deep_sleep"], out, loop_s=20, seed=1)
    sr, a = _read(out)
    spec = np.abs(np.fft.rfft(a.mean(axis=1))) ** 2
    f = np.fft.rfftfreq(len(a), d=1.0 / sr)

    def share(lo: float, hi: float) -> float:
        return float(spec[(f >= lo) & (f < hi)].sum() / spec.sum())

    assert share(0, 100) < 0.05                               # the old engine kept most of its energy here
    assert 0.3 < share(150, 1200) < 0.9                       # the body of the music
    assert share(1000, 20000) > 0.03                          # audible on phone and laptop speakers
    assert a[:, 0].max() < 17000 and a[:, 0].min() > -17000   # leaves headroom for the loudness step


def test_pure_rain_keeps_the_instruments_out_and_its_dynamics(tmp_path):
    out = tmp_path / "rain.wav"
    music.generate_ambient_loop(THEMES["rain_sleep"], out, loop_s=20, seed=4, drone_level=0.0)
    sr, a = _read(out)
    peak, rms = float(np.abs(a).max()), float(np.sqrt(np.mean(a ** 2)))
    assert 12.0 < 20 * np.log10(peak / rms) < 20.0            # natural noise: not flattened by a limiter
    music.generate_ambient_loop(THEMES["rain_sleep"], tmp_path / "pad.wav", loop_s=20, seed=4, drone_level=1.0)
    assert not np.allclose(_read(tmp_path / "pad.wav")[1], a)


def test_chords_and_melody_notes_stay_in_the_key():
    for name in ("deep_sleep", "cozy_fireplace", "healing_frequency", "scenic_4k", "tibetan_bowls"):
        harm = music._harmony(THEMES[name], 200.0, np.random.default_rng(5))
        for chord in harm["chords"]:
            root = min(chord["freqs"])
            for f in chord["freqs"]:
                assert round(12 * np.log2(f / root)) in (0, 5, 7, 12, 14, 15, 16, 17), (name, f)
        for t, f, _vel in music._lead_notes(harm, "piano", 200.0, np.random.default_rng(6)):
            semitones = round(12 * np.log2(f / harm["lead_root"]))
            assert semitones % 12 in harm["scale"], (name, f)          # pentatonic: every note fits every chord
            assert 0.0 <= t < 260.0


def test_loudness_options_are_measured_from_the_loop(tmp_path):
    out = tmp_path / "loop.wav"
    music.generate_ambient_loop(THEMES["night_sky"], out, loop_s=20, seed=2)
    opts = music._linear_loudnorm(out, -20.0)
    assert "linear=true" in opts and "measured_I=" in opts
    assert music._linear_loudnorm(tmp_path / "missing.wav", -20.0) == ""
    assert music._linear_loudnorm(tmp_path / "junk.wav", -20.0) == ""


def test_real_field_recordings_replace_the_synthetic_nature_layers(tmp_path, monkeypatch):
    class Stop(Exception):
        pass

    seen: dict = {}

    def spy(theme, dest, **kwargs):
        seen.update(theme=theme, kwargs=kwargs)
        raise Stop()

    monkeypatch.setattr(music, "generate_ambient_loop", spy)
    s = ms.MeditationSettings()
    s.music_dir = str(tmp_path / "music")
    s.sfx_dir = str(tmp_path / "sfx")
    _write_wav(tmp_path / "sfx" / "rain_window" / "real_rain.wav", seconds=16.0, freq=140.0)
    with pytest.raises(Stop):
        music.build_soundtrack(THEMES["cozy_fireplace"], 30.0, tmp_path / "work", s, "med_real_stems")
    assert seen["theme"]["textures"] == {} and seen["theme"]["sfx_stems"] == []
    assert seen["kwargs"]["melody"] is False                 # only the pad bed plays under a real layer
    assert seen["kwargs"]["variations"] == 1


def test_grounding_names_the_instruments_a_theme_really_plays(tmp_path):
    s = ms.MeditationSettings()
    s.music_dir = str(tmp_path / "music")
    s.sfx_dir = str(tmp_path / "sfx")
    assets, txt = director._audio_grounding(s, THEMES["deep_sleep"])
    assert assets["built_in_instruments"] == ["soft felt piano", "warm ambient pads"]
    assert "soft felt piano" in txt and assets["nature_layers"] == ["rain", "soft wind"]
    assets, txt = director._audio_grounding(s, THEMES["heavy_rain_thunder"])
    assert assets["built_in_instruments"] == [] and "distant thunder" in txt
    assets, _ = director._audio_grounding(s, THEMES["waterfall_stream"])
    assert "crackling fireplace" not in assets["nature_layers"] and assets["nature_layers"] == ["stream water"]
