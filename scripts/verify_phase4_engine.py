"""Real-runtime validation script executed with engine/python/python.exe.

Validates:
1. Bundled selftest (FFmpeg 7.1, ffprobe, Gaming 9:16 render, YuNet, Faster-Whisper).
2. Real Faster-Whisper 'tiny' download + 100% offline transcription on locally synthesized speech.
3. Real Faster-Whisper no-speech handling on silent video.
4. Real OpenCV + YuNet inference on 1080p video.
5. Realistic multi-video 1080p batch workflow (scan -> import -> analyze -> review gate -> approve -> batch render) with timing & peak RSS measurements.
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
    """Return current process peak working set in MiB on Windows."""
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
        if ctypes.windll.psapi.GetProcessMemoryInfo(h, ctypes.byref(pmc), pmc.cb):
            return round(pmc.PeakWorkingSetSize / (1024 * 1024), 1)
    return 0.0


def synth_speech_wav(wav_path: Path, text: str) -> bool:
    """Generate real spoken audio locally using Windows SAPI SpeechSynthesizer (zero cloud)."""
    ps = (
        "Add-Type -AssemblyName System.Speech; "
        "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
        f"$s.SetOutputToWaveFile('{str(wav_path)}'); "
        f"$s.Speak('{text}'); "
        "$s.Dispose()"
    )
    r = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True)
    return r.returncode == 0 and wav_path.is_file() and wav_path.stat().st_size > 1000


def main():
    tmp = Path(tempfile.mkdtemp(prefix="klipku_p4_engine_"))
    report = {"tmp": str(tmp), "checks": {}}
    try:
        os.environ["KLIPKU_ENGINE"] = str(ENGINE)
        os.environ["KLIPKU_DATA"] = str(tmp / "data")
        os.environ["KLIPKU_OUTPUT"] = str(tmp / "out")
        os.environ["KLIPKU_TOKEN"] = "p4-real-token"

        t_boot = time.time()
        import config
        import db
        import folder_scanner
        import proc
        import render
        import selftest
        import server
        import tracking
        import whisper_local
        from fastapi.testclient import TestClient

        report["import_s"] = round(time.time() - t_boot, 3)

        # 1. Bundled selftest
        st = selftest.selftest()
        report["checks"]["selftest"] = st
        assert st["ok"], f"selftest failed: {st}"

        # 2. Runtime status via FastAPI
        headers = {"X-Klipku-Token": "p4-real-token"}
        with TestClient(server.app) as client:
            rs = client.get("/runtime/status", headers=headers)
            assert rs.status_code == 200
            report["checks"]["runtime_status"] = rs.json()

        # 3. Real Faster-Whisper 'tiny' download + 100% offline transcription
        t_dl = time.time()
        whisper_local.start_download("tiny")
        while True:
            cur = whisper_local.status()["tiny"]
            if cur["installed"]:
                break
            if cur["error"]:
                raise RuntimeError(cur["error"])
            time.sleep(0.5)
            if time.time() - t_dl > 180:
                raise TimeoutError("Whisper tiny download timed out")
        report["checks"]["whisper_download_s"] = round(time.time() - t_dl, 2)

        # Synthesize local spoken video (1080p, 12s)
        media_dir = tmp / "media"
        media_dir.mkdir(parents=True, exist_ok=True)
        wav = tmp / "speech.wav"
        spoken_text = (
            "Welcome to Klipku local video clipping studio. "
            "This test verifies offline speech recognition with word timestamps. "
            "Everything runs locally on your computer without cloud services."
        )
        assert synth_speech_wav(wav, spoken_text), "Windows SAPI speech synthesis failed"
        speech_mp4 = media_dir / "01_speech_1080p.mp4"
        subprocess.run(
            [
                str(config.FFMPEG), "-hide_banner", "-loglevel", "error", "-y",
                "-f", "lavfi", "-i", "testsrc2=size=1920x1080:rate=30:duration=14",
                "-i", str(wav),
                "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-shortest", str(speech_mp4),
            ],
            check=True,
        )

        # Silent 1080p video (10s)
        silent_mp4 = media_dir / "02_silent_1080p.mp4"
        subprocess.run(
            [
                str(config.FFMPEG), "-hide_banner", "-loglevel", "error", "-y",
                "-f", "lavfi", "-i", "testsrc2=size=1920x1080:rate=30:duration=10",
                "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                "-an", str(silent_mp4),
            ],
            check=True,
        )

        # Longer 1080p video (3 minutes = 180s) for realistic scan + analysis timing
        long_mp4 = media_dir / "03_long_180s_1080p.mp4"
        subprocess.run(
            [
                str(config.FFMPEG), "-hide_banner", "-loglevel", "error", "-y",
                "-f", "lavfi", "-i", "testsrc2=size=1920x1080:rate=24:duration=180",
                "-f", "lavfi", "-i", "sine=frequency=440:duration=180",
                "-c:v", "libx264", "-preset", "ultrafast", "-crf", "32", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-b:a", "96k", "-shortest", str(long_mp4),
            ],
            check=True,
        )

        # Block httpx network calls to prove 100% offline transcription
        import httpx
        orig_get = httpx.get
        orig_stream = httpx.stream
        def _blocked(*a, **kw):
            raise RuntimeError("NETWORK CALL FORBIDDEN DURING OFFLINE TRANSCRIPTION")
        httpx.get = _blocked
        httpx.stream = _blocked
        try:
            t_tr = time.time()
            sp_info = proc.probe(speech_mp4)
            tr_res = whisper_local.transcribe_offline(
                speech_mp4, sp_info["duration"], "tiny", "en", proc.Job(), lambda *a, **kw: None
            )
            tr_elapsed = round(time.time() - t_tr, 2)
            assert tr_res["status"] == "ok", tr_res
            words = tr_res["words"]
            assert len(words) >= 10, f"Too few words transcribed: {words}"
            # Monotonic word timestamps check
            for i in range(1, len(words)):
                assert words[i]["s"] >= words[i - 1]["s"] - 0.06, f"Non-monotonic at {i}: {words[i-1]} -> {words[i]}"
            transcript_text = " ".join(w["t"] for w in words).lower()
            report["checks"]["whisper_offline_speech"] = {
                "status": tr_res["status"],
                "elapsed_s": tr_elapsed,
                "word_count": len(words),
                "sample_text": transcript_text[:180],
                "monotonic": True,
            }

            # No-speech test on tone/silent audio
            tone_mp4 = tmp / "tone.mp4"
            subprocess.run(
                [
                    str(config.FFMPEG), "-hide_banner", "-loglevel", "error", "-y",
                    "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=24:duration=4",
                    "-f", "lavfi", "-i", "anullsrc=r=16000:cl=mono:d=4",
                    "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", "-shortest", str(tone_mp4),
                ],
                check=True,
            )
            ns_res = whisper_local.transcribe_offline(
                tone_mp4, 4.0, "tiny", "en", proc.Job(), lambda *a, **kw: None
            )
            assert ns_res["status"] == "no_speech", ns_res
            report["checks"]["whisper_no_speech"] = {"status": ns_res["status"], "word_count": len(ns_res["words"])}
        finally:
            httpx.get = orig_get
            httpx.stream = orig_stream

        # 4. Real OpenCV + YuNet tracking inference on 1080p video
        t_yn = time.time()
        yn_res = tracking.analyze(speech_mp4, 0.0, 4.0, 1920, 1080, proc.Job())
        assert not yn_res.get("degraded"), yn_res
        assert yn_res["samples"] > 0
        report["checks"]["yunet_1080p"] = {
            "elapsed_s": round(time.time() - t_yn, 2),
            "samples": yn_res["samples"],
            "shots": len(yn_res["shots"]),
            "degraded": False,
        }

        # 5. End-to-end 1080p folder scan + multi-file batch analysis + review gate + batch render
        with TestClient(server.app) as client:
            pr = client.post("/projects", headers=headers, json={"name": "P4 1080p Bench", "content_profile": "general"})
            assert pr.status_code == 200
            pid = pr.json()["id"]

            # Configure offline whisper model to 'tiny' so batch uses downloaded tiny model
            client.patch("/settings", headers=headers, json={"whisper_model": "tiny"})

            t_scan = time.time()
            sc = client.post(f"/projects/{pid}/scan", headers=headers, json={"folder": str(media_dir), "recursive": True})
            assert sc.status_code == 200, sc.text
            scan_data = sc.json()
            scan_s = round(time.time() - t_scan, 2)
            scan_items = scan_data.get("items") or scan_data.get("files") or []
            assert len(scan_items) == 3, scan_data

            t_batch = time.time()
            imp = client.post(
                f"/projects/{pid}/import",
                headers=headers,
                json={
                    "file_paths": [str(speech_mp4), str(silent_mp4), str(long_mp4)],
                    "format": "face916",
                    "resolution": "720p",
                    "concurrency": 1,
                },
            )
            assert imp.status_code == 200, imp.text
            imp_j = imp.json()
            bid = imp_j.get("id") or (imp_j.get("batch") or {}).get("id") or imp_j.get("batch_id")

            # Poll batch until terminal
            for _ in range(300):
                b = client.get(f"/batches/{bid}", headers=headers).json()
                if b["status"] in ("completed", "completed_with_errors", "failed", "cancelled"):
                    break
                time.sleep(0.5)
            batch_s = round(time.time() - t_batch, 2)
            assert b["status"] == "completed", f"Batch did not complete cleanly: {b}"

            # Review candidates across all videos
            cands = client.get(f"/projects/{pid}/candidates", headers=headers).json()["candidates"]
            assert len(cands) >= 1, "No candidates generated"
            first_cid = cands[0]["id"]

            # Review gate: unapproved must return 409
            blocked = client.post(
                f"/projects/{pid}/batch-render",
                headers=headers,
                json={"clip_ids": [first_cid]},
            )
            assert blocked.status_code == 409, f"Review gate failed: {blocked.status_code} {blocked.text}"

            # Approve via canonical PATCH /clips/{cid}/review
            ap = client.patch(f"/clips/{first_cid}/review", headers=headers, json={"review_status": "approved"})
            assert ap.status_code == 200

            # Batch render approved clip
            t_ren = time.time()
            br = client.post(
                f"/projects/{pid}/batch-render",
                headers=headers,
                json={"clip_ids": [first_cid]},
            )
            assert br.status_code == 200, br.text
            br_j = br.json()
            rbid = br_j.get("id") or (br_j.get("batch") or {}).get("id") or br_j.get("batch_id")
            for _ in range(240):
                rb = client.get(f"/batches/{rbid}", headers=headers).json()
                if rb["status"] in ("completed", "completed_with_errors", "failed", "cancelled"):
                    break
                time.sleep(0.5)
            render_s = round(time.time() - t_ren, 2)
            assert rb["status"] == "completed", f"Render batch failed: {rb}"
            clip_row = db.one("SELECT output_path FROM clips WHERE id=?", (first_cid,))
            out_file = Path(clip_row["output_path"])
            assert out_file.is_file() and out_file.stat().st_size > 1000
            out_probe = proc.probe(out_file)

            report["checks"]["batch_1080p_e2e"] = {
                "scan_s": scan_s,
                "batch_analysis_s": batch_s,
                "batch_files": 3,
                "candidates_generated": len(cands),
                "review_gate_409": True,
                "batch_render_s": render_s,
                "rendered_dims": [out_probe["width"], out_probe["height"]],
                "rendered_size_kb": round(out_file.stat().st_size / 1024, 1),
            }

        report["peak_rss_mb"] = peak_rss_mb()
        report["ok"] = True
        print(json.dumps(report, indent=2))
    finally:
        try:
            import db
            db.close_all_conns()
        except Exception:
            pass
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
