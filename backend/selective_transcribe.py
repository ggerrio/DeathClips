"""Selective Candidate-First Transcription & Post-Transcription Re-Scoring for DEATH Clips.

Instead of transcribing an entire 1–2 hour source video up front, Smart Clipping Mode:
  1. Merges padded candidate time ranges into minimal non-overlapping windows.
  2. Checks a deterministic local cache (DATA/cache/transcripts/) before running Faster-Whisper.
  3. Transcribes ONLY those candidate windows sequentially via fast FFmpeg -ss seeking.
  4. Maps all word & segment timestamps directly onto the original source timeline.
  5. Re-scores preliminary candidates using real transcribed speech (sentence completeness,
     opening hook density, conversational flow) while preserving preliminary vs. final scores.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from pathlib import Path

from config import DATA
from proc import Cancelled, Job


def cache_dir() -> Path:
    d = DATA / "cache" / "transcripts"
    d.mkdir(parents=True, exist_ok=True)
    return d


def merge_transcription_windows(
    candidates: list[dict],
    source_dur: float,
    pad_s: float = 3.0,
    merge_gap_s: float = 1.0,
) -> list[dict]:
    """Expand candidate ranges with contextual padding and merge overlapping/adjacent windows.

    Guarantees that overlapping candidates never trigger duplicate Faster-Whisper runs.
    """
    dur = max(0.0, float(source_dur or 0.0))
    pad = max(0.0, min(15.0, float(pad_s)))
    gap = max(0.0, float(merge_gap_s))

    raw = []
    for idx, c in enumerate(candidates or []):
        s0 = max(0.0, float(c.get("start_s", 0.0)) - pad)
        e0 = float(c.get("end_s", s0)) + pad
        if dur > 0:
            e0 = min(dur, e0)
        if e0 - s0 >= 0.2:
            raw.append({"start_s": round(s0, 3), "end_s": round(e0, 3), "candidate_indices": [idx]})

    raw.sort(key=lambda w: (w["start_s"], w["end_s"]))
    merged: list[dict] = []
    for w in raw:
        if merged and w["start_s"] <= merged[-1]["end_s"] + gap:
            merged[-1]["end_s"] = round(max(merged[-1]["end_s"], w["end_s"]), 3)
            merged[-1]["candidate_indices"].extend(w["candidate_indices"])
        else:
            merged.append(w)

    for w in merged:
        w["duration_s"] = round(max(0.0, w["end_s"] - w["start_s"]), 3)
    return merged


def _window_cache_key(
    src: Path,
    start_s: float,
    end_s: float,
    model_name: str,
    language: str | None,
    audio_preprocess: str,
) -> str:
    st = src.stat()
    payload = f"{src.name}|{st.st_size}|{st.st_mtime_ns}|{start_s:.2f}|{end_s:.2f}|{model_name}|{language or 'mixed'}|{audio_preprocess}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:32]


def transcribe_candidate_windows(
    src: Path,
    source_dur: float,
    candidates: list[dict],
    model_name: str,
    language: str | None,
    job: Job,
    emit,
    *,
    pad_s: float = 3.0,
    audio_preprocess: str = "original",
    use_cache: bool = True,
) -> dict:
    """Transcribe ONLY the merged padded candidate windows using local Faster-Whisper."""
    import whisper_local

    t0 = time.time()
    windows = merge_transcription_windows(candidates, source_dur, pad_s=pad_s)
    total_selected_s = round(sum(w["duration_s"] for w in windows), 3)

    if not windows:
        return {
            "engine": f"faster-whisper:{model_name}",
            "model": model_name,
            "language": language,
            "words": [],
            "segments": [],
            "status": "no_speech",
            "error": None,
            "duration_s": 0.0,
            "selective_meta": {
                "mode": "smart",
                "window_count": 0,
                "candidate_count": len(candidates),
                "source_duration_s": round(float(source_dur or 0.0), 3),
                "selected_duration_s": 0.0,
                "transcribed_duration_s": 0.0,
                "cache_hits": 0,
                "window_errors": [],
            },
        }

    if not whisper_local.installed(model_name):
        err_msg = (
            f"Model offline '{whisper_local.MODELS.get(model_name, {}).get('label', model_name)}' belum diunduh. "
            "Buka Pengaturan -> Transkrip Offline untuk mengunduhnya."
        )
        return {
            "engine": f"faster-whisper:{model_name}",
            "model": model_name,
            "language": language,
            "words": [],
            "segments": [],
            "status": "error",
            "error": err_msg,
            "duration_s": 0.0,
            "selective_meta": {
                "mode": "smart",
                "window_count": len(windows),
                "candidate_count": len(candidates),
                "source_duration_s": round(float(source_dur or 0.0), 3),
                "selected_duration_s": total_selected_s,
                "transcribed_duration_s": 0.0,
                "cache_hits": 0,
                "window_errors": [err_msg],
            },
        }

    all_words: list[dict] = []
    all_segments: list[dict] = []
    detected_langs: dict[str, int] = {}
    cache_hits = 0
    transcribed_dur_s = 0.0
    window_errors: list[str] = []
    cdir = cache_dir()

    n_win = len(windows)
    for wi, win in enumerate(windows, start=1):
        job.check()
        ws, we = win["start_s"], win["end_s"]
        base_pct = ((wi - 1) / n_win) * 100.0
        emit(
            "progress",
            stage="transcribe",
            pct=round(base_pct, 1),
            detail=(
                f"Transkrip kandidat {wi}/{n_win} ({int(ws // 60)}:{int(ws % 60):02d}–{int(we // 60)}:{int(we % 60):02d}) · "
                f"{total_selected_s / 60.0:.1f} mnt dari {float(source_dur or 0.0) / 60.0:.1f} mnt sumber"
            ),
            candidates_found=len(candidates),
            candidates_transcribed=wi - 1,
            source_duration_s=round(float(source_dur or 0.0), 1),
            selected_duration_s=total_selected_s,
        )

        key = _window_cache_key(src, ws, we, model_name, language, audio_preprocess)
        cfile = cdir / f"{key}.json"
        win_res = None

        if use_cache and cfile.is_file():
            try:
                win_res = json.loads(cfile.read_text(encoding="utf-8"))
                cache_hits += 1
            except Exception:  # noqa: BLE001
                win_res = None

        if win_res is None:
            def _win_emit(kind, **kw):
                if kind == "progress":
                    sub_pct = float(kw.get("pct") or 0.0) / 100.0
                    overall = ((wi - 1 + sub_pct) / n_win) * 100.0
                    emit(
                        "progress",
                        stage="transcribe",
                        pct=round(min(99.0, overall), 1),
                        detail=f"Transkrip kandidat {wi}/{n_win} ({int(ws // 60)}:{int(ws % 60):02d}–{int(we // 60)}:{int(we % 60):02d})",
                        candidates_found=len(candidates),
                        candidates_transcribed=wi - 1,
                        source_duration_s=round(float(source_dur or 0.0), 1),
                        selected_duration_s=total_selected_s,
                    )

            try:
                win_res = whisper_local.transcribe_offline(
                    src,
                    source_dur,
                    model_name,
                    language,
                    job,
                    _win_emit,
                    audio_preprocess=audio_preprocess,
                    start_offset=ws,
                    end_limit=we,
                )
                transcribed_dur_s += win["duration_s"]
                if use_cache:
                    try:
                        cache_payload = json.dumps(
                            {
                                "words": win_res.get("words") or [],
                                "segments": win_res.get("segments") or [],
                                "language": win_res.get("language"),
                                "detected_languages": win_res.get("detected_languages") or {},
                            },
                            ensure_ascii=False,
                        )
                        cfile.write_text(cache_payload, encoding="utf-8")
                        det_lang = win_res.get("language")
                        if det_lang and det_lang != (language or "mixed"):
                            det_key = _window_cache_key(src, ws, we, model_name, det_lang, audio_preprocess)
                            (cdir / f"{det_key}.json").write_text(cache_payload, encoding="utf-8")
                    except OSError:
                        pass
            except Cancelled:
                raise
            except Exception as exc:  # noqa: BLE001  isolate per-window failures
                window_errors.append(f"Window {wi} ({ws:.1f}-{we:.1f}s): {str(exc)[:180]}")
                continue

        if win_res:
            all_words.extend(win_res.get("words") or [])
            all_segments.extend(win_res.get("segments") or [])
            for k_lang, cnt in (win_res.get("detected_languages") or {}).items():
                detected_langs[k_lang] = detected_langs.get(k_lang, 0) + int(cnt)
            if win_res.get("language") and not (win_res.get("detected_languages")):
                lg = win_res["language"]
                detected_langs[lg] = detected_langs.get(lg, 0) + 1

    # Deduplicate & sort chronologically on the original source timeline
    all_words.sort(key=lambda w: (float(w["s"]), float(w["e"])))
    dedup_words: list[dict] = []
    for w in all_words:
        if dedup_words and abs(float(w["s"]) - float(dedup_words[-1]["s"])) < 0.04 and w["t"] == dedup_words[-1]["t"]:
            continue
        dedup_words.append(w)

    all_segments.sort(key=lambda sg: (float(sg["s"]), float(sg["e"])))
    dedup_segs: list[dict] = []
    for idx, sg in enumerate(all_segments, start=1):
        if dedup_segs and abs(float(sg["s"]) - float(dedup_segs[-1]["s"])) < 0.08 and sg.get("text") == dedup_segs[-1].get("text"):
            continue
        item = dict(sg)
        item["id"] = f"seg-{len(dedup_segs) + 1}"
        dedup_segs.append(item)

    primary_lang = language if (language and language not in ("auto", "mixed")) else (
        max(detected_langs.items(), key=lambda kv: kv[1])[0] if detected_langs else None
    )
    status_val = "ok" if (dedup_words or dedup_segs) else ("error" if (window_errors and len(window_errors) == n_win) else "no_speech")

    emit(
        "progress",
        stage="transcribe",
        pct=100.0,
        detail=(
            f"Transkrip selektif selesai: {n_win} jendela ({total_selected_s / 60.0:.1f} mnt · "
            f"{len(dedup_words)} kata · cache {cache_hits}/{n_win})"
        ),
        candidates_found=len(candidates),
        candidates_transcribed=n_win,
        source_duration_s=round(float(source_dur or 0.0), 1),
        selected_duration_s=total_selected_s,
    )

    return {
        "engine": f"faster-whisper:{model_name}",
        "model": model_name,
        "language": primary_lang,
        "words": dedup_words,
        "segments": dedup_segs,
        "status": status_val,
        "error": "; ".join(window_errors[:3]) if window_errors else None,
        "duration_s": round(time.time() - t0, 3),
        "selective_meta": {
            "mode": "smart",
            "window_count": n_win,
            "candidate_count": len(candidates),
            "source_duration_s": round(float(source_dur or 0.0), 3),
            "selected_duration_s": total_selected_s,
            "transcribed_duration_s": round(transcribed_dur_s, 3),
            "cache_hits": cache_hits,
            "window_errors": window_errors,
        },
    }


_HOOK_RE = re.compile(r"(\?|!|\b(kenapa|mengapa|rahasia|cara|jangan|terbaik|why|how|secret|never|best|stop|truth|mistake)\b|\d+)", re.I)


def rescore_candidates_with_transcript(candidates: list[dict], words: list[dict], target_count: int) -> list[dict]:
    """Perform post-transcription content analysis on each candidate using ONLY real transcribed words.

    Preserves `preliminary_score` and computes `final_score` cleanly without fabricating content.
    """
    enriched: list[dict] = []
    for c in candidates:
        item = dict(c)
        prelim = int(item.get("score_total") or 50)
        item["preliminary_score"] = prelim
        cs, ce = float(item["start_s"]), float(item["end_s"])
        dur = max(1.0, ce - cs)
        c_words = [w for w in words if float(w["e"]) > cs and float(w["s"]) < ce]
        n_words = len(c_words)

        if n_words == 0:
            item["final_score"] = prelim
            item["transcript_word_count"] = 0
            item["transcript_excerpt"] = ""
            item["content_confidence"] = "uncertain_no_transcript"
            enriched.append(item)
            continue

        # 1. Conversational speech density (ideal ~1.6..3.8 words/sec)
        wps = n_words / dur
        density_score = 100.0 if 1.6 <= wps <= 3.8 else max(25.0, 100.0 - abs(wps - 2.6) * 28.0)

        # 2. Opening hook strength in first 5s
        opening_words = [w["t"] for w in c_words if float(w["s"]) <= cs + 5.0]
        opening_txt = " ".join(opening_words)
        hook_hits = len(_HOOK_RE.findall(opening_txt))
        hook_score = min(100.0, 48.0 + len(opening_words) * 2.5 + hook_hits * 16.0)

        # 3. Sentence completeness (ends on punctuation or clean pause near end)
        last_txt = c_words[-1]["t"].strip()
        ends_clean = bool(re.search(r"[.?!…]$", last_txt)) or (ce - float(c_words[-1]["e"]) >= 0.35)
        completeness_score = 88.0 if ends_clean else 58.0

        content_score = round(0.40 * density_score + 0.35 * hook_score + 0.25 * completeness_score)
        final_score = max(1, min(100, round(0.55 * prelim + 0.45 * content_score)))

        excerpt = " ".join(w["t"] for w in c_words[:18]).strip()
        item["final_score"] = final_score
        item["score_total"] = final_score
        item["score_hook"] = max(1, min(100, round(0.5 * int(item.get("score_hook") or 50) + 0.5 * hook_score)))
        item["score_value"] = max(1, min(100, round(0.5 * int(item.get("score_value") or 50) + 0.5 * completeness_score)))
        item["transcript_word_count"] = n_words
        item["transcript_excerpt"] = excerpt
        item["content_confidence"] = "scored_with_transcript"
        base_reason = (item.get("reason") or "").strip()
        tr_note = f"Transkrip {n_words} kata ({wps:.1f} k/dtk)" + (", akhir kalimat bersih" if ends_clean else "")
        item["reason"] = f"{base_reason} · {tr_note}" if base_reason else tr_note
        enriched.append(item)

    enriched.sort(key=lambda x: (-int(x["final_score"]), -int(x["preliminary_score"]), float(x["start_s"])))
    return enriched[: max(1, int(target_count or 5))]
