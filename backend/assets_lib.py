"""Local-first Asset Library & Combined Style Preset Manager for DEATH Clips.

Stores reusable assets (frame presets, caption presets, typography presets,
lower thirds, headline graphics, quote graphics, category tags, local background
images, imported fonts, animation presets) and combined style presets
(e.g. 'DEATH Editorial 01') inside SQLite + %APPDATA%\\Klipku\\assets\\.
"""
from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

import chroma_key
import db
from config import DATA, ENGINE
from frame_studio import FRAME_PRESETS


def _resolve_repo_assets() -> Path:
    for cand in (ENGINE / "assets", Path(__file__).resolve().parents[1] / "assets", Path(__file__).resolve().parents[2] / "assets"):
        if (cand / "metadata" / "inventory.json").is_file() or (cand / "processed" / "transparent").is_dir():
            return cand
    return Path(__file__).resolve().parents[1] / "assets"


REPO_ASSETS = _resolve_repo_assets()

ASSET_CATEGORIES = (
    "frame_preset",
    "caption_preset",
    "typography_preset",
    "lower_third",
    "headline_graphic",
    "quote_graphic",
    "category_tag",
    "background_image",
    "font",
    "animation_preset",
)

ALLOWED_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp"}


def assets_dir() -> Path:
    d = DATA / "assets"
    d.mkdir(parents=True, exist_ok=True)
    return d


BUILTIN_ASSETS = [
    ("builtin-frame-obsidian", "Obsidian Editorial Frame", "frame_preset", FRAME_PRESETS["obsidian-editorial"]),
    ("builtin-frame-bloodline", "Bloodline Double Frame", "frame_preset", FRAME_PRESETS["bloodline-border"]),
    ("builtin-frame-minimal", "Minimal Bone Blur Frame", "frame_preset", FRAME_PRESETS["minimal-bone"]),
    ("builtin-frame-cinema", "Cinema Matte Frame", "frame_preset", FRAME_PRESETS["cinema-matte"]),
    ("builtin-typo-editorial", "Editorial Bone Serif", "typography_preset", {
        "font_family": "Poppins ExtraBold", "font_size": 76, "color": "#E8E3D8",
        "highlight_color": "#8F2028", "outline_color": "#090909", "outline_px": 5, "letter_spacing": 1.0,
    }),
    ("builtin-typo-stark", "Stark White Impact", "typography_preset", {
        "font_family": "Anton Regular", "font_size": 86, "color": "#FFFFFF",
        "highlight_color": "#FFD400", "outline_color": "#000000", "outline_px": 6, "letter_spacing": 0.5,
    }),
    ("builtin-lt-editorial", "Editorial Lower Third", "lower_third", {
        "label": "SPEAKER NAME", "sublabel": "DEATH CLIPS EDITION", "bg_color": "#090909",
        "accent_color": "#8F2028", "text_color": "#E8E3D8", "position_y": 0.84,
    }),
    ("builtin-headline-bone", "Bone Headline Banner", "headline_graphic", {
        "color": "#090909", "bg_color": "#E8E3D8", "box": True, "font_size": 74, "position_y": 0.10,
    }),
    ("builtin-headline-blood", "Bloodline Headline", "headline_graphic", {
        "color": "#E8E3D8", "bg_color": "#8F2028", "box": True, "font_size": 76, "position_y": 0.10,
    }),
    ("builtin-quote-stark", "Stark Quote Card", "quote_graphic", {
        "color": "#E8E3D8", "bg_color": "#131313", "border_color": "#8F2028", "font_size": 68, "position_y": 0.14,
    }),
    ("builtin-tag-podcast", "PODCAST CUT", "category_tag", {"text": "PODCAST", "color": "#E8E3D8", "bg_color": "#8F2028"}),
    ("builtin-tag-insight", "KEY INSIGHT", "category_tag", {"text": "INSIGHT", "color": "#090909", "bg_color": "#E8E3D8"}),
    ("builtin-anim-fade", "Fade Editorial", "animation_preset", {"animation": "fade"}),
    ("builtin-anim-pop", "Pop Punch", "animation_preset", {"animation": "pop"}),
    ("builtin-anim-slide", "Slide Up", "animation_preset", {"animation": "slide"}),
    ("builtin-anim-scale", "Scale In", "animation_preset", {"animation": "scale"}),
    ("builtin-anim-reveal", "Word Reveal", "animation_preset", {"animation": "word_reveal"}),
]

