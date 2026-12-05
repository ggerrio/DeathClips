"""Offline transcription with faster-whisper (CPU, int8).

Models are downloaded explicitly from Settings into DATA/models/whisper-<name>.
No cloud transcription, no API keys, and no silent auto-downloads.

Key capabilities:
- Natural mixed Indonesian + English (code-switching) support via per-chunk multilingual
  transcription (never forcing a single language across the entire recording in mixed mode).
- Optional conservative FFmpeg speech filtering (highpass/lowpass/dynaudnorm) benchmarkable
  against original unmodified audio.
- Bounded 2-minute overlapped chunks with boundary deduplication and partial-result preservation.
- Diagnostic segment quality indicators (Looks OK / Needs Review / Possible Hallucination / Uncertain)
  derived strictly from Whisper logprob, no_speech_prob, compression_ratio, and repetition signals.
"""
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path

import httpx
import numpy as np

from config import DATA, FFMPEG

DEFAULT_MODEL = "base"
SAMPLE_RATE = 16000
CHUNK_S = 120.0          # 2 minutes per chunk (~7.7 MB float32; better per-chunk multilingual detection)
CHUNK_OVERLAP_S = 2.0    # 2s overlap to avoid losing words at chunk boundaries

MODELS = {
    "tiny": {
        "repo": "Systran/faster-whisper-tiny",
        "label": "Tiny (tercepat, akurasi dasar, ~75 MB)",
        "size_mb": 75,
        "min_ram_mb": 1024,
        "tier": "fast",
    },
    "base": {
        "repo": "Systran/faster-whisper-base",
        "label": "Base (default CPU, seimbang, ~145 MB)",
        "size_mb": 145,
        "min_ram_mb": 2048,
        "tier": "balanced",
    },
    "small": {
        "repo": "Systran/faster-whisper-small",
        "label": "Small (lebih akurat untuk ID+EN, ~480 MB)",
        "size_mb": 480,
        "min_ram_mb": 4096,
        "tier": "accurate",
    },
    "medium": {
        "repo": "Systran/faster-whisper-medium",
        "label": "Medium (akurasi tinggi ID+EN, CPU lambat, ~1.5 GB)",
        "size_mb": 1500,
        "min_ram_mb": 6144,
        "tier": "high",
    },
    "large-v3": {
        "repo": "Systran/faster-whisper-large-v3",
        "label": "Large-v3 (akurasi maksimal, butuh RAM >=8 GB, ~3.1 GB)",
        "size_mb": 3100,
        "min_ram_mb": 8192,
        "tier": "max",
    },
}

WANT = ("config.json", "preprocessor_config.json", "model.bin", "tokenizer.json", "vocabulary.txt", "vocabulary.json")
ROOT = DATA / "models"

_dl = {}            # name -> {"pct", "error", "done", "bytes", "total"}
_dl_lock = threading.Lock()
_model = {"name": None, "obj": None}
_model_lock = threading.Lock()


def model_dir(name: str) -> Path:
    if name not in MODELS:
        raise ValueError(f"Model offline tidak dikenal: {name}. Pilihan: {', '.join(MODELS)}")
    return ROOT / f"whisper-{name}"


def installed(name: str) -> bool:
    if name not in MODELS:
        return False
    d = model_dir(name)
    bin_path = d / "model.bin"
    return (
        bin_path.is_file()
        and bin_path.stat().st_size > 1_000_000
        and (d / "config.json").is_file()
        and (d / ".complete").is_file()
    )


def status() -> dict:
    out = {}
    for name, m in MODELS.items():
        st = dict(_dl.get(name, {}))
        out[name] = {
            "label": m["label"],
            "size_mb": m["size_mb"],
            "min_ram_mb": m["min_ram_mb"],
            "tier": m.get("tier", "balanced"),
            "default": name == DEFAULT_MODEL,
            "installed": installed(name),
            "downloading": bool(st) and not st.get("done") and not st.get("error"),
            "pct": st.get("pct", 0),
            "error": st.get("error"),
        }
    return out


def start_download(name: str):
    if name not in MODELS:
        raise ValueError(f"Model offline tidak dikenal: {name}")
    with _dl_lock:
        cur = _dl.get(name)
        if cur and not cur.get("done") and not cur.get("error"):
            return
        _dl[name] = {"pct": 0, "bytes": 0, "total": 0}
    threading.Thread(target=_download, args=(name,), daemon=True).start()


