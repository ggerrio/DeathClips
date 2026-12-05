"""Menjalankan executable bundel (ffmpeg/ffprobe) tanpa shell, bisa dibatalkan."""
from fractions import Fraction
import json
import re
import subprocess
import threading
import time

from config import FFPROBE, NO_WINDOW


class Cancelled(Exception):
    pass


class Job:
    """Penanda pembatalan per sesi + proses anak yang sedang jalan."""

    def __init__(self):
        self.cancelled = threading.Event()
        self._proc = None
        self._lock = threading.Lock()

    def check(self):
        if self.cancelled.is_set():
            raise Cancelled()

    def cancel(self):
        self.cancelled.set()
        with self._lock:
            if self._proc and self._proc.poll() is None:
                self._proc.kill()

    def spawn(self, args, *, cwd=None, stderr=subprocess.STDOUT):
        with self._lock:
            self.check()
            cmd = [str(a) for a in args]
            try:
                self._proc = subprocess.Popen(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=stderr,
                    stdin=subprocess.DEVNULL,
                    cwd=cwd,
                    creationflags=NO_WINDOW,
                )
            except FileNotFoundError as e:
                raise RuntimeError(
                    f"Executable media tidak ditemukan: {cmd[0]}. "
                    "Pastikan FFmpeg/FFprobe terpasang atau atur DEATHCLIPS_FFMPEG / DEATHCLIPS_FFPROBE."
                ) from e
            return self._proc

    def run(self, args, timeout=None, cwd=None, on_progress=None, total_s=None) -> str:
        """Jalankan dan baca progres FFmpeg dari out_time_us bila tersedia."""
        p = self.spawn(args, cwd=cwd)
        progress_mode = "-progress" in [str(a) for a in args]
        tail = []
        deadline = time.time() + timeout if timeout else None
        killer = None
        if deadline:
            killer = threading.Timer(timeout, lambda: p.poll() is None and p.kill())
            killer.start()
        try:
            for raw in p.stdout:
                line = raw.decode("utf-8", errors="replace").rstrip()
                if progress_mode and on_progress and total_s and line.startswith(("out_time_us=", "out_time_ms=")):
                    try:
                        us = int(line.split("=", 1)[1])
                        on_progress(max(0.0, min(1.0, us / 1e6 / total_s)))
                    except ValueError:
                        pass
                    continue
                if progress_mode and re.match(r"^[a-z_0-9]+=", line):
                    continue  # baris -progress lain (frame=, speed=, progress=)
                tail.append(line)
                if len(tail) > 60:
                    del tail[:20]
            p.wait()
        finally:
            p.stdout.close()
            if killer:
                killer.cancel()
        if deadline and time.time() > deadline and p.returncode != 0:
            raise RuntimeError(f"timeout {timeout}s: {args[0]}")
        self.check()
        text = "\n".join(tail)
        if p.returncode != 0:
            raise RuntimeError(text.strip().splitlines()[-1] if text.strip() else f"exit {p.returncode}")
        return text


def display_size(stream):
    """Square-pixel raster after FFmpeg applies the stream display rotation."""
    width, height = int(stream["width"]), int(stream["height"])
    try:
        sar = Fraction(stream.get("sample_aspect_ratio", "1:1").replace(":", "/"))
    except (ValueError, ZeroDivisionError):
        sar = 1
    if sar <= 0:
        sar = 1
    width = max(2, 2 * round(width * sar / 2))
    height = max(2, 2 * round(height / 2))
    angle = next((item["rotation"] for item in stream.get("side_data_list", [])
                  if "rotation" in item), stream.get("tags", {}).get("rotate", 0))
    if abs(float(angle)) % 180 == 90:
        return height, width
    return width, height


def probe(path) -> dict:
    from pathlib import Path
    src = Path(path)
    if not src.is_file():
        raise RuntimeError(f"File video tidak ditemukan: {src}")
    if not Path(FFPROBE).is_file():
        raise RuntimeError(
            f"FFprobe tidak ditemukan di: {FFPROBE}. "
            "Pasang FFmpeg/FFprobe atau atur variabel lingkungan DEATHCLIPS_FFPROBE."
        )
    p = subprocess.run(
        [str(FFPROBE), "-v", "error", "-show_entries",
         "format=duration:stream=index,codec_type,width,height,sample_aspect_ratio,r_frame_rate,avg_frame_rate,duration,channels:"
         "stream_tags=language,rotate:stream_side_data=rotation",
         "-of", "json", str(src)],
        capture_output=True, creationflags=NO_WINDOW,
    )
    if p.returncode != 0:
        raise RuntimeError("ffprobe gagal membaca video: " + p.stderr.decode("utf-8", "replace")[-300:])
    info = json.loads(p.stdout)
    streams = info.get("streams") or []
    v = next((s for s in streams if s.get("codec_type") == "video"), None)
    audios = [s for s in streams if s.get("codec_type") == "audio"]
    if v is None:
        raise RuntimeError("File tidak punya stream video")
    fps_val = 30.0
    for fps_key in ("avg_frame_rate", "r_frame_rate"):
        raw_fps = str(v.get(fps_key) or "")
        if "/" in raw_fps:
            n_str, d_str = raw_fps.split("/", 1)
            try:
                n_f, d_f = float(n_str), float(d_str)
                if n_f > 0 and d_f > 0:
                    fps_val = n_f / d_f
                    break
            except ValueError:
                pass
        elif raw_fps:
            try:
                f = float(raw_fps)
                if f > 0:
                    fps_val = f
                    break
            except ValueError:
                pass
    width, height = display_size(v)
    angle = next(
        (item["rotation"] for item in v.get("side_data_list", []) if "rotation" in item),
        v.get("tags", {}).get("rotate", 0),
    )
    dur_raw = (info.get("format") or {}).get("duration") or v.get("duration")
    if dur_raw is None:
        raise RuntimeError("Durasi video tidak dapat dibaca (media korup atau tidak didukung)")
    try:
        dur_val = float(dur_raw)
    except (TypeError, ValueError) as e:
        raise RuntimeError("Durasi video tidak valid (media korup atau tidak didukung)") from e
    if dur_val <= 0:
        raise RuntimeError("Durasi video nol atau negatif (media korup atau kosong)")
    return {
        "duration": dur_val,
        "width": width,
        "height": height,
        "coded_width": int(v["width"]),
        "coded_height": int(v["height"]),
        "rotation": float(angle or 0),
        "fps": fps_val,
        "has_audio": bool(audios),
        "audio_indexes": [a["index"] for a in audios],
        "audio_streams": [
            {
                "index": a["index"],
                "channels": a.get("channels"),
                "language": (a.get("tags") or {}).get("language"),
            }
            for a in audios
        ],
    }
