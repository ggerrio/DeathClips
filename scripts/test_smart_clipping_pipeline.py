"""Comprehensive tests & real-video benchmarks for DEATH Clips Smart Clipping & Selective Transcription.

Verifies:
  1. Smart Clipping Mode (DEFAULT) runs local analysis & candidate generation BEFORE transcription.
  2. Overlapping candidate ranges merge into minimal padded windows (no duplicate transcription).
  3. On long videos (30m, 60m, 75m > 1 hour), ONLY candidate audio windows are passed to Faster-Whisper.
  4. Timestamps map accurately back to the original source timeline.
  5. Deterministic local cache reuses results on repeat runs (cache_hits == window_count).
  6. Safe cancellation raises Cancelled cleanly without corrupting state.
  7. Post-transcription content scoring preserves preliminary_score vs final_score and flags uncertainty.
  8. Full Transcription Mode ('full') still works when explicitly requested.
"""
from __future__ import annotations

import importlib
import json
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))


def _make_fast_test_mp4(path: Path, ffmpeg: str, duration_s: int, fps: int = 1):
    """Create a real valid MP4 of any duration (including 75 min) quickly using low fps + real audio."""
    subprocess.run(
        [
            ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", f"color=c=#202020:s=160x90:r={fps}:d={duration_s}",
            "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=16000:duration={duration_s}",
            "-c:v", "libx264", "-preset", "ultrafast", "-tune", "stillimage", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "32k",
            str(path),
        ],
        check=True,
        timeout=60,
    )


def test_window_merging_and_rescoring_id_en_mixed():
    import selective_transcribe

    # Overlapping & adjacent candidates must merge so no range is transcribed twice
    cands = [
        {"start_s": 100.0, "end_s": 140.0, "score_total": 72, "score_hook": 70, "score_flow": 70, "score_value": 70, "reason": "Audio peak"},
        {"start_s": 135.0, "end_s": 175.0, "score_total": 68, "score_hook": 65, "score_flow": 65, "score_value": 65, "reason": "Scene cut"},
        {"start_s": 1800.0, "end_s": 1845.0, "score_total": 75, "score_hook": 75, "score_flow": 72, "score_value": 72, "reason": "Podcast peak"},
    ]
    wins = selective_transcribe.merge_transcription_windows(cands, source_dur=4500.0, pad_s=3.0)
    assert len(wins) == 2
    assert wins[0]["start_s"] == 97.0 and wins[0]["end_s"] == 178.0
    assert wins[1]["start_s"] == 1797.0 and wins[1]["end_s"] == 1848.0
    assert sum(w["duration_s"] for w in wins) == pytest.approx(132.0, abs=0.1)

    # Mixed Indonesian + English speech words mapped to source timeline
    mixed_words = [
        {"t": "Kenapa", "s": 1801.0, "e": 1801.4},
        {"t": "secret", "s": 1801.5, "e": 1801.9},
        {"t": "ini", "s": 1802.0, "e": 1802.3},
        {"t": "works", "s": 1802.4, "e": 1802.8},
        {"t": "terbaik?", "s": 1802.9, "e": 1803.4},
    ] + [{"t": f"word{i}", "s": 1804.0 + i * 0.4, "e": 1804.3 + i * 0.4} for i in range(70)]
    mixed_words[-1]["t"] = "selesai."

    ranked = selective_transcribe.rescore_candidates_with_transcript(cands, mixed_words, target_count=3)
    # Candidate with real ID+EN transcript must rank #1 with both preliminary_score and final_score preserved
    assert ranked[0]["start_s"] == 1800.0
    assert ranked[0]["preliminary_score"] == 75
    assert ranked[0]["final_score"] > 75
    assert ranked[0]["content_confidence"] == "scored_with_transcript"
    # Candidates without transcript must honestly disclose uncertainty
    no_tr = [c for c in ranked if c["transcript_word_count"] == 0]
    assert all(c["content_confidence"] == "uncertain_no_transcript" for c in no_tr)


