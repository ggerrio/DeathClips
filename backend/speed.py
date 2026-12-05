"""Speed control & audio pitch preservation helpers for DEATH Clips.

Single source of truth shared by FFmpeg video/audio filtergraphs, ASS subtitle
timestamp rescaling, duration calculation, and Editor Studio preview state.
"""
from __future__ import annotations

MIN_SPEED = 0.25
MAX_SPEED = 4.0
SPEED_PRESETS = (0.5, 0.75, 1.0, 1.25, 1.5, 2.0)
MIN_PITCH_SEMITONES = -6.0
MAX_PITCH_SEMITONES = 6.0


def clamp_speed(value, default: float = 1.0) -> float:
    if value is None or value == "":
        return float(default)
    try:
        v = float(value)
    except (TypeError, ValueError):
        return float(default)
    if v != v:  # NaN
        return float(default)
    return round(max(MIN_SPEED, min(MAX_SPEED, v)), 4)


def clamp_pitch_semitones(value, default: float = 0.0) -> float:
    if value is None or value == "":
        return float(default)
    try:
        v = float(value)
    except (TypeError, ValueError):
        return float(default)
    if v != v:
        return float(default)
    return round(max(MIN_PITCH_SEMITONES, min(MAX_PITCH_SEMITONES, v)), 2)


def resolve_clip_speed(clip: dict | None, project: dict | None = None, settings: dict | None = None) -> dict:
    """Resolve effective playback speed & pitch settings for a clip.

    Precedence:
      1. clip['speed_rate'] if non-null (per-clip override)
      2. project['default_speed'] if project exists
      3. settings['default_speed'] if settings exist
      4. 1.0
    """
    global_speed = 1.0
    if settings and settings.get("default_speed") is not None:
        global_speed = clamp_speed(settings.get("default_speed"), 1.0)
    if project and project.get("default_speed") is not None:
        p_spd = clamp_speed(project.get("default_speed"), 1.0)
        if abs(p_spd - 1.0) > 1e-4:
            global_speed = p_spd

    raw_override = clip.get("speed_rate") if isinstance(clip, dict) else None
    is_override = raw_override is not None
    eff_speed = clamp_speed(raw_override, global_speed) if is_override else global_speed

    preserve_pitch = True
    if isinstance(clip, dict) and clip.get("preserve_pitch") is not None:
        preserve_pitch = bool(int(clip["preserve_pitch"]))
    elif settings and settings.get("preserve_pitch") is not None:
        preserve_pitch = bool(settings["preserve_pitch"])

    pitch_st = 0.0
    if isinstance(clip, dict) and clip.get("pitch_shift_semitones") is not None:
        pitch_st = clamp_pitch_semitones(clip.get("pitch_shift_semitones"), 0.0)

    return {
        "effective_speed": eff_speed,
        "global_speed": global_speed,
        "is_override": is_override,
        "preserve_pitch": preserve_pitch,
        "pitch_shift_semitones": pitch_st,
    }


def atempo_chain(factor: float) -> list[str]:
    """Decompose any positive tempo factor into chained FFmpeg atempo stages in [0.5, 2.0]."""
    f = max(0.0625, min(16.0, float(factor)))
    stages: list[str] = []
    while f > 2.0 + 1e-6:
        stages.append("atempo=2.0")
        f /= 2.0
    while f < 0.5 - 1e-6:
        stages.append("atempo=0.5")
        f /= 0.5
    if abs(f - 1.0) > 1e-5 or not stages:
        stages.append(f"atempo={f:.6f}")
    return stages


def video_speed_filter(speed: float) -> str:
    s = clamp_speed(speed, 1.0)
    if abs(s - 1.0) < 1e-4:
        return ""
    return f"setpts=PTS/{s:.6f}"


def audio_speed_filter(
    speed: float,
    preserve_pitch: bool = True,
    pitch_shift_semitones: float = 0.0,
    sample_rate: int = 48000,
) -> str:
    """Build FFmpeg audio filter chain keeping audio duration synchronized with video speed.

    - preserve_pitch=True, pitch_shift_semitones=0: pure chained atempo (natural voice pitch).
    - preserve_pitch=False: asetrate + aresample (tape-style speed/pitch coupling).
    - preserve_pitch=True, pitch_shift_semitones!=0: asetrate(sr*2^(st/12)), aresample, atempo(speed/pitch).
    """
    s = clamp_speed(speed, 1.0)
    st = clamp_pitch_semitones(pitch_shift_semitones, 0.0)
    sr = max(8000, int(sample_rate or 48000))

    if abs(s - 1.0) < 1e-4 and abs(st) < 1e-3:
        return ""

    if not preserve_pitch:
        pitch_factor = s * (2.0 ** (st / 12.0)) if abs(st) >= 1e-3 else s
        new_sr = max(4000, int(round(sr * pitch_factor)))
        comp = s / pitch_factor
        parts = [f"asetrate={new_sr}", f"aresample={sr}"]
        if abs(comp - 1.0) > 1e-4:
            parts.extend(atempo_chain(comp))
        return ",".join(parts)

    if abs(st) < 1e-3:
        return ",".join(atempo_chain(s))

    pitch_factor = 2.0 ** (st / 12.0)
    new_sr = max(4000, int(round(sr * pitch_factor)))
    tempo_comp = s / pitch_factor
    parts = [f"asetrate={new_sr}", f"aresample={sr}", *atempo_chain(tempo_comp)]
    return ",".join(parts)


def effective_duration(base_duration_s: float, speed: float) -> float:
    s = clamp_speed(speed, 1.0)
    return round(max(0.05, max(0.0, float(base_duration_s)) / s), 4)
