"""Phase 3 automated test suite: folder scanner, DB v4, batch orchestration, cross-video review & batch render.

Run: PYTHONPATH=backend python -m pytest scripts/test_phase3_batch.py -v
"""
import json
import os
import sqlite3
import subprocess
import sys
import threading
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import batch_orchestrator as BO
import config
import db
import folder_scanner as FS
import server
import styles


def _make_video(path: Path, dur: float = 25.0, color: str = "blue", with_audio: bool = True):
    cmd = [
        str(config.FFMPEG), "-v", "error", "-y",
        "-f", "lavfi", "-i", f"testsrc2=size=320x180:rate=10:duration={dur}",
    ]
    if with_audio:
        cmd.extend(["-f", "lavfi", "-i", f"sine=frequency=440:duration={dur}", "-c:a", "aac"])
    cmd.extend(["-c:v", "libx264", "-preset", "ultrafast", "-shortest", str(path)])
    subprocess.run(cmd, check=True)


# ---------------------------------------------------------------------------
# 1. Folder Scanner Tests
# ---------------------------------------------------------------------------

def test_folder_scanner_valid_empty_nested_corrupt_nonascii_and_large_listing(tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    assert FS.scan_folder(empty)["total_discovered"] == 0

    with pytest.raises(FileNotFoundError):
        FS.scan_folder(tmp_path / "does_not_exist")

    root = tmp_path / "Proyek Tés"
    sub = root / "nested dir"
    hidden = root / ".hidden"
    sub.mkdir(parents=True)
    hidden.mkdir(parents=True)

    v1 = root / "klip tés 01.mp4"
    v2 = sub / "clip_02.mkv"
    _make_video(v1, dur=2.0)
    _make_video(v2, dur=2.0, with_audio=False)
    _make_video(hidden / "secret.mp4", dur=2.0)
    (root / "broken.mp4").write_bytes(b"corrupt")
    (root / "readme.txt").write_text("not video", encoding="utf-8")

    # Symlink loop check (skip cleanly if Windows lacks symlink privilege)
    try:
        os.symlink(str(root), str(sub / "loop_back"), target_is_directory=True)
    except OSError:
        pass

    res = FS.scan_folder(root, recursive=True, include_unsupported=True)
    by_name = {x["file_name"]: x for x in res["items"]}
    assert "secret.mp4" not in by_name
    assert by_name["klip tés 01.mp4"]["status"] == "ok" and by_name["klip tés 01.mp4"]["has_audio"] is True
    assert by_name["clip_02.mkv"]["status"] == "ok" and by_name["clip_02.mkv"]["has_audio"] is False
    assert by_name["broken.mp4"]["status"] == "corrupt"
    assert by_name["readme.txt"]["status"] == "unsupported"

    # Non-recursive excludes nested video
    nonrec = FS.scan_folder(root, recursive=False)
    assert all(x["file_name"] != "clip_02.mkv" for x in nonrec["items"])

    # Large directory listing (probe_files=False for fast listing test)
    big = tmp_path / "big"
    big.mkdir()
    for i in range(60):
        (big / f"vid_{i:03d}.mp4").write_bytes(b"0" * 64)
    r_big = FS.scan_folder(big, probe_files=False)
    assert r_big["total_discovered"] == 60


# ---------------------------------------------------------------------------
# 2. Database Migration v4 & Restart Recovery Tests
# ---------------------------------------------------------------------------

def test_db_v4_migration_legacy_preservation_and_restart_recovery(tmp_path):
    legacy_sql = subprocess.check_output(
        ["git", "show", "9b1e7c6:backend/schema.sql"], cwd=ROOT, text=True, encoding="utf-8"
    )
    export_sql = (ROOT / "backend" / "export_schema.sql").read_text(encoding="utf-8")

    old_db = tmp_path / "legacy_v4.db"
    raw = sqlite3.connect(old_db)
    raw.executescript(legacy_sql)
    raw.executescript(export_sql)
    now = "2026-11-21T12:00:00Z"
    raw.execute(
        "INSERT INTO sessions(id,source_type,source_path,title,provider,model,transcribe_mode,stage,output_dir,created_at,updated_at) "
        "VALUES('s1','file','a.mp4','Legacy','groq','gpt','online','done','out',?,?)", (now, now),
    )
    raw.execute(
        "INSERT INTO clips(id,session_id,rank,start_s,end_s,score_total,score_hook,score_flow,score_value,hook_title,status,created_at,updated_at) "
        "VALUES('c1','s1',1,0,10,80,80,80,80,'Old Clip','done',?,?)", (now, now),
    )
    raw.execute("INSERT INTO export_revisions VALUES('r1','c1','{}',NULL,NULL)")
    raw.execute("INSERT INTO export_jobs VALUES('j1','r1','face916','1080p','done',1,'out.mp4',NULL)")
    raw.commit()
    raw.close()

    with patch.object(db, "DATA", tmp_path), patch.object(db, "DB_PATH", old_db), patch.object(db, "_local", threading.local()):
        db.init()
        db.init()  # idempotent
        c = db.conn()
        assert c.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        vers = {r[0] for r in c.execute("SELECT version FROM schema_migrations")}
        assert {1, 2, 3, 4}.issubset(vers)
        assert db.one("SELECT * FROM export_jobs WHERE id='j1'")["status"] == "done"

        # Simulate interrupted batch on restart: 1 completed item + 1 in-flight item
        db.exec_(
            "INSERT INTO projects(id,name,source_folder,content_profile,status,created_at,updated_at) "
            "VALUES('p1','P1',NULL,'general','active',?,?)",
            (now, now),
        )
        db.exec_(
            "INSERT INTO batch_jobs(id,project_id,kind,status,concurrency,total_items,created_at,updated_at) "
            "VALUES('b1','p1','analysis','processing',1,2,?,?)",
            (now, now),
        )
        db.exec_("INSERT INTO batch_items(id,batch_id,session_id,status,stage,progress,attempts,created_at,updated_at) VALUES('i1','b1','s1','review','review',100,1,?,?)", (now, now))
        db.exec_("INSERT INTO batch_items(id,batch_id,session_id,status,stage,progress,attempts,created_at,updated_at) VALUES('i2','b1','s1','analyzing','analyzing',40,1,?,?)", (now, now))

        db.init()  # restart recovery
        assert db.one("SELECT status FROM batch_items WHERE id='i1'")["status"] == "review"
        assert db.one("SELECT status FROM batch_items WHERE id='i2'")["status"] == "failed"
        assert db.one("SELECT status FROM batch_jobs WHERE id='b1'")["status"] == "completed_with_errors"
        db.close_conn()


# ---------------------------------------------------------------------------
# 3. End-to-End Batch Analysis, Failure Isolation, Retry, Cancel, Cross-Video Review & Batch Render
# ---------------------------------------------------------------------------

def test_batch_analysis_failure_isolation_retry_review_and_batch_render(tmp_path):
    media_dir = tmp_path / "media"
    media_dir.mkdir()
    v1 = media_dir / "alpha.mp4"
    v2 = media_dir / "beta.mp4"
    bad = media_dir / "corrupt.mp4"
    _make_video(v1, dur=26.0)
    _make_video(v2, dur=26.0)
    bad.write_bytes(b"not-a-valid-video")

    with patch.object(db, "DATA", tmp_path), patch.object(db, "DB_PATH", tmp_path / "batch.db"), \
         patch.object(db, "_local", threading.local()), patch.object(server, "TOKEN", "tok"):
        db.init()
        styles.seed()
        client = TestClient(server.app, headers={"X-Klipku-Token": "tok"})

        # Create project & scan folder
        proj = client.post("/projects", json={"name": "Batch Studio", "content_profile": "general"}).json()
        pid = proj["id"]
        scan = client.post(f"/projects/{pid}/scan", json={"folder": str(media_dir), "recursive": True}).json()
        assert scan["supported_count"] == 2 and scan["unsupported_or_error_count"] == 1

        # Create analysis batch with 2 valid + 1 corrupt file (run synchronously)
        batch = BO.create_analysis_batch(
            pid, [str(v1), str(v2), str(bad)],
            opts={"clip_count": 1, "clip_duration": "30", "format": "landscape", "resolution": "720p", "subtitle_on": False},
            concurrency=1, start_async=False,
        )
        bid = batch["id"]
        # Duplicate import rejected while active/completed
        with pytest.raises(ValueError, match="duplikat"):
            BO.create_analysis_batch(pid, [str(v1)], start_async=False)

        done_b = BO.run_batch_sync(bid)
        assert done_b["status"] == "completed_with_errors"
        assert done_b["counts"]["completed"] == 2 and done_b["counts"]["failed"] == 1

        # Replace corrupt file with valid video and retry failed item only
        _make_video(bad, dur=26.0)
        BO.retry_batch(bid, start_async=False)
        retried_b = BO.run_batch_sync(bid)
        assert retried_b["status"] == "completed"
        assert retried_b["counts"]["completed"] == 3 and retried_b["counts"]["failed"] == 0

        # Cross-video candidate review: filter & sort
        all_cands = client.get(f"/projects/{pid}/candidates?sort=filename").json()["candidates"]
        assert len(all_cands) >= 3
        c_a, c_b, c_c = all_cands[0], all_cands[1], all_cands[2]

        # Batch render MUST reject pending or rejected clips (HTTP 409)
        assert client.post(f"/projects/{pid}/batch-render", json={"clip_ids": [c_a["id"]]}).status_code == 409
        assert client.patch(f"/clips/{c_c['id']}/review", json={"review_status": "rejected"}).status_code == 200
        assert client.post(f"/projects/{pid}/batch-render", json={"clip_ids": [c_c["id"]]}).status_code == 409

        # Reopen rejected -> pending, approve c_a and c_b
        assert client.patch(f"/clips/{c_c['id']}/review", json={"review_status": "pending"}).status_code == 200
        assert client.patch(f"/clips/{c_a['id']}/review", json={"review_status": "approved"}).status_code == 200
        assert client.patch(f"/clips/{c_b['id']}/review", json={"review_status": "approved"}).status_code == 200
        db.update("clips", c_a["id"], {"face_tracking": 0, "subtitle_on": 0})
        db.update("clips", c_b["id"], {"face_tracking": 0, "subtitle_on": 0})

        # Filter approved only
        approved_list = client.get(f"/projects/{pid}/candidates?review_status=approved").json()["candidates"]
        assert len(approved_list) == 2

        # Run batch render synchronously & verify collision-safe outputs + export history
        rb = BO.create_render_batch(pid, [c_a["id"], c_b["id"]], concurrency=1, start_async=False)
        rb_done = BO.run_batch_sync(rb["id"])
        assert rb_done["status"] == "completed" and rb_done["counts"]["completed"] == 2
        out1 = Path(rb_done["items"][0]["output_path"])
        assert out1.is_file()

        # Re-rendering same clip produces collision-safe second file (does not overwrite out1)
        rb2 = BO.create_render_batch(pid, [c_a["id"]], concurrency=1, start_async=False)
        rb2_done = BO.run_batch_sync(rb2["id"])
        out2 = Path(rb2_done["items"][0]["output_path"])
        assert out2.is_file() and out2 != out1

        # Cancellation test on queued batch
        rb3 = BO.create_render_batch(pid, [c_a["id"], c_b["id"]], concurrency=1, start_async=False)
        cancelled = BO.cancel_batch(rb3["id"])
        assert cancelled["status"] == "cancelled" and cancelled["counts"]["cancelled"] == 2

        # Project dashboard stats reflect all work
        dash = client.get(f"/projects/{pid}").json()
        assert dash["stats"]["imported_videos"] == 3
        assert dash["stats"]["approved_clips"] == 2
        assert dash["stats"]["completed_exports"] == 2

        client.close()
        db.close_conn()
