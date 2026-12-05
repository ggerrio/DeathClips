"""Safe local folder scanner for batch video discovery and metadata probing.

Never modifies, moves, renames, or deletes source files. Never loads full videos
into RAM. Protects against symlink directory loops and inaccessible paths.
"""
import hashlib
import json
import os
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from config import FFPROBE, NO_WINDOW
import db
from proc import display_size

SUPPORTED_EXTS = {
    ".mp4", ".mov", ".mkv", ".avi", ".webm",
    ".m4v", ".mpeg", ".mpg", ".wmv", ".flv",
}
SKIP_DIRS = {
    "__pycache__", "node_modules", "$recycle.bin", "system volume information",
    ".git", ".hg", ".svn", ".work",
}
_HASH_CHUNK = 64 * 1024  # 64 KB head + 64 KB tail


def normalize_path(p: str | Path) -> str:
    """Return normalized absolute canonical path string."""
    return str(Path(p).resolve())


def file_fingerprint(path: Path) -> str:
    """Fast, bounded-memory file identity fingerprint: size + mtime_ns + head/tail SHA256."""
    st = path.stat()
    h = hashlib.sha256()
    h.update(f"{st.st_size}:{st.st_mtime_ns}:".encode("ascii"))
    with path.open("rb") as f:
        head = f.read(_HASH_CHUNK)
        h.update(head)
        if st.st_size > _HASH_CHUNK:
            f.seek(max(0, st.st_size - _HASH_CHUNK))
            h.update(f.read(_HASH_CHUNK))
    return h.hexdigest()[:32]


def probe_summary(path: Path) -> dict:
    """Lightweight ffprobe metadata extraction for scan preview."""
    try:
        p = subprocess.run(
            [
                str(FFPROBE), "-v", "error",
                "-show_entries",
                "format=duration:stream=index,codec_type,codec_name,width,height,sample_aspect_ratio,r_frame_rate,channels:"
                "stream_tags=language,rotate:stream_side_data=rotation",
                "-of", "json", str(path),
            ],
            capture_output=True,
            timeout=15,
            creationflags=NO_WINDOW,
        )
    except subprocess.TimeoutExpired:
        return {"status": "unreadable", "error": "ffprobe timeout"}
    except OSError as exc:
        return {"status": "unreadable", "error": str(exc)[:200]}

    if p.returncode != 0:
        err = (p.stderr or b"").decode("utf-8", "replace")[-200:].strip()
        return {"status": "corrupt", "error": err or f"ffprobe exit {p.returncode}"}

    try:
        info = json.loads(p.stdout or "{}")
    except ValueError:
        return {"status": "corrupt", "error": "ffprobe JSON tidak valid"}

    streams = info.get("streams") or []
    v = next((s for s in streams if s.get("codec_type") == "video"), None)
    a = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if v is None:
        return {"status": "unsupported", "error": "Tidak memiliki stream video"}

    dur_raw = (info.get("format") or {}).get("duration")
    try:
        duration_s = float(dur_raw) if dur_raw is not None else 0.0
    except (TypeError, ValueError):
        duration_s = 0.0
    if duration_s <= 0:
        return {"status": "corrupt", "error": "Durasi video tidak valid"}

    try:
        width, height = display_size(v)
    except Exception:  # noqa: BLE001
        width, height = int(v.get("width") or 0), int(v.get("height") or 0)
    num, den = (v.get("r_frame_rate") or "30/1").split("/")
    fps = round(float(num) / float(den or 1), 3)

    return {
        "status": "ok",
        "error": None,
        "duration_s": round(duration_s, 3),
        "width": width,
        "height": height,
        "fps": fps,
        "video_codec": v.get("codec_name") or "unknown",
        "has_audio": a is not None,
        "audio_codec": a.get("codec_name") if a else None,
    }


def _existing_project_index(project_id: str | None) -> tuple[dict[str, str], dict[str, str]]:
    """Return ({norm_path: session_id}, {fingerprint: session_id}) for duplicate checks."""
    if not project_id:
        return {}, {}
    rows = db.all_(
        "SELECT id, source_path, source_fingerprint, stage FROM sessions WHERE project_id=?",
        (project_id,),
    )
    by_path: dict[str, str] = {}
    by_fp: dict[str, str] = {}
    for r in rows:
        if r.get("source_path"):
            try:
                by_path[normalize_path(r["source_path"]).lower()] = r["id"]
            except OSError:
                by_path[str(r["source_path"]).lower()] = r["id"]
        if r.get("source_fingerprint"):
            by_fp[r["source_fingerprint"]] = r["id"]
    return by_path, by_fp


