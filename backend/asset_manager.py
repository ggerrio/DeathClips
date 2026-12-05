"""Local Asset Management, Missing-File Detection, Safe Relinking & Safe Temp Cleanup (Workstream 8D).

Safety guarantees:
- Never deletes or modifies original user source videos or completed final exports.
- Safe relinking validates new paths with ffprobe + compares duration & fingerprint.
- Temp cleanup ONLY targets `.work/` subdirectories and `*.part.mp4` files strictly older than 5 minutes,
  and refuses to run whenever any analysis or render job is active.
"""
import os
import time
from pathlib import Path

import batch_orchestrator
import config
import db
import folder_scanner
import pipeline
from proc import probe

MIN_TEMP_AGE_S = 300.0  # 5 minutes


def project_assets(project_id: str) -> dict:
    """Return asset inventory for a project with live missing/fingerprint checks."""
    proj = db.one("SELECT id, name FROM projects WHERE id=?", (project_id,))
    if not proj:
        raise ValueError("Proyek tidak ditemukan")
    sessions = db.all_(
        "SELECT id, title, source_path, source_fingerprint, duration_s, width, height, stage, created_at "
        "FROM sessions WHERE project_id=? ORDER BY created_at DESC",
        (project_id,),
    )
    items = []
    missing_count = 0
    total_source_bytes = 0
    for s in sessions:
        sp = s.get("source_path") or ""
        p = Path(sp) if sp else None
        exists = bool(p and p.is_file())
        size_bytes = p.stat().st_size if exists else 0
        total_source_bytes += size_bytes
        if not exists:
            status = "missing"
            missing_count += 1
        else:
            fp_now = folder_scanner.file_fingerprint(p)
            stored_fp = s.get("source_fingerprint") or ""
            status = "changed" if (stored_fp and fp_now and fp_now != stored_fp) else "ok"

        clip_cnt = db.one("SELECT COUNT(*) AS n FROM clips WHERE session_id=?", (s["id"],))["n"]
        tr_ok = bool(db.one("SELECT 1 FROM transcripts WHERE session_id=?", (s["id"],)))
        exp_cnt = db.one(
            "SELECT COUNT(*) AS n FROM clips WHERE session_id=? AND status='done' AND output_path IS NOT NULL",
            (s["id"],),
        )["n"]
        items.append({
            "session_id": s["id"],
            "title": s["title"] or (p.stem if p else s["id"]),
            "source_path": sp,
            "status": status,
            "size_bytes": size_bytes,
            "duration_s": s.get("duration_s"),
            "width": s.get("width"),
            "height": s.get("height"),
            "stage": s.get("stage"),
            "clip_count": int(clip_cnt or 0),
            "has_transcript": tr_ok,
            "export_count": int(exp_cnt or 0),
        })
    return {
        "project_id": project_id,
        "total_assets": len(items),
        "missing_count": missing_count,
        "total_source_bytes": total_source_bytes,
        "assets": items,
    }


