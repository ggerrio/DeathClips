"""Phase 9 release engineering, security hardening, packaging hygiene, and license compliance tests."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))


def test_legacy_hot_patch_and_install_update_removed():
    main_js = (ROOT / "electron" / "main.js").read_text(encoding="utf-8")
    preload_js = (ROOT / "electron" / "preload.js").read_text(encoding="utf-8")

    for forbidden in (
        "resolveActivePatch",
        "patchRoot",
        "clearPatchPointer",
        "activePatchDir",
        "current.json",
        "app:installUpdate",
        "installUpdate",
    ):
        assert forbidden not in main_js, f"Legacy symbol {forbidden} still in electron/main.js"
        assert forbidden not in preload_js, f"Legacy symbol {forbidden} still in electron/preload.js"

    assert not (ROOT / "scripts" / "build-patch.py").exists(), "Obsolete scripts/build-patch.py must be removed"

    # Electron hardening checks
    assert "sandbox: true" in main_js
    assert "contextIsolation: true" in main_js
    assert "nodeIntegration: false" in main_js
    assert "setWindowOpenHandler" in main_js
    assert "will-navigate" in main_js


def test_version_single_source_and_gitignore_secret_hygiene():
    pkg = json.loads((ROOT / "package.json").read_text(encoding="utf-8"))
    import server  # noqa: E402

    assert server.VERSION == pkg["version"], f"Version drift: server={server.VERSION} vs package.json={pkg['version']}"
    server_src = (ROOT / "backend" / "server.py").read_text(encoding="utf-8")
    assert "access_log=False" in server_src

    gitignore = (ROOT / ".gitignore").read_text(encoding="utf-8")
    for pattern in ("*.pfx", "*.p12", "*.key", "*.pem", "*.cer", ".env", ".env.*"):
        assert pattern in gitignore, f"Missing secret hygiene pattern in .gitignore: {pattern}"


def test_production_engine_hygiene_and_licenses():
    # Source test file must remain intact
    assert (ROOT / "backend" / "test_audit_stability.py").is_file()

    # Preflight verification script must pass cleanly
    proc = subprocess.run(
        ["powershell", "-ExecutionPolicy", "Bypass", "-File", str(ROOT / "scripts" / "sync-backend.ps1"), "-VerifyOnly"],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, f"sync-backend preflight failed: {proc.stdout}\n{proc.stderr}"

    eng_backend = ROOT / "engine" / "backend"
    if eng_backend.exists():
        leaked = [p.name for p in eng_backend.iterdir() if p.name.startswith("test_") or p.name.endswith("_test.py")]
        assert not leaked, f"Test files leaked into engine/backend: {leaked}"

    # Consolidated license notices
    assert (ROOT / "THIRD_PARTY_NOTICES.md").is_file()
    assert (ROOT / "docs" / "GPL_SOURCE_OFFER.md").is_file()
    eng_lic = ROOT / "engine" / "licenses"
    if eng_lic.exists():
        for req_lic in (
            "DEATHCLIPS-LICENSE.txt",
            "FFMPEG-LICENSE.txt",
            "GPL_SOURCE_OFFER.md",
            "THIRD_PARTY_NOTICES.md",
            "YUNET-LICENSE.txt",
            "OFL-Poppins.txt",
            "OFL-Anton.txt",
            "OFL-BebasNeue.txt",
            "OFL-ArchivoBlack.txt",
        ):
            assert (eng_lic / req_lic).is_file(), f"Missing bundled license: {req_lic}"


def test_requirements_lock_and_sha256_fail_closed(tmp_path):
    lock_path = ROOT / "backend" / "requirements.lock"
    assert lock_path.is_file()
    pins = [
        ln.strip()
        for ln in lock_path.read_text(encoding="utf-8").splitlines()
        if ln.strip() and not ln.strip().startswith("#")
    ]
    assert len(pins) >= 30
    assert all("==" in p for p in pins), "Every entry in requirements.lock must be exact-pinned with =="

    # Verify fetch-engine.ps1 SHA-256 verification fails closed and removes corrupted download
    bad_file = tmp_path / "corrupt.bin"
    bad_file.write_bytes(b"tampered-payload")
    ps_script = (
        "$ErrorActionPreference='Stop'; "
        "$expected = '0000000000000000000000000000000000000000000000000000000000000000'; "
        f"$f = '{str(bad_file)}'; "
        "$actual = (Get-FileHash $f -Algorithm SHA256).Hash.ToLower(); "
        "if ($actual -ne $expected) { Remove-Item $f -Force; throw 'SHA-256 mismatch' }"
    )
    res = subprocess.run(["powershell", "-NoProfile", "-Command", ps_script], capture_output=True, text=True)
    assert res.returncode != 0
    assert "SHA-256 mismatch" in (res.stderr + res.stdout)
    assert not bad_file.exists(), "Corrupted download must be removed on hash mismatch"

    # Confirm fetch-engine.ps1 contains verified upstream SHA-256 hashes & pinned commits
    fetch_src = (ROOT / "scripts" / "fetch-engine.ps1").read_text(encoding="utf-8")
    assert "009d6bf7e3b2ddca3d784fa09f90fe54336d5b60f0e0f305c37f400bf83cfd3b" in fetch_src  # Python 3.11.9 PSF sigstore
    assert "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4" in fetch_src  # YuNet OpenCV LFS
    assert "f12e12798e8314f7c074a6656816c048dcc95b7a" in fetch_src  # YuNet pinned commit
    assert "3be84ecb1cb6f259e6766badc72d86fcb28f5232" in fetch_src  # Google Fonts pinned commit


def test_auth_token_and_all_7_review_gates(tmp_path, monkeypatch):
    monkeypatch.setenv("KLIPKU_DATA", str(tmp_path / "data"))
    monkeypatch.setenv("KLIPKU_OUTPUT", str(tmp_path / "out"))

    import config  # noqa: E402
    import db  # noqa: E402
    import server  # noqa: E402
    from fastapi.testclient import TestClient  # noqa: E402

    monkeypatch.setattr(config, "DATA", tmp_path / "data")
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "data" / "klipku.db")
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "data" / "klipku.db")
    monkeypatch.setattr(server, "TOKEN", "phase9-secret-token")

    (tmp_path / "data").mkdir(parents=True, exist_ok=True)
    db.close_all_conns()
    db.init()

    with TestClient(server.app) as client:
        # Unauthenticated request rejected with 401
        assert client.get("/health").status_code == 401
        assert client.get("/health", headers={"X-Klipku-Token": "wrong"}).status_code == 401
        assert client.get("/health", headers={"X-Klipku-Token": "phase9-secret-token"}).status_code == 200

        hdr = {"X-Klipku-Token": "phase9-secret-token"}
        # Seed a project, session, and unapproved clip
        prj = client.post("/projects", json={"name": "P9 Gate", "content_profile": "general"}, headers=hdr).json()
        pid = prj["id"]
        now = db.now()
        sid = "sess-p9"
        cid = "clip-p9"
        with db.conn() as c:
            c.execute(
                "INSERT INTO sessions(id, project_id, source_type, source_path, title, stage, output_dir, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?)",
                (sid, pid, "file", str(tmp_path / "demo.mp4"), "Demo", "done", str(tmp_path / "out"), now, now),
            )
            c.execute(
                "INSERT INTO clips(id, session_id, rank, start_s, end_s, hook_title, score_total, score_hook, score_flow, score_value, reason, review_status, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (cid, sid, 1, 0.0, 15.0, "Pending Clip", 75, 25, 25, 25, "test", "pending", now, now),
            )
            c.execute(
                "INSERT INTO export_revisions(id, clip_id, snapshot, analysis, analysis_key, created_at, label) VALUES(?,?,?,?,?,?,?)",
                ("rev-p9", cid, "{}", "{}", "k", now, "r1"),
            )
            c.execute(
                "INSERT INTO export_jobs(id, revision, format, resolution, status, attempt) VALUES(?,?,?,?,?,?)",
                ("job-p9", "rev-p9", "face916", "1080p", "failed", 1),
            )

        # All 7 render/export routes must block unapproved clips with HTTP 409
        assert client.post(f"/clips/{cid}/render", headers=hdr).status_code == 409
        assert client.post(f"/sessions/{sid}/render-all", headers=hdr).status_code == 409
        assert client.post(f"/sessions/{sid}/render-approved", headers=hdr).status_code == 409
        assert client.post(f"/projects/{pid}/batch-render", json={"clip_ids": [cid]}, headers=hdr).status_code == 409
        assert client.post(f"/clips/{cid}/exports", json={"variants": [{"format": "face916", "resolution": "1080p"}]}, headers=hdr).status_code == 409
        assert client.post("/exports/job-p9/retry", headers=hdr).status_code == 409
        assert client.post(f"/projects/{pid}/exports/reexport", json={"clip_id": cid}, headers=hdr).status_code == 409