def scan_folder(
    folder: str | Path,
    recursive: bool = True,
    project_id: str | None = None,
    include_unsupported: bool = False,
    probe_files: bool = True,
) -> dict:
    """Scan a local directory safely and return discovered media metadata for preview."""
    root = Path(folder)
    if not root.exists():
        raise FileNotFoundError(f"Folder tidak ditemukan: {folder}")
    if not root.is_dir():
        raise NotADirectoryError(f"Path bukan folder: {folder}")

    try:
        next(os.scandir(root), None)
    except PermissionError as exc:
        raise PermissionError(f"Folder tidak dapat diakses: {folder}") from exc

    by_path, by_fp = _existing_project_index(project_id)
    visited_dirs: set[tuple[int, int]] = set()
    visited_files: set[tuple[int, int]] = set()
    seen_real_paths: set[str] = set()
    items: list[dict] = []
    warnings: list[str] = []

    def _walk(current: Path):
        try:
            st_dir = current.stat()
        except OSError as exc:
            warnings.append(f"Tidak dapat mengakses folder: {current} ({exc})")
            return
        dir_key = (st_dir.st_dev, st_dir.st_ino)
        if dir_key in visited_dirs:
            warnings.append(f"Loop symlink/folder dilewati: {current}")
            return
        visited_dirs.add(dir_key)

        try:
            entries = sorted(os.scandir(current), key=lambda e: e.name.lower())
        except OSError as exc:
            warnings.append(f"Folder tidak dapat dibaca: {current} ({exc})")
            return

        for entry in entries:
            name = entry.name
            if name.startswith(".") or name.lower() in SKIP_DIRS:
                continue
            p = Path(entry.path)
            try:
                if entry.is_dir(follow_symlinks=True):
                    if recursive:
                        _walk(p)
                    continue
                if not entry.is_file(follow_symlinks=True):
                    continue
            except OSError as exc:
                warnings.append(f"Entri tidak dapat dibaca: {p} ({exc})")
                continue

            ext = p.suffix.lower()
            is_supported_ext = ext in SUPPORTED_EXTS
            if not is_supported_ext and not include_unsupported:
                continue

            try:
                real_p = p.resolve()
                st_file = real_p.stat()
            except OSError as exc:
                items.append({
                    "file_name": name,
                    "path": str(p),
                    "ext": ext,
                    "size_bytes": 0,
                    "modified_at": None,
                    "fingerprint": None,
                    "status": "unreadable",
                    "error": str(exc)[:200],
                    "duplicate": False,
                    "existing_session_id": None,
                })
                continue

            file_key = (st_file.st_dev, st_file.st_ino)
            real_low = str(real_p).lower()
            if file_key in visited_files or real_low in seen_real_paths:
                continue
            visited_files.add(file_key)
            seen_real_paths.add(real_low)

            mod_iso = datetime.fromtimestamp(st_file.st_mtime, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            if not is_supported_ext:
                items.append({
                    "file_name": name,
                    "path": str(real_p),
                    "ext": ext,
                    "size_bytes": st_file.st_size,
                    "modified_at": mod_iso,
                    "fingerprint": None,
                    "duration_s": None,
                    "width": None,
                    "height": None,
                    "fps": None,
                    "video_codec": None,
                    "has_audio": None,
                    "audio_codec": None,
                    "status": "unsupported",
                    "error": f"Format {ext or 'tanpa ekstensi'} tidak didukung",
                    "duplicate": False,
                    "existing_session_id": None,
                })
                continue

            try:
                fp = file_fingerprint(real_p)
            except OSError as exc:
                fp = None
                warnings.append(f"Gagal membaca fingerprint: {real_p} ({exc})")

            meta = probe_summary(real_p) if probe_files else {"status": "ok", "error": None}
            existing_sid = by_path.get(real_low) or (by_fp.get(fp) if fp else None)

            items.append({
                "file_name": name,
                "path": str(real_p),
                "ext": ext,
                "size_bytes": st_file.st_size,
                "modified_at": mod_iso,
                "fingerprint": fp,
                "duration_s": meta.get("duration_s"),
                "width": meta.get("width"),
                "height": meta.get("height"),
                "fps": meta.get("fps"),
                "video_codec": meta.get("video_codec"),
                "has_audio": meta.get("has_audio"),
                "audio_codec": meta.get("audio_codec"),
                "status": meta.get("status", "ok"),
                "error": meta.get("error"),
                "duplicate": existing_sid is not None,
                "existing_session_id": existing_sid,
            })

    _walk(root)
    ok_count = sum(1 for x in items if x["status"] == "ok")
    total_bytes = sum(x["size_bytes"] for x in items)
    return {
        "folder": str(root.resolve()),
        "recursive": recursive,
        "total_discovered": len(items),
        "supported_count": ok_count,
        "unsupported_or_error_count": len(items) - ok_count,
        "duplicate_count": sum(1 for x in items if x["duplicate"]),
        "total_size_bytes": total_bytes,
        "items": items,
        "warnings": warnings,
    }
