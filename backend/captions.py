"""Caption word-by-word sebagai file ASS (satu sumber untuk render).

Kata dikelompokkan per 1-3 kata. Kata yang sedang diucapkan diberi warna highlight.
"""
import re

DEFAULT_STYLE = {
    "font_family": "Poppins ExtraBold",
    "font_size": 82,           # pada tinggi 1920; diskalakan ke resolusi output
    "color": "#FFFFFF",
    "highlight_color": "#FFD400",
    "outline_color": "#000000",
    "outline_px": 6,
    "bold": 0,
    "uppercase": 1,
    "words_per_line": 3,
    "position_y": 0.75,        # default Shorts/TikTok lower-center (75% dari atas)
}


def ass_color(hex_, alpha_hex="00"):
    h = hex_.lstrip("#")
    r, g, b = h[0:2], h[2:4], h[4:6]
    return f"&H{alpha_hex}{b}{g}{r}".upper()


def ass_time(t):
    t = max(0.0, t)
    cs = int(round(t * 100))
    return f"{cs // 360000}:{(cs // 6000) % 60:02d}:{(cs // 100) % 60:02d}.{cs % 100:02d}"


def clean(text):
    return text.replace("\\", "").replace("{", "(").replace("}", ")").replace("\n", " ")


def group_words(words, max_words):
    groups, cur = [], []
    for i, w in enumerate(words):
        cur.append(w)
        nxt = words[i + 1] if i + 1 < len(words) else None
        brk = (
            len(cur) >= max_words
            or re.search(r"[.,?!…;:]$", w["t"])
            or (nxt is not None and nxt["s"] - w["e"] > 0.5)
            or nxt is None
        )
        if brk:
            groups.append(cur)
            cur = []
    return groups


