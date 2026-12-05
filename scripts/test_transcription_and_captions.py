"""Regression & real-media tests for Post-Release Bugfix:
BUG 1 — Transcription & subtitle pipeline (status, explicit transcribe, persistence, ASS/FFmpeg render)
BUG 2 — Caption adjustment controls (custom styles, caption_fx, preview crash fix, effective config, FFmpeg ASS output)
"""
from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))


def _make_real_speech_video(tmp_path: Path, ffmpeg: Path) -> Path:
    """Create a real 6-second 720p MP4 with audible speech (or tone fallback) via bundled FFmpeg."""
    wav = tmp_path / "speech.wav"
    mp4 = tmp_path / "speech_demo.mp4"
    # Try Windows SAPI TTS for real audible English speech
    ps = (
        "Add-Type -AssemblyName System.Speech; "
        "$sp = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
        f"$sp.SetOutputToWaveFile('{str(wav)}'); "
        "$sp.Speak('Hello everyone. Welcome to Klipku local video clipping studio.'); "
        "$sp.Dispose()"
    )
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, timeout=20)
    if wav.is_file() and wav.stat().st_size > 1000:
        cmd = [
            str(ffmpeg), "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "color=c=#101828:s=1280x720:d=6",
            "-i", str(wav),
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
            str(mp4),
        ]
    else:
        cmd = [
            str(ffmpeg), "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "color=c=#101828:s=1280x720:d=6",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=6",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
            str(mp4),
        ]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    assert res.returncode == 0, f"FFmpeg failed creating test video: {res.stderr}"
    return mp4


