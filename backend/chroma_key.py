"""Green-screen detection, OpenCV chroma-key removal, spill suppression, and transparency validation.

Preserves original uploaded files untouched and outputs genuine RGBA PNG assets
with smooth anti-aliased edges and zero green halo.
"""
from __future__ import annotations

import re
from pathlib import Path

import cv2
import numpy as np


def _hex_to_bgr(hex_color: str) -> tuple[int, int, int]:
    h = hex_color.strip().lstrip("#")
    if not re.fullmatch(r"[0-9A-Fa-f]{6}", h):
        return (0, 255, 0)
    r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    return (b, g, r)


def _bgr_to_hex(bgr) -> str:
    b, g, r = int(round(bgr[0])), int(round(bgr[1])), int(round(bgr[2]))
    return f"#{r:02X}{g:02X}{b:02X}"


def _border_pixels(img: np.ndarray, strip: int = 8) -> np.ndarray:
    h, w = img.shape[:2]
    s = max(1, min(strip, h // 10 or 1, w // 10 or 1))
    top = img[:s, :, :].reshape(-1, img.shape[2])
    bot = img[h - s:, :, :].reshape(-1, img.shape[2])
    left = img[:, :s, :].reshape(-1, img.shape[2])
    right = img[:, w - s:, :].reshape(-1, img.shape[2])
    return np.concatenate([top, bot, left, right], axis=0)


def _is_green_chroma(bgr_arr: np.ndarray) -> np.ndarray:
    """Detect chroma-key green pixels (handles bright, solid, and gradient green screens)."""
    b = bgr_arr[:, 0].astype(np.float32)
    g = bgr_arr[:, 1].astype(np.float32)
    r = bgr_arr[:, 2].astype(np.float32)
    g_excess = g - np.maximum(r, b)
    return (g > 90.0) & (g_excess > 45.0) & (g > r * 1.25) & (g > b * 1.25)


def classify_asset(src_path: str | Path) -> dict:
    """Classify an image asset into one of 5 background categories without modifying it."""
    p = Path(src_path)
    img = cv2.imread(str(p), cv2.IMREAD_UNCHANGED)
    if img is None:
        raise ValueError(f"Tidak dapat membaca gambar: {p}")

    h, w = img.shape[:2]
    ch = img.shape[2] if img.ndim == 3 else 1
    if ch == 1:
        img = cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)
        ch = 3

    has_alpha = ch == 4
    transparent_pct = 0.0
    if has_alpha:
        alpha = img[:, :, 3]
        transparent_pct = float((alpha < 20).mean() * 100.0)
        border_a = _border_pixels(img)[:, 3]
        border_trans_pct = float((border_a < 20).mean() * 100.0)
        if border_trans_pct >= 25.0 and transparent_pct >= 2.0:
            return {
                "classification": "already_transparent",
                "requires_chroma_key": False,
                "has_alpha": True,
                "transparent_pct": round(transparent_pct, 2),
                "green_border_pct": 0.0,
                "dominant_border_hex": "#000000",
                "width": w,
                "height": h,
                "channels": ch,
            }

    bgr = img[:, :, :3]
    border = _border_pixels(bgr)
    green_mask = _is_green_chroma(border)
    green_border_pct = float(green_mask.mean() * 100.0)
    med_bgr = np.median(border, axis=0)
    dom_hex = _bgr_to_hex(med_bgr)
    border_std = float(np.std(border.astype(np.float32), axis=0).mean())

    if green_border_pct >= 55.0:
        classification = "green_screen"
        req = True
    elif green_border_pct >= 15.0:
        classification = "manual_review"
        req = False
    elif border_std < 18.0:
        classification = "solid_non_green"
        req = False
    else:
        classification = "flattened_graphic"
        req = False

    return {
        "classification": classification,
        "requires_chroma_key": req,
        "has_alpha": has_alpha,
        "transparent_pct": round(transparent_pct, 2),
        "green_border_pct": round(green_border_pct, 2),
        "dominant_border_hex": dom_hex,
        "width": w,
        "height": h,
        "channels": ch,
    }


def remove_green_screen(
    src_path: str | Path,
    dst_path: str | Path,
    *,
    key_color: str | None = None,
    tolerance: float = 0.28,
    edge_softness: float = 1.2,
    spill_suppression: float = 0.92,
) -> dict:
    """Remove green-screen background via border-seeded chroma-key matting + spill suppression.

    - Preserves original file untouched; writes RGBA PNG to `dst_path`.
    - Only removes background regions connected to the image edges (or matching exact chroma key),
      preserving intentional foreground details and suppressing green edge halos.
    """
    src = Path(src_path)
    dst = Path(dst_path)
    img = cv2.imread(str(src), cv2.IMREAD_UNCHANGED)
    if img is None:
        raise ValueError(f"Tidak dapat membaca gambar: {src}")

    if img.ndim == 2:
        bgr = cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)
    elif img.shape[2] == 4:
        bgr = img[:, :, :3].copy()
    else:
        bgr = img.copy()

    h, w = bgr.shape[:2]
    tol = max(0.05, min(0.65, float(tolerance)))
    soft = max(0.0, min(8.0, float(edge_softness)))
    spill = max(0.0, min(1.0, float(spill_suppression)))

    # Determine key color from user override or median of green border pixels
    border = _border_pixels(bgr)
    if key_color:
        kb, kg, kr = _hex_to_bgr(key_color)
        key_bgr = np.array([kb, kg, kr], dtype=np.float32)
    else:
        gm = _is_green_chroma(border)
        key_bgr = np.median(border[gm], axis=0).astype(np.float32) if gm.any() else np.array([10.0, 230.0, 15.0], dtype=np.float32)

    b = bgr[:, :, 0].astype(np.float32)
    g = bgr[:, :, 1].astype(np.float32)
    r = bgr[:, :, 2].astype(np.float32)

    # Normalized Euclidean distance to key color (0..1) + green dominance metric
    dist = np.sqrt((b - key_bgr[0]) ** 2 + (g - key_bgr[1]) ** 2 + (r - key_bgr[2]) ** 2) / 441.67
    max_rb = np.maximum(r, b)
    g_excess = (g - max_rb) / 255.0  # >0 when green dominates

    # Candidate background pixels: green-dominant and close to key color
    bg_hard = (dist < tol) & (g_excess > 0.14)
    bg_soft = (dist < min(0.85, tol * 1.85)) & (g_excess > 0.04)

    # Border-seeded connectivity: keep only background regions connected to image boundary
    # (prevents deleting intentional isolated green elements inside the graphic)
    num_labels, labels = cv2.connectedComponents(bg_soft.astype(np.uint8), connectivity=8)
    border_labels = set()
    border_labels.update(np.unique(labels[0, :]).tolist())
    border_labels.update(np.unique(labels[h - 1, :]).tolist())
    border_labels.update(np.unique(labels[:, 0]).tolist())
    border_labels.update(np.unique(labels[:, w - 1]).tolist())
    border_labels.discard(0)

    connected_bg = np.isin(labels, list(border_labels)) if border_labels else bg_hard

    # Compute continuous alpha matte (1.0 = foreground, 0.0 = transparent background)
    # Inside connected_bg: hard background -> 0, transition zone -> smooth ramp
    alpha = np.ones((h, w), dtype=np.float32)
    alpha[connected_bg & bg_hard] = 0.0

    trans_mask = connected_bg & (~bg_hard)
    if trans_mask.any():
        # Smooth ramp from hard boundary (tol) to soft boundary (tol * 1.85)
        ramp_d = np.clip((dist - tol) / max(0.05, tol * 0.85), 0.0, 1.0)
        ramp_g = np.clip(1.0 - (g_excess / 0.22), 0.0, 1.0)
        alpha[trans_mask] = np.clip(np.maximum(ramp_d, ramp_g * 0.85), 0.0, 1.0)[trans_mask]

    # Subtle edge anti-aliasing feather
    if soft > 0.1:
        k = int(round(soft)) * 2 + 1
        edge_zone = cv2.dilate((alpha < 0.99).astype(np.uint8), np.ones((3, 3), np.uint8), iterations=2) & \
                    cv2.dilate((alpha > 0.01).astype(np.uint8), np.ones((3, 3), np.uint8), iterations=2)
        blurred = cv2.GaussianBlur(alpha, (k, k), soft * 0.6)
        alpha = np.where(edge_zone > 0, blurred, alpha)
        alpha[alpha < 0.04] = 0.0
        alpha[alpha > 0.97] = 1.0

    # Spill suppression on edge / semi-transparent pixels & near-boundary foreground
    out_bgr = bgr.astype(np.float32)
    if spill > 0.01:
        near_bg = cv2.dilate((alpha < 0.5).astype(np.uint8), np.ones((5, 5), np.uint8), iterations=2) > 0
        spill_zone = near_bg & (g > max_rb)
        if spill_zone.any():
            # Neutralize green spill down to max(R, B) weighted by spill strength
            target_g = max_rb
            out_bgr[:, :, 1] = np.where(
                spill_zone,
                g * (1.0 - spill) + target_g * spill,
                g,
            )

    # Zero out RGB in fully transparent pixels for clean PNG compression & zero dark/green fringes
    fully_trans = alpha <= 0.0
    out_bgr[fully_trans] = 0.0

    rgba = np.dstack([
        np.clip(out_bgr[:, :, 0], 0, 255).astype(np.uint8),
        np.clip(out_bgr[:, :, 1], 0, 255).astype(np.uint8),
        np.clip(out_bgr[:, :, 2], 0, 255).astype(np.uint8),
        np.clip(np.round(alpha * 255.0), 0, 255).astype(np.uint8),
    ])

    dst.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(dst), rgba)
    val = validate_transparency(dst)
    return {
        "processed_path": str(dst.resolve()),
        "key_color": _bgr_to_hex(key_bgr),
        "tolerance": tol,
        "edge_softness": soft,
        "spill_suppression": spill,
        **val,
    }


