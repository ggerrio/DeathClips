"""Local Font Manager for DEATH Clips.

Discovers bundled OFL fonts, Windows system fonts, and user-imported fonts
(%APPDATA%\\Klipku\\fonts\\), manages favorites, handles missing-font fallback
gracefully, and stages font files so FFmpeg/libass always renders the exact font.
"""
from __future__ import annotations

import os
import re
import shutil
from pathlib import Path

import db
from config import DATA, FONTS

ALLOWED_EXTS = {".ttf", ".otf"}
FALLBACK_FAMILY = "Poppins ExtraBold"


def user_fonts_dir() -> Path:
    d = DATA / "fonts"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _clean_family_name(path: Path) -> str:
    stem = path.stem
    stem = re.sub(r"[-_]+", " ", stem)
    stem = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", stem)
    return re.sub(r"\s+", " ", stem).strip() or path.stem


def _scan_dir(directory: Path, source: str, limit: int = 200) -> list[dict]:
    if not directory.exists() or not directory.is_dir():
        return []
    out: list[dict] = []
    seen: set[str] = set()
    try:
        entries = sorted(directory.iterdir(), key=lambda p: p.name.lower())
    except OSError:
        return []
    for p in entries:
        if len(out) >= limit:
            break
        if not p.is_file() or p.suffix.lower() not in ALLOWED_EXTS:
            continue
        fam = _clean_family_name(p)
        key = fam.lower()
        if key in seen:
            continue
        seen.add(key)
        out.append({
            "family": fam,
            "file_name": p.name,
            "file_path": str(p.resolve()),
            "source": source,
            "exists": True,
        })
    return out


def list_fonts() -> list[dict]:
    """Return merged list of bundled, imported, and system fonts with favorite flags."""
    fav_rows = db.all_("SELECT family, file_path, is_imported FROM font_favorites")
    fav_set = {r["family"].lower() for r in fav_rows}

    by_key: dict[str, dict] = {}
    for f in _scan_dir(FONTS, "bundled", limit=64):
        by_key[f["family"].lower()] = f
    for f in _scan_dir(user_fonts_dir(), "imported", limit=200):
        by_key[f["family"].lower()] = f

    win_fonts = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    for f in _scan_dir(win_fonts, "system", limit=120):
        by_key.setdefault(f["family"].lower(), f)

    # Report any favorited/imported font whose file went missing gracefully
    for r in fav_rows:
        key = r["family"].lower()
        if key not in by_key:
            fp = r.get("file_path") or ""
            by_key[key] = {
                "family": r["family"],
                "file_name": Path(fp).name if fp else "",
                "file_path": fp,
                "source": "imported" if r.get("is_imported") else "system",
                "exists": bool(fp and Path(fp).is_file()),
                "missing": not bool(fp and Path(fp).is_file()),
            }

    items = []
    for f in by_key.values():
        f["is_favorite"] = f["family"].lower() in fav_set
        f.setdefault("missing", not f.get("exists", True))
        items.append(f)

    # Order: favorites first, then imported, bundled, system
    rank = {"imported": 0, "bundled": 1, "system": 2}
    items.sort(key=lambda x: (0 if x["is_favorite"] else 1, rank.get(x["source"], 9), x["family"].lower()))
    return items


def resolve_font(requested_family: str | None) -> dict:
    """Resolve a requested font family, falling back safely to bundled Poppins ExtraBold if missing."""
    req = (requested_family or "").strip()
    all_fonts = list_fonts()
    if req:
        for f in all_fonts:
            if f["family"].lower() == req.lower() and not f.get("missing"):
                return {**f, "fallback_used": False, "requested": req}
    # Graceful fallback
    for f in all_fonts:
        if f["family"].lower() == FALLBACK_FAMILY.lower() and not f.get("missing"):
            return {**f, "fallback_used": bool(req and req.lower() != FALLBACK_FAMILY.lower()), "requested": req}
    return {
        "family": FALLBACK_FAMILY,
        "file_name": "",
        "file_path": "",
        "source": "bundled",
        "exists": False,
        "missing": False,
        "fallback_used": bool(req),
        "requested": req,
    }


def import_font_bytes(filename: str, data: bytes) -> dict:
    """Save an uploaded .ttf or .otf font into user_fonts_dir() and register it."""
    safe_name = re.sub(r"[^A-Za-z0-9._ -]", "_", Path(filename).name).strip()
    ext = Path(safe_name).suffix.lower()
    if ext not in ALLOWED_EXTS:
        raise ValueError("Format font harus .ttf atau .otf.")
    if not data or len(data) < 64:
        raise ValueError("File font kosong atau rusak.")
    if len(data) > 25 * 1024 * 1024:
        raise ValueError("Ukuran file font melebihi batas 25 MB.")

    dest = user_fonts_dir() / safe_name
    dest.write_bytes(data)
    fam = _clean_family_name(dest)
    db.exec_(
        "INSERT INTO font_favorites(family, file_path, is_imported, created_at) VALUES(?,?,1,?) "
        "ON CONFLICT(family) DO UPDATE SET file_path=excluded.file_path, is_imported=1",
        (fam, str(dest.resolve()), db.now()),
    )
    return {
        "family": fam,
        "file_name": dest.name,
        "file_path": str(dest.resolve()),
        "source": "imported",
        "is_favorite": True,
        "exists": True,
        "missing": False,
    }


def set_favorite(family: str, favorite: bool = True) -> dict:
    fam = (family or "").strip()
    if not fam:
        raise ValueError("Nama font wajib diisi.")
    if favorite:
        info = resolve_font(fam)
        db.exec_(
            "INSERT INTO font_favorites(family, file_path, is_imported, created_at) VALUES(?,?,?,?) "
            "ON CONFLICT(family) DO UPDATE SET file_path=excluded.file_path",
            (fam, info.get("file_path") or "", 1 if info.get("source") == "imported" else 0, db.now()),
        )
    else:
        db.exec_("DELETE FROM font_favorites WHERE family=?", (fam,))
    return {"family": fam, "is_favorite": bool(favorite)}


def stage_fonts_dir(work: Path, requested_families: list[str] | None = None) -> Path:
    """Build a per-render fonts directory containing bundled fonts + any imported/system fonts needed by FFmpeg libass."""
    staged = work / "_fonts"
    staged.mkdir(parents=True, exist_ok=True)
    # Always copy/link bundled OFL fonts
    if FONTS.exists():
        for p in FONTS.iterdir():
            if p.is_file() and p.suffix.lower() in ALLOWED_EXTS:
                dst = staged / p.name
                if not dst.exists():
                    try:
                        shutil.copy2(p, dst)
                    except OSError:
                        pass
    # Always include user-imported fonts
    ufd = user_fonts_dir()
    if ufd.exists():
        for p in ufd.iterdir():
            if p.is_file() and p.suffix.lower() in ALLOWED_EXTS:
                dst = staged / p.name
                if not dst.exists():
                    try:
                        shutil.copy2(p, dst)
                    except OSError:
                        pass
    # Include any specifically requested system font file
    for fam in (requested_families or []):
        if not fam:
            continue
        info = resolve_font(fam)
        fp = info.get("file_path")
        if fp and Path(fp).is_file():
            src_p = Path(fp)
            dst = staged / src_p.name
            if not dst.exists():
                try:
                    shutil.copy2(src_p, dst)
                except OSError:
                    pass
    return staged
