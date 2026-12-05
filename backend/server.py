"""DEATH Clips backend - API lokal untuk UI Electron.

Hanya listen di 127.0.0.1. Setiap request wajib bawa token (header X-Klipku-Token,
atau query ?t= untuk <video>/<img> yang tidak bisa kirim header).
"""
import argparse
import asyncio
from contextlib import asynccontextmanager
import json
import math
import platform
import secrets
import sys
import threading
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Annotated, Literal

# Pastikan folder backend yang dijalankan (termasuk folder hot-patch) selalu jadi prioritas pertama di sys.path
# mengalahkan entri ..\backend di python311._pth Windows embeddable.
_BACKEND_DIR = str(Path(__file__).resolve().parent)
if sys.path[:1] != [_BACKEND_DIR]:
    sys.path.insert(0, _BACKEND_DIR)

from fastapi import FastAPI, HTTPException, Request  # noqa: E402
from fastapi.middleware.cors import CORSMiddleware  # noqa: E402
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse  # noqa: E402
from pydantic import BaseModel, Field  # noqa: E402

import config  # noqa: E402
import db  # noqa: E402
import export_presets  # noqa: E402
import pipeline  # noqa: E402
import styles  # noqa: E402
import workflow_templates  # noqa: E402
from variants import Format, Resolution, router as export_router  # noqa: E402
from config import FFMPEG, SHELL_VERSION, TOKEN, YUNET  # noqa: E402
from server_util import first_line, run  # noqa: E402

def _load_app_version() -> str:
    """Resolve app version from KLIPKU_SHELL_VERSION or package.json (single source of truth)."""
    if SHELL_VERSION:
        return SHELL_VERSION
    for candidate in (
        Path(__file__).resolve().parent.parent / "package.json",
        Path(__file__).resolve().parent.parent.parent / "package.json",
    ):
        try:
            if candidate.is_file():
                data = json.loads(candidate.read_text(encoding="utf-8"))
                ver = str(data.get("version") or "").strip()
                if ver:
                    return ver
        except Exception:  # noqa: BLE001
            pass
    return "2.2.0"


VERSION = _load_app_version()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    db.init()
    styles.seed()
    export_presets.seed()
    workflow_templates.seed()
    pipeline.start_worker()
    try:
        yield
    finally:
        # Cancel active single-video jobs cleanly on shutdown
        try:
            for sid in list(getattr(pipeline, "_jobs", {}).keys()):
                pipeline.cancel_session(sid)
        except Exception:  # noqa: BLE001
            pass
        # Cancel active batch jobs cleanly on shutdown
        try:
            import batch_orchestrator
            for bid in list(getattr(batch_orchestrator, "_active_batches", {}).keys()):
                batch_orchestrator.cancel_batch(bid)
        except Exception:  # noqa: BLE001
            pass
        db.close_all_conns()


app = FastAPI(title="DEATH Clips backend", version=VERSION, lifespan=lifespan)

import expansion_routes
app.include_router(expansion_routes.router)
app.include_router(export_router)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["null", "file://"],
    allow_methods=["GET", "POST", "PATCH", "PUT", "DELETE"],
    allow_headers=["X-Klipku-Token", "Content-Type"],
    expose_headers=["X-Klipku-Provisional"],
)


def _assert_web_upload_path(path: Path) -> None:
    """Di mode Web (Docker), batasi akses file lokal hanya ke folder uploads internal."""
    if not config.WEB:
        return
    uploads_root = (config.DATA / "uploads").resolve()
    try:
        resolved = path.resolve(strict=True)
    except OSError as exc:
        raise HTTPException(400, "File tidak ditemukan") from exc
    if uploads_root not in resolved.parents:
        raise HTTPException(403, "Akses path lokal dibatasi pada mode web")


@app.middleware("http")
async def check_token(request: Request, call_next):
    if request.method != "OPTIONS" and TOKEN:
        got = request.headers.get("X-Klipku-Token") or request.query_params.get("t") or ""
        if not secrets.compare_digest(got.encode("utf-8"), TOKEN.encode("utf-8")):
            return JSONResponse({"detail": "token salah"}, status_code=401)
    try:
        return await call_next(request)
    except Exception as exc:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        return JSONResponse({"detail": f"Kesalahan server ({exc.__class__.__name__}): {exc}"}, status_code=500)


# ---------- sistem ----------

@app.get("/health")
def health():
    ok_ff, ff = run([FFMPEG, "-hide_banner", "-version"])
    try:
        import cv2
        opencv = cv2.__version__
    except Exception as e:  # noqa: BLE001
        opencv = f"error: {e}"
    return {
        "app": VERSION,
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "engine_dir": str(config.ENGINE),
        "output_dir": str(pipeline.output_root()),
        "ffmpeg": first_line(ff) if ok_ff else f"error: {first_line(ff)}",
        "opencv": opencv,
        "yunet_model": YUNET.exists(),
    }


@app.get("/runtime/status")
def runtime_status():
    """Structured local runtime diagnostics (Python, FFmpeg, Whisper, OpenCV/YuNet, paths)."""
    import tracking
    import whisper_local

    return {
        "app": VERSION,
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "local_only": {
            "cloud_ai": False,
            "api_keys_required": False,
            "url_ingestion": False,
            "human_review_gate": True,
        },
        "paths": {
            "engine_dir": str(config.ENGINE),
            "data_dir": str(config.DATA),
            "db_path": str(config.DB_PATH),
            "output_dir": str(pipeline.output_root()),
            "models_dir": str(whisper_local.ROOT),
            "fonts_dir": str(config.FONTS),
        },
        "ffmpeg": config.ffmpeg_info(),
        "whisper": whisper_local.runtime_info(),
        "yunet": tracking.yunet_status(),
    }


@app.post("/selftest")
def selftest_route():
    import selftest
    return selftest.selftest()


# ---------- settings ----------

GamingSplit = Annotated[float, Field(ge=0.25, le=0.60, allow_inf_nan=False)]


class WatermarkIn(BaseModel):
    mode: str = "off"
    text: str = ""
    position: str = "tr"
    opacity: float = 0.85
    size: float = 0.18
    margin_pct: float = Field(default=0.03, ge=0.01, le=0.15)


ContentProfile = Literal["general", "podcast", "gaming"]


class SettingsIn(BaseModel):
    whisper_model: str | None = None
    content_profile: ContentProfile | None = None
    watermark: WatermarkIn | None = None
    theme: str | None = None
    caption_style_id: str | None = None
    output_dir: str | None = None
    clip_count: int | None = None
    clip_duration: str | None = None
    resolution: Resolution | None = None
    welcome_seen: bool | None = None
    default_speed: float | None = Field(default=None, ge=0.25, le=4.0)
    preserve_pitch: bool | None = None


@app.get("/settings")
def get_settings():
    import whisper_local
    st = db.get_settings()
    st["output_dir_effective"] = str(pipeline.output_root())
    st["watermark_image"] = pipeline.WATERMARK_IMG.exists()
    st["whisper"] = whisper_local.status()
    return {"settings": st}


@app.put("/settings")
def put_settings(body: SettingsIn):
    data = body.model_dump(exclude_unset=True)
    if "resolution" in data and data["resolution"] is None:
        raise HTTPException(400, "Pilih resolusi video")
    if "theme" in data and data["theme"] not in ("dark", "glass", "light"):
        raise HTTPException(400, "tema tidak dikenal")
    if "whisper_model" in data:
        import whisper_local
        if data["whisper_model"] not in whisper_local.MODELS:
            raise HTTPException(400, "model tidak dikenal")
    if body.watermark is not None:
        data["watermark"] = w = body.watermark.model_dump()
        if w["mode"] not in ("off", "text", "image") or w["position"] not in ("tl", "tr", "bl", "br"):
            raise HTTPException(400, "pengaturan watermark tidak valid")
        w["opacity"] = max(0.05, min(1.0, float(w["opacity"])))
        w["size"] = max(0.05, min(0.5, float(w["size"])))
        w["text"] = (w["text"] or "")[:60]
    if data.get("output_dir"):
        if config.WEB:
            raise HTTPException(403, "Folder output tidak dapat diubah di mode web")
        p = Path(data["output_dir"])
        try:
            p.mkdir(parents=True, exist_ok=True)
            (p / ".klipku-write-test").write_text("ok")
            (p / ".klipku-write-test").unlink()
        except OSError as e:
            raise HTTPException(400, f"Folder output tidak bisa ditulis: {e}") from None
    for k, v in data.items():
        db.set_setting(k, v)
    return get_settings()


class PathIn(BaseModel):
    path: str


@app.put("/settings/watermark-image")
def put_watermark_image(body: PathIn):
    """Salin gambar logo ke folder data sebagai PNG (ffmpeg mengonversi JPG/WEBP/PNG)."""
    src = Path(body.path)
    _assert_web_upload_path(src)
    if not src.is_file():
        raise HTTPException(400, "File gambar tidak ditemukan")
    with TemporaryDirectory(dir=pipeline.WATERMARK_IMG.parent) as directory:
        logo = Path(directory) / "watermark.png"
        ok, out = run([FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-i", src, "-frames:v", "1",
                       "-vf", "scale='min(1200,iw)':-2", logo])
        if not ok:
            raise HTTPException(400, f"Gambar tidak bisa dibaca: {out[-200:]}")
        logo.replace(pipeline.WATERMARK_IMG)
    return {"ok": True}


@app.get("/settings/watermark-image")
def get_watermark_image():
    if not pipeline.WATERMARK_IMG.exists():
        raise HTTPException(404, "belum ada logo")
    return FileResponse(pipeline.WATERMARK_IMG, media_type="image/png")


@app.post("/models/whisper/{name}/download")
def whisper_download(name: str):
    import whisper_local
    try:
        whisper_local.start_download(name)
    except ValueError as e:
        raise HTTPException(404, str(e)) from None
    return whisper_local.status()


@app.delete("/models/whisper/{name}")
def whisper_delete(name: str):
    import whisper_local
    try:
        whisper_local.delete(name)
    except ValueError as e:
        raise HTTPException(404, str(e)) from None
    return whisper_local.status()


@app.get("/models/whisper")
def whisper_status():
    import whisper_local
    return whisper_local.status()