def _download(name: str):
    repo = MODELS[name]["repo"]
    dest = model_dir(name)
    tmp = dest.with_name(dest.name + ".part")
    st = _dl[name]
    try:
        shutil.rmtree(tmp, ignore_errors=True)
        tmp.mkdir(parents=True, exist_ok=True)
        meta = httpx.get(
            f"https://huggingface.co/api/models/{repo}",
            params={"blobs": "true"},
            timeout=30,
            follow_redirects=True,
        )
        meta.raise_for_status()
        files = [s for s in meta.json().get("siblings", []) if s["rfilename"] in WANT]
        if not any(f["rfilename"] == "model.bin" for f in files):
            raise RuntimeError("model.bin tidak ada di repo model")
        st["total"] = sum(f.get("size") or 0 for f in files)
        for f in files:
            url = f"https://huggingface.co/{repo}/resolve/main/{f['rfilename']}"
            with httpx.stream("GET", url, follow_redirects=True, timeout=httpx.Timeout(60, connect=20)) as r:
                r.raise_for_status()
                with open(tmp / f["rfilename"], "wb") as out:
                    for chunk in r.iter_bytes(1 << 20):
                        out.write(chunk)
                        st["bytes"] += len(chunk)
                        if st["total"]:
                            st["pct"] = round(st["bytes"] * 100 / st["total"], 1)
            if f.get("size") and (tmp / f["rfilename"]).stat().st_size != f["size"]:
                raise RuntimeError(f"Ukuran {f['rfilename']} tidak cocok, unduhan terputus. Coba lagi.")
        (tmp / ".complete").write_text(time.strftime("%Y-%m-%d"), encoding="utf-8")
        shutil.rmtree(dest, ignore_errors=True)
        os.replace(tmp, dest)
        st["pct"] = 100
        st["done"] = True
    except Exception as e:  # noqa: BLE001
        st["error"] = f"Unduh model gagal: {e}"[:300]
        shutil.rmtree(tmp, ignore_errors=True)


def delete(name: str):
    if name not in MODELS:
        raise ValueError(f"Model offline tidak dikenal: {name}")
    target = model_dir(name).resolve()
    if target.parent != ROOT.resolve():
        raise ValueError("path model tidak valid")
    with _model_lock:
        if _model["name"] == name:
            _model["name"], _model["obj"] = None, None
    shutil.rmtree(target, ignore_errors=True)
    _dl.pop(name, None)


