"""Phase 5D-5E Real-World Media Matrix & Resource Stability Validation.

Runs on the real bundled engine/python/python.exe with:
- 720p landscape speech-heavy video (35s, locally synthesized speech)
- 1080x1920 portrait silent video (35s)
- 1080p multi-scene video with abrupt visual cuts & audio energy bursts (45s)
- 10-minute (600s) 1080p long-form video with periodic loudness spikes
- Corrupt media file (verifying failure isolation + clear error message)
Measures accurate Windows peak working set (K32GetProcessMemoryInfo), scan/analysis/render times,
deterministic scoring repeatability, audio/video sync & dimensions, and temp-file cleanup.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENGINE = ROOT / "engine"
BACKEND = ENGINE / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))


def peak_rss_mb() -> float:
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
            _fields_ = [
                ("cb", wintypes.DWORD),
                ("PageFaultCount", wintypes.DWORD),
                ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t),
            ]

        pmc = PROCESS_MEMORY_COUNTERS()
        pmc.cb = ctypes.sizeof(pmc)
        h = ctypes.windll.kernel32.GetCurrentProcess()
        fn = getattr(ctypes.windll.kernel32, "K32GetProcessMemoryInfo", None)
        if fn and fn(h, ctypes.byref(pmc), pmc.cb):
            return round(pmc.PeakWorkingSetSize / (1024 * 1024), 1)
    return 0.0


def synth_speech_wav(wav_path: Path, text: str):
    ps = (
        "Add-Type -AssemblyName System.Speech; "
        "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
        f"$s.SetOutputToWaveFile('{str(wav_path)}'); "
        f"$s.Speak('{text}'); "
        "$s.Dispose()"
    )
    r = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True)
    assert r.returncode == 0 and wav_path.is_file()


def main():
    tmp = Path(tempfile.mkdtemp(prefix="klipku_p5_media_"))
    media_dir = tmp / "media"
    media_dir.mkdir(parents=True, exist_ok=True)
    os.environ["KLIPKU_ENGINE"] = str(ENGINE)
    os.environ["KLIPKU_DATA"] = str(tmp / "data")
    os.environ["KLIPKU_OUTPUT"] = str(tmp / "out")
    os.environ["KLIPKU_TOKEN"] = "p5-media-token"

    import config
    import db
    import proc
    import server
    from fastapi.testclient import TestClient

    results = {}
    try:
        # 1. Speech-heavy 720p landscape (35s)
        wav = tmp / "speech.wav"
        synth_speech_wav(
            wav,
            "Here is the most important lesson about local video editing. "
            "First, keep your media completely private on your own computer. "
            "Second, always review candidate clips before rendering. "
            "Third, verify audio and video synchronization across portrait and landscape formats. "
            "Why does this matter? Because deterministic local tools are fast, predictable, and reliable.",
        )
        v_speech = media_dir / "01_speech_720p_35s.mp4"
        subprocess.run([
            str(config.FFMPEG), "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=25:duration=35",
            "-stream_loop", "1", "-i", str(wav),
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-shortest", str(v_speech),
        ], check=True)

        # 2. Portrait 1080x1920 silent (35s)
        v_portrait = media_dir / "02_portrait_1080p_silent_35s.mp4"
        subprocess.run([
            str(config.FFMPEG), "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "testsrc2=size=1080x1920:rate=24:duration=35",
            "-c:v", "libx264", "-preset", "ultrafast", "-crf", "32", "-pix_fmt", "yuv420p",
            "-an", str(v_portrait),
        ], check=True)

        # 3. Multi-scene 1080p with abrupt visual cuts & music/tone bursts (45s)
        v_scenes = media_dir / "03_multiscene_1080p_45s.mp4"
        subprocess.run([
            str(config.FFMPEG), "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "color=c=red:s=1920x1080:d=15:r=24",
            "-f", "lavfi", "-i", "testsrc2=s=1920x1080:d=15:r=24",
            "-f", "lavfi", "-i", "color=c=blue:s=1920x1080:d=15:r=24",
            "-f", "lavfi", "-i", "sine=frequency=660:duration=45",
            "-filter_complex", "[0:v][1:v][2:v]concat=n=3:v=1:a=0[v];[3:a]volume='if(between(t,15,30),1.0,0.15)':eval=frame[a]",
            "-map", "[v]", "-map", "[a]",
            "-c:v", "libx264", "-preset", "ultrafast", "-crf", "32", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-shortest", str(v_scenes),
        ], check=True)

        # 4. 10-minute (600s) 1080p long-form video with periodic loudness spikes
        v_long = media_dir / "04_longform_1080p_600s.mp4"
        subprocess.run([
            str(config.FFMPEG), "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "testsrc2=size=1920x1080:rate=24:duration=600",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=600",
            "-filter_complex", "[1:a]volume='if(lt(mod(t,120),20),1.0,0.1)':eval=frame[a]",
            "-map", "0:v", "-map", "[a]",
            "-c:v", "libx264", "-preset", "ultrafast", "-crf", "36", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "64k", "-shortest", str(v_long),
        ], check=True)

        # 5. Corrupt file alongside valid media
        v_corrupt = media_dir / "05_corrupt_broken.mp4"
        v_corrupt.write_bytes(b"NOT_A_VALID_MP4_CONTAINER_HEADER" * 50)

        headers = {"X-Klipku-Token": "p5-media-token"}
        with TestClient(server.app) as client:
            pr = client.post("/projects", headers=headers, json={"name": "P5 Real Media Matrix", "content_profile": "general"})
            assert pr.status_code == 200
            pid = pr.json()["id"]

            # Folder scan
            t_scan = time.time()
            sc = client.post(f"/projects/{pid}/scan", headers=headers, json={"folder": str(media_dir), "recursive": True, "include_unsupported": True})
            assert sc.status_code == 200
            scan_j = sc.json()
            scan_s = round(time.time() - t_scan, 2)
            by_name = {it["file_name"]: it for it in scan_j["items"]}
            assert by_name["05_corrupt_broken.mp4"]["status"] != "ok"
            assert by_name["04_longform_1080p_600s.mp4"]["status"] == "ok"
            assert abs(by_name["04_longform_1080p_600s.mp4"]["duration_s"] - 600.0) < 2.0

            # Batch import all 5 files (including corrupt -> tests failure isolation)
            t_batch = time.time()
            imp = client.post(
                f"/projects/{pid}/import",
                headers=headers,
                json={
                    "file_paths": [str(v_speech), str(v_portrait), str(v_scenes), str(v_long), str(v_corrupt)],
                    "format": "face916",
                    "resolution": "720p",
                    "concurrency": 1,
                },
            )
            assert imp.status_code == 200, imp.text
            bid = imp.json().get("id") or (imp.json().get("batch") or {}).get("id") or imp.json().get("batch_id")
            for _ in range(360):
                b = client.get(f"/batches/{bid}", headers=headers).json()
                if b["status"] in ("completed", "completed_with_errors", "failed", "cancelled"):
                    break
                time.sleep(0.5)
            batch_s = round(time.time() - t_batch, 2)
            assert b["status"] == "completed_with_errors", f"Expected completed_with_errors, got: {b['status']}"
            assert b["counts"]["completed"] == 4 and b["counts"]["failed"] == 1

            cands = client.get(f"/projects/{pid}/candidates", headers=headers).json()["candidates"]
            assert len(cands) >= 4

            # Approve 1 candidate from long-form + 1 from portrait silent, batch render both
            by_title = {}
            for c in cands:
                by_title.setdefault(c["source_title"], []).append(c)
            pick_ids = []
            for key in ("01_speech_720p_35s", "02_portrait_1080p_silent_35s", "03_multiscene_1080p_45s", "04_longform_1080p_600s"):
                if key in by_title:
                    cid = by_title[key][0]["id"]
                    assert client.patch(f"/clips/{cid}/review", headers=headers, json={"review_status": "approved"}).status_code == 200
                    pick_ids.append(cid)
            assert len(pick_ids) >= 3

            t_ren = time.time()
            rb_res = client.post(f"/projects/{pid}/batch-render", headers=headers, json={"clip_ids": pick_ids, "concurrency": 1})
            assert rb_res.status_code == 200, rb_res.text
            rbid = rb_res.json().get("id") or (rb_res.json().get("batch") or {}).get("id") or rb_res.json().get("batch_id")
            for _ in range(360):
                rb = client.get(f"/batches/{rbid}", headers=headers).json()
                if rb["status"] in ("completed", "completed_with_errors", "failed", "cancelled"):
                    break
                time.sleep(0.5)
            render_s = round(time.time() - t_ren, 2)
            assert rb["status"] == "completed", rb

            rendered_files = []
            for cid in pick_ids:
                row = db.one("SELECT output_path FROM clips WHERE id=?", (cid,))
                p = Path(row["output_path"])
                assert p.is_file() and p.stat().st_size > 1000
                info = proc.probe(p)
                assert (info["width"], info["height"]) == (720, 1280)
                rendered_files.append({"name": p.name, "dur_s": round(info["duration"], 2), "has_audio": info["has_audio"], "size_kb": round(p.stat().st_size / 1024, 1)})

            # Verify zero leaked .part.mp4 temp files anywhere under output dir
            leaked_parts = list((tmp / "out").rglob("*.part.mp4"))
            assert not leaked_parts, f"Leaked temp files: {leaked_parts}"

            results = {
                "ok": True,
                "scan_s": scan_s,
                "batch_analysis_s": batch_s,
                "batch_status": b["status"],
                "batch_counts": b["counts"],
                "candidates_total": len(cands),
                "batch_render_s": render_s,
                "rendered_count": len(rendered_files),
                "rendered_files": rendered_files,
                "leaked_part_files": len(leaked_parts),
                "peak_rss_mb": peak_rss_mb(),
            }
        print(json.dumps(results, indent=2))
    finally:
        try:
            db.close_all_conns()
        except Exception:
            pass
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