@app.get("/engine/app-update")
def check_app_update():
    """App update status (disabled in Phase 1 local studio mode)."""
    import app_update
    return app_update.check(VERSION)


@app.get("/engine/app-update/status")
def app_update_status():
    import app_update
    return app_update.status()


# ---------- projects & sessions ----------

class ProjectIn(BaseModel):
    name: str
    source_folder: str | None = None
    content_profile: ContentProfile = "general"
    workflow_template_id: str | None = None


@app.get("/profiles")
def list_profiles():
    import analysis_profiles
    return {"profiles": analysis_profiles.list_profiles()}


@app.get("/projects")
def list_projects(
    limit: int = 50,
    offset: int = 0,
    status: Literal["all", "active", "archived", "completed"] = "all",
    sort: Literal["updated", "created", "name"] = "updated",
):
    where = []
    args: list = []
    if status != "all":
        where.append("p.status=?")
        args.append(status)
    w_sql = f"WHERE {' AND '.join(where)} " if where else ""
    order = {
        "updated": "p.updated_at DESC, p.created_at DESC",
        "created": "p.created_at DESC",
        "name": "LOWER(p.name) ASC",
    }[sort]
    rows = db.all_(
        "SELECT p.*, (SELECT COUNT(*) FROM sessions s WHERE s.project_id=p.id) AS session_count "
        f"FROM projects p {w_sql}ORDER BY {order} LIMIT ? OFFSET ?",
        (*args, limit, offset),
    )
    return {"projects": rows}


@app.post("/projects")
def create_project(body: ProjectIn):
    name = (body.name or "").strip()[:120]
    if not name:
        raise HTTPException(400, "Nama proyek wajib diisi")
    prof = body.content_profile
    def_ep = None
    wf_id = getattr(body, "workflow_template_id", None)
    if wf_id:
        tpl = workflow_templates.get(wf_id)
        if not tpl:
            raise HTTPException(400, "Template alur kerja tidak ditemukan")
        prof = tpl["content_profile"]
        def_ep = tpl.get("export_preset_id")
    pid = db.new_id()
    now_ = db.now()
    db.exec_(
        "INSERT INTO projects(id, name, source_folder, content_profile, status, default_export_preset_id, workflow_template_id, created_at, updated_at) "
        "VALUES(?,?,?,?,?,?,?,?,?)",
        (pid, name, body.source_folder, prof, "active", def_ep, wf_id, now_, now_),
    )
    return db.one("SELECT * FROM projects WHERE id=?", (pid,))


@app.get("/projects/{pid}")
def get_project_dashboard(pid: str):
    proj = db.one("SELECT * FROM projects WHERE id=?", (pid,))
    if not proj:
        raise HTTPException(404, "Proyek tidak ditemukan")
    sessions = db.all_(
        "SELECT id, title, source_path, duration_s, content_profile, stage, error, created_at "
        "FROM sessions WHERE project_id=? ORDER BY created_at DESC",
        (pid,),
    )
    c_stats = db.one(
        "SELECT "
        "SUM(CASE WHEN c.review_status='pending' THEN 1 ELSE 0 END) AS pending_reviews, "
        "SUM(CASE WHEN c.review_status='approved' THEN 1 ELSE 0 END) AS approved_clips, "
        "SUM(CASE WHEN c.review_status='rejected' THEN 1 ELSE 0 END) AS rejected_clips, "
        "SUM(CASE WHEN c.status='done' THEN 1 ELSE 0 END) AS completed_exports "
        "FROM clips c JOIN sessions s ON s.id=c.session_id WHERE s.project_id=?",
        (pid,),
    ) or {}
    failed_items = db.one(
        "SELECT COUNT(*) AS n FROM batch_items bi JOIN batch_jobs bj ON bj.id=bi.batch_id "
        "WHERE bj.project_id=? AND bi.status='failed'",
        (pid,),
    )["n"]
    proj["stats"] = {
        "imported_videos": len(sessions),
        "completed_analyses": sum(1 for s in sessions if s["stage"] in ("review", "done")),
        "pending_reviews": int(c_stats.get("pending_reviews") or 0),
        "approved_clips": int(c_stats.get("approved_clips") or 0),
        "rejected_clips": int(c_stats.get("rejected_clips") or 0),
        "failed_items": int(failed_items or 0),
        "completed_exports": int(c_stats.get("completed_exports") or 0),
    }
    proj["sessions"] = sessions
    return proj


class ScanIn(BaseModel):
    folder: str
    recursive: bool = True
    include_unsupported: bool = True


@app.post("/projects/{pid}/scan")
def scan_project_folder(pid: str, body: ScanIn):
    import folder_scanner
    if not db.one("SELECT id FROM projects WHERE id=?", (pid,)):
        raise HTTPException(404, "Proyek tidak ditemukan")
    if config.WEB:
        raise HTTPException(403, "Scan folder lokal tidak tersedia di mode web")
    try:
        res = folder_scanner.scan_folder(
            body.folder, recursive=body.recursive, project_id=pid,
            include_unsupported=body.include_unsupported,
        )
        db.update("projects", pid, {"source_folder": res["folder"]})
        return res
    except (FileNotFoundError, NotADirectoryError) as exc:
        raise HTTPException(400, str(exc)) from None
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from None


class BatchImportIn(BaseModel):
    file_paths: list[str] = Field(min_length=1, max_length=500)
    content_profile: ContentProfile | None = None
    workflow_template_id: str | None = None
    clip_count: int | None = None
    clip_duration: str | None = None
    format: Format | None = None
    resolution: Resolution | None = None
    subtitle_on: bool = True
    concurrency: int = Field(default=1, ge=1, le=4)
    priority: Literal[-1, 0, 1] = 0


