"""Dedicated local batch orchestration layer for analysis and rendering jobs.

Responsibilities:
- Create & schedule analysis batches (multi-video folder import) and render batches
  (approved clips across one or multiple videos in a project).
- Separate conservative concurrency limits (default: 1 analysis, 1 render).
- Per-session and per-clip active locks preventing duplicate concurrent processing.
- Per-item failure isolation, cooperative cancellation, and retry of failed items.
- Collision-safe project export paths + export_revisions/export_jobs history recording.
"""
from concurrent.futures import ThreadPoolExecutor
import json
import threading
import time
from pathlib import Path

import db
import folder_scanner
import pipeline
from proc import Cancelled, Job, probe
from render import clip_segments, render_clip
from server_util import safe_name
import styles

DEFAULT_ANALYSIS_CONCURRENCY = 1
DEFAULT_RENDER_CONCURRENCY = 1
MAX_CONCURRENCY = 4

_lock = threading.Lock()
_active_sessions: set[str] = set()
_active_clips: set[str] = set()
_batch_cancels: dict[str, threading.Event] = {}
_batch_jobs: dict[str, set[Job]] = {}


def _append_error_history(item_id: str, stage: str, msg: str):
    row = db.one("SELECT error_history FROM batch_items WHERE id=?", (item_id,))
    try:
        hist = json.loads((row or {}).get("error_history") or "[]")
    except ValueError:
        hist = []
    hist.append({"ts": db.now(), "stage": stage, "error": msg[:400]})
    db.update("batch_items", item_id, {"error_history": json.dumps(hist[-10:], ensure_ascii=False)})


