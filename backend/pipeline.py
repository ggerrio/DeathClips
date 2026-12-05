"""Job queue + local media pipeline (ingest -> probe -> transcribe -> review/render).

Single worker thread: one heavy CPU job runs at a time so ordinary laptops stay responsive.
Progress is emitted as SSE events consumed by the UI.
"""
import json
import queue
import shutil
import threading
import time
import traceback
from datetime import datetime
from pathlib import Path

import db
from config import DATA, DEFAULT_OUTPUT
from proc import Cancelled, Job, probe
from render import clip_segments, render_clip
from server_util import safe_name
import styles
from tracking import analyze

_q: "queue.Queue[tuple]" = queue.Queue()
_jobs: dict[str, Job] = {}
_events: dict[str, list] = {}
_cond = threading.Condition()
_jobs_lock = threading.Lock()


# ---------- events ----------

def emit(session_id, kind, **data):
    with _cond:
        lst = _events.setdefault(session_id, [])
        lst.append({"seq": len(lst), "kind": kind, "ts": time.time(), **data})
        if len(lst) > 2000:
            del lst[:500]
            for i, e in enumerate(lst):
                e["seq"] = i
        _cond.notify_all()


_last_prog = {}


def progress(session_id, stage, pct, detail=None, force=False):
    """Emit progress at most 4x/sec per session unless forced."""
    now_ = time.time()
    if not force and now_ - _last_prog.get(session_id, 0) < 0.25:
        return
    _last_prog[session_id] = now_
    emit(session_id, "progress", stage=stage, pct=round(max(0.0, min(100.0, pct)), 1), detail=detail)


def events_since(session_id, seq, timeout=15.0):
    with _cond:
        lst = _events.get(session_id, [])
        if len(lst) <= seq:
            _cond.wait(timeout)
            lst = _events.get(session_id, [])
        return lst[seq:]


def log_line(session_id, text):
    emit(session_id, "log", text=text)
    s = db.one("SELECT output_dir FROM sessions WHERE id=?", (session_id,))
    if s:
        try:
            p = work_dir(session_id, s["output_dir"])
            p.mkdir(parents=True, exist_ok=True)
            with open(p / "pipeline.log", "a", encoding="utf-8") as f:
                f.write(f"{datetime.now():%H:%M:%S} {text}\n")
        except OSError:
            pass


# ---------- paths ----------

def output_root() -> Path:
    d = db.get_settings().get("output_dir")
    return Path(d) if d else DEFAULT_OUTPUT


def work_dir(session_id, output_dir) -> Path:
    return Path(output_dir) / ".work" / session_id


def result_dir(session) -> Path:
    created = datetime.fromisoformat(session["created_at"].replace("Z", "+00:00")).astimezone().strftime("%Y-%m-%d")
    return Path(session["output_dir"]) / f"{created} {safe_name(session['title'] or 'video', 50)} ({session['id'][:4]})"


# ---------- API called by server ----------

def _ensure_output_dir(requested: str | None, st: dict) -> Path:
    """Ensure output directory is writable; fallback to DATA/output if default is blocked."""
    custom = bool(requested or st.get("output_dir"))
    target = Path(requested or st.get("output_dir") or DEFAULT_OUTPUT)

    def _try_dir(p: Path):
        p.mkdir(parents=True, exist_ok=True)
        probe_f = p / ".klipku-write-test"
        probe_f.write_text("ok", encoding="utf-8")
        probe_f.unlink(missing_ok=True)

    try:
        _try_dir(target)
        return target
    except OSError as e:
        if not custom:
            fallback = DATA / "output"
            try:
                _try_dir(fallback)
                return fallback
            except OSError:
                pass
        raise ValueError(
            f"Folder hasil tidak bisa ditulis ({target}): {e}. Buka Pengaturan -> Folder hasil -> Ganti ke folder lain."
        ) from None


def create_session(params: dict) -> dict:
    file_path = params.get("file_path")
    if not file_path:
        raise ValueError("Pilih file video lokal terlebih dahulu.")
    st = db.get_settings()
    sid = db.new_id()
    out = _ensure_output_dir(params.get("output_dir"), st)
    clip_count = max(1, min(10, int(params.get("clip_count") or st.get("clip_count") or 5)))
    clip_dur = params.get("clip_duration") or st.get("clip_duration") or "30-60"
    if clip_dur not in ("30", "60", "90", "30-60", "60-90"):
        clip_dur = "30-60"
    whisper_model = st.get("whisper_model") or "base"
    content_profile = params.get("content_profile") or st.get("content_profile") or "general"
    if content_profile not in ("general", "podcast", "gaming"):
        content_profile = "general"
    db.exec_(
        "INSERT INTO sessions(id, project_id, source_type, source_url, source_path, title, provider, model, "
        "transcribe_mode, content_profile, clip_count, clip_duration, stage, output_dir, language, created_at, updated_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            sid, params.get("project_id"), "file", None, str(file_path),
            Path(file_path).stem,
            "local", f"faster-whisper:{whisper_model}", "offline", content_profile,
            clip_count, clip_dur, "queued", str(out),
            params.get("language"), db.now(), db.now(),
        ),
    )
    analysis_mode = str(params.get("analysis_mode") or "smart").lower()
    if analysis_mode not in ("smart", "full"):
        analysis_mode = "smart"
    opts = {
        "format": params.get("format") or "face916",
        "resolution": params.get("resolution") or st.get("resolution") or "1080p",
        "subtitle_on": 1 if params.get("subtitle_on", True) else 0,
        "gaming_split": float(params.get("gaming_split") or 0.40),
        "caption_style_id": params.get("caption_style_id") or st.get("caption_style_id") or styles.DEFAULT_ID,
        "title_overlay": 1 if params.get("title_overlay") else 0,
        "hook_clip_on": 1 if params.get("hook_clip_on") else 0,
        "content_profile": params.get("content_profile") or st.get("content_profile") or "general",
        "analysis_mode": analysis_mode,
    }
    db.update("sessions", sid, {"opts": json.dumps(opts)})
    _jobs[sid] = Job()
    _q.put(("pipeline", sid, opts))
    emit(sid, "stage", stage="queued")
    return db.one("SELECT * FROM sessions WHERE id=?", (sid,))


