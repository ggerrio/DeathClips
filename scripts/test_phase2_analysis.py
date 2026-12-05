"""Phase 2 automated test suite: audio, visual, transcript, scoring, profiles, pipeline & review gate.

Run: PYTHONPATH=backend python -m pytest scripts/test_phase2_analysis.py -v
"""
import json
import subprocess
import sys
import threading
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import analysis_profiles as AP
import audio_analysis as AA
import config
import db
import moment_scoring as MS
import pipeline
import proc
import server
import styles
import transcript_analysis as TA
import visual_analysis as VA


def test_audio_extraction_and_silence_no_audio(tmp_path):
    no_aud = AA.analyze_audio(tmp_path / "none.mp4", 10.0, False, proc.Job())
    assert no_aud["available"] is False and no_aud["reason"] == "no_audio"

    # All-silent audio track
    all_sil = tmp_path / "all_silent.mp4"
    subprocess.run([
        str(config.FFMPEG), "-v", "error", "-y",
        "-f", "lavfi", "-i", "color=black:s=160x90:r=10:d=3",
        "-f", "lavfi", "-i", "anullsrc=r=16000:cl=mono:d=3",
        "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", str(all_sil),
    ], check=True)
    sil_res = AA.analyze_audio(all_sil, 3.0, True, proc.Job())
    assert sil_res["available"] is False and sil_res["reason"] == "all_silent"

    # Dynamic audio: 2s silence + 2s tone + 2s quiet tone
    dyn = tmp_path / "dyn.mp4"
    subprocess.run([
        str(config.FFMPEG), "-v", "error", "-y",
        "-f", "lavfi", "-i", "color=black:s=160x90:r=10:d=6",
        "-f", "lavfi", "-i", "anullsrc=r=16000:cl=mono:d=2",
        "-f", "lavfi", "-i", "sine=f=440:r=16000:d=2",
        "-f", "lavfi", "-i", "sine=f=440:r=16000:d=2,volume=0.15",
        "-filter_complex", "[1:a][2:a][3:a]concat=n=3:v=0:a=1[a]",
        "-map", "0:v", "-map", "[a]", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", str(dyn),
    ], check=True)
    res1 = AA.analyze_audio(dyn, 6.0, True, proc.Job())
    res2 = AA.analyze_audio(dyn, 6.0, True, proc.Job())
    assert res1 == res2
    assert res1["available"] is True and res1["silence_mask"][0] is True
    assert max(res1["delta_energy"][3:6]) > 0.5


def test_visual_extraction_and_optional_cv_degradation(tmp_path):
    mp4 = tmp_path / "scenes.mp4"
    subprocess.run([
        str(config.FFMPEG), "-v", "error", "-y",
        "-f", "lavfi", "-i", "color=red:s=320x180:r=10:d=3",
        "-f", "lavfi", "-i", "color=green:s=320x180:r=10:d=3",
        "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=10:duration=4",
        "-filter_complex", "[0:v][1:v][2:v]concat=n=3:v=1:a=0[v]",
        "-map", "[v]", "-c:v", "libx264", "-preset", "ultrafast", str(mp4),
    ], check=True)
    with patch.object(VA, "_try_yunet", return_value=(None, None)):
        v1 = VA.analyze_visual(mp4, 10.0, proc.Job())
        v2 = VA.analyze_visual(mp4, 10.0, proc.Job())
    assert v1 == v2
    assert v1["available"] is True
    assert 3.0 in v1["scene_cuts"] and 6.0 in v1["scene_cuts"]
    assert v1["face_available"] is False
    assert any("OpenCV/YuNet" in w for w in v1["warnings"])