@app.post("/projects/{pid}/import")
def import_project_batch(pid: str, body: BatchImportIn):
    import batch_orchestrator
    if config.WEB:
        raise HTTPException(403, "Batch import folder lokal tidak tersedia di mode web")
    try:
        return batch_orchestrator.create_analysis_batch(
            pid, body.file_paths, opts=body.model_dump(exclude={"file_paths", "concurrency", "priority"}),
            concurrency=body.concurrency, start_async=True, priority=body.priority,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None


@app.get("/projects/{pid}/pipeline-summary")
def get_project_pipeline_summary(pid: str):
    import batch_orchestrator
    try:
        return batch_orchestrator.pipeline_summary(pid)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from None


# ---------- manajemen aset & storage (Phase 8D) ----------

@app.get("/projects/{pid}/assets")
def get_project_assets(pid: str):
    import asset_manager
    try:
        return asset_manager.project_assets(pid)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from None


class RelinkIn(BaseModel):
    source_path: str


@app.post("/sessions/{sid}/relink")
def relink_session_source(sid: str, body: RelinkIn):
    import asset_manager
    if config.WEB:
        raise HTTPException(403, "Relink file lokal tidak tersedia di mode web")
    try:
        return asset_manager.relink_session(sid, body.source_path)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from None
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None


@app.get("/storage/summary")
def get_storage_summary():
    import asset_manager
    return asset_manager.storage_summary()


@app.post("/storage/cleanup-temp")
def run_storage_cleanup_temp():
    import asset_manager
    try:
        return asset_manager.cleanup_temp_files()
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from None


# ---------- riwayat ekspor & re-export proyek (Phase 8E) ----------

@app.get("/projects/{pid}/exports")
def list_project_exports(pid: str, limit: int = 100):
    if not db.one("SELECT id FROM projects WHERE id=?", (pid,)):
        raise HTTPException(404, "Proyek tidak ditemukan")
    rows = db.all_(
        "SELECT j.id AS job_id, j.revision, j.format, j.resolution, j.status, j.attempt, j.output, j.error, "
        "r.clip_id, r.snapshot, r.created_at, r.label, c.hook_title, c.review_status, s.title AS source_title "
        "FROM export_jobs j "
        "JOIN export_revisions r ON r.id=j.revision "
        "JOIN clips c ON c.id=r.clip_id "
        "JOIN sessions s ON s.id=c.session_id "
        "WHERE s.project_id=? "
        "ORDER BY COALESCE(r.created_at, '') DESC, j.rowid DESC LIMIT ?",
        (pid, limit),
    )
    out = []
    for row in rows:
        p = Path(row["output"]) if row.get("output") else None
        exists = bool(p and p.is_file())
        try:
            snap = json.loads(row.get("snapshot") or "{}")
        except ValueError:
            snap = {}
        out.append({
            "job_id": row["job_id"],
            "revision": row["revision"],
            "clip_id": row["clip_id"],
            "hook_title": row["hook_title"],
            "source_title": row["source_title"],
            "review_status": row["review_status"],
            "format": row["format"],
            "resolution": row["resolution"],
            "status": row["status"],
            "attempt": row["attempt"],
            "output": row["output"],
            "file_exists": exists,
            "size_bytes": p.stat().st_size if exists else 0,
            "error": row["error"],
            "created_at": row["created_at"],
            "label": row["label"] or f"{row['format']}/{row['resolution']}",
            "effective_config": snap.get("effective_config"),
        })
    return {"project_id": pid, "exports": out, "total": len(out)}


class ReexportIn(BaseModel):
    clip_id: str
    export_preset_id: str | None = None
    priority: Literal[-1, 0, 1] = 0


@app.post("/projects/{pid}/exports/reexport")
def reexport_project_clip(pid: str, body: ReexportIn):
    import batch_orchestrator
    clip = db.one(
        "SELECT c.*, s.project_id FROM clips c JOIN sessions s ON s.id=c.session_id WHERE c.id=?",
        (body.clip_id,),
    )
    if not clip or clip["project_id"] != pid:
        raise HTTPException(404, "Klip tidak ditemukan di proyek ini")
    if clip.get("review_status") != "approved":
        raise HTTPException(409, "Klip belum disetujui; setujui dulu sebelum re-export.")
    if body.export_preset_id:
        ep = export_presets.get(body.export_preset_id)
        if not ep:
            raise HTTPException(404, "Preset ekspor tidak ditemukan")
        db.update("clips", body.clip_id, export_presets.clip_patch_from_preset(ep))
    try:
        return batch_orchestrator.create_render_batch(
            pid, [body.clip_id], concurrency=1, start_async=True, priority=body.priority,
        )
    except (PermissionError, RuntimeError) as exc:
        raise HTTPException(409, str(exc)) from None
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None


@app.get("/projects/{pid}/candidates")
def list_project_candidates(
    pid: str,
    session_id: str | None = None,
    profile: str | None = None,
    review_status: str | None = None,
    favorite: bool | None = None,
    tag: str | None = None,
    search: str | None = None,
    min_score: int | None = None,
    sort: Literal["score", "duration", "filename"] = "score",
):
    if not db.one("SELECT id FROM projects WHERE id=?", (pid,)):
        raise HTTPException(404, "Proyek tidak ditemukan")
    where = ["s.project_id=?"]
    args: list = [pid]
    if session_id:
        where.append("c.session_id=?")
        args.append(session_id)
    if profile:
        where.append("s.content_profile=?")
        args.append(profile)
    if review_status in ("pending", "approved", "rejected"):
        where.append("c.review_status=?")
        args.append(review_status)
    if favorite is True:
        where.append("c.favorite=1")
    if min_score is not None:
        where.append("c.score_total>=?")
        args.append(int(min_score))
    if search and search.strip():
        like = f"%{search.strip().lower()}%"
        where.append("(LOWER(c.hook_title) LIKE ? OR LOWER(COALESCE(s.title, s.source_path, '')) LIKE ? OR LOWER(c.id) LIKE ?)")
        args.extend([like, like, like])
    order = {
        "score": "c.score_total DESC, c.start_s ASC",
        "duration": "(c.end_s - c.start_s) DESC, c.score_total DESC",
        "filename": "LOWER(COALESCE(s.title, s.source_path)) ASC, c.start_s ASC",
    }[sort]
    rows = db.all_(
        "SELECT c.*, s.title AS source_title, s.source_path, s.content_profile "
        "FROM clips c JOIN sessions s ON s.id=c.session_id "
        f"WHERE {' AND '.join(where)} ORDER BY {order}",
        tuple(args),
    )
    if tag and tag.strip():
        want_tag = tag.strip().lower()
        filtered = []
        for r in rows:
            try:
                tlist = [str(x).lower() for x in json.loads(r.get("tags") or "[]")]
            except Exception:  # noqa: BLE001
                tlist = []
            if want_tag in tlist:
                filtered.append(r)
        rows = filtered
    return {"candidates": rows, "total": len(rows)}


class ProjectPatchIn(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    content_profile: ContentProfile | None = None
    status: Literal["active", "archived", "completed"] | None = None
    default_export_preset_id: str | None = None
    workflow_template_id: str | None = None
    default_speed: float | None = Field(default=None, ge=0.25, le=4.0)
    default_frame_config: dict | None = None


@app.patch("/projects/{pid}")
def patch_project(pid: str, body: ProjectPatchIn):
    p = db.one("SELECT * FROM projects WHERE id=?", (pid,))
    if not p:
        raise HTTPException(404, "Proyek tidak ditemukan")
    patch = {}
    if body.name is not None:
        patch["name"] = body.name.strip()
    if body.content_profile is not None:
        patch["content_profile"] = body.content_profile
    if body.status is not None:
        patch["status"] = body.status
    if body.default_speed is not None:
        import speed as speed_mod
        patch["default_speed"] = speed_mod.clamp_speed(body.default_speed)
    if body.default_frame_config is not None:
        import frame_studio
        patch["default_frame_config"] = json.dumps(frame_studio.normalize_frame_config(body.default_frame_config))
    if body.default_export_preset_id is not None:
        if body.default_export_preset_id == "":
            patch["default_export_preset_id"] = None
        else:
            if not export_presets.get(body.default_export_preset_id):
                raise HTTPException(400, "Preset ekspor default tidak ditemukan")
            patch["default_export_preset_id"] = body.default_export_preset_id
    if body.workflow_template_id is not None:
        if body.workflow_template_id == "":
            patch["workflow_template_id"] = None
        else:
            tpl = workflow_templates.get(body.workflow_template_id)
            if not tpl:
                raise HTTPException(400, "Template alur kerja tidak ditemukan")
            patch["workflow_template_id"] = body.workflow_template_id
            if body.content_profile is None:
                patch["content_profile"] = tpl["content_profile"]
            if body.default_export_preset_id is None and tpl.get("export_preset_id"):
                patch["default_export_preset_id"] = tpl["export_preset_id"]
    if patch:
        db.update("projects", pid, patch)
    return db.one("SELECT * FROM projects WHERE id=?", (pid,))


class BulkReviewIn(BaseModel):
    clip_ids: list[str] = Field(min_length=1, max_length=200)
    review_status: Literal["pending", "approved", "rejected"]


@app.post("/projects/{pid}/clips/bulk-review")
def bulk_review_project_clips(pid: str, body: BulkReviewIn):
    if not db.one("SELECT id FROM projects WHERE id=?", (pid,)):
        raise HTTPException(404, "Proyek tidak ditemukan")
    c = db.conn()
    updated = 0
    ts = db.now()
    with c:
        for cid in dict.fromkeys(body.clip_ids):
            row = c.execute(
                "SELECT c.id FROM clips c JOIN sessions s ON s.id=c.session_id WHERE c.id=? AND s.project_id=?",
                (cid, pid),
            ).fetchone()
            if row:
                c.execute("UPDATE clips SET review_status=?, updated_at=? WHERE id=?", (body.review_status, ts, cid))
                updated += 1
    if updated == 0:
        raise HTTPException(404, "Tidak ada kandidat terpilih yang ditemukan di proyek ini")
    return {"ok": True, "updated": updated, "review_status": body.review_status}


class BulkApplyIn(BaseModel):
    clip_ids: list[str] = Field(min_length=1, max_length=200)
    export_preset_id: str | None = None
    caption_style_id: str | None = None
    approved_only: bool = False


@app.post("/projects/{pid}/clips/bulk-apply")
def bulk_apply_project_clips(pid: str, body: BulkApplyIn):
    if not db.one("SELECT id FROM projects WHERE id=?", (pid,)):
        raise HTTPException(404, "Proyek tidak ditemukan")
    if not body.export_preset_id and not body.caption_style_id:
        raise HTTPException(400, "Pilih preset ekspor atau preset subtitle untuk diterapkan")
    patch: dict = {}
    if body.export_preset_id:
        ep = export_presets.get(body.export_preset_id)
        if not ep:
            raise HTTPException(404, "Preset ekspor tidak ditemukan")
        patch.update(export_presets.clip_patch_from_preset(ep))
    if body.caption_style_id:
        if not db.one("SELECT id FROM caption_styles WHERE id=?", (body.caption_style_id,)):
            raise HTTPException(404, "Preset subtitle tidak ditemukan")
        patch["caption_style_id"] = body.caption_style_id

    c = db.conn()
    unique_ids = list(dict.fromkeys(body.clip_ids))
    rows = []
    for cid in unique_ids:
        r = c.execute(
            "SELECT c.id, c.review_status FROM clips c JOIN sessions s ON s.id=c.session_id WHERE c.id=? AND s.project_id=?",
            (cid, pid),
        ).fetchone()
        if r:
            rows.append(dict(r))
    if not rows:
        raise HTTPException(404, "Tidak ada kandidat terpilih yang ditemukan di proyek ini")
    if body.approved_only:
        unapproved = [r["id"] for r in rows if r["review_status"] != "approved"]
        if unapproved:
            raise HTTPException(409, f"{len(unapproved)} klip terpilih belum disetujui (review_status != approved)")

    ts = db.now()
    sets = ", ".join(f"{k}=?" for k in patch) + ", updated_at=?"
    vals = list(patch.values()) + [ts]
    with c:
        for r in rows:
            c.execute(f"UPDATE clips SET {sets} WHERE id=?", (*vals, r["id"]))
    return {"ok": True, "updated": len(rows), "applied": patch}


class BatchRenderIn(BaseModel):
    clip_ids: list[str] = Field(min_length=1, max_length=200)
    concurrency: int = Field(default=1, ge=1, le=4)
    export_preset_id: str | None = None
    priority: Literal[-1, 0, 1] = 0


@app.post("/projects/{pid}/batch-render")
def start_project_batch_render(pid: str, body: BatchRenderIn):
    import batch_orchestrator
    if body.export_preset_id:
        ep = export_presets.get(body.export_preset_id)
        if not ep:
            raise HTTPException(404, "Preset ekspor tidak ditemukan")
        # Validate all selected clips are approved BEFORE applying preset
        c = db.conn()
        for cid in dict.fromkeys(body.clip_ids):
            r = c.execute(
                "SELECT c.review_status FROM clips c JOIN sessions s ON s.id=c.session_id WHERE c.id=? AND s.project_id=?",
                (cid, pid),
            ).fetchone()
            if r and r["review_status"] != "approved":
                raise HTTPException(409, "Klip belum disetujui; setujui dulu sebelum batch render.")
        patch = export_presets.clip_patch_from_preset(ep)
        sets = ", ".join(f"{k}=?" for k in patch) + ", updated_at=?"
        vals = list(patch.values()) + [db.now()]
        with c:
            for cid in dict.fromkeys(body.clip_ids):
                c.execute(f"UPDATE clips SET {sets} WHERE id=?", (*vals, cid))
    try:
        return batch_orchestrator.create_render_batch(
            pid, body.clip_ids, concurrency=body.concurrency, start_async=True, priority=body.priority,
        )
    except PermissionError as exc:
        raise HTTPException(409, str(exc)) from None
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from None
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None


class BatchPriorityIn(BaseModel):
    priority: Literal[-1, 0, 1]


@app.get("/batches")
def list_batches_route(project_id: str | None = None, status: str | None = None, limit: int = 30):
    import batch_orchestrator
    return {"batches": batch_orchestrator.list_batches(project_id=project_id, limit=limit, status_filter=status)}


@app.patch("/batches/{bid}/priority")
def patch_batch_priority(bid: str, body: BatchPriorityIn):
    import batch_orchestrator
    try:
        return batch_orchestrator.set_batch_priority(bid, body.priority)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from None


@app.get("/batches/{bid}")
def get_batch_route(bid: str):
    import batch_orchestrator
    b = batch_orchestrator.summarize_batch(bid)
    if not b:
        raise HTTPException(404, "Batch job tidak ditemukan")
    return b


@app.post("/batches/{bid}/cancel")
def cancel_batch_route(bid: str):
    import batch_orchestrator
    try:
        return batch_orchestrator.cancel_batch(bid)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from None


@app.post("/batches/{bid}/retry")
def retry_batch_route(bid: str):
    import batch_orchestrator
    try:
        return batch_orchestrator.retry_batch(bid, start_async=True)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None


@app.post("/batches/{bid}/items/{iid}/retry")
def retry_batch_item_route(bid: str, iid: str):
    import batch_orchestrator
    try:
        return batch_orchestrator.retry_batch(bid, item_id=iid, start_async=True)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None


class SessionIn(BaseModel):
    file_path: str | None = None
    project_id: str | None = None
    content_profile: ContentProfile | None = None
    clip_count: int | None = None
    clip_duration: str | None = None
    format: Format | None = None
    resolution: Resolution | None = None
    subtitle_on: bool = True
    gaming_split: GamingSplit | None = None
    language: str | None = None
    caption_style_id: str | None = None
    title_overlay: bool = False
    hook_clip_on: bool = False
    analysis_mode: Literal["smart", "full"] = "smart"


FORMATS = {"face916", "blurbg916", "square", "landscape", "gaming916"}
CLIP_DURATIONS = {"30", "60", "90", "30-60", "60-90"}


@app.post("/sessions")
def create_session(body: SessionIn):
    if not body.file_path:
        raise HTTPException(400, "Pilih file video lokal terlebih dahulu")
    _assert_web_upload_path(Path(body.file_path))
    try:
        exists = Path(body.file_path).is_file()
    except OSError as e:
        raise HTTPException(400, f"File tidak bisa diakses: {e}") from None
    if not exists:
        raise HTTPException(400, f"File tidak ditemukan: {body.file_path}")
    if body.format and body.format not in FORMATS:
        raise HTTPException(400, "format tidak dikenal")
    if body.clip_duration and body.clip_duration not in CLIP_DURATIONS:
        raise HTTPException(400, "durasi klip tidak dikenal")
    if body.clip_count is not None and not 1 <= body.clip_count <= 10:
        raise HTTPException(400, "Jumlah klip 1 sampai 10")
    payload = body.model_dump()
    try:
        return pipeline.create_session(payload)
    except (ValueError, OSError) as e:
        raise HTTPException(400, str(e)) from None


@app.get("/sessions")
def list_sessions(limit: int = 50, offset: int = 0):
    rows = db.all_(
        "SELECT s.*, (SELECT COUNT(*) FROM clips c WHERE c.session_id=s.id AND c.status='done') AS done_count, "
        "(SELECT c.id FROM clips c WHERE c.session_id=s.id AND c.thumb_path IS NOT NULL ORDER BY c.rank LIMIT 1) AS cover_clip "
        "FROM sessions s ORDER BY s.created_at DESC LIMIT ? OFFSET ?", (limit, offset))
    return {"sessions": rows}


@app.get("/sessions/{sid}")
def get_session(sid: str):
    s = db.one("SELECT * FROM sessions WHERE id=?", (sid,))
    if not s:
        raise HTTPException(404, "sesi tidak ada")
    s["clips"] = db.all_("SELECT * FROM clips WHERE session_id=? ORDER BY score_total DESC, rank", (sid,))
    for c in s["clips"]:
        t = db.one("SELECT path FROM crop_tracks WHERE clip_id=?", (c["id"],))
        c["tracking"] = None
        if t:
            a = json.loads(t["path"])
            c["tracking"] = {
                "shots": len(a["shots"]),
                "dual_shots": sum(1 for sh in a["shots"] if len(sh["tracks"]) >= 2),
                "face_shots": sum(1 for sh in a["shots"] if sh["tracks"]),
                "facecam": bool(a.get("facecam")),
            }
    s["result_dir"] = str(pipeline.result_dir(s))
    return s


@app.get("/sessions/{sid}/events")
async def session_events(sid: str, since: int = 0):
    async def gen():
        seq = since
        while True:
            evs = await asyncio.to_thread(pipeline.events_since, sid, seq, 15.0)
            if not evs:
                yield ": ping\n\n"
                continue
            for e in evs:
                seq = e["seq"] + 1
                yield f"data: {json.dumps(e)}\n\n"
    return StreamingResponse(gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})


@app.post("/sessions/{sid}/cancel")
def cancel_session(sid: str):
    pipeline.cancel(sid)
    return {"ok": True}


@app.post("/sessions/{sid}/retry")
def retry_session(sid: str):
    s = db.one("SELECT stage FROM sessions WHERE id=?", (sid,))
    if not s:
        raise HTTPException(404, "sesi tidak ada")
    if s["stage"] not in ("error", "cancelled"):
        raise HTTPException(400, "Sesi ini tidak sedang gagal atau dibatalkan")
    try:
        pipeline.retry(sid)
    except pipeline.SessionBusy as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"ok": True}


