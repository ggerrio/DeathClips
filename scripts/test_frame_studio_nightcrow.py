"""Automated tests for NIGHTCROW CLIPS Branded Frame & Frame Studio Repair."""
from __future__ import annotations

import importlib
import json
import subprocess
import sys
from pathlib import Path

import cv2
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))


def test_nightcrow_branded_frame_layers_and_api(monkeypatch, tmp_path):
    monkeypatch.setenv("KLIPKU_DATA", str(tmp_path / "data"))
    monkeypatch.setenv("KLIPKU_OUTPUT", str(tmp_path / "out"))
    monkeypatch.setenv("KLIPKU_TOKEN", "nc-test-token")
    monkeypatch.setenv("KLIPKU_ENGINE", str(ROOT / "engine"))

    import config
    import db
    import frame_studio
    import server
    import styles
    from proc import Job
    from render import render_clip

    db.close_all_conns()
    importlib.reload(config)
    importlib.reload(db)
    importlib.reload(server)
    db.init()
    styles.seed()

    client = TestClient(server.app, headers={"X-Klipku-Token": "nc-test-token"})

    # 1. Verify /frame-presets returns both procedural presets and NIGHTCROW CLIPS branded frame
    fp = client.get("/frame-presets").json()
    assert len(fp["presets"]) >= 5
    branded = fp["branded"]
    nc = next(b for b in branded if b["id"] == "nightcrow-clips-branded")
    assert nc["available"] is True
    assert "NIGHTCROW CLIPS" in nc["name"]

    # 2. Verify all 4 RGBA PNG layer endpoints return HTTP 200
    for layer in ("full", "base", "raven", "title"):
        r = client.get(f"/branded-frames/nightcrow-clips-branded/{layer}")
        assert r.status_code == 200
        assert r.headers["content-type"] == "image/png"

    # 3. Verify layer resolution respects raven & text visibility toggles
    fc_full = frame_studio.normalize_frame_config({"frame_type": "branded", "branded_preset_id": "nightcrow-clips-branded", "enabled": True})
    assert len(frame_studio.resolve_branded_layer_paths(fc_full)) == 1  # combined full PNG

    fc_no_raven = frame_studio.normalize_frame_config({"frame_type": "branded", "branded_preset_id": "nightcrow-clips-branded", "enabled": True, "show_raven": False, "show_brand_text": True})
    paths_nr = [p.name for p in frame_studio.resolve_branded_layer_paths(fc_no_raven)]
    assert "nightcrow_clips_frame_base.png" in paths_nr
    assert "nightcrow_clips_title_layer.png" in paths_nr
    assert "nightcrow_clips_raven_layer.png" not in paths_nr

    fc_no_text = frame_studio.normalize_frame_config({"frame_type": "branded", "branded_preset_id": "nightcrow-clips-branded", "enabled": True, "show_raven": True, "show_brand_text": False})
    paths_nt = [p.name for p in frame_studio.resolve_branded_layer_paths(fc_no_text)]
    assert "nightcrow_clips_raven_layer.png" in paths_nt
    assert "nightcrow_clips_title_layer.png" not in paths_nt

    # 4. Real FFmpeg render over bright blue video -> verify center video remains blue (genuine transparency!)
    vid = tmp_path / "blue_916.mp4"
    subprocess.run([
        str(config.FFMPEG), "-hide_banner", "-loglevel", "error", "-y",
        "-f", "lavfi", "-i", "color=c=#2050B0:s=720x1280:r=30:d=2",
        "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo:d=2",
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", str(vid),
    ], check=True)

    clip = {
        "id": "nc-blue", "format": "face916", "resolution": "720p",
        "start_s": 0.0, "end_s": 2.0, "subtitle_on": 0, "face_tracking": 0,
        "frame_config": json.dumps(fc_full),
    }
    out_mp4 = tmp_path / "nc_out.mp4"
    render_clip(vid, 720, 1280, clip, [], out_mp4, tmp_path / "work", Job())
    assert out_mp4.is_file()

    fr_png = tmp_path / "nc_frame.png"
    subprocess.run([str(config.FFMPEG), "-hide_banner", "-loglevel", "error", "-y", "-ss", "0.5", "-i", str(out_mp4), "-frames:v", "1", str(fr_png)], check=True)
    img = cv2.imread(str(fr_png))
    assert img.shape[:2] == (1280, 720)
    # Center pixel (360, 640) must show the blue underlying video unobstructed
    b, g, r_ch = img[640, 360]
    assert int(b) > int(r_ch) + 60, f"Center video obstructed! BGR=({b},{g},{r_ch})"
    db.close_all_conns()
