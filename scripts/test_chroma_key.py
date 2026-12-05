"""Automated test suite for DEATH Clips Green Screen Removal & Transparency Processing.

Validates:
  - 5-class background detection (already_transparent, green_screen, solid_non_green, flattened_graphic, manual_review)
  - OpenCV chroma-key removal + spill suppression -> genuine RGBA PNG with zero green halo
  - Preservation of intentional interior green foreground elements
  - Non-destructive preservation of original uploaded files
  - Asset Library API (/assets/upload-graphic, /assets/{aid}/reprocess-chroma, /assets/{aid}/original, /assets/{aid}/preview/*)
  - Real FFmpeg RGBA overlay compositing on video without flattening transparency
"""
from __future__ import annotations

import importlib
import json
import subprocess
import sys
from pathlib import Path

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))


def _make_green_screen_graphic(path: Path, with_interior_green_dot: bool = False):
    """Create a 320x180 bright green-screen image with a Bone white banner & dark border."""
    img = np.full((180, 320, 3), (12, 232, 16), dtype=np.uint8)  # BGR bright green
    # Bone white card in center with dark obsidian border
    cv2.rectangle(img, (40, 40), (280, 140), (20, 20, 20), -1)
    cv2.rectangle(img, (46, 46), (274, 134), (216, 227, 232), -1)
    if with_interior_green_dot:
        # Intentional isolated green emblem inside the Bone card (NOT connected to border)
        cv2.circle(img, (160, 90), 16, (20, 180, 30), -1)
    cv2.imwrite(str(path), img)


def _make_transparent_png(path: Path):
    img = np.zeros((120, 240, 4), dtype=np.uint8)
    cv2.rectangle(img, (30, 30), (210, 90), (216, 227, 232, 255), -1)
    cv2.imwrite(str(path), img)


def test_chroma_key_classification_and_removal(tmp_path):
    import chroma_key

    # 1. Already transparent PNG must be classified as already_transparent (no chroma key)
    t_png = tmp_path / "already_trans.png"
    _make_transparent_png(t_png)
    c1 = chroma_key.classify_asset(t_png)
    assert c1["classification"] == "already_transparent"
    assert c1["requires_chroma_key"] is False

    # 2. Solid non-green background
    w_png = tmp_path / "solid_white.png"
    cv2.imwrite(str(w_png), np.full((120, 240, 3), (245, 245, 245), dtype=np.uint8))
    assert chroma_key.classify_asset(w_png)["classification"] == "solid_non_green"

    # 3. Green-screen with intentional interior green dot -> border green removed, interior green preserved!
    gs_jpg = tmp_path / "gs_banner.jpg"
    _make_green_screen_graphic(gs_jpg, with_interior_green_dot=True)
    c_gs = chroma_key.classify_asset(gs_jpg)
    assert c_gs["classification"] == "green_screen"
    assert c_gs["requires_chroma_key"] is True

    out_rgba = tmp_path / "gs_banner_transparent.png"
    res = chroma_key.remove_green_screen(gs_jpg, out_rgba)
    assert res["has_alpha"] is True
    assert res["corners_transparent"] is True
    assert res["transparent_pct"] > 40.0

    rgba = cv2.imread(str(out_rgba), cv2.IMREAD_UNCHANGED)
    assert rgba.shape[2] == 4
    # Corner must be fully transparent
    assert int(rgba[5, 5, 3]) == 0
    # Intentional interior green dot at (160, 90) must remain opaque!
    assert int(rgba[90, 160, 3]) >= 240

    # Validation previews generated cleanly
    prevs = chroma_key.generate_validation_previews(out_rgba, tmp_path / "prevs", "gs_banner")
    for k in ("checkerboard", "dark", "light"):
        assert Path(prevs[k]).is_file()


def test_real_processed_production_assets_exist_and_valid():
    import chroma_key

    inv_path = ROOT / "assets" / "metadata" / "inventory.json"
    assert inv_path.is_file()
    inv = json.loads(inv_path.read_text(encoding="utf-8"))
    assert len(inv) == 4
    for item in inv:
        orig = ROOT / item["original_asset_path"]
        proc = ROOT / item["processed_asset_path"]
        assert orig.is_file(), f"Missing original: {orig}"
        assert proc.is_file(), f"Missing processed: {proc}"
        val = chroma_key.validate_transparency(proc)
        assert val["has_alpha"] is True
        assert val["corners_transparent"] is True
        assert val["residual_green_halo_pct"] < 0.25