@app.get("/active")
def active_session():
    """Sesi yang sedang berjalan (untuk indikator di sidebar)."""
    s = db.one("SELECT id, title, source_url, stage FROM sessions WHERE stage IN "
               "('queued','fetch','transcribe','detect','render') ORDER BY updated_at DESC LIMIT 1")
    if not s:
        return {"session": None}
    last = next((e for e in reversed(pipeline._events.get(s["id"], [])) if e["kind"] == "progress"), None)
    s["pct"] = last["pct"] if last and last["stage"] == s["stage"] else 0
    s["detail"] = last.get("detail") if last and last["stage"] == s["stage"] else None
    return {"session": s}


@app.post("/sessions/{sid}/render-all")
def render_all(sid: str):
    if not db.one("SELECT id FROM sessions WHERE id=?", (sid,)):
        raise HTTPException(404, "sesi tidak ada")
    approved = db.all_("SELECT id FROM clips WHERE session_id=? AND review_status='approved' ORDER BY rank", (sid,))
    if not approved:
        raise HTTPException(409, "Belum ada klip yang disetujui (approved) untuk dirender.")
    try:
        pipeline.render_again(sid, [c["id"] for c in approved])
    except pipeline.SessionBusy as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"ok": True, "count": len(approved)}


@app.post("/sessions/{sid}/render-approved")
def render_approved(sid: str):
    return render_all(sid)


class ManualClipIn(BaseModel):
    start_s: Annotated[float, Field(ge=0, allow_inf_nan=False)]
    end_s: Annotated[float, Field(gt=0, allow_inf_nan=False)]
    hook_title: str = "Klip Manual"
    format: Format = "face916"
    resolution: Resolution = "1080p"
    subtitle_on: bool = True


@app.post("/sessions/{sid}/clips")
def create_manual_clip(sid: str, body: ManualClipIn):
    s = db.one("SELECT * FROM sessions WHERE id=?", (sid,))
    if not s:
        raise HTTPException(404, "sesi tidak ada")
    max_dur = float(s["duration_s"]) if s.get("duration_s") else None
    start_s = round(max(0.0, float(body.start_s)), 3)
    end_s = round(float(body.end_s), 3)
    if max_dur and max_dur > 0:
        end_s = min(end_s, max_dur)
    if end_s - start_s < 3.0:
        raise HTTPException(400, "Durasi klip minimal 3 detik")
    row_r = db.one("SELECT COALESCE(MAX(rank), 0) AS m FROM clips WHERE session_id=?", (sid,))
    rank = int(row_r["m"] or 0) + 1
    cid = db.new_id()
    st = db.get_settings()
    now_ = db.now()
    db.exec_(
        "INSERT INTO clips(id, session_id, rank, start_s, end_s, score_total, score_hook, score_flow, score_value, "
        "heat_score, reason, hook_title, format, subtitle_on, gaming_split, resolution, review_status, analysis_meta, "
        "status, caption_style_id, created_at, updated_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            cid, sid, rank, start_s, end_s, 100, 100, 100, 100, 0,
            "Klip dibuat manual oleh pengguna", (body.hook_title or "Klip Manual").strip()[:80],
            body.format, 1 if body.subtitle_on else 0, 0.40, body.resolution,
            "approved", json.dumps({"manual": True}), "pending",
            st.get("caption_style_id") or styles.DEFAULT_ID, now_, now_,
        ),
    )
    return db.one("SELECT * FROM clips WHERE id=?", (cid,))


@app.delete("/sessions/{sid}")
def delete_session(sid: str):
    if config.WEB:
        row = db.one("SELECT source_path FROM sessions WHERE id=?", (sid,))
    pipeline.cancel(sid)
    pipeline.cleanup_work(sid)
    db.exec_("DELETE FROM sessions WHERE id=?", (sid,))
    if config.WEB and row and row["source_path"]:
        import shutil

        directory = Path(row["source_path"]).resolve().parent
        if directory.parent == (config.DATA / "uploads").resolve() and directory.name.startswith("upload-"):
            shutil.rmtree(directory, ignore_errors=True)
    return {"ok": True}


def _clean_rect(v):
    if not isinstance(v, (list, tuple)) or len(v) != 4:
        return None
    try:
        x, y, w, h = (float(n) for n in v)
    except (TypeError, ValueError):
        return None
    if not all(math.isfinite(n) for n in (x, y, w, h)):
        raise HTTPException(400, "Koordinat crop harus berupa angka terbatas")
    w = max(0.05, min(1.0, w))
    h = max(0.05, min(1.0, h))
    x = max(0.0, min(1.0 - w, x))
    y = max(0.0, min(1.0 - h, y))
    return [round(x, 4), round(y, 4), round(w, 4), round(h, 4)]


def _clean_gaming_crop(raw) -> str:
    if not isinstance(raw, dict):
        return "{}"
    mode = raw.get("mode")
    if mode not in ("auto", "manual"):
        mode = "auto"
    out = {"mode": mode}
    for key in ("swap", "gameplay_fit"):
        if raw.get(key) is True:
            out[key] = True
    if raw.get("no_facecam") == "fit":
        out["no_facecam"] = "fit"
    for k in ("facecam", "gameplay"):
        rect = _clean_rect(raw.get(k))
        if rect:
            out[k] = rect
    return json.dumps(out)


