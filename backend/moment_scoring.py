"""Deterministic multimodal candidate generation, scoring, and ranking engine.

No cloud AI, no API keys, no local LLM.
Same input features + same profile + same config always yield identical scores and ranks.
"""
import math

import numpy as np

from analysis_profiles import AnalysisProfile, get_profile
from detect import DURATIONS, fit_duration, fmt_time
from transcript_analysis import score_transcript_window

BASELINE_VERSION = "phase2-det-v1"
ANALYSIS_VERSION = "phase7-det-v2"

_SIGNAL_LABELS = {
    "audio_energy": "audio energy",
    "audio_dynamics": "vocal/audio dynamics",
    "audio_consistency": "audio consistency",
    "speech_density": "speech cadence",
    "transcript_structure": "sentence/hook structure",
    "visual_motion": "visual motion",
    "visual_cuts": "scene pacing",
    "visual_stability": "shot stability",
    "face_presence": "face presence",
}


def _slice_series(times: list[float], values: list[float], start_s: float, end_s: float) -> list[float]:
    return [v for t, v in zip(times, values) if start_s <= t < end_s]


def _mean_or_none(vals: list[float]) -> float | None:
    return float(sum(vals) / len(vals)) if vals else None


def _peak_in_window(audio: dict, visual: dict, start_s: float, end_s: float) -> float:
    """Find timestamp of strongest local excitement inside [start_s, end_s] for 5s hook preview."""
    dur = max(0.5, end_s - start_s)
    best_t = start_s + dur * 0.5
    best_v = -1.0
    pref_s = start_s + min(3.0, dur * 0.2)

    if audio and audio.get("available"):
        for t, en, dl in zip(audio["times"], audio["energy_norm"], audio["delta_energy"]):
            if start_s <= t < end_s:
                v = 0.55 * en + 0.45 * dl + (0.05 if t >= pref_s else 0.0)
                if v > best_v:
                    best_v = v
                    best_t = t
    elif visual and visual.get("available"):
        for t, mot, cd in zip(visual["times"], visual["motion"], visual["cut_density"]):
            if start_s <= t < end_s:
                v = 0.6 * mot + 0.4 * cd + (0.05 if t >= pref_s else 0.0)
                if v > best_v:
                    best_v = v
                    best_t = t

    hi = max(start_s, end_s - 5.0)
    return round(max(start_s, min(hi, best_t - 1.5)), 3)


