"""FastAPI router for DEATH Clips Feature Expansion (Phases 1–6).

Modules exposed:
  - Phase 1: Speed Control presets & helpers
  - Phase 2: Frame Studio presets, project-wide apply & Font Manager
  - Phase 3: Video Adjustment helpers (persisted via PATCH /clips/{cid})
  - Phase 4: Asset Library & Combined Style Presets
  - Phase 5: Simple Clip Editor (Split, Merge, Reorder, Duplicate, Delete, Sequence Export)
  - Phase 6: Reviewable Silence Removal & Lightweight Render Queue
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

import assets_lib
import db
import fonts as font_mgr
import frame_studio
import pipeline
import render_queue
import silence as silence_mod
import speed as speed_mod
import styles
from proc import Job
from render import render_clip, render_sequence

router = APIRouter()


# ---------- Phase 1: Speed Control ----------

@router.get("/speed/presets")
def get_speed_presets():
    return {
        "presets": list(speed_mod.SPEED_PRESETS),
        "min": speed_mod.MIN_SPEED,
        "max": speed_mod.MAX_SPEED,
        "pitch_min": speed_mod.MIN_PITCH_SEMITONES,
        "pitch_max": speed_mod.MAX_PITCH_SEMITONES,
    }


# ---------- Phase 2: Frame Studio & Font Manager ----------

@router.get("/frame-presets")
def get_frame_presets():
    return {
        "presets": list(frame_studio.FRAME_PRESETS.values()),
        "branded": [
            {
                "id": b["id"],
                "name": b["name"],
                "frame_type": "branded",
                "description": b["description"],
                "defaults": b["defaults"],
                "available": Path(b["layers"]["full"]).is_file(),
            }
            for b in frame_studio.BRANDED_FRAMES.values()
        ],
    }


@router.get("/branded-frames/{bid}/{layer}")
def serve_branded_frame_layer(bid: str, layer: str):
    if layer not in ("full", "base", "raven", "title"):
        raise HTTPException(400, "Layer tidak dikenal.")
    spec = frame_studio.BRANDED_FRAMES.get(bid)
    if not spec:
        raise HTTPException(404, "Branded frame tidak ditemukan.")
    fp = Path(spec["layers"][layer])
    if not fp.is_file():
        raise HTTPException(404, "File layer branded frame tidak ditemukan.")
    return FileResponse(fp, media_type="image/png")


class ApplyFramePresetIn(BaseModel):
    frame_config: dict[str, Any]


@router.post("/projects/{pid}/apply-frame-preset")
def apply_project_frame_preset(pid: str, body: ApplyFramePresetIn):
    proj = db.one("SELECT id FROM projects WHERE id=?", (pid,))
    if not proj:
        raise HTTPException(404, "Proyek tidak ditemukan.")
    fc = frame_studio.normalize_frame_config(body.frame_config)
    fc_json = json.dumps(fc)
    db.update("projects", pid, {"default_frame_config": fc_json})
    clips = db.all_(
        "SELECT c.id FROM clips c JOIN sessions s ON s.id = c.session_id WHERE s.project_id=?",
        (pid,),
    )
    for c in clips:
        db.update("clips", c["id"], {"frame_config": fc_json})
    return {"ok": True, "updated_clips": len(clips), "frame_config": fc}


@router.get("/fonts")
def list_fonts_api():
    return {"fonts": font_mgr.list_fonts(), "fallback": font_mgr.FALLBACK_FAMILY}


@router.post("/fonts/import")
async def import_font_api(request: Request):
    data = await request.body()
    filename = request.headers.get("X-File-Name") or request.query_params.get("filename") or "font.ttf"
    try:
        item = font_mgr.import_font_bytes(filename, data)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"ok": True, "font": item}


class FontFavoriteIn(BaseModel):
    family: str
    favorite: bool = True


@router.post("/fonts/favorite")
def favorite_font_api(body: FontFavoriteIn):
    try:
        res = font_mgr.set_favorite(body.family, body.favorite)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"ok": True, **res}


@router.get("/fonts/file/{file_name}")
def serve_font_file(file_name: str):
    safe = Path(file_name).name
    for f in font_mgr.list_fonts():
        if f.get("file_name") == safe and f.get("file_path") and Path(f["file_path"]).is_file():
            return FileResponse(f["file_path"], media_type="font/ttf")
    raise HTTPException(404, "File font tidak ditemukan.")


# ---------- Phase 4: Asset Library & Combined Style Presets ----------

@router.get("/assets")
def list_assets_api(category: str | None = None, favorites: bool = False):
    return {
        "categories": list(assets_lib.ASSET_CATEGORIES),
        "assets": assets_lib.list_assets(category=category, favorites_only=favorites),
    }


class AssetCreateIn(BaseModel):
    name: str
    category: str
    payload: dict[str, Any] = Field(default_factory=dict)
    file_path: str | None = None


@router.post("/assets")
def create_asset_api(body: AssetCreateIn):
    try:
        item = assets_lib.create_asset(body.name, body.category, body.payload, body.file_path)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"ok": True, "asset": item}


@router.post("/assets/upload")
async def upload_asset_image_api(request: Request):
    data = await request.body()
    filename = request.headers.get("X-File-Name") or request.query_params.get("filename") or "bg.png"
    name = request.headers.get("X-Asset-Name") or request.query_params.get("name") or ""
    try:
        item = assets_lib.upload_background_image(filename, data, name=name or None)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"ok": True, "asset": item}


@router.post("/assets/upload-graphic")
async def upload_graphic_asset_api(request: Request):
    data = await request.body()
    filename = request.headers.get("X-File-Name") or request.query_params.get("filename") or "graphic.png"
    name = request.headers.get("X-Asset-Name") or request.query_params.get("name") or ""
    category = request.headers.get("X-Asset-Category") or request.query_params.get("category") or "headline_graphic"
    try:
        item = assets_lib.upload_graphic_asset(filename, data, category=category, name=name or None)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"ok": True, "asset": item}


class ReprocessChromaIn(BaseModel):
    key_color: str | None = None
    tolerance: float = Field(default=0.28, ge=0.05, le=0.65)
    edge_softness: float = Field(default=1.2, ge=0.0, le=8.0)
    spill_suppression: float = Field(default=0.92, ge=0.0, le=1.0)


@router.post("/assets/{aid}/reprocess-chroma")
def reprocess_chroma_api(aid: str, body: ReprocessChromaIn):
    try:
        item = assets_lib.reprocess_chroma_asset(
            aid,
            key_color=body.key_color,
            tolerance=body.tolerance,
            edge_softness=body.edge_softness,
            spill_suppression=body.spill_suppression,
        )
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except (FileNotFoundError, ValueError) as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"ok": True, "asset": item}


@router.get("/assets/{aid}/original")
def serve_asset_original(aid: str):
    row = db.one("SELECT payload_json, file_path FROM assets WHERE id=?", (aid,))
    if not row:
        raise HTTPException(404, "Aset tidak ditemukan.")
    payload = json.loads(row.get("payload_json") or "{}")
    orig = payload.get("original_asset_path") or row.get("file_path")
    if not orig or not Path(orig).is_file():
        raise HTTPException(404, "File asli aset tidak ditemukan.")
    return FileResponse(orig)


@router.get("/assets/{aid}/preview/{kind}")
def serve_asset_preview(aid: str, kind: str):
    if kind not in ("checkerboard", "dark", "light"):
        raise HTTPException(400, "Tipe preview harus checkerboard, dark, atau light.")
    row = db.one("SELECT payload_json FROM assets WHERE id=?", (aid,))
    if not row:
        raise HTTPException(404, "Aset tidak ditemukan.")
    payload = json.loads(row.get("payload_json") or "{}")
    prev = (payload.get("previews") or {}).get(kind)
    if not prev or not Path(prev).is_file():
        raise HTTPException(404, "Preview tidak tersedia.")
    return FileResponse(prev, media_type="image/png")


@router.get("/assets/{aid}/file")
def serve_asset_file(aid: str):
    row = db.one("SELECT file_path FROM assets WHERE id=?", (aid,))
    if not row or not row.get("file_path") or not Path(row["file_path"]).is_file():
        raise HTTPException(404, "File aset tidak ditemukan.")
    return FileResponse(row["file_path"])


class FavoriteToggleIn(BaseModel):
    favorite: bool = True


@router.post("/assets/{aid}/favorite")
def favorite_asset_api(aid: str, body: FavoriteToggleIn):
    try:
        return {"ok": True, **assets_lib.toggle_asset_favorite(aid, body.favorite)}
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.delete("/assets/{aid}")
def delete_asset_api(aid: str):
    try:
        assets_lib.delete_asset(aid)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"ok": True}


@router.get("/style-presets")
def list_style_presets_api():
    return {"presets": assets_lib.list_style_presets()}


class StylePresetCreateIn(BaseModel):
    name: str
    description: str = ""
    frame_config: dict[str, Any] = Field(default_factory=dict)
    caption_style_id: str | None = None
    caption_fx: dict[str, Any] = Field(default_factory=dict)
    video_adjust: dict[str, Any] = Field(default_factory=dict)
    animation_preset: str = "none"


@router.post("/style-presets")
def create_style_preset_api(body: StylePresetCreateIn):
    try:
        item = assets_lib.create_style_preset(
            body.name, body.description, body.frame_config,
            body.caption_style_id, body.caption_fx, body.video_adjust, body.animation_preset,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"ok": True, "preset": item}


@router.delete("/style-presets/{pid}")
def delete_style_preset_api(pid: str):
    try:
        assets_lib.delete_style_preset(pid)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"ok": True}


class ApplyStylePresetIn(BaseModel):
    preset_id: str


def _apply_style_preset_to_clip(clip: dict, preset: dict):
    """Apply visual settings from a combined style preset without overwriting clip content, trim, or speed."""
    existing_fo = json.loads(clip.get("format_options") or "{}") if isinstance(clip.get("format_options"), str) else {}
    p_fx = json.loads(preset.get("caption_fx") or "{}") if isinstance(preset.get("caption_fx"), str) else (preset.get("caption_fx") or {})
    if preset.get("animation_preset") and not p_fx.get("animation"):
        p_fx["animation"] = preset["animation_preset"]
    existing_fo["caption_fx"] = {**(existing_fo.get("caption_fx") or {}), **p_fx}

    fields: dict[str, Any] = {
        "frame_config": preset.get("frame_config") if isinstance(preset.get("frame_config"), str) else json.dumps(preset.get("frame_config") or {}),
        "video_adjust": preset.get("video_adjust") if isinstance(preset.get("video_adjust"), str) else json.dumps(preset.get("video_adjust") or {}),
        "format_options": json.dumps(existing_fo),
    }
    if preset.get("caption_style_id"):
        fields["caption_style_id"] = preset["caption_style_id"]
    db.update("clips", clip["id"], fields)


@router.post("/clips/{cid}/apply-style-preset")
def apply_style_preset_clip(cid: str, body: ApplyStylePresetIn):
    assets_lib.ensure_seeded()
    clip = db.one("SELECT * FROM clips WHERE id=?", (cid,))
    if not clip:
        raise HTTPException(404, "Klip tidak ditemukan.")
    preset = db.one("SELECT * FROM style_presets WHERE id=?", (body.preset_id,))
    if not preset:
        raise HTTPException(404, "Style preset tidak ditemukan.")
    _apply_style_preset_to_clip(clip, preset)
    return {"ok": True, "clip": db.one("SELECT * FROM clips WHERE id=?", (cid,))}


@router.post("/projects/{pid}/apply-style-preset")
def apply_style_preset_project(pid: str, body: ApplyStylePresetIn):
    assets_lib.ensure_seeded()
    proj = db.one("SELECT id FROM projects WHERE id=?", (pid,))
    if not proj:
        raise HTTPException(404, "Proyek tidak ditemukan.")
    preset = db.one("SELECT * FROM style_presets WHERE id=?", (body.preset_id,))
    if not preset:
        raise HTTPException(404, "Style preset tidak ditemukan.")
    db.update("projects", pid, {"default_style_preset_id": preset["id"]})
    clips = db.all_(
        "SELECT c.* FROM clips c JOIN sessions s ON s.id = c.session_id WHERE s.project_id=?",
        (pid,),
    )
    for c in clips:
        _apply_style_preset_to_clip(c, preset)
    return {"ok": True, "updated_clips": len(clips)}


# ---------- Phase 5: Simple Clip Editor (Split, Merge, Reorder, Duplicate, Delete, Sequence Export) ----------

class SplitClipIn(BaseModel):
    split_s: float


@router.post("/clips/{cid}/split")
def split_clip_api(cid: str, body: SplitClipIn):
    c = db.one("SELECT * FROM clips WHERE id=?", (cid,))
    if not c:
        raise HTTPException(404, "Klip tidak ditemukan.")
    s0, e0 = float(c["start_s"]), float(c["end_s"])
    sp = round(float(body.split_s), 3)
    if sp <= s0 + 0.3 or sp >= e0 - 0.3:
        raise HTTPException(400, "Titik potong (split) harus berada minimal 0.3 detik dari awal dan akhir klip.")

    db.update("clips", cid, {"end_s": sp, "segments": "[]"})

    max_rank = db.one("SELECT COALESCE(MAX(rank), 0) AS r, COALESCE(MAX(sort_order), 0) AS o FROM clips WHERE session_id=?", (c["session_id"],))
    new_id = db.new_id()
    t = db.now()
    new_rank = int(max_rank["r"]) + 1
    new_sort = int(c.get("sort_order") or c["rank"]) + 1
    db.exec_(
        """INSERT INTO clips(
             id, session_id, rank, hook_title, reason, score_total, score_hook, score_flow, score_value, start_s, end_s,
             format, resolution, face_tracking, gaming_split, subtitle_on, caption_style_id,
             caption_overrides, status, review_status, format_options, title_overlay, gaming_crop,
             hook_clip_on, peak_s, heat_score, segments, speed_rate, preserve_pitch, pitch_shift_semitones,
             frame_config, video_adjust, sort_order, created_at, updated_at
           ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            new_id, c["session_id"], new_rank, f"{c['hook_title']} (Bagian 2)", c.get("reason") or "",
            int(c.get("score_total") or 50), int(c.get("score_hook") or 50), int(c.get("score_flow") or 50), int(c.get("score_value") or 50),
            sp, e0, c["format"], c["resolution"], c["face_tracking"],
            c["gaming_split"], c["subtitle_on"], c["caption_style_id"], c.get("caption_overrides") or "{}",
            "pending", c.get("review_status") or "pending", c.get("format_options") or "{}",
            c.get("title_overlay") or 0, c.get("gaming_crop") or "{}", 0, None,
            c.get("heat_score") or 0, "[]", c.get("speed_rate"), c.get("preserve_pitch", 1),
            c.get("pitch_shift_semitones", 0.0), c.get("frame_config") or "{}", c.get("video_adjust") or "{}",
            new_sort, t, t,
        ),
    )
    return {
        "ok": True,
        "first": db.one("SELECT * FROM clips WHERE id=?", (cid,)),
        "second": db.one("SELECT * FROM clips WHERE id=?", (new_id,)),
    }


