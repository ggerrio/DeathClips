"""Extensible content profile registry for deterministic local clip scoring.

Phase 2 actively exposes and persists:
- general
- podcast
- gaming

Additional profiles (tutorial, vlog, documentary, animation) can be registered here
without changing the scoring engine in moment_scoring.py.
"""
from dataclasses import dataclass


@dataclass(frozen=True)
class AnalysisProfile:
    id: str
    label: str
    description: str
    weights: dict[str, float]
    default_min_s: float = 20.0
    default_target_s: float = 45.0
    default_max_s: float = 65.0
    max_overlap_ratio: float = 0.15
    active: bool = True


PROFILES: dict[str, AnalysisProfile] = {
    "general": AnalysisProfile(
        id="general",
        label="General",
        description="Balanced multimodal weights across speech, audio dynamics, and visual pacing.",
        weights={
            "audio_energy": 0.14,
            "audio_dynamics": 0.14,
            "audio_consistency": 0.12,
            "speech_density": 0.16,
            "transcript_structure": 0.18,
            "visual_motion": 0.10,
            "visual_cuts": 0.10,
            "visual_stability": 0.04,
            "face_presence": 0.02,
        },
        default_min_s=20.0,
        default_target_s=45.0,
        default_max_s=65.0,
        max_overlap_ratio=0.15,
        active=True,
    ),
    "podcast": AnalysisProfile(
        id="podcast",
        label="Podcast / Interview",
        description="Prioritizes complete spoken ideas, hook phrasing, conversational cadence, and speaker presence.",
        weights={
            "audio_energy": 0.06,
            "audio_dynamics": 0.12,
            "audio_consistency": 0.16,
            "speech_density": 0.24,
            "transcript_structure": 0.28,
            "visual_motion": 0.00,
            "visual_cuts": 0.02,
            "visual_stability": 0.04,
            "face_presence": 0.08,
        },
        default_min_s=25.0,
        default_target_s=50.0,
        default_max_s=75.0,
        max_overlap_ratio=0.12,
        active=True,
    ),
    "gaming": AnalysisProfile(
        id="gaming",
        label="Gaming / Livestream",
        description="Prioritizes excitement spikes, reaction audio dynamics, high visual action, and scene transitions.",
        weights={
            "audio_energy": 0.14,
            "audio_dynamics": 0.26,
            "audio_consistency": 0.04,
            "speech_density": 0.06,
            "transcript_structure": 0.10,
            "visual_motion": 0.22,
            "visual_cuts": 0.14,
            "visual_stability": 0.00,
            "face_presence": 0.04,
        },
        default_min_s=15.0,
        default_target_s=35.0,
        default_max_s=60.0,
        max_overlap_ratio=0.15,
        active=True,
    ),
}

DEFAULT_PROFILE_ID = "general"


def get_profile(profile_id: str | None) -> AnalysisProfile:
    if profile_id and profile_id in PROFILES:
        return PROFILES[profile_id]
    return PROFILES[DEFAULT_PROFILE_ID]


def list_profiles(active_only: bool = True) -> list[dict]:
    out = []
    for p in PROFILES.values():
        if active_only and not p.active:
            continue
        out.append({
            "id": p.id,
            "label": p.label,
            "description": p.description,
            "weights": dict(p.weights),
            "default_min_s": p.default_min_s,
            "default_target_s": p.default_target_s,
            "default_max_s": p.default_max_s,
        })
    return out