def _generate_windows(
    duration_s: float,
    tr_data: dict,
    visual: dict,
    min_dur: float,
    max_dur: float,
) -> list[tuple[float, float]]:
    """Generate candidate [start_s, end_s] windows respecting transcript or scene boundaries."""
    if duration_s < max(3.0, min_dur * 0.5):
        return []
    eff_min = min(min_dur, max(3.0, duration_s * 0.85))
    eff_max = min(max_dur, duration_s)
    target = (eff_min + eff_max) / 2.0

    windows: list[tuple[float, float]] = []
    seen: set[tuple[int, int]] = set()

    def _add(s: float, e: float):
        s = round(max(0.0, s), 3)
        e = round(min(duration_s, e), 3)
        if e - s < max(3.0, eff_min * 0.75):
            return
        if e - s > eff_max + 2.0:
            return
        key = (int(round(s)), int(round(e)))
        if key not in seen:
            seen.add(key)
            windows.append((s, e))

    units = tr_data.get("units") if (tr_data and tr_data.get("available")) else []
    if units:
        # Anchor candidate windows strictly on transcript sentence/unit boundaries
        n_units = len(units)
        step = max(1, n_units // 80)  # bound candidate count on very long transcripts
        for a in range(0, n_units, step):
            # Find end unit near target duration
            b = a
            while b + 1 < n_units and (units[b + 1]["e"] - units[a]["s"]) <= eff_max:
                b += 1
                if (units[b]["e"] - units[a]["s"]) >= target:
                    break
            _, _, s, e = fit_duration(units, a, b, eff_min, eff_max, duration_s)
            _add(s, e)
    else:
        # Visual / audio-only fallback: anchor to scene cuts + regular stride
        anchors = [0.0]
        if visual and visual.get("available"):
            anchors.extend(visual.get("scene_cuts") or [])
        stride = max(5.0, eff_min * 0.5)
        t = 0.0
        while t + eff_min <= duration_s:
            anchors.append(round(t, 3))
            t += stride
        anchors = sorted(set(round(a, 2) for a in anchors if 0.0 <= a < duration_s))
        cuts = (visual.get("scene_cuts") or []) if (visual and visual.get("available")) else []
        for s in anchors:
            ideal_e = min(duration_s, s + target)
            # Snap end to a nearby scene cut within ±3s if available
            nearby_cuts = [c for c in cuts if s + eff_min <= c <= min(duration_s, s + eff_max) and abs(c - ideal_e) <= 4.0]
            e = min(nearby_cuts, key=lambda c: abs(c - ideal_e)) if nearby_cuts else ideal_e
            _add(s, e)

    return windows


def _score_window(
    start_s: float,
    end_s: float,
    profile: AnalysisProfile,
    audio: dict,
    visual: dict,
    tr_data: dict,
    global_warnings: list[str],
    *,
    engine_version: str = ANALYSIS_VERSION,
    target_min_s: float = 15.0,
    target_max_s: float = 65.0,
) -> dict:
    raw_signals: dict[str, float | None] = {}
    unavailable: list[str] = []

    # Audio signals
    if audio and audio.get("available"):
        en = _slice_series(audio["times"], audio["energy_norm"], start_s, end_s)
        dl = _slice_series(audio["times"], audio["delta_energy"], start_s, end_s)
        co = _slice_series(audio["times"], audio["consistency"], start_s, end_s)
        sil = _slice_series(audio["times"], audio["silence_mask"], start_s, end_s)
        non_sil = (1.0 - sum(1 for x in sil if x) / len(sil)) if sil else 0.5
        # Audio energy combines moderate-to-high energy with non-silence without rewarding constant clipping
        raw_signals["audio_energy"] = _mean_or_none(en)
        # Dynamics: blend top-25% onset spikes and mean onset so brief reactions stand out
        if dl:
            dl_sorted = sorted(dl, reverse=True)
            top_k = max(1, len(dl_sorted) // 4)
            raw_signals["audio_dynamics"] = float(0.65 * (sum(dl_sorted[:top_k]) / top_k) + 0.35 * (sum(dl) / len(dl)))
        else:
            raw_signals["audio_dynamics"] = None
        raw_signals["audio_consistency"] = _mean_or_none(co)
        open_dl = _slice_series(audio["times"], audio["delta_energy"], start_s, min(end_s, start_s + 5.0))
        open_en = _slice_series(audio["times"], audio["energy_norm"], start_s, min(end_s, start_s + 5.0))
        audio_hook = float(0.5 * (_mean_or_none(open_en) or 0.5) + 0.5 * (max(open_dl) if open_dl else 0.5))
    else:
        raw_signals["audio_energy"] = None
        raw_signals["audio_dynamics"] = None
        raw_signals["audio_consistency"] = None
        unavailable.extend(["audio_energy", "audio_dynamics", "audio_consistency"])
        non_sil = None
        audio_hook = None

    # Transcript signals
    tr_sc = score_transcript_window(tr_data, start_s, end_s)
    if tr_sc["available"]:
        raw_signals["speech_density"] = tr_sc["speech_density"]
        raw_signals["transcript_structure"] = tr_sc["structure"]
    else:
        raw_signals["speech_density"] = None
        raw_signals["transcript_structure"] = None
        unavailable.extend(["speech_density", "transcript_structure"])

    # Visual signals
    if visual and visual.get("available"):
        mot = _slice_series(visual["times"], visual["motion"], start_s, end_s)
        cd = _slice_series(visual["times"], visual["cut_density"], start_s, end_s)
        stb = _slice_series(visual["times"], visual["stability"], start_s, end_s)
        raw_signals["visual_motion"] = _mean_or_none(mot)
        raw_signals["visual_cuts"] = _mean_or_none(cd)
        raw_signals["visual_stability"] = _mean_or_none(stb)
        if visual.get("face_available"):
            fc = _slice_series(visual["times"], visual["face_presence"], start_s, end_s)
            raw_signals["face_presence"] = _mean_or_none(fc)
        else:
            raw_signals["face_presence"] = None
            unavailable.append("face_presence")
    else:
        raw_signals["visual_motion"] = None
        raw_signals["visual_cuts"] = None
        raw_signals["visual_stability"] = None
        raw_signals["face_presence"] = None
        unavailable.extend(["visual_motion", "visual_cuts", "visual_stability", "face_presence"])

    # Dynamic weight renormalization (missing signals never silently become 0)
    avail_weights = {
        k: w for k, w in profile.weights.items()
        if w > 0 and raw_signals.get(k) is not None
    }
    w_sum = sum(avail_weights.values())
    if w_sum <= 0:
        # Fallback if all weighted signals for this profile were unavailable, use any available signal equally
        any_avail = [k for k, v in raw_signals.items() if v is not None]
        if any_avail:
            avail_weights = {k: 1.0 / len(any_avail) for k in any_avail}
            w_sum = 1.0
        else:
            avail_weights = {}
            w_sum = 0.0

    weighted_sum = 0.0
    contributions: list[tuple[float, str, int]] = []
    signal_scores: dict[str, int] = {}
    for k, val in raw_signals.items():
        if val is not None:
            sc_int = int(round(max(0.0, min(1.0, val)) * 100))
            signal_scores[k] = sc_int
            if k in avail_weights and w_sum > 0:
                norm_w = avail_weights[k] / w_sum
                weighted_sum += norm_w * max(0.0, min(1.0, val))
                contributions.append((norm_w * val, k, sc_int))

    score_total = int(round(max(0.0, min(1.0, weighted_sum)) * 100)) if w_sum > 0 else 0

    penalties: list[str] = list(tr_sc.get("penalties") or [])
    dur = end_s - start_s
    mid = (target_min_s + target_max_s) / 2.0
    half_span = max(5.0, (target_max_s - target_min_s) / 2.0)
    dur_suit = max(0.0, min(1.0, 1.0 - max(0.0, abs(dur - mid) - half_span) / max(10.0, half_span)))

    if engine_version == ANALYSIS_VERSION and w_sum > 0:
        adj = 0.0
        # Flat loud noise guard: high audio energy with very low dynamics and no speech structure
        ae = raw_signals.get("audio_energy")
        ad = raw_signals.get("audio_dynamics")
        if ae is not None and ad is not None and ae > 0.78 and ad < 0.12 and not tr_sc.get("available"):
            adj -= 8.0
            penalties.append("flat loudness without dynamics")
        # Context & boundary bonuses/penalties when transcript is available
        if tr_sc.get("available"):
            oc = tr_sc.get("opening_strength", 0.5)
            ec = tr_sc.get("ending_completeness", 0.5)
            cc = tr_sc.get("context_completeness", 0.5)
            adj += (oc - 0.5) * 6.0 + (ec - 0.5) * 5.0 + (cc - 0.5) * 6.0
        # Duration suitability adjustment
        if dur_suit < 0.75:
            adj -= (0.75 - dur_suit) * 10.0
            penalties.append("duration outside target range")
        score_total = int(round(max(0.0, min(100.0, score_total + max(-12.0, min(12.0, adj))))))

    # Sub-scores (hook, flow, value) for UI & DB compatibility
    hook_parts = [x for x in (tr_sc.get("opening_strength", tr_sc.get("structure")), audio_hook, raw_signals.get("visual_cuts")) if x is not None]
    flow_parts = [x for x in (raw_signals.get("audio_consistency"), raw_signals.get("visual_stability"), tr_sc.get("ending_completeness"), non_sil) if x is not None]
    val_parts = [x for x in (raw_signals.get("audio_dynamics"), raw_signals.get("speech_density"), tr_sc.get("context_completeness"), raw_signals.get("visual_motion")) if x is not None]

    score_hook = int(round((sum(hook_parts) / len(hook_parts)) * 100)) if hook_parts else score_total
    score_flow = int(round((sum(flow_parts) / len(flow_parts)) * 100)) if flow_parts else score_total
    score_value = int(round((sum(val_parts) / len(val_parts)) * 100)) if val_parts else score_total

    # Human-readable explanation (strengths + explicit penalties)
    contributions.sort(key=lambda x: (-x[0], x[1]))
    top_reasons = [f"{_SIGNAL_LABELS.get(k, k)} ({sc})" for _, k, sc in contributions[:3]]
    cues_txt = f" · {', '.join(tr_sc['cues'][:2])}" if tr_sc.get("cues") else ""
    pen_txt = f" · Penalty: {', '.join(list(dict.fromkeys(penalties))[:2])}" if penalties and engine_version == ANALYSIS_VERSION else ""
    reason = f"[{profile.label}] Top signals: {', '.join(top_reasons)}{cues_txt}{pen_txt}" if top_reasons else f"[{profile.label}] Limited signals available"

    title = tr_sc["hook_text"] if tr_sc.get("hook_text") else f"Moment {fmt_time(start_s)}–{fmt_time(end_s)}"
    peak_s = _peak_in_window(audio, visual, start_s, end_s)

    return {
        "start_s": start_s,
        "end_s": end_s,
        "duration_s": round(end_s - start_s, 3),
        "peak_s": peak_s,
        "score_total": score_total,
        "score_hook": score_hook,
        "score_flow": score_flow,
        "score_value": score_value,
        "heat_score": 0,
        "hook_title": title[:80],
        "reason": reason[:300],
        "profile": profile.id,
        "signal_scores": signal_scores,
        "score_breakdown": {
            "opening_strength": int(round(tr_sc["opening_strength"] * 100)) if tr_sc.get("available") else None,
            "ending_completeness": int(round(tr_sc["ending_completeness"] * 100)) if tr_sc.get("available") else None,
            "context_completeness": int(round(tr_sc["context_completeness"] * 100)) if tr_sc.get("available") else None,
            "duration_suitability": int(round(dur_suit * 100)),
            "penalties": list(dict.fromkeys(penalties)),
        },
        "unavailable_signals": sorted(set(unavailable)),
        "warnings": list(global_warnings),
        "analysis_version": engine_version,
        "segments": [],
    }


def _overlap_ratio(a: dict, b: dict) -> float:
    inter = min(a["end_s"], b["end_s"]) - max(a["start_s"], b["start_s"])
    if inter <= 0:
        return 0.0
    min_dur = min(a["end_s"] - a["start_s"], b["end_s"] - b["start_s"])
    return inter / max(0.1, min_dur)


def generate_candidates(
    duration_s: float,
    audio: dict,
    visual: dict,
    tr_data: dict,
    profile_id: str = "general",
    clip_count: int = 5,
    clip_duration: str = "30-60",
    min_dur_override: float | None = None,
    max_dur_override: float | None = None,
    engine_version: str = ANALYSIS_VERSION,
) -> dict:
    """Deterministically generate, score, deduplicate, and rank candidate clips."""
    profile = get_profile(profile_id)
    lo, hi = DURATIONS.get(clip_duration, (profile.default_min_s, profile.default_max_s))
    min_dur = float(min_dur_override) if min_dur_override is not None else float(lo)
    max_dur = float(max_dur_override) if max_dur_override is not None else float(hi)
    if max_dur < min_dur:
        max_dur = min_dur

    warnings: list[str] = []
    if not (audio and audio.get("available")):
        warnings.append(f"Audio signal unavailable ({(audio or {}).get('reason', 'unknown')}).")
    if not (visual and visual.get("available")):
        warnings.append(f"Visual signal unavailable ({(visual or {}).get('reason', 'unknown')}).")
    else:
        warnings.extend(visual.get("warnings") or [])
    if not (tr_data and tr_data.get("available")):
        warnings.append(f"Transcript signal unavailable ({(tr_data or {}).get('reason', 'no_speech')}).")

    # If zero modalities are available, return empty candidates cleanly
    if not any([
        audio and audio.get("available"),
        visual and visual.get("available"),
        tr_data and tr_data.get("available"),
    ]):
        return {
            "analysis_version": ANALYSIS_VERSION,
            "profile": profile.id,
            "candidates": [],
            "warnings": warnings + ["No usable audio, visual, or transcript signals available."],
            "activity_curve": [],
        }

    raw_windows = _generate_windows(duration_s, tr_data, visual, min_dur, max_dur)
    scored = [
        _score_window(
            s, e, profile, audio, visual, tr_data, warnings,
            engine_version=engine_version, target_min_s=min_dur, target_max_s=max_dur,
        )
        for s, e in raw_windows
    ]

    # Deterministic sort: highest score, then earliest start_s, then earliest end_s
    scored.sort(key=lambda c: (-c["score_total"], c["start_s"], c["end_s"]))

    # Overlap suppression (NMS)
    chosen: list[dict] = []
    limit = max(1, min(10, int(clip_count)))
    for cand in scored:
        if all(_overlap_ratio(cand, prev) <= profile.max_overlap_ratio for prev in chosen):
            chosen.append(cand)
        if len(chosen) >= limit:
            break

    # Build compact normalized activity curve (max ~200 points) for timeline visualization
    activity_curve = _build_activity_curve(audio, visual, duration_s)

    return {
        "analysis_version": engine_version,
        "profile": profile.id,
        "candidates": chosen,
        "warnings": warnings,
        "activity_curve": activity_curve,
    }


def _build_activity_curve(audio: dict, visual: dict, duration_s: float, max_points: int = 160) -> list[dict]:
    """Combine available audio energy & visual motion into a compact [{s, e, v}] curve."""
    if duration_s <= 0:
        return []
    step = max(0.5, duration_s / max_points)
    out = []
    t = 0.0
    while t < duration_s:
        e = min(duration_s, t + step)
        vals = []
        if audio and audio.get("available"):
            a_vals = _slice_series(audio["times"], audio["energy_norm"], t, e)
            if a_vals:
                vals.append(sum(a_vals) / len(a_vals))
        if visual and visual.get("available"):
            v_vals = _slice_series(visual["times"], visual["motion"], t, e)
            if v_vals:
                vals.append(sum(v_vals) / len(v_vals))
        v = round(sum(vals) / len(vals), 3) if vals else 0.0
        out.append({"s": round(t, 2), "e": round(e, 2), "v": v})
        t += step
    return out
