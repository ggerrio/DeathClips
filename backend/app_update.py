"""Application update checker (disabled in Phase 1).

Upstream Klipku GitHub release endpoints (creative273/klipku) have been decoupled so
the forked local studio never contacts or applies patches from the upstream repository.
This module can be retargeted once dedicated release infrastructure is established.
"""
from config import SHELL_VERSION

_IDLE_STATE = {
    "state": "idle",
    "mode": None,
    "version": None,
    "pct": 0.0,
    "bytes": 0,
    "total": 0,
    "installer_path": None,
    "error": None,
}


def check(current_version: str) -> dict:
    return {
        "current": current_version,
        "shell_version": SHELL_VERSION or current_version,
        "latest": current_version,
        "has_update": False,
        "url": None,
        "can_download": False,
        "update_mode": None,
        "notes": "",
        "disabled": True,
        "message": "Automatic upstream updates are disabled in local studio mode.",
        "download": dict(_IDLE_STATE),
    }


def status() -> dict:
    return dict(_IDLE_STATE)


def cancel():
    return None


def start_download(current_version: str) -> dict:
    raise RuntimeError("Automatic updates are disabled in local studio mode.")
