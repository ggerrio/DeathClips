"""Tahap render: satu pass ffmpeg = potong + crop/scale per format + caption ASS + encode.

M1: crop statis (tengah). Face tracking masuk di M2 dan akan mengganti posisi crop.
"""
import json
import os
import re
import subprocess
from pathlib import Path

import fonts as font_mgr
import frame_studio
import speed as speed_mod
import tracking
from captions import build_ass
from config import FFMPEG, FFPROBE, FONTS

SIZES = {
    "916": {"720p": (720, 1280), "1080p": (1080, 1920), "2k": (1440, 2560), "4k": (2160, 3840)},
    "square": {"720p": (720, 720), "1080p": (1080, 1080), "2k": (1440, 1440), "4k": (2160, 2160)},
    "landscape": {"720p": (1280, 720), "1080p": (1920, 1080), "2k": (2560, 1440), "4k": (3840, 2160)},
}


def even(x):
    return int(round(x / 2)) * 2


def out_size(fmt, resolution):
    key = "square" if fmt == "square" else "landscape" if fmt == "landscape" else "916"
    return SIZES[key].get(resolution, SIZES[key]["1080p"])


def ff_path(p: Path) -> str:
    """Escape path untuk argumen filter ffmpeg (C:\\x -> C\\:/x, apostrof di-escape)."""
    s = str(Path(p).resolve()).replace("\\", "/")
    return s.replace(":", "\\:").replace("'", "\\'")


def rel_filter_path(target: Path, base: Path) -> str:
    """Path relatif berslash maju untuk filter ffmpeg. Lain drive: pakai ff_path absolut."""
    try:
        rel = os.path.relpath(target, base).replace("\\", "/")
    except ValueError:
        return "'" + ff_path(target) + "'"
    if re.search(r"[\s'\\:,;\[\]=]", rel):
        return "'" + ff_path(target) + "'"
    return rel


def center_crop(src_w, src_h, ratio):
    """Kotak crop terbesar dengan rasio w/h tertentu, di tengah sumber."""
    if src_w / src_h > ratio:
        h = src_h
        w = even(h * ratio)
    else:
        w = src_w
        h = even(w / ratio)
    return w, h, even((src_w - w) / 2), even((src_h - h) / 2)


def _crop(box, W, H):
    w, h, x, y = box
    return f"crop={w}:{h}:{x}:{y},scale={W}:{H}:flags=lanczos,setsar=1"


