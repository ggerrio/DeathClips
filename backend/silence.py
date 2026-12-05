"""Reviewable Silence Detection & Removal for DEATH Clips.

Uses FFmpeg's silencedetect filter to locate speech pauses inside a clip,
returns them for explicit user review, and converts confirmed removals into
non-destructive clip `segments` while keeping video, audio, and subtitles in sync.
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

from config import FFMPEG

_SILENCE_START = re.compile(r"silence_start:\s*([0-9.]+)")
_SILENCE_END = re.compile(r"silence_end:\s*([0-9.]+)")


def detect_clip_silences(
    source_path: Path,
    clip_start: float,
    clip_end: float,
    noise_db: float = -35.0,
    min_silence_s: float = 0.6,
    padding_s: float = 0.08,
) -> dict:
    """Detect silence intervals within [clip_start, clip_end] without mutating the clip."""
    src = Path(source_path)
    if not src.is_file():
        raise FileNotFoundError(f"File video sumber tidak ditemukan: {src}")

    s0 = max(0.0, float(clip_start))
    e0 = max(s0 + 0.1, float(clip_end))
    dur = e0 - s0
    ndb = max(-60.0, min(-10.0, float(noise_db)))
    min_d = max(0.15, min(5.0, float(min_silence_s)))
    pad = max(0.0, min(0.3, float(padding_s)))

    cmd = [
        FFMPEG, "-hide_banner", "-ss", f"{s0:.3f}", "-t", f"{dur:.3f}",
        "-i", str(src), "-vn",
        "-af", f"silencedetect=noise={ndb:.1f}dB:d={min_d:.2f}",
        "-f", "null", "-",
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=45, check=False)
    stderr = res.stderr or ""

    intervals: list[dict] = []
    cur_start: float | None = None
    for line in stderr.splitlines():
        m1 = _SILENCE_START.search(line)
        if m1:
            cur_start = float(m1.group(1))
            continue
        m2 = _SILENCE_END.search(line)
        if m2 and cur_start is not None:
            end_rel = float(m2.group(1))
            if end_rel > cur_start:
                # Apply speech padding so cuts never clip consonant edges
                cut_s = round(s0 + cur_start + pad, 3)
                cut_e = round(min(e0, s0 + end_rel - pad), 3)
                if cut_e - cut_s >= 0.15:
                    intervals.append({
                        "start_s": cut_s,
                        "end_s": cut_e,
                        "rel_start_s": round(cut_s - s0, 3),
                        "rel_end_s": round(cut_e - s0, 3),
                        "duration_s": round(cut_e - cut_s, 3),
                    })
            cur_start = None

    if cur_start is not None and dur - cur_start >= min_d:
        cut_s = round(s0 + cur_start + pad, 3)
        cut_e = round(e0, 3)
        if cut_e - cut_s >= 0.15:
            intervals.append({
                "start_s": cut_s,
                "end_s": cut_e,
                "rel_start_s": round(cut_s - s0, 3),
                "rel_end_s": round(cut_e - s0, 3),
                "duration_s": round(cut_e - cut_s, 3),
            })

    total_removed = round(sum(x["duration_s"] for x in intervals), 3)
    return {
        "clip_start_s": s0,
        "clip_end_s": e0,
        "noise_db": ndb,
        "min_silence_s": min_d,
        "padding_s": pad,
        "silences": intervals,
        "total_silence_s": total_removed,
        "projected_duration_s": round(max(0.2, dur - total_removed), 3),
    }


def compute_keep_segments(clip_start: float, clip_end: float, remove_intervals: list[list[float] | dict]) -> list[list[float]]:
    """Subtract user-confirmed silence intervals from [clip_start, clip_end] into clean keep segments."""
    s0, e0 = float(clip_start), float(clip_end)
    cuts: list[tuple[float, float]] = []
    for item in (remove_intervals or []):
        if isinstance(item, dict):
            a, b = float(item["start_s"]), float(item["end_s"])
        elif isinstance(item, (list, tuple)) and len(item) >= 2:
            a, b = float(item[0]), float(item[1])
        else:
            continue
        a = max(s0, min(e0, a))
        b = max(s0, min(e0, b))
        if b - a >= 0.05:
            cuts.append((a, b))
    cuts.sort()

    # Merge overlapping cuts
    merged: list[tuple[float, float]] = []
    for a, b in cuts:
        if merged and a <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else:
            merged.append((a, b))

    keep: list[list[float]] = []
    cur = s0
    for a, b in merged:
        if a - cur >= 0.2:
            keep.append([round(cur, 3), round(a, 3)])
        cur = max(cur, b)
    if e0 - cur >= 0.2:
        keep.append([round(cur, 3), round(e0, 3)])

    if not keep:
        raise ValueError("Tidak ada segmen tersisa setelah menghapus semua jeda.")
    return keep