def test_transcription_status_missing_model_and_edge_cases(tmp_path, monkeypatch):
    monkeypatch.setenv("KLIPKU_DATA", str(tmp_path / "data"))
    monkeypatch.setenv("KLIPKU_OUTPUT", str(tmp_path / "out"))

    import config  # noqa: E402
    import db  # noqa: E402
    import pipeline  # noqa: E402
    import server  # noqa: E402
    import whisper_local  # noqa: E402
    from fastapi.testclient import TestClient  # noqa: E402

    monkeypatch.setattr(config, "DATA", tmp_path / "data")
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "data" / "klipku.db")
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "data" / "klipku.db")
    monkeypatch.setattr(whisper_local, "ROOT", tmp_path / "data" / "models")
    monkeypatch.setattr(server, "TOKEN", "")

    (tmp_path / "data").mkdir(parents=True, exist_ok=True)
    db.close_all_conns()
    db.init()

    src_mp4 = _make_real_speech_video(tmp_path, Path(config.FFMPEG))

    with TestClient(server.app) as client:
        prj = client.post("/projects", json={"name": "Transcript Edge Test", "content_profile": "general"}).json()
        pid = prj["id"]
        now = db.now()
        sid = "sess-tr-edge"
        cid = "clip-tr-edge"
        with db.conn() as c:
            c.execute(
                "INSERT INTO sessions(id, project_id, source_type, source_path, title, duration_s, width, height, stage, output_dir, created_at, updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (sid, pid, "file", str(src_mp4), "Speech Demo", 6.0, 1280, 720, "review", str(tmp_path / "out"), now, now),
            )
            c.execute(
                "INSERT INTO clips(id, session_id, rank, start_s, end_s, hook_title, score_total, score_hook, score_flow, score_value, reason, review_status, created_at, updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (cid, sid, 1, 0.0, 5.0, "Hook", 80, 25, 25, 30, "test", "approved", now, now),
            )

        # 1. Existing project/session with no transcript row -> status='not_started'
        r0 = client.get(f"/sessions/{sid}/transcript")
        assert r0.status_code == 200
        d0 = r0.json()
        assert d0["status"] == "not_started"
        assert d0["model_installed"] is False
        assert d0["word_count"] == 0

        # 2. Explicit transcribe when Whisper model is missing -> HTTP 400 with actionable error
        r_miss = client.post(f"/sessions/{sid}/transcribe", json={"model": "base"})
        assert r_miss.status_code == 400
        assert "belum diunduh" in r_miss.json()["detail"].lower()

        # 3. Silent / no-audio video handling via _transcribe_local
        from proc import Job
        tr_no_audio = pipeline._transcribe_local(sid, {"language": "en"}, src_mp4, {"duration": 6.0, "has_audio": False}, Job(), lambda *a, **k: None)
        assert tr_no_audio["status"] == "no_audio"
        assert client.get(f"/sessions/{sid}/transcript").json()["status"] == "no_audio"

        # 4. Simulated transcription run (stubbing whisper_local.installed & transcribe_offline) -> persistence & repeated transcription
        monkeypatch.setattr(whisper_local, "installed", lambda name: True)
        sample_words = [
            {"t": "Hello", "s": 0.2, "e": 0.6},
            {"t": "everyone", "s": 0.7, "e": 1.3},
            {"t": "welcome", "s": 1.5, "e": 2.0},
            {"t": "to", "s": 2.1, "e": 2.3},
            {"t": "Klipku", "s": 2.4, "e": 3.0},
        ]
        sample_segs = [{"s": 0.2, "e": 3.0, "text": "Hello everyone welcome to Klipku"}]
        monkeypatch.setattr(
            whisper_local,
            "transcribe_offline",
            lambda src, dur, name, lang, job, ev, **kw: {
                "engine": f"faster-whisper:{name}",
                "model": name,
                "language": "en",
                "words": sample_words,
                "segments": sample_segs,
                "status": "ok",
                "error": None,
                "duration_s": 0.42,
            },
        )
        r_start = client.post(f"/sessions/{sid}/transcribe", json={"model": "base"})
        assert r_start.status_code == 200
        for _ in range(30):
            st = client.get(f"/sessions/{sid}/transcript").json()
            if not st["running"]:
                break
            time.sleep(0.1)
        assert st["status"] == "ok"
        assert st["word_count"] == 5
        assert st["segment_count"] == 1
        assert st["segments"][0]["text"] == "Hello everyone welcome to Klipku"

        # 5. Reopen / fetch /clips/{cid}/words -> transcript metadata & words persist
        w_resp = client.get(f"/clips/{cid}/words").json()
        assert len(w_resp["words"]) == 5
        assert w_resp["transcript"]["status"] == "ok"
        assert w_resp["transcript"]["segment_count"] == 1

        # 6. Repeated transcription updates cleanly
        r_again = client.post(f"/sessions/{sid}/transcribe", json={"model": "tiny"})
        assert r_again.status_code == 200
        for _ in range(30):
            st2 = client.get(f"/sessions/{sid}/transcript").json()
            if not st2["running"]:
                break
            time.sleep(0.1)
        assert st2["status"] == "ok"
        assert st2["engine"] == "faster-whisper:tiny"

        # 7. Transcription failure surfaces status='error' and non-empty error string
        def _fail(*a, **k):
            raise RuntimeError("Simulated Whisper failure")

        monkeypatch.setattr(whisper_local, "transcribe_offline", _fail)
        client.post(f"/sessions/{sid}/transcribe", json={"model": "base"})
        for _ in range(30):
            st_err = client.get(f"/sessions/{sid}/transcript").json()
            if not st_err["running"]:
                break
            time.sleep(0.1)
        assert st_err["status"] == "error"
        assert "Simulated Whisper failure" in (st_err["error"] or "")

        # 8. Cancelled transcription surfaces status='cancelled'
        def _slow_cancel(src, dur, name, lang, job, ev, **kw):
            for _ in range(50):
                job.check()
                time.sleep(0.05)
            return {"engine": "faster-whisper:base", "words": [], "segments": [], "status": "no_speech"}

        monkeypatch.setattr(whisper_local, "transcribe_offline", _slow_cancel)
        client.post(f"/sessions/{sid}/transcribe", json={"model": "base"})
        time.sleep(0.1)
        c_resp = client.post(f"/sessions/{sid}/transcribe/cancel")
        assert c_resp.status_code == 200 and c_resp.json()["cancelled"] is True
        for _ in range(30):
            st_can = client.get(f"/sessions/{sid}/transcript").json()
            if not st_can["running"]:
                break
            time.sleep(0.1)
        assert st_can["status"] == "cancelled"


