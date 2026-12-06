"""The scene cycle: every second is encoded once when memory allows, in batches when it is short."""
import io
import os
import subprocess
import types

import pytest
from PIL import Image, ImageStat

from assemble import _ffmpeg
from config import FFMPEG_EXE
from meditation import render

SECONDS = 3.0


def _settings() -> types.SimpleNamespace:
    return types.SimpleNamespace(width=320, height=180, fps=8, crf=23, video_crf=23,
                                effective_maxrate_mbps=10.0)


def _clips(tmp_path, count: int) -> tuple[list, os.PathLike]:
    """*count* short clips, each its own grey level, standing in for the prepared scene loops."""
    fdir = tmp_path / "work" / "footage"
    fdir.mkdir(parents=True)
    clips = []
    for i in range(count):
        level = 0x20 + (0x18 * i) % 0xD8              # stays a valid 0-255 grey for any clip count
        path = fdir / f"{i:02d}_loop_320x180.mp4"
        _ffmpeg("-f", "lavfi", "-i", f"color=c=0x{level:02x}{level:02x}{level:02x}:s=320x180:r=8:d={SECONDS}",
                "-pix_fmt", "yuv420p", str(path))
        clips.append((path, SECONDS))
    return clips, tmp_path / "work"


def _level(path, at: float) -> float:
    """Mean brightness (0-255) of the frame at *at* seconds."""
    out = subprocess.run([FFMPEG_EXE, "-hide_banner", "-loglevel", "error", "-ss", f"{at}", "-i", str(path),
                          "-frames:v", "1", "-f", "image2pipe", "-vcodec", "ppm", "-"],
                         capture_output=True, check=True)
    return ImageStat.Stat(Image.open(io.BytesIO(out.stdout)).convert("L")).mean[0]


def _planned(count: int, xfade_s: float) -> float:
    """Length of the chain: clip 1, the rest cross-faded in, then clip 1 again to close the cycle."""
    length = SECONDS
    for _ in range(count - 1):
        length += SECONDS - xfade_s
    return length + xfade_s - xfade_s / 3.0        # the short closing entry limits its own cross-fade


def _spy(monkeypatch) -> list:
    """Record the size of every graph render._xfade_from_loops is asked to build."""
    sizes, real = [], render._xfade_from_loops

    def recording(plan, dest, s, xfade_s):
        sizes.append(len(plan))
        return real(plan, dest, s, xfade_s)

    monkeypatch.setattr(render, "_xfade_from_loops", recording)
    return sizes


def _check_cycle(path, work, length, count):
    assert abs(render.probe(path)["duration"] - _planned(count, 1.0)) < 0.3
    assert abs(length - _planned(count, 1.0)) < 1e-6
    assert not (work / "cycle").exists()
    first = 0x20                                   # the cycle opens and closes on the first clip
    assert abs(_level(path, 0.5) - first) < 6
    assert abs(_level(path, length - 0.3) - first) < 6
    assert abs(_level(path, length / 2) - first) > 10


def test_cycle_is_one_encoding_when_memory_allows(tmp_path, monkeypatch):
    clips, work = _clips(tmp_path, 9)
    dest = work / "loop.mp4"
    monkeypatch.setattr(render, "_free_memory_gb", lambda: 100.0)
    sizes = _spy(monkeypatch)
    length = render.build_scene_loop(clips, dest, work, _settings(), xfade_s=1.0)
    assert sizes == [10]                           # clip 1 from the fade point, clips 2-9, clip 1's opening
    _check_cycle(dest, work, length, 9)


@pytest.mark.parametrize(("count", "free_gb", "expected"), [
    (9, 1.0, [5, 5]),                             # too little for 8 at once
    (20, 1.0, [5, 5, 5, 6]),
    (12, 1.2, [8, 5]),                            # room for 8 per batch
])
def test_cycle_is_built_in_batches_when_memory_is_short(tmp_path, monkeypatch, count, free_gb, expected):
    clips, work = _clips(tmp_path, count)
    dest = work / "loop.mp4"
    monkeypatch.setattr(render, "_free_memory_gb", lambda: free_gb)
    sizes = _spy(monkeypatch)
    length = render.build_scene_loop(clips, dest, work, _settings(), xfade_s=1.0)
    assert sizes == expected and sum(sizes) == count + 1
    _check_cycle(dest, work, length, count)


def test_graph_memory_grows_with_the_clip_count_and_the_resolution():
    s = _settings()
    tiny = render._graph_memory_gb(21, s)
    s4k = types.SimpleNamespace(width=3840, height=2160)
    assert tiny < 1.6 < render._graph_memory_gb(21, s4k) < render._graph_memory_gb(41, s4k)
    assert render._graph_memory_gb(23, s4k) < 6.2   # measured: about 2.7 GB in use, plus headroom


def test_a_single_clip_is_the_cycle(tmp_path):
    clips, work = _clips(tmp_path, 1)
    dest = work / "loop.mp4"
    length = render.build_scene_loop(clips, dest, work, _settings())
    assert abs(length - SECONDS) < 0.1 and dest.exists()


# ── Bitrate caps ──────────────────────────────────────────────────────────────

def _maxrate(args: list) -> float:
    return float(args[args.index("-maxrate") + 1].rstrip("M"))


def test_encode_args_cap_the_bitrate_with_a_matching_buffer():
    s = _settings()
    args = render._encode_args(s)
    assert _maxrate(args) == 10.0 and args[args.index("-bufsize") + 1] == "20.0M"
    assert _maxrate(render._encode_args(s, rate_factor=0.65)) == 6.5


def test_every_reencode_in_mux_loop_is_capped(tmp_path, monkeypatch):
    calls = []
    import assemble
    monkeypatch.setattr(assemble, "_ffmpeg", lambda *a: calls.append(list(a)))
    monkeypatch.setattr(render, "probe", lambda p: {"duration": 30.0})
    ass = tmp_path / "subs.ass"
    ass.write_text("[Script Info]\n", encoding="utf-8")
    loop, sound = tmp_path / "loop.mp4", tmp_path / "sound.m4a"
    render.mux_loop(loop, sound, 600.0, tmp_path / "a.mp4", s=None, subtitles_ass=ass)
    render.mux_loop(loop, sound, 600.0, tmp_path / "b.mp4", s=_settings(), sleep_dim_minutes=5)
    render.mux_loop(loop, sound, 600.0, tmp_path / "c.mp4", s=_settings(), black_screen_after=5)
    encodes = [c for c in calls if "libx264" in c]
    assert len(encodes) == 5 and all("-maxrate" in c and "-bufsize" in c for c in encodes)
    copies = [c for c in calls if "libx264" not in c]
    assert copies and all("copy" in c for c in copies)            # everything else is a stream copy