def _clean_segments(raw, max_dur: float | None = None) -> list[dict]:
    if not isinstance(raw, list):
        return []
    out = []
    for item in raw[:30]:
        if not isinstance(item, dict):
            continue
        try:
            s, e = float(item["s"]), float(item["e"])
        except (KeyError, TypeError, ValueError):
            continue
        if not math.isfinite(s) or not math.isfinite(e):
            continue
        s, e = max(0.0, s), max(0.0, e)
        if max_dur and max_dur > 0:
            s = min(s, max_dur)
            e = min(e, max_dur)
        if e - s < 0.5:
            continue
        note = str(item.get("note") or "")[:80].strip()
        out.append({"s": round(s, 3), "e": round(e, 3), "note": note})
    return out


class ShotCropIn(BaseModel):
    s: Annotated[float, Field(ge=0, allow_inf_nan=False)]
    e: Annotated[float, Field(gt=0, allow_inf_nan=False)]
    x: Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]
    y: Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]
    zoom: Annotated[float, Field(ge=1, le=3, allow_inf_nan=False)]


class FramingIn(BaseModel):
    shots: list[ShotCropIn] = Field(default_factory=list, max_length=150)
    mode: Literal["auto", "fit", "fill"] = "auto"
    x: Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)] = 0.5
    y: Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)] = 0.5
    zoom: Annotated[float, Field(ge=1, le=3, allow_inf_nan=False)] = 1
    background: Literal["black", "solid", "blur"] | None = None
    color: Annotated[str, Field(pattern=r"^#[0-9A-Fa-f]{6}$")] = "#000000"
    blur: Annotated[int, Field(ge=2, le=48)] = 24
    dim: Annotated[float, Field(ge=0, le=0.5, allow_inf_nan=False)] = 0.08


class CaptionFxIn(BaseModel):
    shadow_px: int | None = Field(default=None, ge=0, le=10)
    animation: Literal["none", "pop", "fade", "slide", "scale", "word_reveal"] = "none"
    alignment: Literal["left", "center", "right"] = "center"
    highlight_mode: Literal["word", "phrase", "none"] = "word"
    display_mode: Literal["default", "sentence", "word", "multiline"] | None = None
    position_y: float | None = Field(default=None, ge=0.08, le=0.92)
    font_family: str | None = None
    font_size: int | None = Field(default=None, ge=20, le=200)
    font_weight: str | None = None
    color: str | None = None
    highlight_color: str | None = None
    outline_color: str | None = None
    outline_px: int | None = Field(default=None, ge=0, le=20)
    active_word_bg: str | None = None
    box: bool | None = None
    bold: bool | None = None
    letter_spacing: float | None = Field(default=None, ge=-4.0, le=20.0)
    line_spacing: int | None = Field(default=None, ge=0, le=24)
    max_width_pct: float | None = Field(default=None, ge=0.50, le=0.96)
    safe_margin_pct: float | None = Field(default=None, ge=0.04, le=0.20)
    bg_opacity: float | None = Field(default=None, ge=0.0, le=1.0)
    bg_padding: int | None = Field(default=None, ge=0, le=40)
    timing_offset_s: float | None = Field(default=None, ge=-2.0, le=2.0)


class HookStyleIn(BaseModel):
    font_family: str = "Poppins ExtraBold"
    font_size: int = Field(default=76, ge=24, le=160)
    position_y: float = Field(default=0.10, ge=0.05, le=0.95)
    alignment: Literal["left", "center", "right"] = "center"
    color: Annotated[str, Field(pattern=r"^#[0-9A-Fa-f]{6}$")] = "#111111"
    bg_color: Annotated[str, Field(pattern=r"^#[0-9A-Fa-f]{6}$")] = "#FFFFFF"
    box: bool = True
    bold: bool = False
    shadow_px: int = Field(default=0, ge=0, le=10)
    duration_s: float = Field(default=3.0, ge=1.0, le=15.0)


class ClipPatch(BaseModel):
    caption_style_id: str | None = None
    caption_overrides: dict[str, str] | None = None
    caption_fx: CaptionFxIn | None = None
    hook_style: HookStyleIn | None = None
    title_overlay: bool | None = None
    hook_clip_on: bool | None = None
    peak_s: float | None = None
    segments: list[dict] | None = None
    hook_title: str | None = None
    face_tracking: bool | None = None
    format: Format | None = None
    subtitle_on: bool | None = None
    resolution: Resolution | None = None
    gaming_split: GamingSplit | None = None
    gaming_crop: dict | None = None
    format_options: dict[Format, FramingIn] | None = None
    start_s: float | None = None
    end_s: float | None = None
    review_status: Literal["pending", "approved", "rejected"] | None = None
    speed_rate: float | None = Field(default=None, ge=0.25, le=4.0)
    preserve_pitch: bool | None = None
    pitch_shift_semitones: float | None = Field(default=None, ge=-6.0, le=6.0)
    frame_config: dict | None = None
    video_adjust: dict | None = None
    sort_order: int | None = None


@app.patch("/clips/{cid}")
def patch_clip(cid: str, body: ClipPatch):
    c = db.one("SELECT * FROM clips WHERE id=?", (cid,))
    if not c:
        raise HTTPException(404, "klip tidak ada")
    sess = db.one("SELECT duration_s FROM sessions WHERE id=?", (c["session_id"],))
    max_dur = float(sess["duration_s"]) if sess and sess.get("duration_s") else None
    data = body.model_dump(exclude_unset=True)
    for key in ("start_s", "end_s"):
        if key in data and (data[key] is None or not math.isfinite(data[key])):
            raise HTTPException(400, "Waktu mulai dan akhir klip harus valid")
    if data.get("peak_s") is not None and not math.isfinite(data["peak_s"]):
        raise HTTPException(400, "Posisi hook harus valid")
    if any(k in data and data[k] is None for k in ("resolution", "gaming_split")):
        raise HTTPException(400, "Resolusi dan tinggi facecam wajib diisi")
    if "format" in data and data["format"] not in FORMATS:
        raise HTTPException(400, "format tidak dikenal")
    if "subtitle_on" in data:
        data["subtitle_on"] = 1 if data["subtitle_on"] else 0
    if "face_tracking" in data:
        data["face_tracking"] = 1 if data["face_tracking"] else 0
    if "title_overlay" in data:
        data["title_overlay"] = 1 if data["title_overlay"] else 0
    if "hook_clip_on" in data:
        data["hook_clip_on"] = 1 if data["hook_clip_on"] else 0
    if "peak_s" in data and data["peak_s"] is not None:
        pk = max(0.0, round(float(data["peak_s"]), 3))
        if max_dur and max_dur > 0:
            pk = min(pk, max_dur)
        data["peak_s"] = pk
    if "format_options" in data or "caption_fx" in data or "hook_style" in data:
        existing_fo = json.loads(c.get("format_options") or "{}") if isinstance(c.get("format_options"), str) else {}
        merged_fo = dict(existing_fo)
        if "format_options" in data:
            new_fo = data["format_options"] or {}
            saved_fx = merged_fo.get("caption_fx")
            saved_hs = merged_fo.get("hook_style")
            merged_fo = dict(new_fo)
            if saved_fx is not None:
                merged_fo["caption_fx"] = saved_fx
            if saved_hs is not None:
                merged_fo["hook_style"] = saved_hs
        if "caption_fx" in data:
            fx = data.pop("caption_fx")
            if fx is not None:
                merged_fo["caption_fx"] = fx
        if "hook_style" in data:
            hs = data.pop("hook_style")
            if hs is not None:
                merged_fo["hook_style"] = hs
        data["format_options"] = json.dumps(merged_fo)
    if "gaming_crop" in data:
        data["gaming_crop"] = _clean_gaming_crop(data["gaming_crop"])
    if "preserve_pitch" in data and data["preserve_pitch"] is not None:
        data["preserve_pitch"] = 1 if data["preserve_pitch"] else 0
    if "speed_rate" in data and data["speed_rate"] is not None:
        import speed as speed_mod
        data["speed_rate"] = speed_mod.clamp_speed(data["speed_rate"])
    if "pitch_shift_semitones" in data and data["pitch_shift_semitones"] is not None:
        import speed as speed_mod
        data["pitch_shift_semitones"] = speed_mod.clamp_pitch_semitones(data["pitch_shift_semitones"])
    if "frame_config" in data:
        import frame_studio
        data["frame_config"] = json.dumps(frame_studio.normalize_frame_config(data["frame_config"]))
    if "video_adjust" in data:
        import frame_studio
        data["video_adjust"] = json.dumps(frame_studio.normalize_video_adjust(data["video_adjust"]))
    if "caption_overrides" in data:
        clean = {str(int(k)): str(v)[:60] for k, v in (data["caption_overrides"] or {}).items() if k.isascii() and k.isdecimal() and len(k) < 12}
        data["caption_overrides"] = json.dumps(clean, ensure_ascii=False)
    if data.get("caption_style_id") and not db.one("SELECT id FROM caption_styles WHERE id=?",
                                                    (data["caption_style_id"],)):
        raise HTTPException(400, "preset caption tidak ada")
    if "hook_title" in data:
        data["hook_title"] = (data["hook_title"] or "").strip()[:100] or c["hook_title"]
    has_segs = False
    if "segments" in data:
        segs = _clean_segments(data["segments"] or [], max_dur=max_dur)
        if data["segments"] and not segs:
            raise HTTPException(400, "Minimal 1 potongan segmen valid (>= 0.5 detik)")
        data["segments"] = json.dumps(segs, ensure_ascii=False)
        if segs:
            has_segs = True
            if sum(x["e"] - x["s"] for x in segs) < 1.5:
                raise HTTPException(400, "Total durasi potongan minimal 1.5 detik")
            data["start_s"] = min(x["s"] for x in segs)
            data["end_s"] = max(max(x["e"] for x in segs), data["start_s"] + 0.5)
    if not has_segs and ("start_s" in data or "end_s" in data):
        s_ = round(max(0.0, float(data.get("start_s", c["start_s"]))), 3)
        e_ = round(max(0.0, float(data.get("end_s", c["end_s"]))), 3)
        if max_dur and max_dur > 0:
            s_ = min(s_, max(0.0, max_dur - 3.0))
            e_ = min(e_, max_dur)
        if e_ - s_ < 3.0:
            raise HTTPException(400, "Durasi klip minimal 3 detik")
        data["start_s"] = s_
        data["end_s"] = e_
    with db.conn() as conn:
        conn.execute("BEGIN IMMEDIATE")
        current = db.one("SELECT * FROM clips WHERE id=?", (cid,))
        if not current:
            raise HTTPException(404, "klip tidak ada")
        if pipeline.clip_segments(current, max_dur) != pipeline.clip_segments({**current, **data}, max_dur):
            conn.execute("DELETE FROM crop_tracks WHERE clip_id=?", (cid,))
        db.update("clips", cid, data, transaction=conn)
        return db.one("SELECT * FROM clips WHERE id=?", (cid,))