def _unique_export_path(dest_dir: Path, base_stem: str, ext: str = ".mp4") -> Path:
    """Return a collision-safe output path without overwriting unrelated existing files."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    cand = dest_dir / f"{base_stem}{ext}"
    if not cand.exists():
        return cand
    n = 2
    while True:
        cand = dest_dir / f"{base_stem}-{n}{ext}"
        if not cand.exists():
            return cand
        n += 1


def _finalize_batch_status(batch_id: str):
    items = db.all_("SELECT status FROM batch_items WHERE batch_id=?", (batch_id,))
    if not items:
        db.update("batch_jobs", batch_id, {"status": "completed"})
        return
    statuses = [r["status"] for r in items]
    ok_n = sum(1 for s in statuses if s in ("completed", "review", "skipped"))
    fail_n = sum(1 for s in statuses if s == "failed")
    cancel_n = sum(1 for s in statuses if s == "cancelled")
    if cancel_n > 0:
        final = "cancelled"
    elif fail_n == 0:
        final = "completed"
    elif ok_n > 0:
        final = "completed_with_errors"
    else:
        final = "failed"
    db.update("batch_jobs", batch_id, {"status": final})


def summarize_batch(batch_id: str) -> dict | None:
    b = db.one("SELECT * FROM batch_jobs WHERE id=?", (batch_id,))
    if not b:
        return None
    items = db.all_(
        "SELECT bi.*, s.title AS session_title, c.hook_title AS clip_title, c.rank AS clip_rank "
        "FROM batch_items bi "
        "LEFT JOIN sessions s ON s.id=bi.session_id "
        "LEFT JOIN clips c ON c.id=bi.clip_id "
        "WHERE bi.batch_id=? ORDER BY bi.created_at",
        (batch_id,),
    )
    total = len(items)
    counts = {
        "total": total,
        "queued": sum(1 for x in items if x["status"] == "queued"),
        "processing": sum(1 for x in items if x["status"] in ("probing", "transcribing", "analyzing", "rendering")),
        "completed": sum(1 for x in items if x["status"] in ("completed", "review")),
        "failed": sum(1 for x in items if x["status"] == "failed"),
        "cancelled": sum(1 for x in items if x["status"] == "cancelled"),
        "skipped": sum(1 for x in items if x["status"] == "skipped"),
    }
    if total > 0:
        done_prog = sum(
            100.0 if x["status"] in ("completed", "review", "failed", "cancelled", "skipped") else float(x.get("progress") or 0.0)
            for x in items
        )
        pct = round(done_prog / total, 1)
    else:
        pct = 100.0
    b["counts"] = counts
    b["progress_pct"] = pct
    b["items"] = items
    return b


def has_active_work() -> bool:
    """Return True if any batch analysis/render job is currently queued or running."""
    with _lock:
        if _active_sessions or _active_clips:
            return True
    row = db.one("SELECT COUNT(*) AS n FROM batch_jobs WHERE status IN ('queued','processing')")
    return bool(row and row["n"] > 0)


def set_batch_priority(batch_id: str, priority: int) -> dict:
    p = max(-1, min(1, int(priority)))
    b = db.one("SELECT id FROM batch_jobs WHERE id=?", (batch_id,))
    if not b:
        raise ValueError("Batch job tidak ditemukan")
    db.update("batch_jobs", batch_id, {"priority": p})
    return summarize_batch(batch_id)


def list_batches(project_id: str | None = None, limit: int = 30, status_filter: str | None = None) -> list[dict]:
    where = []
    args: list = []
    if project_id:
        where.append("project_id=?")
        args.append(project_id)
    if status_filter and status_filter != "all":
        where.append("status=?")
        args.append(status_filter)
    w_sql = f"WHERE {' AND '.join(where)} " if where else ""
    rows = db.all_(
        f"SELECT id FROM batch_jobs {w_sql}"
        "ORDER BY CASE WHEN status IN ('queued','processing') THEN 0 ELSE 1 END ASC, "
        "priority DESC, created_at DESC LIMIT ?",
        (*args, limit),
    )
    return [b for b in (summarize_batch(r["id"]) for r in rows) if b is not None]


def pipeline_summary(project_id: str) -> dict:
    """Return project-level production pipeline funnel counts and next human action."""
    proj = db.one("SELECT * FROM projects WHERE id=?", (project_id,))
    if not proj:
        raise ValueError("Proyek tidak ditemukan")
    sessions = db.all_("SELECT id, source_path, stage FROM sessions WHERE project_id=?", (project_id,))
    missing_assets = sum(1 for s in sessions if s.get("source_path") and not Path(s["source_path"]).is_file())
    analyzing = sum(1 for s in sessions if s["stage"] in ("queued", "fetch", "transcribe", "detect"))
    c_stats = db.one(
        "SELECT "
        "SUM(CASE WHEN c.review_status='pending' THEN 1 ELSE 0 END) AS pending_review, "
        "SUM(CASE WHEN c.review_status='approved' THEN 1 ELSE 0 END) AS approved, "
        "SUM(CASE WHEN c.review_status='rejected' THEN 1 ELSE 0 END) AS rejected, "
        "SUM(CASE WHEN c.status='done' THEN 1 ELSE 0 END) AS rendered "
        "FROM clips c JOIN sessions s ON s.id=c.session_id WHERE s.project_id=?",
        (project_id,),
    ) or {}
    failed_items = db.one(
        "SELECT COUNT(*) AS n FROM batch_items bi JOIN batch_jobs bj ON bj.id=bi.batch_id "
        "WHERE bj.project_id=? AND bi.status='failed'",
        (project_id,),
    )["n"]
    active_batches = db.one(
        "SELECT COUNT(*) AS n FROM batch_jobs WHERE project_id=? AND status IN ('queued','processing')",
        (project_id,),
    )["n"]
    import workflow_templates
    tpl = workflow_templates.get(proj.get("workflow_template_id"))
    pending_rev = int(c_stats.get("pending_review") or 0)
    approved = int(c_stats.get("approved") or 0)
    rendered = int(c_stats.get("rendered") or 0)
    if not sessions:
        next_action = "import"
    elif analyzing > 0:
        next_action = "wait_analysis"
    elif pending_rev > 0:
        next_action = "review"
    elif approved > rendered:
        next_action = "render"
    else:
        next_action = "done"
    return {
        "project_id": project_id,
        "workflow_template": tpl["name"] if tpl else None,
        "stages": {
            "imported": len(sessions),
            "analyzing": analyzing,
            "pending_review": pending_rev,
            "approved": approved,
            "rejected": int(c_stats.get("rejected") or 0),
            "rendered": rendered,
            "failed": int(failed_items or 0),
            "missing_assets": missing_assets,
        },
        "active_batches": int(active_batches or 0),
        "next_action": next_action,
    }


# ---------- Import & Analysis Batch ----------

def create_analysis_batch(
    project_id: str,
    file_paths: list[str],
    opts: dict | None = None,
    concurrency: int = DEFAULT_ANALYSIS_CONCURRENCY,
    start_async: bool = True,
    priority: int = 0,
) -> dict:
    """Import non-duplicate local videos into project_id and queue an analysis batch."""
    import export_presets
    import workflow_templates

    proj = db.one("SELECT * FROM projects WHERE id=?", (project_id,))
    if not proj:
        raise ValueError("Proyek tidak ditemukan")
    if not file_paths:
        raise ValueError("Pilih minimal 1 file video untuk diimpor")

    st = db.get_settings()
    opts = opts or {}
    wf_id = opts.get("workflow_template_id") or proj.get("workflow_template_id")
    tpl = workflow_templates.get(wf_id) if wf_id else None
    ep_id = (tpl or {}).get("export_preset_id") or proj.get("default_export_preset_id")
    ep = export_presets.get(ep_id) if ep_id else None

    out_dir = pipeline._ensure_output_dir(opts.get("output_dir"), st)
    profile = opts.get("content_profile") or (tpl or {}).get("content_profile") or proj.get("content_profile") or st.get("content_profile") or "general"
    if profile not in ("general", "podcast", "gaming"):
        profile = "general"
    clip_count = max(1, min(10, int(opts.get("clip_count") or (tpl or {}).get("clip_count") or st.get("clip_count") or 5)))
    clip_dur = opts.get("clip_duration") or (tpl or {}).get("clip_duration") or st.get("clip_duration") or "30-60"
    if clip_dur not in ("30", "60", "90", "30-60", "60-90"):
        clip_dur = "30-60"
    whisper_model = st.get("whisper_model") or "base"
    session_opts = {
        "format": opts.get("format") or (ep or {}).get("format") or "face916",
        "resolution": opts.get("resolution") or (ep or {}).get("resolution") or st.get("resolution") or "1080p",
        "subtitle_on": 1 if opts.get("subtitle_on", (ep or {}).get("subtitle_on", True)) else 0,
        "gaming_split": float(opts.get("gaming_split") or (ep or {}).get("gaming_split") or 0.40),
        "caption_style_id": opts.get("caption_style_id") or (tpl or {}).get("caption_style_id") or (ep or {}).get("caption_style_id") or st.get("caption_style_id") or styles.DEFAULT_ID,
        "title_overlay": 1 if opts.get("title_overlay", (ep or {}).get("title_overlay", 0)) else 0,
        "hook_clip_on": 1 if opts.get("hook_clip_on", (ep or {}).get("hook_clip_on", 0)) else 0,
        "content_profile": profile,
    }

    # Build duplicate lookup for this project
    existing_rows = db.all_(
        "SELECT id, source_path, source_fingerprint, stage FROM sessions WHERE project_id=?",
        (project_id,),
    )
    by_path: dict[str, dict] = {}
    by_fp: dict[str, dict] = {}
    for r in existing_rows:
        if r.get("source_path"):
            try:
                by_path[folder_scanner.normalize_path(r["source_path"]).lower()] = r
            except OSError:
                by_path[str(r["source_path"]).lower()] = r
        if r.get("source_fingerprint"):
            by_fp[r["source_fingerprint"]] = r

    imported_items: list[tuple[str, str]] = []  # (session_id, norm_path)
    skipped_duplicates: list[dict] = []
    seen_in_req: set[str] = set()
    now_ = db.now()

    for raw_p in file_paths:
        p = Path(raw_p)
        if not p.is_file():
            continue
        norm_p = folder_scanner.normalize_path(p)
        low_p = norm_p.lower()
        if low_p in seen_in_req:
            continue
        seen_in_req.add(low_p)

        fp = folder_scanner.file_fingerprint(Path(norm_p))
        dup = by_path.get(low_p) or by_fp.get(fp)
        if dup and dup.get("stage") not in ("error", "cancelled"):
            skipped_duplicates.append({"path": norm_p, "existing_session_id": dup["id"]})
            continue

        if dup and dup.get("stage") in ("error", "cancelled"):
            sid = dup["id"]
            db.update("sessions", sid, {
                "stage": "queued", "error": None, "source_fingerprint": fp,
                "content_profile": profile, "opts": json.dumps(session_opts),
            })
        else:
            sid = db.new_id()
            db.exec_(
                "INSERT INTO sessions(id, project_id, source_type, source_url, source_path, source_fingerprint, title, "
                "provider, model, transcribe_mode, content_profile, clip_count, clip_duration, stage, output_dir, opts, "
                "created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    sid, project_id, "file", None, norm_p, fp, Path(norm_p).stem,
                    "local", f"faster-whisper:{whisper_model}", "offline", profile,
                    clip_count, clip_dur, "queued", str(out_dir), json.dumps(session_opts),
                    now_, now_,
                ),
            )
            by_path[low_p] = {"id": sid, "stage": "queued"}
            by_fp[fp] = {"id": sid, "stage": "queued"}
        imported_items.append((sid, norm_p))

    if not imported_items:
        raise ValueError(
            "Semua file yang dipilih sudah ada di proyek ini (duplikat) atau tidak valid."
            if skipped_duplicates else "Tidak ada file video valid yang dapat diimpor."
        )

    bid = db.new_id()
    conc = max(1, min(MAX_CONCURRENCY, int(concurrency or DEFAULT_ANALYSIS_CONCURRENCY)))
    prio = max(-1, min(1, int(priority or 0)))
    db.exec_(
        "INSERT INTO batch_jobs(id, project_id, kind, status, priority, concurrency, total_items, created_at, updated_at) "
        "VALUES(?,?,?,?,?,?,?,?,?)",
        (bid, project_id, "analysis", "queued", prio, conc, len(imported_items), now_, now_),
    )
    for sid, norm_p in imported_items:
        db.exec_(
            "INSERT INTO batch_items(id, batch_id, session_id, source_path, status, stage, progress, attempts, created_at, updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)",
            (db.new_id(), bid, sid, norm_p, "queued", "queued", 0.0, 0, now_, now_),
        )

    if start_async:
        _dispatch_batch(bid)
    summary = summarize_batch(bid)
    summary["skipped_duplicates"] = skipped_duplicates
    return summary


# ---------- Batch Rendering ----------

def create_render_batch(
    project_id: str,
    clip_ids: list[str],
    concurrency: int = DEFAULT_RENDER_CONCURRENCY,
    start_async: bool = True,
    priority: int = 0,
) -> dict:
    """Create a render batch for explicitly approved clips across a project."""
    proj = db.one("SELECT * FROM projects WHERE id=?", (project_id,))
    if not proj:
        raise ValueError("Proyek tidak ditemukan")
    unique_ids = list(dict.fromkeys(cid for cid in (clip_ids or []) if cid))
    if not unique_ids:
        raise ValueError("Pilih minimal 1 klip yang sudah disetujui untuk dirender")

    valid_clips = []
    for cid in unique_ids:
        row = db.one(
            "SELECT c.*, s.project_id, s.source_path FROM clips c JOIN sessions s ON s.id=c.session_id WHERE c.id=?",
            (cid,),
        )
        if not row or row["project_id"] != project_id:
            raise ValueError(f"Klip tidak ditemukan di proyek ini: {cid}")
        if row.get("review_status") != "approved":
            raise PermissionError(f"Klip '{row['hook_title']}' belum disetujui (status: {row.get('review_status')}).")
        in_flight = db.one(
            "SELECT bi.id FROM batch_items bi JOIN batch_jobs bj ON bj.id=bi.batch_id "
            "WHERE bi.clip_id=? AND bj.kind='render' AND bi.status IN ('queued','rendering')",
            (cid,),
        )
        if in_flight:
            raise RuntimeError(f"Klip '{row['hook_title']}' sudah berada dalam antrean render aktif.")
        valid_clips.append(row)

    bid = db.new_id()
    now_ = db.now()
    conc = max(1, min(MAX_CONCURRENCY, int(concurrency or DEFAULT_RENDER_CONCURRENCY)))
    prio = max(-1, min(1, int(priority or 0)))
    db.exec_(
        "INSERT INTO batch_jobs(id, project_id, kind, status, priority, concurrency, total_items, created_at, updated_at) "
        "VALUES(?,?,?,?,?,?,?,?,?)",
        (bid, project_id, "render", "queued", prio, conc, len(valid_clips), now_, now_),
    )
    for c in valid_clips:
        db.exec_(
            "INSERT INTO batch_items(id, batch_id, session_id, clip_id, source_path, status, stage, progress, attempts, created_at, updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (db.new_id(), bid, c["session_id"], c["id"], c["source_path"], "queued", "queued", 0.0, 0, now_, now_),
        )

    if start_async:
        _dispatch_batch(bid)
    return summarize_batch(bid)


# ---------- Execution, Cancellation & Retry ----------

def _dispatch_batch(batch_id: str):
    t = threading.Thread(target=run_batch_sync, args=(batch_id,), name=f"batch-{batch_id[:8]}", daemon=True)
    t.start()


def cancel_batch(batch_id: str) -> dict:
    b = db.one("SELECT * FROM batch_jobs WHERE id=?", (batch_id,))
    if not b:
        raise ValueError("Batch job tidak ditemukan")
    with _lock:
        ev = _batch_cancels.setdefault(batch_id, threading.Event())
        ev.set()
        for j in list(_batch_jobs.get(batch_id) or ()):
            j.cancel()
    db.exec_(
        "UPDATE batch_items SET status='cancelled', stage='cancelled', updated_at=? WHERE batch_id=? AND status='queued'",
        (db.now(), batch_id),
    )
    _finalize_batch_status(batch_id)
    return summarize_batch(batch_id)


def retry_batch(batch_id: str, item_id: str | None = None, start_async: bool = True) -> dict:
    b = db.one("SELECT * FROM batch_jobs WHERE id=?", (batch_id,))
    if not b:
        raise ValueError("Batch job tidak ditemukan")
    if item_id:
        row = db.one("SELECT * FROM batch_items WHERE id=? AND batch_id=?", (item_id, batch_id))
        if not row:
            raise ValueError("Item batch tidak ditemukan")
        if row["status"] not in ("failed", "cancelled"):
            raise ValueError("Hanya item yang gagal atau dibatalkan yang dapat dicoba lagi")
        db.update("batch_items", item_id, {"status": "queued", "stage": "queued", "progress": 0.0, "error": None})
    else:
        changed = db.conn().execute(
            "UPDATE batch_items SET status='queued', stage='queued', progress=0.0, error=NULL, updated_at=? "
            "WHERE batch_id=? AND status IN ('failed','cancelled')",
            (db.now(), batch_id),
        ).rowcount
        db.conn().commit()
        if not changed:
            raise ValueError("Tidak ada item gagal atau dibatalkan untuk dicoba lagi")
    with _lock:
        _batch_cancels.pop(batch_id, None)
    db.update("batch_jobs", batch_id, {"status": "queued"})
    if start_async:
        _dispatch_batch(batch_id)
    return summarize_batch(batch_id)


def run_batch_sync(batch_id: str) -> dict:
    """Execute all queued items in a batch job respecting concurrency & failure isolation."""
    b = db.one("SELECT * FROM batch_jobs WHERE id=?", (batch_id,))
    if not b:
        raise ValueError("Batch job tidak ditemukan")

    with _lock:
        cancel_ev = _batch_cancels.setdefault(batch_id, threading.Event())
        _batch_jobs.setdefault(batch_id, set())

    db.update("batch_jobs", batch_id, {"status": "processing"})
    queued = db.all_(
        "SELECT * FROM batch_items WHERE batch_id=? AND status='queued' ORDER BY created_at",
        (batch_id,),
    )
    conc = max(1, min(MAX_CONCURRENCY, int(b.get("concurrency") or 1)))
    runner = _run_analysis_item if b["kind"] == "analysis" else _run_render_item

    try:
        if conc == 1:
            for item in queued:
                if cancel_ev.is_set():
                    db.update("batch_items", item["id"], {"status": "cancelled", "stage": "cancelled"})
                    continue
                runner(batch_id, item, cancel_ev)
        else:
            with ThreadPoolExecutor(max_workers=conc) as pool:
                futs = [pool.submit(runner, batch_id, item, cancel_ev) for item in queued]
                for f in futs:
                    f.result()
    finally:
        _finalize_batch_status(batch_id)
        with _lock:
            _batch_jobs.pop(batch_id, None)
            _batch_cancels.pop(batch_id, None)

    return summarize_batch(batch_id)


def _run_analysis_item(batch_id: str, item: dict, cancel_ev: threading.Event):
    iid = item["id"]
    sid = item["session_id"]
    if cancel_ev.is_set():
        db.update("batch_items", iid, {"status": "cancelled", "stage": "cancelled"})
        return

    with _lock:
        if sid in _active_sessions:
            db.update("batch_items", iid, {"status": "skipped", "error": "Sesi sedang diproses worker lain"})
            return
        _active_sessions.add(sid)

    job = Job()
    with _lock:
        _batch_jobs.setdefault(batch_id, set()).add(job)

    cur_stage = "probing"
    try:
        if cancel_ev.is_set():
            raise Cancelled()
        db.update("batch_items", iid, {
            "status": "probing", "stage": "probing", "progress": 5.0,
            "attempts": int(item.get("attempts") or 0) + 1, "started_at": db.now(), "error": None,
        })
        s = db.one("SELECT * FROM sessions WHERE id=?", (sid,))
        opts = json.loads(s.get("opts") or "{}")
        work = pipeline.work_dir(sid, s["output_dir"])
        work.mkdir(parents=True, exist_ok=True)

        def ev(kind, **d):
            if kind == "progress":
                pct = float(d.get("pct") or 0.0)
                st_name = d.get("stage")
                if st_name == "transcribe":
                    db.update("batch_items", iid, {"progress": round(15.0 + pct * 0.40, 1)})
                elif st_name == "detect":
                    db.update("batch_items", iid, {"progress": round(55.0 + pct * 0.45, 1)})
            pipeline.emit(sid, kind, **d)

        src, info = pipeline._ingest_and_probe(sid, s, job)
        analysis_mode = str(opts.get("analysis_mode") or "smart").lower()
        if analysis_mode == "full":
            cur_stage = "transcribing"
            db.update("batch_items", iid, {"status": "transcribing", "stage": "transcribing", "progress": 15.0})
            tr = pipeline._transcribe_local(sid, s, src, info, job, ev)

            cur_stage = "analyzing"
            db.update("batch_items", iid, {"status": "analyzing", "stage": "analyzing", "progress": 55.0})
            candidates = pipeline._analyze_and_detect(sid, s, opts, src, info, tr, job)
        else:
            cur_stage = "analyzing"
            db.update("batch_items", iid, {"status": "analyzing", "stage": "analyzing", "progress": 20.0})
            candidates = pipeline._run_smart_clipping(sid, s, opts, src, info, job, ev)
        pipeline.emit(sid, "clips")

        if candidates:
            db.update("sessions", sid, {"stage": "review", "error": None})
            pipeline.emit(sid, "stage", stage="review")
            db.update("batch_items", iid, {"status": "review", "stage": "review", "progress": 100.0, "finished_at": db.now()})
        else:
            db.update("sessions", sid, {"stage": "done", "error": None})
            pipeline.emit(sid, "stage", stage="done", failed=0)
            db.update("batch_items", iid, {"status": "completed", "stage": "done", "progress": 100.0, "finished_at": db.now()})
    except Cancelled:
        db.update("sessions", sid, {"stage": "cancelled", "error": None})
        db.update("batch_items", iid, {"status": "cancelled", "stage": "cancelled", "finished_at": db.now()})
    except Exception as exc:  # noqa: BLE001
        msg = str(exc) or exc.__class__.__name__
        db.update("sessions", sid, {"stage": "error", "error": msg[:400]})
        db.update("batch_items", iid, {"status": "failed", "stage": cur_stage, "error": msg[:400], "finished_at": db.now()})
        _append_error_history(iid, cur_stage, msg)
    finally:
        with _lock:
            _active_sessions.discard(sid)
            if batch_id in _batch_jobs:
                _batch_jobs[batch_id].discard(job)


def _run_render_item(batch_id: str, item: dict, cancel_ev: threading.Event):
    iid = item["id"]
    sid = item["session_id"]
    cid = item["clip_id"]
    if cancel_ev.is_set():
        db.update("batch_items", iid, {"status": "cancelled", "stage": "cancelled"})
        return

    with _lock:
        if cid in _active_clips:
            db.update("batch_items", iid, {"status": "skipped", "error": "Klip sedang dirender worker lain"})
            return
        _active_clips.add(cid)

    job = Job()
    with _lock:
        _batch_jobs.setdefault(batch_id, set()).add(job)

    try:
        if cancel_ev.is_set():
            raise Cancelled()
        # Revalidate approval immediately before rendering
        c = db.one("SELECT * FROM clips WHERE id=?", (cid,))
        if not c:
            raise RuntimeError("Klip tidak ditemukan")
        if c.get("review_status") != "approved":
            raise PermissionError(f"Klip tidak lagi berstatus approved ({c.get('review_status')}); render dibatalkan.")

        s = db.one("SELECT * FROM sessions WHERE id=?", (sid,))
        proj = db.one("SELECT * FROM projects WHERE id=?", (s["project_id"],)) if s.get("project_id") else None
        src = Path(s["source_path"])
        if not src.exists():
            raise RuntimeError(f"Video sumber tidak ditemukan: {src}")

        db.update("batch_items", iid, {
            "status": "rendering", "stage": "rendering", "progress": 5.0,
            "attempts": int(item.get("attempts") or 0) + 1, "started_at": db.now(), "error": None,
        })
        db.update("clips", cid, {"status": "rendering", "error": None})

        info = probe(src)
        tr = db.one("SELECT words FROM transcripts WHERE session_id=?", (sid,))
        words = json.loads(tr["words"]) if tr else []
        work = pipeline.work_dir(sid, s["output_dir"])
        work.mkdir(parents=True, exist_ok=True)

        proj_dir = safe_name(proj["name"], 50) if proj else "Project"
        vid_dir = safe_name(s.get("title") or src.stem, 50)
        export_dir = Path(s["output_dir"]) / proj_dir / "exports" / vid_dir
        base_stem = f"{c['rank']:02d} - {safe_name(c['hook_title'], 60)}"
        out = _unique_export_path(export_dir, base_stem, ".mp4")

        manual_gaming = c["format"] == "gaming916" and json.loads(c.get("gaming_crop") or "{}").get("mode") == "manual"
        use_track = bool(c["face_tracking"]) and c["format"] in pipeline.TRACKED and not manual_gaming
        analysis = pipeline._analysis(sid, s, c, src, job) if use_track else None

        def on_prog(frac):
            db.update("batch_items", iid, {"progress": round(10.0 + frac * 88.0, 1)})

        import speed as speed_mod
        proj_row = db.one("SELECT * FROM projects WHERE id=?", (s["project_id"],)) if s.get("project_id") else None
        spd_info = speed_mod.resolve_clip_speed(c, project=proj_row, settings=db.get_settings())
        thumb = render_clip(
            src, info["width"], info["height"], c, words, out, work, job,
            style=styles.get(c["caption_style_id"]),
            analysis=analysis,
            watermark=pipeline.watermark_settings(),
            on_progress=on_prog,
            source_dur=s.get("duration_s"),
            speed_info=spd_info,
        )
        db.update("clips", cid, {"status": "done", "output_path": str(out), "thumb_path": str(thumb)})

        # Record export history in export_revisions + export_jobs
        rev_id = db.new_id()
        ej_id = db.new_id()
        from render import effective_render_config
        eff_cfg = effective_render_config(c, styles.get(c["caption_style_id"]))
        snap = {"batch_id": batch_id, "clip_id": cid, "format": c["format"], "resolution": c["resolution"], "effective_config": eff_cfg}
        db.exec_(
            "INSERT INTO export_revisions(id, clip_id, snapshot, analysis, created_at, label) VALUES(?,?,?,?,?,?)",
            (rev_id, cid, json.dumps(snap), None, db.now(), f"Batch {c['format']}/{c['resolution']}"),
        )
        db.exec_(
            "INSERT INTO export_jobs(id, revision, format, resolution, status, attempt, output) VALUES(?,?,?,?,?,?,?)",
            (ej_id, rev_id, c["format"], c["resolution"], "done", 1, str(out)),
        )

        db.update("batch_items", iid, {
            "status": "completed", "stage": "completed", "progress": 100.0,
            "output_path": str(out), "finished_at": db.now(),
        })
    except Cancelled:
        db.update("clips", cid, {"status": "cancelled"})
        db.update("batch_items", iid, {"status": "cancelled", "stage": "cancelled", "finished_at": db.now()})
    except Exception as exc:  # noqa: BLE001
        msg = str(exc) or exc.__class__.__name__
        db.update("clips", cid, {"status": "failed", "error": msg[:400]})
        db.update("batch_items", iid, {"status": "failed", "stage": "rendering", "error": msg[:400], "finished_at": db.now()})
        _append_error_history(iid, "rendering", msg)
    finally:
        with _lock:
            _active_clips.discard(cid)
            if batch_id in _batch_jobs:
                _batch_jobs[batch_id].discard(job)