def validate_transparency(rgba_path: str | Path) -> dict:
    """Validate that an asset has a genuine alpha channel, transparent background, and minimal green halo."""
    p = Path(rgba_path)
    img = cv2.imread(str(p), cv2.IMREAD_UNCHANGED)
    if img is None:
        raise ValueError(f"File tidak terbaca: {p}")
    h, w = img.shape[:2]
    ch = img.shape[2] if img.ndim == 3 else 1
    if ch != 4:
        return {"valid": False, "has_alpha": False, "reason": "Tidak memiliki channel alpha (RGBA)."}

    a = img[:, :, 3]
    b = img[:, :, 0].astype(np.float32)
    g = img[:, :, 1].astype(np.float32)
    r = img[:, :, 2].astype(np.float32)

    trans_pct = float((a < 20).mean() * 100.0)
    fg_pct = float((a > 200).mean() * 100.0)
    corners_trans = all(int(a[cy, cx]) < 20 for cy, cx in [(2, 2), (2, w - 3), (h - 3, 2), (h - 3, w - 3)])

    # Check residual vivid green pixels on visible foreground/edge (a >= 25)
    vis = a >= 25
    vivid_green = vis & (g > 110.0) & ((g - np.maximum(r, b)) > 50.0)
    green_halo_pct = float(vivid_green.mean() * 100.0)

    valid = (trans_pct >= 5.0) and (fg_pct >= 0.5) and (green_halo_pct < 0.25)
    return {
        "valid": valid,
        "has_alpha": True,
        "width": w,
        "height": h,
        "transparent_pct": round(trans_pct, 2),
        "foreground_pct": round(fg_pct, 2),
        "corners_transparent": corners_trans,
        "residual_green_halo_pct": round(green_halo_pct, 4),
    }


