"""
3D parallax for real footage ("2.5D camera move").

A seamless loop filmed from a still camera is turned into a slow 3D camera move: a depth map of one
frame (Depth Anything V2 Small, Apache-2.0, runs on the CPU with onnxruntime, or torch when installed;
downloaded once into data/models/) says
what is near and what is far, and every frame is re-drawn so near things shift more than far things
while a virtual camera sways and breathes in and out. The camera path repeats exactly once over the
loop, so the loop stays seamless.

Only clips from a still camera get the effect (a moving camera already has real parallax, and a second
move on top would look wrong), and only clips whose picture has real depth (a flat sky or a wall gains
nothing). Nothing here can fail a video: on any problem the normal loop is kept.

Settings (MeditationSettings):
  parallax_3d        off | auto (still-camera clips with depth) | all (every clip with depth)
  parallax_strength  0.3-2.0, how far the camera moves (1.0 = gentle)
  parallax_max_clips the most clips per video that get it (it takes about 1-4 minutes per clip)
"""
from __future__ import annotations

import json
import logging
import math
import subprocess
from pathlib import Path

import numpy as np

logger = logging.getLogger(__name__)

MODEL = "depth-anything/Depth-Anything-V2-Small-hf"
ONNX_URL = "https://huggingface.co/onnx-community/depth-anything-v2-small/resolve/main/onnx/model.onnx"
INPUT = 518
_MEAN = np.array([0.485, 0.456, 0.406], np.float32)
_STD = np.array([0.229, 0.224, 0.225], np.float32)
MODES = ("off", "auto", "all")
SWAY = 0.010          # sideways camera travel at strength 1, as a share of the frame width
ZOOM = 0.025          # how far the camera breathes in at strength 1
MIN_DEPTH_STD = 0.12  # a picture flatter than this (normalised depth) gains nothing
STILL_PX = 0.8        # largest frame-to-frame drift (pixels at 320 wide) for a "still camera"

_pipe = None
_pipe_failed = False


# ── depth ──────────────────────────────────────────────────────────────────────

class _OnnxDepth:
    """Depth Anything V2 Small as ONNX (onnxruntime, about 100 MB, no torch needed)."""

    def __init__(self, path: Path):
        import onnxruntime as ort
        self.sess = ort.InferenceSession(str(path), providers=["CPUExecutionProvider"])
        self.input = self.sess.get_inputs()[0].name

    def __call__(self, frame: np.ndarray) -> np.ndarray:
        import cv2
        h, w = frame.shape[:2]
        scale = INPUT / min(h, w)                       # short side 518, both sides multiples of 14
        nh, nw = (max(14, round(h * scale / 14) * 14), max(14, round(w * scale / 14) * 14))
        x = cv2.resize(frame, (nw, nh), interpolation=cv2.INTER_CUBIC).astype(np.float32) / 255.0
        x = (x - _MEAN) / _STD
        out = self.sess.run(None, {self.input: x.transpose(2, 0, 1)[None]})[0]
        return np.squeeze(out).astype(np.float32)


class _TorchDepth:
    """The same model through transformers + torch (when those are installed)."""

    def __init__(self):
        from transformers import pipeline
        self.pipe = pipeline("depth-estimation", model=MODEL, device=-1)

    def __call__(self, frame: np.ndarray) -> np.ndarray:
        from PIL import Image
        out = self.pipe(Image.fromarray(frame))
        raw = out.get("predicted_depth")
        return np.asarray(out["depth"], np.float32) if raw is None else np.squeeze(raw.detach().cpu().numpy())


def model_file() -> Path:
    """Where the ONNX model is kept (downloaded once)."""
    return Path(__file__).resolve().parent.parent / "data" / "models" / "depth_anything_v2_small.onnx"