def test_transcript_extraction_cues_and_boilerplate():
    assert TA.analyze_transcript([], 60.0)["available"] is False

    good_words = [
        {"t": w, "s": round(1.0 + i * 0.35, 2), "e": round(1.3 + i * 0.35, 2), "p": 0.94}
        for i, w in enumerate("Why do 3 simple habits change everything? Because consistency wins!".split())
    ]
    outro_words = [
        {"t": w, "s": round(1.0 + i * 0.35, 2), "e": round(1.3 + i * 0.35, 2), "p": 0.94}
        for i, w in enumerate("Please like and share and subscribe link in description".split())
    ]
    sc_good = TA.score_transcript_window(TA.analyze_transcript(good_words, 10.0), 0.9, 6.0)
    sc_outro = TA.score_transcript_window(TA.analyze_transcript(outro_words, 10.0), 0.9, 6.0)
    assert sc_good["structure"] > sc_outro["structure"] + 0.4
    assert sc_good["confidence"] == 0.94


def test_scoring_determinism_renormalization_overlap_boundaries_and_profiles():
    times_a = [i * 0.5 for i in range(240)]
    audio = {
        "available": True, "reason": None, "bin_s": 0.5, "bins": 240, "times": times_a,
        "energy_norm": [0.55 if t < 40 else 0.05 if t < 80 else 0.95 for t in times_a],
        "delta_energy": [0.25 if t < 40 else 0.02 if t < 80 else 0.92 for t in times_a],
        "consistency": [0.90 if t < 40 else 0.05 if t < 80 else 0.45 for t in times_a],
        "silence_mask": [False if t < 40 else True if t < 80 else False for t in times_a],
    }
    times_v = [float(i) for i in range(120)]
    visual = {
        "available": True, "reason": None, "fps": 1.0, "frames": 120, "times": times_v,
        "motion": [0.10 if t < 40 else 0.05 if t < 80 else 0.95 for t in times_v],
        "scene_cuts": [40.0, 80.0, 88.0, 96.0, 108.0],
        "cut_density": [0.05 if t < 40 else 0.05 if t < 80 else 0.92 for t in times_v],
        "stability": [0.95 if t < 40 else 0.95 if t < 80 else 0.40 for t in times_v],
        "face_available": False, "face_presence": [],
        "warnings": ["OpenCV/YuNet unavailable; face_presence signal excluded from scoring."],
    }
    words = []
    for i, w in enumerate(("Why do 3 simple habits change everything? Because consistency beats hype! " * 14).split()):
        s = round(i * 0.35, 2)
        if s < 39.0:
            words.append({"t": w, "s": s, "e": round(s + 0.30, 2)})
    tr = TA.analyze_transcript(words, 120.0)

    pod1 = MS.generate_candidates(120.0, audio, visual, tr, profile_id="podcast", clip_count=3, clip_duration="30")
    pod2 = MS.generate_candidates(120.0, audio, visual, tr, profile_id="podcast", clip_count=3, clip_duration="30")
    assert pod1 == pod2  # 100% deterministic

    # Missing-signal renormalization: removing visual entirely must NOT drop podcast score to 0
    pod_no_vis = MS.generate_candidates(120.0, audio, {"available": False, "reason": "disabled"}, tr, profile_id="podcast", clip_count=3, clip_duration="30")
    assert pod_no_vis["candidates"][0]["score_total"] >= 70
    assert "visual_motion" in pod_no_vis["candidates"][0]["unavailable_signals"]

    # Gaming without transcript prefers the 80-120s high-motion/high-dynamics region
    gam = MS.generate_candidates(120.0, audio, visual, TA.analyze_transcript([], 120.0), profile_id="gaming", clip_count=3, clip_duration="30")
    assert gam["candidates"][0]["start_s"] >= 75.0
    # Overlap suppression check
    cands = gam["candidates"]
    for i in range(len(cands)):
        for j in range(i + 1, len(cands)):
            assert MS._overlap_ratio(cands[i], cands[j]) <= AP.get_profile("gaming").max_overlap_ratio + 1e-6