@router.post("/clips/{cid}/duplicate")
def duplicate_clip_api(cid: str):
    c = db.one("SELECT * FROM clips WHERE id=?", (cid,))
    if not c:
        raise HTTPException(404, "Klip tidak ditemukan.")
    max_row = db.one("SELECT COALESCE(MAX(rank), 0) AS r, COALESCE(MAX(sort_order), 0) AS o FROM clips WHERE session_id=?", (c["session_id"],))
    new_id = db.new_id()
    t = db.now()
    db.exec_(
        """INSERT INTO clips(
             id, session_id, rank, hook_title, reason, score_total, score_hook, score_flow, score_value, start_s, end_s,
             format, resolution, face_tracking, gaming_split, subtitle_on, caption_style_id,
             caption_overrides, status, review_status, format_options, title_overlay, gaming_crop,
             hook_clip_on, peak_s, heat_score, segments, speed_rate, preserve_pitch, pitch_shift_semitones,
             frame_config, video_adjust, sort_order, created_at, updated_at
           ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            new_id, c["session_id"], int(max_row["r"]) + 1, f"{c['hook_title']} (Salinan)", c.get("reason") or "",
            int(c.get("score_total") or 50), int(c.get("score_hook") or 50), int(c.get("score_flow") or 50), int(c.get("score_value") or 50),
            c["start_s"], c["end_s"], c["format"], c["resolution"], c["face_tracking"],
            c["gaming_split"], c["subtitle_on"], c["caption_style_id"], c.get("caption_overrides") or "{}",
            "pending", c.get("review_status") or "pending", c.get("format_options") or "{}",
            c.get("title_overlay") or 0, c.get("gaming_crop") or "{}", c.get("hook_clip_on") or 0,
            c.get("peak_s"), c.get("heat_score") or 0, c.get("segments") or "[]",
            c.get("speed_rate"), c.get("preserve_pitch", 1), c.get("pitch_shift_semitones", 0.0),
            c.get("frame_config") or "{}", c.get("video_adjust") or "{}", int(max_row["o"]) + 1, t, t,
        ),
    )
    return {"ok": True, "clip": db.one("SELECT * FROM clips WHERE id=?", (new_id,))}


@router.delete("/clips/{cid}")
def delete_clip_api(cid: str):
    c = db.one("SELECT id FROM clips WHERE id=?", (cid,))
    if not c:
        raise HTTPException(404, "Klip tidak ditemukan.")
    db.exec_("DELETE FROM clips WHERE id=?", (cid,))
    return {"ok": True}


class MergeClipsIn(BaseModel):
    clip_ids: list[str]
    title: str | None = None


@router.post("/sessions/{sid}/clips/merge")
def merge_clips_api(sid: str, body: MergeClipsIn):
    if len(body.clip_ids) < 2:
        raise HTTPException(400, "Pilih minimal 2 klip untuk digabungkan.")
    clips = []
    for cid in body.clip_ids:
        c = db.one("SELECT * FROM clips WHERE id=? AND session_id=?", (cid, sid))
        if not c:
            raise HTTPException(404, f"Klip {cid} tidak ditemukan di sesi ini.")
        clips.append(c)
    base = clips[0]
    segs = []
    for c in clips:
        raw_s = json.loads(c.get("segments") or "[]")
        if raw_s:
            for item in raw_s:
                if isinstance(item, dict) and "s" in item and "e" in item:
                    segs.append({"s": float(item["s"]), "e": float(item["e"])})
                elif isinstance(item, (list, tuple)) and len(item) >= 2:
                    segs.append({"s": float(item[0]), "e": float(item[1])})
        else:
            segs.append({"s": float(c["start_s"]), "e": float(c["end_s"])})

    min_s = min(x["s"] for x in segs)
    max_e = max(x["e"] for x in segs)
    max_row = db.one("SELECT COALESCE(MAX(rank), 0) AS r, COALESCE(MAX(sort_order), 0) AS o FROM clips WHERE session_id=?", (sid,))
    new_id = db.new_id()
    t = db.now()
    title = (body.title or f"Gabungan ({len(clips)} klip)").strip()
    db.exec_(
        """INSERT INTO clips(
             id, session_id, rank, hook_title, reason, score_total, score_hook, score_flow, score_value, start_s, end_s,
             format, resolution, face_tracking, gaming_split, subtitle_on, caption_style_id,
             caption_overrides, status, review_status, format_options, title_overlay, gaming_crop,
             hook_clip_on, peak_s, heat_score, segments, speed_rate, preserve_pitch, pitch_shift_semitones,
             frame_config, video_adjust, sort_order, created_at, updated_at
           ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            new_id, sid, int(max_row["r"]) + 1, title, "Gabungan manual di Clip Editor",
            int(base.get("score_total") or 70), int(base.get("score_hook") or 70), int(base.get("score_flow") or 70), int(base.get("score_value") or 70),
            min_s, max_e, base["format"], base["resolution"], base["face_tracking"],
            base["gaming_split"], base["subtitle_on"], base["caption_style_id"], base.get("caption_overrides") or "{}",
            "pending", base.get("review_status") or "pending", base.get("format_options") or "{}",
            base.get("title_overlay") or 0, base.get("gaming_crop") or "{}", 0, None,
            base.get("heat_score") or 0, json.dumps(segs),
            base.get("speed_rate"), base.get("preserve_pitch", 1), base.get("pitch_shift_semitones", 0.0),
            base.get("frame_config") or "{}", base.get("video_adjust") or "{}", int(max_row["o"]) + 1, t, t,
        ),
    )
    return {"ok": True, "clip": db.one("SELECT * FROM clips WHERE id=?", (new_id,))}