BUILTIN_STYLE_PRESETS = [
    {
        "id": "preset-death-editorial-01",
        "name": "DEATH Editorial 01",
        "description": "Obsidian frame, Bone White captions with Blood Red highlight, subtle fade.",
        "frame_config": FRAME_PRESETS["obsidian-editorial"],
        "caption_style_id": "builtin-putih-bersih",
        "caption_fx": {
            "color": "#E8E3D8",
            "highlight_color": "#8F2028",
            "outline_color": "#090909",
            "outline_px": 5,
            "font_size": 76,
            "position_y": 0.80,
            "alignment": "center",
            "animation": "fade",
            "highlight_mode": "word",
            "letter_spacing": 0.8,
        },
        "video_adjust": {"aspect_ratio": "9:16", "fit_mode": "auto", "zoom": 1.0, "background_mode": "solid", "background_color": "#090909"},
        "animation_preset": "fade",
    },
    {
        "id": "preset-death-bloodline-02",
        "name": "DEATH Bloodline 02",
        "description": "Double Blood Red border, bold pop word-by-word captions, high contrast.",
        "frame_config": FRAME_PRESETS["bloodline-border"],
        "caption_style_id": "builtin-kotak-hitam",
        "caption_fx": {
            "color": "#E8E3D8",
            "highlight_color": "#8F2028",
            "outline_color": "#090909",
            "box": True,
            "bg_opacity": 0.90,
            "font_size": 80,
            "position_y": 0.78,
            "alignment": "center",
            "animation": "pop",
            "highlight_mode": "word",
        },
        "video_adjust": {"aspect_ratio": "9:16", "fit_mode": "auto", "zoom": 1.0, "background_mode": "solid", "background_color": "#090909"},
        "animation_preset": "pop",
    },
    {
        "id": "preset-death-minimal-03",
        "name": "DEATH Minimal 03",
        "description": "Hairline Bone border over blurred video background with clean word reveal.",
        "frame_config": FRAME_PRESETS["minimal-bone"],
        "caption_style_id": "builtin-putih-bersih",
        "caption_fx": {
            "color": "#FFFFFF",
            "highlight_color": "#E8E3D8",
            "outline_color": "#090909",
            "outline_px": 4,
            "font_size": 74,
            "position_y": 0.76,
            "alignment": "center",
            "animation": "word_reveal",
            "highlight_mode": "word",
        },
        "video_adjust": {"aspect_ratio": "9:16", "fit_mode": "auto", "zoom": 1.0, "background_mode": "blur", "background_color": "#090909"},
        "animation_preset": "word_reveal",
    },
]


def ensure_seeded():
    """Idempotently seed built-in DEATH Clips assets, processed transparent graphics, and combined style presets."""
    t = db.now()
    for aid, name, cat, payload in BUILTIN_ASSETS:
        db.exec_(
            "INSERT OR IGNORE INTO assets(id, name, category, payload_json, file_path, is_builtin, is_favorite, created_at, updated_at) "
            "VALUES(?,?,?,?,NULL,1,0,?,?)",
            (aid, name, cat, json.dumps(payload), t, t),
        )
    # Seed processed transparent DEATH Clips editorial graphics from assets/metadata/inventory.json
    inv_path = REPO_ASSETS / "metadata" / "inventory.json"
    if inv_path.is_file():
        try:
            inv = json.loads(inv_path.read_text(encoding="utf-8"))
            def _rel_asset(p_str: str) -> Path:
                rel = p_str.replace("\\", "/")
                if rel.startswith("assets/"):
                    rel = rel[len("assets/"):]
                return (REPO_ASSETS / rel).resolve()
            for item in inv:
                proc_abs = _rel_asset(item["processed_asset_path"])
                orig_abs = _rel_asset(item["original_asset_path"])
                prevs_abs = {k: str(_rel_asset(v)) for k, v in (item.get("previews") or {}).items()}
                meta_payload = {
                    "original_filename": item["original_filename"],
                    "processed_filename": item["processed_filename"],
                    "detected_background": item["detected_background"],
                    "processing_type": item["processing_type"],
                    "has_alpha": bool(item.get("has_alpha")),
                    "processing_status": item["processing_status"],
                    "original_asset_path": str(orig_abs),
                    "processed_asset_path": str(proc_abs),
                    "previews": prevs_abs,
                    "validation": item.get("validation") or {},
                }
                db.exec_(
                    "INSERT OR IGNORE INTO assets(id, name, category, payload_json, file_path, is_builtin, is_favorite, created_at, updated_at) "
                    "VALUES(?,?,?,?,?,1,1,?,?)",
                    (item["asset_id"], item["name"], item["asset_category"], json.dumps(meta_payload), str(proc_abs), t, t),
                )
        except Exception:  # noqa: BLE001
            pass
    for sp in BUILTIN_STYLE_PRESETS:
        db.exec_(
            "INSERT OR IGNORE INTO style_presets(id, name, description, frame_config, caption_style_id, caption_fx, video_adjust, animation_preset, is_builtin, is_favorite, created_at, updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,1,0,?,?)",
            (
                sp["id"], sp["name"], sp["description"],
                json.dumps(sp["frame_config"]), sp["caption_style_id"],
                json.dumps(sp["caption_fx"]), json.dumps(sp["video_adjust"]),
                sp["animation_preset"], t, t,
            ),
        )