def test_caption_controls_preview_and_real_ffmpeg_render(tmp_path, monkeypatch):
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

    src_mp4 = _make_real_speech_video(tmp_path, Path(config.FFMPEG))
    words = [
        {"t": "Hello", "s": 0.2, "e": 0.8},
        {"t": "Klipku", "s": 0.9, "e": 1.6},
        {"t": "Studio", "s": 1.7, "e": 2.6},
    ]

    with TestClient(server.app) as client:
        prj = client.post("/projects", json={"name": "Caption Render Test", "content_profile": "general"}).json()
        pid = prj["id"]
        now = db.now()
        sid = "sess-cap-1"
        cid = "clip-cap-1"
        with db.conn() as c:
            c.execute(
                "INSERT INTO sessions(id, project_id, source_type, source_path, title, duration_s, width, height, stage, output_dir, created_at, updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (sid, pid, "file", str(src_mp4), "Speech Demo", 6.0, 1280, 720, "review", str(tmp_path / "out"), now, now),
            )
            c.execute(
                "INSERT INTO transcripts(session_id, engine, words, segments, status, language, duration_s, created_at) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (sid, "faster-whisper:base", json.dumps(words), json.dumps([{"s": 0.2, "e": 2.6, "text": "Hello Klipku Studio"}]), "ok", "en", 0.5, now),
            )
            c.execute(
                "INSERT INTO clips(id, session_id, rank, start_s, end_s, hook_title, score_total, score_hook, score_flow, score_value, reason, review_status, created_at, updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (cid, sid, 1, 0.0, 4.0, "Caption Hook", 85, 30, 25, 30, "test", "approved", now, now),
            )

        # 1. Create custom caption style (simulating user adjusting font, size, colors, outline, position)
        st_resp = client.post("/caption-styles", json={
            "name": "Custom Bold Test",
            "font_family": "Poppins ExtraBold",
            "font_size": 84,
            "color": "#FFFFFF",
            "highlight_color": "#00FF88",
            "outline_color": "#111111",
            "outline_px": 8,
            "bold": 1,
            "uppercase": 1,
            "box": 0,
            "words_per_line": 3,
            "position_y": 0.72,
        })
        assert st_resp.status_code == 200
        custom_st = st_resp.json()

        # 2. Save custom style + caption_fx to clip
        patch_resp = client.patch(f"/clips/{cid}", json={
            "subtitle_on": True,
            "caption_style_id": custom_st["id"],
            "caption_fx": {
                "shadow_px": 5,
                "animation": "pop",
                "alignment": "left",
                "highlight_mode": "phrase",
            },
        })
        assert patch_resp.status_code == 200

        # 3. Verify persistence & effective render configuration
        eff = client.get(f"/clips/{cid}/effective-config").json()
        assert eff["subtitle_on"] is True
        assert eff.get("caption_style") == "Custom Bold Test"
        assert eff["caption_fx"]["shadow_px"] == 5
        assert eff["caption_fx"]["animation"] == "pop"
        assert eff["caption_fx"]["alignment"] == "left"
        assert eff["caption_fx"]["highlight_mode"] == "phrase"

        # 4. Verify POST /clips/{cid}/preview ("Cek frame") no longer crashes with NameError and returns valid JPEG
        prev_resp = client.post(f"/clips/{cid}/preview", json={
            "subtitle_on": True,
            "caption_style_id": custom_st["id"],
            "caption_fx": {"shadow_px": 5, "animation": "pop", "alignment": "left", "highlight_mode": "phrase"},
            "timestamp": 1.0,
        })
        assert prev_resp.status_code == 200, f"Preview failed: {prev_resp.text}"
        assert prev_resp.headers["content-type"].startswith("image/jpeg")
        assert prev_resp.content[:2] == b"\xff\xd8"

        # 5. Verify ASS generation reflects every custom setting + transcript words
        clip_row = db.one("SELECT * FROM clips WHERE id=?", (cid,))
        ass_text = captions.build_ass(
            words, 0.0, 4.0, 1080, 1920,
            style=styles.get(custom_st["id"]),
            subtitles=True,
            caption_fx=eff["caption_fx"],
        )
        assert "Poppins ExtraBold" in ass_text
        assert ",5,4," in ass_text  # shadow=5, alignment=4 (left)
        assert "\\fscx108" in ass_text  # pop animation
        assert "HELLO" in ass_text and "KLIPKU" in ass_text and "STUDIO" in ass_text

        # 6. Real FFmpeg render with burned ASS subtitles & verify output MP4
        out_mp4 = tmp_path / "out" / "rendered_with_subs.mp4"
        work_dir = tmp_path / "work"
        render.render_clip(
            src_mp4, 1280, 720, clip_row, words, out_mp4, work_dir, Job(),
            style=styles.get(custom_st["id"]), source_dur=6.0,
        )
        assert out_mp4.is_file() and out_mp4.stat().st_size > 10_000
        out_info = probe(out_mp4)
        assert out_info["width"] == 1080 and out_info["height"] == 1920
        assert (work_dir / f"clip_{cid}.ass").is_file()
        assert "HELLO" in (work_dir / f"clip_{cid}.ass").read_text(encoding="utf-8")