class ReorderClipsIn(BaseModel):
    clip_ids: list[str]


@router.post("/sessions/{sid}/clips/reorder")
def reorder_clips_api(sid: str, body: ReorderClipsIn):
    if not db.one("SELECT id FROM sessions WHERE id=?", (sid,)):
        raise HTTPException(404, "Sesi tidak ditemukan.")
    for idx, cid in enumerate(body.clip_ids, start=1):
        db.exec_("UPDATE clips SET sort_order=?, updated_at=? WHERE id=? AND session_id=?", (idx, db.now(), cid, sid))
    clips = db.all_("SELECT id, rank, sort_order, hook_title FROM clips WHERE session_id=? ORDER BY sort_order ASC, rank ASC", (sid,))
    return {"ok": True, "clips": clips}


class ExportSequenceIn(BaseModel):
    clip_ids: list[str]
    title: str = "DEATH_Clips_Sequence"


@router.post("/sessions/{sid}/export-sequence")
def export_sequence_api(sid: str, body: ExportSequenceIn):
    s = db.one("SELECT * FROM sessions WHERE id=?", (sid,))
    if not s or not s.get("source_path") or not Path(s["source_path"]).is_file():
        raise HTTPException(404, "Sesi atau video sumber tidak ditemukan.")
    if not body.clip_ids:
        raise HTTPException(400, "Pilih minimal 1 klip untuk diekspor.")

    clips = []
    for cid in body.clip_ids:
        c = db.one("SELECT * FROM clips WHERE id=? AND session_id=?", (cid, sid))
        if not c:
            raise HTTPException(404, f"Klip {cid} tidak ditemukan.")
        if c.get("review_status") != "approved":
            raise HTTPException(409, f"Klip '{c.get('hook_title')}' belum disetujui (review gate).")
        clips.append(c)

    proj = db.one("SELECT * FROM projects WHERE id=?", (s["project_id"],)) if s.get("project_id") else None
    settings = db.get_settings()
    src = Path(s["source_path"])
    work = pipeline.work_dir(sid, s["output_dir"]) / "sequence_work"
    work.mkdir(parents=True, exist_ok=True)
    tr_row = db.one("SELECT words FROM transcripts WHERE session_id=?", (sid,))
    words = json.loads((tr_row or {}).get("words") or "[]")
    job = Job()

    part_paths: list[Path] = []
    target_w, target_h = 1080, 1920
    for idx, c in enumerate(clips):
        spd = speed_mod.resolve_clip_speed(c, project=proj, settings=settings)
        part_out = work / f"seq_{idx:02d}_{c['id'][:8]}.mp4"
        render_clip(
            src, s["width"], s["height"], c, words, part_out, work, job,
            style=styles.get(c["caption_style_id"]),
            analysis=None,
            watermark=pipeline.watermark_settings(),
            source_dur=s.get("duration_s"),
            speed_info=spd,
        )
        part_paths.append(part_out)
        if idx == 0:
            from render import out_size
            va = frame_studio.normalize_video_adjust(c.get("video_adjust"))
            target_w, target_h = frame_studio.resolve_output_dimensions(c["format"], c["resolution"], va, out_size)

    res_dir = Path(s["output_dir"])
    res_dir.mkdir(parents=True, exist_ok=True)
    final_out = res_dir / f"{pipeline.safe_name(body.title, 60)}.mp4"
    render_sequence(part_paths, final_out, work, job, W=target_w, H=target_h)
    return {"ok": True, "output_path": str(final_out), "clip_count": len(clips)}