def build_ass(words, clip_start, clip_end, width, height, style=None, overrides=None, positions=None,
              subtitles=True, title=None, title_y=0.10, watermark_text="", watermark_pos="tr",
              watermark_opacity=0.85, segments=None, caption_fx=None, hook_style=None,
              speed_rate=1.0, watermark_margin_pct=0.03):
    """words: transkrip penuh [{t,s,e}]. Kembalikan teks file ASS untuk satu klip.

    positions: [(s, e, y)] posisi vertikal caption (0..1) per rentang waktu klip.
    y=None berarti posisi bawaan gaya. e=0 di segmen terakhir = sampai akhir.
    title: judul hook yang tampil di 3 detik pertama (None = tidak ada).
    segments: daftar segmen sumber [(src_s, src_e), ...] untuk mode Hook 5 detik di depan.
    speed_rate: faktor kecepatan klip (default 1.0); semua timestamp ASS diskalakan 1/speed_rate.
    """
    st = {**DEFAULT_STYLE, **(style or {})}
    fx = caption_fx if isinstance(caption_fx, dict) else {}
    overrides = overrides or {}
    spd = max(0.25, min(4.0, float(speed_rate or 1.0)))
    scale = height / 1920
    if width > height:  # landscape: caption relatif ke tinggi lebih kecil
        scale = height / 1080 * 0.75

    eff_font_family = str(fx.get("font_family") or st["font_family"])
    eff_font_size = fx.get("font_size") if fx.get("font_size") is not None else st["font_size"]
    eff_pos_y = fx.get("position_y") if fx.get("position_y") is not None else st.get("position_y", 0.75)
    eff_pos_y = max(0.08, min(0.92, float(eff_pos_y)))
    if fx.get("font_weight") is not None:
        fw = str(fx.get("font_weight")).lower()
        eff_bold = fw in ("bold", "extrabold", "black", "700", "800", "900", "600", "1", "true")
    elif fx.get("bold") is not None:
        eff_bold = bool(fx["bold"])
    else:
        eff_bold = bool(st.get("bold"))
    eff_color = str(fx.get("color") or st["color"])
    eff_hi_color = str(fx.get("highlight_color") or st["highlight_color"])
    eff_outline_color = str(fx.get("outline_color") or st["outline_color"])
    eff_outline_px = fx.get("outline_px") if fx.get("outline_px") is not None else st["outline_px"]
    eff_box = bool(fx["box"]) if fx.get("box") is not None else bool(st.get("box"))
    letter_spacing = max(-4.0, min(20.0, float(fx["letter_spacing"] if fx.get("letter_spacing") is not None else 0.0)))
    timing_offset = max(-2.0, min(2.0, float(fx["timing_offset_s"] if fx.get("timing_offset_s") is not None else 0.0)))
    display_mode = str(fx.get("display_mode") or "default").lower()
    active_word_bg = str(fx.get("active_word_bg") or "").strip()

    safe_margin_pct = max(0.04, min(0.20, float(fx["safe_margin_pct"] if fx.get("safe_margin_pct") is not None else 0.06)))
    max_width_pct = max(0.50, min(0.96, float(fx["max_width_pct"] if fx.get("max_width_pct") is not None else 0.88)))
    margin_side = round(width * max(safe_margin_pct, (1.0 - max_width_pct) / 2.0))
    bg_opacity = max(0.0, min(1.0, float(fx["bg_opacity"] if fx.get("bg_opacity") is not None else 0.85)))
    bg_alpha = f"{round((1.0 - bg_opacity) * 255):02X}"
    bg_pad_px = fx.get("bg_padding")

    size = max(18, round(max(20, min(200, float(eff_font_size))) * scale))
    outline = max(1, round((bg_pad_px if (eff_box and bg_pad_px is not None) else eff_outline_px) * scale))

    # Subtitle positioning is strictly independent of face tracking / facecam unless explicit positions are passed
    def y_at(t):
        if positions:
            for k, (ps, pe, py) in enumerate(positions):
                last = k == len(positions) - 1
                if ps <= t and (t < pe or last or pe <= ps) and py is not None:
                    return round(height * max(0.08, min(0.92, float(py))))
        return round(height * eff_pos_y)
    base, hi = ass_color(eff_color), ass_color(eff_hi_color)

    segs = list(segments) if segments else [(clip_start, clip_end)]
    total_dur = sum(max(0.0, e - s) for s, e in segs) / spd

    shadow_px = fx.get("shadow_px")
    if shadow_px is not None:
        shadow_val = max(0, min(10, int(shadow_px)))
    else:
        shadow_val = 0 if eff_box else max(1, outline // 2)
    align_key = str(fx.get("alignment") or "center").lower()
    an_code = {"left": 4, "center": 5, "right": 6}.get(align_key, 5)
    pos_x = margin_side if align_key == "left" else (width - margin_side) if align_key == "right" else width // 2
    anim_mode = str(fx.get("animation") or "none").lower()
    hi_mode = str(fx.get("highlight_mode") or "word").lower()

    if eff_box:
        # BorderStyle 3 = kotak solid; libass memakai OutlineColour sebagai warna kotak + alpha
        cap_style = (f"Style: Cap,{eff_font_family},{size},{base},{base},{ass_color(eff_outline_color, bg_alpha)},"
                     f"&H00000000,{-1 if eff_bold else 0},0,0,0,100,100,{letter_spacing:.1f},0,3,{outline},{shadow_val},{an_code},{margin_side},{margin_side},0,1\n")
    else:
        cap_style = (f"Style: Cap,{eff_font_family},{size},{base},{base},{ass_color(eff_outline_color)},"
                     f"&H80000000,{-1 if eff_bold else 0},0,0,0,100,100,{letter_spacing:.1f},0,1,{outline},{shadow_val},"
                     f"{an_code},{margin_side},{margin_side},0,1\n")
    hs = hook_style if isinstance(hook_style, dict) else {}
    h_font = str(hs.get("font_family") or "Poppins ExtraBold")
    h_size = max(16, round(max(24, min(160, int(hs.get("font_size") or 76))) * scale))
    h_bold = bool(hs.get("bold", False))
    h_shadow = max(0, min(10, int(hs["shadow_px"]))) if hs.get("shadow_px") is not None else (0 if bool(hs.get("box", True)) else 2)
    h_color = ass_color(str(hs.get("color") or "#111111"))
    h_bg = ass_color(str(hs.get("bg_color") or "#FFFFFF"))
    h_box = bool(hs.get("box", True))
    h_align_key = str(hs.get("alignment") or "center").lower()
    h_an = {"left": 4, "center": 5, "right": 6}.get(h_align_key, 5)
    h_pos_x = round(width * 0.08) if h_align_key == "left" else round(width * 0.92) if h_align_key == "right" else width // 2
    h_pos_y = float(hs["position_y"]) if hs.get("position_y") is not None else float(title_y)
    h_pos_y = max(0.05, min(0.95, h_pos_y))
    h_dur = max(1.0, min(15.0, float(hs.get("duration_s") or 3.0)))
    h_border_style = 3 if h_box else 1
    h_outline = max(2, round(16 * scale)) if h_box else max(2, round(5 * scale))
    title_style = (f"Style: Title,{h_font},{h_size},{h_color},{h_color},{h_bg},&H80000000,"
                   f"{-1 if h_bold else 0},0,0,0,100,100,0,0,{h_border_style},{h_outline},{h_shadow},{h_an},60,60,0,1\n")

    a = f"{round((1 - max(0.05, min(1.0, watermark_opacity))) * 255):02X}"
    wm_style = (f"Style: WM,Poppins SemiBold,{max(14, round(44 * scale))},&H{a}FFFFFF,&H{a}FFFFFF,&H{a}000000,"
                f"&H{a}000000,0,0,0,0,100,100,0,0,1,{max(1, round(3 * scale))},0,7,0,0,0,1\n")

    head = (
        "[Script Info]\nScriptType: v4.00+\nWrapStyle: 0\nScaledBorderAndShadow: yes\n"
        f"PlayResX: {width}\nPlayResY: {height}\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, "
        "Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, "
        "MarginR, MarginV, Encoding\n"
        + cap_style
        + title_style + wm_style + "\n"
        "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )
    lines = []
    if title and title.strip():
        dur = min(h_dur, total_dur)
        lines.append(f"Dialogue: 1,{ass_time(0)},{ass_time(dur)},Title,,0,0,0,,"
                     f"{{\\an{h_an}\\pos({h_pos_x},{round(height * h_pos_y)})\\fad(150,250)\\q0}}{clean(title.strip())}")
    if watermark_text:
        wm_m = max(0.01, min(0.15, float(watermark_margin_pct or 0.03)))
        m = round(width * wm_m)
        an = {"tl": 7, "tr": 9, "bl": 1, "br": 3}.get(watermark_pos, 9)
        x = m if an in (7, 1) else width - m
        y = m if an in (7, 9) else height - m
        lines.append(f"Dialogue: 2,{ass_time(0)},{ass_time(total_dur + 1)},WM,,0,0,0,,"
                     f"{{\\an{an}\\pos({x},{y})}}{clean(watermark_text)}")
    if subtitles:
        offset = 0.0
        if display_mode == "word":
            max_w = 1
        elif display_mode == "sentence":
            max_w = 7
        elif display_mode == "multiline":
            max_w = max(4, int(st["words_per_line"] or 3) * 2)
        else:
            max_w = max(1, int(st["words_per_line"] or 3))

        def _anim_tag(px: int, py: int) -> str:
            if anim_mode == "pop":
                return f"\\pos({px},{py})\\t(0,80,\\fscx108\\fscy108)\\t(80,160,\\fscx100\\fscy100)"
            if anim_mode == "fade":
                return f"\\pos({px},{py})\\fad(80,50)"
            if anim_mode == "slide":
                dy = max(12, round(24 * scale))
                return f"\\move({px},{py + dy},{px},{py},0,140)\\fad(80,40)"
            if anim_mode == "scale":
                return f"\\pos({px},{py})\\fscx85\\fscy85\\t(0,120,\\fscx100\\fscy100)"
            if anim_mode == "word_reveal":
                return f"\\pos({px},{py})\\fad(60,30)\\fscx94\\fscy94\\t(0,90,\\fscx100\\fscy100)"
            return f"\\pos({px},{py})"

        def _fmt_join(tokens: list[str]) -> str:
            if display_mode == "multiline" and len(tokens) >= 4:
                mid = (len(tokens) + 1) // 2
                return " ".join(tokens[:mid]) + "\\N" + " ".join(tokens[mid:])
            return " ".join(tokens)

        hi_bg_tag = ""
        hi_bg_reset = ""
        if active_word_bg and re.fullmatch(r"#[0-9A-Fa-f]{6}", active_word_bg):
            hi_bg_tag = f"\\3c{ass_color(active_word_bg)}"
            hi_bg_reset = f"\\3c{ass_color(eff_outline_color, bg_alpha if eff_box else '00')}"

        for seg_s, seg_e in segs:
            seg_dur = max(0.0, seg_e - seg_s)
            sel = []
            for idx, w in enumerate(words):
                if w["e"] <= seg_s or w["s"] >= seg_e:
                    continue
                t = overrides.get(str(idx), w["t"])
                if not t.strip():
                    continue
                sel.append({
                    "t": t.strip(),
                    "s": max(0.0, (offset + (max(w["s"], seg_s) - seg_s)) / spd + timing_offset),
                    "e": max(0.0, (offset + (min(w["e"], seg_e) - seg_s)) / spd + timing_offset),
                })
            groups = group_words(sel, max_w)
            seg_end_out = (offset + seg_dur) / spd
            for gi, g in enumerate(groups):
                g_end = g[-1]["e"]
                nxt_start = groups[gi + 1][0]["s"] if gi + 1 < len(groups) else seg_end_out
                hold = min(nxt_start, g_end + 0.4 / spd, seg_end_out)
                if hi_mode in ("phrase", "none"):
                    s = g[0]["s"]
                    e = hold
                    if e <= s:
                        continue
                    tokens = [clean(x["t"].upper() if st["uppercase"] else x["t"]) for x in g]
                    joined = _fmt_join(tokens)
                    text = f"{{\\c{hi}{hi_bg_tag}}}{joined}{{\\c{base}{hi_bg_reset}}}" if hi_mode == "phrase" else joined
                    lines.append(f"Dialogue: 0,{ass_time(s)},{ass_time(e)},Cap,,0,0,0,,{{\\an{an_code}{_anim_tag(pos_x, y_at(s * spd))}}}{text}")
                else:
                    for wi, w in enumerate(g):
                        s = w["s"]
                        e = g[wi + 1]["s"] if wi + 1 < len(g) else hold
                        if e <= s:
                            continue
                        parts = []
                        for k, x in enumerate(g):
                            if anim_mode == "word_reveal" and k > wi:
                                continue
                            txt = clean(x["t"].upper() if st["uppercase"] else x["t"])
                            parts.append(f"{{\\c{hi}{hi_bg_tag}}}{txt}{{\\c{base}{hi_bg_reset}}}" if k == wi else txt)
                        text = _fmt_join(parts)
                        lines.append(f"Dialogue: 0,{ass_time(s)},{ass_time(e)},Cap,,0,0,0,,{{\\an{an_code}{_anim_tag(pos_x, y_at(s * spd))}}}{text}")
            offset += seg_dur
    return head + "\n".join(lines) + "\n"