def retry(session_id):
    """Retry a failed or cancelled local session with current offline settings."""
    s = db.one("SELECT * FROM sessions WHERE id=?", (session_id,))
    opts = json.loads(s.get("opts") or "{}")
    st = db.get_settings()
    whisper_model = st.get("whisper_model") or "base"
    opts = {
        "format": "face916",
        "resolution": st["resolution"],
        "subtitle_on": 1,
        "gaming_split": 0.40,
        "caption_style_id": st.get("caption_style_id") or styles.DEFAULT_ID,
        "title_overlay": 0,
        "hook_clip_on": 0,
        "content_profile": st.get("content_profile") or "general",
        **opts,
    }
    with _jobs_lock:
        if session_id in _jobs:
            raise SessionBusy("Sesi ini masih dalam proses, tunggu hingga selesai.")
        db.update(
            "sessions", session_id,
            {
                "stage": "queued",
                "error": None,
                "transcribe_mode": "offline",
                "provider": "local",
                "model": f"faster-whisper:{whisper_model}",
            },
        )
        _jobs[session_id] = Job()
        emit(session_id, "stage", stage="queued")
        _q.put(("pipeline", session_id, opts))


class SessionBusy(RuntimeError):
    pass


def render_again(session_id, clip_ids=None):
    with _jobs_lock:
        if session_id in _jobs:
            raise SessionBusy("Sesi ini masih dalam proses, tunggu hingga selesai.")
        db.update("sessions", session_id, {"stage": "queued", "error": None})
        _jobs[session_id] = Job()
        _q.put(("render", session_id, {"clip_ids": clip_ids}))


def cancel(session_id):
    job = _jobs.get(session_id)
    if job:
        job.cancel()


def queue_variant(vid, attempt):
    _q.put(("variant", vid, {"attempt": attempt}))


def start_worker():
    threading.Thread(target=_worker, name="klipku-worker", daemon=True).start()


# ---------- worker ----------

def _worker():
    while True:
        kind, sid, opts = _q.get()
        if kind == "variant":
            import variants
            try:
                variants.run(sid, opts["attempt"])
            except Exception:
                traceback.print_exc()
            finally:
                _q.task_done()
            continue
        job = _jobs.get(sid) or Job()
        try:
            if kind == "pipeline":
                _run_pipeline(sid, opts, job)
            else:
                _run_render(sid, opts.get("clip_ids"), job)
        except Cancelled:
            db.update("sessions", sid, {"stage": "cancelled", "error": None})
            db.exec_("UPDATE clips SET status='cancelled' WHERE session_id=? AND status IN ('pending','tracking','rendering')", (sid,))
            emit(sid, "stage", stage="cancelled")
            log_line(sid, "Dibatalkan.")
        except Exception as e:  # noqa: BLE001
            msg = str(e) or e.__class__.__name__
            db.update("sessions", sid, {"stage": "error", "error": msg})
            emit(sid, "stage", stage="error", error=msg)
            log_line(sid, "ERROR " + msg + "\n" + traceback.format_exc()[-1500:])
        finally:
            with _jobs_lock:
                if _jobs.get(sid) is job:
                    _jobs.pop(sid)
            _q.task_done()


def _stage(sid, stage):
    db.update("sessions", sid, {"stage": stage})
    emit(sid, "stage", stage=stage)
    log_line(sid, f"== {stage}")


def _ingest_and_probe(sid, s, job: Job) -> tuple[Path, dict]:
    """Stage 1: Verify local source media and extract normalized probe metadata."""
    _stage(sid, "fetch")
    job.check()
    if s.get("source_type") != "file" or not s.get("source_path"):
        raise RuntimeError("Hanya file video lokal yang didukung.")
    src = Path(s["source_path"])
    if not src.exists():
        raise RuntimeError(f"File tidak ditemukan: {src}")
    info = probe(src)
    title = s.get("title") or src.stem
    db.update("sessions", sid, {
        "source_path": str(src),
        "title": title,
        "duration_s": info["duration"],
        "width": info["width"],
        "height": info["height"],
        "fps": info["fps"],
        "heatmap": "[]",
    })
    audio_note = f"{len(info.get('audio_indexes') or [])} track audio" if info.get("has_audio", True) else "tanpa audio"
    log_line(sid, f"Video lokal: {title} | {info['width']}x{info['height']} | {info['duration']:.1f} dtk | {audio_note}")
    progress(sid, "fetch", 100, "Video lokal siap", force=True)
    return src, info


def _transcribe_local(sid, s, src: Path, info: dict, job: Job, ev) -> dict:
    """Stage 2: Offline Faster-Whisper transcription (non-fatal on silent/missing-model media)."""
    _stage(sid, "transcribe")
    model_name = db.get_settings().get("whisper_model") or "base"
    if not info.get("has_audio", True):
        tr = {
            "engine": f"faster-whisper:{model_name}",
            "model": model_name,
            "words": [],
            "segments": [],
            "language": s.get("language"),
            "status": "no_audio",
            "error": None,
            "duration_s": 0.0,
        }
        log_line(sid, "Video tidak memiliki track audio; transkrip dilewati (status: no_audio).")
    else:
        from whisper_local import transcribe_offline
        try:
            tr = transcribe_offline(src, info["duration"], model_name, s.get("language"), job, ev)
        except Cancelled:
            raise
        except Exception as exc:  # noqa: BLE001  optional signal degrades gracefully
            err_msg = str(exc)[:300]
            tr = {
                "engine": f"faster-whisper:{model_name}",
                "model": model_name,
                "words": [],
                "segments": [],
                "language": s.get("language"),
                "status": "error",
                "error": err_msg,
                "duration_s": 0.0,
            }
            log_line(sid, f"Transkrip offline tidak tersedia ({err_msg}); lanjut analisis audio & visual lokal.")
    db.exec_(
        "INSERT OR REPLACE INTO transcripts(session_id, engine, words, segments, status, language, error, duration_s, created_at) "
        "VALUES(?,?,?,?,?,?,?,?,?)",
        (
            sid, tr["engine"], json.dumps(tr["words"]), json.dumps(tr["segments"]),
            tr.get("status") or "ok", tr.get("language"), tr.get("error"), tr.get("duration_s"), db.now(),
        ),
    )
    if tr.get("language") and not s.get("language"):
        db.update("sessions", sid, {"language": tr["language"]})
    log_line(sid, f"Transkrip ({tr.get('status', 'ok')}): {len(tr['words'])} kata")
    tr_status = tr.get("status") or "ok"
    if tr_status == "error":
        progress(sid, "transcribe", 100, f"Transkrip gagal: {tr.get('error') or 'tidak tersedia'}", force=True)
    elif tr_status == "no_audio":
        progress(sid, "transcribe", 100, "Video tanpa track audio (transkrip dilewati)", force=True)
    elif tr_status == "no_speech":
        progress(sid, "transcribe", 100, "Transkrip selesai (tidak ada ucapan terdeteksi)", force=True)
    else:
        progress(sid, "transcribe", 100, f"Transkrip selesai ({len(tr['words'])} kata)", force=True)
    return tr