def _download_model(dest: Path) -> Path:
    import requests
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    logger.info("3D parallax: downloading the depth model (about 100 MB, once)…")
    with requests.get(ONNX_URL, stream=True, timeout=60) as r:
        r.raise_for_status()
        with open(part, "wb") as fh:
            for chunk in r.iter_content(1 << 20):
                fh.write(chunk)
    if part.stat().st_size < 10_000_000:
        part.unlink()
        raise RuntimeError("the downloaded depth model is incomplete")
    part.replace(dest)
    return dest


def depth_model():
    """The depth estimator (loaded once): ONNX first, else torch; None when neither can load."""
    global _pipe, _pipe_failed
    if _pipe is not None or _pipe_failed:
        return _pipe
    errors = []
    try:
        import onnxruntime  # noqa: F401
        path = model_file()
        _pipe = _OnnxDepth(path if path.exists() else _download_model(path))
        return _pipe
    except Exception as exc:
        errors.append(f"onnx: {type(exc).__name__}: {exc}")
    try:
        _pipe = _TorchDepth()
        return _pipe
    except Exception as exc:
        errors.append(f"torch: {type(exc).__name__}: {exc}")
    _pipe_failed = True
    logger.warning("3D parallax off for this run: depth model unavailable (" + "; ".join(errors)[:400] + ")")
    return None


def normalize_depth(raw: np.ndarray, width: int, height: int) -> np.ndarray:
    """Depth resized to the frame, smoothed (no tearing at edges), 0 = far .. 1 = near."""
    import cv2
    d = cv2.resize(np.asarray(raw, dtype=np.float32), (width, height), interpolation=cv2.INTER_CUBIC)
    k = max(3, int(min(width, height) * 0.02) | 1)
    d = cv2.GaussianBlur(d, (k, k), 0)
    lo, hi = np.percentile(d, 2), np.percentile(d, 98)
    if hi - lo < 1e-6:
        return np.zeros((height, width), np.float32)
    return np.clip((d - lo) / (hi - lo), 0.0, 1.0).astype(np.float32)


def depth_map(frame: np.ndarray) -> np.ndarray | None:
    """Normalised depth (1 = near) for an RGB frame, or None without the model."""
    pipe = depth_model()
    if pipe is None:
        return None
    h, w = frame.shape[:2]
    if max(w, h) > 1024:                                   # the model works at ~518 px anyway
        import cv2
        f = 1024 / max(w, h)
        frame = cv2.resize(frame, (round(w * f), round(h * f)), interpolation=cv2.INTER_AREA)
    try:
        raw = pipe(frame)
    except Exception as exc:
        logger.warning(f"3D parallax: depth estimate failed ({type(exc).__name__}: {exc})")
        return None
    return normalize_depth(raw, w, h)


# ── which clips ────────────────────────────────────────────────────────────────

def drift(a: np.ndarray, b: np.ndarray) -> float:
    """How far the whole picture moved between two grey frames (pixels)."""
    import cv2
    (dx, dy), _ = cv2.phaseCorrelate(np.float32(a), np.float32(b))
    return math.hypot(dx, dy)


def _grey_frames(path: Path, times: list[float], width: int = 320) -> list[np.ndarray]:
    from config import FFMPEG_EXE
    frames = []
    for t in times:
        proc = subprocess.run(
            [FFMPEG_EXE, "-v", "error", "-ss", f"{t:.2f}", "-i", str(path), "-frames:v", "1",
             "-vf", f"scale={width}:-2,format=gray", "-f", "rawvideo", "-pix_fmt", "gray", "-"],
            capture_output=True, timeout=60)
        raw = proc.stdout
        if len(raw) >= width * 2:
            h = len(raw) // width
            frames.append(np.frombuffer(raw[: width * h], np.uint8).reshape(h, width))
    return frames


