"""Frame Studio & Video Adjustment composition helpers for DEATH Clips.

Builds deterministic, lightweight FFmpeg filtergraphs for:
  - Frame Studio: presets, border thickness, color, opacity, corner radius,
    inner/outer spacing, border styles (solid/double/hairline), video scale/position,
    and canvas background (solid color, blurred video, or local image).
  - Video Adjustment: aspect ratio (9:16, 16:9, 1:1, custom WxH), fit/fill/crop,
    zoom, pan (offset_x, offset_y), and background selection.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from config import ENGINE


def _resolve_repo_assets() -> Path:
    for cand in (ENGINE / "assets", Path(__file__).resolve().parents[1] / "assets", Path(__file__).resolve().parents[2] / "assets"):
        if (cand / "processed" / "transparent").is_dir():
            return cand
    return Path(__file__).resolve().parents[1] / "assets"


REPO_ASSETS = _resolve_repo_assets()

BRANDED_FRAMES: dict[str, dict] = {
    "nightcrow-clips-branded": {
        "id": "nightcrow-clips-branded",
        "name": "NIGHTCROW CLIPS — Branded Editorial Frame",
        "frame_type": "branded",
        "description": "Approved Raven illustration (top-left) + NIGHTCROW CLIPS typography + Obsidian/Bone/Blood-Red editorial frame.",
        "layers": {
            "full": str((REPO_ASSETS / "processed" / "transparent" / "nightcrow_clips_frame_full.png").resolve()),
            "base": str((REPO_ASSETS / "processed" / "transparent" / "nightcrow_clips_frame_base.png").resolve()),
            "raven": str((REPO_ASSETS / "processed" / "transparent" / "nightcrow_clips_raven_layer.png").resolve()),
            "title": str((REPO_ASSETS / "processed" / "transparent" / "nightcrow_clips_title_layer.png").resolve()),
        },
        "defaults": {
            "frame_type": "branded",
            "branded_preset_id": "nightcrow-clips-branded",
            "preset_id": "nightcrow-clips-branded",
            "enabled": True,
            "show_raven": True,
            "show_brand_text": True,
            "overlay_scale": 1.0,
            "overlay_x": 0.5,
            "overlay_y": 0.5,
            "overlay_opacity": 1.0,
        },
    },
}


def resolve_branded_layer_paths(frame_cfg: dict) -> list[Path]:
    """Return ordered RGBA PNG layer paths to composite for an enabled branded frame."""
    if not frame_cfg.get("enabled") or frame_cfg.get("frame_type") != "branded":
        return []
    bid = str(frame_cfg.get("branded_preset_id") or frame_cfg.get("preset_id") or "")
    spec = BRANDED_FRAMES.get(bid)
    if not spec:
        return []
    layers = spec["layers"]
    show_raven = bool(frame_cfg.get("show_raven", True))
    show_text = bool(frame_cfg.get("show_brand_text", True))
    if show_raven and show_text:
        p = Path(layers["full"])
        return [p] if p.is_file() else []
    out: list[Path] = []
    for key, on in (("base", True), ("raven", show_raven), ("title", show_text)):
        if on:
            p = Path(layers[key])
            if p.is_file():
                out.append(p)
    return out


FRAME_PRESETS: dict[str, dict] = {
    "none": {
        "id": "none",
        "name": "Tanpa Frame",
        "enabled": False,
        "thickness": 0,
        "color": "#E8E3D8",
        "opacity": 1.0,
        "corner_radius": 0,
        "padding": 0,
        "border_style": "solid",
        "background_mode": "solid",
        "background_color": "#090909",
        "background_image": "",
        "video_scale": 1.0,
        "pos_x": 0.5,
        "pos_y": 0.5,
    },
    "obsidian-editorial": {
        "id": "obsidian-editorial",
        "name": "Obsidian Editorial",
        "enabled": True,
        "thickness": 4,
        "color": "#E8E3D8",
        "opacity": 0.88,
        "corner_radius": 12,
        "padding": 48,
        "border_style": "solid",
        "background_mode": "solid",
        "background_color": "#090909",
        "background_image": "",
        "video_scale": 0.90,
        "pos_x": 0.5,
        "pos_y": 0.46,
    },
    "bloodline-border": {
        "id": "bloodline-border",
        "name": "Bloodline Border",
        "enabled": True,
        "thickness": 6,
        "color": "#8F2028",
        "opacity": 0.95,
        "corner_radius": 10,
        "padding": 52,
        "border_style": "double",
        "background_mode": "solid",
        "background_color": "#090909",
        "background_image": "",
        "video_scale": 0.88,
        "pos_x": 0.5,
        "pos_y": 0.46,
    },
    "minimal-bone": {
        "id": "minimal-bone",
        "name": "Minimal Bone",
        "enabled": True,
        "thickness": 2,
        "color": "#E8E3D8",
        "opacity": 0.72,
        "corner_radius": 6,
        "padding": 36,
        "border_style": "hairline",
        "background_mode": "blur",
        "background_color": "#090909",
        "background_image": "",
        "video_scale": 0.92,
        "pos_x": 0.5,
        "pos_y": 0.5,
    },
    "cinema-matte": {
        "id": "cinema-matte",
        "name": "Cinema Matte",
        "enabled": True,
        "thickness": 3,
        "color": "#85817B",
        "opacity": 0.80,
        "corner_radius": 0,
        "padding": 64,
        "border_style": "solid",
        "background_mode": "solid",
        "background_color": "#090909",
        "background_image": "",
        "video_scale": 0.86,
        "pos_x": 0.5,
        "pos_y": 0.48,
    },
}


def even(x: float) -> int:
    return max(2, int(round(x / 2)) * 2)


def _valid_hex(color: str | None, fallback: str = "#090909") -> str:
    if isinstance(color, str) and re.fullmatch(r"#[0-9A-Fa-f]{6}", color.strip()):
        return color.strip().upper()
    return fallback


def parse_json_dict(raw) -> dict:
    if isinstance(raw, dict):
        return dict(raw)
    if isinstance(raw, str) and raw.strip():
        try:
            d = json.loads(raw)
            return d if isinstance(d, dict) else {}
        except ValueError:
            return {}
    return {}


def normalize_frame_config(raw) -> dict:
    d = parse_json_dict(raw)
    preset_id = str(d.get("preset_id") or d.get("id") or "none")
    frame_type = str(d.get("frame_type") or ("branded" if preset_id in BRANDED_FRAMES else "procedural")).lower()
    if frame_type not in ("procedural", "branded"):
        frame_type = "procedural"
    if frame_type == "branded":
        bid = str(d.get("branded_preset_id") or (preset_id if preset_id in BRANDED_FRAMES else "nightcrow-clips-branded"))
        base = {**FRAME_PRESETS["none"], **(BRANDED_FRAMES.get(bid, {}).get("defaults") or {})}
        base.update(d)
        base["frame_type"] = "branded"
        base["branded_preset_id"] = bid
    else:
        base = dict(FRAME_PRESETS.get(preset_id, FRAME_PRESETS["none"]))
        base.update(d)
        base["frame_type"] = "procedural"

    enabled = bool(base.get("enabled", False))
    thickness = max(0, min(40, int(base.get("thickness") or 0)))
    opacity = max(0.0, min(1.0, float(base.get("opacity") if base.get("opacity") is not None else 1.0)))
    corner_radius = max(0, min(48, int(base.get("corner_radius") or 0)))
    padding = max(0, min(180, int(base.get("padding") or 0)))
    border_style = str(base.get("border_style") or "solid").lower()
    if border_style not in ("solid", "double", "hairline"):
        border_style = "solid"
    bg_mode = str(base.get("background_mode") or "solid").lower()
    if bg_mode not in ("solid", "blur", "image"):
        bg_mode = "solid"
    video_scale = max(0.45, min(1.5, float(base.get("video_scale") if base.get("video_scale") is not None else 1.0)))
    pos_x = max(0.0, min(1.0, float(base.get("pos_x") if base.get("pos_x") is not None else 0.5)))
    pos_y = max(0.0, min(1.0, float(base.get("pos_y") if base.get("pos_y") is not None else 0.5)))

    out = {
        "frame_type": frame_type,
        "branded_preset_id": str(base.get("branded_preset_id") or ""),
        "preset_id": preset_id,
        "enabled": enabled,
        "show_raven": bool(base.get("show_raven", True)),
        "show_brand_text": bool(base.get("show_brand_text", True)),
        "overlay_scale": round(max(0.50, min(1.25, float(base.get("overlay_scale") if base.get("overlay_scale") is not None else 1.0))), 3),
        "overlay_x": round(max(0.0, min(1.0, float(base.get("overlay_x") if base.get("overlay_x") is not None else 0.5))), 3),
        "overlay_y": round(max(0.0, min(1.0, float(base.get("overlay_y") if base.get("overlay_y") is not None else 0.5))), 3),
        "overlay_opacity": round(max(0.0, min(1.0, float(base.get("overlay_opacity") if base.get("overlay_opacity") is not None else 1.0))), 2),
        "thickness": thickness,
        "color": _valid_hex(base.get("color"), "#E8E3D8"),
        "opacity": round(opacity, 2),
        "corner_radius": corner_radius,
        "padding": padding,
        "border_style": border_style,
        "background_mode": bg_mode,
        "background_color": _valid_hex(base.get("background_color"), "#090909"),
        "background_image": str(base.get("background_image") or "").strip(),
        "video_scale": round(video_scale, 3),
        "pos_x": round(pos_x, 3),
        "pos_y": round(pos_y, 3),
    }
    for k in ("overlay_asset_id", "overlay_path", "overlay_start_s", "overlay_end_s"):
        if k in base and base[k] is not None:
            out[k] = base[k]
    return out


def normalize_video_adjust(raw) -> dict:
    d = parse_json_dict(raw)
    aspect = str(d.get("aspect_ratio") or "default").lower()
    if aspect not in ("default", "9:16", "16:9", "1:1", "custom"):
        aspect = "default"
    fit_mode = str(d.get("fit_mode") or "auto").lower()
    if fit_mode not in ("auto", "fill", "fit", "crop"):
        fit_mode = "auto"
    zoom = max(0.5, min(3.0, float(d.get("zoom") if d.get("zoom") is not None else 1.0)))
    offset_x = max(-1.0, min(1.0, float(d.get("offset_x") if d.get("offset_x") is not None else 0.0)))
    offset_y = max(-1.0, min(1.0, float(d.get("offset_y") if d.get("offset_y") is not None else 0.0)))
    bg_mode = str(d.get("background_mode") or "solid").lower()
    if bg_mode not in ("solid", "blur", "image"):
        bg_mode = "solid"
    custom_w = even(max(240, min(3840, int(d.get("custom_w") or 1080))))
    custom_h = even(max(240, min(3840, int(d.get("custom_h") or 1350))))
    auto_reframe = bool(d.get("auto_reframe", True))
    return {
        "aspect_ratio": aspect,
        "custom_w": custom_w,
        "custom_h": custom_h,
        "fit_mode": fit_mode,
        "zoom": round(zoom, 3),
        "offset_x": round(offset_x, 3),
        "offset_y": round(offset_y, 3),
        "background_mode": bg_mode,
        "background_color": _valid_hex(d.get("background_color"), "#090909"),
        "background_image": str(d.get("background_image") or "").strip(),
        "auto_reframe": auto_reframe,
    }


def resolve_output_dimensions(fmt: str, resolution: str, video_adjust: dict | None, default_out_size_fn) -> tuple[int, int]:
    """Compute output (W, H) taking Video Adjustment aspect ratio / custom dimensions into account."""
    va = normalize_video_adjust(video_adjust)
    ar = va["aspect_ratio"]
    if ar == "custom":
        return va["custom_w"], va["custom_h"]
    if ar == "9:16":
        return default_out_size_fn("face916", resolution)
    if ar == "16:9":
        return default_out_size_fn("landscape", resolution)
    if ar == "1:1":
        return default_out_size_fn("square", resolution)
    return default_out_size_fn(fmt, resolution)


def has_active_frame_or_adjust(frame_cfg: dict, video_adj: dict) -> bool:
    if frame_cfg.get("enabled") and frame_cfg.get("frame_type", "procedural") != "branded":
        return True
    if video_adj.get("fit_mode") in ("fit", "crop") or abs(video_adj.get("zoom", 1.0) - 1.0) > 1e-3:
        return True
    if abs(video_adj.get("offset_x", 0.0)) > 1e-3 or abs(video_adj.get("offset_y", 0.0)) > 1e-3:
        return True
    if video_adj.get("background_mode") == "image" and video_adj.get("background_image"):
        return True
    return False


def build_frame_post_filter(
    in_label: str,
    out_label: str,
    W: int,
    H: int,
    frame_cfg: dict,
    video_adj: dict,
    bg_input_idx: int | None = None,
) -> tuple[str, list[str]]:
    """Append Frame Studio + Video Adjustment composition onto an existing [W x H] stream.

    Returns (filter_snippet, extra_ffmpeg_inputs).
    """
    fc = normalize_frame_config(frame_cfg)
    va = normalize_video_adjust(video_adj)
    extra_inputs: list[str] = []

    if not has_active_frame_or_adjust(fc, va):
        return f";[{in_label}]null[{out_label}]", extra_inputs

    # Effective background mode/color/image (frame config takes precedence when enabled)
    bg_mode = fc["background_mode"] if fc["enabled"] else va["background_mode"]
    bg_color = fc["background_color"] if fc["enabled"] else va["background_color"]
    bg_image = fc["background_image"] if (fc["enabled"] and fc["background_image"]) else va["background_image"]
    use_bg_img = bg_mode == "image" and bg_image and Path(bg_image).is_file() and bg_input_idx is not None

    # Compute inner video box dimensions
    pad = fc["padding"] if fc["enabled"] else 0
    scale_factor = fc["video_scale"] if fc["enabled"] else 1.0
    if va["fit_mode"] == "fit" and not fc["enabled"]:
        scale_factor = min(scale_factor, 0.92)
    inner_w = even(max(64, min(W, (W - pad * 2) * scale_factor)))
    inner_h = even(max(64, min(H, (H - pad * 2) * scale_factor)))

    # Position on canvas
    px = fc["pos_x"] if fc["enabled"] else (0.5 + va["offset_x"] * 0.25)
    py = fc["pos_y"] if fc["enabled"] else (0.5 + va["offset_y"] * 0.25)
    px = max(0.0, min(1.0, px))
    py = max(0.0, min(1.0, py))
    ox = even(max(0, min(W - inner_w, (W - inner_w) * px)))
    oy = even(max(0, min(H - inner_h, (H - inner_h) * py)))

    parts: list[str] = []

    # 1. Background stream [_fbg]
    if bg_mode == "blur":
        parts.append(f"[{in_label}]split=2[_fsrc][_fblur]")
        parts.append(f"[_fblur]scale={W}:{H}:flags=bilinear,gblur=sigma=24,eq=brightness=-0.08,setsar=1[_fbg]")
        src_lbl = "_fsrc"
    elif use_bg_img:
        extra_inputs.extend(["-loop", "1", "-i", str(Path(bg_image).resolve())])
        parts.append(
            f"[{bg_input_idx}:v]scale={W}:{H}:force_original_aspect_ratio=increase:flags=lanczos,"
            f"crop={W}:{H},setsar=1[_fbg]"
        )
        src_lbl = in_label
    else:
        parts.append(f"color=c={bg_color}:s={W}x{H}[_fbg]")
        src_lbl = in_label

    # 2. Foreground zoom / pan / scale into [inner_w x inner_h]
    zoom = va["zoom"]
    if zoom > 1.001:
        zw = even(W * zoom)
        zh = even(H * zoom)
        cx = even(max(0, min(zw - W, (zw - W) * (0.5 + va["offset_x"] * 0.5))))
        cy = even(max(0, min(zh - H, (zh - H) * (0.5 + va["offset_y"] * 0.5))))
        fg_chain = f"scale={zw}:{zh}:flags=lanczos,crop={W}:{H}:{cx}:{cy},scale={inner_w}:{inner_h}:flags=lanczos,setsar=1"
    else:
        fg_chain = f"scale={inner_w}:{inner_h}:flags=lanczos,setsar=1"

    # Optional rounded corners via geq alpha mask when corner_radius > 0
    rad = fc["corner_radius"] if fc["enabled"] else 0
    if rad > 0:
        r = min(rad, inner_w // 4, inner_h // 4)
        # Fast rounded-rectangle alpha expression
        alpha_expr = (
            f"if(gt(abs(X-W/2),W/2-{r})*gt(abs(Y-H/2),H/2-{r}),"
            f"if(lte(hypot(abs(X-W/2)-(W/2-{r}),abs(Y-H/2)-(H/2-{r})),{r}),255,0),255)"
        )
        fg_chain += f",format=rgba,geq=r='r(X,Y)':g='g(X,Y)':b='b(X,Y)':a='{alpha_expr}'"

    parts.append(f"[{src_lbl}]{fg_chain}[_ffg]")

    # 3. Composite foreground onto background
    parts.append(f"[_fbg][_ffg]overlay={ox}:{oy}:shortest=1:format=auto[_fcmp]")

    # 4. Draw frame border around the positioned video box
    cur = "_fcmp"
    if fc["enabled"] and fc["thickness"] > 0 and fc["opacity"] > 0.01:
        t = fc["thickness"]
        if fc["border_style"] == "hairline":
            t = max(1, min(2, t))
        c_hex = fc["color"]
        op = fc["opacity"]
        bx = max(0, ox - t)
        by = max(0, oy - t)
        bw = min(W - bx, inner_w + t * 2)
        bh = min(H - by, inner_h + t * 2)
        box_ops = [f"drawbox=x={bx}:y={by}:w={bw}:h={bh}:color={c_hex}@{op:.2f}:t={t}"]
        if fc["border_style"] == "double":
            gap = max(4, t + 4)
            bx2 = max(0, bx - gap)
            by2 = max(0, by - gap)
            bw2 = min(W - bx2, bw + gap * 2)
            bh2 = min(H - by2, bh + gap * 2)
            box_ops.append(f"drawbox=x={bx2}:y={by2}:w={bw2}:h={bh2}:color={c_hex}@{op * 0.65:.2f}:t={max(1, t // 2)}")
        parts.append(f"[{cur}]{','.join(box_ops)}[{out_label}]")
    else:
        parts.append(f"[{cur}]null[{out_label}]")

    return ";" + ";".join(parts), extra_inputs