_transcribe_lock = threading.Lock()
_transcribe_jobs: dict[str, dict] = {}


def transcribe_job_state(sid: str) -> dict | None:
    with _transcribe_lock:
        st = _transcribe_jobs.get(sid)
        if not st:
            return None
        return {
            "running": bool(st.get("running")),
            "status": st.get("status"),
            "pct": st.get("pct", 0.0),
            "detail": st.get("detail", ""),
            "error": st.get("error"),
            "model": st.get("model"),
        }


def cancel_transcribe(sid: str) -> bool:
    with _transcribe_lock:
        st = _transcribe_jobs.get(sid)
        if not st or not st.get("running"):
            return False
        job = st.get("job")
    if job is not None:
        job.cancel()
    return True


def _synthesize_words_for_segment(seg_s: float, seg_e: float, text: str) -> list[dict]:
    tokens = [t.strip() for t in text.split() if t.strip()]
    if not tokens:
        return []
    dur = max(0.1, float(seg_e) - float(seg_s))
    step = dur / len(tokens)
    out = []
    for i, tok in enumerate(tokens):
        ws = round(seg_s + i * step, 3)
        we = round(seg_s + (i + 1) * step, 3)
        out.append({"t": tok, "s": ws, "e": max(ws + 0.05, we)})
    return out


def update_transcript_segment(sid: str, seg_id: str, new_text: str) -> dict:
    """Update a single transcript segment text while preserving original_text and other segments."""
    tr = db.one("SELECT * FROM transcripts WHERE session_id=?", (sid,))
    if not tr:
        raise ValueError("Transkrip belum tersedia untuk sesi ini.")
    segs = json.loads(tr.get("segments") or "[]")
    words = json.loads(tr.get("words") or "[]")
    target_idx = None
    for idx, sg in enumerate(segs):
        sid_val = sg.get("id") or f"seg-{idx + 1}"
        if sid_val == seg_id or str(idx) == seg_id:
            target_idx = idx
            break
    if target_idx is None:
        raise KeyError(f"Segmen transkrip '{seg_id}' tidak ditemukan.")

    sg = dict(segs[target_idx])
    clean_text = (new_text or "").strip()
    if "id" not in sg:
        sg["id"] = f"seg-{target_idx + 1}"
    if "original_text" not in sg:
        sg["original_text"] = sg.get("text", "")
    sg["text"] = clean_text
    sg["source"] = "edited"
    sg["quality"] = "ok"
    sg["quality_reasons"] = []
    segs[target_idx] = sg

    # Replace only words falling inside [sg.s, sg.e]
    seg_s, seg_e = float(sg["s"]), float(sg["e"])
    kept_words = [w for w in words if float(w["e"]) <= seg_s + 0.02 or float(w["s"]) >= seg_e - 0.02]
    new_words = _synthesize_words_for_segment(seg_s, seg_e, clean_text)
    merged_words = sorted(kept_words + new_words, key=lambda x: (float(x["s"]), float(x["e"])))

    db.exec_(
        "UPDATE transcripts SET segments=?, words=?, status='ok' WHERE session_id=?",
        (json.dumps(segs, ensure_ascii=False), json.dumps(merged_words, ensure_ascii=False), sid),
    )
    return {"segment": sg, "word_count": len(merged_words), "segment_count": len(segs)}