def test_api_upload_reprocess_and_ffmpeg_rgba_overlay(monkeypatch, tmp_path):
    monkeypatch.setenv("KLIPKU_DATA", str(tmp_path / "data"))
    monkeypatch.setenv("KLIPKU_OUTPUT", str(tmp_path / "out"))
    monkeypatch.setenv("KLIPKU_TOKEN", "chroma-test-token")
    monkeypatch.setenv("KLIPKU_ENGINE", str(ROOT / "engine"))

    import config
    import db
    import styles
    import assets_lib
    import server
    from proc import Job
    from render import render_clip

    db.close_all_conns()
    importlib.reload(config)
    importlib.reload(db)
    importlib.reload(server)
    db.init()
    styles.seed()
    assets_lib.ensure_seeded()

    client = TestClient(server.app, headers={"X-Klipku-Token": "chroma-test-token"})

    # Upload a green-screen graphic -> auto-processed to RGBA PNG while original stays untouched
    gs_src = tmp_path / "upload_gs.png"
    _make_green_screen_graphic(gs_src)
    r = client.post(
        "/assets/upload-graphic",
        content=gs_src.read_bytes(),
        headers={"X-File-Name": "lowerthird_green_screen.png", "X-Asset-Category": "lower_third", "Content-Type": "application/octet-stream"},
    )
    assert r.status_code == 200
    asset = r.json()["asset"]
    assert asset["payload"]["processing_status"] == "processed"
    assert asset["payload"]["has_alpha"] is True
    assert asset["payload"]["processed_filename"].endswith("_transparent.png")
    assert Path(asset["payload"]["original_asset_path"]).is_file()
    assert Path(asset["payload"]["processed_asset_path"]).is_file()

    # Original and checkerboard preview endpoints return 200
    assert client.get(f"/assets/{asset['id']}/original").status_code == 200
    assert client.get(f"/assets/{asset['id']}/preview/checkerboard").status_code == 200

    # Manual chroma reprocess works from preserved original
    r2 = client.post(f"/assets/{asset['id']}/reprocess-chroma", json={"tolerance": 0.30, "edge_softness": 1.0, "spill_suppression": 0.95})
    assert r2.status_code == 200
    assert r2.json()["asset"]["payload"]["processing_type"] == "opencv_chroma_key_manual_refined"

    # Real FFmpeg render with transparent RGBA overlay preserves video background outside graphic
    vid = tmp_path / "src.mp4"
    subprocess.run([
        str(config.FFMPEG), "-hide_banner", "-loglevel", "error", "-y",
        "-f", "lavfi", "-i", "color=c=#204080:s=640x360:r=30:d=2",
        "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo:d=2",
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", str(vid),
    ], check=True)

    clip = {
        "id": "ovl-test", "format": "landscape", "resolution": "720p",
        "start_s": 0.0, "end_s": 2.0, "subtitle_on": 0, "face_tracking": 0,
        "frame_config": json.dumps({"enabled": False, "overlay_asset_id": asset["id"], "overlay_scale": 0.5, "overlay_x": 0.5, "overlay_y": 0.5}),
    }
    out_mp4 = tmp_path / "rendered_ovl.mp4"
    render_clip(vid, 640, 360, clip, [], out_mp4, tmp_path / "work", Job())
    assert out_mp4.is_file()

    # Extract frame and verify corner is still video blue (#204080), NOT green-screen!
    frame_png = tmp_path / "frame.png"
    subprocess.run([str(config.FFMPEG), "-hide_banner", "-loglevel", "error", "-y", "-ss", "0.5", "-i", str(out_mp4), "-frames:v", "1", str(frame_png)], check=True)
    fr = cv2.imread(str(frame_png))
    corner_bgr = fr[10, 10]
    assert int(corner_bgr[0]) > int(corner_bgr[1]) + 30, f"Expected blue video background at corner, got BGR={corner_bgr}"
    db.close_all_conns()