def still_camera(path: Path, length: float) -> bool:
    """True when the clip was filmed from a still camera (tripod, no pan / drone move)."""
    pairs = []
    for share in (0.2, 0.5, 0.8):
        t = max(0.5, length * share)
        pairs.append((t, t + 1.0))
    moved = []
    for a_t, b_t in pairs:
        fr = _grey_frames(path, [a_t, b_t])
        if len(fr) == 2 and fr[0].shape == fr[1].shape:
            moved.append(drift(fr[0], fr[1]))
    return bool(moved) and max(moved) < STILL_PX


# ── the camera move ────────────────────────────────────────────────────────────

def camera(i: int, n: int, width: int, strength: float) -> tuple[float, float, float]:
    """(sideways px, vertical px, zoom) of frame *i* of *n*; frame n is exactly frame 0 again."""
    phase = 2 * math.pi * i / max(1, n)
    sway = SWAY * width * strength
    return sway * math.sin(phase), 0.3 * sway * math.sin(2 * phase), 1 + ZOOM * strength * (1 - math.cos(phase)) / 2


def margin(width: int, strength: float) -> float:
    """Base zoom that keeps the moved picture inside the frame (no stretched edges)."""
    reach = SWAY * width * strength * 1.15
    return 1.0 / max(0.5, 1.0 - 2.0 * reach / width)


class Warper:
    """Re-draws frames for a camera position, using one depth map."""

    def __init__(self, depth: np.ndarray, strength: float):
        h, w = depth.shape
        self.w, self.h = w, h
        self.strength = strength
        self.focus = float(np.percentile(depth, 35))   # the far-ish middle stays put, the near part moves
        self.par = (depth - self.focus).astype(np.float32)
        self.base = margin(w, strength)
        self.cx, self.cy = (w - 1) / 2.0, (h - 1) / 2.0
        xs, ys = np.meshgrid(np.arange(w, dtype=np.float32), np.arange(h, dtype=np.float32))
        self.gx, self.gy = xs - self.cx, ys - self.cy
        self.par_near = 1.0 + 0.5 * self.par              # near things grow a little more on the zoom

    def maps(self, dx: float, dy: float, zoom: float) -> tuple[np.ndarray, np.ndarray]:
        z = self.base * (1 + (zoom - 1) * self.par_near)
        mx = self.cx + self.gx / z - self.par * dx
        my = self.cy + self.gy / z - self.par * dy
        return mx.astype(np.float32), my.astype(np.float32)

    def frame(self, img: np.ndarray, i: int, n: int) -> np.ndarray:
        import cv2
        dx, dy, zoom = camera(i, n, self.w, self.strength)
        mx, my = self.maps(dx, dy, zoom)
        return cv2.remap(img, mx, my, interpolation=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT)


# ── render ─────────────────────────────────────────────────────────────────────

def _probe(path: Path) -> tuple[int, int, int]:
    """(width, height, frame count) of a video."""
    from config import FFPROBE_EXE
    out = subprocess.run([FFPROBE_EXE, "-v", "error", "-select_streams", "v:0", "-count_packets",
                          "-show_entries", "stream=width,height,nb_read_packets", "-of", "json", str(path)],
                         capture_output=True, text=True, timeout=300)
    st = (json.loads(out.stdout or "{}").get("streams") or [{}])[0]
    return int(st.get("width") or 0), int(st.get("height") or 0), int(st.get("nb_read_packets") or 0)


