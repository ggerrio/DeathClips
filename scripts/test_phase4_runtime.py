"""Phase 4 Runtime, Media Pipeline, Recovery, and API Parity test suite.

Runs cleanly under both host Python and the bundled engine Python (engine/python/python.exe).
Real OpenCV/YuNet and Faster-Whisper tests run when those packages/models are present
(never fabricated when absent).
"""
import importlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))


def _make_video(ffmpeg_bin: Path, out: Path, *, width=640, height=360, dur=6.0, audio=True, fps=30):
    args = [
        str(ffmpeg_bin), "-hide_banner", "-loglevel", "error", "-y",
        "-f", "lavfi", "-i", f"testsrc2=size={width}x{height}:rate={fps}:duration={dur}",
    ]
    if audio:
        args += ["-f", "lavfi", "-i", f"sine=frequency=440:duration={dur}"]
    args += ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p"]
    if audio:
        args += ["-c:a", "aac", "-shortest"]
    else:
        args += ["-an"]
    args.append(str(out))
    r = subprocess.run(args, capture_output=True)
    assert r.returncode == 0, r.stderr.decode("utf-8", "replace")


def _reload_backend(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("KLIPKU_DATA", str(tmp_path / "data"))
    monkeypatch.setenv("KLIPKU_OUTPUT", str(tmp_path / "out"))
    monkeypatch.setenv("KLIPKU_TOKEN", "p4-test-token")
    import config
    import db
    import pipeline
    import server
    import tracking
    import whisper_local

    db.close_all_conns()
    importlib.reload(config)
    importlib.reload(db)
    importlib.reload(whisper_local)
    importlib.reload(tracking)
    importlib.reload(pipeline)
    importlib.reload(server)
    return config, db, server, tracking, whisper_local


def test_runtime_status_and_canonical_review_route_parity(tmp_path, monkeypatch):
    config, db, server, _, _ = _reload_backend(tmp_path, monkeypatch)
    headers = {"X-Klipku-Token": "p4-test-token"}
    with TestClient(server.app) as client:
        r = client.get("/runtime/status", headers=headers)
        assert r.status_code == 200, r.text
        st = r.json()
        assert st["local_only"] == {
            "cloud_ai": False,
            "api_keys_required": False,
            "url_ingestion": False,
            "human_review_gate": True,
        }
        assert st["ffmpeg"]["available"] is True
        assert st["ffmpeg"]["has_ass"] is True
        assert st["ffmpeg"]["has_vstack"] is True
        assert "whisper" in st and "yunet" in st

    # Verify canonical review route parity across backend + UI files
    server_src = (BACKEND / "server.py").read_text(encoding="utf-8")
    app_js = (ROOT / "ui" / "app.js").read_text(encoding="utf-8")
    batch_js = (ROOT / "ui" / "batch.js").read_text(encoding="utf-8")
    assert '@app.patch("/clips/{cid}/review")' in server_src
    assert "/clips/${c.id}/review" in app_js
    assert "/clips/${c.id}/review" in batch_js
    assert not re.search(r"/sessions/.+/clips/.+/review", server_src + app_js + batch_js)
    db.close_all_conns()


def test_ffmpeg_error_handling_source_overwrite_guard_and_portrait_silent_render(tmp_path, monkeypatch):
    config, db, server, _, _ = _reload_backend(tmp_path, monkeypatch)
    import proc
    import render

    # 1. Source overwrite guard
    vid_portrait = tmp_path / "portrait_silent.mp4"
    _make_video(config.FFMPEG, vid_portrait, width=360, height=640, dur=4.0, audio=False)
    info = proc.probe(vid_portrait)
    assert info["width"] == 360 and info["height"] == 640 and info["has_audio"] is False

    clip = {
        "id": 1,
        "start_s": 0.2,
        "end_s": 3.0,
        "format": "face916",
        "resolution": "720p",
        "captions_on": 0,
        "gaming_split": 0.4,
        "gaming_crop": "{}",
        "format_options": "{}",
        "segments": "[]",
        "hook_clip_on": 0,
        "title_overlay": 0,
        "title": "Portrait Silent",
    }
    work = tmp_path / "work"
    with pytest.raises(RuntimeError, match="menimpa file video sumber"):
        render.render_clip(vid_portrait, 360, 640, clip, [], vid_portrait, work, proc.Job(), source_dur=4.0)

    # 2. All 5 formats on portrait silent video + landscape audio video
    vid_land = tmp_path / "landscape_audio.mp4"
    _make_video(config.FFMPEG, vid_land, width=640, height=360, dur=4.0, audio=True)
    expected_dims = {
        "face916": (720, 1280),
        "gaming916": (720, 1280),
        "blurbg916": (720, 1280),
        "square": (720, 720),
        "landscape": (1280, 720),
    }
    for fmt, (ew, eh) in expected_dims.items():
        c = dict(clip, format=fmt)
        out_p = tmp_path / f"out_portrait_{fmt}.mp4"
        render.render_clip(vid_portrait, 360, 640, c, [], out_p, work, proc.Job(), source_dur=4.0)
        pi = proc.probe(out_p)
        assert (pi["width"], pi["height"]) == (ew, eh), f"portrait {fmt}: {pi}"
        assert pi["has_audio"] is False
        assert not out_p.with_name(out_p.stem + ".part.mp4").exists()

        out_l = tmp_path / f"out_land_{fmt}.mp4"
        render.render_clip(vid_land, 640, 360, c, [], out_l, work, proc.Job(), source_dur=4.0)
        li = proc.probe(out_l)
        assert (li["width"], li["height"]) == (ew, eh), f"landscape {fmt}: {li}"
        assert li["has_audio"] is True

    # 3. Missing FFprobe actionable error
    old_fp = proc.FFPROBE
    try:
        proc.FFPROBE = tmp_path / "nonexistent_ffprobe.exe"
        with pytest.raises(RuntimeError, match="DEATHCLIPS_FFPROBE"):
            proc.probe(vid_land)
    finally:
        proc.FFPROBE = old_fp
    db.close_all_conns()


def test_yunet_graceful_degradation_on_missing_and_corrupt_model(tmp_path, monkeypatch):
    config, db, server, tracking, _ = _reload_backend(tmp_path, monkeypatch)
    import proc

    vid = tmp_path / "sample.mp4"
    _make_video(config.FFMPEG, vid, width=640, height=360, dur=2.0, audio=False)

    # Missing model
    old_y = tracking.YUNET
    try:
        tracking.YUNET = tmp_path / "missing_yunet.onnx"
        st_missing = tracking.yunet_status()
        assert st_missing["available"] is False
        res = tracking.analyze(vid, 0.0, 2.0, 640, 360, proc.Job())
        assert res.get("degraded") is True
        assert res["shots"] and res["shots"][0]["tracks"] == []

        # Corrupt model file
        bad = tmp_path / "corrupt_yunet.onnx"
        bad.write_bytes(b"NOT_AN_ONNX_MODEL" * 1000)
        tracking.YUNET = bad
        st_bad = tracking.yunet_status()
        assert st_bad["available"] is False
        res2 = tracking.analyze(vid, 0.0, 2.0, 640, 360, proc.Job())
        assert res2.get("degraded") is True
    finally:
        tracking.YUNET = old_y
    db.close_all_conns()


def test_real_yunet_inference_when_bundled_model_available(tmp_path, monkeypatch):
    """Runs real OpenCV + YuNet ONNX inference if cv2 and engine/models/face_detection_yunet_2023mar.onnx exist."""
    engine_yunet = ROOT / "engine" / "models" / "face_detection_yunet_2023mar.onnx"
    try:
        import cv2  # noqa: F401
    except ImportError:
        pytest.skip("cv2 not installed in this Python interpreter")
    if not engine_yunet.is_file():
        pytest.skip("YuNet ONNX model not provisioned in engine/models")

    monkeypatch.setenv("KLIPKU_ENGINE", str(ROOT / "engine"))
    config, db, server, tracking, _ = _reload_backend(tmp_path, monkeypatch)
    import proc

    st = tracking.yunet_status()
    assert st["available"] is True, st

    # No-face synthetic video: must initialize YuNet cleanly and return degraded=False, tracks=[]
    vid = tmp_path / "noface.mp4"
    _make_video(config.FFMPEG, vid, width=640, height=360, dur=2.0, audio=False)
    res = tracking.analyze(vid, 0.0, 2.0, 640, 360, proc.Job())
    assert not res.get("degraded"), res
    assert res["samples"] > 0
    assert res["shots"] and res["facecam"] is None
    db.close_all_conns()


def test_db_lifespan_shutdown_and_crash_recovery(tmp_path, monkeypatch):
    config, db, server, _, _ = _reload_backend(tmp_path, monkeypatch)
    headers = {"X-Klipku-Token": "p4-test-token"}

    # Start app via lifespan, create project + session, simulate mid-processing crash state
    with TestClient(server.app) as client:
        r = client.post("/projects", headers=headers, json={"name": "Recovery Proj", "content_profile": "general"})
        assert r.status_code == 200
        pid = r.json()["id"]

    # Inject interrupted state directly in SQLite (simulating hard kill mid-analysis/render)
    c = db.conn()
    sid = "sess-crashed"
    c.execute(
        "INSERT INTO sessions(id, project_id, title, stage, source_path, output_dir, created_at, updated_at) "
        "VALUES(?,?,?,?,?,?,?,?)",
        (sid, pid, "Crashed Video", "transcribe", str(tmp_path / "v.mp4"), str(tmp_path / "out"), db.now(), db.now()),
    )
    c.execute(
        "INSERT INTO batch_jobs(id, project_id, kind, status, total_items, created_at, updated_at) "
        "VALUES(?,?,?,?,?,?,?)",
        ("batch-crashed", pid, "analysis", "processing", 2, db.now(), db.now()),
    )
    c.execute(
        "INSERT INTO batch_items(id, batch_id, session_id, source_path, status, created_at, updated_at) "
        "VALUES(?,?,?,?,?,?,?)",
        ("item-done", "batch-crashed", sid, str(tmp_path / "v1.mp4"), "completed", db.now(), db.now()),
    )
    c.execute(
        "INSERT INTO batch_items(id, batch_id, session_id, source_path, status, created_at, updated_at) "
        "VALUES(?,?,?,?,?,?,?)",
        ("item-run", "batch-crashed", sid, str(tmp_path / "v2.mp4"), "analyzing", db.now(), db.now()),
    )
    c.commit()
    db.close_all_conns()

    # Re-open app via lifespan -> startup recovery runs automatically
    with TestClient(server.app) as client:
        b = client.get("/batches/batch-crashed", headers=headers)
        assert b.status_code == 200
        bj = b.json()
        assert bj["status"] == "completed_with_errors"
        items_by_id = {it["id"]: it for it in bj["items"]}
        assert items_by_id["item-done"]["status"] == "completed"
        assert items_by_id["item-run"]["status"] == "failed"
        assert "siap dicoba lagi" in (items_by_id["item-run"]["error"] or "")
    db.close_all_conns()