def _composite_rgba(fg_rgba: np.ndarray, bg_bgr: np.ndarray) -> np.ndarray:
    a = fg_rgba[:, :, 3:4].astype(np.float32) / 255.0
    fg = fg_rgba[:, :, :3].astype(np.float32)
    out = fg * a + bg_bgr.astype(np.float32) * (1.0 - a)
    return np.clip(out, 0, 255).astype(np.uint8)


def generate_validation_previews(rgba_path: str | Path, preview_dir: str | Path, stem: str) -> dict:
    """Generate checkerboard, dark (#090909), and light (#F2EFE9) composite previews for visual inspection."""
    p = Path(rgba_path)
    pdir = Path(preview_dir)
    pdir.mkdir(parents=True, exist_ok=True)
    img = cv2.imread(str(p), cv2.IMREAD_UNCHANGED)
    if img is None or img.ndim != 3 or img.shape[2] != 4:
        raise ValueError("Preview validasi membutuhkan file RGBA.")

    h, w = img.shape[:2]
    # 1. Checkerboard
    tile = max(12, min(28, min(h, w) // 24))
    yy, xx = np.indices((h, w))
    chk = (((yy // tile) + (xx // tile)) % 2 == 0)
    bg_chk = np.where(chk[:, :, None], np.array([210, 210, 210], dtype=np.uint8), np.array([150, 150, 150], dtype=np.uint8))
    p_chk = pdir / f"{stem}_checkerboard.png"
    cv2.imwrite(str(p_chk), _composite_rgba(img, bg_chk))

    # 2. Dark Obsidian (#090909)
    bg_dark = np.full((h, w, 3), (9, 9, 9), dtype=np.uint8)
    p_dark = pdir / f"{stem}_dark.png"
    cv2.imwrite(str(p_dark), _composite_rgba(img, bg_dark))

    # 3. Light Bone Parchment (#F2EFE9 -> BGR 233, 239, 242)
    bg_light = np.full((h, w, 3), (233, 239, 242), dtype=np.uint8)
    p_light = pdir / f"{stem}_light.png"
    cv2.imwrite(str(p_light), _composite_rgba(img, bg_light))

    return {
        "checkerboard": str(p_chk.resolve()),
        "dark": str(p_dark.resolve()),
        "light": str(p_light.resolve()),
    }
