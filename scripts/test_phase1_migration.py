"""Phase 1 regression, dependency-audit, Whisper, probe, render, and DB migration tests.

Run: PYTHONPATH=backend python -m pytest scripts/test_phase1_migration.py -v
"""
import json
import re
import sqlite3
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import captions
import config
import db
import detect
import proc
import render
import server
import styles
import whisper_local


# ---------------------------------------------------------------------------
# 1. Dependency & De-Clouding Audit Tests
# ---------------------------------------------------------------------------

def test_no_active_cloud_or_url_dependencies():
    removed_files = [
        ROOT / "backend" / "fetch.py",
        ROOT / "backend" / "transcribe.py",
        ROOT / "backend" / "translate.py",
        ROOT / "backend" / "keys.py",
        ROOT / "backend" / "ytdlp_update.py",
    ]
    for f in removed_files:
        assert not f.exists(), f"Removed module still exists: {f}"

    req = (ROOT / "backend" / "requirements.txt").read_text(encoding="utf-8").lower()
    assert "yt-dlp" not in req
    assert "keyring" not in req
    assert "faster-whisper" in req

    for script in ("scripts/fetch-engine.ps1", "scripts/fetch-engine.sh", "Dockerfile", "compose.yaml"):
        txt = (ROOT / script).read_text(encoding="utf-8").lower()
        assert "yt-dlp" not in txt and "yt_dlp" not in txt, f"yt-dlp found in {script}"
        assert "deno" not in txt, f"deno found in {script}"
        assert "keyring" not in txt, f"keyring found in {script}"
        assert "groq_api_key" not in txt and "gemini_api_key" not in txt, f"cloud key found in {script}"

    active_backend = [
        p for p in (ROOT / "backend").glob("*.py")
        if p.name != "test_audit_stability.py"
    ]
    forbidden_imports = re.compile(r"^\s*(?:import|from)\s+(?:yt_dlp|keyring|fetch|transcribe|translate|keys|ytdlp_update)\b", re.M)
    for p in active_backend:
        src = p.read_text(encoding="utf-8")
        assert not forbidden_imports.search(src), f"Forbidden import in {p.name}"


def test_frontend_dom_id_parity_and_no_obsolete_calls():
    html = (ROOT / "ui" / "index.html").read_text(encoding="utf-8")
    js = (ROOT / "ui" / "app.js").read_text(encoding="utf-8")
    ids_html = set(re.findall(r'id="([^"]+)"', html))
    ids_js = set(re.findall(r"\$\('([a-zA-Z0-9_-]+)'\)", js))
    assert ids_js - ids_html == set(), f"Missing DOM IDs: {ids_js - ids_html}"
    for obsolete_api in ("/settings/keys/", "/settings/cookies", "/engine/ytdlp", "/translate", "/regenerate-title"):
        assert obsolete_api not in js, f"Obsolete API call still in ui/app.js: {obsolete_api}"


# ---------------------------------------------------------------------------
# 2. Offline Whisper Foundation Tests
# ---------------------------------------------------------------------------

def test_whisper_models_and_missing_model_error():
    assert whisper_local.DEFAULT_MODEL == "base"
    assert list(whisper_local.MODELS.keys()) == ["tiny", "base", "small", "medium", "large-v3"]
    with tempfile.TemporaryDirectory() as td:
        with patch.object(whisper_local, "ROOT", Path(td)):
            st = whisper_local.status()
            assert st["base"]["default"] is True
            assert all(not v["installed"] for v in st.values())
            with pytest.raises(RuntimeError, match="belum diunduh"):
                whisper_local.transcribe_offline("dummy.mp4", 10.0, "base", None, proc.Job(), lambda *a, **k: None)


def test_whisper_bounded_chunking_and_audio_decode():
    assert whisper_local.chunk_ranges(100.0) == [(0.0, 100.0, 0.0)]
    long_chunks = whisper_local.chunk_ranges(7200.0)  # 2-hour video
    assert len(long_chunks) == 60
    assert all(dur <= whisper_local.CHUNK_S + whisper_local.CHUNK_OVERLAP_S for _, dur, _ in long_chunks)

    with tempfile.TemporaryDirectory() as td:
        mp4 = Path(td) / "speech_sim.mp4"
        subprocess.run(
            [str(config.FFMPEG), "-v", "error", "-y",
             "-f", "lavfi", "-i", "color=black:s=160x90:r=10:d=2",
             "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
             "-c:v", "libx264", "-c:a", "aac", str(mp4)],
            check=True,
        )
        arr = whisper_local.load_audio_chunk(mp4, 0.0, 2.0, proc.Job())
        assert arr.dtype.name == "float32"
        assert 31000 <= arr.size <= 33000


# ---------------------------------------------------------------------------
# 3. Local Media Probing, Silent Video, Subtitles & FFmpeg Render Tests
# ---------------------------------------------------------------------------

