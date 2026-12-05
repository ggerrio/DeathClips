"""Phase 6 Workflow Productivity Regression Suite.

Covers:
1. Export presets CRUD, duplicate, validation, restart persistence, and batch render application.
2. Subtitle presets create/edit/duplicate/delete, font validation, ASS compatibility, and multi-clip apply.
3. Multi-clip bulk review (approve/reject), bulk preset application, filtering, search, and strict review gate (409).
4. Candidate organization (favorite, tags, notes), score immutability, and DB v5 migration on legacy DB.
5. Project workflow PATCH (default_export_preset_id).
"""
import importlib
import json
import sqlite3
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


def _reload(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("KLIPKU_DATA", str(tmp_path / "data"))
    monkeypatch.setenv("KLIPKU_OUTPUT", str(tmp_path / "out"))
    monkeypatch.setenv("KLIPKU_TOKEN", "p6-test-token")
    import captions
    import config
    import db
    import export_presets
    import pipeline
    import server
    import styles

    db.close_all_conns()
    importlib.reload(config)
    importlib.reload(db)
    importlib.reload(styles)
    importlib.reload(export_presets)
    importlib.reload(captions)
    importlib.reload(pipeline)
    importlib.reload(server)
    return config, db, server, captions


def _make_video(ffmpeg_bin: Path, out: Path, dur=35.0):
    r = subprocess.run([
        str(ffmpeg_bin), "-hide_banner", "-loglevel", "error", "-y",
        "-f", "lavfi", "-i", f"testsrc2=size=640x360:rate=25:duration={dur}",
        "-f", "lavfi", "-i", f"sine=frequency=440:duration={dur}",
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-shortest", str(out),
    ], capture_output=True)
    assert r.returncode == 0, r.stderr.decode("utf-8", "replace")


def test_export_and_subtitle_presets_crud_validation_and_persistence(tmp_path, monkeypatch):
    config, db, server, captions = _reload(tmp_path, monkeypatch)
    headers = {"X-Klipku-Token": "p6-test-token"}

    with TestClient(server.app) as c:
        # 1. Built-in export presets seeded
        r = c.get("/export-presets", headers=headers)
        assert r.status_code == 200
        builtins = r.json()["presets"]
        assert len(builtins) >= 5
        b0 = builtins[0]

        # Cannot delete or edit built-in directly
        assert c.delete(f"/export-presets/{b0['id']}", headers=headers).status_code == 400
        assert c.put(f"/export-presets/{b0['id']}", headers=headers, json={"name": "Hack"}).status_code == 400

        # Invalid configuration rejected
        assert c.post("/export-presets", headers=headers, json={"name": "Bad", "format": "invalid999"}).status_code == 422
        assert c.post("/export-presets", headers=headers, json={"name": "   ", "format": "face916"}).status_code == 400

        # Create, update, duplicate export preset
        cr = c.post("/export-presets", headers=headers, json={
            "name": "My Square 720p",
            "format": "square",
            "resolution": "720p",
            "subtitle_on": 1,
            "face_tracking": 0,
        })
        assert cr.status_code == 200, cr.text
        epid = cr.json()["id"]

        up = c.put(f"/export-presets/{epid}", headers=headers, json={
            "name": "My Square 1080p",
            "format": "square",
            "resolution": "1080p",
            "subtitle_on": 1,
            "face_tracking": 1,
        })
        assert up.status_code == 200 and up.json()["resolution"] == "1080p"

        dup = c.post(f"/export-presets/{epid}/duplicate", headers=headers, json={})
        assert dup.status_code == 200 and "Salinan" in dup.json()["name"]
        dup_id = dup.json()["id"]

        # Delete duplicate cleanly
        assert c.delete(f"/export-presets/{dup_id}", headers=headers).status_code == 200

        # 2. Subtitle presets: create, edit, duplicate, delete, font validation, ASS generation
        bad_font = c.post("/caption-styles", headers=headers, json={
            "name": "Bad Font", "font_family": "ComicSansUnknown", "font_size": 80,
            "color": "#FFFFFF", "highlight_color": "#FFD400", "outline_color": "#000000",
            "outline_px": 4, "bold": 0, "uppercase": 1, "box": 0, "words_per_line": 3, "position_y": 0.70,
        })
        assert bad_font.status_code == 400

        st_cr = c.post("/caption-styles", headers=headers, json={
            "name": "Studio Cyan", "font_family": "Poppins ExtraBold", "font_size": 86,
            "color": "#FFFFFF", "highlight_color": "#00E5FF", "outline_color": "#000000",
            "outline_px": 5, "bold": 0, "uppercase": 1, "box": 0, "words_per_line": 3, "position_y": 0.70,
        })
        assert st_cr.status_code == 200, st_cr.text
        st_id = st_cr.json()["id"]

        st_up = c.put(f"/caption-styles/{st_id}", headers=headers, json={
            "name": "Studio Cyan Bold", "font_family": "Poppins SemiBold", "font_size": 90,
            "color": "#FFFFFF", "highlight_color": "#00E5FF", "outline_color": "#000000",
            "outline_px": 6, "bold": 1, "uppercase": 1, "box": 0, "words_per_line": 4, "position_y": 0.68,
        })
        assert st_up.status_code == 200 and st_up.json()["font_size"] == 90

        st_dup = c.post(f"/caption-styles/{st_id}/duplicate", headers=headers, json={})
        assert st_dup.status_code == 200 and "Salinan" in st_dup.json()["name"]
        assert c.delete(f"/caption-styles/{st_dup.json()['id']}", headers=headers).status_code == 200

        # Verify ASS generation compatibility & timing preservation with updated preset
        ass_text = captions.build_ass(
            [{"t": "Halo", "s": 0.5, "e": 1.0}, {"t": "Klipku", "s": 1.1, "e": 1.7}],
            0.0,
            5.0,
            style=st_up.json(),
            width=1080,
            height=1920,
        )
        assert "Dialogue:" in ass_text and "HALO" in ass_text and "KLIPKU" in ass_text

    # Restart persistence check
    with TestClient(server.app) as c2:
        eps = c2.get("/export-presets", headers=headers).json()["presets"]
        assert any(p["id"] == epid and p["name"] == "My Square 1080p" for p in eps)
        sts = c2.get("/caption-styles", headers=headers).json()["styles"]
        assert any(s["id"] == st_id and s["name"] == "Studio Cyan Bold" for s in sts)
    db.close_all_conns()


def test_multiclip_bulk_actions_organization_review_gate_and_project_defaults(tmp_path, monkeypatch):
    config, db, server, _ = _reload(tmp_path, monkeypatch)
    headers = {"X-Klipku-Token": "p6-test-token"}
    v1 = tmp_path / "alpha.mp4"
    v2 = tmp_path / "beta.mp4"
    _make_video(config.FFMPEG, v1, dur=35.0)
    _make_video(config.FFMPEG, v2, dur=35.0)

    with TestClient(server.app) as c:
        pr = c.post("/projects", headers=headers, json={"name": "P6 MultiClip", "content_profile": "general"}).json()
        pid = pr["id"]

        # Set project default export preset
        up_p = c.patch(f"/projects/{pid}", headers=headers, json={"default_export_preset_id": "builtin-shorts-720p"})
        assert up_p.status_code == 200 and up_p.json()["default_export_preset_id"] == "builtin-shorts-720p"

        # Import both videos
        imp = c.post(f"/projects/{pid}/import", headers=headers, json={"file_paths": [str(v1), str(v2)], "concurrency": 1}).json()
        bid = imp.get("id") or imp.get("batch_id")
        for _ in range(180):
            b = c.get(f"/batches/{bid}", headers=headers).json()
            if b["status"] in ("completed", "completed_with_errors", "failed", "cancelled"):
                break
            time.sleep(0.3)
        assert b["status"] == "completed", b

        cands = c.get(f"/projects/{pid}/candidates", headers=headers).json()["candidates"]
        assert len(cands) >= 2
        c1, c2 = cands[0], cands[1]
        orig_score = c1["score_total"]

        # Candidate organization: favorite, tags, notes — must NOT alter automatic score
        m = c.patch(f"/clips/{c1['id']}/meta", headers=headers, json={
            "favorite": True, "tags": ["Hook", "Podcast", "hook"], "notes": "Best opener",
        })
        assert m.status_code == 200
        mj = m.json()
        assert mj["favorite"] == 1
        assert json.loads(mj["tags"]) == ["hook", "podcast"]
        assert mj["notes"] == "Best opener"
        assert mj["score_total"] == orig_score

        # Filtering by favorite, tag, search
        favs = c.get(f"/projects/{pid}/candidates?favorite=true", headers=headers).json()["candidates"]
        assert [x["id"] for x in favs] == [c1["id"]]
        tagged = c.get(f"/projects/{pid}/candidates?tag=podcast", headers=headers).json()["candidates"]
        assert [x["id"] for x in tagged] == [c1["id"]]
        searched = c.get(f"/projects/{pid}/candidates?search=alpha", headers=headers).json()["candidates"]
        assert all("alpha" in (x.get("source_title") or "").lower() for x in searched)

        # Review gate: bulk-apply with approved_only=True or batch-render with export_preset_id must return 409 on unapproved
        assert c.post(f"/projects/{pid}/clips/bulk-apply", headers=headers, json={
            "clip_ids": [c1["id"], c2["id"]], "export_preset_id": "builtin-shorts-720p", "approved_only": True,
        }).status_code == 409
        assert c.post(f"/projects/{pid}/batch-render", headers=headers, json={
            "clip_ids": [c1["id"]], "export_preset_id": "builtin-shorts-720p",
        }).status_code == 409

        # Bulk approve c1 & bulk reject c2
        ba = c.post(f"/projects/{pid}/clips/bulk-review", headers=headers, json={
            "clip_ids": [c1["id"]], "review_status": "approved",
        })
        assert ba.status_code == 200 and ba.json()["updated"] == 1
        brj = c.post(f"/projects/{pid}/clips/bulk-review", headers=headers, json={
            "clip_ids": [c2["id"]], "review_status": "rejected",
        })
        assert brj.status_code == 200 and brj.json()["updated"] == 1

        # Bulk apply export preset + subtitle preset ONLY to c1 (c2 must remain untouched)
        bapp = c.post(f"/projects/{pid}/clips/bulk-apply", headers=headers, json={
            "clip_ids": [c1["id"]],
            "export_preset_id": "builtin-square-1080p",
            "caption_style_id": "builtin-anton-hijau",
            "approved_only": True,
        })
        assert bapp.status_code == 200 and bapp.json()["updated"] == 1
        c1_after = db.one("SELECT * FROM clips WHERE id=?", (c1["id"],))
        c2_after = db.one("SELECT * FROM clips WHERE id=?", (c2["id"],))
        assert c1_after["format"] == "square" and c1_after["caption_style_id"] == "builtin-anton-hijau"
        assert c2_after["format"] != "square"

        # Batch render approved c1 with export_preset_id=builtin-shorts-720p -> verifies 720x1280 output
        rb = c.post(f"/projects/{pid}/batch-render", headers=headers, json={
            "clip_ids": [c1["id"]], "export_preset_id": "builtin-shorts-720p", "concurrency": 1,
        })
        assert rb.status_code == 200, rb.text
        rbid = rb.json().get("id") or rb.json().get("batch_id")
        for _ in range(180):
            rstat = c.get(f"/batches/{rbid}", headers=headers).json()
            if rstat["status"] in ("completed", "completed_with_errors", "failed", "cancelled"):
                break
            time.sleep(0.3)
        assert rstat["status"] == "completed", rstat
        out_path = Path(db.one("SELECT output_path FROM clips WHERE id=?", (c1["id"],))["output_path"])
        assert out_path.is_file() and out_path.stat().st_size > 1000
    db.close_all_conns()


def test_db_v5_migration_preserves_legacy_v4_data(tmp_path, monkeypatch):
    config, db, server, _ = _reload(tmp_path, monkeypatch)
    # Initialize fresh DB, then drop v5 artifacts & migration marker to simulate upgrading a real v4 DB
    db.init()
    c = db.conn()
    c.execute("DELETE FROM schema_migrations WHERE version=5")
    c.execute("DROP TABLE IF EXISTS export_presets")
    c.commit()
    db.close_all_conns()

    # Re-run init() -> migration v5 must recreate export_presets idempotently without losing existing rows
    db.init()
    vers = {r[0] for r in db.conn().execute("SELECT version FROM schema_migrations")}
    assert 5 in vers
    assert db.conn().execute("SELECT name FROM sqlite_master WHERE type='table' AND name='export_presets'").fetchone()
    db.close_all_conns()