def _layout_filter(seg, W, H, tag):
    """Filter untuk satu segmen."""
    if seg["kind"] == "fit-gameplay":
        return _fit_filter(W, H)
    if seg["kind"] in ("dual", "gaming"):
        top = seg.get("top", H // 2 // 2 * 2)
        filters = [
            _crop(box, W, height) if box else _fit_filter(W, height)
            for box, height in zip(seg["boxes"], (top, H - top))
        ]
        return (f"split=2[{tag}a][{tag}b];[{tag}a]{filters[0]}[{tag}ta];"
                f"[{tag}b]{filters[1]}[{tag}tb];[{tag}ta][{tag}tb]vstack=inputs=2")
    return _crop(seg["boxes"][0], W, H)


def _fit_filter(w, h, y=0.5, color="#000000"):
    return (f"scale={w}:{h}:force_original_aspect_ratio=decrease:force_divisible_by=2:flags=lanczos,"
            f"pad={w}:{h}:(ow-iw)/2:(oh-ih)*{y}:color={color},setsar=1")


def segments_graph(segs, W, H):
    """Gabungkan segmen berlayout beda dalam satu filter_complex -> [base]."""
    if len(segs) == 1:
        return f"[0:v]{_layout_filter(segs[0], W, H, 'q0')}[base]"
    n = len(segs)
    parts = [f"[0:v]split={n}" + "".join(f"[i{k}]" for k in range(n))]
    for k, sg in enumerate(segs):
        end = "" if k == n - 1 else f":end={sg['e']:.4f}"
        parts.append(f"[i{k}]trim=start={sg['s']:.4f}{end},setpts=PTS-STARTPTS,{_layout_filter(sg, W, H, f'q{k}')}[s{k}]")
    parts.append("".join(f"[s{k}]" for k in range(n)) + f"concat=n={n}:v=1:a=0,setsar=1[base]")
    return ";".join(parts)


def gameplay_avoid_facecam(bx, bw, fc, src_w, max_shift=0.12):
    """Geser crop gameplay (bawah) supaya kotak facecam tidak ikut terpotong di pinggirnya.

    Hanya bergeser kalau cukup kecil (<= 12% lebar sumber); kalau facecam ada di tengah, biarkan.
    """
    if not fc:
        return bx
    if fc.get("rect"):
        x0, x1 = fc["rect"][0] * src_w, fc["rect"][2] * src_w
    else:  # tepi kotak tidak ketemu: perkirakan lebar webcam sekitar 3x lebar wajah
        x0, x1 = (fc["cx"] - fc["w"] * 1.5) * src_w, (fc["cx"] + fc["w"] * 1.5) * src_w
    left, right = bx, bx + bw
    if x1 <= left or x0 >= right:
        return bx  # tidak beririsan
    limit = src_w * max_shift
    if (x0 + x1) / 2 > (left + right) / 2:   # facecam di sisi kanan crop: geser ke kiri
        shift = right - x0
        nb = bx - shift
    else:                                     # facecam di sisi kiri crop: geser ke kanan
        shift = x1 - left
        nb = bx + shift
    if shift > limit or nb < 0 or nb + bw > src_w:
        return bx
    return even(nb)


def _manual_crop_box(rect, ratio, src_w, src_h):
    """Ubah kotak manual ternormalisasi [x,y,w,h] (0..1) jadi piksel (w,h,x,y) berasio tepat."""
    rx = max(0.0, min(1.0, float(rect[0]))) * src_w
    ry = max(0.0, min(1.0, float(rect[1]))) * src_h
    rw = max(0.05, min(1.0, float(rect[2]))) * src_w
    rh = max(0.05, min(1.0, float(rect[3]))) * src_h
    rw = min(rw, src_w - rx)
    rh = min(rh, src_h - ry)
    cx, cy = rx + rw / 2, ry + rh / 2
    if rw / max(rh, 1.0) > ratio:
        h = rh
        w = h * ratio
    else:
        w = rw
        h = w / ratio
    return tracking._fit(w, h, cx - w / 2, cy - h / 2, src_w, src_h)


def manual_fill(sw, sh, ratio, opts):
    w, h, _, _ = center_crop(sw, sh, ratio)
    zoom = opts.get("zoom", 1)
    w, h = max(2, w / zoom), max(2, h / zoom)
    return tracking._fit(w, h, (sw - w) * opts.get("x", 0.5), (sh - h) * opts.get("y", 0.5), sw, sh)


def format_layout(fmt, src_w, src_h, W, H, gaming_split=0.40, analysis=None, gaming_crop=None, framing=None):
    """Koordinat crop (w,h,x,y) dan tinggi panel dalam piksel output untuk editor dan FFmpeg."""
    opts = framing or {}
    mode = opts.get("mode", "auto")
    if fmt == "blurbg916" or mode == "fit" or (fmt == "landscape" and mode == "auto"):
        kind = "blur" if (opts.get("background") or ("blur" if fmt == "blurbg916" else "black")) == "blur" else "fit"
        color = opts.get("color")
        if opts.get("background") != "solid" or not isinstance(color, str) or not re.fullmatch(r"#[0-9A-Fa-f]{6}", color):
            color = "#000000"
        return [{"s": 0.0, "e": 0.0, "kind": kind, "y": opts.get("y", 0.5), "color": color,
                 "blur": opts.get("blur", 24), "dim": opts.get("dim", 0.08)}]
    if fmt != "gaming916" and mode == "fill":
        box = manual_fill(src_w, src_h, W / H, opts)
        return [{"s": 0.0, "e": 0.0, "kind": "single", "boxes": [box]}]
    if fmt in ("face916", "square"):
        if analysis and analysis.get("shots"):
            segs = tracking.layout_segments(analysis, W / H, src_w, src_h, allow_dual=(fmt == "face916"))
        else:
            w, h, x, y = center_crop(src_w, src_h, W / H)
            segs = [{"s": 0.0, "e": 0.0, "kind": "single", "boxes": [(w, h, x, y)]}]
        if fmt == "face916" and analysis and opts.get("shots"):
            overrides = {(round(item["s"], 4), round(item["e"], 4)): item for item in opts["shots"]}
            for shot in segs:
                chosen = overrides.get((round(shot["s"], 4), round(shot["e"], 4)))
                if chosen:
                    shot.update(kind="single", boxes=[manual_fill(src_w, src_h, W / H, chosen)])
        return segs
    if fmt == "gaming916":
        gc = gaming_crop or {}
        manual = gc.get("mode") == "manual"
        ranges = (analysis or {}).get("facecams") if not manual else None
        if not ranges:
            ranges = [{"s": 0.0, "e": 0.0, "facecam": (analysis or {}).get("facecam")}]
        return [_gaming_layout(seg, src_w, src_h, W, H, gaming_split, gc) for seg in ranges]
    raise ValueError(f"format tidak dikenal: {fmt}")


def _gaming_layout(seg, sw, sh, W, H, split, gc):
    top_h = even(H * split)
    bot_h = H - top_h
    manual = gc.get("mode") == "manual"
    fc = seg["facecam"]
    if not manual and not fc and gc.get("no_facecam") == "fit":
        return {**seg, "kind": "fit-gameplay"}
    if manual and gc.get("facecam"):
        top = _manual_crop_box(gc["facecam"], W / top_h, sw, sh)
    elif fc:
        top = tracking.facecam_box(fc, W / top_h, sw, sh)
    else:
        w, h, _, _ = center_crop(sw, sh, W / top_h)
        w, h = max(2, even(w / 2)), max(2, even(h / 2))
        top = (w, h, even((sw - w) / 2), 0)

    if gc.get("gameplay_fit"):
        bottom = None
    elif manual and gc.get("gameplay"):
        bottom = _manual_crop_box(gc["gameplay"], W / bot_h, sw, sh)
    else:
        w, h, x, y = center_crop(sw, sh, W / bot_h)
        bottom = (w, h, gameplay_avoid_facecam(x, w, fc, sw), y)
    if gc.get("swap"):
        top, bottom, top_h = bottom, top, bot_h
    return {**seg, "kind": "gaming", "top": top_h, "boxes": [top, bottom]}


def video_graph(fmt, src_w, src_h, W, H, gaming_split=0.40, analysis=None, gaming_crop=None, framing=None):
    segs = format_layout(fmt, src_w, src_h, W, H, gaming_split, analysis, gaming_crop, framing)
    if segs[0]["kind"] not in ("fit", "blur"):
        # Subtitle positioning is strictly independent of face tracking / facecam / dual-shot framing.
        return segments_graph(segs, W, H), None
    fit = f"scale={W}:{H}:force_original_aspect_ratio=decrease:force_divisible_by=2:flags=lanczos"
    shot = segs[0]
    y = shot.get("y", 0.5)
    if shot["kind"] == "fit":
        return f"[0:v]{_fit_filter(W, H, y, shot['color'])}[base]", None
    if shot["kind"] == "blur":
        radius = min(shot["blur"], min(W, H) // 4)
        dim = shot["dim"]
        return (f"[0:v]split=2[bg][fg];"
                f"[bg]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},boxblur={radius}:2,drawbox=0:0:iw:ih:color=black@{dim}:t=fill[bgb];"
                f"[fg]{fit}[fgs];[bgb][fgs]overlay=(W-w)/2:(H-h)*{y},setsar=1[base]"), None




def parse_clip_segments(clip: dict) -> list[dict]:
    """Parse kolom clips.segments (JSON/list) menjadi daftar [{"s": float, "e": float, "note": str}, ...]."""
    import json
    raw = clip.get("segments")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw or "[]")
        except ValueError:
            raw = []
    if not isinstance(raw, list):
        return []
    out = []
    for item in raw:
        try:
            if isinstance(item, dict):
                s, e = float(item["s"]), float(item["e"])
                note = str(item.get("note") or "")[:80].strip()
            elif isinstance(item, (list, tuple)) and len(item) >= 2:
                s, e = float(item[0]), float(item[1])
                note = ""
            else:
                continue
        except (KeyError, TypeError, ValueError):
            continue
        if s >= 0 and e - s >= 0.4:
            out.append({"s": round(s, 3), "e": round(e, 3), "note": note})
    return out


def clip_segments(clip: dict, source_dur: float | None = None) -> list[tuple[float, float]]:
    """Kembalikan daftar segmen sumber [(s, e), ...] untuk klip.

    - Kompilasi (segments tidak kosong): daftar potongan [(s1, e1), (s2, e2), ...].
      Jika hook_clip_on juga aktif (>=2 segmen), tambahkan teaser 5 dtk dari peak_s di awal bila belum di awal.
    - Normal: [(start_s, end_s)]
    - Hook 5 dtk di depan (hook_clip_on=1):
      [(h_start, h_end), (m_start, m_end)]
      = 5 detik momen viral/heatmap di awal, lalu sisa durasinya adalah momen tepat sebelum kejadian itu.
    """
    custom = parse_clip_segments(clip)
    if custom:
        max_e = max(x["e"] for x in custom)
        src_dur = float(source_dur) if source_dur and source_dur > 0 else max_e
        segs = []
        for x in custom:
            s = max(0.0, min(x["s"], src_dur))
            e = max(0.0, min(x["e"], src_dur))
            if e - s >= 0.4:
                segs.append((round(s, 3), round(e, 3)))
        if segs:
            if clip.get("hook_clip_on") and len(segs) >= 2:
                peak = clip.get("peak_s")
                if peak is not None:
                    pk = float(peak)
                    # jika peak berada di segmen selain segmen pertama, taruh teaser 5 dtk di depan
                    first_s, first_e = segs[0]
                    if not (first_s <= pk < first_e):
                        h_s = max(0.0, min(pk, max(0.0, src_dur - 2.5)))
                        h_e = min(src_dur, h_s + 5.0)
                        for ss, se in segs:
                            if ss <= pk < se:
                                h_e = min(se, h_s + 5.0)
                                break
                        if h_e - h_s >= 1.5:
                            segs = [(round(h_s, 3), round(h_e, 3)), *segs]
            return segs

    start, end = float(clip["start_s"]), float(clip["end_s"])
    total = max(3.0, end - start)
    if not clip.get("hook_clip_on") or total < 10.0:
        return [(start, end)]
    src_dur = float(source_dur) if source_dur and source_dur > end else end
    hook_dur = min(5.0, max(2.5, total * 0.25))
    main_dur = max(3.0, total - hook_dur)
    peak = clip.get("peak_s")
    if peak is None:
        peak = start + total * 0.65
    h_start = max(0.0, min(float(peak), max(0.0, src_dur - hook_dur)))
    h_end = min(src_dur, h_start + hook_dur)
    # bagian kedua = momen sebelum kejadian viral (mis. 25 dtk sebelum momen 5 dtk untuk klip 30 dtk)
    if h_start >= 3.0:
        m_end = h_start
        m_start = max(0.0, m_end - main_dur)
        if m_end - m_start < 3.0:
            m_start, m_end = start, min(src_dur, start + main_dur)
    else:
        m_start = start
        m_end = min(src_dur, start + main_dur)
    return [(round(h_start, 3), round(h_end, 3)), (round(m_start, 3), round(m_end, 3))]


def _has_audio(src: Path) -> bool:
    try:
        out = subprocess.check_output(
            [FFPROBE, "-v", "error", "-select_streams", "a:0", "-show_entries", "stream=codec_type", "-of", "csv=p=0", str(src)],
            text=True, timeout=10,
        )
        return "audio" in out
    except Exception:  # noqa: BLE001
        return True


def overlay_graph(graph, next_idx, clip, words, W, H, work, style, watermark, cap_pos, segs, preview=False,
                  speed_rate=1.0, frame_cfg=None, video_adj=None):
    import json

    fmt = clip["format"]
    start, end = float(clip["start_s"]), float(clip["end_s"])
    wm = watermark or {}
    extra_inputs = []

    fc = frame_studio.normalize_frame_config(frame_cfg if frame_cfg is not None else clip.get("frame_config"))
    va = frame_studio.normalize_video_adjust(video_adj if video_adj is not None else clip.get("video_adjust"))
    frame_snippet, bg_extra = frame_studio.build_frame_post_filter("base", "base_framed", W, H, fc, va, bg_input_idx=next_idx)
    graph += frame_snippet
    if bg_extra:
        extra_inputs.extend(bg_extra)
        next_idx += 1

    base_label = "base_framed"
    v_spd = speed_mod.video_speed_filter(speed_rate) if not preview else ""
    if v_spd:
        graph += f";[{base_label}]{v_spd}[base_spd]"
        base_label = "base_spd"

    # Branded Visual Frame Assets (e.g. NIGHTCROW CLIPS RGBA PNG layers)
    branded_layers = frame_studio.resolve_branded_layer_paths(fc)
    if branded_layers and fc.get("overlay_opacity", 1.0) > 0.01:
        b_scale = max(0.50, min(1.25, float(fc.get("overlay_scale", 1.0))))
        b_op = max(0.05, min(1.0, float(fc.get("overlay_opacity", 1.0))))
        b_px = max(0.0, min(1.0, float(fc.get("overlay_x", 0.5))))
        b_py = max(0.0, min(1.0, float(fc.get("overlay_y", 0.5))))
        bw = even(W * b_scale)
        for li, lp in enumerate(branded_layers):
            lbl_in = f"bf{li}"
            lbl_out = f"base_bf{li}"
            graph += (
                f";[{next_idx}:v]scale={bw}:-2:flags=lanczos,format=rgba,colorchannelmixer=aa={b_op:.2f}[{lbl_in}];"
                f"[{base_label}][{lbl_in}]overlay=(W-w)*{b_px:.3f}:(H-h)*{b_py:.3f}:shortest=1:format=auto[{lbl_out}]"
            )
            base_label = lbl_out
            extra_inputs.extend(["-loop", "1", "-i", str(lp.resolve())])
            next_idx += 1

    # Transparent graphic overlay (lower third, headline graphic, quote graphic) preserving RGBA alpha
    raw_fc = frame_studio.parse_json_dict(frame_cfg if frame_cfg is not None else clip.get("frame_config"))
    ov_path = str(raw_fc.get("overlay_path") or "").strip()
    if not ov_path and raw_fc.get("overlay_asset_id"):
        import db as _db
        arow = _db.one("SELECT file_path FROM assets WHERE id=?", (raw_fc["overlay_asset_id"],))
        if arow and arow.get("file_path"):
            ov_path = arow["file_path"]
    if ov_path and Path(ov_path).is_file():
        ov_scale = max(0.10, min(1.0, float(raw_fc.get("overlay_scale", 1.0))))
        ov_op = max(0.05, min(1.0, float(raw_fc.get("overlay_opacity", 1.0))))
        ov_w = even(W * ov_scale)
        ov_px = max(0.0, min(1.0, float(raw_fc.get("overlay_x", 0.5))))
        ov_py = max(0.0, min(1.0, float(raw_fc.get("overlay_y", 0.5))))
        ov_st = max(0.0, float(raw_fc.get("overlay_start_s", 0.0)))
        ov_en = float(raw_fc.get("overlay_end_s", 0.0))
        en_expr = f":enable='between(t,{ov_st:.3f},{ov_en:.3f})'" if (ov_en > ov_st and not preview) else ""
        graph += (
            f";[{next_idx}:v]scale={ov_w}:-2:flags=lanczos,format=rgba,colorchannelmixer=aa={ov_op:.2f}[ovl];"
            f"[{base_label}][ovl]overlay=(W-w)*{ov_px:.3f}:(H-h)*{ov_py:.3f}:shortest=1:format=auto{en_expr}[base_ovl]"
        )
        base_label = "base_ovl"
        extra_inputs.extend(["-loop", "1", "-i", str(Path(ov_path).resolve())])
        next_idx += 1

    if wm.get("mode") == "image" and wm.get("image") and Path(wm["image"]).exists():
        ww = even(W * float(wm.get("size", 0.18)))
        op = max(0.05, min(1.0, float(wm.get("opacity", 0.85))))
        wm_margin = max(0.01, min(0.15, float(wm.get("margin_pct", 0.03))))
        m = round(W * wm_margin)
        pos = wm.get("position", "tr")
        ox = f"{m}" if pos in ("tl", "bl") else f"W-w-{m}"
        oy = f"{m}" if pos in ("tl", "tr") else f"H-h-{m}"
        graph += (f";[{next_idx}:v]scale={ww}:-2:flags=lanczos,format=rgba,colorchannelmixer=aa={op:.2f}[wm];"
                  f"[{base_label}][wm]overlay={ox}:{oy}:shortest=1:format=auto[basew]")
        base_label = "basew"
        extra_inputs.extend(["-loop", "1", "-i", str(wm["image"])])
        next_idx += 1
    wm_text = wm.get("text", "").strip() if wm.get("mode") == "text" else ""

    subs = bool(clip.get("subtitle_on", 1))
    title = clip.get("hook_title") if clip.get("title_overlay") else None
    fopts = json.loads(clip.get("format_options") or "{}") if isinstance(clip.get("format_options"), str) else (clip.get("format_options") or {})
    caption_fx = fopts.get("caption_fx") if isinstance(fopts, dict) else None
    hook_style = fopts.get("hook_style") if isinstance(fopts, dict) else None
    if subs or title or wm_text:
        title_y = 0.06 if fmt == "gaming916" else 0.10
        ass = work / ("captions.ass" if preview else f"clip_{clip['id']}.ass")
        req_fonts = []
        if isinstance(caption_fx, dict) and caption_fx.get("font_family"):
            resolved = font_mgr.resolve_font(caption_fx["font_family"])
            caption_fx = {**caption_fx, "font_family": resolved["family"]}
            req_fonts.append(resolved["family"])
        if isinstance(style, dict) and style.get("font_family"):
            req_fonts.append(style["font_family"])
        if isinstance(hook_style, dict) and hook_style.get("font_family"):
            req_fonts.append(hook_style["font_family"])
        ass.write_text(
            build_ass(words, start, end, W, H, style=style,
                      overrides=json.loads(clip.get("caption_overrides") or "{}"), positions=cap_pos,
                      subtitles=subs, title=title, title_y=title_y,
                      watermark_text=wm_text, watermark_pos=wm.get("position", "tr"),
                      watermark_opacity=float(wm.get("opacity", 0.85)),
                      watermark_margin_pct=float(wm.get("margin_pct", 0.03)),
                      segments=segs, caption_fx=caption_fx, hook_style=hook_style,
                      speed_rate=speed_rate),
            encoding="utf-8",
        )
        staged_fonts = font_mgr.stage_fonts_dir(work, req_fonts)
        fontsdir = f":fontsdir={rel_filter_path(staged_fonts, work)}" if staged_fonts.exists() else (
            f":fontsdir={rel_filter_path(FONTS, work)}" if FONTS.exists() else ""
        )
        graph += f";[{base_label}]ass={ass.name}{fontsdir}[v]"
    else:
        graph += f";[{base_label}]null[v]"

    return graph, extra_inputs


def render_clip(src: Path, src_w, src_h, clip: dict, words, out_path: Path, work: Path, job, style=None,
                analysis=None, watermark=None, on_progress=None, source_dur=None, speed_info=None):
    """watermark: {"mode": "off|text|image", "text", "image" (path), "position", "opacity", "size", "margin_pct"}"""
    import json

    src = Path(src)
    out_path = Path(out_path)
    work = Path(work)
    if out_path.resolve() == src.resolve():
        raise RuntimeError("Path output tidak boleh menimpa file video sumber.")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    work.mkdir(parents=True, exist_ok=True)

    fmt = clip["format"]
    va = frame_studio.normalize_video_adjust(clip.get("video_adjust"))
    fc = frame_studio.normalize_frame_config(clip.get("frame_config"))
    W, H = frame_studio.resolve_output_dimensions(fmt, clip["resolution"], va, out_size)

    spd = speed_info if isinstance(speed_info, dict) else speed_mod.resolve_clip_speed(clip)
    eff_speed = float(spd.get("effective_speed", 1.0))
    preserve_pitch = bool(spd.get("preserve_pitch", True))
    pitch_st = float(spd.get("pitch_shift_semitones", 0.0))

    gc = json.loads(clip.get("gaming_crop") or "{}")
    segs = clip_segments(clip, source_dur)
    multi = len(segs) >= 2
    framing = json.loads(clip.get("format_options") or "{}").get(fmt)
    if not va.get("auto_reframe", True):
        analysis = None
    graph, cap_pos = video_graph(fmt, src_w, src_h, W, H, clip.get("gaming_split", 0.40), analysis, gc, framing)
    # FFmpeg autorotates each input. Materialize square pixels before any pixel-based crop.
    graph = graph.replace("[0:v]", f"[0:v]scale={src_w}:{src_h},setsar=1,", 1)
    base_dur = sum(max(0.0, e - s) for s, e in segs)
    dur = speed_mod.effective_duration(base_dur, eff_speed)
    a_spd = speed_mod.audio_speed_filter(eff_speed, preserve_pitch=preserve_pitch, pitch_shift_semitones=pitch_st)

    if multi:
        input_args = []
        pre = []
        concat_in = []
        n = len(segs)
        for k, (ss, se) in enumerate(segs):
            d = max(0.2, se - ss)
            input_args.extend(["-ss", f"{ss:.3f}", "-t", f"{d:.3f}", "-i", src])
            pre.append(f"[{k}:v]setpts=PTS-STARTPTS[sv{k}]")
            af = ["asetpts=PTS-STARTPTS"]
            if d > 0.08:
                if k > 0:
                    af.append("afade=t=in:st=0:d=0.02")
                if k < n - 1:
                    af.append(f"afade=t=out:st={max(0.0, d - 0.02):.3f}:d=0.02")
            pre.append(f"[{k}:a:0]{','.join(af)}[sa{k}]")
            concat_in.append(f"[sv{k}][sa{k}]")
        prefix = ";".join(pre) + ";" + "".join(concat_in) + f"concat=n={n}:v=1:a=1[rawv][aout];"
        graph = prefix + graph.replace("[0:v]", "[rawv]", 1)
        if a_spd:
            graph += f";[aout]{a_spd}[aout_spd]"
            audio_map = "[aout_spd]"
        else:
            audio_map = "[aout]"
        next_idx = n
    else:
        ss, se = segs[0]
        input_args = ["-ss", f"{ss:.3f}", "-t", f"{max(0.2, se - ss):.3f}", "-i", src]
        if a_spd and _has_audio(src):
            graph += f";[0:a:0]{a_spd}[aout_spd]"
            audio_map = "[aout_spd]"
        else:
            audio_map = "0:a:0?"
        next_idx = 1

    graph, extra_inputs = overlay_graph(
        graph, next_idx, clip, words, W, H, work, style, watermark, cap_pos, segs,
        speed_rate=eff_speed, frame_cfg=fc, video_adj=va,
    )

    tmp = out_path.with_name(out_path.stem + ".part.mp4")
    try:
        _encode(job, input_args, dur, graph, audio_map, tmp, work, extra_inputs, on_progress)
    except BaseException:
        tmp.unlink(missing_ok=True)  # batal / gagal: jangan tinggalkan file setengah jadi
        raise
    os.replace(tmp, out_path)

    thumb = work / f"thumb_{clip['id']}.jpg"
    job.run([FFMPEG, "-hide_banner", "-y", "-ss", f"{min(1.5, dur / 2):.2f}", "-i", out_path,
             "-frames:v", "1", "-vf", "scale=360:-2", "-q:v", "4", thumb])
    return thumb


def render_sequence(clip_paths: list[Path], out_path: Path, work: Path, job, W: int = 1080, H: int = 1920):
    """Concatenate rendered per-clip MP4 files into one finished sequence video with normalized geometry & audio."""
    if not clip_paths:
        raise ValueError("Tidak ada klip untuk digabungkan dalam urutan.")
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    work = Path(work)
    work.mkdir(parents=True, exist_ok=True)

    input_args = []
    parts = []
    concat_in = []
    n = len(clip_paths)
    for k, p in enumerate(clip_paths):
        input_args.extend(["-i", str(Path(p).resolve())])
        parts.append(
            f"[{k}:v]scale={W}:{H}:force_original_aspect_ratio=decrease:flags=lanczos,"
            f"pad={W}:{H}:(ow-iw)/2:(oh-ih)/2:color=#090909,setsar=1,fps=30[sv{k}]"
        )
        parts.append(f"[{k}:a:0]aresample=48000,aformat=channel_layouts=stereo[sa{k}]")
        concat_in.append(f"[sv{k}][sa{k}]")
    graph = ";".join(parts) + ";" + "".join(concat_in) + f"concat=n={n}:v=1:a=1[v][a]"
    tmp = out_path.with_name(out_path.stem + ".part.mp4")
    try:
        job.run([
            FFMPEG, "-hide_banner", "-y", *input_args,
            "-filter_complex", graph, "-map", "[v]", "-map", "[a]",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "19", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", tmp,
        ], cwd=work, timeout=300)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    os.replace(tmp, out_path)
    return out_path


def render_preview(src, src_w, src_h, clip, words, timestamp, work, job, style, analysis, watermark, source_dur, speed_info=None):
    """Render satu frame pada timestamp output dengan ASS, Frame Studio, Video Adjustment, dan watermark ekspor."""
    import json

    va = frame_studio.normalize_video_adjust(clip.get("video_adjust"))
    fc = frame_studio.normalize_frame_config(clip.get("frame_config"))
    W, H = frame_studio.resolve_output_dimensions(clip["format"], clip["resolution"], va, out_size)
    fmt = clip["format"]
    spd = speed_info if isinstance(speed_info, dict) else speed_mod.resolve_clip_speed(clip)
    eff_speed = float(spd.get("effective_speed", 1.0))

    gc = json.loads(clip.get("gaming_crop") or "{}")
    split = clip.get("gaming_split", 0.40)
    segs = clip_segments(clip, source_dur)
    base_total = sum(e - s for s, e in segs)
    out_total = speed_mod.effective_duration(base_total, eff_speed)
    timestamp = max(0.0, min(timestamp, max(0.0, out_total - 0.05)))
    # Convert output timeline timestamp back to source timeline position
    remaining = timestamp * eff_speed
    source_time = segs[0][0]
    for ss, se in segs:
        if remaining < se - ss:
            source_time = ss + remaining
            break
        remaining -= se - ss

    framing = json.loads(clip.get("format_options") or "{}").get(fmt)
    if not va.get("auto_reframe", True):
        analysis = None
    graph, cap_pos = video_graph(fmt, src_w, src_h, W, H, split, analysis, gc, framing)
    shots = format_layout(fmt, src_w, src_h, W, H, split, analysis, gc, framing)
    if len(shots) > 1:
        shot = next((s for s in shots if timestamp * eff_speed < s["e"]), shots[-1])
        graph = segments_graph([shot], W, H)
    source = f"scale={src_w}:{src_h},setsar=1,setpts=PTS-STARTPTS+{timestamp:.6f}/TB"
    graph = graph.replace("[0:v]", f"[0:v]{source},", 1)
    graph, extra = overlay_graph(
        graph, 1, clip, words, W, H, work, style, watermark, cap_pos, segs,
        preview=True, speed_rate=eff_speed, frame_cfg=fc, video_adj=va,
    )
    out = work / "preview.jpg"
    job.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-ss", f"{source_time:.6f}", "-i", src, *extra,
             "-filter_complex", graph, "-map", "[v]", "-frames:v", "1", "-q:v", "2", out],
            cwd=work, timeout=25)
    return out.read_bytes()


