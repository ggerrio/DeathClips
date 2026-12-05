"""Lightweight local Render Queue for DEATH Clips.

Tracks pending, rendering, completed, and failed export jobs in SQLite,
runs exports sequentially in a background thread, and supports one-click retry.
"""
from __future__ import annotations

import json
import threading
from pathlib import Path

import db
import pipeline
import speed as speed_mod
import styles
from proc import Job
from render import render_clip, render_sequence

_queue_lock = threading.Lock()
_worker_thread: threading.Thread | None = None


def list_queue(limit: int = 100) -> list[dict]:
    rows = db.all_(
        "SELECT * FROM render_queue ORDER BY CASE status WHEN 'rendering' THEN 0 WHEN 'pending' THEN 1 WHEN 'failed' THEN 2 ELSE 3 END, created_at DESC LIMIT ?",
        (limit,),
    )
    out = []
    for r in rows:
        out.append({
            **r,
            "payload": json.loads(r.get("payload_json") or "{}"),
        })
    return out


def enqueue_clip(clip_id: str, session_id: str | None = None) -> dict:
    c = db.one("SELECT * FROM clips WHERE id=?", (clip_id,))
    if not c:
        raise LookupError("Klip tidak ditemukan.")
    if c.get("review_status") != "approved":
        raise PermissionError("Klip harus disetujui (approved) sebelum masuk antrean render.")
    qid = db.new_id()
    t = db.now()
    db.exec_(
        "INSERT INTO render_queue(id, session_id, clip_id, kind, status, progress, output_path, error, payload_json, created_at, updated_at) "
        "VALUES(?,?,?, 'clip', 'pending', 0.0, NULL, NULL, ?, ?, ?)",
        (qid, session_id or c["session_id"], clip_id, json.dumps({"hook_title": c.get("hook_title") or f"Clip #{c.get('rank', 1)}"}), t, t),
    )
    _ensure_worker()
    return db.one("SELECT * FROM render_queue WHERE id=?", (qid,))


def enqueue_batch(clip_ids: list[str]) -> dict:
    queued = []
    skipped = []
    for cid in clip_ids:
        try:
            queued.append(enqueue_clip(cid))
        except Exception as exc:  # noqa: BLE001
            skipped.append({"clip_id": cid, "reason": str(exc)})
    return {"queued": queued, "skipped": skipped, "count": len(queued)}


def retry_item(qid: str) -> dict:
    row = db.one("SELECT * FROM render_queue WHERE id=?", (qid,))
    if not row:
        raise LookupError("Item antrean tidak ditemukan.")
    if row["status"] == "rendering":
        raise ValueError("Item sedang dirender.")
    db.update("render_queue", qid, {"status": "pending", "progress": 0.0, "error": None})
    _ensure_worker()
    return db.one("SELECT * FROM render_queue WHERE id=?", (qid,))


def delete_item(qid: str):
    row = db.one("SELECT * FROM render_queue WHERE id=?", (qid,))
    if not row:
        raise LookupError("Item antrean tidak ditemukan.")
    if row["status"] == "rendering":
        raise ValueError("Tidak dapat menghapus item yang sedang dirender.")
    db.exec_("DELETE FROM render_queue WHERE id=?", (qid,))


def _ensure_worker():
    global _worker_thread
    with _queue_lock:
        if _worker_thread is not None and _worker_thread.is_alive():
            return
        _worker_thread = threading.Thread(target=_run_loop, name="deathclips-render-queue", daemon=True)
        _worker_thread.start()


def _run_loop():
    while True:
        try:
            item = db.one("SELECT * FROM render_queue WHERE status='pending' ORDER BY created_at ASC LIMIT 1")
        except Exception:  # noqa: BLE001
            return
        if not item:
            return
        qid = item["id"]
        try:
            db.update("render_queue", qid, {"status": "rendering", "progress": 5.0, "error": None})
            _execute_item(item)
        except Exception as exc:  # noqa: BLE001
            try:
                db.update("render_queue", qid, {"status": "failed", "error": str(exc)[-500:]})
            except Exception:  # noqa: BLE001
                return


def _execute_item(item: dict):
    qid = item["id"]
    cid = item["clip_id"]
    c = db.one("SELECT * FROM clips WHERE id=?", (cid,))
    if not c:
        raise RuntimeError("Klip tidak ditemukan di database.")
    if c.get("review_status") != "approved":
        raise RuntimeError("Klip belum disetujui (review gate).")
    s = db.one("SELECT * FROM sessions WHERE id=?", (c["session_id"],))
    if not s or not s.get("source_path") or not Path(s["source_path"]).is_file():
        raise RuntimeError("Video sumber tidak ditemukan.")

    proj = db.one("SELECT * FROM projects WHERE id=?", (s["project_id"],)) if s.get("project_id") else None
    settings = db.get_settings()
    spd = speed_mod.resolve_clip_speed(c, project=proj, settings=settings)

    src = Path(s["source_path"])
    work = pipeline.work_dir(s["id"], s["output_dir"])
    res_dir = Path(s["output_dir"])
    res_dir.mkdir(parents=True, exist_ok=True)
    out = res_dir / f"{int(c.get('rank') or 1):02d} - {pipeline.safe_name(c.get('hook_title') or 'clip', 60)}.mp4"
    tr_row = db.one("SELECT words FROM transcripts WHERE session_id=?", (s["id"],))
    words = json.loads((tr_row or {}).get("words") or "[]")
    job = Job()

    def on_prog(frac: float):
        try:
            db.update("render_queue", qid, {"progress": round(min(99.0, max(5.0, frac * 100.0)), 1)})
        except Exception:  # noqa: BLE001
            pass

    thumb = render_clip(
        src, s["width"], s["height"], c, words, out, work, job,
        style=styles.get(c["caption_style_id"]),
        analysis=None,
        watermark=pipeline.watermark_settings(),
        on_progress=on_prog,
        source_dur=s.get("duration_s"),
        speed_info=spd,
    )
    db.update("clips", c["id"], {"status": "done", "output_path": str(out), "thumb_path": str(thumb)})
    db.update("render_queue", qid, {"status": "completed", "progress": 100.0, "output_path": str(out), "error": None})
