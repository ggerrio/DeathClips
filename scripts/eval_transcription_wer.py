"""Local real-media Faster-Whisper WER & background-music preprocessing benchmark.

Evaluates actual installed Faster-Whisper model(s) on locally generated test cases:
1. English speech (clean)
2. English speech + background music (-12 dB)
3. Mixed Indonesian-English speech (clean)
4. Mixed Indonesian-English speech + background music (-12 dB)
5. Speech + background noise (-15 dB)
6. Music-only (hallucination test — target: 0 words)
7. Silence (hallucination test — target: 0 words)

Compares audio_preprocess='original' vs 'speech_filter'.
Normalization for WER: lowercase, strip punctuation, collapse whitespace.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

import config  # noqa: E402
import whisper_local  # noqa: E402
from proc import Job  # noqa: E402


def normalize_text(text: str) -> list[str]:
    clean = re.sub(r"[^\w\s]", " ", (text or "").lower())
    return [w for w in clean.split() if w]


def word_error_rate(ref: str, hyp: str) -> float:
    r = normalize_text(ref)
    h = normalize_text(hyp)
    if not r:
        return 0.0 if not h else 1.0
    dp = [[0] * (len(h) + 1) for _ in range(len(r) + 1)]
    for i in range(len(r) + 1):
        dp[i][0] = i
    for j in range(len(h) + 1):
        dp[0][j] = j
    for i in range(1, len(r) + 1):
        for j in range(1, len(h) + 1):
            cost = 0 if r[i - 1] == h[j - 1] else 1
            dp[i][j] = min(dp[i - 1][j] + 1, dp[i][j - 1] + 1, dp[i - 1][j - 1] + cost)
    return round(dp[len(r)][len(h)] / len(r), 4)


def tts_wav(text: str, out_wav: Path) -> bool:
    ps = (
        "Add-Type -AssemblyName System.Speech; "
        "$sp = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
        f"$sp.SetOutputToWaveFile('{str(out_wav)}'); "
        f"$sp.Speak('{text.replace(chr(39), chr(39)*2)}'); "
        "$sp.Dispose()"
    )
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, timeout=20)
    return out_wav.is_file() and out_wav.stat().st_size > 1000


def make_audio_variant(ffmpeg: Path, speech_wav: Path | None, out_mp4: Path, kind: str) -> None:
    if kind == "clean":
        cmd = [
            str(ffmpeg), "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "color=c=#111827:s=640x360:d=8",
            "-i", str(speech_wav), "-c:v", "libx264", "-c:a", "aac", "-shortest", str(out_mp4),
        ]
    elif kind == "music":
        # Mix speech with synthetic chord pad at -12 dB
        cmd = [
            str(ffmpeg), "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "color=c=#111827:s=640x360:d=8",
            "-i", str(speech_wav),
            "-f", "lavfi", "-i", "sine=frequency=220:duration=8,volume=0.14",
            "-filter_complex", "[1:a][2:a]amix=inputs=2:duration=shortest:normalize=0[aout]",
            "-map", "0:v", "-map", "[aout]", "-c:v", "libx264", "-c:a", "aac", "-shortest", str(out_mp4),
        ]
    elif kind == "noise":
        cmd = [
            str(ffmpeg), "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "color=c=#111827:s=640x360:d=8",
            "-i", str(speech_wav),
            "-f", "lavfi", "-i", "anoisesrc=color=pink:duration=8:amplitude=0.05",
            "-filter_complex", "[1:a][2:a]amix=inputs=2:duration=shortest:normalize=0[aout]",
            "-map", "0:v", "-map", "[aout]", "-c:v", "libx264", "-c:a", "aac", "-shortest", str(out_mp4),
        ]
    elif kind == "music_only":
        cmd = [
            str(ffmpeg), "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "color=c=#111827:s=640x360:d=5",
            "-f", "lavfi", "-i", "sine=frequency=261:duration=5,volume=0.25",
            "-c:v", "libx264", "-c:a", "aac", "-shortest", str(out_mp4),
        ]
    else:  # silence
        cmd = [
            str(ffmpeg), "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "color=c=#111827:s=640x360:d=4",
            "-f", "lavfi", "-i", "anullsrc=r=16000:cl=mono:d=4",
            "-c:v", "libx264", "-c:a", "aac", "-shortest", str(out_mp4),
        ]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    if res.returncode != 0:
        raise RuntimeError(f"FFmpeg failed ({kind}): {res.stderr}")


def run_benchmark():
    installed = [k for k in whisper_local.MODELS if whisper_local.installed(k)]
    if not installed:
        print(json.dumps({"ok": False, "error": "No Whisper model installed locally"}))
        return
    model_name = "base" if "base" in installed else installed[0]
    ffmpeg = Path(config.FFMPEG)

    en_ref = "Hello everyone welcome to local video clipping studio for short form creators"
    mixed_ref = "Jadi basically kita harus improve workflow ini karena sistemnya sudah working properly"

    results = []
    with tempfile.TemporaryDirectory(prefix="klipku-wer-") as tmp:
        td = Path(tmp)
        en_wav = td / "en.wav"
        mx_wav = td / "mixed.wav"
        assert tts_wav(en_ref, en_wav), "SAPI TTS failed for English"
        assert tts_wav(mixed_ref, mx_wav), "SAPI TTS failed for Mixed ID/EN"

        cases = [
            ("en_clean", en_wav, "clean", en_ref, "en"),
            ("en_music", en_wav, "music", en_ref, "en"),
            ("en_noise", en_wav, "noise", en_ref, "en"),
            ("mixed_clean", mx_wav, "clean", mixed_ref, "mixed"),
            ("mixed_music", mx_wav, "music", mixed_ref, "mixed"),
            ("music_only", None, "music_only", "", "mixed"),
            ("silence", None, "silence", "", "mixed"),
        ]

        for label, wav, kind, ref, lang_mode in cases:
            mp4 = td / f"{label}.mp4"
            make_audio_variant(ffmpeg, wav, mp4, kind)
            row = {"case": label, "lang_mode": lang_mode, "ref": ref, "runs": {}}
            for prep in ("original", "speech_filter"):
                tr = whisper_local.transcribe_offline(
                    mp4, 8.0, model_name, lang_mode, Job(), lambda *a, **k: None, audio_preprocess=prep,
                )
                hyp = " ".join(sg["text"] for sg in tr["segments"]).strip()
                row["runs"][prep] = {
                    "status": tr["status"],
                    "hyp": hyp,
                    "word_count": len(tr["words"]),
                    "wer": word_error_rate(ref, hyp) if ref else (0.0 if not hyp else 1.0),
                    "duration_s": tr["duration_s"],
                }
            results.append(row)

    print(json.dumps({"ok": True, "model": model_name, "installed_models": installed, "results": results}, indent=2))


if __name__ == "__main__":
    run_benchmark()