def start_session_transcription(
    sid: str,
    model_name: str | None = None,
    language: str | None = None,
    audio_preprocess: str = "original",
    segment_id: str | None = None,
    start_s: float | None = None,
    end_s: float | None = None,
    preserve_edits: bool = True,
) -> dict:
    """Explicitly run or re-run offline Faster-Whisper transcription (full, range, or single segment).

    When preserve_edits=True (default), user-edited segments (source='edited') are never overwritten
    during full-video or time-range re-transcription.
    """
    import whisper_local

    s = db.one("SELECT * FROM sessions WHERE id=?", (sid,))
    if not s:
        raise ValueError("Sesi tidak ditemukan.")
    src = Path(s.get("source_path") or "")
    if not src.is_file():
        raise FileNotFoundError(f"Video sumber tidak ditemukan: {src}")

    chosen_model = model_name or db.get_settings().get("whisper_model") or whisper_local.DEFAULT_MODEL
    if chosen_model not in whisper_local.MODELS:
        raise ValueError(f"Model offline tidak dikenal: {chosen_model}")
    if not whisper_local.installed(chosen_model):
        raise RuntimeError(
            f"Model offline '{whisper_local.MODELS[chosen_model]['label']}' belum diunduh. "
            "Buka Pengaturan -> Transkrip Offline untuk mengunduhnya terlebih dahulu."
        )

    existing_tr = db.one("SELECT * FROM transcripts WHERE session_id=?", (sid,))
    existing_segs = json.loads(existing_tr["segments"]) if existing_tr and existing_tr.get("segments") else []
    existing_words = json.loads(existing_tr["words"]) if existing_tr and existing_tr.get("words") else []

    req_start = float(start_s) if start_s is not None else 0.0
    req_end = float(end_s) if end_s is not None else None
    target_seg = None
    if segment_id:
        for idx, sg in enumerate(existing_segs):
            if (sg.get("id") or f"seg-{idx + 1}") == segment_id:
                target_seg = (idx, sg)
                req_start = max(0.0, float(sg["s"]) - 0.15)
                req_end = float(sg["e"]) + 0.15
                break
        if target_seg is None:
            raise ValueError(f"Segmen '{segment_id}' tidak ditemukan.")

    with _transcribe_lock:
        cur = _transcribe_jobs.get(sid)
        if cur and cur.get("running"):
            raise SessionBusy("Transkrip untuk video ini sedang berjalan.")
        job = Job()
        state = {
            "running": True,
            "status": "running",
            "pct": 0.0,
            "detail": f"Memulai transkrip offline ({chosen_model})...",
            "error": None,
            "model": chosen_model,
            "job": job,
        }
        _transcribe_jobs[sid] = state

    def _run():
        def ev(kind, **kw):
            if kind == "progress":
                with _transcribe_lock:
                    state["pct"] = float(kw.get("pct") or 0.0)
                    state["detail"] = str(kw.get("detail") or state["detail"])
            elif kind == "log" and kw.get("text"):
                log_line(sid, str(kw["text"]))

        try:
            info = probe(src)
            if not info.get("has_audio", True):
                tr = {
                    "engine": f"faster-whisper:{chosen_model}",
                    "model": chosen_model,
                    "words": [],
                    "segments": [],
                    "language": language or s.get("language"),
                    "status": "no_audio",
                    "error": None,
                    "duration_s": 0.0,
                }
            else:
                tr = whisper_local.transcribe_offline(
                    src,
                    info["duration"],
                    chosen_model,
                    language,
                    job,
                    ev,
                    audio_preprocess=audio_preprocess,
                    start_offset=req_start,
                    end_limit=req_end,
                )

            final_segs = tr["segments"]
            final_words = tr["words"]

            # Merge logic for single-segment / time-range / preserve_edits
            if target_seg is not None:
                t_idx, old_sg = target_seg
                merged_segs = [dict(x) for x in existing_segs]
                new_text = " ".join(x.get("text", "").strip() for x in tr["segments"]).strip()
                updated = dict(old_sg)
                if "original_text" not in updated:
                    updated["original_text"] = old_sg.get("text", "")
                updated["text"] = new_text or old_sg.get("text", "")
                updated["source"] = "retranscribed"
                if tr["segments"]:
                    updated["quality"] = tr["segments"][0].get("quality", "ok")
                    updated["quality_reasons"] = tr["segments"][0].get("quality_reasons", [])
                    updated["avg_logprob"] = tr["segments"][0].get("avg_logprob")
                    updated["no_speech_prob"] = tr["segments"][0].get("no_speech_prob")
                    updated["compression_ratio"] = tr["segments"][0].get("compression_ratio")
                merged_segs[t_idx] = updated
                final_segs = merged_segs
                seg_s, seg_e = float(old_sg["s"]), float(old_sg["e"])
                kept_w = [w for w in existing_words if float(w["e"]) <= seg_s + 0.02 or float(w["s"]) >= seg_e - 0.02]
                rep_w = tr["words"] or _synthesize_words_for_segment(seg_s, seg_e, updated["text"])
                final_words = sorted(kept_w + rep_w, key=lambda x: (float(x["s"]), float(x["e"])))
            elif req_end is not None or req_start > 0.0:
                end_bound = req_end if req_end is not None else float(info.get("duration") or 1e9)
                outside_segs = [sg for sg in existing_segs if float(sg["e"]) <= req_start + 0.02 or float(sg["s"]) >= end_bound - 0.02]
                edited_inside = [sg for sg in existing_segs if preserve_edits and sg.get("source") == "edited" and not (float(sg["e"]) <= req_start + 0.02 or float(sg["s"]) >= end_bound - 0.02)]
                new_non_overlapping = []
                for nsg in tr["segments"]:
                    if any(not (nsg["e"] <= esg["s"] or nsg["s"] >= esg["e"]) for esg in edited_inside):
                        continue
                    nsg["source"] = "retranscribed"
                    new_non_overlapping.append(nsg)
                final_segs = sorted(outside_segs + edited_inside + new_non_overlapping, key=lambda x: (float(x["s"]), float(x["e"])))
                kept_w = [w for w in existing_words if float(w["e"]) <= req_start + 0.02 or float(w["s"]) >= end_bound - 0.02]
                edited_w = [w for esg in edited_inside for w in _synthesize_words_for_segment(float(esg["s"]), float(esg["e"]), esg["text"])]
                new_w = [w for w in tr["words"] if not any(float(esg["s"]) - 0.02 <= float(w["s"]) <= float(esg["e"]) + 0.02 for esg in edited_inside)]
                final_words = sorted(kept_w + edited_w + new_w, key=lambda x: (float(x["s"]), float(x["e"])))
            elif preserve_edits and existing_segs:
                edited_segs = [sg for sg in existing_segs if sg.get("source") == "edited"]
                if edited_segs:
                    kept_new = [
                        nsg for nsg in tr["segments"]
                        if not any(not (nsg["e"] <= esg["s"] or nsg["s"] >= esg["e"]) for esg in edited_segs)
                    ]
                    final_segs = sorted(edited_segs + kept_new, key=lambda x: (float(x["s"]), float(x["e"])))
                    edited_w = [w for esg in edited_segs for w in _synthesize_words_for_segment(float(esg["s"]), float(esg["e"]), esg["text"])]
                    kept_new_w = [
                        w for w in tr["words"]
                        if not any(float(esg["s"]) - 0.02 <= float(w["s"]) <= float(esg["e"]) + 0.02 for esg in edited_segs)
                    ]
                    final_words = sorted(edited_w + kept_new_w, key=lambda x: (float(x["s"]), float(x["e"])))

            # Re-assign stable segment IDs if missing
            for i, sg in enumerate(final_segs):
                if not sg.get("id"):
                    sg["id"] = f"seg-{i + 1}"

            final_status = "ok" if (final_words or final_segs) else (tr.get("status") or "no_speech")
            db.exec_(
                "INSERT OR REPLACE INTO transcripts(session_id, engine, words, segments, status, language, error, duration_s, created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    sid, tr["engine"], json.dumps(final_words, ensure_ascii=False),
                    json.dumps(final_segs, ensure_ascii=False),
                    final_status, tr.get("language"), tr.get("error"), tr.get("duration_s"), db.now(),
                ),
            )
            if tr.get("language"):
                db.update("sessions", sid, {"language": tr["language"]})
            with _transcribe_lock:
                state["running"] = False
                state["status"] = final_status
                state["pct"] = 100.0
                state["detail"] = (
                    f"Transkrip selesai ({len(final_words)} kata, {len(final_segs)} segmen)"
                    if final_status == "ok"
                    else ("Tidak ada ucapan terdeteksi" if final_status == "no_speech" else "Video tanpa audio")
                )
        except Cancelled:
            with _transcribe_lock:
                state["running"] = False
                state["status"] = "cancelled"
                state["error"] = "Transkrip dibatalkan oleh pengguna."
                state["detail"] = "Dibatalkan"
        except Exception as exc:  # noqa: BLE001
            err_msg = str(exc)[:300]
            db.exec_(
                "INSERT OR REPLACE INTO transcripts(session_id, engine, words, segments, status, language, error, duration_s, created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    sid, f"faster-whisper:{chosen_model}",
                    json.dumps(existing_words, ensure_ascii=False),
                    json.dumps(existing_segs, ensure_ascii=False),
                    "error", language or s.get("language"), err_msg, 0.0, db.now(),
                ),
            )
            with _transcribe_lock:
                state["running"] = False
                state["status"] = "error"
                state["error"] = err_msg
                state["detail"] = f"Gagal: {err_msg}"

    threading.Thread(target=_run, daemon=True).start()
    return transcribe_job_state(sid)