def render(loop: Path, dest: Path, depth: np.ndarray, s, strength: float, check_stop=None) -> None:
    """Write *loop* with the 3D camera move to *dest* (same size, frame rate and quality)."""
    from config import FFMPEG_EXE
    w, h, n = _probe(loop)
    if not (w and h and n):
        raise RuntimeError(f"cannot read {loop.name}")
    if depth.shape != (h, w):
        import cv2
        depth = cv2.resize(depth, (w, h), interpolation=cv2.INTER_LINEAR)
    warp = Warper(depth, strength)
    crf = str(getattr(s, "video_crf", 18))
    maxrate = float(getattr(s, "effective_maxrate_mbps", 12.0))
    fps = str(getattr(s, "fps", 30))
    dec = subprocess.Popen([FFMPEG_EXE, "-v", "error", "-i", str(loop), "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    enc = subprocess.Popen([FFMPEG_EXE, "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24",
                            "-s", f"{w}x{h}", "-r", fps, "-i", "-", "-an", "-c:v", "libx264", "-preset", "veryfast",
                            "-crf", crf, "-maxrate", f"{maxrate * 1.4:.1f}M", "-bufsize", f"{maxrate * 2.8:.1f}M",
                            "-pix_fmt", "yuv420p", str(dest)],
                           stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    size = w * h * 3
    i = 0
    try:
        while True:
            buf = dec.stdout.read(size)
            if len(buf) < size:
                break
            img = np.frombuffer(buf, np.uint8).reshape(h, w, 3)
            enc.stdin.write(warp.frame(img, i, n).tobytes())
            i += 1
            if check_stop and i % 120 == 0:
                check_stop()
        enc.stdin.close()
        err = enc.stderr.read().decode("utf-8", "replace")
        if enc.wait() != 0 or i < max(1, n - 2):
            raise RuntimeError(f"encode failed after {i}/{n} frames: {err[-300:]}")
    finally:
        for p in (dec, enc):
            if p.poll() is None:
                p.kill()
        dec.wait()


def middle_frame(path: Path) -> np.ndarray | None:
    from meditation.footage import clip_frame
    from PIL import Image  # noqa: F401  (clip_frame returns a PIL image)
    img = clip_frame(path, 0.5, 1024)
    return None if img is None else np.asarray(img.convert("RGB"))


def apply(loop: Path, s, length: float, check_stop=None, frame_source: Path | None = None) -> dict | None:
    """
    Give *loop* the 3D camera move in place when it suits the clip. Returns what was decided
    ({"applied": bool, "reason"/"strength"...}) or None when it was not tried (off, no model).
    Remembered next to the loop, so a resumed run does not redo it. Never raises (except a stop).
    """
    mode = str(getattr(s, "parallax_3d", "off") or "off")
    if mode not in ("auto", "all"):
        return None
    marker = loop.with_suffix(".3d.json")
    if marker.exists():
        try:
            return json.loads(marker.read_text(encoding="utf-8"))
        except ValueError:
            pass

    def note(info: dict) -> dict:
        try:
            marker.write_text(json.dumps(info), encoding="utf-8")
        except OSError:
            pass
        return info

    tmp = loop.with_name(f"{loop.stem}.3d.tmp{loop.suffix}")
    try:
        if mode == "auto" and not still_camera(frame_source or loop, length):
            return note({"applied": False, "reason": "camera moves"})
        frame = middle_frame(loop)
        if frame is None:
            return None
        depth = depth_map(frame)
        if depth is None:
            return None
        spread = float(depth.std())
        if spread < MIN_DEPTH_STD:
            return note({"applied": False, "reason": f"flat picture (depth spread {spread:.2f})"})
        strength = float(getattr(s, "parallax_strength", 1.0) or 1.0)
        render(loop, tmp, depth, s, strength, check_stop)
        tmp.replace(loop)
        logger.info(f"3D parallax added to {loop.name} (depth spread {spread:.2f})")
        return note({"applied": True, "strength": strength, "depth_spread": round(spread, 2)})
    except Exception as exc:
        if type(exc).__name__ in ("PipelineStopped", "StopRequested", "Cancelled"):
            raise
        logger.warning(f"3D parallax skipped for {loop.name} ({type(exc).__name__}: {exc})")
        return None
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def applied_count(fdir: Path) -> int:
    """How many loops in this video's footage folder already got the 3D move."""
    n = 0
    for m in fdir.glob("*.3d.json"):
        try:
            n += bool(json.loads(m.read_text(encoding="utf-8")).get("applied"))
        except (OSError, ValueError):
            pass
    return n
