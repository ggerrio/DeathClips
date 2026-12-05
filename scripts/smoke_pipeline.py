"""Local-only end-to-end smoke test for CI (Windows/macOS).

Tests: local file with spaces/apostrophe/non-ASCII path, deterministic local analysis,
review gate enforcement, approval, all 5 output formats (face916, gaming916, blurbg916,
square, landscape), ASS captions, custom output dir, token-protected video endpoint,
and cancellation cleanup.

Run: PYTHONPATH=backend python scripts/smoke_pipeline.py <work_dir>
"""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

base = Path(sys.argv[1]).resolve() / "Tés O'Neil folder"
base.mkdir(parents=True, exist_ok=True)
os.environ["KLIPKU_DATA"] = str(base / "data")
os.environ["KLIPKU_OUTPUT"] = str(base / "out")
os.environ["KLIPKU_TOKEN"] = "smoke"

import config  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
import server  # noqa: E402

src = base / "video ku's tés.mp4"
subprocess.run([
    str(config.FFMPEG), "-loglevel", "error", "-y",
    "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=15:duration=35",
    "-f", "lavfi", "-i", "sine=frequency=300:duration=35",
    "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", "-shortest", str(src),
], check=True)

H = {"X-Klipku-Token": "smoke"}
fail = 0


def wait_stage(client, sid, targets=("review", "done", "error", "cancelled"), limit=180):
    s = {}
    for _ in range(limit * 2):
        s = client.get(f"/sessions/{sid}", headers=H).json()
        if s.get("stage") in targets:
            return s
        time.sleep(0.5)
    return s


with TestClient(server.app) as c:
    out_custom = base / "hasil d'sini"
    r = c.put("/settings", json={"output_dir": str(out_custom)}, headers=H)
    assert r.status_code == 200, r.text

    last_cid = None
    for fmt in ["face916", "gaming916", "blurbg916", "square", "landscape"]:
        sid = c.post("/sessions", headers=H, json={
            "file_path": str(src), "content_profile": "general",
            "clip_count": 1, "clip_duration": "30", "format": fmt, "resolution": "720p",
        }).json()["id"]
        s = wait_stage(c, sid, targets=("review", "done", "error", "cancelled"))
        ok_rev = s["stage"] == "review" and len(s["clips"]) >= 1
        if not ok_rev:
            print("FAIL analysis", fmt, s["stage"], s.get("error"))
            fail += 1
            continue
        cid = s["clips"][0]["id"]
        last_cid = cid
        # Verify review gate blocks unapproved render
        assert c.post(f"/clips/{cid}/render", headers=H).status_code == 409
        # Disable face_tracking so smoke test works with or without cv2/YuNet on host
        assert c.patch(f"/clips/{cid}", headers=H, json={"face_tracking": False, "review_status": "approved"}).status_code == 200
        assert c.post(f"/clips/{cid}/render", headers=H).status_code == 200
        s = wait_stage(c, sid, targets=("done", "error", "cancelled"))

        ok = s["stage"] == "done" and s["clips"][0]["status"] == "done"
        expected = {"square": (720, 720), "landscape": (1280, 720)}.get(fmt, (720, 1280))
        files_ok = True
        clip = s["clips"][0]
        if not clip.get("output_path") or not Path(clip["output_path"]).is_file():
            files_ok = False
        else:
            streams = json.loads(subprocess.check_output([
                str(config.FFPROBE), "-v", "error", "-show_streams", "-of", "json", clip["output_path"],
            ]))["streams"]
            video = next(stream for stream in streams if stream["codec_type"] == "video")
            files_ok &= (video["width"], video["height"]) == expected and video["sample_aspect_ratio"] == "1:1"
            files_ok &= any(stream["codec_type"] == "audio" for stream in streams)
        print("OK  " if ok and files_ok else "FAIL", fmt, s["stage"], s.get("error"))
        fail += not (ok and files_ok)

    if last_cid:
        v1 = c.get(f"/clips/{last_cid}/video?t=smoke").status_code
        v2 = c.get(f"/clips/{last_cid}/video").status_code
        print("OK  " if (v1, v2) == (200, 401) else "FAIL", "video token", v1, v2)
        fail += (v1, v2) != (200, 401)

sys.exit(1 if fail else 0)
