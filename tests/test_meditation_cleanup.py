"""Working files of finished meditation videos are freed; previews, JSON and unfinished runs are kept."""
from meditation import pipeline


def _video(root, name, finished=True):
    d = root / name
    (d / "work" / "footage").mkdir(parents=True)
    (d / "work" / "cycle").mkdir()
    (d / "video.mp4").write_bytes(b"v" * 10)
    if finished:
        (d / "manifest.json").write_text("{}", encoding="utf-8")
    (d / "work" / "loop_footage_x.mp4").write_bytes(b"x" * 1000)
    (d / "work" / "footage" / "00_loop_3840x2160.mp4").write_bytes(b"x" * 500)
    (d / "work" / "footage" / "00_loop_3840x2160.jpg").write_bytes(b"j")
    (d / "work" / "footage" / "choices.json").write_text("{}", encoding="utf-8")
    (d / "work" / "music_stem.wav").write_bytes(b"w" * 200)
    (d / "work" / "cycle" / "chunk_00.mp4").write_bytes(b"c" * 300)
    return d


def test_clean_work_frees_media_and_keeps_previews(tmp_path):
    d = _video(tmp_path, "med_a")
    assert pipeline.clean_work(d) == 2000
    left = sorted(p.relative_to(d).as_posix() for p in d.rglob("*") if p.is_file())
    assert left == ["manifest.json", "video.mp4", "work/footage/00_loop_3840x2160.jpg", "work/footage/choices.json"]
    assert not (d / "work" / "cycle").exists()
    assert pipeline.clean_work(tmp_path / "missing") == 0


def test_only_finished_videos_are_swept(tmp_path):
    done = _video(tmp_path, "med_done")
    running = _video(tmp_path, "med_running", finished=False)
    current = _video(tmp_path, "med_current")
    assert pipeline.clean_finished_work(tmp_path, skip="med_current") == 2000
    assert not (done / "work" / "loop_footage_x.mp4").exists()
    assert (running / "work" / "loop_footage_x.mp4").exists()     # unfinished: may resume from its loop
    assert (current / "work" / "loop_footage_x.mp4").exists()
    assert pipeline.is_finished(done) and not pipeline.is_finished(running)