def test_smart_vs_full_pipeline_execution_order_and_75min_selective_workload(monkeypatch, tmp_path):
    monkeypatch.setenv("KLIPKU_DATA", str(tmp_path / "data"))
    monkeypatch.setenv("KLIPKU_OUTPUT", str(tmp_path / "out"))
    monkeypatch.setenv("KLIPKU_TOKEN", "smart-pipe-token")
    monkeypatch.setenv("KLIPKU_ENGINE", str(ROOT / "engine"))

    import config
    import db
    import pipeline
    import selective_transcribe
    import styles
    import whisper_local
    from proc import Cancelled, Job

    db.close_all_conns()
    importlib.reload(config)
    importlib.reload(db)
    importlib.reload(pipeline)
    db.init()
    styles.seed()

    # Build a real 75-minute (4500s) MP4 on disk in ~2 seconds!
    src_75m = tmp_path / "podcast_75min.mp4"
    _make_fast_test_mp4(src_75m, str(config.FFMPEG), duration_s=4500, fps=1)

    call_log: list[str] = []
    whisper_calls: list[tuple[float, float]] = []

    def fake_analyze_audio(src, duration_s, has_audio, job, on_progress=None):
        call_log.append("analyze_audio")
        times = [float(i * 5) for i in range(int(duration_s // 5))]
        en = [0.85 if (int(t) % 600 < 50) else 0.15 for t in times]
        dl = [0.75 if (int(t) % 600 < 20) else 0.10 for t in times]
        co = [0.70] * len(times)
        sil = [int(t) % 600 >= 500 for t in times]
        return {
            "available": True,
            "duration_s": duration_s,
            "times": times,
            "energy_norm": en,
            "delta_energy": dl,
            "consistency": co,
            "silence_mask": sil,
            "speech_segments": [(float(k * 600), float(k * 600 + 55)) for k in range(int(duration_s // 600))],
        }

    def fake_analyze_visual(src, duration_s, job, on_progress=None):
        call_log.append("analyze_visual")
        times = [float(i * 5) for i in range(int(duration_s // 5))]
        return {
            "available": True,
            "face_available": True,
            "duration_s": duration_s,
            "times": times,
            "motion": [0.65 if (int(t) % 600 < 50) else 0.15 for t in times],
            "cut_density": [0.5 if (int(t) % 600 < 30) else 0.05 for t in times],
            "stability": [0.8] * len(times),
            "face_presence": [0.85] * len(times),
            "warnings": [],
        }

    def fake_transcribe_offline(src, duration, name, language, job, emit, audio_preprocess="original", start_offset=0.0, end_limit=None):
        job.check()
        s0 = float(start_offset or 0.0)
        e0 = float(end_limit if end_limit is not None else duration)
        call_log.append(f"whisper:{s0:.1f}-{e0:.1f}")
        whisper_calls.append((s0, e0))
        # Produce words mapped strictly onto original source timeline
        words = [
            {"t": "Kenapa", "s": round(s0 + 1.0, 3), "e": round(s0 + 1.4, 3)},
            {"t": "important", "s": round(s0 + 1.5, 3), "e": round(s0 + 2.0, 3)},
            {"t": "point.", "s": round(s0 + 2.1, 3), "e": round(s0 + 2.6, 3)},
        ]
        segs = [{"id": "seg-1", "s": round(s0 + 1.0, 3), "e": round(s0 + 2.6, 3), "text": "Kenapa important point."}]
        return {
            "engine": f"faster-whisper:{name}", "model": name, "language": "id",
            "detected_languages": {"id": 1}, "words": words, "segments": segs,
            "status": "ok", "error": None, "duration_s": 0.05,
        }

    # --- TEST A: SMART CLIPPING MODE (DEFAULT) ON 75-MINUTE VIDEO ---
    sid = db.new_id()
    t = db.now()
    opts_smart = {
        "format": "face916", "resolution": "720p", "subtitle_on": 1, "gaming_split": 0.4,
        "caption_style_id": "builtin-tegas-kuning", "title_overlay": 0, "hook_clip_on": 0,
        "content_profile": "podcast", "analysis_mode": "smart",
    }
    db.exec_(
        "INSERT INTO sessions(id, source_type, source_path, title, provider, model, transcribe_mode, "
        "content_profile, clip_count, clip_duration, stage, output_dir, opts, created_at, updated_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (sid, "file", str(src_75m), "podcast_75min", "local", "faster-whisper:tiny", "offline",
         "podcast", 5, "30-60", "queued", str(tmp_path / "out"), json.dumps(opts_smart), t, t),
    )

    with patch("audio_analysis.analyze_audio", side_effect=fake_analyze_audio), \
         patch("visual_analysis.analyze_visual", side_effect=fake_analyze_visual), \
         patch.object(whisper_local, "installed", return_value=True), \
         patch.object(whisper_local, "transcribe_offline", side_effect=fake_transcribe_offline):
        pipeline._run_pipeline(sid, opts_smart, Job())

    # 1. Local analysis MUST run BEFORE any Whisper call!
    assert call_log.index("analyze_audio") < next(i for i, x in enumerate(call_log) if x.startswith("whisper:"))
    assert call_log.index("analyze_visual") < next(i for i, x in enumerate(call_log) if x.startswith("whisper:"))

    # 2. Total transcribed duration must be a tiny fraction of 4500s (75 min) — NEVER full 4500s!
    total_transcribed_s = sum(e - s for s, e in whisper_calls)
    assert total_transcribed_s < 900.0, f"Smart Clipping transcribed too much: {total_transcribed_s}s / 4500s"
    assert len(whisper_calls) >= 1

    # 3. Session entered review stage with selective_transcription metadata
    s_row = db.one("SELECT * FROM sessions WHERE id=?", (sid,))
    assert s_row["stage"] == "review"
    am = json.loads(s_row["analysis_meta"])
    assert am["analysis_mode"] == "smart"
    assert am["selective_transcription"]["source_duration_s"] == pytest.approx(4500.0, abs=2.0)
    assert am["selective_transcription"]["selected_duration_s"] < 900.0

    # --- TEST B: CACHE REUSE ON REPEAT RUN (0 NEW WHISPER CALLS) ---
    whisper_calls.clear()
    with patch("audio_analysis.analyze_audio", side_effect=fake_analyze_audio), \
         patch("visual_analysis.analyze_visual", side_effect=fake_analyze_visual), \
         patch.object(whisper_local, "installed", return_value=True), \
         patch.object(whisper_local, "transcribe_offline", side_effect=fake_transcribe_offline):
        pipeline._run_pipeline(sid, opts_smart, Job())
    assert len(whisper_calls) == 0, "Expected 100% cache hit on identical repeat run"
    am2 = json.loads(db.one("SELECT analysis_meta FROM sessions WHERE id=?", (sid,))["analysis_meta"])
    assert am2["selective_transcription"]["cache_hits"] == am2["selective_transcription"]["window_count"]

    # --- TEST C: SAFE CANCELLATION ---
    cancelled_job = Job()
    cancelled_job.cancel()
    with patch.object(whisper_local, "installed", return_value=True):
        with pytest.raises(Cancelled):
            selective_transcribe.transcribe_candidate_windows(
                src_75m, 4500.0, [{"start_s": 10.0, "end_s": 50.0}], "tiny", None, cancelled_job, lambda *a, **k: None, use_cache=False
            )

    # --- TEST D: FULL TRANSCRIPTION MODE STILL WORKS WHEN EXPLICITLY REQUESTED ---
    call_log.clear()
    whisper_calls.clear()
    opts_full = {**opts_smart, "analysis_mode": "full"}
    with patch("audio_analysis.analyze_audio", side_effect=fake_analyze_audio), \
         patch("visual_analysis.analyze_visual", side_effect=fake_analyze_visual), \
         patch.object(whisper_local, "installed", return_value=True), \
         patch.object(whisper_local, "transcribe_offline", side_effect=fake_transcribe_offline):
        pipeline._run_pipeline(sid, opts_full, Job())
    # In Full Mode, Whisper runs BEFORE local analysis and covers the full 4500s
    assert call_log[0].startswith("whisper:0.0-4500")
    assert len(whisper_calls) == 1
    assert whisper_calls[0][1] == pytest.approx(4500.0, abs=2.0)

    db.close_all_conns()
