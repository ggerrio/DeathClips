"""Reusable Workflow Templates combining analysis, editing, subtitle, and export settings (Workstream 8A).

Built-in templates: General, Podcast, Gaming, Interview.
Interview uses existing `podcast` scoring weights with longer conversational duration (60-90s)
and dual-face vertical framing defaults, preserving legacy content_profile CHECK constraints.
"""
import json

import db
import export_presets

DEFAULT_ID = "builtin-wf-general"

VALID_PROFILES = ("general", "podcast", "gaming")
VALID_DURATIONS = ("30", "60", "90", "30-60", "60-90")

BUILTIN = [
    {
        "id": "builtin-wf-general",
        "name": "General",
        "description": "Alur seimbang untuk video umum: profil General, klip 30–60 dtk, Vertical Shorts 1080p.",
        "content_profile": "general",
        "clip_count": 5,
        "clip_duration": "30-60",
        "export_preset_id": "builtin-shorts-1080p",
        "caption_style_id": "builtin-tegas-kuning",
        "caption_fx": {"shadow_px": 2, "animation": "none", "alignment": "center", "highlight_mode": "word"},
    },
    {
        "id": "builtin-wf-podcast",
        "name": "Podcast",
        "description": "Fokus ucapan lengkap & hook percakapan: profil Podcast, klip 30–60 dtk, teks jelas.",
        "content_profile": "podcast",
        "clip_count": 5,
        "clip_duration": "30-60",
        "export_preset_id": "builtin-shorts-1080p",
        "caption_style_id": "builtin-putih-bersih",
        "caption_fx": {"shadow_px": 2, "animation": "fade", "alignment": "center", "highlight_mode": "word"},
    },
    {
        "id": "builtin-wf-gaming",
        "name": "Gaming",
        "description": "Fokus momen aksi & reaksi: profil Gaming, klip 30 dtk, Gaming Vertical 1080p.",
        "content_profile": "gaming",
        "clip_count": 6,
        "clip_duration": "30",
        "export_preset_id": "builtin-gaming-1080p",
        "caption_style_id": "builtin-anton-hijau",
        "caption_fx": {"shadow_px": 3, "animation": "pop", "alignment": "center", "highlight_mode": "word"},
    },
    {
        "id": "builtin-wf-interview",
        "name": "Interview",
        "description": "Format tanya-jawab dua pembicara: bobot Podcast, durasi 60–90 dtk, Face 9:16 1080p.",
        "content_profile": "podcast",
        "clip_count": 5,
        "clip_duration": "60-90",
        "export_preset_id": "builtin-shorts-1080p",
        "caption_style_id": "builtin-kotak-hitam",
        "caption_fx": {"shadow_px": 0, "animation": "none", "alignment": "center", "highlight_mode": "word"},
    },
]

FIELDS = [
    "name", "description", "content_profile", "clip_count", "clip_duration",
    "export_preset_id", "caption_style_id", "caption_fx",
]


def _normalize_row(row: dict | None) -> dict | None:
    if not row:
        return None
    out = dict(row)
    try:
        out["caption_fx"] = json.loads(out.get("caption_fx") or "{}")
    except ValueError:
        out["caption_fx"] = {}
    return out


def seed():
    """Seed/refresh built-in workflow templates without touching user-created templates."""
    for t in BUILTIN:
        cols = ["id", *FIELDS, "builtin", "created_at", "updated_at"]
        vals = [
            t["id"], t["name"], t["description"], t["content_profile"],
            int(t["clip_count"]), t["clip_duration"], t["export_preset_id"],
            t["caption_style_id"], json.dumps(t["caption_fx"]),
            1, db.now(), db.now(),
        ]
        db.exec_(
            f"INSERT INTO workflow_templates({', '.join(cols)}) VALUES({', '.join('?' * len(cols))}) "
            "ON CONFLICT(id) DO UPDATE SET " + ", ".join(f"{f}=excluded.{f}" for f in FIELDS),
            vals,
        )


def all_() -> list[dict]:
    rows = db.all_("SELECT * FROM workflow_templates ORDER BY builtin DESC, created_at ASC")
    return [_normalize_row(r) for r in rows]


def get(template_id: str | None) -> dict | None:
    if not template_id:
        return None
    return _normalize_row(db.one("SELECT * FROM workflow_templates WHERE id=?", (template_id,)))