def relink_session(session_id: str, new_path: str) -> dict:
    """Safely relink a session's source_path to a valid local video file."""
    sess = db.one("SELECT * FROM sessions WHERE id=?", (session_id,))
    if not sess:
        raise LookupError("Sesi video tidak ditemukan")
    raw = str(new_path or "").strip()
    if not raw:
        raise ValueError("Path file baru wajib diisi")
    p = Path(raw)
    if not p.is_file():
        raise ValueError(f"File tidak ditemukan: {p}")

    # Validate media integrity via ffprobe (raises RuntimeError if unreadable or no video stream)
    try:
        info = probe(p)
    except RuntimeError as exc:
        raise ValueError(f"File tidak valid untuk relink: {exc}") from None

    norm_p = folder_scanner.normalize_path(p)
    new_fp = folder_scanner.file_fingerprint(Path(norm_p))
    old_fp = sess.get("source_fingerprint") or ""
    old_dur = sess.get("duration_s")

    warnings = []
    exact_match = bool(old_fp and new_fp and old_fp == new_fp)
    if old_dur is not None and abs(float(info["duration"]) - float(old_dur)) > 2.0:
        warnings.append(
            f"Durasi berbeda dari file lama ({float(old_dur):.1f}s -> {float(info['duration']):.1f}s); "
            "periksa kembali batas klip dan subtitle."
        )
    if old_fp and not exact_match:
        warnings.append("Sidik file berbeda dari sumber asli (file mungkin telah di-re-encode atau diganti).")

    db.update("sessions", session_id, {
        "source_path": norm_p,
        "source_fingerprint": new_fp,
        "duration_s": float(info["duration"]),
        "width": int(info["width"]),
        "height": int(info["height"]),
        "fps": float(info["fps"]),
    })
    return {
        "ok": True,
        "session_id": session_id,
        "source_path": norm_p,
        "exact_fingerprint_match": exact_match,
        "duration_s": float(info["duration"]),
        "warnings": warnings,
    }


def _any_job_active() -> bool:
    if batch_orchestrator.has_active_work():
        return True
    if getattr(pipeline, "_jobs", None):
        return len(pipeline._jobs) > 0
    return False


def _iter_temp_targets(output_root: Path) -> list[Path]:
    """Return ONLY `.work/` files and `*.part.mp4` temp artifacts under output_root."""
    targets: list[Path] = []
    if not output_root.exists():
        return targets
    for p in output_root.rglob("*"):
        if not p.is_file():
            continue
        in_work = any(part == ".work" for part in p.relative_to(output_root).parts[:-1])
        is_part = p.name.endswith(".part.mp4")
        if in_work or is_part:
            targets.append(p)
    return targets


def storage_summary() -> dict:
    """Summarize local DB, exports, and temporary file sizes."""
    out_root = pipeline.output_root()
    db_bytes = config.DB_PATH.stat().st_size if config.DB_PATH.is_file() else 0
    temp_files = _iter_temp_targets(out_root)
    temp_set = set(temp_files)
    temp_bytes = sum(p.stat().st_size for p in temp_files if p.exists())
    export_bytes = 0
    export_count = 0
    if out_root.exists():
        for p in out_root.rglob("*.mp4"):
            if p in temp_set or not p.is_file():
                continue
            export_bytes += p.stat().st_size
            export_count += 1
    return {
        "data_dir": str(config.DATA),
        "output_dir": str(out_root),
        "db_bytes": db_bytes,
        "export_count": export_count,
        "export_bytes": export_bytes,
        "temp_file_count": len(temp_files),
        "temp_bytes": temp_bytes,
        "active_jobs": _any_job_active(),
    }


def cleanup_temp_files(min_age_s: float = MIN_TEMP_AGE_S) -> dict:
    """Safely remove stale `.work/` and `*.part.mp4` files older than min_age_s when idle."""
    if _any_job_active():
        raise RuntimeError("Pembersihan temp dibatalkan: masih ada proses analisis atau render yang aktif.")
    out_root = pipeline.output_root()
    now_ts = time.time()
    deleted: list[str] = []
    skipped: list[dict] = []
    freed_bytes = 0
    for p in _iter_temp_targets(out_root):
        try:
            st = p.stat()
        except OSError:
            continue
        age = now_ts - st.st_mtime
        if age < float(min_age_s):
            skipped.append({"path": str(p), "reason": f"terlalu baru ({int(age)}s < {int(min_age_s)}s)"})
            continue
        try:
            os.unlink(p)
            deleted.append(str(p))
            freed_bytes += st.st_size
        except OSError as exc:
            skipped.append({"path": str(p), "reason": str(exc)})
    return {
        "ok": True,
        "deleted_count": len(deleted),
        "freed_bytes": freed_bytes,
        "deleted": deleted,
        "skipped": skipped,
    }