def test_pipeline_review_gate_zero_candidates_and_manual_render(tmp_path):
    # 1. 35s video -> generates candidates -> stage='review' -> review gate -> approve -> real FFmpeg render
    mp4 = tmp_path / "sample35s.mp4"
    subprocess.run([
        str(config.FFMPEG), "-v", "error", "-y",
        "-f", "lavfi", "-i", "color=red:s=320x180:r=10:d=15",
        "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=10:duration=20",
        "-f", "lavfi", "-i", "anullsrc=r=16000:cl=mono:d=10",
        "-f", "lavfi", "-i", "sine=f=440:r=16000:d=25",
        "-filter_complex", "[0:v][1:v]concat=n=2:v=1:a=0[v];[2:a][3:a]concat=n=2:v=0:a=1[a]",
        "-map", "[v]", "-map", "[a]", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", str(mp4),
    ], check=True)

    # 2. Very short 2s video -> 0 candidates -> stage='done' (NOT 'review')
    short_mp4 = tmp_path / "short2s.mp4"
    subprocess.run([
        str(config.FFMPEG), "-v", "error", "-y",
        "-f", "lavfi", "-i", "color=blue:s=160x90:r=10:d=2",
        "-c:v", "libx264", "-preset", "ultrafast", str(short_mp4),
    ], check=True)

    with patch.object(db, "DATA", tmp_path), patch.object(db, "DB_PATH", tmp_path / "p2.db"), \
         patch.object(db, "_local", threading.local()), patch.object(server, "TOKEN", "t"), \
         patch.object(pipeline, "_q") as mock_q:
        db.init()
        styles.seed()
        client = TestClient(server.app, headers={"X-Klipku-Token": "t"})

        # Run 35s video
        r_s = client.post("/sessions", json={"file_path": str(mp4), "content_profile": "gaming", "clip_count": 2, "clip_duration": "30"})
        assert r_s.status_code == 200
        sid = r_s.json()["id"]
        opts = mock_q.put.call_args[0][0][2]
        pipeline._run_pipeline(sid, opts, proc.Job())
        pipeline._jobs.pop(sid, None)

        sess = client.get(f"/sessions/{sid}").json()
        assert sess["stage"] == "review"
        meta = json.loads(sess["analysis_meta"])
        assert meta["analysis_version"] == MS.ANALYSIS_VERSION and meta["profile"] == "gaming"
        assert len(sess["clips"]) >= 1
        cid = sess["clips"][0]["id"]
        assert sess["clips"][0]["review_status"] == "pending"
        assert sess["clips"][0]["status"] == "pending"  # no auto-render

        # Unapproved render rejected
        assert client.post(f"/clips/{cid}/render").status_code == 409
        assert client.post(f"/sessions/{sid}/render-approved").status_code == 409

        # Reject -> still rejected for render
        assert client.patch(f"/clips/{cid}/review", json={"review_status": "rejected"}).status_code == 200
        assert client.post(f"/clips/{cid}/render").status_code == 409

        # Approve -> allowed -> run real FFmpeg render synchronously
        assert client.patch(f"/clips/{cid}/review", json={"review_status": "approved"}).status_code == 200
        db.update("clips", cid, {"subtitle_on": 0, "face_tracking": 0, "resolution": "720p", "format": "landscape"})
        assert client.post(f"/clips/{cid}/render").status_code == 200
        pipeline._run_render(sid, [cid], proc.Job())
        pipeline._jobs.pop(sid, None)
        rendered = db.one("SELECT status, output_path FROM clips WHERE id=?", (cid,))
        assert rendered["status"] == "done" and Path(rendered["output_path"]).is_file()

        # Manual clip creation works and defaults to approved
        r_man = client.post(f"/sessions/{sid}/clips", json={"start_s": 1.0, "end_s": 8.0, "hook_title": "Manual Clip"})
        assert r_man.status_code == 200 and r_man.json()["review_status"] == "approved"

        # Short 2s video -> 0 candidates -> explicit 'done' (not 'review')
        r_sh = client.post("/sessions", json={"file_path": str(short_mp4), "content_profile": "general", "clip_duration": "30"})
        sid_sh = r_sh.json()["id"]
        opts_sh = mock_q.put.call_args[0][0][2]
        pipeline._run_pipeline(sid_sh, opts_sh, proc.Job())
        pipeline._jobs.pop(sid_sh, None)
        assert client.get(f"/sessions/{sid_sh}").json()["stage"] == "done"

        client.close()
        db.close_conn()