def list_assets(category: str | None = None, favorites_only: bool = False) -> list[dict]:
    ensure_seeded()
    sql = "SELECT * FROM assets WHERE 1=1"
    args: list = []
    if category and category != "all":
        sql += " AND category=?"
        args.append(category)
    if favorites_only:
        sql += " AND is_favorite=1"
    sql += " ORDER BY is_favorite DESC, is_builtin DESC, created_at DESC"
    rows = db.all_(sql, tuple(args))
    out = []
    for r in rows:
        fp = r.get("file_path")
        missing = bool(fp and not Path(fp).is_file())
        out.append({
            **r,
            "payload": json.loads(r.get("payload_json") or "{}"),
            "is_builtin": bool(r.get("is_builtin")),
            "is_favorite": bool(r.get("is_favorite")),
            "missing": missing,
        })
    return out


def create_asset(name: str, category: str, payload: dict | None = None, file_path: str | None = None) -> dict:
    if category not in ASSET_CATEGORIES:
        raise ValueError(f"Kategori aset tidak valid: {category}")
    nm = (name or "").strip()
    if not nm:
        raise ValueError("Nama aset wajib diisi.")
    aid = db.new_id()
    t = db.now()
    db.exec_(
        "INSERT INTO assets(id, name, category, payload_json, file_path, is_builtin, is_favorite, created_at, updated_at) "
        "VALUES(?,?,?,?,?,0,0,?,?)",
        (aid, nm, category, json.dumps(payload or {}), file_path, t, t),
    )
    row = db.one("SELECT * FROM assets WHERE id=?", (aid,))
    return {**row, "payload": json.loads(row["payload_json"]), "is_builtin": False, "is_favorite": False, "missing": bool(file_path and not Path(file_path).is_file())}


def upload_background_image(filename: str, data: bytes, name: str | None = None) -> dict:
    safe_name = re.sub(r"[^A-Za-z0-9._ -]", "_", Path(filename).name).strip()
    ext = Path(safe_name).suffix.lower()
    if ext not in ALLOWED_IMAGE_EXTS:
        raise ValueError("Format gambar harus PNG, JPG, atau WEBP.")
    if not data or len(data) < 32:
        raise ValueError("File gambar kosong.")
    if len(data) > 25 * 1024 * 1024:
        raise ValueError("Ukuran gambar melebihi batas 25 MB.")
    aid = db.new_id()
    dest = assets_dir() / f"bg_{aid[:8]}_{safe_name}"
    dest.write_bytes(data)
    label = (name or Path(safe_name).stem).strip() or safe_name
    t = db.now()
    db.exec_(
        "INSERT INTO assets(id, name, category, payload_json, file_path, is_builtin, is_favorite, created_at, updated_at) "
        "VALUES(?,?, 'background_image', ?, ?, 0, 0, ?, ?)",
        (aid, label, json.dumps({"file_name": dest.name}), str(dest.resolve()), t, t),
    )
    row = db.one("SELECT * FROM assets WHERE id=?", (aid,))
    return {**row, "payload": json.loads(row["payload_json"]), "is_builtin": False, "is_favorite": False, "missing": False}