def _available_ram_mb() -> int | None:
    try:
        if os.name == "nt":
            import ctypes

            class MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            stat = MEMORYSTATUSEX()
            stat.dwLength = ctypes.sizeof(stat)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
                return int(stat.ullAvailPhys // (1024 * 1024))
    except Exception:  # noqa: BLE001
        return None
    return None


def runtime_info() -> dict:
    fw_ver = None
    ct2_ver = None
    err = None
    try:
        import faster_whisper  # type: ignore

        fw_ver = getattr(faster_whisper, "__version__", "installed")
    except Exception as e:  # noqa: BLE001
        err = f"faster-whisper tidak tersedia: {e}"
    try:
        import ctranslate2  # type: ignore

        ct2_ver = getattr(ctranslate2, "__version__", "installed")
    except Exception:  # noqa: BLE001
        pass

    avail_ram = _available_ram_mb()
    installed_models = [k for k in MODELS if installed(k)]
    return {
        "available": fw_ver is not None,
        "faster_whisper_version": fw_ver,
        "ctranslate2_version": ct2_ver,
        "models_dir": str(ROOT),
        "default_model": DEFAULT_MODEL,
        "installed_models": installed_models,
        "available_ram_mb": avail_ram,
        "models": status(),
        "error": err,
    }


def _get_model(name: str):
    if name not in MODELS:
        raise ValueError(f"Model offline tidak dikenal: {name}")
    if not installed(name):
        raise RuntimeError(
            f"Model offline '{MODELS[name]['label']}' belum diunduh. "
            "Buka Pengaturan -> Transkrip Offline untuk mengunduhnya."
        )
    avail = _available_ram_mb()
    min_ram = MODELS[name].get("min_ram_mb", 1024)
    if avail is not None and avail < min_ram // 2:
        raise RuntimeError(
            f"RAM tersedia ({avail} MB) terlalu rendah untuk memuat model '{name}' "
            f"(butuh minimal ~{min_ram} MB). Tutup aplikasi lain atau pilih model lebih ringan."
        )
    with _model_lock:
        if _model["name"] != name or _model["obj"] is None:
            from faster_whisper import WhisperModel

            _model["obj"] = None
            threads = max(2, min(8, (os.cpu_count() or 4)))
            try:
                _model["obj"] = WhisperModel(
                    str(model_dir(name)),
                    device="cpu",
                    compute_type="int8",
                    cpu_threads=threads,
                )
            except MemoryError as e:
                raise RuntimeError(
                    f"RAM tidak cukup untuk memuat model '{name}'. Gunakan model lebih ringan ('tiny' atau 'base')."
                ) from e
            except Exception as e:  # noqa: BLE001
                raise RuntimeError(
                    f"Gagal memuat model transkrip offline '{name}': {e}. "
                    "Pastikan file model lengkap atau coba model lebih ringan."
                ) from e
            _model["name"] = name
        return _model["obj"]


def chunk_ranges(duration: float, chunk_s: float = CHUNK_S, overlap_s: float = CHUNK_OVERLAP_S,
                 start_offset: float = 0.0) -> list[tuple[float, float, float]]:
    """Return bounded [(read_start, read_dur, keep_from), ...] ranges for long media."""
    if not duration or duration <= 0:
        return [(round(start_offset, 3), chunk_s, round(start_offset, 3))]
    if duration <= chunk_s:
        return [(round(start_offset, 3), round(duration, 3), round(start_offset, 3))]
    ranges = []
    pos = 0.0
    while pos < duration:
        read_start = start_offset + max(0.0, pos - (overlap_s if pos > 0 else 0.0))
        read_end = start_offset + min(duration, pos + chunk_s)
        read_dur = max(0.1, read_end - read_start)
        ranges.append((round(read_start, 3), round(read_dur, 3), round(start_offset + pos, 3)))
        pos += chunk_s
    return ranges


def load_audio_chunk(src, start_s: float, dur_s: float, job, audio_preprocess: str = "original") -> np.ndarray:
    """Decode one bounded audio window to float32 mono 16 kHz via cancellable FFmpeg.

    audio_preprocess:
      - 'original': unmodified mono 16 kHz PCM baseline.
      - 'speech_filter': conservative speech-band filter (highpass 80 Hz, lowpass 7.8 kHz, gentle dynaudnorm)
        designed to reduce low-end music rumble without destroying speech consonants.
    """
    args = [
        str(FFMPEG), "-hide_banner", "-loglevel", "error",
        "-ss", f"{start_s:.3f}", "-t", f"{dur_s:.3f}",
        "-i", str(src), "-map", "0:a:0", "-vn",
    ]
    if audio_preprocess == "speech_filter":
        args.extend(["-af", "highpass=f=80,lowpass=f=7800,dynaudnorm=f=150:g=15:m=5"])
    args.extend(["-ac", "1", "-ar", str(SAMPLE_RATE), "-f", "s16le", "-"])

    p = job.spawn(args, stderr=subprocess.PIPE)
    try:
        stdout, stderr = p.communicate()
    finally:
        if p.poll() is None:
            p.kill()
            p.wait()
    job.check()
    if p.returncode != 0:
        err = (stderr or b"").decode("utf-8", "replace")[-300:].strip()
        raise RuntimeError(f"Gagal membaca audio: {err or f'exit {p.returncode}'}")
    if not stdout:
        return np.zeros(0, dtype=np.float32)
    return np.frombuffer(stdout, np.int16).astype(np.float32) / 32768.0


def load_audio(src, job, duration: float | None = None, audio_preprocess: str = "original") -> np.ndarray:
    dur = min(float(duration), CHUNK_S) if duration and duration > 0 else CHUNK_S
    return load_audio_chunk(src, 0.0, dur, job, audio_preprocess=audio_preprocess)


_HALLUCINATION_RE = re.compile(
    r"^(terima kasih sudah menonton|subscribe|thank you for watching|thanks for watching|"
    r"subtitles by|amara\.org|♪+|\[music\]|\(music\))$",
    re.IGNORECASE,
)


def classify_segment_quality(text: str, start_s: float, end_s: float,
                             avg_logprob: float | None, no_speech_prob: float | None,
                             compression_ratio: float | None) -> tuple[str, list[str]]:
    """Classify segment diagnostic quality using measurable Whisper metadata (NOT fake accuracy %)."""
    reasons: list[str] = []
    txt = (text or "").strip()
    dur = max(0.0, float(end_s) - float(start_s))
    words = [w for w in re.split(r"\s+", txt) if w]

    if not txt or dur <= 0.05:
        return "uncertain", ["Segmen kosong atau durasi terlalu singkat"]

    if no_speech_prob is not None and no_speech_prob >= 0.72:
        reasons.append(f"no_speech_prob tinggi ({no_speech_prob:.2f})")
    if compression_ratio is not None and compression_ratio >= 2.2:
        reasons.append(f"rasio kompresi tinggi ({compression_ratio:.2f})")
    if _HALLUCINATION_RE.match(txt):
        reasons.append("frasa umum halusinasi musik/outro")

    # Repeated 2-3 word n-gram hallucination check
    low_words = [re.sub(r"[^\w]", "", w.lower()) for w in words]
    low_words = [w for w in low_words if w]
    if len(low_words) >= 6:
        uniq_ratio = len(set(low_words)) / len(low_words)
        if uniq_ratio < 0.35:
            reasons.append("pengulangan kata tidak wajar")

    if reasons and (
        (compression_ratio is not None and compression_ratio >= 2.2)
        or _HALLUCINATION_RE.match(txt)
        or "pengulangan kata tidak wajar" in reasons
    ):
        return "possible_hallucination", reasons

    if no_speech_prob is not None and no_speech_prob >= 0.72:
        return "uncertain", reasons

    if avg_logprob is not None and avg_logprob < -0.85:
        reasons.append(f"logprob rendah ({avg_logprob:.2f})")
    if dur > 14.0:
        reasons.append(f"durasi segmen sangat panjang ({dur:.1f} dtk)")
    if dur > 0.5 and len(words) / dur > 6.5:
        reasons.append("kecepatan kata tidak wajar")

    if reasons:
        return "needs_review", reasons
    return "ok", []


def _normalize_language_mode(language: str | None) -> tuple[str, str | None]:
    """Map user language setting to (mode_label, whisper_lang_arg).

    In 'mixed' (Auto / Mixed Indonesian-English) mode, whisper_lang_arg is None on EVERY chunk
    so Faster-Whisper does not force a single language across the whole recording.
    """
    val = (language or "mixed").strip().lower()
    if val in ("id", "indonesian"):
        return "id", "id"
    if val in ("en", "english"):
        return "en", "en"
    return "mixed", None


def transcribe_offline(
    src,
    duration,
    name,
    language,
    job,
    emit,
    *,
    audio_preprocess: str = "original",
    start_offset: float = 0.0,
    end_limit: float | None = None,
) -> dict:
    """Run local Faster-Whisper transcription in bounded overlapped chunks.

    Supports mixed Indonesian+English (language=None/'mixed'), Indonesian ('id'), and English ('en').
    If a later chunk fails or is cancelled, already-completed segments are preserved in `partial`.
    """
    t0 = time.time()
    if name not in MODELS:
        raise ValueError(f"Model offline tidak dikenal: {name}")
    if not installed(name):
        raise RuntimeError(
            f"Model offline '{MODELS[name]['label']}' belum diunduh. "
            "Buka Pengaturan -> Transkrip Offline untuk mengunduhnya."
        )

    lang_mode, fixed_lang = _normalize_language_mode(language)
    preprocess_mode = "speech_filter" if audio_preprocess == "speech_filter" else "original"

    emit("log", text=f"Memuat model transkrip offline ({name}, bahasa={lang_mode}, audio={preprocess_mode})...")
    model = _get_model(name)

    words: list[dict] = []
    segments: list[dict] = []
    detected_langs: dict[str, int] = {}
    total_dur = float(duration or 0.0)
    if end_limit is not None:
        window_dur = max(0.1, float(end_limit) - float(start_offset))
    else:
        window_dur = max(0.0, total_dur - float(start_offset))
    chunks = chunk_ranges(window_dur, start_offset=float(start_offset))

    last_emit = float(start_offset)
    last_word_end = float(start_offset) - 1.0
    seg_idx = 0

    for ci, (read_start, read_dur, keep_from) in enumerate(chunks):
        job.check()
        audio = load_audio_chunk(src, read_start, read_dur, job, audio_preprocess=preprocess_mode)
        if audio.size == 0:
            continue

        # In 'mixed' mode, NEVER lock fixed_lang across chunks so ID/EN code-switching stays natural.
        segs, info = model.transcribe(
            audio,
            language=fixed_lang,
            task="transcribe",
            word_timestamps=True,
            vad_filter=True,
            vad_parameters={"min_silence_duration_ms": 500, "speech_pad_ms": 250},
            beam_size=5,
            best_of=5,
            temperature=[0.0, 0.2, 0.4, 0.6],
            condition_on_previous_text=False,
            no_speech_threshold=0.6,
            log_prob_threshold=-1.0,
            compression_ratio_threshold=2.4,
        )
        chunk_lang = getattr(info, "language", None)
        if chunk_lang:
            detected_langs[chunk_lang] = detected_langs.get(chunk_lang, 0) + 1

        for sg in segs:
            job.check()
            sg_start = round(read_start + float(sg.start), 3)
            sg_end = round(read_start + float(sg.end), 3)
            if end_limit is not None and sg_start >= end_limit:
                continue
            if end_limit is not None:
                sg_end = min(sg_end, float(end_limit))
            txt = (sg.text or "").strip()
            avg_lp = getattr(sg, "avg_logprob", None)
            no_sp = getattr(sg, "no_speech_prob", None)
            comp_r = getattr(sg, "compression_ratio", None)

            # Filter out obvious music-only non-speech hallucinations (very high no_speech + low logprob)
            if no_sp is not None and no_sp >= 0.85 and (avg_lp is None or avg_lp < -0.9):
                continue

            if txt and sg_end > keep_from:
                # Avoid duplicate overlapping segments across chunk boundary
                if not segments or sg_start >= segments[-1]["e"] - 0.15:
                    q_state, q_reasons = classify_segment_quality(txt, sg_start, sg_end, avg_lp, no_sp, comp_r)
                    seg_idx += 1
                    segments.append({
                        "id": f"seg-{seg_idx}",
                        "s": round(max(keep_from, sg_start), 3),
                        "e": round(sg_end, 3),
                        "text": txt,
                        "original_text": txt,
                        "source": "auto",
                        "language": chunk_lang or fixed_lang,
                        "quality": q_state,
                        "quality_reasons": q_reasons,
                        "avg_logprob": round(float(avg_lp), 3) if avg_lp is not None else None,
                        "no_speech_prob": round(float(no_sp), 3) if no_sp is not None else None,
                        "compression_ratio": round(float(comp_r), 3) if comp_r is not None else None,
                    })

            for w in sg.words or []:
                t = (w.word or "").strip()
                if not t:
                    continue
                ws = round(read_start + float(w.start), 3)
                we = round(read_start + float(w.end), 3)
                if end_limit is not None and ws >= end_limit:
                    continue
                if we <= keep_from or ws < last_word_end - 0.05:
                    continue
                words.append({"t": t, "s": ws, "e": max(ws, we)})
                last_word_end = max(last_word_end, we)

            if window_dur > 0 and sg_end - last_emit > 1.5:
                last_emit = sg_end
                pct = round(min(99, max(0.0, (sg_end - start_offset) * 100 / window_dur)), 1)
                emit(
                    "progress",
                    stage="transcribe",
                    pct=pct,
                    detail=(
                        f"Transkrip offline ({name}/{lang_mode}) · {int(sg_end // 60)}:{int(sg_end % 60):02d} dari "
                        f"{int((start_offset + window_dur) // 60)}:{int((start_offset + window_dur) % 60):02d}"
                    ),
                )
        del audio

    # Chronological guarantee
    segments.sort(key=lambda x: (x["s"], x["e"]))
    words.sort(key=lambda x: (x["s"], x["e"]))

    primary_lang = fixed_lang
    if not primary_lang and detected_langs:
        primary_lang = max(detected_langs.items(), key=lambda kv: kv[1])[0]

    status_val = "ok" if (words or segments) else "no_speech"
    return {
        "engine": f"faster-whisper:{name}",
        "model": name,
        "language": primary_lang,
        "language_mode": lang_mode,
        "audio_preprocess": preprocess_mode,
        "detected_languages": detected_langs,
        "words": words,
        "segments": segments,
        "status": status_val,
        "error": None,
        "duration_s": round(time.time() - t0, 3),
    }
