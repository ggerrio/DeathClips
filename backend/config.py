"""Shared paths and constants for the local desktop backend.

Values come from environment variables set by Electron (or sensible local defaults).
No cloud AI providers, API keys, or remote URL downloaders are configured here.
"""
import os
import shutil
from pathlib import Path

EXE = ".exe" if os.name == "nt" else ""


def _env(primary: str, legacy: str, default: str = "") -> str:
    return (os.environ.get(primary) or os.environ.get(legacy) or default).strip()


def _default_engine_dir() -> Path:
    env = _env("DEATHCLIPS_ENGINE", "KLIPKU_ENGINE")
    if env:
        return Path(env)
    parent = Path(__file__).resolve().parent.parent
    # In dev/web mode from repo root, bundled runtime lives under <repo>/engine/.
    if (parent / "engine" / "models").is_dir() or (parent / "engine" / "bin").is_dir():
        return parent / "engine"
    return parent


def _default_data_dir() -> Path:
    env = _env("DEATHCLIPS_DATA", "KLIPKU_DATA")
    if env:
        return Path(env)
    if os.name == "nt":
        appdata = os.environ.get("APPDATA", "").strip()
        if appdata:
            return Path(appdata) / "Klipku"
    return Path.home() / ".klipku"


ENGINE = _default_engine_dir()
DATA = _default_data_dir()
DEFAULT_OUTPUT = Path(_env("DEATHCLIPS_OUTPUT", "KLIPKU_OUTPUT") or str(Path.home() / "Videos" / "Klipku"))
TOKEN = _env("DEATHCLIPS_TOKEN", "KLIPKU_TOKEN")
WEB = _env("DEATHCLIPS_WEB", "KLIPKU_WEB") == "1"

BIN = ENGINE / "bin"


def _resolve_bin(name: str, env_key: str = "", legacy_key: str = "") -> Path:
    override = _env(env_key, legacy_key) if env_key else ""
    if override:
        return Path(override)
    bundled = BIN / f"{name}{EXE}"
    if bundled.exists():
        return bundled
    found = shutil.which(name)
    return Path(found) if found else bundled


FFMPEG = _resolve_bin("ffmpeg", "DEATHCLIPS_FFMPEG", "KLIPKU_FFMPEG")
FFPROBE = _resolve_bin("ffprobe", "DEATHCLIPS_FFPROBE", "KLIPKU_FFPROBE")
YUNET = ENGINE / "models" / "face_detection_yunet_2023mar.onnx"
FONTS = ENGINE / "fonts"
DB_PATH = DATA / "klipku.db"
SCHEMA = Path(__file__).resolve().parent / "schema.sql"

NO_WINDOW = 0x08000000 if os.name == "nt" else 0  # CREATE_NO_WINDOW

# Keep bundled bin directory at the front of PATH when present.
if BIN.exists():
    os.environ["PATH"] = str(BIN) + os.pathsep + os.environ.get("PATH", "")

SHELL_VERSION = _env("DEATHCLIPS_SHELL_VERSION", "KLIPKU_SHELL_VERSION")


def ffmpeg_info() -> dict:
    """Return resolved FFmpeg/FFprobe paths, versions, and filter readiness."""
    import subprocess

    def _ver(bin_path: Path) -> tuple[bool, str | None, str | None]:
        if not bin_path.is_file():
            return False, None, f"Binary tidak ditemukan: {bin_path}"
        try:
            p = subprocess.run(
                [str(bin_path), "-version"],
                capture_output=True,
                timeout=10,
                creationflags=NO_WINDOW,
            )
            first = (p.stdout or p.stderr or b"").decode("utf-8", "replace").splitlines()
            if p.returncode != 0:
                return False, None, first[0] if first else f"exit {p.returncode}"
            return True, (first[0].strip() if first else "ok"), None
        except Exception as e:  # noqa: BLE001
            return False, None, str(e)

    ff_ok, ff_ver, ff_err = _ver(FFMPEG)
    fp_ok, fp_ver, fp_err = _ver(FFPROBE)
    has_ass = False
    has_vstack = False
    if ff_ok:
        try:
            pf = subprocess.run(
                [str(FFMPEG), "-hide_banner", "-filters"],
                capture_output=True,
                timeout=10,
                creationflags=NO_WINDOW,
            )
            out = (pf.stdout or b"").decode("utf-8", "replace")
            has_ass = " ass " in out
            has_vstack = " vstack " in out
        except Exception:  # noqa: BLE001
            pass

    source = "bundled" if str(FFMPEG).startswith(str(BIN)) else (
        "env_override" if (os.environ.get("DEATHCLIPS_FFMPEG") or os.environ.get("KLIPKU_FFMPEG")) else "system_path"
    )
    err = ff_err or fp_err
    if ff_ok and (not has_ass or not has_vstack):
        err = f"FFmpeg aktif tidak memiliki filter wajib (ass={has_ass}, vstack={has_vstack})."
    return {
        "available": ff_ok and fp_ok and has_ass and has_vstack,
        "source": source,
        "ffmpeg_path": str(FFMPEG),
        "ffprobe_path": str(FFPROBE),
        "ffmpeg_version": ff_ver,
        "ffprobe_version": fp_ver,
        "has_ass": has_ass,
        "has_vstack": has_vstack,
        "error": err,
    }