# ---------- Phase 6: Reviewable Silence Removal & Render Queue ----------

class DetectSilenceIn(BaseModel):
    noise_db: float = Field(default=-35.0, ge=-60.0, le=-10.0)
    min_silence_s: float = Field(default=0.6, ge=0.15, le=5.0)
    padding_s: float = Field(default=0.08, ge=0.0, le=0.3)


@router.post("/clips/{cid}/detect-silence")
def detect_silence_api(cid: str, body: DetectSilenceIn):
    c = db.one("SELECT * FROM clips WHERE id=?", (cid,))
    if not c:
        raise HTTPException(404, "Klip tidak ditemukan.")
    s = db.one("SELECT source_path FROM sessions WHERE id=?", (c["session_id"],))
    if not s or not s.get("source_path") or not Path(s["source_path"]).is_file():
        raise HTTPException(404, "Video sumber tidak ditemukan.")
    try:
        return silence_mod.detect_clip_silences(
            Path(s["source_path"]), c["start_s"], c["end_s"],
            noise_db=body.noise_db, min_silence_s=body.min_silence_s, padding_s=body.padding_s,
        )
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(422, f"Deteksi hening gagal: {exc}") from exc


class ApplySilenceIn(BaseModel):
    remove_intervals: list[dict[str, float]]