def _run_local_signals(sid, s, opts, src: Path, info: dict, job: Job) -> tuple[dict, dict]:
    """Run transcript-free local audio + visual analysis (Steps 2A & 2B)."""
    from audio_analysis import analyze_audio
    from visual_analysis import analyze_visual

    _stage(sid, "detect")
    duration_s = float(info.get("duration") or 0.0)
    progress(sid, "detect", 5, "Menganalisis sinyal audio lokal (tanpa transkrip penuh)", force=True)
    try:
        audio = analyze_audio(
            src, duration_s, bool(info.get("has_audio", True)), job,
            on_progress=lambda frac: progress(sid, "detect", 5 + frac * 35, "Menganalisis sinyal audio lokal"),
        )
    except Cancelled:
        raise
    except Exception as exc:  # noqa: BLE001
        log_line(sid, f"Analisis audio gagal ({exc}); melanjutkan dengan sinyal lain.")
        audio = {"available": False, "reason": f"error: {str(exc)[:120]}"}

    progress(sid, "detect", 42, "Menganalisis sinyal visual & pergantian adegan", force=True)
    try:
        visual = analyze_visual(
            src, duration_s, job,
            on_progress=lambda frac: progress(sid, "detect", 42 + frac * 40, "Menganalisis sinyal visual lokal"),
        )
    except Cancelled:
        raise
    except Exception as exc:  # noqa: BLE001
        log_line(sid, f"Analisis visual gagal ({exc}); melanjutkan dengan sinyal lain.")
        visual = {"available": False, "reason": f"error: {str(exc)[:120]}", "warnings": [str(exc)[:160]]}
    return audio, visual


def _persist_candidates(sid, opts, candidates: list[dict], sess_meta: dict, activity_curve: list):
    """Persist session analysis metadata and candidate clip rows."""
    db.update("sessions", sid, {
        "analysis_meta": json.dumps(sess_meta, ensure_ascii=False),
        "heatmap": json.dumps(activity_curve or []),
    })
    db.exec_("DELETE FROM clips WHERE session_id=?", (sid,))
    now_ = db.now()
    for rank, c in enumerate(candidates, 1):
        clip_meta = {
            "analysis_version": c["analysis_version"],
            "profile": c["profile"],
            "duration_s": c["duration_s"],
            "signal_scores": c["signal_scores"],
            "unavailable_signals": c["unavailable_signals"],
            "warnings": c["warnings"],
            "preliminary_score": c.get("preliminary_score", c["score_total"]),
            "final_score": c.get("final_score", c["score_total"]),
            "transcript_word_count": c.get("transcript_word_count"),
            "content_confidence": c.get("content_confidence"),
        }
        db.exec_(
            "INSERT INTO clips(id, session_id, rank, start_s, end_s, score_total, score_hook, score_flow, score_value, "
            "heat_score, reason, hook_title, format, subtitle_on, gaming_split, resolution, review_status, analysis_meta, "
            "status, caption_style_id, title_overlay, hook_clip_on, peak_s, segments, created_at, updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                db.new_id(), sid, rank, c["start_s"], c["end_s"],
                c["score_total"], c["score_hook"], c["score_flow"], c["score_value"],
                0, c["reason"], c["hook_title"], opts["format"],
                opts["subtitle_on"], opts["gaming_split"], opts["resolution"],
                "pending", json.dumps(clip_meta, ensure_ascii=False),
                "pending", opts["caption_style_id"], opts["title_overlay"],
                opts.get("hook_clip_on", 0), c.get("peak_s"),
                "[]", now_, now_,
            ),
        )