def test_probe_audio_silent_corrupt_missing_and_render():
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        silent = td / "silent.mp4"
        subprocess.run(
            [str(config.FFMPEG), "-v", "error", "-y",
             "-f", "lavfi", "-i", "color=blue:s=320x180:r=10:d=2",
             "-c:v", "libx264", str(silent)],
            check=True,
        )
        info = proc.probe(silent)
        assert info["has_audio"] is False
        assert info["audio_indexes"] == []
        assert (info["width"], info["height"]) == (320, 180)

        out = td / "silent_out.mp4"
        clip = {
            "id": "s1", "format": "landscape", "resolution": "720p",
            "start_s": 0.0, "end_s": 1.5, "subtitle_on": 0, "face_tracking": 0, "hook_title": "Silent",
        }
        render.render_clip(silent, 320, 180, clip, [], out, td, proc.Job(), source_dur=2.0)
        out_info = proc.probe(out)
        assert (out_info["width"], out_info["height"]) == (1280, 720)

        bad = td / "corrupt.mp4"
        bad.write_bytes(b"corrupt-bytes")
        with pytest.raises(RuntimeError, match="ffprobe"):
            proc.probe(bad)
        with pytest.raises(RuntimeError, match="tidak ditemukan"):
            proc.probe(td / "missing.mp4")


def test_captions_and_local_detect_helpers():
    words = [
        {"t": "Halo", "s": 0.1, "e": 0.4},
        {"t": "semua.", "s": 0.45, "e": 0.9},
        {"t": "Ini", "s": 2.0, "e": 2.3},
        {"t": "tes.", "s": 2.35, "e": 2.7},
    ]
    ass = captions.build_ass(words, 0.0, 3.0, 1080, 1920)
    assert "[V4+ Styles]" in ass and "Dialogue:" in ass
    units = detect.build_units(words)
    assert len(units) == 2
    assert units[0]["text"] == "Halo semua."


# ---------------------------------------------------------------------------
# 4. Database Migration & API Integration Tests
# ---------------------------------------------------------------------------

def test_fresh_and_legacy_db_migrations_and_api(tmp_path):
    legacy_sql = subprocess.check_output(
        ["git", "show", "9b1e7c6:backend/schema.sql"], cwd=ROOT, text=True, encoding="utf-8"
    )
    export_sql = (ROOT / "backend" / "export_schema.sql").read_text(encoding="utf-8")

    td = tmp_path
    old_db = td / "legacy.db"
    raw = sqlite3.connect(old_db)
    raw.executescript(legacy_sql)
    raw.executescript(export_sql)
    now = "2026-11-21T12:00:00Z"
    raw.execute(
        "INSERT INTO sessions(id,source_type,source_path,title,provider,model,transcribe_mode,stage,output_dir,created_at,updated_at) "
        "VALUES('s1','file','a.mp4','Legacy','groq','gpt','online','done','out',?,?)",
        (now, now),
    )
    raw.execute("INSERT INTO transcripts VALUES('s1','groq:whisper','[]','[]',?)", (now,))
    raw.execute(
        "INSERT INTO clips(id,session_id,rank,start_s,end_s,score_total,score_hook,score_flow,score_value,hook_title,status,created_at,updated_at) "
        "VALUES('c1','s1',1,0,10,80,80,80,80,'Old Clip','done',?,?)",
        (now, now),
    )
    raw.execute("INSERT INTO export_revisions VALUES('r1','c1','{}',NULL,NULL)")
    raw.execute("INSERT INTO export_jobs VALUES('j1','r1','face916','1080p','done',1,'out.mp4',NULL)")
    raw.commit()
    raw.close()

    with patch.object(db, "DATA", td), patch.object(db, "DB_PATH", old_db), \
         patch.object(db, "_local", threading.local()), patch.object(server, "TOKEN", "t"):
        db.init()
        db.init()  # idempotent
        styles.seed()
        c = db.conn()
        assert c.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert c.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        assert db.one("SELECT * FROM export_revisions WHERE id='r1'") is not None
        assert db.one("SELECT * FROM export_jobs WHERE id='j1'")["status"] == "done"

        client = TestClient(server.app, headers={"X-Klipku-Token": "t"})
        r_health = client.get("/health")
        assert r_health.status_code == 200
        assert "yt_dlp" not in r_health.json() and "deno" not in r_health.json()

        r_set = client.get("/settings")
        assert r_set.status_code == 200
        body = r_set.json()
        assert "keys" not in body and "providers" not in body
        assert body["settings"]["whisper_model"] == "base"
        assert body["settings"]["content_profile"] == "general"

        # Obsolete endpoints removed
        assert client.put("/settings/keys/groq", json={"key": "x"}).status_code == 404
        assert client.get("/engine/ytdlp").status_code == 404
        assert client.post("/clips/c1/translate", json={"target_lang": "en"}).status_code == 404
        assert client.post("/clips/c1/regenerate-title", json={}).status_code == 404

        # New local project API
        r_proj = client.post("/projects", json={"name": "Podcast Ep 1", "content_profile": "podcast"})
        assert r_proj.status_code == 200
        assert r_proj.json()["content_profile"] == "podcast"
        assert len(client.get("/projects").json()["projects"]) == 1

        client.close()
        db.close_conn()
