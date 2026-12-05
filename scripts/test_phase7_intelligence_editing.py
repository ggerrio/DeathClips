"""Phase 7 Intelligent Clipping & Advanced Editing Regression Suite (7A-7F)."""
import importlib
import subprocess
import sys
import time
from pathlib import Path

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))


def _reload(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("KLIPKU_DATA", str(tmp_path / "data"))
    monkeypatch.setenv("KLIPKU_OUTPUT", str(tmp_path / "out"))
    monkeypatch.setenv("KLIPKU_TOKEN", "p7-test-token")
    import captions
    import clip_benchmark
    import config
    import db
    import moment_scoring
    import pipeline
    import render
    import server
    import styles
    import tracking
    import transcript_analysis

    db.close_all_conns()
    for mod in (config, db, styles, captions, tracking, transcript_analysis, moment_scoring, clip_benchmark, render, pipeline, server):
        importlib.reload(mod)
    return config, db, server, captions, tracking, transcript_analysis, moment_scoring, clip_benchmark


def test_7a_benchmark_framework_and_v1_vs_v2_deterministic_intelligence(tmp_path, monkeypatch):
    _, db, _, _, _, tr_mod, ms_mod, bm_mod = _reload(tmp_path, monkeypatch)

    # Synthetic technical fixture:
    # 0-35s: dangling mid-thought rambling without clean ending
    # 40-75s: strong opening question + concrete number + conclusion phrasing
    words = []
    # Segment 1 (0..35s): dangling start "and so it..."
    t = 0.2
    for tok in (
        "and so it was just something we talked about earlier when nobody really had a clear point "
        "or anything specific to share about the topic and then it kept going without ending"
    ).split():
        words.append({"t": tok, "s": round(t, 2), "e": round(t + 0.45, 2)})
        t += 0.9
    # Segment 2 (40..75s): clean pause before strong Q&A hook + number + conclusion
    t = 40.0
    for tok in (
        "Why do 90% of local video projects fail? Here is the truth: people skip reviewing their clips. "
        "Instead, when you check boundaries carefully, every clip tells a complete story. "
        "So the lesson is simple: always review before rendering."
    ).split():
        words.append({"t": tok, "s": round(t, 2), "e": round(t + 0.45, 2)})
        t += 0.85

    tr_data = tr_mod.analyze_transcript(words, 80.0)
    # Uniform moderate audio so transcript intelligence drives the difference
    times = [float(i) for i in range(80)]
    audio = {
        "available": True,
        "times": times,
        "energy_norm": [0.55] * 80,
        "delta_energy": [0.25] * 80,
        "consistency": [0.70] * 80,
        "silence_mask": [False] * 80,
    }
    visual = {"available": False, "reason": "test_audio_transcript_only"}

    base = ms_mod.generate_candidates(80.0, audio, visual, tr_data, profile_id="podcast", clip_count=2, clip_duration="30", engine_version=ms_mod.BASELINE_VERSION)
    v2_a = ms_mod.generate_candidates(80.0, audio, visual, tr_data, profile_id="podcast", clip_count=2, clip_duration="30", engine_version=ms_mod.ANALYSIS_VERSION)
    v2_b = ms_mod.generate_candidates(80.0, audio, visual, tr_data, profile_id="podcast", clip_count=2, clip_duration="30", engine_version=ms_mod.ANALYSIS_VERSION)

    # Determinism: identical results on repeated runs
    assert v2_a["candidates"] == v2_b["candidates"]
    assert v2_a["analysis_version"] == "phase7-det-v2"
    assert base["analysis_version"] == "phase2-det-v1"

    # Strong Q&A segment (~40-75s) must rank #1 in v2 and carry explicit score_breakdown
    top = v2_a["candidates"][0]
    assert top["start_s"] >= 35.0, f"Expected Q&A segment ranked #1, got {top}"
    assert top["score_breakdown"]["opening_strength"] is not None
    assert top["score_breakdown"]["ending_completeness"] is not None

    # Benchmark evaluation & baseline vs v2 comparison
    fixture = bm_mod.BenchmarkFixture(
        id="syn-qa-01",
        title="Synthetic Q&A vs Dangling Start",
        duration_s=80.0,
        profile_id="podcast",
        source_type="synthetic_technical",
        references=[bm_mod.ReferenceMoment(start_s=40.0, end_s=75.0, category="qa_insight", explanation="Complete Q&A with conclusion")],
    )
    cmp = bm_mod.compare_engines(fixture, base["candidates"], v2_a["candidates"], min_dur=15.0, max_dur=45.0, k=2)
    assert cmp["source_type"] == "synthetic_technical"
    assert cmp["improved"]["mean_iou"] >= 0.4
    assert cmp["improved"]["candidate_redundancy"] <= 0.5
    db.close_all_conns()


def test_7b_smart_framing_temporal_stabilization_and_gap_bridging(tmp_path, monkeypatch):
    _, db, _, _, tracking, _, _, _ = _reload(tmp_path, monkeypatch)

    # Shot 1: face at cx=0.30; Shot 2 (1.0s): missing face -> bridged; Shot 3: micro-jitter cx=0.32 (< DEADBAND_X) -> damped!
    analysis = {
        "shots": [
            {"s": 0.0, "e": 4.0, "tracks": [{"cx": 0.30, "cy": 0.40, "w": 0.14, "h": 0.24, "presence": 0.9}]},
            {"s": 4.0, "e": 5.0, "tracks": []},  # brief 1.0s occlusion -> bridged
            {"s": 5.0, "e": 9.0, "tracks": [{"cx": 0.32, "cy": 0.41, "w": 0.14, "h": 0.24, "presence": 0.9}]},
        ],
        "facecam": None,
        "samples": 72,
    }
    segs = tracking.layout_segments(analysis, 9 / 16, 1920, 1080, allow_dual=True)
    # All 3 shots should stabilize and merge into ONE single smooth crop segment!
    assert len(segs) == 1, f"Expected 1 stabilized merged segment, got {len(segs)}: {segs}"
    assert segs[0]["s"] == 0.0 and segs[0]["e"] == 9.0

    # Long missing gap (> 1.5s) is NOT bridged blindly
    stab_long = tracking.stabilize_shots([
        {"s": 0.0, "e": 3.0, "tracks": [{"cx": 0.25, "cy": 0.4, "w": 0.14, "h": 0.24}]},
        {"s": 3.0, "e": 8.0, "tracks": []},
    ])
    assert stab_long[1]["tracks"] == []
    db.close_all_conns()


def test_7c_7f_advanced_captions_effective_config_review_gate_and_render(tmp_path, monkeypatch):
    config, db, server, captions, _, _, _, _ = _reload(tmp_path, monkeypatch)
    headers = {"X-Klipku-Token": "p7-test-token"}

    # 1. Verify ASS generation across animation, alignment, shadow, and highlight modes
    words = [{"t": "Halo", "s": 0.2, "e": 0.7}, {"t": "Klipku", "s": 0.8, "e": 1.4}]
    ass_pop = captions.build_ass(
        words, 0.0, 4.0, 1080, 1920,
        caption_fx={"shadow_px": 5, "animation": "pop", "alignment": "left", "highlight_mode": "word"},
    )
    assert "\\fscx108\\fscy108" in ass_pop and "\\an4" in ass_pop and ",5,4," in ass_pop

    ass_fade = captions.build_ass(
        words, 0.0, 4.0, 1080, 1920,
        caption_fx={"shadow_px": 0, "animation": "fade", "alignment": "right", "highlight_mode": "phrase"},
    )
    assert "\\fad(80,50)" in ass_fade and "\\an6" in ass_fade

    # 2. Integrated API: PATCH caption_fx -> GET effective-config -> 409 before approval -> approve -> real FFmpeg render
    vid = tmp_path / "p7_clip.mp4"
    subprocess.run([
        str(config.FFMPEG), "-hide_banner", "-loglevel", "error", "-y",
        "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=25:duration=35",
        "-f", "lavfi", "-i", "sine=frequency=440:duration=35",
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-shortest", str(vid),
    ], check=True)

    with TestClient(server.app) as c:
        pid = c.post("/projects", headers=headers, json={"name": "P7 Render", "content_profile": "general"}).json()["id"]
        imp = c.post(f"/projects/{pid}/import", headers=headers, json={"file_paths": [str(vid)], "format": "face916", "resolution": "720p"}).json()
        bid = imp.get("id") or imp.get("batch_id")
        for _ in range(180):
            b = c.get(f"/batches/{bid}", headers=headers).json()
            if b["status"] in ("completed", "completed_with_errors", "failed", "cancelled"):
                break
            time.sleep(0.3)
        assert b["status"] == "completed"
        cid = c.get(f"/projects/{pid}/candidates", headers=headers).json()["candidates"][0]["id"]

        # Patch caption_fx + framing zoom
        pat = c.patch(f"/clips/{cid}", headers=headers, json={
            "caption_fx": {"shadow_px": 4, "animation": "pop", "alignment": "center", "highlight_mode": "word"},
            "format_options": {"face916": {"mode": "fill", "x": 0.5, "y": 0.45, "zoom": 1.15}},
        })
        assert pat.status_code == 200, pat.text

        # Effective config reflects both caption_fx and framing, and render_allowed=False prior to approval
        eff = c.get(f"/clips/{cid}/effective-config", headers=headers).json()
        assert eff["render_allowed"] is False
        assert eff["caption_fx"]["animation"] == "pop"
        assert eff["caption_fx"]["shadow_px"] == 4
        assert eff["framing"]["mode"] == "fill" and eff["framing"]["zoom"] == 1.15
        assert eff["dimensions"] == [720, 1280]

        # Review gate must still reject unapproved render with 409
        assert c.post(f"/clips/{cid}/render", headers=headers).status_code == 409

        # Approve -> effective-config render_allowed=True -> real FFmpeg render succeeds
        assert c.patch(f"/clips/{cid}/review", headers=headers, json={"review_status": "approved"}).status_code == 200
        assert c.get(f"/clips/{cid}/effective-config", headers=headers).json()["render_allowed"] is True

        rb = c.post(f"/projects/{pid}/batch-render", headers=headers, json={"clip_ids": [cid], "concurrency": 1}).json()
        rbid = rb.get("id") or rb.get("batch_id")
        for _ in range(180):
            rs = c.get(f"/batches/{rbid}", headers=headers).json()
            if rs["status"] in ("completed", "completed_with_errors", "failed", "cancelled"):
                break
            time.sleep(0.3)
        assert rs["status"] == "completed", rs
        out_p = Path(db.one("SELECT output_path FROM clips WHERE id=?", (cid,))["output_path"])
        assert out_p.is_file() and out_p.stat().st_size > 1000
    db.close_all_conns()