class LayoutIn(BaseModel):
    format: Format
    face_tracking: bool
    gaming_split: GamingSplit = 0.40
    gaming_crop: dict = Field(default_factory=dict)
    format_options: dict[Format, FramingIn] = Field(default_factory=dict)
    start_s: float
    end_s: float
    segments: list[dict] = Field(default_factory=list)
    hook_clip_on: bool = False
    peak_s: float | None = None


@app.post("/clips/{cid}/layout")
def clip_layout(cid: str, body: LayoutIn):
    from render import clip_segments, format_layout, out_size

    row = db.one("SELECT c.*, s.width, s.height, s.duration_s, t.path AS analysis "
                 "FROM clips c JOIN sessions s ON s.id=c.session_id LEFT JOIN crop_tracks t ON t.clip_id=c.id "
                 "WHERE c.id=?", (cid,))
    if not row:
        raise HTTPException(404, "klip tidak ada")
    sw, sh = row["width"], row["height"]
    if not sw or not sh:
        raise HTTPException(409, "Ukuran video sumber belum tersedia")
    draft = {**row, **body.model_dump(), "segments": json.dumps(_clean_segments(body.segments, row["duration_s"]))}
    tracked = (body.face_tracking and body.format in pipeline.TRACKED
               and not (body.format == "gaming916" and body.gaming_crop.get("mode") == "manual"))
    analysis = None
    if tracked and row["analysis"] and clip_segments(draft, row["duration_s"]) == clip_segments(row, row["duration_s"]):
        analysis = pipeline.read_tracking_cache(row["analysis"], body.format, clip_segments(draft, row["duration_s"]))
    W, H = out_size(body.format, row["resolution"])
    import tracking as _tr

    yunet = _tr.yunet_status()
    if not tracked:
        tr_status = "disabled"
        tr_reason = None
    elif not yunet["available"]:
        tr_status = "unavailable"
        tr_reason = yunet.get("error")
    elif analysis is None:
        tr_status = "not_analyzed"
        tr_reason = None
    elif analysis.get("degraded"):
        tr_status = "error"
        tr_reason = analysis.get("degraded_reason")
    else:
        tr_status = analysis.get("tracking_status") or (
            "active" if any(sh.get("tracks") or sh.get("motion_path") for sh in (analysis.get("shots") or [])) else "no_face"
        )
        tr_reason = None

    return {
        "width": W, "height": H, "source_width": sw, "source_height": sh,
        "provisional": tracked and analysis is None,
        "tracking_status": tr_status,
        "degraded_reason": tr_reason,
        "detected_frames": int((analysis or {}).get("detected_frames") or 0),
        "samples": int((analysis or {}).get("samples") or 0),
        "shots": format_layout(body.format, sw, sh, W, H, body.gaming_split, analysis, json.loads(_clean_gaming_crop(body.gaming_crop)),
                               framing=body.model_dump()["format_options"].get(body.format)),
    }


@app.post("/clips/{cid}/analyze-tracking")
def analyze_clip_tracking(cid: str):
    """Explicitly run YuNet face tracking on a clip and persist results to crop_tracks."""
    import tracking as _tr
    from proc import Job, probe
    from render import clip_segments

    row = db.one(
        "SELECT c.*, s.source_path, s.width, s.height, s.fps, s.duration_s "
        "FROM clips c JOIN sessions s ON s.id=c.session_id WHERE c.id=?",
        (cid,),
    )
    if not row:
        raise HTTPException(404, "klip tidak ada")
    src = Path(row["source_path"] or "")
    if not src.is_file():
        raise HTTPException(404, "Video sumber tidak ditemukan")

    yunet = _tr.yunet_status()
    if not yunet["available"]:
        return {
            "ok": False,
            "tracking_status": "unavailable",
            "degraded": True,
            "degraded_reason": yunet.get("error"),
            "detected_frames": 0,
            "samples": 0,
            "shots": 0,
            "face_shots": 0,
            "dual_shots": 0,
        }

    info = probe(src)
    segs = clip_segments(row, info.get("duration") or row.get("duration_s"))
    analysis = pipeline.analyze_segments(
        src, info["width"], info["height"], info.get("fps") or row.get("fps") or 30.0, segs, Job(),
    )
    analysis["segments"] = [[round(a, 3), round(b, 3)] for a, b in segs]
    db.exec_(
        "INSERT OR REPLACE INTO crop_tracks(clip_id, mode, path, shots, created_at) VALUES(?,?,?,?,?)",
        (cid, "auto", json.dumps(analysis), json.dumps([sh["s"] for sh in (analysis.get("shots") or [])]), db.now()),
    )
    shots = analysis.get("shots") or []
    face_shots = sum(1 for sh in shots if sh.get("tracks") or sh.get("motion_path"))
    dual_shots = sum(1 for sh in shots if len(sh.get("tracks") or []) >= 2)
    status_val = (
        "error" if analysis.get("degraded")
        else (analysis.get("tracking_status") or ("active" if face_shots else "no_face"))
    )
    return {
        "ok": True,
        "tracking_status": status_val,
        "degraded": bool(analysis.get("degraded")),
        "degraded_reason": analysis.get("degraded_reason"),
        "detected_frames": int(analysis.get("detected_frames") or 0),
        "samples": int(analysis.get("samples") or 0),
        "shots": len(shots),
        "face_shots": face_shots,
        "dual_shots": dual_shots,
    }


class PreviewIn(ClipPatch):
    timestamp: Annotated[float, Field(ge=0, allow_inf_nan=False)] = 0


_preview_slot = threading.BoundedSemaphore(1)
PREVIEW_ANALYSIS_MAX_S = 120.0
PREVIEW_ANALYSIS_MAX_SEGMENTS = 12
PREVIEW_ANALYSIS_TIMEOUT_S = 12.0


def _preview_analysis(src: Path, info: dict, segs: list[tuple[float, float]]) -> dict | None:
    """Run bounded on-demand face/shot analysis for an eligible draft timeline without touching DB."""
    from proc import Cancelled, Job

    total_s = sum(max(0.0, se - ss) for ss, se in segs)
    if not segs or len(segs) > PREVIEW_ANALYSIS_MAX_SEGMENTS or total_s > PREVIEW_ANALYSIS_MAX_S:
        return None
    job = Job()
    timer = threading.Timer(PREVIEW_ANALYSIS_TIMEOUT_S, job.cancel)
    timer.daemon = True
    timer.start()
    try:
        return pipeline.analyze_segments(src, info["width"], info["height"], info.get("fps") or 30.0, segs, job)
    except (Cancelled, OSError, RuntimeError, ImportError, ValueError):
        return None
    except Exception:  # noqa: BLE001  OpenCV/YuNet failure falls back to provisional framing
        return None
    finally:
        timer.cancel()


@app.post("/clips/{cid}/preview")
def clip_preview(cid: str, body: PreviewIn):
    from proc import Job, probe
    from render import clip_segments, render_preview

    row = db.one("SELECT c.*, s.source_path, s.width, s.height, s.duration_s, t.path AS analysis, tr.words "
                 "FROM clips c JOIN sessions s ON s.id=c.session_id LEFT JOIN crop_tracks t ON t.clip_id=c.id "
                 "LEFT JOIN transcripts tr ON tr.session_id=c.session_id WHERE c.id=?", (cid,))
    if not row:
        raise HTTPException(404, "klip tidak ada")
    src = Path(row["source_path"] or "")
    if not src.is_file():
        raise HTTPException(404, "Video sumber sudah tidak tersedia")
    draft = {**row, **body.model_dump(exclude_none=True, exclude={"timestamp"})}
    for key in ("start_s", "end_s", "peak_s"):
        if draft.get(key) is not None and not math.isfinite(draft[key]):
            raise HTTPException(400, "Waktu klip tidak valid")
    duration = row["duration_s"]
    if body.segments is not None:
        draft["segments"] = json.dumps(_clean_segments(body.segments, duration))
    if body.caption_overrides is not None:
        draft["caption_overrides"] = json.dumps(body.caption_overrides)
    if body.format_options is not None or body.caption_fx is not None or body.hook_style is not None:
        base_fo = json.loads(row.get("format_options") or "{}") if isinstance(row.get("format_options"), str) else {}
        merged_fo = dict(body.model_dump(exclude_none=True).get("format_options") or base_fo)
        if body.caption_fx is not None:
            merged_fo["caption_fx"] = body.caption_fx.model_dump()
        elif "caption_fx" in base_fo and "caption_fx" not in merged_fo:
            merged_fo["caption_fx"] = base_fo["caption_fx"]
        if body.hook_style is not None:
            merged_fo["hook_style"] = body.hook_style.model_dump()
        elif "hook_style" in base_fo and "hook_style" not in merged_fo:
            merged_fo["hook_style"] = base_fo["hook_style"]
        draft["format_options"] = json.dumps(merged_fo)
    if body.gaming_crop is not None:
        draft["gaming_crop"] = _clean_gaming_crop(body.gaming_crop)
    if duration is not None and not 0 <= draft["start_s"] < draft["end_s"] <= duration:
        raise HTTPException(400, "Rentang klip di luar video sumber")

    if not _preview_slot.acquire(blocking=False):
        raise HTTPException(409, "Preview lain sedang diproses")
    try:
        info = probe(src)
        analysis = None
        gc_mode = json.loads(draft.get("gaming_crop") or "{}").get("mode")
        framing = json.loads(draft.get("format_options") or "{}").get(draft["format"]) or {}
        tracked = (
            draft["format"] in pipeline.TRACKED
            and bool(draft["face_tracking"])
            and (
                gc_mode != "manual"
                if draft["format"] == "gaming916"
                else framing.get("mode", "auto") == "auto"
            )
        )
        segs = clip_segments(draft, duration)
        if (tracked and row["analysis"] and
                (info["width"], info["height"]) == (row["width"], row["height"]) and
                segs == clip_segments(row, duration)):
            analysis = pipeline.read_tracking_cache(row["analysis"], draft["format"], segs)
        if tracked and analysis is None:
            analysis = _preview_analysis(src, info, segs)
        with TemporaryDirectory(prefix="klipku-preview-") as tmp:
            import speed as speed_mod
            sess_row = db.one("SELECT project_id FROM sessions WHERE id=?", (row["session_id"],))
            proj_row = db.one("SELECT * FROM projects WHERE id=?", (sess_row["project_id"],)) if (sess_row and sess_row.get("project_id")) else None
            spd_info = speed_mod.resolve_clip_speed(draft, project=proj_row, settings=db.get_settings())
            image = render_preview(src, info["width"], info["height"], draft, json.loads(row["words"] or "[]"),
                                   body.timestamp, Path(tmp), Job(), styles.get(draft["caption_style_id"]),
                                   analysis, pipeline.watermark_settings(), duration, speed_info=spd_info)
    except (OSError, RuntimeError) as exc:
        raise HTTPException(422, f"Preview gagal: {exc}") from exc
    finally:
        _preview_slot.release()
    return Response(image, media_type="image/jpeg", headers={
        "Cache-Control": "no-store",
        "X-Klipku-Provisional": str(tracked and analysis is None).lower(),
    })