def effective_render_config(clip: dict, style: dict | None = None, project: dict | None = None, settings: dict | None = None) -> dict:
    """Return the exact unified rendering configuration used by both preview and FFmpeg export."""
    fmt = clip.get("format", "face916")
    res = clip.get("resolution", "1080p")
    va = frame_studio.normalize_video_adjust(clip.get("video_adjust"))
    fc = frame_studio.normalize_frame_config(clip.get("frame_config"))
    W, H = frame_studio.resolve_output_dimensions(fmt, res, va, out_size)
    spd = speed_mod.resolve_clip_speed(clip, project=project, settings=settings)
    fopts = json.loads(clip.get("format_options") or "{}") if isinstance(clip.get("format_options"), str) else (clip.get("format_options") or {})
    framing = (fopts.get(fmt) or {"mode": "auto"}) if isinstance(fopts, dict) else {"mode": "auto"}
    caption_fx = (fopts.get("caption_fx") or {"shadow_px": None, "animation": "none", "alignment": "center", "highlight_mode": "word"}) if isinstance(fopts, dict) else {}
    hook_style = (fopts.get("hook_style") or {
        "font_family": "Poppins ExtraBold",
        "font_size": 76,
        "position_y": 0.06 if fmt == "gaming916" else 0.10,
        "alignment": "center",
        "color": "#111111",
        "bg_color": "#FFFFFF",
        "box": True,
        "duration_s": 3.0,
    }) if isinstance(fopts, dict) else {}
    rev = clip.get("review_status", "pending")
    base_dur = round(max(0.0, float(clip.get("end_s", 0.0)) - float(clip.get("start_s", 0.0))), 2)
    eff_dur = round(speed_mod.effective_duration(base_dur, spd["effective_speed"]), 2)
    return {
        "clip_id": clip.get("id"),
        "format": fmt,
        "resolution": res,
        "dimensions": [W, H],
        "start_s": float(clip.get("start_s", 0.0)),
        "end_s": float(clip.get("end_s", 0.0)),
        "base_duration_s": base_dur,
        "duration_s": eff_dur,
        "speed": spd,
        "face_tracking": bool(clip.get("face_tracking", 1)) and va.get("auto_reframe", True),
        "framing": framing,
        "frame_config": fc,
        "video_adjust": va,
        "subtitle_on": bool(clip.get("subtitle_on", 1)),
        "caption_style": (style or {}).get("name") if isinstance(style, dict) else None,
        "caption_fx": caption_fx,
        "title_overlay": bool(clip.get("title_overlay", 0)),
        "hook_style": hook_style,
        "hook_clip_on": bool(clip.get("hook_clip_on", 0)),
        "review_status": rev,
        "render_allowed": rev == "approved",
    }


def _encode(job, input_args, dur, graph, audio_map, tmp, work, extra_inputs=(), on_progress=None):
    job.run([
        FFMPEG, "-hide_banner", "-nostats", "-progress", "pipe:1", "-y", *input_args, *extra_inputs,
        "-filter_complex", graph, "-map", "[v]", "-map", audio_map, "-shortest",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "19", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", tmp,
    ], cwd=work, on_progress=on_progress, total_s=dur)