def _run_smart_clipping(sid, s, opts, src: Path, info: dict, job: Job, ev) -> list[dict]:
    """Smart Clipping Mode (DEFAULT): Local analysis -> Preliminary candidates -> Selective transcription -> Re-rank."""
    from moment_scoring import generate_candidates
    import selective_transcribe

    duration_s = float(info.get("duration") or 0.0)
    profile_id = s.get("content_profile") or opts.get("content_profile") or "general"
    target_count = int(s.get("clip_count") or 5)
    prelim_count = min(max(target_count + 3, target_count), 12)
    clip_dur = str(s.get("clip_duration") or "30-60")

    # Step 2: Pre-transcription local audio & visual analysis
    audio, visual = _run_local_signals(sid, s, opts, src, info, job)

    # Step 3: Preliminary candidate generation (NO full-video transcript)
    progress(sid, "detect", 88, f"Mencari kandidat awal ({profile_id})", force=True)
    prelim = generate_candidates(
        duration_s=duration_s,
        audio=audio,
        visual=visual,
        tr_data={"available": False},
        profile_id=profile_id,
        clip_count=prelim_count,
        clip_duration=clip_dur,
    )
    prelim_cands = prelim["candidates"]
    progress(sid, "detect", 100, f"{len(prelim_cands)} kandidat awal ditemukan (sebelum transkrip)", force=True)
    log_line(sid, f"Smart Clipping: {len(prelim_cands)} kandidat awal ditemukan sebelum transkrip.")

    # Step 4: Selective transcription ONLY on merged padded candidate windows
    _stage(sid, "transcribe")
    model_name = db.get_settings().get("whisper_model") or "base"
    if not info.get("has_audio", True) or not prelim_cands:
        tr = {
            "engine": f"faster-whisper:{model_name}",
            "model": model_name,
            "words": [],
            "segments": [],
            "language": s.get("language"),
            "status": "no_audio" if not info.get("has_audio", True) else "no_speech",
            "error": None,
            "duration_s": 0.0,
            "selective_meta": {
                "mode": "smart",
                "window_count": 0,
                "candidate_count": len(prelim_cands),
                "source_duration_s": round(duration_s, 3),
                "selected_duration_s": 0.0,
                "transcribed_duration_s": 0.0,
                "cache_hits": 0,
                "window_errors": [],
            },
        }
    else:
        tr = selective_transcribe.transcribe_candidate_windows(
            src, duration_s, prelim_cands, model_name, s.get("language"), job, ev, pad_s=3.0,
        )

    db.exec_(
        "INSERT OR REPLACE INTO transcripts(session_id, engine, words, segments, status, language, error, duration_s, created_at) "
        "VALUES(?,?,?,?,?,?,?,?,?)",
        (
            sid, tr["engine"], json.dumps(tr["words"], ensure_ascii=False),
            json.dumps(tr["segments"], ensure_ascii=False),
            tr.get("status") or "ok", tr.get("language"), tr.get("error"), tr.get("duration_s"), db.now(),
        ),
    )
    if tr.get("language") and not s.get("language"):
        db.update("sessions", sid, {"language": tr["language"]})

    sel_meta = tr.get("selective_meta") or {}
    log_line(
        sid,
        f"Transkrip selektif ({tr.get('status')}): {len(tr['words'])} kata dari {sel_meta.get('window_count', 0)} jendela "
        f"({sel_meta.get('selected_duration_s', 0.0):.1f}s / {duration_s:.1f}s sumber, cache={sel_meta.get('cache_hits', 0)}).",
    )

    # Step 5: Post-transcription content analysis & final ranking
    final_cands = selective_transcribe.rescore_candidates_with_transcript(prelim_cands, tr.get("words") or [], target_count)
    sess_meta = {
        "analysis_version": prelim["analysis_version"],
        "analysis_mode": "smart",
        "profile": prelim["profile"],
        "audio_available": bool(audio.get("available")),
        "visual_available": bool(visual.get("available")),
        "face_available": bool(visual.get("face_available")),
        "transcript_available": bool(tr.get("words")),
        "candidate_count": len(final_cands),
        "preliminary_candidate_count": len(prelim_cands),
        "selective_transcription": sel_meta,
        "warnings": prelim["warnings"],
    }
    _persist_candidates(sid, opts, final_cands, sess_meta, prelim.get("activity_curve") or [])
    return final_cands


def _analyze_and_detect(sid, s, opts, src: Path, info: dict, tr: dict, job: Job) -> list[dict]:
    """Full Transcription Mode Stage 3: Deterministic local audio/visual/transcript analysis."""
    from moment_scoring import generate_candidates
    from transcript_analysis import analyze_transcript

    duration_s = float(info.get("duration") or 0.0)
    profile_id = s.get("content_profile") or opts.get("content_profile") or "general"
    audio, visual = _run_local_signals(sid, s, opts, src, info, job)

    progress(sid, "detect", 85, f"Menghitung skor kandidat ({profile_id})", force=True)
    tr_data = analyze_transcript(tr.get("words") or [], duration_s)

    scored = generate_candidates(
        duration_s=duration_s,
        audio=audio,
        visual=visual,
        tr_data=tr_data,
        profile_id=profile_id,
        clip_count=int(s.get("clip_count") or 5),
        clip_duration=str(s.get("clip_duration") or "30-60"),
    )
    candidates = scored["candidates"]
    sess_meta = {
        "analysis_version": scored["analysis_version"],
        "analysis_mode": "full",
        "profile": scored["profile"],
        "audio_available": bool(audio.get("available")),
        "visual_available": bool(visual.get("available")),
        "face_available": bool(visual.get("face_available")),
        "transcript_available": bool(tr_data.get("available")),
        "candidate_count": len(candidates),
        "warnings": scored["warnings"],
    }
    _persist_candidates(sid, opts, candidates, sess_meta, scored.get("activity_curve") or [])
    progress(sid, "detect", 100, f"{len(candidates)} kandidat ditemukan ({profile_id})", force=True)
    log_line(sid, f"Analisis lokal selesai ({profile_id}): {len(candidates)} kandidat dihasilkan.")
    if scored["warnings"]:
        log_line(sid, "Catatan analisis: " + " | ".join(scored["warnings"]))
    return candidates


