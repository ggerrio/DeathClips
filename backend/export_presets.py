"""Reusable export presets backed by SQLite, reusing the existing render.py capabilities."""
import db

DEFAULT_ID = "builtin-shorts-1080p"

VALID_FORMATS = ("face916", "gaming916", "blurbg916", "square", "landscape")
VALID_RESOLUTIONS = ("720p", "1080p", "2k", "4k")

BUILTIN = [
    {
        "id": "builtin-shorts-1080p",
        "name": "Vertical Shorts (1080p)",
        "format": "face916",
        "resolution": "1080p",
        "face_tracking": 1,
        "subtitle_on": 1,
        "caption_style_id": "builtin-tegas-kuning",
        "title_overlay": 0,
        "hook_clip_on": 0,
        "gaming_split": 0.40,
    },
    {
        "id": "builtin-shorts-720p",
        "name": "Vertical Cepat (720p)",
        "format": "face916",
        "resolution": "720p",
        "face_tracking": 1,
        "subtitle_on": 1,
        "caption_style_id": "builtin-putih-bersih",
        "title_overlay": 0,
        "hook_clip_on": 0,
        "gaming_split": 0.40,
    },
    {
        "id": "builtin-gaming-1080p",
        "name": "Gaming Vertical (1080p)",
        "format": "gaming916",
        "resolution": "1080p",
        "face_tracking": 1,
        "subtitle_on": 1,
        "caption_style_id": "builtin-anton-hijau",
        "title_overlay": 0,
        "hook_clip_on": 0,
        "gaming_split": 0.40,
    },
    {
        "id": "builtin-square-1080p",
        "name": "Square Social (1080p)",
        "format": "square",
        "resolution": "1080p",
        "face_tracking": 1,
        "subtitle_on": 1,
        "caption_style_id": "builtin-kotak-hitam",
        "title_overlay": 0,
        "hook_clip_on": 0,
        "gaming_split": 0.40,
    },
    {
        "id": "builtin-landscape-1080p",
        "name": "Landscape HD (1080p)",
        "format": "landscape",
        "resolution": "1080p",
        "face_tracking": 0,
        "subtitle_on": 1,
        "caption_style_id": "builtin-putih-bersih",
        "title_overlay": 0,
        "hook_clip_on": 0,
        "gaming_split": 0.40,
    },
]

FIELDS = [
    "name", "format", "resolution", "face_tracking", "subtitle_on",
    "caption_style_id", "title_overlay", "hook_clip_on", "gaming_split",
]


def seed():
    """Seed/refresh built-in export presets without touching user-created presets."""
    for p in BUILTIN:
        cols = ["id", *FIELDS, "builtin", "created_at", "updated_at"]
        vals = [p["id"], *[p[f] for f in FIELDS], 1, db.now(), db.now()]
        db.exec_(
            f"INSERT INTO export_presets({', '.join(cols)}) VALUES({', '.join('?' * len(cols))}) "
            "ON CONFLICT(id) DO UPDATE SET " + ", ".join(f"{f}=excluded.{f}" for f in FIELDS),
            vals,
        )


def all_() -> list[dict]:
    return db.all_("SELECT * FROM export_presets ORDER BY builtin DESC, created_at ASC")


def get(preset_id: str | None) -> dict | None:
    if not preset_id:
        return None
    return db.one("SELECT * FROM export_presets WHERE id=?", (preset_id,))


def validate_data(d: dict) -> dict:
    name = str(d.get("name") or "").strip()
    if not name or len(name) > 80:
        raise ValueError("Nama preset ekspor harus 1–80 karakter")
    fmt = str(d.get("format") or "face916")
    if fmt not in VALID_FORMATS:
        raise ValueError(f"Format tidak didukung: {fmt}")
    res = str(d.get("resolution") or "1080p")
    if res not in VALID_RESOLUTIONS:
        raise ValueError(f"Resolusi tidak didukung: {res}")
    split = float(d.get("gaming_split", 0.40))
    if not (0.25 <= split <= 0.60):
        raise ValueError("gaming_split harus antara 0.25 dan 0.60")
    csid = d.get("caption_style_id") or None
    if csid and not db.one("SELECT id FROM caption_styles WHERE id=?", (csid,)):
        raise ValueError("Preset subtitle tidak ditemukan")
    return {
        "name": name,
        "format": fmt,
        "resolution": res,
        "face_tracking": 1 if d.get("face_tracking", 1) else 0,
        "subtitle_on": 1 if d.get("subtitle_on", 1) else 0,
        "caption_style_id": csid,
        "title_overlay": 1 if d.get("title_overlay", 0) else 0,
        "hook_clip_on": 1 if d.get("hook_clip_on", 0) else 0,
        "gaming_split": round(split, 2),
    }


def _unique_copy_name(base: str) -> str:
    candidate = f"{base} (Salinan)"
    i = 2
    while db.one("SELECT id FROM export_presets WHERE name=?", (candidate,)):
        candidate = f"{base} (Salinan {i})"
        i += 1
    return candidate[:80]


def create(d: dict) -> dict:
    clean = validate_data(d)
    if db.one("SELECT id FROM export_presets WHERE name=?", (clean["name"],)):
        raise ValueError("Nama preset ekspor sudah dipakai")
    pid = db.new_id()
    cols = ["id", *FIELDS, "builtin", "created_at", "updated_at"]
    vals = [pid, *[clean[f] for f in FIELDS], 0, db.now(), db.now()]
    db.exec_(f"INSERT INTO export_presets({', '.join(cols)}) VALUES({', '.join('?' * len(cols))})", vals)
    return get(pid)


def update(preset_id: str, d: dict) -> dict:
    cur = get(preset_id)
    if not cur:
        raise LookupError("Preset ekspor tidak ditemukan")
    if cur["builtin"]:
        raise ValueError("Preset bawaan tidak bisa diubah langsung; duplikat terlebih dahulu")
    merged = {f: d.get(f, cur[f]) for f in FIELDS}
    clean = validate_data(merged)
    clash = db.one("SELECT id FROM export_presets WHERE name=? AND id!=?", (clean["name"], preset_id))
    if clash:
        raise ValueError("Nama preset ekspor sudah dipakai")
    db.update("export_presets", preset_id, clean)
    return get(preset_id)


def duplicate(preset_id: str, new_name: str | None = None) -> dict:
    cur = get(preset_id)
    if not cur:
        raise LookupError("Preset ekspor tidak ditemukan")
    copy_data = {f: cur[f] for f in FIELDS}
    copy_data["name"] = (new_name or "").strip() or _unique_copy_name(cur["name"])
    return create(copy_data)


def delete(preset_id: str):
    cur = get(preset_id)
    if not cur:
        raise LookupError("Preset ekspor tidak ditemukan")
    if cur["builtin"]:
        raise ValueError("Preset bawaan tidak bisa dihapus")
    db.exec_("DELETE FROM export_presets WHERE id=?", (preset_id,))


def clip_patch_from_preset(preset: dict) -> dict:
    """Map an export preset to valid `clips` table fields (reusing render.py)."""
    patch = {
        "format": preset["format"],
        "resolution": preset["resolution"],
        "face_tracking": preset["face_tracking"],
        "subtitle_on": preset["subtitle_on"],
        "title_overlay": preset["title_overlay"],
        "hook_clip_on": preset["hook_clip_on"],
        "gaming_split": preset["gaming_split"],
    }
    if preset.get("caption_style_id"):
        patch["caption_style_id"] = preset["caption_style_id"]
    return patch
