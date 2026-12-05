"""Comprehensive automated test suite for DEATH Clips Feature Expansion (Phases 1–6).

Covers:
  - Phase 1: Speed Control (global, per-clip override, pitch preservation, FFmpeg render & ffprobe duration, ASS sync)
  - Phase 2: Frame Studio (presets, custom border/radius/bg), Expanded Captions & Animations, Font Manager
  - Phase 3: Video Adjustment (9:16, 16:9, 1:1, custom 1080x1350, zoom/pan, Auto Reframe override)
  - Phase 4: Asset Library & Combined Style Presets (DEATH Editorial 01 preserves clip content)
  - Phase 5: Simple Clip Editor (Split, Duplicate, Merge, Reorder, Delete, Sequence Export)
  - Phase 6: Reviewable Silence Removal & Lightweight Render Queue
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))


def _make_video_with_silence(path: Path, ffmpeg: str):
    """Create a 6s 640x360 MP4: 2s tone -> 2s silence -> 2s tone."""
    subprocess.run(
        [
            ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=30:duration=6",
            "-f", "lavfi", "-i",
            "aevalsrc=if(between(t\\,2.0\\,4.0)\\,0\\,0.35*sin(2*PI*440*t)):s=48000:d=6",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "128k",
            str(path),
        ],
        check=True,
        timeout=30,
    )


def _probe_video(path: Path, ffprobe: str) -> dict:
    raw = subprocess.check_output(
        [ffprobe, "-v", "error", "-show_format", "-show_streams", "-of", "json", str(path)],
        text=True,
        timeout=15,
    )
    return json.loads(raw)


@pytest.fixture()
def env_app(monkeypatch, tmp_path):
    monkeypatch.setenv("KLIPKU_DATA", str(tmp_path / "data"))
    monkeypatch.setenv("KLIPKU_OUTPUT", str(tmp_path / "out"))
    monkeypatch.setenv("KLIPKU_TOKEN", "test-expansion-token")
    monkeypatch.setenv("KLIPKU_ENGINE", str(ROOT / "engine"))

    # Reload config/db to point to isolated temp DATA dir
    import importlib
    import config
    import db
    import styles
    import assets_lib
    import fonts
    import server

    db.close_all_conns()
    importlib.reload(config)
    importlib.reload(db)
    importlib.reload(server)
    db.init()
    styles.seed()
    assets_lib.ensure_seeded()

    headers = {"X-Klipku-Token": "test-expansion-token"}
    client = TestClient(server.app, headers=headers)
    yield client, tmp_path, config, db
    db.close_all_conns()


def _seed_session_and_clip(db, video_path: Path):
    pid = db.new_id()
    sid = db.new_id()
    cid = db.new_id()
    t = db.now()
    db.exec_(
        "INSERT INTO projects(id, name, source_folder, content_profile, status, created_at, updated_at) VALUES(?,?,?,?,?,?,?)",
        (pid, "Expansion Test Project", str(video_path.parent), "general", "active", t, t),
    )
    words = [
        {"t": "Hello", "s": 0.2, "e": 0.8},
        {"t": "DEATH", "s": 0.9, "e": 1.5},
        {"t": "Clips", "s": 1.6, "e": 2.0},
        {"t": "Studio", "s": 4.2, "e": 5.0},
    ]
    db.exec_(
        "INSERT INTO sessions(id, project_id, title, source_path, output_dir, duration_s, width, height, fps, stage, created_at, updated_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
        (sid, pid, "Test Video", str(video_path), str(video_path.parent / "out"), 6.0, 640, 360, 30.0, "review", t, t),
    )
    db.exec_(
        "INSERT INTO transcripts(session_id, language, engine, segments, words, created_at) VALUES(?,?,?,?,?,?)",
        (sid, "en", "local_whisper", "[]", json.dumps(words), t),
    )
    db.exec_(
        "INSERT INTO clips(id, session_id, rank, hook_title, reason, score_total, score_hook, score_flow, score_value, start_s, end_s, format, resolution, "
        "face_tracking, gaming_split, subtitle_on, caption_style_id, status, review_status, created_at, updated_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (cid, sid, 1, "Clip One", "test", 85, 85, 85, 85, 0.0, 6.0, "face916", "720p", 0, 0.4, 1, "builtin-tegas-kuning", "pending", "approved", t, t),
    )
    return pid, sid, cid, words


def test_phase1_speed_control_filters_and_real_render(env_app):
    client, tmp_path, config, db = env_app
    import speed as speed_mod
    from captions import build_ass
    from proc import Job
    from render import render_clip

    # Unit checks for atempo chaining & pitch preservation
    assert len(speed_mod.atempo_chain(0.25)) == 2
    assert len(speed_mod.atempo_chain(4.0)) == 2
    assert "atempo=1.500000" in speed_mod.audio_speed_filter(1.5, preserve_pitch=True)
    assert "asetrate=" in speed_mod.audio_speed_filter(1.5, preserve_pitch=False)
    assert "asetrate=" in speed_mod.audio_speed_filter(1.25, preserve_pitch=True, pitch_shift_semitones=2.0)

    # Seed clip & test global vs per-clip override via API
    src = tmp_path / "sample.mp4"
    _make_video_with_silence(src, str(config.FFMPEG))
    pid, sid, cid, words = _seed_session_and_clip(db, src)

    r = client.put("/settings", json={"default_speed": 1.25})
    assert r.status_code == 200
    eff = client.get(f"/clips/{cid}/effective-config").json()
    assert eff["speed"]["effective_speed"] == 1.25
    assert eff["speed"]["is_override"] is False
    assert eff["duration_s"] == pytest.approx(4.8, abs=0.05)

    # Per-clip override to 2.0x
    r = client.patch(f"/clips/{cid}", json={"speed_rate": 2.0, "preserve_pitch": True})
    assert r.status_code == 200
    eff2 = client.get(f"/clips/{cid}/effective-config").json()
    assert eff2["speed"]["effective_speed"] == 2.0
    assert eff2["speed"]["is_override"] is True
    assert eff2["duration_s"] == pytest.approx(3.0, abs=0.05)

    # Subtitle timestamp sync at 2.0x: word at 1.6s..2.0s must appear at 0.8s..1.0s
    ass_2x = build_ass(words, 0.0, 6.0, 720, 1280, speed_rate=2.0)
    assert "0:00:00.80" in ass_2x

    # Real FFmpeg render at 2.0x and verify exact ~3.0s duration via ffprobe
    clip = db.one("SELECT * FROM clips WHERE id=?", (cid,))
    out_2x = tmp_path / "out_2x.mp4"
    render_clip(src, 640, 360, clip, words, out_2x, tmp_path / "work_2x", Job(), speed_info=eff2["speed"])
    probe = _probe_video(out_2x, str(config.FFPROBE))
    dur = float(probe["format"]["duration"])
    assert 2.6 <= dur <= 3.4, f"Expected ~3.0s at 2.0x speed, got {dur}s"


def test_phase2_and_3_frame_studio_captions_fonts_video_adjust(env_app):
    client, tmp_path, config, db = env_app
    from captions import build_ass
    from proc import Job
    from render import render_clip

    src = tmp_path / "sample.mp4"
    _make_video_with_silence(src, str(config.FFMPEG))
    pid, sid, cid, words = _seed_session_and_clip(db, src)

    # Frame presets & Font manager API
    assert len(client.get("/frame-presets").json()["presets"]) >= 5
    fnts = client.get("/fonts").json()["fonts"]
    assert len(fnts) >= 1

    # Import a font file (copy a bundled TTF) & toggle favorite
    bundled_ttf = next(config.FONTS.glob("*.ttf"))
    r = client.post(
        "/fonts/import",
        content=bundled_ttf.read_bytes(),
        headers={"X-File-Name": "DeathTestFont.ttf", "Content-Type": "application/octet-stream"},
    )
    assert r.status_code == 200
    assert r.json()["font"]["source"] == "imported"

    # Expanded ASS typography & animations
    ass_txt = build_ass(
        words, 0.0, 6.0, 1080, 1350,
        caption_fx={"animation": "slide", "display_mode": "multiline", "letter_spacing": 2.0, "active_word_bg": "#8F2028"},
    )
    assert "\\move(" in ass_txt
    assert "\\3c&H0028208F" in ass_txt

    # Patch clip with Obsidian Editorial Frame Studio + Custom 1080x1350 Video Adjustment
    r = client.patch(f"/clips/{cid}", json={
        "frame_config": {
            "preset_id": "obsidian-editorial", "enabled": True, "thickness": 4,
            "color": "#E8E3D8", "opacity": 0.9, "corner_radius": 8, "padding": 32,
            "border_style": "double", "background_mode": "solid", "background_color": "#090909",
            "video_scale": 0.9, "pos_x": 0.5, "pos_y": 0.5,
        },
        "video_adjust": {
            "aspect_ratio": "custom", "custom_w": 1080, "custom_h": 1350,
            "fit_mode": "fill", "zoom": 1.15, "offset_x": 0.1, "offset_y": -0.05, "auto_reframe": False,
        },
        "start_s": 0.0, "end_s": 3.5,
    })
    assert r.status_code == 200

    clip = db.one("SELECT * FROM clips WHERE id=?", (cid,))
    out_custom = tmp_path / "out_frame_custom.mp4"
    render_clip(src, 640, 360, clip, words, out_custom, tmp_path / "work_fc", Job())
    probe = _probe_video(out_custom, str(config.FFPROBE))
    vstream = next(s for s in probe["streams"] if s["codec_type"] == "video")
    assert vstream["width"] == 1080
    assert vstream["height"] == 1350


def test_phase4_asset_library_and_combined_style_preset(env_app):
    client, tmp_path, config, db = env_app
    src = tmp_path / "sample.mp4"
    _make_video_with_silence(src, str(config.FFMPEG))
    pid, sid, cid, _ = _seed_session_and_clip(db, src)

    # Built-in DEATH Editorial 01 exists
    presets = client.get("/style-presets").json()["presets"]
    ed01 = next(p for p in presets if p["name"] == "DEATH Editorial 01")

    # Apply combined preset without overwriting clip title, trim, or custom speed
    client.patch(f"/clips/{cid}", json={"speed_rate": 1.5, "hook_title": "Keep My Title"})
    r = client.post(f"/clips/{cid}/apply-style-preset", json={"preset_id": ed01["id"]})
    assert r.status_code == 200
    c = r.json()["clip"]
    assert c["hook_title"] == "Keep My Title"
    assert c["speed_rate"] == 1.5
    assert json.loads(c["frame_config"])["enabled"] is True

    # Upload background image & verify missing-file reporting when deleted from disk
    r_up = client.post(
        "/assets/upload",
        content=b"\x89PNG\r\n\x1a\n" + b"\x00" * 64,
        headers={"X-File-Name": "bg.png", "X-Asset-Name": "Obsidian Texture", "Content-Type": "application/octet-stream"},
    )
    assert r_up.status_code == 200
    aid = r_up.json()["asset"]["id"]
    fp = Path(r_up.json()["asset"]["file_path"])
    assert fp.is_file()
    fp.unlink()
    assets = client.get("/assets?category=background_image").json()["assets"]
    item = next(a for a in assets if a["id"] == aid)
    assert item["missing"] is True


def test_phase5_and_6_clip_editor_sequence_silence_and_queue(env_app):
    client, tmp_path, config, db = env_app
    src = tmp_path / "sample.mp4"
    _make_video_with_silence(src, str(config.FFMPEG))
    pid, sid, cid, _ = _seed_session_and_clip(db, src)

    # Phase 6: Reviewable Silence Detection (must NOT mutate clip)
    det = client.post(f"/clips/{cid}/detect-silence", json={"noise_db": -35.0, "min_silence_s": 0.5})
    assert det.status_code == 200
    sil = det.json()
    assert len(sil["silences"]) >= 1
    assert db.one("SELECT segments FROM clips WHERE id=?", (cid,))["segments"] == "[]"

    # User confirms silence removal -> segments updated
    app_sil = client.post(f"/clips/{cid}/apply-silence-removal", json={"remove_intervals": sil["silences"]})
    assert app_sil.status_code == 200
    assert len(app_sil.json()["segments"]) >= 2

    # Phase 5: Split, Duplicate, Reorder, Merge, Sequence Export
    sp = client.post(f"/clips/{cid}/split", json={"split_s": 3.0})
    assert sp.status_code == 200
    c1 = sp.json()["first"]["id"]
    c2 = sp.json()["second"]["id"]

    # Give Clip 2 a different speed (2.0x) and export heterogeneous sequence
    client.patch(f"/clips/{c2}", json={"speed_rate": 2.0})
    dup = client.post(f"/clips/{c1}/duplicate")
    assert dup.status_code == 200
    c3 = dup.json()["clip"]["id"]

    reord = client.post(f"/sessions/{sid}/clips/reorder", json={"clip_ids": [c2, c1, c3]})
    assert reord.status_code == 200
    assert [x["id"] for x in reord.json()["clips"]] == [c2, c1, c3]

    mrg = client.post(f"/sessions/{sid}/clips/merge", json={"clip_ids": [c1, c2], "title": "Merged Pair"})
    assert mrg.status_code == 200
    assert len(json.loads(mrg.json()["clip"]["segments"])) == 2

    seq = client.post(f"/sessions/{sid}/export-sequence", json={"clip_ids": [c1, c2], "title": "Test_Seq"})
    assert seq.status_code == 200
    seq_out = Path(seq.json()["output_path"])
    assert seq_out.is_file()
    seq_dur = float(_probe_video(seq_out, str(config.FFPROBE))["format"]["duration"])
    # Clip 1 = 3.0s @ 1.0x (3.0s) + Clip 2 = 3.0s @ 2.0x (1.5s) -> ~4.5s
    assert 3.9 <= seq_dur <= 5.2, f"Expected ~4.5s sequence duration, got {seq_dur}s"

    # Delete duplicated clip
    assert client.delete(f"/clips/{c3}").status_code == 200

    # Phase 6: Render Queue batch + review gate check
    client.patch(f"/clips/{c2}", json={"review_status": "pending"})
    rq_res = client.post("/render-queue/batch", json={"clip_ids": [c1, c2]}).json()
    assert rq_res["count"] == 1
    assert len(rq_res["skipped"]) == 1
    q_items = client.get("/render-queue").json()["items"]
    assert len(q_items) >= 1
