"""Acceptance tests for Phase 10: Complete Transcription & Subtitle System Overhaul."""
from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))


def test_whisper_catalog_mixed_language_and_quality_classifier():
    import whisper_local  # noqa: E402

    # Model catalog includes tiny, base, small, medium, large-v3 with size & RAM metadata
    for k in ("tiny", "base", "small", "medium", "large-v3"):
        assert k in whisper_local.MODELS
        assert whisper_local.MODELS[k]["size_mb"] > 0
        assert whisper_local.MODELS[k]["min_ram_mb"] >= 1024

    # Mixed mode never locks a single language
    assert whisper_local._normalize_language_mode("mixed") == ("mixed", None)
    assert whisper_local._normalize_language_mode(None) == ("mixed", None)
    assert whisper_local._normalize_language_mode("id") == ("id", "id")
    assert whisper_local._normalize_language_mode("en") == ("en", "en")

    # Diagnostic quality classification (no fake accuracy %)
    q_ok, _ = whisper_local.classify_segment_quality("Kita improve workflow ini", 0.0, 2.5, -0.3, 0.1, 1.2)
    assert q_ok == "ok"
    q_hal, _ = whisper_local.classify_segment_quality("Terima kasih sudah menonton", 0.0, 2.0, -0.5, 0.2, 1.1)
    assert q_hal == "possible_hallucination"
    q_rep, _ = whisper_local.classify_segment_quality("ya ya ya ya ya ya ya ya", 0.0, 2.0, -0.4, 0.1, 2.5)
    assert q_rep == "possible_hallucination"
    q_unc, _ = whisper_local.classify_segment_quality("hmm", 0.0, 1.0, -0.4, 0.80, 1.0)
    assert q_unc == "uncertain"
    q_rev, _ = whisper_local.classify_segment_quality("Kata kurang jelas di sini", 0.0, 2.0, -1.1, 0.2, 1.2)
    assert q_rev == "needs_review"

    # Overlapped chunking preserves chronological bounds
    chunks = whisper_local.chunk_ranges(300.0, chunk_s=120.0, overlap_s=2.0)
    assert len(chunks) == 3
    assert chunks[0] == (0.0, 120.0, 0.0)
    assert chunks[1][0] == 118.0 and chunks[1][2] == 120.0


def test_segment_editing_preserves_manual_corrections_on_retranscribe(tmp_path, monkeypatch):
    monkeypatch.setenv("KLIPKU_DATA", str(tmp_path / "data"))
    monkeypatch.setenv("KLIPKU_OUTPUT", str(tmp_path / "out"))

    import config  # noqa: E402
    import db  # noqa: E402
    import server  # noqa: E402
    import whisper_local  # noqa: E402
    from fastapi.testclient import TestClient  # noqa: E402

    monkeypatch.setattr(config, "DATA", tmp_path / "data")
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "data" / "klipku.db")
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "data" / "klipku.db")
    monkeypatch.setattr(server, "TOKEN", "")

    (tmp_path / "data").mkdir(parents=True, exist_ok=True)
    db.close_all_conns()
    db.init()

    src_mp4 = tmp_path / "demo.mp4"
    res = subprocess.run([
        str(config.FFMPEG), "-y", "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", "color=c=#111827:s=640x360:d=6",
        "-f", "lavfi", "-i", "sine=frequency=440:duration=6",
        "-c:v", "libx264", "-c:a", "aac", str(src_mp4),
    ], capture_output=True, text=True, timeout=30)
    assert res.returncode == 0

    with TestClient(server.app) as client:
        prj = client.post("/projects", json={"name": "Seg Edit Test", "content_profile": "general"}).json()
        now = db.now()
        sid = "sess-seg-edit"
        init_segs = [
            {"id": "seg-1", "s": 0.0, "e": 2.5, "text": "Jadi basicly kita mulai", "original_text": "Jadi basicly kita mulai", "source": "auto", "quality": "needs_review", "quality_reasons": ["logprob rendah"]},
            {"id": "seg-2", "s": 2.6, "e": 5.5, "text": "Sistemnya working properly", "original_text": "Sistemnya working properly", "source": "auto", "quality": "ok", "quality_reasons": []},
        ]
        init_words = [
            {"t": "Jadi", "s": 0.0, "e": 0.6}, {"t": "basicly", "s": 0.6, "e": 1.3}, {"t": "kita", "s": 1.3, "e": 1.9}, {"t": "mulai", "s": 1.9, "e": 2.5},
            {"t": "Sistemnya", "s": 2.6, "e": 3.5}, {"t": "working", "s": 3.5, "e": 4.5}, {"t": "properly", "s": 4.5, "e": 5.5},
        ]
        with db.conn() as c:
            c.execute(
                "INSERT INTO sessions(id, project_id, source_type, source_path, title, duration_s, width, height, stage, output_dir, created_at, updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (sid, prj["id"], "file", str(src_mp4), "Demo", 6.0, 640, 360, "review", str(tmp_path / "out"), now, now),
            )
            c.execute(
                "INSERT INTO transcripts(session_id, engine, words, segments, status, language, duration_s, created_at) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (sid, "faster-whisper:tiny", json.dumps(init_words), json.dumps(init_segs), "ok", "id", 0.3, now),
            )

        # 1. Edit seg-1 manually -> preserves original_text and marks source='edited'
        ed = client.patch(f"/sessions/{sid}/transcript/segments/seg-1", json={"text": "Jadi basically kita mulai"})
        assert ed.status_code == 200
        seg1 = ed.json()["segment"]
        assert seg1["source"] == "edited"
        assert seg1["original_text"] == "Jadi basicly kita mulai"
        assert seg1["text"] == "Jadi basically kita mulai"
        assert seg1["quality"] == "ok"

        # 2. Full re-transcription with preserve_edits=True MUST NOT overwrite user-edited seg-1
        monkeypatch.setattr(whisper_local, "installed", lambda name: True)
        monkeypatch.setattr(
            whisper_local,
            "transcribe_offline",
            lambda *a, **kw: {
                "engine": "faster-whisper:tiny",
                "model": "tiny",
                "language": "id",
                "words": [
                    {"t": "WRONG", "s": 0.2, "e": 1.0},
                    {"t": "Sistemnya", "s": 2.6, "e": 3.5}, {"t": "sudah", "s": 3.5, "e": 4.5}, {"t": "ready", "s": 4.5, "e": 5.5},
                ],
                "segments": [
                    {"id": "seg-1", "s": 0.0, "e": 2.5, "text": "WRONG AUTO OVERWRITE", "original_text": "WRONG AUTO OVERWRITE", "source": "auto", "quality": "ok", "quality_reasons": []},
                    {"id": "seg-2", "s": 2.6, "e": 5.5, "text": "Sistemnya sudah ready", "original_text": "Sistemnya sudah ready", "source": "auto", "quality": "ok", "quality_reasons": []},
                ],
                "status": "ok",
                "error": None,
                "duration_s": 0.2,
            },
        )
        r_re = client.post(f"/sessions/{sid}/transcribe", json={"model": "tiny", "language": "mixed", "preserve_edits": True})
        assert r_re.status_code == 200
        for _ in range(30):
            st = client.get(f"/sessions/{sid}/transcript").json()
            if not st["running"]:
                break
            time.sleep(0.1)
        assert st["status"] == "ok"
        assert st["segments"][0]["text"] == "Jadi basically kita mulai"
        assert st["segments"][0]["source"] == "edited"
        assert st["segments"][1]["text"] == "Sistemnya sudah ready"