@router.post("/clips/{cid}/apply-silence-removal")
def apply_silence_removal_api(cid: str, body: ApplySilenceIn):
    c = db.one("SELECT * FROM clips WHERE id=?", (cid,))
    if not c:
        raise HTTPException(404, "Klip tidak ditemukan.")
    try:
        keep = silence_mod.compute_keep_segments(c["start_s"], c["end_s"], body.remove_intervals)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    seg_dicts = [{"s": a, "e": b} for a, b in keep]
    db.update("clips", cid, {"segments": json.dumps(seg_dicts)})
    return {"ok": True, "segments": seg_dicts, "clip": db.one("SELECT * FROM clips WHERE id=?", (cid,))}


@router.get("/render-queue")
def get_render_queue_api():
    return {"items": render_queue.list_queue()}


class RenderQueueBatchIn(BaseModel):
    clip_ids: list[str]


@router.post("/render-queue/batch")
def enqueue_render_batch_api(body: RenderQueueBatchIn):
    if not body.clip_ids:
        raise HTTPException(400, "Pilih minimal 1 klip.")
    return render_queue.enqueue_batch(body.clip_ids)


@router.post("/render-queue/{qid}/retry")
def retry_render_queue_api(qid: str):
    try:
        return {"ok": True, "item": render_queue.retry_item(qid)}
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.delete("/render-queue/{qid}")
def delete_render_queue_api(qid: str):
    try:
        render_queue.delete_item(qid)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"ok": True}