def upload_graphic_asset(filename: str, data: bytes, category: str = "headline_graphic", name: str | None = None) -> dict:
    """Upload a graphic asset, classify its background, auto-process green-screen to RGBA PNG, and preserve original."""
    if category not in ASSET_CATEGORIES:
        category = "headline_graphic"
    safe_name = re.sub(r"[^A-Za-z0-9._ -]", "_", Path(filename).name).strip()
    ext = Path(safe_name).suffix.lower()
    if ext not in ALLOWED_IMAGE_EXTS:
        raise ValueError("Format gambar harus PNG, JPG, atau WEBP.")
    if not data or len(data) < 32:
        raise ValueError("File gambar kosong.")
    if len(data) > 25 * 1024 * 1024:
        raise ValueError("Ukuran gambar melebihi batas 25 MB.")

    aid = db.new_id()
    base = assets_dir()
    orig_dir = base / "originals" / "uploaded"
    proc_dir = base / "processed" / "transparent"
    prev_dir = base / "previews"
    for d in (orig_dir, proc_dir, prev_dir):
        d.mkdir(parents=True, exist_ok=True)

    stem = f"{aid[:8]}_{Path(safe_name).stem}"
    orig_path = orig_dir / f"{stem}{ext}"
    orig_path.write_bytes(data)

    cls = chroma_key.classify_asset(orig_path)
    classification = cls["classification"]
    previews: dict = {}
    validation: dict = {}

    if classification == "green_screen":
        proc_path = proc_dir / f"{stem}_transparent.png"
        res = chroma_key.remove_green_screen(orig_path, proc_path)
        previews = chroma_key.generate_validation_previews(proc_path, prev_dir, stem)
        validation = res
        proc_type = "opencv_chroma_key_spill_suppression"
        proc_status = "processed" if res["valid"] else "manual_review"
        has_alpha = bool(res["has_alpha"])
        prod_path = proc_path if res["valid"] else orig_path
    elif classification == "already_transparent":
        proc_path = proc_dir / f"{stem}.png"
        shutil.copy2(orig_path, proc_path)
        validation = chroma_key.validate_transparency(proc_path)
        previews = chroma_key.generate_validation_previews(proc_path, prev_dir, stem)
        proc_type = "passthrough_already_transparent"
        proc_status = "already_transparent"
        has_alpha = True
        prod_path = proc_path
    else:
        proc_path = orig_path
        proc_type = "none"
        proc_status = "manual_review" if classification == "manual_review" else "ready_opaque"
        has_alpha = bool(cls["has_alpha"])
        prod_path = orig_path

    meta_payload = {
        "original_filename": safe_name,
        "processed_filename": prod_path.name,
        "detected_background": classification,
        "processing_type": proc_type,
        "has_alpha": has_alpha,
        "processing_status": proc_status,
        "original_asset_path": str(orig_path.resolve()),
        "processed_asset_path": str(prod_path.resolve()),
        "previews": previews,
        "validation": validation,
    }
    label = (name or Path(safe_name).stem).strip() or safe_name
    t = db.now()
    db.exec_(
        "INSERT INTO assets(id, name, category, payload_json, file_path, is_builtin, is_favorite, created_at, updated_at) "
        "VALUES(?,?,?,?,?,0,0,?,?)",
        (aid, label, category, json.dumps(meta_payload), str(prod_path.resolve()), t, t),
    )
    row = db.one("SELECT * FROM assets WHERE id=?", (aid,))
    return {**row, "payload": meta_payload, "is_builtin": False, "is_favorite": False, "missing": False}