class SessionGamingCropIn(BaseModel):
    gaming_crop: dict
    gaming_split: GamingSplit | None = None
    set_format: bool = True


@app.put("/sessions/{sid}/gaming-crop")
def apply_session_gaming_crop(sid: str, body: SessionGamingCropIn):
    if not db.one("SELECT id FROM sessions WHERE id=?", (sid,)):
        raise HTTPException(404, "sesi tidak ada")
    gc_json = _clean_gaming_crop(body.gaming_crop)
    fields = {"gaming_crop": gc_json}
    if body.gaming_split is not None:
        fields["gaming_split"] = max(0.25, min(0.60, float(body.gaming_split)))
    if body.set_format:
        fields["format"] = "gaming916"
    clips = db.all_("SELECT id FROM clips WHERE session_id=?", (sid,))
    for c in clips:
        db.update("clips", c["id"], fields)
    return {"ok": True, "updated": len(clips)}


class ReviewIn(BaseModel):
    review_status: Literal["pending", "approved", "rejected"]


@app.patch("/clips/{cid}/review")
def review_clip(cid: str, body: ReviewIn):
    c = db.one("SELECT * FROM clips WHERE id=?", (cid,))
    if not c:
        raise HTTPException(404, "klip tidak ada")
    db.update("clips", cid, {"review_status": body.review_status})
    return db.one("SELECT * FROM clips WHERE id=?", (cid,))


@app.get("/clips/{cid}/effective-config")
def clip_effective_config(cid: str):
    from render import effective_render_config
    c = db.one("SELECT * FROM clips WHERE id=?", (cid,))
    if not c:
        raise HTTPException(404, "klip tidak ada")
    st = styles.get(c.get("caption_style_id"))
    sess = db.one("SELECT project_id FROM sessions WHERE id=?", (c["session_id"],))
    proj = db.one("SELECT * FROM projects WHERE id=?", (sess["project_id"],)) if (sess and sess.get("project_id")) else None
    return effective_render_config(c, st, project=proj, settings=db.get_settings())


@app.post("/clips/{cid}/render")
def render_clip(cid: str):
    c = db.one("SELECT session_id, review_status FROM clips WHERE id=?", (cid,))
    if not c:
        raise HTTPException(404, "klip tidak ada")
    if c.get("review_status") != "approved":
        raise HTTPException(409, "Klip belum disetujui. Setujui (Approve) klip terlebih dahulu sebelum dirender.")
    try:
        pipeline.render_again(c["session_id"], [cid])
    except pipeline.SessionBusy as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"ok": True}


@app.get("/clips/{cid}/words")
def clip_words(cid: str, start_s: float | None = None, end_s: float | None = None, segments: str | None = None,
               hook_clip_on: bool | None = None, peak_s: float | None = None):
    """Kata-kata di rentang klip atau daftar segmen kompilasi, waktu relatif ke timeline klip."""
    c = db.one("SELECT * FROM clips WHERE id=?", (cid,))
    if not c:
        raise HTTPException(404, "klip tidak ada")
    s = db.one("SELECT width, height, duration_s, heatmap FROM sessions WHERE id=?", (c["session_id"],))
    max_dur = float(s["duration_s"]) if s and s.get("duration_s") else None
    tr = db.one(
        "SELECT engine, words, segments, status, language, error, duration_s, created_at "
        "FROM transcripts WHERE session_id=?",
        (c["session_id"],),
    )
    ct = db.one("SELECT path FROM crop_tracks WHERE clip_id=?", (cid,))
    fc = json.loads(ct["path"]).get("facecam") if ct else None
    words = json.loads(tr["words"]) if tr and tr.get("words") else []
    tr_segments = json.loads(tr["segments"]) if tr and tr.get("segments") else []
    ov = json.loads(c["caption_overrides"] or "{}")

    from render import clip_segments

    draft = dict(c)
    if start_s is not None:
        draft["start_s"] = max(0.0, start_s)
    if end_s is not None:
        draft["end_s"] = min(end_s, max_dur) if max_dur else end_s
    if segments is not None:
        try:
            draft["segments"] = _clean_segments(json.loads(segments), max_dur=max_dur)
        except ValueError as exc:
            raise HTTPException(400, "Segmen tidak valid") from exc
    if hook_clip_on is not None:
        draft["hook_clip_on"] = hook_clip_on
    if peak_s is not None:
        draft["peak_s"] = peak_s

    timeline, out = [], []
    offset = 0.0
    for si, (ss, se) in enumerate(clip_segments(draft, max_dur)):
        timeline.append({"s": ss, "e": se, "offset": round(offset, 3)})
        for i, w in enumerate(words):
            if w["e"] <= ss or w["s"] >= se:
                continue
            ws, we = max(w["s"], ss), min(w["e"], se)
            out.append({
                "i": i, "orig": w["t"], "t": ov.get(str(i), w["t"]),
                "s": round(offset + ws - ss, 3), "e": round(offset + we - ss, 3),
                "src_s": round(ws, 3), "seg": si,
            })
        offset += se - ss
    try:
        heatmap = json.loads(s["heatmap"] or "[]") if s and s.get("heatmap") else []
    except Exception:
        heatmap = []
    live_tr = pipeline.transcribe_job_state(c["session_id"])
    tr_status = (live_tr["status"] if live_tr and live_tr.get("running") else (tr.get("status") if tr else "not_started"))
    return {
        "clip": c, "words": out, "timeline": timeline,
        "style": styles.get(c["caption_style_id"]),
        "source": {
            "width": s["width"] if s else 1920,
            "height": s["height"] if s else 1080,
            "duration_s": s["duration_s"] if s else c["end_s"],
        },
        "facecam": fc,
        "heatmap": heatmap,
        "transcript": {
            "session_id": c["session_id"],
            "status": tr_status,
            "running": bool(live_tr and live_tr.get("running")),
            "pct": live_tr.get("pct", 0.0) if live_tr else (100.0 if tr else 0.0),
            "detail": live_tr.get("detail", "") if live_tr else "",
            "engine": tr.get("engine") if tr else None,
            "language": tr.get("language") if tr else None,
            "error": (live_tr.get("error") if live_tr and not live_tr.get("running") and live_tr.get("error") else (tr.get("error") if tr else None)),
            "word_count": len(words),
            "segment_count": len(tr_segments),
            "segments": tr_segments,
        },
    }


class TranscribeIn(BaseModel):
    model: str | None = None
    language: str | None = None
    audio_preprocess: Literal["original", "speech_filter"] = "original"
    segment_id: str | None = None
    start_s: float | None = Field(default=None, ge=0.0)
    end_s: float | None = Field(default=None, gt=0.0)
    preserve_edits: bool = True


class SegmentEditIn(BaseModel):
    text: str = Field(max_length=500)


@app.get("/sessions/{sid}/transcript")
def get_session_transcript(sid: str):
    """Return persisted transcript status, timestamped segments, words, and live job progress."""
    import whisper_local

    s = db.one("SELECT id, title, language, source_path FROM sessions WHERE id=?", (sid,))
    if not s:
        raise HTTPException(404, "sesi tidak ada")
    tr = db.one(
        "SELECT engine, words, segments, status, language, error, duration_s, created_at "
        "FROM transcripts WHERE session_id=?",
        (sid,),
    )
    words = json.loads(tr["words"]) if tr and tr.get("words") else []
    segments = json.loads(tr["segments"]) if tr and tr.get("segments") else []
    live = pipeline.transcribe_job_state(sid)
    running = bool(live and live.get("running"))
    if running:
        status_val = "running"
    elif live and live.get("status") == "cancelled":
        status_val = "cancelled"
    else:
        status_val = tr.get("status") if tr else "not_started"
    chosen_model = db.get_settings().get("whisper_model") or whisper_local.DEFAULT_MODEL
    return {
        "session_id": sid,
        "status": status_val,
        "running": running,
        "pct": live.get("pct", 0.0) if live else (100.0 if tr else 0.0),
        "detail": live.get("detail", "") if live else "",
        "model": (live.get("model") if live and live.get("model") else chosen_model),
        "model_installed": whisper_local.installed(chosen_model),
        "installed_models": [k for k in whisper_local.MODELS if whisper_local.installed(k)],
        "engine": tr.get("engine") if tr else None,
        "language": (tr.get("language") if tr else None) or s.get("language"),
        "error": tr.get("error") if tr and not running else (live.get("error") if live else None),
        "duration_s": tr.get("duration_s") if tr else 0.0,
        "word_count": len(words),
        "segment_count": len(segments),
        "segments": segments,
        "words": words,
    }


@app.post("/sessions/{sid}/transcribe")
def start_session_transcribe(sid: str, body: TranscribeIn | None = None):
    """Explicitly start or re-run offline Faster-Whisper transcription (full, range, or segment)."""
    b = body or TranscribeIn()
    try:
        st = pipeline.start_session_transcription(
            sid,
            model_name=b.model,
            language=b.language,
            audio_preprocess=b.audio_preprocess,
            segment_id=b.segment_id,
            start_s=b.start_s,
            end_s=b.end_s,
            preserve_edits=b.preserve_edits,
        )
    except pipeline.SessionBusy as exc:
        raise HTTPException(409, str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"ok": True, "session_id": sid, **(st or {})}