def _run_pipeline(sid, opts, job: Job):
    """Local multimodal pipeline supporting Smart Clipping (DEFAULT) and Full Transcription Mode.

    - Smart Clipping Mode ('smart', default): ingest/probe -> local analysis -> preliminary candidates
      -> selective transcription ONLY on candidate windows -> post-transcription re-scoring -> review.
    - Full Transcription Mode ('full'): ingest/probe -> full-video transcription -> analyze/detect -> review.

    Never auto-renders unapproved candidates. Enters 'review' ONLY when candidates exist.
    """
    s = db.one("SELECT * FROM sessions WHERE id=?", (sid,))
    work = work_dir(sid, s["output_dir"])
    work.mkdir(parents=True, exist_ok=True)

    def ev(kind, **d):
        if kind == "progress":
            progress(sid, d["stage"], d.get("pct", 0), d.get("detail") or STAGE_DETAIL.get(d["stage"]))
            emit(sid, "progress", **d)
        else:
            emit(sid, kind, **d)

    # 1. Local ingest & probe
    src, info = _ingest_and_probe(sid, s, job)

    analysis_mode = str(opts.get("analysis_mode") or "smart").lower()
    if analysis_mode == "full":
        tr = _transcribe_local(sid, s, src, info, job, ev)
        candidates = _analyze_and_detect(sid, s, opts, src, info, tr, job)
    else:
        candidates = _run_smart_clipping(sid, s, opts, src, info, job, ev)
    emit(sid, "clips")

    # 4. Review gate: enter 'review' ONLY when candidates exist; never auto-render
    if candidates:
        db.update("sessions", sid, {"stage": "review", "error": None})
        emit(sid, "stage", stage="review")
        log_line(sid, f"Siap ditinjau: {len(candidates)} kandidat menunggu persetujuan sebelum render.")
    else:
        db.update("sessions", sid, {"stage": "done", "error": None})
        emit(sid, "stage", stage="done", failed=0)
        log_line(sid, "Analisis selesai tanpa kandidat otomatis (video terlalu pendek atau tanpa sinyal). Buat klip manual jika diperlukan.")


def _run_render(sid, clip_ids, job: Job, info=None):
    s = db.one("SELECT * FROM sessions WHERE id=?", (sid,))
    tr = db.one("SELECT words FROM transcripts WHERE session_id=?", (sid,))
    words = json.loads(tr["words"]) if tr else []
    clips = db.all_("SELECT * FROM clips WHERE session_id=? ORDER BY rank", (sid,))
    if clip_ids:
        clips = [c for c in clips if c["id"] in clip_ids]
    _stage(sid, "render")
    src = Path(s["source_path"])
    if not src.exists():
        raise RuntimeError(f"Video sumber sudah tidak ada: {src}")
    info = info or probe(src)
    if (s["width"], s["height"]) != (info["width"], info["height"]):
        with db.conn() as conn:
            conn.execute("DELETE FROM crop_tracks WHERE clip_id IN (SELECT id FROM clips WHERE session_id=?)", (sid,))
            conn.execute("UPDATE sessions SET width=?, height=?, updated_at=? WHERE id=?",
                         (info["width"], info["height"], db.now(), sid))
        s.update(width=info["width"], height=info["height"])
    work = work_dir(sid, s["output_dir"])
    work.mkdir(parents=True, exist_ok=True)
    res = result_dir(s)
    res.mkdir(parents=True, exist_ok=True)
    for i, c in enumerate(clips):
        job.check()
        db.update("clips", c["id"], {"status": "rendering", "error": None})
        emit(sid, "clip", id=c["id"], status="rendering")
        n = len(clips)
        label = f"Klip {i + 1} dari {n}"
        manual_gaming = c["format"] == "gaming916" and json.loads(c.get("gaming_crop") or "{}").get("mode") == "manual"
        use_track = bool(c["face_tracking"]) and c["format"] in TRACKED and not manual_gaming
        track_row = db.one("SELECT path FROM crop_tracks WHERE clip_id=?", (c["id"],)) if use_track else None
        needs_track = use_track and read_tracking_cache(
            track_row["path"] if track_row else None, c["format"], clip_segments(c, s.get("duration_s"))
        ) is None
        split = 0.35 if needs_track else 0.0

        def track_prog(frac, i=i, n=n, label=label, split=split):
            progress(sid, "render", (i + frac * split) * 100 / n, f"{label} · mencari wajah")

        def enc_prog(frac, i=i, n=n, label=label, split=split):
            progress(sid, "render", (i + split + frac * (1 - split)) * 100 / n, f"{label} · render")

        progress(sid, "render", i * 100 / n, f"{label} · {'mencari wajah' if needs_track else 'render'}", force=True)
        out = res / f"{c['rank']:02d} - {safe_name(c['hook_title'], 60)}.mp4"
        old = c.get("output_path")
        try:
            t0 = time.time()
            analysis = None
            if use_track:
                analysis = _analysis(sid, s, c, src, job, track_prog)
                db.update("clips", c["id"], {"status": "rendering"})
                emit(sid, "clip", id=c["id"], status="rendering")
            import speed as speed_mod
            proj_row = db.one("SELECT * FROM projects WHERE id=?", (s["project_id"],)) if s.get("project_id") else None
            spd_info = speed_mod.resolve_clip_speed(c, project=proj_row, settings=db.get_settings())
            thumb = render_clip(src, s["width"], s["height"], c, words, out, work, job,
                                style=styles.get(c["caption_style_id"]), analysis=analysis,
                                watermark=watermark_settings(), on_progress=enc_prog,
                                source_dur=s.get("duration_s"), speed_info=spd_info)
            if old and old != str(out) and Path(old).exists():
                Path(old).unlink(missing_ok=True)
            db.update("clips", c["id"], {"status": "done", "output_path": str(out), "thumb_path": str(thumb)})
            emit(sid, "clip", id=c["id"], status="done")
            log_line(sid, f"Klip {c['rank']} selesai ({time.time() - t0:.0f} dtk): {out.name}")
        except Cancelled:
            raise
        except Exception as e:  # noqa: BLE001
            db.update("clips", c["id"], {"status": "failed", "error": str(e)[-500:]})
            emit(sid, "clip", id=c["id"], status="failed", error=str(e)[-300:])
            log_line(sid, f"Klip {c['rank']} gagal: {e}")
    progress(sid, "render", 100, f"{len(clips)} klip selesai", force=True)
    counts = db.one("SELECT COUNT(*) AS total, SUM(status='failed') AS failed "
                    "FROM clips WHERE session_id=?", (sid,))
    failed, total = counts["failed"] or 0, counts["total"]
    if failed and failed == total:
        db.update("sessions", sid, {"stage": "error", "error": f"Semua {failed} klip gagal dirender"})
        emit(sid, "stage", stage="error", error=f"Semua {failed} klip gagal dirender")
        log_line(sid, f"ERROR: semua {failed} klip gagal.")
    elif failed:
        db.update("sessions", sid, {"stage": "done", "error": f"{failed} dari {total} klip gagal"})
        emit(sid, "stage", stage="done", failed=failed)
        log_line(sid, f"Selesai dengan {failed} dari {total} klip gagal.")
    else:
        db.update("sessions", sid, {"stage": "done", "error": None})
        emit(sid, "stage", stage="done", failed=0)
        log_line(sid, "Selesai.")


