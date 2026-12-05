"""Deterministic local visual feature extraction using FFmpeg + NumPy (optional OpenCV/YuNet).

Streams low-resolution (320x180) frames at 1 fps via FFmpeg rawvideo pipe with
O(1) frame memory, extracting:
- Frame-to-frame motion energy (percentile-normalized)
- Coarse RGB histogram scene-change detection & cut timestamps
- Local visual change density & shot stability
- Optional YuNet face presence when OpenCV + YuNet ONNX are available (gracefully
  degrades without crashing or fabricating zeros when absent).
"""
import subprocess
from pathlib import Path

import numpy as np

from config import FFMPEG, YUNET
from proc import Job

SAMPLE_FPS = 1.0
FRAME_W = 320
FRAME_H = 180
CUT_HIST_DIST = 0.55
CUT_PIXEL_DIFF = 0.18


def _rgb_hist(frame_rgb: np.ndarray) -> np.ndarray:
    """Fast 64-bin (4x4x4) normalized RGB color histogram using pure NumPy."""
    q = (frame_rgb >> 6).astype(np.int32)
    idx = (q[:, :, 0] << 4) | (q[:, :, 1] << 2) | q[:, :, 2]
    hist = np.bincount(idx.ravel(), minlength=64).astype(np.float32)
    total = float(hist.sum())
    return hist / total if total > 0 else hist


def _try_yunet():
    """Return (cv2_module, FaceDetectorYN) if OpenCV + YuNet model exist, else (None, None)."""
    if not YUNET.exists():
        return None, None
    try:
        import cv2
        det = cv2.FaceDetectorYN.create(str(YUNET), "", (FRAME_W, FRAME_H), 0.70, 0.3, 20)
        return cv2, det
    except Exception:  # noqa: BLE001
        return None, None


def analyze_visual(
    src: Path | str,
    duration_s: float,
    job: Job,
    fps: float = SAMPLE_FPS,
    enable_face: bool = True,
    on_progress=None,
) -> dict:
    """Stream-analyze visual motion, scene cuts, stability, and optional face presence."""
    src_path = Path(src)
    if duration_s <= 0 or not src_path.is_file():
        return {
            "available": False,
            "reason": "invalid_media",
            "fps": fps,
            "frames": 0,
            "times": [],
            "motion": [],
            "scene_cuts": [],
            "cut_density": [],
            "stability": [],
            "face_available": False,
            "face_presence": [],
            "warnings": ["Visual analysis skipped: media unavailable."],
        }

    warnings: list[str] = []
    cv2_mod, yunet = _try_yunet() if enable_face else (None, None)
    face_available = yunet is not None
    if enable_face and not face_available:
        warnings.append("OpenCV/YuNet unavailable; face_presence signal excluded from scoring.")

    args = [
        str(FFMPEG), "-hide_banner", "-loglevel", "error",
        "-i", str(src_path), "-an",
        "-vf", f"fps={fps},scale={FRAME_W}:{FRAME_H},setsar=1",
        "-f", "rawvideo", "-pix_fmt", "rgb24", "-",
    ]
    p = job.spawn(args, stderr=subprocess.DEVNULL)
    frame_bytes = FRAME_W * FRAME_H * 3

    times: list[float] = []
    raw_motion: list[float] = []
    cut_flags: list[int] = []
    scene_cuts: list[float] = []
    face_scores: list[float] = []

    prev_frame: np.ndarray | None = None
    prev_hist: np.ndarray | None = None
    idx = 0

    try:
        while True:
            if job.cancelled.is_set():
                break
            buf = p.stdout.read(frame_bytes)
            if len(buf) < frame_bytes:
                break
            t = round(idx / fps, 3)
            frame = np.frombuffer(buf, dtype=np.uint8).reshape(FRAME_H, FRAME_W, 3)
            hist = _rgb_hist(frame)

            if prev_frame is None:
                diff = 0.0
                is_cut = 0
            else:
                diff = float(np.mean(np.abs(frame.astype(np.int16) - prev_frame.astype(np.int16)))) / 255.0
                hdist = float(np.sum(np.abs(hist - prev_hist)))  # 0..2
                is_cut = 1 if (hdist >= CUT_HIST_DIST or diff >= CUT_PIXEL_DIFF) else 0
                if is_cut:
                    scene_cuts.append(t)

            times.append(t)
            raw_motion.append(diff)
            cut_flags.append(is_cut)

            if face_available:
                bgr = cv2_mod.cvtColor(frame, cv2_mod.COLOR_RGB2BGR)
                _, res = yunet.detect(bgr)
                if res is not None and len(res) > 0:
                    best_sc = max(float(r[14]) for r in res)
                    face_scores.append(round(min(1.0, best_sc), 4))
                else:
                    face_scores.append(0.0)

            prev_frame = frame
            prev_hist = hist
            idx += 1
            if on_progress and idx % max(1, int(round(fps * 5))) == 0:
                on_progress(min(0.98, t / max(duration_s, 0.1)))
    finally:
        if p.poll() is None:
            p.kill()
        p.stdout.close()
        p.wait()
    job.check()

    if not times:
        return {
            "available": False,
            "reason": "no_frames_decoded",
            "fps": fps,
            "frames": 0,
            "times": [],
            "motion": [],
            "scene_cuts": [],
            "cut_density": [],
            "stability": [],
            "face_available": False,
            "face_presence": [],
            "warnings": warnings + ["No video frames decoded."],
        }

    mot = np.array(raw_motion, dtype=np.float32)
    p95 = float(np.percentile(mot, 95)) if mot.size > 0 else 0.0
    motion_norm = np.clip(mot / max(0.05, p95), 0.0, 1.0)

    # Local cut density & shot stability over a ~5s sliding window
    win = max(3, int(round(5.0 * fps)))
    cuts_arr = np.array(cut_flags, dtype=np.float32)
    cut_density = np.zeros_like(motion_norm)
    stability = np.zeros_like(motion_norm)
    for i in range(len(times)):
        lo = max(0, i - win // 2)
        hi = min(len(times), i + win // 2 + 1)
        # 1-2 cuts in 5s = high engaging visual pace; normalize cap at 2 cuts / 5s
        cut_density[i] = min(1.0, float(np.sum(cuts_arr[lo:hi])) / 2.0)
        # Stability: penalize extreme jitter (very high variance) while allowing smooth motion
        std = float(np.std(motion_norm[lo:hi]))
        stability[i] = max(0.0, min(1.0, 1.0 - min(1.0, std * 1.4)))

    if on_progress:
        on_progress(1.0)

    return {
        "available": True,
        "reason": None,
        "fps": fps,
        "frames": len(times),
        "times": times,
        "motion": [round(float(x), 4) for x in motion_norm],
        "scene_cuts": scene_cuts,
        "cut_density": [round(float(x), 4) for x in cut_density],
        "stability": [round(float(x), 4) for x in stability],
        "face_available": face_available,
        "face_presence": face_scores if face_available else [],
        "warnings": warnings,
    }
