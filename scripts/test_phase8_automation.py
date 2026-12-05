"""Phase 8 Workflow Automation & Project Management Regression Suite (8A-8F)."""
import importlib
import os
import subprocess
import sys
import time
from pathlib import Path

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))


def _reload(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("KLIPKU_DATA", str(tmp_path / "data"))
    monkeypatch.setenv("KLIPKU_OUTPUT", str(tmp_path / "out"))
    monkeypatch.setenv("KLIPKU_TOKEN", "p8-test-token")
    import asset_manager
    import batch_orchestrator
    import config
    import db
    import export_presets
    import pipeline
    import server
    import styles
    import variants
    import workflow_templates

    db.close_all_conns()
    for mod in (config, db, styles, export_presets, workflow_templates, batch_orchestrator, asset_manager, variants, pipeline, server):
        importlib.reload(mod)
    return config, db, server, batch_orchestrator, asset_manager


def _make_video(ffmpeg_bin: Path, out: Path, dur=35.0):
    r = subprocess.run([
        str(ffmpeg_bin), "-hide_banner", "-loglevel", "error", "-y",
        "-f", "lavfi", "-i", f"testsrc2=size=640x360:rate=25:duration={dur}",
        "-f", "lavfi", "-i", f"sine=frequency=440:duration={dur}",
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-shortest", str(out),
    ], capture_output=True)
    assert r.returncode == 0, r.stderr.decode("utf-8", "replace")


def test_8a_workflow_templates_and_db_v6_migration(tmp_path, monkeypatch):
    _, db, server, _, _ = _reload(tmp_path, monkeypatch)
    headers = {"X-Klipku-Token": "p8-test-token"}

    with TestClient(server.app) as c:
        # 4 built-in templates seeded (General, Podcast, Gaming, Interview)
        r = c.get("/workflow-templates", headers=headers)
        assert r.status_code == 200
        tpls = r.json()["templates"]
        names = {t["name"] for t in tpls}
        assert {"General", "Podcast", "Gaming", "Interview"}.issubset(names)
        interview = next(t for t in tpls if t["name"] == "Interview")
        assert interview["content_profile"] == "podcast" and interview["clip_duration"] == "60-90"

        # Built-in protection
        assert c.delete(f"/workflow-templates/{interview['id']}", headers=headers).status_code == 400
        assert c.put(f"/workflow-templates/{interview['id']}", headers=headers, json={"name": "Hack"}).status_code == 400

        # Duplicate, edit, delete custom template
        dup = c.post(f"/workflow-templates/{interview['id']}/duplicate", headers=headers, json={})
        assert dup.status_code == 200 and "Salinan" in dup.json()["name"]
        tid = dup.json()["id"]
        up = c.put(f"/workflow-templates/{tid}", headers=headers, json={
            "name": "Interview Cepat", "content_profile": "podcast", "clip_count": 4, "clip_duration": "30-60",
            "export_preset_id": "builtin-shorts-720p",
        })
        assert up.status_code == 200 and up.json()["clip_count"] == 4

        # Create project from template + archive/sort filtering
        pr = c.post("/projects", headers=headers, json={"name": "Interview Proj", "workflow_template_id": tid})
        assert pr.status_code == 200
        pid = pr.json()["id"]
        assert pr.json()["content_profile"] == "podcast"
        assert pr.json()["default_export_preset_id"] == "builtin-shorts-720p"

        assert c.patch(f"/projects/{pid}", headers=headers, json={"status": "archived"}).status_code == 200
        arch = c.get("/projects?status=archived&sort=name", headers=headers).json()["projects"]
        assert any(p["id"] == pid for p in arch)
        assert c.delete(f"/workflow-templates/{tid}", headers=headers).status_code == 200

    # Simulate v5 -> v6 upgrade idempotency
    c_db = db.conn()
    c_db.execute("DELETE FROM schema_migrations WHERE version=6")
    c_db.commit()
    db.close_all_conns()
    db.init()
    vers = {r[0] for r in db.conn().execute("SELECT version FROM schema_migrations")}
    assert {1, 2, 3, 4, 5, 6}.issubset(vers)
    db.close_all_conns()


def test_8b_8c_8d_8e_pipeline_priorities_assets_cleanup_exports_and_all_review_gates(tmp_path, monkeypatch):
    config, db, server, bo, am = _reload(tmp_path, monkeypatch)
    headers = {"X-Klipku-Token": "p8-test-token"}
    vid = tmp_path / "source_orig.mp4"
    _make_video(config.FFMPEG, vid, dur=35.0)
    orig_size = vid.stat().st_size

    with TestClient(server.app) as c:
        pr = c.post("/projects", headers=headers, json={"name": "P8 Full Pipeline", "workflow_template_id": "builtin-wf-general"}).json()
        pid = pr["id"]

        # Import with high priority (1)
        imp = c.post(f"/projects/{pid}/import", headers=headers, json={
            "file_paths": [str(vid)], "format": "face916", "resolution": "720p", "priority": 1,
        }).json()
        bid = imp.get("id") or imp.get("batch_id")
        for _ in range(180):
            b = c.get(f"/batches/{bid}", headers=headers).json()
            if b["status"] in ("completed", "completed_with_errors", "failed", "cancelled"):
                break
            time.sleep(0.3)
        assert b["status"] == "completed" and b["priority"] == 1

        # Update priority via PATCH /batches/{bid}/priority
        assert c.patch(f"/batches/{bid}/priority", headers=headers, json={"priority": -1}).json()["priority"] == -1

        # Pipeline summary stops at review (never auto-approved or auto-rendered)
        ps = c.get(f"/projects/{pid}/pipeline-summary", headers=headers).json()
        assert ps["stages"]["imported"] == 1
        assert ps["stages"]["pending_review"] >= 1
        assert ps["stages"]["rendered"] == 0
        assert ps["next_action"] == "review"

        cid = c.get(f"/projects/{pid}/candidates", headers=headers).json()["candidates"][0]["id"]

        # CRITICAL: Verify HTTP 409 on EVERY render/export endpoint for unapproved clip!
        assert c.post(f"/clips/{cid}/render", headers=headers).status_code == 409
        assert c.post(f"/projects/{pid}/batch-render", headers=headers, json={"clip_ids": [cid]}).status_code == 409
        assert c.post(f"/clips/{cid}/exports", headers=headers, json={"variants": [{"format": "face916", "resolution": "720p"}]}).status_code == 409
        assert c.post(f"/projects/{pid}/exports/reexport", headers=headers, json={"clip_id": cid}).status_code == 409

        # Approve clip -> batch render -> check export history -> safe re-export (collision-safe, previous export preserved!)
        assert c.patch(f"/clips/{cid}/review", headers=headers, json={"review_status": "approved"}).status_code == 200
        rb = c.post(f"/projects/{pid}/batch-render", headers=headers, json={"clip_ids": [cid], "priority": 1}).json()
        rbid = rb.get("id") or rb.get("batch_id")
        for _ in range(180):
            rs = c.get(f"/batches/{rbid}", headers=headers).json()
            if rs["status"] in ("completed", "completed_with_errors", "failed", "cancelled"):
                break
            time.sleep(0.3)
        assert rs["status"] == "completed"
        first_out = Path(db.one("SELECT output_path FROM clips WHERE id=?", (cid,))["output_path"])
        assert first_out.is_file()

        ex1 = c.get(f"/projects/{pid}/exports", headers=headers).json()
        assert ex1["total"] >= 1 and ex1["exports"][0]["file_exists"] is True

        # Re-export with a different preset -> new collision-safe file, first_out untouched
        reexp = c.post(f"/projects/{pid}/exports/reexport", headers=headers, json={
            "clip_id": cid, "export_preset_id": "builtin-shorts-720p",
        }).json()
        re_bid = reexp.get("id") or reexp.get("batch_id")
        for _ in range(180):
            rs2 = c.get(f"/batches/{re_bid}", headers=headers).json()
            if rs2["status"] in ("completed", "completed_with_errors", "failed", "cancelled"):
                break
            time.sleep(0.3)
        assert rs2["status"] == "completed"
        second_out = Path(db.one("SELECT output_path FROM clips WHERE id=?", (cid,))["output_path"])
        assert second_out.is_file() and first_out.is_file() and second_out != first_out
        assert c.get(f"/projects/{pid}/exports", headers=headers).json()["total"] >= 2

        # 8D Asset Management: missing file detection + safe relink
        assets_ok = c.get(f"/projects/{pid}/assets", headers=headers).json()
        assert assets_ok["missing_count"] == 0
        sid = assets_ok["assets"][0]["session_id"]

        moved = tmp_path / "moved_source.mp4"
        vid.rename(moved)
        assets_miss = c.get(f"/projects/{pid}/assets", headers=headers).json()
        assert assets_miss["missing_count"] == 1 and assets_miss["assets"][0]["status"] == "missing"

        # Relink to corrupt file rejected
        corrupt = tmp_path / "corrupt.mp4"
        corrupt.write_bytes(b"NOT_VIDEO" * 20)
        assert c.post(f"/sessions/{sid}/relink", headers=headers, json={"source_path": str(corrupt)}).status_code == 400

        # Safe relink to moved valid video succeeds with exact fingerprint match
        rl = c.post(f"/sessions/{sid}/relink", headers=headers, json={"source_path": str(moved)})
        assert rl.status_code == 200 and rl.json()["exact_fingerprint_match"] is True
        assert moved.stat().st_size == orig_size

        # 8D Safe Temp Cleanup: old temp deleted, fresh temp skipped, final exports untouched!
        out_root = tmp_path / "out"
        work_dir = out_root / ".work"
        work_dir.mkdir(parents=True, exist_ok=True)
        old_tmp = work_dir / "stale.ass"
        old_tmp.write_text("old", encoding="utf-8")
        old_mtime = time.time() - 600
        os.utime(old_tmp, (old_mtime, old_mtime))

        fresh_tmp = out_root / "recent.part.mp4"
        fresh_tmp.write_bytes(b"recent")

        sum_before = c.get("/storage/summary", headers=headers).json()
        assert sum_before["temp_file_count"] >= 2

        cl = c.post("/storage/cleanup-temp", headers=headers)
        assert cl.status_code == 200
        cj = cl.json()
        assert cj["deleted_count"] >= 1
        assert not old_tmp.exists()
        assert fresh_tmp.exists()  # < 5 minutes old -> safely skipped
        assert first_out.is_file() and second_out.is_file()  # final exports never deleted!

        # Refuse cleanup when a job is active
        with bo._lock:
            bo._active_clips.add("fake-active-clip")
        try:
            assert c.post("/storage/cleanup-temp", headers=headers).status_code == 409
        finally:
            with bo._lock:
                bo._active_clips.discard("fake-active-clip")
    db.close_all_conns()