TRACKED = {"face916", "square", "gaming916"}
STAGE_DETAIL = {"fetch": "Memeriksa video lokal", "transcribe": "Transkrip offline", "detect": "Analisis lokal"}
WATERMARK_IMG = DATA / "watermark.png"


def watermark_settings():
    wm = dict(db.get_settings().get("watermark") or {})
    wm["image"] = str(WATERMARK_IMG)
    return wm


def read_tracking_cache(raw, fmt, segments):
    if not raw:
        return None
    try:
        analysis = json.loads(raw)
    except (ValueError, TypeError):
        return None
    if not isinstance(analysis, dict):
        return None
    if fmt == "gaming916" and len(segments) > 1:
        cameras = analysis.get("facecams")
        if (not isinstance(cameras, list) or len(cameras) != len(segments)
                or any(not isinstance(camera, dict) or not {"s", "e", "facecam"} <= camera.keys()
                       for camera in cameras)):
            return None
    return analysis


def _analysis(sid, s, c, src, job, on_progress=None):
    """Get face analysis from cache, or compute it (clip status: tracking)."""
    timeline = clip_segments(c, s.get("duration_s"))
    with db.conn() as conn:
        conn.execute("BEGIN")
        current = db.one("SELECT * FROM clips WHERE id=?", (c["id"],))
        row = db.one("SELECT path FROM crop_tracks WHERE clip_id=?", (c["id"],))
        if row and current and clip_segments(current, s.get("duration_s")) == timeline:
            cached = read_tracking_cache(row["path"], c["format"], timeline)
            if cached is not None:
                return cached
    db.update("clips", c["id"], {"status": "tracking"})
    emit(sid, "clip", id=c["id"], status="tracking")
    t0 = time.time()
    a = compute_analysis(sid, s, c, src, job, on_progress)
    if a is None:
        return None
    with db.conn() as conn:
        conn.execute("BEGIN IMMEDIATE")
        current = db.one("SELECT * FROM clips WHERE id=?", (c["id"],))
        if current and clip_segments(current, s.get("duration_s")) == timeline:
            conn.execute(
                "INSERT OR REPLACE INTO crop_tracks(clip_id, mode, path, shots, created_at) VALUES(?,?,?,?,?)",
                (c["id"], "auto", json.dumps(a), json.dumps([sh["s"] for sh in a["shots"]]), db.now()))
    n2 = sum(1 for sh in a["shots"] if len(sh["tracks"]) >= 2)
    log_line(sid, f"Klip {c['rank']}: {len(a['shots'])} shot, {n2} shot 2 orang, "
                  f"facecam {'ketemu' if a.get('facecam') else 'tidak ketemu'} ({time.time() - t0:.0f} dtk)")
    return a


def analyze_segments(src, width, height, fps, segs, job, on_progress=None):
    """Analyze faces and shots across clip segments without reading or writing DB state."""
    if len(segs) == 1:
        ss, se = segs[0]
        return analyze(src, ss, se - ss, width, height, job, fps or 30.0, on_progress)
    tot = sum(max(0.1, se - ss) for ss, se in segs)
    shots, samples, fc = [], 0, None
    facecams = []
    offset = 0.0
    for ss, se in segs:
        d = max(0.1, se - ss)
        sub_cb = (lambda frac, off=offset, d=d: on_progress((off + frac * d) / tot)) if on_progress else None
        part = analyze(src, ss, d, width, height, job, fps or 30.0, sub_cb)
        for sh in part["shots"]:
            shots.append({**sh, "s": round(sh["s"] + offset, 4), "e": round(sh["e"] + offset, 4)})
        facecams.append({"s": offset, "e": offset + d, "facecam": part.get("facecam")})
        samples += part.get("samples", 0)
        if part.get("facecam"):
            fc = part["facecam"]
        offset += d
    return {"shots": shots, "facecam": fc, "facecams": facecams, "samples": samples}


def compute_analysis(sid, s, c, src, job, on_progress=None):
    segs = clip_segments(c, s.get("duration_s"))
    try:
        return analyze_segments(src, s["width"], s["height"], s["fps"] or 30.0, segs, job, on_progress)
    except Cancelled:
        raise
    except Exception as e:  # noqa: BLE001
        log_line(sid, f"Klip {c['rank']}: deteksi wajah gagal ({e}), pakai crop tengah.")
        return None


def cleanup_work(session_id):
    s = db.one("SELECT output_dir FROM sessions WHERE id=?", (session_id,))
    if s:
        shutil.rmtree(work_dir(session_id, s["output_dir"]), ignore_errors=True)