def reprocess_chroma_asset(
    asset_id: str,
    *,
    key_color: str | None = None,
    tolerance: float = 0.28,
    edge_softness: float = 1.2,
    spill_suppression: float = 0.92,
) -> dict:
    """Manually re-run chroma-key removal from the preserved original file with custom parameters."""
    row = db.one("SELECT * FROM assets WHERE id=?", (asset_id,))
    if not row:
        raise LookupError("Aset tidak ditemukan.")
    payload = json.loads(row.get("payload_json") or "{}")
    orig_fp = payload.get("original_asset_path") or row.get("file_path")
    if not orig_fp or not Path(orig_fp).is_file():
        raise FileNotFoundError("File asli aset tidak ditemukan untuk diproses ulang.")

    base = assets_dir()
    proc_dir = base / "processed" / "transparent"
    prev_dir = base / "previews"
    proc_dir.mkdir(parents=True, exist_ok=True)
    prev_dir.mkdir(parents=True, exist_ok=True)

    stem = f"{asset_id[:8]}_{Path(orig_fp).stem}"
    proc_path = proc_dir / f"{stem}_transparent.png"
    res = chroma_key.remove_green_screen(
        orig_fp, proc_path,
        key_color=key_color, tolerance=tolerance, edge_softness=edge_softness, spill_suppression=spill_suppression,
    )
    previews = chroma_key.generate_validation_previews(proc_path, prev_dir, stem)

    payload.update({
        "processed_filename": proc_path.name,
        "processing_type": "opencv_chroma_key_manual_refined",
        "has_alpha": bool(res["has_alpha"]),
        "processing_status": "processed" if res["valid"] else "manual_review",
        "processed_asset_path": str(proc_path.resolve()),
        "previews": previews,
        "validation": res,
    })
    db.update("assets", asset_id, {"payload_json": json.dumps(payload), "file_path": str(proc_path.resolve())})
    updated = db.one("SELECT * FROM assets WHERE id=?", (asset_id,))
    return {**updated, "payload": payload, "is_builtin": bool(updated["is_builtin"]), "is_favorite": bool(updated["is_favorite"]), "missing": False}


def toggle_asset_favorite(asset_id: str, favorite: bool) -> dict:
    row = db.one("SELECT id FROM assets WHERE id=?", (asset_id,))
    if not row:
        raise LookupError("Aset tidak ditemukan.")
    db.update("assets", asset_id, {"is_favorite": 1 if favorite else 0})
    return {"id": asset_id, "is_favorite": bool(favorite)}


def delete_asset(asset_id: str):
    row = db.one("SELECT * FROM assets WHERE id=?", (asset_id,))
    if not row:
        raise LookupError("Aset tidak ditemukan.")
    if row["is_builtin"]:
        raise ValueError("Aset bawaan DEATH Clips tidak dapat dihapus.")
    db.exec_("DELETE FROM assets WHERE id=?", (asset_id,))


def list_style_presets() -> list[dict]:
    ensure_seeded()
    rows = db.all_("SELECT * FROM style_presets ORDER BY is_favorite DESC, is_builtin DESC, created_at DESC")
    return [
        {
            **r,
            "frame_config": json.loads(r.get("frame_config") or "{}"),
            "caption_fx": json.loads(r.get("caption_fx") or "{}"),
            "video_adjust": json.loads(r.get("video_adjust") or "{}"),
            "is_builtin": bool(r.get("is_builtin")),
            "is_favorite": bool(r.get("is_favorite")),
        }
        for r in rows
    ]


def create_style_preset(name: str, description: str = "", frame_config: dict | None = None,
                        caption_style_id: str | None = None, caption_fx: dict | None = None,
                        video_adjust: dict | None = None, animation_preset: str = "none") -> dict:
    nm = (name or "").strip()
    if not nm:
        raise ValueError("Nama preset wajib diisi.")
    pid = db.new_id()
    t = db.now()
    db.exec_(
        "INSERT INTO style_presets(id, name, description, frame_config, caption_style_id, caption_fx, video_adjust, animation_preset, is_builtin, is_favorite, created_at, updated_at) "
        "VALUES(?,?,?,?,?,?,?,?,0,0,?,?)",
        (
            pid, nm, (description or "").strip(),
            json.dumps(frame_config or {}), caption_style_id,
            json.dumps(caption_fx or {}), json.dumps(video_adjust or {}),
            str(animation_preset or "none"), t, t,
        ),
    )
    r = db.one("SELECT * FROM style_presets WHERE id=?", (pid,))
    return {
        **r,
        "frame_config": json.loads(r["frame_config"]),
        "caption_fx": json.loads(r["caption_fx"]),
        "video_adjust": json.loads(r["video_adjust"]),
        "is_builtin": False,
        "is_favorite": False,
    }


def delete_style_preset(preset_id: str):
    row = db.one("SELECT * FROM style_presets WHERE id=?", (preset_id,))
    if not row:
        raise LookupError("Style preset tidak ditemukan.")
    if row["is_builtin"]:
        raise ValueError("Style preset bawaan DEATH Clips tidak dapat dihapus.")
    db.exec_("DELETE FROM style_presets WHERE id=?", (preset_id,))
