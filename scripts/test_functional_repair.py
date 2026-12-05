"""Functional repair tests for:
- Problem 1: Unified Windows APPDATA & bundled engine path resolution + Whisper incomplete-download guard
- Problem 3: Independent Hook Caption controls (font, size, position, alignment, color, box, duration) + Subtitle controls
- Problem 4: Temporal moving-face tracking (left-to-right, vertical, gap bridging, dual face, no face, real footage YuNet)
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))


def test_config_auto_detects_engine_and_whisper_guards_incomplete_model(tmp_path, monkeypatch):
    import config  # noqa: E402
    import whisper_local  # noqa: E402

    # Bundled engine must be detected (YuNet, FFmpeg, Fonts)
    assert (config.ENGINE / "models" / "face_detection_yunet_2023mar.onnx").is_file() or (ROOT / "engine" / "models" / "face_detection_yunet_2023mar.onnx").is_file()

    # Incomplete model (0-byte model.bin even with .complete) must NOT be marked installed
    monkeypatch.setattr(whisper_local, "ROOT", tmp_path / "models")
    d = whisper_local.model_dir("tiny")
    d.mkdir(parents=True, exist_ok=True)
    (d / "config.json").write_text("{}", encoding="utf-8")
    (d / ".complete").write_text("2026-12-01", encoding="utf-8")
    (d / "model.bin").write_bytes(b"tiny-truncated")
    assert whisper_local.installed("tiny") is False

    # Valid-sized model.bin (> 1 MB) + config.json + .complete -> installed=True
    (d / "model.bin").write_bytes(b"\x00" * (1_100_000))
    assert whisper_local.installed("tiny") is True


def test_independent_hook_caption_controls_preview_and_ffmpeg_render(tmp_path, monkeypatch):
    monkeypatch.setenv("KLIPKU_DATA", str(tmp_path / "data"))
    monkeypatch.setenv("KLIPKU_OUTPUT", str(tmp_path / "out"))

    import captions  # noqa: E402
    import config  # noqa: E402
    import db  # noqa: E402
    import render  # noqa: E402
    import server  # noqa: E402
    import styles  # noqa: E402
    from fastapi.testclient import TestClient  # noqa: E402
    from proc import Job, probe  # noqa: E402

    monkeypatch.setattr(config, "DATA", tmp_path / "data")
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "data" / "klipku.db")
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "data" / "klipku.db")
    monkeypatch.setattr(server, "TOKEN", "")

    (tmp_path / "data").mkdir(parents=True, exist_ok=True)
    db.close_all_conns()
    db.init()
    styles.seed()

    # Create a real 5s 720p test video
    src_mp4 = tmp_path / "hook_demo.mp4"
    res = subprocess.run([
        str(config.FFMPEG), "-y", "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", "color=c=#1e293b:s=1280x720:d=5",
        "-f", "lavfi", "-i", "sine=frequency=440:duration=5",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
        str(src_mp4),
    ], capture_output=True, text=True, timeout=30)
    assert res.returncode == 0

    with TestClient(server.app) as client:
        prj = client.post("/projects", json={"name": "Hook Test", "content_profile": "general"}).json()
        pid = prj["id"]
        now = db.now()
        sid, cid = "sess-hook-1", "clip-hook-1"
        with db.conn() as c:
            c.execute(
                "INSERT INTO sessions(id, project_id, source_type, source_path, title, duration_s, width, height, stage, output_dir, created_at, updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (sid, pid, "file", str(src_mp4), "Hook Demo", 5.0, 1280, 720, "review", str(tmp_path / "out"), now, now),
            )
            c.execute(
                "INSERT INTO clips(id, session_id, rank, start_s, end_s, hook_title, score_total, score_hook, score_flow, score_value, reason, review_status, created_at, updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (cid, sid, 1, 0.0, 4.5, "CUSTOM HOOK TITLE", 85, 30, 25, 30, "test", "approved", now, now),
            )

        # Save independent hook_style with empty transcript (must work independently of subtitles!)
        hook_style = {
            "font_family": "Anton",
            "font_size": 96,
            "position_y": 0.22,
            "alignment": "left",
            "color": "#FFE600",
            "bg_color": "#0A0A0A",
            "box": True,
            "duration_s": 4.0,
        }
        p = client.patch(f"/clips/{cid}", json={
            "hook_title": "CUSTOM HOOK TITLE",
            "title_overlay": True,
            "subtitle_on": False,
            "hook_style": hook_style,
        })
        assert p.status_code == 200

        # Verify persistence & effective-config
        eff = client.get(f"/clips/{cid}/effective-config").json()
        assert eff["title_overlay"] is True
        assert eff["hook_style"]["font_family"] == "Anton"
        assert eff["hook_style"]["font_size"] == 96
        assert eff["hook_style"]["position_y"] == 0.22
        assert eff["hook_style"]["alignment"] == "left"
        assert eff["hook_style"]["duration_s"] == 4.0

        # Verify POST /clips/{cid}/preview returns JPEG with hook overlay even with 0 transcript words
        prev = client.post(f"/clips/{cid}/preview", json={
            "hook_title": "CUSTOM HOOK TITLE",
            "title_overlay": True,
            "subtitle_on": False,
            "hook_style": hook_style,
            "timestamp": 1.0,
        })
        assert prev.status_code == 200 and prev.content[:2] == b"\xff\xd8"

        # Verify ASS generation contains exact Hook Style & Dialogue timing (4.0s, \an4 left, Anton)
        ass_txt = captions.build_ass(
            [], 0.0, 4.5, 1080, 1920,
            subtitles=False, title="CUSTOM HOOK TITLE", hook_style=hook_style,
        )
        assert "Style: Title,Anton,96," in ass_txt
        assert "\\an4\\pos(86,422)" in ass_txt
        assert "0:00:04.00,Title" in ass_txt

        # Real FFmpeg render with independent Hook Caption
        clip_row = db.one("SELECT * FROM clips WHERE id=?", (cid,))
        out_mp4 = tmp_path / "out" / "hook_rendered.mp4"
        render.render_clip(src_mp4, 1280, 720, clip_row, [], out_mp4, tmp_path / "work", Job(), source_dur=5.0)
        assert out_mp4.is_file() and out_mp4.stat().st_size > 10_000
        info = probe(out_mp4)
        assert info["width"] == 1080 and info["height"] == 1920


def test_temporal_face_tracking_scenarios():
    """Verify moving left-to-right, vertical movement, gap bridging, dual-face, and no-face fallback."""
    import tracking  # noqa: E402

    # 1. Moving left-to-right across 4s (8 fps = 32 frames): cx moves 0.18 -> 0.82
    ss_lr = [
        (i / 8.0, [{"cx": 0.18 + (0.64 * i / 31.0), "cy": 0.40, "w": 0.10, "h": 0.16, "sc": 0.95}], None)
        for i in range(32)
    ]
    mpath_lr = tracking._temporal_primary_path(ss_lr, 0.0, 4.0)
    assert len(mpath_lr) >= 3, f"Expected multiple smoothed tracking keyframes, got {mpath_lr}"
    assert mpath_lr[0]["cx"] < 0.35 and mpath_lr[-1]["cx"] > 0.65

    segs_lr = tracking.layout_segments(
        {"shots": [{"s": 0.0, "e": 4.0, "tracks": [], "motion_path": mpath_lr}]},
        9 / 16, 1920, 1080, allow_dual=True,
    )
    assert len(segs_lr) >= 3
    # Crop box X coordinate must pan from left side toward right side
    x_positions = [sg["boxes"][0][2] for sg in segs_lr]
    assert x_positions[0] < 350 and x_positions[-1] > 850, f"Crop did not follow moving face: {x_positions}"

    # 2. Temporary disappearance (1.0s gap in middle) and reappearance -> bridged smoothly
    ss_gap = []
    for i in range(32):
        t = i / 8.0
        if 1.2 <= t <= 2.2:
            ss_gap.append((t, [], None))
        else:
            ss_gap.append((t, [{"cx": 0.25 if t < 1.2 else 0.75, "cy": 0.42, "w": 0.10, "h": 0.16, "sc": 0.95}], None))
    mpath_gap = tracking._temporal_primary_path(ss_gap, 0.0, 4.0)
    assert len(mpath_gap) >= 2
    assert mpath_gap[0]["s"] == 0.0 and mpath_gap[-1]["e"] == 4.0

    # 3. Two visible faces -> dual split-screen preserved
    ss_dual = [
        (i / 8.0, [
            {"cx": 0.20, "cy": 0.40, "w": 0.10, "h": 0.16, "sc": 0.95},
            {"cx": 0.80, "cy": 0.40, "w": 0.10, "h": 0.16, "sc": 0.95},
        ], None)
        for i in range(16)
    ]
    tracks_dual = tracking._tracks(ss_dual)
    assert len(tracks_dual) == 2
    segs_dual = tracking.layout_segments(
        {"shots": [{"s": 0.0, "e": 2.0, "tracks": tracks_dual, "motion_path": []}]},
        9 / 16, 1920, 1080, allow_dual=True,
    )
    assert segs_dual[0]["kind"] == "dual"

    # 4. No visible face -> graceful center-crop fallback
    ss_none = [(i / 8.0, [], None) for i in range(16)]
    assert tracking._temporal_primary_path(ss_none, 0.0, 2.0) == []
    segs_none = tracking.layout_segments(
        {"shots": [{"s": 0.0, "e": 2.0, "tracks": [], "motion_path": []}]},
        9 / 16, 1920, 1080, allow_dual=True,
    )
    assert segs_none[0]["kind"] == "single"


def test_real_footage_yunet_face_tracking(tmp_path):
    """Run real YuNet + OpenCV face tracking on actual local video footage using bundled engine Python."""
    real_dir = Path(r"D:\Projects\Clips\Youtube-Source")
    mp4s = list(real_dir.glob("*.mp4")) if real_dir.is_dir() else []
    if not mp4s:
        return  # Skip cleanly if user's local video is not present

    eng_py = ROOT / "engine" / "python" / "python.exe"
    py_exe = str(eng_py) if eng_py.is_file() else sys.executable
    src = mp4s[0]
    code = (
        "import json, sys; from pathlib import Path; "
        f"sys.path.insert(0, r'{str(ROOT / 'backend')}'); "
        "import tracking; from proc import Job, probe; "
        "ys = tracking.yunet_status(); assert ys['available'], ys; "
        f"src = Path(r'{str(src)}'); info = probe(src); "
        "dur = min(8.0, float(info.get('duration') or 8.0)); "
        "res = tracking.analyze(src, 2.0, dur, info['width'], info['height'], Job(), src_fps=info.get('fps') or 30.0); "
        "assert not res.get('degraded'), res; "
        "assert res['samples'] > 10 and res['detected_frames'] > 0 and res['tracking_status'] == 'active', res; "
        "print(json.dumps({'samples': res['samples'], 'detected_frames': res['detected_frames'], 'status': res['tracking_status'], 'shots': len(res['shots'])}))"
    )
    proc = subprocess.run([py_exe, "-c", code], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, f"Real-footage YuNet tracking failed:\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}"
    summary = json.loads(proc.stdout.strip().splitlines()[-1])
    assert summary["status"] == "active" and summary["detected_frames"] > 0
