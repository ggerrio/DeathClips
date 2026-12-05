"""Deterministic local audio feature extraction using FFmpeg + NumPy.

Extracts bounded-memory 0.5s binned audio signals:
- Short-time RMS & dBFS energy curve
- Robust percentile-normalized energy (avoids raw loudness bias across genres)
- Sudden energy onset / delta spikes
- Adaptive silence / low-energy interval mask
- Windowed activity consistency

Gracefully degrades on audio-less or completely silent videos without crashing.
"""
import math
import subprocess
from pathlib import Path

import numpy as np

from config import FFMPEG
from proc import Job

SAMPLE_RATE = 16000
BIN_S = 0.5
CHUNK_S = 600.0  # 10-minute bounded chunks (~38.4 MB peak float32 RAM)


def _decode_chunk(src: Path, start_s: float, dur_s: float, job: Job) -> np.ndarray:
    args = [
        str(FFMPEG), "-hide_banner", "-loglevel", "error",
        "-ss", f"{start_s:.3f}", "-t", f"{dur_s:.3f}",
        "-i", str(src), "-map", "0:a:0", "-vn",
        "-ac", "1", "-ar", str(SAMPLE_RATE), "-f", "s16le", "-",
    ]
    p = job.spawn(args, stderr=subprocess.PIPE)
    try:
        stdout, stderr = p.communicate()
    finally:
        if p.poll() is None:
            p.kill()
            p.wait()
    job.check()
    if p.returncode != 0:
        err = (stderr or b"").decode("utf-8", "replace")[-300:].strip()
        raise RuntimeError(f"Audio analysis FFmpeg error: {err or f'exit {p.returncode}'}")
    if not stdout:
        return np.zeros(0, dtype=np.float32)
    return np.frombuffer(stdout, np.int16).astype(np.float32) / 32768.0


def analyze_audio(
    src: Path | str,
    duration_s: float,
    has_audio: bool,
    job: Job,
    bin_s: float = BIN_S,
    on_progress=None,
) -> dict:
    """Extract deterministic 0.5s-binned audio features across the full media file."""
    src_path = Path(src)
    if not has_audio or duration_s <= 0:
        return {
            "available": False,
            "reason": "no_audio",
            "bin_s": bin_s,
            "bins": 0,
            "times": [],
            "rms_db": [],
            "energy_norm": [],
            "delta_energy": [],
            "silence_mask": [],
            "consistency": [],
            "silence_ratio": 1.0,
        }

    samples_per_bin = max(1, int(round(SAMPLE_RATE * bin_s)))
    rms_list: list[float] = []
    pos = 0.0
    while pos < duration_s:
        job.check()
        dur = min(CHUNK_S, duration_s - pos)
        if dur < 0.05:
            break
        pcm = _decode_chunk(src_path, pos, dur, job)
        if pcm.size > 0:
            n_bins = max(1, int(math.ceil(pcm.size / samples_per_bin)))
            for bi in range(n_bins):
                seg = pcm[bi * samples_per_bin : (bi + 1) * samples_per_bin]
                if seg.size == 0:
                    continue
                rms_list.append(float(np.sqrt(np.mean(seg * seg))))
        del pcm
        pos += CHUNK_S
        if on_progress:
            on_progress(min(1.0, pos / max(duration_s, 0.1)))

    if not rms_list:
        return {
            "available": False,
            "reason": "empty_audio",
            "bin_s": bin_s,
            "bins": 0,
            "times": [],
            "rms_db": [],
            "energy_norm": [],
            "delta_energy": [],
            "silence_mask": [],
            "consistency": [],
            "silence_ratio": 1.0,
        }

    rms = np.array(rms_list, dtype=np.float32)
    rms_db = 20.0 * np.log10(np.maximum(rms, 1e-6))

    # Robust percentile normalization (prevents raw loudness bias)
    p10 = float(np.percentile(rms_db, 10))
    p95 = float(np.percentile(rms_db, 95))
    span = max(6.0, p95 - p10)
    energy_norm = np.clip((rms_db - p10) / span, 0.0, 1.0)

    # Adaptive silence threshold
    noise_floor = min(-22.0, max(-50.0, p10 + 4.0))
    silence_mask = (rms_db < noise_floor) | (rms < 0.003)

    # If the entire audio track is digital silence, report gracefully
    if bool(np.all(silence_mask)):
        n = len(rms_list)
        return {
            "available": False,
            "reason": "all_silent",
            "bin_s": bin_s,
            "bins": n,
            "times": [round(i * bin_s, 3) for i in range(n)],
            "rms_db": [round(float(x), 2) for x in rms_db],
            "energy_norm": [0.0] * n,
            "delta_energy": [0.0] * n,
            "silence_mask": [True] * n,
            "consistency": [0.0] * n,
            "silence_ratio": 1.0,
        }

    # Positive energy onset / dynamics
    raw_delta = np.zeros_like(energy_norm)
    if energy_norm.size > 1:
        raw_delta[1:] = np.maximum(0.0, energy_norm[1:] - energy_norm[:-1])
    d_p95 = float(np.percentile(raw_delta, 95)) if raw_delta.size > 0 else 0.0
    delta_energy = np.clip(raw_delta / max(0.15, d_p95), 0.0, 1.0)

    # Local activity consistency (6-bin = 3s sliding window)
    win = 6
    consistency = np.zeros_like(energy_norm)
    for i in range(energy_norm.size):
        lo = max(0, i - win // 2)
        hi = min(energy_norm.size, i + win // 2 + 1)
        active = 1.0 - float(np.mean(silence_mask[lo:hi]))
        std = float(np.std(energy_norm[lo:hi]))
        consistency[i] = max(0.0, min(1.0, active * (1.0 - min(1.0, std * 1.5))))

    n = len(rms_list)
    return {
        "available": True,
        "reason": None,
        "bin_s": bin_s,
        "bins": n,
        "times": [round(i * bin_s, 3) for i in range(n)],
        "rms_db": [round(float(x), 2) for x in rms_db],
        "energy_norm": [round(float(x), 4) for x in energy_norm],
        "delta_energy": [round(float(x), 4) for x in delta_energy],
        "silence_mask": [bool(x) for x in silence_mask],
        "consistency": [round(float(x), 4) for x in consistency],
        "silence_ratio": round(float(np.mean(silence_mask)), 4),
    }