@app.patch("/sessions/{sid}/transcript/segments/{seg_id}")
def edit_session_transcript_segment(sid: str, seg_id: str, body: SegmentEditIn):
    """Edit an individual transcript segment while preserving original_text and other segments."""
    if not db.one("SELECT id FROM sessions WHERE id=?", (sid,)):
        raise HTTPException(404, "sesi tidak ada")
    try:
        res = pipeline.update_transcript_segment(sid, seg_id, body.text)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"ok": True, **res}


@app.post("/sessions/{sid}/transcribe/cancel")
def cancel_session_transcribe(sid: str):
    """Cancel an in-progress session transcription job."""
    if not db.one("SELECT id FROM sessions WHERE id=?", (sid,)):
        raise HTTPException(404, "sesi tidak ada")
    cancelled = pipeline.cancel_transcribe(sid)
    return {"ok": True, "cancelled": cancelled}


# ---------- preset caption & font ----------

class StyleIn(BaseModel):
    name: str
    font_family: str
    font_size: int
    color: str
    highlight_color: str
    outline_color: str = "#000000"
    outline_px: int = 6
    bold: int = 0
    uppercase: int = 1
    box: int = 0
    words_per_line: int = 3
    position_y: float = 0.70


def _check_style(b: StyleIn):
    import re
    if b.font_family not in styles.FONT_FILES:
        raise HTTPException(400, "font tidak tersedia")
    for col in (b.color, b.highlight_color, b.outline_color):
        if not re.fullmatch(r"#[0-9A-Fa-f]{6}", col):
            raise HTTPException(400, f"warna tidak valid: {col}")
    if not (20 <= b.font_size <= 200 and 0 <= b.outline_px <= 40 and 1 <= b.words_per_line <= 8
            and 0.05 <= b.position_y <= 0.95 and b.name.strip()):
        raise HTTPException(400, "nilai gaya di luar batas")


@app.get("/caption-styles")
def list_styles():
    return {"styles": styles.all_(), "fonts": list(styles.FONT_FILES), "default": db.get_settings()["caption_style_id"]}


@app.post("/caption-styles")
def create_style(b: StyleIn):
    _check_style(b)
    if db.one("SELECT id FROM caption_styles WHERE name=?", (b.name.strip(),)):
        raise HTTPException(400, "Nama preset sudah dipakai")
    sid = db.new_id()
    d = b.model_dump()
    d["name"] = d["name"].strip()
    cols = ["id", *d.keys(), "builtin", "created_at", "updated_at"]
    db.exec_(f"INSERT INTO caption_styles({', '.join(cols)}) VALUES({', '.join('?' * len(cols))})",
             (sid, *d.values(), 0, db.now(), db.now()))
    return styles.get(sid)


@app.delete("/caption-styles/{sid}")
def delete_style(sid: str):
    s = db.one("SELECT builtin FROM caption_styles WHERE id=?", (sid,))
    if not s:
        raise HTTPException(404, "preset tidak ada")
    if s["builtin"]:
        raise HTTPException(400, "Preset bawaan tidak bisa dihapus")
    db.exec_("DELETE FROM caption_styles WHERE id=?", (sid,))
    return {"ok": True}


@app.put("/caption-styles/{sid}")
def update_style(sid: str, b: StyleIn):
    cur = db.one("SELECT * FROM caption_styles WHERE id=?", (sid,))
    if not cur:
        raise HTTPException(404, "preset tidak ada")
    if cur["builtin"]:
        raise HTTPException(400, "Preset bawaan tidak bisa diubah langsung; duplikat terlebih dahulu")
    _check_style(b)
    name = b.name.strip()
    if db.one("SELECT id FROM caption_styles WHERE name=? AND id!=?", (name, sid)):
        raise HTTPException(400, "Nama preset sudah dipakai")
    d = b.model_dump()
    d["name"] = name
    db.update("caption_styles", sid, d)
    return styles.get(sid)


class DuplicateNameIn(BaseModel):
    name: str | None = None


@app.post("/caption-styles/{sid}/duplicate")
def duplicate_style(sid: str, body: DuplicateNameIn | None = None):
    cur = db.one("SELECT * FROM caption_styles WHERE id=?", (sid,))
    if not cur:
        raise HTTPException(404, "preset tidak ada")
    base = cur["name"]
    name = (body.name.strip() if body and body.name and body.name.strip() else f"{base} (Salinan)")
    i = 2
    while db.one("SELECT id FROM caption_styles WHERE name=?", (name,)):
        name = f"{base} (Salinan {i})"
        i += 1
    nid = db.new_id()
    d = {f: cur[f] for f in styles.FIELDS}
    d["name"] = name[:80]
    cols = ["id", *d.keys(), "builtin", "created_at", "updated_at"]
    db.exec_(f"INSERT INTO caption_styles({', '.join(cols)}) VALUES({', '.join('?' * len(cols))})",
             (nid, *d.values(), 0, db.now(), db.now()))
    return styles.get(nid)


# ---------- template alur kerja (Phase 8A) ----------

class WorkflowTemplateIn(BaseModel):
    name: str
    description: str = ""
    content_profile: ContentProfile = "general"
    clip_count: int = Field(default=5, ge=1, le=10)
    clip_duration: Literal["30", "60", "90", "30-60", "60-90"] = "30-60"
    export_preset_id: str | None = None
    caption_style_id: str | None = None
    caption_fx: dict = Field(default_factory=dict)


@app.get("/workflow-templates")
def list_workflow_templates():
    return {"templates": workflow_templates.all_(), "default": workflow_templates.DEFAULT_ID}


@app.post("/workflow-templates")
def create_workflow_template(body: WorkflowTemplateIn):
    try:
        return workflow_templates.create(body.model_dump())
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None


@app.put("/workflow-templates/{tid}")
def update_workflow_template(tid: str, body: WorkflowTemplateIn):
    try:
        return workflow_templates.update(tid, body.model_dump())
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from None
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None


@app.post("/workflow-templates/{tid}/duplicate")
def duplicate_workflow_template(tid: str, body: DuplicateNameIn | None = None):
    try:
        return workflow_templates.duplicate(tid, body.name if body else None)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from None
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None


@app.delete("/workflow-templates/{tid}")
def delete_workflow_template(tid: str):
    try:
        workflow_templates.delete(tid)
        return {"ok": True}
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from None
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None


# ---------- preset ekspor reusable ----------

class ExportPresetIn(BaseModel):
    name: str
    format: Format = "face916"
    resolution: Resolution = "1080p"
    face_tracking: int = Field(default=1, ge=0, le=1)
    subtitle_on: int = Field(default=1, ge=0, le=1)
    caption_style_id: str | None = None
    title_overlay: int = Field(default=0, ge=0, le=1)
    hook_clip_on: int = Field(default=0, ge=0, le=1)
    gaming_split: GamingSplit = 0.40


@app.get("/export-presets")
def list_export_presets():
    return {"presets": export_presets.all_(), "default": export_presets.DEFAULT_ID}


@app.post("/export-presets")
def create_export_preset(body: ExportPresetIn):
    try:
        return export_presets.create(body.model_dump())
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None


@app.put("/export-presets/{preset_id}")
def update_export_preset(preset_id: str, body: ExportPresetIn):
    try:
        return export_presets.update(preset_id, body.model_dump())
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from None
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None


@app.post("/export-presets/{preset_id}/duplicate")
def duplicate_export_preset(preset_id: str, body: DuplicateNameIn | None = None):
    try:
        return export_presets.duplicate(preset_id, body.name if body else None)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from None
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None


@app.delete("/export-presets/{preset_id}")
def delete_export_preset(preset_id: str):
    try:
        export_presets.delete(preset_id)
        return {"ok": True}
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from None
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None


class ClipMetaIn(BaseModel):
    favorite: bool | None = None
    tags: list[str] | None = None
    notes: str | None = Field(default=None, max_length=300)


@app.patch("/clips/{cid}/meta")
def patch_clip_meta(cid: str, body: ClipMetaIn):
    c = db.one("SELECT * FROM clips WHERE id=?", (cid,))
    if not c:
        raise HTTPException(404, "klip tidak ada")
    patch = {}
    if body.favorite is not None:
        patch["favorite"] = 1 if body.favorite else 0
    if body.tags is not None:
        clean_tags = []
        for t in body.tags:
            s = str(t).strip().lower()
            if not s:
                continue
            if len(s) > 24:
                raise HTTPException(400, "Panjang tiap tag maksimal 24 karakter")
            if s not in clean_tags:
                clean_tags.append(s)
        if len(clean_tags) > 10:
            raise HTTPException(400, "Maksimal 10 tag per kandidat")
        patch["tags"] = json.dumps(clean_tags, ensure_ascii=False)
    if body.notes is not None:
        patch["notes"] = body.notes.strip()
    if patch:
        db.update("clips", cid, patch)
    return db.one("SELECT * FROM clips WHERE id=?", (cid,))


@app.get("/fonts/{name}")
def font_file(name: str):
    if name not in styles.FONT_FILES.values():
        raise HTTPException(404, "font tidak ada")
    return FileResponse(config.FONTS / name, media_type="font/ttf")


@app.get("/sessions/{sid}/source")
def session_source(sid: str):
    s = db.one("SELECT source_path FROM sessions WHERE id=?", (sid,))
    if not s or not s["source_path"] or not Path(s["source_path"]).exists():
        raise HTTPException(404, "video sumber tidak ada")
    return FileResponse(s["source_path"])


def _clip_file(cid, field):
    c = db.one(f"SELECT {field} FROM clips WHERE id=?", (cid,))
    if not c or not c[field] or not Path(c[field]).exists():
        raise HTTPException(404, "file tidak ada")
    return c[field]


@app.get("/clips/{cid}/video")
def clip_video(cid: str):
    return FileResponse(_clip_file(cid, "output_path"), media_type="video/mp4")


@app.get("/clips/{cid}/thumb")
def clip_thumb(cid: str):
    return FileResponse(_clip_file(cid, "thumb_path"), media_type="image/jpeg")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, required=True)
    args = ap.parse_args()
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning", access_log=False)


if __name__ == "__main__":
    main()