def test_subtitle_positioning_decoupled_from_facecam_and_typography_parity(tmp_path, monkeypatch):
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

    # 1. All built-in styles default to lower-center (position_y = 0.75)
    for st in styles.all_():
        assert st["position_y"] == 0.75

    # 2. video_graph returns pos=None for BOTH gaming916 (facecam) and face916 (dual shot)
    _, pos_gaming = render.video_graph("gaming916", 1920, 1080, 1080, 1920, gaming_split=0.40)
    assert pos_gaming is None, "Gaming facecam must NOT override subtitle vertical position"

    dual_analysis = {
        "shots": [{
            "s": 0.0, "e": 5.0,
            "tracks": [
                {"cx": 0.2, "cy": 0.4, "w": 0.1, "h": 0.15, "presence": 0.9},
                {"cx": 0.8, "cy": 0.4, "w": 0.1, "h": 0.15, "presence": 0.9},
            ],
        }]
    }
    _, pos_dual = render.video_graph("face916", 1920, 1080, 1080, 1920, analysis=dual_analysis)
    assert pos_dual is None, "Dual-face tracking must NOT override subtitle vertical position"

    # 3. Default ASS placement at 1080x1920 is lower-center: X=540 (50%), Y=1440 (75%)
    words = [{"t": "Halo", "s": 0.2, "e": 0.8}, {"t": "world", "s": 0.9, "e": 1.5}]
    ass_def = captions.build_ass(words, 0.0, 3.0, 1080, 1920, style=styles.get(styles.DEFAULT_ID))
    assert "\\an5\\pos(540,1440)" in ass_def

    # 4. Resolution independence: 720x1280 still places subtitle at 50% X (360) and 75% Y (960)
    ass_720 = captions.build_ass(words, 0.0, 3.0, 720, 1280, style=styles.get(styles.DEFAULT_ID))
    assert "\\an5\\pos(360,960)" in ass_720

    # 5. Custom position_y=0.82, font_size=104, alignment=left, bold=True, max_width_pct=0.80 -> exact ASS + independent Hook
    fx = {
        "position_y": 0.82,
        "font_size": 104,
        "bold": True,
        "alignment": "left",
        "max_width_pct": 0.80,
        "safe_margin_pct": 0.06,
        "shadow_px": 4,
        "animation": "pop",
        "highlight_mode": "word",
    }
    hs = {
        "font_family": "Anton",
        "font_size": 88,
        "position_y": 0.12,
        "alignment": "center",
        "color": "#FFE600",
        "bg_color": "#000000",
        "box": True,
        "bold": True,
        "shadow_px": 3,
        "duration_s": 3.5,
    }
    ass_custom = captions.build_ass(
        words, 0.0, 4.0, 1080, 1920,
        style=styles.get(styles.DEFAULT_ID),
        subtitles=True,
        title="HOOK INDEPENDENT",
        caption_fx=fx,
        hook_style=hs,
    )
    # Cap: font_size=104, bold=-1, shadow=4, an=4 (left), MarginL/R=108 (10% of 1080), Y=round(1920*0.82)=1574
    assert ",104," in ass_custom
    assert "\\an4\\pos(108,1574)" in ass_custom
    # Title (Hook): Anton, 88, independent Y=round(1920*0.12)=230, duration=3.5s
    assert "Style: Title,Anton,88," in ass_custom
    assert "\\an5\\pos(540,230)" in ass_custom
    assert "0:00:03.50,Title" in ass_custom