def _clean_caption_fx(raw) -> dict:
    if not isinstance(raw, dict):
        return {"shadow_px": 2, "animation": "none", "alignment": "center", "highlight_mode": "word"}
    sh = raw.get("shadow_px", 2)
    sh = max(0, min(10, int(sh))) if sh is not None else 2
    anim = str(raw.get("animation") or "none").lower()
    if anim not in ("none", "pop", "fade"):
        raise ValueError(f"Animasi caption tidak valid: {anim}")
    align = str(raw.get("alignment") or "center").lower()
    if align not in ("left", "center", "right"):
        raise ValueError(f"Perataan caption tidak valid: {align}")
    hm = str(raw.get("highlight_mode") or "word").lower()
    if hm not in ("word", "phrase", "none"):
        raise ValueError(f"Mode sorotan caption tidak valid: {hm}")
    return {"shadow_px": sh, "animation": anim, "alignment": align, "highlight_mode": hm}


def validate_data(d: dict) -> dict:
    name = str(d.get("name") or "").strip()
    if not name or len(name) > 80:
        raise ValueError("Nama template alur kerja harus 1–80 karakter")
    desc = str(d.get("description") or "").strip()[:240]
    prof = str(d.get("content_profile") or "general")
    if prof not in VALID_PROFILES:
        raise ValueError(f"Profil konten tidak didukung: {prof}")
    cnt = int(d.get("clip_count", 5))
    if not (1 <= cnt <= 10):
        raise ValueError("clip_count harus antara 1 dan 10")
    dur = str(d.get("clip_duration") or "30-60")
    if dur not in VALID_DURATIONS:
        raise ValueError(f"clip_duration tidak didukung: {dur}")
    epid = d.get("export_preset_id") or None
    if epid and not export_presets.get(epid):
        raise ValueError("Preset ekspor tidak ditemukan")
    csid = d.get("caption_style_id") or None
    if csid and not db.one("SELECT id FROM caption_styles WHERE id=?", (csid,)):
        raise ValueError("Preset subtitle tidak ditemukan")
    fx = _clean_caption_fx(d.get("caption_fx"))
    return {
        "name": name,
        "description": desc,
        "content_profile": prof,
        "clip_count": cnt,
        "clip_duration": dur,
        "export_preset_id": epid,
        "caption_style_id": csid,
        "caption_fx": json.dumps(fx),
    }


def _unique_copy_name(base: str) -> str:
    cand = f"{base} (Salinan)"
    i = 2
    while db.one("SELECT id FROM workflow_templates WHERE name=?", (cand,)):
        cand = f"{base} (Salinan {i})"
        i += 1
    return cand[:80]


def create(d: dict) -> dict:
    clean = validate_data(d)
    if db.one("SELECT id FROM workflow_templates WHERE name=?", (clean["name"],)):
        raise ValueError("Nama template sudah dipakai")
    tid = db.new_id()
    cols = ["id", *FIELDS, "builtin", "created_at", "updated_at"]
    vals = [tid, *[clean[f] for f in FIELDS], 0, db.now(), db.now()]
    db.exec_(f"INSERT INTO workflow_templates({', '.join(cols)}) VALUES({', '.join('?' * len(cols))})", vals)
    return get(tid)


def update(template_id: str, d: dict) -> dict:
    cur = get(template_id)
    if not cur:
        raise LookupError("Template tidak ditemukan")
    if cur["builtin"]:
        raise ValueError("Template bawaan tidak bisa diubah langsung; duplikat terlebih dahulu")
    merged = {f: d.get(f, cur[f]) for f in FIELDS}
    clean = validate_data(merged)
    if db.one("SELECT id FROM workflow_templates WHERE name=? AND id!=?", (clean["name"], template_id)):
        raise ValueError("Nama template sudah dipakai")
    db.update("workflow_templates", template_id, clean)
    return get(template_id)


def duplicate(template_id: str, new_name: str | None = None) -> dict:
    cur = get(template_id)
    if not cur:
        raise LookupError("Template tidak ditemukan")
    copy_data = {f: cur[f] for f in FIELDS}
    copy_data["name"] = (new_name or "").strip() or _unique_copy_name(cur["name"])
    return create(copy_data)


def delete(template_id: str):
    cur = get(template_id)
    if not cur:
        raise LookupError("Template tidak ditemukan")
    if cur["builtin"]:
        raise ValueError("Template bawaan tidak bisa dihapus")
    db.exec_("DELETE FROM workflow_templates WHERE id=?", (template_id,))
