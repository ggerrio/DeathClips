"""Generate deterministic, sanitized release-manifest.json and SHA256SUMS.txt for DEATH Clips."""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIST = ROOT / "dist"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest().lower()


def git_short_commit() -> str:
    try:
        out = subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=str(ROOT),
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()
        return out or "unknown"
    except Exception:
        return "unknown"


def inspect_authenticode(path: Path) -> dict:
    """Query Windows Authenticode signature status without modifying any file."""
    if os.name != "nt" or not path.exists():
        return {"signed": False, "status": "unavailable", "publisher": None, "timestamped": False}
    ps = (
        f"$s = Get-AuthenticodeSignature -FilePath '{str(path)}'; "
        "$out = [ordered]@{"
        "  status = [string]$s.Status;"
        "  signed = ($s.Status -eq 'Valid');"
        "  publisher = if ($s.SignerCertificate) { $s.SignerCertificate.Subject } else { $null };"
        "  timestamped = ($null -ne $s.TimeStamperCertificate)"
        "}; $out | ConvertTo-Json -Compress"
    )
    try:
        raw = subprocess.check_output(
            ["powershell", "-NoProfile", "-Command", ps],
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=15,
        ).strip()
        data = json.loads(raw)
        return {
            "signed": bool(data.get("signed")),
            "status": str(data.get("status") or "Unknown"),
            "publisher": data.get("publisher"),
            "timestamped": bool(data.get("timestamped")),
        }
    except Exception:
        return {"signed": False, "status": "inspection-error", "publisher": None, "timestamped": False}


def detect_runtime_versions(pkg: dict) -> dict:
    dev_deps = pkg.get("devDependencies", {})
    req_lock = ROOT / "backend" / "requirements.lock"
    locked = {}
    if req_lock.exists():
        for line in req_lock.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "==" in line:
                name, ver = line.split("==", 1)
                locked[name.lower()] = ver
    return {
        "electron": str(dev_deps.get("electron", "unknown")),
        "electron_builder": str(dev_deps.get("electron-builder", "unknown")),
        "python": "3.11.9",
        "ffmpeg": "7.1-essentials_build-www.gyan.dev",
        "faster_whisper": locked.get("faster-whisper", "unknown"),
        "opencv": locked.get("opencv-python-headless", "unknown"),
        "fastapi": locked.get("fastapi", "unknown"),
        "yunet_model": "face_detection_yunet_2023mar.onnx",
    }


def assert_sanitized(text: str, label: str) -> None:
    """Fail if any local drive paths, usernames, or private-key markers leak into manifest."""
    forbidden_patterns = [
        (r"[A-Za-z]:\\", "Windows absolute drive path"),
        (r"(?i)C:/Users/|/Users/|/home/", "Local user home path"),
        (r"BEGIN (RSA |EC )?PRIVATE KEY", "Private key marker"),
    ]
    for pat, desc in forbidden_patterns:
        if re.search(pat, text):
            raise RuntimeError(f"Sanitization check failed for {label}: detected {desc}")


def generate() -> tuple[Path, Path]:
    pkg = json.loads((ROOT / "package.json").read_text(encoding="utf-8"))
    version = str(pkg["version"])
    installer = DIST / f"DEATH-Clips-Setup-{version}-win-x64.exe"
    unpacked_exe = DIST / "win-unpacked" / "DEATH Clips.exe"
    notices = ROOT / "THIRD_PARTY_NOTICES.md"

    artifacts = []
    checksum_lines = []

    if installer.is_file():
        digest = sha256_file(installer)
        artifacts.append({
            "name": installer.name,
            "relative_path": installer.name,
            "kind": "nsis-installer",
            "size_bytes": installer.stat().st_size,
            "sha256": digest,
        })
        checksum_lines.append(f"{digest}  {installer.name}")

    if unpacked_exe.is_file():
        digest = sha256_file(unpacked_exe)
        artifacts.append({
            "name": unpacked_exe.name,
            "relative_path": "win-unpacked/DEATH Clips.exe",
            "kind": "unpacked-executable",
            "size_bytes": unpacked_exe.stat().st_size,
            "sha256": digest,
        })
        checksum_lines.append(f"{digest}  win-unpacked/DEATH Clips.exe")

    if notices.is_file():
        digest = sha256_file(notices)
        artifacts.append({
            "name": notices.name,
            "relative_path": notices.name,
            "kind": "third-party-notices",
            "size_bytes": notices.stat().st_size,
            "sha256": digest,
        })
        checksum_lines.append(f"{digest}  {notices.name}")

    if not artifacts:
        raise RuntimeError(f"No release artifacts found in {DIST}")

    signing_target = installer if installer.is_file() else unpacked_exe
    signing = inspect_authenticode(signing_target)

    manifest = {
        "schema_version": 1,
        "product": "DEATH Clips — Local Video Clipping Studio",
        "version": version,
        "git_commit": git_short_commit(),
        "build_timestamp_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "platform": "win32",
        "arch": "x64",
        "signing": signing,
        "runtime": detect_runtime_versions(pkg),
        "artifacts": artifacts,
    }

    manifest_text = json.dumps(manifest, indent=2) + "\n"
    checksums_text = "\n".join(checksum_lines) + "\n"

    assert_sanitized(manifest_text, "release-manifest.json")
    assert_sanitized(checksums_text, "SHA256SUMS.txt")

    DIST.mkdir(parents=True, exist_ok=True)
    manifest_path = DIST / "release-manifest.json"
    sums_path = DIST / "SHA256SUMS.txt"
    manifest_path.write_text(manifest_text, encoding="utf-8")
    sums_path.write_text(checksums_text, encoding="utf-8")
    print(f"Generated {manifest_path.name} and {sums_path.name} ({len(artifacts)} artifacts, signed={signing['signed']})")
    return manifest_path, sums_path


if __name__ == "__main__":
    try:
        generate()
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        sys.exit(1)
